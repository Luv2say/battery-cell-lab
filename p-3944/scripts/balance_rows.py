import sys; sys.dont_write_bytecode = True

import argparse
import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal
from fractions import Fraction
from index_batches import atomic, digest, load, run_stage, sqlite_rows
from pathlib import Path


def require(condition, message):
    if not condition:
        raise ValueError(message)


def recheck_inputs(ctx):
    expected = json.loads(ctx.gate(1).read_text(encoding="utf-8"))["sources"]
    actual = {}
    for file in ctx.raw.rglob("*"):
        if file.is_file():
            actual[file.relative_to(ctx.raw).as_posix()] = hashlib.sha256(file.read_bytes()).hexdigest()
    require(actual == expected, "The original inventory changed")
    return len(expected)


def verify_text(ctx, initial, decoded):
    with (ctx.work / "repairs.jsonl").open(encoding="utf-8") as stream:
        events = [json.loads(line) for line in stream]
    require(events == decoded["repairs"], "The repair log differs from the approved gate")
    trails = defaultdict(list)
    for event in events:
        trails[event["source"], event["row"], event["field"]].append(event)
    require(len(initial["feeds"]) == len(decoded["batches"]), "Decoded file count changed")
    inspected = 0
    for feed, batch in zip(initial["feeds"], decoded["batches"]):
        name = feed["source"]
        require(name == batch["source"], "Batch sequence changed")
        require(batch.get("table") == feed.get("table"), "Source table name changed")
        if feed.get("table") is not None:
            rows = sqlite_rows(ctx.source(name), feed["table"])
            require(batch["codec"] == "sqlite" and not batch["bom"], "Incorrect database attribution")
            bom = False
        else:
            text = ctx.source(name).read_bytes().decode(batch["codec"])
            bom = text.startswith("\ufeff")
            require(bom == batch["bom"], "BOM detection mismatch")
            reader = csv.reader(io.StringIO(text[int(bom):], newline=""),
                                delimiter=feed["separator"], strict=True)
            rows = list(reader)
        require(len(rows) == 1 + len(batch["rows"]), "An unregistered source row appeared")
        columns = batch["header"]
        require(len(columns) == len(set(columns)) and all(columns), "Repaired headers must be unique")
        for line, cells in enumerate(rows):
            require(len(cells) == len(columns), "Source row width mismatch")
            for j, (field, value) in enumerate(zip(columns, cells)):
                origin = (name, line, field)
                if bom and not line and not j:
                    value = "\ufeff" + value
                edits = trails.pop(origin, [])
                if bom and not line and not j:
                    require(edits and edits[0]["cause"] == "bom", "Missing BOM log")
                for change in edits:
                    require(value == change["before"] and value != change["after"], f"Broken repair chain at {origin}")
                    after, action = change["after"], change["cause"]
                    if action == "digits":
                        correct = "".join(str(ord(c) - ord("０")) if "０" <= c <= "９" else c for c in value)
                    elif action == "trim":
                        correct = value.strip()
                    elif action == "invisible":
                        correct = "".join(c for c in value if ord(c) not in {65279, 8203, 8204, 8205, 8288})
                    elif action == "bom":
                        require(line == 0 and j == 0 and bom, "Invalid BOM repair position")
                        correct = value[1:]
                    elif action == "redecode" and feed["fix_mojibake"]:
                        correct = validate_repair(value, after)
                    else:
                        raise ValueError(f"Cannot verify action {action}")
                    require(after == correct, f"Unsupported repair at {origin}")
                    value = after
                final = field if not line else batch["rows"][line - 1][field]
                require(value == final, f"Missing or spurious edit at {origin}")
                require(not re.search("[０-９\ufeff\u200b\u200c\u200d\u2060]", final)
                        and final == final.strip(), f"Unresolved characters at {origin}")
                inspected += 1
    require(not trails, "An edit has no source cell")
    return inspected


def validate_repair(before, after):
    offsets = {0}
    for char in after:
        variants = {char}
        for codec in ("latin-1", "cp1252"):
            try:
                variants.add(char.encode("utf-8").decode(codec))
            except UnicodeDecodeError:
                continue
        offsets = {pos + len(fragment) for pos in offsets for fragment in variants
                   if before.startswith(fragment, pos)}
        require(offsets, "Encoding repair is not reversible")
    require(len(before) in offsets, "Encoding repair covers only part of a cell")
    return after


def ratio(text):
    dec = Decimal(str(text))
    if not dec.is_finite() or abs(dec.as_tuple().exponent) > 2000 or len(dec.as_tuple().digits) > 2000:
        raise ValueError("Number outside supported range")
    return Fraction(dec)


def finite_places(value):
    denom = value.denominator
    for prime in (2, 5):
        while denom % prime == 0:
            denom //= prime
    return denom == 1


def base_unit(token):
    token = token.strip().replace("μ", "u").replace("µ", "u").replace("℃", "°C")
    exponent = str.maketrans("⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹−", "+-0123456789-")
    return re.sub("/l$", "/L", token.translate(exponent).replace("^", ""))


def check_measurement(raw, unit, spec, sentinels):
    """Independently compare detection bounds and measured readings using rational arithmetic."""
    raw = raw.replace("−", "-")
    def exponent(match):
        return "E" + match[1].translate(str.maketrans("⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹", "-+0123456789"))
    raw = re.sub(r"(?<=[0-9])\s*[·×*x]\s*10\s*\^?\s*([-+]?[0-9]+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)", exponent, raw)
    suffix = re.search(r"(?<=[0-9])\s*([μµunmkM]?W|K|℃|°C|[µμunm]?(?:g|mol)/[lL]|"
                       r"(?:[µμunm]?g/)?[kcmuµμ]?m(?:\^?[-+]?[32]|[⁺⁻]?[³²]))$", raw)
    if suffix:
        declared = unit or (spec or {}).get("from")
        if declared and base_unit(declared) != base_unit(suffix[1]):
            return ("unit_conflict", "", None, None), ("", None, "")
        unit, raw = suffix[1], raw[:suffix.start()].strip()
    limit = re.fullmatch(r"([<>]=?|[≤≥])\s*(?:(ULOQ|LOQ|LOD)(?:\s*[:=]\s*)?)?"
                         r"([+-]?(?:[0-9]*\.[0-9]+|[0-9]+\.?[0-9]*)(?:[Ee][-+]?[0-9]+)?)?", raw, re.I)
    if limit and (limit[2] or limit[3]):
        symbol, name, threshold = limit.groups()
        code = (name or "").lower()
        if not name or (threshold is None and raw.upper().endswith(name.upper())) or (
                threshold is not None and re.search(r"[:=]", raw[len(symbol):])):
            boundary = threshold if threshold is not None else (spec or {}).get(code)
            goal = "below_" if symbol.startswith(("<", "≤")) else "above_"
            reason = goal + code if code else "censored"
            bound, target = None, ""
            if boundary is not None:
                tag, _, bound, _ = expected_amount(str(boundary), unit, spec, [])
                if bound is None:
                    return ("bound_" + tag, "", None, None), ("", None, "")
                target = spec["to"]
            return (reason, "", None, None), (symbol, bound, target)
    return expected_amount(raw, unit, spec, sentinels), ("", None, "")


def expected_amount(raw, unit, spec, sentinels):
    """Rebuild units and interval widths from exact source strings."""
    token = raw.upper()
    if token in {"", "NA", "N/A", "NONE", "NULL", "NAN"}:
        return "missing", "", None, None
    marked = {"ND": "nd", "<LOD": "below_lod", "<LOQ": "below_loq"}
    if token in marked:
        return marked[token], "", None, None
    grammar = r"[+-]?(?:[0-9]*\.[0-9]+|[0-9]+\.?[0-9]*)(?:[eE][-+]?[0-9]+)?"
    if raw.startswith("<") and re.fullmatch(grammar, raw[1:].lstrip()):
        return "censored", "", None, None
    if raw in sentinels:
        return "sentinel", "", None, None
    if raw.startswith("[") and raw.endswith("]"):
        pair = [part.strip() for part in raw[1:-1].split(",")]
    else:
        match = re.fullmatch(rf"({grammar})\s*[-~～至–—]\s*({grammar})", raw)
        pair = list(match.groups()) if match else []
    if len(pair) == 2 and all(re.fullmatch(grammar, part) for part in pair):
        endpoints = [expected_amount(part, unit, spec, sentinels) for part in pair]
        for reason, _, amount, _ in endpoints:
            if amount is None:
                return reason, "", None, None
        low, high = (item[2] for item in endpoints)
        if high < low:
            return "reversed_interval", "", None, None
        tag = "out_of_bounds" if any(item[0] == "out_of_bounds" for item in endpoints) else "interval"
        return tag, "", (low, high), None
    pieces = [x.strip() for x in raw.split("±")]
    if len(pieces) > 2 or not all(re.fullmatch(grammar, x) for x in pieces):
        return "invalid", "", None, None
    try:
        value = ratio(pieces[0])
        if any(value == ratio(mark) for mark in sentinels if re.fullmatch(grammar, mark)):
            return "sentinel", "", None, None
    except ValueError:
        return "invalid", "", None, None
    zero = str(int(value == 0))
    try:
        width = ratio(pieces[1]) if len(pieces) > 1 else None
    except ValueError:
        return "invalid", zero, None, None
    if width is not None and width < 0:
        return "negative_spread", zero, None, None
    if spec is None:
        return "unknown_metric", zero, None, None
    left, right = base_unit(unit or spec.get("from", "")), base_unit(spec["to"])
    if not left:
        return "no_unit", zero, None, None
    if left != right:
        if left in ("°C", "K") and right in ("°C", "K"):
            value += Fraction(27315 if right == "K" else -27315, 100)
        elif left.endswith("W") and right.endswith("W"):
            watts = {"uW": Fraction(1, 10**6), "mW": Fraction(1, 1000), "W": Fraction(1),
                     "kW": Fraction(1000), "MW": Fraction(10**6)}
            if left not in watts or right not in watts:
                return "incompatible_unit", zero, None, None
            value *= watts[left] / watts[right]
            if width is not None:
                width *= watts[left] / watts[right]
        else:
            units = {prefix + family + "/L": (family, Fraction(1, denominator))
                     for family in ("mol", "g")
                     for prefix, denominator in zip(["", "m", "u", "n"], [1, 1000, 10**6, 10**9])}
            lengths = {"m": Fraction(1), "km": Fraction(1000),
                       "cm": Fraction(1, 100), "mm": Fraction(1, 1000), "um": Fraction(1, 10**6)}
            for symbol, scale in lengths.items():
                for degree in (-3, -2, 2, 3):
                    for suffix in {str(degree), format(degree, "+d")}:
                        spatial = symbol + suffix
                        units[spatial] = (("length", degree), scale ** degree)
                        for weight, grams in (("g", 1), ("mg", 1000), ("ug", 10**6), ("ng", 10**9)):
                            units[weight + "/" + spatial] = (("mass_area", degree), Fraction(1, grams) / scale ** degree)
            if left not in units or right not in units:
                return "incompatible_unit", zero, None, None
            a, a_scale = units[left]
            b, b_scale = units[right]
            if a != b:
                if isinstance(a, tuple) or isinstance(b, tuple):
                    return "incompatible_unit", zero, None, None
                if "mass" not in spec:
                    return "needs_mass", zero, None, None
                mass = ratio(spec["mass"])
                if a == "mol":
                    a_scale *= mass
                else:
                    b_scale *= mass
            value = value * a_scale / b_scale
            if width is not None:
                width = width * a_scale / b_scale
    if not finite_places(value) or (width is not None and not finite_places(width)):
        return "nonterminating", zero, None, None
    tag = "numeric" if value else "zero"
    if "floor" in spec and value < ratio(spec["floor"]):
        tag = "out_of_bounds"
    if "ceiling" in spec and value > ratio(spec["ceiling"]):
        tag = "out_of_bounds"
    return tag, zero, value, width


def source_items(decoded, rules):
    layout, definitions = rules["long"], rules["measures"]
    excluded = set(rules["keys"])
    excluded.update(layout.values())
    if not layout:
        for label, spec in definitions.items():
            excluded.add(spec.get("column", label))
            excluded.add(spec.get("unit_column"))
    for batch in decoded["batches"]:
        for line, row in enumerate(batch["rows"], 1):
            other = {k: row[k] for k in set(row) - excluded}
            names = [row[layout["name"]]] if layout else list(definitions)
            for label in names:
                spec = definitions.get(label)
                column = layout["amount"] if layout else spec.get("column", label)
                scale = layout.get("scale") if layout else spec.get("unit_column")
                yield (batch["source"], line, row, other, label, row[column], row.get(scale, ""), spec,
                       batch.get("table") or "", column, scale or "")


def read_rows(ctx, name, fields):
    with (ctx.work / name).open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        require(reader.fieldnames == fields, f"Unexpected headers in {name}")
        records = list(reader)
        require(all(None not in r and None not in r.values() for r in records), f"Column count mismatch in {name}")
        return records


def verify_lineage(ctx, decoded, ledger):
    rows = read_rows(ctx, "row_lineage.csv", ["origin", "source_table", "line", "measurements", "keep",
                                                  "repeat", "conflict", "isolate", "superseded"])
    cells = read_rows(ctx, "cell_lineage.csv", ["origin", "source_table", "line", "column", "field",
                                                    "original", "normalized"])
    repairs = {(e["source"], e["row"], e["field"]): e["before"] for e in reversed(decoded["repairs"])}
    dispositions = defaultdict(Counter)
    for r in ledger:
        dispositions[r["origin"], r["source_table"], r["line"]][r["decision"]] += 1
    nr = nc = 0
    for batch in decoded["batches"]:
        for i, data in enumerate(batch["rows"], 1):
            key = batch["source"], batch.get("table") or "", str(i)
            counts = dispositions[key]
            actual = [*key, str(sum(counts.values()))] + [str(counts[k]) for k in list(rows[nr])[4:]]
            require(list(rows[nr].values()) == actual, "Row lineage disposition mismatch")
            nr += 1
            for j, field in enumerate(batch["header"], 1):
                original = repairs.get((key[0], i, field), data[field])
                require(list(cells[nc].values()) == [*key, str(j), field, original, data[field]], "Cell lineage mismatch")
                nc += 1
    require(nr == len(rows) and nc == len(cells), "Lineage totals differ")
    return {"rows": nr, "cells": nc}


def balance(ctx, prior):
    """Reopen the sources and verify repairs, conversions, duplicate groups and row conservation."""
    initial, decoded = ctx.prior(1), ctx.prior(2)
    rules = initial["rules"]
    checked = {"input_files": recheck_inputs(ctx), "text_cells": verify_text(ctx, initial, decoded)}
    axes = rules["keys"]
    fields = ["origin", "line"] + axes + [
        "analyte", "reading", "spread", "unit", "qualifier", "raw_zero", "raw_reading",
        "raw_unit", "source_table", "value_field", "unit_field", "context", "qc_block", "decision", "kept_at",
        "value_state", "reading_bound", "bound_unit", "bound_operator", "conflict_group", "completeness",
        "authority", "source_row"]
    all_rows = read_rows(ctx, "ledger.csv", fields)
    expected = list(source_items(decoded, rules))
    require(len(expected) == len(all_rows) > 0, "Measurement counts do not balance")
    groups = defaultdict(list)
    signed_number = r"-(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?"
    prohibited = {Decimal(mark) for mark in rules["sentinels"] if re.fullmatch(signed_number, mark)}
    decisions = [("isolate", "") for _ in all_rows]
    computed = 0
    config = rules["dedup"]
    warnings = list(decoded["warnings"])
    for index, (row, original) in enumerate(zip(all_rows, expected)):
        source, line, cells, other, label, raw, unit, spec, table, field, scale = original
        loc = f"{source}#{line} {label}"
        require([row[k] for k in ("origin", "line", "analyte", "raw_reading", "raw_unit")]
                == [source, str(line), label, raw, unit], f"Lost source or reading at {loc}")
        require((row["source_table"], row["value_field"], row["unit_field"]) == (table, field, scale),
                f"Incorrect cell source at {loc}")
        identity = tuple(cells[k] for k in axes)
        require(tuple(row[k] for k in axes) == identity and json.loads(row["context"]) == other,
                f"Sample key or metadata changed at {loc}")
        stats, boundary = check_measurement(raw, unit, spec, rules["sentinels"])
        tag, zero, value, width = stats
        op, bound, target = boundary
        require((row["bound_operator"], ratio(row["reading_bound"]) if row["reading_bound"] else None,
                 row["bound_unit"]) == (op, bound, target), f"Detection limit mismatch at {loc}")
        require(json.loads(row["source_row"]) == [source, table, line], f"Incorrect source row at {loc}")
        absent = {"", "NA", "N/A", "NULL", "NONE", "NAN", "ND", "<LOD", "<LOQ"}
        fullness = len(cells) - sum(v.upper() in absent or v in rules["sentinels"] for v in cells.values())
        require(int(row["completeness"]) == fullness and row["authority"] == cells.get(config["authority_column"], ""),
                f"Deduplication decision differs at {loc}")
        valid = all(k.upper() not in {"", "ND", "NA", "N/A", "NAN", "NONE", "NULL", "<LOQ", "<LOD"}
                    and k not in rules["sentinels"]
                    and not (re.fullmatch(signed_number, k) and Decimal(k) in prohibited) for k in identity)
        if not valid:
            tag = "missing_key"
        elif not label:
            tag = "unknown_metric"
        rejected = [column for column in rules["reject"] if cells[column] in rules["reject"][column]]
        require((json.loads(row["qc_block"]) if row["qc_block"] else []) == rejected,
                f"QC exclusion differs at {loc}")
        require(row["qualifier"] == tag and row["raw_zero"] == zero, f"Reading state or zero classification differs at {loc}")
        state = ("censored" if op else "not_detected" if tag == "nd" else
                 "missing" if tag in {"missing", "sentinel"} else "measured" if value is not None else "invalid")
        require(row["value_state"] == state, f"Five-state classification differs at {loc}")
        if tag == "out_of_bounds":
            warnings.append({"code": "out_of_bounds", "source": source, "row": line, "column": field,
                             "reason": "Outside dictionary range, converted value retained for review"})
        if value is None:
            require(not any(row[k] for k in ("reading", "spread", "unit")), f"Unapproved imputation at {loc}")
        else:
            if isinstance(value, tuple):
                require(row["reading"].startswith("[") and row["reading"].endswith("]"), f"Invalid interval at {loc}")
                actual = tuple(ratio(endpoint) for endpoint in row["reading"][1:-1].split(","))
            else:
                actual = ratio(row["reading"])
            require(row["unit"] == spec["to"] and actual == value, f"Reading conversion mismatch at {loc}")
            require((Fraction(Decimal(row["spread"])) if row["spread"] else None) == width,
                    f"Uncertainty mismatch at {loc}")
            computed += 1
        if label and valid and not rejected:
            signature = (tag, value, width, tuple(sorted(other.items())), (raw, unit) if value is None else None)
            groups[identity + (label,)].append((index, signature))
    contested = set()
    for family in groups.values():
        def stable(index):
            loc = all_rows[index]
            return loc["origin"], loc["raw_unit"], loc["raw_reading"], int(loc["line"])
        eligible = {i: s for i, s in family if s[0] in {"numeric", "zero", "interval"}}
        distinct = len({s for _, s in family}) > 1
        if distinct:
            contested.update(i for i, _ in family)
            if config["strategy"] == "keep_all":
                for pos in eligible:
                    decisions[pos] = ("keep", "")
                continue
            selected = []
            if config["strategy"] == "authority":
                for name in config["priority"]:
                    selected = [pos for pos in eligible if all_rows[pos]["authority"] == name]
                    if selected:
                        break
            if config["strategy"] == "most_complete" and eligible:
                ranks = {i: int(all_rows[i]["completeness"]) for i in eligible}
                selected = [pos for pos in eligible if ranks[pos] == max(ranks.values())]
            if len({eligible[pos] for pos in selected}) != 1:
                for pos, _ in family:
                    decisions[pos] = ("conflict", "")
                continue
        else:
            selected = list(eligible)
        if selected:
            best = min(selected, key=stable)
            winner = all_rows[best]
            for pos in eligible:
                decisions[pos] = ("superseded" if distinct else "repeat", winner["origin"] + "#" + winner["line"])
            decisions[best] = ("keep", "")
    require(all(row["conflict_group"] == str(int(pos in contested)) for pos, row in enumerate(all_rows)),
            "Conflict group disagrees with the source")
    require(prior["warnings"] == warnings, "Warnings disagree with the source rows")
    checked["lineage"] = verify_lineage(ctx, decoded, all_rows)
    require(decisions == [(r["decision"], r["kept_at"]) for r in all_rows], "Duplicate or conflict disposition differs")
    for output, outcome in (("cleaned.csv", "keep"), ("isolated.csv", "isolate"),
                            ("conflicts.csv", "conflict")):
        require(read_rows(ctx, output, fields) == [r for pos, r in enumerate(all_rows)
                                                    if r["decision"] == outcome or
                                                    (outcome == "conflict" and pos in contested)],
                "Export differs from row dispositions in " + output)
    tally = Counter(action for action, _ in decisions)
    counts = {k: tally[k] for k in ("keep", "isolate", "repeat", "conflict")}
    if tally["superseded"]:
        counts["superseded"] = tally["superseded"]
    require(sum(counts.values()) == len(expected), "Disposition totals do not balance")
    counts["total"] = len(expected)
    source_count = sum(len(b["rows"]) for b in decoded["batches"])
    require(counts == prior["counts"] and source_count == prior["source_rows"], "Summary count changed")
    checked.update(measurements=len(all_rows), exact_values=computed, allocations=len(decisions),
                   qc_rejected=sum(bool(row["qc_block"]) for row in all_rows),
                   verified_exports=3, no_imputation=True, input_unchanged=True)
    return {"counts": counts, "checks": checked, "source_rows": source_count,
            "warnings": warnings, "conflict_rows": len(contested), "states": dict(Counter(r["value_state"] for r in all_rows)),
            "qualifiers": dict(Counter(r["qualifier"] for r in all_rows)), "summary": rules["summary"]}


LABELS = {"interval": "Closed interval", "reversed_interval": "Reversed interval endpoints", "zero": "Zero in target units", "numeric": "Nonzero reading within range", "missing": "Unreported",
          "nd": "Undetected", "below_lod": "Below detection limit", "below_loq": "Below quantification limit", "censored": "Below stated threshold",
          "sentinel": "Sentinel", "negative_spread": "Negative uncertainty", "unknown_metric": "Unknown analyte",
          "missing_key": "Incomplete sample key", "needs_mass": "Missing molar mass", "incompatible_unit": "No conversion available",
          "invalid": "Unparseable reading", "no_unit": "Unknown source unit", "nonterminating": "No exact finite decimal expansion",
          "out_of_bounds": "Outside dictionary range", "above_uloq": "Above upper quantification limit", "above_loq": "Above quantification limit",
          "above_lod": "Above detection limit", "below_uloq": "Below upper quantification limit", "unit_conflict": "Embedded unit disagrees with dictionary or unit field"}


def file_names(ctx):
    choices = {"cleaned": "cleaned.csv", "conflicts": "conflicts.csv", "isolated": "isolated.csv",
               "ledger": "ledger.csv", "repairs": "repairs.jsonl", "report": "processing.md",
               "row_lineage": "row_lineage.csv", "cell_lineage": "cell_lineage.csv"}
    contract = ctx.case.get("output_contract", {})
    if isinstance(contract, dict) and contract.get("output_filename"):
        override = ctx.case.get("delivery_names", {}).get("cleaned", contract["output_filename"])
        if override != contract["output_filename"]:
            raise ValueError("Cleaned table name conflicts with the output contract")
        choices["cleaned"] = contract["output_filename"]
    choices.update(ctx.case.get("delivery_names", {}))
    if set(choices) != {"cleaned", "conflicts", "isolated", "ledger", "repairs", "report", "row_lineage", "cell_lineage"}:
        raise ValueError("Unknown output identifier")
    if choices["conflicts"] != "conflicts.csv":
        raise ValueError("The conflict table must be named conflicts.csv")
    for label, name in choices.items():
        suffix = {"repairs": ".jsonl", "report": ".md"}.get(label, ".csv")
        if (not isinstance(name, str) or not name.lower().endswith(suffix)
                or any(c in name for c in "/\\:\n\r\x00") or Path(name).name != name or name.startswith(".")):
            raise ValueError(f"Invalid output filename {label}")
    if len(set(v.casefold() for v in choices.values())) != len(choices):
        raise ValueError("Duplicate output filename")
    return choices


def report_text(stats, rules, encodings, count_edits, raw_zeros, names):
    tally = stats["counts"]
    policies = {"equivalent": "Collapse copies only when converted values, uncertainties and metadata match. Separate all unresolved groups.",
                "most_complete": "Select the valid row with the most populated fields. Separate contradictory ties.",
                "authority": "Select valid readings by declared source priority. Separate ties and unregistered groups.",
                "keep_all": "Retain every valid conflicting measurement. A sample key may have multiple readings."}
    lines = ["# Water monitoring data cleaning record", "",
             f"The {stats['source_rows']} source records contain {tally['total']} analyte measurements."
             f"The source contains {raw_zeros} measured zeros. Character repairs total {count_edits}.", "",
             f"QC isolated {stats['checks']['qc_rejected']} measurements while preserving their reading states.", "",
             "The sample key combines " + ", ".join(rules["keys"]) + " with the analyte name. " + policies[rules["dedup"]["strategy"]],
             "Equivalent readings are ranked by path, source unit, reading text and row. Conflicting values are never averaged.", "",
             "The ledger records source_table, value_field and unit_field. Both interval endpoints are converted separately.", "",
             "| Disposition | Measurements | Location |", "|---|---:|---|",
             f"| Retained | {tally['keep']} | {names['cleaned']} |",
             f"| Equivalent copies | {tally['repeat']} | kept_at in {names['ledger']} |",
             f"| Unresolved conflicts | {tally['conflict']} | {names['conflicts']} |",
             f"| Lower priority | {tally.get('superseded', 0)} | kept_at in {names['ledger']} |",
             f"| Isolated | {tally['isolate']} | {names['isolated']} |", "",
             "## Reading states", "", "Counts cover all measurements before disposition. Source and target temperature zeros may refer to different observations.", "",
             "| State | Measurements |", "|---|---:|"]
    for tag, count in sorted(stats["qualifiers"].items()):
        lines.append(f"| {LABELS.get(tag, 'Unverified limit unit or precision')} ({tag}) | {count} |")
    lines += ["", "## Audit notes", "",
              f"The conflict table contains {stats['conflict_rows']} rows, including resolved cases. These overlap the disposition totals.",
              "Limits appear in reading_bound with bound_operator and bound_unit. They are not point measurements.",
              f"Lineage covers {stats['checks']['lineage']['rows']} source rows "
              f"and {stats['checks']['lineage']['cells']} data cells."]
    if stats["warnings"]:
        lines += ["", "## Items for review", "", "| Item | Count |", "|---|---:|"]
        for reason, count in sorted(Counter(w["reason"] for w in stats["warnings"]).items()):
            lines.append(f"| {reason} | {count} |")
    lines += ["", "## Source verification", ""]
    for entry in encodings:
        mark = "BOM present" if entry["bom"] else "No BOM"
        lines.append(f"- {entry['source']} uses {entry['codec']} with {mark} and {entry['lines']} data rows.")
    lines += ["", f"An independent pass checked {stats['checks']['text_cells']} cells including headers "
              f"and recalculated {stats['checks']['exact_values']} convertible readings as exact fractions. Source digests matched.",
              "", "No missing values, sentinels or limits were imputed. The meaning of ± follows the source definition."]
    if stats["summary"]:
        lines += ["", "**Published summary table.** These processing counts do not support individual or population estimates."]
    else:
        lines += ["", "These counts describe data processing only. No individual or population inference was performed."]
    if not tally["keep"]:
        lines += ["", "**No usable readings.** Review the isolated records and conflicting groups."]
    return "\n".join(lines) + "\n"


def release(ctx, prior):
    """Reopen verified tables, report observed counts and verify every deliverable."""
    rules = ctx.prior(1)["rules"]
    names = file_names(ctx)
    if (ctx.work / "field_routes.json").is_file():
        ctx.pin("field_routes.json")
        ctx.routes = load(ctx.work / "field_routes.json")
        if not isinstance(ctx.routes, dict):
            ctx.routes = {}
            raise ValueError("Custom mapping requires a JSON object")
    with (ctx.work / "ledger.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    dispositions = Counter(row["decision"] for row in rows)
    if (dict(Counter(row["qualifier"] for row in rows)) != prior["qualifiers"]
            or len(rows) != prior["counts"]["total"]
            or any(dispositions[k] != prior["counts"][k] for k in ("keep", "repeat", "conflict", "isolate"))):
        raise ValueError("Delivery counts differ from the verified record")
    zero_count = sum(r["raw_zero"] == "1" for r in rows)
    with (ctx.work / "repairs.jsonl").open(encoding="utf-8") as stream:
        reasons = Counter(json.loads(line)["cause"] for line in stream)
    encodings = [dict(source=b["source"], codec=b["codec"], bom=b["bom"], lines=len(b["rows"]))
                 for b in ctx.prior(2)["batches"]]
    report = report_text(prior, rules, encodings, sum(reasons.values()), zero_count, names)
    for role, name in names.items():
        target = ctx.out / name
        if role == "report":
            atomic(target, report.encode("utf-8"))
            if target.read_bytes() != report.encode("utf-8"):
                raise ValueError("Report write failed")
        else:
            original = role + (".jsonl" if role == "repairs" else ".csv")
            atomic(target, (ctx.work / original).read_bytes())
            if digest(target) != ctx.pins[original]:
                raise ValueError(f"Output table digest mismatch for {name}")
    tables = {k: v for k, v in names.items() if k not in ("repairs", "report")}
    return {**prior, "tables": tables, "report": names["report"], "repairs": names["repairs"],
            "artifacts": list(names.values()), "published_sha256": {v: digest(ctx.out / v) for v in names.values()},
            "change_record": {"repairs_by_cause": dict(reasons), "raw_zeros": zero_count,
                              "edits": sum(reasons.values()), "row_log": tables["ledger"]},
            "encodings": encodings, "rules": rules,
            "uncertainty": [] if prior["counts"]["keep"] else ["No usable measurements. Review the dictionary, conflicts and exclusions."],
            "imputed": 0, "population_inference": False}


def main():
    parser = argparse.ArgumentParser(description="Verify stage four and publish against its receipt in stage five.")
    parser.add_argument("--sandbox", default="/", help="Sandbox root containing input and app")
    parser.add_argument("--stage", type=int, choices=(4, 5), help="Run only the selected stage with full prerequisite checks")
    parser.add_argument("--finalize-values", type=str, help="Computed top-level contract values in JSON")
    options = parser.parse_args()
    arguments = ["--sandbox", options.sandbox]
    if options.stage in (None, 4):
        run_stage(4, balance, arguments)
    if options.stage in (None, 5):
        if options.finalize_values:
            arguments.extend(["--finalize-values", options.finalize_values])
        run_stage(5, release, arguments)


if __name__ == "__main__":
    main()
