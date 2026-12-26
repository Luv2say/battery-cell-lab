import sys; sys.dont_write_bytecode = True

import argparse
from contextlib import contextmanager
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
from contextlib import closing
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
        actual = digest(path) if size else None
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


PLAN_TOPIC = ('visual', 'river')
STARTER = {'sheet': '', 'structure': 'category', 'x': 'station', 'value': 'COD', 'unit': 'mg/L', 'chart': 'auto', 'title': 'River oxygen demand'}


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


def write_intake(locations, case, sources, issue=""):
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
            starter["feeds"] = [p for p in paths if p.lower().endswith((".csv", ".xlsx", ".tsv"))]
    atomic(work / (topic + "_digest.md"), ("\n".join(lines) + "\n").encode())
    save(work / (topic + ".starter.json"), starter)
    if topic == "series":
        save(work / "starter.json", starter)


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
            write_intake(locations, ctx.case, snapshot(ctx.raw))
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


def resolve_request(ctx, catalog):
    config = ctx.case.get("visual")
    if config is None and (ctx.work / "visual.json").is_file():
        ctx.pin("visual.json")
        config = load(ctx.work / "visual.json")
    if not isinstance(config, dict):
        raise ValueError("Supply visual in the case or provide visual.json in work")
    spec = dict(config)
    if len(catalog) == 1:
        spec.setdefault("sheet", next(iter(catalog)))
    if spec.get("sheet") not in catalog:
        raise ValueError("Select one source. For SQLite use a relative filename followed by :: and the table name")
    names = catalog[spec["sheet"]]["header"]
    spec.setdefault("series", None)
    spec.setdefault("x", None)
    spec.setdefault("unit", "")
    spec.setdefault("error_kind", "95% CI")
    spec.setdefault("chart", "auto")
    if not isinstance(spec["unit"], str):
        raise ValueError("Unit must be text")
    spec["unit"] = spec["unit"].strip()
    if not spec.get("value"):
        raise ValueError("Select a measurement column with value")
    required = [spec["value"]] + [spec[k] for k in ("x", "series") if spec[k] is not None]
    if any(k not in names for k in required) or len(set(required)) != len(required):
        raise ValueError("Select distinct, existing columns for position, response and series")
    if "unit_column" not in spec:
        unit_cols = [n for n in names if n.strip().lower() in {"unit", "units", "单位"}]
        if len(unit_cols) > 1:
            raise ValueError("Specify unit_column when several unit fields exist")
        if unit_cols:
            spec["unit_column"] = unit_cols[0]
    if "unit_column" in spec and (not spec["unit"] or spec["unit_column"] not in names):
        raise ValueError("Declare the target unit and correct column for row-level units")
    if "qc" in spec and spec["qc"] not in names:
        raise ValueError("QC column not found")
    return spec


def unified(text):
    return text.replace("µ", "u").replace("μ", "u").replace("℃", "°C")


def intake(ctx, previous):
    """Profile columns, identify observation structure and record duplicate and exclusion decisions."""
    task = read_material(ctx.source("task.md"))
    resources = "environment/resources.yaml" in ctx.sources
    if resources:
        read_material(ctx.source("environment/resources.yaml"))
    sheets, tables = {}, {}
    for name, header, rows in checked_sources(ctx.raw):
        if name in sheets:
            raise ValueError("Duplicate source identity")
        tables[name] = rows
        sheets[name] = {"header": header, "count": len(rows),
                        "access": ("mode=ro&immutable=1; query_only=ON" if "::" in name
                                   else table_codec(ctx.source(name))),
                        "columns": {}}
        for col in header:
            observed = [row[col].strip() for row in rows if not blank(row[col].strip())]
            numeric = [v for v in map(real, observed) if v is not None]
            sheets[name]["columns"][col] = {
                "missing": len(rows) - len(observed), "distinct": len(set(observed)), "numeric": len(numeric),
                "range": [min(numeric), max(numeric)] if numeric else None}
    if not sheets:
        raise ValueError("No readable monitoring tables")
    spec = resolve_request(ctx, sheets)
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
    spec.setdefault("title", y + (" by " + x if x else " distribution"))
    spec.setdefault("x_label", x or "Sample")
    spec.setdefault("y_label", y)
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
    return {"spec": spec, "sheets": sheets, "records": records, "n": len(records), "excluded": excluded,
            "duplicates": duplicates, "resources_seen": resources, "task_length": len(task)}


if __name__ == "__main__":
    run_stage(1, intake)
