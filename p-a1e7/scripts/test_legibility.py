import sys; sys.dont_write_bytecode = True

import argparse
import contextlib
import io
import math
import re
import statistics
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime
from itertools import combinations
from read_series import atomic, digest, intake as reread, load, run_stage, save


def insist(valid, why):
    if not valid:
        raise ValueError(why)


def near(a, b):
    return math.isclose(a, b, rel_tol=1e-11, abs_tol=2e-5)


def rgb(code):
    return tuple(int(code[i:i + 2], 16) / 255 for i in (1, 3, 5))


def linear(ch):
    return ch / 12.92 if ch <= .04045 else ((ch + .055) / 1.055) ** 2.4


def light(channels):
    return sum(w * linear(x) for w, x in zip((.2126, .7152, .0722), channels))


def attr(element, key):
    rules = dict(item.strip().split(":", 1) for item in element.get("style", "").split(";") if ":" in item)
    return rules.get(key, element.get(key, "")).strip().lower()


def vision_checks(styles, silhouettes, textures):
    """Check simulated red-green color confusion in linear RGB and inspect redundant shape encodings."""
    channels = {style["series"]: rgb(style["color"]) for style in styles}
    shades = {name: light(values) for name, values in channels.items()}
    gray_risks = [[a, b] for a, b in combinations(channels, 2) if abs(shades[a] - shades[b]) < .10]
    unique = len(set(silhouettes.values())) == len(styles)
    insist(unique, "Multiple series use the same vector marker")
    if textures:
        insist(len(set(textures.values())) == len(styles), "Repeated bar hatch")
    matrices = {
        "protanopia": ((.152286, 1.052583, -.204868), (.114503, .786281, .099216),
                       (-.003882, -.048116, 1.051998)),
        "deuteranopia": ((.367322, .860646, -.227968), (.280085, .672501, .047413),
                         (-.011820, .042940, .968881))}
    vision = {}
    for name, matrix in matrices.items():
        converted = {}
        for label, color in channels.items():
            converted[label] = [max(0., min(1., sum(a * linear(b) for a, b in zip(row, color))))
                                for row in matrix]
        close_pairs = [[a, b] for a, b in combinations(converted, 2)
                       if math.dist(converted[a], converted[b]) < .15]
        vision[name] = {"simulated_linear_rgb": converted, "near_pairs": close_pairs}
    return {"luminance": shades, "near_pairs": gray_risks, "distinct_shapes": unique,
            "distinct_hatches": True if textures else None}, vision


def remeasure(intake, plan):
    buckets = defaultdict(list)
    for row in intake["records"]:
        buckets[row["series"], row["x"]].append(row["value"])
    insist(len(intake["records"]) == plan["n"] and len(buckets) == len(plan["cells"]), "Sample or group count mismatch")
    spec = intake["spec"]
    insist(all(spec[k] == plan[k] for k in ("title", "unit", "error_kind", "x_label", "y_label", "structure")),
           "The plot plan differs from its input profile")
    for cell in plan["cells"]:
        xs = buckets.pop((cell["series"], cell["x"]))
        n = len(xs)
        insist(xs == cell["values"] and n == cell["n"], "Raw observations differ from plotted cells")
        center = statistics.mean(xs)
        insist(math.isclose(center, cell["mean"], rel_tol=1e-13, abs_tol=1e-14), "Mean mismatch")
        if n == 1:
            insist(cell["error"] is None, "A singleton has no estimable error bar")
            continue
        sd = math.sqrt(math.fsum((x - center) ** 2 for x in xs) / (n - 1))
        radius = sd if plan["error_kind"] == "SD" else sd / math.sqrt(n)
        if plan["error_kind"] == "95% CI":
            try:
                from scipy.special import stdtrit
            except ImportError:
                from choose_marks import student_limit
                radius *= student_limit(n - 1)
            else:
                radius *= float(stdtrit(n - 1, .975))
        insist(math.isclose(radius, cell["error"], rel_tol=1e-10, abs_tol=1e-13), "Error half-width mismatch")
    insist(not buckets, "An observation group is absent")


def words(element):
    return ["".join(t.itertext()).strip() for t in element.findall(".//{*}text")]


def polyline(group):
    path = group.find(".//{*}path")
    insist(path is not None, "Missing rendered path " + group.get("id", ""))
    commands = path.get("d", "")
    insist(not re.search(r"[A-DF-KN-Yac-df-y]", commands), "Unknown path command")
    values = [float(v) for v in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[Ee][-+]?\d+)?", commands)]
    return list(zip(values[::2], values[1::2]))


def read_vector(path, plan, rendered):
    from draw_panels import svg_layout
    root = ET.parse(path).getroot()
    insist(root.tag.endswith("}svg") and not root.findall(".//{*}image"), "SVG contains raster content")
    insist(svg_layout(root) == rendered["svg_text_layout"], "SVG text geometry or font differs from the measured layout")
    nodes = [e for e in root.iter() if e.get("id")]
    by_id = {e.get("id"): e for e in nodes}
    insist(len(by_id) == len(nodes), "Duplicate SVG element ID")
    expected = {"chart-title": plan["title"], "axis-x": plan["x_label"], "axis-y": plan["y_label"],
                "sample-count": f"N = {plan['n']}", "error-label": rendered["error_label"]}
    insist(plan["error_kind"] in expected["error-label"], "The error label lacks a definition")
    for key, text in expected.items():
        insist(key in by_id and words(by_id[key]) == [text], f"Figure text mismatch for {key}")
    if plan["unit"]:
        insist(plan["unit"] in expected["axis-y"], "The vertical axis omits the selected unit")
    contrast = []
    for node in root.findall(".//{*}text"):
        ink = attr(node, "fill") or "#000000"
        insist(re.fullmatch("#[0-9a-f]{6}", ink), "Unreadable vector text color")
        contrast.append(1.05 / (.05 + light(rgb(ink))))
    insist(contrast and min(contrast) >= 3, "Insufficient text contrast on white")
    if len(plan["styles"]) > 1:
        insist(words(by_id["series-key"]) == [s["series"] for s in plan["styles"]], "Series legend differs from the records")
    if plan["chart"] in {"points", "bar", "distribution"}:
        insist(words(by_id["matplotlib.axis_1"])[:-1] == plan["levels"], "Incorrect category order")
    lo, hi = rendered["y_limits"]
    frame = polyline(by_id["patch_2"])
    top, bottom = min(y for _, y in frame), max(y for _, y in frame)
    left, right = min(x for x, _ in frame), max(x for x, _ in frame)
    x_min, x_max = rendered["x_limits"]
    insist(hi > lo and near(top, rendered["plot_top"]) and near(bottom, rendered["plot_bottom"]),
           "Frame limits differ from the rendered geometry")

    def place(value):
        return bottom - (value - lo) / (hi - lo) * (bottom - top)

    labels = {name: pos for pos, name in enumerate(plan["levels"])}
    lanes = {style["series"]: pos for pos, style in enumerate(plan["styles"])}

    def horizontal(cell):
        if plan["chart"] == "line":
            instant = datetime.fromisoformat(cell["x"].replace("Z", "+00:00"))
            start = datetime.fromisoformat(plan["levels"][0].replace("Z", "+00:00"))
            number = (instant - start).total_seconds() / 86400
        elif plan["chart"] == "scatter":
            number = float(cell["x"])
        else:
            position = (lanes[cell["series"]] + .5) / len(lanes) - .5
            number = labels[cell["x"]] + .78 * position
        return left + (number - x_min) / (x_max - x_min) * (right - left)

    bar = plan["chart"] == "bar"
    if bar:
        baseline = polyline(by_id["zero-line"])
        insist(lo <= 0 <= hi and plan["baseline"] == 0 and near(rendered["zero_pixel_y"], place(0))
               and len(baseline) == 2 and all(near(y, place(0)) for _, y in baseline), "Bar baseline shifted away from zero")
    palette = {s["series"]: s["color"].lower() for s in plan["styles"]}
    shapes, textures = {}, {}
    insist(len([gid for gid in by_id if re.fullmatch("cell-[0-9]+", gid)]) == len(plan["cells"]),
           "Plotted cell count mismatch")
    for index, cell in enumerate(plan["cells"]):
        series = cell["series"]
        group = by_id[("estimate-" if bar else "cell-") + str(index)]
        points = group.findall(".//{*}use")
        insist(len(points) == 1, "Incorrect mean marker count")
        dot = points[0]
        x, y = float(dot.get("x")), float(dot.get("y"))
        insist(near(x, horizontal(cell)), "Mean position conflicts with its data role")
        insist(near(y, place(cell["mean"])) and attr(dot, "fill") == palette[series], "Incorrect mean position or color")
        ref = dot.get("{http://www.w3.org/1999/xlink}href", dot.get("href", ""))
        shape = by_id[ref.lstrip("#")].get("d")
        insist(shape and shapes.setdefault(series, shape) == shape, "Inconsistent marker within one series")
        if bar:
            column = by_id[f"cell-{index}"]
            coords = polyline(column)
            insist(len(coords) == 4 and all(near(y0, place(0)) for _, y0 in coords[:2])
                   and all(near(y1, y) for _, y1 in coords[2:]) and near((coords[0][0] + coords[1][0]) / 2, x),
                   "Incorrect bar height, baseline or mean position")
            ref = re.fullmatch(r"url\(#([^)]+)\)", attr(column.find(".//{*}path"), "fill"))
            insist(ref, "Missing bar hatch")
            pattern = by_id[ref[1]]
            texture = pattern.find(".//{*}path").get("d")
            insist(attr(pattern.find(".//{*}rect"), "fill") == palette[series] and texture
                   and textures.setdefault(series, texture) == texture, "Hatch or palette differs from the series plan")
        error_id = f"error-{index}"
        if cell["error"] is None:
            insist(error_id not in by_id, "A singleton has a fabricated error bar")
        else:
            ends = polyline(by_id[error_id])
            targets = [place(cell["mean"] - cell["error"]), place(cell["mean"] + cell["error"])]
            insist(len(ends) == 2 and all(near(a, x) and near(b, target)
                                           for (a, b), target in zip(ends, targets)), "Incorrect error endpoints or horizontal position")
            observations = by_id[f"observations-{index}"].findall(".//{*}use")
            insist(len(observations) == cell["n"] and all(near(float(item.get("y")), place(v))
                   for item, v in zip(observations, cell["values"])), "Raw observation count or vertical location changed")
        if plan["chart"] == "distribution":
            insist((f"box-{index}" in by_id) == (cell["n"] >= 5), "The cell has too few observations for a box")
            if cell["n"] >= 5:
                raw = cell["values"]
                q1, middle, q3 = statistics.quantiles(raw, n=4, method="inclusive")
                reach = 1.5 * (q3 - q1)
                low = min(v for v in raw if v >= q1 - reach)
                high = max(v for v in raw if v <= q3 + reach)
                box = polyline(by_id[f"box-{index}"])
                insist(len(box) >= 4 and near(min(v for _, v in box), place(q3))
                       and near(max(v for _, v in box), place(q1))
                       and near(min(u for u, _ in box) + max(u for u, _ in box), 2 * x), "Incorrect box position or quartiles")
                midline = polyline(by_id[f"median-{index}"])
                insist(len(midline) == 2 and all(near(v, place(middle)) for _, v in midline), "Incorrect median line")
                for side, bounds in enumerate(((q1, min(low, q1)), (q3, max(high, q3)))):
                    whisker = polyline(by_id[f"whisker-{index}-{side}"])
                    insist(len(whisker) == 2 and all(near(u, x) and near(v, place(target))
                           for (u, v), target in zip(whisker, bounds)), "Incorrect whisker coordinates")
    gray, vision = vision_checks(plan["styles"], shapes, textures)
    return {"grayscale": gray, "color_vision": vision, "text_verified": True,
            "min_text_contrast": min(contrast), "baseline_verified": True if bar else None,
            "cells_checked": len(plan["cells"])}


def check_text_extents(rendered):
    """Use measured typographic bounds in points with less than one point of whitespace overlap."""
    width, height = rendered["canvas_pt"]
    labels = rendered["text_boxes"]
    insist(len(labels) >= 5, "Missing text layout measurements")
    for item in labels:
        x0, y0, x1, y1 = item["bounds"]
        insist(0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height, "Text outside canvas " + item["text"])
    for a, b in combinations(labels, 2):
        x, y, r, d = a["bounds"]
        u, v, s, t = b["bounds"]
        insist(min(r, s) - max(x, u) <= 1 or min(d, t) - max(y, v) <= 1,
               "Overlapping text " + a["text"] + " / " + b["text"])
    return {"labels_checked": len(labels), "overlap_pairs": 0, "tolerance_pt": 1}


def ink_margins(gray):
    bounds = gray.point([255] * 240 + [0] * 16).getbbox()
    insist(bounds, "Blank rendering")
    x0, y0, x1, y1 = bounds
    margins = [x0, y0, gray.width - x1, gray.height - y1]
    return margins


def rasterize_svg(path):
    try:
        import resvg_py
        from PIL import Image
    except ImportError:
        return {"method": "geometry", "limitation": "resvg_py unavailable. SVG geometry and PNG border checks were used"}
    data = resvg_py.svg_to_bytes(svg_string=path.read_text(encoding="utf-8"), dpi=144., background="white")
    with Image.open(io.BytesIO(data)) as image:
        return {"method": "render", "render_dpi": 144, "margins_px": ink_margins(image.convert("L"))}


def verify_pdf(path, plan, rendered):
    data = path.read_bytes()
    insist(data.startswith(b"%PDF-") and data.rstrip().endswith(b"%%EOF")
           and b"/Subtype /Image" not in data and b"/FontFile2" in data,
           "Incomplete PDF, missing embedded font or raster substitution")
    try:
        with contextlib.redirect_stdout(sys.stderr):
            import pymupdf
        from PIL import Image
    except ImportError:
        return {"method": "structure", "limitation": "PyMuPDF unavailable. PDF structure and PNG border checks were used"}
    with pymupdf.open(path) as doc:
        insist(len(doc) == 1, "PDF page count mismatch")
        page = doc[0]
        size = [page.rect.width, page.rect.height]
        insist(all(abs(a - b) < .5 for a, b in zip(size, rendered["canvas_pt"])), "PDF physical dimensions differ")
        paths = len(page.get_drawings())
        insist(paths and not page.get_images(), "The PDF lost its vector content")
        text = "".join(page.get_text().split())
        insist(re.search(r"N=" + str(plan["n"]) + r"(?![0-9])", text), "PDF sample count mismatch")
        for token in (rendered["error_label"], plan["title"], plan["y_label"]):
            insist("".join(token.split()) in text, "PDF sample count, unit or error label differs " + token)
        bitmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csGRAY, alpha=False)
        gray = Image.frombytes("L", (bitmap.width, bitmap.height), bitmap.samples)
        return {"method": "render", "paths": paths, "render_dpi": 144, "margins_px": ink_margins(gray)}


def verify_png(path, rendered):
    try:
        from PIL import Image
    except ImportError as error:
        raise RuntimeError("Pillow is required to verify PNG pixels") from error
    with Image.open(path) as image:
        insist(image.format == "PNG", "Unexpected bitmap format")
        image.verify()
    with Image.open(path) as image:
        dpi = min(image.info.get("dpi", (0, 0)))
        insist(dpi >= 299.99 and abs(dpi - rendered["dpi"]) < .1, "PNG resolution is too low")
        dimensions = list(image.size)
        insist(all(abs(d * 72 / dpi - points) < .5 for d, points in zip(dimensions, rendered["canvas_pt"])),
               "Raster dimensions differ from the vector canvas")
        gray = image.convert("L")
        margins = ink_margins(gray)
        insist(digest(path) == rendered["png_sha256"], "PNG changed after rendering. Check the border and marks")
        histogram = gray.histogram()
        dark = sum(histogram[:180])
        insist(dark > 100 and histogram[-1] > 100, "Missing grayscale foreground or background")
    return {"pixels": dimensions, "dpi": dpi, "dark_pixels": dark, "margins_px": margins}


def accessibility(ctx, previous):
    """Recompute cell statistics and inspect marks, contrast, labels and rendered geometry."""
    intake, plan = ctx.prior(1), ctx.prior(2)
    insist(load(ctx.work / "encoding.json") == plan and load(ctx.work / "rendered.json") == previous,
           "Render record differs from its gate")
    insist(plan["chart"] == previous["chart"] and previous["cell_count"] == len(plan["cells"]), "Chart type or observation count changed")
    insist(reread(ctx, {}) == intake, "Inclusions or exclusions differ on independent reading")
    remeasure(intake, plan)
    vector = read_vector(ctx.work / "figure.svg", plan, previous)
    raster = verify_png(ctx.work / "figure.png", previous)
    pdf = verify_pdf(ctx.work / "figure.pdf", plan, previous)
    audit = {**vector, **raster, "passed": True, "numeric_verified": True, "pdf": pdf,
             "typography": check_text_extents(previous), "svg_render": rasterize_svg(ctx.work / "figure.svg"),
             "sample_account": {"n": len(intake["records"]), "excluded": len(intake["excluded"]),
                                "error_kind": plan["error_kind"],
                                "groups": [{k: c[k] for k in ("series", "x", "n", "error")} for c in plan["cells"]]},
             "file_hashes": {name: digest(ctx.work / name) for name in ("figure.svg", "figure.pdf", "figure.png")}}
    warnings = list(intake["warnings"])
    if len(previous["fonts"]) > 1 or previous["fonts"][0] != "DejaVu Sans":
        warnings.append("Font fallback used for label coverage — " + ", ".join(previous["fonts"]))
    if vector["min_text_contrast"] < 4.5:
        warnings.append("Some labels fall below the preferred 4.5:1 contrast ratio.")
    for name, part in (("PNG", raster), ("PDF", pdf), ("SVG", audit["svg_render"])):
        if part.get("limitation"):
            warnings.append(part["limitation"])
        if part.get("margins_px") and min(part["margins_px"]) < 2:
            warnings.append(name + " ink is within two pixels of the border. Review at print size.")
    audit["warnings"] = warnings
    save(ctx.work / "accessibility.json", audit)
    ctx.pin("accessibility.json")
    return audit


SHAPES = {"o": "circle", "s": "square", "^": "upward triangle", "v": "downward triangle", "D": "diamond",
          "P": "plus", "X": "cross", "<": "left triangle"}
HATCH = {"//": "forward diagonal", "\\\\": "backward diagonal", "xx": "diagonal crosshatch", "..": "dots", "++": "grid",
         "oo": "open circles", "--": "horizontal lines", "||": "vertical lines"}


def clean(text):
    return str(text).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def describe_chart(plan, intake):
    chart, spec = plan["chart"], intake["spec"]
    axis = {"line": "Positions preserve sampling intervals. Lines connect series means at observed times. Missing cells are left empty.",
            "scatter": "Positions preserve the numeric sampling scale. The points show association without a fitted trend or causal interpretation.",
            "bar": "Bars show means from a zero baseline. Textures identify series and points show measurements.",
            "points": "Categories follow first observation order. Horizontal offsets separate observations and do not represent a measured difference.",
            "distribution": "Each group retains its observations. Groups of at least five have boxes spanning the interquartile range. "
                            "The median is marked inside each box. Whiskers extend to the outermost observations within 1.5 interquartile ranges of the box."}[chart]
    grouped = clean(spec["series"]) if spec.get("series") else "All observations"
    individuals = "Open markers show individual observations. Filled markers show means and also represent the sole reading of a singleton."
    if plan["singletons"] == len(plan["cells"]):
        individuals = "Each position has one reading, shown with a filled marker."
    unit = clean(plan["unit"]) or "undeclared in source"
    lines = ["# " + clean(plan["title"]), "",
             f"Measurements come from the {clean(spec['value'])} column of {clean(plan['sheet'])}. "
             f"The horizontal axis shows {clean(plan['x_label'])}. The vertical axis shows {clean(plan['y_label'])} in {unit}. "
             + (f"Series are grouped by {grouped}." if spec.get("series") else "All observations form one series.")
             + f" Included observations N = {plan['n']}.", "", axis + " " + individuals, "",
             f"Error bars show {plan['error_kind']}, {plan['error_definition']}. "
             "Each cell contains valid observations for one series at one coordinate. Its sample size is n."]
    if plan["singletons"]:
        lines.append(f"There are {plan['singletons']} singleton cells. Their dispersion is undefined and no error bars are drawn.")
    if plan["error_kind"] == "95% CI":
        lines.append("Intervals describe uncertainty in means. Interpretation assumes independent sampling and appropriate distributional conditions.")
    lines += ["", "## Legend and sample counts", ""]
    for style in plan["styles"]:
        label = clean(style["series"])
        detail = SHAPES[style["marker"]]
        if chart == "bar":
            detail += " marker with " + HATCH[style["hatch"]] + " fill"
        lines.append(f"- {label} uses a {detail} in {style['color']}.")
    method = {"SD": "one sample standard deviation (denominator n−1)",
              "SEM": "one standard error of the mean (sample SD divided by √n)",
              "95% CI": "the two-sided 95% Student t confidence interval for the mean (n−1 degrees of freedom)"
              }[plan["error_kind"]]
    meaning = {"line": "Lines join means at their actual sampling times.",
               "scatter": "Points use the original numeric spacing. No trend was fitted.",
               "bar": "Patterned bars start at zero and show group means.",
               "points": "Horizontal offsets separate observations in each category.",
               "distribution": "Boxes show quartiles and the median for n ≥ 5. Whiskers extend to the "
                               "furthest observations within 1.5 interquartile ranges."}[chart]
    lines += ["", "## English caption", "",
              f"{clean(plan['y_label'])} by {clean(plan['x_label'])} "
              f"({clean(plan['unit']) or 'unit not specified'}). {meaning} "
              f"Filled markers indicate means, including single observations. "
              f"N = {plan['n']} included observations, with {len(intake['excluded'])} records excluded. "
              f"Each n counts observations at one x value in one series. "
              f"Error bars show {method} ({plan['error_kind']}). "
              f"No interval is drawn for the {plan['singletons']} singleton groups. "
              "Repeated visits to a site may be correlated.", "",
              "| Series | x | n | Mean | Half-width |", "|---|---|---:|---:|---:|"]
    for entry in plan["cells"]:
        half = format(entry["error"], ".10g") if entry["error"] is not None else "Not estimable"
        lines.append(f"| {clean(entry['series'])} | {clean(entry['x'])} | {entry['n']} | {entry['mean']:.10g} | {half} |")
    lines += ["", f"Quality, missingness, numeric, grouping and unit checks excluded {len(intake['excluded'])} records. "
              f"The input contains {len(intake['duplicates'])} exact repeat rows. Repetition alone did not remove them. "
              "Repeated observations at a station may be correlated."]
    return "\n".join(lines) + "\n"


def publish(ctx, previous):
    """Build a caption from validated cells and check all artifact digests before publication."""
    intake, plan = ctx.prior(1), ctx.prior(2)
    if not previous["passed"] or load(ctx.work / "accessibility.json") != previous:
        raise ValueError("Missing independent figure audit")
    if sum(c["n"] for c in plan["cells"]) != len(intake["records"]):
        raise ValueError("Caption count differs from source profile")
    caption = describe_chart(plan, intake)
    files = ["figure.svg", "figure.pdf", "figure.png", "encoding.json", "accessibility.json"]
    for name in files:
        atomic(ctx.out / name, (ctx.work / name).read_bytes())
        if digest(ctx.out / name) != ctx.pins[name]:
            raise ValueError("Incomplete figure or evidence file " + name)
    atomic(ctx.out / "caption.md", caption.encode())
    if (ctx.out / "caption.md").read_bytes() != caption.encode():
        raise ValueError("Caption text changed during delivery")
    files.append("caption.md")
    return {"n": plan["n"], "plan": plan, "audit": previous, "warnings": previous["warnings"], "caption": "caption.md",
            "svg": "figure.svg", "pdf": "figure.pdf", "png": "figure.png", "artifacts": files,
            "published_sha256": {name: digest(ctx.out / name) for name in files},
            "change_record": {"duplicate_lines_retained_by_policy": intake["duplicates"],
                              "excluded": intake["excluded"]}, "spec": intake["spec"]}


def main():
    parser = argparse.ArgumentParser(description="Verify stage four and publish against its receipt in stage five.")
    from read_series import add_paths, path_arguments
    add_paths(parser)
    parser.add_argument("--sandbox", default="/", help="Sandbox root containing input and app")
    parser.add_argument("--stage", type=int, choices=(4, 5), help="Run only the selected stage with full prerequisite checks")
    parser.add_argument("--finalize-values", type=str, help="Computed top-level contract values in JSON")
    options = parser.parse_args()
    arguments = path_arguments(options)
    if options.stage in (None, 4):
        run_stage(4, accessibility, arguments)
    if options.stage in (None, 5):
        if options.finalize_values:
            arguments.extend(["--finalize-values", options.finalize_values])
        run_stage(5, publish, arguments)


if __name__ == "__main__":
    main()
