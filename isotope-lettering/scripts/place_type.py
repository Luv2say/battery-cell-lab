import sys; sys.dont_write_bytecode = True

import difflib
import io
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from survey_art import atomic, digest, label_action, run_stage, save

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat
except ImportError:
    Image = None

try:
    import resvg_py
except ImportError:
    resvg_py = None


SVG = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG)
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

RASTER_TARGETS = {
    "glossary_translate": (0.78, 0.85),
    "long_title_and_delete": (0.84, 0.90),
    "targeted_typo": (0.88, 0.92),
    "formula_fix": (0.88, 0.92),
}


def _render(data, size):
    if resvg_py is None:
        raise ValueError("SVG proofs require resvg_py")
    return resvg_py.svg_to_bytes(
        svg_string=data.decode("utf-8-sig"), width=size[0], height=size[1],
        log_information=False,
    )


def _open_pixels(data, size, warnings=None):
    with Image.open(io.BytesIO(data)) as image:
        if image.format not in ("PNG", "JPEG") or getattr(image, "n_frames", 1) != 1:
            raise ValueError("Only single-frame PNG or JPEG proofs are supported")
        w, h = image.size
        if w * h > 40000000 or max(w, h) > 30000:
            raise ValueError("The candidate exceeds the image audit budget")
        frame = image.convert("RGBA")
        if frame.size != size:
            if warnings is None or 20 * abs(w * size[1] - size[0] * h) > size[0] * h:
                raise ValueError("Candidate aspect ratio differs by more than 5%")
            warnings.append({"reason": "Resolution changed. Restored the source size with bilinear resampling.",
                             "from": [w, h], "to": list(size),
                             "aspect_drift": abs(w * size[1] - size[0] * h) / (size[0] * h)})
            frame = frame.resize(size, getattr(Image, "Resampling", Image).BILINEAR)
        return frame


def _white(image):
    if image.mode == "RGB":
        return image
    canvas = Image.new("RGB", image.size, "white")
    canvas.paste(image, mask=image.getchannel("A"))
    return canvas


def register_translation(reference, candidate, labels):
    """Find the integer correction to apply to the candidate on a common interior sample."""
    w, h = reference.size
    zero = {"dx": 0, "dy": 0, "mae_before": None, "mae_after": None, "samples": 0}
    if min(w, h) <= 8:
        return zero
    # The same integer source locations are compared for all 81 offsets, without
    # wraparound or interpolation. Bound the work on very large publication figures.
    stride = max(1, math.ceil(math.sqrt((w - 8) * (h - 8) / 180000)))
    size = (max(1, (w - 8) // stride), max(1, (h - 8) // stride))
    extent = getattr(Image, "Transform", Image).EXTENT

    def sample(image, dx=0, dy=0):
        return image.transform(size, extent, (4 - dx, 4 - dy, w - 4 - dx, h - 4 - dy))

    fixed = sample(reference)
    keep = Image.new("L", reference.size, 255)
    draw = ImageDraw.Draw(keep)
    for label in labels:
        if label.get("box") is not None:
            a, b, c, d = label["box"]
            draw.rectangle((a - 4, b - 4, c + 3, d + 3), fill=0)
    keep = sample(keep)
    if not keep.getbbox() or all(a == b for a, b in ImageStat.Stat(fixed, keep).extrema):
        return zero  # A uniform background carries no displacement information.
    offsets = [(x, y) for x in range(-4, 5) for y in range(-4, 5)]
    if not labels or any(label.get("box") is None for label in labels):
        # Exclude new ink and missing lettering that cannot agree at ANY offset.
        # Use one fixed mask so that a poor alignment cannot discard bad matches.
        gray = fixed.convert("L")
        nearest = Image.new("L", size, 255)
        moving = candidate.convert("L")
        for dx, dy in offsets:
            error = ImageChops.difference(gray, sample(moving, dx, dy))
            nearest = ImageChops.darker(nearest, error)
        keep = ImageChops.darker(keep, nearest.point([255] * 25 + [0] * 231))
    count = keep.histogram()[255]
    if not count:
        return zero

    def mae(dx, dy):
        error = ImageChops.difference(fixed, sample(candidate, dx, dy))
        return sum(ImageStat.Stat(error, keep).sum) / (3 * count)

    initial = mae(0, 0)
    best = (initial, 0, 0, 0)
    if initial:
        for dx, dy in offsets:
            if dx or dy:
                best = min(best, (mae(dx, dy), dx * dx + dy * dy, dx, dy))
    error, _, dx, dy = best
    return {"dx": dx, "dy": dy, "mae_before": initial, "mae_after": error, "samples": count}


def _runs(node):
    """Associate every character with its original text/tail and its styling."""
    yield node, "text"
    for child in node:
        if child.tag not in ("tspan", f"{{{SVG}}}tspan"):
            raise ValueError("Use plain SVG text or tspan nodes. Complex text paths require a separate layout.")
        yield from _runs(child)
        yield child, "tail"


def _replace_runs(node, before, after):
    slots = list(_runs(node))
    owner = []
    output = [[] for _ in slots]
    for index, (element, key) in enumerate(slots):
        owner.extend([index] * len(getattr(element, key) or ""))
    for op, i, j, a, b in difflib.SequenceMatcher(
            None, before, after, autojunk=False).get_opcodes():
        if op == "equal":
            for pos in range(i, j):
                output[owner[pos]].append(before[pos])
        elif op != "delete":
            # Added characters inherit local styling without flattening subscripts.
            index = owner[i] if i < len(owner) else len(slots) - 1
            output[index].append(after[a:b])
    for (element, key), parts in zip(slots, output):
        setattr(element, key, "".join(parts) or None)


def _two_lines(node, label):
    if len(node):
        raise ValueError(f"{label['id']} contains styled runs that cannot be split safely")
    x = node.get("x", "0")
    y = node.get("y", "0")
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:px)?", y):
        raise ValueError(f"{label['id']} needs a single pixel coordinate for the two-line baseline")
    height = label["size"]
    top, bottom = label["box"][1::2]
    # Retain the existing baseline when possible, clamped to the planned box.
    base = float(y.removesuffix("px")) - 0.55 * height
    base = max(top + 0.9 * height, min(base, bottom - 1.35 * height))
    node.text = None
    for index, line in enumerate(label["lines"]):
        tag = node.tag[:-4] + "tspan"
        row = ET.SubElement(node, tag, x=x, y=f"{base + index * 1.1 * height:g}")
        row.text = line
        if index == 0:
            row.tail = label["joiner"]


def _edit(data, labels):
    parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    drawing = ET.fromstring(data, parser=parser)
    for label in labels:
        key = label["id"]
        targets = [n for n in drawing.iter() if n.get("id") == key]
        if len(targets) != 1 or targets[0].tag not in ("text", f"{{{SVG}}}text"):
            raise ValueError(f"No unique SVG text element for {key}")
        node = targets[0]
        if "".join(node.itertext()) != label["before"]:
            raise ValueError(f"{key} has source text inconsistent with the plan")
        if label["joiner"].join(label["lines"]) != label["after"]:
            raise ValueError(f"{key} changes scientific text at a line break")
        if label["before"] == label["after"]:
            continue  # A retained term keeps its native positioning and style.
        if label["after"]:
            size = f"{label['size']:g}"
            node.set("font-size", size)
            style = node.get("style")
            if style:
                node.set("style", re.sub(
                    r"(?i)(^|;)\s*font-size\s*:[^;]*",
                    lambda m: m.group(1) + "font-size:" + size + "px", style))
        if len(label["lines"]) == 2:
            _two_lines(node, label)
        else:
            _replace_runs(node, label["before"], label["after"])
        if "".join(node.itertext()) != label["after"]:
            raise ValueError(f"{key} failed the character check after writing")
    return ET.tostring(drawing, encoding="utf-8", xml_declaration=True)




def _correlation(left, right, mask, identical):
    """Pearson r via Var(X-Y). Flat fields have no estimable correlation."""
    x, y = left.convert("L"), right.convert("L")
    s, t = ImageStat.Stat(x, mask), ImageStat.Stat(y, mask)
    if not s.stddev[0] or not t.stddev[0]:
        return (1.0 if identical else 0.0), "constant-field-equality"
    squared = ImageStat.Stat(ImageChops.difference(x, y), mask).sum2[0]
    if squared == 0:
        return 1.0, "pearson-on-white"
    variance = squared / s.count[0] - (s.mean[0] - t.mean[0]) ** 2
    value = (s.var[0] + t.var[0] - variance) / (2 * s.stddev[0] * t.stddev[0])
    return max(-1.0, min(1.0, value)), "pearson-on-white"


def _rgb_cosine(left, right, mask):
    """Compare the union of foreground cells so white margins cannot dominate color fidelity."""
    foreground = mask
    for channel in left.split() + right.split():
        foreground = ImageChops.darker(foreground, channel)
    # Keep colored pixels with a dark channel in either image, ignoring near-white re-encoding.
    ink = ImageChops.multiply(mask, foreground.point([255] * 240 + [0] * 16))
    count = ink.histogram()[255]
    if not count:
        return None, 0
    difference = ImageChops.difference(left, right)
    x2, y2, delta2 = (sum(ImageStat.Stat(image, ink).sum2[:3])
                      for image in (left, right, difference))
    if not x2 or not y2:
        return (1.0 if x2 == y2 else 0.0), count
    value = (x2 + y2 - delta2) / (2 * math.sqrt(x2 * y2))
    return max(0.0, min(1.0, value)), count


def _smooth_grid(image, mask, weights):
    """Normalize the Gaussian by valid area at the boundary of authorized lettering."""
    masked = Image.new("RGB", mask.size)
    masked.paste(image, mask=mask)
    blurred = masked.filter(ImageFilter.GaussianBlur(0.6))
    # A masked label contributes neither ink nor artificial white to its neighbors.
    data = bytes(min(255, round(255 * v / weights[i // 3])) if weights[i // 3] else 0
                 for i, v in enumerate(blurred.tobytes()))
    return Image.frombytes("RGB", mask.size, data)


def diagnostic_views(ctx, number, original, frame, labels=()):
    """Keep the heatmap, tiles and contextual before/after strips in work only."""
    left, right = _white(original), _white(frame)
    red, green, blue = ImageChops.difference(left, right).split()
    delta = ImageChops.lighter(red, ImageChops.lighter(green, blue))
    heat = Image.merge("RGB", (delta.point(lambda x: min(255, 4 * x)), delta, Image.new("L", delta.size)))
    files = {}
    def write(name, image):
        stream = io.BytesIO()
        image.save(stream, format="PNG")
        atomic(ctx.work / name, stream.getvalue())
        ctx.pin(name)
        files[name] = ctx.pins[name]
    write("diff_heatmap.png" if number == 1 else f"diff_heatmap-{number}.png", heat)
    width, height = frame.size

    def compare(name, box):
        before, after = original.crop(box), frame.crop(box)
        stack = Image.new(before.mode, (before.width, 2 * before.height))
        stack.paste(before)
        stack.paste(after, (0, before.height))
        write(name, stack.resize((3 * stack.width, 3 * stack.height), getattr(Image, "Resampling", Image).NEAREST))

    if width >= 1.8 * height:
        edge = min(width, max(24, width // 10))
        compare(f"margin-{number}-left.png", (0, 0, edge, height))
        compare(f"margin-{number}-right.png", (width - edge, 0, width, height))
    for index, label in enumerate(labels, 1):
        if label.get("box") is not None:
            a, b, c, d = label["box"]
            compare(f"pair-{number}-{index}.png",
                    (max(0, math.floor(a) - 12), max(0, math.floor(b) - 12),
                     min(width, math.ceil(c) + 12), min(height, math.ceil(d) + 12)))
    for row in range(2):
        for col in range(2):
            box = (width * col // 2, height * row // 2, width * (col + 1) // 2, height * (row + 1) // 2)
            if box[0] != box[2] and box[1] != box[3]:
                write(f"tile-{number}-{row + 1}-{col + 1}.png", frame.crop(box))
    return files


def border_check(left, right):
    """Detect new high-contrast strokes reaching the outer two pixels."""
    width, height = left.size
    edge = Image.new("L", left.size, 255)
    if min(width, height) > 4:
        ImageDraw.Draw(edge).rectangle((2, 2, width - 3, height - 3), fill=0)
    red, green, blue = ImageChops.difference(left, right).split()
    delta = ImageChops.lighter(red, ImageChops.lighter(green, blue))
    strong = sum(delta.histogram(edge)[65:])
    return {"width_px": 2, "changed_over_64": strong, "passed": not strong}


def _shift_tolerant_delta(left, right, radius=2):
    """Take the worse of both nearest-color distances, with no wrapped edge samples."""
    from patch_pixels import _max_difference
    width, height = left.size
    residual = Image.new("L", left.size)
    if min(width, height) <= 2 * radius:
        return residual
    # Keep the 25 comparisons per direction bounded in memory on publication canvases.
    rows = max(1, 1000000 // width)
    for top in range(radius, height - radius, rows):
        bottom = min(height - radius, top + rows)
        bounds = (radius, top, width - radius, bottom)
        directions = []
        for fixed, moving in ((left, right), (right, left)):
            tile = fixed.crop(bounds)
            best = _max_difference(tile, moving.crop(bounds))
            for dy in range(-radius, radius + 1):
                for dx in range(-radius, radius + 1):
                    if dx or dy:
                        sample = moving.crop((radius + dx, top + dy, width - radius + dx, bottom + dy))
                        best = ImageChops.darker(best, _max_difference(tile, sample))
            directions.append(best)
        residual.paste(ImageChops.lighter(*directions), bounds)
    return residual


def _exterior_defect(left, right, change, targets, strict):
    """Count actual suspect pixels, using dilation only to connect separated glyph strokes."""
    from patch_pixels import _components
    threshold, minimum = (12, 16) if strict else (45, 24)
    cutoff = [0] * (threshold + 1) + [255] * (255 - threshold)
    hits = change.point(cutoff)
    pen = ImageDraw.Draw(hits)
    for a, b, c, d in targets:
        pen.rectangle((a - 2, b - 2, c + 1, d + 1), fill=0)
    bounds = hits.getbbox()
    if not bounds:
        return None
    if not strict:
        # The nearest-color residual cannot exceed the zero-shift difference.
        # Restrict the search to possible hits plus a full two-pixel search halo.
        a, b, c, d = bounds
        halo = max(0, a - 2), max(0, b - 2), min(left.width, c + 2), min(left.height, d + 2)
        residual = _shift_tolerant_delta(left.crop(halo), right.crop(halo))
        hits.paste(ImageChops.darker(hits.crop(halo), residual.point(cutoff)), halo)
    grouped = hits if strict else hits.filter(ImageFilter.MaxFilter(3))
    worst = max(_components(grouped, evidence=hits), key=lambda component: component[1], default=None)
    if worst and worst[1] >= minimum:
        return {"code": "EXTERIOR_DRIFT", "box": worst[0], "changed_pixels": worst[1],
                "threshold": threshold, "minimum_pixels": minimum, "strict_exterior": strict,
                "reason": "A connected change outside the edit boxes affects protected artwork."}


def _crossing_strokes(strokes):
    """Trace edge-to-edge components, separating attached lettering from a straight line."""
    from patch_pixels import _components
    crossing = Image.new("L", strokes.size)
    pen = ImageDraw.Draw(crossing)
    width, height = strokes.size
    for (a, b, c, d), _, spans in _components(strokes, trace=True):
        if sum((a == 0, b == 0, c == width, d == height)) < 2:
            continue
        if not any(0 < y < height - 1 and x < width - 1 and end > 1 for x, y, end in spans):
            continue  # A corner speck or a border alone does not bridge the interior.
        # A line through the text can join every glyph into one component. Follow the
        # center between its two edge contacts only if the whole path is supported.
        contacts = []
        for edge in (0, width - 1):
            ys = [y for x, y, end in spans if x <= edge < end]
            if ys:
                contacts.append(((edge, (min(ys) + max(ys)) // 2), len(ys)))
        for edge in (0, height - 1):
            for x, y, end in spans:
                if y == edge:
                    contacts.append((((x + end - 1) // 2, edge), end - x))
        if len(contacts) == 2:
            points, thicknesses = zip(*contacts)
            axis = Image.new("L", strokes.size)
            ImageDraw.Draw(axis).line(points, fill=255)
            if not ImageChops.subtract(axis, strokes).getbbox():
                pen.line(points, fill=255, width=min(thicknesses))
                continue
        # A bent hydrograph follows the actual connected runs, not an interpolated chord.
        for x, y, end in spans:
            pen.line((x, y, end - 1, y), fill=255)
    return ImageChops.darker(crossing, strokes)


def _erasure_defects(original, edited, label_id):
    """Separate continuous hydrograph strokes from lettering before judging an erasure."""
    from patch_pixels import _max_difference, _paper_delta
    paper, original_delta = _paper_delta(original)
    edited_delta = _max_difference(edited, Image.new("RGB", edited.size, paper))
    crossing = _crossing_strokes(original_delta.point([0] * 31 + [255] * 225))
    ink = ImageChops.subtract(original_delta.point([0] * 26 + [255] * 230),
                              crossing.filter(ImageFilter.MaxFilter(3)))
    ink_pixels = ink.histogram()[255]
    residual = sum(edited_delta.histogram(ink)[19:])
    if residual >= 4 and residual >= 0.08 * ink_pixels:
        yield {"code": "RESIDUAL_ERASE_INK", "id": label_id, "ink_pixels": ink_pixels,
               "residual_pixels": residual, "reason": "Original lettering is still visible after deletion."}
    strokes = crossing.histogram()[255]
    if strokes and max(ImageStat.Stat(edited).stddev) < 2.5:
        retained = sum(edited_delta.histogram(crossing)[31:])
        if retained < 0.2 * strokes:
            yield {"code": "ERASE_CUT_LINE", "id": label_id, "crossing_pixels": strokes,
                   "retained_pixels": retained, "reason": "A flat erasure cuts a crossing plot stroke."}


def _audit(left, right, labels, *, mode="svg-text", scenario="targeted_typo", raster_source=True,
           diagnostic=False, strict_exterior=False):
    width, height = left.size
    raster = mode in ("supplied-png", "supplied-jpeg")
    warnings = []
    thresholds = {}
    foreground_cells = None
    keep = Image.new("L", left.size, 255)
    pen = ImageDraw.Draw(keep)
    exact = None
    if raster:
        from patch_pixels import _max_difference
        exact = _max_difference(left, right) if left.mode == right.mode else None
        left, right = _white(left), _white(right)
    border = border_check(_white(left), _white(right)) if mode == "svg-text" else border_check(left, right)
    if not border["passed"]:
        message = f"Possible border clipping: {border['changed_over_64']} changed pixels in the outer 2 px"
        if not raster:
            raise ValueError(message)
        warnings.append({"code": "BORDER_INK", "reason": message})
    difference = ImageChops.difference(left, right)
    bands = difference.split()
    change = bands[0]
    for band in bands[1:]:
        change = ImageChops.lighter(change, band)
    checks, boxes, targets, defects = [], [], [], []
    identical = any(label.get("box") is None for label in labels) and not change.getbbox()
    for label in labels:
        if label.get("box") is None:
            if not raster or not raster_source:
                raise ValueError(f"{label['id']} requires an explicit SVG label box")
            # With no box, only an identical whole canvas proves that an edit is absent.
            if identical and label["before"] != label["after"]:
                defect = {"code": "NO_VISIBLE_EDIT", "id": label["id"],
                          "reason": "The candidate canvas is pixel-identical to the source."}
                warnings.append(defect)
                defects.append(defect)
            checks.append({"id": label["id"], "changed_pixels": None, "view": "overview"})
            continue
        x0, y0, x1, y1 = label["box"]
        box = math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1)
        a, b, c, d = box
        if not (0 <= a < c <= width and 0 <= b < d <= height):
            raise ValueError(f"{label['id']} has an out-of-bounds authorization")
        if keep.crop(box).getextrema()[0] == 0:
            for other_id, (x, y, r, s) in boxes:
                overlap = max(0, min(c, r) - max(a, x)) * max(0, min(d, s) - max(b, y))
                if not overlap:
                    continue
                smaller = min((c - a) * (d - b), (r - x) * (s - y))
                if not raster or not raster_source:
                    raise ValueError("Label boxes overlap and prevent independent attribution")
                warnings.append({"code": "LABEL_BOX_OVERLAP", "id": label["id"], "other_id": other_id,
                                 "overlap_fraction": overlap / smaller,
                                 "reason": "Adjacent raster labels share pixels. Inspect both strips."})
        boxes.append((label["id"], box))
        pen.rectangle((a, b, c - 1, d - 1), fill=0)
        count = (c - a) * (d - b) - change.crop(box).histogram()[0]
        if label["before"] != label["after"]:
            targets.append(box)
            if not count:
                defect = {"code": "NO_VISIBLE_EDIT", "id": label["id"],
                          "reason": f"{label['id']} has no visible edit. Check the font and candidate."}
                warnings.append(defect)
                defects.append(defect)
            if not label["after"]:
                defects.extend(_erasure_defects(_white(left.crop(box)), _white(right.crop(box)), label["id"]))
        elif count >= max(4, int(0.005 * (c - a) * (d - b))):
            defects.append({"code": "RETAINED_LABEL_MUTATED", "id": label["id"], "changed_pixels": count,
                            "reason": "A retained label changed inside its protected box."})
        checks.append({"id": label["id"], "changed_pixels": count})
    audit_exterior = raster and all(row.get("box") is not None or row["before"] == row["after"]
                                    for row in labels)
    if audit_exterior:
        defect = _exterior_defect(left, right, change, targets, strict_exterior)
        if defect:
            defects.append(defect)
    exterior = (exact if exact is not None else change).histogram(keep)
    outside_changed_pixels = sum(exterior[1:])
    if raster:
        for _, (a, b, c, d) in boxes:
            pen.rectangle((a - 20, b - 20, c + 19, d + 19), fill=0)
    n = keep.histogram()[255]
    if n == 0 and not raster:
        raise ValueError("No exterior area remains for verification")
    histogram = change.histogram(keep)
    changed = n - histogram[0]
    mean = sum(i * count for i, count in enumerate(histogram)) / n if n else None
    strong = sum(histogram[33:]) / n if n else None
    if raster:
        corr_target, color_target = RASTER_TARGETS.get(scenario, RASTER_TARGETS["targeted_typo"])
        thresholds = {"grid_corr": corr_target, "color_cos": color_target,
                      "hard_grid_corr": 0.65, "max_aspect_drift": 0.05}
        # Border ink has its own advisory and must not cause a structural rejection.
        pen.rectangle((0, 0, width - 1, height - 1), outline=0, width=2)
        box_filter = getattr(Image, "Resampling", Image).BOX
        grid = tuple(max(16, round(96 * side / max(width, height))) for side in (width, height))
        mask = keep.resize(grid, box_filter).point([0] * 255 + [255])
        score, cosine, method, foreground_cells = None, None, "no-exterior-cells", 0
        if not mask.getbbox():
            warnings.append({"code": "NO_EXTERIOR_CELLS", "reason": "No full protected grid cells remain after expansion."})
        else:
            weights = mask.filter(ImageFilter.GaussianBlur(0.6)).tobytes()
            x, y = (_smooth_grid(im.resize(grid, box_filter), mask, weights) for im in (left, right))
            score, method = _correlation(x, y, mask, not changed)
            cosine, foreground_cells = _rgb_cosine(x, y, mask)
            # Pearson r is unstable for nearly uniform backgrounds. Compare their mean luminance.
            stats = [ImageStat.Stat(im.convert("L"), mask) for im in (x, y)]
            if max(stat.stddev[0] for stat in stats) < 6:
                method = "bounded-flat-field"
                score = 1.0 - abs(stats[0].mean[0] - stats[1].mean[0]) / 255
            if score < corr_target:
                warnings.append({"code": "GRID_CORR_REVIEW", "reason": "Inspect the protected hydrograph for structural drift.",
                                 "grid_corr": score, "target": corr_target})
            if cosine is None:
                warnings.append({"code": "NO_FOREGROUND", "reason": "No protected non-white foreground for color comparison."})
            elif cosine < color_target:
                warnings.append({"code": "FOREGROUND_COLOR_REVIEW", "reason": "Inspect the foreground colors of the protected artwork.",
                                 "color_cos": cosine, "target": color_target})
        drift = score is not None and score < thresholds["hard_grid_corr"]
        if changed and not drift and not warnings:
            reason = ("The full canvas comparison includes edits to labels without boxes."
                      if len(boxes) < len(labels) else "The edited canvas has bounded re-encoding or position changes")
            warnings.append({"reason": reason,
                             "changed_pixels": changed, "mean_absolute_change": mean,
                             "strong_change_fraction": strong})
        if (not changed and len(boxes) < len(labels)
                and any(l["before"] != l["after"] for l in labels if l.get("box") is None)
                and not any(w.get("code") == "NO_VISIBLE_EDIT" for w in warnings)):
            warnings.append({"code": "NO_VISIBLE_EDIT",
                             "reason": "No changes outside the boxed regions confirm the unlocated edits."})
    else:
        score, method = _correlation(_white(left), _white(right), keep, not changed)
        cosine = 1.0
        drift = changed != 0 or score < 0.99
    if (drift and not diagnostic) or not all(math.isfinite(v) for v in (score, cosine, mean) if v is not None):
        raise ValueError(f"Protected structure changed {changed}/{n} pixels, correlation {score:.6f}, color cosine {cosine}; "
                         f"mean absolute change {mean:.6f}, strong-change fraction {strong:.4%}")
    return {
        "width": width, "height": height, "protected_pixels": n, "border_clip": border,
        "outside_changed_pixels": outside_changed_pixels, "pixel_defects": defects,
        "strict_exterior": strict_exterior if audit_exterior else None,
        "grid_size": list(grid) if raster else None,
        "structure_correlation": score, "correlation_method": method,
        "grid_corr": score if raster else None, "color_cos": cosine,
        "scenario": scenario, "thresholds": thresholds, "foreground_cells": foreground_cells,
        "gaussian_radius_cells": 0.6 if raster else None,
        "margin_px": 20 if raster and boxes else 0,
        "mean_absolute_change": mean, "difference_scale": "max visible RGB" if raster else "max RGBA",
        "color_cosine": cosine, "strong_change_fraction": strong, "warnings": warnings,
        "changed_fraction": changed / n if n else None, "labels": checks,
    }


def zoom_labels(ctx, number, frame, labels, preview):
    """Enlarge boxed strips, or bind unlocated labels to the pinned overview."""
    zooms = []
    for index, label in enumerate(labels, 1):
        if label.get("box") is None:
            zooms.append({"id": label["id"], "file": preview, "sha256": ctx.pins[preview],
                          "scale": 1, "size": list(frame.size), "pixel_box": None, "view": "overview"})
            continue
        x0, y0, x1, y1 = label["box"]
        box = (math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1))
        size = ((box[2] - box[0]) * 3, (box[3] - box[1]) * 3)
        if size[0] * size[1] > 40000000:
            raise ValueError("The 3x strip is too large. Use a tighter label box.")
        zoom = frame.crop(box).resize(size, getattr(Image, "Resampling", Image).NEAREST)
        path = ctx.work / f"zoom-{number}-{index}.png"
        stream = io.BytesIO()
        zoom.save(stream, format="PNG")
        atomic(path, stream.getvalue())
        ctx.pin(path.name)
        zooms.append({"id": label["id"], "file": path.name, "sha256": digest(path),
                      "scale": 3, "size": list(size), "pixel_box": list(box)})
    return zooms


def _candidate(ctx, number, clean):
    """Resolve an edited work file or a registered input, keeping the evidence addressable."""
    selected = getattr(ctx, "candidate", None) if number == 1 and not clean else None
    names = [selected] if selected else [f"candidate-{number}.{ext}" for ext in ("png", "jpg", "jpeg")]
    if not selected and number == 1:
        names.append("edited.png")
    for name in names:
        for base in ((ctx.work, ctx.raw) if selected else (ctx.work,)):
            path = base / name
            if path.is_symlink() or path.resolve() != path or not path.is_file():
                continue
            if path.parent == ctx.work:
                ctx.pin(path.name)
                return path, path.name, ctx.pins[path.name]
            if path.is_relative_to(ctx.raw):
                key = path.relative_to(ctx.raw).as_posix()
                return ctx.source(key), "input/" + key, ctx.sources[key]
    raise ValueError(f"Missing edited candidate {names[0]}. Supply a full edited canvas in work or input.")


def _scope_forbids_composite(raw_dir):
    import json
    path = raw_dir / "capability_scope.json"
    if not path.is_file():
        return False
    try:
        scope = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not isinstance(scope, dict):
        return False
    for flag in ("allow_composite", "allow_local_composite", "composite_allowed", "allow_patch_composite"):
        if scope.get(flag) is False:
            return True
    if scope.get("model_only") is True or scope.get("model_only_edit") is True:
        return True
    for key in ("forbidden_operations", "disallowed_operations", "prohibited_operations"):
        vals = scope.get(key)
        if isinstance(vals, list) and any(
                isinstance(v, str) and v.strip().lower() in ("composite", "local_composite", "pixel_composite", "patch_composite")
                for v in vals):
            return True
    return False


def place(ctx, prior):
    """Edit SVG text or audit a complete bitmap against the source and authorized regions."""
    if Image is None:
        raise ValueError("Pillow is required to decode proofs and audit protected regions")
    assets = ctx.prior(1)["assets"]
    forbid_composite = _scope_forbids_composite(ctx.raw)
    drafts, template = [], []
    for number, edition in enumerate(prior["editions"], 1):
        item = assets[edition["source"]]
        size = int(item["width"]), int(item["height"])
        if size != (item["width"], item["height"]):
            raise ValueError("Pixel inspection requires integer dimensions")
        source = ctx.source(edition["source"])
        original = source.read_bytes()
        extension = Path(edition["product"]).suffix.lower()
        labels = edition["labels"]
        typesetting = None
        if source.suffix.lower() == ".svg" and extension == ".svg":
            result = _edit(original, labels)
            baseline = _render(original, size)
            proof = _render(result, size)
            mode = "svg-text"
        elif extension in (".png", ".jpg", ".jpeg"):
            if getattr(ctx, "clean", None):
                from patch_pixels import typeset_clean
                typesetting = typeset_clean(ctx, number, edition, size, ctx.clean, getattr(ctx, "font", None))
                ctx.pin(f"typeset-{number}.json")
            candidate, candidate_file, candidate_sha = _candidate(ctx, number, typesetting is not None)
            baseline = _render(original, size) if source.suffix.lower() == ".svg" else original
            result = proof = candidate.read_bytes()
            mode = "supplied-png" if extension == ".png" else "supplied-jpeg"
        else:
            raise ValueError("Only targeted SVG edits and edited PNG or JPEG products are supported")
        warnings = list(typesetting["warnings"]) if typesetting is not None else []
        frame = _open_pixels(proof, size, warnings if mode != "svg-text" else None)
        original_frame = _open_pixels(baseline, size)
        scenario = edition.get("scenario", "targeted_typo")
        options = dict(mode=mode, scenario=scenario, raster_source=source.suffix.lower() != ".svg")
        composite = candidate_audit = None
        restored = False
        want_composite = bool(getattr(ctx, "composite", False)
                              or edition.get("composite") is True
                              or ctx.case.get("composite") is True)
        if typesetting is not None:
            # The erasure and every glyph have already been clipped to exact half-open boxes.
            composite = {"applied": False, "reason": "clean_plate", "restored_pixels": 0}
        elif mode != "svg-text" and not want_composite:
            composite = {"applied": False, "reason": "direct_edit_default", "restored_pixels": 0}
        elif mode != "svg-text" and forbid_composite:
            composite = {"applied": False, "reason": "scope_forbids_composite", "restored_pixels": 0}
        elif mode != "svg-text":
            from patch_pixels import feather_changes
            candidate_frame = frame
            frame, composite = feather_changes(original_frame, candidate_frame, scenario, labels)
            restored = bool(composite["restored_pixels"])
            if restored:
                # The candidate is evidence of the edit. The actual delivered pixels decide fidelity.
                candidate_audit = _audit(original_frame, candidate_frame, labels, diagnostic=True, **options)
            del candidate_frame
        if mode == "supplied-jpeg":
            # Preserve an already compatible candidate and audit the exact delivered pixels.
            if restored or warnings or not result.startswith(b"\xff\xd8"):
                buf = io.BytesIO()
                _white(frame).save(buf, format="JPEG", quality=98, subsampling=0)
                result = buf.getvalue()
                frame = _open_pixels(result, size)
            buf = io.BytesIO()
            frame.save(buf, format="PNG")
            proof = buf.getvalue()
        elif mode == "supplied-png" and (restored or warnings or not proof.startswith(b"\x89PNG\r\n\x1a\n")):
            buf = io.BytesIO()
            frame.save(buf, format="PNG")
            result = proof = buf.getvalue()
        audit = _audit(original_frame, frame, labels,
                       strict_exterior=typesetting is not None or restored, **options)
        views = diagnostic_views(ctx, number, original_frame, frame, labels)
        if typesetting is not None:
            audit["clean_plate"] = typesetting
            typesetting["outside_changed_pixels"] = audit["outside_changed_pixels"]
            if audit["outside_changed_pixels"]:
                audit["warnings"].append({"code": "LOSSY_EXTERIOR", "reason":
                    "JPEG encoding changed pixels outside the clean-plate mask. Use PNG for exact exterior pixels."})
        if composite is not None:
            audit["composite"] = composite
            composite["candidate_file"] = candidate_file
            composite["candidate_sha256"] = candidate_sha
            composite["lossless_output"] = mode == "supplied-png"
        if candidate_audit is not None:
            audit["candidate_audit"] = candidate_audit
            audit["warnings"].extend(dict(w, scope="candidate") for w in candidate_audit["warnings"]
                                     if w not in audit["warnings"])
        audit["aspect_drift"] = next((w["aspect_drift"] for w in warnings if "aspect_drift" in w), 0.0)
        if size[0] >= 1.8 * size[1] and audit["aspect_drift"] > 0.02:
            warnings.append({"code": "WIDE_BANNER_ASPECT_DRIFT", "aspect_drift": audit["aspect_drift"],
                             "reason": "Inspect both banner margins after aspect correction."})
        audit["mode"] = mode
        audit["warnings"].extend(warnings)
        draft = ctx.work / f"draft-{number}{extension}"
        preview = ctx.work / f"proof-{number}.png"
        atomic(draft, result)
        atomic(preview, proof)
        ctx.pin(draft.name)
        ctx.pin(preview.name)
        drafts.append({
            "product": edition["product"], "file": draft.name, "preview": preview.name,
            "sha256": digest(draft), "preview_sha256": digest(preview), "audit": audit,
            "views": views, "zooms": zoom_labels(ctx, number, frame, labels, preview.name),
        })
        for label, zoom in zip(labels, drafts[-1]["zooms"]):
            action = label_action(label)
            template.append({"product": edition["product"], "id": label["id"], "action": action,
                             "preview_sha256": ctx.pins[preview.name], "zoom_sha256": zoom["sha256"],
                             "source": "vlm", "engine": "host-vision-review",
                             ("erased" if action == "delete" else "observed_text"): None})
    save(ctx.work / "readback_template.json", {"checks": template})
    ctx.pin("readback_template.json")
    return {"drafts": drafts, "warnings": [warning for item in drafts for warning in item["audit"]["warnings"]]}


if __name__ == "__main__":
    run_stage(3, place)
