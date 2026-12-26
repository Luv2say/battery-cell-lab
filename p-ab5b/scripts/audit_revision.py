import sys; sys.dont_write_bytecode = True

import argparse
import base64
import hashlib
import json
import posixpath
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from decimal import Decimal
from inventory_deck import (
    NS,
    RID,
    atomic,
    allowed_files,
    case_fields,
    digest,
    inspect_pages,
    links,
    load,
    read_text,
    requested_files,
    run_stage,
    save,
    slide_order,
    target_path,
    walk_shapes,
)
from io import BytesIO
from zipfile import ZipFile


def verify_opc(package):
    names = set(package.namelist())
    if len(names) != len(package.namelist()) or package.testzip():
        raise ValueError("Duplicate or corrupt archive part")
    manifest = ET.fromstring(package.read("[Content_Types].xml"))
    for entry in manifest:
        key = entry.get("PartName")
        if key and key.lstrip("/") not in names:
            raise ValueError("Stale content type declaration " + key)
    for key in names:
        if not key.endswith(".rels"):
            continue
        folder, filename = posixpath.split(key)
        parent = posixpath.join(posixpath.dirname(folder), filename[:-5])
        if parent and parent not in names:
            raise ValueError("Unowned relationship part " + key)
        ids = set()
        for rel in ET.fromstring(package.read(key)):
            uid = rel.get("Id")
            if not uid or uid in ids:
                raise ValueError("Invalid relationship identifier")
            ids.add(uid)
            if rel.get("TargetMode") == "External":
                continue
            target = target_path(parent, rel.get("Target"))
            if target not in names:
                raise ValueError("Dangling internal relationship " + target)
        if parent.endswith(".xml"):
            for elem in ET.fromstring(package.read(parent)).iter():
                for attr, value in elem.attrib.items():
                    if attr.startswith(RID) and value and value not in ids:
                        raise ValueError("Unresolved reference " + parent + " " + value)
    ordered = slide_order(package)
    slides = {key for key in names if re.fullmatch(r"ppt/slides/slide[0-9]+\.xml", key)}
    if set(ordered) != slides or not slides:
        raise ValueError("Presentation order and slide parts differ")
    return ordered


def one(sequence, description):
    values = list(sequence)
    if len(values) != 1:
        raise ValueError(description + " is missing or ambiguous")
    return values[0]


def numeric(value):
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("Non-finite number")
    return number


def cells(raw):
    with ZipFile(BytesIO(raw)) as book:
        if book.testzip() or len(set(book.namelist())) != len(book.namelist()):
            raise ValueError("Corrupt embedded workbook")
        sheet_record = one(ET.fromstring(book.read("xl/workbook.xml")).findall("x:sheets/x:sheet", NS),
                           "chart worksheet")
        kind, sheet_path = links(book, "xl/workbook.xml")[sheet_record.get(RID + "id")]
        if kind != "worksheet":
            raise ValueError("The workbook has no linked worksheet")
        strings = []
        if "xl/sharedStrings.xml" in book.namelist():
            strings = ["".join(x.text or "" for x in s.findall(".//x:t", NS))
                       for s in ET.fromstring(book.read("xl/sharedStrings.xml"))]
        sheet = ET.fromstring(book.read(sheet_path))
        values = {}
        for cell in sheet.findall(".//x:c", NS):
            address = cell.get("r")
            if cell.find("x:f", NS) is not None or not address or address in values:
                raise ValueError("Formula, missing address or repeated workbook cell")
            value = cell.findtext("x:v", namespaces=NS)
            if (not re.fullmatch(r"A[0-9]+", address) and not re.fullmatch(r"[A-Z]+1", address)
                    and cell.get("t", "n") != "n"):
                raise ValueError("A chart measurement is stored as non-numeric workbook data")
            if cell.get("t") == "s":
                if not value or not value.isdigit() or int(value) >= len(strings):
                    raise ValueError("Invalid workbook string index")
                value = strings[int(value)]
            elif cell.get("t") == "inlineStr":
                value = "".join(t.text or "" for t in cell.findall(".//x:t", NS))
            if value is not None:
                values[address] = value
        return sheet_record.get("name"), values


def audit_range(series, key, tab, column, start, count):
    field = series.find("c:" + key, NS)
    reference = one(field.findall(".//c:f", NS), "chart source range")
    source, sep, address = (reference.text or "").rpartition("!")
    first = column + str(start)
    last = column + str(start + count - 1)
    valid = {first + ":" + last}
    if count == 1:
        valid.add(first)
    if (not sep or source.strip("'").replace("''", "'") != tab
            or address.replace("$", "") not in valid):
        raise ValueError("Chart formula does not point to the verified workbook cells")
    size = one(field.findall(".//c:ptCount", NS), "cache length")
    if (int(size.get("val")) != count or
            [int(pt.get("idx")) for pt in field.findall(".//c:pt", NS)] != list(range(count))):
        raise ValueError("Chart cache point order or length mismatch")


def check_chart(package, shape, spec):
    name = shape["chart_part"]
    xml = ET.fromstring(package.read(name))
    external = one(xml.findall(".//c:externalData", NS), "embedded chart data")
    kind, workbook = links(package, name)[external.get(RID + "id")]
    if kind != "package" or not workbook.lower().endswith(".xlsx"):
        raise ValueError("The chart requires an editable embedded XLSX")
    tab, values = cells(package.read(workbook))
    refs = xml.findall(".//c:ser", NS)
    labels = list(map(str, spec["categories"]))
    required = {"A" + str(row) for row in range(2, len(labels) + 2)}
    if len(refs) != len(spec["series"]) or len(shape["series"]) != len(spec["series"]):
        raise ValueError("Chart series count mismatch")
    for row, label in enumerate(labels, 2):
        if values.get("A" + str(row)) != label:
            raise ValueError("Workbook station code or category order mismatch")
    for j, (stored, requested) in enumerate(zip(shape["series"], spec["series"]), 1):
        col = ""
        index = j + 1
        while index:
            index, mod = divmod(index - 1, 26)
            col = chr(65 + mod) + col
        required.update(col + str(row) for row in range(1, len(labels) + 2))
        if len(requested["values"]) != len(labels):
            raise ValueError("Incomplete station series")
        audit_range(refs[j - 1], "tx", tab, col, 1, 1)
        audit_range(refs[j - 1], "cat", tab, "A", 2, len(labels))
        audit_range(refs[j - 1], "val", tab, col, 2, len(labels))
        if (stored["name"] != requested["name"] or stored["categories"] != labels or
                values.get(col + "1") != requested["name"] or len(stored["values"]) != len(labels)):
            raise ValueError("Chart cache, workbook and requested names differ")
        for row, value in enumerate(requested["values"], 2):
            expected = numeric(value)
            if numeric(stored["values"][row - 2]) != expected or numeric(values[col + str(row)]) != expected:
                raise ValueError("Chart cache or embedded workbook value mismatch")
    if set(values) != required:
        raise ValueError("Embedded chart workbook contains missing or unplotted station data")
    return name, workbook


def objects(page):
    result = {}
    for shape in page.find("p:cSld/p:spTree", NS):
        meta = shape.find("./*/p:cNvPr", NS)
        if meta is not None:
            result[int(meta.get("id"))] = shape
    return result


def structure(node):
    """Compare structure and styling independently of the permitted text edits."""
    return (node.tag, tuple(sorted(node.attrib.items())), node.text or "",
            tuple((structure(child), child.tail or "") for child in node))


def segments(body):
    groups = []
    for paragraph in body.findall("a:p", NS):
        current = []
        for child in paragraph:
            if child.tag == "{" + NS["a"] + "}r":
                token = child.find("a:t", NS)
                if token is not None:
                    current.append(token)
            elif current:
                groups.append(current)
                current = []
        if current:
            groups.append(current)
    return groups


def compare_regions(old_body, new_body, edits, table):
    old, new = segments(old_body), segments(new_body)
    def joined(groups):
        return ["".join(t.text or "" for t in unit) for unit in groups]
    wanted = joined(old)
    for op in edits:
        before, after = str(op["before"]), str(op["after"])
        if table and (len(wanted) != 1 or wanted[0] != before):
            raise ValueError("Original table value differs from the requested edit")
        hits = [(i, match.start()) for i, value in enumerate(wanted)
                for match in re.finditer("(?=" + re.escape(before) + ")", value)]
        i, offset = one(hits, "original text")
        wanted[i] = wanted[i][:offset] + after + wanted[i][offset + len(before):]
    if wanted != joined(new):
        raise ValueError("Actual text changes differ from the authorized edits")
    for units in (old, new):
        for unit in units:
            for token in unit:
                token.text = ""


def changed_page(source, result, part, ops):
    before, after = ET.fromstring(source.read(part)), ET.fromstring(result.read(part))
    original, updated = objects(before), objects(after)
    grouped = {}
    for op in ops:
        if op["op"] == "chart":
            continue
        position = (op["shape_id"], op.get("row"), op.get("column"))
        grouped.setdefault(position, []).append(op)
    for (key, row, column), requests in grouped.items():
        def body(nodes):
            if row is None:
                return nodes[key].find("p:txBody", NS)
            records = nodes[key].findall(".//a:tbl/a:tr", NS)
            return records[row].findall("a:tc", NS)[column].find("a:txBody", NS)
        original_body, changed_body = body(original), body(updated)
        compare_regions(original_body, changed_body, requests, row is not None)
        if any(str(op["before"]) != str(op["after"]) for op in requests):
            # Independently reconstruct the exact permitted bodyPr change.
            props = original_body.find("a:bodyPr", NS)
            if props is not None:
                for node in list(props):
                    if node.tag in ("{" + NS["a"] + "}normAutofit", "{" + NS["a"] + "}spAutoFit"):
                        if props.find("a:noAutofit", NS) is None:
                            node.clear()
                            node.tag = "{" + NS["a"] + "}noAutofit"
                        else:
                            props.remove(node)
    if structure(before) != structure(after):
        raise ValueError("Unexpected change to fields, formatting, geometry or other content in " + part)


def verify_edit(ctx, package, pages, base):
    plan = base["plan"]
    order = plan["order"]
    original_order = base["order"]
    if [p["part"] for p in pages] != [original_order[i - 1] for i in order]:
        raise ValueError("Actual presentation order differs from the plan")
    with ZipFile(ctx.source(plan["source"])) as source:
        if slide_order(source) != original_order or digest(ctx.work / "v0.pptx") != digest(ctx.source(plan["source"])):
            raise ValueError("Source order or v0 snapshot differs from the original")
        allowed = {"ppt/presentation.xml", "ppt/_rels/presentation.xml.rels", "[Content_Types].xml"}
        for row, number in zip(pages, order):
            part = row["part"]
            ops = [e for e in plan["changes"] if e["page"] == number]
            identical = source.read(part) == package.read(part)
            row.update(source_page=number, unchanged=identical, original_sha256=base["pages"][number - 1]["sha256"],
                       modified=bool(ops))
            if not any(e["op"] in ("replace", "cell") for e in ops) and not identical:
                raise ValueError("Unauthorized slide XML change " + part)
            if ops:
                changed_page(source, package, part, ops)
                allowed.add(part)
            for op in ops:
                if op["op"] == "chart":
                    target = one((s for s in row["shapes"] if s["shape_id"] == op["shape_id"]), "target chart")
                    allowed.update(check_chart(package, target, op))
            for shape in row["shapes"]:
                if shape["kind"] == "chart" and not any(o["op"] == "chart" and
                                                        o["shape_id"] == shape["shape_id"] for o in ops):
                    key = shape["chart_part"]
                    unchanged = [key] + [item for rel, item in links(source, key).values() if rel == "package"]
                    if any(source.read(path) != package.read(path) for path in unchanged):
                        raise ValueError("An unedited chart or workbook changed")
        for key in package.namelist():
            if key not in allowed and source.read(key) != package.read(key):
                raise ValueError("Unauthorized change to " + key)
    return order, [i for i in range(1, len(original_order) + 1) if i not in order]


def verify_new(ctx, package, pages, base):
    specs = base["plan"]["pages"]
    if len(pages) != len(specs):
        raise ValueError("New slide count mismatch")
    identifier = str(ctx.case["case_id"]).casefold()
    for key in package.namelist():
        if key.endswith(".xml"):
            root = ET.fromstring(package.read(key))
            if root.find(".//a:normAutofit", NS) is not None or root.find(".//a:spAutoFit", NS) is not None:
                raise ValueError("Unexpected autosizing in " + key)
            if key.startswith(("ppt/slides/", "ppt/notesSlides/", "ppt/charts/")):
                values = [node.text or "" for node in root.iter() if node.tag in
                          ("{" + NS["a"] + "}t", "{" + NS["c"] + "}v")]
                if any(identifier in text.casefold() for text in values):
                    raise ValueError("Case identifier in the new deck")
    for rec, spec in zip(pages, specs):
        rec.update(source_page=None, unchanged=False, modified=True)
        expected = {"Heading": spec["title"]}
        expected.update({f"Line-{i}": line for i, line in enumerate(spec.get("lines", []), 1)})
        data = []
        for shape in rec["shapes"]:
            if shape["kind"] == "table":
                data.append("table")
                table = spec["table"]
                if shape["rows"] != [list(map(str, row)) for row in [table["head"]] + table["body"]]:
                    raise ValueError("Table content differs from the plan")
            elif shape["kind"] == "chart":
                data.append("chart")
                check_chart(package, shape, spec["chart"])
            elif shape["name"].startswith("Rule-") and not shape.get("text"):
                continue
            elif shape.get("text") != expected.pop(shape["name"], None) or "text" not in shape:
                raise ValueError("New content differs from the storyboard")
        if expected or rec["notes"] != (spec.get("notes") or ""):
            raise ValueError("Missing title, body text or speaker notes")
        if data != [k for k in ("table", "chart") if k in spec]:
            raise ValueError("Unexpected native data object count")
    return list(range(1, len(pages) + 1)), []


def audit(ctx, prior):
    """Reopen the source and candidate to compare slide objects, styles, source digests and charts."""
    base, prepared = ctx.prior(1), ctx.prior(2)
    path = ctx.work / prepared["deck"]
    with ZipFile(path) as package:
        parts = verify_opc(package)
        pages = inspect_pages(package)
        if base["mode"] == "edit":
            order, removed = verify_edit(ctx, package, pages, base)
        else:
            order, removed = verify_new(ctx, package, pages, base)
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise ValueError("Deck inspection requires python-pptx") from exc
    reopened = Presentation(str(path))
    # Walk relationships in their original order, without resaving or renumbering parts.
    if len(reopened.slides) != len(parts) or len(prior["pages"]) != len(parts):
        raise ValueError("Preview or reopened slide count mismatch")
    for i, (slide, row, preview) in enumerate(zip(reopened.slides, pages, prior["pages"]), 1):
        if (preview["page"] != i or preview["part"] != row["part"]
                or preview["slide_sha256"] != row["sha256"]
                or digest(ctx.work / preview["preview"]) != preview["preview_sha256"]):
            raise ValueError("Previews differ from the actual slide order or content")
        if len(slide.shapes) != len(row["shapes"]):
            raise ValueError("Shape count changed on reopening")
        for shape in slide.shapes:
            if shape.has_table:
                if not len(shape.table.rows) or not len(shape.table.columns):
                    raise ValueError("Empty table")
            if shape.has_chart and not len(shape.chart.series):
                raise ValueError("Empty chart")
    if (digest(path) != prior["deck_sha256"] or digest(path) != prepared["deck_sha256"]
            or digest(ctx.work / prior["sheet"]) != prior["sheet_sha256"]):
        raise ValueError("Audited deck differs from the preview")
    if order != prepared["order"] or removed != prepared["removed"]:
        raise ValueError("Slide order or removal list mismatch")
    report = {"mode": base["mode"], "order": order, "removed": removed, "page_count": len(pages),
              "pages": pages, "unchanged_count": sum(int(row["unchanged"]) for row in pages),
              "changes": base["plan"].get("changes", []), "render_mode": prior["mode"],
              "render_checks": [row.get("ink") for row in prior["pages"]],
              "preview_limitations": prior["reason"], "deck_sha256": digest(path)}
    from tidal_hydro_evidence import audit_contrast
    report.update(audit_contrast(reopened, preserve_styles=base["mode"] == "edit"))
    if prior["reason"]:
        report["warnings"].append(prior["reason"])
    save(ctx.work / "revision_audit.json", report)
    ctx.pin("revision_audit.json")
    return report


def record_edits(report):
    mode = report["mode"]
    lines = ["# Presentation revision history", "", "New deck" if mode == "new" else "Edited copy of the source deck",
             "", f"The final deck has {report['page_count']} slides.", "",
             "| Position | Source slide | Slide XML | Action |", "|---:|---:|---|---|"]
    for item in report["pages"]:
        old = item["source_page"] or "New"
        status = "Byte-identical" if item["unchanged"] else ("New" if mode == "new" else "Edited")
        content = "Requested edit" if item["modified"] else "Retained"
        lines.append(f"| {item['page']} | {old} | {status} | {content} |")
    if report["removed"]:
        lines.extend(["", "Removed source slides " + ", ".join(map(str, report["removed"])) + "."])
    if report["changes"]:
        lines.extend(["", "## Edits by original slide number", ""])
        for n, action in enumerate(report["changes"], 1):
            dest = f"Source slide {action['page']}, shape {action['shape_id']}"
            if action["op"] == "chart":
                details = f"Updated chart cache and workbook for {len(action['categories'])} categories and {len(action['series'])} series"
            else:
                if action["op"] == "cell":
                    dest += f", row {action['row'] + 1}, column {action['column'] + 1}"
                details = "Replace “" + str(action["before"]) + "” with “" + str(action["after"]) + "”"
            lines.append(f"{n}. {dest}. {details}.")
    lines.extend(["", "## Verification", "", "Reopened the deck to check slide order, links, text styles, tables and updated charts.",
                  "Preview mode was " + report["render_mode"] + "."])
    if report["preview_limitations"]:
        lines.append(report["preview_limitations"].rstrip(".") + ".")
    lines.extend(["", "Deck SHA-256 is " + report["deck_sha256"] + "."])
    return ("\n".join(lines) + "\n").encode()


def reproduction(ctx):
    """Embed supplemental plans as data. Ignore commands in the input files."""
    extras = {name: base64.b64encode((ctx.work / name).read_bytes()).decode("ascii")
              for name in ("revision.json", "field_routes.json", "computed_values.json") if name in ctx.pins}
    body = json.dumps({"sources": ctx.sources, "files": extras}, ensure_ascii=True, allow_nan=False).encode()
    encoded = base64.b64encode(body).decode("ascii")
    script = r'''#!/bin/sh
set -eu
skill_dir=${1:-${SKILL_DIR:-.}}
sandbox=${2:-/}
python3 -B - "$sandbox" <<'CHECK_INPUTS'
import sys; sys.dont_write_bytecode = True

import base64
import hashlib
import json
from pathlib import Path

root = Path(sys.argv[1]).resolve()
required = json.loads(base64.b64decode("MANIFEST_DATA"))
raw = root / "input"
work = root / "app" / "work"
if raw.resolve() != raw or work.resolve() != work:
    raise SystemExit("Refusing redirected sandbox directories")
actual = {}
for file in raw.rglob("*"):
    if file.is_symlink():
        raise SystemExit("Input link detected")
    if file.is_file():
        state = hashlib.sha256()
        with file.open("rb") as stream:
            for block in iter(lambda: stream.read(1048576), b""):
                state.update(block)
        actual[file.relative_to(raw).as_posix()] = state.hexdigest()
if actual != required["sources"]:
    raise SystemExit("Input files differ from the recorded originals")
work.mkdir(parents=True, exist_ok=True)
for key in ("revision.json", "field_routes.json", "computed_values.json"):
    path = work / key
    if path.is_symlink():
        raise SystemExit("Refusing linked plan")
    if key not in required["files"]:
        if path.exists() and key == "field_routes.json":
            raise SystemExit("Unexpected field routes in replay workspace")
        continue
    data = base64.b64decode(required["files"][key])
    if path.exists():
        if path.read_bytes() != data:
            raise SystemExit("Existing plan differs from the recorded plan")
    else:
        with path.open("xb") as handle:
            handle.write(data)
CHECK_INPUTS
python3 -B "$skill_dir/scripts/inventory_deck.py" --sandbox "$sandbox"
python3 -B "$skill_dir/scripts/apply_changes.py" --sandbox "$sandbox"
python3 -B "$skill_dir/scripts/tile_previews.py" --sandbox "$sandbox"
python3 -B "$skill_dir/scripts/audit_revision.py" --sandbox "$sandbox"
'''
    if "computed_values.json" in extras:
        script = script.rstrip() + ' --finalize-values "$sandbox/app/work/computed_values.json"\n'
    return script.replace("MANIFEST_DATA", encoded).encode("utf-8")


def evidence_map(ctx, report, plan, previews, delivered):
    """Trace each final page to a verified slide part, plan entry and rendered view."""
    entries = []
    origin = "revision.json" if "revision.json" in ctx.pins else "case.json"
    original = plan.get("source")
    for page, view in zip(report["pages"], previews["pages"]):
        current, source = page["page"], page["source_page"]
        edits = [{"index": index, **change} for index, change in enumerate(report["changes"])
                 if change["page"] == source]
        objects = []
        for obj in walk_shapes(page["shapes"]):
            row = {key: obj[key] for key in ("kind", "shape_id", "shape_path", "name", "text", "rows",
                                              "chart_part", "chart_sha256", "series") if key in obj}
            row["change_indices"] = [edit["index"] for edit in edits
                                     if len(obj["shape_path"]) == 1 and edit["shape_id"] == obj["shape_id"]]
            if obj["kind"] == "chart":
                row["workbooks"] = [{"part": name, "sha256": hashlib.sha256(delivered.read(name)).hexdigest()}
                                    for name in obj["workbooks"]]
                row["verification"] = ("series_and_workbook_checked" if source is None or row["change_indices"]
                                       else "source_parts_preserved")
            objects.append(row)
        entries.append({"page": current, "source_page": source, "source_slide_sha256": page.get("original_sha256"),
                        "slide_part": page["part"], "slide_sha256": page["sha256"],
                        "plan_page_index": current - 1 if source is None else None,
                        "changes": edits, "shapes": objects, "notes": page["notes"],
                        "preview": view["preview"], "preview_sha256": view["preview_sha256"],
                        "slide_xml_unchanged": page["unchanged"], "modified": page["modified"]})
    return {"case_id": ctx.case["case_id"], "deck": plan["product"], "deck_sha256": report["deck_sha256"],
            "mode": report["mode"], "source": original, "source_sha256": ctx.sources.get(original),
            "plan_file": origin, "plan_sha256": ctx.pins.get(origin, ctx.sources.get(origin)),
            "order": report["order"], "removed": report["removed"], "render_mode": report["render_mode"],
            "preview_limitations": report["preview_limitations"], "pages": entries,
            **{key: report[key] for key in ("min_contrast", "contrast_passed", "contrast") if key in report}}


def publish(ctx, prior):
    """Check the audit record and deliver the deck, slide inventory, revision log and replay script."""
    if prior != load(ctx.work / "revision_audit.json"):
        raise ValueError("The audit report differs from the verified record")
    plan, prepared, previews = ctx.prior(1)["plan"], ctx.prior(2), ctx.prior(3)
    product = plan["product"]
    sources = {product: prepared["deck"]}
    fields = case_fields(ctx.case)
    requested = requested_files(ctx.case) | (allowed_files(ctx.case) or set())
    available = set(previews["previews"]) | {previews["sheet"]}
    for name in sorted(requested & available):
        sources[name] = name
    if previews["pdf"] and (fields.keys() & {"deck_pdf", "pdf"} or
                            any(name.lower().endswith(".pdf") for name in requested)):
        sources[previews["pdf"]] = previews["pdf"]
    for target, source in sources.items():
        if source not in ctx.pins or Path(target).name != target:
            raise ValueError("Unverified delivery path or source")
        atomic(ctx.out / target, (ctx.work / source).read_bytes())
        if digest(ctx.out / target) != ctx.pins[source]:
            raise ValueError("The exported product changed during publication")
    # Check the exact delivered bytes, including every station in every changed series.
    with ZipFile(ctx.out / product) as delivered:
        pages = inspect_pages(delivered)
        if plan["mode"] == "edit":
            verify_edit(ctx, delivered, pages, ctx.prior(1))
        else:
            verify_new(ctx, delivered, pages, ctx.prior(1))
        if pages != prior["pages"]:
            raise ValueError("Delivered pages differ from the independent audit")
        evidence = evidence_map(ctx, prior, plan, previews, delivered)
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise ValueError("Checking delivered contrast requires python-pptx") from exc
    from tidal_hydro_evidence import audit_contrast
    measured = audit_contrast(Presentation(str(ctx.out / product)), preserve_styles=plan["mode"] == "edit")
    if any(prior.get(key) != measured[key] for key in ("contrast", "contrast_passed", "min_contrast")):
        raise ValueError("The published deck differs from its native text contrast report")
    save(ctx.out / "evidence_map.json", evidence)
    report = dict(prior, case_id=ctx.case["case_id"], deck=product, sources=ctx.sources)
    save(ctx.out / "content_map.json", report)
    atomic(ctx.out / "change_log.md", record_edits(prior))
    executable = ctx.out / "reproduce.sh"
    atomic(executable, reproduction(ctx))
    if sys.platform != "win32":
        executable.chmod(0o755)
    names = list(sources) + ["change_log.md", "content_map.json", "evidence_map.json", "reproduce.sh"]
    result = dict(prior, deck=product, artifacts=names, evidence_map="evidence_map.json")
    if (fields.keys() & {"speaker_notes", "notes"} or
            any("notes" in name.lower() and name.lower().endswith((".md", ".txt")) for name in requested)):
        notes = [f"## Slide {p['page']}\n\n{p['notes']}" for p in pages]
        atomic(ctx.out / "speaker_notes.md", ("\n\n".join(notes) + "\n").encode())
        names.append("speaker_notes.md")
        result["speaker_notes"] = "speaker_notes.md"
        empty = [str(p["page"]) for p in pages if not p["notes"].strip()]
        if empty:
            result["warnings"] = [*prior.get("warnings", []), "No embedded notes on slides " + ", ".join(empty)]
    result["artifact_hashes"] = {name: digest(ctx.out / name) for name in names}
    return result


def main():
    parser = argparse.ArgumentParser(description="Audit the revised deck at stage 4 and publish it at stage 5.")
    from inventory_deck import add_paths, path_arguments
    add_paths(parser)
    parser.add_argument("--sandbox", default="/", help="Sandbox root containing input and app")
    parser.add_argument("--stage", type=int, choices=(4, 5), help="Run one stage and verify all prior gates")
    parser.add_argument("--finalize-values", type=str, help="Computed top-level contract values in JSON")
    options = parser.parse_args()
    arguments = path_arguments(options)
    if options.stage is None and options.finalize_values:
        gate = (options.work or Path(options.sandbox) / "app/work") / "gate-5.json"
        if gate.is_file() and load(gate).get("needs_agent_mapping"):
            options.stage = 5
    if options.stage in (None, 4):
        run_stage(4, audit, arguments)
    if options.stage in (None, 5):
        if options.finalize_values:
            arguments.extend(["--finalize-values", options.finalize_values])
        run_stage(5, publish, arguments)


if __name__ == "__main__":
    main()
