import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import contextmanager

import json
import os
from pathlib import Path
import subprocess
import unittest


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class NutrientSensor(unittest.TestCase):
    def test_recognize_rendered_nitrate_instead_of_copying_plan(self):
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        with hydrology_sandbox() as area:
            root = Path(area)
            raw = root / "input"
            raw.mkdir()
            (raw / "task.md").write_bytes("Correct the nitrate sensor spelling.".encode())
            (raw / "sensor.svg").write_bytes(
                b'<svg xmlns="http://www.w3.org/2000/svg" width="360" height="150">'
                b'<rect width="360" height="150" fill="white"/>'
                b'<text id="gas" x="18" y="58" font-family="Arial" font-size="50">NITRTE</text>'
                b'<line x1="10" y1="100" x2="340" y2="100" stroke="blue"/></svg>')
            task = {"case_id": "NO3-008", "readback": "rapidocr",
                    "lettering": {"source": "sensor.svg", "product": "sensor-ok.svg", "labels": [
                        {"id": "gas", "before": "NITRTE", "after": "NITRATE",
                         "size": 50, "box": [10, 6, 259, 74]}]},
                    "output_contract": {"required": ["scan", "label_count"]}}
            (raw / "case.json").write_bytes(json.dumps(task).encode())
            def run(script, stage=None):
                return subprocess.run([sys.executable, "-B", str(scripts / (script + ".py")),
                                       "--sandbox", str(root), *(["--stage", str(stage)] if stage else [])], capture_output=True,
                                      env=dict(os.environ, PYTHONUTF8="1"), timeout=60)
            for name in ("survey_art", "lock_phrases", "place_type", "readback_labels"):
                process = run(name, 4 if name == "readback_labels" else None)
                self.assertEqual(process.returncode, 0, process.stderr.decode())
            work = root / "app/work"
            evidence = json.loads((work / "labels_check.json").read_bytes())["checks"][0]
            self.assertIn("RapidOCR", evidence["engine"])
            self.assertEqual(evidence["observed_text"], "NITRATE")
            self.assertGreaterEqual(evidence["confidence"], 0.90)
            self.assertEqual(run("readback_labels", 5).returncode, 0)
            result = root / "app/output/result.json"
            self.assertEqual(json.loads(result.read_bytes())["needs_agent_mapping"], ["scan"])
            (work / "field_routes.json").write_bytes(b'{"scan":"checks.0.observed_text"}')
            last = run("readback_labels", 5)
            self.assertEqual(last.returncode, 0, last.stderr.decode())
            record = json.loads(result.read_bytes())
            self.assertEqual((record["scan"], record["label_count"]), ("NITRATE", 1))
            self.assertEqual(record["status"], "completed")


if __name__ == "__main__":
    unittest.main()
