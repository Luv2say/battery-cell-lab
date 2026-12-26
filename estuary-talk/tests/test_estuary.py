import sys; sys.dont_write_bytecode = True
import secrets
import tempfile
from contextlib import ExitStack, contextmanager

import contextlib
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
import xml.etree.ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

try:
    from PIL import Image
    from pptx import Presentation
    from pptx.util import Inches
except ImportError as exc:
    raise RuntimeError("Tests require Pillow and python-pptx") from exc

with contextlib.redirect_stdout(sys.stderr):
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError as exc:
            raise RuntimeError("Checking crop geometry and PDFs requires PyMuPDF") from exc


TOOLS = Path(__file__).resolve().parents[1] / "scripts"
COMMANDS = ("mine_pages", "measure_canvas", "stage_claims", "project_pages", "project_pages")
CASE = "TIDAL-WQ-031"
SCOPE = "Paired river stations reveal spatial differences in water quality."
CHANGE = "The measured COD change was -2 mg/L at Upper and 3 mg/L at Lower."
LEAD = "Dissolved Pb was 2.5 ug/L at Station 007 and 4.0 ug/L at Station 019."
REFERENCE = "An earlier regional baseline reported a COD concentration of 8 mg/L."
ILLUSTRATION = "A schematic shows how runoff enters the estuary."
SOURCE = "# Study\n" + SCOPE + "\f# Results\n" + CHANGE + "\n" + LEAD + "\f# Context\n" + REFERENCE
NS = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "c": "http://schemas.openxmlformats.org/drawingml/2006/chart"}


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def evidence(quote, page, role="measured", source="river.md", protect=()):
    return [{"source": source, "page": page, "quote": quote, "role": role, "protect": list(protect)}]


def storyboard():
    return {
        "product": "seminar.pptx", "render": "wireframe",
        "slides": [
            {"kind": "cover", "claim": "Water quality differs across river stations",
             "points": ["Paired monitoring in the estuary"], "seconds": 25,
             "notes": "Introduce the sampling transect before comparing the sites.",
             "evidence": evidence(SCOPE, 1, "method")},
            {"kind": "chart", "claim": "COD changes in opposite directions by reach",
             "points": ["Upper declines while Lower rises"], "seconds": 45,
             "notes": "Explain why a negative change can occur even when concentrations remain positive.",
             "chart": {"series": "COD", "categories": ["Upper", "Lower"], "values": [-2, 3], "unit": "mg/L"},
             "evidence": evidence(CHANGE, 2)},
            {"kind": "table", "claim": "Dissolved Pb differs between stations",
             "points": ["Compare sites within the same sampling batch"], "seconds": 40,
             "notes": "Explain the filtration step before discussing the station comparison.",
             "table": {"headers": ["Station", "Pb (ug/L)"], "rows": [["007", "2.5"], ["019", "4.0"]]},
             "evidence": evidence(LEAD, 2, protect=["Dissolved"])},
            {"kind": "claim", "claim": "The regional baseline provides context",
             "points": ["Earlier baseline COD was 8 mg/L"], "seconds": 30,
             "notes": "Discuss differences in sampling design before drawing comparisons.",
             "evidence": evidence(REFERENCE, 3, "baseline")}
        ]
    }


def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n").encode())


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(folder):
    return {p.relative_to(folder).as_posix(): sha(p) for p in folder.rglob("*") if p.is_file()}


def build(root, plan=None, external=False, contract=None):
    plan = storyboard() if plan is None else plan
    raw = root / "input"
    (raw / "environment").mkdir(parents=True)
    (raw / "environment/resources.yaml").write_bytes(b"network: false\n")
    (raw / "river.md").write_bytes(SOURCE.encode())
    (raw / "task.md").write_bytes(b"Present paired station measurements and credit the previous baseline.")
    case = {"case_id": CASE, "output_contract": contract if contract is not None else
            {"required": ["basin", "slide_count", "total_seconds"],
             "properties": {"basin": {"const": "T-04"}, "slide_count": {"type": "integer"},
                            "total_seconds": {"type": "integer"}}}}
    if external:
        dump(root / "app/work/talk.json", plan)
    else:
        case["talk"] = plan
    dump(raw / "case.json", case)
    return root


def include_diagram(plan):
    plan["crops"] = [{"id": "flow", "source": "flow.pdf", "page": 2,
                      "box": [36, 54, 252, 162], "dpi": 240}]
    plan["slides"].append({"kind": "figure", "claim": "A schematic traces the runoff pathway",
                           "crop": "flow", "points": ["Runoff enters the estuary"], "seconds": 35,
                           "notes": "Point out where a field survey would be needed to test the pathway.",
                           "evidence": evidence(ILLUSTRATION, 2, "schematic", "flow.pdf")})
    return plan


def write_pdf(root):
    with pymupdf.open() as document:
        document.new_page(width=360, height=270).insert_text((12, 28), "Study site overview")
        page = document.new_page(width=360, height=270)
        page.insert_text((12, 26), ILLUSTRATION, fontsize=10)
        page.draw_rect((50, 65, 106, 145), color=(0, 0.2, 0.5), fill=(0.6, 0.9, 0.8))
        page.draw_line((95, 87), (188, 123), color=(0, 0.3, 0.7), width=5)
        page.draw_circle((204, 122), 18, color=(0, 0.2, 0.4), fill=(0.3, 0.6, 0.9))
        page.insert_text((12, 219), "Caption deliberately outside the crop")
        document.save(str(root / "input/flow.pdf"))


def gate(root, n):
    return read(root / "app/work" / f"gate-{n}.json")


def invoke(root, n, options=None):
    env = dict(os.environ, PYTHONUTF8="1")
    env.update(options or {})
    return subprocess.run([sys.executable, "-B", str(TOOLS / (COMMANDS[n - 1] + ".py")),
                           "--sandbox", str(root), *(["--stage", str(n)] if n >= 4 else [])], cwd=root, env=env, encoding="utf-8",
                          capture_output=True, timeout=120)


def step(root, n, accepted=True, options=None):
    proc = invoke(root, n, options)
    if proc.returncode != (0 if n == 1 or accepted else 2) or "Traceback (" in proc.stderr or "Warning:" in proc.stderr:
        raise AssertionError((COMMANDS[n - 1], proc.returncode, proc.stdout, proc.stderr))
    state = gate(root, n)
    status = read(root / "app/output/result.json")
    if state["passed"] is not accepted or status["status"] != ("completed" if accepted and n == 5 else "partial"):
        raise AssertionError((n, status, state))
    if status["case_id"] != CASE or (not accepted and not status["uncertainty"]):
        raise AssertionError(status)
    return status


def advance(root, limit):
    return [step(root, n) for n in range(1, limit + 1)]


def rejected(root, start=3):
    """The planner or final independent audit can reject an unsupported claim."""
    for n in range(start, 6):
        proc = invoke(root, n)
        if "Traceback (" in proc.stderr or "Warning:" in proc.stderr:
            raise AssertionError(proc.stderr)
        if proc.returncode:
            record = read(root / "app/output/result.json")
            if (gate(root, n)["passed"] or record["status"] != "partial"
                    or not record["uncertainty"] or n == 4):
                raise AssertionError((n, record))
            return
    raise AssertionError("Accepted an unsupported scientific claim")


def repin(root, name):
    """Simulate an erroneous producer with matching file hashes, to exercise the independent reader."""
    work = root / "app/work"
    for i in (3, 4):
        state = gate(root, i)
        state["pins"][name] = sha(work / name)
        if name == "talk.pptx" and "deck_sha256" in state["payload"]:
            state["payload"]["deck_sha256"] = sha(work / name)
            text = json.dumps(state["payload"], separators=(",", ":"), ensure_ascii=False, allow_nan=False)
            state["seal"] = hashlib.sha256(text.encode()).hexdigest()
        state["parent"] = sha(work / f"gate-{i - 1}.json")
        dump(work / f"gate-{i}.json", state)


def alter_part(root, member, before, after):
    path = root / "app/work/talk.pptx"
    with ZipFile(path) as package:
        blobs = {key: package.read(key) for key in package.namelist()}
    if before not in blobs[member]:
        raise AssertionError((member, before))
    blobs[member] = blobs[member].replace(before, after, 1)
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as package:
        for key, data in blobs.items():
            package.writestr(key, data)
    repin(root, "talk.pptx")


class ExtractedEvidence(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        folder = cleanup.enter_context(hydrology_sandbox())
        self.root = folder

    def test_custom_directories_build_and_publish_a_revised_plan(self):
        root = build(self.root)
        raw = root / "input"
        work, output = root / "analysis/plans", root / "delivery/talk"
        paths = ["--input", str(raw), "--work", str(work), "--output", str(output)]
        source = (raw / "case.json").read_bytes()

        def run(name, *args):
            result = subprocess.run([sys.executable, "-B", str(TOOLS / name), *paths, *args],
                                    cwd=root, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        run("mine_pages.py", "--inspect")
        self.assertTrue((work / "estuary_digest.md").is_file())
        self.assertFalse((work / "gate-1.json").exists())
        plan = storyboard()
        plan["product"] = "river-stations.pptx"
        dump(work / "talk.json", plan)
        run("mine_pages.py", "--build")
        receipt = read(output / "result.json")
        self.assertEqual(receipt["status"], "completed")
        self.assertTrue((output / "river-stations.pptx").is_file())
        original_run = read(work / "gate-1.json")["run"]
        plan["product"] = "estuary-revised.pptx"
        dump(work / "talk.json", plan)
        run("project_pages.py", "--stage", "5")
        self.assertNotEqual(read(work / "gate-1.json")["run"], original_run)
        self.assertTrue((output / "estuary-revised.pptx").is_file())
        self.assertFalse((output / "river-stations.pptx").exists())
        self.assertEqual(read(output / "result.json")["status"], "completed")
        self.assertEqual((raw / "case.json").read_bytes(), source)
        self.assertFalse((root / "app").exists())

    def test_cli_help_without_project_data_or_side_effects(self):
        for script in COMMANDS:
            with self.subTest(stage=script):
                proc = subprocess.run([sys.executable, "-B", str(TOOLS / (script + ".py")), "--help"],
                                      cwd=self.root, capture_output=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn(b"--sandbox", proc.stdout)
                self.assertFalse(list(self.root.iterdir()))

    def test_explicit_page_index_and_running_checkpoint(self):
        root = build(self.root)
        status = step(root, 1)
        self.assertEqual(status["sources"], snapshot(root / "input"))
        self.assertEqual(status["basin"], "T-04")
        self.assertEqual(status["documents"]["river.md"]["page_count"], 3)
        index = read(root / "app/work/page_index.json")
        self.assertEqual(index["river.md"][1]["headings"], ["Results"])
        self.assertIn(LEAD, index["river.md"][1]["text"])
        self.assertNotIn("task.md", index)
        self.assertEqual(set(snapshot(root / "app/output")), {"result.json"})

    def test_missing_plan_preserves_searchable_source_index(self):
        root = build(self.root, external=True)
        path = root / "app/work/talk.json"
        path.unlink()
        step(root, 1, False)
        self.assertIn(CHANGE, read(root / "app/work/page_index.json")["river.md"][1]["text"])
        dump(path, storyboard())
        step(root, 2)
        prior = gate(root, 1)
        self.assertEqual(prior["payload"]["plan"]["product"], "seminar.pptx")
        dump(path, dict(storyboard(), product="changed.pptx"))
        step(root, 2)
        refreshed = gate(root, 1)
        self.assertNotEqual(prior["run"], refreshed["run"])
        self.assertEqual(refreshed["payload"]["plan"]["product"], "changed.pptx")
        self.assertEqual(refreshed["pins"]["talk.json"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(gate(root, 2)["parent"], hashlib.sha256((path.parent / "gate-1.json").read_bytes()).hexdigest())

    def test_missing_page_quote_role_or_protection_is_rejected(self):
        for i, change in enumerate([{"page": 1}, {"page": 0}, {"page": True}, {"quote": "Upper was clean."},
                                    {"quote": ""}, {"role": "unknown"}, {"source": "task.md"},
                                    {"protect": ["unfiltered"]}]):
            with self.subTest(modification=change):
                plan = storyboard()
                plan["slides"][1]["evidence"][0].update(change)
                step(build(self.root / str(i), plan), 1, False)

    def test_unanchored_page_is_not_allowed(self):
        plan = storyboard()
        del plan["slides"][2]["evidence"]
        step(build(self.root, plan), 1, False)

    def test_pdf_hyphenation_keeps_raw_page_and_matching_normalized_anchor(self):
        plan = storyboard()
        quote = "The measured COD concentration changed by -2 mg/L at Upper and 3 mg/L at Lower."
        plan["slides"][1]["evidence"] = evidence(quote, 1, source="transect.pdf")
        root = build(self.root, plan)
        with pymupdf.open() as document:
            page = document.new_page(width=490, height=250)
            page.insert_text((22, 44), "Field transect\nThe measured COD concen-\ntration changed by -2 mg/L at Upper\nand 3 mg/L at Lower.")
            document.save(str(root / "input/transect.pdf"))
        result = advance(root, 5)[-1]
        index = read(root / "app/work/page_index.json")["transect.pdf"][0]
        self.assertIn("concen-\ntration", index["text"])
        self.assertIn(quote, index["normalized_text"])
        link = result["pages"][1]["evidence"][0]
        self.assertEqual(link["normalized_quote"], quote)
        self.assertEqual(link["offset"], len("Field transect "))
        self.assertEqual(link["text_view"], "joined")
        self.assertEqual(result["pages"][1]["audit"]["units"], ["mg/L"])

    def test_pdf_ligatures_and_wrapping_do_not_erase_numeric_or_chemical_distinctions(self):
        sys.path.insert(0, str(TOOLS))
        try:
            from mine_pages import passage
        finally:
            sys.path.pop(0)
        body = "The ﬁltration eﬃciency of low-\nﬂow samples was −\n2 mg/L for CO₂.\n"
        expected = "The filtration efficiency of low-flow samples was −2 mg/L for CO₂."
        self.assertEqual(passage(body, expected, True)["normalized_quote"], expected)
        self.assertIsNone(passage(body, expected.replace("−2", "2"), True))
        self.assertIsNone(passage(body, expected.replace("CO₂", "CO2"), True))
        self.assertIsNone(passage("low-flow", "lowflow", True))
        mixed = passage("low-\nﬂow concen-\ntration", "low-flow concentration", True)
        self.assertEqual(mixed["source_excerpt"], "low-flow concen-tration")
        self.assertEqual(mixed["text_view"], "mixed")
        self.assertIsNone(passage("concen-\ntration", "concentration", False))
        self.assertIsNotNone(passage("Sedi\u00ad\nment in the 河\n口", "Sediment in the 河口", True))

    def test_product_path_cannot_escape_the_output_area(self):
        plan = dict(storyboard(), product="../misplaced.pptx")
        step(build(self.root, plan), 1, False)

    def test_unrelated_material_cannot_be_substituted_for_the_crop(self):
        plan = include_diagram(storyboard())
        plan["slides"][-1]["evidence"] = evidence(SCOPE, 1, "method")
        root = build(self.root, plan)
        write_pdf(root)
        step(root, 1, False)

    def test_valid_pdf_clip_has_physical_resolution_and_visible_marks(self):
        root = build(self.root, include_diagram(storyboard()))
        write_pdf(root)
        step(root, 1)
        metadata = gate(root, 1)["payload"]["crops"]["flow"]
        path = root / "app/work/crop-1.png"
        self.assertEqual(metadata["sha256"], sha(path))
        self.assertEqual(metadata["page"], 2)
        with Image.open(path) as image:
            self.assertEqual(image.size, (720, 360))
            self.assertAlmostEqual(image.info["dpi"][0], 240, delta=0.2)
            self.assertLess(image.convert("L").getextrema()[0], 150)
        blocks = read(root / "app/work/page_index.json")["flow.pdf"][1]["blocks"]
        self.assertTrue(any(ILLUSTRATION in row["text"] for row in blocks))
        path.write_bytes(b"other-figure")
        step(root, 2, False)

    def test_rotated_crop_uses_display_coordinates_and_pixels(self):
        plan = include_diagram(storyboard())
        plan["crops"][0]["box"] = [108, 36, 216, 252]
        root = build(self.root, plan)
        write_pdf(root)
        path = root / "input/flow.pdf"
        with pymupdf.open(str(path)) as doc:
            doc[1].set_rotation(90)
            data = doc.tobytes()
        path.write_bytes(data)
        record = step(root, 1)
        crop = record["crops"]["flow"]
        self.assertEqual((crop["width"], crop["height"]), (360, 720))
        meta = read(root / "app/work/page_index.json")["flow.pdf"][1]
        self.assertEqual(meta["rotation"], 90)
        self.assertGreater(meta["blocks"][0]["box"][0], 230)
        with Image.open(root / "app/work/crop-1.png") as img:
            self.assertLess(img.convert("L").getextrema()[0], 128)

    def test_only_same_column_caption_can_shorten_crop(self):
        plan = include_diagram(storyboard())
        plan["crops"][0].update(box=[6, 50, 238, 256], caption="Caption deliberately")
        root = build(self.root, plan)
        write_pdf(root)
        crop = step(root, 1)["crops"]["flow"]
        self.assertEqual(crop["effective_box"][3], crop["caption_box"][1])
        self.assertLess(crop["effective_box"][3], 219)
        plan["crops"][0]["box"] = [238, 50, 355, 256]
        case = read(root / "input/case.json")
        case["talk"] = plan
        dump(root / "input/case.json", case)
        self.assertIn("same-column", str(step(root, 1, False)["uncertainty"]))

    def test_bad_crop_resolution_bounds_and_blank_region(self):
        for i, change in enumerate([{"dpi": 219}, {"box": [-5, 3, 23, 100]}, {"box": [20, 26, 12, 120]},
                                    {"page": 0}, {"box": [255, 89, 300, 160]}]):
            with self.subTest(change=change):
                plan = include_diagram(storyboard())
                plan["crops"][0].update(change)
                root = build(self.root / str(i), plan)
                write_pdf(root)
                step(root, 1, False)

    def test_skip_to_publication_is_blocked(self):
        root = build(self.root)
        step(root, 1)
        step(root, 5, False)
        self.assertEqual(set(snapshot(root / "app/output")), {"result.json"})


class PreparedDeck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        folder = cleanup.enter_context(hydrology_sandbox())
        cls.area = folder
        cls.seed = build(cls.area / "paper", include_diagram(storyboard()))
        write_pdf(cls.seed)
        cls.original = snapshot(cls.seed / "input")
        advance(cls.seed, 4)

    def clone(self):
        return shutil.copytree(self.seed, self.area / self._testMethodName)

    def test_real_pptx_is_editable_and_negative_bars_retain_ink(self):
        filename = self.seed / "app/work/talk.pptx"
        deck = Presentation(str(filename))
        self.assertEqual(len(deck.slides), 5)
        self.assertNotIn(CASE, " ".join(s.text for s in deck.slides[0].shapes if s.has_text_frame))
        plot = next(shape.chart for shape in deck.slides[1].shapes if shape.has_chart)
        self.assertEqual(tuple(plot.series[0].values), (-2, 3))
        self.assertEqual(plot.value_axis.axis_title.text_frame.text, "mg/L")
        self.assertEqual([item.label for item in plot.plots[0].categories], ["Upper", "Lower"])
        self.assertFalse(plot.series[0].invert_if_negative)
        with ZipFile(filename) as archive:
            chart = ET.fromstring(archive.read("ppt/charts/chart1.xml"))
            flag = chart.find(".//c:barChart/c:ser/c:invertIfNegative", NS)
            self.assertIsNotNone(flag)
            self.assertIn(flag.get("val"), ("0", "false"))
            book = next(p for p in archive.namelist() if p.endswith(".xlsx"))
            with ZipFile(BytesIO(archive.read(book))) as workbook:
                xml = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
                self.assertEqual(xml.find(".//{*}c[@r='B2']/{*}v").text, "-2")
                self.assertEqual(xml.find(".//{*}c[@r='B3']/{*}v").text, "3")

    def test_native_table_retains_station_and_reported_precision(self):
        deck = Presentation(str(self.seed / "app/work/talk.pptx"))
        table = next(s.table for s in deck.slides[2].shapes if s.has_table)
        self.assertEqual([[cell.text for cell in row.cells] for row in table.rows],
                         [["Station", "Pb (ug/L)"], ["007", "2.5"], ["019", "4.0"]])

    def test_figure_uses_the_registered_crop_without_distortion(self):
        work = self.seed / "app/work"
        deck = Presentation(str(work / "talk.pptx"))
        picture = next(s for s in deck.slides[4].shapes if s.name == "Figure")
        self.assertEqual(picture.image.blob, (work / "crop-1.png").read_bytes())
        self.assertAlmostEqual(picture.width / picture.height, 2.0, places=5)

    def test_notes_are_embedded_and_exported_with_pacing(self):
        work = self.seed / "app/work"
        deck = Presentation(str(work / "talk.pptx"))
        digest = (work / "speaker_notes.md").read_text(encoding="utf-8")
        expected = include_diagram(storyboard())["slides"]
        for i, (slide, plan) in enumerate(zip(deck.slides, expected), 1):
            speech = slide.notes_slide.notes_text_frame.text
            self.assertEqual(speech, plan["notes"])
            self.assertNotIn(speech, plan["points"])
            self.assertEqual(digest.count(speech), 1)
            self.assertIn(f"Slide {i} · {plan['seconds']} s", digest)

    def test_wireframe_previews_follow_actual_slide_count(self):
        data = gate(self.seed, 4)["payload"]
        self.assertEqual(data["mode"], "wireframe")
        self.assertTrue(data["reason"])
        self.assertIsNone(data["pdf"])
        self.assertEqual(len(data["previews"]), 5)
        for file in data["previews"]:
            with Image.open(self.seed / "app/work" / file) as image:
                self.assertGreater(image.width, 600)
                self.assertLess(image.convert("L").getextrema()[0], 120)
        self.assertFalse((self.seed / "app/work/talk.pdf").exists())

    def test_finish_binds_anchors_pacing_and_dynamic_output_fields(self):
        root = self.clone()
        result = step(root, 5)
        self.assertEqual(result["render_mode"], "wireframe")
        self.assertEqual(result["case_id"], CASE)
        self.assertEqual(result["basin"], "T-04")
        self.assertEqual(result["slide_count"], 5)
        self.assertEqual(result["total_seconds"], 175)
        self.assertEqual(result["duration_seconds"], 175)
        self.assertEqual(result["page_count"], 5)
        self.assertEqual([p["seconds"] for p in result["pages"]], [25, 45, 40, 30, 35])
        self.assertEqual([p["evidence"][0]["page"] for p in result["pages"]], [1, 2, 2, 3, 2])
        self.assertEqual(result["pages"][-1]["evidence"][0]["source"], "flow.pdf")
        self.assertEqual(snapshot(root / "input"), self.original)
        self.assertEqual(result["sources"], self.original)
        self.assertEqual(set(snapshot(root / "app/output")), {
            "seminar.pptx", "speaker_notes.md", "result.json", "report.md",
            "details.csv", "exclusions.json", "reproduce.py", "evidence_map.json"})
        self.assertEqual(sha(root / "app/output/seminar.pptx"), sha(root / "app/work/talk.pptx"))

    def test_evidence_map_binds_the_exported_deck_notes_crops_and_sources(self):
        root = self.clone()
        result = step(root, 5)
        out = root / "app/output"
        manifest = read(out / "evidence_map.json")
        self.assertEqual(manifest["case_id"], CASE)
        self.assertEqual(manifest["pages"], result["pages"])
        self.assertEqual(manifest["contrast"], result["contrast"])
        self.assertEqual(manifest["duration_seconds"], 175)
        for role in ("speaker_notes", "deck"):
            self.assertEqual(manifest[role + "_sha256"], sha(out / manifest[role]))
        for source, record in manifest["documents"].items():
            self.assertEqual(record["sha256"], self.original[source])
        self.assertEqual(manifest["pages"][4]["crop"]["sha256"], sha(root / "app/work/crop-1.png"))
        self.assertEqual(result["published_sha256"]["evidence_map.json"], sha(out / "evidence_map.json"))

    def test_default_replay_restores_external_plan_and_rejects_a_changed_paper(self):
        root = build(self.area / self._testMethodName, external=True)
        result = advance(root, 5)[-1]
        out = root / "app/output"
        target = root / "fresh"
        shutil.copytree(root / "input", target / "input")
        command = [sys.executable, "-B", str(out / "reproduce.py"), "--sandbox", str(target)]
        proc = subprocess.run(command, cwd=target, capture_output=True, timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        repeated = target / "app/output"
        self.assertEqual(read(repeated / "result.json")["status"], "completed")
        self.assertEqual(read(repeated / "evidence_map.json")["pages"], result["pages"])
        self.assertEqual(sha(out / "speaker_notes.md"), sha(repeated / "speaker_notes.md"))
        self.assertEqual(sha(root / "app/work/talk.json"), sha(target / "app/work/talk.json"))
        (target / "input/river.md").write_bytes(b"New sampler readings")
        self.assertNotEqual(subprocess.run(command, cwd=target, capture_output=True, timeout=30).returncode, 0)

    def test_explicit_allowed_files_can_limit_the_evidence_bundle(self):
        keep = ["seminar.pptx", "evidence_map.json", "result.json"]
        root = build(self.area / self._testMethodName, contract={"allowed_files": keep, "required_files": keep})
        result = advance(root, 5)[-1]
        self.assertEqual(set(snapshot(root / "app/output")), set(keep))
        self.assertTrue(result["all_present"])
        self.assertEqual(read(root / "app/output/evidence_map.json")["page_count"], 4)

    def test_source_drift_after_preview(self):
        root = self.clone()
        (root / "input/river.md").write_bytes(SOURCE.replace("3 mg/L", "30 mg/L").encode())
        step(root, 5, False)
        self.assertFalse((root / "app/output/seminar.pptx").exists())

    def test_newer_gate_invalidates_existing_preview(self):
        root = self.clone()
        step(root, 3)
        step(root, 5, False)

    def test_edited_preview_is_not_silently_used(self):
        root = self.clone()
        path = root / "app/work/page-1.png"
        path.write_bytes((root / "app/work/page-2.png").read_bytes())
        step(root, 5, False)

    def test_replaced_preview_with_rebound_digest_cannot_certify_a_station_plot(self):
        root = self.clone()
        work = root / "app/work"
        (work / "page-2.png").write_bytes((work / "page-3.png").read_bytes())
        state = gate(root, 4)
        state["pins"]["page-2.png"] = sha(work / "page-2.png")
        dump(work / "gate-4.json", state)
        result = step(root, 5, False)
        self.assertIn("Wireframe", str(result["uncertainty"]))

    def test_negative_chart_cache_cannot_be_reversed(self):
        root = self.clone()
        alter_part(root, "ppt/charts/chart1.xml", b"<c:v>-2</c:v>", b"<c:v>2</c:v>")
        step(root, 5, False)

    def test_an_edited_embedded_workbook_cannot_hide_behind_a_correct_cache(self):
        root = self.clone()
        with ZipFile(root / "app/work/talk.pptx") as deck:
            filename = next(name for name in deck.namelist() if name.endswith(".xlsx"))
            original = deck.read(filename)
        edited = BytesIO()
        with ZipFile(BytesIO(original)) as source, ZipFile(edited, "w", compression=ZIP_DEFLATED) as target:
            for name in source.namelist():
                data = source.read(name)
                if name == "xl/worksheets/sheet1.xml":
                    self.assertIn(b"<v>-2</v>", data)
                    data = data.replace(b"<v>-2</v>", b"<v>-20</v>")
                target.writestr(name, data)
        alter_part(root, filename, original, edited.getvalue())
        step(root, 5, False)

    def test_negative_bars_cannot_switch_to_inverted_colour(self):
        root = self.clone()
        alter_part(root, "ppt/charts/chart1.xml", b'invertIfNegative val="0"', b'invertIfNegative val="1"')
        step(root, 5, False)

    def test_chart_axis_cannot_switch_mass_units(self):
        root = self.clone()
        alter_part(root, "ppt/charts/chart1.xml", b">mg/L<", b">ug/L<")
        step(root, 5, False)

    def test_measured_table_cannot_change_a_row(self):
        root = self.clone()
        alter_part(root, "ppt/slides/slide3.xml", b">2.5<", b">25<")
        step(root, 5, False)

    def test_notes_cannot_gain_an_unverified_measurement(self):
        root = self.clone()
        alter_part(root, "ppt/notesSlides/notesSlide2.xml", b"concentrations remain positive.",
                   b"concentrations remain above 99 mg/L.")
        step(root, 5, False)

    def test_exported_notes_must_match_the_actual_deck(self):
        root = self.clone()
        path = root / "app/work/speaker_notes.md"
        path.write_bytes(path.read_bytes().replace(b"filtration", b"dilution"))
        repin(root, path.name)
        step(root, 5, False)


class Guardrails(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        folder = cleanup.enter_context(hydrology_sandbox())
        self.root = folder

    def reject_plan(self, plan):
        root = build(self.root, plan)
        advance(root, 2)
        step(root, 3, False)

    def test_cover_cannot_be_used_to_expose_case_identifiers(self):
        plan = storyboard()
        plan["slides"][0]["points"] = [CASE]
        self.reject_plan(plan)

    def test_multiple_sentences_do_not_fit_a_single_claim(self):
        plan = storyboard()
        plan["slides"][1]["claim"] = "COD rises downstream. Lead also varies by season."
        self.reject_plan(plan)

    def test_source_paragraph_cannot_be_pasted_as_a_point(self):
        plan = storyboard()
        plan["slides"][1]["points"] = [CHANGE + " " + LEAD]
        self.reject_plan(plan)

    def test_repeated_bullets_are_not_speaker_notes(self):
        plan = storyboard()
        plan["slides"][1]["notes"] = plan["slides"][1]["points"][0]
        self.reject_plan(plan)

    def test_zero_seconds_is_not_a_valid_pacing_plan(self):
        plan = storyboard()
        plan["slides"][1]["seconds"] = 0
        self.reject_plan(plan)

    def test_chart_length_mismatch_is_blocked(self):
        plan = storyboard()
        plan["slides"][1]["chart"]["values"] = [3]
        self.reject_plan(plan)

    def test_cannot_relabel_trace_metal_data_as_milligrams(self):
        plan = storyboard()
        plan["slides"][2]["table"]["headers"][1] = "Pb (mg/L)"
        advance(build(self.root, plan), 2)
        rejected(self.root)

    def test_unit_absent_from_chart_evidence_fails(self):
        plan = storyboard()
        plan["slides"][1]["chart"]["unit"] = "ug/L"
        advance(build(self.root, plan), 2)
        rejected(self.root)

    def test_chart_values_are_checked_against_source(self):
        plan = storyboard()
        plan["slides"][1]["chart"]["values"] = [-2, 300]
        advance(build(self.root, plan), 2)
        rejected(self.root)

    def test_protected_dissolved_fraction_cannot_be_dropped(self):
        plan = storyboard()
        plan["slides"][2]["claim"] = "Pb differs between stations"
        advance(build(self.root, plan), 2)
        rejected(self.root)

    def test_previous_baseline_is_not_an_original_finding(self):
        plan = storyboard()
        plan["slides"][3].update(claim="We measured river COD in this study",
                                 points=["Our new result is 8 mg/L"])
        advance(build(self.root, plan), 2)
        rejected(self.root)

    def test_schematic_cannot_be_described_as_observed_flow(self):
        plan = include_diagram(storyboard())
        plan["slides"][-1].update(claim="We measured the runoff pathway", points=["Observed flow"])
        root = build(self.root, plan)
        write_pdf(root)
        advance(root, 2)
        rejected(root)

    def test_out_of_quote_quantity_in_notes(self):
        plan = storyboard()
        plan["slides"][1]["notes"] = "Point out that the observed COD was 41 mg/L in the inlet."
        advance(build(self.root, plan), 2)
        rejected(self.root)

    def test_dynamic_required_field_blocks_unverifiable_release(self):
        root = build(self.root, external=True, contract={"required": ["talk_length"]})
        advance(root, 4)
        self.assertIsNone(step(root, 5, False)["talk_length"])
        dump(root / "app/work/field_routes.json", {"talk_length": "duration_seconds"})
        self.assertEqual(step(root, 5)["talk_length"], 140)

    def test_auto_fallback_when_office_is_not_available(self):
        root = build(self.root, dict(storyboard(), render="auto"))
        advance(root, 3)
        step(root, 4, options={"PATH": ""})
        report = gate(root, 4)["payload"]
        self.assertEqual(report["mode"], "wireframe")
        self.assertIn("LibreOffice", report["reason"])
        self.assertIsNone(report["pdf"])

    def test_mandatory_real_render_cannot_fall_back_to_wireframes(self):
        root = build(self.root, dict(storyboard(), render="required"))
        advance(root, 3)
        step(root, 4, False, options={"PATH": ""})
        step(root, 5, False)

    def test_template_dimensions_and_master_clearance(self):
        root = build(self.root, dict(storyboard(), template="water.pptx"))
        deck = Presentation()
        deck.slide_width, deck.slide_height = Inches(12), Inches(8)
        old = deck.slides.add_slide(deck.slide_layouts[6])
        old.shapes.add_textbox(1, 1, Inches(3), Inches(1)).text = "Obsolete template data"
        stripe = old.shapes.add_textbox(0, 0, deck.slide_width, Inches(1))
        stripe.name = "Monitoring header"
        stripe.text = "River laboratory"
        stripe.element.find(".//{*}cNvPr").set("id", "621")
        deck.slide_master.shapes._spTree.append(stripe.element)
        deck.save(str(root / "input/water.pptx"))
        advance(root, 3)
        with ZipFile(root / "input/water.pptx") as src, ZipFile(root / "app/work/talk.pptx") as out:
            for part in src.namelist():
                if part.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")):
                    self.assertEqual(src.read(part), out.read(part))
            for part in out.namelist():
                if part.startswith("ppt/slides/") and part.endswith(".xml"):
                    self.assertNotIn(b"normAutofit", out.read(part))
                    self.assertNotIn(b"spAutoFit", out.read(part))
        step(root, 4)
        self.assertTrue(step(root, 5)["protected"])
        profile = gate(root, 2)["payload"]
        self.assertEqual((profile["width"], profile["height"]), (Inches(12), Inches(8)))
        self.assertGreaterEqual(profile["safe"][1], Inches(1))
        self.assertGreaterEqual(profile["layout_count"], 1)
        delivered = Presentation(str(root / "app/work/talk.pptx"))
        self.assertEqual(len(delivered.slides), 4)
        for page in delivered.slides:
            for shape in page.shapes:
                self.assertGreaterEqual(shape.top, Inches(1))
                if shape.has_text_frame:
                    self.assertNotIn("Obsolete template data", shape.text)

    def test_real_office_renders_a_pdf_and_nonempty_page_previews(self):
        requested = ["seminar.pptx", "speaker_notes.md", "seminar.pdf", "evidence.json", "page-1.png"]
        root = build(self.root, dict(storyboard(), render="required"), contract={"required_outputs": requested})
        advance(root, 4)
        work = root / "app/work"
        report = gate(root, 4)["payload"]
        self.assertEqual(report["mode"], "libreoffice")
        self.assertEqual(len(report["previews"]), 4)
        with pymupdf.open(str(work / report["pdf"])) as output:
            self.assertEqual(len(output), 4)
            self.assertNotIn(CASE, output[0].get_text())
            self.assertIn("COD", output[1].get_text())
            self.assertIn("007", output[2].get_text())
        for filename in report["previews"]:
            with Image.open(work / filename) as preview:
                self.assertEqual(preview.format, "PNG")
                self.assertGreater(preview.width, 700)
                self.assertGreater(preview.convert("L").getextrema()[1] - preview.convert("L").getextrema()[0], 50)
        result = step(root, 5)
        output = root / "app/output"
        self.assertEqual(result["render_mode"], "libreoffice")
        self.assertEqual(set(result["artifacts"]), set(requested) | {
            "report.md", "details.csv", "exclusions.json", "reproduce.py", "evidence_map.json"})
        self.assertEqual(sha(output / "seminar.pdf"), sha(work / report["pdf"]))
        self.assertEqual(sha(output / "page-1.png"), sha(work / "page-1.png"))
        self.assertEqual(read(output / "evidence.json")["pages"], result["pages"])

    def test_inherited_cover_header_cannot_leak_the_case_id(self):
        root = build(self.root, dict(storyboard(), template="cover.pptx"))
        deck = Presentation()
        old = deck.slides.add_slide(deck.slide_layouts[6])
        banner = old.shapes.add_textbox(0, 0, deck.slide_width, Inches(0.6))
        banner.text = "Monitoring run " + CASE
        banner.element.find(".//{*}cNvPr").set("id", "813")
        deck.slide_master.shapes._spTree.append(banner.element)
        deck.save(str(root / "input/cover.pptx"))
        advance(root, 4)
        status = step(root, 5, False)
        self.assertIn("master", status["uncertainty"][0])
        self.assertFalse((root / "app/output/seminar.pptx").exists())

    def test_false_method_role_does_not_hide_an_existing_baseline(self):
        plan = storyboard()
        slide = plan["slides"][3]
        slide["evidence"][0]["role"] = "method"
        slide["claim"] = "Our work established COD at 8 mg/L"
        slide["points"] = ["New finding from the current survey"]
        advance(build(self.root, plan), 4)
        status = step(self.root, 5, False)
        self.assertIn("baseline", status["uncertainty"][0])


if __name__ == "__main__":
    unittest.main()
