import sys; sys.dont_write_bytecode = True

"""Offline, paired synthetic workflow comparison and five isolated guard removals."""

import csv
import hashlib
import json
import math
import re
import shutil
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path
from statistics import mean
from time import perf_counter
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
NOTICE = "仅本机合成对照，不替代平台正式对照"
STANDARD = ["report.md", "cleaned.csv", "statistics.json"]
RENAMED = ["findings.md", "processed_data.csv", "figures/comparison.svg"]
ROWS = "group,x,y\nA,1,10\nA,1,10\nA,2,13\nB,2,18\nB,3,20\nB,4,25\n"
KEYED = "id,x,y\n1,1,10\n2,1,10\n3,2,13\n4,2,18\n5,3,20\n6,4,25\n"


def load(path):
    return json.loads(path.read_bytes())


def save(path, value):
    path.write_bytes((json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode())


def fixtures():
    """Each expected item is one prespecified main result, including its denominator where relevant."""
    yield "complete_control", KEYED, {}, {"mean": [6, 16.]}
    yield ("cross_column", KEYED.replace("6,4,25", "6,4,"),
           {"analyses": [{"type": "describe", "id": col, "value": col} for col in ("x", "y")]},
           {"x": [6, 13/6], "y": [5, 14.2]})
    yield "replicates", ROWS, {"key": []}, {"mean": [6, 16.]}
    yield ("rank", "id,x,y\n1,1,1\n2,2,4\n3,3,9\n4,4,16\n5,5,25\n",
           {"analyses": [{"id": "rank", "type": "Spearman", "x_col": "x", "y_col": "y"}]},
           {"rank": [5, 1., 2/120]})
    yield "filenames", KEYED, {}, {"mean": [6, 16.]}
    yield ("sqlite", KEYED, {"mirrors": [{"sheet": "mirror.db::t", "required": True}],
           "reconcile_checks": [{"source": "mirror.db", "sql": "SELECT AVG(y) AS m FROM t",
                                 "column": "m", "target": "primary.mean"}]}, {"mean": [6, 16.]})
    yield ("reversed", "id,g,y\n4,B,8\n3,B,6\n2,A,4\n1,A,2\n",
           {"group": "g", "analyses": [{"id": "effect", "type": "welch_t", "group": "g"}]},
           {"effect": [4, -4.]})
    yield "tiny", "id,y\n1,0.0004\n2,0.0006\n", {}, {"published_mean": [2, .0005]}
    yield "many_to_many", "id,y\n1,2\n1,4\n", {"attach": ["lookup.csv"]}, {}


def prepare(root, name, table, options):
    raw = root / "input"
    raw.mkdir(parents=True)
    plan = {"anchor": "observations.csv", "key": ["id"], "value": "y", **options}
    files = RENAMED if name == "filenames" else [] if name == "many_to_many" else STANDARD
    save(raw / "case.json", {"case_id": name, "linkage": plan, "output_contract": {"required_files": files}})
    (raw / plan["anchor"]).write_bytes(table.encode())
    if name == "many_to_many":
        (raw / "lookup.csv").write_bytes(b"id,batch\n1,P\n1,Q\n")
    if name == "sqlite":
        with closing(sqlite3.connect(raw / "mirror.db")) as db:
            db.execute("CREATE TABLE t (id INTEGER, x INTEGER, y INTEGER)")
            db.executemany("INSERT INTO t VALUES(?,?,?)",
                           [tuple(map(int, line.split(","))) for line in table.splitlines()[1:]])
            db.execute("UPDATE t SET y=31 WHERE id=6")
            db.commit()
    return files


def snapshot(raw):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(raw.iterdir())}


def read_rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def asymptotic(x, y, method="spearman"):
    """Conventional large-sample rank test, including its limiting value at |rho| = 1."""
    from scipy import stats
    a, b = stats.rankdata(x).tolist(), stats.rankdata(y).tolist()
    u, v = [z - mean(a) for z in a], [z - mean(b) for z in b]
    r = sum(i*j for i, j in zip(u, v)) / math.sqrt(sum(i*i for i in u) * sum(j*j for j in v))
    t = abs(r) * math.sqrt((len(x)-2)/(1-r*r)) if abs(r) < 1 else math.inf
    return dict(estimate=r, statistic=r, p=float(2*stats.t.sf(t, len(x)-2)), p_method="asymptotic_t", ci=None)


def naive(root):
    """A working fixed-name script using listwise deletion, row deduplication and encounter-order groups."""
    raw, out = root / "input", root / "app/output"
    out.mkdir(parents=True)
    plan = load(raw / "case.json")["linkage"]
    records = read_rows(raw / plan["anchor"])
    rows = [dict(items) for items in dict.fromkeys(tuple(r.items()) for r in records if all(r.values()))]
    for table in plan.get("attach", []):
        lookup = read_rows(raw / table)
        rows = [{**a, **b} for a in rows for b in lookup if all(a[k] == b[k] for k in plan["key"])]
    value = plan["value"]
    ys = [float(r[value]) for r in rows]
    primary = {"n": len(rows), "mean": mean(ys)}
    analyses = []
    for spec in plan.get("analyses", []):
        result = {"id": spec["id"], "n": len(rows)}
        method = spec["type"].lower()
        if method == "describe":
            result["mean"] = mean(float(r[spec["value"]]) for r in rows)
        elif method == "spearman":
            result.update(asymptotic([float(r[spec["x_col"]]) for r in rows], ys))
        elif method == "welch_t":
            groups = {}
            for r in rows:
                groups.setdefault(r[spec["group"]], []).append(float(r[value]))
            a, b = groups.values()
            result["estimate"] = mean(a) - mean(b)
        analyses.append(result)
    with (out / "cleaned.csv").open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (out / "report.md").write_bytes(f"# Summary\n\nMean = {primary['mean']:.2f}\n".encode())
    points = "".join(f'<circle cx="{10+20*i}" cy="{92-y}" r="3"/>' for i, y in enumerate(ys))
    (out / "comparison.svg").write_bytes(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="180" height="100">{points}</svg>'.encode())
    data = {"primary": primary, "analyses": analyses}
    save(out / "statistics.json", data)
    save(out / "result.json", dict(data, status="completed"))


GUARDS = {"cross_column": "per_analysis_denominators", "many_to_many": "join_cardinality",
          "rank": "exact_spearman", "sqlite": "required_reconciliation", "filenames": "artifact_aliases"}


def without_guard(root, name):
    """Mutate one decision in this disposable process only. Retain every downstream verifier."""
    from unittest.mock import patch
    sys.path.insert(0, str(SCRIPTS))
    import map_feeds
    import compare_tails
    original_audit = compare_tails.audit

    def advisory_only(ctx, profiles, stats):
        result = original_audit(ctx, profiles, stats)
        result["warnings"].extend(result.pop("uncertainty"))
        result.update(metrics_reconciled=True, uncertainty=[])
        return result

    toggles = {
        "cross_column": patch("trace_keys.missing_policy", return_value="drop_primary_value"),
        "many_to_many": patch("weave_samples._validate_cardinality", return_value=("m:1", "observations.csv")),
        "rank": patch("inference.correlation", new=asymptotic),
        "sqlite": patch("compare_tails.audit", new=advisory_only),
        "filenames": patch("delivery_contract.bind_artifacts", return_value=None),
    }
    with toggles[name]:
        map_feeds.run_stage(1, map_feeds.discover, ["--sandbox", str(root), "--build"])


def valid(path):
    if not path.is_file() or path.stat().st_size == 0:
        return False
    if path.suffix == ".svg":
        return ElementTree.parse(path).getroot().tag.endswith("svg")
    if path.suffix == ".csv":
        return bool(read_rows(path))
    if path.suffix == ".json":
        return bool(load(path).get("primary"))
    return bool(path.read_text("utf8").strip())


def observed(expected, record, out):
    results = {}
    primary = record.get("primary", {})
    analyses = {a["id"]: a for a in record.get("analyses", [])}
    for key in expected:
        if key == "published_mean":
            text = (out / "report.md").read_text("utf8") if (out / "report.md").exists() else ""
            match = re.search(r"(?:Mean = |All eligible samples \| \d+ \| )([0-9.e+-]+)", text)
            results[key] = [primary.get("n"), float(match[1]) if match else None]
        elif key == "mean":
            results[key] = [primary.get("n"), primary.get("mean")]
        else:
            a = analyses.get(key, {})
            results[key] = [a.get("n"), a.get("mean", a.get("estimate"))]
            if key == "rank":
                results[key].append(a.get("p"))
    return results


def trial(root, mode, name, expected, files):
    script = [str(SCRIPTS / "map_feeds.py"), "--sandbox", str(root), "--build"]
    if mode != "full":
        script = [str(Path(__file__).resolve()), "--worker", mode, str(root), name]
    start = perf_counter()
    execution = subprocess.run([sys.executable, "-B", *script], cwd=root, capture_output=True, timeout=120)
    elapsed = perf_counter() - start
    out, work = root / "app/output", root / "app/work"
    if execution.returncode not in (0, 2) or not (out / "result.json").is_file():
        raise RuntimeError((name, mode, execution.stdout, execution.stderr))
    record = load(out / "result.json")
    actual = observed(expected, record, out)
    failures = [{"metric": key, "expected": want, "observed": actual[key]}
                for key, want in expected.items() if actual[key] != want]
    missing = [file for file in files if not valid(out / file)]
    blocked = name in ("sqlite", "many_to_many")
    completed = record["status"] == "completed"
    wrong_gate = completed == blocked or execution.returncode != (2 if blocked else 0)
    actions = ["recalculate " + f["metric"] for f in failures] + ["supply " + f for f in missing]
    if wrong_gate:
        actions.append("review publication status")
    gates = [load(p) for p in sorted(work.glob("gate-*.json"))]
    result = {"case": name, "status": record["status"], "exit": execution.returncode,
              "seconds": round(elapsed, 6), "observed": actual, "failures": failures,
              "required": len(files), "missing": missing, "manual_actions": actions,
              "false_completion": completed and bool(actions), "wrong_gate": wrong_gate,
              "last_stage": gates[-1]["step"] if gates else None, "reason": record.get("uncertainty", [])}
    if name == "sqlite":
        result["checks"] = [{"kind": c["kind"], "status": c["status"], "difference": c["difference"]}
                            for c in record.get("reconciliation_checks", [])]
    if name == "many_to_many":
        if len(gates) >= 2:
            result["projected_rows"] = gates[1]["payload"]["cardinality"]["unfiltered_rows"]
        if primary := record.get("primary"):
            result["joined_rows"] = primary["n"]
    if mode == "ablate" and (work / "statistics.json").exists():
        result["before_certification"] = observed(expected, load(work / "statistics.json"), work)
    return result


def summarize(runs):
    required = sum(t["required"] for t in runs)
    present = required - sum(len(t["missing"]) for t in runs)
    total = sum(len(t["observed"]) for t in runs)
    return {"correct_main_results": total - sum(len(t["failures"]) for t in runs), "main_results": total,
            "files_present": present, "files_required": required, "coverage": present/required,
            "false_completions": sum(t["false_completion"] for t in runs),
            "wrong_gate_decisions": sum(t["wrong_gate"] for t in runs),
            "manual_steps": sum(len(t["manual_actions"]) for t in runs),
            "seconds": round(sum(t["seconds"] for t in runs), 6)}


def main():
    paired, ablations = {"naive": [], "full": []}, []
    changes = {"cross_column": "x denominator shrinks when y is missing",
               "rank": "asymptotic p replaces the exact probability",
               "sqlite": "required mirror and SQL discrepancies are published as complete",
               "filenames": "contract aliases are absent",
               "many_to_many": "duplicate lookup rows pass stage 3 and break independent coverage"}
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="gain-") as temp:
        for name, table, plan, expected in fixtures():
            base = Path(temp) / name
            files = prepare(base, name, table, plan)
            hashes = snapshot(base / "input")
            # Alternate the order to share process start-up and filesystem warm-up effects.
            order = ["naive", "full"] if len(paired["full"]) % 2 == 0 else ["full", "naive"]
            for mode in order + (["ablate"] if name in GUARDS else []):
                root = base / mode
                shutil.copytree(base / "input", root / "input")
                result = trial(root, mode, name, expected, files)
                if snapshot(root / "input") != hashes:
                    raise ValueError("The paired inputs differ for " + name)
                if mode != "ablate":
                    paired[mode].append(result)
                else:
                    ablations.append(dict(result, guard=GUARDS[name], error_type=changes[name]))
    summary = {name: summarize(runs) for name, runs in paired.items()}
    full, disabled = ({t["case"]: t for t in rows} for rows in [paired["full"], ablations])
    checks = {
        "cross_column": disabled["cross_column"]["observed"]["x"] == [5, 1.8],
        "many_to_many": full["many_to_many"]["last_stage"] == 3 and
                        full["many_to_many"]["projected_rows"] == 4 and
                        disabled["many_to_many"]["last_stage"] == 5 and disabled["many_to_many"]["exit"] == 2,
        "rank": disabled["rank"]["before_certification"]["rank"] == [5, 1., 0.] and
                "exact Spearman" in str(disabled["rank"]["reason"]),
        "sqlite": disabled["sqlite"]["false_completion"] and
                  [c["status"] for c in full["sqlite"]["checks"]] == ["mismatch", "mismatch"] and
                  full["sqlite"]["checks"][1]["difference"] == 1.,
        "filenames": set(disabled["filenames"]["missing"]) == set(RENAMED),
    }
    for trial_result in ablations:
        trial_result["effect_verified"] = checks[trial_result["case"]]
    passed = (all(checks.values()) and not any(t["manual_actions"] for t in paired["full"])
              and not paired["naive"][0]["manual_actions"])
    report = {"scope": NOTICE, "fixtures": len(paired["full"]), "passed": passed, "summary": summary,
              "scoring": {"main": "One exact tuple per prespecified endpoint. The tiny mean is read from Markdown.",
                          "manual_steps": "Proxy count of repairs: one per incorrect endpoint, missing file or wrong release decision. No human time was measured.",
                          "false_completion": "Marked completed with any wrong result, missing required file or blocking condition.",
                          "timing": "One subprocess per fixture, from launch through publication. Setup and scoring excluded."},
              "runs": paired, "ablations": ablations,
              "boundaries": ["A repeated row can be a valid replicate or a duplicate export. Confirm the sample unit.",
                             "Resolve many-to-many joins by protocol. Removing the first check still leaves stage 5 coverage checks.",
                             "Use comparable filters and measurement units for SQL. A mismatch cannot identify the correct source.",
                             "The exact Spearman path stops at n=9. Larger samples use an asymptotic test.",
                             "A required PNG cannot be supplied by the standard-library SVG renderer."]}
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    print(NOTICE, file=sys.stderr)
    for name, s in summary.items():
        print(f"{name}  results {s['correct_main_results']}/{s['main_results']}  "
              f"files {s['files_present']}/{s['files_required']}  false completions {s['false_completions']}  "
              f"repair steps {s['manual_steps']}  {s['seconds']:.3f}s", file=sys.stderr)
    print(f"ABLATIONS: {sum(checks.values())}/{len(checks)} verified", file=sys.stderr)
    for item in ablations:
        print(f"  {item['guard']} — {item['error_type']} (stage {item['last_stage']}, {item['status']})",
              file=sys.stderr)
    if not passed:
        raise SystemExit(1)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--worker":
        mode, folder, case = sys.argv[2:]
        if mode == "naive":
            naive(Path(folder))
        elif mode == "ablate":
            without_guard(Path(folder), case)
        else:
            raise SystemExit("Unknown worker mode")
    else:
        main()
