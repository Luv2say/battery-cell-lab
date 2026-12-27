import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import contextmanager

import json
from pathlib import Path
import subprocess


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def main():
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    with hydrology_sandbox() as temp:
        root = Path(temp)
        raw = root / "input"
        raw.mkdir()
        (raw / "task.md").write_bytes("Correct the estuary nitrate label and keep it in English.".encode())
        drawing = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="150">
<rect width="360" height="150" fill="white"/>
<text id="gas" x="18" y="58" font-family="Arial" font-size="50">NITRTE</text>
<line x1="10" y1="100" x2="340" y2="100" stroke="blue"/></svg>"""
        (raw / "sensor.svg").write_bytes(drawing.encode())
        case = {"case_id": "NO3-008", "readback": "rapidocr",
                "lettering": {"source": "sensor.svg", "product": "sensor-ok.svg", "language": "en",
                              "labels": [{"id": "gas", "before": "NITRTE", "after": "NITRATE",
                                          "box": [10, 6, 259, 74], "size": 50}]},
                "output_contract": {"required": ["label_count", "all_present"]}}
        (raw / "case.json").write_bytes(json.dumps(case, allow_nan=False).encode())
        for entry in ("survey_art", "lock_phrases", "place_type", "readback_labels"):
            subprocess.run([sys.executable, "-B", str(scripts / (entry + ".py")),
                            "--sandbox", str(root)], check=True)
        result = json.loads((root / "app/output/result.json").read_bytes())
        if (result["status"] != "completed" or not result["all_present"] or
                result["checks"][0]["observed_text"] != "NITRATE" or result["label_count"] != 1):
            raise RuntimeError("The rendered proof failed independent readback")
        if {p.name for p in (root / "app/output").iterdir()} != {"result.json", "sensor-ok.svg", "labels_check.json"}:
            raise RuntimeError("Expected exactly the figure, label observations and receipt")
        print("NITRATE", result["checks"][0]["engine"], result["status"])


if __name__ == "__main__":
    main()
