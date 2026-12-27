import sys; sys.dont_write_bytecode = True

"""Plan a complete slide transfer when both a design and a source deck are available."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import json
from slide_inputs import contains_unit, measurements
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

try:
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.parts.chart import ChartPart
    from pptx.opc.package import Part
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
    if not named:
        named = [f for f in files if Path(f).stem.casefold() == "design"]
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


def chart_cache(root):
    """Fingerprint formulas, cache types, indices, formats and values, ignoring chart paint."""
    def record(node):
        return (node.tag, sorted(node.attrib.items()), node.text if not len(node) else None,
                [record(child) for child in node])

    series, content = [], []
    for row in root.findall(".//{*}ser"):
        values, cache = {}, []
        for key in ("idx", "order", "tx", "cat", "val", "xVal", "yVal", "bubbleSize"):
            node = row.find("{*}" + key)
            if node is not None:
                if key not in ("idx", "order"):
                    values[key] = [n.text or "" for n in node.findall(".//{*}v")]
                cache.append(record(node))
        series.append(values)
        content.append(cache)
    # Preserve chart/axis titles, units and labels as well as the series. Do
    # not include their txPr defaults, which follow the destination theme.
    captions = [[(n.tag, n.text) for n in tx.iter() if n.tag.endswith(("}t", "}v", "}f"))]
                for tx in root.findall(".//{*}tx")]
    plot = root.find("{*}chart/{*}plotArea")
    types = [n.tag for n in plot if n.tag.endswith("Chart")] if plot is not None else []
    raw = json.dumps([types, content, captions], ensure_ascii=False, separators=(",", ":")).encode()
    return {"series": series, "cache_sha256": sha256(raw).hexdigest()}


def chart_details(shape):
    """Inventory a source chart without modifying the source part."""
    part = shape.chart.part
    sheets = []
    for rel in part.rels.values():
        if rel.reltype == RT.PACKAGE:
            if rel.is_external:
                raise ValueError("Embed the source chart workbook before migration")
            sheets.append(sha256(rel.target_part.blob).hexdigest())
    return dict(chart_cache(part._element), workbooks=sheets, sha256=sha256(part.blob).hexdigest())


def chart_metrics(root):
    """Associate sparse readings by their cache index and use only the plotted value axis."""
    axes = {}
    for axis in root.findall(".//{*}valAx"):
        key, title = axis.find("{*}axId"), axis.find("{*}title")
        if key is not None and title is not None:
            axes[key.get("val")] = "".join(node.text or "" for node in title.iter()
                                          if node.tag.endswith(("}t", "}v")))
    for series in root.findall(".//{*}ser"):
        keys = [node.get("val") for node in series.getparent().findall("{*}axId")]
        units = axes.get(keys[-1], "") if keys else ""
        label = " ".join(n.text or "" for n in series.findall("{*}tx//{*}v"))
        categories = {point.get("idx"): point.findtext("{*}v", "")
                      for key in ("cat", "xVal") for point in series.findall("{*}" + key + "//{*}pt")}
        for key in ("val", "yVal"):
            for point in series.findall("{*}" + key + "//{*}pt"):
                reading = point.findtext("{*}v", "")
                if reading:
                    yield " · ".join(filter(None, [label, categories.get(point.get("idx")),
                                                   (reading + " " + units).strip()]))


def position_labels(root):
    """Keep negative bars filled and category labels below the plot."""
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


def rich_text(frame):
    """Copy paragraph levels and signed DrawingML baselines, including line breaks."""
    paragraphs = []
    for para in frame.paragraphs:
        runs = []
        default = para._p.find("{*}pPr/{*}defRPr")
        for child in para._p:
            if child.tag.endswith("}br"):
                runs.append({"text": "\v"})
                continue
            text = child.find("{*}t")
            if text is None or not text.text:
                continue
            run = {"text": text.text}
            props = child.find("{*}rPr")
            baseline = default.get("baseline") if default is not None else None
            if props is not None:
                baseline = props.get("baseline", baseline)
            if baseline is not None:
                run["baseline"] = baseline
            runs.append(run)
        paragraphs.append({"level": para.level, "runs": runs})
    return paragraphs


def _lines(frame):
    """Maintain the established one-shape-per-body-line API without flattening the runs."""
    result = []
    for paragraph in rich_text(frame):
        runs = []
        for run in [*paragraph["runs"], {"text": "\v"}]:
            if run["text"] != "\v":
                runs.append(run)
                continue
            text = "".join(item["text"] for item in runs)
            if text.strip():
                result.append((text, {"level": paragraph["level"], "runs": runs}))
            runs = []
    return result


def semantic_role(page, number):
    """Only an isolated, short, non-quantitative heading can be a section break."""
    kinds = [item.get("kind") or next((k for k in ("picture", "table", "chart", "lines") if k in item), "")
             for item in page.get("exhibits", []) if isinstance(item, dict)]
    kinds += [k for k in ("picture", "table", "chart") if k in page]
    title = page.get("title") or ""
    preferred = page.get("role")
    if preferred == "content":
        return "content"
    if number == 1 and title and preferred != "section":
        if (not kinds or page.get("source_layout_type") == "title" or
                (page.get("source_slide") and kinds == ["picture"]) or
                (preferred == "cover" and not set(kinds) & {"table", "chart"})):
            return "cover"
    for kind, role in (("chart", "chart"), ("table", "table"), ("picture", "figure")):
        if kind in kinds:
            return role
    if title and not kinds and not page.get("lines") and not page.get("subtitle"):
        # A numbered chapter is fine. A measured value or an explanatory result is not.
        subject = re.sub(r"^(?:(?:section|chapter|part)\s+\d+|第[一二三四五六七八九十\d]+[章节部分]+|"
                         r"\d+[.、])(?:\s*[:：—-]?\s*)", "", title, flags=re.I)
        if (len(title) <= 64 and len(title.split()) <= 8 and not contains_unit(subject)
                and not re.search(r"[\d%‰=<>±~。！？；;，,]|\b(?:pH|DO|COD|BOD|RMSE|NSE|MAE|"
                                  r"increased?|decreased?|rose|fell|was|were|"
                                  r"differs?|exceeds?|reached|shows?|remains?|improves?|reduces?)\b|"
                                  r"升高|降低|增加|下降|表明|显著|达到|高于|低于", subject, re.I)):
            return "section"
    return "content"


def _page_text(content, page, source_title):
    """Prefer native title slots, then use the largest source typesize and reading order."""
    if not content:
        return
    title = next((obj for obj in content if obj["id"] == source_title or obj["type"] in ("ctrTitle", "title")), None)
    if title is None:
        title = max((obj for obj in content if obj["type"] != "subTitle"),
                    key=lambda obj: obj["size"], default=content[0])
    page["title"], first = title["lines"].pop(0)
    page["title_rich"] = [first]
    page["role"] = semantic_role(page, page["source_slide"])
    if page["role"] == "cover":
        others = [obj for obj in content if obj is not title]
        subtitle = next((obj for obj in others if obj["type"] == "subTitle"), None)
        if subtitle is None and others:
            subtitle = max(others, key=lambda obj: obj["size"])
        if subtitle is not None:
            parts = subtitle["lines"]
        else:
            parts = title["lines"]
        if parts:
            page["subtitle"] = "\n".join(text for text, _ in parts)
            page["subtitle_rich"] = [rich for _, rich in parts]
            parts.clear()
    for shape in content:
        for text, rich in shape["lines"]:
            page["lines"].append(text)
            page["lines_rich"].append([rich])


def extract_pages(path, source, warnings=None):
    """Read the complete catchment deck, including blank pauses, notes and one-row tables."""
    path = Path(path)
    deck = Presentation(str(path))
    with path.open("rb") as stream:
        fingerprint = sha256()
        for block in iter(lambda: stream.read(1048576), b""):
            fingerprint.update(block)
    pages, art = [], []
    for i, slide in enumerate(deck.slides, 1):
        heading = slide.shapes.title
        content, exhibits, ids, metrics = [], [], [], []
        for shape in flatten(slide.shapes):
            key = shape.shape_id
            if shape.has_text_frame and shape.text.strip():
                ph = shape.element.find("./{*}nvSpPr/{*}nvPr/{*}ph")
                sizes = [int(node.get("sz")) for node in shape.element.iter()
                         if node.tag.endswith(("}rPr", "}defRPr")) and node.get("sz")]
                content.append({"id": key, "type": ph.get("type", "obj") if ph is not None else "",
                                "size": max(sizes, default=0), "lines": _lines(shape.text_frame)})
                metrics.extend(measurements(shape.text))
            elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE or shape.element.tag.endswith("}pic"):
                name = f"page-{i}-image-{key}"
                art.append({"id": name, "source": source, "page": i, "shape_id": key})
                exhibits.append({"kind": "picture", "shape_id": key, "picture": name})
            elif shape.has_table:
                rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
                if not rows:
                    if warnings is not None:
                        warnings.append(f"Source slide {i}: skipped empty table {key} with zero rows.")
                    continue
                rich = [[rich_text(cell.text_frame) for cell in row.cells] for row in shape.table.rows]
                exhibits.append({"kind": "table", "shape_id": key,
                                 "table": {"head": rows[0], "body": rows[1:], "rich": rich}})
                for row in rows:
                    for value in row:
                        metrics.extend(measurements(value))
                # Keep readings under their original unit-bearing header, without
                # converting station codes, uncertainties, or detection limits.
                for column, label in enumerate(rows[0]):
                    if re.search(r"[（(\[][^)）\]]+[)）\]]", label):
                        metrics.extend(f"{label} {row[column]}" for row in rows[1:] if row[column])
            elif shape.has_chart:
                chart = chart_details(shape)
                exhibits.append({"kind": "chart", "shape_id": key, "chart": chart})
                metrics.extend(chart_metrics(shape.chart.part._element))
            else:
                continue
            ids.append(key)
        notes = slide.notes_slide.notes_text_frame if slide.has_notes_slide else None
        script = notes.text if notes is not None else ""
        metrics.extend(measurements(script))
        page = {"title": "", "lines": [], "lines_rich": [], "exhibits": exhibits, "source_slide": i,
                "source_part": str(slide.part.partname).lstrip("/"), "source_text_ids": [c["id"] for c in content],
                "source_layout_type": slide.slide_layout._element.get("type", "cust"),
                "notes": script, "notes_rich": rich_text(notes) if notes is not None else [],
                "provenance": {"source": source, "sha256": fingerprint.hexdigest(), "source_page": i,
                               "source_object_ids": ids, "metrics": list(dict.fromkeys(metrics))}}
        _page_text(content, page, heading.shape_id if heading is not None else None)
        page["role"] = semantic_role(page, i)
        pages.append(page)
    if not pages:
        raise ValueError("The source presentation has no slides to transfer")
    return pages, art


def transfer_plan(raw, plan, warnings=None):
    if plan.get("pages"):
        return plan
    source = plan.get("source")
    if not source or not source.lower().endswith(".pptx") or source == plan.get("template"):
        raise ValueError("Identify a destination template and a distinct starter presentation")
    path = raw / source
    if path.resolve() != path or raw not in path.resolve().parents or not path.is_file():
        raise ValueError("The source deck must be a regular input file")
    pages, art = extract_pages(path, source, warnings)
    return dict(plan, pages=pages, art=art, migration=True)


def add_source_chart(slide, shape, box, expected):
    """Keep native chart features, category formulas and all embedded source workbook bytes."""
    if chart_details(shape) != expected:
        raise ValueError("The source chart changed after discovery")
    original, package = shape.chart.part, slide.part.package
    # A source can reuse one chart on different backgrounds. Clone its mutable
    # chart XML per slide and give each embedded workbook its own package part.
    part = ChartPart.load(package.next_partname("/ppt/charts/chart%d.xml"),
                          original.content_type, package, original.blob)
    ids = {}
    for rel in original.rels.values():
        target = rel.target_ref if rel.is_external else rel.target_part
        if rel.reltype == RT.PACKAGE:
            suffix = Path(str(target.partname)).suffix
            target = Part.load(package.next_partname("/ppt/embeddings/workbook%d" + suffix),
                               target.content_type, package, target.blob)
        ids[rel.rId] = part.relate_to(target, rel.reltype, rel.is_external)
    for node in part._element.iter():
        for key, value in node.attrib.items():
            if key.startswith("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"):
                node.set(key, ids[value])
    position_labels(part._element)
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
