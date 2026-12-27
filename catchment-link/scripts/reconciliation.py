import sys; sys.dont_write_bytecode = True

"""Audit independent snapshots against a fixed, already-computed set of metrics."""

import json
import math
import sqlite3
from pathlib import Path

from safe_data import read_sql


def metric_value(stats, path):
    """Analysis IDs take precedence over indices, including IDs containing dots."""
    if not isinstance(path, str) or not path:
        raise ValueError("Specify a numeric target path")
    item = stats
    if path.startswith("analyses."):
        tail = path[len("analyses."):]
        matches = [a for a in stats["analyses"] if tail.startswith(a["id"] + ".")]
        if matches:
            item = max(matches, key=lambda a: len(a["id"]))
            path = tail[len(item["id"]) + 1:]
    for field in path.split("."):
        if isinstance(item, list) and field.isdecimal() and int(field) < len(item):
            item = item[int(field)]
        elif isinstance(item, dict) and field in item:
            item = item[field]
        else:
            raise ValueError("Unknown target field " + field)
    if type(item) not in (int, float) or not math.isfinite(item):
        raise ValueError("The target is unavailable or nonnumeric")
    return item


def query_text(ctx, plan, source, sql):
    if not isinstance(source, str) or not source:
        raise ValueError("Specify a SQLite source")
    database, sep, name = source.partition("::")
    if Path(database).suffix.lower() not in (".sqlite", ".db", ".sqlite3"):
        raise ValueError("Expected a registered SQLite file")
    if sep:
        if sql is not None:
            raise ValueError("Choose a named query or an inline SELECT")
        from map_feeds import registered_queries
        queries = registered_queries(ctx.case, plan)
        matches = [q["sql"] for q in queries if q["source"] == database and q.get("name", "query") == name]
        if len(matches) != 1:
            raise ValueError("Expected one registered query named " + source)
        sql = matches[0]
    return ctx.source(database), sql


def sql_audit(ctx, plan, stats, check):
    result = dict(check, kind="sql", status="error", observed=None, expected=None, difference=None,
                  affected=check["target"],
                  next_step="Check the SQLite snapshot, query filters, units and eligible sample keys.")
    try:
        path, sql = query_text(ctx, plan, check["source"], check.get("sql"))
        columns, records = read_sql(path, sql)
        if len(records) != 1:
            raise ValueError(f"Expected one aggregate row, received {len(records)}")
        column = check["column"] or (columns[0] if len(columns) == 1 else None)
        if column not in columns:
            raise ValueError("Specify exactly one existing aggregate column")
        result["column"] = column
        observed = float(records[0][column])
        if not math.isfinite(observed):
            raise ValueError("Nonfinite aggregate")
        result["observed"] = observed
        expected = metric_value(stats, check["target"])
        result["expected"] = expected
        delta = observed - expected
        if not math.isfinite(delta):
            raise ValueError("Difference is outside the finite numeric range")
        result["difference"] = delta
        match = math.isclose(observed, expected, rel_tol=check["rel_tol"], abs_tol=check["abs_tol"])
        result["status"] = "match" if match else "mismatch"
    except (ValueError, TypeError, KeyError, OverflowError, OSError, sqlite3.Error) as error:
        result["error"] = str(error)
    return result


def mirror_audit(name, proof):
    differences = proof.get("differences", [])
    status = "error" if proof.get("error") else "match" if proof["identical"] else "mismatch"
    result = {"id": "mirror/" + name, "kind": "mirror", "source": name,
              "target": proof["of"], "status": status, "required": proof.get("required", False),
              "affected": "conclusions using " + proof["of"],
              "difference": len(differences) if status != "error" else None,
              "next_step": "Check row multiplicities, field types and the snapshot date against the authoritative table."}
    if differences:
        result["example"] = differences[0]
    result["mean_differences"] = {field: summary["difference"]
                                  for field, summary in proof.get("summaries", {}).items()
                                  if summary["difference"] not in (None, 0)}
    if proof.get("error"):
        result["error"] = proof["error"]
    return result


def explain(check):
    severity = "Required" if check["required"] else "Optional"
    detail = f"{severity} {check['kind']} {check['source']} → {check['target']} ({check['status']})"
    if check["status"] == "error":
        detail += ". " + check["error"]
    elif check["kind"] == "sql":
        detail += (f". SQL {check['column']} = {check['observed']}, pipeline = {check['expected']}, "
                   f"difference = {check['difference']} (SQL minus pipeline)")
    else:
        detail += f". Differences = {check['difference']}"
        for field, delta in check["mean_differences"].items():
            detail += f". {field} mean difference = {delta} (mirror minus source)"
        if check.get("example"):
            detail += ". Example " + json.dumps(check["example"], ensure_ascii=False, sort_keys=True)
    if check["status"] != "match":
        detail += f". Review {check['affected']}. {check['next_step']}"
    return detail


def audit(ctx, profiles, stats):
    plan = profiles["plan"]
    checks = [mirror_audit(name, proof) for name, proof in profiles["reconciliation"].items()]
    checks.extend(sql_audit(ctx, plan, stats, spec) for spec in plan.get("reconcile_checks", []))
    issues = [c for c in checks if c["status"] != "match"]
    return {"reconciliation_checks": checks,
            "metrics_reconciled": not any(c["required"] for c in issues),
            "uncertainty": [explain(c) for c in issues if c["required"]],
            "warnings": [explain(c) for c in issues if not c["required"]]}

