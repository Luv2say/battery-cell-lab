import sys; sys.dont_write_bytecode = True

import csv
import io
import json
import math
import re
from collections import Counter
from decimal import Decimal

from map_feeds import atomic, get_tables, run_stage, save
from trace_keys import absent, failed, field_owners, key_tuple, source_roles


DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")


def reading_issue(text):
    token = text.strip()
    if absent(token):
        return "missing_value"
    if not DECIMAL.fullmatch(token):
        return "invalid_value"
    number = float(token)
    if not math.isfinite(number) or (number == 0 and not Decimal(token).is_zero()):
        return "invalid_value"
    return None


def local_issues(name, row, key, plan, owners):
    reasons = []
    if any(absent(value) for value in key):
        reasons.append("missing_key")
    if failed(row):
        reasons.append("qc_fail")
    value_sheet, value_field = owners.get(plan["value"], (None, None))
    if name == value_sheet:
        issue = reading_issue(row[value_field])
        if issue:
            reasons.append(issue)
    if plan["group"] is not None:
        group_sheet, group_field = owners[plan["group"]]
        if name == group_sheet and absent(row[group_field]):
            reasons.append("missing_group")
    if "unit_column" in plan:
        unit_sheet, unit_field = owners[plan["unit_column"]]
        if name == unit_sheet:
            observed = row[unit_field].strip().replace("µ", "u").replace("μ", "u")
            desired = plan["unit"].strip().replace("µ", "u").replace("μ", "u")
            if observed != desired:
                reasons.append("unit_mismatch")
    return reasons


def build_index(plan, tables, owners):
    groups, rejected = {}, []
    for name, fields, _ in source_roles(plan):
        for line, row in enumerate(tables[name], 1):
            key = key_tuple(row, fields)
            note = {"sheet": name, "line": line, "key": list(key),
                    "reasons": local_issues(name, row, key, plan, owners)}
            if "missing_key" in note["reasons"]:
                rejected.append(note)
                continue
            peers = groups.setdefault(key, {})
            if name in peers:
                raise ValueError(f"{name} has a duplicate sample key {key}, preventing a one-to-one join")
            peers[name] = note
    return groups, rejected


def weave(ctx, prior):
    """Join on complete sample keys and record failed quality checks, unmatched rows and invalid readings."""
    plan = prior["plan"]
    if prior["cardinality"]["excess_rows"]:
        raise ValueError("Duplicate sample keys would inflate the denominator. Review the stage 2 key frequencies in cardinality.")
    members = list(source_roles(plan))
    for name, _, _ in members:
        if prior["profiles"][name]["duplicates"]:
            raise ValueError(f"{name} has duplicate keys. Include all fields needed to identify a sample.")
    owners = field_owners(plan, ctx.prior(1)["sheets"])
    tables = get_tables(ctx.raw)
    groups, rejected = build_index(plan, tables, owners)
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    # Namespace source fields to keep reading and stratum separate from analysis columns.
    from safe_data import derive_rows
    specs = plan.get("derive", {})
    derived = list(specs) if isinstance(specs, dict) else [item["name"] for item in specs]
    writer.writerow(["sample_key", "reading", "stratum"] + ["raw." + col for col in owners]
                    + ["derived." + col for col in derived])
    eligible, keys = [], []
    included = 0
    for key, peers in groups.items():
        missing = [name for name, _, _ in members if name not in peers]
        if missing or any(note["reasons"] for note in peers.values()):
            for note in peers.values():
                if missing:
                    note["missing_sheets"] = missing
                    note["reasons"].append("unmatched")
                elif not note["reasons"]:
                    note["reasons"].append("peer_rejected")
                rejected.append(note)
            continue
        linked = {col: tables[name][peers[name]["line"] - 1][source]
                  for col, (name, source) in owners.items()}
        eligible.append(linked)
        keys.append(key)
    for key, linked in zip(keys, derive_rows(eligible, specs)):
        if reading_issue(linked[plan["value"]]):
            for note in groups[key].values():
                note["reasons"].append("invalid_derived_value")
                rejected.append(note)
            continue
        group = linked[plan["group"]].strip() if plan["group"] is not None else "All"
        identifier = json.dumps(key, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        writer.writerow([identifier, linked[plan["value"]].strip(), group]
                        + [linked[col] for col in list(owners) + derived])
        included += 1
    order = {name: pos for pos, (name, _, _) in enumerate(members)}
    rejected.sort(key=lambda entry: (order[entry["sheet"]], entry["line"]))
    source_rows = sum(len(tables[name]) for name in order)
    if included > prior["cardinality"]["common_keys"] or included * len(order) + len(rejected) != source_rows:
        raise ValueError("The exclusions and retained source rows do not account for every joined record")
    atomic(ctx.work / "cleaned.csv", output.getvalue().encode("utf-8"))
    save(ctx.work / "exclusions.json", rejected)
    ctx.pin("cleaned.csv")
    ctx.pin("exclusions.json")
    if not included:
        raise ValueError("No complete sample passed linkage and quality checks. Review exclusions.json in work.")
    tally = Counter(code for entry in rejected for code in entry["reasons"])
    return {"plan": plan, "included": included, "excluded": len(rejected),
            "source_rows": source_rows, "reason_counts": dict(tally)}


if __name__ == "__main__":
    run_stage(3, weave)
