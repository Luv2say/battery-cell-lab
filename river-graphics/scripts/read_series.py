import sys; sys.dont_write_bytecode = True

import argparse
from collections import Counter
from contextlib import closing, contextmanager
import shutil
import secrets
from pathlib import Path
import csv
import hashlib
import json
import math
import re
import sqlite3
from datetime import datetime
from decimal import Decimal, InvalidOperation
from uuid import uuid4

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from delivery_contract import allowed_files, case_fields, contract_fields, requested_files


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
        path = ctx.out / name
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


def checkpoint(ctx, content, final=False):
    record = dict(content, case_id=ctx.case["case_id"], sources=ctx.sources,
                  status="completed" if final else "partial")
    record["uncertainty"] = list(record.get("uncertainty", []))
    record.setdefault("warnings", [])
    inspect_delivery(ctx, record, final)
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
        if rule.get("required") is False or rule.get("optional") is True:
            continue
        if name not in record:
            if name in routes:
                record[name] = mapped(record, routes[name])
            elif "const" in rule or "value" in rule:
                record[name] = rule.get("const", rule.get("value"))
            else:
                record[name] = None
        if not valid_value(record[name], spec):
            unresolved.append(name)
    record["needs_agent_mapping"] = sorted(unresolved)
    if final and unresolved:
        record["status"] = "partial"
        record["uncertainty"].append("Unverified contract fields " + ", ".join(sorted(unresolved)))
    record["contract_valid"] = bool(final and record["status"] == "completed" and record.get("all_present") and not unresolved)
    record["output_contract_check"] = {
        "valid": record["contract_valid"],
        "needs_agent_mapping": sorted(unresolved),
    }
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


PLAN_FILE = 'visual.json'
STAGES = (
    ('read_series', 'intake'),
    ('choose_marks', 'choose'),
    ('draw_panels', 'draw'),
    ('test_legibility', 'accessibility'),
    ('test_legibility', 'publish'),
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
        mode.add_argument("--stage", type=int, choices=(5,), help="Publish using the verified stage-four audit")
    if step in (1, 5):
        cli.add_argument("--finalize-values", type=Path, help="JSON object of computed contract fields")
    args = options if options is not None else cli.parse_args(argv)
    if options is None and step == 1 and args.stage == 5:
        from test_legibility import publish
        flags = path_arguments(args)
        if args.finalize_values is not None:
            flags.extend(["--finalize-values", str(args.finalize_values)])
        return run_stage(5, publish, flags)
    if options is None and args.build:
        if not run_sequence(args, len(STAGES)):
            raise SystemExit(2)
        return True
    ctx = None
    try:
        locations = Locations(args)
    except ValueError as problem:
        raise SystemExit(str(problem)) from problem
    try:
        if step == 1 and args.inspect:
            sources = snapshot(locations.raw)
            case = load(locations.raw / "case.json") if "case.json" in sources else {}
            write_intake(locations, case, sources, survey(locations.raw))
            print(json.dumps({"step": 1, "inspected": True}, allow_nan=False))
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
            checkpoint(ctx, {"progress": "Inspecting sources"})
        ctx.sources = snapshot(ctx.raw)
        if step == 1:
            ctx.inventory = survey(ctx.raw)
            write_intake(locations, ctx.case, ctx.sources, ctx.inventory)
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
                interim.update(stage=step, warnings=payload.get("warnings", []))
                result = checkpoint(ctx, interim)
            else:
                from river_hydro_evidence import finalize
                extras = ['visual.json', 'field_routes.json']
                finalize(ctx, payload, ['read_series.py', 'choose_marks.py', 'draw_panels.py', 'test_legibility.py'], extras)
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
        print(json.dumps({"step": step, "passed": passed, "status": result["status"]}, allow_nan=False))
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
                    write_intake(locations, case, sources, getattr(ctx, "inventory", None), reason)
                except (TypeError, AttributeError, KeyError, ValueError):
                    write_intake(locations, {}, sources, issue=reason)
                if not args.inspect:
                    save(locations.work / "gate-1.json", {"step": 1, "passed": False, "reason": reason})
                    if ctx:
                        save(ctx.out / "result.json", {"case_id": case["case_id"], "sources": sources,
                             "status": "partial", "all_present": False, "uncertainty": [reason],
                             "warnings": [], "needs_agent_mapping": []})
            except (OSError, ValueError) as problem:
                print(str(problem), file=sys.stderr)
            print(json.dumps({"step": 1, "passed": False, "reason": reason}, ensure_ascii=True, allow_nan=False))
            return
        if ctx is not None:
            save(ctx.gate(step), {"step": step, "passed": False, "reason": reason})
            checkpoint(ctx, {"uncertainty": [reason]})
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


def sources_in(root):
    """Preserve column order and quote database identifiers. Ignore statements in attachments."""
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        key = path.relative_to(root).as_posix()
        if suffix in (".csv", ".tsv"):
            with path.open("r", encoding=table_codec(path), newline="") as stream:
                reader = csv.reader(stream, delimiter="\t" if suffix == ".tsv" else ",", strict=True)
                names = next(reader, [])
                rows = []
                for cells in reader:
                    if len(cells) != len(names):
                        raise ValueError(f"Unexpected field count in {key} at row {reader.line_num}")
                    rows.append(dict(zip(names, cells)))
                yield key, names, rows
        elif suffix in (".sqlite3", ".db", ".sqlite"):
            if any(Path(str(path) + side).exists() for side in ("-wal", "-journal")):
                raise ValueError(f"Provide a consolidated read-only snapshot of {key}")
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                db.execute("PRAGMA query_only=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                if db.execute("PRAGMA query_only").fetchone()[0] != 1:
                    raise ValueError("SQLite read-only mode is unavailable")
                relations = db.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                                       "AND name NOT GLOB 'sqlite_*' ORDER BY name").fetchall()
                for (table,) in relations:
                    cursor = db.execute('SELECT * FROM "' + table.replace('"', '""') + '"')
                    names = [entry[0] for entry in cursor.description]
                    rows = [dict(zip(names, ("" if v is None else str(v) for v in row))) for row in cursor]
                    yield key + "::" + table, names, rows


def checked_sources(root):
    for key, names, rows in sources_in(root):
        if not names or len(names) != len(set(names)) or any(not s.strip() for s in names):
            raise ValueError(f"Missing or duplicate field names in {key}")
        yield key, names, rows


def get_tables(root):
    return {key: rows for key, names, rows in checked_sources(root)}



FLOW = "river-graphics"
INTERIM_KEYS = ("spec", "sheets", "n", "chart", "structure", "levels", "cells", "styles",
                "error_kind", "checks", "cells_checked", "dpi")
AUTO_FIELDS = {"sample_size": "n", "sample_count": "n", "chart_type": "plan.chart",
               "figure_path": "png", "caption_path": "caption", "outputs": "artifacts",
               "input_hashes": "sources", "error_kind": "plan.error_kind"}


def blank(token):
    if token.upper() in ("", "NA", "N/A", "NULL", "NONE", "NAN", "ND", "<LOD", "<LOQ"):
        return True
    if token.startswith("-"):
        try:
            return Decimal(token) == -999
        except InvalidOperation:
            return False
    return False


def real(token):
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", token):
        return None
    value = float(token)
    if not math.isfinite(value) or (not value and Decimal(token) != 0):
        return None
    return value


def dated(token):
    try:
        datetime.fromisoformat(token.removesuffix("Z") + ("+00:00" if token.endswith("Z") else ""))
        return bool(re.match(r"^\d{4}-\d{2}-\d{2}", token))
    except ValueError:
        return False


def infer(rows, column):
    if column is None:
        return "distribution"
    tokens = [row[column].strip() for row in rows if not blank(row[column].strip())]
    if not tokens:
        raise ValueError("No valid horizontal coordinates")
    if all(dated(t) for t in tokens):
        return "time"
    if re.search(r"日期|时间|采样日|date|timestamp|^time$", column, re.I):
        return "time"
    numeric = [real(t) for t in tokens]
    if all(v is not None for v in numeric):
        if re.search(r"站号|站点|批次|编号|组别|编码|组号|site|station|batch|group|code|(^|_)id($|_)", column, re.I):
            return "category"
        if any(re.fullmatch(r"0\d+", t) for t in tokens):
            return "category"
        if all(x.is_integer() for x in numeric) and len(set(numeric)) <= min(12, len(tokens) // 2):
            return "category"
        return "continuous"
    return "category"


def unified(text):
    return text.replace("µ", "u").replace("μ", "u").replace("℃", "°C")


PLAN_ALIASES = {"sheet": ("file", "data", "source"), "value": ("y", "metric"),
                "series": ("group", "hue", "color"), "chart": ("kind", "type", "family"),
                "error_kind": ("error", "error_bar")}
UNIT_NAMES = {"unit", "units", "单位", "measurement_unit", "value_unit"}
GROUP_NAMES = {"season", "group", "treatment", "series", "region", "season_name", "季节", "组别"}
POSITION = re.compile(r"(^|[\s_-])(site|station|date|time|timestamp|location|day|id|code|depth|distance)([\s_-]|$)"
                      r"|站点|断面|日期|时间|编号", re.I)


def select_sheet(spec, sheets):
    source = spec.get("sheet", "")
    if not isinstance(source, str):
        raise ValueError("Select a source with a relative filename")
    source = source.removeprefix("/input/")
    if spec.get("table") and "::" not in source:
        source = (source + "::" if source else "") + str(spec["table"])
    if source in sheets:
        return source
    options = [key for key in sheets if not source or key.startswith(source + "::")
               or key.endswith("::" + source)]
    if not options:
        raise ValueError("Select a listed sheet or a SQLite filename followed by :: and its table name")

    def priority(key):
        columns = sheets[key]["columns"]
        matches = sum(spec.get(field) in columns for field in ("value", "x", "series"))
        has_data = any(stats["numeric"] and not POSITION.search(name) for name, stats in columns.items())
        return matches, has_data, sheets[key]["count"]

    return max(options, key=priority)


def resolve_request(config, sheets, tables):
    """Share the same column and unit selection between the starter and the build."""
    spec = dict(config)
    for field, aliases in PLAN_ALIASES.items():
        if not spec.get(field):
            for alias in aliases:
                if spec.get(alias):
                    spec[field] = spec[alias]
                    break
        for alias in aliases:
            spec.pop(alias, None)
    sheet = spec["sheet"] = select_sheet(spec, sheets)
    names, cols = sheets[sheet]["header"], sheets[sheet]["columns"]
    rows = tables[sheet]
    for field in ("unit_column", "qc", "series", "x", "value"):
        if spec.get(field) in ("", None):
            spec.pop(field, None)
        elif spec[field] not in names:
            raise ValueError(f"Unknown {field} column {spec[field]} in {sheet}")
    qc = {name for name in names if name.strip().casefold() in {"qc_flag", "qc", "quality_flag"}}
    units = [name for name in names if name.strip().casefold() in UNIT_NAMES]
    candidates = [name for name in names if name not in units and name not in qc
                  and name not in (spec.get("series"), spec.get("qc"), spec.get("unit_column"))]
    if not spec.get("value"):
        numeric = [name for name in candidates if name != spec.get("x") and cols[name]["numeric"]]
        if not numeric:
            raise ValueError(f"No numeric measurement column in {sheet}")
        spec["value"] = max(numeric, key=lambda n: (not POSITION.search(n) and n.casefold() not in GROUP_NAMES,
                                                   cols[n]["numeric"], names.index(n)))
    y = spec["value"]
    axes = [n for n in candidates if n != y and cols[n]["distinct"]]
    chart = str(spec.get("chart") or "auto").lower().strip()
    spec["chart"] = {"point": "points", "dot": "points", "bars": "bar", "boxplot": "distribution",
                     "scatterplot": "scatter"}.get(chart, chart)
    if "x" not in spec and spec.get("structure") != "distribution" and spec["chart"] != "distribution" and axes:
        spec["x"] = max(axes, key=lambda n: (bool(POSITION.search(n)), n.casefold() not in GROUP_NAMES))
    x = spec.setdefault("x", None)
    if "series" not in config and not spec.get("series"):
        spec["series"] = next((n for n in axes if n != x and n.casefold() in GROUP_NAMES
                               and 1 < cols[n]["distinct"] <= 8), None)
    spec.setdefault("series", None)
    selected = [v for v in (x, y, spec["series"]) if v is not None]
    if len(selected) != len(set(selected)):
        raise ValueError("Select distinct columns for position, response and series")
    if not isinstance(spec.get("unit", ""), str) and spec["unit"] is not None:
        raise ValueError("Unit must be text")
    unit = (spec.get("unit") or "").strip()
    if "unit_column" not in spec:
        observed = [n for n in units if cols[n]["distinct"]]
        if len(observed) == 1:
            spec["unit_column"] = observed[0]
        elif len(observed) > 1:
            raise ValueError("Specify unit_column when several unit fields exist")
    if "unit_column" in spec and not unit:
        counts = Counter(row[spec["unit_column"]].strip() for row in rows
                         if not blank(row[spec["unit_column"]].strip()))
        if counts:
            unit = counts.most_common(1)[0][0]
        else:
            spec.pop("unit_column")
    if not unit:
        match = re.search(r"(?:\(([^()]+)\)|\[([^\[\]]+)\])\s*$", y)
        if match:
            unit = match[1] or match[2]
    spec["unit"] = unit
    err = str(spec.get("error_kind") or "95% CI").upper().strip()
    spec["error_kind"] = {"STD": "SD", "STDEV": "SD", "SE": "SEM", "CI": "95% CI",
                          "95%CI": "95% CI", "CI95": "95% CI", "CI_95": "95% CI"}.get(err, err)
    spec["dpi"] = int(spec.get("dpi") or 320)
    if not 300 <= spec["dpi"] <= 1200:
        raise ValueError("Use a print resolution between 300 and 1200 dpi")
    spec["title"] = spec.get("title") or y + (" by " + x if x else " distribution")
    spec["x_label"] = spec.get("x_label") or x or "Sample"
    spec["y_label"] = spec.get("y_label") or y
    return spec


def write_intake(locations, case, sources, inventory=None, issue=""):
    work = locations.work
    if work.resolve() != work or work.is_symlink():
        raise ValueError("Unsafe intake directory")
    work.mkdir(exist_ok=True, parents=True)
    lines = ["# River observations", "", "Case — " + str(case.get("case_id", "unassigned")),
             "", "| Input | SHA-256 |", "| --- | --- |"]
    lines.extend("| " + p.replace("|", "\\|") + " | " + sources[p] + " |" for p in sorted(sources))
    lines.extend(["", "## Contract fields", "",
                  ", ".join(sorted(case_fields(case))) or "No named fields."])
    sheets, tables = inventory or ({}, {})
    starter = {}
    for key, info in sheets.items():
        lines.extend(["", f"## {key} ({info['count']} rows)", "",
                      "| Column | Numeric | Missing | Distinct |", "| --- | ---: | ---: | ---: |"])
        for name, col in info["columns"].items():
            lines.append("| " + name.replace("|", "\\|") +
                         f" | {col['numeric']} | {col['missing']} | {col['distinct']} |")
            if name.strip().casefold() in UNIT_NAMES:
                values = sorted({row[name].strip() for row in tables[key] if row[name].strip()})
                lines.append("| Units — " + ", ".join(values[:12]) + " | | | |")
    if sheets:
        inline = case.get("visual")
        try:
            starter = resolve_request(inline if isinstance(inline, dict) else {}, sheets, tables)
        except (TypeError, ValueError) as error:
            lines.extend(["", str(error)])
            try:
                starter = resolve_request({}, sheets, tables)
            except ValueError:
                key = select_sheet({}, sheets)
                starter = {"sheet": key, "columns": sheets[key]["header"]}
        if "value" in starter and not starter.get("structure"):
            starter["structure"] = infer(tables[starter["sheet"]], starter["x"])
    else:
        lines.extend(["", "No CSV, TSV or SQLite tables found."])
    if issue:
        lines.extend(["", "Input requiring attention", "", issue])
    atomic(work / "river_digest.md", ("\n".join(lines) + "\n").encode())
    from source_decks import deck_inventory
    decks = deck_inventory(locations.raw)
    if decks:
        starter["deck_inventory"] = decks
    save(work / "river.starter.json", starter)


def survey(root):
    sheets, tables = {}, {}
    for name, header, rows in checked_sources(root):
        if name in sheets:
            raise ValueError("Duplicate source identity")
        tables[name] = rows
        sheets[name] = {"header": header, "count": len(rows),
                        "access": ("mode=ro&immutable=1; query_only=ON" if "::" in name
                                   else table_codec(root / name)),
                        "columns": {}}
        for col in header:
            observed = [row[col].strip() for row in rows if not blank(row[col].strip())]
            numeric = [v for v in map(real, observed) if v is not None]
            sheets[name]["columns"][col] = {
                "missing": len(rows) - len(observed), "distinct": len(set(observed)), "numeric": len(numeric),
                "range": [min(numeric), max(numeric)] if numeric else None}
    return sheets, tables


def intake(ctx, previous):
    """Profile columns, identify observation structure and record duplicate and exclusion decisions."""
    task = read_material(ctx.source("task.md")) if "task.md" in ctx.sources else ""
    resources = "environment/resources.yaml" in ctx.sources
    if resources:
        read_material(ctx.source("environment/resources.yaml"))
    sheets, tables = ctx.inventory if hasattr(ctx, "inventory") else survey(ctx.raw)
    if not sheets:
        raise ValueError("No readable monitoring tables")
    config = ctx.case.get("visual")
    if (ctx.work / PLAN_FILE).is_file():
        ctx.pin(PLAN_FILE)
        config = load(ctx.work / PLAN_FILE)
    if not isinstance(config, dict):
        raise ValueError("Supply visual in the case or provide visual.json in work")
    spec = resolve_request(config, sheets, tables)
    rows = tables[spec["sheet"]]
    x, y, group = spec["x"], spec["value"], spec["series"]
    auto = spec.get("structure", "auto") == "auto"
    mode = infer(rows, x) if auto else spec["structure"]
    if mode not in ("category", "time", "continuous", "distribution") or (not x and mode != "distribution"):
        raise ValueError("Specify the observation structure and x coordinate")
    if x and mode != "time":
        dates = [row[x].strip() for row in rows if not blank(row[x].strip())]
        if dates and all(dated(t) for t in dates):
            raise ValueError("Use time for a date axis to preserve chronological spacing")
    spec.update(structure=mode, inferred=auto)
    if not all(isinstance(spec[k], str) and spec[k].strip() for k in ("title", "x_label", "y_label")):
        raise ValueError("Title and axis labels must be nonempty")
    if spec["unit"] and not re.search(r"(?<![A-Za-zµμ])" + re.escape(spec["unit"]) + r"(?![A-Za-z])", spec["y_label"]):
        spec["y_label"] += " (" + spec["unit"] + ")"
    qc_cols = [k for k in sheets[spec["sheet"]]["header"] if k.strip().lower() == "qc_flag" or k == spec.get("qc")]
    records, excluded, duplicates, seen = [], [], [], set()
    for line, row in enumerate(rows, 1):
        signature = tuple(row.values())
        if signature in seen:
            duplicates.append(line)
        seen.add(signature)
        label = row[x].strip() if x else "All"
        series = row[group].strip() if group else "All"
        raw = row[y].strip()
        reasons = []
        if any(row[k].strip().upper() == "FAIL" for k in qc_cols):
            reasons.append("qc_fail")
        if blank(raw):
            reasons.append("missing_value")
        elif real(raw) is None:
            reasons.append("invalid_value")
        if blank(label) or (mode == "time" and not dated(label)) or (mode == "continuous" and real(label) is None):
            reasons.append("invalid_x")
        if blank(series):
            reasons.append("missing_series")
        if "unit_column" in spec:
            unit = row[spec["unit_column"]].strip()
            if unified(unit) != unified(spec["unit"]):
                reasons.append("unit_mismatch")
        if reasons:
            excluded.append({"line": line, "reasons": reasons})
        else:
            records.append({"line": line, "x": label, "series": series, "value": real(raw)})
    if not records:
        raise ValueError("No eligible readings in the selected column")
    warnings = []
    if duplicates:
        warnings.append(f"Retained {len(duplicates)} exact repeat rows. Review their sampling context.")
    if any("unit_mismatch" in item["reasons"] for item in excluded):
        warnings.append("Excluded rows outside the selected unit " + spec["unit"] + ".")
    return {"spec": spec, "sheets": sheets, "records": records, "n": len(records), "excluded": excluded,
            "duplicates": duplicates, "warnings": warnings, "resources_seen": resources, "task_length": len(task)}


if __name__ == "__main__":
    run_stage(1, intake)
