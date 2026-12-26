import sys; sys.dont_write_bytecode = True

"""Plan a complete slide transfer when both a design and a source deck are available."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

try:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.oxml.xmlchemy import OxmlElement
except ImportError:
    Presentation = None


def design_deck(path):
    """Open POTX in memory as a presentation without touching the source template."""
    if path.suffix.lower() != ".potx":
        return Presentation(str(path))
    data = BytesIO()
    with ZipFile(path) as source, ZipFile(data, "w", ZIP_DEFLATED) as destination:
        for name in source.namelist():
            blob = source.read(name)
            if name == "[Content_Types].xml":
                blob = blob.replace(b"presentationml.template.main+xml", b"presentationml.presentation.main+xml")
            destination.writestr(name, blob)
    return Presentation(data)


def inventory_decks(raw, paths):
    """Record the actual design layouts and slide headings, including decks with no slides."""
    inventory = {}
    for name in paths:
        if not name.lower().endswith((".pptx", ".potx")):
            continue
        try:
            deck = design_deck(raw / name)
            pages = []
            for number, slide in enumerate(deck.slides, 1):
                title = slide.shapes.title
                heading = title.text.strip() if title is not None else ""
                if not heading:
                    heading = next((shape.text.strip() for shape in flatten(slide.shapes)
                                    if shape.has_text_frame and shape.text.strip()), "")
                pages.append({"page": number, "part": str(slide.part.partname).lstrip("/"),
                              "title": heading.splitlines()[0] if heading else slide.name})
            inventory[name] = {"layouts": [layout.name for master in deck.slide_masters
                                           for layout in master.slide_layouts], "slides": pages}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, BadZipFile) as exc:
            inventory[name] = {"warning": str(exc)}
    return inventory


def discover(paths, settings, inventory=None):
    files = sorted(name for name in paths if name.lower().endswith((".pptx", ".potx")))
    templates = [f for f in files if f.lower().endswith(".potx")]
    named = [f for f in files if re.search(r"template|master|theme|模板|母版", Path(f).stem, re.I)]
    plan = dict(settings)
    if not plan.get("template"):
        plan["template"] = plan.get("template_file") or plan.get("template_deck") or ""
    source = next((plan[k] for k in ("source", "source_deck", "starter", "old_deck", "original", "file", "data")
                   if isinstance(plan.get(k), str) and plan[k]), None)
    if not plan.get("template"):
        empty_designs = [f for f in files if (inventory or {}).get(f, {}).get("slides") == []]
        pool = [f for f in (templates or named or empty_designs) if f != source]
        if not pool and source in files:
            pool = [f for f in files if f != source]
        if len(pool) == 1:
            plan["template"] = pool[0]
        elif not pool and len(files) == 1:
            plan["template"] = files[0]
    if plan.get("pages"):
        return plan
    if plan.get("template"):
        pool = [f for f in files if f != plan["template"] and f.lower().endswith(".pptx")]
        preferred = [f for f in pool if re.search(r"starter|old|source|original|旧稿|原稿", Path(f).stem, re.I)]
        if not source and len(preferred or pool) == 1:
            source = (preferred or pool)[0]
        if source and source != plan["template"]:
            plan["source"] = source
    return plan


def flatten(shapes):
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from flatten(shape.shapes)
        else:
            yield shape


def chart_details(shape):
    """Identify editable chart content, including the workbook linked to the chart itself."""
    part = shape.chart.part
    root = part._element
    for axis in root.findall(".//{*}catAx") + root.findall(".//{*}dateAx"):
        pos = axis.find("{*}tickLblPos")
        if pos is None:
            pos = OxmlElement("c:tickLblPos")
            axis.insert_element_before(pos, "c:spPr", "c:txPr", "c:crossAx")
        pos.set("val", "low")
    for item in root.findall(".//{*}barChart/{*}ser"):
        node = item.find("{*}invertIfNegative")
        if node is None:
            node = OxmlElement("c:invertIfNegative")
            item.insert_element_before(node, "c:dPt", "c:dLbls", "c:cat", "c:val")
        node.set("val", "0")
    sheets = []
    for rel in part.rels.values():
        if rel.reltype == RT.PACKAGE:
            if rel.is_external:
                raise ValueError("Embed the source chart workbook before migration")
            sheets.append(sha256(rel.target_part.blob).hexdigest())
    series = []
    for row in root.findall(".//{*}ser"):
        record = {}
        for key in ("tx", "cat", "val", "xVal", "yVal", "bubbleSize"):
            values = row.find("{*}" + key)
            if values is not None:
                record[key] = [n.text or "" for n in values.findall(".//{*}v")]
        series.append(record)
    return {"series": series, "workbooks": sheets, "sha256": sha256(part.blob).hexdigest()}


def extract_pages(path, source):
    """Read every slide, including slides with several exhibits or no visual heading."""
    deck = Presentation(str(path))
    pages, art = [], []
    for i, slide in enumerate(deck.slides, 1):
        heading = slide.shapes.title
        title_id = heading.shape_id if heading is not None else None
        content, exhibits = [], []
        for shape in flatten(slide.shapes):
            key = shape.shape_id
            if shape.has_text_frame and shape.text.strip():
                lines = [s.strip() for s in shape.text.splitlines() if s.strip()]
                content.append((key, lines))
            elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE or shape.element.tag.endswith("}pic"):
                name = f"page-{i}-image-{key}"
                art.append({"id": name, "source": source, "page": i, "shape_id": key})
                exhibits.append({"kind": "picture", "shape_id": key, "picture": name})
            elif shape.has_table:
                rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
                exhibits.append({"kind": "table", "shape_id": key, "table": {"head": rows[0], "body": rows[1:]}})
            elif shape.has_chart:
                exhibits.append({"kind": "chart", "shape_id": key, "chart": chart_details(shape)})
        title_index = next((j for j, (key, _) in enumerate(content) if key == title_id), 0)
        title = ""
        if content:
            _, lines = content[title_index]
            title = lines.pop(0)
        body = [text for _, lines in content for text in lines]
        notes = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
        pages.append({"title": title, "lines": body, "exhibits": exhibits,
                      "source_slide": i, "source_part": str(slide.part.partname).lstrip("/"),
                      "source_text_ids": [key for key, _ in content], "notes": notes.text if notes is not None else ""})
    if not pages:
        raise ValueError("The source presentation has no slides to transfer")
    return pages, art


def transfer_plan(raw, plan):
    if plan.get("pages"):
        return plan
    source = plan.get("source")
    if not source or not source.lower().endswith(".pptx") or source == plan.get("template"):
        raise ValueError("Identify a destination template and a distinct starter presentation")
    path = raw / source
    if path.resolve() != path or raw not in path.resolve().parents or not path.is_file():
        raise ValueError("The source deck must be a regular input file")
    pages, art = extract_pages(path, source)
    return dict(plan, pages=pages, art=art, migration=True)


def add_source_chart(slide, shape, box, expected):
    """Keep native chart features, category formulas and all embedded source workbook bytes."""
    if chart_details(shape) != expected:
        raise ValueError("The source chart changed after discovery")
    part = shape.chart.part
    relation = slide.part.relate_to(part, RT.CHART)
    element = slide.shapes._add_chart_graphicFrame(relation, *box)
    return slide.shapes._shape_factory(element)


if __name__ == "__main__":
    # Direct execution of a support module defaults to the read-only case survey.
    from map_frame import survey, run_stage
    flags = sys.argv[1:] or ["--help"]
    if not {"--build", "--inspect", "--inspect-only", "--stage"}.intersection(flags):
        flags = ["--inspect", *flags]
    run_stage(1, survey, flags)
