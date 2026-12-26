import sys; sys.dont_write_bytecode = True
import secrets
import shutil
from contextlib import contextmanager

"""Plot seasonal river chemistry, resolve a custom result field and replay offline."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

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


def read(path):
    return json.loads(path.read_bytes())


def main():
    with hydrology_sandbox() as folder:
        root = Path(folder)
        raw, work, out = root / "input", root / "app/work", root / "app/output"
        raw.mkdir()
        plan = {"sheet": "sites.csv", "structure": "category", "chart": "bar",
                "x": "site", "series": "season", "value": "COD", "unit": "mg/L",
                "title": "Seasonal COD by station", "error_kind": "SD"}
        contract = {"required": ["n", "station_count"],
                    "properties": {"station_count": {"type": "integer", "minimum": 1}}}
        (raw / "case.json").write_bytes(json.dumps({"case_id": "flood-009", "visual": plan,
                                                   "output_contract": contract}, allow_nan=False).encode())
        (raw / "task.md").write_bytes(b"Plot station concentrations in dry and wet seasons.")
        rows = [("007", "Wet", 0), ("007", "Wet", 4), ("007", "Dry", 2), ("007", "Dry", 3),
                ("012", "Wet", 6), ("012", "Wet", 5), ("012", "Dry", 4), ("012", "Dry", 8)]
        text = "site,season,COD\n" + "".join(f"{s},{t},{v}\n" for s, t, v in rows)
        (raw / "sites.csv").write_bytes((text + "012,Wet,ND\n").encode())

        def invoke(path, *args, code=0):
            result = subprocess.run([sys.executable, "-B", str(path), "--sandbox", str(root), *args],
                                    capture_output=True, timeout=150,
                                    env=dict(os.environ, MPLBACKEND="Agg", PYTHONUTF8="1"))
            if result.returncode != code:
                raise RuntimeError((path.name, result.returncode, result.stdout, result.stderr))

        for name in ("read_series", "choose_marks", "draw_panels"):
            invoke(SCRIPTS / (name + ".py"))
        release = SCRIPTS / "test_legibility.py"
        invoke(release, code=2)
        if read(out / "result.json")["needs_agent_mapping"] != ["station_count"]:
            raise RuntimeError("The open contract failed to identify its missing result")
        values = work / "contract_values.json"
        values.write_bytes(json.dumps({"station_count": len({r[0] for r in rows})}, allow_nan=False).encode())
        for _ in range(2):
            invoke(release, "--stage", "5", "--finalize-values", str(values))
        invoke(out / "reproduce.py")
        result = read(out / "result.json")
        if result["status"] != "completed" or result["n"] != 8 or result["station_count"] != 2:
            raise RuntimeError("Replay disagrees with the wet and dry season sample ledger")
        print("River chemistry demo passed with eight measurements at two stations.")


if __name__ == "__main__":
    main()
