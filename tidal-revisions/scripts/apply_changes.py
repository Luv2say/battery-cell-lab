import sys; sys.dont_write_bytecode = True

from decimal import Decimal
from io import BytesIO
import math
import posixpath
import re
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


def modify_text(shape, operation):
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
        if not targets or any("set" in e for e in edits):
            raise ValueError("Use one notes set operation for a missing tidal briefing")
        root = parse(parts[targets[0]])
        bodies = root.xpath(".//p:sp[p:nvSpPr/p:nvPr/p:ph[@type='body']]/p:txBody", namespaces=NS)
        if len(bodies) != 1:
            raise ValueError("Missing or ambiguous speaker notes body on " + slide)
        for change in edits:
            revise(bodies[0], change["before"], change["after"])
        parts[targets[0]] = serialize(root)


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
        for action in operations:
            index, op, object_id = action["page"], action["op"], action.get("shape_id")
            if type(index) is not int or index not in order:
                raise ValueError("Edit references a removed or missing slide")
            part = names[index - 1]
            if op == "notes":
                continue
            if op in ("replace", "cell"):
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
            else:
                raise ValueError("Unsupported operation " + str(op))
        for path, tree in trees.items():
            parts[path] = serialize(tree)
        if any(op["op"] == "notes" for op in operations):
            edit_notes(source, archive, parts, names, operations)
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
        removed = [i for i in range(1, len(names) + 1) if i not in order]
        return pack(parts), order, operations, removed


def display_size(content, width, height, preferred, floor):
    def measure(s):
        return sum(1 if unicodedata.east_asian_width(c) in ("W", "F") else
                   0.35 if c in " Ijilt!,.:" else 0.67 for c in s)
    for size in range(preferred, floor - 1, -1):
        line = width * 0.94 / Pt(size)
        words = re.findall(r"[A-Za-z0-9−+%°./_-]+|.", content)
        rows, position = 1, 0.0
        for word in words:
            advance = measure(word)
            if advance > line:
                break
            if position + advance > line:
                rows, position = rows + 1, 0.0
            position += advance
        else:
            if rows * Pt(size * 1.32) <= height:
                return size
    raise ValueError("Text cannot fit at an allowed size. Split the slide")


def compose_text(frame, text, points, color, strong=False, centered=False, themed=False):
    frame.clear()
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.word_wrap = True
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    paragraph = frame.paragraphs[0]
    paragraph.alignment = PP_ALIGN.CENTER if centered else PP_ALIGN.LEFT
    paragraph.space_before = paragraph.space_after = Pt(0)
    run = paragraph.add_run()
    run.text = text
    if themed:
        run.font.size, run.font.bold = Pt(points), strong
        run.font.color.theme_color = MSO_THEME_COLOR.BACKGROUND_1 if strong else MSO_THEME_COLOR.TEXT_1
        return
    run.font.size, run.font.bold, run.font.name = Pt(points), strong, "Arial"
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
    frame = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, *box, chart_data(spec))
    frame.name = "Plot"
    chart = frame.chart
    chart.has_title = False
    chart.has_legend = True
    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
    chart.legend.include_in_layout = False
    chart.font.size = Pt(13)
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
        series.invert_if_negative = False
        if not themed:
            series.format.fill.solid()
            series.format.fill.fore_color.rgb = RGBColor.from_string(color)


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
    layouts = deck.slide_layouts
    if "layout_index" in spec:
        index = spec["layout_index"]
        if type(index) is not int or not 0 <= index < len(layouts):
            raise ValueError("Choose a valid zero-based layout_index from the monitoring template")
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


def fill_template(slide, spec, canvas):
    """Inherit title and paragraph styles. Reserve space for one native measurement object."""
    from pptx.enum.shapes import PP_PLACEHOLDER as PH
    width, height = canvas
    title = next((s for s in slide.placeholders if s.placeholder_format.type in
                  (PH.TITLE, PH.CENTER_TITLE) and s.has_text_frame), None)
    body = next((s for s in slide.placeholders if s.placeholder_format.type in
                 (PH.OBJECT, PH.BODY, PH.SUBTITLE) and s.has_text_frame), None)
    lines = spec.get("lines", [])
    data = "table" in spec or "chart" in spec
    for slot in list(slide.placeholders):
        if slot != title and (slot != body or not lines):
            slot._element.getparent().remove(slot._element)

    def box(left, top, w, h):
        return round(left * width), round(top * height), round(w * width), round(h * height)

    def place(slot, name, text, region, force=False):
        if slot is None:
            slot = slide.shapes.add_textbox(*region)
            slot.text_frame.word_wrap = True
        else:
            x, y, w, h = slot.left, slot.top, slot.width, slot.height
            if (force or None in (x, y, w, h) or min(x, y) < 0 or min(w, h) <= 0
                    or x + w > width or y + h > height):
                slot.left, slot.top, slot.width, slot.height = region
        slot.name = name
        slot.text_frame.auto_size = MSO_AUTO_SIZE.NONE
        slot.text = text
        return slot

    compact = (data or body is None and lines) and title is not None and (
        (title.top or 0) + (title.height or 0) > height * .27)
    label = place(title, "Heading", spec["title"], box(.05, .04, .90, .16), compact)
    top = max(.24, (label.top + label.height) / height + .03)
    if data:
        region = box(.05, top, .52 if lines else .90, .90 - top)
        if "table" in spec:
            table_block(slide, spec["table"], region, themed=True)
        else:
            chart_block(slide, spec["chart"], region, themed=True)
    if lines:
        area = box(.60 if data else .05, top, .35 if data else .90, .90 - top)
        place(body, "Line-1", "\n".join(lines), area, data)


def new_page(slide, spec, first, canvas=None):
    title = plain(spec["title"])
    lines = spec.get("lines", [])
    if not isinstance(lines, list) or len(lines) > 5:
        raise ValueError("Use at most five single-line points on a slide")
    for message in lines:
        plain(message)
    if "chart" in spec and "table" in spec:
        raise ValueError("Use one primary data object on a slide")
    content = "chart" in spec or "table" in spec
    cover = first and len(lines) <= 3 and not content
    if not first and not content and not lines:
        raise ValueError("Missing body text or data object")
    if canvas:
        fill_template(slide, spec, canvas)
        return
    def region(x, y, w, h):
        return tuple(round(Pt(v)) for v in (x, y, w, h))
    def lettering(name, words, box, preference, bold=False):
        shape = slide.shapes.add_textbox(*box)
        shape.name = name
        size = display_size(words, box[2], box[3], preference, 17 if bold else 13)
        compose_text(shape.text_frame, words, size, "14364C" if bold else "2C4E61", bold)
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE,
                                 *(region(54, 82, 120, 6) if cover else region(45, 37, 6, 48)))
    bar.name = "Rule-1"
    bar.fill.solid()
    bar.fill.fore_color.rgb = RGBColor.from_string("02817B")
    bar.line.fill.background()
    bar.shadow.inherit = False
    if cover:
        lettering("Heading", title, region(54, 107, 860, 158), 43, True)
        for offset, line in enumerate(lines):
            lettering(f"Line-{offset + 1}", line, region(55, 280 + 65 * offset, 835, 62), 21)
    else:
        lettering("Heading", title, region(72, 19, 846, 85), 31, True)
        if content:
            bounds = region(44, 126, 554 if lines else 865, 367)
            if "table" in spec:
                table_block(slide, spec["table"], bounds)
            else:
                chart_block(slide, spec["chart"], bounds)
        for offset, line in enumerate(lines):
            height = 354 / len(lines)
            box = region(638 if content else 70, 132 + offset * height, 270 if content else 820, height - 5)
            lettering(f"Line-{offset + 1}", line, box, 19 if content else 25)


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
        cover = number == 1 and "chart" not in spec and "table" not in spec
        layout = monitoring_layout(deck, spec, cover) if template else deck.slide_layouts[6]
        slide = deck.slides.add_slide(layout)
        new_page(slide, spec, number == 1, canvas)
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
    return pack(files), list(range(1, len(pages) + 1)), [], []


def apply(ctx, prior):
    """Apply authorized changes to a copy or compose an editable deck from a storyboard."""
    if Presentation is None:
        raise ValueError("Deck editing requires python-pptx and lxml")
    mode = prior["plan"]["mode"]
    data, order, changes, removed = edit(ctx, prior) if mode == "edit" else create(ctx, prior)
    path = ctx.work / "revised.pptx"
    atomic(path, data)
    ctx.pin(path.name)
    return {"mode": mode, "deck": path.name, "deck_sha256": digest(path), "page_count": len(order),
            "changes": changes, "order": order, "removed": removed}


if __name__ == "__main__":
    run_stage(2, apply)
