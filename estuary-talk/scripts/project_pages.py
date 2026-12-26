import sys; sys.dont_write_bytecode = True

import argparse
import hashlib
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from decimal import Decimal
from io import BytesIO
from mine_pages import atomic, digest, extract, passage, pdf_engine, requested_files, run_stage, save
from estuary_hydro_evidence import audit_contrast
from pathlib import Path
import secrets
from contextlib import contextmanager
from zipfile import ZipFile


@contextmanager
def scratch_area():
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def write_preview(ctx, index, data):
    name = f"page-{index}.png"
    atomic(ctx.work / name, data)
    ctx.pin(name)
    return name


def wireframes(ctx, path, expected, reason, verify=False):
    try:
        from PIL import Image, ImageDraw
        from pptx import Presentation
    except ImportError as exc:
        raise ValueError("Wireframe previews require Pillow and python-pptx") from exc
    deck = Presentation(str(path))
    if len(deck.slides) != expected:
        raise ValueError("PPTX slide count differs from the storyboard")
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
        if not objects:
            raise ValueError(f"Slide {i} has no verifiable content")
        pen.text((6, 3), f"WIREFRAME ONLY  /  {i}", fill="#B53828")
        buffer = BytesIO()
        frame.save(buffer, format="PNG")
        if verify:
            name = f"page-{i}.png"
            if (ctx.work / name).read_bytes() != buffer.getvalue():
                raise ValueError(f"Wireframe does not match the final deck on page {i}")
            previews.append(name)
        else:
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
                              timeout=int(os.environ.get("SOFFICE_TIMEOUT", "90")), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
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
                if pix.is_unicolor:
                    raise ValueError(f"Page {number} rendered as a solid color")
                previews.append(write_preview(ctx, number, pix.tobytes("png")))
                reports.append({"page": number, "width": pix.width, "height": pix.height, "dpi": dpi,
                                "text_chars": len(page.get_text().strip()),
                                "ink": inspect_ink(page, frames[number - 1])})
        atomic(ctx.work / "talk.pdf", pdf.read_bytes())
        ctx.pin("talk.pdf")
    return {"mode": "libreoffice", "reason": "", "previews": previews, "pdf": "talk.pdf",
            "pages": reports, "page_count": count}


def project(ctx, prior):
    """Render with an isolated office profile or draw shape outlines from the deck."""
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
            raise ValueError(f"Required LibreOffice export timed out after {exc.timeout} seconds") from exc
        reason = f"LibreOffice timed out after {exc.timeout} seconds. Preview covers geometry only."
        return dict(wireframes(ctx, deck, expected, reason), warnings=[reason])


NS = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
RID = "{" + NS["r"] + "}"
NUMBER = re.compile(r"(?<![A-Za-z0-9_.])(?:[+\-−]?\d+(?:\.\d+)?|[+\-−]?\.\d+)(?:[eE][+\-]?\d+)?(?!\d)")
UNIT = re.compile(r"(?<![A-Za-z])(?:[pnumkμµ]?(?:mol|g)/[mμµ]?L|[pnumkμµ]?(?:mol|g)\s*[· ]?L[⁻−-]¹?"
                  r"|[μµum]?S/cm|mg|[uµμ]g|ng|ppm|ppb|NTU|°[CF]|K|mm|cm|m³/s|m/s|%|‰)(?![A-Za-z])")
SCHEMATIC = r"\bschematic\b|\bconceptual\b|\u793a\u610f|\u6982\u5ff5\u56fe"
BASELINE = r"\bbaseline\b|\bprior work\b|\bprevious(?:ly)? published\b|\u57fa\u7ebf|\u524d\u4eba|\u65e2\u6709\u7814\u7a76"
MODEL = r"\bmodel(?:ed|led)?\b|\bsimulat(?:ed|ion)\b|\bpredict(?:ed|ion)\b|\u6a21\u578b|\u9884\u6d4b|\u6a21\u62df"
OWN = r"\b(?:our|we|this study|this work)\b|\u6211\u4eec|\u672c\u6587|\u672c\u5de5\u4f5c|\u672c\u7814\u7a76|\u9996\u6b21\u63d0\u51fa"
MEASURED = r"\b(?:measured|observed|sampled|experimental data)\b|\u5b9e\u6d4b|\u89c2\u6d4b\u503c|\u91c7\u6837\u7ed3\u679c"
QUALIFIERS = (
    r"\b(?:approx(?:imately)?\.?|about|roughly)\b|\u5927\u7ea6|\u7ea6\u4e3a|\u8fd1\u4f3c",
    r"\brelative(?:ly)?\b|\u76f8\u5bf9", r"\bnormalized\b|\bnormalised\b|\u5f52\u4e00\u5316",
    r"\bestimated\b|\u4f30\u8ba1|\u4f30\u7b97", r"\bmedian\b|\u4e2d\u4f4d\u6570", r"\bdissolved\b|\u6eb6\u89e3",
    r"\bnot (?:statistically )?significant\b|\u65e0\u663e\u8457|\u4e0d\u663e\u8457|\u672a\u89c1\u663e\u8457",
    r"\bbelow (?:the )?(?:LOD|detection limit)\b|\u4f4e\u4e8e\u68c0\u51fa\u9650",
)


def xml(archive, part):
    return ET.fromstring(archive.read(part))


def links(archive, part):
    folder, name = posixpath.split(part)
    data = xml(archive, posixpath.join(folder, "_rels", name + ".rels"))
    found = {}
    for link in data:
        if link.get("TargetMode") == "External":
            continue
        target = posixpath.normpath(posixpath.join(folder, link.get("Target"))).lstrip("/")
        if target.startswith("../") or link.get("Id") in found:
            raise ValueError("Unsafe or duplicate package reference")
        found[link.get("Id")] = (link.get("Type").split("/")[-1], target)
    return found


def single(items, name):
    items = list(items)
    if len(items) != 1:
        raise ValueError("Expected one " + name)
    return items[0]


def cover_inheritance(archive, part, identifier):
    """Check fixed text inherited from both the layout and the master."""
    for relationship in ("slideLayout", "slideMaster"):
        part = single((target for kind, target in links(archive, part).values()
                       if kind == relationship), "cover layout relationship")
        layer = xml(archive, part)
        for shape in layer.findall(".//p:sp", NS) + layer.findall(".//p:graphicFrame", NS):
            if shape.find(".//p:ph", NS) is not None:
                continue
            if identifier.casefold() in text_of(shape).casefold():
                raise ValueError("The cover layout or master exposes the case identifier")
        if layer.get("showMasterSp") in ("0", "false"):
            break


def text_of(node):
    return "\n".join("".join(t.text or "" for t in p.findall(".//a:t", NS))
                     for p in node.findall(".//a:p", NS)).strip()


def extract_cache(series, path):
    pts = series.findall(path + ".//c:pt", NS)
    if [int(p.get("idx")) for p in pts] != list(range(len(pts))):
        raise ValueError("Chart cache point order is incomplete")
    return [p.findtext("c:v", namespaces=NS) for p in pts]


def decimals(values):
    result = [Decimal(str(value).replace("−", "-")) for value in values]
    if not all(v.is_finite() for v in result):
        raise ValueError("Non-finite measurement")
    return result


def verify_sheet(data, spec):
    with ZipFile(BytesIO(data)) as book:
        sheet = xml(book, "xl/worksheets/sheet1.xml")
        shared = []
        if "xl/sharedStrings.xml" in book.namelist():
            shared = ["".join(el.text or "" for el in node.findall(".//x:t", NS))
                      for node in xml(book, "xl/sharedStrings.xml")]
        cells = {}
        for cell in sheet.findall(".//x:c", NS):
            value = cell.findtext("x:v", namespaces=NS)
            if cell.get("t") == "s":
                value = shared[int(value)]
            if cell.get("t") == "inlineStr":
                value = "".join(n.text or "" for n in cell.findall(".//x:t", NS))
            if value is not None:
                cells[cell.get("r")] = value
        if cells.get("B1") != spec["series"]:
            raise ValueError("Embedded workbook series name mismatch")
        for i, (category, number) in enumerate(zip(spec["categories"], spec["values"]), 2):
            if cells["A" + str(i)] != str(category) or decimals([cells["B" + str(i)]]) != decimals([number]):
                raise ValueError("The embedded workbook differs from the proposed measurements")


def verify_chart(archive, name, spec):
    diagram = xml(archive, name)
    series = single(diagram.findall(".//c:barChart/c:ser", NS), "native bar series")
    categories = extract_cache(series, "c:cat/")
    numbers = extract_cache(series, "c:val/")
    label = single(extract_cache(series, "c:tx/"), "series name")
    units = text_of(single(diagram.findall(".//c:valAx/c:title", NS), "measurement axis unit"))
    if (categories != list(map(str, spec["categories"])) or decimals(numbers) != decimals(spec["values"])
            or units != spec["unit"] or label != spec["series"]):
        raise ValueError("Native chart categories, values, units or series differ from the evidence")
    if any(number < 0 for number in decimals(numbers)):
        setting = series.find("c:invertIfNegative", NS)
        if setting is None or setting.get("val") not in ("0", "false"):
            raise ValueError("Negative bar inversion must be disabled")
    ref = single(diagram.findall(".//c:externalData", NS), "embedded data relationship")
    kind, target = links(archive, name)[ref.get(RID + "id")]
    if kind != "package":
        raise ValueError("Chart data is not embedded")
    verify_sheet(archive.read(target), spec)
    return [label, units] + categories + numbers


def verify_slide(archive, part, slide, crops):
    page = xml(archive, part)
    refs = links(archive, part)
    expected = {"Claim": slide["claim"]}
    expected.update({f"Point-{i}": t for i, t in enumerate(slide.get("points", []), 1)})
    actual, content, visual = {}, [], []
    for shape in page.findall("p:cSld/p:spTree/*", NS):
        label = shape.find("./*/p:cNvPr", NS)
        if label is None:
            continue
        name = label.get("name")
        if shape.tag.endswith("}sp"):
            words = text_of(shape)
            if words:
                if name in actual:
                    raise ValueError("Duplicate text frame name")
                actual[name] = words
                content.append(words)
        elif shape.tag.endswith("}pic"):
            visual.append("figure")
            rel = shape.find(".//a:blip", NS).get(RID + "embed")
            data = archive.read(refs[rel][1])
            if name != "Figure" or hashlib.sha256(data).hexdigest() != crops[slide["crop"]]["sha256"]:
                raise ValueError("Picture differs from its registered evidence crop")
        elif shape.find(".//c:chart", NS) is not None:
            visual.append("chart")
            chart_id = shape.find(".//c:chart", NS).get(RID + "id")
            if name != "Plot" or refs[chart_id][0] != "chart":
                raise ValueError("The expected native chart object is missing")
            content.extend(verify_chart(archive, refs[chart_id][1], slide["chart"]))
        elif shape.find(".//a:tbl", NS) is not None:
            visual.append("table")
            table = slide["table"]
            rows = [[text_of(cell) for cell in row.findall("a:tc", NS)]
                    for row in shape.findall(".//a:tbl/a:tr", NS)]
            if name != "Grid" or rows != [list(map(str, row)) for row in [table["headers"]] + table["rows"]]:
                raise ValueError("Table measurements or units differ from the storyboard")
            content.extend(s for row in rows for s in row)
        elif shape.tag.split("}")[-1] not in ("nvGrpSpPr", "grpSpPr"):
            raise ValueError("Unexpected compound object")
    if actual != expected or visual != ([] if slide["kind"] in ("claim", "cover") else [slide["kind"]]):
        raise ValueError("Final title, points or chart type differ from the plan")
    notes_part = single((v for k, v in refs.values() if k == "notesSlide"), "notes slide")
    notes = xml(archive, notes_part)
    body = single((obj for obj in notes.findall(".//p:sp", NS)
                   if obj.find(".//p:ph[@type='body']", NS) is not None), "notes body")
    if text_of(body) != slide["notes"].strip():
        raise ValueError("Speaker notes do not match the plan")
    return "\n".join(content), text_of(body)


def confirm_groups(page, cited):
    """Verify category-value assignments within distinct station clauses."""
    if page["kind"] == "chart":
        chart = page["chart"]
        groups = [(label, [number]) for label, number in zip(chart["categories"], chart["values"])]
    elif page["kind"] == "table":
        groups = [(str(row[0]), list(row[1:])) for row in page["table"]["rows"]]
    else:
        return
    clauses = re.split(r"\s+(?:and|while|versus|whereas|but)\s+|[。；;，\n]|(?<!\d),\s+|\.\s+", cited, flags=re.I)
    labels = [label for label, _ in groups]
    for label, cells in groups:
        if label.isdigit() and label.startswith("0") and not re.search(r"(?<!\d)" + label + r"(?!\d)", cited):
            raise ValueError("The source does not confirm the leading zeros in a station code")
        def mentions(text, word):
            return bool(re.search(r"(?<![A-Za-z0-9_])" + re.escape(word) + r"(?![A-Za-z0-9_])", text, re.I))
        matches = [s for s in clauses if mentions(s, label)]
        if len(matches) != 1 or any(mentions(matches[0], other) for other in labels if other != label):
            continue
        evidence = set(decimals(NUMBER.findall(matches[0])))
        values = set(decimals(number for cell in cells for number in NUMBER.findall(str(cell))))
        if evidence and not values.issubset(evidence):
            raise ValueError("Station assignment differs for " + label)


def scientific_text(page, visible, notes, documents):
    evidence = page["evidence"]
    for link in evidence:
        source = link["source"]
        origin = documents[source][link["page"] - 1]["text"]
        anchor = passage(origin, link["quote"], source.lower().endswith(".pdf"))
        if anchor is None or any(link.get(key) != value for key, value in anchor.items()):
            raise ValueError("The cited location differs from the source paper")
        quote = anchor["normalized_quote"]
        if any(term.casefold() not in visible.casefold() for term in link.get("protect", [])):
            raise ValueError("A visible qualifier was lost")
        if link["role"] != "schematic" and re.search(SCHEMATIC, quote, re.I):
            raise ValueError("Schematic evidence type mismatch")
        if link["role"] != "baseline" and re.search(BASELINE, quote, re.I):
            raise ValueError("Distinguish the previous baseline from the present observation")
    cited = "\n".join(link["normalized_quote"] for link in evidence)
    confirm_groups(page, cited)
    roles = {link["role"] for link in evidence}
    spoken = visible + "\n" + notes
    if "schematic" in roles:
        if not re.search(SCHEMATIC, visible, re.I) or re.search(MEASURED, spoken, re.I) or page["kind"] == "chart":
            raise ValueError("A schematic cannot serve as measured evidence")
    if "baseline" in roles:
        if not re.search(BASELINE, visible, re.I) or re.search(OWN, spoken, re.I):
            raise ValueError("Credit the baseline source on the slide")
    if "model" in roles:
        if not re.search(MODEL, visible, re.I) or ("measured" not in roles and re.search(MEASURED, spoken, re.I)):
            raise ValueError("Identify model estimates as predictions or simulations")
    if page["kind"] in ("chart", "table") and not roles.intersection({"measured", "model", "baseline"}):
        raise ValueError("The quantitative chart has no supporting data")
    for qualifier in QUALIFIERS:
        if re.search(qualifier, cited, re.I) and not re.search(qualifier, visible, re.I):
            raise ValueError("The summary dropped a scientific qualifier")
    allowed = set(decimals(NUMBER.findall(cited)))
    values = NUMBER.findall(spoken)
    if not set(decimals(values)).issubset(allowed):
        raise ValueError("A slide or note contains an unsupported measurement")
    units = sorted(set(UNIT.findall(spoken)))
    if not set(units).issubset(UNIT.findall(cited)):
        raise ValueError("A slide or note uses a unit absent from the cited passage")
    if page["kind"] == "chart":
        chart = page["chart"]
        if chart["unit"] not in cited:
            raise ValueError("Source does not contain the measurement unit")
        for label in chart["categories"]:
            if label.casefold() not in cited.casefold():
                raise ValueError("Missing chart category in source " + label)
    # Compare explicit value-unit pairs as well as their individual components.
    def pairs(text):
        result = []
        for m in NUMBER.finditer(text):
            unit = UNIT.match(text[m.end():].lstrip(" \t"))
            if unit:
                result.append((decimals([m.group()])[0], unit.group()))
        return result
    cited_pairs = pairs(cited)
    for value, unit in pairs(spoken):
        if any(x == value for x, _ in cited_pairs) and (value, unit) not in cited_pairs:
            raise ValueError("Measurement-unit assignment differs from the source")
    return {"numbers": values, "units": units, "roles": sorted(roles)}


def verify_previews(ctx, deck, prior, count, strategy):
    """Rebuild the geometry preview or compare each image with its PDF page."""
    names = [f"page-{i}.png" for i in range(1, count + 1)]
    if prior["previews"] != names or prior["page_count"] != count or len(prior["pages"]) != count:
        raise ValueError("Preview sequence does not match the source storyboard")
    if prior["mode"] == "wireframe":
        if strategy == "required" or prior["pdf"] is not None:
            raise ValueError("A required PDF render cannot be replaced with geometry previews")
        rebuilt = wireframes(ctx, deck, count, prior["reason"], verify=True)
        if rebuilt["pages"] != prior["pages"]:
            raise ValueError("Preview geometry changed after projection")
        return
    if prior["mode"] != "libreoffice" or prior["pdf"] != "talk.pdf":
        raise ValueError("Unknown projection record")
    engine = pdf_engine()
    with engine.open(str(ctx.work / "talk.pdf")) as pdf:
        if len(pdf) != count:
            raise ValueError("Rendered page count does not match the deck")
        for i, (name, details) in enumerate(zip(names, prior["pages"]), 1):
            page = pdf[i - 1]
            dpi = min(144, int(72 * 3000 / max(page.rect.width, page.rect.height)))
            pixel = page.get_pixmap(dpi=dpi, colorspace=engine.csRGB, alpha=False)
            if (details["page"] != i or details["dpi"] != dpi or pixel.is_unicolor
                    or (ctx.work / name).read_bytes() != pixel.tobytes("png")):
                raise ValueError(f"Preview does not match the delivered PDF on page {i}")


def audit(ctx, prior):
    """Reopen the deck in presentation order and check citations, caches, workbooks and notes."""
    first, draft = ctx.prior(1), ctx.prior(3)
    plan = first["plan"]
    deck = ctx.work / draft["deck"]
    pages, paragraphs = [], ["# Speaker notes"]
    originals = {source: extract(ctx.source(source)) for source in first["documents"]}
    with ZipFile(deck) as archive:
        if len(archive.namelist()) != len(set(archive.namelist())) or archive.testzip() is not None:
            raise ValueError("Duplicate or corrupt presentation part")
        protected = {}
        if plan.get("template"):
            with ZipFile(ctx.source(plan["template"])) as original:
                for name in original.namelist():
                    if name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")) and not name.endswith("/"):
                        if name not in archive.namelist() or original.read(name) != archive.read(name):
                            raise ValueError("Template design part changed " + name)
                        protected[name] = hashlib.sha256(archive.read(name)).hexdigest()
        inherited = []
        for name in archive.namelist():
            if name.endswith(".xml"):
                tree = xml(archive, name)
                if any(n.tag in ("{" + NS["a"] + "}normAutofit", "{" + NS["a"] + "}spAutoFit") for n in tree.iter()):
                    if name not in protected:
                        raise ValueError("Unexpected automatic text resizing in " + name)
                    inherited.append(name)
        root = "ppt/presentation.xml"
        refs = links(archive, root)
        order = [refs[entry.get(RID + "id")][1] for entry in xml(archive, root).findall("p:sldIdLst/p:sldId", NS)]
        if (len(order) != len(plan["slides"]) or len(set(order)) != len(order)
                or len(order) != len(prior["previews"])):
            raise ValueError("Slide or preview count or order differs from the storyboard")
        cover_inheritance(archive, order[0], str(ctx.case["case_id"]))
        for number, (part, slide) in enumerate(zip(order, plan["slides"]), 1):
            visual, notes = verify_slide(archive, part, slide, first["crops"])
            if number == 1 and str(ctx.case["case_id"]).casefold() in visual.casefold():
                raise ValueError("Case identifier leaked on the cover")
            checks = scientific_text(slide, visual, notes, originals)
            pages.append({"page": number, "claim": slide["claim"], "seconds": slide["seconds"],
                          "kind": slide["kind"], "evidence": slide["evidence"], "audit": checks,
                          "crop": first["crops"].get(slide.get("crop"))})
            paragraphs.extend([f"## Slide {number} · {slide['seconds']} s", notes])
    if (ctx.work / draft["notes"]).read_bytes() != ("\n\n".join(paragraphs) + "\n").encode():
        raise ValueError("Exported and embedded speaker notes or timing differ")
    if digest(deck) != draft["deck_sha256"]:
        raise ValueError("The deck changed after composition")
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise ValueError("Checking slide contrast requires python-pptx") from exc
    contrast_report = audit_contrast(Presentation(str(deck)))
    verify_previews(ctx, deck, prior, len(pages), plan.get("render", "auto"))
    requested = requested_files(ctx.case)
    products = {plan["product"]: draft["deck"], "speaker_notes.md": draft["notes"]}
    if prior["pdf"]:
        for name in {prior["pdf"], Path(plan["product"]).stem + ".pdf"} & requested:
            products[name] = prior["pdf"]
    for name in set(prior["previews"]) & requested:
        products[name] = name
    for target, source in products.items():
        if source not in ctx.pins or Path(target).name != target:
            raise ValueError("Unregistered output path")
        atomic(ctx.out / target, (ctx.work / source).read_bytes())
        if digest(ctx.out / target) != ctx.pins[source]:
            raise ValueError("Exported file digest mismatch")
    if "evidence.json" in requested:
        save(ctx.out / "evidence.json", {"pages": pages})
        products["evidence.json"] = None
    # The delivery map refers only to the deck, notes and original pages verified above.
    evidence_name = "evidence_map.json"
    save(ctx.out / evidence_name, {
        "case_id": ctx.case["case_id"], "deck": plan["product"], "deck_sha256": digest(deck),
        "speaker_notes": draft["notes"], "speaker_notes_sha256": digest(ctx.work / draft["notes"]),
        "documents": first["documents"], "page_count": len(pages), "pages": pages,
        "contrast": contrast_report["contrast"],
        "duration_seconds": sum(row["seconds"] for row in pages),
    })
    products[evidence_name] = None
    return {**contrast_report, "pages": pages, "page_count": len(pages), "deck": plan["product"],
            "evidence_map_file": evidence_name,
            "duration_seconds": sum(row["seconds"] for row in pages), "artifacts": list(products),
            "protected": protected, "inherited_autofit": inherited, "render_checks": prior["pages"],
            "render_mode": prior["mode"], "preview_limitations": prior["reason"],
            "deck_sha256": digest(deck), "speaker_notes": draft["notes"]}


def main():
    parser = argparse.ArgumentParser(description="Project the deck at stage 4 and audit it at stage 5.")
    from mine_pages import add_paths, path_arguments
    add_paths(parser)
    parser.add_argument("--sandbox", default="/", help="Sandbox root containing input and app")
    parser.add_argument("--stage", type=int, choices=(4, 5), help="Run one stage and verify all prior gates")
    parser.add_argument("--finalize-values", type=str, help="Computed top-level contract values in JSON")
    options = parser.parse_args()
    arguments = path_arguments(options)
    if options.stage in (None, 4):
        run_stage(4, project, arguments)
    if options.stage in (None, 5):
        if options.finalize_values:
            arguments.extend(["--finalize-values", options.finalize_values])
        run_stage(5, audit, arguments)


if __name__ == "__main__":
    main()
