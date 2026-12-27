import sys; sys.dont_write_bytecode = True

import csv
import io
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal, Inexact, InvalidOperation, ROUND_HALF_UP, localcontext
from fractions import Fraction
from functools import lru_cache
from statistics import median, quantiles
from math import gcd

from index_batches import as_decimal, atomic, run_stage


NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?"
AMOUNT = re.compile(rf"({NUMBER})(?:\s*±\s*({NUMBER}))?")
CLOSED = re.compile(rf"(?:\[\s*({NUMBER})\s*,\s*({NUMBER})\s*\]|({NUMBER})\s*(?:~|～|–|—|至|-)\s*({NUMBER}))")
MISSING = {"", "NA", "N/A", "NULL", "NONE", "NAN", "-", "—", "--", "NR", "NOT REPORTED"}
NONDETECT = {"ND", "N.D.", "NOT DETECTED", "UNDETECTED", "BDL", "BLQ", "TRACE"}
LIMITS = ("LOD", "LOQ", "ULOQ", "DL", "MDL", "RL", "MQL", "ULOD")
TOKENS = {**dict.fromkeys(MISSING, "missing"), **dict.fromkeys(NONDETECT, "nd"),
          **{"<" + label: "below_" + label.lower() for label in LIMITS}}
PREFIX = {"": 0, "m": -3, "u": -6, "n": -9}
FLAGS = ("conversion_exact", "display_rounded", "recoverable_from_display")
COLUMNS = ["analyte", "reading", "spread", "unit", "qualifier", "raw_zero", "raw_reading",
           "raw_unit", "source_table", "value_field", "unit_field", "context", "qc_block", "decision", "kept_at",
           "value_state", "reading_bound", "bound_unit", "bound_operator", "conflict_group", "completeness",
           "authority", "source_row", "exact_reading", "exact_spread", "exact_bound", *FLAGS, "source_unit", "inline_unit",
           "measurement_qualifier"]
EXPONENTS = str.maketrans("⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹−", "+-0123456789-")
DIMENSIONLESS = {"pH", "count", "ratio", "1", "unitless", "dimensionless"}
MOLAR = {p + "M": p + "mol/L" for p in PREFIX}
# Decimal scales are in W, g, cubic metres, unit mass fraction, s, m, Pa and J.
FAMILIES = (
    {"uW": "1e-6", "mW": ".001", "W": 1, "kW": 1000, "MW": "1e6"},
    {"ng": "1e-9", "ug": "1e-6", "mg": ".001", "g": 1, "kg": 1000},
    {"uL": "1e-9", "mL": "1e-6", "L": ".001",
     **{p + suffix: "1e" + str(3 * power) for p, power in (("k", 3), ("", 0), ("c", -2), ("m", -3), ("u", -6), ("n", -9))
        for suffix in ("m3", "m+3")}},
    {"ng/kg": "1e-12", "ug/kg": "1e-9", "mg/kg": "1e-6", "g/kg": ".001",
     "ug/g": "1e-6", "mg/g": ".001", "ppm": "1e-6", "ppb": "1e-9", "%": ".01", "‰": ".001"},
    {"ms": ".001", "s": 1, "min": 60, "h": 3600, "d": 86400},
    {"nm": "1e-9", "um": "1e-6", "mm": ".001", "cm": ".01", "m": 1, "km": 1000},
    {"Pa": 1, "hPa": 100, "kPa": 1000, "MPa": "1e6", "bar": "1e5", "mbar": 100},
    {"mJ": ".001", "J": 1, "kJ": 1000, "MJ": "1e6"},
)
TEMPERATURE = {("°C", "K"): (1, "273.15", 1), ("K", "°C"): (1, "-273.15", 1),
               ("°F", "°C"): (5, -160, 9), ("°C", "°F"): (9, 160, 5),
               ("°F", "K"): (5, "2298.35", 9), ("K", "°F"): (9, "-2298.35", 5)}
BUILTIN_UNITS = frozenset().union(*FAMILIES, DIMENSIONLESS, MOLAR, {"°C", "°F", "K"},
                                  {p + s for p in PREFIX for s in ("g/L", "mol/L")})
SPATIAL_PATTERN = r"(?:[knumµμ]?g/)?[cmknuµμ]?m(?:\^?[+\-−]?[23]|[⁻⁺]?[²³])"


class Blocked(ValueError):
    """Isolate the current reading and retain the source text and reason."""


def decimal_text(number):
    if not number:
        return "0"
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def unit_name(unit):
    unit = unit.strip().replace("µ", "u").replace("μ", "u").replace("℃", "°C").replace("℉", "°F")
    unit = unit.translate(EXPONENTS).replace("^", "")
    if unit.endswith("/l"):
        unit = unit[:-1] + "L"
    return MOLAR.get(unit, unit)


@lru_cache(maxsize=256)
def _inline_pattern(extra):
    tokens = BUILTIN_UNITS.union(extra, {"℃", "℉"})
    tokens = tokens.union({t.replace("u", micro) for t in tokens for micro in ("µ", "μ") if "u" in t})
    tokens = tokens.union({t[:-1] + "l" for t in tokens if t.endswith("/L")})
    choices = [SPATIAL_PATTERN]
    for symbol in sorted(tokens, key=lambda s: (-len(s), s)):
        # Numeric labels such as "1" need a separator, so 11 remains eleven.
        choices.append((r"(?<=\s)" if symbol[0].isdigit() else "") + re.escape(symbol))
    markers = [r"(?<=^" + re.escape(t) + ")" for t in sorted(NONDETECT | (MISSING - {""}))]
    markers += [r"(?<=\b" + t + ")" for t in LIMITS]
    left = r"(?:(?:(?<=[0-9\]])|(?<=[0-9]\.))\s*|(?i:" + "|".join(markers) + r")\s+)"
    return re.compile(left + "(" + "|".join(choices) + r")(?=\s*(?:$|[±~～至–—,\]\-]))")


def unit_pattern(spec=None):
    spec = spec or {}
    extra = set(spec.get("conversions", {}))
    extra.update(spec[k] for k in ("from", "to") if spec.get(k))
    return _inline_pattern(tuple(sorted(extra)))


def spatial_unit(unit):
    match = re.fullmatch(r"(?:([knum]?g)/)?([kcmnu]?)m([+-]?[23])", unit)
    if not match:
        return None
    mass, prefix, degree = match.groups()
    power = int(degree) * (-1 if mass else 1)
    scale = {"k": 3, "": 0, "c": -2, "m": -3, "u": -6, "n": -9}[prefix] * power
    if mass:
        scale += 3 if mass == "kg" else PREFIX[mass[:-1]]
    return bool(mass), power, scale


def unit_factor(start, end, spec):
    """Represent the affine map as (x * gain + offset) / divisor, with no early division."""
    src, dst = unit_name(start), unit_name(end)
    if not src:
        raise Blocked("no_unit")
    if src == dst:
        return Decimal(1), Decimal(0), Decimal(1)
    if (src, dst) in TEMPERATURE:
        return tuple(map(Decimal, TEMPERATURE[src, dst]))
    for family in FAMILIES:
        if src in family and dst in family:
            return Decimal(family[src]), Decimal(0), Decimal(family[dst])
    spatial_a, spatial_b = spatial_unit(src), spatial_unit(dst)
    if spatial_a and spatial_b and spatial_a[:2] == spatial_b[:2]:
        return Decimal(10) ** (spatial_a[2] - spatial_b[2]), Decimal(0), Decimal(1)
    pattern = r"([mun]?)(g|mol)/L"
    a, b = re.fullmatch(pattern, src), re.fullmatch(pattern, dst)
    if a and b:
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
    if not ((src in BUILTIN_UNITS or spatial_a) and (dst in BUILTIN_UNITS or spatial_b)):
        for symbol, rule in spec.get("conversions", {}).items():
            if unit_name(symbol) == src:
                return as_decimal(rule["factor"]), as_decimal(rule["offset"]), Decimal(1)
    raise Blocked("incompatible_unit")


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
    """Strip embedded units only at numeric boundaries and preserve both sides of a conflict."""
    text = re.sub(r"(?<=[0-9])\s*[×x·*]\s*10\s*(?:\^\s*)?([⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+|[+−-]?[0-9]+)",
                  lambda m: "e" + m[1].translate(EXPONENTS), text).replace("−", "-")
    if re.search(r"[\x80-\x9f\ufffd]", text + original_unit):
        raise Blocked("encoding_corrupt")
    rule = spec or {}
    declarations = [u for u in (original_unit, rule.get("from")) if u]
    pattern = unit_pattern(rule)
    embedded = pattern.findall(text)
    for token in embedded:
        for declared in declarations or embedded[:1]:
            if unit_name(declared) != unit_name(token):
                record.update(source_unit=declared, inline_unit=token)
                raise Blocked("unit_conflict")
    fallback = rule.get("to", "") if rule.get("dimensionless") or rule.get("to") in DIMENSIONLESS else ""
    source = next(iter(embedded or declarations), fallback)
    record.update(source_unit=source, inline_unit=embedded[0] if embedded else "")
    if embedded:
        text = pattern.sub("", text).strip()
    if text in markers:
        raise Blocked("sentinel")
    limit = re.fullmatch(rf"([<>]=?|[≤≥])\s*(?:({'|'.join(LIMITS)})(?:\s*[:=]\s*({NUMBER}))?|({NUMBER}))",
                         text, re.I)
    if limit:
        op, label, stated, number = limit.groups()
        code = (label or "").lower()
        value = stated or number or rule.get(code)
        if value is not None:
            converted = {}
            try:
                translate(str(value), source, spec, [], converted, bound=True)
            except Blocked as error:
                raise Blocked("bound_" + str(error)) from None
            record.update(exact_bound=converted["exact_reading"], bound_unit=converted["unit"])
            if converted["decreasing"]:
                op = op.translate(str.maketrans("<>≤≥", "><≥≤"))
        record["bound_operator"] = op
        return (("below_" if op[0] in "<≤" else "above_") + code) if label else "censored"
    return translate(text, source, spec, markers, record)


def state_of(entry):
    if entry["bound_operator"]:
        return "censored"
    if entry["qualifier"] == "nd":
        return "not_detected"
    if entry["qualifier"] in ("missing", "sentinel"):
        return "missing"
    return "measured" if entry["exact_reading"] else "invalid"


def exact_component(numerator, divisor, spec):
    """Keep an exact terminating decimal or, only by opt-in, a reduced fraction."""
    try:
        return decimal_text(numerator / divisor)
    except Inexact:
        if not spec.get("allow_rounded_nonterminating") or not {"decimals", "significant_digits"}.intersection(spec):
            raise Blocked("nonterminating") from None
        top, bottom = numerator.as_integer_ratio()
        a, b = divisor.as_integer_ratio()
        top, bottom = top * b, bottom * a
        common = gcd(top, bottom)
        return f"{Decimal(top // common):f}/{Decimal(bottom // common):f}"


def render_component(exact, spec):
    digits, places = spec.get("significant_digits"), spec.get("decimals")
    if digits is None and places is None:
        return exact, False
    if "/" in exact:
        numerator, divisor = map(Decimal, exact.split("/"))
        if digits is not None:
            order = numerator.adjusted() - divisor.adjusted()
            if abs(numerator) < divisor.scaleb(order):
                order -= 1
            places = digits - 1 - order
        # Round the rational directly. An approximation could land on a false tie.
        denominator = int(divisor) * 10 ** max(0, -places)
        quotient, residual = divmod(int(abs(numerator)) * 10 ** max(0, places), denominator)
        if 2 * residual >= denominator:
            quotient += 1
        shown = Decimal(-quotient if numerator < 0 else quotient).scaleb(-places)
        rounded = True
    else:
        value = Decimal(exact)
        if digits is not None:
            places = digits - 1 - (value.adjusted() if value else 0)
        shown = value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
        rounded = value != shown
    if digits is not None and shown and shown.adjusted() + places >= digits:
        # A carry across a power of ten changes the final significant place.
        shown = shown.quantize(Decimal(1).scaleb(1 - places))
    return format(shown if shown else abs(shown), "f"), rounded


def format_delivery(record, spec):
    """Apply display rules only after all exact QC and grouping decisions are final."""
    if not (record["exact_bound"] or record["exact_reading"]):
        return
    finite, rounded = True, False
    with localcontext() as display:
        display.prec = 24000
        display.traps[Inexact] = False
        for field, key in (("reading", "exact_reading"), ("spread", "exact_spread"), ("reading_bound", "exact_bound")):
            exact = record[key]
            if not exact:
                continue
            finite &= "/" not in exact
            interval = exact.startswith("[")
            parts = exact[1:-1].split(",") if interval else [exact]
            values, changes = zip(*(render_component(v, spec) for v in parts))
            record[field] = "[" + ",".join(values) + "]" if interval else values[0]
            rounded |= any(changes)
    record.update(conversion_exact=str(finite), display_rounded=str(rounded),
                  recoverable_from_display=str(not rounded))


def translate(text, original_unit, spec, markers, record, *, bound=False):
    key = text.upper()
    if key in TOKENS:
        raise Blocked(TOKENS[key])
    if sentinel(text, markers):
        raise Blocked("sentinel")
    interval = CLOSED.fullmatch(text)
    if interval:
        parts = [s for s in interval.groups() if s is not None]
    else:
        match = AMOUNT.fullmatch(text)
        if not match:
            raise Blocked("invalid")
        parts = [s for s in match.groups() if s is not None]
    if any(sentinel(part, markers) for part in (parts if interval else parts[:1])):
        raise Blocked("sentinel")
    baseline = parse_number(parts[0])
    if not interval:
        record["raw_zero"] = "1" if baseline.is_zero() else "0"
    second = parse_number(parts[1]) if len(parts) > 1 else None
    if interval and baseline > second:
        raise Blocked("reversed_interval")
    if not interval and second is not None and second < 0:
        raise Blocked("negative_spread")
    if spec is None:
        raise Blocked("unknown_metric")
    with localcontext() as arithmetic:
        # Cover products and aligned exponents of validated 2,000-digit operands.
        arithmetic.prec = 24000
        arithmetic.traps[Inexact] = True
        gain, offset, divisor = unit_factor(original_unit, spec["to"], spec)
        if spec.get("scale_only"):
            gain, offset = abs(gain), Decimal(0)
        values = [baseline * gain + offset]
        if interval:
            values.append(second * gain + offset)
            if gain < 0:
                values.reverse()
        outside = (("floor" in spec and min(values) < as_decimal(spec["floor"]) * divisor)
                   or ("ceiling" in spec and max(values) > as_decimal(spec["ceiling"]) * divisor))
        if not interval and second is not None:
            values.append(second * abs(gain))
        exact = [exact_component(value, divisor, spec) for value in values]
        record["unit"] = spec["to"]
        if bound:
            record["decreasing"] = gain < 0
        if interval:
            record["exact_reading"] = "[" + ",".join(exact) + "]"
            return "out_of_bounds" if outside else "interval"
        record.update(exact_reading=exact[0], exact_spread=exact[1] if second is not None else "")
        return "out_of_bounds" if outside else "numeric" if values[0] else "zero"


def normalized_keys(row, rules):
    """Only comparison keys are transformed. The source columns retain their spelling."""
    policy = rules["dedup"]
    values = [row[k] for k in rules.get("ledger_keys", rules["keys"])]
    if policy.get("normalize_key"):
        values = [" ".join(re.sub(r"(?<=\w)[‐‑-](?=\w)", " ", value).split()) for value in values]
    if policy.get("case_insensitive_keys"):
        values = [v.casefold() for v in values]
    return tuple(values)


def expand(batch, rules):
    keys, long, specs = rules["keys"], rules["long"], rules["measures"]
    used = set(keys)
    if long:
        used.update(v for k, v in long.items() if k != "dispersion_values")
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
        axes = {alias: row[key] for key, alias in zip(keys, rules.get("ledger_keys", keys))}
        extra = {k: v for k, v in row.items() if k not in used}
        metadata = json.dumps(extra, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        failed = [k for k, markers in rules["reject"].items() if row[k] in markers]
        qc_block = json.dumps(failed, ensure_ascii=False, separators=(",", ":")) if failed else ""
        for label in ([row[long["name"]]] if long else specs):
            rule = specs.get(label)
            if rule and long.get("dispersion_column") and row[long["dispersion_column"]] in long["dispersion_values"]:
                rule = dict(rule, scale_only=True)
            value_col = long["amount"] if long else rule.get("column", label)
            unit_col = long.get("scale") if long else rule.get("unit_column")
            raw, scale = row[value_col], row.get(unit_col, "")
            entry = dict(origin=batch["source"], line=str(line), **axes)
            policy = rules["dedup"]
            if policy.get("normalize_key") or policy.get("case_insensitive_keys"):
                entry["match_key"] = json.dumps(normalized_keys(entry, rules), ensure_ascii=False, separators=(",", ":"))
            entry.update(source_table=batch.get("table") or "", value_field=value_col, unit_field=unit_col or "",
                         analyte=label, raw_reading=raw, raw_unit=scale, context=metadata,
                         reading="", unit="", spread="", raw_zero="", qc_block=qc_block,
                         decision="isolate", kept_at="", reading_bound="", bound_unit="", bound_operator="",
                         conflict_group="0", authority=row.get(authority, ""),
                         exact_reading="", exact_spread="", exact_bound="", source_unit="", inline_unit="",
                         conversion_exact="", display_rounded="", recoverable_from_display="",
                         source_row=json.dumps([batch["source"], batch.get("table") or "", line],
                                               ensure_ascii=False, separators=(",", ":")),
                         completeness=str(sum(v.upper() not in TOKENS and v not in rules["sentinels"]
                                              for v in row.values())))
            try:
                entry["qualifier"] = read_value(raw, scale, rule, rules["sentinels"], entry)
            except Blocked as error:
                entry["qualifier"] = str(error)
            entry["measurement_qualifier"] = entry["qualifier"]
            if any(re.search(r"[\x80-\x9f\ufffd]", v) or v.upper() in TOKENS or v in rules["sentinels"]
                   or (v.startswith("-") and sentinel(v, rules["sentinels"])) for v in axes.values()):
                entry["qualifier"] = "missing_key"
            elif not label:
                entry["qualifier"] = "unknown_metric"
            entry["value_state"] = state_of(entry)
            yield entry


def signature(record, wide=False):
    """Never use the formatted value as a comparison key."""
    tag, context = record["qualifier"], record["context"]
    if record["exact_bound"]:
        op = record["bound_operator"].replace("<=", "≤").replace(">=", "≥")
        return tag, op, record["exact_bound"], record["bound_unit"], context
    if record["exact_reading"]:
        return tag, record["exact_reading"], record["exact_spread"], record["unit"], context
    if wide and tag in {"missing", "sentinel", "nd"}:
        return tag, context
    return tag, record["raw_reading"], record["raw_unit"], context


def classify_wide(entries, rules):
    by_row, families = defaultdict(list), defaultdict(list)
    for item in entries:
        item["row_decision"] = "isolate"
        by_row[item["source_row"]].append(item)
    for row in by_row.values():
        first = row[0]
        if not first["qc_block"] and first["qualifier"] != "missing_key":
            families[normalized_keys(first, rules)].append(row)
    for family in families.values():
        differing = len({tuple(signature(cell, wide=True) for cell in row) for row in family}) > 1
        winner = min(family, key=lambda row: (row[0]["origin"],
                     tuple((c["raw_unit"], c["raw_reading"]) for c in row), int(row[0]["line"])))
        for row in family:
            action = "conflict" if differing else "keep" if row is winner else "repeat"
            for cell in row:
                cell.update(row_decision=action, decision=action, conflict_group=str(int(differing)))
                if action == "repeat":
                    cell["kept_at"] = winner[0]["origin"] + "#" + winner[0]["line"]
                elif cell["value_state"] == "invalid":
                    # An isolated invalid cell does not disqualify a summary row.
                    cell["decision"] = "isolate"
    return by_row


def classify(entries, rules):
    if rules["layout"] == "wide_table":
        return classify_wide(entries, rules)
    config = rules["dedup"]
    strategy = config["strategy"]
    order = {name: i for i, name in enumerate(config["priority"])}
    eligible = {"numeric", "zero", "interval"}
    by_id = defaultdict(list)
    for record in entries:
        if (not record["qc_block"] and record["analyte"]
                and record["qualifier"] not in {"missing_key", "unit_conflict", "encoding_corrupt"}):
            identity = normalized_keys(record, rules) + (record["analyte"],)
            by_id[identity].append(record)
    for candidates in by_id.values():
        candidates.sort(key=lambda item: (item["origin"], item["raw_unit"], item["raw_reading"], int(item["line"])))
        signatures = {signature(r) for r in candidates}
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
            if len({signature(r) for r in leaders}) != 1:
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


def mark_outliers(entries, rules):
    """Use inclusive sample quartiles on exact, in-range scalar observations."""
    methods = {label: spec["outlier_method"] for label, spec in rules["measures"].items()
               if spec.get("outlier_method")}
    if not methods:
        return False
    samples = defaultdict(list)
    stat = rules["long"].get("dispersion_column")
    if stat:
        stat = rules["ledger_keys"][rules["keys"].index(stat)]
    for cell in entries:
        cell["stat_outlier_flag"] = ""
        if cell["analyte"] in methods and not cell["qc_block"] and cell["qualifier"] in {"numeric", "zero"}:
            # Decimal avoids the interpreter's integer-string limit on large exact decimals.
            parts = cell["exact_reading"].split("/")
            value = Fraction(Decimal(parts[0]))
            if len(parts) == 2:
                value /= Fraction(Decimal(parts[1]))
            samples[cell["analyte"], cell.get(stat)].append((cell, value))
    for (name, _), sample in samples.items():
        if len(sample) < 5:
            continue
        values = [v for _, v in sample]
        if methods[name] == "iqr":
            lo, _, hi = quantiles(values, n=4, method="inclusive")
            margin = (hi - lo) * Fraction(3, 2)
        else:
            lo = hi = median(values)
            margin = median(abs(v - lo) for v in values) * Fraction(7, 2)
        if margin > 0:
            for cell, value in sample:
                if not lo - margin <= value <= hi + margin:
                    cell["stat_outlier_flag"] = methods[name].upper() + "_OUTLIER"
    return True


def write_wide(ctx, batches, rules, by_row):
    from index_batches import wide_fields
    buf = io.StringIO(newline="")
    labels = {}
    cells = (cell for group in by_row.values() for cell in group)
    fields = wide_fields(batches, rules, cells, labels)
    writer = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    totals = Counter()
    for group in by_row.values():
        first = group[0]
        action = first["row_decision"]
        totals[action] += 1
        if action not in {"keep", "conflict"}:
            continue
        keys = rules["keys"]
        output = {key: first[alias] for key, alias in zip(keys, rules.get("ledger_keys", keys))}
        output.update(json.loads(first["context"]))
        output[labels["", "dedup_flag"]] = action
        for cell in group:
            field = cell["value_field"]
            target = rules["measures"][cell["analyte"]]["to"]
            if cell["unit_field"]:
                output[cell["unit_field"]] = target
            output[field] = cell["reading"]
            flag = cell["qualifier"] if cell["value_state"] == "invalid" or cell["qualifier"] == "out_of_bounds" else ""
            for suffix, value in (("spread", cell["spread"]), ("unit", target), ("status", cell["qualifier"]),
                                  ("bound", cell["reading_bound"]), ("bound_operator", cell["bound_operator"]),
                                  ("qc_flag", flag), ("stat_outlier_flag", cell.get("stat_outlier_flag", ""))):
                if (field, suffix) in labels:
                    output[labels[field, suffix]] = value
        writer.writerow(output)
    atomic(ctx.work / "cleaned.csv", buf.getvalue().encode())
    ctx.pin("cleaned.csv")
    return dict(source_rows=len(by_row), cleaned_rows=totals["keep"] + totals["conflict"],
                merged_rows=totals["repeat"], isolated_rows=totals["isolate"])


def write_lineage(ctx, prior, entries, wide):
    source_values = {}
    for edit in prior["repairs"]:
        source_values.setdefault((edit["source"], edit["row"], edit["field"]), edit["before"])
    decisions = defaultdict(list)
    for item in entries:
        decisions[item["origin"], int(item["line"])].append(item)
    rows, cells = io.StringIO(newline=""), io.StringIO(newline="")
    row_log = csv.writer(rows, lineterminator="\n")
    cell_log = csv.writer(cells, lineterminator="\n")
    row_log.writerow(["origin", "source_table", "line", "raw_line", "measurements", "keep", "repeat",
                      "conflict", "isolate", "superseded"] +
                     (["destination", "cleaned_row", "kept_at"] if wide else []))
    delivered = 0
    cell_log.writerow(["origin", "source_table", "line", "raw_line", "column", "field", "original", "normalized"])
    for batch in prior["batches"]:
        src, table = batch["source"], batch.get("table") or ""
        for i, data in enumerate(batch["rows"], 1):
            found = decisions[src, i]
            counts = Counter(r["decision"] for r in found)
            allocation = [counts[k] for k in ("keep", "repeat", "conflict", "isolate", "superseded")]
            if wide:
                action = found[0]["row_decision"]
                retained = action in {"keep", "conflict"}
                delivered += int(retained)
                allocation += [action, delivered if retained else "", found[0]["kept_at"]]
            raw_line = batch["raw_lines"][i - 1]
            row_log.writerow([src, table, i, raw_line, len(found)] + allocation)
            for j, key in enumerate(batch["header"], 1):
                cell_log.writerow([src, table, i, raw_line, j, key, source_values.get((src, i, key), data[key]), data[key]])
    for name, buf in [("row_lineage.csv", rows), ("cell_lineage.csv", cells)]:
        atomic(ctx.work / name, buf.getvalue().encode("utf-8"))
        ctx.pin(name)


def align(ctx, prior):
    """Convert readings and uncertainty, then separate copies and conflicts by the full sample key."""
    rules = ctx.prior(1)["rules"]
    entries = [entry for batch in prior["batches"] for entry in expand(batch, rules)]
    if not entries:
        raise ValueError("No measurements")
    wide = rules["layout"] == "wide_table"
    by_row = classify(entries, rules)
    diagnostics = mark_outliers(entries, rules)
    for entry in entries:
        format_delivery(entry, rules["measures"].get(entry["analyte"]))
    evidence = {"row_balance": write_wide(ctx, prior["batches"], rules, by_row)} if wide else {}
    write_lineage(ctx, prior, entries, wide)
    header = ["origin", "line"] + rules.get("ledger_keys", rules["keys"]) + COLUMNS + (["row_decision"] if wide else [])
    if "match_key" in entries[0]:
        header.append("match_key")
    if diagnostics:
        header.append("stat_outlier_flag")
    for name, decision in (("ledger.csv", None), ("cleaned.csv", "keep"),
                           ("conflicts.csv", "conflict"), ("isolated.csv", "isolate")):
        if wide and decision == "keep":
            continue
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
    originals = {(e["source"], e["row"], e["field"]): e["before"] for e in reversed(prior["repairs"])}
    for row in entries:
        if row["measurement_qualifier"] == "unit_conflict":
            key = (row["origin"], int(row["line"]), row["value_field"])
            warnings.append({"code": "unit_conflict", "source": key[0], "row": key[1], "column": key[2],
                             "source_table": row["source_table"], "inline_unit": row["inline_unit"],
                             "declared_unit": row["source_unit"], "raw_reading": originals.get(key, row["raw_reading"]),
                             "reason": "Embedded unit disagrees with another unit declaration"})
        if row["measurement_qualifier"] == "out_of_bounds":
            warnings.append({"code": "out_of_bounds", "source": row["origin"], "row": int(row["line"]),
                             "column": row["value_field"], "reason": "Outside dictionary range, converted value retained for review"})
    for row in entries:
        if row.get("stat_outlier_flag"):
            warnings.append({"code": "statistical_outlier", "source": row["origin"], "source_table": row["source_table"],
                             "row": int(row["line"]), "column": row["value_field"], "flag": row["stat_outlier_flag"],
                             "reason": "Distributional outlier, original measurement retained"})
    return {**evidence, "counts": dict(counts, total=len(entries)), "source_rows": prior["source_rows"], "warnings": warnings}


if __name__ == "__main__":
    run_stage(3, align)
