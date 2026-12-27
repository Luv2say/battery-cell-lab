import sys; sys.dont_write_bytecode = True

import argparse
import codecs
import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal
from fractions import Fraction
from functools import lru_cache
from index_batches import atomic, digest, load, run_stage, sqlite_rows, xlsx_rows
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
        require(batch.get("table") == (feed.get("sheet") or feed.get("table")), "Source table name changed")
        if feed.get("sheet") is not None:
            rows = xlsx_rows(ctx.source(name), feed["sheet"])
            require(batch["codec"] == "xlsx" and not batch["bom"], "Incorrect workbook attribution")
            bom = False
        elif feed.get("table") is not None:
            rows = sqlite_rows(ctx.source(name), feed["table"])
            require(batch["codec"] == "sqlite" and not batch["bom"], "Incorrect database attribution")
            bom = False
        else:
            raw = ctx.source(name).read_bytes()
            marks = ((codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be"),
                     (codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"),
                     (codecs.BOM_UTF16_BE, "utf-16-be"))
            marked = next((encoding for prefix, encoding in marks if raw.startswith(prefix)), None)
            chosen = None if feed["codec"] == "auto" else codecs.lookup(feed["codec"]).name
            if chosen == "utf-8-sig":
                chosen = "utf-8"
            if marked:
                require(not chosen or chosen in (marked, marked.rsplit("-", 1)[0]), "Source BOM conflicts with codec")
            if not marked and not chosen:
                try:
                    raw.decode("utf-8")
                    chosen = "utf-8"
                except UnicodeDecodeError:
                    chosen = "gb18030"
                    decoded_text = raw.decode(chosen)
                    require(re.search("[\u3400-\u9fff]", decoded_text) and decoded_text.encode(chosen) == raw,
                            "Unverified automatic encoding")
            require(batch["codec"] == (marked or chosen), "Incorrect source encoding")
            text = raw.decode(batch["codec"])
            bom = marked is not None
            require(bom == batch["bom"], "BOM detection mismatch")
            reader = csv.reader(io.StringIO(text[int(bom):], newline=""),
                                delimiter=feed["separator"], strict=True)
            rows = list(reader)
        require(len(rows) == 1 + len(batch["rows"]), "An unregistered source row appeared")
        columns = batch["header"]
        require(len(columns) == len(set(columns)) and all(columns), "Repaired headers must be unique")
        for line, cells in enumerate(rows):
            require(len(cells) == len(columns), "Source row width mismatch")
            if line:
                data = batch["rows"][line - 1]
                require(set(data) == set(columns) and any(data.values()), "Empty or malformed repaired row")
                require([data[k] for k in columns] != columns, "Repeated header inside source data")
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
                    elif action == "fullwidth":
                        match = re.search(r"[．＋－＜＞＝，\u3000]", value)
                        require(match, f"Missing fullwidth symbol at {origin}")
                        start = match.start()
                        char = " " if match[0] == "\u3000" else chr(ord(match[0]) - 0xFEE0)
                        correct = value[:start] + char + value[start + 1:]
                    elif action == "trim":
                        require("\u3000" not in value, "Missing fullwidth space repair")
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
                require(not re.search("[０-９．＋－＜＞＝，\u3000\ufeff\u200b\u200c\u200d\u2060\ufffd\x00]", final)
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


def decimal_places(value):
    """Number of digits after the point in a terminating reduced fraction, else None."""
    rest = value.denominator
    twos = (rest & -rest).bit_length() - 1
    rest >>= twos
    fives = 0
    while rest % 5 == 0:
        rest //= 5
        fives += 1
    return max(twos, fives) if rest == 1 else None


def fixed_digits(integer, places):
    digits = format(Decimal(abs(integer)), "f")
    if places > 0:
        digits = digits.zfill(places + 1)
        digits = digits[:-places] + "." + digits[-places:]
    elif integer:
        digits += "0" * -places
    return ("-" if integer < 0 else "") + digits


def verify_number(value, spec):
    """Rebuild exact text and display using integer rounding on the source fraction."""
    n = decimal_places(value)
    exact = (fixed_digits(value.numerator * 10 ** n // value.denominator, n) if n is not None
             else f"{Decimal(value.numerator):f}/{Decimal(value.denominator):f}")
    if "decimals" not in spec and "significant_digits" not in spec:
        return exact, exact, True, False
    digits = spec.get("significant_digits")
    places = spec.get("decimals")
    if digits is not None:
        order = Decimal(abs(value.numerator)).adjusted() - Decimal(value.denominator).adjusted()
        if value and abs(value) < Fraction(10) ** order:
            order -= 1
        places = digits - order - 1
    units = (abs(value) * Fraction(10) ** places + Fraction(1, 2)) // 1
    if digits is not None and units >= 10 ** digits:
        units //= 10
        places -= 1
    display = fixed_digits(-units if value < 0 else units, places)
    return exact, display, n is not None, Fraction(Decimal(display)) != value


def base_unit(token):
    token = token.strip().replace("μ", "u").replace("µ", "u").replace("℃", "°C").replace("℉", "°F")
    exponent = str.maketrans("⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹−", "+-0123456789-")
    token = re.sub("/l$", "/L", token.translate(exponent).replace("^", ""))
    return token[:-1] + "mol/L" if token in {"M", "mM", "uM", "nM"} else token


def rational_scales():
    # Independent reference bases: microwatt, nanogram, nanogram per kg, millisecond,
    # nanometre, pascal, millijoule and cubic metre. No rounded scale is stored.
    registry = {}
    for family, scales in (
            ("power", {"uW": 1, "mW": 1000, "W": 10**6, "kW": 10**9, "MW": 10**12}),
            ("mass", {"ng": 1, "ug": 1000, "mg": 10**6, "g": 10**9, "kg": 10**12}),
            ("ratio", {"ng/kg": 1, "ug/kg": 1000, "mg/kg": 10**6, "g/kg": 10**9,
                       "ug/g": 10**6, "mg/g": 10**9, "ppm": 10**6, "ppb": 1000, "%": 10**10, "‰": 10**9}),
            ("time", {"ms": 1, "s": 1000, "min": 60000, "h": 3600000, "d": 86400000}),
            ("length", {"nm": 1, "um": 1000, "mm": 10**6, "cm": 10**7, "m": 10**9, "km": 10**12}),
            ("pressure", {"Pa": 1, "hPa": 100, "kPa": 1000, "MPa": 10**6, "bar": 100000, "mbar": 100}),
            ("energy", {"mJ": 1, "J": 1000, "kJ": 10**6, "MJ": 10**9}),
            (("length", 3), {"uL": Fraction(1, 10**9), "mL": Fraction(1, 10**6), "L": Fraction(1, 1000)})):
        for label, amount in scales.items():
            registry[label] = family, Fraction(amount)
    for base in ("g", "mol"):
        for symbol, denom in zip(("", "m", "u", "n"), (1, 1000, 10**6, 10**9)):
            registry[symbol + base + "/L"] = base, Fraction(1, denom)
    for symbol in ("m", "km", "cm", "mm", "um", "nm"):
        metres = registry[symbol][1] / 10**9
        for power in (-3, -2, 2, 3):
            for suffix in {str(power), format(power, "+d")}:
                key = symbol + suffix
                registry[key] = ("length", power), metres ** power
                for mass in ("g", "mg", "ug", "ng", "kg"):
                    registry[mass + "/" + key] = ("mass_area", power), registry[mass][1] / metres ** power
    return registry


REFERENCE_UNITS = rational_scales()
UNITLESS = {"1", "dimensionless", "unitless", "ratio", "pH", "count"}
# For each temperature scale store kelvins per degree and the reading at absolute zero.
TEMPERATURE_SCALES = {"K": (Fraction(1), Fraction(0)), "°C": (Fraction(1), Fraction(-27315, 100)),
                      "°F": (Fraction(5, 9), Fraction(-45967, 100))}
REFERENCE_LABELS = set(REFERENCE_UNITS).union(UNITLESS, TEMPERATURE_SCALES, {"℃", "℉", "M", "nM", "mM", "uM"})
VERIFY_NUMBER = r"[+-]?(?:[0-9]*\.[0-9]+|[0-9]+\.?[0-9]*)(?:[eE][-+]?[0-9]+)?"


def rational_map(unit, spec):
    """Compute target units per source unit and target origin from reference bases."""
    left, right = base_unit(unit), base_unit(spec["to"])
    if not left:
        return "no_unit"
    if left == right:
        return Fraction(1), Fraction(0)
    if left in TEMPERATURE_SCALES and right in TEMPERATURE_SCALES:
        a, zero_a = TEMPERATURE_SCALES[left]
        b, zero_b = TEMPERATURE_SCALES[right]
        return a / b, zero_b - zero_a * a / b
    if left in REFERENCE_UNITS and right in REFERENCE_UNITS:
        a, x = REFERENCE_UNITS[left]
        b, y = REFERENCE_UNITS[right]
        if a == b:
            return x / y, Fraction(0)
        if {a, b} == {"g", "mol"}:
            if "mass" not in spec:
                return "needs_mass"
            return x / y * ratio(spec["mass"]) ** (1 if a == "mol" else -1), Fraction(0)
    if left not in REFERENCE_LABELS or right not in REFERENCE_LABELS:
        for name, rule in spec.get("conversions", {}).items():
            if base_unit(name) == left:
                return ratio(rule["factor"]), ratio(rule["offset"])
    return "incompatible_unit"


@lru_cache(maxsize=256)
def audit_suffixes(custom):
    labels = REFERENCE_LABELS.union(custom)
    labels.update([s.replace("u", u) for s in labels for u in "µμ" if "u" in s])
    labels.update([s[:-1] + "l" for s in labels if s.endswith("/L")])
    # Match repeated units at component ends, including within bracketed intervals.
    choices = [r"(?:[µμkunm]?g/)?[kcmnuµμ]?m(?:\^?[-+]?[32]|[⁺⁻]?[³²])"]
    for name in sorted(labels, key=lambda s: (-len(s), s)):
        choices.append((r"(?<=\s)" if name[0].isdigit() else "") + re.escape(name))
    left = r"(?:(?<=[\]0-9])\s*|(?<=[0-9]\.)\s*|(?i:(?<=^ND)|(?<=\bULOQ)|(?<=\bLOQ)|(?<=\bLOD))\s+)"
    return re.compile(left + "(" + "|".join(choices) + r")(?=\s*(?:\Z|[-±~～至–—,\]]))")


def audit_values(audit, spec, value, width=None, *, limit=False):
    parts = list(value) if isinstance(value, tuple) else [value]
    if width is not None:
        parts.append(width)
    exact, shown, finite, changed = zip(*(verify_number(v, spec) for v in parts))
    audit.update(conversion_exact=str(all(finite)), display_rounded=str(any(changed)),
                 recoverable_from_display=str(not any(changed)))
    if limit:
        audit.update(reading_bound=shown[0], exact_bound=exact[0])
    elif isinstance(value, tuple):
        audit.update(reading="[" + ",".join(shown) + "]", exact_reading="[" + ",".join(exact) + "]")
    else:
        audit.update(reading=shown[0], exact_reading=exact[0])
        if width is not None:
            audit.update(spread=shown[1], exact_spread=exact[1])


def check_measurement(raw, unit, spec, sentinels):
    """Independently reconstruct the numeric source, units, bounds and display audit."""
    audit = dict.fromkeys(("reading", "spread", "reading_bound", "exact_reading", "exact_spread", "exact_bound",
                           "conversion_exact", "display_rounded", "recoverable_from_display", "source_unit", "inline_unit"), "")
    raw = raw.replace("−", "-")
    def exponent(match):
        return "E" + match[1].translate(str.maketrans("⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹", "-+0123456789"))
    raw = re.sub(r"(?<=[0-9])\s*[·×*x]\s*10\s*\^?\s*([-+]?[0-9]+|[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)", exponent, raw)
    definition = spec or {}
    extra = set(definition.get("conversions", {}))
    extra.update(u for u in (definition.get("from"), definition.get("to")) if u)
    suffixes = audit_suffixes(tuple(sorted(extra)))
    declared = [u for u in (unit, definition.get("from")) if u]
    for match in suffixes.finditer(raw):
        token = match[1]
        for reference in declared:
            if base_unit(token) != base_unit(reference):
                audit.update(source_unit=reference, inline_unit=token)
                return ("unit_conflict", "", None, None), ("", None, ""), audit
        if not audit["inline_unit"]:
            audit["inline_unit"] = token
            if not declared:
                declared.append(token)
    unit = audit["inline_unit"] or next(iter(declared), "")
    if not unit and (definition.get("dimensionless") or definition.get("to") in UNITLESS):
        unit = definition["to"]
    audit["source_unit"] = unit
    raw = suffixes.sub("", raw).strip()
    limit = re.fullmatch(rf"([<>]=?|[≤≥])\s*(?:(ULOQ|LOQ|LOD)(?:\s*[:=]\s*({VERIFY_NUMBER}))?|({VERIFY_NUMBER}))",
                         raw, re.I)
    if limit:
        symbol, name, stated, numeric = limit.groups()
        code = (name or "").lower()
        boundary = stated or numeric or definition.get(code)
        bound, target = None, ""
        if boundary is not None:
            tag, _, bound, _ = expected_amount(str(boundary), unit, spec, [])
            if bound is None:
                return ("bound_" + tag, "", None, None), ("", None, ""), audit
            target = spec["to"]
            audit_values(audit, spec, bound, limit=True)
            if rational_map(unit, spec)[0] < 0:
                symbol = {"<": ">", ">": "<", "≤": "≥", "≥": "≤", "<=": ">=", ">=": "<="}[symbol]
        goal = "below_" if symbol.startswith(("<", "≤")) else "above_"
        return (goal + code if code else "censored", "", None, None), (symbol, bound, target), audit
    stats = expected_amount(raw, unit, spec, sentinels)
    if stats[2] is not None:
        audit_values(audit, spec, stats[2], stats[3])
    return stats, ("", None, ""), audit


def expected_amount(raw, unit, spec, sentinels):
    """Derive the exact target reading and spread without using the displayed table."""
    token = raw.upper()
    if token in {"", "NA", "N/A", "NONE", "NULL", "NAN"}:
        return "missing", "", None, None
    if token == "ND":
        return "nd", "", None, None
    if raw in sentinels:
        return "sentinel", "", None, None
    if raw.startswith("[") and raw.endswith("]"):
        pair = [part.strip() for part in raw[1:-1].split(",")]
    else:
        match = re.fullmatch(rf"({VERIFY_NUMBER})\s*[-~～至–—]\s*({VERIFY_NUMBER})", raw)
        pair = list(match.groups()) if match else []
    pieces = pair or [part.strip() for part in raw.split("±")]
    if (len(pieces) > 2 or (pair and len(pair) != 2)
            or not all(re.fullmatch(VERIFY_NUMBER, x) for x in pieces)):
        return "invalid", "", None, None
    zero = ""
    try:
        value = ratio(pieces[0])
        markers = {ratio(mark) for mark in sentinels if re.fullmatch(VERIFY_NUMBER, mark)}
        if value in markers:
            return "sentinel", "", None, None
        if not pair:
            zero = str(int(value == 0))
        second = ratio(pieces[1]) if len(pieces) > 1 else None
    except ValueError:
        return "invalid", zero, None, None
    if pair:
        if second in markers:
            return "sentinel", "", None, None
        if second < value:
            return "reversed_interval", "", None, None
    elif second is not None and second < 0:
        return "negative_spread", zero, None, None
    if spec is None:
        return "unknown_metric", zero, None, None
    transform = rational_map(unit, spec)
    if isinstance(transform, str):
        return transform, zero, None, None
    gain, shift = transform
    value = value * gain + shift
    width = None
    if pair:
        value = tuple(sorted((value, second * gain + shift)))
    elif second is not None:
        width = second * abs(gain)
    values = value if pair else (value,)
    if not (spec.get("allow_rounded_nonterminating") and {"decimals", "significant_digits"}.intersection(spec)):
        if any(decimal_places(v) is None for v in (*values, width) if v is not None):
            return "nonterminating", zero, None, None
    tag = "interval" if pair else "numeric" if value else "zero"
    if "floor" in spec and min(values) < ratio(spec["floor"]):
        tag = "out_of_bounds"
    if "ceiling" in spec and max(values) > ratio(spec["ceiling"]):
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


def verify_lineage(ctx, decoded, ledger, wide):
    actions = ["keep", "repeat", "conflict", "isolate", "superseded"]
    rows = read_rows(ctx, "row_lineage.csv", ["origin", "source_table", "line", "measurements"] + actions +
                     (["destination", "cleaned_row", "kept_at"] if wide else []))
    cells = read_rows(ctx, "cell_lineage.csv", ["origin", "source_table", "line", "column", "field",
                                                    "original", "normalized"])
    repairs = {(e["source"], e["row"], e["field"]): e["before"] for e in reversed(decoded["repairs"])}
    dispositions = defaultdict(Counter)
    links = {}
    for r in ledger:
        address = (r["origin"], r["source_table"], r["line"])
        dispositions[address][r["decision"]] += 1
        if wide:
            link = r["row_decision"], r["kept_at"]
            require(links.setdefault(address, link) == link, "Inconsistent whole-row destination")
    nr = nc = delivered = 0
    for batch in decoded["batches"]:
        for i, data in enumerate(batch["rows"], 1):
            key = batch["source"], batch.get("table") or "", str(i)
            counts = dispositions[key]
            actual = [*key, str(sum(counts.values()))] + [str(counts[k]) for k in actions]
            if wide:
                action, dest = links[key]
                kept = action in {"keep", "conflict"}
                delivered += int(kept)
                actual.extend([action, str(delivered) if kept else "", dest])
            require(list(rows[nr].values()) == actual, "Row lineage disposition mismatch")
            nr += 1
            for j, field in enumerate(batch["header"], 1):
                original = repairs.get((key[0], i, field), data[field])
                require(list(cells[nc].values()) == [*key, str(j), field, original, data[field]], "Cell lineage mismatch")
                nc += 1
    require(nr == len(rows) and nc == len(cells), "Lineage totals differ")
    return {"rows": nr, "cells": nc}


def audit_merges(rows, facts, rules):
    """Prove each link independently, including policy exceptions that are never counted as copies."""
    wide = rules["layout"] == "wide_table"
    policy = rules["dedup"]
    lookup, families = {}, defaultdict(set)
    for pos, row in enumerate(rows):
        label = row["analyte"]
        ref = (row["origin"] + "#" + row["line"], label)
        require(ref not in lookup, "Ambiguous measurement reference")
        lookup[ref] = pos
        identity = tuple(row[k] for k in rules["keys"]) + (label,)
        if not row["qc_block"] and row["qualifier"] != "missing_key" and (wide or row["qualifier"] != "unit_conflict"):
            families[identity].add(pos)
    # Compute group proofs once even for files with many identical copies of the same row.
    equivalent, priority_winners = set(), {}
    order = {name: index for index, name in enumerate(policy["priority"])}
    for identity, group in families.items():
        if len(group) == 1:
            continue
        if len({facts[k] for k in group}) == 1:
            equivalent.add(identity)
        elif not wide and policy["strategy"] in {"authority", "most_complete"}:
            eligible = {k for k in group if facts[k][0] in {"numeric", "zero", "interval"}}
            if policy["strategy"] == "authority":
                ranks = {k: order[rows[k]["authority"]] for k in eligible if rows[k]["authority"] in order}
            else:
                ranks = {k: -int(rows[k]["completeness"]) for k in eligible}
            if ranks:
                best = min(ranks.values())
                leaders = {k for k, rank in ranks.items() if rank == best}
                if len({facts[k] for k in leaders}) == 1:
                    priority_winners[identity] = leaders
    audited = 0
    for i, row in enumerate(rows):
        action = row["decision"]
        if action not in {"repeat", "superseded"}:
            require(not row["kept_at"], "Illegal merge link on an unmerged record")
            continue
        j = lookup.get((row["kept_at"], row["analyte"]))
        require(j is not None and i != j, "Illegal merge target")
        destination = rows[j]
        identity = tuple(row[k] for k in rules["keys"]) + (row["analyte"],)
        group = families[identity]
        require(i in group and j in group and destination.get("row_decision", destination["decision"]) == "keep",
                "Illegal merge across keys, QC blocks or unretained representatives")
        if action == "repeat":
            require(facts[i] == facts[j] and identity in equivalent,
                    "Illegal merge of different exact values, spreads, endpoints, bounds or context")
            require(row["conflict_group"] == destination["conflict_group"] == "0",
                    "Illegal merge inside a conflict group")
        else:
            # Legacy priority selection retains the full disagreement in conflicts.csv.
            # A different value can never pass as an equivalent copy.
            require(not wide and policy["strategy"] in {"authority", "most_complete"}
                    and row["conflict_group"] == destination["conflict_group"] == "1",
                    "Illegal merge without an explicit priority policy")
            require(facts[i][0] in {"numeric", "zero", "interval"} and j in priority_winners.get(identity, ()),
                    "Illegal merge with an unqualified or tied priority winner")
        audited += 1
    return audited


def verify_wide(ctx, decoded, rules, rows, facts, decisions, contested):
    """Independently reconstruct source rows, their exact comparison and the delivered wide table."""
    from index_batches import wide_fields
    header = wide_fields(decoded["batches"], rules)
    saved = read_rows(ctx, "cleaned.csv", header)
    width = len(rules["measures"])
    groups = defaultdict(list)
    data = [item for batch in decoded["batches"] for item in batch["rows"]]
    require(len(data) * width == len(rows), "Wrong number of measurements per summary")
    outcomes = ["isolate"] * len(data)
    links = [""] * len(data)
    for i, source in enumerate(data):
        first = rows[i * width]
        if not first["qc_block"] and first["qualifier"] != "missing_key":
            groups[tuple(source[k] for k in rules["keys"])].append(i)
    for members in groups.values():
        representative = members[0] * width
        if any(facts[r * width:r * width + width] != facts[representative:representative + width] for r in members):
            for r in members:
                outcomes[r] = "conflict"
                contested.update(range(r * width, (r + 1) * width))
            continue
        def rank(r):
            block = rows[r * width:(r + 1) * width]
            return block[0]["origin"], tuple((c["raw_unit"], c["raw_reading"]) for c in block), int(block[0]["line"])
        best = min(members, key=rank)
        keeper = rows[best * width]
        for r in members:
            outcomes[r] = "keep" if r == best else "repeat"
            if r != best:
                links[r] = keeper["origin"] + "#" + keeper["line"]
    delivered = 0
    for r, action in enumerate(outcomes):
        output = dict.fromkeys(header, "")
        output.update(data[r], dedup_flag=action)
        for index in range(r * width, (r + 1) * width):
            cell = rows[index]
            require(cell["row_decision"] == action, "Illegal merge or split of a wide source row")
            invalid = cell["value_state"] == "invalid"
            decisions[index] = ("isolate" if invalid and action != "repeat" else action, links[r])
            name, tag = cell["value_field"], cell["qualifier"]
            to = rules["measures"][cell["analyte"]]["to"]
            if cell["unit_field"]:
                output[cell["unit_field"]] = to
            output[name] = cell["reading"]
            output[name + "_unit"] = to
            output[name + "_status"] = tag
            output[name + "_spread"] = cell["spread"]
            output[name + "_bound_operator"] = cell["bound_operator"]
            output[name + "_bound"] = cell["reading_bound"]
            output[name + "_qc_flag"] = tag if invalid or tag == "out_of_bounds" else ""
        if action in {"keep", "conflict"}:
            require(delivered < len(saved) and saved[delivered] == output,
                    f"Wide export differs from source at delivered row {delivered + 1}")
            delivered += 1
    tally = Counter(outcomes)
    require(len(saved) == delivered and len(data) == delivered + tally["repeat"] + tally["isolate"],
            "Wide source rows do not balance")
    return {"source_rows": len(data), "cleaned_rows": delivered,
            "merged_rows": tally["repeat"], "isolated_rows": tally["isolate"]}


METRIC_FIELDS = ("observations", "measured", "true_zero", "missing", "sentinel", "not_detected",
                 "left_censored", "right_censored", "out_of_bounds", "converted", "unit_conflict",
                 "repeat", "conflict", "isolated")


def metric_summary(rows, rules):
    """Count every incoming measurement once in its own denominator, including excluded observations."""
    summary = {name: dict.fromkeys(METRIC_FIELDS, 0) for name in rules["measures"]}
    for row in rows:
        name = row["analyte"]
        if name not in summary:
            summary[name] = dict.fromkeys(METRIC_FIELDS, 0)
        counts = summary[name]
        tag, op = row["measurement_qualifier"], row["bound_operator"]
        target = row["unit"] or row["bound_unit"]
        counts["observations"] += 1
        counts["measured"] += row["value_state"] == "measured"
        counts["true_zero"] += row["raw_zero"] == "1"
        for key in ("missing", "sentinel", "out_of_bounds", "unit_conflict"):
            counts[key] += tag == key
        counts["not_detected"] += tag == "nd"
        counts["left_censored"] += op.startswith(("<", "≤"))
        counts["right_censored"] += op.startswith((">", "≥"))
        counts["converted"] += bool(target) and base_unit(row["source_unit"]) != base_unit(target)
        counts["repeat"] += row["decision"] == "repeat"
        counts["conflict"] += row["conflict_group"] == "1"
        counts["isolated"] += row["decision"] == "isolate"
    for counts in summary.values():
        n = counts["observations"]
        counts["rates"] = {key: round(counts[key] / n, 8) if n else None for key in METRIC_FIELDS[1:]}
    return summary


def balance(ctx, prior):
    """Reopen the sources and verify repairs, conversions, duplicate groups and row conservation."""
    initial, decoded = ctx.prior(1), ctx.prior(2)
    rules = initial["rules"]
    checked = {"input_files": recheck_inputs(ctx), "text_cells": verify_text(ctx, initial, decoded)}
    axes = rules["keys"]
    wide = rules["layout"] == "wide_table"
    fields = ["origin", "line"] + axes + [
        "analyte", "reading", "spread", "unit", "qualifier", "raw_zero", "raw_reading",
        "raw_unit", "source_table", "value_field", "unit_field", "context", "qc_block", "decision", "kept_at",
        "value_state", "reading_bound", "bound_unit", "bound_operator", "conflict_group", "completeness",
        "authority", "source_row", "exact_reading", "exact_spread", "exact_bound", "conversion_exact",
        "display_rounded", "recoverable_from_display", "source_unit", "inline_unit", "measurement_qualifier"] + (["row_decision"] if wide else [])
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
    originals = {(e["source"], e["row"], e["field"]): e["before"] for e in reversed(decoded["repairs"])}
    facts = []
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
        stats, boundary, audit = check_measurement(raw, unit, spec, rules["sentinels"])
        tag, zero, value, width = stats
        require(row["measurement_qualifier"] == tag, f"Original qualifier differs at {loc}")
        op, bound, target = boundary
        require((row["bound_operator"], row["reading_bound"], row["bound_unit"], row["exact_bound"])
                == (op, audit["reading_bound"], target, audit["exact_bound"]), f"Detection limit mismatch at {loc}")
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
        if stats[0] == "unit_conflict":
            warnings.append({"code": "unit_conflict", "source": source, "row": line, "column": field,
                             "source_table": table, "inline_unit": audit["inline_unit"],
                             "declared_unit": audit["source_unit"], "raw_reading": originals.get((source, line, field), raw),
                             "reason": "Embedded unit disagrees with another unit declaration"})
        if stats[0] == "out_of_bounds":
            warnings.append({"code": "out_of_bounds", "source": source, "row": line, "column": field,
                             "reason": "Outside dictionary range, converted value retained for review"})
        if value is None:
            require(not any(row[k] for k in ("reading", "spread", "unit")), f"Unapproved imputation at {loc}")
        else:
            require(row["unit"] == spec["to"] and row["reading"] == audit["reading"],
                    f"Reading conversion mismatch at {loc}")
            require(row["spread"] == audit["spread"], f"Uncertainty mismatch at {loc}")
            computed += 1
        for key, expected_field in audit.items():
            require(row[key] == expected_field, f"Independent conversion audit differs for {key} at {loc}")
        # Use only independently reconstructed numbers, including both interval endpoints.
        unquantified = value is None and bound is None and not (wide and tag in {"missing", "sentinel", "nd"})
        comparison = {"<=": "≤", ">=": "≥"}.get(op, op)
        fact = (tag, value, width, comparison, bound, target, tuple(sorted(other.items())), (raw, unit) if unquantified else None)
        facts.append(fact)
        if not wide and label and valid and not rejected and tag != "unit_conflict":
            groups[identity + (label,)].append((index, fact))
    checked["audited_links"] = audit_merges(all_rows, facts, rules)
    contested = set()
    extra = {}
    if wide:
        totals = verify_wide(ctx, decoded, rules, all_rows, facts, decisions, contested)
        require(prior.get("row_balance") == totals, "Wide totals differ from source dispositions")
        extra.update(row_balance=totals, conflict_source_rows=len(contested) // len(rules["measures"]))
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
    require(decisions == [(r["decision"], r["kept_at"]) for r in all_rows], "Illegal merge or conflict disposition differs")
    checked["lineage"] = verify_lineage(ctx, decoded, all_rows, wide)
    for output, outcome in (("cleaned.csv", "keep"), ("isolated.csv", "isolate"),
                            ("conflicts.csv", "conflict")):
        if wide and output == "cleaned.csv":
            continue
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
    return {**extra, "counts": counts, "checks": checked, "source_rows": source_count,
            "metric_summary": metric_summary(all_rows, rules),
            "metric_rate_denominator": "All source observations of that analyte before disposition. Rates overlap.",
            "warnings": warnings, "conflict_rows": len(contested), "states": dict(Counter(r["value_state"] for r in all_rows)),
            "qualifiers": dict(Counter(r["qualifier"] for r in all_rows)), "summary": rules["summary"]}


LABELS = {"interval": "Closed interval", "reversed_interval": "Reversed interval endpoints", "zero": "Zero in target units", "numeric": "Nonzero reading within range", "missing": "Unreported",
          "nd": "Undetected", "below_lod": "Below detection limit", "below_loq": "Below quantification limit", "censored": "Censored at a stated threshold",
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


def delivered_count(stats):
    return stats["row_balance"]["cleaned_rows"] if "row_balance" in stats else stats["counts"]["keep"]


def metric_tables(summary):
    from index_batches import markdown_cell
    lines = ["", "## Quality by analyte", "",
             "Each percentage uses all source observations of that analyte before exclusions or duplicate removal. "
             "A dash denotes an empty denominator. Categories overlap.",
             "Measured includes intervals and out-of-range results. True zeros refer to the source scale. "
             "Missing excludes sentinels and nondetects. Converted counts successful changes of unit, including limits.",
             "Conflict counts every member of a contested group, including priority decisions. "
             "Isolation is counted per ledger cell, independently of whole-row exclusions."]
    titles = ("Measured", "True zero", "Missing", "Sentinel", "ND", "Left censored", "Right censored",
              "Out of bounds", "Converted", "Unit conflict", "Repeat", "Conflict", "Isolated")
    for start, stop in ((0, 7), (7, len(titles))):
        lines.extend(["", "| Analyte | Observations | " + " | ".join(titles[start:stop]) + " |",
                      "|---|---:|" + "---:|" * (stop - start)])
        for name, bucket in summary.items():
            values = [markdown_cell(name) or "(unnamed)", str(bucket["observations"])]
            for key in METRIC_FIELDS[start + 1:stop + 1]:
                rate = bucket["rates"][key]
                values.append(f"{bucket[key]} ({rate:.1%})" if rate is not None else "0 (—)")
            lines.append("| " + " | ".join(values) + " |")
    return lines


def report_text(stats, rules, encodings, count_edits, raw_zeros, names):
    from index_batches import markdown_cell
    tally = stats["counts"]
    policies = {"equivalent": "Collapse copies only when converted values, uncertainties and metadata match. Separate all unresolved groups.",
                "most_complete": "Select the valid row with the most populated fields. Separate contradictory ties.",
                "authority": "Select valid readings by declared source priority. Separate ties and unregistered groups.",
                "keep_all": "Retain every valid conflicting measurement. A sample key may have multiple readings."}
    grouping = "The sample key combines " + ", ".join(rules["keys"]) + " with the analyte name. " + policies[rules["dedup"]["strategy"]]
    if "row_balance" in stats:
        totals = stats["row_balance"]
        grouping = ("Wide summary keys are " + ", ".join(rules["keys"]) + ". All cells and context must agree to merge. "
                    "Conflicting rows are delivered in full with dedup_flag=conflict. "
                    f"{totals['source_rows']} source rows = {totals['cleaned_rows']} delivered + "
                    f"{totals['merged_rows']} merged + {totals['isolated_rows']} excluded. "
                    "The following measurement counts include blank and flagged cells.")
    lines = ["# Water monitoring data cleaning record", "",
             f"The {stats['source_rows']} source records contain {tally['total']} analyte measurements. "
             f"The source contains {raw_zeros} measured zeros. Character repairs total {count_edits}.", "",
             f"QC isolated {stats['checks']['qc_rejected']} measurements while preserving their reading states.", "",
             grouping,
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
    metrics = stats["metric_summary"]
    left = sum(group["left_censored"] for group in metrics.values())
    right = sum(group["right_censored"] for group in metrics.values())
    lines += ["", f"Left-censored (below a limit) — {left}. Right-censored (above a limit) — {right}."]
    lines += metric_tables(metrics)
    lines += ["", "## Audit notes", "",
              f"The conflict table contains {stats['conflict_rows']} rows, including resolved cases. These overlap the disposition totals.",
              "Left censoring uses < or ≤ and right censoring uses > or ≥. Read reading_bound with bound_operator and bound_unit.",
              "Range checks and comparisons use exact_reading, exact_spread and exact_bound before display rounding.",
              "conversion_exact records finite decimal conversion. display_rounded records numerical changes. "
              "recoverable_from_display requires lossless inversion from the displayed components alone.",
              f"Verified {stats['checks']['audited_links']} links to retained records. Priority exclusions remain in the conflict table.",
              f"Lineage covers {stats['checks']['lineage']['rows']} source rows "
              f"and {stats['checks']['lineage']['cells']} data cells."]
    if stats["warnings"]:
        lines += ["", "## Items for review", "", "| Item | Count |", "|---|---:|"]
        for reason, count in sorted(Counter(w["reason"] for w in stats["warnings"]).items()):
            lines.append(f"| {reason} | {count} |")
    disagreements = [w for w in stats["warnings"] if w["code"] == "unit_conflict"]
    if disagreements:
        lines += ["", "### Unit disagreements (unit_conflict)", "",
                  "| Source | Sheet / table | Data row | Column | Embedded | Declared | Original |",
                  "|---|---|---:|---|---|---|---|"]
        for warning in disagreements:
            fields = ("source", "source_table", "row", "column", "inline_unit", "declared_unit", "raw_reading")
            lines.append("| " + " | ".join(markdown_cell(str(warning[k])) for k in fields) + " |")
    lines += ["", "## Source verification", ""]
    for entry in encodings:
        mark = "BOM present" if entry["bom"] else "No BOM"
        part = " / " + entry["table"] if entry.get("table") else ""
        lines.append(f"- {entry['source']}{part} uses {entry['codec']} with {mark} and {entry['lines']} data rows.")
    lines += ["", f"An independent pass checked {stats['checks']['text_cells']} cells including headers "
              f"and recalculated {stats['checks']['exact_values']} convertible readings as exact fractions. Source digests matched.",
              "", "## Use in statistics and plots", "",
              "Use reviewed numeric readings and true zeros for point summaries. Check the target scale and QC flags. "
              "Keep intervals as intervals. Censoring bounds cannot serve as point estimates. "
              "Retained conflicts can produce multiple rows per key. Resolve them before aggregating or plotting a single series.",
              "No missing values, sentinels or limits were imputed. The meaning of ± follows the source definition."]
    if stats["summary"]:
        lines += ["", "**Published summary table.** These processing counts do not support individual or population estimates."]
    else:
        lines += ["", "These counts describe data processing only. No individual or population inference was performed."]
    if not delivered_count(stats):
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
    require(prior["warnings"] == ctx.prior(3)["warnings"], "Warnings changed after source verification")
    require(metric_summary(rows, rules) == prior["metric_summary"], "Metric summary differs from verified ledger")
    if rules["layout"] == "wide_table":
        by_source = {}
        for cell in rows:
            key, action = cell["source_row"], cell["row_decision"]
            require(by_source.setdefault(key, action) == action, "Inconsistent summary destinations")
        destinations = Counter(by_source.values())
        with (ctx.work / "cleaned.csv").open(encoding="utf-8", newline="") as stream:
            n = sum(1 for _ in csv.DictReader(stream, strict=True))
        require(n == destinations["keep"] + destinations["conflict"] and
                prior["conflict_source_rows"] == destinations["conflict"] and
                prior["source_rows"] == len(by_source) == n + destinations["repeat"] + destinations["isolate"] and
                prior["row_balance"] == dict(source_rows=len(by_source), cleaned_rows=n,
                                             merged_rows=destinations["repeat"], isolated_rows=destinations["isolate"]),
                "Wide row balance differs from verified tables")
    dispositions = Counter(row["decision"] for row in rows)
    if (dict(Counter(row["qualifier"] for row in rows)) != prior["qualifiers"]
            or len(rows) != prior["counts"]["total"]
            or any(dispositions[k] != prior["counts"].get(k, 0) for k in ("keep", "repeat", "conflict", "isolate", "superseded"))):
        raise ValueError("Delivery counts differ from the verified record")
    zero_count = sum(r["raw_zero"] == "1" for r in rows)
    with (ctx.work / "repairs.jsonl").open(encoding="utf-8") as stream:
        reasons = Counter(json.loads(line)["cause"] for line in stream)
    encodings = [dict(source=b["source"], codec=b["codec"], table=b.get("table"), bom=b["bom"], lines=len(b["rows"]))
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
            "uncertainty": [] if delivered_count(prior) else ["No usable measurements. Review the dictionary, conflicts and exclusions."],
            "imputed": 0, "population_inference": False}


def main():
    parser = argparse.ArgumentParser(description="Verify stage four and publish against its receipt in stage five.")
    from index_batches import add_paths, path_arguments
    add_paths(parser)
    parser.add_argument("--sandbox", default="/", help="Sandbox root containing input and app")
    parser.add_argument("--stage", type=int, choices=(4, 5), help="Run only the selected stage with full prerequisite checks")
    parser.add_argument("--finalize-values", type=str, help="Computed top-level contract values in JSON")
    options = parser.parse_args()
    arguments = path_arguments(options)
    if options.stage in (None, 4):
        run_stage(4, balance, arguments)
    if options.stage in (None, 5):
        if options.finalize_values:
            arguments.extend(["--finalize-values", options.finalize_values])
        run_stage(5, release, arguments)


if __name__ == "__main__":
    main()
