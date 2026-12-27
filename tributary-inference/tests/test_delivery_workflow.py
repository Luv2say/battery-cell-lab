import sys; sys.dont_write_bytecode = True

import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
ENTRY, FINAL, STARTER, PLAN = ('scan_columns.py', 'recount_source.py', 'protocol.starter.json', 'protocol.json')


class DeliveryWorkflow(unittest.TestCase):
    def invoke(self, script, *args, expected=0):
        result = subprocess.run([sys.executable, "-B", str(SCRIPTS / script),
                                 "--input", str(self.raw), "--work", str(self.work),
                                 "--output", str(self.out), *args], capture_output=True, timeout=90)
        self.assertEqual(result.returncode, expected, (result.stdout, result.stderr))

    def verify(self, names):
        receipt = json.loads((self.out / "result.json").read_bytes())
        self.assertEqual(receipt["status"], "completed")
        self.assertTrue(receipt["all_present"])
        self.assertEqual(receipt["uncertainty"], [])
        self.assertEqual(receipt["needs_agent_mapping"], [])
        self.assertEqual(receipt["basin_code"], "LN-41")
        for field, name in names.items():
            self.assertEqual(receipt[field], name)
            material = (self.out / name).read_bytes()
            self.assertTrue(material)
            self.assertEqual(hashlib.sha256(material).hexdigest(), receipt["published_sha256"][name])
            if name.endswith(".png"):
                self.assertTrue(material.startswith(b"\x89PNG\r\n\x1a\n"))
            if name.endswith(".svg"):
                self.assertTrue(ET.fromstring(material).tag.endswith("svg"))
            if name.endswith(".json"):
                self.assertTrue(json.loads(material))
        return receipt

    def test_harbor_delivery_and_rebuild(self):
        examples = [
            ({"summary_md": "findings.md", "stats_json": "fit.json", "figure_png": "flow.png",
              "basin_code": "string"}, {"summary_md": "findings.md", "stats_json": "fit.json",
                                        "figure_png": "flow.png"}),
            ({"report": {"type": "file", "required": True, "value": "assessment.md"},
              "figure_svg": {"type": "string", "value": "low-water.svg"},
              "results": {"type": "string", "required": True, "value": "measures.json"},
              "optional_note": {"type": "string", "required": False},
              "required_fields": ["basin_code"], "required_files": ["assessment.md", "low-water.svg"],
              "allowed_files": ["result.json", "assessment.md", "low-water.svg", "measures.json"]},
             {"report": "assessment.md", "figure_svg": "low-water.svg", "results": "measures.json"}),
            ({"required": ["report_md", "estimates", "plot", "basin_code", "n"],
              "properties": {"report_md": {"type": "string"}, "estimates": {"type": "string"},
                             "plot": {"type": "string", "const": "wet.svg"}, "n": {"type": "integer"},
                             "basin_code": {"type": "string"}, "optional": {"type": "integer"}}},
             {"report_md": "report.md", "estimates": "analyses.json", "plot": "wet.svg"}),
        ]
        for index, (contract, names) in enumerate(examples):
            with self.subTest(index=index), tempfile.TemporaryDirectory() as root:
                base = Path(root)
                self.raw, self.work, self.out = base / "field files", base / "working", base / "deliverables"
                self.raw.mkdir()
                self.invoke(ENTRY, "--inspect")
                self.assertNotIn("river.csv", (self.work / STARTER).read_text("utf8"))
                rows = [("L1", 4.2, 3.1, "mg/L"), ("L2", 5.6, 5.7, "mg/L"),
                        ("U1", 8.7, 8.3, "mg/L"), ("U2", 3.4, 4.9, "mg/L")]
                if index == 2:
                    sheet = "Lake counts.sqlite::dry season"
                    with closing(sqlite3.connect(self.raw / "Lake counts.sqlite")) as db:
                        db.execute('CREATE TABLE "dry season" (sample_id TEXT, nitrate REAL, nitrite REAL, units TEXT)')
                        db.executemany('INSERT INTO "dry season" VALUES (?,?,?,?)', rows)
                        db.commit()
                else:
                    sheet = ("wet year.csv", "winter observations.tsv")[index]
                    delimiter = (",", "\t")[index]
                    body = [("sample_id", "nitrate", "nitrite", "units"), *rows]
                    (self.raw / sheet).write_bytes("".join(delimiter.join(map(str, r)) + "\n" for r in body).encode())
                self.invoke(ENTRY, "--inspect")
                starter = json.loads((self.work / STARTER).read_bytes())
                analysis = starter["analyses"][0]
                self.assertEqual(analysis["sheet"], sheet)
                self.assertEqual(analysis["value"], "nitrate")
                self.assertEqual(analysis["unit"], "mg/L")
                (self.raw / "task.md").write_bytes(b"Estimate nitrate in the monitored lake samples.")
                (self.raw / "case.json").write_bytes(json.dumps({"case_id": "winter-41",
                                                                "output_contract": contract}).encode())
                plan = {"file": sheet, "metric": "nitrate"}
                (self.work / PLAN).write_bytes(json.dumps(plan).encode())
                values = self.work / "contract_values.json"
                values.write_bytes(b'{"basin_code":"LN-41"}')
                if index == 1:
                    self.invoke(ENTRY, "--build", expected=2)
                    pending = json.loads((self.out / "result.json").read_bytes())
                    self.assertEqual(pending["needs_agent_mapping"], ["basin_code"])
                    self.assertIsNone(pending["report"])
                    self.assertFalse((self.out / "assessment.md").exists())
                    self.invoke(ENTRY, "--stage", "5", "--finalize-values", str(values))
                    self.verify(names)
                self.invoke(ENTRY, "--build", "--finalize-values", str(values))
                first = self.verify(names)
                if index == 1:
                    self.assertEqual({f.name for f in self.out.iterdir()}, set(contract["allowed_files"]))
                    self.invoke(FINAL, "--stage", "5", "--finalize-values", str(values))
                    self.verify(names)
                    (self.work / PLAN).write_bytes(json.dumps({"data": sheet, "y": "nitrite"}).encode())
                    self.invoke(ENTRY, "--build", "--finalize-values", str(values))
                    latest = self.verify(names)
                    self.assertNotEqual(first["published_sha256"]["assessment.md"],
                                        latest["published_sha256"]["assessment.md"])
