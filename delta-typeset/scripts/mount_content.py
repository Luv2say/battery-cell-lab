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
from lift_art import chart_spec, contrast, manual_exhibits, page_lines, speaker_text, table_fill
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
        for book in (source, generated):
            if len(book.namelist()) != len(set(book.namelist())):
                raise ValueError("Duplicate OOXML part in the template or mounted deck")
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
            # Preserve frozen original template parts (slideMasters/slideLayouts/theme) byte-for-byte
            # in both migration and manual pages modes, while strictly stripping AutoFit on all
            # generated/migrated slide and notes parts.
            if key.endswith(".xml") and key not in original:
                root = XML.fromstring(blob)
                resize = [n for n in root.iter() if n.tag in SCALING]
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


class TextFitError(ValueError):
    """The current frame cannot fit the complete text at the minimum point size."""


def font_budget(text, width, height, preferred, floor, warnings=None, context="Text"):
    """Use a deterministic budget, including explicit paragraph and soft line breaks."""
    lines = [[(word, advance(word)) for word in re.findall(r"[A-Za-z0-9%°±_./μµ−+-]+|.", line)]
             for line in re.split(r"[\n\v]", text)]
    for size in range(int(preferred), floor - 1, -1):
        capacity = 0.94 * width / Pt(size)
        rows = len(lines)
        wrapped = False
        for chunks in lines:
            current = 0
            for word, amount in chunks:
                if amount > capacity and size > floor:
                    rows = float("inf")
                    break
                # Keep the original editable string intact. The text frame wraps
                # a DOI or formula at glyph boundaries only as a last resort.
                if amount > capacity:
                    wrapped = True
                    widths = map(advance, word)
                else:
                    widths = (amount,)
                for unit in widths:
                    if unit > capacity:
                        raise TextFitError("A single character is wider than the text frame")
                    if current + unit > capacity:
                        rows, current = rows + 1, 0
                    current += unit
        if rows * Pt(1.32 * size) <= height:
            if wrapped and warnings is not None:
                warnings.append(f"{context}: used character-level wrapping for a long word at {size} pt.")
            return size
    raise TextFitError("Shorten the text, split the table or add a slide to fit the available space")


def fit_source(value, width, height, preferred, warnings=None, context="Text"):
    """Fit incoming field notes and table labels without discarding strings or units."""
    try:
        return font_budget(value, width, height, preferred, 7, warnings, context)
    except TextFitError:
        return max(5, min(7, int(height / Pt(1.35))))


def family(layout, major=False, slot=None):
    pair = dict(layout.get("fonts", {}).get("major" if major else "minor", {}))
    if slot is not None:
        spec = next((p for p in layout.get("placeholders", []) if p["idx"] == slot), {})
        pair.update({key: spec[key] for key in ("latin", "ea") if spec.get(key)})
    return {"latin": pair.get("latin") or "Arial", "ea": pair.get("ea") or "Microsoft YaHei"}


def style_run(run, color, size, strong, fonts, baseline=None):
    run.font.name = fonts["latin"]
    run.font.bold = strong
    run.font.size = Pt(size)
    run.font.color.rgb = RGBColor.from_string(color)
    rp = run._r.get_or_add_rPr()
    if baseline is not None:
        rp.set("baseline", str(baseline))
    east = OxmlElement("a:ea")
    east.set("typeface", fonts["ea"])
    rp.append(east)


def fill_text(frame, value, color, size, strong=False, center=False, fonts=None, rich=None):
    """Preserve paragraph hierarchy and scientific baselines while applying the target typeface."""
    frame.clear()
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.margin_top = frame.margin_bottom = frame.margin_left = frame.margin_right = 0
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    fonts = fonts or family({})
    paragraphs = rich or [{"runs": [{"text": line}]} for line in value.split("\n")]
    for i, record in enumerate(paragraphs):
        line = frame.add_paragraph() if i else frame.paragraphs[0]
        line.alignment = PP_ALIGN.CENTER if center else PP_ALIGN.LEFT
        line.space_after = line.space_before = Pt(0)
        line.level = int(record.get("level", 0))
        props = line._p.get_or_add_pPr()
        # Clear inherited placeholder bullets and hanging indents without losing level.
        props.set("marL", "0")
        props.set("indent", "0")
        props.insert_element_before(OxmlElement("a:buNone"), "a:tabLst", "a:defRPr", "a:extLst")
        for item in record["runs"]:
            for j, segment in enumerate(item["text"].split("\v")):
                if j:
                    line.add_line_break()
                if not segment:
                    continue
                run = line.add_run()
                run.text = segment
                style_run(run, color, size, strong, fonts, item.get("baseline"))
        if not line.runs:
            # Preserve empty source cells and blank paragraphs, including soft-break-only rows.
            run = line.add_run()
            run.text = ""
            style_run(run, color, size, strong, fonts)
    if frame.text != value:
        raise ValueError("A source paragraph or scientific unit changed during composition")


def label(slide, box, name, value, color, preferred, layout, rich=None, subtitle=False, warnings=None):
    """Bind a single native slot at most once and explicitly set all four coordinates."""
    strong = name == "Heading"
    context = f"Slide {layout.get('page', '?')} {name}"
    if strong:
        size = font_budget(value, box[2], box[3], preferred, 14, warnings, context)
        kinds = ("ctrTitle", "title") if layout.get("role") == "cover" else ("title", "ctrTitle")
    else:
        size = fit_source(value, box[2], box[3], preferred, warnings, context)
        kinds = ("subTitle", "body", "obj") if subtitle else ("body", "obj")
    slots = {}
    for slot in slide.placeholders:
        mark = slot.element.find("./{*}nvSpPr/{*}nvPr/{*}ph")
        if mark is not None and slot.has_text_frame and not slot.text.strip():
            slots.setdefault(mark.get("type", "obj"), slot)
    shape = next((slots[k] for k in kinds if k in slots), None)
    if shape is None:
        shape = slide.shapes.add_textbox(*box)
        idx = None
    else:
        shape.left, shape.top, shape.width, shape.height = box
        idx = shape.placeholder_format.idx
    shape.name = name
    # A locked vertical native slot must not rotate a horizontal scientific reading.
    body = shape.text_frame._txBody.bodyPr
    body.set("vert", "horz")
    body.set("rot", "0")
    shape.fill.background()
    shape.line.fill.background()
    fill_text(shape.text_frame, value, color, size, strong, layout.get("role") == "cover",
              family(layout, strong, idx), rich)
    return size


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


def readable_ink(background, preferred):
    return next(rgb for rgb in (preferred, "FFFFFF", "000000") if contrast(rgb, background) >= 4.5)


def readings(slide, box, data, tokens, layout, cap, migration=False, warnings=None):
    values = [[str(v) for v in row] for row in [data["head"]] + data["body"]]
    cols, rows = len(values[0]), len(values)
    if cols < 1 or (rows < 2 and not migration):
        raise ValueError("A table requires at least one column and header row")
    oversized = not migration and (cols > 8 or rows > 12)
    if oversized and warnings is not None:
        warnings.append(f"Scaled oversized table ({cols} columns x {rows - 1} data rows) to fit template bounds.")
    x, y, width, height = box
    used = min(height, rows * Pt(51))
    shape = slide.shapes.add_table(rows, cols, x, y + (height - used) // 2, width, used)
    shape.name = "Readings"
    table = shape.table
    props = table._tbl.find(DRAWING + "tblPr")
    props.clear()
    props.append(OxmlElement("a:noFill"))
    weights = [max(4.0 if oversized else 5.5, max(advance(line) for v in col for line in re.split(r"[\n\v]", v)))
               for col in zip(*values)]
    widths = [int(width * n / sum(weights)) for n in weights]
    widths[-1] += width - sum(widths)
    for i, w in enumerate(widths):
        table.columns[i].width = w
    h_pad = Pt(3) if oversized else Pt(5)
    v_pad = Pt(1) if oversized else Pt(2)
    for r, row in enumerate(values):
        for c, value in enumerate(row):
            cell = table.cell(r, c)
            cell.margin_left = cell.margin_right = h_pad
            cell.margin_top = cell.margin_bottom = v_pad
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            background = table_fill(data, r, tokens)
            if background is None:
                ink = readable_ink(layout["background"], tokens["ink"])
                cell.fill.background()
            else:
                cell.fill.solid()
                cell.fill.fore_color.rgb = RGBColor.from_string(background)
                ink = readable_ink(background, tokens["panel_ink"])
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
            preferred = min(cap, 13 if oversized else 16 if migration else 17)
            size = fit_source(value, widths[c] - 2 * h_pad, table.rows[r].height - 2 * v_pad, preferred,
                              warnings, f"Slide {layout.get('page', '?')} table cell [{r + 1},{c + 1}]")
            rich = data["rich"][r][c] if migration and data.get("rich") else None
            fill_text(cell.text_frame, value, ink, size, r == 0, c > 0, family(layout), rich)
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


CHART = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"


def ensure(parent, name, before=()):
    """Insert new chart and rich-text children in OOXML schema order."""
    child = OxmlElement(name)
    current = parent.find(child.tag)
    if current is not None:
        return current
    position = next((i for i, node in enumerate(parent)
                     if node.tag.rsplit("}", 1)[-1] in before), len(parent))
    parent.insert(position, child)
    return child


def solid(properties, rgb):
    for node in list(properties):
        if node.tag.startswith(DRAWING) and node.tag.endswith("Fill"):
            properties.remove(node)
    fill = ensure(properties, "a:solidFill",
                  ("ln", "prstDash", "custDash", "round", "bevel", "miter", "headEnd", "tailEnd",
                   "effectLst", "effectDag", "scene3d", "sp3d", "highlight", "uLnTx", "uLn",
                   "uFillTx", "uFill", "latin", "ea", "cs", "sym", "hlinkClick", "hlinkMouseOver", "extLst"))
    ensure(fill, "a:srgbClr").set("val", rgb)


def chart_ground(node, background):
    props = ensure(node, "c:spPr", ("txPr", "externalData", "printSettings", "userShapes", "extLst"))
    solid(props, background)


def chart_font(properties, ink, fonts):
    solid(properties, ink)
    ensure(properties, "a:latin", ("ea", "cs", "sym", "hlinkClick", "hlinkMouseOver", "extLst")).set(
        "typeface", fonts["latin"])
    ensure(properties, "a:ea", ("cs", "sym", "hlinkClick", "hlinkMouseOver", "extLst")).set(
        "typeface", fonts["ea"])


def adapt_chart(shape, layout, ink):
    """Only edit chart presentation properties. Never touch formulas, caches or packages."""
    root = shape.chart.part._element
    background, fonts = layout["background"], family(layout)
    chart_ground(root, background)
    chart_ground(root.find(CHART + "chart/" + CHART + "plotArea"), background)
    labels = ("catAx", "valAx", "dateAx", "serAx", "title", "legend", "legendEntry",
              "dLbls", "dLbl", "dispUnitsLbl", "trendlineLbl", "dTable")
    for node in [root, *(n for n in root.iter() if n.tag.startswith(CHART)
                         and n.tag[len(CHART):] in labels)]:
        kind = node.tag[len(CHART):]
        if kind in ("catAx", "dateAx", "valAx", "serAx"):
            props = ensure(node, "c:spPr", ("txPr", "crossAx", "extLst"))
            # Normalize any old opaque tick background, keeping an intentionally hidden axis hidden.
            if any(item.tag.endswith("Fill") for item in props):
                solid(props, background)
            line = ensure(props, "a:ln", ("effectLst", "effectDag", "scene3d", "sp3d", "extLst"))
            if line.find(DRAWING + "noFill") is None:
                solid(line, ink)
        if kind in ("title", "legend", "dLbl", "dLbls", "dispUnitsLbl", "trendlineLbl", "dTable"):
            props = ensure(node, "c:spPr", ("txPr", "dLblPos", "showLegendKey", "showVal", "showCatName",
                                            "showSerName", "showPercent", "showBubbleSize", "separator",
                                            "showLeaderLines", "leaderLines", "extLst"))
            solid(props, background)
        tx = ensure(node, "c:txPr", ("crossAx", "dLblPos", "showLegendKey", "showVal", "showCatName",
                                      "showSerName", "showPercent", "showBubbleSize", "separator",
                                      "showLeaderLines", "leaderLines", "externalData", "printSettings",
                                      "userShapes", "extLst"))
        ensure(tx, "a:bodyPr", ("lstStyle", "p"))
        ensure(tx, "a:lstStyle", ("p",))
        paragraph = ensure(tx, "a:p")
        props = ensure(paragraph, "a:pPr", ("r", "br", "fld", "endParaRPr"))
        default = ensure(props, "a:defRPr", ("extLst",))
        if default.get("sz") is None:
            default.set("sz", "1400" if kind == "title" else "1200")
    for run in root.iter(DRAWING + "r"):
        ensure(run, "a:rPr", ("t",))
    for props in root.iter(DRAWING + "rPr", DRAWING + "defRPr", DRAWING + "endParaRPr"):
        chart_font(props, ink, fonts)


def station_chart(slide, box, chart, tokens, layout):
    background, fonts = layout["background"], family(layout)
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
    chart_ground(plot._chartSpace, background)
    chart_ground(plot._chartSpace.find(CHART + "chart/" + CHART + "plotArea"), background)
    ink = RGBColor.from_string(tokens["ink"])
    plot.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    for axis in (plot.category_axis, plot.value_axis):
        axis.tick_labels.font.size = Pt(12)
        axis.tick_labels.font.color.rgb = ink
        axis.tick_labels.font.name = fonts["latin"]
        axis.format.line.color.rgb = ink
    plot.value_axis.has_major_gridlines = False
    plot.has_legend = True
    plot.legend.position = XL_LEGEND_POSITION.BOTTOM
    plot.legend.include_in_layout = False
    plot.legend.font.size = Pt(12)
    plot.legend.font.color.rgb = ink
    plot.legend.font.name = fonts["latin"]
    if "title" in chart:
        plot.has_title = True
        fill_text(plot.chart_title.text_frame, chart["title"], tokens["ink"], 16, True, True, fonts)
    if "unit" in chart:
        plot.value_axis.has_title = True
        fill_text(plot.value_axis.axis_title.text_frame, chart["unit"], tokens["ink"], 12, center=True, fonts=fonts)
    for node in plot._chartSpace.iter(DRAWING + "defRPr"):
        chart_font(node, tokens["ink"], fonts)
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


def grid(box, count, gap):
    """Use two columns for comparisons and a regular grid for larger source collections."""
    left, top, width, height = box
    cols = 2 if count == 2 else min(count, max(1, round(sqrt(count * width / height / 1.35))))
    rows = ceil(count / cols)
    h = (height - (rows - 1) * gap) // rows
    for idx in range(count):
        row, col = divmod(idx, cols)
        n = min(cols, count - row * cols)
        w = (width - (n - 1) * gap) // n
        if min(w, h) <= 0:
            raise ValueError("Too many exhibits for the template safe area")
        yield left + col * (w + gap), top + row * (h + gap), w, h


def populate(slide, page, layout, prepared, folder, warnings, number, source=None):
    """Mount editable elements under a common heading baseline within this page's safe area."""
    left, top, right, bottom = layout["safe"]
    width, height = right - left, bottom - top
    gap = max(1, int(height * 0.022))
    palette = prepared["page_colors"][number - 1] if prepared.get("page_colors") else prepared["colors"]
    ink = palette["ink"]
    migration = source is not None
    by_id = {obj.shape_id: obj for obj in flatten(source.shapes)} if migration else {}
    exhibits = page["exhibits"] if migration else manual_exhibits(page)
    lines = page.get("lines", [])
    role = layout.get("role", page.get("role"))
    cover = role == "cover"
    intro = (cover or role == "section") and not exhibits
    title = page["title"]
    preferred = int(layout.get("title_pt", 42 if cover else 32))
    subtitle_pt = int(layout.get("subtitle_pt", 21))
    cap = 24
    if title:
        if intro:
            head_y = top + int(height * (0.14 if lines or page.get("subtitle") else 0.27))
            head_h = int(height * 0.36)
            head_x = left
            if not migration:
                rule(slide, (left + int(width * 0.44), head_y - gap, int(width * 0.12), gap // 2),
                     palette["accent"])
        else:
            # Reserve two lines at the template target when the available height allows it.
            head_y = top
            head_h = min(int(height * 0.28), max(int(height * 0.19), int(Pt(preferred * 2.68))))
            head_x = left if migration else left + int(width * 0.026)
            if not migration:
                rule(slide, (left, top + head_h // 5, int(width * 0.007), head_h * 3 // 5),
                     palette["accent"])
        minimum = 36 if cover else 20
        try:
            font_budget(title, right - head_x, head_h, preferred, minimum)
        except TextFitError:
            # Use a taller title band before accepting a sub-minimum heading.
            head_h = int(height * (0.48 if intro else 0.35))
        heading = (head_x, head_y, right - head_x, head_h)
        size = label(slide, heading, "Heading", title, ink, preferred, layout, page.get("title_rich"),
                     warnings=warnings)
        if size < minimum:
            warnings.append(f"Slide {number} has a long heading. Fitted {size} pt in the available title area.")
        cap = min(24, size - 4)
        top = head_y + head_h + gap
    if page.get("subtitle"):
        available = bottom - top
        used = min(int(available * (0.52 if lines or exhibits else 0.85)),
                   max(int(height * 0.17), Pt(1.36 * subtitle_pt * len(page["subtitle"].splitlines()))))
        label(slide, (left, top, width, used), "Subtitle", page["subtitle"], ink,
              min(cap, subtitle_pt), layout, page.get("subtitle_rich"), subtitle=True, warnings=warnings)
        top += used + gap

    line_number = 0

    def place_lines(rows, box):
        nonlocal line_number
        x, y, w, h = box
        step = h // len(rows)
        if step <= 0:
            raise ValueError("No room for the field observations under the heading")
        for idx, row in enumerate(rows):
            rich = page["lines_rich"][line_number] if migration and page.get("lines_rich") else None
            line_number += 1
            secondary = cover and line_number == 1 and not page.get("subtitle")
            target = subtitle_pt if secondary else (20 if migration or exhibits else 24)
            label(slide, (x, y + idx * step, w, int(step * 0.96)), f"Line-{line_number}", row,
                  ink, min(target, cap), layout, rich, subtitle=secondary, warnings=warnings)

    if lines and not exhibits:
        available = bottom - top
        if intro:
            available = min(available, max(int(height * 0.14), len(lines) * Pt(48)))
        place_lines(lines, (left, top, width, available))
        return
    if not exhibits:
        return

    # A single text block beside one exhibit may occupy the second comparison column.
    available = bottom - top
    exhibits_box = (left, top, width, available)
    if lines:
        pair = len(exhibits) == 1 and not migration and layout.get("layout_type") in ("twoObj", "twoTxTwoObj")
        if pair:
            exhibits_box, text_box = grid(exhibits_box, 2, gap)
        else:
            text_h = min(int(available * 0.43), max(int(available * 0.14), len(lines) * Pt(32)))
            text_box = (left, top, width, text_h)
            exhibits_box = (left, top + text_h + gap, width, available - text_h - gap)
        place_lines(lines, text_box)

    for idx, (item, box) in enumerate(zip(exhibits, grid(exhibits_box, len(exhibits), gap)), 1):
        kind = item["kind"]
        if kind == "lines":
            place_lines(item["lines"], box)
            continue
        if kind == "picture":
            shape = exhibit(slide, box, prepared["assets"][item["picture"]], folder)
        elif kind == "table":
            shape = readings(slide, box, item["table"], palette, layout, cap, migration, warnings)
        elif migration:
            shape = add_source_chart(slide, by_id[item["shape_id"]], box, item["chart"])
            adapt_chart(shape, layout, ink)
        else:
            station_chart(slide, box, chart_spec(item["chart"]), palette, layout)
        if migration:
            shape.name = f"Source-{idx}-{kind}"


def visible_strings(page, migration):
    """Include every column in the cover identifier check."""
    yield page["title"]
    yield page.get("subtitle", "")
    yield from page_lines(page)
    for item in page["exhibits"] if migration else manual_exhibits(page):
        if item["kind"] == "table":
            table = item["table"]
            yield from (str(v) for row in [table["head"]] + table["body"] for v in row)
        elif item["kind"] == "chart":
            if migration:
                for series in item["chart"]["series"]:
                    yield from (v for values in series.values() for v in values)
            else:
                chart = chart_spec(item["chart"])
                yield from [chart.get("title", ""), chart.get("unit", ""), *chart["categories"],
                            *(series["name"] for series in chart["series"])]


def clear_unused_placeholders(slide):
    """Only labels bound by populate() belong in the editable slide."""
    for ghost in list(slide.placeholders):
        if ghost.name not in ("Heading", "Subtitle") and not re.fullmatch(r"Line-\d+", ghost.name):
            ghost.element.getparent().remove(ghost.element)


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
    counts, notes, mount_warnings = [], [], list(prior.get("warnings", []))
    for number, spec in enumerate(plan["pages"], 1):
        if number == 1 and str(ctx.case["case_id"]).casefold() in " ".join(
                visible_strings(spec, old is not None)).casefold():
            raise ValueError("The cover or its table contains the case identifier")
        base = frame["page_layouts"][number - 1] if frame.get("page_layouts") else frame
        layout = deck.slide_masters[base["master_index"]].slide_layouts[base["layout_index"]]
        if str(layout.part.partname).lstrip("/") != base["layout_part"]:
            raise ValueError("The assigned estuary slide layout changed after stage 1")
        slide = deck.slides.add_slide(layout)
        source = old.slides[number - 1] if old is not None else None
        populate(slide, spec, base, prior, ctx.work, mount_warnings, number, source)
        script = speaker_text(spec)
        note_frame = slide.notes_slide.notes_text_frame
        if source is not None and spec.get("notes_rich"):
            fill_text(note_frame, script, "000000", 12, fonts=family(base), rich=spec["notes_rich"])
        else:
            note_frame.text = script
        notes.append(f"## Slide {number} — {spec['title']}\n\n{script}")
        clear_unused_placeholders(slide)
        counts.append(len(slide.shapes))
    generated = BytesIO()
    deck.save(generated)
    destination = ctx.work / "mounted.pptx"
    atomic(destination, freeze_structure(original, generated, old is not None))
    ctx.pin(destination.name)
    atomic(ctx.work / "speaker_notes.md", ("\n\n".join(notes) + "\n").encode("utf-8"))
    ctx.pin("speaker_notes.md")
    return {"deck": destination.name, "notes": "speaker_notes.md", "page_count": len(counts), "objects_per_page": counts,
            "deck_sha256": digest(destination), "warnings": mount_warnings}


if __name__ == "__main__":
    run_stage(3, mount)
