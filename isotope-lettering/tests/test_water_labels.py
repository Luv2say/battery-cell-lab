import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout

from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
from shutil import copytree
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = ImageDraw = None


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
STAGES = ("survey_art", "lock_phrases", "place_type", "readback_labels", "readback_labels")
EVIDENCE = {"labels_check.json"}
CASE_ID = "estuary-algae-014"
SOURCE = """<svg xmlns="http://www.w3.org/2000/svg" width="800" height="420" viewBox="0 0 800 420">
  <rect width="800" height="420" fill="#ffffff"/>
  <text id="title" x="40" y="60" font-size="22">Relatve CO₂ uptake</text>
  <text id="metal" x="40" y="141" font-size="20">Dissolved α-Cu</text>
  <path id="axis" d="M 40 200 V 370 H 755" stroke="#202020" fill="none" stroke-width="3"/>
  <polyline id="record" points="40,280 220,300 380,205 540,268 755,230"
    fill="none" stroke="#316999" stroke-width="4"/>
  <text id="station" x="310" y="404" font-size="18">River station 007</text>
</svg>
"""


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def edition():
    return {"source": "map.svg", "product": "fixed.svg", "labels": [
        {"id": "title", "before": "Relatve CO₂ uptake", "after": "Relative CO₂ uptake",
         "protect": ["CO₂"], "box": [26, 20, 680, 100], "size": 22},
        {"id": "metal", "before": "Dissolved α-Cu", "after": "Dissolved α-Cu (ug/L)",
         "box": [26, 112, 680, 170], "size": 20}
    ]}


def write_json(path, obj):
    path.write_bytes((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))


def read_json(path):
    return json.loads(path.read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(folder):
    return {p.relative_to(folder).as_posix(): digest(p) for p in folder.rglob("*") if p.is_file()}


def prepare(root, spec, source=SOURCE, outputs=None, task="请修正图中的两处英文标注，保留原图语言。"):
    raw = root / "input"
    (raw / "environment").mkdir(parents=True)
    (raw / "environment/resources.yaml").write_bytes(b"network: false\n")
    (raw / "task.md").write_bytes(task.encode("utf-8"))
    if source is not None:
        (raw / "map.svg").write_bytes(source.encode("utf-8"))
    contract = {"required": ["basin"], "fields": {"basin": {"value": "04-C"}}}
    if outputs is not None:
        contract["required_outputs"] = outputs
    write_json(raw / "case.json", {"case_id": CASE_ID, "lettering": spec, "output_contract": contract})
    return root


def state(root, n):
    return read_json(root / "app/work" / f"gate-{n}.json")


def exercise_cli(root, script, *arguments, text=False):
    """Run the actual __main__ parser and stage with an isolated argv, cwd and streams."""
    entry = SCRIPTS / (script + ".py")
    args = [str(entry), *arguments]
    stdout, stderr = io.StringIO(), io.StringIO()
    code = 0
    with ExitStack() as stack:
        stack.callback(os.chdir, Path.cwd())
        os.chdir(root)
        stack.enter_context(patch.object(sys, "path", [str(SCRIPTS), *sys.path]))
        stack.enter_context(patch.object(sys, "argv", args))
        stack.enter_context(redirect_stdout(stdout))
        stack.enter_context(redirect_stderr(stderr))
        try:
            runpy.run_path(str(entry), run_name="__main__")
        except SystemExit as exc:
            code = exc.code or 0
            if not isinstance(code, int):
                print(code, file=stderr)
                code = 1
    out, err = stdout.getvalue(), stderr.getvalue()
    return subprocess.CompletedProcess(args, code, out if text else out.encode(), err if text else err.encode())


def command(root, n, help_only=False):
    args = [sys.executable, "-B", str(SCRIPTS / (STAGES[n - 1] + ".py"))]
    args.extend(["--help"] if help_only else ["--sandbox", str(root), *(["--stage", str(n)] if n >= 4 else [])])
    if not help_only:
        return exercise_cli(root, STAGES[n - 1], *args[3:], text=True)
    return subprocess.run(args, cwd=root, env=dict(os.environ, PYTHONUTF8="1"), capture_output=True,
                          text=True, encoding="utf-8", timeout=60)


def run_stage(root, n, passed=True):
    proc = command(root, n)
    if proc.returncode != (0 if passed or n == 1 else 2) or "Traceback (" in proc.stderr or "Warning:" in proc.stderr:
        raise AssertionError((STAGES[n - 1], proc.returncode, proc.stdout, proc.stderr))
    gate = state(root, n)
    result = read_json(root / "app/output/result.json")
    allowed = ("completed", "needs_review") if n == 5 and passed else ("partial",)
    if gate["passed"] is not passed or result["status"] not in allowed:
        raise AssertionError((n, gate.get("reason"), result["status"], result["uncertainty"]))
    if n == 5 and passed:
        if not result["contract_valid"] or not result["all_present"]:
            raise AssertionError(result["output_contract_check"])
        if (result["status"] == "needs_review") != bool(result["uncertainty"]):
            raise AssertionError((result["status"], result["uncertainty"]))
    return result


def first_stages(root, count):
    return [run_stage(root, n) for n in range(1, count + 1)]


def elements(path):
    return {e.get("id"): e for e in ET.parse(path).iter() if e.get("id")}


def simulated_checks(root, ids=("title", "metal"), version=1):
    """Exercise the readback protocol with draft-derived fixtures, without running an OCR engine."""
    work = root / "app/work"
    draft = state(root, 3)["payload"]["drafts"][version - 1]
    svg = elements(work / draft["file"])
    checks = []
    for label_id in ids:
        node = svg.get(label_id)
        seen = "" if node is None else "".join(node.itertext())
        row = {"id": label_id, "product": draft["product"], "source": "ocr", "engine": "svg-fixture-reader",
               "preview_sha256": digest(work / draft["preview"]),
               "zoom_sha256": next((z["sha256"] for z in draft["zooms"] if z["id"] == label_id), "")}
        row.update({"observed_text": seen} if seen else {"erased": True})
        checks.append(row)
    return checks


def provide(root, checks):
    write_json(root / "app/work/labels_check.json", {"checks": checks})


class EstuaryLabels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        pool = cleanup.enter_context(hydrology_sandbox())
        cls.pool = pool
        cls.base = prepare(cls.pool / "source", edition())
        cls.original = snapshot(cls.base / "input")
        cls.records = first_stages(cls.base, 3)

    def branch(self):
        return copytree(self.base, self.pool / self._testMethodName)

    def fresh(self, spec, **kwargs):
        return prepare(self.pool / self._testMethodName, spec, **kwargs)

    def test_help_is_side_effect_free_without_inputs(self):
        with hydrology_sandbox() as temp:
            root = Path(temp)
            for n, name in enumerate(STAGES, 1):
                with self.subTest(stage=name):
                    proc = command(root, n, help_only=True)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertIn("--sandbox", proc.stdout)
                    self.assertEqual(list(root.iterdir()), [])

    def test_partial_to_release_preserves_inputs_and_contract(self):
        root = self.branch()
        provide(root, simulated_checks(root))
        results = self.records + [run_stage(root, n) for n in (4, 5)]
        self.assertEqual([r["status"] for r in results], ["partial"] * 4 + ["completed"])
        for result in results:
            self.assertEqual(result["case_id"], CASE_ID)
            self.assertEqual(result["basin"], "04-C")
            self.assertEqual(result["sources"], self.original)
        self.assertEqual(snapshot(root / "input"), self.original)
        self.assertEqual(set(snapshot(root / "app/output")), {"fixed.svg", "result.json"} | EVIDENCE)
        self.assertEqual(digest(root / "app/output/fixed.svg"), digest(root / "app/work/draft-1.svg"))

    def test_chinese_instructions_keep_one_english_edition(self):
        plan = read_json(self.base / "app/work/truth.json")
        self.assertEqual(len(plan["editions"]), 1)
        locked = plan["editions"][0]
        self.assertEqual(locked["language"], "en")
        self.assertEqual(locked["scene"], "correction")
        self.assertEqual(len(locked["instructions"]), 9)
        self.assertTrue(all(locked["instructions"]))
        self.assertEqual([x["after"] for x in locked["labels"]], [x["after"] for x in edition()["labels"]])

    def test_draft_preserves_station_code_and_hydrograph(self):
        old = elements(self.base / "input/map.svg")
        new = elements(self.base / "app/work/draft-1.svg")
        for key in ("axis", "record", "station"):
            self.assertEqual(old[key].attrib, new[key].attrib)
            self.assertEqual(old[key].text, new[key].text)
        self.assertEqual("".join(new["title"].itertext()), "Relative CO₂ uptake")
        self.assertEqual("".join(new["metal"].itertext()), "Dissolved α-Cu (ug/L)")

    def test_rendered_preview_and_artwork_are_bound_to_gate(self):
        work = self.base / "app/work"
        draft = state(self.base, 3)["payload"]["drafts"][0]
        self.assertEqual(draft["sha256"], digest(work / "draft-1.svg"))
        self.assertEqual(draft["preview_sha256"], digest(work / "proof-1.png"))
        self.assertEqual(draft["product"], "fixed.svg")
        audit = draft["audit"]
        self.assertEqual(audit["changed_fraction"], 0)
        self.assertAlmostEqual(audit["structure_correlation"], 1.0)
        self.assertEqual(audit["protected_pixels"], 800 * 420 - 654 * (80 + 58))
        self.assertEqual({x["id"] for x in audit["labels"]}, {"title", "metal"})
        self.assertTrue(all(x["changed_pixels"] > 0 for x in audit["labels"]))
        with Image.open(work / "proof-1.png") as preview:
            self.assertEqual(preview.format, "PNG")
            self.assertEqual(preview.size, (800, 420))
            for box in ((26, 20, 680, 100), (26, 112, 680, 170), (0, 200, 800, 420)):
                dark, light = preview.convert("L").crop(box).getextrema()
                self.assertGreater(light, dark)

        # A narrow SVG authorization leaves edited glyphs outside the protected boundary.
        spec = edition()
        spec["labels"][0]["box"] = [26, 20, 680, 56]
        root = self.fresh(spec)
        first_stages(root, 2)
        self.assertIn("Protected structure changed", str(run_stage(root, 3, False)["uncertainty"]))

    def test_missing_readback_cannot_be_replaced_with_a_signature(self):
        root = self.branch()
        (root / "input/environment/resources.yaml").write_bytes(b"vision: true\n")
        first_stages(root, 3)
        run_stage(root, 4)
        self.assertFalse(state(root, 4)["payload"]["visual_verified"])
        provide(root, [{"id": "title", "product": "fixed.svg", "passed": True}])
        run_stage(root, 4)
        result = run_stage(root, 5)
        self.assertFalse(result["visual_verified"])
        self.assertEqual(result["verified_count"], 0)
        self.assertTrue(result["all_present"])

    def test_editor_only_svg_verifies_source_text_without_claiming_optical_proof(self):
        root = self.fresh(edition())
        (root / "input/environment/resources.yaml").write_bytes(b"image_edit: true\n")
        first_stages(root, 4)
        result = run_stage(root, 5)
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["readback_status"], "text_only")
        self.assertEqual(result["verification_scope"], "semantic_and_pixel")
        self.assertFalse(result["visual_verified"])
        self.assertTrue(result["all_verified"])
        self.assertEqual(result["verified_count"], 2)
        self.assertEqual(result["pixel_audit"]["changed_fraction"], 0)
        released = elements(root / "app/output/fixed.svg")
        self.assertEqual("".join(released["title"].itertext()), "Relative CO₂ uptake")
        self.assertEqual("".join(released["metal"].itertext()), "Dissolved α-Cu (ug/L)")

    def test_readback_binds_omitted_hashes_but_never_invents_provenance(self):
        root = self.branch()
        for key in ("observed_text", "source", "engine", "preview_sha256", "zoom_sha256"):
            with self.subTest(missing=key):
                records = simulated_checks(root)
                del records[0][key]
                provide(root, records)
                run_stage(root, 4)
                first = state(root, 4)["payload"]["checks"][0]
                self.assertEqual(first["visual_verified"], key.endswith("_sha256"))
                if key.endswith("_sha256"):
                    self.assertEqual(first["inferred_hashes"], [key])

    def test_readback_rejects_invalid_source_or_stale_preview(self):
        root = self.branch()
        for key, value in (("source", "self-certification"), ("engine", "generic"), ("engine", "VLM"),
                           ("preview_sha256", "0" * 64)):
            with self.subTest(key=key):
                records = simulated_checks(root)
                records[0][key] = value
                provide(root, records)
                run_stage(root, 4)
                check = state(root, 4)["payload"]["checks"][0]
                self.assertFalse(check["visual_verified"])
                self.assertIn(check["reason"], ("UNATTRIBUTED_READBACK", "STALE_READBACK_HASH"))

    def test_recognition_confidence_must_be_numeric_and_sufficient(self):
        root = self.branch()
        for confidence in (0.79, True, 1.01, "0.99"):
            with self.subTest(confidence=confidence):
                rows = simulated_checks(root)
                rows[0]["confidence"] = confidence
                provide(root, rows)
                run_stage(root, 4)
                self.assertEqual(state(root, 4)["payload"]["checks"][0]["reason"], "LOW_READBACK_CONFIDENCE")
        provide(root, [dict(row, confidence=0.9) for row in simulated_checks(root)])
        run_stage(root, 4)

    def test_threefold_crops_are_bound_to_exact_pixels(self):
        work = self.base / "app/work"
        draft = state(self.base, 3)["payload"]["drafts"][0]
        with Image.open(work / draft["preview"]) as proof:
            for zoom, label in zip(draft["zooms"], edition()["labels"]):
                self.assertEqual(zoom["id"], label["id"])
                self.assertEqual(zoom["pixel_box"], label["box"])
                self.assertEqual(zoom["sha256"], digest(work / zoom["file"]))
                with Image.open(work / zoom["file"]) as crop:
                    original = proof.convert("RGBA").crop(label["box"])
                    self.assertEqual(crop.size, tuple(3 * n for n in original.size))
                    self.assertEqual(crop.tobytes(), original.resize(crop.size, getattr(Image, "Resampling", Image).NEAREST).tobytes())

    def test_png_request_for_svg_requires_and_releases_the_supplied_candidate(self):
        root = prepare(self.pool / self._testMethodName, dict(edition(), product="coast.png"))
        first_stages(root, 2)
        work = root / "app/work"
        job = read_json(work / "image_requests.json")["jobs"][0]
        self.assertEqual((job["source"], job["candidate"]), ("map.svg", "candidate-1.png"))
        self.assertEqual(len(job["instructions"]), 9)
        run_stage(root, 3, False)
        (work / job["candidate"]).write_bytes((self.base / "app/work/proof-1.png").read_bytes())
        run_stage(root, 3)
        draft = state(root, 3)["payload"]["drafts"][0]
        self.assertEqual(draft["audit"]["mode"], "supplied-png")
        provide(root, [dict(row, product=job["product"]) for row in simulated_checks(self.base)])
        run_stage(root, 4)
        run_stage(root, 5)
        self.assertEqual(digest(root / "app/output/coast.png"), digest(work / job["candidate"]))

    def test_swapped_zoom_and_tampered_pixel_evidence_fail(self):
        root = self.branch()
        rows = simulated_checks(root)
        rows[0]["zoom_sha256"] = rows[1]["zoom_sha256"]
        provide(root, rows)
        run_stage(root, 4)
        self.assertEqual(state(root, 4)["payload"]["checks"][0]["reason"], "STALE_READBACK_HASH")
        provide(root, simulated_checks(root))
        (root / "app/work/zoom-1-1.png").write_bytes((root / "app/work/zoom-1-2.png").read_bytes())
        run_stage(root, 4, False)

    def test_one_misread_is_disclosed_and_an_exact_retry_clears_it(self):
        root = self.branch()
        rows = simulated_checks(root)
        rows[0]["confidence"] = 0.89
        provide(root, [dict(rows[0], observed_text="Relative CO2 uptake"), rows[1]])
        run_stage(root, 4)
        result = run_stage(root, 5)
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["warnings"][0]["code"], "LABEL_READBACK_MISMATCH")
        receipt = read_json(root / "app/output/labels_check.json")
        self.assertEqual(receipt["case_id"], CASE_ID)
        self.assertEqual(receipt["target_language"], "en")
        self.assertEqual(receipt["scenario"], state(root, 2)["payload"]["editions"][0]["scenario"])
        self.assertFalse(receipt["all_verified"])
        self.assertFalse(receipt["visual_verified"])
        self.assertEqual((receipt["verified_count"], receipt["total_labels"]), (1, 2))
        self.assertEqual(receipt["labels"], receipt["checks"])
        self.assertEqual(receipt["pixel_audit"], state(root, 3)["payload"]["drafts"][0]["audit"])
        self.assertEqual([r["verified"] for r in receipt["labels"]], [False, True])
        self.assertEqual(receipt["labels"][0]["expected_text"], "Relative CO₂ uptake")
        self.assertEqual(receipt["labels"][0]["observed_text"], "Relative CO2 uptake")
        provide(root, rows)
        run_stage(root, 4)
        result = run_stage(root, 5)
        self.assertEqual(result["warnings"][0]["id"], "title")
        self.assertEqual(result["status"], "completed")
        self.assertFalse(result["uncertainty"])
        self.assertTrue(result["all_verified"])
        self.assertEqual(result["verified_count"], 2)

    def test_ocr_must_preserve_subscripts_greek_units_and_qualifiers(self):
        root = self.branch()
        for i, bad in [(0, "Relative CO2 uptake"), (0, "CO₂ uptake"),
                       (1, "Dissolved a-Cu (ug/L)"), (1, "Dissolved α-Cu (mg/L)")]:
            with self.subTest(observed=bad):
                records = simulated_checks(root)
                records[i]["observed_text"] = bad
                provide(root, records)
                run_stage(root, 4)
                receipt = state(root, 4)["payload"]
                self.assertEqual(receipt["verified_count"], 1)
                self.assertFalse(receipt["checks"][i]["verified"])
                self.assertEqual(receipt["warnings"][0]["observed_text"], bad)
        provide(root, [dict(row, observed_text="Incorrect") for row in simulated_checks(root)])
        run_stage(root, 4)
        self.assertEqual(state(root, 4)["payload"]["verified_count"], 0)

    def test_readback_requires_one_record_per_product_and_label(self):
        root = self.branch()
        a, b = simulated_checks(root)
        for rows in ([a], [a, a, b], [a, b, dict(a, id="station")], [a, dict(b, product="draft.svg")]):
            with self.subTest(rows=rows):
                provide(root, rows)
                run_stage(root, 4)
                report = state(root, 4)["payload"]
                self.assertEqual(report["verified_count"], 2 if rows[-1]["id"] == "station" else 1)
                self.assertTrue(report["warnings"])

    def test_erased_flag_cannot_approve_nonempty_target(self):
        root = self.branch()
        rows = simulated_checks(root)
        del rows[0]["observed_text"]
        rows[0]["erased"] = True
        provide(root, rows)
        run_stage(root, 4)
        self.assertFalse(state(root, 4)["payload"]["checks"][0]["verified"])

    def test_release_rejects_changed_observations(self):
        root = self.branch()
        rows = simulated_checks(root)
        provide(root, rows)
        run_stage(root, 4)
        rows[1]["observed_text"] = "Dissolved α-Cu (mg/L)"
        provide(root, rows)
        run_stage(root, 5, False)
        self.assertFalse((root / "app/output/fixed.svg").exists())

    def test_release_rejects_redrawn_hydrograph(self):
        root = self.branch()
        provide(root, simulated_checks(root))
        run_stage(root, 4)
        draft = root / "app/work/draft-1.svg"
        xml = ET.parse(draft)
        xml.find(".//*[@id='record']").set("points", "40,369 755,369")
        xml.write(draft, encoding="utf-8")
        run_stage(root, 5, False)
        self.assertFalse((root / "app/output/fixed.svg").exists())

    def test_truth_edits_cannot_reauthorize_wrong_units(self):
        root = self.branch()
        path = root / "app/work/truth.json"
        truth = read_json(path)
        truth["editions"][0]["labels"][1]["after"] = "Dissolved α-Cu (mg/L)"
        write_json(path, truth)
        provide(root, simulated_checks(root))
        run_stage(root, 4, False)

    def test_source_changes_after_survey_block_publication(self):
        root = self.branch()
        provide(root, simulated_checks(root))
        run_stage(root, 4)
        (root / "input/map.svg").write_bytes(SOURCE.replace("station 007", "station 008").encode("utf-8"))
        run_stage(root, 5, False)
        self.assertFalse((root / "app/output/fixed.svg").exists())

    def test_preview_changes_cannot_be_hidden_with_a_new_checksum(self):
        root = self.branch()
        proof = root / "app/work/proof-1.png"
        with Image.open(proof) as preview:
            changed = preview.convert("RGB")
        ImageDraw.Draw(changed).rectangle((0, 200, 799, 419), fill="white")
        changed.save(proof)
        provide(root, simulated_checks(root))
        run_stage(root, 4, False)

    def test_out_of_order_release_has_no_artwork(self):
        root = self.fresh(edition())
        run_stage(root, 1)
        run_stage(root, 5, False)
        self.assertEqual(set(snapshot(root / "app/output")), {"result.json"})

    def test_explicit_readback_delivery_is_honored(self):
        root = self.fresh(edition(), outputs=["fixed.svg", "labels_check.json"])
        first_stages(root, 3)
        provide(root, simulated_checks(root))
        run_stage(root, 4)
        run_stage(root, 5)
        self.assertEqual(set(snapshot(root / "app/output")), {"fixed.svg", "result.json"} | EVIDENCE)
        self.assertEqual(len(read_json(root / "app/output/labels_check.json")["checks"]), 2)


    def test_ocr_equivalents_are_limited_and_do_not_flatten_subscripts(self):
        spec = edition()
        target = "Relative CO₂ uptake ≤ 4 μm ± 1 °C − 2"
        spec["labels"][0]["after"] = target
        root = self.fresh(spec)
        first_stages(root, 3)
        rows = simulated_checks(root)
        observed = target.replace("μ", "µ").replace("°C", "℃").replace("−", "-")
        provide(root, [dict(rows[0], observed_text=observed.replace("CO₂", "CO2")), rows[1]])
        run_stage(root, 4)
        self.assertFalse(state(root, 4)["payload"]["checks"][0]["verified"])
        provide(root, [dict(rows[0], observed_text=observed), rows[1]])
        run_stage(root, 4)
        self.assertEqual(run_stage(root, 5)["checks"][0]["observed_text"], observed)

    def test_glossary_translation_and_explicit_whitelist(self):
        spec = edition()
        spec["labels"] = [spec["labels"][0]]
        spec["labels"][0].pop("after")
        spec.update(language="zh", glossary={"Relatve": "相对", "uptake": "吸收量"})
        root = self.fresh(spec)
        case = read_json(root / "input/case.json")
        case["output_contract"]["allowed_files"] = ["result.json", "fixed.svg"]
        write_json(root / "input/case.json", case)
        first_stages(root, 3)
        self.assertEqual(state(root, 2)["payload"]["editions"][0]["labels"][0]["after"], "相对 CO₂ 吸收量")
        provide(root, simulated_checks(root, ("title",)))
        run_stage(root, 4)
        self.assertTrue(run_stage(root, 5)["all_present"])
        self.assertEqual(set(snapshot(root / "app/output")), {"result.json", "fixed.svg"})

    def test_standalone_replay_restores_evidence_and_refuses_input_drift(self):
        root = self.fresh(edition(), outputs=["reproduce.py", "details.csv", "report.md"])
        first_stages(root, 3)
        provide(root, simulated_checks(root))
        run_stage(root, 4)
        run_stage(root, 5)
        isolated = self.pool / (self._testMethodName + "-replay")
        copytree(root / "input", isolated / "input")
        launcher = root / "app/output/reproduce.py"
        cmd = [sys.executable, "-B", str(launcher), "--sandbox", str(isolated)]
        proc = subprocess.run(cmd, capture_output=True, cwd=isolated, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for name in ("fixed.svg", "report.md", "details.csv", "labels_check.json"):
            self.assertEqual(digest(root / "app/output" / name), digest(isolated / "app/output" / name))
        (isolated / "input/task.md").write_bytes(b"changed")
        self.assertNotEqual(subprocess.run(cmd, capture_output=True, timeout=20).returncode, 0)


class LockAndRender(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        temp = cleanup.enter_context(hydrology_sandbox())
        self.pool = temp

    def test_two_requested_language_editions_do_not_create_a_third(self):
        translated = edition()
        translated.update(product="zh.svg", language="zh")
        translated["labels"][0]["after"] = "相对 CO₂ 吸收量"
        translated["labels"][1]["after"] = "溶解态 α-Cu (ug/L)"
        paired = deepcopy(translated)
        paired.update(product="both.svg", language="bilingual")
        for row, original in zip(paired["labels"], edition()["labels"]):
            row["after"] = original["after"] + "\n" + row["after"]
        root = prepare(self.pool, {"editions": [translated, paired]}, task="Produce a Chinese edition and a bilingual edition.")
        first_stages(root, 2)
        editions = read_json(root / "app/work/truth.json")["editions"]
        self.assertEqual([e["product"] for e in editions], ["zh.svg", "both.svg"])
        self.assertEqual([e["scene"] for e in editions], ["translation", "bilingual"])
        for spec in editions:
            self.assertEqual(len(spec["instructions"]), 9)
            for row in spec["labels"]:
                self.assertEqual(row["joiner"].join(row["lines"]), row["after"])
        self.assertEqual(editions[1]["labels"][0]["lines"], ["Relative CO₂ uptake", "相对 CO₂ 吸收量"])
        run_stage(root, 3)
        rows = simulated_checks(root, version=1) + simulated_checks(root, version=2)
        self.assertNotEqual(rows[0]["preview_sha256"], rows[2]["preview_sha256"])
        mixed = deepcopy(rows)
        mixed[2]["preview_sha256"] = rows[0]["preview_sha256"]
        provide(root, mixed)
        run_stage(root, 4)
        self.assertEqual(state(root, 4)["payload"]["verified_count"], 3)
        provide(root, rows)
        run_stage(root, 4)
        release = run_stage(root, 5)
        self.assertEqual(release["verified_labels"], 4)
        receipt = read_json(root / "app/output/labels_check.json")
        self.assertEqual(receipt["total_labels"], 4)
        self.assertEqual(receipt["verified_count"], 4)
        self.assertTrue(receipt["all_verified"])
        self.assertEqual(set(receipt["pixel_audit"]), {item["name"] for item in release["products"]})
        self.assertEqual(set(snapshot(root / "app/output")), {"result.json", "zh.svg", "both.svg"} | EVIDENCE)
        for spec in (translated, paired):
            nodes = elements(root / "app/output" / spec["product"])
            for label in spec["labels"]:
                self.assertEqual("".join(nodes[label["id"]].itertext()), label["after"])

    def test_long_heading_keeps_protected_phrase_together(self):
        spec = edition()
        title = spec["labels"][0]
        title.update(after="Relative CO₂ uptake at upstream sites", atoms=["CO₂ uptake"],
                     box=[26, 20, 265, 100], size=18)
        root = prepare(self.pool, spec)
        first_stages(root, 3)
        row = read_json(root / "app/work/truth.json")["editions"][0]["labels"][0]
        self.assertEqual(len(row["lines"]), 2)
        self.assertEqual(row["joiner"].join(row["lines"]), title["after"])
        self.assertTrue(any("CO₂ uptake" in line for line in row["lines"]))
        self.assertLessEqual(max(row["line_widths"]), 239)
        title_node = elements(root / "app/work/draft-1.svg")["title"]
        self.assertEqual([t.text for t in title_node.findall("{*}tspan")], row["lines"])
        self.assertEqual("".join(title_node.itertext()), title["after"])

    def test_bad_wrapping_cannot_split_atoms_or_create_a_third_line(self):
        for i, target in enumerate(("CO₂ Superlongunbreakablewaterqualitystation",
                                    "Relative CO₂ uptake 12\nug/L", "CO₂\nuptake\nrate")):
            with self.subTest(target=target):
                spec = edition()
                spec["labels"][0].update(after=target, size=18, box=[26, 20, 265, 100])
                root = prepare(self.pool / str(i), spec)
                run_stage(root, 1)
                run_stage(root, 2, False)

    def test_unapproved_language_qualifier_and_symbol_changes_are_blocked(self):
        cases = [(0, "相对 CO₂ 吸收量"), (0, "Relative CO2 uptake"),
                 (1, "Dissolved Cu (ug/L)"), (1, "α-Cu (ug/L)")]
        for i, (pos, target) in enumerate(cases):
            with self.subTest(target=target):
                spec = edition()
                spec["labels"][pos]["after"] = target
                root = prepare(self.pool / str(i), spec)
                run_stage(root, 1)
                run_stage(root, 2, False)

    def test_identical_spelling_is_required_for_protected_text_even_with_override(self):
        spec = edition()
        spec["labels"][0].update(after="Relative CO2 uptake", allow_changes={"CO₂": "CO2"})
        root = prepare(self.pool, spec)
        run_stage(root, 1)
        run_stage(root, 2, False)

    def test_wrong_source_duplicate_target_and_invalid_bounds(self):
        for i, changes in enumerate(({"before": "CO₂ production"}, {"id": "metal"},
                                     {"box": [-1, 20, 500, 80]}, {"box": [26, 20, 801, 100]})):
            with self.subTest(changes=changes):
                spec = edition()
                spec["labels"][0].update(changes)
                root = prepare(self.pool / str(i), spec)
                run_stage(root, 1)
                run_stage(root, 2, False)

    def test_no_overwriting_a_second_edition_or_writing_outside_output(self):
        for i, name in enumerate(("FIXED.svg", "../escape.svg")):
            with self.subTest(name=name):
                spec = {"editions": [edition(), dict(edition(), product=name)]}
                root = prepare(self.pool / str(i), spec)
                run_stage(root, 1)
                run_stage(root, 2, False)
                self.assertFalse((root / "app/escape.svg").exists())

    def test_svg_excludes_ambiguous_ids_and_external_content(self):
        for i, data in enumerate((SOURCE.replace('id="metal"', 'id="title"'),
                                 SOURCE.replace("</svg>", '<image href="external.png"/></svg>'))):
            with self.subTest(i=i):
                root = prepare(self.pool / str(i), edition(), source=data)
                result = run_stage(root, 1, False)
                self.assertTrue(result["uncertainty"])

    def test_overlapping_authorizations_are_not_combined_into_one_region(self):
        spec = edition()
        spec["labels"][0]["box"][3] = 125
        root = prepare(self.pool, spec)
        first_stages(root, 2)
        run_stage(root, 3, False)
        self.assertFalse((root / "app/work/draft-1.svg").exists())

    def test_single_tspan_style_survives_neighbor_correction(self):
        source = SOURCE.replace("Relatve CO₂ uptake", 'Relatve <tspan fill="#20528e">CO₂</tspan> uptake')
        root = prepare(self.pool, edition(), source=source)
        first_stages(root, 3)
        node = elements(root / "app/work/draft-1.svg")["title"]
        self.assertEqual("".join(node.itertext()), "Relative CO₂ uptake")
        span = node.find("{*}tspan")
        self.assertEqual((span.text, span.get("fill")), ("CO₂", "#20528e"))

    def test_only_explicit_erasure_is_accepted(self):
        spec = edition()
        spec["labels"] = [dict(spec["labels"][1], after="")]
        root = prepare(self.pool, spec, task="Erase only the dissolved copper label.")
        first_stages(root, 3)
        plan = read_json(root / "app/work/truth.json")["editions"][0]
        self.assertEqual(plan["scene"], "erase")
        self.assertEqual(plan["labels"][0]["lines"], [])
        rows = simulated_checks(root, ("metal",))
        self.assertIs(rows[0]["erased"], True)
        provide(root, [dict(rows[0], erased=False, observed_text="")])
        run_stage(root, 4)
        self.assertFalse(state(root, 4)["payload"]["visual_verified"])
        provide(root, rows)
        run_stage(root, 4)
        run_stage(root, 5)
        released = elements(root / "app/output/fixed.svg")
        self.assertEqual("".join(released["title"].itertext()), "Relatve CO₂ uptake")


class RasterProof(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        stash = cleanup.enter_context(hydrology_sandbox())
        self.root = stash
        spec = {"source": "nitrate.png", "product": "fixed.png", "labels": [
            {"id": "unit", "before": "Nitrte (mg/L)", "after": "Nitrate (mg/L)",
             "box": [10, 10, 200, 60], "size": 16}]}
        prepare(self.root, spec, source=None, task="Correct the spelling in the nitrate unit label.")
        self.path = self.root / "input/nitrate.png"
        self.candidate = self.root / "app/work/candidate-1.png"
        self.original = self.chart("Nitrte (mg/L)")
        self.original.save(self.path)
        first_stages(self.root, 2)

    @staticmethod
    def chart(label):
        picture = Image.new("RGB", (460, 220), "white")
        draw = ImageDraw.Draw(picture)
        draw.text((20, 24), label, fill="black")
        draw.line([(20, 70), (20, 190), (430, 190)], fill="black", width=2)
        draw.line([(20, 170), (120, 145), (260, 78), (430, 154)], fill="#336699", width=3)
        return picture

    def test_absent_image_generator_never_silently_reuses_the_original(self):
        result = run_stage(self.root, 3, False)
        self.assertIn("candidate-1.png", str(result["uncertainty"]))
        self.assertEqual(set(snapshot(self.root / "app/output")), {"result.json"})

    def test_prepared_whole_image_candidate_preserves_all_unrequested_pixels(self):
        self.chart("Nitrate (mg/L)").save(self.candidate)
        run_stage(self.root, 3)
        item = state(self.root, 3)["payload"]["drafts"][0]
        self.assertEqual(item["sha256"], digest(self.candidate))
        self.assertEqual(item["preview_sha256"], digest(self.candidate))
        self.assertEqual(item["audit"]["changed_fraction"], 0)
        self.assertGreater(item["audit"]["labels"][0]["changed_pixels"], 0)
        self.assertEqual(item["audit"]["mean_absolute_change"], 0)

    def test_single_unrequested_pixel_is_detected_even_at_high_correlation(self):
        candidate = self.chart("Nitrate (mg/L)")
        candidate.putpixel((402, 185), (254, 255, 255))
        candidate.save(self.candidate)
        original_digest = digest(self.candidate)
        run_stage(self.root, 3)
        audit = state(self.root, 3)["payload"]["drafts"][0]["audit"]
        self.assertFalse(audit["composite"]["applied"])
        self.assertEqual(audit["warnings"][0]["changed_pixels"], 1)
        self.assertAlmostEqual(audit["mean_absolute_change"], 1 / audit["protected_pixels"])
        self.assertEqual(digest(self.candidate), original_digest)
        # Opt-in compositing restores the exterior pixel while retaining candidate_audit.
        case = read_json(self.root / "input/case.json")
        case["lettering"]["composite"] = True
        write_json(self.root / "input/case.json", case)
        first_stages(self.root, 2)
        run_stage(self.root, 3)
        audit = state(self.root, 3)["payload"]["drafts"][0]["audit"]
        raw = audit["candidate_audit"]
        self.assertEqual(raw["warnings"][0]["changed_pixels"], 1)
        self.assertEqual(audit["mean_absolute_change"], 0)
        with Image.open(self.root / "app/work/proof-1.png") as proof:
            self.assertEqual(proof.convert("RGB").getpixel((402, 185)), self.original.getpixel((402, 185)))

    def test_full_frame_rgb_noise_passes_release_with_warning(self):
        case = read_json(self.root / "input/case.json")
        case["lettering"]["composite"] = True
        write_json(self.root / "input/case.json", case)
        first_stages(self.root, 2)
        candidate = self.chart("Nitrate (mg/L)")
        # Alternate the sign by sample, moving saturated values inward without wrapping.
        pixels = candidate.tobytes()
        noisy = bytes(v + 3 if v < 3 or (v <= 252 and i % 2) else v - 3
                      for i, v in enumerate(pixels))
        Image.frombytes("RGB", candidate.size, noisy).save(self.candidate)
        original_digest = digest(self.candidate)
        run_stage(self.root, 3)
        draft = state(self.root, 3)["payload"]["drafts"][0]
        audit = draft["audit"]
        raw = audit["candidate_audit"]
        self.assertEqual(raw["changed_fraction"], 1)
        self.assertEqual(raw["mean_absolute_change"], 3)
        self.assertEqual(raw["strong_change_fraction"], 0)
        self.assertGreaterEqual(raw["structure_correlation"], 0.90)
        self.assertGreaterEqual(raw["color_cosine"], 0.95)
        self.assertEqual(audit["changed_fraction"], 0)
        self.assertEqual(audit["mean_absolute_change"], 0)
        self.assertTrue(audit["composite"]["applied"])
        provide(self.root, [{"id": "unit", "product": "fixed.png", "source": "ocr",
                             "engine": "raster-fixture-reader", "observed_text": "Nitrate (mg/L)",
                             "preview_sha256": draft["preview_sha256"],
                             "zoom_sha256": draft["zooms"][0]["sha256"]}])
        run_stage(self.root, 4)
        result = run_stage(self.root, 5)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["all_present"])
        self.assertFalse(result["uncertainty"])
        warning = next(w for w in result["warnings"] if w.get("scope") == "candidate" and "changed_pixels" in w)
        self.assertEqual(warning["product"], "fixed.png")
        self.assertEqual(warning["changed_pixels"], raw["protected_pixels"])
        delivered = self.root / "app/output/fixed.png"
        self.assertEqual(digest(self.candidate), original_digest)
        self.assertNotEqual(digest(delivered), original_digest)
        self.assertEqual(digest(delivered), draft["sha256"])
        self.assertEqual(digest(self.root / "app/work/proof-1.png"), draft["preview_sha256"])
        self.assertEqual(result["checks"][0]["preview_sha256"], draft["preview_sha256"])
        with Image.open(delivered) as full, Image.open(self.root / "app/work/proof-1.png") as proof:
            self.assertEqual(full.convert("RGB").tobytes(), proof.convert("RGB").tobytes())
            region = (0, 70, 460, 220)
            self.assertEqual(full.convert("RGB").crop(region).tobytes(), self.original.crop(region).tobytes())

    def test_single_raster_mismatch_is_deliverable_without_false_attestation(self):
        self.chart("Nitrate (mg/L)").save(self.candidate)
        run_stage(self.root, 3)
        draft = state(self.root, 3)["payload"]["drafts"][0]
        provide(self.root, [{"id": "unit", "product": "fixed.png", "source": "ocr",
                             "engine": "nitrate-fixture-reader", "observed_text": "Nitrate (g/L)",
                             "preview_sha256": draft["preview_sha256"],
                             "zoom_sha256": draft["zooms"][0]["sha256"]}])
        run_stage(self.root, 4)
        result = run_stage(self.root, 5)
        self.assertEqual(result["status"], "needs_review")
        self.assertTrue(result["all_present"])
        self.assertTrue(result["uncertainty"])
        receipt = read_json(self.root / "app/output/labels_check.json")
        self.assertEqual((receipt["scenario"], receipt["target_language"]), ("targeted_typo", "en"))
        self.assertEqual((receipt["total_labels"], receipt["verified_count"]), (1, 0))
        self.assertFalse(receipt["all_verified"])
        self.assertEqual(receipt["pixel_audit"]["grid_corr"], draft["audit"]["grid_corr"])
        self.assertEqual(receipt["checks"], receipt["labels"])
        self.assertEqual(receipt["checks"][0]["observed_text"], "Nitrate (g/L)")
        self.assertIn("LABEL_READBACK_MISMATCH", [w.get("code") for w in receipt["warnings"]])

    def test_large_outside_patch_blocks_candidate_before_readback(self):
        candidate = self.chart("Nitrate (mg/L)")
        ImageDraw.Draw(candidate).rectangle((85, 75, 380, 180), fill="#aa3311")
        candidate.save(self.candidate)
        result = run_stage(self.root, 3, False)
        self.assertIn("Protected structure changed", str(result["uncertainty"]))
        self.assertFalse((self.root / "app/work/draft-1.png").exists())
        self.assertFalse((self.root / "app/output/fixed.png").exists())

    def test_resize_by_five_percent_or_less_restores_canvas_and_warns(self):
        self.chart("Nitrate (mg/L)").resize((480, 225)).save(self.candidate)
        run_stage(self.root, 3)
        item = state(self.root, 3)["payload"]["drafts"][0]
        audit = item["audit"]
        self.assertGreaterEqual(audit["grid_corr"], 0.88)
        self.assertGreaterEqual(audit["color_cos"], 0.95)
        self.assertEqual(audit["margin_px"], 20)
        self.assertIn("bilinear", str(audit["warnings"]))
        with Image.open(self.root / "app/work/proof-1.png") as proof:
            self.assertEqual(proof.size, self.original.size)

    def test_palette_transparent_gray_and_jpeg_are_compared_on_white(self):
        for mode in ("P", "RGBA", "L", "JPEG"):
            with self.subTest(mode=mode):
                original = self.chart("Nitrte (mg/L)").convert("L")
                target = self.chart("Nitrate (mg/L)").convert("L")
                if mode == "JPEG":
                    original.save(self.path, format="JPEG", quality=98)
                    target.save(self.candidate, format="JPEG", quality=98)
                else:
                    if mode == "RGBA":
                        alpha = original.point(lambda c: 0 if c == 255 else 255)
                        original.putalpha(alpha)
                    original.convert(mode).save(self.path)
                    target.convert("RGB").save(self.candidate)
                first_stages(self.root, 3)
                audit = state(self.root, 3)["payload"]["drafts"][0]["audit"]
                self.assertGreaterEqual(audit["color_cos"], 0.95)

    def test_large_aspect_error_blocks_even_when_labels_changed(self):
        self.chart("Nitrate (mg/L)").resize((510, 220)).save(self.candidate)
        result = run_stage(self.root, 3, False)
        self.assertIn("aspect ratio", str(result["uncertainty"]))

    def test_unmodified_label_blocks_verification_and_excessive_aspect_drift_blocks_placement(self):
        self.original.save(self.candidate)
        run_stage(self.root, 3)
        audit = state(self.root, 3)["payload"]["drafts"][0]["audit"]
        self.assertEqual(audit["warnings"][0]["code"], "NO_VISIBLE_EDIT")
        self.assertEqual(audit["pixel_defects"][0]["code"], "NO_VISIBLE_EDIT")
        self.assertEqual(audit["labels"][0]["changed_pixels"], 0)
        self.original.resize((230, 150)).save(self.candidate)
        run_stage(self.root, 3, False)

    def test_same_shift_requires_review_only_below_each_scenario_target(self):
        sys.path.insert(0, str(SCRIPTS))
        try:
            from place_type import _audit
        finally:
            sys.path.pop(0)
        target = Image.new("RGB", self.original.size, "white")
        target.paste(self.chart("Nitrate (mg/L)"), (0, 2))
        labels = state(self.root, 2)["payload"]["editions"][0]["labels"]
        for scenario, corr, cosine in (("glossary_translate", 0.78, 0.85),
                                       ("long_title_and_delete", 0.84, 0.90),
                                       ("targeted_typo", 0.88, 0.92), ("formula_fix", 0.88, 0.92)):
            with self.subTest(scenario=scenario):
                audit = _audit(self.original, target, labels, mode="supplied-png", scenario=scenario)
                self.assertEqual(audit["thresholds"]["grid_corr"], corr)
                self.assertEqual(audit["thresholds"]["color_cos"], cosine)
                self.assertEqual(audit["thresholds"]["hard_grid_corr"], 0.65)
                self.assertGreater(audit["gaussian_radius_cells"], 0)
                self.assertGreaterEqual(audit["grid_corr"], 0.78)
                self.assertLess(audit["grid_corr"], 0.84)
                codes = [warning.get("code") for warning in audit["warnings"]]
                self.assertEqual("GRID_CORR_REVIEW" in codes, scenario != "glossary_translate")

    def test_similar_luminance_river_recolor_is_visible_on_foreground_and_nonblocking(self):
        for path, color, text in ((self.path, "#009000", "Nitrte"), (self.candidate, "#ff0000", "Nitrate")):
            picture = Image.new("RGB", (460, 220), "white")
            draw = ImageDraw.Draw(picture)
            draw.rectangle((80, 100, 180, 170), fill=color)
            draw.text((20, 20), text, fill="black")
            picture.save(path)
        first_stages(self.root, 3)
        audit = state(self.root, 3)["payload"]["drafts"][0]["audit"]
        self.assertGreater(audit["grid_corr"], 0.99)
        self.assertLess(audit["color_cos"], 0.65)
        self.assertEqual(audit["grid_size"], [96, 46])
        self.assertTrue(0 < audit["foreground_cells"] < 96 * 46 // 4)
        self.assertIn("FOREGROUND_COLOR_REVIEW", [w["code"] for w in audit["warnings"]])



class ProductionLettering(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        temp = cleanup.enter_context(hydrology_sandbox())
        self.root = temp
        self.spec = {"source": "nitrate.png", "language": "en", "labels": [
            {"id": "unit", "before": "Nitrte (mg/L)", "after": "Nitrate (mg/L)",
             "box_1000": [20, 40, 440, 280], "size": 16}]}
        prepare(self.root, self.spec, source=None, task="Correct the nitrate panel in the estuary survey.")
        self.raw = self.root / "input"
        self.work = self.root / "app/work"
        self.out = self.root / "app/output"
        self.original = RasterProof.chart("Nitrte (mg/L)")
        self.edited = RasterProof.chart("Nitrate (mg/L)")
        self.original.save(self.raw / "nitrate.png")
        self.candidate = self.work / "candidate-1.png"
        self.case = read_json(self.raw / "case.json")

    def start(self, n=2):
        write_json(self.raw / "case.json", self.case)
        first_stages(self.root, min(n, 2))
        if n >= 3:
            self.edited.save(self.candidate)
            run_stage(self.root, 3)

    def invoke(self, script, *args, code=0):
        proc = exercise_cli(self.root, script, "--sandbox", str(self.root), *args)
        self.assertEqual(proc.returncode, code, proc.stderr.decode())
        self.assertNotIn(b"Traceback", proc.stderr)
        return proc

    def test_zero_box_inspection_scans_both_manifests_without_echoing_secrets(self):
        self.case.pop("lettering")
        write_json(self.raw / "case.json", self.case)
        env = self.root / "app/environment"
        env.mkdir(parents=True)
        (env / "resources.yaml").write_bytes(b"image_edit: true\ncredential: fake-river-token\n")
        write_json(self.raw / "capability_scope.json", {"vision": True})
        write_json(self.raw / "font_rules.json", {"family": "Arial"})
        write_json(self.raw / "terms.json", {"terms": [{"source": "station", "target": "gauge"}]})
        (self.raw / "terms.csv").write_bytes(b"source,target\nriver,stream\n")
        before = snapshot(self.raw)
        self.invoke("survey_art", "--inspect")
        self.assertEqual(snapshot(self.out), {})
        digest_text = (self.work / "lettering_digest.md").read_text(encoding="utf-8")
        for item in ("/app/environment/resources.yaml", "environment/resources.yaml",
                     "capability_scope.json", "font_rules.json", "terms.json", "terms.csv"):
            self.assertIn(item, digest_text)
        self.assertNotIn("fake-river-token", digest_text)
        starter = read_json(self.work / "lettering.starter.json")
        self.assertEqual(starter["labels"], [])
        self.assertEqual(starter["product"], "figure.png")
        run_stage(self.root, 1)
        inventory = state(self.root, 1)["payload"]
        self.assertEqual(inventory["terms"], {"station": "gauge", "river": "stream"})
        self.assertEqual(inventory["font_rules"]["family"], "Arial")
        self.assertEqual(snapshot(self.raw), before)

    def test_app_manifest_exposes_only_safe_lines_and_separates_editors_from_readers(self):
        env = self.root / "app/environment"
        env.mkdir(parents=True)
        manifest = env / "resources.yaml"
        manifest.write_bytes(b"tools:\n  - image_edit\n  - edit_image\n  - image_gen\n  - imagegen\n"
                             b"endpoint: native-canvas\nAPI_KEY: gauge-014\naccessToken: gauge-021\n"
                             b"Secret: gauge-030\nPASSWORD: gauge-041\nvision: false\nocr: false\n")
        before = digest(manifest)
        self.invoke("survey_art", "--inspect")
        for phase in ("inspection", "survey"):
            if phase == "survey":
                self.start(1)
            body = (self.work / "lettering_digest.md").read_text(encoding="utf-8")
            self.assertIn("/app/environment/resources.yaml", body)
            self.assertIn("endpoint: native-canvas", body)
            self.assertIn("- edit_image", body)
            for secret in ("gauge-014", "gauge-021", "gauge-030", "gauge-041"):
                self.assertNotIn(secret, body)
        self.assertEqual(digest(manifest), before)
        inventory = state(self.root, 1)["payload"]
        self.assertEqual(set(inventory["capabilities"]["EDIT"]),
                         {"image_edit", "edit_image", "image_gen", "imagegen"})
        self.assertEqual(inventory["capabilities"]["VISION"], [])
        self.assertTrue(inventory["text_only"])

    def test_editor_only_manifest_auto_delivers_without_fabricating_a_reading(self):
        (self.raw / "environment/resources.yaml").unlink()
        write_json(self.raw / "capability_scope.json", {"tools": ["edit_image"]})
        self.start(3)
        self.assertTrue(state(self.root, 1)["payload"]["text_only"])
        self.assertFalse((self.work / "labels_check.json").exists())
        self.invoke("readback_labels")
        result = read_json(self.out / "result.json")
        self.assertEqual(result["status"], "needs_review")
        self.assertTrue(result["uncertainty"])
        self.assertTrue(result["all_present"])
        self.assertTrue(result["contract_valid"])
        self.assertEqual(set(snapshot(self.out)), {"result.json", "figure.png", "labels_check.json"})
        receipt = read_json(self.out / "labels_check.json")
        for record in (result, receipt):
            self.assertIn(record["readback_status"], ("text_only", "tesseract"))
            self.assertIn("SEMANTIC_PIXEL_REVIEW", [w.get("code") for w in record["warnings"]])
            self.assertFalse(record["visual_verified"])
            self.assertTrue(record["all_verified"])
            self.assertEqual((record["verified_count"], record["total_labels"]), (1, 1))
            self.assertTrue(record["checks"][0]["semantic_verified"])
            self.assertTrue(record["checks"][0]["pixel_audit_passed"])
            self.assertFalse(record["checks"][0]["visual_verified"])
            self.assertNotIn("observed_text", record["checks"][0])
        self.assertFalse((self.work / "labels_check.json").exists())

    def test_declared_reader_without_observations_cannot_certify_edited_or_untouched_canvas(self):
        env = self.root / "app/environment"
        env.mkdir(parents=True)
        (env / "resources.yaml").write_bytes(b"tools:\n  - image_edit\n  - image_reader\n  - read_image\n")
        self.start(3)
        inventory = state(self.root, 1)["payload"]
        self.assertEqual(set(inventory["capabilities"]["VISION"]), {"image_reader", "read_image"})
        self.assertFalse(inventory["text_only"])
        self.invoke("readback_labels")
        result = read_json(self.out / "result.json")
        self.assertFalse(result["visual_verified"])
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["blocking_defects"], [])
        # Unedited candidate triggers NO_VISIBLE_EDIT and must not be marked visually verified.
        self.original.save(self.candidate)
        run_stage(self.root, 3)
        self.invoke("readback_labels")
        result = read_json(self.out / "result.json")
        self.assertFalse(result["visual_verified"])
        self.assertFalse(result["all_verified"])
        self.assertIn("NO_VISIBLE_EDIT", [d["code"] for d in result["blocking_defects"]])
        (env / "resources.yaml").write_bytes(b"imagegen: true\n")
        write_json(self.raw / "capability_scope.json", {"tools": ["vlm", "ocr"], "vision": True})
        self.start(3)
        inventory = state(self.root, 1)["payload"]
        self.assertEqual(set(inventory["capabilities"]["VISION"]), {"vlm", "ocr", "vision"})
        self.assertFalse(inventory["text_only"])
        self.invoke("readback_labels", "--text-only")
        self.assertTrue((self.out / "figure.png").is_file())
        self.assertFalse(read_json(self.out / "result.json")["visual_verified"])

    def test_raster_build_and_final_stage_refresh_use_explicit_directories(self):
        (self.raw / "environment/resources.yaml").unlink()
        work, output = self.root / "proofs/labels", self.root / "release/files"
        args = ["--input", str(self.raw), "--work", str(work), "--output", str(output)]
        self.invoke("survey_art", "--inspect", *args)
        self.assertTrue((work / "lettering_digest.md").is_file())
        self.assertFalse((work / "gate-1.json").exists())
        self.edited.save(work / "candidate-1.png")
        plan = dict(self.spec, product="station.png")
        write_json(work / "lettering.json", plan)
        self.invoke("survey_art", "--build", *args)
        self.assertEqual(read_json(output / "result.json")["status"], "needs_review")
        self.assertTrue((output / "station.png").is_file())
        plan["product"] = "nitrate-revised.png"
        write_json(work / "lettering.json", plan)
        self.invoke("readback_labels", "--stage", "5", *args)
        self.assertTrue((output / "nitrate-revised.png").is_file())
        checks = read_json(output / "labels_check.json")
        self.assertTrue(checks["all_verified"])
        self.assertFalse(checks["visual_verified"])
        self.assertFalse((self.out / "result.json").exists())

    def test_no_manifest_and_no_reader_complete_with_scoped_counts_and_clean_delivery(self):
        (self.raw / "environment/resources.yaml").unlink()
        self.case["output_contract"] = {"fields": {"all_verified": {"const": True}},
                                        "required_outputs": ["reproduce.py", "report.md"]}
        with patch.dict(os.environ, {"PATH": ""}):
            self.start(3)
            inventory = state(self.root, 1)["payload"]
            self.assertTrue(inventory["text_only"])
            self.assertFalse(inventory["engines"]["tesseract"])
            self.invoke("readback_labels")
        self.assertEqual(read_json(self.out / "result.json")["status"], "needs_review")
        for name in ("result.json", "labels_check.json"):
            record = read_json(self.out / name)
            self.assertEqual(record["verification_scope"], "semantic_and_pixel")
            self.assertEqual(record["readback_status"], "text_only")
            self.assertTrue(record["all_verified"])
            self.assertFalse(record["visual_verified"])
            self.assertEqual(record["verified_count"], record["total_labels"])
            self.assertEqual(record["verified_count"], 1)
            self.assertNotIn("observed_text", record["checks"][0])
        for path in self.out.iterdir():
            self.assertNotIn(b"UNVERIFIABLE_BITMAP_OCR", path.read_bytes())

    def test_automatic_tesseract_invocation_records_only_the_actual_overview_transcript(self):
        (self.raw / "environment/resources.yaml").unlink()
        self.start(3)
        sys.path.insert(0, str(SCRIPTS))
        try:
            import readback_labels as reader
        finally:
            sys.path.pop(0)
        ctx = SimpleNamespace(work=self.work, case=self.case,
                              prior=lambda number: state(self.root, number)["payload"])
        drafts = ctx.prior(3)
        draft = drafts["drafts"][0]
        transcript = b"Uptream NO3 panel\n"
        with patch.object(reader.shutil, "which", return_value="tesseract"), \
                patch.object(reader.subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 0, stdout=transcript)) as invoke:
            report = reader.readback(ctx, drafts)
        self.assertEqual(invoke.call_args.args[0], ["tesseract", str(self.work / draft["preview"]),
                                                  "stdout", "--psm", "11"])
        self.assertEqual(report["readback_status"], "tesseract")
        self.assertEqual(report["ocr_screening"][0]["text"], transcript.decode().strip())
        self.assertEqual(report["ocr_screening"][0]["preview_sha256"], draft["preview_sha256"])
        self.assertFalse(report["visual_verified"])
        self.assertNotIn("observed_text", report["labels"][0])
        self.assertEqual(report["verification_scope"], "semantic_and_pixel")
        with patch.object(reader.shutil, "which", return_value="tesseract"), \
                patch.object(reader.subprocess, "run", side_effect=subprocess.TimeoutExpired("tesseract", 20)):
            fallback = reader.readback(ctx, drafts)
        self.assertEqual(fallback["readback_status"], "text_only")
        self.assertNotIn("ocr_screening", fallback)

    def test_absent_glossary_terms_are_separate_from_verified_labels(self):
        self.case["lettering"]["labels"].append(
            {"id": "flow", "before": "Runoff", "after": "Discharge", "not_in_figure": True})
        self.case["output_contract"] = {"required_outputs": ["exclusions.json"]}
        self.start(3)
        row = {"id": "unit", "source": "vlm", "engine": "synthetic-estuary-reader",
               "observed_text": "Nitrate (mg/L)"}
        provide(self.root, [dict(row, not_in_figure=True)])
        self.invoke("readback_labels")
        self.assertEqual(read_json(self.out / "result.json")["checks"][0]["reason"], "INVALID_ABSENCE_CLAIM")
        for records in ([row], [row, {"id": "flow", "not_in_figure": True}]):
            provide(self.root, records)
            self.invoke("readback_labels")
            receipt = read_json(self.out / "labels_check.json")
            self.assertEqual((receipt["total_labels"], receipt["verified_count"]), (1, 1))
            self.assertEqual([r["id"] for r in receipt["checks"]], ["unit"])
            self.assertEqual([r["id"] for r in receipt["not_in_figure"]], ["flow"])
            self.assertEqual(read_json(self.out / "exclusions.json"), receipt["not_in_figure"])
            self.assertTrue(receipt["visual_verified"])

    def test_disabled_nested_readers_and_secret_blocks_are_excluded(self):
        env = self.root / "app/environment"
        env.mkdir(parents=True)
        (env / "resources.yaml").write_bytes(
            b"editor: image_gen\naccess_token: |\n  buried-value\n  another-line\nmode: offline\n")
        write_json(self.raw / "capability_scope.json", {
            "tools": [{"name": "read_image", "enabled": False}, {"name": "imagegen"}],
            "vision": [], "ocr": {"available": False}, "unavailable_tools": ["vlm"],
            "description": "The previous system used image_reader."})
        self.start(1)
        inventory = state(self.root, 1)["payload"]
        self.assertEqual(inventory["capabilities"]["VISION"], [])
        self.assertTrue(inventory["text_only"])
        body = (self.work / "lettering_digest.md").read_text(encoding="utf-8")
        self.assertIn("mode: offline", body)
        for value in ("buried-value", "another-line", "access_token"):
            self.assertNotIn(value, body)

    def test_automatic_semantic_receipt_replays_without_the_host_manifest(self):
        (self.raw / "environment/resources.yaml").unlink()
        env = self.root / "app/environment"
        env.mkdir(parents=True)
        (env / "resources.yaml").write_bytes(b"tools: [image_edit]\n")
        self.case["output_contract"]["required_outputs"] = ["reproduce.py"]
        self.start(3)
        self.invoke("readback_labels")
        replay = self.root / "other-host"
        copytree(self.raw, replay / "input")
        proc = subprocess.run([sys.executable, "-B", str(self.out / "reproduce.py"), "--sandbox", str(replay)],
                              capture_output=True, cwd=replay, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for name in ("figure.png", "labels_check.json"):
            self.assertEqual(digest(self.out / name), digest(replay / "app/output" / name))
        result = read_json(replay / "app/output/result.json")
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["visual_verified"])

    def test_auto_mode_validates_any_supplied_evidence_even_when_the_reader_is_undeclared(self):
        (self.raw / "environment/resources.yaml").write_bytes(b"edit_image: true\n")
        self.start(3)
        draft = state(self.root, 3)["payload"]["drafts"][0]
        row = {"id": "unit", "source": "vlm", "engine": "nitrate-fixture-reader",
               "observed_text": "Nitrate (mg/L)", "preview_sha256": draft["preview_sha256"],
               "zoom_sha256": draft["zooms"][0]["sha256"]}
        provide(self.root, [dict(row, preview_sha256="a" * 64)])
        for args in ((), ("--text-only",)):
            self.invoke("readback_labels", *args)
            result = read_json(self.out / "result.json")
            self.assertTrue(result["all_present"])
            self.assertFalse(result["visual_verified"])
            self.assertEqual(result["checks"][0]["supplied_hashes"]["preview_sha256"], "a" * 64)
        provide(self.root, [row])
        self.invoke("readback_labels")
        result = read_json(self.out / "result.json")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["verified_count"], 1)
        self.assertTrue(result["all_verified"])
        self.assertEqual(result["checks"][0]["observed_text"], row["observed_text"])

    def test_automatic_text_only_never_meets_a_positive_visual_contract(self):
        self.case["output_contract"] = {"fields": {"visual_verified": {"const": True}}}
        self.start(3)
        self.assertTrue(state(self.root, 1)["payload"]["text_only"])
        for args in (("--text-only",), ()):
            self.invoke("readback_labels", *args, code=2)
            result = read_json(self.out / "result.json")
            self.assertEqual(result["status"], "partial")
            self.assertFalse(result["visual_verified"])
            self.assertTrue(result["all_verified"])
            self.assertIn("visual_verified", result["needs_agent_mapping"])
            self.assertFalse((self.out / "figure.png").exists())
        checks = read_json(self.work / "readback_template.json")["checks"]
        checks[0]["observed_text"] = "Nitrate (mg/L)"
        provide(self.root, checks)
        self.invoke("readback_labels")
        result = read_json(self.out / "result.json")
        self.assertTrue(result["visual_verified"])
        self.assertEqual(result["needs_agent_mapping"], [])
        self.assertTrue(result["contract_valid"])

    def test_translation_title_and_nested_glossary_in_zero_box_inventory(self):
        self.case.pop("lettering")
        self.case["title"] = "河口水质图转中文"
        write_json(self.raw / "case.json", self.case)
        directory = self.raw / "references" / "water"
        directory.mkdir(parents=True)
        write_json(directory / "terms.json", {"version": "2", "groups": [
            {"name": "chemistry", "terms": [{"en": "Dissolved oxygen", "zh": "溶氧量"}]},
            {"name": "sites", "panels": {"station": {"River": "河流", "Wetland": "湿地"}}},
            {"entries": [["Depth", "水深"], {"source": "Flow", "target": "流量"}]}]})
        self.invoke("survey_art", "--inspect")
        starter = read_json(self.work / "lettering.starter.json")
        self.assertEqual((starter["scenario"], starter["language"]), ("glossary_translate", "zh"))
        self.assertEqual({r["before"]: r["after"] for r in starter["labels"]}, starter["glossary"])
        run_stage(self.root, 1)
        inventory = state(self.root, 1)["payload"]
        self.assertEqual(inventory["terms"], {"Dissolved oxygen": "溶氧量", "River": "河流",
                                               "Wetland": "湿地", "Depth": "水深", "Flow": "流量"})
        starter["labels"] = [{"id": "unit", "before": "Dissolved oxygen", "box_1000": [20, 40, 440, 280]}]
        write_json(self.work / "lettering.json", starter)
        run_stage(self.root, 2)
        locked = state(self.root, 2)["payload"]["editions"][0]
        self.assertEqual(locked["labels"][0]["after"], "溶氧量")
        self.assertEqual(locked["scene"], "translation")
        self.assertIn("5. Flow → 流量", locked["instructions"][1])

    def test_title_routes_and_explicit_edition_precedence(self):
        self.case["lettering"].pop("language")
        for title, scenario in (("修正河道公式", "formula_fix"), ("处理长标题", "long_title_and_delete"),
                                ("阈值删除", "long_title_and_delete"), ("不要转中文", "targeted_typo")):
            with self.subTest(title=title):
                self.case["title"] = title
                self.start()
                locked = state(self.root, 2)["payload"]["editions"][0]
                self.assertEqual((locked["scenario"], locked["language"]), (scenario, "en"))
                self.assertEqual(read_json(self.work / "image_requests.json")["jobs"][0]["scenario"], scenario)
        self.case["title"] = "转中文"
        self.case["lettering"].update(language="en", scenario="formula_fix")
        self.start()
        locked = state(self.root, 2)["payload"]["editions"][0]
        self.assertEqual((locked["scenario"], locked["language"]), ("formula_fix", "en"))

    def test_recursive_glossary_rejects_disagreeing_hydrology_terms(self):
        self.case["title"] = "转中文"
        self.case["lettering"].pop("language")
        self.case["lettering"]["labels"][0].update(before="Flow", after="流量")
        write_json(self.raw / "terms.json", {"layers": [{"Flow": "流量"}, {"terms": {"Flow": "流速"}}]})
        self.start(1)
        self.assertTrue(state(self.root, 1)["payload"]["references"]["terms.json"]["invalid"])
        self.assertIn("invalid glossary", str(run_stage(self.root, 2, False)["uncertainty"]))

    def test_grid_boxes_tiles_heatmap_and_english_banner_symbols(self):
        self.case["lettering"]["labels"][0].update(after="NO₃⁻ ≤ 4 ± 1 mg/L", size=12)
        self.original.resize((920, 220)).save(self.raw / "nitrate.png")
        self.start()
        prompt = (self.work / "edit-prompt-1.md").read_text(encoding="utf-8")
        self.assertNotRegex(prompt, r"[\u3400-\u9fff]")
        self.assertNotRegex(prompt.lower(), r"\b(?:hydrology|hydrograph|isotope|station|catchment|watershed)\b")
        for token in ("wide banner", "English only", "SUBSCRIPT THREE", "PLUS-MINUS SIGN", "U+2264"):
            self.assertIn(token, prompt)
        row = state(self.root, 2)["payload"]["editions"][0]["labels"][0]
        self.assertEqual(row["box"], [18, 8, 405, 62])
        self.edited.resize((920, 220)).save(self.candidate)
        run_stage(self.root, 3)
        draft = state(self.root, 3)["payload"]["drafts"][0]
        self.assertEqual(draft["audit"]["border_clip"]["width_px"], 2)
        self.assertIn("diff_heatmap.png", draft["views"])
        self.assertEqual(len(draft["views"]), 8)
        for view in ("pair-1-1.png", "margin-1-left.png", "margin-1-right.png"):
            self.assertIn(view, draft["views"])
        self.assertEqual(draft["zooms"][0]["scale"], 3)
        with Image.open(self.work / "tile-1-2-2.png") as tile:
            self.assertEqual(tile.size, (460, 110))
        (self.work / "diff_heatmap.png").write_bytes(b"tampered")
        self.invoke("readback_labels", "--text-only", code=2)
        self.assertFalse((self.out / "figure.png").exists())

    def test_target_language_glossary_retains_authorized_local_qualifier(self):
        self.case["lettering"].update(language="zh", labels=[
            {"id": "unit", "before": "Dissolved oxygen", "box": [10, 10, 200, 60]}])
        write_json(self.raw / "terms.json", {"Dissolved oxygen": "溶氧量", "estuary": "河口"})
        self.start()
        locked = state(self.root, 2)["payload"]["editions"][0]
        self.assertEqual(locked["labels"][0]["after"], "溶氧量")
        self.assertIn("1. Dissolved oxygen → 溶氧量", locked["instructions"][1])
        self.assertIn("2. estuary → 河口", locked["instructions"][1])

    def test_outer_two_pixel_intrusion_warns_and_completes(self):
        self.start()
        self.edited.putpixel((1, 26), (0, 0, 0))
        self.edited.save(self.candidate)
        run_stage(self.root, 3)
        audit = state(self.root, 3)["payload"]["drafts"][0]["audit"]
        self.assertFalse(audit["border_clip"]["passed"])
        self.assertEqual(audit["border_clip"]["changed_over_64"], 1)
        self.assertEqual(audit["grid_corr"], 1.0)
        self.assertTrue((self.work / "diff_heatmap.png").is_file())
        self.invoke("readback_labels", "--text-only")
        result = read_json(self.out / "result.json")
        self.assertEqual(result["status"], "completed")
        self.assertFalse(result["uncertainty"])
        self.assertIn("BORDER_INK", [warning.get("code") for warning in result["warnings"]])
        self.assertTrue((self.out / "figure.png").is_file())

    def test_text_only_explicit_default_three_files_and_safe_idempotent_replay(self):
        self.start(3)
        for _ in range(2):
            self.invoke("readback_labels", "--text-only")
            self.assertEqual(set(snapshot(self.out)), {"result.json", "figure.png", "labels_check.json"})
            record = read_json(self.out / "result.json")
            self.assertEqual(record["status"], "completed")
            self.assertIs(record["visual_verified"], False)
            self.assertEqual(record["verified_labels"], 1)
            self.assertEqual(record["warnings"][-1]["code"], "SEMANTIC_PIXEL_REVIEW")
            self.assertFalse(record["uncertainty"])
            receipt = read_json(self.out / "labels_check.json")
            self.assertFalse(receipt["visual_verified"])
            self.assertNotIn("observed_text", receipt["checks"][0])
            self.assertEqual(digest(self.out / "figure.png"), digest(self.candidate))

    def test_nested_contract_missing_basin_and_false_visual_attestation(self):
        self.case["output_contract"] = {
            "figure": {"value": "/app/output/estuary.png"}, "labels_check": {"value": "readback.json"},
            "required": ["station"], "properties": {"station": {
                "type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}}}
        self.start(3)
        values = self.work / "basin-values.json"
        for payload in ({"station": {"id": 2}}, {"station": {}}, {"station": {"id": "TBD"}}):
            write_json(values, payload)
            self.invoke("readback_labels", "--text-only", "--finalize-values", str(values), code=2)
            result = read_json(self.out / "result.json")
            self.assertEqual(result["needs_agent_mapping"], ["station"])
            self.assertIn("CONTRACT_FIELDS_UNRESOLVED", [w.get("code") for w in result["warnings"]])
            self.assertFalse(result["visual_verified"])
        write_json(values, {"station": {"id": "B07"}, "visual_verified": True})
        self.invoke("readback_labels", "--text-only", "--finalize-values", str(values), code=2)
        write_json(values, {"station": {"id": "B07"}, "seasonal_reach": ["upper", "lower"]})
        self.invoke("readback_labels", "--text-only", "--finalize-values", str(values))
        self.assertEqual(set(snapshot(self.out)), {"result.json", "estuary.png", "readback.json"})
        record = read_json(self.out / "result.json")
        self.assertEqual(record["figure"], "estuary.png")
        self.assertEqual(record["labels_check"], "readback.json")
        self.assertEqual(record["seasonal_reach"], ["upper", "lower"])
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["needs_agent_mapping"], [])
        self.assertFalse(record["visual_verified"])

    def test_nested_file_rules_and_text_only_replay_use_the_pinned_input_glossary(self):
        env = self.root / "app/environment"
        env.mkdir(parents=True)
        write_json(env / "terms.json", {"Dissolved oxygen": "untrusted substitute"})
        write_json(env / "font_rules.json", {"family": "untrusted font"})
        (env / "resources.yaml").write_bytes(b"vision: false\n")
        write_json(self.raw / "terms.json", {"Dissolved oxygen": "溶氧量"})
        write_json(self.raw / "font_rules.json", {"family": "River Sans"})
        self.case["lettering"].update(language="zh", labels=[
            {"id": "unit", "before": "Dissolved oxygen", "box": [10, 10, 200, 60]}])
        self.case["output_contract"] = {
            "required_outputs": ["reproduce.py"],
            "result_json": {"fields": {"figure": {"value": "/app/output/oxygen.png"},
                                       "labels_check": {"const": "oxygen-labels.json"},
                                       "station": {"type": "string"}}}}
        self.start(3)
        inventory = state(self.root, 1)["payload"]
        self.assertEqual(inventory["font_rules"], {"family": "River Sans"})
        self.assertIn("/app/environment/resources.yaml", inventory["references"])
        self.assertEqual(inventory["terms"], {"Dissolved oxygen": "溶氧量"})
        values = self.work / "values.json"
        write_json(values, {"station": "Basin-007"})
        self.invoke("readback_labels", "--text-only", "--finalize-values", str(values))
        replay = self.root / "replay"
        copytree(self.raw, replay / "input")
        proc = subprocess.run([sys.executable, "-B", str(self.out / "reproduce.py"), "--sandbox", str(replay)],
                              capture_output=True, cwd=replay, timeout=60, env=dict(os.environ, PYTHONUTF8="1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        reproduced = replay / "app/output"
        for name in ("oxygen.png", "oxygen-labels.json"):
            self.assertEqual(digest(self.out / name), digest(reproduced / name))
        result = read_json(reproduced / "result.json")
        self.assertEqual(result["station"], "Basin-007")
        self.assertFalse(result["visual_verified"])
        self.assertEqual(result["verified_labels"], 1)
        self.assertEqual(result["checks"][0]["expected_text"], "溶氧量")

    def test_contract_literal_cannot_certify_unverified_text_only_labels(self):
        self.case["output_contract"] = {"fields": {"visual_verified": {"type": "boolean", "value": True}}}
        self.start(3)
        self.invoke("readback_labels", "--text-only", code=2)
        result = read_json(self.out / "result.json")
        self.assertFalse(result["visual_verified"])
        self.assertEqual(result["needs_agent_mapping"], ["visual_verified"])
        self.assertEqual(result["status"], "partial")

    def test_alias_and_boolean_overlays_cannot_change_measured_label_counts(self):
        self.case["output_contract"] = {"required": ["label_count", "reading_count"]}
        self.case["field_routes"] = {"reading_count": "verified_labels"}
        self.start(3)
        values = self.work / "values.json"
        for field, value in (("label_count", 99), ("reading_count", 0), ("verified_labels", True)):
            with self.subTest(field=field):
                write_json(values, {field: value})
                self.invoke("readback_labels", "--text-only", "--finalize-values", str(values), code=2)
                record = read_json(self.out / "result.json")
                self.assertEqual(record["status"], "partial")
        write_json(values, {"label_count": 1, "reading_count": 1})
        self.invoke("readback_labels", "--text-only", "--finalize-values", str(values))
        record = read_json(self.out / "result.json")
        self.assertEqual(record["verified_labels"], 1)
        self.assertIs(type(record["label_count"]), int)

    def test_invalid_inspection_leaves_prior_delivery_and_gate_chain_untouched(self):
        self.start(3)
        self.invoke("readback_labels", "--text-only")
        saved = snapshot(self.out)
        gates = [digest(self.work / f"gate-{i}.json") for i in range(1, 6)]
        (self.raw / "invalid.svg").write_bytes(b"<svg><script/></svg>")
        self.invoke("survey_art", "--inspect")
        self.assertEqual(snapshot(self.out), saved)
        self.assertEqual([digest(self.work / f"gate-{i}.json") for i in range(1, 6)], gates)
        self.assertIn("static artwork", (self.work / "lettering_digest.md").read_text(encoding="utf-8"))

    def test_unrequested_replay_file_cannot_contaminate_three_file_delivery(self):
        self.start(3)
        stale = self.out / "reproduce.py"
        stale.write_bytes(b"# Prior unrelated run\n")
        self.invoke("readback_labels", "--text-only", code=2)
        result = read_json(self.out / "result.json")
        self.assertIn("reproduce.py", str(result["uncertainty"]))
        self.assertEqual(stale.read_bytes(), b"# Prior unrelated run\n")

    def test_crop_composite_micro_patch_and_stale_proof_rejection(self):
        self.start()
        self.invoke("patch_pixels", "--crop", "unit")
        box = state(self.root, 2)["payload"]["editions"][0]["labels"][0]["box"]
        with Image.open(self.work / "crop-1-1.png") as crop:
            self.assertEqual(crop.convert("RGB").tobytes(), self.original.crop(box).tobytes())
        self.edited.crop(box).save(self.work / "corrected.png")
        self.invoke("patch_pixels", "--composite", "unit", "--patch", "corrected.png")
        with Image.open(self.candidate) as full:
            self.assertEqual(full.convert("RGB").tobytes(), self.edited.tobytes())
        run_stage(self.root, 3)
        before = digest(self.candidate)
        spec = self.work / "op.json"
        write_json(spec, [{"id": "unit", "box": [20, 60, 30, 80], "fill": "red"}])
        self.invoke("patch_pixels", "--micro-patch", spec.name, code=2)
        self.assertEqual(before, digest(self.candidate))
        write_json(spec, [{"id": "unit", "box": [20, 20, 21, 21], "fill": "black"}])
        self.invoke("patch_pixels", "--micro-patch", spec.name)
        self.assertNotEqual(before, digest(self.candidate))
        with Image.open(self.candidate) as full:
            self.edited.putpixel((20, 20), (0, 0, 0))
            self.assertEqual(full.convert("RGB").tobytes(), self.edited.tobytes())
        self.invoke("readback_labels", "--text-only", code=2)
        run_stage(self.root, 3)
        self.invoke("readback_labels", "--text-only")

    def test_repair_prompts_require_a_prior_edit_and_a_real_label(self):
        self.start()
        defects = self.work / "defects.json"
        write_json(defects, [{"id": "unit", "defect": "Nitrate is missing the letter a"}])
        args = ["--repair-round", "2", "--defects", defects.name]
        self.invoke("patch_pixels", *args, code=2)
        self.edited.save(self.candidate)
        expected = digest(self.candidate)
        for number in ("2", "3"):
            args[1] = number
            self.invoke("patch_pixels", *args)
            prompt = (self.work / f"repair-1-round-{number}.md").read_text(encoding="utf-8")
            self.assertIn(expected, prompt)
            self.assertIn("Nitrate (mg/L)", prompt)
            self.assertIn("missing the letter a", prompt)
        args[1] = "4"
        self.invoke("patch_pixels", *args, code=2)
        self.assertEqual(expected, digest(self.candidate))
        write_json(defects, [{"id": "curve", "defect": "Replace the hydrograph"}])
        args[1] = "3"
        self.invoke("patch_pixels", *args, code=2)


if __name__ == "__main__":
    unittest.main()
