import sys; sys.dont_write_bytecode = True

import hashlib
import math
import time
from statistics import median
from collections import Counter
import os
from pathlib import Path
import shutil
import subprocess
from contextlib import contextmanager
from io import BytesIO
import re

from map_frame import allowed_files, atomic, digest, run_stage, requested_files, save
from delta_temp import scratch_area, temp_roots
from delivery_contract import pdf_destination
from lift_art import chart_spec, speaker_text, tokens, contrast

import posixpath
import xml.etree.ElementTree as ET


def unquote(value):
    """Read UTF-8 percent escapes in local OOXML package relationships."""
    raw = re.sub(rb"%([0-9a-fA-F]{2})", lambda m: bytes([int(m[1], 16)]), value.encode("utf-8"))
    return raw.decode("utf-8")

from zipfile import ZipFile, ZIP_DEFLATED


NS = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
      "x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
RID = "{" + NS["r"] + "}"


def relationships_path(part):
    folder, tail = posixpath.split(part)
    return posixpath.join(folder, "_rels", tail + ".rels")


def target_path(part, target):
    value = unquote(target.split("#", 1)[0])
    name = posixpath.normpath(posixpath.join(posixpath.dirname(part), value)).lstrip("/")
    if not name or name.startswith("../") or "\\" in name:
        raise ValueError("Package part reference escapes the deck")
    return name


def links(package, part):
    path = relationships_path(part)
    mapping = {}
    if path in package.namelist():
        for rel in ET.fromstring(package.read(path)):
            key = rel.get("Id")
            if key in mapping or not key:
                raise ValueError("Missing or duplicate relationship ID")
            if rel.get("TargetMode") != "External":
                name = target_path(part, rel.get("Target"))
                if name not in package.namelist():
                    raise ValueError("Missing relationship target " + name)
                mapping[key] = (rel.get("Type").split("/")[-1], name)
    return mapping


def slide_order(package):
    index = "ppt/presentation.xml"
    refs = links(package, index)
    nodes = ET.fromstring(package.read(index)).findall("p:sldIdLst/p:sldId", NS)
    order = []
    for entry in nodes:
        kind, target = refs[entry.get(RID + "id")]
        if kind != "slide" or target in order:
            raise ValueError("Invalid or duplicate slide in presentation order")
        order.append(target)
    return order


def fixed(package):
    prefixes = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")
    return {name: hashlib.sha256(package.read(name)).hexdigest()
            for name in package.namelist() if name.startswith(prefixes) and not name.endswith("/")}


def tag(node):
    return node.tag.split("}")[-1]


def text(node):
    return "\n".join("".join("\v" if tag(el) == "br" else el.text or ""
                               for el in line.iter() if tag(el) in ("t", "br"))
                     for line in node.findall(".//a:p", NS))


def luminance(rgb):
    def linear(channel):
        v = channel / 255.0
        return v / 12.92 if v <= 0.04045 else pow((v + 0.055) / 1.055, 2.4)
    return sum(weight * linear(channel) for weight, channel in
               zip((0.2126, 0.7152, 0.0722), bytes.fromhex(rgb)))


def paint(container, fallback=None):
    fills = [n for n in container if tag(n).endswith("Fill")]
    if len(fills) == 1 and tag(fills[0]) == "noFill" and fallback is not None:
        return fallback
    if len(fills) != 1 or tag(fills[0]) != "solidFill":
        raise ValueError("Ambiguous foreground or background fill")
    color = fills[0].find("a:srgbClr", NS)
    if color is None or len(color) or not re.fullmatch(r"[A-Fa-f0-9]{6}", color.get("val", "")):
        raise ValueError("Missing color or unsupported color transform")
    return color.get("val").upper()


def lettering(body, ground, expected, ratios):
    if text(body) != expected or body.find(".//a:fld", NS) is not None:
        raise ValueError("Text, measurement or unit differs from the plan")
    runs = body.findall(".//a:r", NS)
    if not runs and expected:
        raise ValueError("Empty text body")
    for run in runs:
        ink = paint(run.find("a:rPr", NS))
        low, high = sorted((luminance(ground), luminance(ink)))
        ratio = (high + 0.05) / (low + 0.05)
        if ratio < 4.5:
            raise ValueError(f"Contrast {ratio:.4f} below 4.5 for {ink} on {ground}")
        ratios.append(ratio)


def geometry(shape, safe):
    xfrm = shape.find("p:spPr/a:xfrm", NS)
    if xfrm is None:
        xfrm = shape.find("p:xfrm", NS)
    if xfrm is None or any(xfrm.get(k) not in (None, "0", "false") for k in ("rot", "flipH", "flipV")):
        raise ValueError("Unauthorized rotation or flip, or missing position")
    pos, size = xfrm.find("a:off", NS), xfrm.find("a:ext", NS)
    x, y = int(pos.get("x")), int(pos.get("y"))
    w, h = int(size.get("cx")), int(size.get("cy"))
    if not (safe[0] <= x < x + w <= safe[2] and safe[1] <= y < y + h <= safe[3]):
        raise ValueError("Content extends outside the master safe area")
    return w, h


def audit_rich(body, rich):
    """Compare levels and baseline at each character, independent of run splitting."""
    if not rich:
        return

    def signature(paragraphs):
        return [(int(p["level"]), [(c, int(run.get("baseline") or 0))
                                    for run in p["runs"] for c in run["text"] if c != "\v"])
                for p in paragraphs]

    actual = []
    for para in body.findall("a:p", NS):
        props = para.find("a:pPr", NS)
        runs = []
        for run in para.findall("a:r", NS):
            style = run.find("a:rPr", NS)
            runs.append({"text": run.findtext("a:t", "", NS),
                         "baseline": style.get("baseline", "0") if style is not None else "0"})
        actual.append({"level": props.get("lvl", 0) if props is not None else 0, "runs": runs})
    if signature(actual) != signature(rich):
        raise ValueError("A paragraph level or scientific superscript/subscript changed")


def audit_table(shape, spec, bg, ratios, palette, repaired=False):
    from lift_art import table_fill
    table = shape.find(".//a:tbl", NS)
    rows = table.findall("a:tr", NS)
    expected = [spec["head"]] + spec["body"]
    props = table.find("a:tblPr", NS)
    if (len(rows) != len(expected) or props is None or len(props) != 1
            or props.find("a:noFill", NS) is None or props.attrib):
        raise ValueError("Incorrect row count or implicit table style")
    scores = []
    for i, (row, values) in enumerate(zip(rows, expected)):
        cells = row.findall("a:tc", NS)
        if len(cells) != len(values):
            raise ValueError("Table width mismatch")
        planned = table_fill(spec, i, palette)
        for j, (cell, value) in enumerate(zip(cells, values)):
            props = cell.find("a:tcPr", NS)
            ground = paint(props, bg)
            transparent = props.find("a:noFill", NS) is not None
            if ((transparent != (planned is None) or ground != (planned or bg))
                    and not (repaired and not transparent and ground == bg)):
                raise ValueError("Cell transparency or fill changed")
            body = cell.find("a:txBody", NS)
            start = len(ratios)
            lettering(body, ground, str(value), ratios)
            if spec.get("rich"):
                audit_rich(body, spec["rich"][i][j])
            scores.append({"row": i + 1, "column": j + 1, "background": ground,
                           "min_contrast": min(ratios[start:], default=None)})
    return scores


def audit_image(package, refs, shape, asset, size):
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("Checking the original picture size requires Pillow") from exc
    blip = shape.find(".//a:blip", NS)
    kind, name = refs[blip.get(RID + "embed")]
    raw = package.read(name)
    if kind != "image" or hashlib.sha256(raw).hexdigest() != asset["sha256"]:
        raise ValueError("The embedded image differs from the source figure")
    crop = shape.find(".//a:srcRect", NS)
    if crop is not None and any(int(v) for v in crop.attrib.values()):
        raise ValueError("Unauthorized secondary crop")
    with Image.open(BytesIO(raw)) as image:
        w, h = image.size
        distortion = abs((size[0] * h) / (size[1] * w) - 1)
    if distortion > 0.03:
        raise ValueError(f"Image aspect error {distortion:.2%}")
    return distortion


def numeric_equal(actual, expected):
    return math.isclose(float(actual), expected, rel_tol=1e-14, abs_tol=0)


def check_cache(series, key, expected, formula, numeric=False):
    kind = "num" if numeric else "str"
    ref = series.find(f"c:{key}/c:{kind}Ref", NS)
    if ref is None or ref.findtext("c:f", None, NS) != "Sheet1!" + formula:
        raise ValueError("The chart references an unexpected workbook range")
    cache = ref.find(f"c:{kind}Cache", NS)
    points = cache.findall("c:pt", NS)
    if (int(cache.find("c:ptCount", NS).get("val")) != len(expected) or len(points) != len(expected)
            or [pt.get("idx") for pt in points] != [str(i) for i in range(len(expected))]):
        raise ValueError("A cached chart point is missing, duplicated or out of order")
    for point, value in zip(points, expected):
        observed = point.findtext("c:v", None, NS)
        if not (numeric_equal(observed, value) if numeric else observed == value):
            raise ValueError("A cached chart label or value differs from the plan")


def check_workbook(blob, expected):
    """Check every source cell independently of what the rendered chart displays."""
    with ZipFile(BytesIO(blob)) as book:
        if len(set(book.namelist())) != len(book.namelist()) or book.testzip():
            raise ValueError("The chart workbook is corrupt")
        part = "xl/workbook.xml"
        sheets = ET.fromstring(book.read(part)).findall("x:sheets/x:sheet", NS)
        if len(sheets) != 1 or sheets[0].get("name") != "Sheet1":
            raise ValueError("The source worksheet of the chart changed")
        kind, target = links(book, part)[sheets[0].get(RID + "id")]
        if kind != "worksheet":
            raise ValueError("Missing native chart worksheet")
        strings = ["".join(n.text or "" for n in item.findall(".//x:t", NS))
                   for item in ET.fromstring(book.read("xl/sharedStrings.xml"))]
        cells = ET.fromstring(book.read(target)).findall("x:sheetData/x:row/x:c", NS)
        remaining = dict(expected)
        for cell in cells:
            position, value = cell.get("r"), cell.findtext("x:v", None, NS)
            if position not in remaining or cell.find("x:f", NS) is not None:
                raise ValueError("Unexpected, duplicated or calculated chart cell")
            reference = remaining.pop(position)
            if isinstance(reference, str):
                valid = (cell.get("t") == "s" and value.isdecimal() and int(value) < len(strings)
                         and strings[int(value)] == reference)
            else:
                valid = cell.get("t", "n") == "n" and numeric_equal(value, reference)
            if not valid:
                raise ValueError("Chart workbook differs from the declared data at " + position)
        if remaining:
            raise ValueError("Missing cells in the embedded chart workbook")


def audit_chart(package, refs, shape, spec, bg, ratios):
    chart = chart_spec(spec)
    element = shape.find(".//c:chart", NS)
    kind, part = refs[element.get(RID + "id")]
    if kind != "chart":
        raise ValueError("The planned plot is not a native chart")
    data = ET.fromstring(package.read(part))
    plot = data.find("c:chart/c:plotArea", NS)
    graph = plot.find("c:lineChart" if chart["type"] == "line" else "c:barChart", NS)
    if graph is None or len([n for n in plot if tag(n).endswith("Chart")]) != 1:
        raise ValueError("Chart type differs from the page plan")
    if chart["type"] != "line":
        direction = "col" if chart["type"] == "column" else "bar"
        if graph.find("c:barDir", NS).get("val") != direction:
            raise ValueError("Chart orientation changed")
    if plot.find("c:catAx/c:tickLblPos", NS).get("val") != "low":
        raise ValueError("Category labels must stay below negative values")
    ground = paint(data.find("c:spPr", NS))
    if ground != bg or paint(plot.find("c:spPr", NS)) != bg:
        raise ValueError("The chart no longer uses the template ground")
    for node in (plot.find("c:catAx", NS), plot.find("c:valAx", NS), data.find("c:chart/c:legend", NS)):
        color = paint(node.find("c:txPr/a:p/a:pPr/a:defRPr", NS))
        low, high = sorted((luminance(ground), luminance(color)))
        score = (high + 0.05) / (low + 0.05)
        if score < 4.5:
            raise ValueError("Insufficient chart text contrast")
        ratios.append(score)
    for field, node in (("title", data.find("c:chart/c:title", NS)), ("unit", plot.find("c:valAx/c:title", NS))):
        if (field in chart) != (node is not None):
            raise ValueError("Missing or unplanned chart heading or units")
        if node is not None:
            lettering(node, ground, chart[field], ratios)
    labels = chart["categories"]
    cells = {f"A{i}": label for i, label in enumerate(labels, 2)}
    series = graph.findall("c:ser", NS)
    if len(series) != len(chart["series"]):
        raise ValueError("Missing or additional chart series")
    for index, (row, expected) in enumerate(zip(series, chart["series"])):
        col = chr(66 + index)
        if any(row.find("c:" + key, NS).get("val") != str(index) for key in ("idx", "order")):
            raise ValueError("The series order changed")
        if chart["type"] != "line" and row.find("c:invertIfNegative", NS).get("val") not in ("0", "false"):
            raise ValueError("A negative value has an unapproved inverted fill")
        check_cache(row, "tx", [expected["name"]], f"${col}$1")
        check_cache(row, "cat", labels, f"$A$2:$A${len(labels) + 1}")
        check_cache(row, "val", expected["values"], f"${col}$2:${col}${len(labels) + 1}", True)
        cells[col + "1"] = expected["name"]
        cells.update({col + str(i): value for i, value in enumerate(expected["values"], 2)})
    relation = data.find("c:externalData", NS).get(RID + "id")
    kind, workbook = links(package, part)[relation]
    if kind != "package" or not workbook.lower().endswith(".xlsx"):
        raise ValueError("Native chart needs an embedded workbook")
    blob = package.read(workbook)
    check_workbook(blob, cells)
    return dict(chart, chart_part=part, workbook=workbook, workbook_sha256=hashlib.sha256(blob).hexdigest(),
                checked_cells=len(cells), category_label_position="low")


def audit_notes(package, refs, page):
    names = [target for kind, target in refs.values() if kind == "notesSlide"]
    if len(names) != 1:
        raise ValueError("Expected one linked notes page")
    notes = ET.fromstring(package.read(names[0]))
    bodies = [shape.find("p:txBody", NS) for shape in notes.findall(".//p:sp", NS)
              if shape.find(".//p:ph[@type='body']", NS) is not None]
    if len(bodies) != 1 or text(bodies[0]) != speaker_text(page):
        raise ValueError("Speaker notes differ from the approved page script")
    audit_rich(bodies[0], page.get("notes_rich"))
    return text(bodies[0])


def audit_plot_ink(root, bg, ratios):
    """The plot and chart ground are explicit, even on designs with light Office defaults."""
    plot = root.find("c:chart/c:plotArea", NS)
    for region in (root, plot):
        props = region.find("c:spPr", NS)
        if props is None or paint(props, bg) != bg:
            raise ValueError("Chart or plot area background changed")
    for node in root.iter():
        if tag(node) in ("catAx", "valAx", "dateAx", "serAx", "legend", "title"):
            if node.find("c:txPr/a:p/a:pPr/a:defRPr", NS) is None:
                raise ValueError("Missing explicit chart label foreground")
            props = node.find("c:spPr", NS)
            if props is not None and any(tag(n).endswith("Fill") for n in props) and paint(props, bg) != bg:
                raise ValueError("Conflicting chart label ground")
        if tag(node) in ("defRPr", "rPr", "endParaRPr"):
            if tag(node) == "endParaRPr" and not any(tag(n).endswith("Fill") for n in node):
                continue
            color = paint(node)
            ratio = contrast(color, bg)
            if ratio < 4.5:
                raise ValueError("Insufficient migrated chart text contrast")
            ratios.append(ratio)


def audit_transfer(package, refs, obj, source, size, bg, ratios, assets, palette, repaired=False):
    expected = source["kind"]
    if expected == "picture":
        asset = assets[source["picture"]]
        error = audit_image(package, refs, obj, asset, size)
        return dict(source, aspect_error=error, locator=asset["locator"], sha256=asset["sha256"])
    if expected == "table":
        cells = audit_table(obj, source["table"], bg, ratios, palette, repaired)
        return dict(source, cell_checks=cells)
    from delta_migration import chart_cache
    element = obj.find(".//c:chart", NS)
    kind, part = refs[element.get(RID + "id")]
    spec = source["chart"]
    data = ET.fromstring(package.read(part))
    cache = chart_cache(data)
    if kind != "chart" or any(cache[k] != spec[k] for k in ("series", "cache_sha256")):
        raise ValueError("The source plot, labels, units, formulas or numeric cache changed")
    for axis in data.findall(".//c:catAx", NS) + data.findall(".//c:dateAx", NS):
        pos = axis.find("c:tickLblPos", NS)
        if pos is None or pos.get("val") != "low":
            raise ValueError("The migrated category labels moved to the zero crossing")
    for series in data.findall(".//c:barChart/c:ser", NS):
        flag = series.find("c:invertIfNegative", NS)
        if flag is None or flag.get("val") not in ("0", "false"):
            raise ValueError("A migrated negative value has an unapproved inverted fill")
    relations = links(package, part)
    books = [hashlib.sha256(package.read(name)).hexdigest() for relation, name in relations.values()
             if relation == "package"]
    external = data.find("c:externalData", NS)
    if (sorted(books) != sorted(spec["workbooks"]) or
            (books and (external is None or relations.get(external.get(RID + "id"), ("",))[0] != "package"))):
        raise ValueError("An embedded workbook changed during migration")
    start = len(ratios)
    audit_plot_ink(data, bg, ratios)
    return dict(source, chart_part=part, workbook_sha256=books, cache_sha256=cache["cache_sha256"],
                min_contrast=min(ratios[start:], default=None))


def bounds(shape):
    transform = shape.find("p:spPr/a:xfrm", NS)
    if transform is None:
        transform = shape.find("p:xfrm", NS)
    offset, extent = transform.find("a:off", NS), transform.find("a:ext", NS)
    x, y = int(offset.get("x")), int(offset.get("y"))
    return x, y, x + int(extent.get("cx")), y + int(extent.get("cy"))


def point_sizes(obj):
    return [int(run.get("sz", 0)) / 100 for run in obj.findall(".//a:r/a:rPr", NS)]


def check_page(package, part, page, index, base, assets, identifier, repaired=False):
    from lift_art import manual_exhibits, page_lines
    layout = base["page_layouts"][index - 1] if base.get("page_layouts") else base
    root = ET.fromstring(package.read(part))
    refs = links(package, part)
    if [path for kind, path in refs.values() if kind == "slideLayout"] != [layout["layout_part"]]:
        raise ValueError("The linked layout changed")
    if [path for kind, path in links(package, layout["layout_part"]).values()
            if kind == "slideMaster"] != [layout["master_part"]]:
        raise ValueError("The linked master changed")
    slots = {(n.get("idx", "0"), n.get("type", "obj")) for n in
             ET.fromstring(package.read(layout["layout_part"])).findall(".//p:ph", NS)}
    if (root.find("p:cSld/p:bg", NS) is not None
            or root.get("showMasterSp", "1") in ("0", "false")):
        raise ValueError("Hidden master or background override")
    if index == 1:
        visible = [text(root)]
        for layer in [layout["layout_part"]] + ([layout["master_part"]] if layout["master_visible"] else []):
            tree = ET.fromstring(package.read(layer))
            visible.extend(text(n) for n in tree.findall(".//p:sp", NS) + tree.findall(".//p:graphicFrame", NS)
                           if n.find(".//p:ph", NS) is None)
        if identifier.casefold() in "\n".join(visible).casefold():
            raise ValueError("The cover or inherited master displays the case identifier")
    moved = base["plan"].get("migration", False)
    lines = page.get("lines", []) if moved else page_lines(page)
    titles = {"Heading": page["title"]} if page["title"] else {}
    if page.get("subtitle"):
        titles["Subtitle"] = page["subtitle"]
    titles.update({f"Line-{i}": v for i, v in enumerate(lines, 1)})
    rich = {"Heading": page.get("title_rich"), "Subtitle": page.get("subtitle_rich")}
    rich.update({f"Line-{i}": v for i, v in enumerate(page.get("lines_rich", []), 1)})
    bg = layout["background"]
    palette = tokens(base["plan"], bg)[0]
    ratios, distortion, bound = [], None, []
    detail = {key: layout[key] for key in ("role", "master_index", "layout_index", "layout_name", "layout_part",
                                           "master_part", "safe", "background", "background_type",
                                           "background_luminance", "layout_type") if key in layout}
    detail.update(notes=audit_notes(package, refs, page), slide_part=part, lines=lines,
                  bound_placeholders=bound, title_pt=None, title_y=None, body_max_pt=0, table_max_pt=0)
    if "subtitle" in page:
        detail["subtitle"] = page["subtitle"]
    multi = moved or "exhibits" in page
    planned = page["exhibits"] if moved else manual_exhibits(page)
    graphics = [e for e in planned if e["kind"] != "lines"]
    seen, items, content_boxes, graphic_boxes, heading = 0, [], [], [], None
    for obj in root.find("p:cSld/p:spTree", NS):
        if tag(obj) in ("nvGrpSpPr", "grpSpPr"):
            continue
        name = obj.find("./*/p:cNvPr", NS).get("name")
        size = geometry(obj, layout["safe"])
        box = bounds(obj)
        markers = obj.findall(".//p:ph", NS)
        if markers:
            key = (markers[0].get("idx", "0"), markers[0].get("type", "obj"))
            kinds = ({"title", "ctrTitle"} if name == "Heading" else
                     {"body", "subTitle", "obj"} if name == "Subtitle" or layout.get("role") == "cover"
                     else {"body", "obj"})
            if (len(markers) != 1 or key not in slots or key[1] not in kinds or name not in titles
                    or not text(obj).strip() or obj.find("p:spPr/a:xfrm", NS) is None):
                raise ValueError("Unbound, empty or unpositioned template placeholder")
            slots.remove(key)
            bound.append(key[1])
        if tag(obj) == "sp" and name in titles:
            props = obj.find("p:txBody/a:bodyPr", NS)
            if props is None or props.get("wrap") != "square" or props.get("anchor") != "ctr":
                raise ValueError("Text must wrap within the vertically centered frame")
            pts = point_sizes(obj)
            if not pts or min(pts) <= 0:
                raise ValueError("Visible text needs explicit point sizes")
            if name == "Heading":
                if min(pts) < 14 or max(pts) > 54:
                    raise ValueError("Heading size outside the 14–54 pt range")
                heading = box
                detail.update(title_pt=min(pts), title_y=box[1], title_extent=list(size))
            else:
                content_boxes.append(box)
                if name == "Subtitle":
                    detail["subtitle_pt"] = max(pts)
                detail["body_max_pt"] = max(detail["body_max_pt"], max(pts))
            ground = paint(obj.find("p:spPr", NS), bg)
            body = obj.find("p:txBody", NS)
            lettering(body, ground, titles.pop(name), ratios)
            audit_rich(body, rich.get(name))
        elif tag(obj) == "sp" and name.startswith("Rule-") and not text(obj) and not markers:
            continue
        else:
            if seen >= len(graphics):
                raise ValueError("Unplanned object " + name)
            expected = graphics[seen]
            kind = expected["kind"]
            seen += 1
            wanted = (f"Source-{seen}-{kind}" if moved else
                      {"table": "Readings", "picture": "Evidence", "chart": "Station chart"}[kind])
            if name != wanted or tag(obj) != ("pic" if kind == "picture" else "graphicFrame"):
                raise ValueError("Unexpected exhibit or order " + name)
            content_boxes.append(box)
            graphic_boxes.append(box)
            if kind == "table":
                detail["table_max_pt"] = max([detail["table_max_pt"]] + point_sizes(obj))
            if moved:
                item = audit_transfer(package, refs, obj, expected, size, bg, ratios, assets, palette, repaired)
            elif kind == "table":
                cells = audit_table(obj, expected["table"], bg, ratios, palette, repaired)
                item = dict(kind=kind, table=expected["table"], cell_checks=cells)
            elif kind == "chart":
                item = dict(kind=kind, chart=audit_chart(package, refs, obj, expected["chart"], bg, ratios))
            else:
                asset = assets[expected["picture"]]
                error = audit_image(package, refs, obj, asset, size)
                item = dict(kind=kind, aspect_error=error,
                            picture={k: asset[k] for k in ("source", "locator", "sha256", "width", "height")})
            if "aspect_error" in item:
                distortion = max(distortion or 0, item["aspect_error"])
            if multi:
                items.append(item)
            else:
                detail.update({k: v for k, v in item.items() if k not in ("kind", "aspect_error")})
    if titles or (not ratios and not moved) or seen != len(graphics):
        raise ValueError("Missing content or unexpected figure count")
    spare = {kind for _, kind in slots}
    if heading and spare & {"title", "ctrTitle"} and not set(bound) & {"title", "ctrTitle"}:
        raise ValueError("The native heading slot was detached")
    if (page.get("subtitle") or (lines and layout.get("role") == "cover")) and "subTitle" in spare:
        raise ValueError("The native subtitle slot was detached")
    if lines and spare & {"body", "obj"} and not set(bound) & {"body", "obj", "subTitle"}:
        raise ValueError("The native body slot was detached")
    if heading and any(box[1] < heading[3] for box in content_boxes):
        raise ValueError(f"Page {index} body or exhibit overlaps or precedes its heading")
    if len(graphics) == 2 and not moved:
        left, right = graphic_boxes
        if left[2] > right[0]:
            raise ValueError("The two comparison exhibits overlap or are out of order")
    if multi:
        ordered = iter(items)
        detail["exhibits"] = [e if e["kind"] == "lines" else next(ordered) for e in planned]
    return {"page": index, "min_contrast": min(ratios, default=None), "text_runs": len(ratios),
            "aspect_error": distortion, "title": page["title"], **detail}


def pdf_engine():
    import contextlib
    with contextlib.redirect_stdout(sys.stderr):
        try:
            import pymupdf
        except ImportError:
            try:
                import fitz as pymupdf
            except ImportError as exc:
                raise ValueError("PDF inspection requires PyMuPDF") from exc
    return pymupdf


def write_preview(ctx, index, data):
    name = f"page-{index}.png"
    atomic(ctx.work / name, data)
    ctx.pin(name)
    return name


def source_separator(ctx, number):
    """Allow an empty visual page only when the incoming book has one at this index."""
    plan = ctx.prior(1)["plan"]
    if not plan.get("migration"):
        return False
    page = plan["pages"][number - 1]
    return not (page["title"] or page["lines"] or page["exhibits"])


def wireframes(ctx, path, expected, reason):
    try:
        from PIL import Image, ImageDraw
        from pptx import Presentation
    except ImportError as exc:
        raise ValueError("Wireframe previews require Pillow and python-pptx") from exc
    deck = Presentation(str(path))
    if len(deck.slides) != expected:
        raise ValueError("PPTX slide count differs from the migration plan")
    scale = 1440 / max(deck.slide_width, deck.slide_height)
    width, height = round(deck.slide_width * scale), round(deck.slide_height * scale)
    previews, reports = [], []
    for i, slide in enumerate(deck.slides, 1):
        frame = Image.new("RGB", (width, height), "white")
        pen = ImageDraw.Draw(frame)
        objects = []
        for shape in slide.shapes:
            x, y, cx, cy = shape.left, shape.top, shape.width, shape.height
            if any(length is None for length in (x, y, cx, cy)):
                raise ValueError(f"Missing object dimensions on slide {i}")
            bounds = [round(v * scale) for v in (x, y, x + cx, y + cy)]
            kind = ("chart" if shape.has_chart else "table" if shape.has_table else
                    "text" if shape.has_text_frame and shape.text.strip() else "object")
            color = {"chart": "#00766A", "table": "#855821", "text": "#113960",
                     "object": "#81909B"}[kind]
            pen.rectangle(bounds, outline=color, width=2)
            if bounds[2] - bounds[0] > 65 and bounds[3] - bounds[1] > 18:
                pen.text((bounds[0] + 5, bounds[1] + 3), kind.upper(), fill=color)
            objects.append({"name": shape.name, "kind": kind, "box": bounds})
        if not objects and not source_separator(ctx, i):
            raise ValueError(f"Slide {i} has no verifiable content")
        pen.text((6, 3), f"WIREFRAME ONLY  /  {i}", fill="#B53828")
        buffer = BytesIO()
        frame.save(buffer, format="PNG")
        previews.append(write_preview(ctx, i, buffer.getvalue()))
        reports.append({"page": i, "width": width, "height": height, "objects": objects})
    return {"mode": "wireframe", "reason": reason, "previews": previews, "pdf": None,
            "pages": reports, "page_count": expected}


def visible_frames(deck, *, with_objects=False):
    """Keep clipping frames separate from the full editable footprints, in page fractions."""
    from pptx import Presentation
    slides = Presentation(str(deck))
    pages = []
    def fractions(x, y, w, h):
        return (x / slides.slide_width, y / slides.slide_height,
                (x + w) / slides.slide_width, (y + h) / slides.slide_height)

    for slide in slides.slides:
        frames, objects = [], []

        def record(name, value, x, y, w, h):
            if value.strip():
                frames.append((name, value, fractions(x, y, w, h)))

        for shape in slide.shapes:
            box = fractions(shape.left, shape.top, shape.width, shape.height)
            values = []
            if shape.has_table:
                y = shape.top
                for i, row in enumerate(shape.table.rows, 1):
                    x = shape.left
                    for j, (col, cell) in enumerate(zip(shape.table.columns, row.cells), 1):
                        record(f"{shape.name}[{i},{j}]", cell.text, x, y, col.width, row.height)
                        values.append(cell.text)
                        x += col.width
                    y += row.height
            elif shape.has_chart:
                # Include cached labels, values and rich chart titles in the spill check.
                values = [n.text for n in shape.chart.part._element.iter()
                          if n.tag in ("{" + NS["a"] + "}t", "{" + NS["c"] + "}v") and n.text]
            elif shape.has_text_frame:
                values.append(shape.text)
                if not shape.rotation:
                    record(shape.name, shape.text, shape.left, shape.top, shape.width, shape.height)
            objects.append((shape.name, values, box))
        pages.append((frames, objects) if with_objects else frames)
    return pages


def sample_ground(samples, pix, bounds, page_rect, ink, variable=False):
    """Vote on the locally dominant solid colour, avoiding antialiasing and glyph interiors."""
    x0, y0, x1, y1 = bounds
    sx, sy = pix.width / page_rect.width, pix.height / page_rect.height
    x0, x1 = max(0, int((x0 - page_rect.x0) * sx)), min(pix.width, math.ceil((x1 - page_rect.x0) * sx))
    y0, y1 = max(0, int((y0 - page_rect.y0) * sy)), min(pix.height, math.ceil((y1 - page_rect.y0) * sy))
    if x1 <= x0 or y1 <= y0:
        return None
    counts = Counter()
    # A small inner grid stays within narrow cells. The two outer columns cover thin glyphs.
    dx, dy = max(1, (x1 - x0) // 72), max(1, (y1 - y0) // 30)
    columns = list(range(x0, x1, dx))
    if x0 > 0:
        columns.append(x0 - 1)
    if x1 < pix.width:
        columns.append(x1)
    for y in range(y0, y1, dy):
        row = y * pix.stride
        for x in columns:
            k = row + x * 3
            counts[samples[k:k + 3]] += 1
    fg = bytes.fromhex(ink)
    # Keep white-on-white and black-on-black detectable. Never choose a rare,
    # distant edge pixel as the ground of a nearly uniform invisible span.
    common, votes = counts.most_common(1)[0]
    if variable and votes < sum(counts.values()) * 0.45:
        # A gradient or photograph can make the glyph the only repeated RGB
        # triplet. Use a local median when there is no dominant solid ground.
        pixels = [rgb for rgb in counts.elements() if rgb != fg]
        return bytes(round(median(channel)) for channel in zip(*pixels)).hex().upper()
    if common == fg and votes < sum(counts.values()) * 0.65:
        alternatives = [(votes, rgb) for rgb, votes in counts.items() if rgb != fg]
        if alternatives and max(alternatives)[0] > votes * 0.5:
            common = max(alternatives)[1]
    return common.hex().upper()


def span_contrast(page, pix, variable=False):
    engine = pdf_engine()
    samples = pix.samples
    spans = []
    blocks = page.get_text("dict", flags=engine.TEXTFLAGS_TEXT)["blocks"]
    for block in blocks:
        for line in block.get("lines", []):
            for span in line["spans"]:
                if (not span["text"].strip() or not span.get("alpha", 255)
                        or ("char_flags" in span and not span["char_flags"] & (8 | 16))):
                    continue
                fg = f"{span['color'] & 0xffffff:06X}"
                x0, y0, x1, y1 = span["bbox"]
                # A pale stripe behind part of a phrase must not be outvoted by
                # the rest of the line. Keep the original solid-template vote.
                tiles = min(32, max(1, math.ceil((x1 - x0) / max(12, y1 - y0)))) if variable else 1
                step = (x1 - x0) / tiles
                opacity = span.get("alpha", 255) / 255
                samples_by_tile = []
                for i in range(tiles):
                    tile = (x0 + step * i, y0, x0 + step * (i + 1), y1)
                    bg = sample_ground(samples, pix, tile, page.rect, fg, variable)
                    if bg is None:
                        continue
                    ink = fg
                    if opacity < 1:
                        ink = bytes(round(f * opacity + b * (1 - opacity))
                                    for f, b in zip(bytes.fromhex(fg), bytes.fromhex(bg))).hex().upper()
                    samples_by_tile.append((contrast(ink, bg), ink, bg))
                if samples_by_tile:
                    ratio, ink, bg = min(samples_by_tile)
                    spans.append({"page": page.number + 1, "text": span["text"][:160], "foreground": "#" + ink,
                                  "background": "#" + bg, "ratio": ratio, "bbox": list(span["bbox"])})
    return spans


def intersection(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def inspect_ink(page, frames, strict=True, pix=None, *, objects=(), layout=None, canvas=None):
    """Measure actual exported pixels. Collect every defect before a targeted retry."""
    import unicodedata

    def norm(value):
        return "".join(unicodedata.normalize("NFKC", value).split()).replace("\u00ad", "")

    number = page.number + 1
    width, height = page.rect.width, page.rect.height
    def points(box, unit=(1, 1)):
        return tuple(v * (width, height)[i % 2] / unit[i % 2] for i, v in enumerate(box))

    footprints = [points(box) for _, _, box in objects] + [points(box) for _, _, box in frames]
    body = {norm(value) for _, values, _ in objects for value in values}
    body.update(norm(value) for _, value, _ in frames)
    safe = points(layout["safe"], canvas) if layout else None
    decorations = [(points(item["box"], canvas), item) for item in layout.get("decorations", [])] if layout else []

    def inherited(box, value):
        # The 4 pt allowance applies only to frozen font metrics. Even a partial
        # intersection with a chart, blank table cell, picture or text box vetoes it.
        if safe is None or any(intersection(box, obj) for obj in footprints):
            return None
        snippet = norm(value)
        for (x0, y0, x1, y1), item in decorations:
            if item.get("background_layer") and (snippet not in norm(item["text"])
                                                or any(snippet in text for text in body)):
                continue
            if x0 - 4 <= box[0] and y0 - 4 <= box[1] and box[2] <= x1 + 4 and box[3] <= y1 + 4:
                return f"frozen {item['layer']} decoration {item['name']!r}"
        if not intersection(box, safe) and snippet and not any(snippet in text for text in body):
            return "outside the safe area with no matching editable text"
        return None

    if pix is None:
        pix = page.get_pixmap(matrix=pdf_engine().Matrix(2, 2), colorspace=pdf_engine().csRGB, alpha=False)
    measured = span_contrast(page, pix, variable=bool(layout and layout.get("background_type", "solid") != "solid"))
    warnings = []

    def warn_word(kind, word, reason):
        # A word beyond the crop box may have no visible pixels to measure.
        matches = [s for s in measured if intersection(word, s["bbox"])]
        metric = max(matches, key=lambda s: (word[4] in s["text"], intersection(word, s["bbox"])), default={})
        warnings.append({"kind": kind, "reason": reason, "page": number, "text": word[4][:160],
                         "bbox": list(word[:4]), "foreground": metric.get("foreground"),
                         "background": metric.get("background"), "ratio": metric.get("ratio")})

    words = sorted(page.get_text("words", clip=(-width, -height, 2 * width, 2 * height)),
                   key=lambda word: word[1])
    issues, active = [], []
    for word in words:
        x0, y0, x1, y1 = word[:4]
        if x0 < -2 or y0 < -2 or x1 > width + 2 or y1 > height + 2:
            reason = inherited(word, word[4])
            if reason:
                warn_word("overflow", word, reason)
            else:
                issues.append({"kind": "overflow", "bbox": list(word[:4]),
                               "message": f"Text outside page {number} bounds {word[4]!r}"})
        active = [other for other in active if other[3] > y0]
        for other in active:
            if other[5:7] == word[5:7]:
                continue
            left, top, right, bottom = other[:4]
            overlap = max(0, min(x1, right) - max(x0, left)) * (min(y1, bottom) - y0)
            area = min((x1 - x0) * (y1 - y0), (right - left) * (bottom - top))
            if area > 0 and overlap > 0.6 * area:
                first, second = inherited(other, other[4]), inherited(word, word[4])
                if first and second:
                    warn_word("overlap", other, first)
                    warn_word("overlap", word, second)
                else:
                    issues.append({"kind": "overlap", "bbox": [min(x0, left), min(y0, top),
                                                              max(x1, right), max(y1, bottom)],
                                   "message": f"Text overlap on page {number} between {other[4]!r} and {word[4]!r}"})
        active.append(word)
    for name, expected, box in frames:
        x0, y0, x1, y1 = box
        rect = (x0 * width - 3, y0 * height - 3, x1 * width + 3, y1 * height + 3)
        actual = page.get_textbox(rect)
        if norm(expected) not in norm(actual):
            issues.append({"kind": "clipping", "name": name, "bbox": list(rect),
                           "message": f"Page {number} text frame {name} has clipped or missing words"})
    spans, cells = [], {}
    for span in measured:
        reason = inherited(span["bbox"], span["text"])
        if reason:
            if span["ratio"] < 4.5:
                warnings.append(dict(span, kind="contrast", reason=reason))
            continue
        spans.append(span)
        x0, y0, x1, y1 = span["bbox"]
        x, y = (x0 + x1) / (2 * width), (y0 + y1) / (2 * height)
        for index, (name, _, (left, top, right, bottom)) in enumerate(frames, 1):
            if left <= x <= right and top <= y <= bottom:
                span["frame"] = name
                if name.endswith("]"):
                    span["cell_index"] = index
                    cells[index] = min(cells.get(index, 21.0), span["ratio"])
                break
    low = [s for s in spans if s["ratio"] < 4.5]
    for span in low:
        issues.append({"kind": "contrast", "bbox": span["bbox"],
                       "message": f"Page {number} contrast {span['ratio']:.3f} below 4.5 for {span['text']!r}"})
    if strict and issues:
        raise ValueError(issues[0]["message"])
    return {"words_checked": len(words), "frames_checked": len(frames), "page": number,
            "inherited_render_warnings": warnings,
            "issues": issues, "spans": spans, "spans_checked": len(spans), "low_contrast_spans": low,
            "cell_min_contrast": {str(i): value for i, value in cells.items()},
            "low_contrast_cells": sum(value < 4.5 for value in cells.values()),
            "min_contrast": min((s["ratio"] for s in spans), default=None),
            "overflow_count": sum(item["kind"] in ("overflow", "clipping") for item in issues),
            "overlap_count": sum(item["kind"] == "overlap" for item in issues)}


def _office_lock(work):
    for root in temp_roots(work, shared=True):
        lock = root / "delta-typeset-office.lock"
        if lock.is_symlink():
            raise ValueError("Office queue must not redirect")
        try:
            return lock.open("a+b")
        except OSError:
            if lock.exists():
                raise  # Never bypass an existing queue by opening a different lock.
    raise PermissionError("No writable location for the LibreOffice queue outside the skill")


@contextmanager
def office_queue(timeout, work=None):
    """Serialize Impress across processes. The OS releases the file lock on a crash."""
    # Keep the same file for waiters that already have it open.
    with _office_lock(work) as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            def acquire():
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            def release():
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            def acquire():
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            def release():
                fcntl.flock(handle, fcntl.LOCK_UN)
        deadline = time.monotonic() + timeout
        while True:
            try:
                acquire()
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired("LibreOffice queue", timeout)
                time.sleep(0.1)
        try:
            yield
        finally:
            release()


def render(ctx, tool, deck, count):
    regions = visible_frames(deck, with_objects=True)
    engine = pdf_engine()
    # LibreOffice can silently skip export when a Windows profile path is too deep.
    with scratch_area(ctx.work) as folder, scratch_area(ctx.work) as profile_dir:
        profile = profile_dir.as_uri()
        command = [tool, "-env:UserInstallation=" + profile, "--headless", "--norestore", "--nolockcheck",
                   "--nologo", "--nodefault", "--convert-to", "pdf:impress_pdf_Export",
                   "--outdir", str(folder), str(deck)]
        timeout = int(os.environ.get("SOFFICE_TIMEOUT", "90"))
        if timeout < 1:
            raise ValueError("SOFFICE_TIMEOUT must be a positive number of seconds")
        env = dict(os.environ, TEMP=str(folder), TMP=str(folder), TMPDIR=str(folder))
        with office_queue(timeout, ctx.work):
            proc = subprocess.run(command, cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                  timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        pdf = folder / (deck.stem + ".pdf")
        if proc.returncode != 0 or not pdf.is_file() or pdf.stat().st_size == 0:
            raise ValueError(f"LibreOffice did not produce a usable PDF, exit code {proc.returncode}")
        previews, reports = [], []
        with engine.open(str(pdf)) as doc:
            base = ctx.prior(1)
            if doc.page_count != count:
                raise ValueError(f"Expected {count} slides but found {doc.page_count} PDF pages")
            for number, page in enumerate(doc, 1):
                dpi = min(144, int(72 * 3000 / max(page.rect.width, page.rect.height)))
                if dpi < 1:
                    raise ValueError("Canvas exceeds the supported render size")
                pix = page.get_pixmap(dpi=dpi, colorspace=engine.csRGB, alpha=False)
                frames, objects = regions[number - 1]
                ink = inspect_ink(page, frames, strict=False, pix=pix, objects=objects,
                                  layout=base["page_layouts"][number - 1], canvas=(base["width"], base["height"]))
                if pix.is_unicolor and not source_separator(ctx, number) and not ink["issues"]:
                    raise ValueError(f"Page {number} rendered as a solid color")
                previews.append(write_preview(ctx, number, pix.tobytes("png")))
                reports.append({"page": number, "width": pix.width, "height": pix.height, "dpi": dpi,
                                "text_chars": len(page.get_text().strip()),
                                "pixel_sha256": hashlib.sha256(pix.samples).hexdigest(),
                                "pdf_size": [page.rect.width, page.rect.height],
                                "min_contrast": ink["min_contrast"], "ink": ink,
                                "inherited_render_warnings": ink["inherited_render_warnings"],
                                "low_contrast_spans": ink["low_contrast_spans"]})
        atomic(ctx.work / "fit.pdf", pdf.read_bytes())
        ctx.pin("fit.pdf")
    return {"mode": "libreoffice", "reason": "", "previews": previews, "pdf": "fit.pdf",
            "pages": reports, "page_count": count}


def project(ctx, prior):
    """Check rendered content or draw object boundaries if optional software is absent."""
    strategy = ctx.prior(1)["plan"].get("render", "auto")
    deck, expected = ctx.work / prior["deck"], prior["page_count"]
    if expected < 1:
        raise ValueError("The presentation is empty")
    if strategy not in ("auto", "required", "wireframe"):
        raise ValueError("Unknown preview strategy")
    if strategy == "wireframe":
        return wireframes(ctx, deck, expected, "Wireframes requested. Fonts and line breaks remain unverified")
    names = ("soffice.com", "soffice.exe") if os.name == "nt" else ("libreoffice", "soffice")
    locations = [shutil.which(name) for name in names] if os.environ.get("PATH") else []
    tool = next((p for p in locations if p), None)
    if not tool:
        if strategy == "required":
            raise ValueError("Required rendering needs LibreOffice")
        return wireframes(ctx, deck, expected, "LibreOffice unavailable. Only shape positions and sizes were checked")
    try:
        pdf_engine()
    except ValueError as exc:
        if strategy == "required" or not isinstance(exc.__cause__, ImportError):
            raise
        return wireframes(ctx, deck, expected, "PyMuPDF unavailable. Only shape positions and sizes were checked")
    try:
        return render(ctx, tool, deck, expected)
    except subprocess.TimeoutExpired as exc:
        if strategy == "required":
            raise ValueError(f"Required LibreOffice export exceeded {exc.timeout} seconds") from exc
        return wireframes(ctx, deck, expected, f"LibreOffice exceeded {exc.timeout} seconds. Only shape bounds were checked")
    except FileNotFoundError as exc:
        if strategy == "required":
            raise ValueError("Required rendering needs LibreOffice") from exc
        return wireframes(ctx, deck, expected, "LibreOffice unavailable. Only shape positions and sizes were checked")


def hierarchy(checks, base):
    """Compare like pages in safe-area coordinates, independent of the absolute master margins."""
    from mount_content import font_budget
    ordinary = [r for r in checks if r["title_pt"] and r.get("role") not in ("cover", "section")]
    top = median(r["title_y"] - r["safe"][1] for r in ordinary) if ordinary else 0
    typical = median(r["title_pt"] for r in ordinary) if ordinary else 0
    largest = max((r["title_pt"] for r in ordinary), default=0)
    findings = []
    for row in checks:
        size = row["title_pt"]
        if size is None:
            continue
        layout = base["page_layouts"][row["page"] - 1]
        role = row["role"]
        required = max(row["body_max_pt"] + 4, row["table_max_pt"] + 4, 20)
        target = layout["title_pt"]
        reasons = []
        if role == "cover":
            if size < max(largest, 36):
                reasons.append("cover smaller than the content heading or the 36 pt target")
            target = max(target, largest)
        elif role != "section":
            if size < required:
                reasons.append("less than four points above body or table text, or below 20 pt")
            if size < typical - 4 or size < target - 6:
                reasons.append("size below comparable headings")
            if abs(row["title_y"] - row["safe"][1] - top) > base["height"] * 0.045:
                reasons.append("top offset differs from other content pages")
        if not reasons:
            continue
        width, height = row["title_extent"]
        try:
            capacity = font_budget(row["title"], width, height, min(54, max(target, required)), 14)
        except ValueError:
            capacity = size
        findings.append({"page": row["page"], "kind": "hierarchy", "name": "Heading",
                         "title_pt": size, "target_pt": max(size, capacity),
                         "repairable": capacity > size and ("size" in " ".join(reasons) or size < required
                                                          or role == "cover"),
                         "message": f"Slide {row['page']} heading {size:g} pt: " + ", ".join(reasons)})
    return findings


def defects(projection, anomalies):
    problems = {row["page"]: list(row["ink"]["issues"]) for row in projection["pages"]
                if row.get("ink", {}).get("issues")}
    for item in anomalies:
        if item["repairable"]:
            problems.setdefault(item["page"], []).append(item)
    return problems


def repair_copy(source, destination, base, projection, problems, attempt):
    """Patch only targeted slide XML and private chart parts. Stage 3 stays sealed."""
    from lxml import etree as XML
    from mount_content import solid, chart_ground
    changed, actions = {}, {}
    with ZipFile(source) as book:
        order = slide_order(book)
        chart_users = Counter(path for part in order for kind, path in links(book, part).values() if kind == "chart")
        for number, issues in problems.items():
            part = order[number - 1]
            root = XML.fromstring(book.read(part))
            refs = links(book, part)
            layout = base["page_layouts"][number - 1]
            bg = layout["background"]
            ink = max(("FFFFFF", "000000"), key=lambda color: contrast(color, bg))
            log = actions[str(number)] = []
            w, h = projection["pages"][number - 1]["pdf_size"]

            def affects(issue, name, box):
                if issue.get("name"):
                    return issue["name"].split("[", 1)[0] == name
                a, b, c, d = issue["bbox"]
                sx, sy = base["width"] / w, base["height"] / h
                return intersection(box, (a * sx, b * sy, c * sx, d * sy)) > 0

            for obj in root.find("p:cSld/p:spTree", NS):
                if tag(obj) not in ("sp", "graphicFrame"):
                    continue
                name = obj.find("./*/p:cNvPr", NS).get("name")
                if name.startswith("Rule-"):
                    continue
                box = bounds(obj)
                matched = [issue for issue in issues if affects(issue, name, box)]
                if not matched:
                    continue
                chart = obj.find(".//c:chart", NS)
                data = obj
                if chart is not None:
                    _, chart_part = refs[chart.get(RID + "id")]
                    if chart_users[chart_part] != 1:
                        raise ValueError("A shared chart cannot be modified on just one page")
                    data = XML.fromstring(book.read(chart_part))
                styles = [n for n in data.iter() if tag(n) in ("rPr", "defRPr", "endParaRPr")]
                if any(i["kind"] == "contrast" for i in matched):
                    if chart is not None:
                        for region in data.iter():
                            if tag(region) in ("chartSpace", "plotArea", "legend", "title", "dLbls", "dLbl"):
                                chart_ground(region, bg)
                    elif obj.find(".//a:tbl", NS) is not None:
                        for props in obj.findall(".//a:tcPr", NS):
                            solid(props, bg)
                    else:
                        solid(obj.find("p:spPr", NS), bg)
                    for style in styles:
                        solid(style, ink)
                    log.append(f"{name}: explicit #{bg} ground and #{ink} text")
                target = next((i["target_pt"] for i in matched if i["kind"] == "hierarchy"), None)
                if any(i["kind"] in ("overflow", "overlap", "clipping") for i in matched):
                    for style in styles:
                        if style.get("sz"):
                            old = int(style.get("sz"))
                            floor = 1400 if name == "Heading" else 500
                            style.set("sz", str(max(floor, int(old * (0.91 if attempt == 1 else 0.82)))))
                    log.append(f"{name}: reduced text for clipping or overlap")
                elif target is not None:
                    for style in styles:
                        style.set("sz", str(round(target * 100)))
                    log.append(f"{name}: restored {target:g} pt hierarchy")
                if chart is not None:
                    changed[chart_part] = XML.tostring(data, encoding="utf-8", xml_declaration=True, standalone=True)
            if not log:
                raise ValueError(f"Slide {number} defect cannot be repaired in editable content. " + issues[0]["message"])
            changed[part] = XML.tostring(root, encoding="utf-8", xml_declaration=True, standalone=True)
        result = BytesIO()
        with ZipFile(result, "w", compression=ZIP_DEFLATED) as out:
            for name in book.namelist():
                out.writestr(name, changed[name] if name in changed else book.read(name))
    atomic(destination, result.getvalue())
    return actions


def compare_renders(before, after, problems, remaining, actions, attempt):
    pages = sorted(problems)
    unchanged = [row["page"] for row in before["pages"] if row["page"] not in problems]
    matched = all(before["pages"][i - 1]["pixel_sha256"] == after["pages"][i - 1]["pixel_sha256"]
                  for i in unchanged)
    def better(number):
        old = Counter(i["kind"] for i in problems[number])
        new = Counter(i["kind"] for i in remaining.get(number, []))
        if new - old:
            return False
        if old - new:
            return True
        old_ratio = before["pages"][number - 1]["min_contrast"]
        new_ratio = after["pages"][number - 1]["min_contrast"]
        return bool(old["contrast"] and old_ratio is not None and new_ratio is not None and new_ratio > old_ratio)
    return {"attempt": attempt, "pages": pages, "actions": actions, "unchanged_pages": unchanged,
            "zero_regression": matched and not set(unchanged).intersection(remaining),
            "improved": all(better(i) for i in pages), "before": before["pages"], "after": after["pages"]}


def audit_deck(ctx, prior, path, base, art, repaired):
    plan = base["plan"]
    with ZipFile(ctx.source(plan["template"])) as source, ZipFile(path) as package:
        if len(package.namelist()) != len(set(package.namelist())) or package.testzip():
            raise ValueError("Corrupt deck or duplicate package part")
        hashes = fixed(source)
        if hashes != base["protected"] or hashes != fixed(package):
            raise ValueError("A protected part was lost, added or changed")
        inherited = 0
        autofit_conflicts = {}
        for name in package.namelist():
            if not name.endswith(".xml"):
                continue
            root = ET.fromstring(package.read(name))
            resize = [n.tag.split("}")[-1] for n in root.iter()
                      if n.tag in ("{" + NS["a"] + "}normAutofit", "{" + NS["a"] + "}spAutoFit")]
            if name in hashes:
                if resize:
                    inherited += len(resize)
                    autofit_conflicts[name] = resize
            elif resize:
                raise ValueError("Automatic resizing in " + name)
        size = ET.fromstring(package.read("ppt/presentation.xml")).find("p:sldSz", NS)
        if (int(size.get("cx")), int(size.get("cy"))) != (base["width"], base["height"]):
            raise ValueError("Slide canvas changed")
        order = slide_order(package)
        all_parts = {k for k in package.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", k)}
        if len(order) != len(plan["pages"]) or set(order) != all_parts:
            raise ValueError("Unexpected slide count or retained source slide")
        checks = [check_page(package, part, page, i, base, art["assets"], str(ctx.case["case_id"]), i in repaired)
                  for i, (part, page) in enumerate(zip(order, plan["pages"]), 1)]
    notes = "\n\n".join(f"## Slide {row['page']} — {row['title']}\n\n{row['notes']}" for row in checks) + "\n"
    if (ctx.work / prior["notes"]).read_bytes() != notes.encode("utf-8"):
        raise ValueError("The exported notes differ from the embedded scripts")
    if plan.get("migration"):
        from delta_migration import extract_pages
        original, _ = extract_pages(ctx.source(plan["source"]), plan["source"])
        if plan["pages"] != original:
            raise ValueError("Page evidence does not cover every source object")
        for row, page in zip(checks, original):
            row["source"] = {"path": plan["source"], "sha256": ctx.sources[plan["source"]],
                             "slide": page["source_slide"], "part": page["source_part"],
                             "text_ids": page["source_text_ids"]}
    else:
        external = "fit.json" in ctx.pins
        location = "fit.json" if external else "case.json"
        source_hash = ctx.pins[location] if external else ctx.sources[location]
        origins = plan.get("page_origins", list(range(len(checks))))
        for row, origin in zip(checks, origins):
            row["source"] = {"path": location, "sha256": source_hash,
                             "pointer": ("/fit" if "fit" in ctx.case else "") + "/pages/" + str(origin)}

    from map_frame import validate_provenance
    for row, page in zip(checks, plan["pages"]):
        evidence = validate_provenance(ctx, page)
        if evidence is not None:
            row["provenance"] = evidence
    return checks, notes, hashes, inherited, autofit_conflicts


def quality_summary(projection, anomalies, checks, hashes, inherited):
    rendered = projection["mode"] == "libreoffice"
    pages = projection["pages"]
    return {
        "overflow_pages": sum(bool(r["ink"]["overflow_count"]) for r in pages) if rendered else None,
        "text_overlaps": sum(r["ink"]["overlap_count"] for r in pages) if rendered else None,
        "low_contrast_spans": sum(len(r["low_contrast_spans"]) for r in pages) if rendered else None,
        "low_contrast_cells": sum(r["ink"]["low_contrast_cells"] for r in pages) if rendered else None,
        "rendered_spans": sum(r["ink"]["spans_checked"] for r in pages) if rendered else None,
        "render_min_contrast": min((r["min_contrast"] for r in pages if r.get("min_contrast") is not None),
                                   default=None),
        "title_anomaly_pages": len({row["page"] for row in anomalies}),
        "max_aspect_error": max(row["aspect_error"] or 0 for row in checks),
        "protected_parts": len(hashes), "inherited_autofit_count": inherited, "autofit_count": 0,
    }


def inspect(ctx, prior):
    """Verify each slide and its evidence, then project and recheck any targeted edits."""
    base, art = ctx.prior(1), ctx.prior(2)
    plan = base["plan"]
    path = ctx.work / prior["deck"]
    if digest(path) != prior["deck_sha256"]:
        raise ValueError("The mounted deck has changed")
    checks, notes, hashes, inherited, autofit_conflicts = audit_deck(ctx, prior, path, base, art, set())
    projection = project(ctx, prior)
    anomalies = hierarchy(checks, base)
    repair_log, repaired = [], set()
    if projection["mode"] == "libreoffice":
        problems = defects(projection, anomalies)
        for attempt in range(1, 3):
            if not problems:
                break
            candidate = ctx.work / f"repair-{attempt}.pptx"
            actions = repair_copy(path, candidate, base, projection, problems, attempt)
            repaired.update(problems)
            ctx.pin(candidate.name)
            new_checks, _, _, _, _ = audit_deck(ctx, prior, candidate, base, art, repaired)
            new_anomalies = hierarchy(new_checks, base)
            after = project(ctx, dict(prior, deck=candidate.name))
            if after["mode"] != "libreoffice":
                raise ValueError("Cannot certify a repair without a second PDF. " + after["reason"])
            remaining = defects(after, new_anomalies)
            entry = compare_renders(projection, after, problems, remaining, actions, attempt)
            entry["before_titles"] = anomalies
            entry["after_titles"] = new_anomalies
            repair_log.append(entry)
            if not entry["zero_regression"] or not entry["improved"] or (attempt == 2 and remaining):
                save(ctx.work / "repair_failure.json", {"repair_log": repair_log, "remaining": remaining})
                reason = next((item["message"] for group in remaining.values() for item in group),
                              "A previously accepted page changed")
                raise ValueError("Rendered repair failed its independent comparison. " + reason)
            checks, anomalies, projection, path = new_checks, new_anomalies, after, candidate
            problems = remaining
    metrics = quality_summary(projection, anomalies, checks, hashes, inherited)
    review = [
        "Confirm station identities, sampling windows, uncertainty and the scientific interpretation against the paper.",
        "Review raster labels, complex vectors, groups and animations in the original. These have no complete text audit.",
        "Check gradients, photos and overlapping layers by eye. Local pixel samples cannot certify an entire image.",
        "Check substituted fonts and scientific symbols in the presentation software used for delivery.",
    ]
    if projection["reason"]:
        review.append("Wireframe only. Rendered contrast, text clipping and overlap remain unverified.")
    inherited_notes = []
    for row in projection["pages"]:
        for item in row.get("inherited_render_warnings", []):
            ratio = item["ratio"]
            measurement = (f"{item['foreground']} on {item['background']}, {ratio:.3f}:1" if ratio is not None
                           else "no visible pixels to measure")
            inherited_notes.append(f"Page {item['page']} inherited {item['kind']} — {item['text']!r} "
                                   f"({measurement}). Review {item['reason']}.")
    review.extend(inherited_notes)
    report = {"render_mode": projection["mode"], "preview_limitations": projection["reason"],
              "repair_log": repair_log, "title_hierarchy_anomalies": anomalies, "quality_summary": metrics,
              "manual_review": review, "render_checks": projection["pages"], "pages": checks,
              "page_count": len(checks), "protected": hashes, "safe": base["safe"],
              "min_contrast": min((row["min_contrast"] for row in checks if row["min_contrast"] is not None),
                                  default=None),
              "background": base["background"], "background_type": base.get("background_type", "solid"),
              "background_luminance": base.get("background_luminance"),
              "colors": art["colors"], "adjustments": art["adjustments"],
              "max_aspect_error": metrics["max_aspect_error"], "autofit_count": 0,
              "inherited_autofit_count": inherited, "autofit_conflicts": autofit_conflicts, "deck_sha256": digest(path),
              "elapsed_seconds": round(max(0, time.time() - base["started_at"]), 3)}
    all_warnings = ["Adjusted " + item["field"] + " to preserve text contrast." for item in art["adjustments"]]
    for item in (list(base.get("warnings", [])) + list(prior.get("warnings", []))
                 + [a["message"] for a in anomalies] + inherited_notes + [projection["reason"]]):
        if item and item not in all_warnings:
            all_warnings.append(item)
    if inherited:
        msg = f"Preserved {inherited} inherited sizing settings in the original design."
        if msg not in all_warnings:
            all_warnings.append(msg)
    report["warnings"] = all_warnings
    save(ctx.work / "fit_audit.json", report)
    ctx.pin("fit_audit.json")
    product = plan["product"]
    atomic(ctx.out / product, path.read_bytes())
    if digest(ctx.out / product) != report["deck_sha256"]:
        raise ValueError("Exported file does not match the audited file")
    atomic(ctx.out / "speaker_notes.md", notes.encode("utf-8"))
    save(ctx.out / "evidence_map.json", {"case_id": ctx.case["case_id"], "deck": product,
                                        "deck_sha256": report["deck_sha256"], "page_count": len(checks),
                                        "template": plan["template"], "sources": ctx.sources, "pages": checks})
    artifacts = [product, "speaker_notes.md", "evidence_map.json"]
    requested = requested_files(ctx.case) | (allowed_files(ctx.case) or set())
    media = {name: name for name in projection["previews"] if name in requested}
    pdf = pdf_destination(ctx.case, product)
    if projection["pdf"] and pdf:
        media[pdf] = projection["pdf"]
    for name, filename in media.items():
        atomic(ctx.out / name, (ctx.work / filename).read_bytes())
        if digest(ctx.out / name) != ctx.pins[filename]:
            raise ValueError("Preview verification failed for " + name)
        artifacts.append(name)
    if "fit_audit.json" in requested:
        save(ctx.out / "fit_audit.json", report)
        artifacts.append("fit_audit.json")
    counts = {kind + "_count": sum(int(kind in row) + sum(obj["kind"] == kind for obj in row.get("exhibits", []))
                                    for row in checks) for kind in ("chart", "picture", "table")}
    return dict(report, deck=product, artifacts=artifacts, speaker_notes="speaker_notes.md",
                evidence_map="evidence_map.json", migration=bool(plan.get("migration")), **counts)


if __name__ == "__main__":
    run_stage(4, inspect)
