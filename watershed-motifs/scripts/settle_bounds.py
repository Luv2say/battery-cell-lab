import sys; sys.dont_write_bytecode = True

import argparse
import math
import re
import xml.etree.ElementTree as ET
from catalog_symbols import (
    FROZEN,
    atomic,
    digest,
    extent,
    fingerprint,
    inspect_art,
    local,
    paint,
    read_svg,
    requested_files,
    run_stage,
    save,
    visible,
    write_svg,
)
from copy import deepcopy
from io import BytesIO
from tune_roles import sync_arrows


try:
    from PIL import Image
    import resvg_py
except ImportError:
    Image = resvg_py = None


DRAWN = {"text", "use", "path", "line", "rect", "circle", "ellipse", "polyline",
         "polygon", "image"}


def ancestors(node, parents):
    while node in parents:
        node = parents[node]
        yield node


def hidden(node):
    return (paint(node, "display") == "none" or paint(node, "visibility") in ("hidden", "collapse")
            or paint(node, "opacity") in ("0", "0.0", "0%"))


def isolated_box(root, index, width, height, margin):
    """Render one object on an extended viewport, retaining defs and inherited attributes."""
    layer = deepcopy(root)
    parents = {child: node for node in layer.iter() for child in node}
    objects = list(visible(layer))
    for j, node in enumerate(objects):
        if j != index and local(node) in DRAWN:
            parents[node].remove(node)
    # The original viewport stays intact so e.g. width="100%" still spans the panel.
    layer.set("width", str(width))
    layer.set("height", str(height))
    layer.set("overflow", "visible")
    if layer.get("style"):
        layer.set("style", layer.get("style").rstrip(";") + ";overflow:visible")
    layer.set("x", "0")
    layer.set("y", "0")
    expanded = ET.Element(root.tag)
    if "}" not in root.tag:
        expanded.set("xmlns", "http://www.w3.org/2000/svg")
    w, h = math.ceil(width) + margin * 2, math.ceil(height) + margin * 2
    expanded.attrib.update(width=str(w), height=str(h), viewBox=f"{-margin} {-margin} {w} {h}")
    expanded.append(layer)
    image = resvg_py.svg_to_bytes(svg_string=ET.tostring(expanded, encoding="unicode"),
                                  log_information=False)
    with Image.open(BytesIO(image)) as frame:
        rgba = frame.convert("RGBA")
        bounds = rgba.getchannel("A").getbbox()
    return [x - margin for x in bounds] if bounds else None


def outside(box, width, height):
    return box[0] < 0 or box[1] < 0 or box[2] > width or box[3] > height


def intersects(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def proposed(box, barriers, width, height, limit):
    """Search nearest feasible edge alignments within the requested Euclidean radius."""
    if not outside(box, width, height) and not any(intersects(box, b) for b in barriers):
        return 0, 0, box
    if not limit:
        return None
    left, top, right, bottom = box
    xs = {0, -left, math.floor(width) - right}
    ys = {0, -top, math.floor(height) - bottom}
    for a, b, c, d in barriers:
        xs.update((a - right - 1, c - left + 1))
        ys.update((b - bottom - 1, d - top + 1))
    candidates = sorted((dx * dx + dy * dy, abs(dx), abs(dy), dx, dy)
                        for dx in xs if abs(dx) <= limit for dy in ys
                        if dx * dx + dy * dy <= limit * limit)
    for _, _, _, dx, dy in candidates:
        new = [left + dx, top + dy, right + dx, bottom + dy]
        if not outside(new, width, height) and not any(intersects(new, other) for other in barriers):
            return dx, dy, new
    return None


def arrange(root, limit):
    width, height = extent(root)
    margin = max(64, math.ceil(limit) + 8)
    parents = {child: node for node in root.iter() for child in node}
    targets, issues, boxes, moves = {}, [], [], []
    for i, node in enumerate(visible(root)):
        if node.get("data-background") == "true":
            continue
        if local(node) not in DRAWN or hidden(node) or any(hidden(p) for p in ancestors(node, parents)):
            continue
        if local(node) == "text" and not "".join(node.itertext()).strip():
            continue
        targets[i] = node
    if not targets:
        raise ValueError("No visible elements to audit")
    pixels = (math.ceil(width) + 2 * margin) * (math.ceil(height) + 2 * margin)
    if pixels > 24000000 or pixels * len(targets) > 360000000 or len(targets) > 500:
        return [], {"width": width, "height": height, "mode": "structure", "boxes": [], "issues": [],
                    "warning": "Canvas too large for individual object rendering. Vector checks only"}
    for index, node in targets.items():
        box = isolated_box(root, index, width, height, margin)
        rec = {"index": index, "id": node.get("id"), "kind": local(node), "bbox": box}
        if not box:
            issues.append(dict(rec, issue="no-visible-ink"))
            continue
        boxes.append(rec)
    # Markers and paths can meet their nodes by design. Only labels may move.
    occupied = [x for x in boxes if x["kind"] == "use"]
    labels = [x for x in boxes if x["kind"] == "text"]
    locked = {r["index"] for r in labels
              if any(paint(p, "transform") for p in ancestors(targets[r["index"]], parents))}
    for rec in sorted(labels, key=lambda x: x["index"] not in locked):
        index, old = rec["index"], rec["bbox"]
        choice = proposed(old, [x["bbox"] for x in occupied], width, height,
                          0 if index in locked else limit)
        if choice and choice[:2] != (0, 0):
            dx, dy, predicted = choice
            node = targets[index]
            node.set("transform", (f"translate({dx} {dy}) " + node.get("transform", "")).rstrip())
            actual = isolated_box(root, index, width, height, margin)
            if not actual or actual != predicted:
                issues.append(dict(rec, issue="movement-not-reproducible", predicted=predicted, actual=actual))
            else:
                rec["bbox"] = actual
                moves.append({"id": rec["id"], "index": index, "dx": dx, "dy": dy,
                              "before": old, "after": actual})
        occupied.append(rec)
    for item in boxes:
        if outside(item["bbox"], width, height):
            x, y, right, bottom = item["bbox"]
            extra = max(-x, -y, right - width, bottom - height)
            issues.append(dict(item, issue="outside-canvas", soft=extra <= 2))
    for idx, item in enumerate(occupied):
        for other in occupied[:idx]:
            if intersects(item["bbox"], other["bbox"]):
                a, b = item["bbox"], other["bbox"]
                depth = min(min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1]))
                issues.append(dict(item, issue="overlap", other_index=other["index"],
                                   other_id=other["id"], soft=depth <= 2))
    return moves, {"width": width, "height": height, "boxes": boxes, "issues": issues}


def settle(ctx, prior):
    """Measure each object on a padded canvas and adjust only movable labels."""
    limit = ctx.prior(1)["plan"]["max_shift"]
    if type(limit) not in (int, float) or not math.isfinite(limit) or limit < 0:
        raise ValueError("The movement limit must be a finite nonnegative pixel distance")
    fitted, problems, warnings = [], [], []
    for seq, item in enumerate(prior["items"], 1):
        root = read_svg(ctx.work / item["file"])
        if Image is None or resvg_py is None:
            if not any(local(n) in DRAWN and not hidden(n) and n.get("data-background") != "true"
                       for n in visible(root)):
                raise ValueError("No visible graphic elements")
            moves, geometry = [], {"mode": "structure", "issues": [], "boxes": [],
                                   "warning": "Optional renderer unavailable. Vector structure checked without measuring text bounds"}
        else:
            moves, geometry = arrange(root, limit)
            geometry.setdefault("mode", "rendered")
        if "warning" in geometry:
            warnings.append({"product": item["product"], "reason": geometry["warning"]})
        for warning in (i for i in geometry["issues"] if i.get("soft")):
            warnings.append({"product": item["product"], "reason": "Small geometry deviation " + warning["issue"],
                             "object": warning})
        if any(not issue.get("soft") for issue in geometry["issues"]):
            problems.append({"source": item["source"], "moves": moves, "geometry": geometry})
            continue
        name = f"fit-{seq}.svg"
        write_svg(ctx, root, name)
        fitted.append(dict(item, file=name, moves=moves, geometry=geometry))
    save(ctx.work / "geometry-issues.json", {"problems": problems})
    ctx.pin("geometry-issues.json")
    if problems:
        raise ValueError("Unresolved clipping, collisions or illegible elements. Review geometry-issues.json")
    return {"items": fitted, "moves": sum(len(x["moves"]) for x in fitted), "warnings": warnings}


def normalized(text, terms):
    """Independently scan original text for word boundaries and longest matches."""
    def latin(c):
        return c.isascii() and (c.isalnum() or c == "_")
    words = sorted(set(terms).union(terms.values()), key=len, reverse=True)
    pos, substitutions = 0, 0
    output = []
    while pos < len(text):
        for word in words:
            end = pos + len(word)
            if not text.startswith(word, pos):
                continue
            if pos and latin(text[pos - 1]) and latin(word[0]):
                continue
            if end < len(text) and latin(text[end]) and latin(word[-1]):
                continue
            replacement = terms.get(word, word)
            output.append(replacement)
            substitutions += int(word != replacement)
            pos = end
            break
        else:
            output.append(text[pos])
            pos += 1
    return "".join(output), substitutions


def fixed_attributes(node, allowed):
    result = dict(node.attrib)
    entries = result.pop("style", "").split(";")
    for key in allowed:
        result.pop(key, None)
    for item in entries:
        key, sep, value = item.partition(":")
        if not sep and item.strip():
            raise ValueError("Cannot verify inline style")
        key = key.strip().lower()
        if sep and (key not in allowed or key == "transform"):
            result["style/" + key] = value.strip()
    return result


def verify_move(a, b, row, limit):
    before = a.get("transform", "").strip()
    after = b.get("transform", "").strip()
    if not row:
        if before != after:
            raise ValueError("Unregistered movement")
        return
    shift = re.fullmatch(r"translate\(\s*([+-]?[\d.]+)[ ,]+([+-]?[\d.]+)\s*\)\s*(.*)", after)
    if not shift or local(a) != "text" or shift[3].strip() != before:
        raise ValueError("Only registered label translations are allowed")
    vector = float(shift[1]), float(shift[2])
    if (vector != (row["dx"], row["dy"]) or math.hypot(*vector) > limit
            or not all(math.isfinite(x) for x in vector)):
        raise ValueError("Label displacement exceeds its budget")


def compare_art(source, candidate, item, plan):
    old, new = inspect_art(source), inspect_art(candidate)
    if old != new:
        raise ValueError("Node, symbol, canvas or edge semantics changed")
    if sync_arrows(source, plan) != item["marker_styles"]:
        raise ValueError("Marker style disagrees with the original edge role")
    moves = {m["index"]: m for m in item["moves"]}
    styles = {s["index"]: s for s in item["styles"]}
    if len(moves) != len(item["moves"]) or len(styles) != len(item["styles"]):
        raise ValueError("Duplicate style or placement record")
    indices = {node: i for i, node in enumerate(visible(source))}
    count = 0

    def visit(a, b, in_text=False):
        nonlocal count
        tag = local(a)
        if a.tag != b.tag or len(a) != len(b):
            raise ValueError("Original layer structure changed")
        if not in_text and a.tail != b.tail:
            raise ValueError("A non-label tail changed")
        if tag in FROZEN:
            if fingerprint(a) != fingerprint(b):
                raise ValueError("A protected graphic definition changed")
            return
        idx = indices[a]
        style = styles.pop(idx, {})
        props = style.get("properties", {})
        allowed_keys = {"fill", "stroke", "font-size", "font-family", "stroke-width",
                        "fill-opacity", "stroke-opacity", "rx", "ry"}
        if not set(props) <= allowed_keys or (tag == "use" and props):
            raise ValueError("Style edit outside the permitted attributes")
        for key, value in props.items():
            actual = paint(b, key)
            if key == "font-size":
                if float(actual.removesuffix("px")) != plan["font_size"]:
                    raise ValueError("Body font size differs from the plan")
            elif actual != value:
                raise ValueError("Style ledger differs from the figure")
            if key in ("stroke", "fill"):
                target = plan["node_fill"] if style["role"] == "geometry" else plan["palette"][style["role"]]
                if actual != target:
                    raise ValueError("Incorrect color role")
            if key in ("rx", "ry") and (tag != "rect" or actual != format(plan[key], "g")):
                raise ValueError("Incorrect node corner radius")
            if key == "stroke-width" and actual != format(plan["stroke_width"], "g"):
                raise ValueError("Stroke width differs from the series")
            if key == "font-family" and actual != plan["font_family"]:
                raise ValueError("Font differs from the series")
        allowed = set(props) | {"transform"}
        if fixed_attributes(a, allowed) != fixed_attributes(b, allowed):
            raise ValueError("Unapproved attribute change may affect topology or markers")
        verify_move(a, b, moves.pop(idx, None), plan["max_shift"])
        if tag == "text":
            original = "".join(a.itertext())
            expected, hits = normalized(original, plan["terms"])
            if expected != "".join(b.itertext()):
                raise ValueError("Missing, cascaded or extra text in final term check")
            count += hits
        elif not in_text and a.text != b.text:
            raise ValueError("Non-label content changed")
        for child, other in zip(a, b):
            visit(child, other, in_text or tag == "text")

    visit(source, candidate)
    if moves or styles or count != item["replacement_count"] or any(not i.get("soft") for i in item["geometry"]["issues"]):
        raise ValueError("The figure and audit ledger disagree")
    return {"node_count": old["node_count"], "arrow_count": len(old["arrows"]),
            "symbols": old["symbols"], "replacement_count": count, "moves": item["moves"]}


def write_evidence(ctx, base, summaries, items, warnings, totals):
    """Build the detail table, exclusion list and narrative from verified objects."""
    import csv
    import io
    from network_design import STYLE_FIELDS
    plan = base["plan"]
    names = ["style.json", "assets_map.json", "terms.csv", "generation_requests.json",
             "details.csv", "exclusions.json", "report.md"]
    for field, content in (("style", {k: plan[k] for k in STYLE_FIELDS}),
                           ("assets_map", {"assets": plan["assets"], "bindings": plan["bindings"],
                                           "required_counts": plan["required_counts"]})):
        if plan.get(field + "_file"):
            atomic(ctx.out / (field + ".json"), ctx.source(plan[field + "_file"]).read_bytes())
        else:
            save(ctx.out / (field + ".json"), content)
    terms = io.StringIO(newline="")
    writer = csv.writer(terms, lineterminator="\n")
    writer.writerow(["source", "target"])
    writer.writerows(plan["terms"].items())
    original = plan.get("original_terms")
    atomic(ctx.out / "terms.csv", ctx.source(original).read_bytes() if original else terms.getvalue().encode())
    atomic(ctx.out / "generation_requests.json", (ctx.work / "generation_requests.json").read_bytes())
    excluded = [{"source": row["source"], "product": row["product"], "reason": "Required figure pending"}
                for row in base["missing"]]
    save(ctx.out / "exclusions.json", {"exclusions": excluded})
    buf = io.StringIO(newline="")
    detail = csv.writer(buf, lineterminator="\n")
    detail.writerow(["product", "type", "index", "id", "before", "after", "count"])
    for row in items:
        for label in row["labels"]:
            detail.writerow([row["product"], "label", label["index"], label["id"],
                             label["before"], label["after"], len(label["hits"])])
        for move in row["moves"]:
            detail.writerow([row["product"], "shift", move["index"], move["id"],
                             ",".join(map(str, move["before"])), ",".join(map(str, move["after"])), 1])
    for row in summaries:
        for key, count in row.get("asset_counts", {}).items():
            detail.writerow([row["product"], "symbol", "", key, "", "", count])
    atomic(ctx.out / "details.csv", buf.getvalue().encode())
    lines = ["# Watershed series verification", "",
             f"The audit covers {len(summaries)} figures with {sum(totals.values())} symbol instances. "
             f"Required figures awaiting supply total {len(excluded)}.", "",
             "| Figure | Route | Nodes | Directed links | Term edits | Shifts |",
             "|---|---|---:|---:|---:|---:|"]
    route = {"source": "Existing diagram", "compose": "New topology", "generated": "Input backfill", "work": "Work-area backfill"}
    for row in summaries:
        lines.append(f"| {row['product']} | {route[row['route']]} | {row.get('node_count', 'unmeasured')} | "
                     f"{row.get('arrow_count', 'unmeasured')} | {row.get('replacement_count', 0)} | "
                     f"{len(row.get('moves', []))} |")
    lines.extend(["", "Node and edge counts follow vector elements. Raster validation covers file format, dimensions and source digest only."
                  "See details.csv for original terms, replacements and position changes.", "", "## Review notes", ""])
    lines.extend(["- " + warning["reason"] for warning in warnings] or ["- No additional warnings."])
    lines.extend("- Awaiting artwork " + row["product"] for row in excluded)
    atomic(ctx.out / "report.md", ("\n".join(lines) + "\n").encode())
    return names


def finish(ctx, prior):
    """Rebuild authorized vector baselines and verify topology, terminology, counts and backfill sources."""
    from network_design import canonical, check_counts, counts
    base = ctx.prior(1)
    plan, missing, batch = base["plan"], base["missing"], prior["items"]
    if len(batch) != len(base["items"]):
        raise ValueError("The number of series figures changed")
    figures, paths = [], []
    warnings = list(prior.get("warnings", []))
    for item, initial in zip(batch, base["items"]):
        source, product = initial["source"], initial["product"]
        if (source, product) != (item["source"], item["product"]) or item["file"] not in ctx.pins:
            raise ValueError("Incorrect product order or source")
        original = canonical(ctx, plan, initial)
        path = ctx.work / item["file"]
        candidate = read_svg(path)
        checked = compare_art(original, candidate, item, plan)
        figures.append({"source": source, "product": product, "route": initial["route"],
                        "sha256": digest(path), "asset_counts": counts(candidate),
                        "geometry_mode": item["geometry"]["mode"], **checked})
        paths.append(path)
    for attachment in base["attachments"]:
        source, route = attachment["source"], attachment["route"]
        path = ctx.work / source if route == "work" else ctx.source(source)
        if digest(path) != attachment["sha256"]:
            raise ValueError("Raster backfill differs from the registered source")
        figures.append({key: value for key, value in attachment.items() if key != "spec"})
        paths.append(path)
    totals = check_counts(plan, figures)
    artifacts = []
    for figure, path in zip(figures, paths):
        destination = ctx.out / figure["product"]
        atomic(destination, path.read_bytes())
        if digest(destination) != figure["sha256"]:
            raise ValueError("Delivered artwork differs from the approved copy")
        artifacts.append(figure["product"])
        name = figure["product"]
        if name in base["previews"]:
            preview = base["previews"][name]
            if resvg_py is None:
                warnings.append({"product": name, "reason": "resvg_py unavailable. Preview omitted for " + preview})
            else:
                rendered = resvg_py.svg_to_bytes(svg_string=path.read_text("utf-8"), log_information=False)
                if not rendered.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise ValueError("Cannot produce a genuine PNG preview")
                atomic(ctx.out / preview, rendered)
                artifacts.append(preview)
    artifacts += write_evidence(ctx, base, figures, batch, warnings, totals)
    return {"figures": figures, "figure_count": len(figures), "artifacts": artifacts,
            "generated_inputs": base["generated_inputs"], "generation_requests": missing,
            "palette": plan["palette"], "stroke_width": plan["stroke_width"],
            "replacement_count": sum(f.get("replacement_count", 0) for f in figures),
            "role_counts": ctx.prior(3)["role_counts"], "asset_counts": totals, "warnings": warnings,
            "uncertainty": ["Missing required artwork " + req["product"] for req in missing]}


def main():
    parser = argparse.ArgumentParser(description="Verify stage four and publish against its receipt in stage five.")
    from catalog_symbols import add_paths, path_arguments
    add_paths(parser)
    parser.add_argument("--sandbox", default="/", help="Sandbox root containing input and app")
    parser.add_argument("--stage", type=int, choices=(4, 5), help="Run only the selected stage with full prerequisite checks")
    parser.add_argument("--finalize-values", type=str, help="Computed top-level contract values in JSON")
    options = parser.parse_args()
    arguments = path_arguments(options)
    if options.stage in (None, 4):
        run_stage(4, settle, arguments)
    if options.stage in (None, 5):
        if options.finalize_values:
            arguments.extend(["--finalize-values", options.finalize_values])
        run_stage(5, finish, arguments)


if __name__ == "__main__":
    main()
