import sys; sys.dont_write_bytecode = True

"""Prepare local edits and defect-specific repair instructions for an existing figure."""

import argparse
from functools import lru_cache
import io
import math
import re
from pathlib import Path

from survey_art import atomic, digest, load, save, seal, snapshot

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat
except ImportError:
    Image = ImageDraw = ImageFont = None

try:
    from fontTools.ttLib import TTFont, TTLibError
except ImportError:
    TTFont = None
    TTLibError = ValueError


def _component_boxes(mask):
    """Stream half-open bounds for the compositing mask."""
    for box, _, _ in _components(mask):
        yield box


def _components(mask, *, evidence=None, trace=False):
    """Group 8-connected runs, counting undilated evidence and optionally tracking each run."""
    bounds = mask.getbbox()
    if not bounds:
        return
    x0, top, x1, bottom = bounds
    runs = re.compile(b"\xff+")
    previous, active, serial = [], {}, 0
    for y in range(top, bottom):
        aliases, current = {}, []

        def root(key):
            while key in aliases:
                key = aliases[key]
            return key

        cursor = 0
        line = mask.crop((x0, y, x1, y + 1)).tobytes()
        hits = evidence.crop((x0, y, x1, y + 1)).tobytes() if evidence is not None else None
        for run in runs.finditer(line):
            left, right = x0 + run.start(), x0 + run.end()
            # Endpoints that just touch on adjacent rows are diagonal neighbors.
            while cursor < len(previous) and previous[cursor][1] < left:
                cursor += 1
            j, ids = cursor, set()
            while j < len(previous) and previous[j][0] <= right:
                ids.add(root(previous[j][2]))
                j += 1
            if not ids:
                serial += 1
                key = serial
                active[key] = ([left, y, right, y + 1], 0, [] if trace else None)
            else:
                key = min(ids)
            (a, b, c, _), count, spans = active[key]
            for other in ids - {key}:
                aliases[other] = key
                (l, t, r, _), other_count, other_spans = active.pop(other)
                a, b, c = min(a, l), min(b, t), max(c, r)
                count += other_count
                if trace:
                    spans.extend(other_spans)
            if trace:
                spans.append((left, y, right))
            count += right - left if hits is None else hits.count(255, run.start(), run.end())
            active[key] = ([min(a, left), b, max(c, right), y + 1], count, spans)
            current.append((left, right, key))
        previous = [(l, r, root(key)) for l, r, key in current]
        for key in sorted(active.keys() - {k for _, _, k in previous}):
            yield active.pop(key)
    yield from active.values()


def _max_difference(left, right):
    delta = ImageChops.difference(left.getchannel(0), right.getchannel(0))
    for i in range(1, len(left.getbands())):
        band = ImageChops.difference(left.getchannel(i), right.getchannel(i))
        delta = ImageChops.lighter(delta, band)
    return delta


def _paper_delta(tile):
    """Measure RGB contrast from the dominant quantized color in a three-pixel perimeter."""
    width, height = tile.size
    if min(tile.size) <= 6:
        ring = tile
    else:
        edges = ((0, 0, width, 3), (0, height - 3, width, height),
                 (0, 3, 3, height - 3), (width - 3, 3, width, height - 3))
        pixels = b"".join(tile.crop(edge).tobytes() for edge in edges)
        ring = Image.frombytes("RGB", (len(pixels) // 3, 1), pixels)
    palette = ring.quantize(colors=16)
    _, index = max(palette.getcolors())
    paper = tuple(palette.getpalette()[index * 3:index * 3 + 3])
    return paper, _max_difference(tile, Image.new("RGB", tile.size, paper))


def _ink_color(source, label, rules):
    """Prefer specified colors, otherwise sample contrasting ink before the plate is pasted."""
    from place_type import _white
    for record in (label, rules):
        for key in ("color", "font_color"):
            if record.get(key) is not None:
                return record[key]
    tile = _white(source.crop(locked_box(label)))
    _, contrast = _paper_delta(tile)
    ink = contrast.point([0] * 31 + [255] * 225)
    if min(tile.size) > 6:
        ImageDraw.Draw(ink).rectangle((0, 0, tile.width - 1, tile.height - 1), outline=0, width=3)
    if ink.histogram()[255] < 8:
        return "black"
    return tuple(ImageStat.Stat(tile, ink).median)


def _smooth_erasure(candidate, strong, labels):
    """Soften only the interior seam of a deletion, without blurring neighboring labels."""
    erased = [label for label in labels if not label["after"]]
    if not erased:
        return candidate, 0
    # Mixed, unlocated edits cannot safely be classified as a title or an erasure.
    # They still receive the outer three-pixel feather used for all local changes.
    if len(erased) == len(labels) and any(row["box"] is None for row in erased):
        region = strong
    else:
        allowed = Image.new("L", strong.size)
        brush = ImageDraw.Draw(allowed)
        for row in erased:
            if row["box"] is not None:
                a, b, c, d = row["box"]
                brush.rectangle((a, b, c - 1, d - 1), fill=255)
        region = ImageChops.multiply(allowed, strong)
    bounds = region.getbbox()
    if not bounds:
        return candidate, 0
    seam = ImageChops.subtract(region, region.filter(ImageFilter.MinFilter(5)))
    pixels = seam.histogram()[255]
    if not pixels:
        return candidate, 0
    tile = candidate.crop(bounds)
    mode = "RGBa" if tile.mode == "RGBA" else tile.mode
    soft = tile.convert(mode).filter(ImageFilter.GaussianBlur(1)).convert(tile.mode)
    result = candidate.copy()
    result.paste(soft, bounds, seam.crop(bounds))
    return result, pixels


def _match_borders(original, candidate, support, strong, info):
    """Correct the RGB cast of each connected expanded patch using only its outer ring."""
    from place_type import _white
    result = candidate.copy()
    for box in _component_boxes(support):
        tile = candidate.crop(box)
        ring = Image.new("L", tile.size)
        ImageDraw.Draw(ring).rectangle((0, 0, tile.width - 1, tile.height - 1), outline=255, width=3)
        ink = strong.crop(box)
        ring = ImageChops.subtract(ring, ink)
        if not ring.getbbox():
            continue
        delta = ImageChops.subtract(_white(original.crop(box)), _white(tile), offset=128)
        offsets = [round(m) - 128 for m in ImageStat.Stat(delta, ring).median]
        if len(info["tone_offsets_rgb"]) < 256:
            info["tone_offsets_rgb"].append(offsets)
        if any(offsets):
            # Correct clipped backgrounds as well. Retain pure black/white ink in
            # new strokes and keep the unassociated alpha channel unchanged.
            lut = [min(255, max(0, v + offset)) for offset in offsets for v in range(256)]
            if tile.mode == "RGBA":
                lut.extend(range(256))
            corrected = tile.point(lut)
            for channel in range(3):
                lut[channel * 256], lut[channel * 256 + 255] = 0, 255
            corrected.paste(tile.point(lut), mask=ink)
            result.paste(corrected, box)
    return result


def feather_changes(original, candidate, scenario, labels=()):
    """Restore the original outside local edits, leaving both input canvases untouched."""
    from place_type import _white, register_translation
    if original.size != candidate.size or original.mode != candidate.mode:
        raise ValueError("Align both canvases to the same size and color mode before compositing")
    width, height = original.size
    total = width * height
    threshold, expansion, radius = 12, 10, 3
    cutoff = [0] * (threshold + 1) + [255] * (255 - threshold)
    reference, moving = _white(original), _white(candidate)
    strong = _max_difference(reference, moving).point(cutoff)
    changed = strong.histogram()[255]
    info = {"applied": False, "threshold": threshold, "expansion": expansion, "radius": radius,
            "changed_pixels": changed, "changed_fraction": changed / total,
            "component_count": 0, "boxes": [], "boxes_truncated": False,
            "support_pixels": 0, "restored_pixels": 0, "erasure_edge_pixels": 0,
            "raw_changed_pixels": changed, "tone_offsets_rgb": []}
    if scenario == "glossary_translate" or 100 * changed > 45 * total:
        info["reason"] = "glossary_translate" if scenario == "glossary_translate" else "large_change"
        return candidate, info
    if not changed:
        restored = total - _max_difference(original, candidate).histogram()[0]
        info.update(applied=True, reason="no_significant_change", restored_pixels=restored)
        return (original.copy() if restored else candidate), info
    raw_candidate = candidate
    registration = register_translation(reference, moving, labels)
    info["registration"] = registration
    dx, dy = registration["dx"], registration["dy"]
    if dx or dy:
        candidate = original.copy()
        candidate.paste(raw_candidate, (dx, dy))
        strong = _max_difference(reference, _white(candidate)).point(cutoff)
        changed = strong.histogram()[255]
        info.update(changed_pixels=changed, changed_fraction=changed / total)
    del reference, moving
    info.update(applied=True, reason="local_changes" if changed else "no_significant_change")
    if changed:
        candidate, info["erasure_edge_pixels"] = _smooth_erasure(candidate, strong, labels)
        support = Image.new("L", original.size)
        center = Image.new("L", original.size)
        core = Image.new("L", original.size)
        glyphs = ImageDraw.Draw(core)
        outer, inner = ImageDraw.Draw(support), ImageDraw.Draw(center)
        for a, b, c, d in _component_boxes(strong):
            left, top = max(0, a - expansion), max(0, b - expansion)
            right, bottom = min(width, c + expansion), min(height, d + expansion)
            outer.rectangle((left, top, right - 1, bottom - 1), fill=255)
            pad = expansion // 2
            inner.rectangle((a - pad, b - pad, c + pad - 1, d + pad - 1), fill=255)
            # Keep the antialiasing fringe even at or below the channel threshold.
            glyphs.rectangle((a - 1, b - 1, c, d), fill=255)
            info["component_count"] += 1
            # A noisy scan must not produce a multi-megabyte gate. Process every component.
            if len(info["boxes"]) < 256:
                info["boxes"].append([left, top, right, bottom])
            else:
                info["boxes_truncated"] = True
        info["support_pixels"] = support.histogram()[255]
        candidate = _match_borders(original, candidate, support, strong, info)
        # Feather inside the 10 px allowance. Clipping after the blur gives exactly zero
        # weight outside it, while every high-contrast changed pixel keeps full weight.
        soft = center.filter(ImageFilter.GaussianBlur(radius))
        weight = ImageChops.lighter(core, ImageChops.darker(soft, support))
        del strong, support, center, core, glyphs, outer, inner, soft
        if (original.mode == "RGBA" and
                (original.getchannel("A").getextrema()[0] < 255 or candidate.getchannel("A").getextrema()[0] < 255)):
            # Premultiplied blending avoids dark fringes at a transparency boundary.
            frame = Image.composite(candidate.convert("RGBa"), original.convert("RGBa"), weight).convert("RGBA")
            frame.paste(original, mask=weight.point([255] + [0] * 255))
            frame.paste(candidate, mask=weight.point([0] * 255 + [255]))
        else:
            frame = Image.composite(candidate, original, weight)
    else:
        frame = original.copy()
    info["restored_pixels"] = total - _max_difference(frame, raw_candidate).histogram()[0]
    return (frame if info["restored_pixels"] else raw_candidate), info


def work_file(ctx, name):
    path = ctx.work / name
    if not name or path.name != name or path.is_symlink() or path.resolve().parent != ctx.work:
        raise ValueError("Expected one local work file name")
    return path


def locked(ctx, number):
    parent = None
    sources = snapshot(ctx.raw)
    for step in (1, 2):
        gate = load(ctx.gate(step))
        if (gate.get("skill") != "isotope-lettering" or gate.get("passed") is not True
                or gate.get("case_id") != ctx.case["case_id"] or gate.get("step") != step
                or gate.get("parent") != parent or gate.get("sources") != sources
                or gate.get("seal") != seal(gate["payload"])):
            raise ValueError("The figure inventory or lettering plan has changed")
        for name, checksum in gate["pins"].items():
            if digest(work_file(ctx, name)) != checksum:
                raise ValueError("Locked reference changed: " + name)
        parent = digest(ctx.gate(step))
    ctx.sources = sources
    if not 1 <= number <= len(gate["payload"]["editions"]):
        raise ValueError("Unknown edition")
    edition = gate["payload"]["editions"][number - 1]
    if not edition["product"].lower().endswith((".png", ".jpg", ".jpeg")):
        raise ValueError("Pixel operations require a bitmap product")
    asset = ctx.prior(1)["assets"][edition["source"]]
    return edition, (asset["width"], asset["height"])


def read_canvas(ctx, edition, size, candidate, require_edited):
    from place_type import _open_pixels, _render
    if candidate.is_file():
        return _open_pixels(candidate.read_bytes(), size)
    if require_edited:
        raise ValueError("A micro-patch or repair prompt requires an existing edited PNG canvas")
    source = ctx.source(edition["source"])
    data = source.read_bytes()
    if source.suffix.lower() == ".svg":
        data = _render(data, size)
    return _open_pixels(data, size)


def write_png(path, frame):
    stream = io.BytesIO()
    frame.save(stream, format="PNG")
    atomic(path, stream.getvalue())


def write_grid(ctx, source, number=1, step=50):
    """Overlay source-pixel coordinates without requiring a lettering plan or creating a candidate."""
    if Image is None:
        raise ValueError("The coordinate overlay needs Pillow")
    if type(step) is not int or step < 1:
        raise ValueError("Grid spacing must be a positive number of pixels")
    with Image.open(ctx.source(source)) as image:
        frame = image.convert("RGBA")
    layer = Image.new("RGBA", frame.size)
    pen = ImageDraw.Draw(layer)
    w, h = frame.size
    for x in range(0, w, step):
        pen.line((x, 0, x, h - 1), fill=(0, 135, 212, 145))
    for y in range(0, h, step):
        pen.line((0, y, w - 1, y), fill=(230, 60, 22, 145))
    for x in range(0, w, step * max(1, math.ceil(42 / step))):
        pen.text((x + 2, 1), str(x), fill="#003853", stroke_width=1, stroke_fill="white")
    for y in range(step, h, step * max(1, math.ceil(14 / step))):
        pen.text((2, y + 1), str(y), fill="#8c2413", stroke_width=1, stroke_fill="white")
    path = work_file(ctx, f"grid-{number}.png")
    write_png(path, Image.alpha_composite(frame, layer))
    return path.name


def _clean_path(ctx, number, setting):
    """Resolve the plate within the input inventory or the current work directory."""
    names = ([f"clean-{number}.png", "clean.png", "clean_plate.png", "clean-plate.png",
              f"candidate-{number}.png"] if setting is True else [setting])
    for name in names:
        path = Path(name)
        for base in (ctx.work, ctx.raw):
            target = base / path
            if not target.is_file() or target.is_symlink() or target.resolve() != target:
                continue
            if target.parent == ctx.work:
                return target
            if target.is_relative_to(ctx.raw):
                return ctx.source(target.relative_to(ctx.raw).as_posix())
    raise ValueError("Supply a clean plate in work or input with --clean NAME")


def _font_options(ctx, selected, rules):
    """Try a required primary face first, then locally available complements."""
    family = rules.get("family", rules.get("font_family"))
    allowed = rules.get("allowed_fonts", rules.get("allowed_families", []))
    if isinstance(allowed, str):
        allowed = [allowed]
    if not isinstance(allowed, list) or any(not isinstance(s, str) for s in allowed):
        raise ValueError("The allowed font families must be a list of names")
    selected = selected or rules.get("font_file") or rules.get("font_path") or rules.get("font") or family
    names = ([selected] if selected else []) + (allowed or [
        "NotoSansCJK-Regular.ttc", "DejaVuSans.ttf", "NotoSansSC-VF.ttf", "msyh.ttc",
        "arial.ttf", "segoeui.ttf", "simhei.ttf", None])
    aliases = {"arial": "arial.ttf", "dejavu sans": "DejaVuSans.ttf", "microsoft yahei": "msyh.ttc",
               "simhei": "simhei.ttf", "noto sans cjk": "NotoSansCJK-Regular.ttc",
               "noto sans cjk sc": "NotoSansCJK-Regular.ttc", "times new roman": "times.ttf", "simsun": "simsun.ttc"}
    for n, name in enumerate(dict.fromkeys(names)):
        required = bool(selected) and n == 0
        if name is not None:
            if not isinstance(name, str) or not name.strip():
                raise ValueError("A font reference must be a nonempty name")
            path = Path(name)
            if path.is_absolute() and path.is_relative_to(ctx.raw):
                name = path.relative_to(ctx.raw).as_posix()
            if name not in ctx.sources and path.name != name:
                raise ValueError("A font path must be registered in the input inventory")
            if path.suffix.lower() not in (".ttf", ".otf", ".ttc"):
                name = aliases.get(name.casefold(), name.replace(" ", "") + ".ttf")
            if name not in ctx.sources:
                matches = [entry for entry in ctx.sources if Path(entry).name.casefold() == name.casefold()]
                if len(matches) == 1:
                    name = matches[0]
            if name in ctx.sources:
                name = str(ctx.source(name))
        yield name, required, {s.casefold() for s in allowed}, family if required else None


@lru_cache(maxsize=12)
def _cmap(path, index, modified):
    with TTFont(path, fontNumber=index, lazy=True) as font:
        return frozenset((font.getBestCmap() or {}).keys())


def _supported(face, characters):
    path = getattr(face, "path", None)
    if TTFont is not None and isinstance(path, (str, Path)):
        try:
            cmap = _cmap(str(path), face.index, Path(path).stat().st_mtime_ns)
            if cmap:
                return {c for c in characters if ord(c) in cmap}
        except (OSError, ValueError, TTLibError, KeyError):
            pass
    # The unassigned U+0378 is a reference for FreeType's missing-glyph mask.
    def mask(c):
        pixels = face.getmask(c, mode="L")
        return pixels.size, bytes(pixels)
    missing = mask("\u0378")
    return {c for c in characters if mask(c) != missing}


def _font_runs(line, fonts, choices):
    """Keep adjacent glyphs on the same face together for kerning and a shared baseline."""
    runs, bounds, cursor = [], [], 0.0
    for char in line:
        face = fonts[choices[char]]
        if runs and face is runs[-1][1]:
            runs[-1][0] += char
        else:
            runs.append([char, face])
    for run in runs:
        text, face = run
        x = round(cursor)
        a, b, c, d = face.getbbox(text, anchor="ls")
        bounds.append((x + a, b, x + c, d))
        run.append(x)
        cursor += face.getlength(text)
    left, top, right, bottom = zip(*bounds)
    return runs, (min(left), min(top), max(right), max(bottom))


def _fit_font(ctx, label, size, rules, selected):
    """Choose a real glyph for every code point, then measure the complete mixed-font block."""
    width, height = size
    low = max(1, int(rules.get("min_font_size", rules.get("min_size", 1))))
    high = min(int(label["size"]), int(rules.get("max_font_size", rules.get("max_size", height))), height)
    if low > high:
        raise ValueError(f"{label['id']} has no allowed font size inside its box")
    index = getattr(ctx, "font_index", None)
    if index is None:
        index = label.get("font_index", rules.get("font_index"))
    if index is not None and (type(index) is not int or index < 0):
        raise ValueError("font_index must be a nonnegative integer")
    missing = set("".join(label["lines"]))
    faces, choices = [], {}
    for filename, required, allowed, family in _font_options(ctx, selected or label.get("font"), rules):
        face_index = 2 if filename and Path(filename).name.casefold() == "notosanscjk-regular.ttc" else 0
        if index is not None and (required or (not faces and filename and filename.lower().endswith(".ttc"))):
            face_index = index
        try:
            face = (ImageFont.truetype(filename, high, index=face_index) if filename
                    else ImageFont.load_default(size=high))
            name = face.getname()[0].casefold()
            if (family and name != family.casefold()) or (allowed and name not in allowed):
                raise ValueError("Disallowed font family")
            available = _supported(face, missing)
        except (OSError, UnicodeError, TypeError, ValueError, AttributeError) as exc:
            if required:
                raise ValueError(f"Unable to use the requested font {filename} at index {face_index}") from exc
            continue
        if available:
            choices.update({c: len(faces) for c in available})
            faces.append(face)
            missing -= available
            if not missing:
                break
    if missing:
        codes = ", ".join(f"U+{ord(c):04X}" for c in sorted(missing))
        raise ValueError(f"No compliant font supplies {codes} for {label['id']}. Supply --font.")
    for points in range(high, low - 1, -1):
        fonts = [face if points == high else face.font_variant(size=points) for face in faces]
        lines = [_font_runs(line, fonts, choices) for line in label["lines"]]
        gap = max(1, round(points * 0.18))
        block = sum(d - b for _, (_, b, _, d) in lines) + gap * (len(lines) - 1)
        if block <= height and all(c - a <= width for _, (a, _, c, _) in lines):
            return fonts, lines, block, gap
    raise ValueError(f"No compliant font size fits {label['id']}. Supply --font or a larger box.")


def typeset_clean(ctx, number, edition, size, setting, font_name=None):
    """Place the authorized lettering on a supplied clean plate, preserving every exterior pixel."""
    from place_type import _open_pixels, _render
    plate = _clean_path(ctx, number, setting)
    candidate = work_file(ctx, f"candidate-{number}.png")
    warnings = []
    erased = _open_pixels(plate.read_bytes(), size, warnings)
    source = ctx.source(edition["source"])
    data = source.read_bytes()
    frame = _open_pixels(_render(data, size) if source.suffix.lower() == ".svg" else data, size)
    # A model may have changed the entire clean plate. Import only authorized pixels,
    # including deletions. All text is drawn afterwards so overlapping boxes compose.
    rules = ctx.prior(1).get("font_rules", {})
    targets = [row for row in edition["labels"] if row.get("before") != row["after"]]
    colors = {row["id"]: _ink_color(frame, row, rules) for row in targets if row["after"]}
    for label in targets:
        box = locked_box(label)
        frame.paste(erased.crop(box), box)
    del erased
    details = []
    for label in targets:
        if not label["after"]:
            continue  # The supplied plate already contains the restored background.
        box = locked_box(label)
        tile = frame.crop(box)
        fonts, lines, block, gap = _fit_font(ctx, label, tile.size, rules, font_name)
        color = colors[label["id"]]
        align = label.get("align", rules.get("align", "center"))
        if align not in ("left", "center", "right"):
            raise ValueError("Use left, center or right text alignment")
        pen = ImageDraw.Draw(tile)
        y = (tile.height - block) // 2
        for runs, (a, b, c, d) in lines:
            slack = tile.width - (c - a)
            x = {"left": 0, "center": slack // 2, "right": slack}[align]
            for text, font, offset in runs:
                pen.text((x - a + offset, y - b), text, font=font, anchor="ls",
                         fill=tuple(color) if isinstance(color, list) else color)
            y += d - b + gap
        frame.paste(tile, box)
        coverage = []
        for face in fonts:
            chars = {c for runs, _ in lines for text, font, _ in runs if font is face for c in text}
            coverage.append({"family": face.getname()[0], "font_index": face.index,
                             "glyphs": "".join(sorted(chars))})
        details.append({"id": label["id"], "family": fonts[0].getname()[0], "size_px": fonts[0].size,
                        "align": align, "color": color, "lines": len(lines),
                        "font_index": fonts[0].index, "faces": coverage})
    if plate == candidate:
        backup = work_file(ctx, f"clean-{number}.png")
        if backup.exists() and digest(backup) != digest(plate):
            raise ValueError("The existing clean plate differs from the candidate. Name it explicitly.")
        atomic(backup, plate.read_bytes())
        plate = backup
    if plate.parent == ctx.work:
        ctx.pin(plate.name)
    write_png(candidate, frame)
    info = {"plate": plate.name, "plate_sha256": digest(plate), "typeset": details, "warnings": warnings,
            "candidate_sha256": digest(candidate), "requires_fresh_audit": True}
    save(ctx.work / f"typeset-{number}.json", info)
    return info


def locked_box(label):
    if label["box"] is None:
        raise ValueError("Local edits need a locked label box. Use the full canvas for unboxed labels.")
    return label["box"]


def local_box(label, box):
    a, b, c, d = locked_box(label)
    if not isinstance(box, list) or len(box) != 4 or not all(type(v) is int for v in box):
        raise ValueError("A micro-patch requires four integer pixel coordinates")
    if not (a <= box[0] < box[2] <= c and b <= box[1] < box[3] <= d):
        raise ValueError("The requested patch crosses the locked label boundary")
    return tuple(box)


def micro_patch(ctx, frame, labels, spec):
    from place_type import _open_pixels
    operations = spec.get("operations", []) if isinstance(spec, dict) else spec
    if not isinstance(operations, list) or not operations:
        raise ValueError("Provide a nonempty list of label patch operations")
    for op in operations:
        label = labels[op["id"]]
        box = local_box(label, op["box"])
        tile = frame.crop(box)
        if sum(key in op for key in ("patch", "copy_from", "fill", "text")) != 1:
            raise ValueError("Choose one of patch, copy_from, fill or text per operation")
        if "patch" in op:
            tile = _open_pixels(work_file(ctx, op["patch"]).read_bytes(), tile.size)
        elif "copy_from" in op:
            source = local_box(label, op["copy_from"])
            copied = frame.crop(source)
            if copied.size != tile.size:
                raise ValueError("Texture copy dimensions must match")
            tile = copied
        elif "fill" in op:
            tile = Image.new("RGBA", tile.size, op["fill"])
        else:
            text = op["text"]
            if not text or text not in label["after"]:
                raise ValueError("A replacement glyph must belong to the approved target")
            font_path = ctx.source(op["font"])
            if font_path.suffix.lower() not in (".otf", ".ttf"):
                raise ValueError("Supply an inventoried OpenType or TrueType font")
            font = ImageFont.truetype(str(font_path), size=int(op.get("size", label["size"])))
            pen = ImageDraw.Draw(tile)
            x0, y0, x1, y1 = pen.textbbox((0, 0), text, font=font)
            if x1 - x0 > tile.width or y1 - y0 > tile.height:
                raise ValueError("The glyph exceeds its patch box")
            pen.text((-x0, -y0), text, fill=op.get("color", "black"), font=font)
        frame.paste(tile, box)


def repair(ctx, edition, labels, candidate, options):
    if not options.defects:
        raise ValueError("Provide --defects with the observed label defects")
    data = load(work_file(ctx, options.defects))
    rows = data.get("defects", []) if isinstance(data, dict) else data
    if not isinstance(rows, list) or not rows:
        raise ValueError("At least one observed defect is required")
    lines = [f"# Repair round {options.repair_round} for {edition['product']}", "",
             f"Use the existing edited canvas {candidate.name} with SHA-256 {digest(candidate)}.",
             "Correct only the following defects and keep all other pixels and reviewed lettering intact.",
             "Use the exact target glyphs, preserve units, and clear all erasure ghosts.", ""]
    if edition.get("protected_terms"):
        from lock_phrases import protection_instruction
        lines.append(protection_instruction(edition["protected_terms"], edition["labels"]))
    for index, row in enumerate(rows, 1):
        label = labels[row["id"]]
        issue = row["defect"]
        if not isinstance(issue, str) or not issue.strip():
            raise ValueError("A defect description is required for every repair")
        target = repr(label["after"]) if label["after"] else "erase all remaining strokes"
        location = label["box"] if label["box"] is not None else "the overview"
        lines.append(f"{index}. {label['id']} in {location}. Observed {issue}. Target {target}.")
    lines.extend(["", "Return one full canvas at the source resolution for a fresh pixel audit and new readback."])
    name = f"repair-{options.edition}-round-{options.repair_round}.md"
    atomic(ctx.work / name, ("\n".join(lines) + "\n").encode())
    return name


def execute(options):
    from place_type import _open_pixels
    from survey_art import campaign_from_args, plan_changed, plan_version, run_sequence
    if Image is None:
        raise ValueError("Install Pillow for local canvas operations")
    ctx = campaign_from_args(options)
    ctx.font_index = options.font_index
    if options.grid:
        ctx.sources = snapshot(ctx.raw)
        sources = [name for name in ctx.sources if name.lower().endswith((".png", ".jpg", ".jpeg"))]
        if not 1 <= options.edition <= len(sources):
            raise ValueError("Select a bitmap from the source inventory with --edition")
        return write_grid(ctx, sources[options.edition - 1], options.edition, options.step)
    if plan_changed(ctx, 3, plan_version(ctx)):
        if not run_sequence(options, 2):
            raise ValueError("Review the revised lettering plan before local editing")
    number = options.edition
    edition, size = locked(ctx, number)
    labels = {row["id"]: row for row in edition["labels"]}
    candidate = work_file(ctx, f"candidate-{number}.png")
    if options.clean:
        typeset_clean(ctx, number, edition, size, options.clean, options.font)
        return candidate.name
    frame = read_canvas(ctx, edition, size, candidate, bool(options.micro_patch or options.repair_round))
    if options.repair_round:
        return repair(ctx, edition, labels, candidate, options)
    if options.crop:
        box = locked_box(labels[options.crop])
        index = list(labels).index(options.crop) + 1
        path = work_file(ctx, f"crop-{number}-{index}.png")
        write_png(path, frame.crop(box))
        return path.name
    before = digest(candidate) if candidate.exists() else ctx.sources[edition["source"]]
    if options.composite:
        if not options.patch:
            raise ValueError("A local composite requires --patch with an edited work PNG")
        box = locked_box(labels[options.composite])
        tile = _open_pixels(work_file(ctx, options.patch).read_bytes(), frame.crop(box).size)
        frame.paste(tile, box)
    else:
        micro_patch(ctx, frame, labels, load(work_file(ctx, options.micro_patch)))
    write_png(candidate, frame)
    save(ctx.work / f"patch-{number}.json", {"before_sha256": before, "candidate_sha256": digest(candidate),
                                            "requires_fresh_audit": True})
    return candidate.name


def main():
    from survey_art import add_paths
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--sandbox", default="/")
    add_paths(cli)
    cli.set_defaults(inspect=False, text_only=False, candidate=None)
    cli.add_argument("--edition", type=int, default=1)
    modes = cli.add_mutually_exclusive_group(required=True)
    modes.add_argument("--crop", metavar="LABEL")
    modes.add_argument("--composite", metavar="LABEL")
    modes.add_argument("--micro-patch", metavar="OPERATIONS_JSON")
    modes.add_argument("--repair-round", type=int, choices=(1, 2, 3))
    modes.add_argument("--clean", nargs="?", const=True, metavar="PLATE",
                       help="Typeset the locked labels on a clean work or input image")
    modes.add_argument("--grid", action="store_true", help="Show source pixel coordinates in grid-N.png")
    cli.add_argument("--step", type=int, default=50, help="Coordinate spacing in source pixels")
    cli.add_argument("--font-index", type=int, help="Primary collection face, normally SC index 2 for Noto Sans CJK")
    cli.add_argument("--font", help="Registered font file or installed family for clean-plate typesetting")
    cli.add_argument("--patch", help="Name of an edited crop in work")
    cli.add_argument("--defects", help="Name of the observed defect list in work")
    args = cli.parse_args()
    try:
        print(execute(args))
    except (OSError, TypeError, KeyError, ValueError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
