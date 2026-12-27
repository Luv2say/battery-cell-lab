import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import contextmanager

from contextlib import closing
import csv
import json
from pathlib import Path
from shutil import copytree
import sqlite3
import subprocess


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


def design():
    analyses = [{"id": "mean", "kind": "describe", "value": "load"},
                {"id": "zones", "kind": "group_compare", "method": "welch_t", "by": "zone", "value": "load"},
                {"id": "visits", "kind": "paired_compare", "method": "paired_t", "subject": "site",
                 "by": "visit", "levels": ["dry", "wet"], "value": "lab.COD"},
                {"id": "association", "kind": "correlation", "method": "spearman", "x": "flow", "y": "load"},
                {"id": "model", "kind": "ols", "terms": ["flow", "temp"], "value": "lab.COD"},
                {"id": "events", "kind": "categorical", "method": "fisher", "by": "zone",
                 "value": "exceed", "exposed": "lower", "event": "yes"}]
    return {"case_id": "basin-016", "sql": [{"source": "river.db", "name": "checked",
             "sql": "WITH active AS (SELECT * FROM lab WHERE valid=1) SELECT site,visit,COD FROM active"}],
            "linkage": {"anchor": "stations.csv", "key": ["site", "visit"], "group": "zone",
                        "attach": [{"sheet": "river.db::checked", "alias": "lab"}],
                        "mirrors": ["backup.tsv"], "unit": "mg/L", "value": "lab.COD",
                        "derive": {"load": 'flow * col("lab.COD")'}, "analyses": analyses},
            "output_contract": {"required": ["n", "results", "all_present"]}}


def inputs(root):
    raw = root / "input"
    raw.mkdir(parents=True)
    (raw / "case.json").write_bytes(json.dumps(design(), ensure_ascii=False, allow_nan=False).encode())
    (raw / "task.md").write_bytes("Join by station and season. Check wet and dry season pairs, discharge associations and exceedance risk.".encode())
    rows, lab = [], []
    for i in range(16):
        for j, visit in enumerate(("dry", "wet")):
            site = f"{i + 1:03d}"
            if (i, j) == (15, 1):
                continue
            rows.append([site, visit, "upper" if i < 8 else "lower", "yes" if (i + j) % 3 else "no",
                         "" if (i, j) == (5, 1) else str(i + 2 * j + 1), str(12 + (i * i + 3 * j) % 7)])
            lab.append((site, visit, 2 + .25 * i + .3 * j + .13 * ((i * 3 + j) % 5), 1))
    for name, delimiter in [("stations.csv", ","), ("backup.tsv", "\t")]:
        with (raw / name).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter=delimiter, lineterminator="\n")
            writer.writerow(["site", "visit", "zone", "exceed", "flow", "temp"])
            writer.writerows(rows if delimiter == "," else reversed(rows))
    with closing(sqlite3.connect(raw / "river.db")) as db:
        db.execute("CREATE TABLE lab(site TEXT,visit TEXT,COD REAL,valid INTEGER)")
        db.executemany("INSERT INTO lab VALUES (?,?,?,?)", reversed(lab))
        db.commit()


def main():
    with hydrology_sandbox() as temp:
        root = Path(temp) / "first"
        inputs(root)
        for name in ("map_feeds", "trace_keys", "weave_samples", "compare_tails"):
            subprocess.run([sys.executable, "-B", str(SCRIPTS / (name + ".py")), "--sandbox", str(root)], check=True)
        output = root / "app/output"
        result = json.loads((output / "result.json").read_bytes())
        if (result["status"] != "completed" or [r["n"] for r in result["analyses"]] != [30, 30, 15, 30, 30, 31]
                or not result["all_present"]):
            raise RuntimeError("Incorrect analysis denominator or delivery contract")
        restored = Path(temp) / "replay"
        copytree(root / "input", restored / "input")
        subprocess.run([sys.executable, "-B", str(output / "reproduce.py"), "--sandbox", str(restored)], check=True)
        for name in ("cleaned.csv", "statistics.json", "report.md", "members.json", "exclusions.json"):
            if (output / name).read_bytes() != (restored / "app/output" / name).read_bytes():
                raise RuntimeError("Replay mismatch " + name)
        print("31 primary samples, 15 complete pairs and 6 analyses matched an independent sandbox replay")


if __name__ == "__main__":
    main()
