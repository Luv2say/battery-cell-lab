import sys; sys.dont_write_bytecode = True

import csv
import io
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal, Inexact, InvalidOperation, localcontext

from index_batches import as_decimal, atomic, run_stage


NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?"
AMOUNT = re.compile(rf"({NUMBER})(?:\s*±\s*({NUMBER}))?")
CLOSED = re.compile(rf"(?:\[\s*({NUMBER})\s*,\s*({NUMBER})\s*\]|({NUMBER})\s*(?:~|～|–|—|至|-)\s*({NUMBER}))")
POWER = {"uW": -6, "mW": -3, "W": 0, "kW": 3, "MW": 6}
TOKENS = {"": "missing", "NA": "missing", "N/A": "missing", "NULL": "missing",
          "NONE": "missing", "NAN": "missing", "ND": "nd", "<LOD": "below_lod", "<LOQ": "below_loq"}
PREFIX = {"": 0, "m": -3, "u": -6, "n": -9}
COLUMNS = ["analyte", "reading", "spread", "unit", "qualifier", "raw_zero", "raw_reading",
           "raw_unit", "source_table", "value_field", "unit_field", "context", "qc_block", "decision", "kept_at",
           "value_state", "reading_bound", "bound_unit", "bound_operator", "conflict_group", "completeness",
           "authority", "source_row"]
EXPONENTS = str.maketrans("⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹−", "+-0123456789-")
INLINE_UNIT = re.compile(r"(?<=\d)(?:\s*)?((?:[numkMµμ]?W|°C|℃|K|[numµμ]?(?:g|mol)/[Ll]|"
                         r"(?:[numµμ]?g/)?[cmkuµμ]?m(?:\^?[+\-−]?[23]|[⁻⁺]?[²³])))$")


class Blocked(ValueError):
    """Isolate the current reading and retain the source text and reason."""


def decimal_text(number):
    if not number:
        return "0"
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def unit_name(unit):
    unit = unit.strip().replace("µ", "u").replace("μ", "u").replace("℃", "°C")
    unit = unit.translate(EXPONENTS).replace("^", "")
    return unit[:-1] + "L" if unit.endswith("/l") else unit


def spatial_unit(unit):
    match = re.fullmatch(r"(?:([num]?g)/)?([kcmu]?)m([+-]?[23])", unit)
    if not match:
        return None
    mass, prefix, degree = match.groups()
    power = int(degree) * (-1 if mass else 1)
    scale = {"k": 3, "": 0, "c": -2, "m": -3, "u": -6}[prefix] * power
    if mass:
        scale += PREFIX[mass[:-1]]
    return bool(mass), power, scale


def unit_factor(start, end, spec):
    src, dst = unit_name(start), unit_name(end)
    if not src:
        raise Blocked("no_unit")
    if src == dst:
        return Decimal(1), Decimal(0), Decimal(1)
    if src in POWER and dst in POWER:
        return Decimal(10) ** (POWER[src] - POWER[dst]), Decimal(0), Decimal(1)
    if {src, dst} == {"K", "°C"}:
        return Decimal(1), Decimal("273.15" if src == "°C" else "-273.15"), Decimal(1)
    spatial_a, spatial_b = spatial_unit(src), spatial_unit(dst)
    if spatial_a and spatial_b and spatial_a[:2] == spatial_b[:2]:
        return Decimal(10) ** (spatial_a[2] - spatial_b[2]), Decimal(0), Decimal(1)
    pattern = r"([mun]?)(g|mol)/L"
    a, b = re.fullmatch(pattern, src), re.fullmatch(pattern, dst)
    if not a or not b:
        raise Blocked("incompatible_unit")
    multiplier = Decimal(10) ** (PREFIX[a[1]] - PREFIX[b[1]])
    divisor = Decimal(1)
    if a[2] != b[2]:
        if "mass" not in spec:
            raise Blocked("needs_mass")
        if a[2] == "mol":
            multiplier *= as_decimal(spec["mass"])
        else:
            divisor = as_decimal(spec["mass"])
    return multiplier, Decimal(0), divisor


def parse_number(text):
    try:
        return as_decimal(text)
    except (ValueError, InvalidOperation):
        raise Blocked("invalid") from None


def sentinel(value, markers):
    if value in markers:
        return True
    if not re.fullmatch(NUMBER, value):
        return False
    return any(parse_number(value) == parse_number(item) for item in markers
               if re.fullmatch(NUMBER, item))


def read_value(text, original_unit, spec, markers, record):
    """Read superscript exponents after numbers only. Preserve analyte labels and unit case."""
    text = re.sub(r"(?<=[0-9])\s*[×x·*]\s*10\s*(?:\^\s*)?([⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+|[+−-]?[0-9]+)",
                  lambda m: "e" + m[1].translate(EXPONENTS), text).replace("−", "-")
    inline = INLINE_UNIT.search(text)
    if inline:
        unit = inline[1]
        declared = original_unit or (spec or {}).get("from", "")
        if declared and unit_name(declared) != unit_name(unit):
            raise Blocked("unit_conflict")
        text, original_unit = text[:inline.start()].strip(), unit
    limit = re.fullmatch(rf"([<>]=?|[≤≥])\s*(?:(LOD|LOQ|ULOQ)(?:\s*[:=]\s*({NUMBER}))?|({NUMBER}))",
                         text, re.I)
    if limit:
        op, label, stated, number = limit.groups()
        code = (label or "").lower()
        tag = (("below_" if op[0] in "<≤" else "above_") + code) if label else "censored"
        record["bound_operator"] = op
        value = stated or number or (spec or {}).get(code)
        if value is not None:
            converted = {}
            try:
                translate(str(value), original_unit, spec, [], converted)
            except Blocked as error:
                record["bound_operator"] = ""
                raise Blocked("bound_" + str(error)) from None
            record.update(reading_bound=converted["reading"], bound_unit=converted["unit"])
        return tag
    return translate(text, original_unit, spec, markers, record)


def state_of(entry):
    if entry["bound_operator"]:
        return "censored"
    if entry["qualifier"] == "nd":
        return "not_detected"
    if entry["qualifier"] in ("missing", "sentinel"):
        return "missing"
    return "measured" if entry["reading"] else "invalid"


def translate(text, original_unit, spec, markers, record):
    key = text.upper()
    if key in TOKENS:
        raise Blocked(TOKENS[key])
    if re.fullmatch(rf"<\s*{NUMBER}", text):
        raise Blocked("censored")
    if sentinel(text, markers):
        raise Blocked("sentinel")
    bounds = CLOSED.fullmatch(text)
    if bounds:
        ends = [part for part in bounds.groups() if part is not None]
        pair = [{}, {}]
        tags = [translate(part, original_unit, spec, markers, target) for part, target in zip(ends, pair)]
        if Decimal(pair[0]["reading"]) > Decimal(pair[1]["reading"]):
            raise Blocked("reversed_interval")
        record.update(reading="[" + ",".join(r["reading"] for r in pair) + "]", unit=spec["to"])
        return "out_of_bounds" if "out_of_bounds" in tags else "interval"
    match = AMOUNT.fullmatch(text)
    if not match:
        raise Blocked("invalid")
    if sentinel(match[1], markers):
        raise Blocked("sentinel")
    baseline = parse_number(match[1])
    record["raw_zero"] = "1" if baseline.is_zero() else "0"
    spread = parse_number(match[2]) if match[2] is not None else None
    if spread is not None and spread < 0:
        raise Blocked("negative_spread")
    if spec is None:
        raise Blocked("unknown_metric")
    with localcontext() as arithmetic:
        arithmetic.prec = 12000
        arithmetic.traps[Inexact] = True
        gain, offset, divisor = unit_factor(original_unit or spec.get("from", ""), spec["to"], spec)
        try:
            normalized = baseline * gain / divisor + offset
            error = spread * gain / divisor if spread is not None else None
        except Inexact:
            raise Blocked("nonterminating") from None
        record.update(reading=decimal_text(normalized), unit=spec["to"],
                      spread=decimal_text(error) if error is not None else "")
        if (("floor" in spec and normalized < as_decimal(spec["floor"]))
                or ("ceiling" in spec and normalized > as_decimal(spec["ceiling"]))):
            return "out_of_bounds"
        return "zero" if normalized.is_zero() else "numeric"


def expand(batch, rules):
    keys, long, specs = rules["keys"], rules["long"], rules["measures"]
    used = set(keys)
    if long:
        used.update(long.values())
    else:
        for label, rule in specs.items():
            used.add(rule.get("column", label))
            if "unit_column" in rule:
                used.add(rule["unit_column"])
    authority = rules["dedup"]["authority_column"]
    required = used | set(rules["reject"]) | ({authority} if authority else set())
    missing = sorted(required - set(batch["header"]))
    if missing:
        raise ValueError(f"{batch['source']} lacks columns {missing}")
    for line, row in enumerate(batch["rows"], 1):
        axes = {key: row[key] for key in keys}
        extra = {k: v for k, v in row.items() if k not in used}
        metadata = json.dumps(extra, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        failed = [k for k, markers in rules["reject"].items() if row[k] in markers]
        qc_block = json.dumps(failed, ensure_ascii=False, separators=(",", ":")) if failed else ""
        for label in ([row[long["name"]]] if long else specs):
            rule = specs.get(label)
            value_col = long["amount"] if long else rule.get("column", label)
            unit_col = long.get("scale") if long else rule.get("unit_column")
            raw, scale = row[value_col], row.get(unit_col, "")
            entry = dict(origin=batch["source"], line=str(line), **axes)
            entry.update(source_table=batch.get("table") or "", value_field=value_col, unit_field=unit_col or "",
                         analyte=label, raw_reading=raw, raw_unit=scale, context=metadata,
                         reading="", unit="", spread="", raw_zero="", qc_block=qc_block,
                         decision="isolate", kept_at="", reading_bound="", bound_unit="", bound_operator="",
                         conflict_group="0", authority=row.get(authority, ""),
                         source_row=json.dumps([batch["source"], batch.get("table") or "", line],
                                               ensure_ascii=False, separators=(",", ":")),
                         completeness=str(sum(v.upper() not in TOKENS and v not in rules["sentinels"]
                                              for v in row.values())))
            try:
                entry["qualifier"] = read_value(raw, scale, rule, rules["sentinels"], entry)
            except Blocked as error:
                entry["qualifier"] = str(error)
            if any(v.upper() in TOKENS or v in rules["sentinels"]
                   or (v.startswith("-") and sentinel(v, rules["sentinels"])) for v in axes.values()):
                entry["qualifier"] = "missing_key"
            elif not label:
                entry["qualifier"] = "unknown_metric"
            entry["value_state"] = state_of(entry)
            yield entry


def classify(entries, rules):
    keys = rules["keys"]
    config = rules["dedup"]
    strategy = config["strategy"]
    order = {name: i for i, name in enumerate(config["priority"])}
    eligible = {"numeric", "zero", "interval"}
    by_id = defaultdict(list)
    for record in entries:
        if not record["qc_block"] and record["qualifier"] != "missing_key" and record["analyte"]:
            identity = tuple(record[key] for key in keys + ["analyte"])
            by_id[identity].append(record)
    for candidates in by_id.values():
        candidates.sort(key=lambda item: (item["origin"], item["raw_unit"], item["raw_reading"], int(item["line"])))
        signatures = {(r["reading"], r["spread"], r["unit"], r["context"],
                       r["qualifier"], "" if r["reading"] else r["raw_reading"],
                       "" if r["reading"] else r["raw_unit"]) for r in candidates}
        conflict = len(signatures) > 1
        usable = [r for r in candidates if r["qualifier"] in eligible]
        if conflict:
            for r in candidates:
                r["conflict_group"] = "1"
            if strategy == "keep_all":
                for r in usable:
                    r["decision"] = "keep"
                continue
            leaders = []
            if usable and strategy == "most_complete":
                best = max(int(r["completeness"]) for r in usable)
                leaders = [r for r in usable if int(r["completeness"]) == best]
            elif usable and strategy == "authority":
                best = min(order.get(r["authority"], len(order)) for r in usable)
                leaders = [r for r in usable if order.get(r["authority"]) == best]
            if len({(r["reading"], r["spread"], r["unit"], r["context"]) for r in leaders}) != 1:
                for record in candidates:
                    record["decision"] = "conflict"
                continue
            winner = leaders[0]
            for other in usable:
                if other is not winner:
                    other.update(decision="superseded", kept_at=f"{winner['origin']}#{winner['line']}")
            winner["decision"] = "keep"
        elif usable:
            first = candidates[0]
            first["decision"] = "keep"
            for extra in candidates[1:]:
                extra.update(decision="repeat", kept_at=f"{first['origin']}#{first['line']}")


def write_lineage(ctx, prior, entries):
    source_values = {}
    for edit in prior["repairs"]:
        source_values.setdefault((edit["source"], edit["row"], edit["field"]), edit["before"])
    decisions = defaultdict(list)
    for item in entries:
        decisions[item["origin"], int(item["line"])].append(item)
    rows, cells = io.StringIO(newline=""), io.StringIO(newline="")
    row_log = csv.writer(rows, lineterminator="\n")
    cell_log = csv.writer(cells, lineterminator="\n")
    row_log.writerow(["origin", "source_table", "line", "measurements", "keep", "repeat",
                      "conflict", "isolate", "superseded"])
    cell_log.writerow(["origin", "source_table", "line", "column", "field", "original", "normalized"])
    for batch in prior["batches"]:
        src, table = batch["source"], batch.get("table") or ""
        for i, data in enumerate(batch["rows"], 1):
            found = decisions[src, i]
            counts = Counter(r["decision"] for r in found)
            row_log.writerow([src, table, i, len(found)] +
                             [counts[k] for k in ("keep", "repeat", "conflict", "isolate", "superseded")])
            for j, key in enumerate(batch["header"], 1):
                cell_log.writerow([src, table, i, j, key, source_values.get((src, i, key), data[key]), data[key]])
    for name, buf in [("row_lineage.csv", rows), ("cell_lineage.csv", cells)]:
        atomic(ctx.work / name, buf.getvalue().encode("utf-8"))
        ctx.pin(name)


def align(ctx, prior):
    """Convert readings and uncertainty, then separate copies and conflicts by the full sample key."""
    rules = ctx.prior(1)["rules"]
    entries = [entry for batch in prior["batches"] for entry in expand(batch, rules)]
    if not entries:
        raise ValueError("No measurements")
    classify(entries, rules)
    write_lineage(ctx, prior, entries)
    header = ["origin", "line"] + rules["keys"] + COLUMNS
    for name, decision in (("ledger.csv", None), ("cleaned.csv", "keep"),
                           ("conflicts.csv", "conflict"), ("isolated.csv", "isolate")):
        buf = io.StringIO(newline="")
        writer = csv.DictWriter(buf, fieldnames=header, lineterminator="\n")
        writer.writeheader()
        writer.writerows(r for r in entries if not decision or r["decision"] == decision
                         or (decision == "conflict" and r["conflict_group"] == "1"))
        atomic(ctx.work / name, buf.getvalue().encode())
        ctx.pin(name)
    tally = Counter(r["decision"] for r in entries)
    counts = {name: tally[name] for name in ("keep", "isolate", "repeat", "conflict")}
    if tally["superseded"]:
        counts["superseded"] = tally["superseded"]
    warnings = list(prior["warnings"])
    for row in entries:
        if row["qualifier"] == "out_of_bounds":
            warnings.append({"code": "out_of_bounds", "source": row["origin"], "row": int(row["line"]),
                             "column": row["value_field"], "reason": "Outside dictionary range, converted value retained for review"})
    return {"counts": dict(counts, total=len(entries)), "source_rows": prior["source_rows"], "warnings": warnings}


if __name__ == "__main__":
    run_stage(3, align)
