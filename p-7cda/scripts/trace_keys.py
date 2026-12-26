import sys; sys.dont_write_bytecode = True

from collections import defaultdict
from decimal import Decimal, InvalidOperation
from math import prod

from map_feeds import get_tables, load, run_stage, suggest_link, unit_hint


BLANKS = {"", "NA", "N/A", "NULL", "NONE", "NAN", "ND", "<LOD", "<LOQ"}


def absent(text):
    token = text.strip()
    if token.upper() in BLANKS:
        return True
    if token.startswith("-"):
        try:
            return Decimal(token) == -999
        except InvalidOperation:
            pass
    return False


def key_tuple(row, columns):
    return tuple(row[name].strip() for name in columns)


def failed(row):
    return any(name.strip().lower() == "qc_flag" and value.strip().upper() == "FAIL"
               for name, value in row.items())


def key_fields(names, header, sheet):
    if isinstance(names, str):
        names = [names]
    if (not isinstance(names, list) or not names or not all(isinstance(k, str) and k in header for k in names)
            or len(names) != len(set(names))):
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


def normalize_plan(request, sheets, tables):
    request = dict(request)
    if isinstance(request.get("linkage"), dict):
        request = dict(request["linkage"])
    for field, aliases in (("anchor", ("sheet", "source", "data", "file")),
                           ("value", ("y", "metric")), ("key", ("keys", "join_key", "id")),
                           ("group", ("series", "hue", "color", "by"))):
        if field not in request:
            for alias in aliases:
                if alias in request:
                    request[field] = request[alias]
                    break
    if len(sheets) == 1:
        request.setdefault("anchor", next(iter(sheets)))
    anchor = request.get("anchor")
    if anchor in sheets:
        if "key" not in request or "value" not in request:
            suggested = suggest_link(anchor, sheets[anchor]["header"], tables[anchor], request.get("value"))
            for key in ("key", "value"):
                request.setdefault(key, suggested[key])
    request["attach"] = list(request.get("attach", []))
    for i, attachment in enumerate(request["attach"]):
        item = {"sheet": attachment} if isinstance(attachment, str) else dict(attachment)
        for alias in ("file", "source", "data"):
            if alias in item:
                item.setdefault("sheet", item[alias])
        if item.get("sheet") in sheets:
            item.setdefault("alias", item["sheet"].split("::")[-1].rsplit(".", 1)[0])
        request["attach"][i] = item
    return request


def compile_link(ctx, sheets, tables=None):
    request = ctx.case.get("linkage")
    if request is None and (ctx.work / "linkage.json").is_file():
        ctx.pin("linkage.json")
        request = load(ctx.work / "linkage.json")
    if not isinstance(request, dict):
        raise ValueError("Define the sample key in linkage or in work/linkage.json")
    tables = get_tables(ctx.raw) if tables is None else tables
    request = normalize_plan(request, sheets, tables)
    anchor = request.get("anchor")
    if anchor not in sheets:
        raise ValueError(f"Anchor table not found {anchor}")
    fields = key_fields(request.get("key"), sheets[anchor]["header"], anchor)
    plan = {"anchor": anchor, "key": fields, "attach": [], "mirrors": [],
            "value": request.get("value"), "group": request.get("group"),
            "unit": request.get("unit", ""),
            "analyses": request.get("analyses", ctx.case.get("analyses", [])),
            "derive": request.get("derive", ctx.case.get("derive", {}))}
    if not isinstance(plan["analyses"], list) or not all(isinstance(v, dict) for v in plan["analyses"]):
        raise ValueError("Provide analyses as an array of prespecified research questions")
    if not isinstance(plan["unit"], str):
        raise ValueError("Specify the measurement unit as a string")
    active, prefixes = {anchor}, set()
    for link in request.get("attach", []):
        name, alias = link["sheet"], link["alias"]
        if name not in sheets or name in active:
            raise ValueError(f"Missing or repeated attachment {name}")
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
    for edge in request.get("mirrors", []):
        if isinstance(edge, str):
            edge = {"sheet": edge}
        name = edge["sheet"]
        origin = edge.get("of", anchor)
        if origin not in active or name not in sheets or name in reserved:
            raise ValueError(f"A mirror overlaps an analysis source, is duplicated or lacks a known source {name}")
        reserved.add(name)
        plan["mirrors"].append({"sheet": name, "of": origin})
    owners = field_owners(plan, sheets)
    derived = plan["derive"]
    names = set(derived) if isinstance(derived, dict) else {item["name"] for item in derived}
    if names & owners.keys() or names & {"reading", "stratum", "sample_key"}:
        raise ValueError("Derived columns cannot overwrite source or working columns")
    if (plan["value"] not in owners and plan["value"] not in names) or (plan["group"] is not None and plan["group"] not in owners):
        raise ValueError("Response or grouping column not found. Check attachment alias prefixes.")
    if plan["value"] == plan["group"]:
        raise ValueError("The response and grouping columns must differ")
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


def inspect_copy(origin, copy, tables, sheets, profiles, indices):
    source_fields = set(sheets[origin]["header"])
    replica_fields = set(sheets[copy]["header"])
    diffs = []
    if source_fields != replica_fields:
        diffs.append({"kind": "schema", "key": [], "absent": sorted(source_fields - replica_fields),
                      "extra": sorted(replica_fields - source_fields)})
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
    return {"of": origin, "identical": not diffs, "differences": diffs,
            "source_rows": len(tables[origin]), "mirror_rows": len(tables[copy]),
            "common_keys": len(set(indices[origin]) & set(indices[copy]))}


def join_cardinality(plan, indices):
    """Predict join size from key frequencies without materializing a Cartesian product."""
    names = [name for name, _, _ in source_roles(plan)]
    common = set.intersection(*(set(indices[name]) for name in names))
    inflated, projected = [], 0
    for key in sorted(common):
        counts = {name: len(indices[name][key]) for name in names}
        rows = prod(counts.values())
        projected += rows
        if rows != 1:
            inflated.append({"key": list(key), "multiplicities": counts, "rows": rows,
                             "many_to_many": sum(n > 1 for n in counts.values()) >= 2})
    return {"sources": names, "common_keys": len(common), "unfiltered_rows": projected,
            "excess_rows": projected - len(common), "inflated_keys": inflated}


def profile(ctx, prior):
    """Check composite keys, missing values and quality flags. Compare mirrors by key and lock a sample-level join."""
    sheets = prior["sheets"]
    tables = get_tables(ctx.raw)
    plan = compile_link(ctx, sheets, tables)
    keymap = {name: fields for name, fields, _ in source_roles(plan)}
    for edge in plan["mirrors"]:
        keys = keymap[edge["of"]]
        if set(keys) <= set(sheets[edge["sheet"]]["header"]):
            keymap[edge["sheet"]] = keys
    profiles, indices, reconciliation = {}, {}, {}
    for name, info in sheets.items():
        if len(tables[name]) != info["count"]:
            raise ValueError(f"{name} has a different row count from the source snapshot")
        profiles[name], indices[name] = describe(tables[name], info["header"], keymap.get(name, []))
    for edge in plan["mirrors"]:
        mirror = edge["sheet"]
        reconciliation[mirror] = inspect_copy(edge["of"], mirror, tables, sheets, profiles, indices)
    return {"plan": plan, "profiles": profiles, "reconciliation": reconciliation,
            "cardinality": join_cardinality(plan, indices)}


if __name__ == "__main__":
    run_stage(2, profile)
