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


def audit_decode(raw, feed):
    """Identify the codec again from source bytes without using the stage 2 decoder."""
    marks = ((codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be"),
             (codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"),
             (codecs.BOM_UTF16_BE, "utf-16-be"))
    chosen = None if feed["codec"] == "auto" else codecs.lookup(feed["codec"]).name
    if chosen == "utf-8-sig":
        chosen = "utf-8"
    for prefix, encoding in marks:
        if raw.startswith(prefix):
            require(not chosen or chosen in (encoding, encoding.rsplit("-", 1)[0]), "Source BOM conflicts with codec")
            return raw[len(prefix):].decode(encoding), encoding, True
    if chosen:
        return raw.decode(chosen), chosen, False
    for codec in ("utf-8", "gb18030", "cp1252", "latin-1"):
        try:
            text = raw.decode(codec)
        except UnicodeDecodeError:
            continue
        if codec == "gb18030":
            # Common Western unit pairs alone are not evidence of Chinese text.
            units = {bytes((degree, suffix)) for degree, suffixes in ((176, b"CF"), (181, b"gGmMlLsSW"))
                     for suffix in suffixes}
            if text.encode(codec) != raw or not any(
                    0x3400 <= ord(c) <= 0x9fff and c.encode(codec) not in units for c in text):
                continue
        if codec in ("cp1252", "latin-1"):
            require(all(c in "\t\r\n" or (ord(c) >= 32 and ord(c) != 127) for c in text),
                    "Control characters in a single-byte source")
        return text, codec, False
    raise ValueError("Unverified automatic encoding")


def audit_records(ctx, feed, batch, warnings):
    from mend_cells import encoding_warning
    name = feed["source"]
    path = ctx.source(name)
    if feed.get("sheet") is not None:
        rows = xlsx_rows(path, feed["sheet"], skip_blank_rows=feed.get("skip_blank_rows", False),
                         skip_preamble_rows=feed.get("skip_preamble_rows", 0),
                         ragged_rows=feed.get("ragged_rows", "error"), warnings=warnings, source=name,
                         allow_cached_formulas=feed.get("allow_cached_formulas", False))
        require(batch["codec"] == "xlsx" and not batch["bom"], "Incorrect workbook attribution")
    elif feed.get("table") is not None:
        rows = sqlite_rows(path, feed["table"])
        require(batch["codec"] == "sqlite" and not batch["bom"], "Incorrect database attribution")
    else:
        text, used, bom = audit_decode(path.read_bytes(), feed)
        require(batch["codec"] == used and batch["bom"] == bom, "Incorrect source encoding or BOM")
        if feed["codec"] == "auto" and used in {"cp1252", "latin-1"}:
            warnings.append(encoding_warning(name, used))
        stream = io.StringIO(text, newline="")
        reader = csv.reader(stream, delimiter=feed["separator"], strict=True)
        records, begin, first = [], 0, 1
        for cells in reader:
            end = stream.tell()
            records.append((cells, first, text[begin:end].rstrip("\r\n")))
            begin, first = end, reader.line_num + 1
        return records
    return [(cells, i, json.dumps(cells, ensure_ascii=False)) for i, cells in enumerate(rows, 1)]


def verify_text(ctx, initial, decoded):
    from mend_cells import (SKIP_FIELDS, correct as clean_text, date_fields, date_warnings,
                            header_offset, iso_date, numeric_fields, ungroup_numbers)
    with (ctx.work / "repairs.jsonl").open(encoding="utf-8") as stream:
        events = [json.loads(line) for line in stream]
    require(events == decoded["repairs"], "The repair log differs from the approved gate")
    trails = defaultdict(list)
    for event in events:
        trails[event["source"], event["source_table"], event["row"], event["field"]].append(event)
    require(len(initial["feeds"]) == len(decoded["batches"]), "Decoded file count changed")
    warnings, skipped, totals = list(initial["warnings"]), [], Counter()
    rules = initial["rules"]
    numerics = numeric_fields(rules)
    inspected = 0
    for feed, batch in zip(initial["feeds"], decoded["batches"]):
        name = feed["source"]
        table = feed.get("sheet") or feed.get("table")
        require(name == batch["source"] and batch.get("table") == table, "Batch sequence or source table changed")
        records = audit_records(ctx, feed, batch, warnings)
        start = header_offset([r[0] for r in records], feed.get("skip_preamble_rows", 0),
                              feed.get("skip_blank_rows", False), feed.get("sheet") is not None)
        columns = batch["header"]
        require(columns and len(columns) == len(set(columns)) and all(columns), "Repaired headers must be unique")
        dates = date_fields(columns, rules["date_columns"]) if rules.get("normalize_dates") else set()
        skipped_before = len(skipped)
        indices = []
        for pos, (cells, physical, content) in enumerate(records):
            location = dict(source=name, source_table=table or "", raw_line=physical)
            reason = ""
            blank = feed.get("skip_blank_rows") and all(
                not re.search(r"[^\s\ufeff\u200b\u200c\u200d\u2060]", v) for v in cells)
            if pos < start:
                reason = "blank" if blank else "preamble"
            elif pos > start:
                first = next((v.strip().casefold() for v in cells if v.strip()), "")
                if blank:
                    reason = "blank"
                elif any(first.startswith(p.casefold()) for p in feed.get("skip_footer_prefixes", [])):
                    reason = "footer"
                elif len(cells) != len(columns):
                    mode = feed.get("ragged_rows", "error")
                    if mode == "quarantine" or (mode == "pad" and len(cells) > len(columns)):
                        reason = "ragged"
                    else:
                        require(mode == "pad", "Unexpected ragged source row")
                elif feed.get("skip_repeated_headers") and all(
                        clean_text(v, feed["fix_mojibake"], feed.get("allow_replacement_char"))[0] == key
                        for v, key in zip(cells, columns)):
                    reason = "repeated_header"
            if reason:
                if pos == 0 and batch["bom"]:
                    content = "\ufeff" + content
                skipped.append({**location, "raw_line": str(physical), "reason": reason, "raw_content": content})
                continue
            line = 0 if pos == start else len(indices) + 1
            if line:
                indices.append(physical)
                require(line <= len(batch["rows"]), "Unregistered source data row")
                data = batch["rows"][line - 1]
                require(set(data) == set(columns) and any(data.values()), "Empty or malformed repaired row")
                require([data[k] for k in columns] != columns, "Repeated header inside source data")
            else:
                require(len(cells) == len(columns), "Source header width mismatch")
            if len(cells) < len(columns):
                warnings.append({**location, "row": line, "code": "ragged_pad",
                                 "reason": "Padded missing trailing columns with empty strings",
                                 "columns": columns[len(cells):]})
            for j, field in enumerate(columns):
                origin = (name, table or "", line, field)
                edits = trails.pop(origin, [])
                if j >= len(cells):
                    require(edits == [{**location, "row": line, "field": field, "before": "", "after": "",
                                       "cause": "ragged_pad", "absent": True}] and data[field] == "",
                            "Padding audit differs from missing source cells")
                    inspected += 1
                    continue
                value = cells[j]
                if batch["bom"] and pos == 0 and j == 0:
                    value = "\ufeff" + value
                    require(edits and edits[0]["cause"] == "bom", "Missing BOM log")
                for change in edits:
                    require(change["raw_line"] == physical and value == change["before"] and value != change["after"],
                            f"Broken repair chain at {origin}")
                    after, action = change["after"], change["cause"]
                    if action == "digits":
                        expected = "".join(str(ord(c) - ord("０")) if "０" <= c <= "９" else c for c in value)
                    elif action == "fullwidth":
                        match = re.search(r"[．＋－＜＞＝，\u3000]", value)
                        require(match, f"Missing fullwidth symbol at {origin}")
                        char = " " if match[0] == "\u3000" else chr(ord(match[0]) - 0xFEE0)
                        expected = value[:match.start()] + char + value[match.end():]
                    elif action == "trim":
                        require("\u3000" not in value, "Missing fullwidth space repair")
                        expected = value.strip()
                    elif action == "invisible":
                        expected = "".join(c for c in value if ord(c) not in {65279, 8203, 8204, 8205, 8288})
                    elif action == "bom":
                        require(pos == 0 and j == 0 and batch["bom"], "Invalid BOM repair position")
                        expected = value[1:]
                    elif action == "redecode" and feed["fix_mojibake"]:
                        expected = validate_repair(value, after)
                    elif action == "normalize_date" and line and field in dates:
                        expected = iso_date(value)
                    elif (action == "thousands_separator" and line and field in numerics
                          and not re.search(r"[\x80-\x9f\ufffd]", value)):
                        expected = ungroup_numbers(value)
                    else:
                        raise ValueError(f"Cannot verify action {action}")
                    require(after == expected, f"Unsupported repair at {origin}")
                    value = after
                final = data[field] if line else field
                require(value == final, f"Missing or spurious edit at {origin}")
                require(not re.search("[０-９．＋－＜＞＝，\u3000\ufeff\u200b\u200c\u200d\u2060\x00]", final)
                        and final == final.strip(), f"Unresolved characters at {origin}")
                if re.search(r"[\x80-\x9f\ufffd]", final):
                    require("\ufffd" not in final or (line and feed.get("allow_replacement_char")),
                            "Unapproved replacement character")
                    warnings.append({**location, "row": line, "column": field, "code": "encoding_corrupt",
                                     "reason": ("Corrupt reading isolated without imputation" if field in numerics
                                                else "Replacement or control character retained in the source text")})
                elif line and field in dates:
                    require(iso_date(final) == final, "Date normalization omitted")
                elif line and field in numerics:
                    require(ungroup_numbers(final) == final, "Thousands separator edit omitted")
                inspected += 1
        balance = dict(raw_file_lines=len(records), header_lines=1, data_rows=len(indices),
                       skipped_rows=len(skipped) - skipped_before)
        require(indices and batch["raw_lines"] == indices and len(batch["rows"]) == len(indices)
                and len(records) == 1 + len(indices) + balance["skipped_rows"]
                and batch["raw_balance"] == balance, "Raw record conservation failed")
        totals.update(balance)
    for batch in decoded["batches"]:
        warnings.extend(date_warnings(batch, rules["date_columns"]))
    require(not trails, "An edit has no source cell")
    require(dict(totals) == decoded["raw_balance"] and totals["data_rows"] == decoded["source_rows"],
            "Raw record totals differ")
    require(read_rows(ctx, "skipped_rows.csv", SKIP_FIELDS) == skipped, "Skipped row audit differs from source")
    require(decoded["warnings"] == warnings, "Decoding warnings disagree with the source")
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


AUDIT_MISSING = {"", "NA", "N/A", "NONE", "NULL", "NAN", "NR", "NOT REPORTED", "--", "-", "—"}
AUDIT_ND = {"ND", "BDL", "BLQ", "TRACE", "N.D.", "UNDETECTED", "NOT DETECTED"}
AUDIT_LIMITS = {"LOD", "LOQ", "ULOQ", "DL", "MDL", "RL", "MQL", "ULOD"}
AUDIT_EMPTY = AUDIT_MISSING | AUDIT_ND | {"<" + name for name in AUDIT_LIMITS}


@lru_cache(maxsize=256)
def audit_suffixes(custom):
    labels = REFERENCE_LABELS.union(custom)
    labels.update([s.replace("u", u) for s in labels for u in "µμ" if "u" in s])
    labels.update([s[:-1] + "l" for s in labels if s.endswith("/L")])
    # Match repeated units at component ends, including within bracketed intervals.
    choices = [r"(?:[µμkunm]?g/)?[kcmnuµμ]?m(?:\^?[-+]?[32]|[⁺⁻]?[³²])"]
    for name in sorted(labels, key=lambda s: (-len(s), s)):
        choices.append((r"(?<=\s)" if name[0].isdigit() else "") + re.escape(name))
    after = [r"(?<=\b" + name + ")" for name in sorted(AUDIT_LIMITS)]
    after.extend(r"(?<=^" + re.escape(name) + ")" for name in sorted(AUDIT_MISSING | AUDIT_ND) if name)
    left = r"(?:(?<=[\]0-9])\s*|(?<=[0-9]\.)\s*|(?i:" + "|".join(after) + r")\s+)"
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
    if re.search(r"[\x80-\x9f\ufffd]", raw + unit):
        return ("encoding_corrupt", "", None, None), ("", None, ""), audit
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
    if raw in sentinels:
        return ("sentinel", "", None, None), ("", None, ""), audit
    limit = re.fullmatch(rf"([<>]=?|[≤≥])\s*(?:(ULOQ|LOQ|LOD|DL|MDL|RL|MQL|ULOD)(?:\s*[:=]\s*({VERIFY_NUMBER}))?|({VERIFY_NUMBER}))",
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
            if not spec.get("scale_only") and rational_map(unit, spec)[0] < 0:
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
    if token in AUDIT_MISSING:
        return "missing", "", None, None
    if token in AUDIT_ND:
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
    if spec.get("scale_only"):
        gain, shift = abs(gain), Fraction(0)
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
    excluded.update(v for k, v in layout.items() if k != "dispersion_values")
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
                if spec and "dispersion_column" in layout and row[layout["dispersion_column"]] in layout["dispersion_values"]:
                    spec = {**spec, "scale_only": True}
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
    rows = read_rows(ctx, "row_lineage.csv", ["origin", "source_table", "line", "raw_line", "measurements"] + actions +
                     (["destination", "cleaned_row", "kept_at"] if wide else []))
    cells = read_rows(ctx, "cell_lineage.csv", ["origin", "source_table", "line", "raw_line", "column", "field",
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
            raw_line = str(batch["raw_lines"][i - 1])
            actual = [*key, raw_line, str(sum(counts.values()))] + [str(counts[k]) for k in actions]
            if wide:
                action, dest = links[key]
                kept = action in {"keep", "conflict"}
                delivered += int(kept)
                actual.extend([action, str(delivered) if kept else "", dest])
            require(list(rows[nr].values()) == actual, "Row lineage disposition mismatch")
            nr += 1
            for j, field in enumerate(batch["header"], 1):
                original = repairs.get((key[0], i, field), data[field])
                require(list(cells[nc].values()) == [*key, raw_line, str(j), field, original, data[field]], "Cell lineage mismatch")
                nc += 1
    require(nr == len(rows) and nc == len(cells), "Lineage totals differ")
    return {"rows": nr, "cells": nc}


def comparison_key(values, policy):
    result = []
    for value in values:
        if policy.get("normalize_key"):
            value = re.sub(r"(?<=\w)[\-‐‑](?=\w)", " ", value)
            value = re.sub(r"\s+", " ", value.strip())
        result.append(value.casefold() if policy.get("case_insensitive_keys") else value)
    return tuple(result)


def audit_merges(rows, facts, rules):
    """Prove each link independently, including policy exceptions that are never counted as copies."""
    wide = rules["layout"] == "wide_table"
    policy = rules["dedup"]
    keys = rules.get("ledger_keys", rules["keys"])
    lookup, families = {}, defaultdict(set)
    for pos, row in enumerate(rows):
        label = row["analyte"]
        ref = (row["origin"] + "#" + row["line"], label)
        require(ref not in lookup, "Ambiguous measurement reference")
        lookup[ref] = pos
        identity = comparison_key((row[k] for k in keys), policy) + (label,)
        if (not row["qc_block"] and row["qualifier"] != "missing_key"
                and (wide or row["qualifier"] not in {"unit_conflict", "encoding_corrupt"})):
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
        identity = comparison_key((row[k] for k in keys), policy) + (row["analyte"],)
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
    labels = {}
    header = wide_fields(decoded["batches"], rules, rows, labels)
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
            key = comparison_key((source[k] for k in rules["keys"]), rules["dedup"])
            groups[key].append(i)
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
        output.update(data[r])
        output[labels["", "dedup_flag"]] = action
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
            attributes = {"unit": to, "status": tag, "spread": cell["spread"],
                          "bound_operator": cell["bound_operator"], "bound": cell["reading_bound"],
                          "qc_flag": tag if invalid or tag == "out_of_bounds" else "",
                          "stat_outlier_flag": cell.get("stat_outlier_flag", "")}
            output.update({labels[name, key]: val for key, val in attributes.items() if (name, key) in labels})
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


def audit_distributions(rows, facts, methods, warnings, rules):
    """Recalculate quartiles by linear interpolation on independently verified fractions."""
    def percentile(ordered, numerator):
        whole, remainder = divmod(numerator * (len(ordered) - 1), 4)
        if not remainder:
            return ordered[whole]
        return (ordered[whole] * (4 - remainder) + ordered[whole + 1] * remainder) / 4

    stat = rules["long"].get("dispersion_column")
    if stat:
        stat = dict(zip(rules["keys"], rules["ledger_keys"]))[stat]
    samples = {} if stat else {(name, None): [] for name in methods}
    for index, (row, fact) in enumerate(zip(rows, facts)):
        if row["analyte"] not in methods:
            continue
        group = row["analyte"], row.get(stat)
        observations = samples.setdefault(group, [])
        if fact[0] in {"numeric", "zero"} and not row["qc_block"]:
            observations.append((index, fact[1]))
    reports, flags = {}, {}
    for group, sample in samples.items():
        name = json.dumps(group, ensure_ascii=False, separators=(",", ":")) if stat else group[0]
        method, n = methods[group[0]], len(sample)
        summary = dict.fromkeys(("min", "q1", "median", "q3", "max", "iqr", "mad"))
        summary.update(method=method, n=n, outliers=0)
        reports[name] = summary
        if not sample:
            continue
        values = sorted(value for _, value in sample)
        lower, center, upper = (percentile(values, i) for i in (1, 2, 3))
        iqr = upper - lower
        mad = percentile(sorted(abs(value - center) for value in values), 2)
        stats = (values[0], lower, center, upper, values[-1], iqr, mad)
        for key, value in zip(("min", "q1", "median", "q3", "max", "iqr", "mad"), stats):
            summary[key] = verify_number(value, {})[0]
        if n < 5:
            continue
        for index, value in sample:
            if method == "mad":
                outlier = mad > 0 and 2 * abs(value - center) > 7 * mad
            else:
                outlier = iqr > 0 and 2 * max(lower - value, value - upper) > 3 * iqr
            if outlier:
                flags[index] = method.upper() + "_OUTLIER"
                summary["outliers"] += 1
    for index, row in enumerate(rows):
        require(row["stat_outlier_flag"] == flags.get(index, ""), "Statistical diagnostic differs from source")
        if index in flags:
            warnings.append({"code": "statistical_outlier", "source": row["origin"], "source_table": row["source_table"],
                             "row": int(row["line"]), "column": row["value_field"], "flag": flags[index],
                             "reason": "Distributional outlier, original measurement retained"})
    return reports


def ledger_balance(rows):
    """Partition source rows when a single input row expands into multiple analytes."""
    priority = ("keep", "conflict", "superseded", "repeat", "isolate")
    destinations = defaultdict(set)
    for row in rows:
        destinations[row["source_row"]].add(row["decision"])
    totals = Counter(next(k for k in priority if k in group) for group in destinations.values())
    return {"source_rows": len(destinations), "cleaned_rows": totals["keep"], "conflict_rows": totals["conflict"],
            "merged_rows": totals["repeat"], "superseded_rows": totals["superseded"], "isolated_rows": totals["isolate"]}


def check_scientific_report(rows, rules, prior):
    """Rebuild diagnostic summaries from the pinned ledger before publishing."""
    if rules["layout"] != "wide_table":
        require(prior.get("ledger_row_balance") == ledger_balance(rows), "Ledger row balance changed")
    methods = {name: spec["outlier_method"] for name, spec in rules["measures"].items() if spec.get("outlier_method")}
    if not methods:
        require("distributions" not in prior, "Unrequested distribution diagnostics")
        return
    facts = []
    for row in rows:
        value = None
        if row["analyte"] in methods and row["qualifier"] in {"numeric", "zero"}:
            number, _, divisor = row["exact_reading"].partition("/")
            value = Fraction(Decimal(number)) / Fraction(Decimal(divisor or "1"))
        facts.append((row["qualifier"], value))
    warnings = []
    rebuilt = audit_distributions(rows, facts, methods, warnings, rules)
    require(rebuilt == prior.get("distributions"), "Distribution statistics changed after verification")
    require(warnings == [w for w in prior["warnings"] if w["code"] == "statistical_outlier"],
            "Statistical warnings differ from the ledger")


def balance(ctx, prior):
    """Reopen the sources and verify repairs, conversions, duplicate groups and row conservation."""
    initial, decoded = ctx.prior(1), ctx.prior(2)
    rules = initial["rules"]
    checked = {"input_files": recheck_inputs(ctx), "text_cells": verify_text(ctx, initial, decoded)}
    axes = rules["keys"]
    wide = rules["layout"] == "wide_table"
    ledger_keys = rules.get("ledger_keys", axes)
    fields = ["origin", "line"] + ledger_keys + [
        "analyte", "reading", "spread", "unit", "qualifier", "raw_zero", "raw_reading",
        "raw_unit", "source_table", "value_field", "unit_field", "context", "qc_block", "decision", "kept_at",
        "value_state", "reading_bound", "bound_unit", "bound_operator", "conflict_group", "completeness",
        "authority", "source_row", "exact_reading", "exact_spread", "exact_bound", "conversion_exact",
        "display_rounded", "recoverable_from_display", "source_unit", "inline_unit", "measurement_qualifier"] + (["row_decision"] if wide else [])
    policy = rules["dedup"]
    track_match = policy.get("normalize_key") or policy.get("case_insensitive_keys")
    methods = {label: rule["outlier_method"] for label, rule in rules["measures"].items() if rule.get("outlier_method")}
    if track_match:
        fields.append("match_key")
    if methods:
        fields.append("stat_outlier_flag")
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
        require(tuple(row[k] for k in ledger_keys) == identity and json.loads(row["context"]) == other,
                f"Sample key or metadata changed at {loc}")
        grouping = comparison_key(identity, policy)
        if track_match:
            require(json.loads(row["match_key"]) == list(grouping), f"Incorrect normalized key at {loc}")
        stats, boundary, audit = check_measurement(raw, unit, spec, rules["sentinels"])
        tag, zero, value, width = stats
        require(row["measurement_qualifier"] == tag, f"Original qualifier differs at {loc}")
        op, bound, target = boundary
        require((row["bound_operator"], row["reading_bound"], row["bound_unit"], row["exact_bound"])
                == (op, audit["reading_bound"], target, audit["exact_bound"]), f"Detection limit mismatch at {loc}")
        require(json.loads(row["source_row"]) == [source, table, line], f"Incorrect source row at {loc}")
        fullness = len(cells) - sum(v.upper() in AUDIT_EMPTY or v in rules["sentinels"] for v in cells.values())
        require(int(row["completeness"]) == fullness and row["authority"] == cells.get(config["authority_column"], ""),
                f"Deduplication decision differs at {loc}")
        valid = all(k.upper() not in AUDIT_EMPTY and not re.search(r"[\x80-\x9f\ufffd]", k)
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
        if not wide and label and valid and not rejected and tag not in {"unit_conflict", "encoding_corrupt"}:
            groups[grouping + (label,)].append((index, fact))
    checked["audited_links"] = audit_merges(all_rows, facts, rules)
    contested = set()
    extra = {"raw_balance": decoded["raw_balance"]}
    if methods:
        extra["distributions"] = audit_distributions(all_rows, facts, methods, warnings, rules)
    if not wide:
        extra["ledger_row_balance"] = ledger_balance(all_rows)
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


LABELS = {"encoding_corrupt": "Corrupt source measurement or unit",
          **{prefix + code.lower(): description + code for code in ("DL", "MDL", "RL", "MQL", "ULOD")
             for prefix, description in (("below_", "Below "), ("above_", "Above "))},
          "interval": "Closed interval", "reversed_interval": "Reversed interval endpoints", "zero": "Zero in target units", "numeric": "Nonzero reading within range", "missing": "Unreported",
          "nd": "Undetected", "below_lod": "Below detection limit", "below_loq": "Below quantification limit", "censored": "Censored at a stated threshold",
          "sentinel": "Sentinel", "negative_spread": "Negative uncertainty", "unknown_metric": "Unknown analyte",
          "missing_key": "Incomplete sample key", "needs_mass": "Missing molar mass", "incompatible_unit": "No conversion available",
          "invalid": "Unparseable reading", "no_unit": "Unknown source unit", "nonterminating": "No exact finite decimal expansion",
          "out_of_bounds": "Outside dictionary range", "above_uloq": "Above upper quantification limit", "above_loq": "Above quantification limit",
          "above_lod": "Above detection limit", "below_uloq": "Below upper quantification limit", "unit_conflict": "Embedded unit disagrees with dictionary or unit field"}


def file_names(ctx, plan, table_id=None, primary=True):
    """Resolve names before writing any table so roles cannot overwrite each other."""
    from index_batches import relative_name
    defaults = {"cleaned": "cleaned.csv", "conflicts": "conflicts.csv", "isolated": "isolated.csv",
                "ledger": "ledger.csv", "repairs": "repairs.jsonl", "report": "processing.md",
                "row_lineage": "row_lineage.csv", "cell_lineage": "cell_lineage.csv",
                "skipped_rows": "skipped_rows.csv"}
    choices = dict(defaults)
    if table_id is not None:
        choices = {k: f"audit/{table_id}/{v}" for k, v in defaults.items() if k != "report"}
        choices.update(cleaned=f"cleaned_{table_id}.csv", report=defaults["report"])
    shared = {**ctx.case.get("delivery_names", {}), **ctx.prior(1).get("delivery_names", {})}
    local = plan.get("delivery_names", {})
    if table_id is not None and "report" in local:
        raise ValueError("Set the shared report name at the top level")
    if primary:
        choices.update(shared)
    elif "report" in shared:
        choices["report"] = shared["report"]
    choices.update(local)
    if set(choices) != set(defaults):
        raise ValueError("Unknown output identifier")
    contract = ctx.case.get("output_contract", {})
    target = contract.get("output_filename") if isinstance(contract, dict) and primary else None
    names = [v for v in (target, plan.get("output_filename"), local.get("cleaned"),
                         shared.get("cleaned") if primary else None) if v is not None]
    if names:
        if any(v != names[0] for v in names):
            raise ValueError("Cleaned table name conflicts with the output contract")
        choices["cleaned"] = names[0]
    for role, name in choices.items():
        suffix = {"repairs": ".jsonl", "report": ".md"}.get(role, ".csv")
        if not relative_name(name).lower().endswith(suffix):
            raise ValueError("Invalid output filename " + role)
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
    lines = ["# Scientific table cleaning record", "",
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
    raw = stats["raw_balance"]
    lines.extend(["", "## Source row accounting", "",
                  f"{raw['raw_file_lines']} logical records = {raw['header_lines']} headers + "
                  f"{raw['data_rows']} data rows + {raw['skipped_rows']} skipped records. "
                  f"See {names['skipped_rows']} for original locations, reasons and text."])
    if rules["dedup"]["normalize_key"] or rules["dedup"]["case_insensitive_keys"]:
        lines.extend(["", "Compare match_key with the original key columns and cell lineage. "
                      f"Whitespace and hyphen normalization = {rules['dedup']['normalize_key']}. "
                      f"Case folding = {rules['dedup']['case_insensitive_keys']}."])
    scales = [k for k, v in rules["measures"].items() if v.get("scale_only")]
    if scales or rules["long"].get("dispersion_column"):
        labels = scales + rules["long"].get("dispersion_values", [])
        lines.extend(["", "Dispersion uses absolute scale without offset for " +
                      ", ".join(markdown_cell(k) for k in labels) + "."])
    if stats.get("distributions"):
        lines += ["", "## Distribution diagnostics", "",
                  "Valid scalar observations before deduplication, excluding QC failures and physical violations. "
                  "Review flagged points against the source and plot with and without them for sensitivity. "
                  "These flags do not change measurements or dispositions.", "",
                  "| Analyte | Method | n | Median | IQR | MAD | Range | Flagged |",
                  "|---|---|---:|---:|---:|---:|---|---:|"]
        for name, d in stats["distributions"].items():
            fmt = lambda key: d[key] if d[key] is not None else "—"
            lines.append(f"| {markdown_cell(name)} | {d['method'].upper()} | {d['n']} | {fmt('median')} "
                         f"| {fmt('iqr')} | {fmt('mad')} | {fmt('min')} … {fmt('max')} | {d['outliers']} |")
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


def release_table(ctx, prior, names):
    from index_batches import local_path
    rules = ctx.prior(1)["rules"]
    require(prior["raw_balance"] == ctx.prior(2)["raw_balance"], "Raw source balance changed")
    with (ctx.work / "ledger.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    check_scientific_report(rows, rules, prior)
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
    encodings = [dict(source=b["source"], codec=b["codec"], table=b.get("table"), bom=b["bom"],
                      lines=len(b["rows"]), raw_balance=b["raw_balance"])
                 for b in ctx.prior(2)["batches"]]
    report = report_text(prior, rules, encodings, sum(reasons.values()), zero_count, names)
    for role, name in names.items():
        if role == "report":
            continue
        target = local_path(ctx.out, name, True)
        original = role + (".jsonl" if role == "repairs" else ".csv")
        atomic(target, (ctx.work / original).read_bytes())
        if digest(target) != ctx.pins[original]:
            raise ValueError(f"Output table digest mismatch for {name}")
    tables = {k: v for k, v in names.items() if k not in ("repairs", "report")}
    return report, {**prior, "tables": tables, "report": names["report"], "repairs": names["repairs"],
            "change_record": {"repairs_by_cause": dict(reasons), "raw_zeros": zero_count,
                              "edits": sum(reasons.values()), "row_log": tables["ledger"]},
            "encodings": encodings, "rules": rules,
            "uncertainty": [] if delivered_count(prior) else ["No usable measurements. Review the dictionary, conflicts and exclusions."],
            "imputed": 0, "population_inference": False}


def release(ctx, prior):
    """Publish each verified table and a single report after validating the complete path set."""
    from index_batches import (TableCampaign, compare_tables, distinct_paths, local_path,
                               table_warnings, markdown_cell)
    if (ctx.work / "field_routes.json").is_file():
        ctx.pin("field_routes.json")
        ctx.routes = load(ctx.work / "field_routes.json")
        if not isinstance(ctx.routes, dict):
            ctx.routes = {}
            raise ValueError("Custom mapping requires a JSON object")
    initial = ctx.prior(1)
    multi = "table_payloads" in initial
    plans = initial["table_payloads"] if multi else {None: initial}
    naming = {key: file_names(ctx, plan, key, i == 0) for i, (key, plan) in enumerate(plans.items())}
    report_name = next(iter(naming.values()))["report"]
    outputs = [path for names in naming.values() for role, path in names.items() if role != "report"]
    outputs.append(report_name)
    distinct_paths([*outputs, *ctx.registered, "result.json", "reproduce.py"])
    for path in outputs:
        local_path(ctx.out, path)
    if not multi:
        report, result = release_table(ctx, prior, naming[None])
    else:
        require(list(prior["table_payloads"]) == list(plans), "Table set changed at release")
        require(prior["cross_table_checks"] == compare_tables(ctx), "Cross-table coverage changed")
        require(prior["warnings"] == table_warnings(prior["table_payloads"]), "Table warnings changed")
        parts = ["# Scientific table cleaning record", ""]
        reports, counts, raw, issues = {}, Counter(), Counter(), []
        for key, names in naming.items():
            stats = prior["table_payloads"][key]
            body, item = release_table(TableCampaign(ctx, key), stats, names)
            if "row_balance" not in item:
                item["row_balance"] = item["ledger_row_balance"]
            item["output_filename"] = names["cleaned"]
            reports[key] = item
            parts.extend([f"## Table {key}", "", f"Cleaned table — {markdown_cell(names['cleaned'])}", "",
                          re.sub(r"^##", "###", body.split("\n", 1)[1], flags=re.MULTILINE)])
            counts.update(item["counts"])
            raw.update(item["raw_balance"])
            issues.extend(key + " — " + u for u in item["uncertainty"])
        checks = prior["cross_table_checks"]
        if checks:
            parts.extend(["## Cross-table checks", "",
                          "Distinct nonempty repaired source keys before QC and deduplication.", ""])
            for check in checks:
                parts.append(f"- {check['left']} / {check['right']} on {', '.join(check['keys'])} "
                             f"share {check['shared']} keys. Coverage on the left and right is "
                             f"{check['shared']}/{check['left_count']} and {check['shared']}/{check['right_count']}. "
                             f"Left only {markdown_cell(json.dumps(check['left_only'], ensure_ascii=False))}. "
                             f"Right only {markdown_cell(json.dumps(check['right_only'], ensure_ascii=False))}.")
        report = "\n".join(parts) + "\n"
        result = dict(table_reports=reports, tables={k: v["tables"] for k, v in reports.items()},
                      report=report_name, warnings=prior["warnings"], uncertainty=issues, counts=dict(counts),
                      raw_balance=dict(raw), source_rows=raw["data_rows"], cross_table_checks=checks,
                      n_rows=sum(delivered_count(s) for s in prior["table_payloads"].values()),
                      conflict_count=sum(s.get("conflict_source_rows", s["counts"]["conflict"])
                                         for s in prior["table_payloads"].values()),
                      imputed=0, population_inference=False)
    path = local_path(ctx.out, report_name, True)
    atomic(path, report.encode("utf-8"))
    require(path.read_bytes() == report.encode("utf-8"), "Report write failed")
    result.update(artifacts=outputs, published_sha256={v: digest(ctx.out / v) for v in outputs})
    return result


def main():
    parser = argparse.ArgumentParser(description="Verify stage four and publish against its receipt in stage five.")
    from index_batches import add_paths, path_arguments
    add_paths(parser)
    parser.add_argument("--sandbox", default="/", help="Sandbox root containing input and app")
    parser.add_argument("--stage", type=int, choices=(4, 5), help="Run only the selected stage with full prerequisite checks")
    parser.add_argument("--finalize-values", type=str, help="Computed top-level contract values in JSON")
    parser.add_argument("--register-artifacts", nargs="+", metavar="FILE", help="Existing supplements under output")
    options = parser.parse_args()
    arguments = path_arguments(options)
    if options.stage in (None, 4):
        run_stage(4, balance, arguments)
    if options.stage in (None, 5):
        if options.finalize_values:
            arguments.extend(["--finalize-values", options.finalize_values])
        if options.register_artifacts:
            arguments.extend(["--register-artifacts", *options.register_artifacts])
        run_stage(5, release, arguments)


if __name__ == "__main__":
    main()
