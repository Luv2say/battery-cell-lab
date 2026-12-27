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
        if (not name.strip() or name.startswith("/") or "\\" in name or ":" in name
                or any(seg in ("", ".", "..") for seg in name.split("/"))):
            raise ValueError("A contract path must stay within the output directory")
        result.add(name)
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
    for name in sorted(required | declared):
        path = ctx.out / name
        valid = (name in declared and path.is_file() and not path.is_symlink()
                 and path.resolve() == path and ctx.out in path.parents)
        size = path.stat().st_size if valid else 0
        empty_log = (valid and not size and name == record.get("repairs")
                     and name.lower().endswith(".jsonl") and record.get("change_record", {}).get("edits") == 0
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


def preview_tables(path, options):
    """Read only stored source values, without creating a database journal or opening Excel."""
    from mend_cells import decode
    suffix = path.suffix.lower()
    if suffix in DB_SUFFIXES:
        tables, codec = sqlite_rows(path, None, list_tables=True)
        for name in tables:
            yield f"SQLite table {name} (encoding {codec})", sqlite_rows(path, name)
    elif suffix == ".xlsx":
        for name in xlsx_rows(path, list_sheets=True):
            yield "XLSX sheet " + name + " (XML)", xlsx_rows(path, name)
    else:
        text, codec, bom = decode(path.read_bytes(), options.get("codec", "auto"))
        delimiter = options.get("separator")
        if not delimiter:
            try:
                delimiter = csv.Sniffer().sniff(text[:8192], delimiters=",\t;|").delimiter
            except csv.Error:
                delimiter = "\t" if suffix == ".tsv" else ","
        if delimiter not in (",", "\t", ";", "|"):
            raise ValueError("Unsupported delimiter")
        desc = f"encoding {codec}{' + BOM' if bom else ''}, delimiter {delimiter!r}"
        yield desc, list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True))


def markdown_cell(value):
    return (value.replace("\r", " ").replace("\n", " ").replace("|", "\\|")
            .replace("<", "&lt;").replace(">", "&gt;"))


def describe_preview(description, rows):
    """Expose markers and value types only. Never include sample identifiers or free text."""
    from align_measures import BUILTIN_UNITS, NUMBER, SPATIAL_PATTERN, unit_name, unit_pattern
    from mend_cells import DIGITS, FULLWIDTH
    if not rows or not rows[0] or any(len(row) != len(rows[0]) for row in rows):
        raise ValueError("Cannot preview an empty or ragged table")
    header = rows[0]
    lines = ["", f"**{markdown_cell(description)}** — {len(rows) - 1} data rows", "",
             "Columns in source order — " + ", ".join(markdown_cell(k) for k in header), ""]
    signals = []
    samples = [[] for _ in rows[1:4]]
    embedded = unit_pattern()
    normalize = {**DIGITS, **str.maketrans(FULLWIDTH)}
    for pos, column in enumerate(header):
        units, missing, sentinels, censored, compounds = set(), set(), set(), set(), set()
        fullwidth = False
        for i, row in enumerate(rows):
            original = row[pos]
            plain = original.translate(normalize)
            fullwidth |= original != plain
            text = plain.strip()
            if not i:
                candidates = re.findall(r"[^()\[\]\s（）]+", text)
            else:
                candidates = [text] if text != "1" else []
                units.update(m[1] for m in embedded.finditer(text))
            for candidate in candidates:
                if unit_name(candidate) in BUILTIN_UNITS or re.fullmatch(SPATIAL_PATTERN, candidate):
                    units.add(candidate)
            if not i:
                continue
            token = text.upper()
            shape = "number" if re.fullmatch(NUMBER, text) else "text"
            if token in {"", "NA", "N/A", "NULL", "NONE", "NAN", "ND"}:
                missing.add(token or "blank")
                shape = "ND" if token == "ND" else "missing"
            elif re.fullmatch(r"(?:-9{2,4}|9999)(?:\.0*)?", text):
                sentinels.add(text.split(".")[0])
                shape = "sentinel"
            else:
                limit = re.match(r"([<>]=?|[≤≥])\s*(ULOQ|LOD|LOQ)?", token)
                if limit:
                    censored.add(limit[1] + (limit[2] or ""))
                    shape = "censored"
                if "±" in text:
                    compounds.add("±")
                    shape = "uncertainty"
                if (text.startswith("[") and "," in text and "]" in text
                        or re.search(r"[~～至–—]|\d\s*-\s*\d", text)):
                    compounds.add("interval")
                    shape = "interval"
            if i <= 3:
                samples[i - 1].append(shape)
        values = [", ".join(sorted(found)) or "—" for found in (units, missing, sentinels, censored, compounds)]
        signals.append([column, *values[:-1], "yes" if fullwidth else "—", values[-1]])
    for i, sample in enumerate(samples, 1):
        lines.append(f"- Sample {i} (redacted) — " + ", ".join(sample))
    lines.extend(["", "| Column | Candidate units | missing / ND | sentinel | censored | fullwidth | compound |",
                  "|---|---|---|---|---|---|---|"])
    for signal in signals:
        lines.append("| " + " | ".join(map(markdown_cell, signal)) + " |")
    return lines


def preview_inputs(locations, paths, case):
    lines = ["", "## Read-only previews", "",
             "Candidates describe observed text only. Confirm units and markers in the assay dictionary."]
    plan = case.get("assay", case.get("dictionary", {}))
    feeds = case.get("feeds", plan.get("feeds", []) if isinstance(plan, dict) else [])
    options = {}
    if isinstance(feeds, list):
        options = {f["source"]: f for f in feeds if isinstance(f, dict) and isinstance(f.get("source"), str)}
    for name in paths:
        path = locations.raw / name
        if path.suffix.lower() not in DB_SUFFIXES | {".csv", ".tsv", ".xlsx"}:
            continue
        lines += ["", "### " + markdown_cell(name)]
        try:
            for description, rows in preview_tables(path, options.get(name, {})):
                lines.extend(describe_preview(description, rows))
        except (OSError, TypeError, ValueError, LookupError, csv.Error, sqlite3.Error,
                zipfile.BadZipFile, ET.ParseError, RuntimeError) as error:
            # Parser errors can contain sensitive data, so disclose only the class.
            lines.append(f"Preview unavailable ({type(error).__name__}). Check format, encoding and table structure.")
    return lines


def write_intake(locations, case, sources, issue="", preview=False):
    """Produce a read-only inventory and an editable plan in the work area."""
    work = locations.work
    if work.resolve() != work or work.is_symlink():
        raise ValueError("Unsafe intake directory")
    work.mkdir(exist_ok=True, parents=True)
    plan_name, topic = PLAN_TOPIC
    paths = [p for p in sorted(sources) if p not in ("task.md", "case.json")]
    lines = ["# " + FLOW + " input digest", "", "Case — " + str(case.get("case_id", "unassigned")),
             "", "| Input | SHA-256 |", "| --- | --- |"]
    lines.extend("| " + p.replace("|", "\\|") + " | " + sources[p] + " |" for p in sorted(sources))
    lines.extend(["", "Review the following contract fields before publication.", "",
                  ", ".join(sorted(contract_fields(case.get("output_contract")))) or "No named fields."])
    if issue:
        lines.extend(["", "Input requiring attention", "", issue])
    starter = case.get(plan_name)
    if not isinstance(starter, dict):
        starter = STARTER.copy()
        for field, suffixes in (("source", (".pptx", ".svg", ".png", ".jpg", ".jpeg")),
                                ("template", (".pptx",)), ("sheet", (".csv", ".tsv", ".xlsx")),
                                ("anchor", (".csv", ".tsv", ".xlsx"))):
            if field in starter:
                starter[field] = next((p for p in paths if p.lower().endswith(suffixes)), starter[field])
        if "feeds" in starter:
            starter["feeds"] = [p for p in paths if Path(p).suffix.lower() in DB_SUFFIXES | {".csv", ".tsv", ".xlsx"}]
    if preview:
        lines.extend(preview_inputs(locations, paths, case))
    atomic(work / (topic + "_digest.md"), ("\n".join(lines) + "\n").encode())
    save(work / (topic + ".starter.json"), starter)
    if topic == "series":
        save(work / "starter.json", starter)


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
        if Path(name).name != name:
            raise ValueError("Only work files can be pinned")
        self.pins[name] = digest(self.work / name)

    def prior(self, step):
        return load(self.gate(step))["payload"]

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
    with scratch_area(ctx.work) as folder:
        staging = Path(folder)
        saved = {}
        for name, checksum in prior.items():
            if name in ("", ".", "..", "result.json") or Path(name).name != name or "\\" in name or ":" in name:
                raise ValueError("Invalid path in prior manifest")
            path = output / name
            if not path.exists():
                continue
            if path.is_symlink() or not path.is_file() or digest(path) != checksum:
                raise ValueError("An accepted file was modified outside this run " + name)
            saved[name] = path
        if saved:
            if (output / "result.json").is_file():
                atomic(staging / "result.json", (output / "result.json").read_bytes())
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
                    target = output / name
                    if target.exists() and name not in previous:
                        raise ValueError("Refusing to overwrite an unregistered file " + name)
                    if name not in previous:
                        added.append(target)
                    atomic(target, (staging / name).read_bytes())
                    shutil.copymode(staging / name, target)
                    if digest(target) != checksum:
                        raise ValueError("Replaced file failed digest verification " + name)
                for name in previous.keys() - files.keys():
                    saved[name].unlink()
                save(output / "result.json", result)
            except Exception:
                for name, backup in previous.items():
                    atomic(saved[name], backup.read_bytes())
                    shutil.copymode(backup, saved[name])
                for path in added:
                    path.unlink(missing_ok=True)
                raise
        save(manifest, {"case_id": ctx.case["case_id"], "skill": FLOW, "files": files})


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
    cli.set_defaults(inspect=False, build=False, finalize_values=None)
    if step == 1:
        mode = cli.add_mutually_exclusive_group()
        mode.add_argument("--build", action="store_true", help="Recompute every stage and publish the verified delivery")
        mode.add_argument("--inspect", "--inspect-only", action="store_true", help="Write the digest and starter only")
    if step in (1, 5):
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
            write_intake(locations, ctx.case, snapshot(ctx.raw), preview=True)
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
        with protect_delivery(ctx, step == 5):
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


def wide_fields(batches, rules):
    """Preserve source order, then append per-column annotations without shadowing context."""
    fields = list(dict.fromkeys(field for batch in batches for field in batch["header"]))
    for name, spec in rules["measures"].items():
        column = spec.get("column", name)
        for suffix in ("status", "spread", "unit", "bound", "bound_operator", "qc_flag"):
            label = column + "_" + suffix
            if suffix == "unit" and label == spec.get("unit_column"):
                continue
            fields.append(label)
    fields.append("dedup_flag")
    if len(set(fields)) != len(fields):
        raise ValueError("Wide output annotations would overwrite a source column")
    return fields


def validate_rules(ctx, data):
    if not isinstance(data, dict):
        raise ValueError("The assay dictionary must be a JSON object")
    keys = data.get("keys")
    specs = data.get("measures")
    long = data.get("long", {})
    if isinstance(specs, str):
        path = ctx.source(specs)
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t" if path.suffix.lower() == ".tsv" else ",", strict=True)
            header = reader.fieldnames or []
            if not {"analyte", "to"} <= set(header) or not all(header) or len(set(header)) != len(header):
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
            or set(long) - {"name", "amount", "scale"})):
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
    if not keys or reserved.intersection(keys):
        raise ValueError("Sampling keys conflict with reserved output fields or only identify the analyte")
    values, scales = [], set()
    if long:
        values = [long["name"], long["amount"]]
        if "scale" in long:
            scales.add(long["scale"])
    target_by_column = {}
    for label, spec in specs.items():
        if not label or not isinstance(spec, dict):
            raise ValueError("Each measure needs a name and an object of rules")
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
        if set(spec) - {"to", "from", "mass", "floor", "ceiling", "column", "unit_column", "lod", "loq", "uloq",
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
        for prop in ("floor", "ceiling", "lod", "loq", "uloq"):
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
    dedup = {"strategy": strategy, "authority_column": authority if strategy == "authority" else None,
             "priority": priority if strategy == "authority" else []}
    if type(data.get("summary", False)) is not bool:
        raise ValueError("summary must be boolean")
    reject = data.get("reject", {})
    if not isinstance(reject, dict) or any(
            not name or not isinstance(values, list) or not values
            or not all(isinstance(v, str) for v in values) for name, values in reject.items()):
        raise ValueError("List rejected text values by QC column")
    return {"keys": keys, "long": long, "measures": specs, "sentinels": sentinels,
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


def xlsx_cell(cell, strings):
    if cell.find("{*}f") is not None:
        raise ValueError("Supply stored XLSX values instead of formulas")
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


def xlsx_rows(path, sheet=None, inspect_only=False, list_sheets=False):
    """Read stored values in physical column order, padding omitted empty cells only."""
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
        for number, row in enumerate(data.findall("{*}row"), 1):
            if result and number * len(result[0]) > 8_000_000:
                raise ValueError("XLSX worksheet exceeds the dense cell limit")
            if row.get("r", str(number)) != str(number) or number > 1048576:
                raise ValueError("Empty, duplicate or misordered XLSX row")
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
                if pos <= len(values) or pos > (len(result[0]) if result else 16384):
                    raise ValueError("Duplicate, misordered or out-of-width XLSX cell")
                values.extend([""] * (pos - len(values) - 1))
                values.append(xlsx_cell(cell, strings))
            if not any(values):
                raise ValueError("Empty XLSX row")
            if result:
                values.extend([""] * (len(result[0]) - len(values)))
            result.append(values)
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
    rules = validate_rules(ctx, data)
    selection = manifest.get("feeds", data.get("feeds"))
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
                      "separator": delimiter, "fix_mojibake": info.get("fix_mojibake", True)})
    if len({item["source"] for item in feeds}) != len(feeds):
        raise ValueError("A data file was registered twice")
    return {"feeds": feeds, "rules": rules, "task_length": len(task), "warnings": rules["warnings"],
            "resources_seen": "environment/resources.yaml" in ctx.sources}


if __name__ == "__main__":
    run_stage(1, catalog)
