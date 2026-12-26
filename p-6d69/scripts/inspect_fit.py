import sys; sys.dont_write_bytecode = True

import hashlib
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import secrets
from contextlib import contextmanager
from io import BytesIO
import re

from map_frame import allowed_files, atomic, case_fields, digest, run_stage, requested_files, save
from lift_art import chart_spec, speaker_text

import posixpath
import xml.etree.ElementTree as ET


@contextmanager
def scratch_area():
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def unquote(value):
    """Read UTF-8 percent escapes in local OOXML package relationships."""
    raw = re.sub(rb"%([0-9a-fA-F]{2})", lambda m: bytes([int(m[1], 16)]), value.encode("utf-8"))
    return raw.decode("utf-8")

from zipfile import ZipFile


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


def audit_table(shape, spec, bg, ratios):
    table = shape.find(".//a:tbl", NS)
    rows = table.findall("a:tr", NS)
    expected = [spec["head"]] + spec["body"]
    props = table.find("a:tblPr", NS)
    if len(rows) != len(expected) or len(props) != 1 or props.find("a:noFill", NS) is None:
        raise ValueError("Incorrect row count or table background inheritance")
    for row, values in zip(rows, expected):
        cells = row.findall("a:tc", NS)
        if len(cells) != len(values):
            raise ValueError("Table width mismatch")
        for cell, value in zip(cells, values):
            props = cell.find("a:tcPr", NS)
            if (props.find("a:noFill", NS) is not None) != spec.get("transparent", True):
                raise ValueError("Cell transparency changed")
            lettering(cell.find("a:txBody", NS), paint(props, bg), str(value), ratios)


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
    if ground != bg:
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
    bodies = [text(shape) for shape in notes.findall(".//p:sp", NS)
              if shape.find(".//p:ph[@type='body']", NS) is not None]
    if bodies != [speaker_text(page)]:
        raise ValueError("Speaker notes differ from the approved page script")
    return bodies[0]


def audit_transfer(package, refs, obj, source, size, bg, ratios, assets):
    expected = source["kind"]
    if expected == "picture":
        asset = assets[source["picture"]]
        error = audit_image(package, refs, obj, asset, size)
        return dict(source, aspect_error=error, locator=asset["locator"], sha256=asset["sha256"])
    if expected == "table":
        audit_table(obj, source["table"], bg, ratios)
        return source
    element = obj.find(".//c:chart", NS)
    kind, part = refs[element.get(RID + "id")]
    spec = source["chart"]
    if kind != "chart" or hashlib.sha256(package.read(part)).hexdigest() != spec["sha256"]:
        raise ValueError("The source plot, data cache or category axis was modified")
    books = [hashlib.sha256(package.read(name)).hexdigest() for relation, name in links(package, part).values()
             if relation == "package"]
    if sorted(books) != sorted(spec["workbooks"]):
        raise ValueError("An embedded workbook changed during migration")
    return dict(source, chart_part=part)


def check_page(package, part, page, index, base, assets, identifier):
    root = ET.fromstring(package.read(part))
    refs = links(package, part)
    if [path for kind, path in refs.values() if kind == "slideLayout"] != [base["layout_part"]]:
        raise ValueError("The linked layout changed")
    slots = {(n.get("idx", "0"), n.get("type", "obj")) for n in
             ET.fromstring(package.read(base["layout_part"])).findall(".//p:ph", NS)}
    if (root.find("p:cSld/p:bg", NS) is not None
            or root.get("showMasterSp", "1") in ("0", "false")):
        raise ValueError("Hidden master or background override")
    if index == 1:
        visible = [text(root)]
        for layer in [base["layout_part"]] + ([base["master_part"]] if base["master_visible"] else []):
            tree = ET.fromstring(package.read(layer))
            visible.extend(text(n) for n in tree.findall(".//p:sp", NS) + tree.findall(".//p:graphicFrame", NS)
                           if n.find(".//p:ph", NS) is None)
        if identifier.casefold() in "\n".join(visible).casefold():
            raise ValueError("The cover or inherited master displays the case identifier")
    moved = base["plan"].get("migration", False)
    titles = {"Heading": page["title"]} if page["title"] else {}
    titles.update({f"Line-{i}": v for i, v in enumerate(page.get("lines", []), 1)})
    bg = base["background"]
    ratios, distortion, exhibits = [], None, []
    detail = {"notes": audit_notes(package, refs, page), "slide_part": part, "lines": page.get("lines", [])}
    if moved:
        detail["exhibits"] = []
    for obj in root.find("p:cSld/p:spTree", NS):
        if tag(obj) in ("nvGrpSpPr", "grpSpPr"):
            continue
        name = obj.find("./*/p:cNvPr", NS).get("name")
        size = geometry(obj, base["safe"])
        markers = obj.findall(".//p:ph", NS)
        if markers:
            key = (markers[0].get("idx", "0"), markers[0].get("type", "obj"))
            kinds = {"title", "ctrTitle"} if name == "Heading" else {"body", "subTitle", "obj"}
            if (len(markers) != 1 or key not in slots or key[1] not in kinds or name not in titles
                    or not text(obj).strip() or obj.find("p:spPr/a:xfrm", NS) is None):
                raise ValueError("Unbound, empty or unpositioned template placeholder")
            slots.remove(key)
        if tag(obj) == "sp" and name in titles:
            props = obj.find("p:txBody/a:bodyPr", NS)
            if props is None or props.get("wrap") != "square" or props.get("anchor") != "ctr":
                raise ValueError("Text must wrap within the vertically centered frame")
            if name == "Heading" and any(not 1400 <= int(run.get("sz", 0)) <= 2800
                                         for run in obj.findall(".//a:rPr", NS)):
                raise ValueError("Heading size outside the 14–28 pt range")
            ground = paint(obj.find("p:spPr", NS), bg)
            lettering(obj.find("p:txBody", NS), ground, titles.pop(name), ratios)
        elif moved and name.startswith("Source-"):
            expected = page["exhibits"][len(detail["exhibits"])]
            if name != f"Source-{len(detail['exhibits']) + 1}-{expected['kind']}":
                raise ValueError("Source exhibit order changed")
            field = audit_transfer(package, refs, obj, expected, size, bg, ratios, assets)
            detail["exhibits"].append(field)
            if "aspect_error" in field:
                distortion = max(distortion or 0, field["aspect_error"])
        elif tag(obj) == "graphicFrame" and name == "Readings":
            audit_table(obj, page["table"], bg, ratios)
            detail["table"] = page["table"]
            exhibits.append("table")
        elif tag(obj) == "graphicFrame" and name == "Station chart":
            detail["chart"] = audit_chart(package, refs, obj, page["chart"], bg, ratios)
            exhibits.append("chart")
        elif tag(obj) == "pic" and name == "Evidence":
            distortion = audit_image(package, refs, obj, assets[page["picture"]], size)
            asset = assets[page["picture"]]
            detail["picture"] = {k: asset[k] for k in ("source", "locator", "sha256", "width", "height")}
            exhibits.append("picture")
        elif tag(obj) != "sp" or not name.startswith("Rule-") or text(obj):
            raise ValueError("Unplanned object " + name)
    if (titles or (not ratios and not moved) or exhibits != [k for k in ("picture", "table", "chart") if k in page]
            or len(detail.get("exhibits", [])) != len(page.get("exhibits", []))):
        raise ValueError("Missing content or unexpected figure count")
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


def visible_frames(deck):
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise ValueError("Text frame inspection requires python-pptx") from exc
    slides = Presentation(str(deck))
    pages = []
    for page in slides.slides:
        frames = []
        for shape in page.shapes:
            if not (shape.name in ("Claim", "Heading") or shape.name.startswith(("Point-", "Line-"))):
                continue
            if not shape.has_text_frame or not shape.text.strip() or shape.rotation:
                continue
            x, y, w, h = shape.left, shape.top, shape.width, shape.height
            if None not in (x, y, w, h):
                frames.append((shape.name, shape.text, (x / slides.slide_width, y / slides.slide_height,
                              (x + w) / slides.slide_width, (y + h) / slides.slide_height)))
        pages.append(frames)
    return pages


def inspect_ink(page, frames):
    """Check the rendered PDF for overflow, overlapping words and missing text."""
    import unicodedata
    def norm(value):
        return "".join(unicodedata.normalize("NFKC", value).split()).replace("\u00ad", "")
    number = page.number + 1
    width, height = page.rect.width, page.rect.height
    words = sorted(page.get_text("words", clip=(-width, -height, 2 * width, 2 * height)),
                   key=lambda word: word[1])
    active = []
    for word in words:
        x0, y0, x1, y1 = word[:4]
        if x0 < -2 or y0 < -2 or x1 > width + 2 or y1 > height + 2:
            raise ValueError(f"Text outside page {number} bounds {word[4]!r}")
        active = [other for other in active if other[3] > y0]
        for other in active:
            if other[5:7] == word[5:7]:
                continue
            left, top, right, bottom = other[:4]
            overlap = max(0, min(x1, right) - max(x0, left)) * (min(y1, bottom) - y0)
            area = min((x1 - x0) * (y1 - y0), (right - left) * (bottom - top))
            if area > 0 and overlap > 0.6 * area:
                raise ValueError(f"Text overlap on page {number} between {other[4]!r} and {word[4]!r}")
        active.append(word)
    for name, expected, box in frames:
        x0, y0, x1, y1 = box
        actual = page.get_textbox((x0 * width - 3, y0 * height - 3, x1 * width + 3, y1 * height + 3))
        if norm(expected) not in norm(actual):
            raise ValueError(f"Page {number} text frame {name} has clipped or missing words")
    return {"words_checked": len(words), "frames_checked": len(frames), "page": number}


def render(ctx, tool, deck, count):
    frames = visible_frames(deck)
    engine = pdf_engine()
    # LibreOffice can silently skip export when a Windows profile path is too deep.
    with scratch_area() as temp, scratch_area() as profile_dir:
        folder = Path(temp).resolve()
        profile = profile_dir.resolve().as_uri()
        command = [tool, "-env:UserInstallation=" + profile, "--headless", "--norestore", "--nolockcheck",
                   "--nologo", "--nodefault", "--convert-to", "pdf:impress_pdf_Export",
                   "--outdir", str(folder), str(deck)]
        proc = subprocess.run(command, cwd=folder, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=int(os.environ.get("SOFFICE_TIMEOUT", "90")),
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        pdf = folder / (deck.stem + ".pdf")
        if proc.returncode != 0 or not pdf.is_file() or pdf.stat().st_size == 0:
            raise ValueError(f"LibreOffice did not produce a usable PDF, exit code {proc.returncode}")
        previews, reports = [], []
        with engine.open(str(pdf)) as doc:
            if doc.page_count != count:
                raise ValueError(f"Expected {count} slides but found {doc.page_count} PDF pages")
            for number, page in enumerate(doc, 1):
                dpi = min(144, int(72 * 3000 / max(page.rect.width, page.rect.height)))
                if dpi < 1:
                    raise ValueError("Canvas exceeds the supported render size")
                pix = page.get_pixmap(dpi=dpi, colorspace=engine.csRGB, alpha=False)
                if pix.is_unicolor and not source_separator(ctx, number):
                    raise ValueError(f"Page {number} rendered as a solid color")
                previews.append(write_preview(ctx, number, pix.tobytes("png")))
                reports.append({"page": number, "width": pix.width, "height": pix.height, "dpi": dpi,
                                "text_chars": len(page.get_text().strip()),
                                "ink": inspect_ink(page, frames[number - 1])})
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


def inspect(ctx, prior):
    """Independently verify XML, template identity, row order, text and per-cell contrast."""
    base, art = ctx.prior(1), ctx.prior(2)
    plan = base["plan"]
    path = ctx.work / prior["deck"]
    with ZipFile(ctx.source(plan["template"])) as source, ZipFile(path) as package:
        if len(package.namelist()) != len(set(package.namelist())) or package.testzip():
            raise ValueError("Corrupt deck or duplicate package part")
        hashes = fixed(source)
        if hashes != base["protected"] or hashes != fixed(package):
            raise ValueError("A protected part was lost, added or changed")
        inherited = 0
        for name in package.namelist():
            if not name.endswith(".xml"):
                continue
            root = ET.fromstring(package.read(name))
            resize = sum(n.tag in ("{" + NS["a"] + "}normAutofit", "{" + NS["a"] + "}spAutoFit") for n in root.iter())
            if plan.get("migration") and name in hashes:
                inherited += resize
            elif resize:
                raise ValueError("Automatic resizing in " + name)
        size = ET.fromstring(package.read("ppt/presentation.xml")).find("p:sldSz", NS)
        if (int(size.get("cx")), int(size.get("cy"))) != (base["width"], base["height"]):
            raise ValueError("Slide canvas changed")
        order = slide_order(package)
        all_parts = {k for k in package.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", k)}
        if len(order) != len(plan["pages"]) or set(order) != all_parts:
            raise ValueError("Unexpected slide count or retained source slide")
        checks = [check_page(package, part, page, i, base, art["assets"], str(ctx.case["case_id"]))
                  for i, (part, page) in enumerate(zip(order, plan["pages"]), 1)]
    if digest(path) != prior["deck_sha256"]:
        raise ValueError("The mounted deck has changed")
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
        for row in checks:
            row["source"] = {"path": location, "sha256": source_hash,
                             "pointer": ("/fit" if "fit" in ctx.case else "") + "/pages/" + str(row["page"] - 1)}
    projection = project(ctx, prior)
    report = {"render_mode": projection["mode"], "preview_limitations": projection["reason"],
              "render_checks": projection["pages"], "pages": checks, "page_count": len(checks), "protected": hashes,
              "safe": base["safe"], "min_contrast": min((row["min_contrast"] for row in checks
                                                        if row["min_contrast"] is not None), default=None),
              "background": base["background"], "colors": art["colors"], "adjustments": art["adjustments"],
              "max_aspect_error": max(row["aspect_error"] or 0 for row in checks),
              "autofit_count": 0, "inherited_autofit_count": inherited, "deck_sha256": digest(path)}
    report["warnings"] = ["Adjusted " + item["field"] + " to preserve text contrast."
                          for item in art["adjustments"]]
    if inherited:
        report["warnings"].append(f"Preserved {inherited} inherited sizing settings in the original design.")
    product = plan["product"]
    atomic(ctx.out / product, path.read_bytes())
    if digest(ctx.out / product) != report["deck_sha256"]:
        raise ValueError("Exported file does not match the audited file")
    atomic(ctx.out / "speaker_notes.md", notes.encode("utf-8"))
    save(ctx.out / "evidence_map.json", {"case_id": ctx.case["case_id"], "deck": product,
                                        "deck_sha256": report["deck_sha256"], "page_count": len(checks),
                                        "template": plan["template"], "sources": ctx.sources, "pages": checks})
    artifacts = [product, "speaker_notes.md", "evidence_map.json"]
    fields = case_fields(ctx.case)
    requested = requested_files(ctx.case) | (allowed_files(ctx.case) or set())
    media = {name: name for name in projection["previews"] if name in requested}
    if projection["pdf"] and (fields.keys() & {"deck_pdf", "pdf"} or
                              any(name.lower().endswith(".pdf") for name in requested)):
        media[projection["pdf"]] = projection["pdf"]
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
