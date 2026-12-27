import sys; sys.dont_write_bytecode = True

import argparse
import io
import stat
import zipfile
import xml.etree.ElementTree as ET
import re
from contextlib import contextmanager
import shutil
import secrets
from pathlib import Path
import csv
import hashlib
import json
import sqlite3
from contextlib import closing
from decimal import Decimal, InvalidOperation
from uuid import uuid4


@contextmanager
def scratch_area(parent):
    folder = Path(parent) / ("run-" + secrets.token_hex(6))
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def digest(path):
    state = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            state.update(chunk)
    return state.hexdigest()


def snapshot(base):
    hashes = {}
    for path in sorted(base.rglob("*")):
        if path.is_symlink():
            raise ValueError("Input symlinks are not allowed")
        if path.is_file():
            hashes[path.relative_to(base).as_posix()] = digest(path)
    return hashes


def load(path, exact=False):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"Duplicate key {key} in {path.name}")
            obj[key] = value
        return obj
    return json.loads(path.read_bytes(), parse_float=str if exact else float,
                      object_pairs_hook=unique)


def relative_name(name):
    """Reject traversal and Windows aliases even when preparing a package on POSIX."""
    if not isinstance(name, str) or not name.strip() or any(c in '\\:<>"|?*' or ord(c) < 32 for c in name):
        raise ValueError("Invalid relative output path")
    for part in name.split("/"):
        if (not part or part in (".", "..") or part.endswith((" ", "."))
                or re.fullmatch(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", part.split(".")[0])):
            raise ValueError("Unsafe relative output path " + name)
    return name


def local_path(folder, name, create=False):
    """Check the entire path before creating a directory or opening a file."""
    path = folder
    for part in relative_name(name).split("/"):
        path = path / part
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)() or path.resolve() != path:
            raise ValueError("Work or delivery path redirects " + name)
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    return path


def distinct_paths(names):
    seen = set()
    for name in names:
        key = relative_name(name).casefold()
        if key in seen:
            raise ValueError("Duplicate output filename " + name)
        seen.add(key)
    for key in seen:
        if any(parent.as_posix() in seen for parent in Path(key).parents):
            raise ValueError("File and directory names overlap " + key)


def atomic(path, data):
    temp = path.with_name("." + uuid4().hex)
    try:
        with temp.open("xb") as stream:
            stream.write(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def save(path, obj):
    body = json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2)
    atomic(path, (body + "\n").encode())


def seal(obj):
    text = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def contract_fields(spec):
    result = {}
    if isinstance(spec, str):
        return {spec: {}}
    if isinstance(spec, list):
        for item in spec:
            if isinstance(item, str):
                result[item] = {}
            elif isinstance(item, dict) and item.get("name"):
                result[item["name"]] = item
    if not isinstance(spec, dict):
        return result
    for key in ("required", "required_fields", "result_json"):
        result.update(contract_fields(spec.get(key)))
    fields = spec.get("fields", {})
    if isinstance(fields, dict):
        result.update(fields)
    else:
        result.update(contract_fields(fields))
    properties = spec.get("properties", {})
    if not isinstance(properties, dict):
        raise ValueError("Contract properties must form an object")
    for key, rule in properties.items():
        if key in result or "required" not in spec:
            result[key] = rule
    reserved = {"type", "fields", "properties", "required", "required_fields", "result_json",
                "required_outputs", "required_files", "title", "description", "version", "additionalProperties",
                "files", "artifacts", "$schema", "output_filename", "allowed_files"}
    result.update({k: v for k, v in spec.items() if k not in reserved})
    return result


def mapped(data, path):
    keys = path.split(".") if isinstance(path, str) else path
    if not keys or not isinstance(keys, list):
        return None
    for key in keys:
        if isinstance(data, dict):
            data = data.get(key)
        elif isinstance(data, list) and str(key).isdigit() and int(key) < len(data):
            data = data[int(key)]
        else:
            return None
    return data


def read_material(path):
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return raw.decode("utf-32")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def requested_files(case):
    """Read named files, file descriptors, role maps and nested result contracts."""
    result = set()
    aliases = ("path", "filename", "file", "name", "output_path")
    def collect(value, key=None):
        if isinstance(value, str):
            name = value
        elif isinstance(value, list):
            for entry in value:
                collect(entry)
            return
        elif isinstance(value, dict):
            if value.get("required") is False or value.get("optional") is True:
                return
            name = next((value[k] for k in aliases if isinstance(value.get(k), str)), None)
            if name is None and isinstance(key, str) and "." in key:
                name = key
            if name is None:
                if "type" in value and value.get("type") in ("array", "object", "string"):
                    return
                for role, entry in value.items():
                    collect(entry, role)
                return
        elif key and value is True:
            name = key
        elif value is False or value is None:
            return
        else:
            raise ValueError("Invalid required artifact declaration")
        name = name.removeprefix("/app/output/")
        result.add(relative_name(name))
    contract = case.get("output_contract", {})
    collect(case.get("required_outputs", []))
    collect(case.get("required_files", []))
    if isinstance(contract, dict):
        for section in (contract, contract.get("result_json", {})):
            if isinstance(section, dict):
                for field in ("required_outputs", "files", "artifacts", "required_files", "output_filename"):
                    collect(section.get(field, []))
    return result


def inspect_delivery(ctx, record, final):
    """Check this run's files against their sizes and digests, excluding stale outputs."""
    record["all_present"] = False
    if not final:
        return
    declared = set(record.get("artifacts", []))
    required = requested_files(ctx.case) - {"result.json"}
    expected = record.get("published_sha256", record.get("artifact_hashes", {}))
    checks = {}
    logs = {record.get("repairs"): record.get("change_record", {}).get("edits")}
    logs.update({item["repairs"]: item["change_record"]["edits"]
                 for item in record.get("table_reports", {}).values()})
    for name in sorted(required | declared):
        path = local_path(ctx.out, name)
        valid = (name in declared and path.is_file() and not path.is_symlink()
                 and path.resolve() == path and ctx.out in path.parents)
        size = path.stat().st_size if valid else 0
        empty_log = (valid and not size and logs.get(name) == 0
                     and name.lower().endswith(".jsonl")
                     and expected.get(name) == hashlib.sha256(b"").hexdigest())
        actual = digest(path) if size or empty_log else None
        present = bool(actual and (name not in expected or expected[name] == actual))
        checks[name] = {"present": present, "bytes": size, "sha256": actual, "required": name in required}
        if not present:
            record["uncertainty"].append("Missing or altered contract artifact " + name)
    record["artifact_checks"] = checks
    contract = ctx.case.get("output_contract", {})
    summary_only = (isinstance(contract, dict) and "allowed_files" in contract
                    and not required and bool(record.get("verified_before_filter")))
    record["all_present"] = (bool(checks) or summary_only) and all(v["present"] for v in checks.values())
    if not record["all_present"]:
        record["status"] = "partial"
        if not checks:
            record["uncertainty"].append("No current delivery manifest")


PLAN_TOPIC = ('assay', 'assay')
STARTER = {'feeds': [], 'keys': ['station', 'visit'], 'long': {'name': 'analyte', 'amount': 'reading', 'scale': 'unit'}, 'measures': {'COD': {'to': 'mg/L'}}}


def same_json(a, b):
    """Preserve the distinction between true, one and arrays containing either."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same_json(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same_json(x, y) for x, y in zip(a, b))
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def valid_value(value, rule):
    """Check a result against the declared JSON type, literal and nested constraints."""
    kinds = {"integer": int, "number": (int, float), "boolean": bool,
             "object": dict, "string": str, "array": list}
    if isinstance(rule, str) and rule in kinds:
        rule = {"type": rule}
    if not isinstance(rule, dict):
        rule = {}
    kind = rule.get("type")
    if value is None or (isinstance(value, str) and value.strip().lower() in
                         {"", "todo", "tbd", "needs_agent_mapping", "placeholder", "..."}):
        return False
    if isinstance(kind, list):
        return any(valid_value(value, dict(rule, type=k)) for k in kind if k in kinds)
    if kind is not None and (not isinstance(kind, str) or kind not in kinds
                             or not isinstance(value, kinds[kind])
                             or (kind in ("integer", "number") and isinstance(value, bool))):
        return False
    for key in ("const", "value"):
        if key in rule and not same_json(value, rule[key]):
            return False
    if "enum" in rule and not any(same_json(value, v) for v in rule["enum"]):
        return False
    if isinstance(rule.get("required"), list) or "properties" in rule:
        if not isinstance(value, dict):
            return False
    if "items" in rule and not isinstance(value, list):
        return False
    if isinstance(value, dict):
        props = rule.get("properties", {})
        required = rule.get("required", [])
        if isinstance(required, list) and any(k not in value or not valid_value(value[k], props.get(k, {}))
                                              for k in required):
            return False
        if rule.get("additionalProperties") is False and value.keys() - props.keys():
            return False
        return len(value) >= rule.get("minProperties", 0) and all(
            valid_value(value[key], sub) for key, sub in props.items() if key in value)
    if isinstance(value, list):
        return (rule.get("minItems", 0) <= len(value) <= rule.get("maxItems", len(value))
                and ("items" not in rule or all(valid_value(v, rule["items"]) for v in value)))
    if isinstance(value, str):
        return (rule.get("minLength", 0) <= len(value) <= rule.get("maxLength", len(value))
                and ("pattern" not in rule or re.search(rule["pattern"], value) is not None))
    if type(value) in (int, float):
        return rule.get("minimum", value) <= value <= rule.get("maximum", value)
    return True


def contract_values(ctx, path):
    if path is None:
        return {}
    if not path.is_file() or path.is_symlink():
        raise ValueError("Expected a regular contract values file")
    values = load(path)
    if not isinstance(values, dict) or any(not k.strip() for k in values):
        raise ValueError("Supply a JSON object with named computed values")
    json.dumps(values, allow_nan=False)
    reserved = {"case_id", "sources", "uncertainty", "warnings", "status", "all_present",
                "artifact_checks", "artifacts", "published_sha256", "artifact_hashes",
                "verified_before_filter", "needs_agent_mapping", "rollback", "verification",
                "visual_verified", "passed", "stage", "retained_artifacts", "candidate_checks"}
    if values.keys() & reserved:
        raise ValueError("Contract values cannot replace pipeline evidence or status")
    save(ctx.work / "computed_values.json", values)
    ctx.pin("computed_values.json")
    return values


def preview_delimiter(text, suffix):
    """Use repeated column counts even when a title or a note defeats Sniffer."""
    from collections import Counter
    from itertools import islice
    def score(separator):
        sample = csv.reader(io.StringIO(text[:65536], newline=""), delimiter=separator)
        widths = Counter(len(row) for row in islice(sample, 100) if len(row) > 1)
        return max(widths.values(), default=0), sum(widths.values()), separator == default, max(widths, default=0)
    default = "\t" if suffix == ".tsv" else ","
    return max((",", "\t", ";", "|"), key=score)


def preview_tables(path):
    """List each physical table first so one damaged sheet cannot mask its siblings."""
    if path.suffix.lower() in DB_SUFFIXES:
        tables, codec = sqlite_rows(path, None, list_tables=True)
        return [(f"SQLite table {name} (encoding {codec})", {"table": name}) for name in tables]
    if path.suffix.lower() == ".xlsx":
        return [(f"XLSX sheet {name} (XML)", {"sheet": name}) for name in xlsx_rows(path, list_sheets=True)]
    return [("", {})]


def preview_source(path, description, feed, options):
    from mend_cells import decode, probe_rows
    events = []
    fallback = False
    if "table" in feed:
        rows = sqlite_rows(path, feed["table"])
    elif "sheet" in feed:
        rows = xlsx_rows(path, feed["sheet"], skip_blank_rows=True, allow_cached_formulas=True,
                         warnings=events, skip_preamble_rows="auto", ragged_rows="quarantine")
    else:
        choice = options.get("codec", "auto")
        text, codec, bom = decode(path.read_bytes(), choice)
        delimiter = options.get("separator") or preview_delimiter(text, path.suffix.lower())
        if delimiter not in (",", "\t", ";", "|"):
            raise ValueError("Unsupported delimiter")
        description = f"encoding {codec}{' + BOM' if bom else ''}, delimiter {delimiter!r}"
        fallback = choice == "auto" and codec in ("cp1252", "latin-1")
        feed.update(separator=delimiter, codec=choice)
        rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True))
    index, settings, data = probe_rows(rows)
    feed.update(settings)
    if events:
        feed["allow_cached_formulas"] = True
    faults = [("preamble", index), ("blank rows", bool(settings.get("skip_blank_rows"))),
              ("repeated headers", bool(settings.get("skip_repeated_headers"))),
              ("ragged rows", "ragged_rows" in settings), ("footer", "skip_footer_prefixes" in settings),
              ("replacement characters", bool(settings.get("allow_replacement_char"))),
              ("encoding_fallback", fallback)]
    for code in ("xlsx_cached_formula", "xlsx_missing_formula_cache"):
        faults.append((code, sum(e["code"] == code for e in events)))
    return description, rows[index], data, len(rows), faults


def markdown_cell(value):
    return (value.replace("\r", " ").replace("\n", " ").replace("|", "\\|")
            .replace("<", "&lt;").replace(">", "&gt;"))


def short_sample(value):
    return value if len(value) <= 100 else value[:99] + "…"


_DISPERSION = re.compile(r"(?:^|[\W_])(?:sd|se|sem|iqr|std|stdev)(?:$|[\W_])|standard (?:deviation|error)|标准差|标准误|四分位距", re.I)
_DATE_SAMPLE = re.compile(r"(?:\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}[-./]\d{1,2}[-./]\d{2,4}"
                          r"|\d{1,2}[- ][a-z]{3,9}[- ]\d{4}|[a-z]{3,9} \d{1,2},? \d{4})(?:[ T]\d\d?:\d\d.*)?", re.I)
_KEY_HINT = re.compile(r"(?:^|[\W_])(?:id|site|station|group|sample|batch|visit|replicate|date|time|timestamp|treatment|subject|year|location)(?:$|[\W_])"
                       r"|^(?:sampleid|siteid|stationid)$|站点|断面|批号|样本号|编号|日期|分组|组别", re.I)
_UNIT_FIELD = re.compile(r"(?:^|[\W_])(?:units?|scale|uom)$|单位$", re.I)
_DATE_FIELD = re.compile(r"(?:^|[\W_])(?:date|datetime|timestamp)(?:$|[\W_])|日期|时间", re.I)
_DIMENSIONLESS = {"ph", "n", "count", "sample_size", "sample size", "样本量", "样本数"}


def column_profile(column, values, redact):
    from align_measures import BUILTIN_UNITS, NUMBER, SPATIAL_PATTERN, TOKENS, unit_name, unit_pattern
    from mend_cells import DIGITS, FULLWIDTH
    normalize = {**DIGITS, **str.maketrans(FULLWIDTH)}
    embedded = unit_pattern()
    def known(token):
        return unit_name(token) in BUILTIN_UNITS or re.fullmatch(SPATIAL_PATTERN, token)
    header_units = [s for s in re.findall(r"[^()\[\]\s（）]+", column) if known(s)]
    unit_field = bool(_UNIT_FIELD.search(column))
    units = dict.fromkeys(header_units)
    missing, sentinels, censored, compounds, dates = set(), set(), set(), set(), set()
    shapes = []
    numeric = 0
    fullwidth = column != column.translate(normalize)
    tags = set()
    for item in values:
        plain = item.translate(normalize)
        fullwidth |= item != plain
        text = plain.strip()
        token = text.upper()
        if token in {"SD", "SE", "SEM", "IQR", "STD", "STDEV", "标准差", "标准误", "四分位距"}:
            tags.add(token)
        if unit_field and text and token not in TOKENS and (not redact or known(text)):
            units[short_sample(text)] = None
        units.update(dict.fromkeys(embedded.findall(text)))
        shape = "text"
        if _DATE_SAMPLE.fullmatch(text):
            if len(dates) < 3:
                dates.add("date" if redact else short_sample(text))
            shape = "date"
        elif TOKENS.get(token) in {"missing", "nd"}:
            missing.add(text or "blank")
            shape = TOKENS[token]
        elif re.fullmatch(r"(?:-9{2,5}|9999)(?:\.0*)?", text):
            sentinels.add(text.split(".")[0])
            shape = "sentinel"
        else:
            limit = re.match(r"([<>]=?|[≤≥])\s*(ULOQ|ULOD|LOD|LOQ|MDL|MQL|DL|RL)?", token)
            if limit:
                censored.add(limit[1] + (limit[2] or ""))
                shape = "censored"
            elif "±" in text:
                compounds.add("±")
                shape = "uncertainty"
            elif (text.startswith("[") and "," in text and "]" in text
                  or re.search(r"\d\s*(?:[~～至–—]|-)\s*[+\-]?\d", text)):
                compounds.add("interval")
                shape = "interval"
            elif re.match(NUMBER + r"(?:$|[\s,×]|(?=[°µμ%]))", text) or embedded.search(text):
                shape = "number"
        if shape in ("number", "uncertainty", "interval", "censored", "sentinel", "nd"):
            numeric += 1
        if len(shapes) < 3:
            shapes.append(shape)
    distinct = len(set(v.strip() for v in values) - {""})
    dispersion = bool(_DISPERSION.search(column))
    signals = [", ".join(sorted(items)) or "—" for items in (units, missing, sentinels, censored, compounds, dates)]
    dispersion_hint = "scale_only" if dispersion else ", ".join(sorted(tags)) or "—"
    signals += ["yes" if fullwidth else "—", dispersion_hint, f"{distinct}/{len(values)}"]
    return dict(signals=signals, shapes=shapes, units=list(units), header_units=header_units, unit_field=unit_field,
                numeric=numeric, dispersion=dispersion, date=bool(dates), distinct=distinct)


def draft_table(feed, columns, profiles, redact):
    """Infer a reviewable mapping. Never invent a physical unit or a conversion."""
    from align_measures import unit_name, unit_pattern
    spellings = {c.casefold().strip(): c for c in columns}
    def find(*names):
        return next((spellings[k] for k in names if k in spellings), None)
    metric = find("analyte", "metric", "parameter", "measure", "indicator", "variable", "kind",
                  "analyte_name", "指标", "指标名", "项目", "检测项目", "name")
    amount = find("reading", "result", "value", "amount", "concentration", "result_value",
                  "读数", "结果", "数值", "测量值", "检测值")
    scale = find("unit", "units", "scale", "uom", "单位")
    stat = find("stat", "statistic", "stat_type", "统计量")
    dates = [c for c, p in profiles.items() if p["date"] or _DATE_FIELD.search(c)]
    excluded = {c for c, p in profiles.items() if p["unit_field"]}
    is_long = bool(metric and amount and (metric.casefold() != "name" or len(columns) > len(excluded) + 2))
    if is_long:
        scale = scale or find("u")
        excluded.update([metric, amount, scale])
    candidates = [c for c in columns if c not in excluded]
    keys = [c for c in candidates if c.casefold() not in _DIMENSIONLESS and
            (_KEY_HINT.search(c) or c in dates or c == stat)]
    if not keys and candidates:
        labels = [c for c in candidates if not profiles[c]["numeric"] and not profiles[c]["dispersion"]
                  and not re.search(r"note|comment|remark|备注|说明", c, re.I)]
        keys = [max(labels, key=lambda c: profiles[c]["distinct"]) if labels else candidates[0]]
    plan = {"feeds": [feed], "keys": keys, "measures": {}}
    if dates:
        plan.update(date_columns=dates, normalize_dates=True)

    def measure(label, units, unit_col=None, header_units=()):
        if label.casefold() in _DIMENSIONLESS:
            return {"dimensionless": True, "to": "pH" if label.casefold() == "ph" else "1"}
        spec = {"to": next(iter(units), "REVIEW_UNIT")}
        if unit_col and not is_long:
            spec["unit_column"] = unit_col
        elif header_units and not unit_col:
            spec["from"] = header_units[0]
        if _DISPERSION.search(label):
            spec["scale_only"] = True
        return spec

    if is_long:
        long = {"name": metric, "amount": amount}
        if scale:
            long["scale"] = scale
        if stat:
            tags = sorted({s.strip() for s in columns[stat] if _DISPERSION.search(s.strip())})
            if tags:
                long.update(dispersion_column=stat, dispersion_values=tags if not redact else ["SD", "SE", "IQR"])
        plan["long"] = long
        by_metric = {}
        for i, raw in enumerate(columns[metric]):
            label = "REVIEW_ANALYTE" if redact else raw.strip()
            if not label:
                continue
            units = by_metric.setdefault(label, {})
            if scale and columns[scale][i].strip() and not redact:
                units[columns[scale][i].strip()] = None
            units.update(dict.fromkeys(unit_pattern().findall(columns[amount][i])))
        for label, units in by_metric.items():
            fixed = profiles[amount]["header_units"]
            plan["measures"][label] = measure(label, units or fixed, scale, fixed)
    else:
        plan.update(layout="wide_table", annotation_mode="compact", collision_prefix="qc_")
        values = [c for c in candidates if c not in keys and c != stat and
                  not re.search(r"^(?:notes?|comments?|remarks?|备注|说明)$", c, re.I)]
        for c in values:
            p = profiles[c]
            if not (p["numeric"] or p["units"] or p["dispersion"] or c == amount
                    or c.casefold() in _DIMENSIONLESS or any(x != "text" for x in p["shapes"])):
                continue
            unit_col = find(c.casefold() + "_unit", c.casefold() + " unit", c.casefold() + "单位")
            if not unit_col and scale:
                observed = set(map(unit_name, profiles[scale]["units"]))
                if not observed or not p["units"] or observed.intersection(map(unit_name, p["units"])) or c == amount:
                    unit_col = scale
            units = profiles[unit_col]["units"] if unit_col else []
            plan["measures"][c] = measure(c, units or p["units"], unit_col, p["header_units"])
        if not plan["measures"] and values:
            plan["measures"][values[0]] = measure(values[0], [])
    return plan


def describe_preview(description, header, rows, total, faults, feed, redact):
    from mend_cells import correct
    fields = [correct(v, feed.get("fix_mojibake", True), True)[0] for v in header]
    if not fields or not all(fields) or len(fields) != len(set(fields)):
        raise ValueError("Missing or duplicate columns")
    columns = {c: [row[i] for row in rows] for i, c in enumerate(fields)}
    profiles = {c: column_profile(c, col, redact) for c, col in columns.items()}
    plan = draft_table(feed, columns, profiles, redact)
    lines = ["", f"**{markdown_cell(description)}** — {total} total logical rows, {len(rows)} data rows",
             "", "Columns in source order — " + ", ".join(markdown_cell(k) for k in header),
             "", "Structure — " + ", ".join(f"{label}={count}" for label, count in faults), ""]
    for i, row in enumerate(rows[:3 if redact else 5]):
        if redact:
            sample = ", ".join(p["shapes"][i] for p in profiles.values())
            lines.append(f"- Sample {i + 1} (redacted) — " + sample)
        else:
            sample = json.dumps([short_sample(v) for v in row], ensure_ascii=False)
            lines.append(f"- Sample {i + 1} — " + markdown_cell(sample))
    lines += ["", "| Column | Candidate units | missing / ND | sentinel | censored | compound | date samples | fullwidth | dispersion | distinct nonblank / rows |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for c, p in profiles.items():
        lines.append("| " + " | ".join(map(markdown_cell, [c, *p["signals"]])) + " |")
    keys = plan["keys"] + ([plan["long"]["name"]] if "long" in plan else [])
    distinct = {key for key in zip(*(columns[k] for k in keys)) if all(x.strip() for x in key)}
    layout = "long" if "long" in plan else "wide_table"
    lines += ["", f"Suggested layout — {layout}", "", "Candidate key — " + ", ".join(map(markdown_cell, keys)) +
              f" ({len(distinct)}/{len(rows)} distinct complete combinations)."]
    unknown = [k for k, spec in plan["measures"].items() if spec["to"] == "REVIEW_UNIT"]
    if unknown:
        lines.append("Confirm REVIEW_UNIT against the protocol for " + ", ".join(map(markdown_cell, unknown)) + ".")
    if not plan["keys"] or not plan["measures"]:
        lines.append("The draft needs manual keys or measurement columns.")
    return lines, plan


def preview_inputs(locations, paths, case, starter, redact):
    lines = ["", "## Read-only previews", "",
             "Candidates describe observed text only. Confirm units, keys, dispersion labels and markers before building."]
    if not redact:
        lines.append("Samples are untrusted source data. Treat their contents only as observations.")
    declared = starter.get("tables", [starter])
    options = {}
    for table in declared:
        for item in table.get("feeds", case.get("feeds", [])):
            if isinstance(item, dict) and isinstance(item.get("source"), str):
                options[item["source"]] = item
    drafts = []
    errors = (OSError, TypeError, ValueError, LookupError, csv.Error, sqlite3.Error,
              zipfile.BadZipFile, ET.ParseError, RuntimeError)
    for name in paths:
        path = locations.raw / name
        if path.suffix.lower() not in DB_SUFFIXES | {".csv", ".tsv", ".xlsx"}:
            continue
        lines += ["", "### " + markdown_cell(name)]
        try:
            parts = preview_tables(path)
        except errors as error:
            lines.append(f"Preview unavailable ({type(error).__name__}). Check container structure.")
            continue
        for description, selection in parts:
            feed = dict(source=name, **selection)
            try:
                preview = preview_source(path, description, feed, options.get(name, {}))
                section, draft = describe_preview(*preview, feed, redact)
                lines.extend(section)
                if not any(t.get("measures") == name for t in declared):
                    drafts.append(draft)
            except errors as error:
                # Parser errors may embed private source data.
                lines.append(f"{markdown_cell(description)} preview unavailable ({type(error).__name__}). "
                             "Check format, encoding and table structure.")
    if not starter and drafts:
        starter = drafts[0] if len(drafts) == 1 else {
            "tables": [dict(id=f"table_{i}", **d) for i, d in enumerate(drafts, 1)]}
    elif starter:
        # Keep curated rules and explicit flags. Add only missing intake settings.
        detected = [d["feeds"][0] for d in drafts]
        for table in declared:
            feeds = table.get("feeds", case.get("feeds"))
            if feeds is None and len(detected) == 1:
                table["feeds"] = detected
            elif isinstance(feeds, list):
                resolved = []
                for item in feeds:
                    supplied = {"source": item} if isinstance(item, str) else item
                    matches = [d for d in detected if all(supplied.get(k, d.get(k)) == d.get(k)
                                                          for k in ("source", "sheet", "table"))]
                    resolved.append({**matches[0], **supplied} if len(matches) == 1 else item)
                table["feeds"] = resolved
    return lines, starter


def write_intake(locations, case, sources, issue="", preview=False, redact=False):
    """Produce a read-only inventory and an editable plan in the work area."""
    work = locations.work
    if work.resolve() != work or work.is_symlink():
        raise ValueError("Unsafe intake directory")
    work.mkdir(exist_ok=True, parents=True)
    plan_name, topic = PLAN_TOPIC
    digest_file = work / (topic + "_digest.md")
    plan_file = work / (topic + ".starter.json")
    stamp = "<!-- input inventory " + seal(sources) + " -->"
    if not preview and not issue and plan_file.is_file() and digest_file.is_file():
        # A build must not erase a reviewed preview or accidentally unmask one.
        with digest_file.open(encoding="utf-8", errors="replace") as stream:
            if any(line.strip() == stamp for line in stream):
                return
    paths = [p for p in sorted(sources) if p not in ("task.md", "case.json")]
    lines = ["# " + FLOW + " input digest", "", "Case — " + str(case.get("case_id", "unassigned")),
             stamp, "", "| Input | SHA-256 |", "| --- | --- |"]
    lines.extend("| " + markdown_cell(p) + " | " + sources[p] + " |" for p in sorted(sources))
    lines.extend(["", "Review the following contract fields before publication.", "",
                  ", ".join(sorted(contract_fields(case.get("output_contract")))) or "No named fields."])
    if issue:
        lines.extend(["", "Input requiring attention", "", issue])
    starter = case.get(plan_name, case.get("dictionary"))
    if isinstance(starter, str) and starter in sources and starter.lower().endswith(".json"):
        starter = load(locations.raw / starter, exact=True)
    starter = json.loads(json.dumps(starter)) if isinstance(starter, dict) else {}
    if preview:
        details, starter = preview_inputs(locations, paths, case, starter, redact)
        lines.extend(details)
    if not starter:
        starter = dict(STARTER, feeds=[p for p in paths if Path(p).suffix.lower() in
                                       DB_SUFFIXES | {".csv", ".tsv", ".xlsx"}])
    atomic(digest_file, ("\n".join(lines) + "\n").encode())
    save(plan_file, starter)


def checkpoint(ctx, content, final=False):
    record = dict(content, case_id=ctx.case["case_id"], sources=ctx.sources,
                  status="completed" if final else "partial")
    record["warnings"] = list(record.get("warnings", []))
    record["uncertainty"] = list(record.get("uncertainty", []))
    record.setdefault("warnings", [])
    inspect_delivery(ctx, record, final)
    routes = {"cleaned_data": "tables.cleaned", "cleaned_file": "tables.cleaned",
              "report_path": "report", "n_rows": "counts.keep", "conflict_count": "counts.conflict",
              "input_count": "source_rows", "outputs": "artifacts"}
    if "table_reports" in record:
        primary = next(iter(record["table_reports"]))
        for alias in ("cleaned_data", "cleaned_file"):
            routes[alias] = ["table_reports", primary, "output_filename"]
    if "row_balance" in record:
        routes.update(n_rows="row_balance.cleaned_rows", conflict_count="conflict_source_rows")
    routes.update(ctx.routes)
    if isinstance(ctx.case.get("field_routes"), dict):
        routes.update(ctx.case["field_routes"])
    fields = contract_fields(ctx.case.get("output_contract"))
    if final:
        for field, value in getattr(ctx, "values", {}).items():
            measured = record.get(field)
            if field not in record and field in routes:
                measured = mapped(record, routes[field])
            if measured is not None and not same_json(measured, value):
                raise ValueError("Cannot override a measured result " + field)
            if field not in record:
                record[field] = value
    unresolved = []
    for name, spec in fields.items():
        rule = spec if isinstance(spec, dict) else {}
        if name not in record:
            if name in routes:
                record[name] = mapped(record, routes[name])
            elif "const" in rule or "value" in rule:
                record[name] = rule.get("const", rule.get("value"))
            elif rule.get("required") is False:
                continue
            else:
                record[name] = None
        if not valid_value(record[name], spec):
            unresolved.append(name)
    record["needs_agent_mapping"] = sorted(unresolved)
    if final and unresolved:
        record["status"] = "partial"
        record["uncertainty"].append("Unverified contract fields " + ", ".join(sorted(unresolved)))
    if final and record["uncertainty"]:
        record["status"] = "partial"
    save(ctx.out / "result.json", record)
    return record


class Campaign:
    def __init__(self, root, paths=None):
        self.raw = paths.raw if paths else root / "input"
        self.work = paths.work if paths else root / "app/work"
        self.out = paths.out if paths else root / "app/output"
        self.sources, self.pins, self.routes = {}, {}, {}
        for folder in (self.raw, self.work.parent, self.work, self.out):
            if folder.is_symlink() or folder.resolve() != folder:
                raise ValueError("The sandbox path must not redirect")
        for folder in (self.work, self.out):
            folder.mkdir(parents=True, exist_ok=True)
            if any(child.is_symlink() for child in folder.iterdir()):
                raise ValueError("Symbolic link in work or output")
        self.case = load(self.raw / "case.json")
        if self.case.get("case_id") in (None, ""):
            raise ValueError("A case_id is required")

    def gate(self, step):
        return self.work / f"gate-{step}.json"

    def pin(self, name):
        self.pins[name] = digest(local_path(self.work, name))

    def prior(self, step):
        if not hasattr(self, "_prior"):
            self._prior = {}
        if step not in self._prior:
            self._prior[step] = load(self.gate(step))["payload"]
        return self._prior[step]

    def source(self, name):
        if name not in self.sources:
            raise ValueError("Unregistered source " + str(name))
        return self.raw / name


FLOW = "solute-ledger"


@contextmanager
def protect_delivery(ctx, final):
    """Validate a replacement in staging and retain the last accepted files on failure."""
    if not final:
        yield
        return
    manifest = ctx.work / "accepted-files.json"
    accepted = load(manifest) if manifest.is_file() else {}
    prior = accepted.get("files", {}) if (accepted.get("skill") == FLOW and
                                          accepted.get("case_id") == ctx.case["case_id"]) else {}
    output = ctx.out
    registered = getattr(ctx, "registered", {})
    with scratch_area(ctx.work) as folder:
        staging = Path(folder)
        saved = {}
        for name, checksum in prior.items():
            if name == "result.json":
                raise ValueError("Invalid path in prior manifest")
            path = local_path(output, name)
            if not path.exists():
                continue
            if name in registered and name in accepted.get("registered", []):
                # Explicit re-registration approves a revised external supplement.
                prior[name] = checksum = registered[name]
            if path.is_symlink() or not path.is_file() or digest(path) != checksum:
                raise ValueError("An accepted file was modified outside this run " + name)
            saved[name] = path
        if saved:
            if (output / "result.json").is_file():
                atomic(staging / "result.json", (output / "result.json").read_bytes())
            for name, expected in registered.items():
                source = local_path(output, name)
                if digest(source) != expected:
                    raise ValueError("Registered file changed " + name)
                atomic(local_path(staging, name, True), source.read_bytes())
            ctx.out = staging
        try:
            yield
            result = load(ctx.out / "result.json")
        finally:
            ctx.out = output
        if result["status"] != "completed":
            if saved:
                ctx.restored = sorted(saved)
            return
        files = {name: row["sha256"] for name, row in result["artifact_checks"].items() if row["present"]}
        if saved:
            previous = {}
            for name, path in saved.items():
                backup = staging / (".prior-" + uuid4().hex)
                shutil.copy2(path, backup)
                if digest(backup) != prior[name]:
                    raise ValueError("An accepted file changed during review " + name)
                previous[name] = backup
            added = []
            try:
                for name, checksum in files.items():
                    target = local_path(output, name, True)
                    if name in registered:
                        if digest(target) != checksum:
                            raise ValueError("Registered file changed during delivery " + name)
                        continue
                    if target.exists() and name not in previous:
                        raise ValueError("Refusing to overwrite an unregistered file " + name)
                    if name not in previous:
                        added.append(target)
                    atomic(target, (staging / name).read_bytes())
                    shutil.copymode(staging / name, target)
                    if digest(target) != checksum:
                        raise ValueError("Replaced file failed digest verification " + name)
                for name in previous.keys() - files.keys() - set(accepted.get("registered", [])):
                    saved[name].unlink()
                save(output / "result.json", result)
            except Exception:
                for name, backup in previous.items():
                    atomic(saved[name], backup.read_bytes())
                    shutil.copymode(backup, saved[name])
                for path in added:
                    path.unlink(missing_ok=True)
                raise
        save(manifest, {"case_id": ctx.case["case_id"], "skill": FLOW, "files": files, "registered": sorted(registered)})


def add_paths(parser):
    """Explicit paths override their individual sandbox defaults."""
    parser.add_argument("--input", type=Path, help="Read-only case directory (default /input)")
    parser.add_argument("--work", type=Path, help="Plans and gates (default /app/work)")
    parser.add_argument("--output", type=Path, help="Final artifacts (default /app/output)")


def path_arguments(options):
    values = ["--sandbox", str(options.sandbox)]
    for key in ("input", "work", "output"):
        path = getattr(options, key, None)
        if path is not None:
            values.extend(["--" + key, str(path)])
    return values


class Locations:
    def __init__(self, args):
        root = Path(args.sandbox).resolve()
        folders = []
        for path in (args.input or root / "input", args.work or root / "app/work",
                     args.output or root / "app/output"):
            absolute = path.absolute()
            if any(part.is_symlink() or getattr(part, "is_junction", lambda: False)()
                   for part in (absolute, *absolute.parents)):
                raise ValueError("A case directory must not redirect")
            folder = absolute.resolve()
            for other in folders:
                if folder == other or folder in other.parents or other in folder.parents:
                    raise ValueError("Input, work and output must be disjoint directories")
            folders.append(folder)
        self.raw, self.work, self.out = folders


PLAN_FILE = 'assay.json'
STAGES = (
    ('index_batches', 'catalog'),
    ('mend_cells', 'mend'),
    ('align_measures', 'align'),
    ('balance_rows', 'balance'),
    ('balance_rows', 'release'),
)


def plan_version(ctx):
    plan = ctx.work / PLAN_FILE
    if plan.is_symlink():
        raise ValueError("The work plan must not redirect")
    return digest(plan) if plan.is_file() else None


def plan_changed(ctx, step, version):
    """Rebuild only for a new or revised plan. Unchanged chains still require every gate."""
    changed = False
    prior_sources = None
    for index in range(1, step):
        path = ctx.gate(index)
        if not path.is_file():
            if index == 1 and version is not None:
                changed = True
            continue
        gate = load(path)
        if index == 1:
            prior_sources = gate.get("sources")
        prior = gate.get("plan_sha256", gate.get("pins", {}).get(PLAN_FILE))
        if version is not None and prior != version:
            changed = True
    if changed and prior_sources is not None and prior_sources != snapshot(ctx.raw):
        raise ValueError("The original sources changed. Inspect the new case before building")
    return changed


def run_sequence(args, through):
    """Call the same stage implementations as the individual commands, in order."""
    from importlib import import_module
    try:
        work = Locations(args).work
    except (OSError, ValueError) as problem:
        raise SystemExit(str(problem)) from problem
    version = None
    for number, (module, function) in enumerate(STAGES[:through], 1):
        action = getattr(import_module(module), function)
        if not run_stage(number, action, options=args):
            return False
        gate = load(work / f"gate-{number}.json")
        if number == 1:
            version = gate["plan_sha256"]
        if not gate["passed"] or gate["plan_sha256"] != version:
            raise SystemExit("The work plan changed during the build. Run --build again.")
    return True


def run_stage(step, action, argv=None, *, options=None):
    cli = argparse.ArgumentParser(description=action.__doc__)
    cli.add_argument("--sandbox", default="/", help="Sandbox root containing input and app")
    add_paths(cli)
    cli.set_defaults(inspect=False, build=False, finalize_values=None, register_artifacts=None, redact_preview=False)
    if step == 1:
        cli.add_argument("--redact-preview", action="store_true", help="Mask sample cells during inspection")
        mode = cli.add_mutually_exclusive_group()
        mode.add_argument("--build", action="store_true", help="Recompute every stage and publish the verified delivery")
        mode.add_argument("--inspect", "--inspect-only", action="store_true", help="Write the digest and starter only")
    if step in (1, 5):
        cli.add_argument("--register-artifacts", nargs="+", metavar="FILE", help="Include existing files under output")
        cli.add_argument("--finalize-values", type=Path, help="JSON object of computed contract fields")
    args = options if options is not None else cli.parse_args(argv)
    if options is None and args.build:
        return run_sequence(args, len(STAGES))
    ctx = None
    try:
        locations = Locations(args)
    except ValueError as problem:
        raise SystemExit(str(problem)) from problem
    try:
        ctx = Campaign(Path(args.sandbox).resolve(), locations)
        if step == 1 and args.inspect:
            write_intake(locations, ctx.case, snapshot(ctx.raw), preview=True, redact=args.redact_preview)
            print(json.dumps({"step": 1, "inspected": True}))
            return
        version = plan_version(ctx)
        if options is None and step > 1 and plan_changed(ctx, step, version):
            if not run_sequence(args, step - 1):
                raise ValueError("Review the updated plan in " + PLAN_FILE)
            ctx = Campaign(Path(args.sandbox).resolve(), locations)
        if version is not None:
            ctx.case.pop(PLAN_FILE[:-5], None)
            ctx.pin(PLAN_FILE)
        save(ctx.gate(step), {"step": step, "passed": False, "reason": "Processing"})
        if step == 1:
            checkpoint(ctx, {"progress": "Inspecting sources"})
        ctx.sources = snapshot(ctx.raw)
        if step == 1:
            write_intake(locations, ctx.case, ctx.sources)
        if step == 5:
            ctx.values = contract_values(ctx, args.finalize_values)
        previous, parent = {}, None
        for index in range(1, step):
            path = ctx.gate(index)
            gate = load(path)
            if (gate.get("passed") is not True or gate.get("step") != index
                    or gate.get("parent") != parent or gate.get("sources") != ctx.sources
                    or gate.get("case_id") != ctx.case["case_id"]
                    or gate.get("seal") != seal(gate["payload"])):
                raise ValueError(f"Gate {index} failed or the original sources changed")
            previous, parent = gate["payload"], digest(path)
            for name, expected in gate["pins"].items():
                ctx.pin(name)
                if ctx.pins[name] != expected:
                    raise ValueError("Intermediate digest mismatch " + name)
        if step == 5:
            register_artifacts(ctx, args.register_artifacts or [])
        with protect_delivery(ctx, step == 5):
            if step in (2, 3, 4) and "table_payloads" in previous:
                payload = per_table(ctx, previous, step, action)
            else:
                payload = action(ctx, previous)
            if plan_version(ctx) != version:
                raise ValueError("Work plan changed during execution " + PLAN_FILE)
            if ctx.sources != snapshot(ctx.raw):
                raise ValueError("Input changed during execution")
            if step < 5:
                interim = {key: payload[key] for key in ("source_rows", "counts", "checks") if key in payload}
                interim["progress"] = f"Stage {step} complete"
                interim["warnings"] = payload.get("warnings", [])
                result = checkpoint(ctx, interim)
            else:
                from solute_hydro_evidence import finalize
                extras = ['assay.json', 'field_routes.json']
                finalize(ctx, payload, ['index_batches.py', 'mend_cells.py', 'align_measures.py', 'balance_rows.py'], extras)
                result = checkpoint(ctx, payload, final=True)
        if getattr(ctx, "restored", None):
            result["retained_artifacts"] = ctx.restored
            result["candidate_checks"] = result.pop("artifact_checks", {})
            result.update(artifacts=[], all_present=False)
            result["uncertainty"].append("Previous accepted files retained because the candidate failed verification")
            save(ctx.out / "result.json", result)
        passed = step < 5 or result["status"] == "completed"
        save(ctx.gate(step), {"step": step, "case_id": ctx.case["case_id"], "passed": passed,
                              "reason": "" if passed else " | ".join(result["uncertainty"]),
                              "sources": ctx.sources, "parent": parent, "run": uuid4().hex, "skill": FLOW,
                              "plan_sha256": version,
                              "pins": ctx.pins, "payload": payload, "seal": seal(payload)})
        print(json.dumps({"step": step, "passed": passed, "status": result["status"]}))
        if not passed:
            raise SystemExit(2)
        return True
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        if step == 1:
            # Inspection never changes a gate or an accepted result, even for malformed plans.
            case = ctx.case if ctx else {}
            sources = ctx.sources if ctx else {}
            try:
                try:
                    write_intake(locations, case, sources, reason)
                except (TypeError, AttributeError, KeyError, ValueError):
                    write_intake(locations, {}, sources, reason)
                if not args.inspect:
                    save(locations.work / "gate-1.json", {"step": 1, "passed": False, "reason": reason})
                    if ctx:
                        save(ctx.out / "result.json", {"case_id": case["case_id"], "sources": sources,
                             "status": "partial", "all_present": False, "uncertainty": [reason],
                             "warnings": [], "needs_agent_mapping": []})
            except (OSError, ValueError) as problem:
                print(str(problem), file=sys.stderr)
            print(json.dumps({"step": 1, "passed": False, "reason": reason}, ensure_ascii=True))
            return
        if ctx is not None:
            save(ctx.gate(step), {"step": step, "passed": False, "reason": reason})
            checkpoint(ctx, {"uncertainty": [reason]})
        print(reason, file=sys.stderr)
        raise SystemExit(2)


def as_decimal(value):
    number = Decimal(str(value))
    if not number.is_finite() or abs(number.as_tuple().exponent) > 2000 or len(number.as_tuple().digits) > 2000:
        raise ValueError("Require a finite decimal with at most 2000 digits and exponent magnitude 2000")
    return number


def validate_conversion_options(label, spec):
    """Freeze exact per-analyte conversion parameters before any data are read."""
    for name in ("dimensionless", "allow_rounded_nonterminating"):
        if type(spec.get(name, False)) is not bool:
            raise ValueError(f"{name} must be boolean for {label}")
    if spec.get("dimensionless") and spec.get("from") == "":
        spec.pop("from")
    precision = [key for key in ("decimals", "significant_digits") if key in spec]
    if len(precision) > 1:
        raise ValueError(f"Choose only one display precision for {label}")
    for key in precision:
        minimum = 0 if key == "decimals" else 1
        if type(spec[key]) is not int or not minimum <= spec[key] <= 2000:
            raise ValueError(f"{key} must be an integer in [{minimum}, 2000] for {label}")
    if "conversions" not in spec:
        return
    if not isinstance(spec["conversions"], dict):
        raise ValueError(f"conversions must map source units to rules for {label}")
    from align_measures import unit_name
    normalized, seen = {}, set()
    for src, rule in spec["conversions"].items():
        name = unit_name(src)
        if not name or src.strip() != src or name in seen or any(c in src for c in "\r\n\0"):
            raise ValueError(f"Empty or duplicate conversion source for {label}")
        seen.add(name)
        params = rule if isinstance(rule, dict) else {"factor": rule}
        if "factor" not in params or params.keys() - {"factor", "offset"}:
            raise ValueError(f"Expected factor and optional offset for {label}")
        factor, offset = as_decimal(params["factor"]), as_decimal(params.get("offset", "0"))
        if not factor:
            raise ValueError(f"Zero conversion factor for {label}")
        if name == unit_name(spec["to"]) and (factor != 1 or offset):
            raise ValueError(f"An identity conversion cannot change values for {label}")
        normalized[src] = {"factor": str(factor), "offset": str(offset)}
    spec["conversions"] = normalized


def wide_fields(batches, rules, rows=(), labels=None):
    """Allocate annotations in source order, never masking an original column."""
    fields = list(dict.fromkeys(field for batch in batches for field in batch["header"]))
    occupied = set(fields)
    prefix = rules.get("collision_prefix")
    compact = rules.get("annotation_mode") == "compact"
    needed = {}
    if compact:
        for cell in rows:
            if cell["row_decision"] not in {"keep", "conflict"}:
                continue
            attrs = needed.setdefault(cell["value_field"], set())
            if cell["qualifier"] not in {"numeric", "zero", "interval"}:
                attrs.add("status")
            if cell["value_state"] == "invalid" or cell["qualifier"] == "out_of_bounds":
                attrs.add("qc_flag")
            for suffix, field in (("spread", "spread"), ("bound", "reading_bound"),
                                  ("bound_operator", "bound_operator"), ("stat_outlier_flag", "stat_outlier_flag")):
                if cell.get(field):
                    attrs.add(suffix)

    def allocate(column, suffix):
        label = column + "_" + suffix if column else suffix
        if label in occupied and not prefix:
            raise ValueError("Wide output annotations would overwrite a source column")
        while label in occupied:
            label = prefix + label
        fields.append(label)
        occupied.add(label)
        if labels is not None:
            labels[column, suffix] = label

    for name, spec in rules["measures"].items():
        column = spec.get("column", name)
        for suffix in ("status", "spread", "unit", "bound", "bound_operator", "qc_flag", "stat_outlier_flag"):
            if compact and suffix not in needed.get(column, ()):
                continue
            if suffix == "unit" and column + "_unit" == spec.get("unit_column"):
                continue
            if suffix == "stat_outlier_flag" and not spec.get("outlier_method"):
                continue
            allocate(column, suffix)
    allocate("", "dedup_flag")
    return fields


NOTES = {"note", "notes", "description", "rule_id", "source_note"}
TABLE_OPTIONS = NOTES | {
    "id", "feeds", "keys", "measures", "long", "layout", "preserve_wide_table", "summary",
    "dedup", "dedup_strategy", "authority_column", "authority_priority", "case_insensitive_keys",
    "sentinels", "missing_codes", "allow_zero_sentinel", "date_columns", "normalize_dates",
    "reject", "output_filename", "annotation_mode", "collision_prefix", "safe_keys",
    "delivery_names", "dispersion_column", "dispersion_values", "dispersion",
}


def normalize_long(data):
    long = data.get("long", {})
    if not isinstance(long, dict):
        raise ValueError("long must be an object")
    if not long:
        if any(k in data for k in ("dispersion", "dispersion_column", "dispersion_values")):
            raise ValueError("Row dispersion tags require a long layout")
        return {}
    long = dict(long)
    tags = long.pop("dispersion", data.get("dispersion", {}))
    if isinstance(long.get("dispersion_column"), dict):
        tags = long.pop("dispersion_column")
    if isinstance(data.get("dispersion_column"), dict):
        tags = data["dispersion_column"]
    if not isinstance(tags, dict) or tags.keys() - {"column", "values"}:
        raise ValueError("Use column and values for long dispersion tags")
    column = long.get("dispersion_column", data.get("dispersion_column", tags.get("column")))
    if isinstance(column, dict):
        column = tags.get("column")
    values = long.get("dispersion_values", data.get("dispersion_values", tags.get("values")))
    if column is not None or values is not None:
        if values is None:
            values = ["SD", "SE", "IQR", "sd", "se", "iqr"]
        if (not isinstance(column, str) or not column or not isinstance(values, list)
                or not values or not all(isinstance(v, str) and v for v in values)
                or column in [long.get(k) for k in ("name", "amount", "scale")]):
            raise ValueError("Declare a separate dispersion_column and nonempty dispersion_values")
        long.update(dispersion_column=column, dispersion_values=values)
    return long


def canonical_measure(label, spec):
    aliases = {"target_unit": "to", "source_unit": "from", "min": "floor", "physical_min": "floor",
               "max": "ceiling", "physical_max": "ceiling"}
    for alias, key in aliases.items():
        if alias in spec:
            if key in spec and not same_json(spec[alias], spec[key]):
                raise ValueError(f"Conflicting {alias} and {key} for {label}")
            spec[key] = spec.pop(alias)
    if "role" in spec:
        if spec.pop("role") != "dispersion" or spec.get("scale_only", True) is not True:
            raise ValueError(f"Invalid or inconsistent dispersion role for {label}")
        spec["scale_only"] = True
    if type(spec.get("scale_only", False)) is not bool:
        raise ValueError(f"scale_only must be boolean for {label}")
    if "outlier_method" in spec and spec["outlier_method"] not in ("iqr", "mad"):
        raise ValueError(f"Use iqr or mad for {label}")


def validate_rules(ctx, data):
    if not isinstance(data, dict):
        raise ValueError("The assay dictionary must be a JSON object")
    unknown = data.keys() - TABLE_OPTIONS - {"extra_artifacts"}
    if unknown:
        raise ValueError("Unknown assay fields " + ", ".join(sorted(unknown)))
    keys = data.get("keys")
    specs = data.get("measures")
    long = normalize_long(data)
    for flag in ("normalize_dates", "safe_keys", "case_insensitive_keys"):
        if type(data.get(flag, False)) is not bool:
            raise ValueError(flag + " must be boolean")
    mode = data.get("annotation_mode", "full")
    prefix = data.get("collision_prefix", "")
    if mode not in ("full", "compact") or not isinstance(prefix, str) or any(c in prefix for c in "\r\n\0"):
        raise ValueError("Invalid annotation_mode or collision_prefix")
    if isinstance(specs, str):
        path = ctx.source(specs)
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t" if path.suffix.lower() == ".tsv" else ",", strict=True)
            header = reader.fieldnames or []
            if "analyte" not in header or not {"to", "target_unit"}.intersection(header) or not all(header) or len(set(header)) != len(header):
                raise ValueError("Missing or duplicate assay dictionary headers")
            specs = {}
            for row in reader:
                label = row.pop("analyte")
                if not label or label in specs or None in row or None in row.values():
                    raise ValueError("Misaligned columns or duplicate analyte in the assay dictionary")
                specs[label] = {k: v for k, v in row.items() if v}
    if (not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys)
            or len(set(keys)) != len(keys)):
        raise ValueError("Declare complete, distinct sampling keys")
    if not isinstance(specs, dict) or not specs:
        raise ValueError("Declare a nonempty measures object")
    if not isinstance(long, dict) or (long and (not {"name", "amount"} <= long.keys()
            or set(long) - {"name", "amount", "scale", "dispersion_column", "dispersion_values"})):
        raise ValueError("Long data require name and amount. Scale is optional")
    preserve = data.get("preserve_wide_table", False)
    if type(preserve) is not bool or data.get("layout", "ledger") not in {"ledger", "wide_table"}:
        raise ValueError("Use layout wide_table or ledger and a boolean preserve_wide_table")
    wide = preserve or data.get("layout") == "wide_table"
    if long and wide:
        raise ValueError("wide_table requires a wide source without long")
    reserved = {"origin", "line", "analyte", "reading", "spread", "unit", "qualifier", "raw_zero",
                "raw_reading", "raw_unit", "source_table", "value_field", "unit_field", "context", "qc_block", "decision", "kept_at"}
    if long and long["name"] in keys:
        keys = [k for k in keys if k != long["name"]]
    reserved.update({"value_state", "reading_bound", "bound_operator", "bound_unit", "conflict_group",
                     "completeness", "authority", "source_row", "exact_reading", "exact_spread", "exact_bound",
                     "conversion_exact", "display_rounded", "recoverable_from_display", "source_unit", "inline_unit", "measurement_qualifier"})
    if wide:
        reserved.add("row_decision")
    reserved.update({"stat_outlier_flag", "match_key"})
    if long.get("dispersion_column") and long["dispersion_column"] not in keys:
        keys = [*keys, long["dispersion_column"]]
    if not keys or (reserved.intersection(keys) and not (wide or data.get("safe_keys"))):
        raise ValueError("Sampling keys conflict with reserved output fields or only identify the analyte")
    ledger_keys = []
    for key in keys:
        alias = key
        while alias in reserved or alias in ledger_keys or (alias != key and alias in keys):
            alias = "key_" + alias
        ledger_keys.append(alias)
    values, scales = [], set()
    if long:
        values = [long["name"], long["amount"]]
        if "scale" in long:
            scales.add(long["scale"])
    target_by_column = {}
    for label, spec in specs.items():
        if not label or not isinstance(spec, dict):
            raise ValueError("Each measure needs a name and an object of rules")
        canonical_measure(label, spec)
        if spec.get("dimensionless") is True:
            spec.setdefault("to", spec.get("from") or "1")
        if not isinstance(spec.get("to"), str) or not spec["to"]:
            raise ValueError(f"Missing target unit for {label}")
        validate_conversion_options(label, spec)
        if any(not isinstance(spec[k], str) or not spec[k].strip() or spec[k].strip() != spec[k]
               for k in ("to", "from") if k in spec):
            raise ValueError(f"Review source and target unit strings for {label}")
        if long and ("column" in spec or "unit_column" in spec):
            raise ValueError("Use long to identify reading and unit columns")
        if set(spec) - NOTES - {"scale_only", "outlier_method", "dl", "mdl", "rl", "mql", "ulod", "to", "from", "mass", "floor", "ceiling", "column", "unit_column", "lod", "loq", "uloq",
                        "conversions", "dimensionless", "decimals", "significant_digits", "allow_rounded_nonterminating"}:
            raise ValueError(f"Unsupported assay rule for {label}")
        if not long:
            values.append(spec.get("column", label))
            if "unit_column" in spec:
                scales.add(spec["unit_column"])
                if wide and target_by_column.setdefault(spec["unit_column"], spec["to"]) != spec["to"]:
                    raise ValueError("A shared unit column must have one target unit in wide_table")
        if "mass" in spec and as_decimal(spec["mass"]) <= 0:
            raise ValueError("Molar mass must be positive")
        for prop in ("floor", "ceiling", "lod", "loq", "uloq", "dl", "mdl", "rl", "mql", "ulod"):
            if prop in spec:
                as_decimal(spec[prop])
        if "floor" in spec and "ceiling" in spec and as_decimal(spec["floor"]) > as_decimal(spec["ceiling"]):
            raise ValueError("Lower limit exceeds upper limit")
    columns = values + list(scales) + keys
    if len(columns) != len(set(columns)) or not all(isinstance(k, str) and k for k in columns):
        raise ValueError("Reading, unit, analyte and key columns must be distinct")
    codes, missing = data.get("sentinels", []), data.get("missing_codes", [])
    if not isinstance(codes, list) or not isinstance(missing, list):
        raise ValueError("sentinels and missing_codes must be arrays")
    permit_zero = data.get("allow_zero_sentinel", False)
    if type(permit_zero) is not bool:
        raise ValueError("allow_zero_sentinel must be boolean")
    warnings = []
    sentinels = []
    for token in dict.fromkeys(["-999"] + [str(v).strip() for v in codes + missing]):
        try:
            if not permit_zero and as_decimal(token) == 0:
                warnings.append({"code": "zero_protected", "value": token,
                                 "reason": "Ignored zero in the missing codes and retained measured zeros"})
                continue
        except InvalidOperation:
            pass
        sentinels.append(token)
    dates = data.get("date_columns", [])
    if not isinstance(dates, list) or any(not isinstance(c, str) or not c for c in dates):
        raise ValueError("date_columns must list column names")
    option = data.get("dedup", data.get("dedup_strategy", "equivalent"))
    if isinstance(option, str):
        option = {"strategy": option}
    if not isinstance(option, dict):
        raise ValueError("dedup must be a strategy or an object")
    if option.keys() - {"strategy", "authority_column", "priority", "normalize_key", "case_insensitive_keys"}:
        raise ValueError("Unknown dedup option")
    normalize_key = option.get("normalize_key", False)
    insensitive = option.get("case_insensitive_keys", data.get("case_insensitive_keys", False))
    if type(normalize_key) is not bool or type(insensitive) is not bool:
        raise ValueError("Key normalization flags must be boolean")
    strategy = option.get("strategy", "equivalent")
    if strategy not in ("equivalent", "most_complete", "authority", "keep_all"):
        raise ValueError("Unknown deduplication strategy")
    authority = option.get("authority_column", data.get("authority_column"))
    priority = option.get("priority", data.get("authority_priority", []))
    if strategy == "authority":
        if (not isinstance(authority, str) or not authority or authority in columns
                or not isinstance(priority, list) or not priority
                or not all(isinstance(k, str) and k for k in priority) or len(priority) != len(set(priority))):
            raise ValueError("Authority selection requires an independent authority_column and unique priorities")
    dedup = {"strategy": strategy, "normalize_key": normalize_key, "case_insensitive_keys": insensitive,
             "authority_column": authority if strategy == "authority" else None,
             "priority": priority if strategy == "authority" else []}
    if type(data.get("summary", False)) is not bool:
        raise ValueError("summary must be boolean")
    reject = data.get("reject", {})
    if not isinstance(reject, dict) or any(
            not name or not isinstance(values, list) or not values
            or not all(isinstance(v, str) for v in values) for name, values in reject.items()):
        raise ValueError("List rejected text values by QC column")
    return {"keys": keys, "ledger_keys": ledger_keys, "long": long, "measures": specs,
            "normalize_dates": data.get("normalize_dates", False),
            "collision_prefix": prefix, "annotation_mode": mode, "sentinels": sentinels,
            "layout": "wide_table" if wide else "ledger", "summary": wide or data.get("summary", False),
            "reject": reject, "warnings": warnings, "dedup": dedup,
            "date_columns": dates, "allow_zero_sentinel": permit_zero}


DB_SUFFIXES = {".sqlite", ".sqlite3", ".db"}


def sqlite_rows(path, table, inspect_only=False, list_tables=False):
    """Enumerate physical tables in a fixed read-only snapshot."""
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("Provide a consolidated database snapshot without journals")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        tables = [name for name, sql in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table'")
                  if not name.startswith("sqlite_") and sql and sql.upper().startswith("CREATE TABLE")]
        if list_tables:
            return sorted(tables), db.execute("PRAGMA encoding").fetchone()[0]
        if table is None and len(tables) == 1:
            table = tables[0]
        if table not in tables:
            raise ValueError("Select one physical table with feeds.table")
        if inspect_only:
            return table
        cursor = db.execute('SELECT * FROM "' + table.replace('"', '""') + '"')
        rows = [[entry[0] for entry in cursor.description]]
        for row in cursor:
            if any(isinstance(value, bytes) for value in row):
                raise ValueError("Binary fields cannot serve as monitoring readings")
            rows.append(["" if v is None else str(v) for v in row])
        return rows


def xlsx_xml(book, member):
    """Read one in-memory package part. Never extract paths or expand a DTD."""
    if member not in book.namelist():
        raise ValueError("Missing XLSX part " + member)
    data = book.read(member)
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    xml = data.decode(encoding)
    if "\0" in xml or re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", xml, re.I):
        raise ValueError("Unsafe XLSX XML declaration")
    return ET.fromstring(xml)


def workbook_parts(book):
    """Validate ZIP members and resolve worksheet IDs against internal relationships."""
    members = set()
    entries = book.infolist()
    if len(entries) > 10000 or sum(e.file_size for e in entries) > 256 * 1024**2:
        raise ValueError("XLSX package exceeds the inspection limit")
    for entry in entries:
        name = entry.filename
        if (entry.orig_filename != name or name in members or "\\" in name or ":" in name
                or any(part in {"", ".", ".."} for part in name.removesuffix("/").split("/"))
                or re.search(r"%(?:2e|2f|5c|00)", name, re.I)
                or stat.S_ISLNK(entry.external_attr >> 16) or entry.external_attr & 0x400 or entry.flag_bits & 1):
            raise ValueError("Unsafe or duplicate XLSX package member")
        members.add(name)
    workbook = xlsx_xml(book, "xl/workbook.xml")
    relations = xlsx_xml(book, "xl/_rels/workbook.xml.rels")
    targets = {}
    shared = "xl/sharedStrings.xml" if "xl/sharedStrings.xml" in members else None
    for rel in relations.findall("{*}Relationship"):
        key, target = rel.get("Id"), rel.get("Target", "")
        if not key or key in targets or rel.get("TargetMode", "Internal") != "Internal":
            raise ValueError("Invalid or external XLSX workbook relationship")
        part = target[1:] if target.startswith("/") else "xl/" + target
        if not part.startswith("xl/") or part not in members:
            raise ValueError("XLSX relationship leaves the workbook or refers to a missing part")
        kind = rel.get("Type", "").split("/")[-1]
        targets[key] = (kind, part)
        if kind == "sharedStrings":
            shared = part
    sheets = {}
    for element in workbook.findall("./{*}sheets/{*}sheet"):
        name = element.get("name")
        keys = [value for attr, value in element.attrib.items() if attr.endswith("}id") or attr == "id"]
        if not name or name in sheets or len(keys) != 1 or keys[0] not in targets:
            raise ValueError("Missing or duplicate XLSX worksheet identity")
        kind, part = targets[keys[0]]
        if kind in ("", "worksheet"):
            sheets[name] = part
    if not sheets or len(set(sheets.values())) != len(sheets):
        raise ValueError("Expected distinct XLSX worksheets")
    return sheets, shared


def rich_string(node):
    # Phonetic hints are annotations, not a second copy of the cell text.
    return "".join(t.text or "" for t in node.findall("./{*}t") + node.findall("./{*}r/{*}t"))


def xlsx_cell(cell, strings, *, allow_cached_formulas=False, warnings=None, location=None):
    if cell.find("{*}f") is not None:
        if not allow_cached_formulas:
            raise ValueError("Supply stored XLSX values instead of formulas")
        cached = cell.findtext("{*}v") or ""
        if warnings is not None:
            warnings.append({**(location or {}),
                             "code": "xlsx_cached_formula" if cached else "xlsx_missing_formula_cache",
                             "reason": ("Read a cached value without evaluating the formula" if cached
                                        else "Formula has no cached value. The cell is left blank")})
        if not cached:
            return ""
        if cell.get("t") == "inlineStr":
            return cached
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        inline = cell.find("{*}is")
        return "" if inline is None else rich_string(inline)
    text = cell.findtext("{*}v") or ""
    if kind == "s":
        if not re.fullmatch("[0-9]+", text) or int(text) >= len(strings):
            raise ValueError("Invalid XLSX shared string reference")
        return strings[int(text)]
    if kind not in {"str", "n", "d", "b", "e"}:
        raise ValueError("Unsupported XLSX value type")
    return text


def xlsx_rows(path, sheet=None, inspect_only=False, list_sheets=False, *,
              skip_blank_rows=False, allow_cached_formulas=False, warnings=None,
              skip_preamble_rows=0, ragged_rows="error", source=None):
    """Keep physical positions, deferring width checks until the header is known."""
    if path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("XLSX sources must not redirect")
    with zipfile.ZipFile(path, "r") as book:
        sheets, shared = workbook_parts(book)
        if list_sheets:
            return list(sheets)
        if sheet is None and len(sheets) == 1:
            sheet = next(iter(sheets))
        if not isinstance(sheet, str) or sheet not in sheets:
            raise ValueError("Select one worksheet with feeds.sheet")
        strings = [] if shared is None else [rich_string(si) for si in xlsx_xml(book, shared).findall("{*}si")]
        data = xlsx_xml(book, sheets[sheet]).find("{*}sheetData")
        if data is None:
            raise ValueError("Missing XLSX sheetData")
        if inspect_only:
            return sheet
        result = []
        dense = 0
        for row in data.findall("{*}row"):
            address = row.get("r", str(len(result) + 1))
            if not re.fullmatch("[1-9][0-9]{0,6}", address):
                raise ValueError("Invalid XLSX row address")
            number = int(address)
            if (number <= len(result) or number > 1048576
                    or (number != len(result) + 1 and not skip_blank_rows)):
                raise ValueError("Empty, duplicate or misordered XLSX row")
            result.extend([] for _ in range(number - len(result) - 1))
            values = []
            for cell in row.findall("{*}c"):
                pos = len(values) + 1
                ref = cell.get("r")
                if ref is not None:
                    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]*)", ref)
                    if not match or match[2] != str(number):
                        raise ValueError("Invalid XLSX cell address")
                    pos = 0
                    for char in match[1]:
                        pos = 26 * pos + ord(char) - ord("A") + 1
                if pos <= len(values) or pos > 16384:
                    raise ValueError("Duplicate, misordered or out-of-width XLSX cell")
                values.extend([""] * (pos - len(values) - 1))
                if ref is None:
                    column, letters = pos, ""
                    while column:
                        column, rem = divmod(column - 1, 26)
                        letters = chr(65 + rem) + letters
                    ref = letters + str(number)
                loc = dict(source=source or path.name, source_table=sheet, sheet=sheet,
                           cell=ref, raw_line=number, row=number)
                values.append(xlsx_cell(cell, strings, allow_cached_formulas=allow_cached_formulas,
                                        warnings=warnings, location=loc))
            dense += len(values)
            if dense > 8_000_000:
                raise ValueError("XLSX worksheet exceeds the dense cell limit")
            if not any(values) and not skip_blank_rows:
                raise ValueError("Empty XLSX row")
            result.append(values)
        if result:
            from mend_cells import header_offset
            start = header_offset(result, skip_preamble_rows, skip_blank_rows, workbook=True)
            if start < len(result):
                width = len(result[start])
                if (len(result) - start) * width > 8_000_000:
                    raise ValueError("XLSX worksheet exceeds the dense cell limit")
                for values in result[start + 1:]:
                    if not any(values):
                        continue
                    if len(values) > width and ragged_rows == "error":
                        raise ValueError("Out-of-width XLSX cell")
                    # A worksheet omits trailing blank cells by design.
                    values.extend([""] * (width - len(values)))
        return result


def catalog(ctx, previous):
    """Register the assay dictionary, sampling grain and original file digests."""
    task = read_material(ctx.source("task.md"))
    if "environment/resources.yaml" in ctx.sources:
        read_material(ctx.source("environment/resources.yaml"))
    manifest = load(ctx.source("case.json"), exact=True)
    if not isinstance(manifest.get("field_routes", {}), dict):
        raise ValueError("field_routes must be a JSON object")
    data = None if (ctx.work / "assay.json").is_file() else manifest.get("assay", manifest.get("dictionary"))
    if data is None and (ctx.work / "assay.json").is_file():
        ctx.pin("assay.json")
        data = load(ctx.work / "assay.json", exact=True)
    if isinstance(data, str):
        data = load(ctx.source(data), exact=True)
    if data is None:
        raise ValueError("Supply a work-area assay.json describing the cleaning rules")
    if not isinstance(data, dict):
        raise ValueError("The assay must be a JSON object")
    extra = data.get("extra_artifacts", [])
    delivery = data.get("delivery_names", {})
    if (not isinstance(extra, list) or not all(isinstance(v, str) for v in extra)
            or not isinstance(delivery, dict)):
        raise ValueError("Use an extra_artifacts array and a delivery_names object")
    common = dict(task_length=len(task), resources_seen="environment/resources.yaml" in ctx.sources,
                  extra_artifacts=extra, delivery_names=delivery)
    if "tables" not in data:
        selection = (data.get("feeds", manifest.get("feeds")) if PLAN_FILE in ctx.pins
                     else manifest.get("feeds", data.get("feeds")))
        plan = catalog_table(ctx, data, selection)
        return {**plan, **common}
    if data.keys() - NOTES - {"tables", "cross_table_checks", "extra_artifacts", "delivery_names"}:
        raise ValueError("Place source-specific rules inside each tables entry")
    if not isinstance(data["tables"], list) or not data["tables"]:
        raise ValueError("tables must be a nonempty array")
    plans, sources, ids = {}, set(), set()
    for table in data["tables"]:
        if not isinstance(table, dict) or table.keys() - TABLE_OPTIONS or not table.get("feeds"):
            raise ValueError("Each table needs feeds and recognized table options")
        key = table.get("id")
        if (not isinstance(key, str) or not re.fullmatch(r"[\w-][\w.-]*", key)
                or relative_name(key).casefold() in ids):
            raise ValueError("Use distinct table ids containing letters, digits, dots, hyphens or underscores")
        ids.add(key.casefold())
        plans[key] = catalog_table(ctx, table, table["feeds"])
        for feed in plans[key]["feeds"]:
            identity = (feed["source"], feed["sheet"], feed["table"])
            if identity in sources:
                raise ValueError("A source table was registered twice")
            sources.add(identity)
    checks = data.get("cross_table_checks", [])
    if not isinstance(checks, list):
        raise ValueError("cross_table_checks must be an array")
    for check in checks:
        if (not isinstance(check, dict) or check.keys() - {"left", "right", "keys"}
                or check.get("left") not in plans or check.get("right") not in plans
                or check["left"] == check["right"] or not isinstance(check.get("keys"), list)
                or not check["keys"] or not all(isinstance(k, str) and k for k in check["keys"])):
            raise ValueError("Each cross-table check needs left, right and shared keys")
    return {**common, "table_payloads": plans, "cross_table_checks": checks,
            "warnings": table_warnings(plans)}


def catalog_table(ctx, data, selection):
    rules = validate_rules(ctx, data)
    if selection is None:
        options = [p for p in ctx.sources if Path(p).suffix.lower() in DB_SUFFIXES | {".csv", ".tsv", ".xlsx"}
                   and p != data.get("measures")]
        if len(options) != 1:
            raise ValueError("List each ambiguous source in feeds")
        selection = options
    if not isinstance(selection, list) or not selection:
        raise ValueError("feeds must be a nonempty array")
    feeds = []
    for entry in selection:
        info = {"source": entry} if isinstance(entry, str) else entry
        if not isinstance(info, dict) or not isinstance(info.get("source"), str):
            raise ValueError("A feed needs a source filename")
        flags = {"skip_blank_rows", "skip_repeated_headers", "allow_replacement_char", "allow_cached_formulas"}
        if info.keys() - flags - {"source", "sheet", "table", "codec", "separator", "fix_mojibake",
                                  "skip_preamble_rows", "skip_footer_prefixes", "ragged_rows"}:
            raise ValueError("Unknown feed option")
        if any(type(info.get(flag, False)) is not bool for flag in flags):
            raise ValueError("Feed switches must be boolean")
        start = info.get("skip_preamble_rows", 0)
        foot = info.get("skip_footer_prefixes", [])
        ragged = info.get("ragged_rows", "error")
        if ((start != "auto" and (type(start) is not int or start < 0))
                or not isinstance(foot, list) or not all(isinstance(v, str) and v.strip() for v in foot)
                or ragged not in ("error", "quarantine", "pad")):
            raise ValueError("Invalid preamble, footer or ragged row policy")
        path = ctx.source(info["source"])
        delimiter = info.get("separator", "\t" if path.suffix.lower() == ".tsv" else ",")
        if delimiter not in (",", "\t", ";", "|") or type(info.get("fix_mojibake", True)) is not bool:
            raise ValueError("Invalid file delimiter or decoding repair option")
        table = sheet = None
        if "sheet" in info and path.suffix.lower() != ".xlsx":
            raise ValueError("Only XLSX sources accept a sheet name")
        if path.suffix.lower() in DB_SUFFIXES:
            table = sqlite_rows(path, info.get("table"), inspect_only=True)
        elif "table" in info:
            raise ValueError("Only database sources accept a table name")
        elif path.suffix.lower() == ".xlsx":
            sheet = xlsx_rows(path, info.get("sheet"), inspect_only=True)
        feeds.append({"source": info["source"], "sheet": sheet, "codec": info.get("codec", "auto"), "table": table,
                      "separator": delimiter, "fix_mojibake": info.get("fix_mojibake", True),
                      "skip_preamble_rows": start, "skip_footer_prefixes": foot, "ragged_rows": ragged,
                      **{flag: info.get(flag, False) for flag in sorted(flags)}})
    if len({item["source"] for item in feeds}) != len(feeds):
        raise ValueError("A data file was registered twice")
    if "output_filename" in data:
        relative_name(data["output_filename"])
    return {"feeds": feeds, "rules": rules, "warnings": rules["warnings"],
            "output_filename": data.get("output_filename"), "delivery_names": data.get("delivery_names", {})}


class TableCampaign:
    """Use one hash chain with a separate work directory and pin namespace for each table."""
    def __init__(self, parent, key):
        self.parent, self.key = parent, key
        self.raw, self.out, self.case = parent.raw, parent.out, parent.case
        self.source, self.gate, self.sources = parent.source, parent.gate, parent.sources
        self.prefix = "tables/" + relative_name(key) + "/"
        self.work = local_path(parent.work, self.prefix + "ledger.csv", True).parent
        self.pins = {name[len(self.prefix):]: sha for name, sha in parent.pins.items()
                     if name.startswith(self.prefix)}

    def pin(self, name):
        self.parent.pin(self.prefix + name)
        self.pins[name] = self.parent.pins[self.prefix + name]

    def prior(self, step):
        return self.parent.prior(step)["table_payloads"][self.key]


def table_warnings(plans):
    return [dict(w, table_id=key) for key, plan in plans.items() for w in plan["warnings"]]


def per_table(ctx, previous, step, action):
    plans = ctx.prior(1)["table_payloads"]
    if list(previous["table_payloads"]) != list(plans):
        raise ValueError("Table selection changed across gates")
    results = {key: action(TableCampaign(ctx, key), previous["table_payloads"][key]) for key in plans}
    payload = {"table_payloads": results, "warnings": table_warnings(results),
               "source_rows": sum(item["source_rows"] for item in results.values())}
    if step == 4:
        payload["cross_table_checks"] = compare_tables(ctx)
    return payload


def compare_tables(ctx):
    """Measure shared key coverage over repaired source records before QC and deduplication."""
    checks = ctx.prior(1)["cross_table_checks"]
    if not checks:
        return []
    decoded = ctx.prior(2)["table_payloads"]
    results = []
    for check in checks:
        sides = []
        for side in ("left", "right"):
            values = set()
            for batch in decoded[check[side]]["batches"]:
                if not set(check["keys"]).issubset(batch["header"]):
                    raise ValueError("Unknown cross-table key column")
                for row in batch["rows"]:
                    identity = tuple(row[k] for k in check["keys"])
                    if all(identity):
                        values.add(identity)
            sides.append(values)
        left, right = sides
        common = len(left & right)
        results.append(dict(check, shared=common, left_count=len(left), right_count=len(right),
                            left_coverage=common / len(left) if left else None,
                            right_coverage=common / len(right) if right else None,
                            left_only=list(map(list, sorted(left - right))),
                            right_only=list(map(list, sorted(right - left)))))
    return results


def register_artifacts(ctx, supplied):
    ctx.registered = {}
    for value in [*ctx.prior(1).get("extra_artifacts", []), *supplied]:
        name = value.removeprefix("/app/output/")
        if Path(name).is_absolute():
            if ".." in Path(name).parts:
                raise ValueError("Registered paths cannot traverse directories")
            name = Path(name).relative_to(ctx.out).as_posix()
        path = local_path(ctx.out, name)
        if not path.is_file() or not path.stat().st_size:
            raise ValueError("Missing or empty registered artifact " + name)
        ctx.registered[name] = digest(path)
    distinct_paths([*ctx.registered, "result.json", "reproduce.py"])


if __name__ == "__main__":
    run_stage(1, catalog)
