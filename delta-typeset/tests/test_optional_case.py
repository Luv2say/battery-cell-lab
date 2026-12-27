"""The four CLI gates must share one identity even with just the two input decks."""

from contextlib import ExitStack
import json
import subprocess
import sys
import unittest

if __package__:
    from . import test_tideway as tide
    from .pdf_fixture import simulated_office, synthetic_export
else:
    import test_tideway as tide
    from pdf_fixture import simulated_office, synthetic_export


class OptionalCase(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = stack.enter_context(tide.hydrology_sandbox())
        self.raw = self.root / "input"
        self.raw.mkdir()
        self.work, self.out = self.root / "app/work", self.root / "app/output"
        self.script = tide.SCRIPTS / "map_frame.py"

    def cli(self, mode):
        return subprocess.run([sys.executable, "-B", str(self.script), "--sandbox", str(self.root), mode],
                              cwd=self.root, capture_output=True, timeout=200)

    def test_two_decks_only_inspection_matches_all_four_gates_and_pdf_delivery(self):
        (self.raw / "design.pptx").write_bytes(tide.style_guide())
        source = tide.Presentation()
        page = source.slides.add_slide(source.slide_layouts[0])
        page.shapes.title.text = "Tidal transport"
        page.placeholders[1].text = "Estuary monitoring team"
        source.save(self.raw / "source.pptx")
        before = tide.snapshot(self.raw)
        ids = []
        for _ in range(2):
            run = self.cli("--inspect")
            self.assertEqual(run.returncode, 0, run.stderr)
            ids.append(json.loads(run.stdout)["case_id"])
        self.assertEqual(ids[0], ids[1])
        self.assertRegex(ids[0], r"^auto-[0-9a-f]{8}$")
        self.assertIn(ids[0], (self.work / "delta_digest.md").read_text(encoding="utf-8"))
        self.assertTrue(tide.loads(self.work / "delta.starter.json")["migration"])
        self.assertFalse((self.work / "fit.json").exists())
        with simulated_office(synthetic_export):
            run = tide.run_stage_cli(self.root, self.script, ["--sandbox", str(self.root), "--build"])
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
        result = tide.loads(self.out / "result.json")
        self.assertEqual((result["case_id"], result["status"], result["render_mode"]),
                         (ids[0], "completed", "libreoffice"))
        self.assertTrue(result["contract_valid"] and result["all_present"])
        self.assertTrue(any(ids[0] in w and "case_id" in w for w in result["warnings"]))
        self.assertEqual(before, tide.snapshot(self.raw))
        for step in range(1, 5):
            gate = tide.gate(self.root, step)
            self.assertTrue(gate["passed"])
            self.assertEqual((gate["case_id"], gate["sources"]), (ids[0], before))
        expected = {"fit.pptx", "fit.pdf", "speaker_notes.md", "evidence_map.json", "report.md",
                    "details.csv", "exclusions.json", "reproduce.py"}
        self.assertEqual(set(result["published_sha256"]), expected)
        self.assertTrue((self.out / "fit.pdf").read_bytes().startswith(b"%PDF-"))
        for name in expected:
            self.assertEqual(tide.sha((self.out / name).read_bytes()), result["published_sha256"][name])
        (self.raw / "task.md").write_bytes(b"New sampling period")
        self.assertNotEqual(json.loads(self.cli("--inspect").stdout)["case_id"], ids[0])

    def test_id_priority_and_empty_config_with_external_plan(self):
        (self.raw / "template.pptx").write_bytes(tide.style_guide())
        tide.dump(self.work / "fit.json", {"template": "template.pptx", "render": "wireframe",
                                         "pages": [{"title": "Spring freshet"}]})
        for fields, expected in (({"case_id": "study01", "id": "study02"}, "study01"),
                                 ({"case_id": "  ", "id": "study02", "task_id": "study03"}, "study02"),
                                 ({"id": "", "task_id": "study03"}, "study03"), ({}, None)):
            with self.subTest(fields=fields):
                tide.dump(self.raw / "case.json", fields)
                inspect = tide.run_stage_cli(self.root, self.script, ["--inspect", "--sandbox", str(self.root)])
                details = json.loads(inspect.stdout)
                if expected:
                    self.assertEqual(details["case_id"], expected)
                else:
                    self.assertRegex(details["case_id"], r"^auto-[0-9a-f]{8}$")
        run = self.cli("--build")
        self.assertEqual(run.returncode, 0, (run.stdout, run.stderr))
        result = tide.loads(self.out / "result.json")
        self.assertEqual(result["case_id"], details["case_id"])
        self.assertEqual(result["status"], "completed")

    def test_malformed_case_is_never_treated_as_absent(self):
        (self.raw / "case.json").write_bytes(b'{"id":')
        (self.raw / "template.pptx").write_bytes(tide.style_guide())
        tide.dump(self.work / "fit.json", {"template": "template.pptx", "render": "wireframe",
                                         "pages": [{"title": "Would otherwise succeed"}]})
        inspect = self.cli("--inspect")
        self.assertEqual(inspect.returncode, 0)
        self.assertIn("JSONDecodeError", (self.work / "delta_digest.md").read_text(encoding="utf-8"))
        self.assertFalse((self.work / "gate-1.json").exists())
        self.assertNotEqual(self.cli("--build").returncode, 0)
        self.assertFalse(tide.gate(self.root, 1)["passed"])
        self.assertFalse((self.out / "fit.pptx").exists())
        self.assertEqual((self.raw / "case.json").read_bytes(), b'{"id":')


if __name__ == "__main__":
    unittest.main()
