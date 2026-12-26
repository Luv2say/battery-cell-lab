import sys; sys.dont_write_bytecode = True

import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

try:
    from pptx import Presentation
    from pptx.util import Inches
except ImportError as exc:
    raise RuntimeError("The deck migration tests require python-pptx") from exc


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SOURCE = "Estuary oxygen review 2026.pptx"
HEADING = "Dissolved oxygen at South Quay"
NOTE = "Compare the two readings in mg/L using the same sampling window."


def save(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")


def load(path):
    return json.loads(path.read_bytes())


class HarborDelivery(unittest.TestCase):
    def setUp(self):
        area = Path(tempfile.gettempdir()) / f"del_hb_{secrets.token_hex(6)}"
        area.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, area, True)
        root = area
        self.raw, self.work, self.output = root / "field data", root / "plans", root / "delivery"
        self.raw.mkdir()
        self.paths = ["--input", str(self.raw), "--work", str(self.work), "--output", str(self.output)]

    def invoke(self, command, *args, rc=0, office=False):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        if not office:
            env["PATH"] = ""
        proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / command), *self.paths, *args],
                              env=env, capture_output=True, timeout=135)
        self.assertEqual(proc.returncode, rc, (proc.stdout, proc.stderr))

    def fixture(self):
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        title = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(1))
        title.text = HEADING
        slide.notes_slide.notes_text_frame.text = NOTE
        deck.save(str(self.raw / SOURCE))
        from io import BytesIO
        design = BytesIO()
        Presentation().save(design)
        with ZipFile(design) as source, ZipFile(self.raw / "Gulf design.potx", "w", ZIP_DEFLATED) as dest:
            for name in source.namelist():
                data = source.read(name)
                if name == "[Content_Types].xml":
                    data = data.replace(b"presentationml.presentation.main+xml", b"presentationml.template.main+xml")
                dest.writestr(name, data)
        (self.raw / "task.md").write_text("Prepare the oxygen briefing with the supplied protected design.", encoding="utf-8")
        (self.raw / "grab samples.tsv").write_bytes(b"site\tdo_mg_l\tunits\nSQ7\t6.1\tmg/L\n")
        (self.raw / "mooring.csv").write_bytes(b"transect,depth_m\nNorth,2.4\n")
        db = sqlite3.connect(self.raw / "coastal archive.sqlite")
        try:
            db.execute('CREATE TABLE "ebb phase" (gauge_code TEXT, corrected_level REAL, unit TEXT)')
            db.execute("INSERT INTO [ebb phase] VALUES ('A4', -0.7, 'm')")
            db.commit()
        finally:
            db.close()

    def inspect(self, contract):
        save(self.raw / "case.json", {"case_id": "COAST-81", "output_contract": contract})
        self.invoke("map_frame.py", "--inspect")
        starter = load(self.work / "delta.starter.json")
        self.assertEqual(starter["source"], SOURCE)
        self.assertIn(HEADING, json.dumps(starter))
        tables = {row["file"]: row for row in starter["data_sources"]}
        self.assertEqual(tables["coastal archive.sqlite"]["table"], "ebb phase")
        self.assertEqual(tables["coastal archive.sqlite"]["units"], ["m"])
        self.assertEqual(tables["grab samples.tsv"]["columns"], ["site", "do_mg_l", "units"])
        self.assertEqual(tables["mooring.csv"]["columns"], ["transect", "depth_m"])
        self.assertEqual(starter["template"], "Gulf design.potx")
        self.assertTrue(starter["deck_inventory"][starter["template"]]["layouts"])
        plan = {"file": starter["source"]}
        save(self.work / "fit.json", plan)
        return plan

    def check_result(self, deck_name, notes_name, report_name):
        record = load(self.output / "result.json")
        self.assertEqual(record["status"], "completed")
        self.assertTrue(record["all_present"])
        self.assertEqual(record["needs_agent_mapping"], [])
        self.assertEqual(record["uncertainty"], [])
        self.assertTrue(any("LibreOffice" in note for note in record["warnings"]))
        for name in (deck_name, notes_name, report_name):
            self.assertTrue(record["artifact_checks"][name]["present"])
            self.assertTrue((self.output / name).stat().st_size)
        deck = Presentation(str(self.output / deck_name))
        self.assertEqual(len(deck.slides), 1)
        self.assertIn(NOTE, (self.output / notes_name).read_text(encoding="utf-8"))
        self.assertIn("South Quay", " ".join(s.text for s in deck.slides[0].shapes if s.has_text_frame))
        return record

    def test_empty_then_real_files_without_case_metadata(self):
        self.invoke("map_frame.py", "--inspect")
        self.assertTrue((self.work / "delta.starter.json").is_file())
        self.fixture()
        self.invoke("map_frame.py", "--inspect")
        self.assertIn(HEADING, json.dumps(load(self.work / "delta.starter.json")))
        self.assertFalse((self.work / "gate-1.json").exists())

    def test_contract_forms_rerun_and_late_finalization(self):
        self.fixture()
        self.inspect({"deck": "oxygen review.pptx", "notes": "talk.txt", "report_md": "field report.md"})
        self.invoke("map_frame.py", "--build")
        record = self.check_result("oxygen review.pptx", "talk.txt", "field report.md")
        self.assertEqual(record["deck"], "oxygen review.pptx")
        original = load(self.work / "gate-1.json")["run"]
        plan = self.inspect({"adapted_deck": {"type": "file", "required": True, "value": "reviewed.pptx"},
                             "speaker_notes": {"type": "string", "required": True, "value": "cue cards.md"},
                             "deck_pdf": {"type": "file", "required": False, "value": "optional.pdf"},
                             "report": {"type": "string", "value": "audit.md"},
                             "required_fields": ["rechecked"],
                             "allowed_files": ["result.json", "reviewed.pptx", "cue cards.md", "audit.md"]})
        plan["product"] = "updated briefing.pptx"
        save(self.work / "fit.json", plan)
        values = self.work / "contract_values.json"
        save(values, {"rechecked": False})
        self.invoke("map_frame.py", "--build", "--finalize-values", str(values))
        self.assertNotEqual(load(self.work / "gate-1.json")["run"], original)
        record = self.check_result("reviewed.pptx", "cue cards.md", "audit.md")
        self.assertEqual(record["adapted_deck"], "reviewed.pptx")
        self.assertIs(record["rechecked"], False)
        self.assertEqual({p.name for p in self.output.iterdir()},
                         {"result.json", "reviewed.pptx", "cue cards.md", "audit.md"})
        self.inspect({"type": "object", "required": ["slide_deck", "speaker_notes", "report_md", "n_flags"],
                      "properties": {"slide_deck": {"type": "string", "const": "signed briefing.pptx"},
                                     "speaker_notes": {"type": "string"}, "report_md": {"type": "string"},
                                     "n_flags": {"type": "integer"}, "unneeded": {"type": "object"}},
                      "required_files": ["signed briefing.pptx"]})
        self.invoke("map_frame.py", "--build", rc=2)
        self.assertEqual(load(self.output / "result.json")["needs_agent_mapping"], ["n_flags"])
        save(values, {"n_flags": 0})
        for command in ("inspect_fit.py", "map_frame.py"):
            self.invoke(command, "--stage", "5", "--finalize-values", str(values))
            record = self.check_result("signed briefing.pptx", "speaker_notes.md", "report.md")
            self.assertEqual(record["slide_deck"], "signed briefing.pptx")
            self.assertEqual(record["n_flags"], 0)


if __name__ == "__main__":
    unittest.main()
