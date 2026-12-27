import sys; sys.dont_write_bytecode = True

import argparse
import re
from contextlib import contextmanager
import shutil
import secrets
import sqlite3
from pathlib import Path
import csv
import hashlib
import json
from uuid import uuid4

# Support standalone execution and test harnesses loading only this file by path.
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from delivery_contract import allowed_files, artifact_path, case_fields, requested_files, contract_fields
from safe_data import is_missing, reading_issue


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


def load(path):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(f"Duplicate key {key} in {path.name}")
            obj[key] = value
        return obj
    return json.loads(path.read_bytes(),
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
        path = artifact_path(ctx.out, name)
        valid = (name in declared and path.is_file() and not path.is_symlink()
                 and path.resolve() == path and ctx.out in path.parents)
        size = path.stat().st_size if valid else 0
        actual = digest(path) if size else None
        present = bool(actual and (name not in expected or expected[name] == actual))
        checks[name] = {"present": present, "bytes": size, "sha256": actual, "required": name in required}
        if not present:
            record["uncertainty"].append("Missing or altered contract artifact " + name)
    record["artifact_checks"] = checks
    summary_only = (allowed_files(ctx.case) is not None
                    and not required and bool(record.get("verified_before_filter")))
    record["all_present"] = (bool(checks) or summary_only) and all(v["present"] for v in checks.values())
    if not record["all_present"]:
        record["status"] = "partial"
        if not checks:
            record["uncertainty"].append("No current delivery manifest")


def same_json(a, b):
    if isinstance(a, dict):
        return isinstance(b, dict) and a.keys() == b.keys() and all(same_json(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return isinstance(b, list) and len(a) == len(b) and all(same_json(x, y) for x, y in zip(a, b))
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
                "visual_verified", "passed", "stage", "retained_artifacts", "candidate_checks",
                "contract_valid", "output_contract_check", "reconciliation_checks", "metrics_reconciled",
                "linked_n", "reading_missing_n", "strata_by_label"}
    if values.keys() & reserved:
        raise ValueError("Contract values cannot replace pipeline evidence or status")
    save(ctx.work / "computed_values.json", values)
    ctx.pin("computed_values.json")
    return values


def unit_hint(column, names, rows):
    """A unique observed unit or an explicit bracketed unit in the heading."""
    found = [name for name in names if name.strip().casefold() in ("unit", "units", "单位")]
    if len(found) == 1:
        values = {row[found[0]].strip() for row in rows if not is_missing(row[found[0]])}
        if len(values) == 1:
            return {"unit_column": found[0], "unit": values.pop()}
        return {"unit_column": found[0]}
    match = re.search(r"[\[(]([^\[\]()]+)[\])]$", column or "")
    return {"unit": match.group(1)} if match else {}


def suggest_link(sheet, columns, rows, value=None):
    """Rank real measurements and sample identifiers. Never synthesize a row key."""
    from itertools import combinations
    identifiers = re.compile(r"(?:^|[_. -])(id|key|code|sample|gauge|station|site|reach|visit|date|time|"
                             r"bottle|batch|transect|round|replicate|year|month|day|timestamp)(?:$|[_. -])"
                             r"|(?:id|code)$|站点|样品|编号|断面|批号|日期|时间", re.I)
    keys = [c for c in columns if identifiers.search(c)]
    numeric = []
    for col in columns:
        if col in keys or col.casefold() in ("unit", "units", "单位", "qc_flag"):
            continue
        for row in rows:
            if reading_issue(row[col]) is None:
                numeric.append(col)
                break
    if not value:
        value = next((c for c in numeric if c.casefold() not in ("group", "zone", "class")), None)
    candidates = [c for c in keys if c != value]
    others = [c for c in columns if c not in keys and c not in numeric and c != value
              and c.casefold() not in ("unit", "units", "单位", "qc_flag")]
    candidates += others
    selected = []
    for size in range(1, min(len(candidates), 3) + 1):
        for combo in combinations(candidates[:10], size):
            sample = [tuple(row[c].strip() for c in combo) for row in rows]
            if sample and not any(is_missing(x) for key in sample for x in key) and len(set(sample)) == len(sample):
                selected = list(combo)
                break
        if selected:
            break
    return {"anchor": sheet, "key": selected or keys, "attach": [], "value": value,
            **unit_hint(value, columns, rows)}


def _cell(text):
    return str(text).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _profile_lines(label, columns, rows, proposal):
    lines = [f"### {_cell(label)} ({len(rows)} rows)", "",
             "| Column | Inferred type | Missing | Unique (non-missing) | Leading-zero text | Inferred unit |",
             "| --- | --- | ---: | ---: | --- | --- |"]
    uncertain, measurements = [], []
    for column in columns:
        values = [row[column].strip() for row in rows if not is_missing(row[column])]
        distinct = set(values)
        leading = any(re.fullmatch(r"0\d+", v) for v in distinct)
        numeric = sum(reading_issue(v) is None for v in distinct)
        if not distinct:
            kind = "unknown"
        elif leading:
            kind = "text"
        elif numeric == len(distinct):
            kind = "integer" if all(re.fullmatch(r"[+-]?\d+", v) for v in distinct) else "number"
        elif numeric:
            kind = "mixed"
        else:
            kind = "text"
        unit = unit_hint(column, [], []).get("unit")
        if kind in ("integer", "number") and column not in proposal["key"]:
            measurements.append(column)
            hint = unit_hint(column, columns, rows)
            unit = unit or hint.get("unit") or ("mixed or missing" if "unit_column" in hint else None)
        if (kind in ("unknown", "mixed") or re.fullmatch(r"(?i:x|y|v\d+|col(?:umn)?\d+|field\d+)", column)
                or unit == "mixed or missing"):
            uncertain.append(column)
        lines.append(f"| {_cell(column)} | {kind} | {len(rows) - len(values)} | {len(distinct)} | "
                     f"{'yes — preserve as text' if leading else 'no'} | {_cell(unit or 'unknown')} |")
    lines.append("")
    keys = [tuple(row[k].strip() for k in proposal["key"]) for row in rows]
    if not keys or not proposal["key"] or len(set(keys)) != len(keys) or any(is_missing(v) for k in keys for v in k):
        lines.append("- No unique key identified. Verify the sampling unit before joining. "
                     "A single table can retain observations by source row number.")
        proposal["key"] = []
    duplicates = len(rows) - len({tuple(row[c] for c in columns) for row in rows})
    if duplicates:
        lines.append(f"- Exact duplicate observations beyond the first occurrence: {duplicates}. "
                     "Confirm independent replicates or repeated imports before removing any rows.")
    if len(measurements) > 1 or not proposal["value"]:
        uncertain.extend(measurements or columns)
    if uncertain:
        lines.append("- Ambiguous fields — confirm definitions, measurement units and endpoint selection for "
                     + ", ".join(_cell(c) for c in dict.fromkeys(uncertain)) + ".")
    return lines + [""]


def _review_starter(case, request, sheets, tables):
    """Validate declared joins and endpoints before carrying them into the starter."""
    from types import SimpleNamespace
    from trace_keys import compile_link, field_owners
    from inference import normalize_order, required_columns
    context = SimpleNamespace(case=dict(case, linkage=request))
    plan = compile_link(context, sheets, tables)
    fields = set(field_owners(plan, sheets))
    derived = plan.get("derive", {})
    fields.update(derived if isinstance(derived, dict) else [item["name"] for item in derived])
    for spec in plan["analyses"]:
        numeric, labels = required_columns(normalize_order(spec, plan))
        missing = set(numeric + labels) - fields
        if missing:
            raise IntakeProblem("missing_column", plan["anchor"], "Unknown analysis columns " + ", ".join(sorted(missing)))
    if derived:
        # A starter proposes raw fields. Formula definitions remain in the reviewed plan.
        return None
    result = {k: plan[k] for k in ("anchor", "key", "attach", "value", "group", "unit", "unit_column",
                                   "cardinality", "levels", "mirrors", "analyses", "mode", "sql", "reconcile_checks")
              if k in plan and (k in ("key", "attach") or plan[k] not in (None, "", [], {}))}
    result["missing_policy"] = plan["requested_missing_policy"]
    return result


def write_intake(locations, case, sources, issue=None, *, inspect_checks=False):
    """Write a source-backed proposal, preserving the user's reviewed plan."""
    work = locations.work
    if work.resolve() != work or work.is_symlink():
        raise ValueError("Unsafe intake directory")
    work.mkdir(exist_ok=True, parents=True)
    lines = ["# Catchment input digest", "", "Case — " + _cell(case.get("case_id", "unassigned")),
             "", "| Input | SHA-256 |", "| --- | --- |"]
    lines.extend("| " + _cell(p) + " | " + sources[p] + " |" for p in sorted(sources))
    lines.extend(["", "## Tables", ""])
    proposals, sheets, tables = {}, {}, {}
    issues = [issue] if issue else []
    if not issue:
        for label, columns, rows in checked_sources(locations.raw, work, issues):
            proposal = suggest_link(label, columns, rows)
            lines.extend(_profile_lines(label, columns, rows, proposal))
            sheets[label], tables[label] = {"header": columns, "count": len(rows)}, rows
            if not rows:
                issues.append(diagnose(IntakeProblem("empty_table", label, "No observations. Supply data rows.")))
            else:
                proposals[label] = proposal
        if not sheets and not issues:
            issues.append(diagnose(IntakeProblem("empty_input", "input", "Supply CSV, TSV or read-only SQLite tables.")))
    starter = dict(max(proposals.values(), key=lambda q: (bool(q["value"]), bool(q["key"])), default={}))
    if sheets:
        request = _effective_plan(case, work)
        if inspect_checks:
            _survey_metric_queries(locations, sources, case, request, issues)
        if request or case.get("analyses"):
            try:
                reviewed = _review_starter(case, request, sheets, tables)
                if reviewed is not None:
                    starter = reviewed
                    for edge in starter.get("mirrors", []):
                        if edge["sheet"] not in sheets and not any(i["scope"] == edge["sheet"] for i in issues):
                            error = IntakeProblem("missing_mirror", edge["sheet"], "Supply the mirror before reconciliation.")
                            issues.append(dict(diagnose(error), required=edge["required"], deferred=True))
                else:
                    lines.append("Check derived endpoints in the reviewed plan. This proposal lists raw fields only.")
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                detail = diagnose(exc, request.get("anchor", "linkage"))
                if not any((i["category"], i["scope"]) == (detail["category"], detail["scope"]) for i in issues):
                    issues.append(detail)
    lines.extend(["", "Review the sampling key and measurement. Add attachments only after checking their grain.",
                  "", "Contract fields", "", ", ".join(sorted(case_fields(case))) or "None."])
    status = "partial" if any(not i.get("deferred") or i.get("required") for i in issues) else "inspected"
    lines.extend(["", "## Inspection status", "", status])
    for item in issues:
        scope = item["scope"]
        effect = "metric check deferred to stages 4 and 5" if item.get("deferred") else "review before analysis"
        lines.append(f"- {item['category']} · affected scope {_cell(scope)} · {effect} · {_cell(item['reason'])}")
    atomic(work / "basin_digest.md", ("\n".join(lines) + "\n").encode())
    from source_decks import deck_inventory
    decks = deck_inventory(locations.raw)
    if decks:
        starter["deck_inventory"] = decks
    save(work / "basin.starter.json", starter)
    return {"status": status, "issues": issues}


def checkpoint(ctx, content, final=False):
    record = dict(content, case_id=ctx.case["case_id"], sources=ctx.sources,
                  status="completed" if final else "partial")
    record["uncertainty"] = list(record.get("uncertainty", []))
    record.setdefault("warnings", [])
    inspect_delivery(ctx, record, final)
    if final and record.get("metrics_reconciled") is False:
        record["status"] = "partial"
        if not record["uncertainty"]:
            record["uncertainty"].append("Required metric reconciliation failed. Review reconciliation_checks.")
    routes = AUTO_FIELDS.copy()
    routes.update(ctx.routes)
    if isinstance(ctx.case.get("field_routes"), dict):
        routes.update(ctx.case["field_routes"])
    fields = case_fields(ctx.case)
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
            if rule.get("required") is False:
                if final:
                    record["warnings"].append("Optional contract field could not be verified: " + name)
                continue
            unresolved.append(name)
    record["needs_agent_mapping"] = sorted(unresolved)
    if final and unresolved:
        record["status"] = "partial"
        record["uncertainty"].append("Unverified contract fields " + ", ".join(sorted(unresolved)))
    valid_contract = (not unresolved) and bool(record.get("all_present", False)) and record["status"] == "completed"
    record["contract_valid"] = valid_contract
    record["output_contract_check"] = {"needs_agent_mapping": sorted(unresolved), "contract_valid": valid_contract}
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
            if name == "result.json":
                raise ValueError("Invalid path in prior manifest")
            path = artifact_path(output, name)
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
        # A failed required comparison is itself a verified finding. Publish
        # the current evidence with its partial status, never a stale report.
        verified_audit_failure = (
            result.get("metrics_reconciled") is False and result.get("all_present")
            and not result.get("needs_agent_mapping")
            and result.get("verification", {}).get("replay", {}).get("matched")
            and any(check["required"] and check["status"] != "match"
                    for check in result.get("reconciliation_checks", [])))
        if result["status"] != "completed" and not verified_audit_failure:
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
                    target = artifact_path(output, name)
                    target.parent.mkdir(exist_ok=True)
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
        save(manifest, {"case_id": ctx.case["case_id"], "skill": FLOW, "files": files,
                        "status": result["status"]})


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


PLAN_FILE = 'linkage.json'
STAGES = (
    ('map_feeds', 'discover'),
    ('trace_keys', 'profile'),
    ('weave_samples', 'weave'),
    ('compare_tails', 'compare'),
    ('compare_tails', 'certify'),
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
        cli.add_argument("--stage", type=int, choices=range(1, 6), help="Run a single stage")
        mode = cli.add_mutually_exclusive_group()
        mode.add_argument("--build", action="store_true", help="Recompute every stage and publish the verified delivery")
        mode.add_argument("--inspect", "--inspect-only", action="store_true", help="Write the digest and starter only")
    if step in (1, 5):
        cli.add_argument("--finalize-values", type=Path, help="JSON object of computed contract fields")
    args = options if options is not None else cli.parse_args(argv)
    if options is None and args.build:
        return run_sequence(args, len(STAGES))
    if options is None and step == 1 and args.stage and args.stage != 1:
        from importlib import import_module
        module, function = STAGES[args.stage - 1]
        flags = path_arguments(args)
        if args.finalize_values:
            flags += ["--finalize-values", str(args.finalize_values)]
        return run_stage(args.stage, getattr(import_module(module), function), flags)
    ctx = None
    try:
        locations = Locations(args)
    except ValueError as problem:
        raise SystemExit(str(problem)) from problem
    try:
        if step == 1 and args.inspect:
            sources = snapshot(locations.raw)
            case = load(locations.raw / "case.json") if "case.json" in sources else {}
            survey = write_intake(locations, case, sources, inspect_checks=True)
            print(json.dumps({"step": 1, "inspected": True, **survey}))
            return
        ctx = Campaign(Path(args.sandbox).resolve(), locations)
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
            checkpoint(ctx, {"status": "partial", "uncertainty": []})
        ctx.sources = snapshot(ctx.raw)
        if step == 1:
            write_intake(locations, ctx.case, ctx.sources)
        if step == 5:
            ctx.values = contract_values(ctx, args.finalize_values)
        previous, parent = {}, None
        for index in range(1, step):
            path = ctx.gate(index)
            gate = load(path)
            if (gate.get("skill") != FLOW or gate.get("passed") is not True or gate.get("step") != index
                    or gate.get("parent") != parent or gate.get("sources") != ctx.sources
                    or gate.get("case_id") != ctx.case["case_id"]
                    or gate.get("seal") != seal(gate["payload"])):
                raise ValueError(f"Gate {index} failed or the original sources changed")
            previous, parent = gate["payload"], digest(path)
            for name, expected in gate["pins"].items():
                ctx.pin(name)
                if ctx.pins[name] != expected:
                    raise ValueError("Intermediate digest mismatch " + name)
        if step == 5 and (ctx.work / "field_routes.json").exists():
            ctx.pin("field_routes.json")
            aliases = load(ctx.work / "field_routes.json")
            if not isinstance(aliases, dict):
                raise ValueError("Field routes must be a JSON object")
            ctx.routes = aliases
        with protect_delivery(ctx, step == 5):
            payload = action(ctx, previous)
            if plan_version(ctx) != version:
                raise ValueError("Work plan changed during execution " + PLAN_FILE)
            if ctx.sources != snapshot(ctx.raw):
                raise ValueError("Input changed during execution")
            for name, expected in ctx.pins.items():
                if digest(ctx.work / name) != expected:
                    raise ValueError("Intermediate file changed during execution " + name)
            if step < 5:
                interim = {key: payload[key] for key in INTERIM_KEYS if key in payload}
                interim.update(status="partial", uncertainty=payload.get("uncertainty", []), warnings=payload.get("warnings", []))
                result = checkpoint(ctx, interim)
            else:
                from basin_hydro_evidence import finalize
                extras = ['linkage.json', 'field_routes.json']
                finalize(ctx, payload, ['map_feeds.py', 'trace_keys.py', 'weave_samples.py', 'compare_tails.py'], extras)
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
        scope = getattr(ctx, "case", {}).get("linkage", {})
        if ctx and PLAN_FILE in ctx.pins:
            try:
                scope = _effective_plan(ctx.case, ctx.work)
            except (OSError, ValueError):
                pass
        scope = scope.get("anchor", f"stage {step}") if isinstance(scope, dict) else f"stage {step}"
        issue = diagnose(exc, scope)
        if step == 1:
            # Inspection never changes a gate or an accepted result, even for malformed plans.
            case = ctx.case if ctx else {}
            sources = ctx.sources if ctx else {}
            if isinstance(exc, FileNotFoundError) and not (locations.raw / "case.json").exists():
                issue = diagnose(IntakeProblem("missing_case" if any(locations.raw.glob("*")) else "empty_input",
                                                "input", "Supply case.json with a case_id and input tables"))
            try:
                try:
                    if not (ctx and (locations.work / "basin_digest.md").is_file() and
                            isinstance(exc, IntakeProblem)):
                        write_intake(locations, case, sources, issue)
                except (TypeError, AttributeError, KeyError, ValueError):
                    write_intake(locations, {}, sources, issue)
                if not args.inspect:
                    save(locations.work / "gate-1.json", {"step": 1, "passed": False, "reason": reason, "issue": issue})
                    if ctx or (args.build and locations.out.is_dir() and not (locations.out / "result.json").is_symlink()):
                        save(locations.out / "result.json", {"case_id": case.get("case_id"), "sources": sources,
                             "status": "partial", "all_present": False, "contract_valid": False,
                             "uncertainty": [reason], "issues": [issue], "warnings": [], "needs_agent_mapping": []})
            except (OSError, ValueError) as problem:
                print(str(problem), file=sys.stderr)
            print(json.dumps({"step": 1, "passed": False, "status": "partial", "reason": reason,
                              "issues": [issue]}, ensure_ascii=True))
            if args.build:
                raise SystemExit(2)
            return
        if ctx is not None:
            save(ctx.gate(step), {"step": step, "passed": False, "reason": reason})
            checkpoint(ctx, {"uncertainty": [reason], "issues": [issue]})
        print(reason, file=sys.stderr)
        raise SystemExit(2)


def table_codec(path):
    with path.open("rb") as binary:
        bom = binary.read(4)
    if bom.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return "utf-32"
    if bom.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    return "utf-8-sig"


class IntakeProblem(ValueError):
    def __init__(self, category, scope, message):
        self.category, self.scope = category, scope
        super().__init__(f"[{category}] {scope} — {message}")


def diagnose(exc, scope="input"):
    """Report a scope and remedy without treating a survey as a publication."""
    if isinstance(exc, IntakeProblem):
        return {"category": exc.category, "scope": exc.scope, "reason": str(exc)}
    message = str(exc)
    if isinstance(exc, json.JSONDecodeError):
        category = "invalid_json"
    elif isinstance(exc, FileNotFoundError):
        category = "missing_file"
    elif any(word in message.lower() for word in ("column", "field", "endpoint")):
        category = "missing_column"
    elif isinstance(exc, sqlite3.Error):
        category = "sqlite_error"
    else:
        category = "invalid_input"
    return {"category": category, "scope": scope, "reason": f"{type(exc).__name__}: {message}"}


def _effective_plan(options, work):
    if isinstance(work, dict):
        return work
    plan = options.get("linkage", {})
    if work is not None:
        path = work / PLAN_FILE
        if path.is_symlink():
            raise ValueError("The work plan must not redirect")
        if path.is_file():
            plan = load(path)
    if isinstance(plan, dict) and isinstance(plan.get("linkage"), dict):
        plan = {**plan, **plan["linkage"]}
    return plan if isinstance(plan, dict) else {}


def registered_queries(options, plan):
    """Share query naming between discovery and the metric audit."""
    queries = plan.get("sql", options.get("sql", options.get("linkage", {}).get("sql", {})))
    if isinstance(queries, dict):
        if "source" in queries and "sql" in queries:
            queries = [queries]
        else:
            records = []
            for label, spec in queries.items():
                record = dict(spec) if isinstance(spec, dict) else {"sql": spec}
                record.setdefault("source", label.split("::")[0])
                record["name"] = label.split("::")[-1]
                records.append(record)
            queries = records
    if not isinstance(queries, list):
        raise ValueError("Provide sql as a list of queries or a mapping by name")
    result, seen = [], set()
    for query in queries:
        if not isinstance(query, dict) or not isinstance(query.get("source"), str) or "sql" not in query:
            raise ValueError("Each registered SQL query requires a source and sql")
        name = query.get("name", "query")
        source = query["source"]
        if not isinstance(name, str) or not name.strip() or "::" in name or (source, name) in seen:
            raise ValueError("Give each query a unique, nonempty name")
        seen.add((source, name))
        result.append({"source": source, "name": name, "sql": query["sql"]})
    return result


def _sql_problem(label, exc):
    message = str(exc)
    denied = any(text in message.lower() for text in
                 ("not authorized", "prohibited", "one select", "one statement", "readonly"))
    return IntakeProblem("sql_read_only" if denied else "sql_syntax", label, message)


def _survey_metric_queries(locations, sources, case, plan, issues):
    """Inspect direct SQL separately. It never contributes observations to the inventory."""
    from safe_data import normalize_checks, read_sql
    for check in normalize_checks(plan, case):
        if "sql" not in check:
            continue
        source = check["source"]
        if source not in sources or Path(source).suffix.lower() not in (".db", ".sqlite", ".sqlite3"):
            error = IntakeProblem("missing_sql_source", source, "Supply the registered SQLite snapshot")
        elif any(source + suffix in sources for suffix in ("-wal", "-journal")):
            continue  # The primary inventory already records the pending snapshot.
        else:
            try:
                read_sql(locations.raw / source, check["sql"])
                continue
            except (ValueError, sqlite3.Error) as exc:
                error = _sql_problem(source + "::" + check["id"], exc)
        issues.append(dict(diagnose(error), deferred=True, required=check["required"]))


def _read_tables(path, key, queries, audit_names, issues):
    from safe_data import read_sql
    suffix = path.suffix.lower()
    if suffix in (".csv", ".tsv"):
        with path.open("r", encoding=table_codec(path), newline="") as stream:
            reader = csv.reader(stream, delimiter="\t" if suffix == ".tsv" else ",", strict=True)
            names = next(reader, [])
            rows = []
            for cells in reader:
                if len(cells) != len(names):
                    raise IntakeProblem("missing_column", key, f"Unexpected field count on line {reader.line_num}")
                rows.append(dict(zip(names, cells)))
            yield key, names, rows
    elif suffix in (".sqlite3", ".db", ".sqlite"):
        if any(Path(str(path) + side).exists() for side in ("-wal", "-journal")):
            raise IntakeProblem("sqlite_pending_wal", key, "Unmerged WAL or journal. Supply a consistent read-only snapshot.")
        _, tables = read_sql(path, "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                                   "AND name NOT GLOB 'sqlite_*' ORDER BY name")
        for record in tables:
            table = record["name"]
            names, rows = read_sql(path, 'SELECT * FROM "' + table.replace('"', '""') + '"')
            yield key + "::" + table, names, rows
        for query in queries:
            if query["source"] != key:
                continue
            label = key + "::" + query["name"]
            try:
                names, rows = read_sql(path, query["sql"])
            except (ValueError, sqlite3.Error) as exc:
                error = _sql_problem(label, exc)
                if label not in audit_names:
                    if issues is None:
                        raise error from exc
                    issues.append(diagnose(error))
                    continue
                # Reconciliation queries are re-executed under the same authorizer
                # at stages 4 and 5. A failed check must not discard other metrics.
                if issues is not None:
                    issues.append(dict(diagnose(error), deferred=True, required=audit_names[label]))
                continue
            yield label, names, rows


def sources_in(root, work=None, issues=None):
    """Keep column order, quote SQL identifiers and authorize each query as read-only."""
    from safe_data import normalize_checks
    options = load(root / "case.json") if (root / "case.json").is_file() else {}
    plan = _effective_plan(options, work)
    queries = registered_queries(options, plan)
    audit_names = {}
    for check in normalize_checks(plan, options):
        name = check["source"]
        if "::" in name:
            audit_names[name] = check["required"] or audit_names.get(name, False)
    for mirror in plan.get("mirrors", options.get("mirrors", [])):
        name = mirror.get("sheet", mirror.get("source")) if isinstance(mirror, dict) else mirror
        if isinstance(name, str) and "::" in name:
            required = mirror.get("required", False) if isinstance(mirror, dict) else False
            audit_names[name] = required or audit_names.get(name, False)
    remaining = {q["source"] for q in queries if q["source"] + "::" + q["name"] not in audit_names}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        key = path.relative_to(root).as_posix()
        if path.suffix.lower() in (".sqlite3", ".db", ".sqlite"):
            remaining.discard(key)
        try:
            yield from _read_tables(path, key, queries, audit_names, issues)
        except (OSError, ValueError, csv.Error, sqlite3.Error) as exc:
            if issues is None:
                raise
            issues.append(diagnose(exc, key))
    if remaining:
        error = IntakeProblem("missing_sql_source", ", ".join(sorted(remaining)), "Supply the registered SQLite snapshot")
        if issues is None:
            raise error
        issues.append(diagnose(error))


def checked_sources(root, work=None, issues=None):
    seen = set()
    for key, names, rows in sources_in(root, work, issues):
        error = None
        if key in seen:
            error = IntakeProblem("duplicate_table", key, "Duplicate table identifier")
        elif not names:
            error = IntakeProblem("empty_table", key, "Supply a header and observations")
        elif len(names) != len(set(names)) or any(not s.strip() for s in names):
            error = IntakeProblem("missing_column", key, "Missing or duplicate column names")
        if error:
            if issues is None:
                raise error
            issues.append(diagnose(error))
            continue
        seen.add(key)
        yield key, names, rows


def get_tables(root, work=None):
    return {key: rows for key, names, rows in checked_sources(root, work)}


FLOW = "catchment-link"
INTERIM_KEYS = ("sheets", "profiles", "reconciliation", "included", "excluded",
                "primary", "sensitivity", "outlier_keys", "strata", "analyses",
                "reconciliation_checks", "metrics_reconciled", "linked_n", "reading_missing_n", "strata_by_label")
AUTO_FIELDS = {"sample_size": "primary.n", "n": "primary.n", "mean": "primary.mean",
               "n_rows": "primary.n", "cleaned_data": "cleaned", "report_path": "report",
               "outputs": "artifacts", "input_hashes": "sources", "results": "analyses", "estimates": "analyses",
               "p_value": "analyses.0.p", "estimate": "analyses.0.estimate"}


def discover(ctx, previous):
    """Inventory CSV, TSV and read-only SQLite tables, input hashes and runtime conditions."""
    task_name = ctx.case.get("task_file")
    if isinstance(task_name, str):
        task_name = task_name.removeprefix("/input/").strip()
    if isinstance(task_name, str) and task_name in ctx.sources:
        task = read_material(ctx.source(task_name))
        task_source = task_name
    elif "task.md" in ctx.sources:
        task = read_material(ctx.source("task.md"))
        task_source = "task.md"
    else:
        task = ""
        task_source = None
    resources = "environment/resources.yaml" in ctx.sources
    if resources:
        read_material(ctx.source("environment/resources.yaml"))
    sheets = {}
    for label, header, rows in checked_sources(ctx.raw, ctx.work):
        if label in sheets:
            raise ValueError("Duplicate table identifier " + label)
        sheets[label] = {"header": header, "count": len(rows),
                         "access": ("mode=ro&immutable=1; query_only=ON" if "::" in label
                                    else table_codec(ctx.source(label)))}
    if not sheets:
        raise IntakeProblem("empty_input", "input", "No readable data tables found in the input directory")
    plan = _effective_plan(ctx.case, ctx.work)
    anchor = next((plan[k] for k in ("anchor", "sheet", "source", "data", "file") if k in plan), None)
    if not any(sheet["count"] for sheet in sheets.values()) or (anchor in sheets and not sheets[anchor]["count"]):
        raise IntakeProblem("empty_table", anchor or ", ".join(sheets), "No observations to analyze")
    return {"sheets": sheets, "task_length": len(task), "task_file": task_source, "resources_seen": resources}


if __name__ == "__main__":
    # Dynamic stage imports must see the same diagnostics and exception classes.
    sys.modules.setdefault("map_feeds", sys.modules[__name__])
    run_stage(1, discover)
