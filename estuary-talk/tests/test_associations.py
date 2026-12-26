import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import ExitStack, contextmanager

import json
import os
from pathlib import Path
import subprocess
import unittest


STEPS = Path(__file__).resolve().parents[1] / "scripts"
ORDER = ["mine_pages", "measure_canvas", "stage_claims", "project_pages", "project_pages"]


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def run_all(root, slides):
    source = root / "input"
    source.mkdir()
    (source / "task.md").write_bytes(b"Report every change by station in its original units.")
    (source / "reach.md").write_bytes("\n".join(s["evidence"][0]["quote"] for s in slides).encode())
    config = {"case_id": "TIDE-009", "talk": {"render": "wireframe", "slides": slides},
              "output_contract": {"required_outputs": ["evidence.json", "page-2.png"]}}
    (source / "case.json").write_bytes(json.dumps(config, allow_nan=False).encode())
    for step, name in enumerate(ORDER, 1):
        proc = subprocess.run([sys.executable, "-B", str(STEPS / (name + ".py")), "--sandbox", str(root), *(["--stage", str(step)] if step >= 4 else [])],
                              env=dict(os.environ, PYTHONUTF8="1"), capture_output=True, timeout=60)
        if step != 5 and proc.returncode:
            raise AssertionError((name, proc.stderr.decode()))
    return proc.returncode, json.loads((root / "app/output/result.json").read_bytes())


def topic(kind, claim, quote, role="measured", **extra):
    return {"kind": kind, "claim": claim, "seconds": 30, "points": [],
            "notes": "Introduce the sampling period and tidal phases at the two gauges." if kind == "cover" else
                     "Discuss how discharge conditions can vary between sampling rounds.",
            "evidence": [{"source": "reach.md", "page": 1, "quote": quote, "role": role}], **extra}


class WaterEvidence(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        folder = cleanup.enter_context(hydrology_sandbox())
        self.root = folder
        self.intro = topic("cover", "Water quality varies along the tidal reach", "Compare stations along the reach.", "method")
        self.bars = topic("chart", "COD changes in opposite directions by station",
                          "Upstream COD changed by -2 mg/L, Downstream COD changed by 3 mg/L.",
                          chart={"series": "COD", "categories": ["Upstream", "Downstream"],
                                 "values": [-2, 3], "unit": "mg/L"})

    def test_correct_station_links_export_requested_map_and_preview(self):
        code, result = run_all(self.root, [self.intro, self.bars])
        self.assertEqual(code, 0, result)
        out = self.root / "app/output"
        evidence = json.loads((out / "evidence.json").read_bytes())
        self.assertEqual(evidence["pages"], result["pages"])
        self.assertEqual(evidence["pages"][1]["audit"]["units"], ["mg/L"])
        self.assertTrue((out / "page-2.png").read_bytes().startswith(b"\x89PNG\r\n"))
        self.assertFalse((out / "page-1.png").exists())

    def test_swapped_valid_changes_have_wrong_station_assignments(self):
        self.bars["chart"]["values"].reverse()
        code, result = run_all(self.root, [self.intro, self.bars])
        self.assertNotEqual(code, 0)
        self.assertIn("assignment", result["uncertainty"][0])
        self.assertFalse((self.root / "app/output/seminar.pptx").exists())

    def test_model_predictions_cannot_be_described_as_field_measurements(self):
        model = topic("claim", "Measured COD is 4 mg/L", "The model predicts COD of 4 mg/L.", "model")
        code, result = run_all(self.root, [self.intro, model])
        self.assertNotEqual(code, 0)
        self.assertIn("model", result["uncertainty"][0])

    def test_qualifier_must_survive_even_when_the_number_is_right(self):
        analysis = topic("claim", "COD fell by 5% along both banks", "The relative COD decrease was 5%.")
        code, result = run_all(self.root, [self.intro, analysis])
        self.assertNotEqual(code, 0)
        self.assertIn("qualifier", result["uncertainty"][0])


if __name__ == "__main__":
    unittest.main()
