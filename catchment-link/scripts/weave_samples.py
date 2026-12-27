import sys; sys.dont_write_bytecode = True

import csv
import io
import json
from collections import Counter

from map_feeds import atomic, get_tables, run_stage, save
from safe_data import derive_rows, is_missing as absent, reading_issue
from trace_keys import failed, field_owners, key_tuple, source_roles


def local_issues(name, row, key, plan, owners, *, has_key=True):
    reasons = []
    if has_key and any(absent(value) for value in key):
        reasons.append("missing_key")
    if failed(row):
        reasons.append("qc_fail")
    independent = plan.get("missing_policy") == "per_analysis"
    if not independent and plan.get("value") is not None:
        value_sheet, value_field = owners.get(plan["value"], (None, None))
        if name == value_sheet:
            issue = reading_issue(row[value_field])
            if issue:
                reasons.append(issue)
    if not independent and plan["group"] is not None:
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
        has_key = bool(fields)
        for line, row in enumerate(tables[name], 1):
            key = key_tuple(row, fields) if has_key else (f"row:{line}",)
            note = {"sheet": name, "line": line, "key": list(key),
                    "reasons": local_issues(name, row, key, plan, owners, has_key=has_key)}
            if "missing_key" in note["reasons"]:
                rejected.append(note)
                continue
            peers = groups.setdefault(key, {})
            peers.setdefault(name, []).append(note)
    return groups, rejected


def _validate_cardinality(plan, prior):
    card = prior["cardinality"]
    requested = card.get("requested", plan.get("cardinality", "auto"))
    detected = card.get("detected", "1:1")
    members = list(source_roles(plan))
    if detected == "m:m" or card.get("many_to_many") or any(
            item.get("many_to_many") for item in card.get("inflated_keys", [])):
        raise ValueError(
            "Many-to-many join detected: both sides have duplicate keys on the join key, "
            "preventing a valid join and risking Cartesian denominator inflation."
        )
    if len(members) == 1:
        if requested == "1:1" and prior["profiles"][members[0][0]]["duplicates"]:
            raise ValueError(
                f"{members[0][0]} has duplicate keys, preventing the requested 1:1 join."
            )
        return card.get("effective", detected), card.get("many_sheet")
    if requested == "1:1":
        if card["excess_rows"] or detected != "1:1":
            raise ValueError(
                "Duplicate sample keys would inflate the denominator under the requested 1:1 join. "
                "Review the stage 2 key frequencies in cardinality."
            )
        for name, _, _ in members:
            if prior["profiles"][name]["duplicates"]:
                raise ValueError(f"{name} has duplicate keys. Include all fields needed to identify a sample.")
        return "1:1", None
    if requested == "1:m" and detected not in ("1:1", "1:m"):
        raise ValueError(f"Requested 1:m join conflicts with detected {detected} key multiplicity.")
    if requested == "m:1" and detected not in ("1:1", "m:1"):
        raise ValueError(f"Requested m:1 join conflicts with detected {detected} key multiplicity.")
    return detected, card.get("many_sheet")


def weave(ctx, prior):
    """Join on complete sample keys (1:1, 1:m, m:1, or single-table) and track every exclusion."""
    plan = prior["plan"]
    effective, many_sheet = _validate_cardinality(plan, prior)
    members = list(source_roles(plan))
    owners = field_owners(plan, ctx.prior(1)["sheets"])
    tables = get_tables(ctx.raw, plan)
    groups, rejected = build_index(plan, tables, owners)
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    specs = plan.get("derive", {})
    derived = list(specs) if isinstance(specs, dict) else [item["name"] for item in specs]
    writer.writerow(["sample_key", "reading", "stratum"] + ["raw." + col for col in owners]
                    + ["derived." + col for col in derived])
    row_disambiguate = bool(many_sheet and plan["key"])
    primary_many = many_sheet or members[0][0]
    eligible, records_meta = [], []
    for key, peers in groups.items():
        missing = [name for name, _, _ in members if name not in peers]
        if missing:
            for notes in peers.values():
                for note in notes:
                    note["missing_sheets"] = missing
                    note["reasons"].append("unmatched")
                    rejected.append(note)
            continue
        one_names = [name for name, _, _ in members if name != primary_many]
        one_notes = {name: peers[name][0] for name in one_names}
        many_notes = peers[primary_many]
        if any(note["reasons"] for note in one_notes.values()):
            for note in list(one_notes.values()) + many_notes:
                if not note["reasons"]:
                    note["reasons"].append("peer_rejected")
                rejected.append(note)
            continue
        valid_many = []
        for note in many_notes:
            if note["reasons"]:
                rejected.append(note)
            else:
                valid_many.append(note)
        if not valid_many:
            for note in one_notes.values():
                if not note["reasons"]:
                    note["reasons"].append("peer_rejected")
                rejected.append(note)
            continue
        for many_note in valid_many:
            row_map = {**one_notes, primary_many: many_note}
            linked = {col: tables[name][row_map[name]["line"] - 1][source]
                      for col, (name, source) in owners.items()}
            sample_id = ([*key, f"row:{many_note['line']}"] if row_disambiguate else list(key))
            eligible.append(linked)
            records_meta.append((key, sample_id, many_note, one_notes))
    surviving_by_key = Counter()
    derived_rows = derive_rows(eligible, specs)
    kept_rows, source_lines, reading_issues = [], [], []
    derived_failed_meta = []
    value = plan.get("value")
    independent = plan.get("missing_policy") == "per_analysis"
    for meta, linked in zip(records_meta, derived_rows):
        key, sample_id, many_note, one_notes = meta
        issue = reading_issue(linked[value]) if value is not None else None
        if issue and not independent:
            many_note["reasons"].append("invalid_derived_value")
            rejected.append(many_note)
            derived_failed_meta.append((key, one_notes))
            continue
        surviving_by_key[key] += 1
        lines = {many_note["sheet"]: many_note["line"], **{k: v["line"] for k, v in one_notes.items()}}
        source_lines.append({"key": sample_id, "lines": lines})
        if issue:
            source = owners[value][0] if value in owners else primary_many
            reading_issues.append({"sheet": source, "line": lines[source], "key": sample_id,
                                   "column": value, "reasons": [issue if value in owners else "invalid_derived_value"]})
        reading = linked[value].strip() if value is not None and not issue else ""
        kept_rows.append((sample_id, linked, reading))
    rejected_one_refs = {(entry["sheet"], entry["line"]) for entry in rejected}
    for key, one_notes in derived_failed_meta:
        if surviving_by_key[key] == 0:
            for note in one_notes.values():
                ref = (note["sheet"], note["line"])
                if ref not in rejected_one_refs:
                    note["reasons"].append("invalid_derived_value")
                    rejected.append(note)
                    rejected_one_refs.add(ref)
    included = 0
    for sample_id, linked, reading in kept_rows:
        group = linked[plan["group"]].strip() if plan["group"] is not None else "All"
        if absent(group):
            group = "(missing)"
        identifier = json.dumps(sample_id, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        writer.writerow([identifier, reading, group]
                        + [linked[col] for col in list(owners) + derived])
        included += 1
    order = {name: pos for pos, (name, _, _) in enumerate(members)}
    rejected.sort(key=lambda entry: (order[entry["sheet"]], entry["line"]))
    source_rows = sum(len(tables[name]) for name in order)
    if effective == "1:1" and not many_sheet:
        if included > prior["cardinality"]["common_keys"] or included * len(order) + len(rejected) != source_rows:
            raise ValueError("The exclusions and retained source rows do not account for every joined record")
    else:
        rejected_by_sheet = Counter(entry["sheet"] for entry in rejected)
        if included + rejected_by_sheet[primary_many] != len(tables[primary_many]):
            raise ValueError("The exclusions and retained source rows do not account for every primary-side record")
        if included > prior["cardinality"]["unfiltered_rows"]:
            raise ValueError("Included rows exceed the predicted join cardinality")
    funnel = {"sheet": primary_many, "original_n": len(tables[primary_many]),
              "matched_n": prior["cardinality"]["unfiltered_rows"], "linked_n": included,
              "reading_n": included - len(reading_issues) if value is not None else None}
    # The funnel counts observation-side rows. Lookup rows have their own ledger
    # entries but must not be counted as additional lost observations.
    for entry in rejected:
        at_join = any(code in ("unmatched", "missing_key") for code in entry["reasons"])
        entry["step"] = "linkage" if at_join else "source_quality"
        if entry["sheet"] == primary_many:
            before, after = ("original_n", "matched_n") if at_join else ("matched_n", "linked_n")
            entry["flow"] = {"from_n": funnel[before], "to_n": funnel[after]}
    atomic(ctx.work / "cleaned.csv", output.getvalue().encode("utf-8"))
    save(ctx.work / "exclusions.json", rejected)
    ctx.pin("cleaned.csv")
    ctx.pin("exclusions.json")
    if not included:
        raise ValueError("No complete sample passed linkage and quality checks. Review exclusions.json in work.")
    tally = Counter(code for entry in rejected for code in entry["reasons"])
    return {"plan": plan, "included": included, "excluded": len(rejected),
            "funnel": funnel, "source_lines": source_lines, "reading_issues": reading_issues,
            "source_rows": source_rows, "reason_counts": dict(tally),
            "join_cardinality": effective}


if __name__ == "__main__":
    run_stage(3, weave)
