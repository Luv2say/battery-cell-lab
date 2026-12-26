import sys; sys.dont_write_bytecode = True

from difflib import SequenceMatcher
from io import BytesIO
import math
import re
import unicodedata
from zipfile import ZipFile, ZIP_DEFLATED

from mine_pages import atomic, digest, run_stage
from estuary_hydro_evidence import WCAG_MINIMUM, contrast_ratio

try:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_TICK_LABEL_POSITION
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Pt
except ImportError:
    Presentation = None


def norm(text):
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def single(text, limit):
    if not isinstance(text, str) or not text.strip() or text != text.strip() or len(text) > limit:
        raise ValueError("Use a concise sentence for each title or point")
    if re.search(r"[\r\n\t；;]|[。！？!?]\s*\S|(?<!\b[A-Za-z])\.\s+[A-Z]", text):
        raise ValueError("Keep one scientific claim per slide")


def check_slide(item, case_id):
    kind, claim, points = item["kind"], item["claim"], item.get("points", [])
    single(claim, 105)
    if not isinstance(points, list) or len(points) > 3:
        raise ValueError("Use at most three brief points on a slide")
    for point in points:
        single(point, 90)
    if kind == "cover" and str(case_id).casefold() in " ".join([claim] + points).casefold():
        raise ValueError("The case identifier is visible on the cover")
    if kind not in ("cover", "claim", "chart", "table", "figure"):
        raise ValueError("Unknown slide kind")
    expected = {"chart": "chart", "table": "table", "figure": "crop"}.get(kind)
    if {k for k in ("chart", "table", "crop") if k in item} != ({expected} if expected else set()):
        raise ValueError("The declared slide kind does not match its evidence")
    seconds = item["seconds"]
    if type(seconds) is not int or seconds <= 0:
        raise ValueError("Specify a positive integer duration in seconds for each slide")
    notes = item["notes"]
    if (not isinstance(notes, str) or not norm(notes) or notes != notes.strip()
            or any(c in notes for c in "\r\v\t")):
        raise ValueError("Provide speaker notes for each slide")
    spoken = norm(notes)
    for visible in [claim, *points, "".join(points), claim + "".join(points)]:
        key = norm(visible)
        if key and (spoken == key or SequenceMatcher(None, key, spoken, autojunk=False).ratio() >= 0.9):
            raise ValueError("Speaker notes repeat slide text. Add context, methods or limitations")
    for link in item["evidence"]:
        passage = norm(link["quote"])
        if len(passage) >= 55 and passage in norm(claim + "".join(points)):
            raise ValueError("Summarize the source passage in your own words")


def units(text):
    return sum(1.0 if unicodedata.east_asian_width(c) in ("W", "F") else
               0.35 if c in " .iljt,:!" else 0.62 for c in text)


def fit_size(text, w, h, preferred, minimum):
    for size in range(preferred, minimum - 1, -1):
        line = w / Pt(size) * 0.92
        longest = max((units(word) for word in re.findall(r"[A-Za-z0-9_/-]+", text)), default=0)
        if line >= longest and math.ceil(units(text) / line) * Pt(size * 1.3) <= h:
            return size
    raise ValueError("Text exceeds the safe region. Shorten the content or split the slide")


def typeface(font, size, colour, strong=False):
    font.name = "Arial"
    font.size = Pt(size)
    font.bold = strong
    font.color.rgb = RGBColor.from_string(colour)


def paragraph(frame, text, size, colour, strong=False, center=False):
    frame.clear()
    frame.word_wrap = True
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame.margin_top = frame.margin_bottom = frame.margin_left = frame.margin_right = 0
    p = frame.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER if center else PP_ALIGN.LEFT
    p.space_before = p.space_after = Pt(0)
    run = p.add_run()
    run.text = text
    typeface(run.font, size, colour, strong)
    east = OxmlElement("a:ea")
    east.set("typeface", "Microsoft YaHei")
    run._r.get_or_add_rPr().append(east)


def title_box(slide, name, text, box, size, colour, strong=False):
    x, y, w, h = box
    actual = fit_size(text, w, h, size, 17 if strong else 13)
    shape = slide.shapes.add_textbox(x, y, w, h)
    shape.name = name
    paragraph(shape.text_frame, text, actual, colour, strong)


def strip(slide, box, colour):
    band = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, *box)
    band.name = "Rule-" + str(band.shape_id)
    band.fill.solid()
    band.fill.fore_color.rgb = RGBColor.from_string(colour)
    band.line.fill.background()
    band.shadow.inherit = False


def chart_panel(slide, spec, box, ink, accent, background="FFFFFF"):
    labels, numbers = spec["categories"], spec["values"]
    unit, series = spec["unit"], spec["series"]
    if (not isinstance(labels, list) or not isinstance(numbers, list)
            or not 1 <= len(labels) == len(numbers) <= 12
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in numbers)):
        raise ValueError("A bar chart requires 1–12 matched categories and finite measurements")
    for label in [*labels, series, unit]:
        if not isinstance(label, str) or not label.strip() or label.startswith("=") or "\n" in label:
            raise ValueError("Write each category, series name and axis unit on one line")
    if len(set(labels)) != len(labels):
        raise ValueError("Duplicate category in the bar chart")
    data = CategoryChartData()
    data.categories = labels
    data.add_series(series, numbers)
    shape = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, *box, data)
    shape.name = "Plot"
    plot = shape.chart
    # Make the color under labels explicit even when a viewer defaults to white.
    panel = OxmlElement("c:spPr")
    fill = OxmlElement("a:solidFill")
    color = OxmlElement("a:srgbClr")
    color.set("val", background)
    fill.append(color)
    panel.append(fill)
    plot._chartSpace.insert_element_before(panel, "c:txPr", "c:externalData", "c:printSettings", "c:extLst")
    plot.has_title = False
    plot.has_legend = True
    plot.legend.position = XL_LEGEND_POSITION.BOTTOM
    plot.legend.include_in_layout = False
    typeface(plot.font, 13, ink)
    typeface(plot.legend.font, 13, ink)
    bars = plot.series[0]
    bars.invert_if_negative = False
    bars.format.fill.solid()
    bars.format.fill.fore_color.rgb = RGBColor.from_string(accent)
    bars.format.line.fill.background()
    plot.plots[0].gap_width = 80
    plot.plots[0].has_data_labels = True
    plot.plots[0].data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
    typeface(plot.plots[0].data_labels.font, 12, ink, True)
    plot.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    axis = plot.value_axis
    axis.has_title = True
    axis.axis_title.text_frame.text = unit
    typeface(axis.axis_title.text_frame.paragraphs[0].font, 13, ink, True)
    if min(numbers) >= 0:
        axis.minimum_scale = 0
    elif max(numbers) <= 0:
        axis.maximum_scale = 0
    axis.has_major_gridlines = True
    axis.major_gridlines.format.line.color.rgb = RGBColor.from_string("A7B8BF")
    axis.major_gridlines.format.line.width = Pt(0.5)


def table_panel(slide, spec, box):
    headers, rows = spec["headers"], spec["rows"]
    if (not isinstance(headers, list) or not 1 <= len(headers) <= 7
            or not isinstance(rows, list) or not 1 <= len(rows) <= 9
            or any(not isinstance(row, list) or len(row) != len(headers) for row in rows)):
        raise ValueError("Native tables must be rectangular with at most seven columns and nine data rows")
    values = [headers, *rows]
    for row in values:
        for v in row:
            if not ((isinstance(v, str) and v.strip() and "\n" not in v)
                    or (type(v) in (int, float) and math.isfinite(v))):
                raise ValueError("Report the reason for a missing value explicitly")
    x, y, w, h = box
    h_used = min(h, len(values) * Pt(53))
    shape = slide.shapes.add_table(len(values), len(headers), x, y + (h - h_used) // 2, w, h_used)
    shape.name = "Grid"
    table = shape.table
    table.first_row = table.horz_banding = False
    weights = [max(4, max(units(str(v)) for v in column)) for column in zip(*values)]
    widths = [int(w * n / sum(weights)) for n in weights]
    widths[-1] += w - sum(widths)
    for col, width in enumerate(widths):
        table.columns[col].width = width
    for r, row in enumerate(values):
        for c, value in enumerate(row):
            cell = table.cell(r, c)
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGBColor.from_string("125A67" if not r else
                                                           ("EAF2F3" if r % 2 else "F7FAFA"))
            cell.margin_left = cell.margin_right = Pt(4)
            cell.margin_bottom = cell.margin_top = Pt(1)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            size = fit_size(str(value), widths[c] - Pt(8), table.rows[r].height - Pt(2), 16, 11)
            paragraph(cell.text_frame, str(value), size, "FFFFFF" if not r else "16313E", not r, True)


def figure_panel(slide, meta, box, folder):
    x, y, w, h = box
    scale = min(w / meta["width"], h / meta["height"])
    width, height = int(scale * meta["width"]), int(scale * meta["height"])
    shape = slide.shapes.add_picture(str(folder / meta["file"]), x + (w - width) // 2,
                                     y + (h - height) // 2, width, height)
    shape.name = "Figure"


def readable_ink(preferred, background):
    """Keep the estuary palette where possible, with black or white for midtone masters."""
    if contrast_ratio(preferred, background) >= WCAG_MINIMUM:
        return preferred
    return max(("000000", "FFFFFF"), key=lambda color: contrast_ratio(color, background))


def draw(slide, item, profile, crops, folder):
    x, y, right, bottom = profile["safe"]
    width, height = right - x, bottom - y
    if width < Pt(300) or height < Pt(205):
        raise ValueError("The master leaves insufficient space for the storyboard")

    def area(a, b, w, h):
        return x + int(a * width), y + int(b * height), int(w * width), int(h * height)

    ink, secondary, accent, fine = (("FAFCFD", "D6E6EC", "60DAC2", "537681") if profile["dark"]
                                   else ("153341", "315462", "087E78", "B3CDCE"))
    background = profile.get("background") or "FFFFFF"
    ink, secondary = (readable_ink(color, background) for color in (ink, secondary))
    kind, points = item["kind"], item.get("points", [])
    if kind == "cover":
        strip(slide, area(0, 0.10, 0.135, 0.012), accent)
        title_box(slide, "Claim", item["claim"], area(0, 0.15, 0.95, 0.35), 43, ink, True)
        strip(slide, area(0, 0.54, 1, 0.003), fine)
        for i, point in enumerate(points):
            title_box(slide, f"Point-{i + 1}", point, area(0, 0.59 + i * 0.13, 0.95, 0.12), 21, secondary)
        return
    strip(slide, area(0, 0.018, 0.008, 0.148), accent)
    title_box(slide, "Claim", item["claim"], area(0.029, 0, 0.97, 0.19), 30, ink, True)
    strip(slide, area(0, 0.22, 1, 0.003), fine)
    if kind == "claim":
        for i, point in enumerate(points):
            row = 0.68 / len(points)
            top = 0.275 + row * i
            strip(slide, area(0.028, top + row * 0.47, 0.029, 0.009), accent)
            title_box(slide, f"Point-{i + 1}", point, area(0.088, top, 0.89, row), 25, secondary)
        return
    if points:
        box = area(0, 0.27, 0.62, 0.70)
        strip(slide, area(0.65, 0.29, 0.0018, 0.65), fine)
        step = 0.66 / len(points)
        for i, point in enumerate(points):
            title_box(slide, f"Point-{i + 1}", point, area(0.685, 0.29 + i * step, 0.31, step), 19, secondary)
    else:
        box = area(0.02, 0.26, 0.96, 0.73)
    if kind == "chart":
        chart_panel(slide, item["chart"], box, ink, accent, background)
    elif kind == "table":
        table_panel(slide, item["table"], box)
    else:
        figure_panel(slide, crops[item["crop"]], box, folder)


def preserve_design(data, template):
    """Preserve the exact template design parts. Disable autosizing only in editable parts."""
    try:
        from lxml import etree
    except ImportError as exc:
        raise ValueError("OOXML inspection requires lxml") from exc
    prefixes = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")
    originals = {}
    if template:
        with ZipFile(template) as source:
            originals = {k: source.read(k) for k in source.namelist()
                         if k.startswith(prefixes) and not k.endswith("/")}
    drawing = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    buf = BytesIO()
    with ZipFile(BytesIO(data)) as deck, ZipFile(buf, "w", compression=ZIP_DEFLATED) as out:
        if not originals.keys() <= set(deck.namelist()):
            raise ValueError("The original template design is incomplete")
        for part in deck.namelist():
            blob = originals[part] if part in originals else deck.read(part)
            if part.endswith(".xml") and part not in originals:
                tree = etree.fromstring(blob)
                resize = [n for n in tree.iter() if n.tag in (drawing + "normAutofit", drawing + "spAutoFit")]
                for node in resize:
                    parent = node.getparent()
                    if parent.find(drawing + "noAutofit") is None:
                        parent.replace(node, etree.Element(drawing + "noAutofit"))
                    else:
                        parent.remove(node)
                if resize:
                    blob = etree.tostring(tree, encoding="UTF-8", xml_declaration=True, standalone=True)
            out.writestr(part, blob)
    return buf.getvalue()


def compose(ctx, prior):
    """Position claims, editable data, proportional figures and complementary notes."""
    if Presentation is None:
        raise ValueError("Building the presentation requires python-pptx")
    records = ctx.prior(1)
    plan = records["plan"]
    template = plan.get("template")
    deck = Presentation(str(ctx.source(template))) if template else Presentation()
    deck.slide_width, deck.slide_height = prior["width"], prior["height"]
    layout = deck.slide_masters[prior["master_index"]].slide_layouts[prior["layout_index"]]
    listing = deck.slides._sldIdLst
    for relation in list(listing):
        deck.part.drop_rel(relation.rId)
        listing.remove(relation)
    notes, pages = ["# Speaker notes"], []
    for number, item in enumerate(plan["slides"], 1):
        check_slide(item, ctx.case["case_id"])
        slide = deck.slides.add_slide(layout)
        for shape in list(slide.placeholders):
            shape.element.getparent().remove(shape.element)
        draw(slide, item, prior, records["crops"], ctx.work)
        slide.notes_slide.notes_text_frame.text = item["notes"]
        notes.extend([f"## Slide {number} · {item['seconds']} s", item["notes"]])
        pages.append({"page": number, "kind": item["kind"], "claim": item["claim"],
                      "seconds": item["seconds"], "evidence": item["evidence"]})
    buf = BytesIO()
    deck.save(buf)
    atomic(ctx.work / "talk.pptx", preserve_design(buf.getvalue(), ctx.source(template) if template else None))
    atomic(ctx.work / "speaker_notes.md", ("\n\n".join(notes) + "\n").encode("utf-8"))
    ctx.pin("talk.pptx")
    ctx.pin("speaker_notes.md")
    return {"deck": "talk.pptx", "notes": "speaker_notes.md", "page_count": len(pages),
            "pages": pages, "deck_sha256": digest(ctx.work / "talk.pptx"),
            "duration_seconds": sum(row["seconds"] for row in pages)}


if __name__ == "__main__":
    run_stage(3, compose)
