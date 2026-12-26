import sys; sys.dont_write_bytecode = True
import secrets
import tempfile
from contextlib import contextmanager

import csv
import hashlib
import json
from pathlib import Path
import shutil
import subprocess


ROOT = Path(__file__).resolve().parents[1]
STEPS = ("index_batches", "mend_cells", "align_measures", "balance_rows")


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def write_inputs(raw):
    raw.mkdir(parents=True)
    (raw / "task.md").write_bytes("Reconcile reservoir stations, batches and detection limits. Preserve censored readings.".encode())
    # The station diagram is an attachment, never a measurement source.
    (raw / "station.svg").write_bytes(
        b'<svg xmlns="http://www.w3.org/2000/svg" width="260" height="80">'
        b'<path d="M20 40 H240" stroke="#185879" stroke-width="5"/>'
        b'<text x="12" y="24">001</text><text x="212" y="24">002</text></svg>')
    task = {
        "case_id": "reservoir-007",
        "assay": {
            "feeds": ["monitoring.csv"],
            "keys": ["station", "visit"],
            "long": {"name": "analyte", "amount": "reading", "scale": "unit"},
            "measures": {"Pb": {"to": "mg/L", "lod": "2.5", "uloq": "8000"},
                         "temperature": {"to": "°C"}, "power": {"to": "W"}},
            "dedup": "equivalent",
            "missing_codes": ["0", "-777"]
        },
        "output_contract": {"required": ["all_present", "n_rows", "warnings"],
                            "required_files": ["processing.md", "ledger.csv", "reproduce.py"]}
    }
    (raw / "case.json").write_bytes(json.dumps(task, ensure_ascii=False).encode())
    with (raw / "monitoring.csv").open("w", encoding="utf-16", newline="") as stream:
        csv.writer(stream).writerows([
            ["station", "visit", "analyte", "reading", "unit", "sample_date"],
            ["００１", "A", "Pb", "500", "ug/L", "03/04/2026"],
            ["001", "A", "Pb", "0.5", "mg/L", "03/04/2026"],
            ["002", "A", "Pb", "<LOD", "ug/L", "2026-04-03"],
            ["002", "A", "temperature", "273.15±0.2", "K", "2026-04-03"],
            ["001", "B", "power", "1.20×10⁻³ mW", "", "2026-04-04"],
            ["002", "B", "Pb", "0", "mg/L", "2026-04-04"],
            ["002", "C", "Pb", ">ULOQ", "ug/L", "2026-04-06"]])


def run(entry, folder):
    proc = subprocess.run([sys.executable, "-B", str(entry), "--sandbox", str(folder)],
                          cwd=folder, capture_output=True, timeout=60)
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace"))
    return json.loads((folder / "app/output/result.json").read_bytes())


def verify(area):
    root = area / "initial"
    write_inputs(root / "input")
    for phase in STEPS:
        status = run(ROOT / "scripts" / (phase + ".py"), root)
    if (status["status"] != "completed" or not status["all_present"] or status["n_rows"] != 4
            or status["counts"] != {"total": 7, "keep": 4, "repeat": 1, "conflict": 0, "isolate": 2}):
        raise ValueError("Unexpected batch counts or publication status")
    for step in range(1, 6):
        if not json.loads((root / "app/work" / f"gate-{step}.json").read_bytes())["passed"]:
            raise ValueError("Stage gate failure")
    out = root / "app/output"
    with (out / "ledger.csv").open(encoding="utf-8", newline="") as stream:
        ledger = list(csv.DictReader(stream))
    if ([r["reading_bound"] for r in ledger if r["bound_operator"]] != ["0.0025", "8"]
            or ledger[3]["spread"] != "0.2" or ledger[4]["reading"] != "0.0000012"):
        raise ValueError("Unexpected detection bounds, dispersion or power")
    for name, expected in status["sources"].items():
        if hashlib.sha256((root / "input" / name).read_bytes()).hexdigest() != expected:
            raise ValueError("Source files changed")
    replay = area / "replay"
    shutil.copytree(root / "input", replay / "input")
    repeated = run(out / "reproduce.py", replay)
    if repeated["status"] != "completed" or repeated["published_sha256"] != status["published_sha256"]:
        raise ValueError("Independent replay disagrees with the original delivery")
    print("7 measurements, 4 kept, 1 repeat, 2 censored; 5 gates and independent replay verified.")


if __name__ == "__main__":
    with hydrology_sandbox() as sandbox:
        verify(Path(sandbox))
    if Path(sandbox).exists():
        raise RuntimeError("Offline sandbox was not removed")
