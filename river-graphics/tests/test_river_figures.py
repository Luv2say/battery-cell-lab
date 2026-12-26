import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import ExitStack, contextmanager

from contextlib import closing
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
from shutil import copytree
import sqlite3
import struct
import subprocess
import unittest
import xml.etree.ElementTree as ET


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
STEPS = ("read_series", "choose_marks", "draw_panels", "test_legibility", "test_legibility")
COLORS = {"#000000", "#e69f00", "#56b4e9", "#009e73", "#f0e442", "#0072b2", "#d55e00", "#cc79a7"}


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def write(path, obj):
    path.write_bytes((json.dumps(obj, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8"))


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def history(folder):
    return {p.relative_to(folder).as_posix(): digest(p) for p in folder.rglob("*") if p.is_file()}


def gate(root, step):
    return read(root / f"app/work/gate-{step}.json")


def execute(root, step, success=True, help_only=False, stdlib_only=False):
    args = [sys.executable, "-B", str(SCRIPTS / (STEPS[step - 1] + ".py")), "--sandbox", str(root), *(["--stage", str(step)] if step >= 4 else [])]
    if stdlib_only:
        args.insert(1, "-S")
    if help_only:
        args.append("--help")
    result = subprocess.run(args, cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=90,
                            env=dict(os.environ, PYTHONUTF8="1", MPLBACKEND="Agg"))
    if result.returncode != (0 if success or step == 1 else 2):
        raise AssertionError((step, result.returncode, result.stdout, result.stderr))
    if help_only:
        return result.stdout
    state = gate(root, step)
    output = read(root / "app/output/result.json")
    if state["passed"] is not success or output["status"] != ("completed" if step == 5 and success else "partial"):
        raise AssertionError((step, state.get("reason"), output))
    return output


def manifest(root, visual):
    raw = root / "input"
    (raw / "environment").mkdir(parents=True, exist_ok=True)
    (raw / "task.md").write_bytes("绘制水文监测图，保留零值，标注精确样本量和误差定义。".encode())
    (raw / "environment/resources.yaml").write_bytes(b"network: false\n")
    write(raw / "case.json", {"case_id": "监测-河道-002", "visual": visual,
                             "output_contract": {"required": ["caption", "n", "campaign_code"],
                                                 "fields": {"campaign_code": {"value": "07-W"}}}})


def tabulate(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        csv.writer(stream, delimiter="\t" if path.suffix == ".tsv" else ",", lineterminator="\n").writerows(rows)


def tributaries(root):
    visual = {"sheet": "river.csv", "structure": "category", "chart": "bar",
              "x": "site", "series": "season", "value": "COD", "unit": "mg/L",
              "title": "Seasonal COD by station", "error_kind": "SD"}
    manifest(root, visual)
    rows = [["site", "season", "COD", "unit", "qc_flag"]]
    for site, season, values in [("001", "Wet", [0, 2, 4]), ("002", "Wet", [2, 2, 6]),
                                 ("001", "Dry", [10, 12]), ("002", "Dry", [3])]:
        rows.extend([[site, season, value, "mg/L", "PASS"] for value in values])
    rows += [["001", "Wet", value, "mg/L", "PASS"] for value in ["ND", "-999.00", "inf", "", "<LOQ", "fault"]]
    rows += [["001", "Wet", 50, "mg/L", "FAIL"], ["002", "Dry", 500, "ug/L", "PASS"]]
    tabulate(root / "input/river.csv", rows)


def svg_groups(path):
    return {element.attrib["id"]: element for element in ET.parse(path).iter() if "id" in element.attrib}


def svg_words(group):
    return " ".join("".join(node.itertext()) for node in group.iter() if node.tag.endswith("}text"))


class FloodSeason(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        temp = cleanup.enter_context(hydrology_sandbox())
        cls.pool = temp
        cls.base = cls.pool / "基准"
        tributaries(cls.base)
        cls.before = history(cls.base / "input")
        cls.records = [execute(cls.base, step) for step in (1, 2, 3)]
        cls.release = copytree(cls.base, cls.pool / "成图")
        cls.records.extend(execute(cls.release, step) for step in (4, 5))
        cls.output = cls.release / "app/output"
        cls.result = cls.records[-1]
        cls.plan = cls.result["plan"]
        cls.cells = {(item["x"], item["series"]): item for item in cls.plan["cells"]}
        cls.ids = svg_groups(cls.output / "figure.svg")

    def branch(self):
        return copytree(self.base, self.pool / self._testMethodName)

    def test_early_checkpoints_contract_and_input_hashes(self):
        self.assertEqual(history(self.release / "input"), self.before)
        for result in self.records:
            self.assertEqual(result["case_id"], "监测-河道-002")
            self.assertEqual(result["campaign_code"], "07-W")
            self.assertEqual(result["sources"], self.before)
        self.assertEqual([r["status"] for r in self.records], ["partial"] * 4 + ["completed"])

    def test_qc_missing_invalid_and_unit_mismatch_do_not_enter_plot(self):
        data = gate(self.base, 1)["payload"]
        self.assertEqual(len(data["records"]), 9)
        self.assertEqual(sorted(e["line"] for e in data["excluded"]), list(range(10, 18)))
        self.assertTrue(all(e["reasons"] for e in data["excluded"]))
        self.assertIn(0, [r["value"] for r in data["records"]])
        self.assertEqual(self.result["n"], 9)

    def test_duplicate_measurements_are_flagged_and_retained(self):
        self.assertTrue(gate(self.base, 1)["payload"]["duplicates"])
        self.assertCountEqual(self.cells["002", "Wet"]["values"], [2, 2, 6])
        self.assertEqual(self.cells["002", "Wet"]["n"], 3)
        self.assertAlmostEqual(self.cells["002", "Wet"]["mean"], 10 / 3)

    def test_station_codes_remain_strings_and_sd_is_sample_based(self):
        self.assertEqual(set(self.plan["levels"]), {"001", "002"})
        self.assertEqual(self.plan["chart"], "bar")
        self.assertEqual(self.cells["001", "Wet"]["mean"], 2)
        self.assertAlmostEqual(self.cells["001", "Wet"]["error"], 2)
        self.assertAlmostEqual(self.cells["001", "Dry"]["error"], math.sqrt(2))

    def test_singleton_has_no_invented_error(self):
        self.assertIsNone(self.cells["002", "Dry"]["error"])
        for index, item in enumerate(self.plan["cells"]):
            self.assertIn(f"cell-{index}", self.ids)
            self.assertEqual(f"error-{index}" in self.ids, item["n"] > 1)

    def test_redundant_non_color_encodings_survive_render(self):
        styles = self.plan["styles"]
        self.assertEqual(len(styles), 2)
        for key in ("marker", "hatch", "color"):
            self.assertEqual(len({item[key] for item in styles}), 2)
        self.assertLessEqual({s["color"].lower() for s in styles}, COLORS)
        root = ET.parse(self.output / "figure.svg")
        self.assertGreaterEqual(len(root.findall(".//{*}pattern")), 2)

    def test_actual_column_paths_share_zero_baseline(self):
        zero = self.ids["zero-line"].find(".//{*}path")
        self.assertIsNotNone(zero)
        axis = [float(x) for x in re.findall(r"-?(?:\d+(?:\.\d+)?|\.\d+)", zero.attrib["d"])]
        self.assertAlmostEqual(axis[1], axis[3], places=4)
        for i in range(len(self.cells)):
            path = self.ids[f"cell-{i}"].find(".//{*}path")
            coords = [float(x) for x in re.findall(r"-?(?:\d+(?:\.\d+)?|\.\d+)", path.attrib["d"])]
            self.assertAlmostEqual(max(coords[1::2]), axis[1], places=4)
            self.assertLess(min(coords[1::2]), axis[1])
        self.assertTrue(self.result["audit"]["baseline_verified"])

    def test_svg_contains_semantic_text_and_real_geometry(self):
        root = ET.parse(self.output / "figure.svg")
        self.assertFalse(root.findall(".//{*}image"))
        self.assertEqual(svg_words(self.ids["chart-title"]).strip(), "Seasonal COD by station")
        self.assertIn("mg/L", svg_words(self.ids["axis-y"]))
        self.assertIn("SD", svg_words(self.ids["error-label"]))
        self.assertIn("N = 9", svg_words(self.ids["sample-count"]))
        self.assertTrue(svg_words(self.ids["axis-x"]).strip())

    def test_png_has_real_physical_resolution(self):
        blob = (self.output / "figure.png").read_bytes()
        self.assertEqual(blob[:8], b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", blob[16:24])
        self.assertGreater(min(width, height), 500)
        start = blob.index(b"pHYs") + 4
        dx, dy, unit = struct.unpack(">IIB", blob[start:start + 9])
        self.assertEqual(unit, 1)
        self.assertGreaterEqual(min(dx, dy) * .0254, 300)
        self.assertGreaterEqual(self.result["audit"]["dpi"], 300)

    def test_published_audit_reports_numeric_text_and_accessibility_checks(self):
        audit = read(self.output / "accessibility.json")
        self.assertEqual(self.result["audit"], audit)
        self.assertEqual(self.plan, read(self.output / "encoding.json"))
        self.assertTrue(audit["passed"] and audit["numeric_verified"] and audit["text_verified"])
        self.assertEqual(audit["cells_checked"], 4)
        for key in ("color_vision", "grayscale"):
            self.assertIsInstance(audit[key], dict)
            self.assertTrue(audit[key])

    def test_caption_is_standalone_and_reports_group_sizes(self):
        self.assertEqual(self.result["caption"], "caption.md")
        text = (self.output / "caption.md").read_text(encoding="utf-8")
        for token in ("COD", "mg/L", "N = 9", "SD", "Wet", "Dry", "001", "002"):
            self.assertIn(token, text)
        for (label, season), item in self.cells.items():
            self.assertIn(f"| {season} | {label} | {item['n']} |", text)
        self.assertIn("Not estimable", text)

    def test_print_pdf_is_vector_and_all_three_formats_have_provenance(self):
        audit = self.result["audit"]
        pdf = (self.output / "figure.pdf").read_bytes()
        self.assertTrue(pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF"))
        self.assertNotIn(b"/Subtype /Image", pdf)
        self.assertIn(b"/FontFile2", pdf)
        self.assertEqual(self.result["pdf"], "figure.pdf")
        for suffix in ("svg", "pdf", "png"):
            name = "figure." + suffix
            self.assertEqual(audit["file_hashes"][name], digest(self.output / name))
        for check in (audit["pdf"], audit["svg_render"]):
            if check["method"] == "render":
                self.assertGreaterEqual(min(check["margins_px"]), 2)
            else:
                self.assertTrue(check["limitation"])
        self.assertGreaterEqual(min(audit["margins_px"]), 2)
        self.assertEqual(audit["typography"]["overlap_pairs"], 0)
        self.assertGreaterEqual(audit["typography"]["labels_checked"], 10)

    def test_bilingual_caption_reconciles_error_bars_and_sample_sizes(self):
        text = (self.output / "caption.md").read_text(encoding="utf-8")
        zh, en = text.split("## English caption")
        for body in (zh, en):
            for token in ("mg/L", "N = 9", "SD"):
                self.assertIn(token, body)
        self.assertIn("one sample standard deviation", en)
        evidence = self.result["audit"]["sample_account"]
        self.assertEqual((evidence["n"], evidence["excluded"]), (9, 8))
        self.assertEqual(sum(g["n"] for g in evidence["groups"]), evidence["n"])
        for group in evidence["groups"]:
            self.assertEqual(group["error"], self.cells[group["x"], group["series"]]["error"])

    def replace_render(self, root, path):
        current = gate(root, 3)
        current["pins"][path.name] = digest(path)
        write(root / "app/work/gate-3.json", current)
        execute(root, 4, success=False)
        return gate(root, 4)["reason"]

    def test_ink_touching_edge_blocks_rehashed_bitmap(self):
        try:
            from PIL import Image
        except ImportError as error:
            self.fail(str(error))
        root = self.branch()
        path = root / "app/work/figure.png"
        with Image.open(path) as image:
            changed = image.convert("RGB")
            dpi = image.info["dpi"]
        changed.putpixel((0, changed.height // 2), (0, 0, 0))
        changed.save(path, dpi=dpi)
        self.assertIn("border", self.replace_render(root, path))

    def test_svg_text_cannot_be_moved_over_title_after_render(self):
        root = self.branch()
        path = root / "app/work/figure.svg"
        svg = ET.parse(path)
        title = svg.find(".//*[@id='chart-title']/{*}text")
        sample = svg.find(".//*[@id='sample-count']/{*}text")
        sample.attrib.update(title.attrib)
        svg.write(path, encoding="utf-8")
        self.assertIn("text geometry", self.replace_render(root, path))

    def test_rehashed_fake_pdf_cannot_be_passed_off_as_print_ready(self):
        root = self.branch()
        path = root / "app/work/figure.pdf"
        path.write_bytes(b"%PDF-1.5\n/Subtype /Image\n%%EOF")
        self.assertIn("PDF", self.replace_render(root, path))

    def test_denied_gate_cannot_be_bypassed(self):
        root = self.branch()
        path = root / "app/work/gate-2.json"
        record = read(path)
        record["passed"] = False
        write(path, record)
        execute(root, 4, success=False)
        execute(root, 5, success=False)
        self.assertFalse((root / "app/output/figure.svg").exists())

    def test_changed_source_blocks_audit(self):
        root = self.branch()
        (root / "input/river.csv").write_bytes(b"site,COD\n001,90\n")
        execute(root, 4, success=False)

    def test_replacing_bitmap_is_detected(self):
        root = self.branch()
        (root / "app/work/figure.png").write_bytes(b"placeholder")
        execute(root, 4, success=False)

    def test_replacing_printed_n_is_detected_even_with_a_fresh_render_hash(self):
        root = self.branch()
        path = root / "app/work/figure.svg"
        original = path.read_bytes()
        updated = original.replace(b"N = 9", b"N = 900")
        self.assertNotEqual(original, updated)
        path.write_bytes(updated)
        current = gate(root, 3)
        current["pins"]["figure.svg"] = digest(path)
        write(root / "app/work/gate-3.json", current)
        execute(root, 4, success=False)

    def test_shifted_zero_reference_cannot_be_approved_by_updating_its_hash(self):
        root = self.branch()
        path = root / "app/work/figure.svg"
        drawing = ET.parse(path)
        baseline = drawing.find(".//*[@id='zero-line']/{*}path")
        self.assertIsNotNone(baseline)
        baseline.set("d", "M 1 1 L 10 1")
        drawing.write(path, encoding="utf-8")
        current = gate(root, 3)
        current["pins"]["figure.svg"] = digest(path)
        write(root / "app/work/gate-3.json", current)
        execute(root, 4, success=False)
        self.assertIn("baseline", gate(root, 4)["reason"])

    def test_wrong_error_endpoints_fail_even_when_rehashed(self):
        root = self.branch()
        path = root / "app/work/figure.svg"
        drawing = ET.parse(path)
        drawing.find(".//*[@id='error-0']/{*}path").set("d", "M 1 1 L 1 2")
        drawing.write(path, encoding="utf-8")
        current = gate(root, 3)
        current["pins"]["figure.svg"] = digest(path)
        write(root / "app/work/gate-3.json", current)
        execute(root, 4, success=False)
        self.assertIn("endpoints", gate(root, 4)["reason"])

    def test_cloned_hatch_is_rejected_even_with_distinct_colors(self):
        root = self.branch()
        path = root / "app/work/figure.svg"
        drawing = ET.parse(path)
        first, second = drawing.findall(".//{*}pattern/{*}path")
        second.set("d", first.get("d"))
        drawing.write(path, encoding="utf-8")
        current = gate(root, 3)
        current["pins"]["figure.svg"] = digest(path)
        write(root / "app/work/gate-3.json", current)
        execute(root, 4, success=False)
        self.assertIn("hatch", gate(root, 4)["reason"])

    def test_legibility_report_must_not_change_before_publication(self):
        root = self.branch()
        execute(root, 4)
        audit = root / "app/work/accessibility.json"
        write(audit, {"passed": True})
        execute(root, 5, success=False)
        self.assertFalse((root / "app/output/caption.md").exists())


class Structures(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        temp = cleanup.enter_context(hydrology_sandbox())
        self.root = temp

    def test_revised_visual_recomputes_station_intervals_but_unchanged_plan_preserves_evidence_checks(self):
        root = self.root.resolve()
        tributaries(root / "survey")
        raw, work, out = root / "survey/input", root / "station review", root / "delivery" / "oxygen demand"
        before = history(raw)

        def invoke(script, *options, expected=0):
            cmd = [sys.executable, "-B", str(SCRIPTS / (script + ".py")), "--input", str(raw),
                   "--work", str(work), "--output", str(out), *options]
            proc = subprocess.run(cmd, cwd=root, capture_output=True, timeout=90,
                                  env=dict(os.environ, PYTHONUTF8="1", MPLBACKEND="Agg"))
            self.assertEqual(proc.returncode, expected, (proc.stdout, proc.stderr))
            self.assertNotIn(b"Traceback", proc.stderr)

        def wet_error():
            cells = read(out / "encoding.json")["cells"]
            return next(row["error"] for row in cells if row["x"] == "001" and row["series"] == "Wet")

        invoke("read_series", "--inspect")
        self.assertIn("river.csv", (work / "river_digest.md").read_text(encoding="utf-8"))
        self.assertFalse(list(work.glob("gate-*.json")))
        self.assertFalse((out / "result.json").exists())
        starter = read(work / "river.starter.json")
        self.assertEqual(starter["error_kind"], "SD")
        external = work / "visual.json"
        write(external, dict(starter, error_kind="SEM", title="Station means with uncertainty"))
        invoke("read_series", "--build")
        first = read(out / "result.json")
        self.assertEqual((first["status"], first["n"]), ("completed", 9))
        self.assertAlmostEqual(wet_error(), 2 / math.sqrt(3))
        self.assertIn("SEM", svg_words(svg_groups(out / "figure.svg")["error-label"]))
        original_run = read(work / "gate-1.json")["run"]

        # One downstream command must refresh the data, error calculation, rendering and audit.
        write(external, dict(starter, error_kind="SD", title="Station variability in COD"))
        invoke("test_legibility", "--stage", "5")
        final = read(out / "result.json")
        self.assertEqual((final["status"], final["n"]), ("completed", 9))
        self.assertTrue(final["audit"]["numeric_verified"])
        self.assertAlmostEqual(wet_error(), 2)
        groups = svg_groups(out / "figure.svg")
        self.assertEqual(svg_words(groups["chart-title"]).strip(), "Station variability in COD")
        self.assertIn("SD", svg_words(groups["error-label"]))
        self.assertNotEqual(read(work / "gate-1.json")["run"], original_run)
        for step in range(1, 6):
            record = read(work / f"gate-{step}.json")
            self.assertTrue(record["passed"])
            self.assertEqual(record["plan_sha256"], digest(external))
            self.assertEqual(record["pins"]["visual.json"], digest(external))

        old_receipt, accepted = digest(work / "gate-1.json"), digest(out / "figure.svg")
        encoding = read(work / "encoding.json")
        encoding["cells"][0]["mean"] = 999
        write(work / "encoding.json", encoding)
        invoke("test_legibility", "--stage", "5", expected=2)
        self.assertFalse(read(work / "gate-5.json")["passed"])
        self.assertEqual(read(out / "result.json")["status"], "partial")
        self.assertEqual(digest(work / "gate-1.json"), old_receipt)
        self.assertEqual(digest(out / "figure.svg"), accepted)
        self.assertEqual(history(raw), before)

    def plan(self, visual, rows, stop=2, fail=False):
        manifest(self.root, visual)
        tabulate(self.root / "input" / visual["sheet"], rows)
        for step in range(1, stop + 1):
            execute(self.root, step, success=not (fail and step == stop))
        return gate(self.root, stop)

    def test_utf16_thousand_rows_group_integer_codes_without_losing_zero(self):
        manifest(self.root, {"sheet": "水位.tsv", "x": "station", "value": "水位", "error_kind": "SD"})
        path = self.root / "input/水位.tsv"
        data = "station\t水位\n" + "".join(f"{i % 3}\t{i}\n" for i in range(1200))
        path.write_bytes(data.encode("utf-16"))
        execute(self.root, 1)
        execute(self.root, 2)
        self.assertEqual(gate(self.root, 1)["payload"]["sheets"]["水位.tsv"]["access"], "utf-16")
        plan = gate(self.root, 2)["payload"]
        self.assertEqual(plan["levels"], ["0", "1", "2"])
        self.assertEqual([c["n"] for c in plan["cells"]], [400, 400, 400])
        self.assertEqual(plan["cells"][0]["values"][0], 0)

    def test_student_interval_is_available_without_site_packages(self):
        spec = {"sheet": "spring.csv", "structure": "distribution", "value": "Fe", "error_kind": "95% CI"}
        self.plan(spec, [["Fe"], [1], [2], [3], [4]], stop=1)
        execute(self.root, 2, stdlib_only=True)
        cell = gate(self.root, 2)["payload"]["cells"][0]
        self.assertAlmostEqual(cell["error"], 3.18244630528 * math.sqrt(5 / 12), places=8)

    def test_time_order_sem_and_missing_dates_are_not_imputed(self):
        spec = {"sheet": "temps.tsv", "structure": "time", "x": "date", "value": "temperature",
                "unit": "K", "chart": "auto", "title": "Stream temperature", "error_kind": "SEM"}
        rows = [["date", "temperature"], ["2025-03-20", "289.1"], ["2025-01-01", "278.2"],
                ["2025-01-01", "280.2"], ["2025-01-02", "281.3"]]
        plan = self.plan(spec, rows, stop=5)["payload"]["plan"]
        self.assertEqual(plan["chart"], "line")
        self.assertEqual(plan["levels"], ["2025-01-01", "2025-01-02", "2025-03-20"])
        jan = next(c for c in plan["cells"] if c["x"] == "2025-01-01")
        self.assertAlmostEqual(jan["error"], 1)
        self.assertEqual(sum(c["n"] for c in plan["cells"]), 4)

    def test_distribution_uses_observations_and_student_interval(self):
        spec = {"sheet": "trace.csv", "structure": "distribution", "value": "Pb", "unit": "ug/L",
                "title": "Lead dispersion", "chart": "auto", "error_kind": "95% CI"}
        plan = self.plan(spec, [["Pb"], [1], [2], [3]], stop=5)["payload"]["plan"]
        self.assertEqual(plan["chart"], "distribution")
        self.assertEqual(plan["cells"][0]["values"], [1, 2, 3])
        self.assertAlmostEqual(plan["cells"][0]["error"], 4.30265272975 / math.sqrt(3), places=7)
        self.assertIn("95% CI", (self.root / "app/output/caption.md").read_text(encoding="utf-8"))

    def test_signed_bars_and_zero_height_are_checked_in_actual_svg(self):
        spec = {"sheet": "winter.csv", "x": "station", "value": "temperature", "unit": "°C",
                "chart": "bar", "structure": "category", "error_kind": "SD"}
        rows = [["station", "temperature"], ["001", -2], ["001", -4], ["002", 0],
                ["003", 4.1], ["003", 4.5], ["003", 5.2]]
        delivery = self.plan(spec, rows, stop=5)["payload"]
        self.assertTrue(delivery["audit"]["baseline_verified"])
        svg = svg_groups(self.root / "app/output/figure.svg")
        zero = float(svg["zero-line"].find(".//{*}path").get("d").split()[2])
        tops = [float(svg[f"estimate-{i}"].find(".//{*}use").get("y")) for i in range(3)]
        self.assertGreater(tops[0], zero)
        self.assertAlmostEqual(tops[1], zero)
        self.assertLess(tops[2], zero)
        caption = (self.root / "app/output/caption.md").read_text(encoding="utf-8")
        self.assertIn("| 4.6 |", caption)

    def test_box_layer_keeps_extreme_readings(self):
        spec = {"sheet": "storm.csv", "value": "COD", "unit": "mg/L", "error_kind": "SEM"}
        result = self.plan(spec, [["COD"], [1], [2], [3], [4], [5], [98]], stop=5)["payload"]
        self.assertEqual(result["plan"]["chart"], "distribution")
        svg = svg_groups(self.root / "app/output/figure.svg")
        self.assertIn("box-0", svg)
        self.assertEqual(len(svg["observations-0"].findall(".//{*}use")), 6)
        self.assertEqual(result["n"], 6)
        work = self.root / "app/work"
        path = work / "figure.svg"
        drawing = ET.parse(path)
        drawing.find(".//*[@id='box-0']/{*}path").set("d", "M 130 125 L 185 125 L 185 175 L 130 175 z")
        drawing.write(path, encoding="utf-8")
        record = gate(self.root, 3)
        record["pins"]["figure.svg"] = digest(path)
        write(work / "gate-3.json", record)
        execute(self.root, 4, success=False)
        self.assertIn("quartiles", gate(self.root, 4)["reason"])

    def test_sqlite_scatter_uses_numeric_order_and_does_not_modify_database(self):
        spec = {"sheet": "监测 #1.db::铅 复核", "structure": "continuous", "x": "depth", "value": "Pb",
                "unit": "ug/L", "title": "Lead versus depth", "chart": "auto", "error_kind": "SD"}
        manifest(self.root, spec)
        raw = self.root / "input"
        with closing(sqlite3.connect(raw / "监测 #1.db")) as db:
            db.execute('CREATE TABLE "铅 复核" (depth INTEGER, Pb TEXT, unit TEXT)')
            db.executemany('INSERT INTO "铅 复核" VALUES (?,?,?)',
                           [(10, "8", "ug/L"), (2, "5", "ug/L"), (1, "3", "ug/L"), (3, None, "ug/L")])
            db.commit()
        before = history(raw)
        for step in range(1, 6):
            result = execute(self.root, step)
        self.assertEqual(result["plan"]["chart"], "scatter")
        self.assertEqual(list(map(float, result["plan"]["levels"])), [1.0, 2.0, 10.0])
        self.assertEqual(result["n"], 3)
        self.assertEqual(before, history(raw))

    def test_category_defaults_to_point_comparison(self):
        spec = {"sheet": "cod.csv", "structure": "category", "value": "COD", "x": "site",
                "unit": "mg/L", "chart": "auto", "error_kind": "SD", "title": "Station measurements"}
        plan = self.plan(spec, [["site", "COD"], ["001", 1], ["002", 4], ["001", 3]], stop=5)["payload"]["plan"]
        self.assertEqual(plan["chart"], "points")
        self.assertTrue(plan["rationale"])
        self.assertTrue(plan["rejected"])

    def test_forbidden_charts_are_rejected_before_rendering(self):
        for structure, chart in [("category", "pie"), ("time", "bar"), ("distribution", "bar")]:
            with self.subTest(chart=chart, structure=structure):
                spec = {"sheet": "cup.csv", "structure": structure, "x": "day", "value": "Cu",
                        "chart": chart, "unit": "ug/L", "error_kind": "SD", "title": "Reservoir copper"}
                labels = ["2026-07-01", "2026-07-03"] if structure == "time" else ["East", "West"]
                state = self.plan(spec, [["day", "Cu"], [labels[0], 1], [labels[1], 2]], fail=True)
                self.assertTrue(state["reason"])
                self.assertFalse((self.root / "app/work/figure.svg").exists())

    def test_automatic_classification_preserves_integer_station_codes(self):
        spec = {"sheet": "stations.csv", "x": "station", "value": "Pb", "unit": "ug/L", "error_kind": "SD"}
        state = self.plan(spec, [["station", "Pb"], ["001", 0], ["020", 3], ["010", 1]])
        self.assertEqual(state["payload"]["structure"], "category")
        self.assertEqual(state["payload"]["levels"], ["001", "020", "010"])

    def test_measured_values_not_padded_to_the_full_grid(self):
        spec = {"sheet": "times.csv", "structure": "time", "x": "date", "series": "region", "value": "Cu",
                "unit": "ug/L", "error_kind": "SEM", "chart": "auto"}
        plan = self.plan(spec, [["date", "region", "Cu"], ["2026-03-01", "A", 1],
                                ["2026-03-01", "B", 5], ["2026-03-03", "B", 6]])["payload"]
        self.assertEqual(len(plan["cells"]), 3)
        self.assertNotIn(("2026-03-03", "A"), [(c["x"], c["series"]) for c in plan["cells"]])

    def test_unsupported_error_bars_do_not_fall_back_to_sd(self):
        spec = {"sheet": "region.csv", "structure": "category", "x": "site", "value": "COD",
                "unit": "mg/L", "error_kind": "range"}
        self.plan(spec, [["site", "COD"], ["A", 1], ["A", 3]], fail=True)

    def test_nine_series_cannot_silently_recycle_okabe_ito(self):
        spec = {"sheet": "basins.csv", "structure": "category", "x": "period", "value": "COD",
                "series": "basin", "unit": "mg/L", "error_kind": "SEM"}
        rows = [["period", "basin", "COD"]] + [["Wet", "B" + str(i), i] for i in range(9)]
        self.plan(spec, rows, fail=True)

    def test_empty_valid_subset_never_becomes_a_zero_chart(self):
        spec = {"sheet": "pb.csv", "structure": "distribution", "value": "Pb", "unit": "ug/L",
                "title": "Detection limits", "error_kind": "SD", "chart": "auto"}
        self.plan(spec, [["Pb"], ["ND"], ["<LOD"], ["-999"]], stop=1, fail=True)
        self.assertFalse((self.root / "app/output/figure.svg").exists())

    def test_help_and_discovery_do_not_require_a_case(self):
        for step in range(1, 6):
            with self.subTest(step=step):
                self.assertIn("--sandbox", execute(self.root, step, help_only=True))
        self.assertFalse(list(self.root.iterdir()))

    def test_caption_cannot_run_without_audit(self):
        tributaries(self.root)
        execute(self.root, 5, success=False)
        self.assertFalse((self.root / "app/output/caption.md").exists())
