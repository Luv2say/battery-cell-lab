import sys; sys.dont_write_bytecode = True
"""End-to-end delivery tests. All observations below are protocol fixtures."""

import secrets
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None

if __package__:
    from . import test_water_labels as fixtures
else:
    import test_water_labels as fixtures


@unittest.skipUnless(Image, "The figure workflow needs Pillow")
class Delivery(unittest.TestCase):
    def setUp(self):
        area = Path(tempfile.gettempdir()) / f"iso_wf_{secrets.token_hex(6)}"
        area.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, area, True)
        self.root = area.resolve()
        self.raw = self.root / "input"
        self.work = self.root / "app/work"
        self.out = self.root / "app/output"
        self.raw.mkdir()
        self.row = {"id": "flow", "before": "Rnoff", "after": "Runoff"}
        self.reading = {"source": "ocr", "engine": "protocol-fixture", "observed_text": "Runoff"}
        self.case = {"case_id": "reach", "requested_language_mode": "en"}
        (self.raw / "task.md").write_text("只改一个英文单词。", encoding="utf-8")
        (self.raw / "resources.yaml").write_text("tools: [image_edit, vision]", encoding="utf-8")

    def canvas(self, text, path):
        figure = Image.new("RGB", (540, 160), "white")
        pen = ImageDraw.Draw(figure)
        pen.line([(5, 100), (139, 146), (308, 74), (526, 124)], fill="#215276", width=5)
        pen.text((18, 10), text, fill="black")
        figure.save(path)

    def command(self, *flags, code=0, separate=False):
        args = ("--sandbox", str(self.root), *flags)
        if separate:
            proc = subprocess.run([sys.executable, "-B", str(fixtures.SCRIPTS / "survey_art.py"), *args],
                                  cwd=self.root, timeout=45, capture_output=True)
        else:
            proc = fixtures.exercise_cli(self.root, "survey_art", *args)
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        self.assertNotIn(b"Traceback", proc.stderr)

    def inspect(self, contract, separate=False):
        self.canvas("Rnoff", self.raw / "source.png")
        fixtures.write_json(self.raw / "case.json", {**self.case, "output_contract": contract})
        self.command("--inspect", separate=separate)
        self.assertFalse((self.out / "result.json").exists())
        fixtures.write_json(self.work / "lettering.json", {"source": "source.png", "labels": [self.row]})
        self.canvas("Runoff", self.work / "reviewed.png")

    def report(self, status="completed"):
        result = fixtures.read_json(self.out / "result.json")
        self.assertEqual(result["status"], status)
        self.assertTrue(result["all_present"])
        self.assertTrue(result["contract_valid"])
        self.assertEqual(bool(result["uncertainty"]), status == "needs_review")
        return result

    def test_two_commands_custom_candidate_and_nested_paths_with_computed_values(self):
        contract = {"result_json": {"schema": {"required": ["figure", "labels_check", "station", "status"],
                    "properties": {"station": {"type": "string"},
                                   "status": {"type": "string", "value": "completed|partial|failed"},
                                   "figure": {"type": "path", "required": True, "value": "/app/output/basin.png"},
                                   "labels_check": {"type": "path", "required": True, "value": "review.json"}}}},
                    "allowed_files": ["basin.png", "review.json", "result.json"]}
        self.inspect(contract, separate=True)
        self.assertEqual(fixtures.read_json(self.work / "lettering.starter.json")["product"], "basin.png")
        fixtures.write_json(self.work / "readback.json", {"rows": {"flow": self.reading}})
        fixtures.write_json(self.work / "values.json", {"station": "W-07"})
        self.command("--build", "--candidate", str(self.work / "reviewed.png"),
                     "--finalize-values", "values.json", separate=True)
        result = self.report()
        self.assertEqual(set(fixtures.snapshot(self.out)), set(contract["allowed_files"]))
        self.assertEqual(result["needs_agent_mapping"], [])
        self.assertEqual((result["figure"], result["labels_check"], result["station"]),
                         ("basin.png", "review.json", "W-07"))
        receipt = fixtures.read_json(self.out / "review.json")
        self.assertTrue(receipt["visual_verified"])
        self.assertEqual(receipt["labels"][0]["inferred_hashes"], ["preview_sha256", "zoom_sha256"])

    def test_list_contract_updated_observations_and_stale_hash(self):
        self.inspect([{"name": "figure", "type": "path", "value": "reach.png"},
                      {"name": "labels_check", "type": "path", "value": "annotations.json"}])
        record = dict(self.reading, id="flow")
        for proof in ([record], {"labels": [record]}, {"rows": [record]}, {"checks": {"flow": self.reading}}):
            fixtures.write_json(self.work / "readback.json", proof)
            self.command("--build", "--candidate", "reviewed.png")
            result = self.report()
            self.assertEqual((result["figure"], result["labels_check"]), ("reach.png", "annotations.json"))
            self.assertTrue(result["visual_verified"])
        stale = "0" * 64
        fixtures.write_json(self.work / "readback.json", [dict(record, preview_sha256=stale)])
        self.command("--build", "--candidate", "reviewed.png")
        result = self.report("needs_review")
        self.assertEqual(result["verified_count"], 0)
        self.assertFalse(result["visual_verified"])
        self.assertEqual(result["labels"][0]["supplied_hashes"]["preview_sha256"], stale)
        self.assertIn("STALE_READBACK_HASH", [w.get("code") for w in result["warnings"]])

    def test_semantic_scope_must_be_explicit_to_complete_without_observations(self):
        self.inspect({"verification_scope": {"const": "semantic_and_pixel"}})
        self.command("--build", "--candidate", "reviewed.png")
        result = self.report()
        self.assertTrue(result["text_only"])
        self.assertTrue(result["all_verified"])
        self.assertFalse(result["visual_verified"])
        self.assertEqual(result["readback_status"], "text_only")
        self.assertIn("SEMANTIC_PIXEL_REVIEW", {w.get("code") for w in result["warnings"]})

    def test_status_literal_rejects_unverified_revision_and_keeps_previous_artifacts(self):
        self.inspect({"status": {"const": "completed"}})
        fixtures.provide(self.root, [dict(self.reading, id="flow")])
        self.command("--build", "--candidate", "reviewed.png")
        original = self.report()["published_sha256"]
        (self.work / "labels_check.json").unlink()
        self.canvas("Runoff?", self.work / "reviewed.png")
        self.command("--build", "--candidate", "reviewed.png", code=2)
        result = fixtures.read_json(self.out / "result.json")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["needs_agent_mapping"], ["status"])
        self.assertFalse(result["contract_valid"])
        self.assertFalse(result["all_present"])
        self.assertEqual(sorted(original), result["retained_artifacts"])
        self.assertEqual({name: fixtures.digest(self.out / name) for name in original}, original)
        self.assertNotEqual(result["candidate_checks"]["figure.png"]["sha256"], original["figure.png"])
        self.assertFalse(fixtures.state(self.root, 5)["passed"])

    def test_unchanged_unboxed_candidate_cannot_overrule_the_visible_original(self):
        self.inspect({})
        shutil.copyfile(self.raw / "source.png", self.work / "reviewed.png")
        fixtures.provide(self.root, [dict(self.reading, id="flow")])
        self.command("--build", "--candidate", "reviewed.png")
        result = self.report("needs_review")
        self.assertFalse(result["visual_verified"])
        self.assertFalse(result["checks"][0]["pixel_audit_passed"])
        self.assertEqual([d["code"] for d in result["blocking_defects"]], ["NO_VISIBLE_EDIT"])

    def test_explicit_paths_and_optional_reader_failure(self):
        self.case["readback"] = "rapidocr"
        self.inspect({"figure": {"type": "path", "required": True, "value": "plate.png"},
                      "labels_check": {"type": "path", "required": True, "value": "audit.json"}})
        with patch.dict(sys.modules, {"rapidocr": None}):
            self.command("--build", "--candidate", "reviewed.png")
        result = self.report("needs_review")
        self.assertEqual(set(fixtures.snapshot(self.out)), {"plate.png", "audit.json", "result.json"})
        self.assertFalse(result["visual_verified"])
        self.assertNotIn("observed_text", result["checks"][0])
        self.assertIn("OCR_UNAVAILABLE", [w.get("code") for w in result["warnings"]])

    def test_missing_contract_file_fails_and_is_honestly_reported(self):
        self.inspect({"required_files": ["result.json", "river.png", "audit.json", "absent.tsv"]})
        self.command("--build", "--candidate", "reviewed.png", code=2)
        result = fixtures.read_json(self.out / "result.json")
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["all_present"])
        self.assertEqual(result["candidate_checks"], result["artifact_checks"])
        self.assertFalse(result["artifact_checks"]["absent.tsv"]["present"])
        self.assertTrue(result["artifact_checks"]["river.png"]["present"])
        self.assertTrue(result["artifact_checks"]["audit.json"]["present"])
        self.assertEqual(set(fixtures.snapshot(self.out)), {"result.json"})

    def test_editable_svg_inspect_build_keeps_unlisted_station(self):
        (self.raw / "reach.svg").write_text(fixtures.SOURCE, encoding="utf-8")
        fixtures.write_json(self.raw / "case.json", self.case)
        self.command("--inspect")
        fixtures.write_json(self.work / "lettering.json", {"source": "reach.svg",
                                                          "labels": fixtures.edition()["labels"]})
        self.command("--build")
        self.assertEqual(self.report("needs_review")["figure"], "figure.svg")
        nodes = fixtures.elements(self.out / "figure.svg")
        self.assertEqual(nodes["title"].text, "Relative CO₂ uptake")
        self.assertEqual(nodes["station"].text, "River station 007")

    def test_custom_task_file_bilingual_default_zh_first_and_scope_forbids_composite(self):
        self.canvas("Runoff", self.raw / "source.png")
        (self.raw / "task.md").unlink()
        (self.raw / "brief.txt").write_text("Produce bilingual Chinese-above-English label.", encoding="utf-8")
        fixtures.write_json(self.raw / "capability_scope.json", {"allow_composite": False})
        fixtures.write_json(self.raw / "terms.json", {"Runoff": "径流"})
        fixtures.write_json(self.raw / "case.json", {
            "case_id": "reach-bi", "task_file": "brief.txt", "requested_language_mode": "bilingual"
        })
        self.command("--inspect")
        starter = fixtures.read_json(self.work / "lettering.starter.json")
        self.assertEqual(starter["language_order"], ["zh", "en"])
        fixtures.write_json(self.work / "lettering.json", {
            "source": "source.png", "language": "bilingual",
            "labels": [{"id": "flow", "before": "Runoff"}]
        })
        self.canvas("Runoff edited", self.work / "candidate-1.png")
        self.command("--build", "--composite")
        result = self.report("needs_review")
        self.assertIn(result["readback_status"], ("text_only", "tesseract"))
        self.assertFalse(result["visual_verified"])
        self.assertEqual(result["labels"][0]["after"], "径流\nRunoff")
        self.assertFalse(result["pixel_audit"]["composite"]["applied"])
        self.assertEqual(result["pixel_audit"]["composite"]["reason"], "scope_forbids_composite")


if __name__ == "__main__":
    unittest.main()
