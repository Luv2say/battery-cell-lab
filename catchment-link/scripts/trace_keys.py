import sys; sys.dont_write_bytecode = True

from collections import defaultdict
from decimal import Decimal
from math import isfinite, prod
import re
from statistics import mean

from inference import normalize_order, required_columns
from map_feeds import IntakeProblem, get_tables, load, run_stage, suggest_link, unit_hint
from safe_data import is_missing as absent, normalize_checks, reading_issue


def key_tuple(row, columns):
    return tuple(row[name].strip() for name in columns)


def failed(row):
    return any(name.strip().lower() == "qc_flag" and value.strip().upper() == "FAIL"
               for name, value in row.items())


def key_fields(names, header, sheet, *, allow_empty=False):
    if names is None:
        names = []
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, list):
        raise ValueError(f"{sheet} has invalid join columns")
    if not names:
        if allow_empty:
            return []
        raise ValueError(f"{sheet} has missing, empty or duplicated join columns")
    if not all(isinstance(k, str) and k in header for k in names) or len(names) != len(set(names)):
        raise ValueError(f"{sheet} has missing, empty or duplicated join columns")
    return names


def source_roles(plan):
    yield plan["anchor"], plan["key"], ""
    for item in plan["attach"]:
        yield item["sheet"], item["on"], item["alias"] + "."


def field_owners(plan, sheets):
    owners = {}
    for name, _, prefix in source_roles(plan):
        for column in sheets[name]["header"]:
            address = prefix + column
            if address in owners:
                raise ValueError(f"An attached table prefix collides with an existing column {address}")
            owners[address] = (name, column)
    return owners


def _analysis_has_endpoints(spec):
    if not isinstance(spec, dict):
        return False
    order = normalize_order(spec)
    if order["kind"] == "exploratory":
        return True
    if order["kind"] == "correlation":
        return bool(order.get("x") and order.get("y"))
    if order["kind"] == "paired_compare" and order.get("before") and order.get("after"):
        return True
    return bool(order.get("value"))


def missing_policy(requested, plan):
    """A source-level numeric filter is safe only if every question requires that measurement."""
    if requested not in ("auto", "per_analysis", "drop_primary_value"):
        raise ValueError("missing_policy must be auto, per_analysis or drop_primary_value")
    if requested != "auto":
        return requested
    if not plan.get("value"):
        return "per_analysis"
    for spec in plan["analyses"]:
        order = normalize_order(spec, plan)
        numeric, _ = required_columns(order)
        if plan["value"] not in numeric:
            return "per_analysis"
    return "drop_primary_value"


def normalize_plan(request, sheets, tables):
    request = dict(request)
    if isinstance(request.get("linkage"), dict):
        request.update(request.pop("linkage"))
    for field, aliases in (("anchor", ("sheet", "source", "data", "file")),
                           ("value", ("y", "y_col", "metric", "outcome")), ("key", ("keys", "join_key", "id")),
                           ("group", ("group_col", "series", "hue", "color", "by"))):
        if field not in request:
            for alias in aliases:
                if alias in request:
                    request[field] = request[alias]
                    break
    if len(sheets) == 1:
        request.setdefault("anchor", next(iter(sheets)))
    request["attach"] = list(request.get("attach", []))
    analyses = request.get("analyses", [])
    exploratory = (str(request.get("mode", "")).strip().lower() == "exploratory"
                   or request.get("exploratory") is True)
    endpoints_declared = (isinstance(analyses, list) and bool(analyses)
                          and all(_analysis_has_endpoints(item) for item in analyses))
    anchor = request.get("anchor")
    if anchor in sheets:
        if "key" not in request or ("value" not in request and not endpoints_declared and not exploratory):
            suggested = suggest_link(anchor, sheets[anchor]["header"], tables[anchor], request.get("value"))
            if "key" not in request:
                keys = suggested["key"]
                if keys and not request["attach"]:
                    # A candidate ID with gaps or repeats is not a reliable row
                    # identifier. Preserve source-line identities until reviewed.
                    observed = [key_tuple(row, keys) for row in tables[anchor]]
                    if len(set(observed)) != len(observed) or any(absent(v) for key in observed for v in key):
                        keys = []
                request["key"] = keys
            if "value" not in request and not endpoints_declared and not exploratory:
                request["value"] = suggested["value"]
    for i, attachment in enumerate(request["attach"]):
        item = {"sheet": attachment} if isinstance(attachment, str) else dict(attachment)
        for alias in ("file", "source", "data"):
            if alias in item:
                item.setdefault("sheet", item[alias])
        if item.get("sheet") in sheets:
            item.setdefault("alias", item["sheet"].split("::")[-1].rsplit(".", 1)[0])
        request["attach"][i] = item
    return request


VALID_CARDINALITY = ("auto", "1:1", "1:m", "m:1")


def compile_link(ctx, sheets, tables=None):
    request = ctx.case.get("linkage")
    if request is None and (ctx.work / "linkage.json").is_file():
        ctx.pin("linkage.json")
        request = load(ctx.work / "linkage.json")
    if not isinstance(request, dict):
        raise ValueError("Define the sample key in linkage or in work/linkage.json")
    tables = get_tables(ctx.raw, ctx.work) if tables is None else tables
    if "analyses" not in request and "analyses" in ctx.case:
        request = dict(request, analyses=ctx.case["analyses"])
    if "mode" not in request and "mode" in ctx.case:
        request = dict(request, mode=ctx.case["mode"])
    if "exploratory" not in request and "exploratory" in ctx.case:
        request = dict(request, exploratory=ctx.case["exploratory"])
    request = normalize_plan(request, sheets, tables)
    anchor = request.get("anchor")
    if anchor not in sheets:
        raise ValueError(f"Anchor table not found {anchor}")
    has_attach = bool(request.get("attach"))
    fields = key_fields(request.get("key"), sheets[anchor]["header"], anchor, allow_empty=not has_attach)
    cardinality = str(request.get("cardinality", "auto")).strip().lower()
    if cardinality not in VALID_CARDINALITY:
        raise ValueError(f"Unsupported join cardinality {cardinality!r}; use one of {VALID_CARDINALITY}")
    mode = str(request.get("mode", "exploratory" if request.get("exploratory") is True else "confirmatory")).strip().lower()
    if mode not in ("confirmatory", "exploratory"):
        raise ValueError(f"Unsupported analysis mode {mode!r}; use 'confirmatory' or 'exploratory'")
    raw_analyses = request.get("analyses", ctx.case.get("analyses", []))
    if not isinstance(raw_analyses, list) or not all(isinstance(v, dict) for v in raw_analyses):
        raise ValueError("Provide analyses as an array of prespecified research questions")
    analyses = [dict(item) for item in raw_analyses]
    if mode == "exploratory" and not analyses:
        analyses = [{"id": "exploratory-summary", "kind": "exploratory"}]
    plan = {"anchor": anchor, "key": fields, "attach": [], "mirrors": [],
            "cardinality": cardinality, "mode": mode,
            "value": request.get("value"), "group": request.get("group"),
            "unit": request.get("unit", ""),
            "analyses": analyses,
            "derive": request.get("derive", ctx.case.get("derive", {}))}
    requested = request.get("missing_policy", ctx.case.get("missing_policy", "auto"))
    plan["requested_missing_policy"] = requested
    plan["missing_policy"] = missing_policy(requested, plan)
    plan["reconcile_checks"] = normalize_checks(request, ctx.case)
    if "sql" in request or "sql" in ctx.case:
        plan["sql"] = request.get("sql", ctx.case.get("sql"))
    if "levels" in request:
        plan["levels"] = request["levels"]
    if not isinstance(plan["unit"], str):
        raise ValueError("Specify the measurement unit as a string")
    active, prefixes = {anchor}, set()
    for link in request.get("attach", []):
        name, alias = link.get("sheet"), link.get("alias")
        if not isinstance(name, str) or name not in sheets or name in active:
            raise ValueError(f"Missing or repeated attachment {name}")
        if not tables[name]:
            raise IntakeProblem("empty_table", name, "No observations available for this attachment")
        if (not isinstance(alias, str) or not alias.strip() or alias != alias.strip()
                or "." in alias or alias in prefixes):
            raise ValueError("Attachment aliases must be unique and nonempty, with no periods")
        on = key_fields(link.get("on", fields), sheets[name]["header"], name)
        if len(on) != len(fields):
            raise ValueError("The attachment and anchor use different numbers of key columns")
        active.add(name)
        prefixes.add(alias)
        plan["attach"].append({"sheet": name, "alias": alias, "on": on})
    reserved = set(active)
    for edge in request.get("mirrors", ctx.case.get("mirrors", [])):
        if isinstance(edge, str):
            edge = {"sheet": edge}
        if not isinstance(edge, dict):
            raise ValueError("Each mirror must name a source table")
        name = edge.get("sheet", edge.get("source"))
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Each mirror must name a source table")
        required = edge.get("required", False)
        if not isinstance(required, bool):
            raise ValueError(f"Mirror {name} requires a boolean required flag")
        origin = edge.get("of", anchor)
        if origin not in active or name in reserved:
            raise ValueError(f"A mirror overlaps an analysis source, is duplicated or lacks a known source {name}")
        reserved.add(name)
        plan["mirrors"].append({"sheet": name, "of": origin, "required": required})
    owners = field_owners(plan, sheets)
    derived = plan["derive"]
    names = set(derived) if isinstance(derived, dict) else {item["name"] for item in derived}
    if names & owners.keys() or names & {"reading", "stratum", "sample_key"}:
        raise ValueError("Derived columns cannot overwrite source or working columns")
    endpoints_declared = bool(plan["analyses"]) and all(_analysis_has_endpoints(item) for item in plan["analyses"])
    if plan["value"] is None:
        if not endpoints_declared and plan["mode"] != "exploratory":
            raise ValueError("Response column not found. Specify value or endpoint columns in analyses.")
    else:
        if plan["value"] not in owners and plan["value"] not in names:
            raise ValueError(f"Response column {plan['value']!r} not found. Check attachment alias prefixes.")
    if plan["group"] is not None and plan["group"] not in owners:
        raise ValueError(f"Grouping column {plan['group']!r} not found. Check attachment alias prefixes.")
    if plan["value"] is not None and plan["value"] == plan["group"]:
        raise ValueError("The response and grouping columns must differ")
    # Earlier plans may refer to the working aliases. Resolve all other fields
    # against raw headers or explicitly declared formulas before cleaning rows.
    available = set(owners) | names | {"reading", "stratum"}
    for index, spec in enumerate(analyses, 1):
        numeric, labels = required_columns(normalize_order(spec, plan))
        missing = set(numeric + labels) - available
        if missing:
            analysis = spec.get("id", f"test-{index}")
            raise IntakeProblem("missing_column", anchor,
                                f"Analysis {analysis} refers to unknown columns " + ", ".join(sorted(missing)))
    unit_col = request.get("unit_column")
    if unit_col is None and plan["value"] in owners:
        home = owners[plan["value"]][0]
        candidates = [q for q, (name, col) in owners.items()
                      if name == home and col.strip().lower() in ("unit", "units", "单位")]
        if len(candidates) > 1:
            raise ValueError("Multiple possible unit columns found. Specify unit_column.")
        unit_col = candidates[0] if candidates else None
    if unit_col is not None:
        if unit_col in owners and not plan["unit"].strip():
            home, column = owners[unit_col]
            units = {r[column].strip() for r in tables[home] if not absent(r[column])}
            if len(units) == 1:
                plan["unit"] = units.pop()
        if unit_col not in owners or not plan["unit"].strip():
            raise ValueError("Row-specific units require a valid unit_column and target unit")
        plan["unit_column"] = unit_col
    elif not plan["unit"] and plan["value"] in owners:
        home, column = owners[plan["value"]]
        plan["unit"] = unit_hint(column, [], []).get("unit", "")
    return plan


def describe(rows, header, keys):
    locations = defaultdict(list)
    missing_keys, rejected = [], []
    missing = dict.fromkeys(header, 0)
    for line, row in enumerate(rows, 1):
        if failed(row):
            rejected.append(line)
        for field in header:
            missing[field] += int(absent(row[field]))
        if keys:
            values = key_tuple(row, keys)
            if any(absent(item) for item in values):
                missing_keys.append(line)
            else:
                locations[values].append(line)
    duplicate = [{"key": list(key), "lines": lines}
                 for key, lines in locations.items() if len(lines) > 1]
    return {"count": len(rows), "missing": missing, "qc_fail": rejected, "key_fields": keys,
            "missing_keys": missing_keys, "duplicates": duplicate, "unique_keys": len(locations)}, locations


def compare_unkeyed(origin, copy, columns, tables, diffs):
    """Compare common-column multisets without discarding repeated measurements or leading zeros."""
    summaries, numeric = {}, set()
    for field in columns:
        summaries[field] = summary = {}
        for label, table in (("source", origin), ("mirror", copy)):
            values = [row[field] for row in tables[table] if not absent(row[field])]
            is_numeric = all(not reading_issue(x) and not re.match(r"^[+-]?0\d", x.strip()) for x in values)
            summary[label] = {"n": len(values), "missing_n": len(tables[table]) - len(values),
                              "mean": mean(map(float, values)) if values and is_numeric else None}
        a, b = (summary[k]["mean"] for k in ("source", "mirror"))
        summary["difference"] = None
        if a is not None and b is not None:
            numeric.add(field)
            delta = b - a
            if isfinite(delta):
                summary["difference"] = delta
            else:
                summary["difference_error"] = "Difference outside the finite numeric range"

    def index(table):
        rows = defaultdict(list)
        for line, row in enumerate(tables[table], 1):
            token = tuple(Decimal(row[k].strip()) if k in numeric and not absent(row[k]) else row[k]
                          for k in columns)
            rows[token].append(line)
        return rows

    left, right = index(origin), index(copy)
    for token in sorted(left.keys() | right.keys(), key=repr):
        a, b = left.get(token, []), right.get(token, [])
        if len(a) != len(b):
            example = tables[origin][a[0] - 1] if a else tables[copy][b[0] - 1]
            diffs.append({"kind": "row_multiplicity", "row": {k: example[k] for k in columns},
                          "source_count": len(a), "mirror_count": len(b), "difference": len(b) - len(a),
                          "source_lines": a, "mirror_lines": b})
    return {"of": origin, "method": "row_multiset", "columns": columns, "summaries": summaries,
            "identical": not diffs, "differences": diffs, "source_rows": len(tables[origin]),
            "mirror_rows": len(tables[copy]), "common_keys": 0,
            "common_rows": sum(min(len(v), len(right.get(k, []))) for k, v in left.items())}


def inspect_copy(origin, copy, tables, sheets, profiles, indices):
    source_fields = set(sheets[origin]["header"])
    replica_fields = set(sheets[copy]["header"])
    diffs = []
    if source_fields != replica_fields:
        diffs.append({"kind": "schema", "key": [], "absent": sorted(source_fields - replica_fields),
                      "extra": sorted(replica_fields - source_fields)})
    if not profiles[origin]["key_fields"]:
        return compare_unkeyed(origin, copy, sorted(source_fields & replica_fields), tables, diffs)
    for name in (origin, copy):
        for line in profiles[name]["missing_keys"]:
            incomplete = key_tuple(tables[name][line - 1], profiles[name]["key_fields"])
            diffs.append({"kind": "missing_key", "sheet": name, "line": line, "key": list(incomplete)})
        for duplicate in profiles[name]["duplicates"]:
            diffs.append(dict(duplicate, kind="duplicate_key", sheet=name))
    for key in sorted(set(indices[origin]) | set(indices[copy])):
        left = indices[origin].get(key, [])
        right = indices[copy].get(key, [])
        if not left or not right:
            diffs.append({"kind": "only_source" if left else "only_mirror", "key": list(key),
                          "lines": left or right})
        elif len(left) == len(right) == 1:
            a, b = tables[origin][left[0] - 1], tables[copy][right[0] - 1]
            changes = {field: {"source": a[field], "mirror": b[field]}
                       for field in sorted(source_fields & replica_fields) if a[field] != b[field]}
            if changes:
                diffs.append({"kind": "changed", "key": list(key), "fields": changes,
                              "source_line": left[0], "mirror_line": right[0]})
    return {"of": origin, "method": "keyed", "identical": not diffs, "differences": diffs,
            "source_rows": len(tables[origin]), "mirror_rows": len(tables[copy]),
            "common_keys": len(set(indices[origin]) & set(indices[copy]))}


def join_cardinality(plan, indices):
    """Predict join size and detect 1:1, 1:m, m:1, single-table or forbidden m:m cardinality."""
    names = [name for name, _, _ in source_roles(plan)]
    requested = plan.get("cardinality", "auto")
    if len(names) == 1:
        anchor = names[0]
        if not plan["key"]:
            row_count = plan.get("_anchor_count", 0)
            return {"sources": names, "common_keys": row_count, "unfiltered_rows": row_count,
                    "excess_rows": 0, "inflated_keys": [], "requested": requested,
                    "detected": "single", "effective": "single", "many_sheet": anchor,
                    "many_to_many": False}
        inflated, projected = [], 0
        for key in sorted(indices[anchor]):
            count = len(indices[anchor][key])
            projected += count
            if count > 1:
                inflated.append({"key": list(key), "multiplicities": {anchor: count},
                                 "rows": count, "many_to_many": False})
        has_dup = bool(inflated)
        detected = "1:m" if has_dup else "1:1"
        effective = detected if requested == "auto" else requested
        return {"sources": names, "common_keys": len(indices[anchor]), "unfiltered_rows": projected,
                "excess_rows": projected - len(indices[anchor]), "inflated_keys": inflated,
                "requested": requested, "detected": detected, "effective": effective,
                "many_sheet": anchor if has_dup else None, "many_to_many": False}
    common = set.intersection(*(set(indices[name]) for name in names))
    inflated, projected = [], 0
    for key in sorted(common):
        counts = {name: len(indices[name][key]) for name in names}
        rows = prod(counts.values())
        projected += rows
        if rows != 1:
            inflated.append({"key": list(key), "multiplicities": counts, "rows": rows,
                             "many_to_many": sum(n > 1 for n in counts.values()) >= 2})
    dup_tables = [name for name in names if any(len(v) > 1 for v in indices[name].values())]
    any_m2m = any(item["many_to_many"] for item in inflated) or len(dup_tables) >= 2
    if any_m2m:
        detected, many_sheet = "m:m", None
    elif not dup_tables:
        detected, many_sheet = "1:1", None
    elif dup_tables == [names[0]]:
        detected, many_sheet = "m:1", names[0]
    else:
        detected, many_sheet = "1:m", dup_tables[0]
    effective = detected if requested == "auto" else requested
    return {"sources": names, "common_keys": len(common), "unfiltered_rows": projected,
            "excess_rows": projected - len(common), "inflated_keys": inflated,
            "requested": requested, "detected": detected, "effective": effective,
            "many_sheet": many_sheet, "many_to_many": detected == "m:m"}


def profile(ctx, prior):
    """Check composite keys, missing values and quality flags. Compare mirrors by key and lock a sample-level join."""
    sheets = prior["sheets"]
    tables = get_tables(ctx.raw, ctx.work)
    plan = compile_link(ctx, sheets, tables)
    keymap = {name: fields for name, fields, _ in source_roles(plan)}
    for edge in plan["mirrors"]:
        keys = keymap[edge["of"]]
        if edge["sheet"] in sheets and keys and set(keys) <= set(sheets[edge["sheet"]]["header"]):
            keymap[edge["sheet"]] = keys
    profiles, indices, reconciliation = {}, {}, {}
    for name, info in sheets.items():
        if len(tables[name]) != info["count"]:
            raise ValueError(f"{name} has a different row count from the source snapshot")
        profiles[name], indices[name] = describe(tables[name], info["header"], keymap.get(name, []))
    for edge in plan["mirrors"]:
        mirror = edge["sheet"]
        origin = edge["of"]
        if mirror in sheets:
            proof = inspect_copy(origin, mirror, tables, sheets, profiles, indices)
        else:
            proof = {"of": origin, "identical": False, "error": f"Mirror source not found: {mirror}",
                     "differences": [{"kind": "missing_mirror", "sheet": mirror}],
                     "source_rows": len(tables[origin]), "mirror_rows": None, "common_keys": 0}
        reconciliation[mirror] = dict(proof, required=edge["required"])
    plan["_anchor_count"] = len(tables[plan["anchor"]])
    card = join_cardinality(plan, indices)
    plan.pop("_anchor_count", None)
    plan["detected_cardinality"] = card["detected"]
    plan["effective_cardinality"] = card["effective"]
    plan["many_sheet"] = card["many_sheet"]
    return {"plan": plan, "profiles": profiles, "reconciliation": reconciliation,
            "cardinality": card}


if __name__ == "__main__":
    run_stage(2, profile)
