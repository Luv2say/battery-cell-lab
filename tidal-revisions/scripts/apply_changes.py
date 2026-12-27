import sys; sys.dont_write_bytecode = True

from decimal import Decimal
from copy import deepcopy
from io import BytesIO
import math
import posixpath
import re
import secrets
import unicodedata
from zipfile import ZipFile, ZIP_DEFLATED

from inventory_deck import (NS, RID, atomic, digest, links, relationships_path, run_stage,
                            slide_order, target_path)

try:
    from lxml import etree as XML
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.dml import MSO_THEME_COLOR
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_TICK_LABEL_POSITION
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Pt
except ImportError:
    Presentation = None


A = "{" + NS["a"] + "}"
P = "{" + NS["p"] + "}"
MAIN = "ppt/presentation.xml"


def parse(data):
    return XML.fromstring(data, parser=XML.XMLParser(resolve_entities=False, no_network=True))


def serialize(root):
    return XML.tostring(root, encoding="UTF-8", xml_declaration=True, standalone=True)


def pack(files):
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return output.getvalue()


def plain(value, allow_empty=False):
    if not isinstance(value, str) or (not value.strip() and not allow_empty) or re.search(r"[\x00-\x1f]", value):
        raise ValueError("Expected single-line text")
    return value


def object_at(root, key):
    if type(key) is not int or key <= 0:
        raise ValueError("shape_id must be a positive integer")
    matches = root.xpath(".//p:cNvPr[@id=$id]", namespaces=NS, id=str(key))
    if len(matches) != 1:
        raise ValueError("Cannot identify one shape for " + str(key))
    return matches[0].getparent().getparent()


def spans(body):
    """Only adjacent runs in one paragraph form a searchable region."""
    for paragraph in body.findall(A + "p"):
        sequence = []
        for child in paragraph:
            node = child.find(A + "t") if child.tag == A + "r" else None
            if node is not None:
                sequence.append(node)
            elif sequence:
                yield sequence
                sequence = []
        if sequence:
            yield sequence


def fixed_frame(body):
    """Disable automatic resizing only on a text body that was actually edited."""
    for item in body.xpath("./a:bodyPr/a:normAutofit | ./a:bodyPr/a:spAutoFit", namespaces=NS):
        props = item.getparent()
        if props.find(A + "noAutofit") is None:
            props.replace(item, XML.Element(A + "noAutofit"))
        else:
            props.remove(item)


def revise(body, old, new, entire=False):
    if body is None:
        raise ValueError("The selected object lacks editable text")
    for value in (old, new):
        if type(value) not in (str, float, int) or (type(value) is float and not math.isfinite(value)):
            raise ValueError("Expected text or a finite measurement")
    old, new = str(old), str(new)
    plain(old)
    plain(new, allow_empty=True)
    if entire and (len(body.findall(A + "p")) != 1 or body.find(".//a:fld", NS) is not None
                   or body.find(".//a:br", NS) is not None):
        raise ValueError("A full-cell edit cannot span paragraphs, line breaks or dynamic fields")
    matches = []
    for seq in spans(body):
        content = "".join(t.text or "" for t in seq)
        if entire and content != old:
            continue
        spot = content.find(old)
        while spot >= 0:
            matches.append((seq, spot))
            spot = content.find(old, spot + 1)
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one editable match but found {len(matches)}")
    seq, start = matches[0]
    end, pos = start + len(old), 0
    for node in seq:
        value = node.text or ""
        left, right = max(start, pos), min(end, pos + len(value))
        if left < right:
            lo = (left - start) * len(new) // len(old)
            hi = (right - start) * len(new) // len(old)
            node.text = value[:left - pos] + new[lo:hi] + value[right - pos:]
        pos += len(value)
    if old != new:
        fixed_frame(body)


def strip_inline_markers(value):
    return re.sub(r"\*\*([^*]+?)\*\*", r"\1", str(value))


def split_inline_bold(line):
    parts = re.split(r"(\*\*[^*]+?\*\*)", str(line))
    spans_out = []
    for chunk in parts:
        if not chunk:
            continue
        if len(chunk) > 4 and chunk.startswith("**") and chunk.endswith("**"):
            spans_out.append((chunk[2:-2], True))
        else:
            spans_out.append((chunk, False))
    return spans_out or [(str(line), False)]


def load_image(ctx, ref):
    from PIL import Image
    ref = str(ref).removeprefix("/input/")
    if "!" in ref:
        deck_name, inner = ref.split("!", 1)
        with ZipFile(ctx.source(deck_name)) as archive:
            blob = archive.read(inner)
    else:
        blob = ctx.source(ref).read_bytes()
    with Image.open(BytesIO(blob)) as img:
        w, h = img.size
        fmt = (img.format or "").upper()
        if w <= 0 or h <= 0:
            raise ValueError("Image has invalid dimensions: " + ref)
        if fmt not in ("PNG", "JPEG"):
            buf = BytesIO()
            img.convert("RGB").save(buf, format="PNG")
            blob, fmt = buf.getvalue(), "PNG"
    ext = "png" if fmt == "PNG" else "jpg"
    mime = "image/png" if fmt == "PNG" else "image/jpeg"
    return blob, w, h, ext, mime


def fit_box(box, img_w, img_h):
    x, y, w, h = box
    scale = min(w / img_w, h / img_h)
    fw, fh = max(1, round(img_w * scale)), max(1, round(img_h * scale))
    return x + (w - fw) // 2, y + (h - fh) // 2, fw, fh


def rewrite_text_body(body, text, box_emu=None):
    if body is None:
        raise ValueError("The selected object lacks editable text")
    if not isinstance(text, str) or not text.strip() or "\r" in text:
        raise ValueError("Expected non-empty text without carriage returns")
    first_p = body.find(A + "p")
    ppr = deepcopy(first_p.find(A + "pPr")) if first_p is not None and first_p.find(A + "pPr") is not None else None
    first_r = first_p.find(A + "r") if first_p is not None else None
    rpr = deepcopy(first_r.find(A + "rPr")) if first_r is not None and first_r.find(A + "rPr") is not None else None
    if box_emu and None not in box_emu and min(box_emu) > 0:
        pref = int(rpr.get("sz")) // 100 if rpr is not None and rpr.get("sz") and rpr.get("sz").isdigit() else 18
        try:
            fitted = display_size(text, box_emu[0] - Pt(8), box_emu[1] - Pt(6), min(max(pref, 12), 36), 9)
        except ValueError:
            fitted = 9
        if fitted < pref:
            if rpr is None:
                rpr = XML.Element(A + "rPr")
            rpr.set("sz", str(fitted * 100))
    for old_p in list(body.findall(A + "p")):
        body.remove(old_p)
    for line in text.split("\n"):
        para = XML.SubElement(body, A + "p")
        if ppr is not None:
            para.append(deepcopy(ppr))
        for seg, is_bold in split_inline_bold(line):
            run = XML.SubElement(para, A + "r")
            run_props = deepcopy(rpr) if rpr is not None else (XML.Element(A + "rPr") if is_bold else None)
            if is_bold:
                run_props.set("b", "1")
            if run_props is not None:
                run.append(run_props)
            tok = XML.SubElement(run, A + "t")
            tok.text = seg
    fixed_frame(body)


def modify_text(shape, operation):
    if operation["op"] == "set_text":
        body = shape.find(P + "txBody")
        ext = shape.find("./p:spPr/a:xfrm/a:ext", NS)
        box = (int(ext.get("cx")), int(ext.get("cy"))) if ext is not None and ext.get("cx") and ext.get("cy") else None
        rewrite_text_body(body, operation["text"], box)
        return
    cell = operation["op"] == "cell"
    if cell:
        table = shape.find(".//a:tbl", NS)
        r, c = operation["row"], operation["column"]
        if table is None or any(type(v) is not int or v < 0 for v in (r, c)):
            raise ValueError("Invalid table or row or column index")
        rows = table.findall(A + "tr")
        if r >= len(rows) or c >= len(rows[r].findall(A + "tc")):
            raise ValueError("Cell outside the table")
        target = rows[r].findall(A + "tc")[c]
        if any(target.get(k, "0") in ("1", "true") for k in ("hMerge", "vMerge")):
            raise ValueError("Cannot edit a subordinate merged cell")
        body = target.find(A + "txBody")
    else:
        body = shape.find(P + "txBody")
    revise(body, operation["before"], operation["after"], entire=cell)


def chart_data(spec):
    labels, series = spec["categories"], spec["series"]
    if not isinstance(labels, list) or not labels or not isinstance(series, list) or not series:
        raise ValueError("Specify at least one category and one series")
    for label in labels:
        if plain(label).startswith("="):
            raise ValueError("A formula cannot serve as a category")
    if len(set(labels)) != len(labels):
        raise ValueError("Duplicate category identifier")
    data = CategoryChartData()
    data.categories = labels
    seen = set()
    for item in series:
        name = plain(item["name"])
        values = item["values"]
        if name in seen or name.startswith("="):
            raise ValueError("Duplicate or formula-based series name")
        seen.add(name)
        if (not isinstance(values, list) or len(values) != len(labels) or
                any(type(v) not in (int, float) or not math.isfinite(v) for v in values)):
            raise ValueError("Each category needs one finite measurement")
        # Keep the same decimal reading in the native cache and the XLSX writer.
        data.add_series(name, [Decimal(str(v)) for v in values])
    return data


def relation_graph(files):
    graph = {}
    for path, blob in files.items():
        if not path.endswith(".rels"):
            continue
        parent, relname = posixpath.split(path)
        owner = posixpath.join(posixpath.dirname(parent), relname[:-5])
        if owner and owner not in files:
            raise ValueError("Relationship part lacks an owner " + path)
        destinations = []
        for edge in parse(blob):
            if edge.get("TargetMode") == "External":
                continue
            dest = target_path(owner, edge.get("Target"))
            if dest not in files:
                raise ValueError("Invalid package relationship " + dest)
            destinations.append(dest)
        graph[owner] = destinations
    return graph


def reachable(graph):
    frontier, visited = [""], set()
    while frontier:
        part = frontier.pop()
        if part not in visited:
            visited.add(part)
            frontier.extend(graph.get(part, []))
    return visited


def resequence(files, names, order, graph):
    """Keep slide names, numeric IDs and retained relationship IDs stable."""
    if order == list(range(1, len(names) + 1)):
        return
    doc = parse(files[MAIN])
    listing = doc.find(P + "sldIdLst")
    items = list(listing)
    deleted = [i for i in range(1, len(names) + 1) if i not in order]
    removed_ids = {items[i - 1].get(RID + "id") for i in deleted}
    for item in items:
        listing.remove(item)
    for index in order:
        listing.append(items[index - 1])
    if any(e.get(RID + "id") in removed_ids for e in doc.iter()):
        raise ValueError("A custom show still uses a removed slide")
    if doc.find(".//{*}sectionLst") is not None:
        raise ValueError("The deck needs an explicit section-reordering plan")
    files[MAIN] = serialize(doc)
    if not deleted:
        return
    relfile = relationships_path(MAIN)
    rels = parse(files[relfile])
    for node in list(rels):
        if node.get("Id") in removed_ids:
            rels.remove(node)
    files[relfile] = serialize(rels)
    old = reachable(graph)
    now = reachable(relation_graph(files))
    if any(names[i - 1] in now for i in deleted):
        raise ValueError("A retained part still links to a removed slide")
    dropped = old - now
    for name in dropped:
        files.pop(name, None)
        files.pop(relationships_path(name), None)
    kinds = parse(files["[Content_Types].xml"])
    for part in list(kinds):
        if part.get("PartName", "").lstrip("/") in dropped:
            kinds.remove(part)
    files["[Content_Types].xml"] = serialize(kinds)
    relation_graph(files)


def column_number(letters):
    value = 0
    for ch in letters.upper():
        value = value * 26 + ord(ch) - ord("A") + 1
    return value


def require_dedicated_book(blob, chart):
    """Only replace a chart-owned range, never a workbook containing other analyses."""
    ranges = []
    for formula in chart.findall(".//c:ser//c:f", NS):
        address = (formula.text or "").rsplit("!", 1)[-1].replace("$", "")
        span = re.fullmatch(r"([A-Za-z]+)(\d+)(?::([A-Za-z]+)(\d+))?", address)
        if not span:
            raise ValueError("Unsupported chart workbook range")
        ranges.append((column_number(span[1]), int(span[2]),
                       column_number(span[3] or span[1]), int(span[4] or span[2])))
    with ZipFile(BytesIO(blob)) as book:
        names = [n for n in book.namelist() if re.fullmatch(r"xl/worksheets/[^/]+\.xml", n)]
        if len(names) != 1:
            raise ValueError("Only a dedicated single-sheet chart workbook can be replaced")
        sheet = parse(book.read(names[0]))
        if sheet.find(".//x:f", NS) is not None:
            raise ValueError("Replacing this workbook would overwrite formulas")
        for cell in sheet.findall(".//x:c", NS):
            if cell.find("x:v", NS) is None and cell.find("x:is", NS) is None:
                continue
            pos = re.fullmatch(r"([A-Za-z]+)(\d+)", cell.get("r", ""))
            if not pos or not any(a <= column_number(pos[1]) <= c and b <= int(pos[2]) <= d
                                  for a, b, c, d in ranges):
                raise ValueError("Replacing this workbook would discard unplotted observations")


def replace_chart(archive, files, part, shape, action, presentation, graph):
    ref = shape.find(".//c:chart", NS)
    if ref is None:
        raise ValueError("Target is not a chart")
    kind, chart_name = links(archive, part)[ref.get(RID + "id")]
    chart_xml = parse(files[chart_name])
    external = chart_xml.find("c:externalData", NS)
    plots = chart_xml.findall(".//c:plotArea/*", NS)
    supported = {"barChart", "lineChart", "areaChart", "pieChart", "doughnutChart", "radarChart"}
    kinds = [x.tag.split("}")[-1] for x in plots if x.tag.endswith("Chart")]
    if (kind != "chart" or external is None or len(kinds) != 1 or kinds[0] not in supported
            or chart_xml.find(".//c:multiLvlStrRef", NS) is not None):
        raise ValueError("Expected a flat category chart with an embedded workbook")
    rel, workbook = links(archive, chart_name)[external.get(RID + "id")]
    if rel != "package" or not workbook.lower().endswith(".xlsx"):
        raise ValueError("Chart replacement requires an embedded XLSX")
    require_dedicated_book(files[workbook], chart_xml)
    for item in (chart_name, workbook):
        if sum(children.count(item) for children in graph.values()) != 1:
            raise ValueError("A shared chart or workbook cannot be revised locally")
    if len(parse(files[part]).xpath(".//c:chart[@r:id=$rid]", namespaces=NS, rid=ref.get(RID + "id"))) != 1:
        raise ValueError("Several objects on the same slide share this chart")
    slide = presentation.slides[action["page"] - 1]
    matches = [s for s in slide.shapes if s.shape_id == action["shape_id"] and s.has_chart]
    if len(matches) != 1:
        raise ValueError("Specify an independent native chart on the slide")
    graph_obj = matches[0].chart
    graph_obj.replace_data(chart_data(action))
    for item in graph_obj.series:
        if hasattr(item, "invert_if_negative") and any(v < 0 for v in item.values):
            item.invert_if_negative = False
    files[chart_name] = graph_obj.part.blob
    files[workbook] = graph_obj.part.chart_workbook.xlsx_part.blob


def hyperlink_inventory(part, xml, rels):
    """Compare link events and relationship targets without opening external resources."""
    targets = {}
    if rels:
        for entry in parse(rels):
            key = entry.get("Id")
            if not key or key in targets:
                raise ValueError("Missing unique hyperlink ID in " + part)
            targets[key] = tuple(sorted(entry.attrib.items()))
    items = []
    for node in parse(xml).iter():
        if node.tag not in (A + "hlinkClick", A + "hlinkMouseOver", A + "hlinkHover"):
            continue
        rid = node.get(RID + "id")
        if rid and rid not in targets:
            raise ValueError("Missing hyperlink relationship in " + part)
        items.append((node.tag, tuple(sorted(node.attrib.items())), targets.get(rid)))
    return items


def add_notes(parts, deck, slide_part, text):
    """Copy only the new notes graph. Keep all existing slides and masters byte-locked."""
    slide = next(rel.target_part.slide for rel in deck.part.rels.values()
                 if rel.reltype.endswith("/slide") and str(rel.target_part.partname) == "/" + slide_part)
    frame = notes_frame(slide)
    if frame.text.strip() or not isinstance(text, str) or not text.strip() or "\r" in text:
        raise ValueError("Set a nonempty briefing only on a slide with no speaker notes")
    frame.text = text
    note = slide.notes_slide.part
    name = str(note.partname).lstrip("/")
    if name in parts:
        parts[name] = note.blob
        return
    manifest = parse(parts["[Content_Types].xml"])

    def attach(owner, kind):
        key = relationships_path(str(owner.partname).lstrip("/"))
        rels = parse(parts[key])
        edge = next(e for e in parse(owner.rels.xml) if e.get("Type").endswith("/" + kind))
        rels.append(edge)
        parts[key] = serialize(rels)

    def register(part):
        key = str(part.partname).lstrip("/")
        if key in parts:
            return
        parts[key] = part.blob
        if part.rels:
            parts[relationships_path(key)] = part.rels.xml
        XML.SubElement(manifest, manifest.tag.replace("}Types", "}Override"),
                       PartName="/" + key, ContentType=part.content_type)

    attach(slide.part, "notesSlide")
    register(note)
    master = next(r.target_part for r in note.rels.values() if r.reltype.endswith("/notesMaster"))
    if str(master.partname).lstrip("/") not in parts:
        attach(deck.part, "notesMaster")
        register(master)
        for edge in master.rels.values():
            if edge.reltype.endswith("/theme"):
                register(edge.target_part)
    parts["[Content_Types].xml"] = serialize(manifest)


def edit_chart_title(archive, files, part, shape, action):
    ref = shape.find(".//c:chart", NS)
    if ref is None:
        raise ValueError("Target is not a chart")
    kind, chart_name = links(archive, part)[ref.get(RID + "id")]
    if kind != "chart":
        raise ValueError("Target relationship is not a chart")
    chart_xml = parse(files[chart_name])
    c_ns = "{" + NS["c"] + "}"
    if "before" in action and "after" in action:
        rich = chart_xml.find(".//c:title/c:tx/c:rich", NS)
        if rich is None:
            raise ValueError("Target chart has no rich-text title to revise")
        revise(rich, action["before"], action["after"])
    else:
        text = plain(action["text"])
        chart_node = chart_xml.find("c:chart", NS)
        if chart_node is None:
            raise ValueError("Malformed chart XML")
        auto_del = chart_node.find("c:autoTitleDeleted", NS)
        if auto_del is not None:
            auto_del.set("val", "0")
        rich = chart_node.find("./c:title/c:tx/c:rich", NS)
        if rich is not None:
            rewrite_text_body(rich, text)
        else:
            existing = chart_node.find("c:title", NS)
            if existing is not None:
                chart_node.remove(existing)
            title = XML.Element(c_ns + "title")
            tx = XML.SubElement(title, c_ns + "tx")
            rich = XML.SubElement(tx, c_ns + "rich")
            XML.SubElement(rich, A + "bodyPr")
            XML.SubElement(rich, A + "lstStyle")
            para = XML.SubElement(rich, A + "p")
            run = XML.SubElement(para, A + "r")
            XML.SubElement(run, A + "rPr", lang="en-US", sz="1400", b="1")
            tok = XML.SubElement(run, A + "t")
            tok.text = text
            XML.SubElement(title, c_ns + "overlay", val="0")
            chart_node.insert(0, title)
    files[chart_name] = serialize(chart_xml)


def ensure_content_type(files, ext, mime):
    manifest = parse(files["[Content_Types].xml"])
    if not any(node.tag.endswith("}Default") and (node.get("Extension") or "").lower() == ext.lower()
               for node in manifest):
        XML.SubElement(manifest, manifest.tag.replace("}Types", "}Default"),
                       Extension=ext.lower(), ContentType=mime)
        files["[Content_Types].xml"] = serialize(manifest)


def register_slide_image(files, part, blob, ext, mime):
    ensure_content_type(files, ext, mime)
    media = f"ppt/media/tidal_img_{secrets.token_hex(6)}.{ext}"
    while media in files:
        media = f"ppt/media/tidal_img_{secrets.token_hex(6)}.{ext}"
    files[media] = blob
    relpath = relationships_path(part)
    rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    rels = parse(files[relpath]) if relpath in files else XML.Element("{" + rel_ns + "}Relationships")
    used = {e.get("Id") for e in rels}
    idx = 1
    while f"rId{idx}" in used:
        idx += 1
    rid = f"rId{idx}"
    XML.SubElement(rels, "{" + rel_ns + "}Relationship", Id=rid,
                   Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
                   Target="../media/" + posixpath.basename(media))
    files[relpath] = serialize(rels)
    return rid, media


def edit_image(ctx, files, part, tree, action):
    blob, img_w, img_h, ext, mime = load_image(ctx, action["path"])
    rid, _ = register_slide_image(files, part, blob, ext, mime)
    if action.get("shape_id") is not None:
        pic = object_at(tree, action["shape_id"])
        if pic.tag != P + "pic":
            raise ValueError("Target shape_id is not a picture")
        blip = pic.find(".//a:blip", NS)
        if blip is None:
            raise ValueError("Picture lacks an image blip reference")
        blip.set(RID + "embed", rid)
        xfrm = pic.find("./p:spPr/a:xfrm", NS)
        if xfrm is not None:
            off, ext_node = xfrm.find(A + "off"), xfrm.find(A + "ext")
            if off is not None and ext_node is not None:
                fx, fy, fw, fh = fit_box((int(off.get("x")), int(off.get("y")),
                                          int(ext_node.get("cx")), int(ext_node.get("cy"))), img_w, img_h)
                off.set("x", str(fx))
                off.set("y", str(fy))
                ext_node.set("cx", str(fw))
                ext_node.set("cy", str(fh))
        return
    canvas = parse(files[MAIN]).find("p:sldSz", NS)
    sw, sh = int(canvas.get("cx")), int(canvas.get("cy"))
    bx, by, bw, bh = action.get("box", [0.54, 0.22, 0.41, 0.62])
    rx, ry, rw, rh = round(bx * sw), round(by * sh), round(bw * sw), round(bh * sh)
    caption = action.get("caption")
    cap_h = round(Pt(24)) if caption else 0
    fx, fy, fw, fh = fit_box((rx, ry, rw, max(round(Pt(36)), rh - cap_h)), img_w, img_h)
    sp_tree = tree.find("p:cSld/p:spTree", NS)
    ids = [int(n.get("id")) for n in tree.findall(".//p:cNvPr", NS) if (n.get("id") or "").isdigit()]
    next_id = max(ids, default=1) + 1
    pic = XML.SubElement(sp_tree, P + "pic")
    nv = XML.SubElement(pic, P + "nvPicPr")
    XML.SubElement(nv, P + "cNvPr", id=str(next_id), name="Figure")
    cnv_pic = XML.SubElement(nv, P + "cNvPicPr")
    XML.SubElement(cnv_pic, A + "picLocks", noChangeAspect="1")
    XML.SubElement(nv, P + "nvPr")
    blip_fill = XML.SubElement(pic, P + "blipFill")
    blip = XML.SubElement(blip_fill, A + "blip")
    blip.set(RID + "embed", rid)
    stretch = XML.SubElement(blip_fill, A + "stretch")
    XML.SubElement(stretch, A + "fillRect")
    sp_pr = XML.SubElement(pic, P + "spPr")
    xfrm = XML.SubElement(sp_pr, A + "xfrm")
    XML.SubElement(xfrm, A + "off", x=str(fx), y=str(fy))
    XML.SubElement(xfrm, A + "ext", cx=str(fw), cy=str(fh))
    geom = XML.SubElement(sp_pr, A + "prstGeom", prst="rect")
    XML.SubElement(geom, A + "avLst")
    if caption:
        plain(caption)
        sp = XML.SubElement(sp_tree, P + "sp")
        nv_sp = XML.SubElement(sp, P + "nvSpPr")
        XML.SubElement(nv_sp, P + "cNvPr", id=str(next_id + 1), name="Caption")
        XML.SubElement(nv_sp, P + "cNvSpPr", txBox="1")
        XML.SubElement(nv_sp, P + "nvPr")
        sp_pr2 = XML.SubElement(sp, P + "spPr")
        xfrm2 = XML.SubElement(sp_pr2, A + "xfrm")
        XML.SubElement(xfrm2, A + "off", x=str(rx), y=str(ry + rh - cap_h))
        XML.SubElement(xfrm2, A + "ext", cx=str(rw), cy=str(cap_h))
        geom2 = XML.SubElement(sp_pr2, A + "prstGeom", prst="rect")
        XML.SubElement(geom2, A + "avLst")
        tx = XML.SubElement(sp, P + "txBody")
        body_pr = XML.SubElement(tx, A + "bodyPr", wrap="square", lIns="0", tIns="0", rIns="0", bIns="0")
        XML.SubElement(body_pr, A + "noAutofit")
        XML.SubElement(tx, A + "lstStyle")
        para = XML.SubElement(tx, A + "p")
        XML.SubElement(para, A + "pPr", algn="ctr")
        run = XML.SubElement(para, A + "r")
        rpr = XML.SubElement(run, A + "rPr", lang="en-US", sz="1100")
        fill = XML.SubElement(rpr, A + "solidFill")
        XML.SubElement(fill, A + "srgbClr", val="3B5263")
        tok = XML.SubElement(run, A + "t")
        tok.text = caption


def edit_notes(source, archive, parts, names, operations):
    changes = {}
    for op in operations:
        if op["op"] == "notes":
            changes.setdefault(names[op["page"] - 1], []).append(op)
    deck = None
    for slide, edits in changes.items():
        targets = [target for kind, target in links(archive, slide).values() if kind == "notesSlide"]
        if len(targets) > 1:
            raise ValueError("Ambiguous speaker notes on " + slide)
        if len(edits) == 1 and "set" in edits[0]:
            if deck is None:
                # Resolve by original part name. Accessing deck.slides can renumber a reordered deck.
                deck = Presentation(str(source))
            add_notes(parts, deck, slide, edits[0]["set"])
            continue
        if len(edits) == 1 and "replace_all" in edits[0]:
            text = edits[0]["replace_all"]
            if not targets:
                if deck is None:
                    deck = Presentation(str(source))
                add_notes(parts, deck, slide, text)
                continue
            root = parse(parts[targets[0]])
            bodies = root.xpath(".//p:sp[p:nvSpPr/p:nvPr/p:ph[@type='body']]/p:txBody", namespaces=NS)
            if len(bodies) != 1:
                raise ValueError("Missing or ambiguous speaker notes body on " + slide)
            rewrite_text_body(bodies[0], text)
            parts[targets[0]] = serialize(root)
            continue
        if not targets or any("set" in e or "replace_all" in e for e in edits):
            raise ValueError("Use one notes set or replace_all operation for speaker notes")
        root = parse(parts[targets[0]])
        bodies = root.xpath(".//p:sp[p:nvSpPr/p:nvPr/p:ph[@type='body']]/p:txBody", namespaces=NS)
        if len(bodies) != 1:
            raise ValueError("Missing or ambiguous speaker notes body on " + slide)
        for change in edits:
            revise(bodies[0], change["before"], change["after"])
        parts[targets[0]] = serialize(root)


def append_to_deck(ctx, parts, append_pages):
    """Append new slides inheriting the source master/canvas while byte-locking existing parts."""
    orig_parts = dict(parts)
    deck = Presentation(BytesIO(pack(parts)))
    canvas = deck.slide_width, deck.slide_height
    identifier = str(ctx.case["case_id"]).casefold()
    def contains(value):
        if isinstance(value, list):
            return any(contains(item) for item in value)
        if isinstance(value, dict):
            return any(contains(item) for item in value.values())
        return isinstance(value, str) and identifier in value.casefold()
    if contains(append_pages):
        raise ValueError("Remove the case identifier from appended slide titles, data and notes")
    for spec in append_pages:
        layout = monitoring_layout(deck, spec, cover=False)
        slide = deck.slides.add_slide(layout)
        new_page(slide, spec, False, canvas, ctx=ctx, deck=deck)
        if spec.get("notes") is not None:
            notes = spec["notes"]
            if not isinstance(notes, str) or not notes.strip() or "\r" in notes:
                raise ValueError("Notes must contain text with newline-separated paragraphs")
            notes_frame(slide).text = notes
    buf = BytesIO()
    deck.save(buf)
    with ZipFile(buf) as opened:
        updated = {name: opened.read(name) for name in opened.namelist()}
    protected_mutables = {MAIN, relationships_path(MAIN), "[Content_Types].xml"}
    for key, blob in orig_parts.items():
        if key not in protected_mutables and key in updated:
            updated[key] = blob
    for key, data in list(updated.items()):
        if key not in orig_parts and key.endswith(".xml"):
            root = parse(data)
            nodes = root.xpath("//a:normAutofit | //a:spAutoFit", namespaces=NS)
            for node in nodes:
                parent = node.getparent()
                if parent.find(A + "noAutofit") is None:
                    parent.replace(node, XML.Element(A + "noAutofit"))
                else:
                    parent.remove(node)
            if nodes:
                updated[key] = serialize(root)
    relation_graph(updated)
    return updated


def edit(ctx, prior):
    plan = prior["plan"]
    source = ctx.source(plan["source"])
    trees, chart_ids = {}, set()
    presentation = None
    with ZipFile(source) as archive:
        parts = {k: archive.read(k) for k in archive.namelist()}
        names = slide_order(archive)
        graph = relation_graph(parts)
        if names != prior["order"]:
            raise ValueError("The source slide order changed after intake")
        order = plan.get("order", list(range(1, len(names) + 1)))
        if (not isinstance(order, list) or not order or any(type(i) is not int or not 1 <= i <= len(names)
                                                           for i in order) or len(set(order)) != len(order)):
            raise ValueError("Unknown, invalid or repeated slide number in the target order")
        operations = plan.get("changes", [])
        if not isinstance(operations, list):
            raise ValueError("Supply an ordered list of changes")
        chart_title_ops = []
        for action in operations:
            index, op, object_id = action["page"], action["op"], action.get("shape_id")
            if type(index) is not int or index not in order:
                raise ValueError("Edit references a removed or missing slide")
            part = names[index - 1]
            if op == "notes":
                continue
            if op in ("replace", "set_text", "cell"):
                if part not in trees:
                    trees[part] = parse(parts[part])
                modify_text(object_at(trees[part], object_id), action)
            elif op == "chart":
                if (index, object_id) in chart_ids:
                    raise ValueError("Supply one complete measurement series set per chart")
                chart_ids.add((index, object_id))
                if presentation is None:
                    presentation = Presentation(str(source))
                shape = object_at(parse(parts[part]), object_id)
                replace_chart(archive, parts, part, shape, action, presentation, graph)
            elif op == "chart_title":
                chart_title_ops.append((part, object_id, action))
            elif op == "image":
                if part not in trees:
                    trees[part] = parse(parts[part])
                edit_image(ctx, parts, part, trees[part], action)
            else:
                raise ValueError("Unsupported operation " + str(op))
        for part, object_id, action in chart_title_ops:
            shape = object_at(parse(parts[part]), object_id)
            edit_chart_title(archive, parts, part, shape, action)
        for path, tree in trees.items():
            parts[path] = serialize(tree)
        if any(op["op"] == "notes" for op in operations):
            edit_notes(source, archive, parts, names, operations)
            graph = relation_graph(parts)
        elif any(op["op"] == "image" for op in operations):
            graph = relation_graph(parts)
        resequence(parts, names, order, graph)
        for i in order:
            part = names[i - 1]
            if part not in trees:
                parts[part] = archive.read(part)
            relations = relationships_path(part)
            original_rels = archive.read(relations) if relations in archive.namelist() else None
            before = hyperlink_inventory(part, archive.read(part), original_rels)
            after = hyperlink_inventory(part, parts[part], parts.get(relations))
            if before != after:
                raise ValueError("Hyperlink or slide jump changed in " + part)
        append_pages = plan.get("append_pages", [])
        if append_pages:
            parts = append_to_deck(ctx, parts, append_pages)
        removed = [i for i in range(1, len(names) + 1) if i not in order]
        return pack(parts), order, operations, removed, len(append_pages)


def display_size(content, width, height, preferred, floor):
    text = strip_inline_markers(content)
    def measure(s):
        return sum(1.05 if unicodedata.east_asian_width(c) in ("W", "F") else
                   0.38 if c in " Ijilt!,.:" else 0.67 for c in s)
    paragraphs = text.split("\n")
    for size in range(preferred, floor - 1, -1):
        line = width * 0.92 / Pt(size)
        if line <= 0:
            continue
        total_rows = 0
        ok = True
        for para in paragraphs:
            if not para:
                total_rows += 1
                continue
            words = re.findall(r"[A-Za-z0-9−+%°./_-]+|.", para)
            rows, position = 1, 0.0
            for word in words:
                advance = measure(word)
                if advance > line:
                    ok = False
                    break
                if position + advance > line:
                    rows, position = rows + 1, 0.0
                position += advance
            if not ok:
                break
            total_rows += rows
        if ok and total_rows * Pt(size * 1.34) <= height:
            return size
    raise ValueError("Text cannot fit at an allowed size. Split the slide")


def compose_text(frame, text, points, color, strong=False, centered=False, themed=False, top_align=False):
    frame.clear()
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.word_wrap = True
    frame.vertical_anchor = MSO_ANCHOR.TOP if top_align else MSO_ANCHOR.MIDDLE
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    lines = str(text).split("\n")
    for idx, line in enumerate(lines):
        paragraph = frame.paragraphs[0] if idx == 0 else frame.add_paragraph()
        paragraph.alignment = PP_ALIGN.CENTER if centered else PP_ALIGN.LEFT
        paragraph.space_before = Pt(3 if idx > 0 else 0)
        paragraph.space_after = Pt(0)
        for seg, is_bold in split_inline_bold(line):
            run = paragraph.add_run()
            run.text = seg
            bold = strong or is_bold
            if themed:
                run.font.size, run.font.bold = Pt(points), bold
                run.font.color.theme_color = MSO_THEME_COLOR.BACKGROUND_1 if strong else MSO_THEME_COLOR.TEXT_1
                continue
            run.font.size, run.font.bold, run.font.name = Pt(points), bold, "Arial"
            run.font.color.rgb = RGBColor.from_string(color)
            east = OxmlElement("a:ea")
            east.set("typeface", "Microsoft YaHei")
            run._r.get_or_add_rPr().append(east)


def table_block(slide, spec, box, themed=False):
    headers, body = spec["head"], spec["body"]
    if (not isinstance(headers, list) or not 1 <= len(headers) <= 8 or
            not isinstance(body, list) or not 1 <= len(body) <= 10 or
            any(not isinstance(row, list) or len(row) != len(headers) for row in body)):
        raise ValueError("Use a rectangular table with at most eight columns and ten data rows")
    rows = [headers] + body
    x, y, w, h = box
    total = min(h, Pt(52 * len(rows)))
    obj = slide.shapes.add_table(len(rows), len(headers), x, y + (h - total) // 2, w, total)
    obj.name = "Readings"
    grid = obj.table
    grid.first_row = grid.horz_banding = False
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            if type(value) in (float, int) and math.isfinite(value):
                value = str(value)
            plain(value)
            cell = grid.cell(i, j)
            cell.fill.solid()
            if themed:
                cell.fill.fore_color.theme_color = MSO_THEME_COLOR.TEXT_1 if not i else MSO_THEME_COLOR.BACKGROUND_1
            else:
                cell.fill.fore_color.rgb = RGBColor.from_string("164556" if not i else
                                                               ("E1F2EF" if i % 2 else "F4F8F9"))
            cell.margin_top = cell.margin_bottom = Pt(2)
            cell.margin_left = cell.margin_right = Pt(4)
            size = display_size(value, grid.columns[j].width - Pt(8), grid.rows[i].height - Pt(4), 16, 11)
            compose_text(cell.text_frame, value, size, "FFFFFF" if not i else "19364A", not i, True, themed)


def chart_block(slide, spec, box, themed=False):
    if len(spec["categories"]) > 14 or len(spec["series"]) > 5:
        raise ValueError("Too many categories or series for a legible chart")
    kind_map = {
        "column": XL_CHART_TYPE.COLUMN_CLUSTERED,
        "bar": XL_CHART_TYPE.BAR_CLUSTERED,
        "line": XL_CHART_TYPE.LINE_MARKERS,
    }
    chart_type = kind_map.get(str(spec.get("kind", "column")).lower(), XL_CHART_TYPE.COLUMN_CLUSTERED)
    frame = slide.shapes.add_chart(chart_type, *box, chart_data(spec))
    frame.name = "Plot"
    chart = frame.chart
    chart.has_title = False
    chart.has_legend = True
    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
    chart.legend.include_in_layout = False
    chart.font.size = Pt(12)
    if themed:
        chart.font.color.theme_color = MSO_THEME_COLOR.TEXT_1
    else:
        chart.font.color.rgb = RGBColor.from_string("183548")
    chart.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    if spec.get("unit"):
        chart.value_axis.has_title = True
        chart.value_axis.axis_title.text_frame.text = plain(spec["unit"])
    values = [v for series in spec["series"] for v in series["values"]]
    if min(values) >= 0:
        chart.value_axis.minimum_scale = 0
    elif max(values) <= 0:
        chart.value_axis.maximum_scale = 0
    for series, color in zip(chart.series, ("027B78", "C05C17", "235783", "A64675", "826F22")):
        if hasattr(series, "invert_if_negative"):
            series.invert_if_negative = False
        if not themed:
            if chart_type == XL_CHART_TYPE.LINE_MARKERS:
                series.format.line.color.rgb = RGBColor.from_string(color)
            else:
                series.format.fill.solid()
                series.format.fill.fore_color.rgb = RGBColor.from_string(color)


def image_block(ctx, slide, spec, box, caption_color):
    x, y, w, h = box
    caption = spec.get("caption")
    cap_h = round(Pt(22)) if caption else 0
    blob, img_w, img_h, _, _ = load_image(ctx, spec["path"])
    fx, fy, fw, fh = fit_box((x, y, w, max(round(Pt(36)), h - cap_h)), img_w, img_h)
    pic = slide.shapes.add_picture(BytesIO(blob), fx, fy, width=fw, height=fh)
    pic.name = "Figure"
    if caption:
        plain(caption)
        box_cap = (x, y + h - cap_h, w, cap_h)
        cap_shape = slide.shapes.add_textbox(*box_cap)
        cap_shape.name = "Caption"
        size = display_size(caption, w - Pt(6), cap_h - Pt(2), 11, 9)
        compose_text(cap_shape.text_frame, caption, size, caption_color, False, True)


def metrics_block(slide, items, box, palette):
    x, y, w, h = box
    count = len(items)
    gap = round(Pt(12))
    card_w = (w - gap * (count - 1)) // count
    for idx, item in enumerate(items, 1):
        cx = x + (idx - 1) * (card_w + gap)
        bg = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, cx, y, card_w, h)
        bg.name = f"CardBg-{idx}"
        bg.fill.solid()
        bg.fill.fore_color.rgb = RGBColor.from_string(palette["card_bg"])
        bg.line.fill.background()
        bg.shadow.inherit = False
        accent = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, cx, y, card_w, round(Pt(4)))
        accent.name = f"Accent-{idx}"
        accent.fill.solid()
        accent.fill.fore_color.rgb = RGBColor.from_string(palette["accent"])
        accent.line.fill.background()
        accent.shadow.inherit = False
        val = plain(str(item.get("value", "")))
        lbl = plain(str(item.get("label", "")))
        note = plain(str(item["note"])) if item.get("note") else ""
        parts = [f"**{val}**", lbl] + ([note] if note else [])
        text = "\n".join(parts)
        tb = slide.shapes.add_textbox(cx + round(Pt(8)), y + round(Pt(8)), card_w - round(Pt(16)), h - round(Pt(14)))
        tb.name = f"Metric-{idx}"
        size = display_size(text, card_w - round(Pt(18)), h - round(Pt(16)), 16, 10)
        compose_text(tb.text_frame, text, size, palette["ink"], False, True)


def columns_block(slide, cols, box, palette):
    x, y, w, h = box
    gap = round(Pt(18))
    col_w = (w - gap) // 2
    for idx, col in enumerate(cols, 1):
        cx = x + (idx - 1) * (col_w + gap)
        bg = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, cx, y, col_w, h)
        bg.name = f"PanelBg-{idx}"
        bg.fill.solid()
        bg.fill.fore_color.rgb = RGBColor.from_string(palette["card_bg"])
        bg.line.fill.background()
        bg.shadow.inherit = False
        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, cx, y, col_w, round(Pt(4)))
        bar.name = f"Accent-Col-{idx}"
        bar.fill.solid()
        bar.fill.fore_color.rgb = RGBColor.from_string(palette["accent"] if idx == 1 else palette["accent2"])
        bar.line.fill.background()
        bar.shadow.inherit = False
        heading = plain(str(col.get("heading", f"Column {idx}")))
        col_lines = col.get("lines") or col.get("bullets") or []
        if isinstance(col_lines, str):
            col_lines = [ln for ln in col_lines.splitlines() if ln.strip()]
        for ln in col_lines:
            plain(ln)
        text = "\n".join([f"**{heading}**", *col_lines])
        tb = slide.shapes.add_textbox(cx + round(Pt(12)), y + round(Pt(12)), col_w - round(Pt(24)), h - round(Pt(20)))
        tb.name = f"Col-{idx}"
        size = display_size(text, col_w - round(Pt(26)), h - round(Pt(22)), 16, 10)
        compose_text(tb.text_frame, text, size, palette["ink"], False, False, top_align=True)


def slide_palette(deck, slide):
    default_light = {"ink": "14364C", "body": "2C4E61", "muted": "4A6475", "card_bg": "EDF5F6",
                     "banner_bg": "E1F1EE", "accent": "02817B", "accent2": "235783", "is_dark": False}
    if deck is None:
        return default_light
    try:
        from tidal_hydro_evidence import _slide_colors, luminance
        _, bg = _slide_colors(deck, slide)
        if bg and luminance(bg) < 0.35:
            return {"ink": "F4F7FA", "body": "E2EBF2", "muted": "C4D4E0", "card_bg": "1C3144",
                    "banner_bg": "173B4E", "accent": "2DD4BF", "accent2": "60A5FA", "is_dark": True}
    except Exception:
        pass
    return default_light


def notes_frame(slide):
    """Provide a body even when the field-station notes master omitted it."""
    from pptx.enum.shapes import PP_PLACEHOLDER
    notes = slide.notes_slide
    bodies = [s for s in notes.placeholders if s.placeholder_format.type == PP_PLACEHOLDER.BODY]
    for extra in bodies[1:]:
        if not extra.text.strip():
            extra._element.getparent().remove(extra._element)
    frame = notes.notes_text_frame
    if frame is None:
        shapes = notes.shapes
        used = {s.placeholder_format.idx for s in notes.placeholders}
        index = next(i for i in range(3, len(used) + 4) if i not in used)
        shapes._spTree.add_placeholder(shapes._next_shape_id, "Field notes", PP_PLACEHOLDER.BODY,
                                       "horz", "quarter", index)
        frame = notes.notes_text_frame
    return frame


def template_deck(path):
    """Detach all example slides before python-pptx writes the reachable package."""
    from pptx.opc.constants import CONTENT_TYPE as CT
    with ZipFile(path) as archive:
        if len(set(archive.namelist())) != len(archive.namelist()) or archive.testzip():
            raise ValueError("Damaged tidal briefing template")
        parts = {name: archive.read(name) for name in archive.namelist()}
    manifest = parse(parts["[Content_Types].xml"])
    main = manifest.find("./{*}Override[@PartName='/ppt/presentation.xml']")
    if main is None or main.get("ContentType") not in (CT.PML_TEMPLATE_MAIN, CT.PML_PRESENTATION_MAIN):
        raise ValueError("Expected a PowerPoint presentation or template for the monitoring briefing")
    main.set("ContentType", CT.PML_PRESENTATION_MAIN)
    parts["[Content_Types].xml"] = serialize(manifest)
    root = parse(parts[MAIN])
    for node in root.findall(P + "sldIdLst") + root.findall(P + "custShowLst") + root.findall(".//{*}sectionLst"):
        node.getparent().remove(node)
    parts[MAIN] = serialize(root)
    for key, kind in ((relationships_path(MAIN), "slide"), ("_rels/.rels", "thumbnail")):
        rels = parse(parts[key])
        for rel in list(rels):
            if rel.get("Type", "").endswith("/" + kind):
                rels.remove(rel)
        parts[key] = serialize(rels)
    # Cached slide titles and thumbnail images can disclose a retired sampling campaign.
    if "docProps/app.xml" in parts:
        props = parse(parts["docProps/app.xml"])
        for item in list(props):
            if XML.QName(item).localname in ("TitlesOfParts", "HeadingPairs", "Slides", "Notes", "HiddenSlides"):
                props.remove(item)
        parts["docProps/app.xml"] = serialize(props)
    inherited = {k: v for k, v in parts.items() if k.startswith(("ppt/slideMasters/", "ppt/slideLayouts/",
                                                                 "ppt/theme/")) and k.endswith(".xml")}
    return Presentation(BytesIO(pack(parts))), inherited


def monitoring_layout(deck, spec, cover):
    from pptx.enum.shapes import PP_PLACEHOLDER as PH
    layouts = [layout for master in deck.slide_masters for layout in master.slide_layouts]
    if "layout_index" in spec:
        index = spec["layout_index"]
        if type(index) is not int or not 0 <= index < len(layouts):
            raise ValueError("Choose a valid zero-based layout_index from the template")
        return layouts[index]
    candidates = []
    for layout in layouts:
        slots = {s.placeholder_format.type for s in layout.placeholders}
        if not slots.intersection((PH.TITLE, PH.CENTER_TITLE)):
            continue
        if cover and (PH.SUBTITLE in slots or PH.CENTER_TITLE in slots):
            return layout
        if slots.intersection((PH.BODY, PH.OBJECT)):
            candidates.append(layout)
    if candidates:
        return next((s for s in candidates if s._element.get("type") in ("obj", "tx")), candidates[0])
    return min(layouts, key=lambda s: (s._element.get("type") != "blank", len(s.placeholders)))


def _write_slot_text(slot, text, width, height, preferred, floor, force_color=None):
    frame = slot.text_frame
    frame.clear()
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.word_wrap = True
    try:
        size = display_size(text, max(Pt(48), width - Pt(12)), max(Pt(20), height - Pt(8)), preferred, floor)
    except ValueError:
        size = floor
    lines = str(text).split("\n")
    for idx, line in enumerate(lines):
        para = frame.paragraphs[0] if idx == 0 else frame.add_paragraph()
        for seg, is_bold in split_inline_bold(line):
            run = para.add_run()
            run.text = seg
            run.font.size = Pt(size)
            if is_bold:
                run.font.bold = True
            if force_color:
                run.font.color.rgb = RGBColor.from_string(force_color)


def fill_template(slide, spec, canvas, ctx=None, deck=None):
    """Inherit template styling and footers while fitting text, charts, tables, figures and cards."""
    from pptx.enum.shapes import PP_PLACEHOLDER as PH
    width, height = canvas
    palette = slide_palette(deck, slide)
    title = next((s for s in slide.placeholders if s.placeholder_format.type in
                  (PH.TITLE, PH.CENTER_TITLE) and s.has_text_frame), None)
    body = next((s for s in slide.placeholders if s.placeholder_format.type in
                 (PH.OBJECT, PH.BODY, PH.SUBTITLE) and s.has_text_frame), None)
    lines = spec.get("lines", [])
    has_visual = any(k in spec for k in ("table", "chart", "image"))
    has_columns = bool(spec.get("columns"))
    has_metrics = bool(spec.get("metrics"))
    keep_footer_types = (PH.FOOTER, PH.SLIDE_NUMBER, PH.DATE)
    footer_top = height
    for slot in list(slide.placeholders):
        ph_type = slot.placeholder_format.type
        if ph_type in keep_footer_types:
            sx, sy, sw, sh = slot.left, slot.top, slot.width, slot.height
            if None not in (sx, sy, sw, sh) and sx >= 0 and sy >= 0 and sw > 0 and sh > 0 and sx + sw <= width and sy + sh <= height:
                footer_top = min(footer_top, sy)
                continue
            slot._element.getparent().remove(slot._element)
            continue
        if slot != title and (slot != body or not lines or has_columns):
            slot._element.getparent().remove(slot._element)

    def box(left, top, w, h):
        return round(left * width), round(top * height), round(w * width), round(h * height)

    def place(slot, name, text, region, force=False, preferred=20, floor=10):
        created = slot is None
        if created:
            slot = slide.shapes.add_textbox(*region)
            slot.text_frame.word_wrap = True
        else:
            x, y, w, h = slot.left, slot.top, slot.width, slot.height
            if (force or None in (x, y, w, h) or min(x, y) < 0 or min(w, h) <= 0
                    or x + w > width or y + h > height):
                slot.left, slot.top, slot.width, slot.height = region
        slot.name = name
        _write_slot_text(slot, text, slot.width, slot.height, preferred, floor,
                         force_color=palette["ink"] if created else None)
        return slot

    extra_content = has_visual or has_columns or has_metrics or bool(spec.get("subtitle")) or bool(spec.get("takeaway"))
    compact = (extra_content or (body is None and lines)) and title is not None and (
        (title.top or 0) + (title.height or 0) > height * .26)
    label = place(title, "Heading", spec["title"], box(.05, .04, .90, .14), compact, preferred=28, floor=12)
    top = max(.21, (label.top + label.height) / height + .025)
    if spec.get("subtitle"):
        sub = plain(spec["subtitle"])
        sub_box = box(.05, top, .90, .065)
        sub_shape = slide.shapes.add_textbox(*sub_box)
        sub_shape.name = "Subtitle"
        size = display_size(sub, sub_box[2] - Pt(8), sub_box[3] - Pt(2), 15, 10)
        compose_text(sub_shape.text_frame, sub, size, palette["muted"], False)
        top += .075
    bottom = min(.93, (footer_top / height) - .015) if footer_top < height else .92
    if spec.get("source_note"):
        src = plain(spec["source_note"])
        src_h = .048
        src_box = box(.05, bottom - src_h, .90, src_h)
        src_shape = slide.shapes.add_textbox(*src_box)
        src_shape.name = "SourceNote"
        size = display_size(src, src_box[2] - Pt(6), src_box[3] - Pt(2), 10, 8)
        compose_text(src_shape.text_frame, src, size, palette["muted"], False)
        bottom -= src_h + .012
    if spec.get("takeaway"):
        tk = plain(spec["takeaway"])
        tk_h = .095
        tk_box = box(.05, bottom - tk_h, .90, tk_h)
        banner = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, *tk_box)
        banner.name = "BannerBg-1"
        banner.fill.solid()
        banner.fill.fore_color.rgb = RGBColor.from_string(palette["banner_bg"])
        banner.line.fill.background()
        banner.shadow.inherit = False
        tk_tb = slide.shapes.add_textbox(tk_box[0] + round(Pt(12)), tk_box[1] + round(Pt(4)),
                                         tk_box[2] - round(Pt(24)), tk_box[3] - round(Pt(8)))
        tk_tb.name = "Takeaway"
        size = display_size(tk, tk_tb.width - Pt(8), tk_tb.height - Pt(4), 14, 10)
        compose_text(tk_tb.text_frame, tk, size, palette["ink"], True)
        bottom -= tk_h + .018
    if has_metrics:
        met_h = min(.20, max(.14, (bottom - top) * (.45 if not (has_visual or lines or has_columns) else .28)))
        metrics_block(slide, spec["metrics"], box(.05, top, .90, met_h), palette)
        top += met_h + .022
    avail_h = max(.18, bottom - top)
    if has_columns:
        columns_block(slide, spec["columns"], box(.05, top, .90, avail_h), palette)
        return
    if has_visual:
        region = box(.05, top, .52 if lines else .90, avail_h)
        if "table" in spec:
            table_block(slide, spec["table"], region, themed=True)
        elif "chart" in spec:
            chart_block(slide, spec["chart"], region, themed=True)
        else:
            image_block(ctx, slide, spec["image"], region, palette["muted"])
    if lines:
        area = box(.60 if has_visual else .05, top, .35 if has_visual else .90, avail_h)
        force_body = has_visual or has_metrics or bool(spec.get("subtitle")) or bool(spec.get("takeaway")) or bool(spec.get("source_note"))
        place(body, "Line-1", "\n".join(lines), area, force_body, preferred=18 if has_visual else 20, floor=9)


def new_page(slide, spec, first, canvas=None, ctx=None, deck=None):
    title = plain(spec["title"])
    lines = spec.get("lines", [])
    if not isinstance(lines, list) or len(lines) > 7:
        raise ValueError("Use at most seven bullet points on a slide")
    for message in lines:
        plain(message)
    visuals = [k for k in ("chart", "table", "image") if k in spec]
    if len(visuals) > 1:
        raise ValueError("Use at most one primary visual (chart, table or image) per slide")
    has_visual = bool(visuals)
    has_columns = bool(spec.get("columns"))
    has_metrics = bool(spec.get("metrics"))
    cover = first and len(lines) <= 3 and not has_visual and not has_columns and not has_metrics and not spec.get("takeaway")
    if not first and not has_visual and not lines and not has_columns and not has_metrics:
        raise ValueError("Missing body text, columns, metrics or visual object")
    if canvas:
        fill_template(slide, spec, canvas, ctx=ctx, deck=deck)
        return
    palette = slide_palette(None, slide)
    def region(x, y, w, h):
        return tuple(round(Pt(v)) for v in (x, y, w, h))
    def lettering(name, words, box, preference, bold=False, color=None, floor=None):
        shape = slide.shapes.add_textbox(*box)
        shape.name = name
        min_pt = floor if floor is not None else (16 if bold else 11)
        size = display_size(words, box[2], box[3], preference, min_pt)
        compose_text(shape.text_frame, words, size, color or ("14364C" if bold else "2C4E61"), bold)
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE,
                                 *(region(54, 82, 120, 6) if cover else region(45, 34, 6, 46)))
    bar.name = "Rule-1"
    bar.fill.solid()
    bar.fill.fore_color.rgb = RGBColor.from_string("02817B")
    bar.line.fill.background()
    bar.shadow.inherit = False
    if cover:
        lettering("Heading", title, region(54, 107, 860, 148), 42, True)
        y_cur = 266
        if spec.get("subtitle"):
            sub = plain(spec["subtitle"])
            lettering("Subtitle", sub, region(55, y_cur, 835, 42), 20, False, "4A6475", floor=12)
            y_cur += 52
        for offset, line in enumerate(lines):
            lettering(f"Line-{offset + 1}", line, region(55, y_cur + 56 * offset, 835, 52), 20)
        if spec.get("source_note"):
            lettering("SourceNote", plain(spec["source_note"]), region(55, 494, 850, 28), 11, False, "4A6475", floor=9)
        return
    lettering("Heading", title, region(70, 18, 848, 76), 30, True, floor=15)
    top_y = 102
    if spec.get("subtitle"):
        lettering("Subtitle", plain(spec["subtitle"]), region(70, top_y, 840, 28), 14, False, "4A6475", floor=10)
        top_y += 34
    bot_y = 516
    if spec.get("source_note"):
        lettering("SourceNote", plain(spec["source_note"]), region(46, bot_y - 24, 868, 22), 10, False, "4A6475", floor=8)
        bot_y -= 30
    if spec.get("takeaway"):
        tk = plain(spec["takeaway"])
        tk_h = 46
        banner = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, *region(46, bot_y - tk_h, 868, tk_h))
        banner.name = "BannerBg-1"
        banner.fill.solid()
        banner.fill.fore_color.rgb = RGBColor.from_string(palette["banner_bg"])
        banner.line.fill.background()
        banner.shadow.inherit = False
        lettering("Takeaway", tk, region(62, bot_y - tk_h + 4, 836, tk_h - 8), 14, True, palette["ink"], floor=10)
        bot_y -= tk_h + 12
    if has_metrics:
        met_h = 96 if (has_visual or lines or has_columns) else min(160, bot_y - top_y - 20)
        metrics_block(slide, spec["metrics"], region(46, top_y, 868, met_h), palette)
        top_y += met_h + 14
    avail_h = max(120, bot_y - top_y)
    if has_columns:
        columns_block(slide, spec["columns"], region(46, top_y, 868, avail_h), palette)
        return
    if has_visual:
        bounds = region(44, top_y + 6, 548 if lines else 868, avail_h - 12)
        if "table" in spec:
            table_block(slide, spec["table"], bounds)
        elif "chart" in spec:
            chart_block(slide, spec["chart"], bounds)
        else:
            image_block(ctx, slide, spec["image"], bounds, palette["muted"])
    if lines:
        height = (avail_h - 12) / len(lines)
        for offset, line in enumerate(lines):
            box = region(624 if has_visual else 70, top_y + 8 + offset * height,
                         288 if has_visual else 820, max(24, height - 5))
            lettering(f"Line-{offset + 1}", line, box, 18 if has_visual else 22, floor=10)


def create(ctx, prior):
    pages = prior["plan"]["pages"]
    template = prior["plan"].get("template")
    canvas, inherited = None, {}
    if template:
        deck, inherited = template_deck(ctx.source(template))
        canvas = deck.slide_width, deck.slide_height
    else:
        deck = Presentation()
        deck.slide_width, deck.slide_height = Pt(960), Pt(540)
    identifier = str(ctx.case["case_id"]).casefold()
    def contains(value):
        if isinstance(value, list):
            return any(contains(item) for item in value)
        if isinstance(value, dict):
            return any(contains(item) for item in value.values())
        return isinstance(value, str) and identifier in value.casefold()
    if contains(pages):
        raise ValueError("Remove the case identifier from titles, charts, body text and notes")
    for number, spec in enumerate(pages, 1):
        cover = (number == 1 and not any(k in spec for k in ("chart", "table", "image", "columns", "metrics")))
        layout = monitoring_layout(deck, spec, cover) if template else deck.slide_layouts[6]
        slide = deck.slides.add_slide(layout)
        new_page(slide, spec, number == 1, canvas, ctx=ctx, deck=deck)
        if spec.get("notes") is not None:
            notes = spec["notes"]
            if not isinstance(notes, str) or not notes.strip() or "\r" in notes:
                raise ValueError("Notes must contain text with newline-separated paragraphs")
            notes_frame(slide).text = notes
    output = BytesIO()
    deck.save(output)
    with ZipFile(output) as opened:
        files = {part: opened.read(part) for part in opened.namelist()}
    for key, data in files.items():
        if key in inherited:
            files[key] = inherited[key]
            continue
        if not key.endswith(".xml"):
            continue
        root = parse(data)
        nodes = root.xpath("//a:normAutofit | //a:spAutoFit", namespaces=NS)
        for node in nodes:
            parent = node.getparent()
            if parent.find(A + "noAutofit") is None:
                parent.replace(node, XML.Element(A + "noAutofit"))
            else:
                parent.remove(node)
        if nodes:
            files[key] = serialize(root)
    return pack(files), list(range(1, len(pages) + 1)), [], [], 0


def apply(ctx, prior):
    """Apply authorized changes to a copy or compose an editable deck from a storyboard."""
    if Presentation is None:
        raise ValueError("Deck editing requires python-pptx and lxml")
    mode = prior["plan"]["mode"]
    data, order, changes, removed, appended = edit(ctx, prior) if mode == "edit" else create(ctx, prior)
    path = ctx.work / "revised.pptx"
    atomic(path, data)
    ctx.pin(path.name)
    return {"mode": mode, "deck": path.name, "deck_sha256": digest(path), "page_count": len(order) + appended,
            "changes": changes, "order": order, "removed": removed, "appended_count": appended}


if __name__ == "__main__":
    run_stage(2, apply)
