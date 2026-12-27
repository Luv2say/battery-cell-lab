import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import ExitStack, contextmanager

import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import posixpath
from shutil import copytree
import subprocess
import unittest
import xml.etree.ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

try:
    from PIL import Image
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Inches, Pt
except ImportError as exc:
    raise RuntimeError("Tests require Pillow and python-pptx") from exc


ROOT = Path(__file__).resolve().parents[1]
STEPS = ("inventory_deck", "apply_changes", "tile_previews", "audit_revision", "audit_revision")
KEY = "TIDAL-QC-007"
PML = "http://schemas.openxmlformats.org/presentationml/2006/main"
DML = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS = {"p": PML, "a": DML, "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
      "x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
PAGES = ["ppt/slides/slide%d.xml" % i for i in range(1, 6)]
CHART = "ppt/charts/chart1.xml"
RATIO = ["Upper", "Lower"]


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def dump(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(body, ensure_ascii=False, indent=2) + "\n").encode())


def load(path):
    return json.loads(path.read_bytes())


def code(blob):
    return hashlib.sha256(blob).hexdigest()


def hashes(folder):
    return {p.relative_to(folder).as_posix(): code(p.read_bytes()) for p in folder.rglob("*") if p.is_file()}


def unpack(source):
    with ZipFile(source) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or archive.testzip() is not None:
            raise AssertionError("Archive has duplicate or damaged parts")
        return {key: archive.read(key) for key in names}


def package(parts):
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        for key, blob in parts.items():
            archive.writestr(key, blob)
    return stream.getvalue()


def station_deck(path, link=False):
    deck = Presentation()
    blank = deck.slide_layouts[6]
    slides = [deck.slides.add_slide(blank) for _ in range(5)]
    label = slides[0].shapes.add_textbox(Inches(0.8), Inches(1), Inches(8), Inches(1.5))
    p = label.text_frame.paragraphs[0]
    for value, strong, color, font in (("Dissol", True, "123456", "Microsoft YaHei"),
                                        ("ved Pb", False, "008060", "SimSun"),
                                        (" 007", True, "812703", "SimHei")):
        run = p.add_run()
        run.text = value
        run.font.size = Pt(25)
        run.font.bold = strong
        run.font.color.rgb = RGBColor.from_string(color)
        asian = OxmlElement("a:ea")
        asian.set("typeface", font)
        run._r.get_or_add_rPr().append(asian)
    field = OxmlElement("a:fld")
    field.set("type", "slidenum")
    field.set("id", "{65FDC029-341F-43A8-8F88-5A5BC202408E}")
    digits = OxmlElement("a:t")
    digits.text = "1"
    field.append(digits)
    p._p.append(field)
    run = p.add_run()
    run.text = " / COD"
    run.font.bold = False
    table = slides[1].shapes.add_table(3, 3, Inches(1), Inches(1), Inches(8), Inches(3)).table
    for i, row in enumerate((("Station", "Pb (ug/L)", "Water (K)"),
                             ("007", "0.2", "295.15"), ("019", "0.0", "293.15"))):
        for j, value in enumerate(row):
            cell = table.cell(i, j)
            cell.text = value
            cell.text_frame.paragraphs[0].runs[0].font.bold = i == 0 or j == 1
    data = CategoryChartData()
    data.categories = ["Entrance", "Outlet"]
    data.add_series("Old COD", (0.5, 1.5))
    slides[2].shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(0.6),
                               Inches(8), Inches(5.8), data)
    for i, phrase in ((3, "Paired sampling in the tidal reach"), (4, "Retire the old QC batch")):
        slides[i].shapes.add_textbox(Inches(0.8), Inches(1.2), Inches(8), Inches(1.2)).text = phrase
        slides[i].notes_slide.notes_text_frame.text = "Field notes " + phrase
    if link:
        slides[3].shapes[0].click_action.target_slide = slides[4]
    buffer = BytesIO()
    deck.save(buffer)
    parts = unpack(buffer)
    parts[PAGES[3]] += b" \n  \n"
    path.write_bytes(package(parts))


def update():
    return {"mode": "edit", "source": "old.pptx", "render": "wireframe", "product": "revised.pptx",
            "order": [4, 1, 3, 2],
            "changes": [
                {"op": "replace", "page": 1, "shape_id": 2, "before": "olved Pb", "after": "olved Cu"},
                {"op": "cell", "page": 2, "shape_id": 2, "row": 1, "column": 1,
                 "before": "0.2", "after": "1.8"},
                {"op": "chart", "page": 3, "shape_id": 2, "categories": list(RATIO),
                 "series": [{"name": "COD (mg/L)", "values": [-3, 2]}]}]}


def fresh():
    return {"mode": "new", "product": "revised.pptx", "render": "wireframe", "pages": [
        {"title": "Tidal water quality", "lines": ["Matched stations in the estuary"],
         "notes": "Contrast sampling windows before interpreting the concentrations."},
        {"title": "COD changes differ by reach", "lines": ["Change relative to paired samples"],
         "chart": {"categories": list(RATIO), "series": [{"name": "COD (mg/L)", "values": [-3, 2]}]}},
        {"title": "Dissolved lead varies by station", "table": {"head": ["Station", "Pb (ug/L)"],
                                                               "body": [["007", "1.8"], ["019", "0.0"]]}}]}


def setup_case(root, plan=None, external=False, contract=None, link=False):
    raw = root / "input"
    (raw / "environment").mkdir(parents=True)
    (raw / "environment/resources.yaml").write_bytes(b"network: false\n")
    (raw / "task.md").write_bytes(b"Revise the estuary deck. Retain editable charts, station IDs and temperature units.")
    spec = plan if plan is not None else update()
    if spec["mode"] == "edit":
        station_deck(raw / "old.pptx", link)
    result = {"case_id": KEY, "output_contract": contract if contract is not None else
              {"required": ["batch", "page_count"], "properties": {
                  "page_count": {"type": "integer"}, "batch": {"const": "Summer-QC"}}}}
    if external:
        dump(root / "app/work/revision.json", spec)
    else:
        result["revision"] = spec
    dump(raw / "case.json", result)
    return root


def gate(root, step):
    return load(root / "app/work" / f"gate-{step}.json")


def run_stage_cli(root, script, args):
    """Run the real script and parser for repeated fault injections without a fresh interpreter per gate."""
    from contextlib import redirect_stderr, redirect_stdout
    import importlib
    from io import StringIO
    import runpy
    from types import SimpleNamespace
    from unittest.mock import patch

    out, err = StringIO(), StringIO()
    previous = Path.cwd()
    script_path = Path(script)
    scripts_dir = str(script_path.parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    fast_dispatch = {
        "inventory_deck": lambda m: m.run_stage(1, m.scan, args),
        "apply_changes": lambda m: m.run_stage(2, m.apply, args),
        "tile_previews": lambda m: m.run_stage(3, m.preview, args),
        "audit_revision": lambda m: m.main(),
    }
    try:
        os.chdir(root)
        with patch.object(sys, "argv", [str(script_path), *args]), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                stem = script_path.stem
                if stem in fast_dispatch:
                    fast_dispatch[stem](importlib.import_module(stem))
                else:
                    runpy.run_path(str(script_path), run_name="__main__")
                code = 0
            except SystemExit as stop:
                code = stop.code or 0
                if not isinstance(code, int):
                    print(code, file=err)
                    code = 1
    finally:
        os.chdir(previous)
    return SimpleNamespace(returncode=code, stdout=out.getvalue(), stderr=err.getvalue())


def command(root, step, options=None):
    script = ROOT / "scripts" / (STEPS[step - 1] + ".py")
    args = ["--sandbox", str(root)]
    if step >= 4:
        args += ["--stage", str(step)]
    # Environment-specific probes, replay and complete Harbor workflows use isolated processes.
    if not options and os.environ.get("HYDRO_SUBPROCESS_TESTS") != "1":
        return run_stage_cli(root, script, args)
    env = dict(os.environ, PYTHONUTF8="1")
    env.update(options or {})
    return subprocess.run([sys.executable, "-B", str(script), *args], cwd=root, capture_output=True,
                          encoding="utf-8", env=env, timeout=180)


def check(root, step, expected=True, options=None):
    proc = command(root, step, options)
    if proc.returncode != (0 if step == 1 or expected else 2) or "Warning:" in proc.stderr or "Traceback (" in proc.stderr:
        raise AssertionError((STEPS[step - 1], proc.returncode, proc.stderr, proc.stdout))
    record = load(root / "app/output/result.json")
    if (gate(root, step)["passed"] is not expected or record["case_id"] != KEY
            or record["status"] != ("completed" if expected and step == 5 else "partial")
            or (not expected and not record["uncertainty"])):
        raise AssertionError((step, record))
    return record


def advance(root, last):
    return [check(root, i) for i in range(1, last + 1)]


def reject(root, latest=2):
    for step in range(1, latest + 1):
        proc = command(root, step)
        if "Warning:" in proc.stderr or "Traceback (" in proc.stderr:
            raise AssertionError(proc.stderr)
        if proc.returncode:
            result = load(root / "app/output/result.json")
            if result["status"] != "partial" or not result["uncertainty"] or gate(root, step)["passed"]:
                raise AssertionError((step, result))
            return
    raise AssertionError("Accepted an invalid storyboard or action")


def worksheet(parts):
    filename = next(n for n in parts if n.endswith(".xlsx"))
    sheet = unpack(BytesIO(parts[filename]))
    xml = ET.fromstring(sheet["xl/worksheets/sheet1.xml"])
    shared = []
    if "xl/sharedStrings.xml" in sheet:
        shared = ["".join(t.text or "" for t in s.findall(".//x:t", NS))
                  for s in ET.fromstring(sheet["xl/sharedStrings.xml"])]
    data = {}
    for c in xml.findall(".//x:c", NS):
        value = c.findtext("x:v", namespaces=NS)
        if c.get("t") == "s":
            value = shared[int(value)]
        if c.get("t") == "inlineStr":
            value = "".join(n.text or "" for n in c.findall(".//x:t", NS))
        data[c.get("r")] = value
    return data


def simulate_producer(root, alter):
    """Rebind the edited file and all upstream artifact hashes to exercise content-based checks."""
    work = root / "app/work"
    path = work / "revised.pptx"
    parts = unpack(path)
    old = code(path.read_bytes())
    before = dict(parts)
    alter(parts)
    if parts == before:
        raise AssertionError("Fault injection made no change")
    path.write_bytes(package(parts))
    new = code(path.read_bytes())
    for index in (2, 3):
        target = work / f"gate-{index}.json"
        state = json.loads(target.read_text(encoding="utf8").replace(old, new))
        state["parent"] = code((work / f"gate-{index - 1}.json").read_bytes())
        packed = json.dumps(state["payload"], ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        state["seal"] = code(packed.encode())
        dump(target, state)


class ReachPlan(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        folder = cleanup.enter_context(hydrology_sandbox())
        self.root = folder

    def test_custom_directories_build_and_publish_a_revised_plan(self):
        root = setup_case(self.root)
        raw = root / "input"
        work, output = root / "analysis/plans", root / "delivery/talk"
        paths = ["--input", str(raw), "--work", str(work), "--output", str(output)]
        source = (raw / "case.json").read_bytes()

        def run(name, *args):
            result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / name), *paths, *args],
                                    cwd=root, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        run("inventory_deck.py", "--inspect")
        self.assertTrue((work / "tidal_digest.md").is_file())
        self.assertFalse((work / "gate-1.json").exists())
        plan = update()
        plan["product"] = "river-stations.pptx"
        dump(work / "revision.json", plan)
        run("inventory_deck.py", "--build")
        receipt = load(output / "result.json")
        self.assertEqual(receipt["status"], "completed")
        self.assertTrue((output / "river-stations.pptx").is_file())
        original_run = load(work / "gate-1.json")["run"]
        plan["product"] = "estuary-revised.pptx"
        dump(work / "revision.json", plan)
        run("audit_revision.py", "--stage", "5")
        self.assertNotEqual(load(work / "gate-1.json")["run"], original_run)
        self.assertTrue((output / "estuary-revised.pptx").is_file())
        self.assertFalse((output / "river-stations.pptx").exists())
        self.assertEqual(load(output / "result.json")["status"], "completed")
        self.assertEqual((raw / "case.json").read_bytes(), source)
        self.assertFalse((root / "app").exists())

    def test_every_help_works_without_project(self):
        for name in STEPS:
            with self.subTest(name=name):
                proc = subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / (name + ".py")), "--help"],
                                      capture_output=True, cwd=self.root, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn(b"--sandbox", proc.stdout)
                self.assertFalse(list(self.root.iterdir()))

    def test_source_inventory_and_lossless_original_backup(self):
        root = setup_case(self.root)
        first = check(root, 1)
        self.assertEqual(first["sources"], hashes(root / "input"))
        self.assertEqual(first["batch"], "Summer-QC")
        self.assertEqual(set(hashes(root / "app/output")), {"result.json"})
        raw = root / "input/old.pptx"
        self.assertEqual((root / "app/work/v0.pptx").read_bytes(), raw.read_bytes())
        catalog = gate(root, 1)["payload"]
        self.assertEqual(catalog["order"], PAGES)
        source = unpack(raw)
        for item, path in zip(catalog["pages"], PAGES):
            self.assertEqual(item["part"], path)
            self.assertEqual(item["sha256"], code(source[path]))
            self.assertEqual((root / "app/work/v0" / Path(path).name).read_bytes(), source[path])

    def test_inspect_lists_all_shapes_group_paths_chart_caches_and_workbook_cells(self):
        root = setup_case(self.root)
        raw, work = root / "input", root / "app/work"
        deck = Presentation(str(raw / "old.pptx"))
        group = deck.slides[3].shapes.add_group_shape()
        detail = group.shapes.add_group_shape()
        child = detail.shapes.add_textbox(Inches(2), Inches(3), Inches(2), Inches(0.4))
        child.text = "Gauge 021"
        nested_ids = [group.shape_id, detail.shape_id, child.shape_id]
        deck.save(str(raw / "old.pptx"))
        parts = unpack(raw / "old.pptx")
        embedding = next(name for name in parts if name.endswith(".xlsx"))
        book = unpack(BytesIO(parts[embedding]))
        data = ET.fromstring(book["xl/worksheets/sheet1.xml"])
        formula = ET.Element("{" + NS["x"] + "}f")
        formula.text = "B2+1"
        data.find(".//x:c[@r='B3']", NS).insert(0, formula)
        book["xl/worksheets/sheet1.xml"] = ET.tostring(data)
        (raw / "gauges.xlsx").write_bytes(package(book))
        original = hashes(raw)
        proc = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/inventory_deck.py"),
                               "--sandbox", str(root), "--inspect"], cwd=root, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(hashes(raw), original)
        self.assertFalse(list(work.glob("gate-*.json")))
        self.assertFalse(list((root / "app/output").iterdir()))
        inventory = load(work / "inventory.json")
        self.assertEqual(inventory["warnings"], [])
        pages = inventory["pages"]
        self.assertEqual([row["page"] for row in pages], [1, 2, 3, 4, 5])
        self.assertEqual(pages[0]["shapes"][0]["dynamic_fields"][0]["value"], "1")
        cells = pages[1]["shapes"][0]["cells"]
        self.assertEqual(len(cells), 9)
        self.assertEqual(cells[3]["text"], "007")
        chart = pages[2]["shapes"][0]
        self.assertEqual(chart["series"][0]["categories"], ["Entrance", "Outlet"])
        self.assertEqual(chart["workbooks"], [embedding])
        cache = chart["series"][0]["cache"]["val"]
        self.assertIn("$B$2:$B$3", cache["formula"])
        self.assertEqual(cache["points"][-1], {"index": "1", "value": "1.5"})
        nested = pages[3]["shapes"][-1]["children"][0]["children"][0]
        self.assertEqual(nested["shape_path"], nested_ids)
        self.assertEqual(nested["text"], "Gauge 021")
        books = inventory["workbooks"]
        self.assertEqual(books["gauges.xlsx"]["sheets"][0]["cells"]["B3"]["formula"], "B2+1")
        embedded = books["old.pptx!" + embedding]
        self.assertEqual(embedded["sha256"], code(parts[embedding]))
        self.assertEqual(embedded["sheets"][0]["cells"]["B3"]["value"], "1.5")
        summary = (work / "tidal_digest.md").read_text("utf-8")
        for phrase in ("inventory.json", "Gauge 021", "Old COD", "007", "gauges.xlsx", embedding):
            self.assertIn(phrase, summary)

    def test_evidence_publication_respects_whitelist_and_has_no_dangling_reference(self):
        root = setup_case(self.root, contract={"allowed_files": ["result.json", "revised.pptx"]})
        result = advance(root, 5)[-1]
        self.assertEqual(set(hashes(root / "app/output")), {"result.json", "revised.pptx"})
        self.assertNotIn("evidence_map", result)
        self.assertNotIn("reproduce", result)

    def test_numeric_zero_and_modified_frame_autofit_are_audited(self):
        spec = update()
        spec["changes"][1]["after"] = 0
        root = setup_case(self.root, spec)
        source = unpack(root / "input/old.pptx")
        page = ET.fromstring(source[PAGES[0]])
        mirror = ET.fromstring(ET.tostring(page.find(".//p:sp", NS)))
        mirror.find(".//p:cNvPr", NS).set("id", "72")
        page.find(".//p:spTree", NS).append(mirror)
        source[PAGES[0]] = ET.tostring(page)
        (root / "input/old.pptx").write_bytes(package(source))
        advance(root, 5)
        exported = unpack(root / "app/output/revised.pptx")
        first, second = ET.fromstring(exported[PAGES[0]]).findall(".//p:sp", NS)
        self.assertIsNotNone(first.find(".//a:noAutofit", NS))
        self.assertIsNone(first.find(".//a:spAutoFit", NS))
        self.assertIsNotNone(second.find(".//a:spAutoFit", NS))
        self.assertEqual(exported[PAGES[3]], source[PAGES[3]])
        pages = Presentation(str(root / "app/output/revised.pptx")).slides
        self.assertEqual(pages[3].shapes[0].table.cell(1, 1).text, "0")
        self.assertFalse(pages[1].has_notes_slide)

    def test_final_workbook_audits_last_station_in_second_series(self):
        spec = update()
        spec["changes"][2].update(categories=["007", "019", "021"], series=[
            {"name": "COD (mg/L)", "values": [4.5, 0, 2]},
            {"name": "BOD (mg/L)", "values": [1, 0, 0.75]}])
        root = setup_case(self.root, spec)
        advance(root, 3)
        def corrupt(parts):
            name = next(n for n in parts if n.endswith(".xlsx"))
            book = unpack(BytesIO(parts[name]))
            path = "xl/worksheets/sheet1.xml"
            sheet = ET.fromstring(book[path])
            target = sheet.find(".//x:c[@r='C4']/x:v", NS)
            self.assertEqual(float(target.text), 0.75)
            target.text = "7.5"
            book[path] = ET.tostring(sheet)
            parts[name] = package(book)
        simulate_producer(root, corrupt)
        check(root, 4, False)

    def test_corrupt_backup_is_not_an_authoritative_source(self):
        root = setup_case(self.root)
        check(root, 1)
        path = root / "app/work/v0.pptx"
        path.write_bytes(path.read_bytes() + b"corrupt")
        check(root, 2, False)

    def test_revised_work_plan_rebuilds_the_inventory_and_order(self):
        root = setup_case(self.root, external=True)
        check(root, 1)
        old_run = gate(root, 1)["run"]
        dump(root / "app/work/revision.json", dict(update(), order=[1, 2, 3]))
        check(root, 2)
        current = gate(root, 1)
        self.assertNotEqual(current["run"], old_run)
        self.assertEqual(current["payload"]["plan"]["order"], [1, 2, 3])
        self.assertEqual(gate(root, 2)["parent"], hashlib.sha256((root / "app/work/gate-1.json").read_bytes()).hexdigest())

    def test_stale_before_value_is_not_overwritten(self):
        plan = update()
        plan["changes"][1]["before"] = "0.9"
        reject(setup_case(self.root, plan))

    def test_edit_must_identify_the_shape_on_the_original_page(self):
        plan = update()
        plan["changes"][0]["shape_id"] = 90
        reject(setup_case(self.root, plan))

    def test_never_replace_dynamic_page_number(self):
        plan = update()
        plan["changes"][0].update(before="1", after="8")
        reject(setup_case(self.root, plan))

    def test_cannot_match_across_a_field(self):
        plan = update()
        plan["changes"][0].update(before="007 / COD", after="010")
        reject(setup_case(self.root, plan))

    def test_table_cell_indices_cannot_wrap_from_the_end(self):
        plan = update()
        plan["changes"][1]["row"] = -1
        reject(setup_case(self.root, plan))

    def test_order_cannot_repeat_or_reference_absent_pages(self):
        for i, order in enumerate(([1, 2, 2, 3], [6, 1, 2, 3], [0, 1, 2, 3], [])):
            with self.subTest(order=order):
                reject(setup_case(self.root / str(i), dict(update(), order=order)))

    def test_no_escaping_the_deliverable_directory(self):
        reject(setup_case(self.root, dict(update(), product="../outside.pptx")))
        self.assertFalse((self.root / "app/outside.pptx").exists())

    def test_invalid_chart_length_fails_before_render(self):
        plan = update()
        plan["changes"][-1]["series"][0]["values"] = [1]
        reject(setup_case(self.root, plan))

    def test_stage_dependencies_are_mandatory(self):
        root = setup_case(self.root)
        check(root, 1)
        check(root, 4, False)
        check(root, 5, False)
        self.assertEqual(set(hashes(root / "app/output")), {"result.json"})

    def test_link_to_deleted_page_must_not_dangle(self):
        reject(setup_case(self.root, link=True), latest=4)

    def test_embedded_workbook_with_unplotted_qc_results_must_survive(self):
        root = setup_case(self.root)
        deck = root / "input/old.pptx"
        parts = unpack(deck)
        member = next(key for key in parts if key.endswith(".xlsx"))
        book = unpack(BytesIO(parts[member]))
        sheet = "xl/worksheets/sheet1.xml"
        xml = ET.fromstring(book[sheet])
        ns = "{" + NS["x"] + "}"
        row = ET.SubElement(xml.find("x:sheetData", NS), ns + "row", r="9")
        cell = ET.SubElement(row, ns + "c", r="A9")
        ET.SubElement(cell, ns + "v").text = "88"
        book[sheet] = ET.tostring(xml)
        parts[member] = package(book)
        deck.write_bytes(package(parts))
        snapshot = hashes(root / "input")
        check(root, 1)
        check(root, 2, False)
        self.assertEqual(hashes(root / "input"), snapshot)

    def test_multiple_matching_glyphs_are_ambiguous(self):
        edit = update()
        edit["changes"][0].update(before="0", after="9")
        reject(setup_case(self.root, edit))

    def test_different_length_replacement_survives_across_run_boundaries(self):
        edit = update()
        edit["changes"][0].update(before="olved Pb", after="olved trace metal Pb")
        root = setup_case(self.root, edit)
        advance(root, 4)
        blob = unpack(root / "app/work/revised.pptx")[PAGES[0]]
        tree = ET.fromstring(blob)
        words = "".join(t.text or "" for t in tree.findall(".//a:r/a:t", NS))
        self.assertEqual(words, "Dissolved trace metal Pb 007 / COD")
        self.assertEqual([x.get("typeface") for x in tree.findall(".//a:rPr/a:ea", NS)],
                         ["Microsoft YaHei", "SimSun", "SimHei"])


class VersionSafety(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        temp = cleanup.enter_context(hydrology_sandbox())
        self.root = temp
        self.work = self.root / "app/work"
        self.versions = self.work / "versions"
        self.output = self.root / "app/output"
        self.raw = self.root / "input/old.pptx"

    def assert_original_restored(self, step):
        outcome = gate(self.root, step)
        self.assertFalse(outcome["passed"])
        self.assertTrue(outcome["rollback"]["restored"])
        self.assertEqual(outcome["rollback"]["version"], "v0")
        self.assertEqual(outcome["rollback"]["sha256"], code(self.raw.read_bytes()))
        self.assertEqual((self.work / "revised.pptx").read_bytes(), self.raw.read_bytes())
        receipt = load(self.output / "result.json")
        self.assertEqual(receipt["rollback"], outcome["rollback"])
        self.assertEqual(receipt["status"], "partial")
        if (self.output / "revised.pptx").exists():
            self.assertNotEqual((self.output / "revised.pptx").read_bytes(), self.raw.read_bytes())

    def test_v1_exists_only_after_successful_audit_and_does_not_replace_v0(self):
        setup_case(self.root)
        advance(self.root, 3)
        self.assertEqual((self.versions / "v0.pptx").read_bytes(), self.raw.read_bytes())
        self.assertEqual(load(self.versions / "v0.json"), gate(self.root, 1)["version"])
        self.assertFalse((self.versions / "v1.pptx").exists())
        check(self.root, 4)
        metadata = load(self.versions / "v1.json")
        self.assertEqual(metadata, gate(self.root, 4)["version"])
        self.assertEqual(metadata["sha256"], code((self.work / "revised.pptx").read_bytes()))
        self.assertEqual(metadata["source_sha256"], code(self.raw.read_bytes()))
        self.assertEqual(metadata["audit_sha256"], code((self.work / "revision_audit.json").read_bytes()))
        self.assertEqual(len(metadata["pages"]), 4)
        self.assertEqual((self.versions / "v1.pptx").read_bytes(), (self.work / "revised.pptx").read_bytes())
        self.assertNotEqual(metadata["sha256"], metadata["source_sha256"])
        check(self.root, 5)
        check(self.root, 1)
        self.assertFalse((self.versions / "v1.json").exists())
        self.assertFalse((self.versions / "v1.pptx").exists())
        self.assertTrue(list(self.versions.glob("previous-*/v1.pptx")))

    def test_invalid_edit_restores_the_original_without_publishing(self):
        plan = update()
        plan["changes"][0]["before"] = "Unknown station title"
        setup_case(self.root, plan)
        check(self.root, 1)
        check(self.root, 2, False)
        self.assert_original_restored(2)
        self.assertFalse((self.output / "revised.pptx").exists())

    def test_preview_failure_restores_the_original_and_invalidates_the_candidate(self):
        setup_case(self.root, dict(update(), render="required"))
        advance(self.root, 2)
        check(self.root, 3, False, {"PATH": ""})
        self.assert_original_restored(3)
        check(self.root, 4, False)
        self.assertFalse((self.versions / "v1.pptx").exists())

    def test_modified_page_cannot_become_v1_when_audit_fails(self):
        setup_case(self.root)
        advance(self.root, 3)
        simulate_producer(self.root, lambda parts: parts.update({PAGES[3]: parts[PAGES[3]] + b" "}))
        check(self.root, 4, False)
        self.assert_original_restored(4)
        self.assertFalse((self.versions / "v1.pptx").exists())

    def test_stale_or_damaged_v1_prevents_delivery_and_recovers_original(self):
        setup_case(self.root)
        advance(self.root, 4)
        (self.versions / "v1.pptx").write_bytes(b"corrupted")
        check(self.root, 5, False)
        self.assert_original_restored(5)
        self.assertEqual(set(hashes(self.output)), {"result.json"})

    def test_tampered_first_copy_never_becomes_the_rollback_source(self):
        setup_case(self.root)
        check(self.root, 1)
        (self.versions / "v0.pptx").write_bytes(b"tampered")
        check(self.root, 2, False)
        self.assert_original_restored(2)

    def test_failure_after_contract_check_keeps_the_verified_version(self):
        setup_case(self.root, contract={"required": ["not_in_the_plan"]})
        advance(self.root, 4)
        draft = (self.versions / "v1.pptx").read_bytes()
        check(self.root, 5, False)
        self.assert_original_restored(5)
        self.assertEqual((self.versions / "v1.pptx").read_bytes(), draft)
        check(self.root, 5, False)
        self.assert_original_restored(5)
        self.assertEqual(load(self.output / "result.json")["needs_agent_mapping"], ["not_in_the_plan"])
        values = self.work / "contract_values.json"
        dump(values, {"not_in_the_plan": {"slide_count": len(update()["order"])}})
        command = [sys.executable, "-B", str(ROOT / "scripts/audit_revision.py"),
                   "--sandbox", str(self.root), "--finalize-values", str(values)]
        for args in ([], ["--stage", "5"]):
            process = subprocess.run(command + args, capture_output=True, timeout=60)
            self.assertEqual(process.returncode, 0, process.stderr)
            receipt = load(self.output / "result.json")
            self.assertEqual(receipt["not_in_the_plan"]["slide_count"], 4)
            self.assertEqual(receipt["needs_agent_mapping"], [])
            self.assertEqual((self.output / "revised.pptx").read_bytes(), draft)

    def test_new_briefing_has_no_fake_original_and_quarantines_failed_preview(self):
        setup_case(self.root, dict(fresh(), render="required"))
        advance(self.root, 2)
        self.assertIsNone(load(self.versions / "v0.json")["file"])
        self.assertFalse((self.versions / "v0.pptx").exists())
        draft = (self.work / "revised.pptx").read_bytes()
        check(self.root, 3, False, {"PATH": ""})
        self.assertFalse((self.work / "revised.pptx").exists())
        info = gate(self.root, 3)["rollback"]
        self.assertFalse(info["restored"])
        self.assertEqual((self.versions / info["quarantined"]).read_bytes(), draft)

    def test_external_text_link_and_retained_internal_jump_survive_reordering(self):
        plan = dict(update(), order=[4, 1, 3, 5, 2])
        setup_case(self.root, plan, link=True)
        deck = Presentation(str(self.raw))
        run = deck.slides[0].shapes[0].text_frame.paragraphs[0].runs[1]
        address = "https://example.invalid/observations?station=007&unit=ug%2FL"
        run.hyperlink.address = address
        deck.save(str(self.raw))
        before = hashes(self.root / "input")
        advance(self.root, 5)
        reopened = Presentation(str(self.output / "revised.pptx"))
        linked = reopened.slides[1].shapes[0].text_frame.paragraphs[0].runs[1]
        self.assertEqual(linked.hyperlink.address, address)
        self.assertEqual(linked.text, "ved Cu")
        self.assertEqual(reopened.slides[0].shapes[0].click_action.target_slide.slide_id,
                         reopened.slides[3].slide_id)
        self.assertEqual(hashes(self.root / "input"), before)


class ReopenedDeck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        area = cleanup.enter_context(hydrology_sandbox())
        cls.base = area
        cls.seed = setup_case(cls.base / "source")
        cls.original = hashes(cls.seed / "input")
        advance(cls.seed, 3)
        cls.input_parts = unpack(cls.seed / "input/old.pptx")
        cls.output_parts = unpack(cls.seed / "app/work/revised.pptx")

    def branch(self):
        return copytree(self.seed, self.base / self._testMethodName)

    def test_cross_run_character_substitution_preserves_appearance(self):
        def styles(parts):
            row = ET.fromstring(parts[PAGES[0]]).find(".//p:txBody/a:p", NS)
            return [(node.get("b"), node.find("a:solidFill/a:srgbClr", NS).get("val"),
                     node.find("a:ea", NS).get("typeface")) for node in row.findall("a:r/a:rPr", NS)[:3]]
        before, after = styles(self.input_parts), styles(self.output_parts)
        self.assertEqual([row[0] for row in before], ["1", "0", "1"])
        self.assertEqual(before, after)
        paragraph = ET.fromstring(self.output_parts[PAGES[0]]).find(".//p:txBody/a:p", NS)
        words = "".join(t.text or "" for t in paragraph.findall("a:r/a:t", NS))
        self.assertEqual(words, "Dissolved Cu 007 / COD")

    def test_dynamic_field_xml_is_untouched_during_revision(self):
        def fields(parts):
            page = ET.fromstring(parts[PAGES[0]])
            return [ET.tostring(f) for f in page.findall(".//a:fld", NS)]
        self.assertEqual(len(fields(self.input_parts)), 1)
        self.assertEqual(fields(self.output_parts), fields(self.input_parts))

    def test_table_retains_true_zero_leading_zeroes_units_and_bold(self):
        deck = Presentation(str(self.seed / "app/work/revised.pptx"))
        table = deck.slides[3].shapes[0].table
        actual = [[c.text for c in row.cells] for row in table.rows]
        self.assertEqual(actual, [["Station", "Pb (ug/L)", "Water (K)"], ["007", "1.8", "295.15"],
                                  ["019", "0.0", "293.15"]])
        self.assertTrue(table.cell(1, 1).text_frame.paragraphs[0].runs[0].font.bold)

    def test_chart_cache_and_embedded_measurements_are_synchronized(self):
        deck = Presentation(str(self.seed / "app/work/revised.pptx"))
        plot = deck.slides[2].shapes[0].chart
        self.assertEqual([cat.label for cat in plot.plots[0].categories], RATIO)
        self.assertEqual(plot.series[0].name, "COD (mg/L)")
        self.assertEqual(list(plot.series[0].values), [-3, 2])
        cells = worksheet(self.output_parts)
        self.assertEqual([cells["B1"], cells["A2"], cells["A3"]], ["COD (mg/L)", *RATIO])
        self.assertEqual([float(cells["B2"]), float(cells["B3"])], [-3.0, 2.0])

    def test_reordering_does_not_reserialize_an_untouched_page(self):
        self.assertTrue(self.input_parts[PAGES[3]].endswith(b" \n  \n"))
        self.assertEqual(self.output_parts[PAGES[3]], self.input_parts[PAGES[3]])
        deck = Presentation(str(self.seed / "app/work/revised.pptx"))
        self.assertEqual(len(deck.slides), 4)
        self.assertEqual(deck.slides[0].shapes[0].text, "Paired sampling in the tidal reach")
        self.assertEqual(deck.slides[0].notes_slide.notes_text_frame.text,
                         "Field notes Paired sampling in the tidal reach")
        self.assertIn("ved Cu", deck.slides[1].shapes[0].text)

    def test_no_orphan_removed_slide_notes_or_broken_internal_links(self):
        parts = self.output_parts
        self.assertNotIn(PAGES[4], parts)
        self.assertNotIn("ppt/slides/_rels/slide5.xml.rels", parts)
        self.assertFalse(any(b"Retire the old QC batch" in data for data in parts.values()))
        for name, data in parts.items():
            if not name.endswith(".rels"):
                continue
            base = posixpath.dirname(posixpath.dirname(name))
            for rel in ET.fromstring(data):
                if rel.get("TargetMode") != "External":
                    full = posixpath.normpath(posixpath.join(base, rel.get("Target"))).lstrip("/")
                    self.assertIn(full, parts, name)
        for entry in ET.fromstring(parts["[Content_Types].xml"]):
            if entry.get("PartName"):
                self.assertIn(entry.get("PartName").lstrip("/"), parts)

    def test_page_previews_and_sheet_are_actual_nonempty_pngs(self):
        report = gate(self.seed, 3)["payload"]
        self.assertEqual(report["mode"], "wireframe")
        self.assertTrue(report["reason"])
        self.assertEqual(report["previews"], [f"page-{n}.png" for n in range(1, 5)])
        self.assertEqual(report["sheet"], "overview.png")
        for filename in [*report["previews"], report["sheet"]]:
            with Image.open(self.seed / "app/work" / filename) as frame:
                self.assertEqual(frame.format, "PNG")
                self.assertGreater(frame.width, 300)
                low, high = frame.convert("L").getextrema()
                self.assertGreater(high - low, 25)

    def test_delivery_has_honest_content_map_and_replay_commands(self):
        root = self.branch()
        check(root, 4)
        result = check(root, 5)
        out = root / "app/output"
        self.assertEqual(set(hashes(out)), {"change_log.md", "content_map.json", "evidence_map.json", "reproduce.sh",
                                            "report.md", "details.csv", "exclusions.json", "reproduce.py",
                                            "result.json", "revised.pptx", "slide_plan.json", "overview.png",
                                            "speaker_notes.md"})
        self.assertEqual(result["render_mode"], "wireframe")
        self.assertEqual(result["page_count"], 4)
        self.assertEqual(result["sources"], self.original)
        self.assertEqual(hashes(root / "input"), self.original)
        report = load(out / "content_map.json")
        trace = load(out / result["evidence_map"])
        self.assertEqual(result["reproduce"], "reproduce.py")
        self.assertEqual(trace["deck_sha256"], code((out / "revised.pptx").read_bytes()))
        self.assertEqual(trace["source_sha256"], self.original["old.pptx"])
        self.assertEqual([p["source_page"] for p in trace["pages"]], [4, 1, 3, 2])
        self.assertEqual(trace["pages"][1]["changes"][0]["before"], "olved Pb")
        self.assertTrue(trace["pages"][2]["slide_xml_unchanged"])
        self.assertTrue(trace["pages"][2]["modified"])
        series = trace["pages"][2]["shapes"][0]
        self.assertEqual(series["verification"], "series_and_workbook_checked")
        self.assertEqual([float(x) for x in series["series"][0]["values"]], [-3, 2])
        book = series["workbooks"][0]
        self.assertEqual(book["sha256"], code(self.output_parts[book["part"]]))
        self.assertEqual(trace["pages"][3]["shapes"][0]["rows"][1][1], "1.8")
        self.assertEqual(report["case_id"], KEY)
        self.assertEqual(report["order"], [4, 1, 3, 2])
        self.assertEqual(report["removed"], [5])
        self.assertEqual(len(report["changes"]), 3)
        self.assertEqual([page["source_page"] for page in report["pages"]], report["order"])
        self.assertTrue(report["pages"][0]["unchanged"])
        self.assertEqual(report["pages"][0]["sha256"], code(self.input_parts[PAGES[3]]))
        self.assertEqual((out / "revised.pptx").read_bytes(), (root / "app/work/revised.pptx").read_bytes())
        self.assertGreater((out / "change_log.md").stat().st_size, 90)
        replay = (out / "reproduce.sh").read_text(encoding="utf8")
        self.assertTrue(replay.startswith("#!"))
        self.assertIn("python3", replay)
        self.assertNotIn(str(root), replay)
        for script in STEPS:
            self.assertIn(script, replay)

    def test_source_change_after_composition_invalidates_all_later_steps(self):
        root = self.branch()
        (root / "input/task.md").write_bytes(b"revised protocol")
        check(root, 4, False)
        check(root, 5, False)

    def test_replaced_sheet_prevents_final_packaging(self):
        root = self.branch()
        check(root, 4)
        work = root / "app/work"
        (work / "overview.png").write_bytes((work / "page-1.png").read_bytes())
        check(root, 5, False)
        self.assertEqual(set(hashes(root / "app/output")), {"result.json"})

    def test_edited_v0_page_is_not_a_valid_reference(self):
        root = self.branch()
        path = root / "app/work/v0/slide4.xml"
        path.write_bytes(path.read_bytes() + b" ")
        check(root, 4, False)

    def test_even_ignorable_whitespace_on_unchanged_page_is_detected(self):
        root = self.branch()
        simulate_producer(root, lambda p: p.update({PAGES[3]: p[PAGES[3]] + b"\n"}))
        check(root, 4, False)

    def test_rejects_changed_field_under_a_new_digest(self):
        root = self.branch()
        simulate_producer(root, lambda p: p.update({PAGES[0]: p[PAGES[0]].replace(b">1</a:t>", b">9</a:t>")}))
        check(root, 4, False)

    def test_rejects_mismatched_east_asian_font(self):
        root = self.branch()
        simulate_producer(root, lambda p: p.update({PAGES[0]: p[PAGES[0]].replace(b"SimSun", b"SimHei")}))
        check(root, 4, False)

    def test_rejects_unrequested_station_reassignment(self):
        root = self.branch()
        simulate_producer(root, lambda p: p.update({PAGES[1]: p[PAGES[1]].replace(b">007<", b">009<")}))
        check(root, 4, False)

    def test_rejects_incorrect_chart_cache_even_if_the_workbook_is_right(self):
        root = self.branch()
        def damage(parts):
            tree = ET.fromstring(parts[CHART])
            tree.find(".//c:ser/c:val//c:pt/c:v", NS).text = "19"
            parts[CHART] = ET.tostring(tree)
        simulate_producer(root, damage)
        check(root, 4, False)

    def test_chart_formula_cannot_point_at_the_wrong_column(self):
        root = self.branch()
        def damage(parts):
            tree = ET.fromstring(parts[CHART])
            tree.find(".//c:ser/c:val//c:f", NS).text = "Sheet1!$C$2:$C$3"
            parts[CHART] = ET.tostring(tree)
        simulate_producer(root, damage)
        result = check(root, 4, False)
        self.assertIn("formula", result["uncertainty"][0])

    def test_duplicate_cache_indices_are_not_a_valid_series(self):
        root = self.branch()
        def damage(parts):
            tree = ET.fromstring(parts[CHART])
            tree.findall(".//c:ser/c:val//c:pt", NS)[1].set("idx", "0")
            parts[CHART] = ET.tostring(tree)
        simulate_producer(root, damage)
        result = check(root, 4, False)
        self.assertIn("point order", result["uncertainty"][0])

    def test_rejects_workbook_drift_even_if_the_chart_cache_is_right(self):
        root = self.branch()
        def damage(parts):
            name = next(n for n in parts if n.endswith(".xlsx"))
            files = unpack(BytesIO(parts[name]))
            sheet = "xl/worksheets/sheet1.xml"
            tree = ET.fromstring(files[sheet])
            tree.find(".//x:c[@r='B2']/x:v", NS).text = "21"
            files[sheet] = ET.tostring(tree)
            parts[name] = package(files)
        simulate_producer(root, damage)
        check(root, 4, False)


class FreshBriefing(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        folder = cleanup.enter_context(hydrology_sandbox())
        self.root = folder

    def test_native_data_notes_no_identifier_no_autoshrink(self):
        root = setup_case(self.root, fresh(), external=True)
        result = advance(root, 5)[-1]
        self.assertEqual(result["page_count"], 3)
        self.assertEqual(result["render_mode"], "wireframe")
        product = root / "app/output/revised.pptx"
        for name, data in unpack(product).items():
            if name.endswith(".xml"):
                tree = ET.fromstring(data)
                self.assertIsNone(tree.find(".//a:normAutofit", NS), name)
                self.assertIsNone(tree.find(".//a:spAutoFit", NS), name)
                self.assertNotIn(KEY, "".join(tree.itertext()))
        deck = Presentation(str(product))
        self.assertEqual(deck.slides[0].notes_slide.notes_text_frame.text, fresh()["pages"][0]["notes"])
        chart = next(shape.chart for shape in deck.slides[1].shapes if shape.has_chart)
        self.assertEqual(list(chart.series[0].values), [-3, 2])
        self.assertFalse(chart.series[0].invert_if_negative)
        table = next(shape.table for shape in deck.slides[2].shapes if shape.has_table)
        self.assertEqual(table.cell(1, 0).text, "007")
        self.assertEqual(table.cell(2, 1).text, "0.0")
        content = load(root / "app/output/content_map.json")
        trace = load(root / "app/output/evidence_map.json")
        self.assertEqual([row["plan_page_index"] for row in trace["pages"]], [0, 1, 2])
        self.assertEqual(trace["pages"][0]["notes"], fresh()["pages"][0]["notes"])
        self.assertEqual(trace["plan_file"], "revision.json")
        self.assertEqual(content["mode"], "new")
        self.assertTrue(all(item["source_page"] is None for item in content["pages"]))

    def test_id_leak_blocked_in_title_notes_and_chart(self):
        for i in range(3):
            plan = fresh()
            if i == 0:
                plan["pages"][0]["title"] += " " + KEY
            elif i == 1:
                plan["pages"][0]["notes"] += " " + KEY
            else:
                plan["pages"][1]["chart"]["series"][0]["name"] = KEY
            with self.subTest(kind=i):
                reject(setup_case(self.root / str(i), plan))

    def test_new_deck_cannot_mix_old_page_ids(self):
        reject(setup_case(self.root, dict(fresh(), order=[1])))

    def test_disallow_ragged_data_cells(self):
        plan = fresh()
        plan["pages"][2]["table"]["body"][1].pop()
        reject(setup_case(self.root, plan))

    def test_unresolved_contract_stays_partial_and_preserves_dynamic_field(self):
        contract = {"required": ["station_briefings"], "properties": {"station_briefings": {"type": "integer"}}}
        root = setup_case(self.root, fresh(), contract=contract)
        advance(root, 4)
        self.assertIsNone(check(root, 5, False)["station_briefings"])
        dump(root / "app/work/field_routes.json", {"station_briefings": "page_count"})
        self.assertEqual(check(root, 5)["station_briefings"], 3)

    def test_rendered_edit_checks_reordered_text_and_table_but_ignores_dynamic_page_number(self):
        root = setup_case(self.root, dict(update(), render="required"))
        advance(root, 3)
        pages = gate(root, 3)["payload"]["pages"]
        self.assertEqual(pages[0]["ink"]["frames_checked"], 0)
        self.assertGreaterEqual(pages[1]["ink"]["frames_checked"], 2)
        self.assertEqual(pages[3]["ink"]["frames_checked"], 1)
        check(root, 4)
        final = check(root, 5)
        self.assertEqual(final["render_checks"][3]["page"], 4)

    def test_auto_previews_disclose_missing_office(self):
        root = setup_case(self.root, dict(fresh(), render="auto"))
        advance(root, 2)
        check(root, 3, options={"PATH": ""})
        record = gate(root, 3)["payload"]
        self.assertEqual(record["mode"], "wireframe")
        self.assertIsNone(record["pdf"])
        self.assertTrue(record["reason"])
        self.assertFalse((root / "app/work/revised.pdf").exists())

    def test_real_render_cannot_be_certified_without_office(self):
        root = setup_case(self.root, dict(fresh(), render="required"))
        advance(root, 2)
        check(root, 3, False, {"PATH": ""})
        check(root, 4, False)

    def test_libreoffice_previews_and_requested_pdf_and_sheet(self):
        required = ["revised.pptx", "overview.png", "revised.pdf"]
        root = setup_case(self.root, dict(fresh(), render="required"),
                          contract={"required_outputs": required})
        result = advance(root, 5)[-1]
        self.assertEqual(result["render_mode"], "libreoffice")
        self.assertTrue(set(required).issubset(result["artifacts"]))
        work, out = root / "app/work", root / "app/output"
        for filename in required:
            self.assertEqual((work / filename).read_bytes(), (out / filename).read_bytes())
        self.assertTrue((out / "revised.pdf").read_bytes().startswith(b"%PDF-"))
        report = gate(root, 3)["payload"]
        self.assertEqual(report["page_count"], 3)
        self.assertEqual(len(report["previews"]), 3)
        for filename in [*report["previews"], report["sheet"]]:
            with Image.open(work / filename) as picture:
                self.assertGreater(picture.width, 400)
                self.assertLess(picture.convert("L").getextrema()[0], 155)


if __name__ == "__main__":
    unittest.main()
