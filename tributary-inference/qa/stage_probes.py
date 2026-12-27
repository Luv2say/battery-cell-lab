import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import contextmanager

import json
from pathlib import Path
import subprocess


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
STAGES = ("scan_columns", "fit_protocol", "write_findings", "recount_source")


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def store(path, data):
    path.write_bytes(json.dumps(data, ensure_ascii=False).encode())


def load(path):
    return json.loads(path.read_bytes())


def execute(root, stage, accepted=True, options=()):
    script = SCRIPTS / (STAGES[stage-1] + ".py")
    result = subprocess.run([sys.executable, "-B", str(script), "--sandbox", str(root), *options],
                            capture_output=True, timeout=90)
    gate = load(root / f"app/work/gate-{stage}.json")
    if (result.returncode != (0 if accepted or stage == 1 else 2) or gate["passed"] != accepted
            or b"Traceback" in result.stderr):
        raise AssertionError((stage, gate.get("reason"), result.stderr))
    return load(root / "app/output/result.json")


def sample(root):
    data = root / "input"
    data.mkdir()
    (data / "task.md").write_bytes(b"Relate baseflow to suspended solids at a headwater gauge.")
    (data / "baseflow.csv").write_bytes(b"flow,TSS\n1.1,3\n2.2,4\n3.4,8\n4.1,6\n6.2,11\n")
    case = {"case_id": "FLOW-A03", "protocol": [{"kind": "correlation", "x": "flow", "y": "TSS",
                                                 "method": "pearson"}]}
    store(data / "case.json", case)
    return case


def incomplete_intake(root, case):
    (root / "input/baseflow.csv").write_bytes(b"flow,TSS,TSS\n1,3,4\n")
    result = execute(root, 1, False)
    assert result["status"] == "partial"
    assert (root / "app/work/tributary_digest.md").is_file()
    assert load(root / "app/work/protocol.starter.json")["analyses"]
    execute(root, 2, False)


def drift(root, case):
    execute(root, 1)
    with (root / "input/baseflow.csv").open("ab") as stream:
        stream.write(b"9.8,14\n")
    assert "modified input" in str(execute(root, 2, False)["uncertainty"])


def unsafe_derivation(root, case):
    case["derive"] = {"adjusted": "flow.__class__"}
    store(root / "input/case.json", case)
    execute(root, 1)
    assert "syntax" in str(execute(root, 2, False)["uncertainty"])


def negative_gate(root, case):
    execute(root, 1)
    execute(root, 2)
    path = root / "app/work/gate-2.json"
    gate = load(path)
    gate["passed"] = False
    store(path, gate)
    assert "upstream" in str(execute(root, 3, False)["uncertainty"])


def edited_report(root, case):
    for n in (1, 2, 3):
        execute(root, n)
    with (root / "app/output/report.md").open("ab") as f:
        f.write(b"\nDischarge doubled at all sites.\n")
    assert "report.md" in str(execute(root, 4, False)["uncertainty"])


def open_contract(root, case):
    case["output_contract"] = {"required": ["baseflow_range"],
                               "properties": {"baseflow_range": {"type": "array", "minItems": 2}}}
    store(root / "input/case.json", case)
    for n in (1, 2, 3):
        execute(root, n)
    unresolved = execute(root, 4, False)
    assert unresolved["needs_agent_mapping"] == ["baseflow_range"]
    rows = (root / "input/baseflow.csv").read_text("utf8").splitlines()[1:]
    readings = [float(row.split(",")[0]) for row in rows]
    values = root / "app/work/contract_values.json"
    store(values, {"baseflow_range": [min(readings), max(readings)]})
    for _ in range(2):
        receipt = execute(root, 4, options=("--finalize-values", str(values)))
        assert receipt["baseflow_range"] == [1.1, 6.2] and receipt["all_present"]


def main():
    probes = (incomplete_intake, drift, unsafe_derivation, negative_gate, edited_report, open_contract)
    for probe in probes:
        with hydrology_sandbox() as folder:
            root = Path(folder)
            probe(root, sample(root))
            print(probe.__name__, "passed")
    print("STAGE PROBES: 6/6 passed")


if __name__ == "__main__":
    main()
