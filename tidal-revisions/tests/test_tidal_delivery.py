import sys; sys.dont_write_bytecode = True

from contextlib import ExitStack
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from pptx import Presentation
from pptx.util import Inches
from tests.test_channel import ROOT, dump, hashes, load, run_stage_cli


CONTRACT = ["case_id", "status", "editable_source", "export_artifact", "content_map",
            "compliance_checks", "exceptions"]
OFFICE = any(shutil.which(name) for name in ("soffice.com", "soffice.exe", "libreoffice", "soffice"))


class TidalDelivery(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        self.root = Path(cleanup.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.raw, self.work, self.out = (self.root / folder for folder in ("input", "app/work", "app/output"))
        self.raw.mkdir()
        self.plan = {"mode": "new", "render": "auto", "pages": [
            {"title": "Estuary gauges", "lines": ["Salinity at ebb tide"], "notes": "Check station Q7."},
            {"title": "Oxygen at Quay", "lines": ["Dissolved oxygen 6.4 mg/L"]}]}

    def invoke(self, flag, code=0, office=False):
        before = hashes(self.raw)
        with patch.dict(os.environ, {} if office else {"PATH": ""}):
            proc = run_stage_cli(self.root, ROOT / "scripts/inventory_deck.py",
                                 ["--sandbox", str(self.root), flag])
        self.assertEqual(proc.returncode, code, (proc.stdout, proc.stderr))
        self.assertEqual(before, hashes(self.raw))
        if flag == "--build":
            return load(self.out / "result.json")

    def inspect(self, contract=CONTRACT):
        dump(self.raw / "case.json", {"case_id": "TIDE-INTAKE-047", "output_contract": contract})
        self.invoke("--inspect")
        dump(self.work / "revision.json", self.plan)

    def test_read_only_material_and_nested_workorder_index(self):
        dump(self.raw / "material.json", {"readings": [{"text": "Q7 salinity 23 PSU"}]})
        order = {"target_mode": "new", "target_slide_count": 2, "audience": "Estuary scientists",
                 "duration_minutes": 6, "template_path": "tidal.potx", "constraints": ["Retain station codes"]}
        dump(self.raw / "artifacts/slide-workorder.json", {"briefing": order})
        (self.raw / "water.txt").write_text("Q7\n\nDissolved oxygen 6.4 mg/L", encoding="utf-16")
        (self.raw / "task.md").write_text("受众：潮汐监测组\n时长：6 分钟", encoding="utf-8-sig")
        self.inspect([])
        items = load(self.work / "inventory.json")["material_sources"]
        self.assertEqual(load(self.work / "tidal.starter.json")["material_sources"], items)
        index = {item["file"]: item for item in items}
        meta = index["artifacts/slide-workorder.json"]["metadata"]
        self.assertEqual([meta[k] for k in ("target_mode", "page_count", "audience", "duration", "template")],
                         ["new", 2, "Estuary scientists", "6 minutes", "tidal.potx"])
        self.assertIn("Retain station codes", meta["constraints"])
        self.assertEqual(index["task.md"]["metadata"]["audience"], "潮汐监测组")
        self.assertEqual(index["water.txt"]["segments"][1]["locator"], "L3")
        self.assertEqual(index["material.json"]["segments"][0]["locator"], "$.readings[0].text")
        digest = (self.work / "tidal_digest.md").read_text(encoding="utf-8")
        for term in ("tidal.potx", "Q7 salinity", "Estuary scientists", "Retain station codes", "L3"):
            self.assertIn(term, digest)

    @unittest.skipUnless(OFFICE, "A real estuary PDF requires LibreOffice")
    def test_public_contract_with_real_export_and_empty_exceptions(self):
        self.inspect()
        record = self.invoke("--build", office=True)
        self.assertEqual(record["status"], "completed")
        self.assertTrue(record["contract_valid"] and record["all_present"])
        self.assertEqual(record["exceptions"], [])
        self.assertEqual(record["editable_source"], "revised.pptx")
        self.assertEqual(record["content_map"], "content_map.json")
        self.assertEqual(record["export_artifact"], "revised.pdf")
        self.assertEqual((self.out / record["export_artifact"]).read_bytes(), (self.work / "revised.pdf").read_bytes())
        self.assertTrue((self.out / "revised.pdf").read_bytes().startswith(b"%PDF-"))
        self.assertEqual(len(Presentation(str(self.out / record["editable_source"])).slides), 2)
        measured = record["compliance_checks"]
        self.assertEqual(measured["render_mode"], "libreoffice")
        for name in ("opc_valid", "unchanged_slides_locked", "bounds_passed", "contrast_passed",
                     "file_integrity_passed"):
            self.assertIs(measured[name], True)
        self.assertEqual(measured["factual_verification_status"], "not_applicable")
        self.assertEqual(measured["stale_value_count"], 0)
        for report in (self.out / "evidence_map.json", self.work / "revision_audit.json"):
            self.assertEqual(load(report)["compliance_checks"], measured)
        # The same real PDF may be requested under a descriptive filename only.
        from delivery_contract import bind_artifacts
        from types import SimpleNamespace
        ctx = SimpleNamespace(out=self.out, case={"required_files": ["report.pdf"]})
        payload = {"artifacts": ["revised.pdf", "revised.pptx"]}
        bind_artifacts(ctx, payload, {"deck": "revised.pptx", "deck_pdf": "revised.pdf"})
        self.assertEqual((self.out / "report.pdf").read_bytes(), (self.work / "revised.pdf").read_bytes())

    def test_missing_office_never_reuses_a_previous_pdf(self):
        self.inspect()
        (self.work / "revised.pdf").write_bytes(b"retired station export")
        record = self.invoke("--build", 2)
        self.assertEqual(record["status"], "partial")
        self.assertFalse(record["contract_valid"])
        self.assertEqual(record["needs_agent_mapping"], ["export_artifact"])
        self.assertIsNone(record["export_artifact"])
        self.assertFalse(record["file_integrity_passed"])
        self.assertFalse(load(self.work / "revision_audit.json")["compliance_checks"]["file_integrity_passed"])
        self.assertFalse(list(self.out.glob("*.pdf")))
        for name in ("exceptions", "uncertainty"):
            self.assertIn("PDF", str(record[name]))
            self.assertIn("LibreOffice", str(record[name]))
        self.assertTrue((self.out / record["editable_source"]).is_file())

    def test_optional_export_and_filtered_maps_have_no_dangling_paths(self):
        self.inspect({"editable_source": "Quay.pptx",
                      "export_artifact": {"type": "file", "required": False, "value": "Quay.pdf"},
                      "allowed_files": ["Quay.pptx", "result.json", "Quay.pdf"]})
        record = self.invoke("--build")
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["uncertainty"], [])
        self.assertIn("export_artifact", str(record["warnings"]))
        self.assertNotIn("content_map", record)
        self.assertNotIn("evidence_map", record)
        self.assertEqual({f.name for f in self.out.iterdir()}, {"Quay.pptx", "result.json"})

    def original(self):
        deck = Presentation()
        for name in ("Quay", "Bay"):
            slide = deck.slides.add_slide(deck.slide_layouts[6])
            slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text = name + " tide gauge"
        deck.save(str(self.raw / "gauges.pptx"))
        self.plan = {"mode": "edit", "changes": [], "order": [1, 2], "render": "wireframe"}

    def test_original_copy_requires_explicit_boolean_authorization(self):
        self.original()
        self.inspect([])
        for flag in (None, 1, "true", False):
            if flag is not None:
                self.plan["allow_no_op"] = flag
            dump(self.work / "revision.json", self.plan)
            record = self.invoke("--build", 2)
            self.assertIn("allow_no_op", str(record["uncertainty"]))
            self.assertFalse((self.out / "revised.pptx").exists())
        dump(self.work / "revision.json", dict(self.plan, allow_no_op=True))
        result = self.invoke("--build")
        self.assertEqual(result["unchanged_count"], 2)
        self.assertEqual(result["status"], "completed")

    def test_reordered_workorder_clauses_are_read_back_at_their_own_addresses(self):
        self.original()
        self.plan.update(order=[2, 1], workorder_checks=[
            {"id": "G-01", "page": 1, "target": "title", "expected": "Quay"},
            {"id": "G-02", "page": 1, "page_basis": "final", "target": {"shape_id": 2},
             "expected": {"equals": "Bay tide gauge", "absent": "Quay"}}])
        self.inspect([])
        result = self.invoke("--build")
        observations = result["workorder_checks"]
        self.assertEqual([r["final_page"] for r in observations], [2, 1])
        self.assertTrue(all(r["passed"] for r in observations))
        self.assertEqual(observations, load(self.out / "evidence_map.json")["workorder_checks"])
        log = (self.out / "change_log.md").read_text(encoding="utf-8")
        for term in ("G-01", "G-02", "Bay tide gauge", "Quay tide gauge"):
            self.assertIn(term, log)
        accepted = (self.out / "revised.pptx").read_bytes()
        self.plan["workorder_checks"][0]["expected"] = "Bay"
        dump(self.work / "revision.json", self.plan)
        record = self.invoke("--build", 2)
        self.assertFalse(record["workorder_checks"][0]["passed"])
        self.assertIn("failed", (self.work / "change_log.md").read_text(encoding="utf-8"))
        self.assertTrue(record["rollback"]["restored"])
        self.assertEqual(accepted, (self.out / "revised.pptx").read_bytes())

    def test_package_is_small_utf8_source_only(self):
        files = []
        for path in ROOT.rglob("*"):
            self.assertFalse(path.is_symlink() or getattr(path, "is_junction", lambda: False)(), path)
            self.assertNotEqual(path.name, "__pycache__")
            if path.is_file():
                files.append(path)
                self.assertIn(path.suffix.lower(), {".py", ".md", ".txt"})
                self.assertLess(path.stat().st_size, 500_000)
                body = path.read_text(encoding="utf-8")
                self.assertNotIn("\0", body)
                if path.suffix == ".py":
                    self.assertIn("sys.dont_write_bytecode = True", body)
        self.assertLess(len(files), 50)
        self.assertLess(sum(path.stat().st_size for path in files), 2_000_000)


if __name__ == "__main__":
    unittest.main()
