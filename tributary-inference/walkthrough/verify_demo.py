import sys; sys.dont_write_bytecode = True
import secrets
import tempfile
from contextlib import contextmanager

import json
from pathlib import Path
import shutil
import subprocess


STAGES = ("scan_columns", "fit_protocol", "write_findings", "recount_source")
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def example():
    return {
        "case_id": "Tidal-Bay-007",
        "derive": {"load": "flow * COD"},
        "protocol": [
            {"kind": "groups", "sheet": "river.csv", "by": "site", "value": "COD",
             "test": "anova", "unit": "mg/L"},
            {"kind": "correlation", "method": "pearson", "x": "flow", "y": "COD"},
            {"kind": "correlation", "method": "spearman", "x": "flow", "y": "load"}
        ],
        "output_contract": {
            "required": ["case_id", "analyses", "all_present", "sample_sizes"],
            "required_files": ["report.md", "members.csv", "reproduce.py"]
        }
    }


def generate(root):
    raw = root / "input"
    raw.mkdir(parents=True)
    (raw / "case.json").write_bytes(json.dumps(example(), ensure_ascii=False, indent=2).encode())
    (raw / "task.md").write_bytes("Compare COD between reaches, then evaluate two correlations as one family.".encode())
    values = [(1, 2, 3), (1, 3, 2), (1, 4, 4), (1, 6, 6),
              (2, 4, 5), (2, 5, 7), (2, 8, 9), (2, 7, 6), (2, 7, 6), (2, 6, "ND")]
    rows = ["site,flow,COD"] + [",".join(map(str, row)) for row in values]
    (raw / "river.csv").write_bytes(("\n".join(rows) + "\n").encode("utf-16"))
    # The source figure is fingerprinted. All statistics come from the table.
    dots = "".join(f'<circle cx="{flow*25}" cy="{210-20*cod}" r="3" fill="#116f75"/>'
                   for _, flow, cod in values if cod != "ND")
    art = '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="220">' + dots + "</svg>"
    (raw / "stations.svg").write_bytes(art.encode())


def run(script, root):
    check = subprocess.run([sys.executable, "-B", str(script), "--sandbox", str(root)],
                           cwd=root, capture_output=True, timeout=120)
    if check.returncode:
        raise RuntimeError(check.stderr.decode(errors="replace"))


def main():
    with hydrology_sandbox() as folder:
        root = Path(folder) / "Estuary"
        generate(root)
        for n, stage in enumerate(STAGES, 1):
            run(SCRIPTS / (stage + ".py"), root)
            gate = json.loads((root / f"app/work/gate-{n}.json").read_bytes())
            if not gate["passed"]:
                raise RuntimeError(gate["reason"])
        out = root / "app/output"
        receipt = json.loads((out / "result.json").read_bytes())
        if receipt["status"] != "completed" or not receipt["all_present"] or receipt["sample_sizes"] != [9, 9, 9]:
            raise RuntimeError("Wrong denominator or missing deliverable")
        replay = Path(folder) / "Independent run"
        shutil.copytree(root / "input", replay / "input")
        run(out / "reproduce.py", replay)
        other = json.loads((replay / "app/output/result.json").read_bytes())
        if other["studies"] != receipt["studies"] or other["sources"] != receipt["sources"]:
            raise RuntimeError("The analysis could not be reproduced from the same sources.")
        print("OFFLINE DEMO: 9 observations per fit, 8 per sensitivity refit. Independent replay passed.")


if __name__ == "__main__":
    main()
