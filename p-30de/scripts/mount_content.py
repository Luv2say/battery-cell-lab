import sys; sys.dont_write_bytecode = True

from hashlib import sha256
from io import BytesIO
from math import ceil, sqrt
import posixpath
import re
import unicodedata


def unquote(value):
    """Read UTF-8 percent escapes in local OOXML package relationships."""
    raw = re.sub(rb"%([0-9a-fA-F]{2})", lambda m: bytes([int(m[1], 16)]), value.encode("utf-8"))
    return raw.decode("utf-8")

from zipfile import ZipFile, ZIP_DEFLATED

from map_frame import atomic, digest, run_stage
from lift_art import chart_spec, contrast, speaker_text
from delta_migration import add_source_chart, design_deck, flatten

try:
    from lxml import etree as XML
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_TICK_LABEL_POSITION
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Pt
except ImportError:
    Presentation = None


FIXED = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")
DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
SCALING = {DRAWING + "normAutofit", DRAWING + "spAutoFit"}


def freeze_structure(template, prepared, migration=False):
    """Restore the template parts from the source and verify their relationships."""
    with ZipFile(template) as source, ZipFile(prepared) as generated:
        original = {k: source.read(k) for k in source.namelist()
                    if k.startswith(FIXED) and not k.endswith("/")}
        parts = {k: generated.read(k) for k in generated.namelist()}
    if {k for k in parts if k.startswith(FIXED)} != set(original):
        raise ValueError("The master, layout or theme inventory changed during composition")
    parts.update(original)
    for key in original:
        if not key.endswith(".rels"):
            continue
        folder = posixpath.dirname(posixpath.dirname(key))
        for rel in XML.fromstring(parts[key]):
            if rel.get("TargetMode") == "External":
                continue
            target = unquote(rel.get("Target").split("#", 1)[0])
            path = posixpath.normpath(posixpath.join(folder, target)).lstrip("/")
            if path not in parts:
                raise ValueError("Lost template resource " + path)
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as package:
        for key, blob in parts.items():
            if key.endswith(".xml") and not (migration and key in original):
                root = XML.fromstring(blob)
                resize = [n for n in root.iter() if n.tag in SCALING]
                if resize and key in original:
                    raise ValueError("Automatic resizing in protected design part " + key)
                for old in resize:
                    parent = old.getparent()
                    if parent.find(DRAWING + "noAutofit") is None:
                        parent.replace(old, XML.Element(DRAWING + "noAutofit"))
                    else:
                        parent.remove(old)
                if resize:
                    blob = XML.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            package.writestr(key, blob)
    return output.getvalue()


def advance(text):
    """Estimate glyph widths and keep measurements and units together."""
    return sum(0 if unicodedata.combining(c) else
               1.0 if unicodedata.east_asian_width(c) in ("F", "W") else
               0.34 if c in "ilI.,:! '" else 0.91 if c in "MW@%" else 0.63 for c in text)


def font_budget(text, width, height, preferred, floor):
    chunks = re.findall(r"[A-Za-z0-9%°±_./μµ−+-]+|.", text)
    for size in range(preferred, floor - 1, -1):
        capacity = 0.94 * width / Pt(size)
        rows, current = 1, 0
        for word in chunks:
            amount = advance(word)
            if amount > capacity:
                break
            if current + amount > capacity:
                rows, current = rows + 1, 0
            current += amount
        else:
            if ceil(rows * Pt(1.32 * size)) <= height:
                return size
    raise ValueError("Shorten the text, split the table or add a slide to fit the available space")


def fill_text(frame, value, color, size, strong=False, center=False):
    frame.clear()
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.margin_top = frame.margin_bottom = frame.margin_left = frame.margin_right = 0
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    line = frame.paragraphs[0]
    line.alignment = PP_ALIGN.CENTER if center else PP_ALIGN.LEFT
    line.space_after = line.space_before = Pt(0)
    run = line.add_run()
    run.text = value
    run.font.name = "Arial"
    run.font.bold = strong
    run.font.size = Pt(size)
    run.font.color.rgb = RGBColor.from_string(color)
    east = OxmlElement("a:ea")
    east.set("typeface", "Microsoft YaHei")
    run._r.get_or_add_rPr().append(east)


def label(slide, box, name, text, color, preferred, strong=False):
    size = font_budget(text, box[2], box[3], min(28, preferred) if strong else preferred,
                       14 if strong else 13)
    # Reuse a compatible layout slot once, then make its inherited geometry explicit.
    kinds = {"title", "ctrTitle"} if strong else {"body", "subTitle", "obj"}
    shape = None
    for slot in slide.placeholders:
        mark = slot.element.find("./{*}nvSpPr/{*}nvPr/{*}ph")
        if (mark is not None and mark.get("type", "obj") in kinds
                and slot.has_text_frame and not slot.text.strip()):
            shape = slot
            break
    if shape is None:
        shape = slide.shapes.add_textbox(*box)
    else:
        shape.left, shape.top, shape.width, shape.height = box
    shape.name = name
    shape.fill.background()
    shape.line.fill.background()
    fill_text(shape.text_frame, text, color, size, strong)


def rule(slide, box, color):
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *box)
    bar.name = f"Rule-{bar.shape_id}"
    bar.fill.solid()
    bar.fill.fore_color.rgb = RGBColor.from_string(color)
    bar.line.fill.background()
    bar.shadow.inherit = False
    for child in list(bar.element):
        if child.tag.endswith("}txBody"):
            bar.element.remove(child)


def readings(slide, box, data, tokens, migration=False):
    values = [[str(v) for v in row] for row in [data["head"]] + data["body"]]
    cols, rows = len(values[0]), len(values)
    if not migration and (not 1 <= cols <= 8 or not 2 <= rows <= 12):
        raise ValueError("A table may contain up to eight columns and eleven data rows")
    transparent = data.get("transparent", True)
    ink = tokens["ink"] if transparent else tokens["panel_ink"]
    x, y, width, height = box
    used = min(height, rows * Pt(51))
    shape = slide.shapes.add_table(rows, cols, x, y + (height - used) // 2, width, used)
    shape.name = "Readings"
    table = shape.table
    props = table._tbl.find(DRAWING + "tblPr")
    props.clear()
    props.append(OxmlElement("a:noFill"))
    weights = [max(5.5, max(advance(v) for v in col)) for col in zip(*values)]
    widths = [int(width * n / sum(weights)) for n in weights]
    widths[-1] += width - sum(widths)
    for i, w in enumerate(widths):
        table.columns[i].width = w
    for r, row in enumerate(values):
        for c, value in enumerate(row):
            cell = table.cell(r, c)
            cell.margin_left = cell.margin_right = Pt(5)
            cell.margin_top = cell.margin_bottom = Pt(2)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            if transparent:
                cell.fill.background()
            else:
                cell.fill.solid()
                cell.fill.fore_color.rgb = RGBColor.from_string(tokens["panel"])
            border = OxmlElement("a:lnB")
            border.set("w", str(Pt(1.35 if r == 0 else 0.5)))
            stroke = OxmlElement("a:solidFill")
            shade = OxmlElement("a:srgbClr")
            shade.set("val", ink)
            alpha = OxmlElement("a:alpha")
            alpha.set("val", "83000" if r == 0 else "37000")
            shade.append(alpha)
            stroke.append(shade)
            border.append(stroke)
            cell._tc.get_or_add_tcPr().insert(0, border)
            if migration:
                chunks = value.splitlines() or [""]
                size = min(fit_source(chunk, widths[c] - Pt(10), (table.rows[r].height - Pt(4)) / len(chunks),
                                      16) for chunk in chunks)
                source_text(cell.text_frame, value, ink, size, r == 0)
            else:
                size = font_budget(value, widths[c] - Pt(10), table.rows[r].height - Pt(4), 17, 11)
                fill_text(cell.text_frame, value, ink, size, strong=(r == 0), center=(c > 0))
    return shape


def exhibit(slide, box, asset, directory):
    x, y, width, height = box
    data = (directory / asset["file"]).read_bytes()
    if sha256(data).hexdigest() != asset["sha256"]:
        raise ValueError("Image digest mismatch")
    scale = min(width / asset["width"], height / asset["height"])
    w, h = round(asset["width"] * scale), round(asset["height"] * scale)
    if min(w, h) < Pt(8):
        raise ValueError("The source image is too narrow to read")
    picture = slide.shapes.add_picture(BytesIO(data), x + (width - w) // 2, y + (height - h) // 2, w, h)
    picture.name = "Evidence"
    return picture


def station_chart(slide, box, chart, tokens, background):
    data = CategoryChartData()
    data.categories = chart["categories"]
    for row in chart["series"]:
        data.add_series(row["name"], row["values"])
    kinds = {"column": XL_CHART_TYPE.COLUMN_CLUSTERED, "bar": XL_CHART_TYPE.BAR_CLUSTERED,
             "line": XL_CHART_TYPE.LINE_MARKERS}
    shape = slide.shapes.add_chart(kinds[chart["type"]], *box, data)
    shape.name = "Station chart"
    plot = shape.chart
    # Resolve the chart ground explicitly to avoid Office applying a white plot on a dark master.
    props = OxmlElement("c:spPr")
    fill = OxmlElement("a:solidFill")
    rgb = OxmlElement("a:srgbClr")
    rgb.set("val", background)
    fill.append(rgb)
    props.append(fill)
    plot._chartSpace.insert_element_before(props, "c:txPr", "c:externalData")
    ink = RGBColor.from_string(tokens["ink"])
    plot.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    for axis in (plot.category_axis, plot.value_axis):
        axis.tick_labels.font.size = Pt(12)
        axis.tick_labels.font.color.rgb = ink
        axis.tick_labels.font.name = "Arial"
        axis.format.line.color.rgb = ink
    plot.value_axis.has_major_gridlines = False
    plot.has_legend = True
    plot.legend.position = XL_LEGEND_POSITION.BOTTOM
    plot.legend.include_in_layout = False
    plot.legend.font.size = Pt(12)
    plot.legend.font.color.rgb = ink
    if "title" in chart:
        plot.has_title = True
        fill_text(plot.chart_title.text_frame, chart["title"], tokens["ink"], 16, True, True)
    if "unit" in chart:
        plot.value_axis.has_title = True
        fill_text(plot.value_axis.axis_title.text_frame, chart["unit"], tokens["ink"], 12, center=True)
    palette = [tokens["accent"], "EC9332", "83C5F6", "604C95", "B64C2C", "EEBDEE", "01436F",
               "D1D879", "8C3B79", "2F6D58", "F7FCFF", "122C38"]
    colors = list(dict.fromkeys(color for color in palette if contrast(color, background) >= 3))
    for i, series in enumerate(plot.series):
        color = RGBColor.from_string(colors[i % len(colors)])
        if chart["type"] == "line":
            series.format.line.color.rgb = color
            series.format.line.width = Pt(2.5)
            series.marker.format.fill.solid()
            series.marker.format.fill.fore_color.rgb = color
            series.marker.format.line.color.rgb = color
            series.smooth = False
        else:
            series.invert_if_negative = False
            series.format.fill.solid()
            series.format.fill.fore_color.rgb = color


def populate(slide, item, first, earlier, prepared, folder):
    x, y, right, bottom = earlier["safe"]
    width, height = right - x, bottom - y
    tokens = prepared["colors"]
    lines = item.get("lines", [])
    if len(lines) > 5:
        raise ValueError("Split body text across slides after five lines")

    def area(a, b, w, h):
        return int(x + a * width), int(y + b * height), int(w * width), int(h * height)

    graphic = any(k in item for k in ("picture", "table", "chart"))
    if first and not graphic and len(lines) <= 3:
        rule(slide, area(0.015, 0.135, 0.115, 0.012), tokens["accent"])
        label(slide, area(0.015, 0.175, 0.955, 0.34), "Heading", item["title"], tokens["ink"], 42, True)
        for idx, row in enumerate(lines):
            label(slide, area(0.015, 0.55 + idx * 0.128, 0.955, 0.124),
                  f"Line-{idx + 1}", row, tokens["ink"], 21)
        return
    rule(slide, area(0, 0.027, 0.007, 0.139), tokens["accent"])
    label(slide, area(0.026, 0, 0.97, 0.197), "Heading", item["title"], tokens["ink"], 31, True)
    if graphic:
        stacked = "chart" in item or ("table" in item and len(item["table"]["head"]) > 3)
        if "picture" in item:
            asset = prepared["assets"][item["picture"]]
            stacked = asset["width"] / asset["height"] > 2.15
        if not lines:
            box = area(0.015, 0.225, 0.97, 0.75)
        elif stacked and len(lines) <= 2:
            foot = 0.128 * len(lines)
            box = area(0.015, 0.225, 0.97, 0.72 - foot)
            for idx, row in enumerate(lines):
                label(slide, area(0.015, 0.985 - foot + idx * 0.128, 0.97, 0.124),
                      f"Line-{idx + 1}", row, tokens["ink"], 18)
        else:
            box = area(0, 0.228, 0.615, 0.745)
            stride = 0.695 / len(lines)
            for idx, row in enumerate(lines):
                label(slide, area(0.66, 0.25 + idx * stride, 0.338, stride * 0.96),
                      f"Line-{idx + 1}", row, tokens["ink"], 19)
        if "table" in item:
            readings(slide, box, item["table"], tokens)
        elif "chart" in item:
            station_chart(slide, box, chart_spec(item["chart"]), tokens, earlier["background"])
        else:
            exhibit(slide, box, asset, folder)
    else:
        if not lines:
            raise ValueError("A body slide requires points, a table, a chart or a figure")
        step = 0.715 / len(lines)
        for idx, row in enumerate(lines):
            top = 0.246 + idx * step
            rule(slide, area(0.021, top + 0.47 * step, 0.025, 0.007), tokens["accent"])
            label(slide, area(0.076, top, 0.91, step * 0.965),
                  f"Line-{idx + 1}", row, tokens["ink"], 24)


def fit_source(value, width, height, preferred):
    """Fit source text without dropping a long paragraph, measurement or footnote."""
    try:
        return font_budget(value, width, height, preferred, 7)
    except ValueError:
        return max(5, min(7, int(height / Pt(1.35))))


def source_text(frame, value, color, size, strong=False):
    fill_text(frame, "", color, size, strong)
    frame.text = value
    for paragraph in frame.paragraphs:
        paragraph.space_before = paragraph.space_after = Pt(0)
        paragraph.alignment = PP_ALIGN.LEFT
        for run in paragraph.runs:
            run.font.size, run.font.name, run.font.bold = Pt(size), "Arial", strong
            run.font.color.rgb = RGBColor.from_string(color)


def transfer_slide(slide, source, page, base, prepared, folder):
    """Use the target safe rectangle for all source exhibits and every body line."""
    by_id = {obj.shape_id: obj for obj in flatten(source.shapes)}
    tokens = prepared["colors"]
    left, top, right, bottom = base["safe"]
    width, height = right - left, bottom - top
    gap = max(1, int(height * 0.018))
    shows, lines = page["exhibits"], page["lines"]
    if page["title"]:
        header = int(height * (0.20 if shows or lines else 0.45))
        y = top if shows or lines else top + (height - header) // 2
        label(slide, (left, y, width, header), "Heading", page["title"], tokens["ink"], 28, True)
        top += header + gap
    available = bottom - top
    if lines:
        text_height = available if not shows else min(int(available * 0.43),
                                                      max(int(available * 0.15), len(lines) * Pt(23)))
        line_height = text_height // len(lines)
        for idx, line in enumerate(lines):
            shape = slide.shapes.add_textbox(left, top + line_height * idx, width, line_height)
            shape.name = f"Line-{idx + 1}"
            source_text(shape.text_frame, line, tokens["ink"], fit_source(line, width, line_height, 20))
        top += text_height + gap
    if not shows:
        return
    height = bottom - top
    cols = min(len(shows), max(1, round(sqrt(len(shows) * width / height / 1.35))))
    rows = ceil(len(shows) / cols)
    h = (height - (rows - 1) * gap) // rows
    for idx, item in enumerate(shows):
        row, col = divmod(idx, cols)
        count = min(cols, len(shows) - row * cols)
        w = (width - (count - 1) * gap) // count
        box = left + col * (w + gap), top + row * (h + gap), w, h
        if item["kind"] == "picture":
            shape = exhibit(slide, box, prepared["assets"][item["picture"]], folder)
        elif item["kind"] == "chart":
            shape = add_source_chart(slide, by_id[item["shape_id"]], box, item["chart"])
        else:
            shape = readings(slide, box, item["table"], tokens, migration=True)
        shape.name = f"Source-{idx + 1}-{item['kind']}"


def mount(ctx, prior):
    """Lay out editable text, tables and proportional figures within the master bounds."""
    if Presentation is None:
        raise ValueError("Mounting the template requires python-pptx and lxml")
    frame = ctx.prior(1)
    plan = frame["plan"]
    original = ctx.source(plan["template"])
    deck = design_deck(original)
    old = Presentation(str(ctx.source(plan["source"]))) if plan.get("migration") else None
    if (deck.slide_width, deck.slide_height) != (frame["width"], frame["height"]):
        raise ValueError("Template dimensions changed")
    layout = deck.slide_masters[frame["master_index"]].slide_layouts[frame["layout_index"]]
    sequence = deck.slides._sldIdLst
    for item in list(sequence):
        deck.part.drop_rel(item.rId)
        sequence.remove(item)
    # A fresh notes master otherwise introduces a new theme part into the protected template.
    if not any(rel.reltype == RT.NOTES_MASTER for rel in deck.part.rels.values()):
        master = deck.notes_master.part
        for rel in list(master.rels.values()):
            if rel.reltype == RT.THEME:
                master.drop_rel(rel.rId)
        master.relate_to(layout.slide_master.part.part_related_by(RT.THEME), RT.THEME)
    counts, notes = [], []
    for number, spec in enumerate(plan["pages"], 1):
        if number == 1:
            strings = [spec["title"], *spec.get("lines", [])]
            if "table" in spec:
                table = spec["table"]
                strings.extend(str(v) for row in [table["head"]] + table["body"] for v in row)
            if "chart" in spec:
                chart = chart_spec(spec["chart"])
                strings.extend([chart.get("title", ""), chart.get("unit", ""), *chart["categories"],
                                *(series["name"] for series in chart["series"])])
            if str(ctx.case["case_id"]).casefold() in " ".join(strings).casefold():
                raise ValueError("The cover or its table contains the case identifier")
        slide = deck.slides.add_slide(layout)
        if old is None:
            populate(slide, spec, number == 1, frame, prior, ctx.work)
        else:
            transfer_slide(slide, old.slides[number - 1], spec, frame, prior, ctx.work)
        script = speaker_text(spec)
        slide.notes_slide.notes_text_frame.text = script
        notes.append(f"## Slide {number} — {spec['title']}\n\n{script}")
        for ghost in list(slide.placeholders):
            if ghost.name != "Heading" and not re.fullmatch(r"Line-[1-5]", ghost.name):
                ghost.element.getparent().remove(ghost.element)
        counts.append(len(slide.shapes))
    generated = BytesIO()
    deck.save(generated)
    destination = ctx.work / "mounted.pptx"
    atomic(destination, freeze_structure(original, generated, old is not None))
    ctx.pin(destination.name)
    atomic(ctx.work / "speaker_notes.md", ("\n\n".join(notes) + "\n").encode("utf-8"))
    ctx.pin("speaker_notes.md")
    return {"deck": destination.name, "notes": "speaker_notes.md", "page_count": len(counts), "objects_per_page": counts,
            "deck_sha256": digest(destination)}


if __name__ == "__main__":
    run_stage(3, mount)
