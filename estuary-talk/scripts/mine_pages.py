import sys; sys.dont_write_bytecode = True

import argparse
from contextlib import contextmanager
import shutil
import secrets
from pathlib import Path
import hashlib
import json
import math
import re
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
        for rule in contract_fields(contract).values():
            if isinstance(rule, dict) and rule.get("required") is not False and rule.get("optional") is not True:
                if str(rule.get("type", "")).lower() in ("path", "file", "filepath", "file_path", "filename", "artifact"):
                    val = rule.get("value") or rule.get("const") or rule.get("path") or rule.get("filename")
                    if isinstance(val, str) and "." in val:
                        collect(val)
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


PLAN_TOPIC = ('talk', 'estuary')
STARTER = {'product': 'seminar.pptx', 'render': 'auto', 'slides': []}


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
             "object": dict, "string": str, "array": list,
             "path": str, "file": str, "filepath": str, "file_path": str, "filename": str, "artifact": str}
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
    evidence_rule = fields.get("evidence_map")
    if (evidence_rule == "string" or (isinstance(evidence_rule, dict) and (
            evidence_rule.get("type") == "string" or
            isinstance(evidence_rule.get("const", evidence_rule.get("value")), str)))):
        if routes.get("evidence_map") == "pages":
            routes["evidence_map"] = "evidence_map_file"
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
        if Path(name).name != name or name in ("", ".", "..") or "/" in name or "\\" in name:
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


PLAN_FILE = 'talk.json'
STAGES = (
    ('mine_pages', 'mine'),
    ('measure_canvas', 'measure'),
    ('stage_claims', 'compose'),
    ('project_pages', 'project'),
    ('project_pages', 'audit'),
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
            print(json.dumps({"step": 1, "inspected": True}, allow_nan=False))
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
        if step == 1:
            ctx.task = read_material(ctx.source("task.md"))
            resource = "environment/resources.yaml"
            ctx.resources = read_material(ctx.source(resource)) if resource in ctx.sources else ""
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
                from estuary_hydro_evidence import finalize
                extras = ['talk.json', 'field_routes.json']
                finalize(ctx, payload, ['mine_pages.py', 'measure_canvas.py', 'stage_claims.py', 'project_pages.py'], extras)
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
            print(json.dumps({"step": 1, "passed": False, "reason": reason}, ensure_ascii=True, allow_nan=False))
            return
        if ctx is not None:
            save(ctx.gate(step), {"step": step, "passed": False, "reason": reason})
            checkpoint(ctx, {"uncertainty": [reason]})
        print(reason, file=sys.stderr)
        raise SystemExit(2)


FLOW = "estuary-talk"
INTERIM_KEYS = ("documents", "crops", "safe", "page_count", "mode", "reason")
AUTO_FIELDS = {"slides": "pages", "slide_count": "page_count", "outputs": "artifacts",
               "minimum_contrast": "min_contrast",
               "presentation": "deck", "total_seconds": "duration_seconds", "evidence_map": "pages"}
ROLES = {"measured", "schematic", "baseline", "method", "model"}


def pdf_engine():
    import contextlib
    with contextlib.redirect_stdout(sys.stderr):
        try:
            import pymupdf
        except ImportError:
            try:
                import fitz as pymupdf
            except ImportError as exc:
                raise ValueError("PDF extraction requires PyMuPDF") from exc
    return pymupdf


def compact(text):
    return " ".join(text.split())


LIGATURES = str.maketrans({"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl",
                           "ﬅ": "st", "ﬆ": "st"})


def pdf_text(text, wrap=""):
    """Fold layout artifacts only. Preserve numeric signs, script positions and hard hyphens."""
    text = text.translate(LIGATURES).replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\u00ad[ \t]*\n[ \t]*", "", text).replace("\u00ad", "")
    # A printed compound such as low-flow can retain its hyphen across a line ending.
    text = re.sub(r"(?<=[A-Za-z][A-Za-z])[-\u2010][ \t]*\n[ \t]*(?=[a-z])",
                  wrap, text)
    text = re.sub(r"(?<=[−-])[ \t]*\n[ \t]*(?=\d)", "", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])[ \t]*\n[ \t]*(?=[\u3400-\u9fff])", "", text)
    return compact(text)


def passage(text, quote, pdf):
    """Return the exact matched text and zero-based offset in a named, page-local view."""
    if not isinstance(quote, str) or not quote.strip():
        return None
    views = ("joined", "hyphenated") if pdf else ("whitespace",)
    for view in views:
        if pdf:
            wrap = "-" if view == "hyphenated" else ""
            body, wanted = pdf_text(text, wrap), pdf_text(quote, wrap)
        else:
            body, wanted = compact(text), compact(quote)
        if wanted and wanted in body:
            return {"offset": body.index(wanted), "normalized_quote": wanted, "text_view": view}
    if pdf and "-" in quote:
        # An actual compound and a split word can occur in the same sentence.
        # Only a printed word-end hyphen may be optional. An in-line hyphen stays mandatory.
        marked, wanted = pdf_text(text, "\u00ad"), pdf_text(quote)
        if "\u00ad" in marked and wanted:
            pattern = "".join(("[\u00ad-]" if ch == "-" else re.escape(ch)) +
                              ("\u00ad?" if ch.isalpha() and wanted[i + 1:i + 2].isalpha() else "")
                              for i, ch in enumerate(wanted))
            match = re.search(pattern, marked)
            if match:
                return {"offset": match.start(), "normalized_quote": wanted, "text_view": "mixed",
                        "source_excerpt": match.group().replace("\u00ad", "-")}
    return None


def extract(path):
    """Use one-based pages, retain PDF block positions and split text at form feeds."""
    if path.suffix.lower() != ".pdf":
        content = read_material(path)
        return [{"page": i, "text": page, "headings": re.findall(r"^#+\s+(.+)", page, re.M)}
                for i, page in enumerate(content.split("\f"), 1)]
    engine = pdf_engine()
    pages = []
    with engine.open(str(path)) as doc:
        if doc.needs_pass:
            raise ValueError("Supply a readable research PDF")
        for number, page in enumerate(doc, 1):
            blocks = [{"box": list(engine.Rect(part[:4]) * page.rotation_matrix), "text": part[4]} for part in page.get_text("blocks", sort=True)
                      if part[6] == 0 and part[4].strip()]
            raw = "\n".join(part["text"] for part in blocks)
            pages.append({"page": number, "text": raw, "normalized_text": pdf_text(raw),
                          "width": page.rect.width, "height": page.rect.height,
                          "rotation": page.rotation, "blocks": blocks})
    return pages


def clip(ctx, documents, specs):
    crops = {}
    for index, region in enumerate(specs, 1):
        source, page = region["source"], region["page"]
        key, box, dpi = region["id"], region["box"], region.get("dpi", 240)
        if not isinstance(key, str) or not key.strip() or key in crops:
            raise ValueError("Missing or duplicate crop identifier")
        if (source not in documents or not source.lower().endswith(".pdf")
                or type(page) is not int or not 1 <= page <= len(documents[source])):
            raise ValueError("A crop requires a PDF and a valid page number")
        if (not isinstance(box, list) or len(box) != 4 or
                not all(type(n) in (float, int) and math.isfinite(n) for n in box)):
            raise ValueError("Crop bounds must contain four finite coordinates")
        meta = documents[source][page - 1]
        if not (0 <= box[0] < box[2] <= meta["width"]
                                    and 0 <= box[1] < box[3] <= meta["height"]):
            raise ValueError("Crop falls outside the rotated page")
        box = list(box)
        caption_box = None
        if "caption" in region:
            phrase = compact(region["caption"])
            if not phrase:
                raise ValueError("The caption locator cannot be blank")
            candidates = []
            for block in meta["blocks"]:
                x0, y0, x1, y1 = block["box"]
                overlap = min(x1, box[2]) - max(x0, box[0])
                if (passage(block["text"], region["caption"], True) and y0 > box[1]
                        and overlap > 0.5 * min(x1 - x0, box[2] - box[0])
                        and box[0] <= (x0 + x1) / 2 <= box[2]):
                    candidates.append(block["box"])
            if len(candidates) != 1:
                raise ValueError("Expected a unique same-column caption below the plot")
            caption_box = candidates[0]
            box[3] = min(box[3], caption_box[1])
        if type(dpi) is not int or dpi < 220 or dpi > 1200:
            raise ValueError("Crop resolution must be between 220 and 1200 DPI")
        if (box[2] - box[0]) * (box[3] - box[1]) * (dpi / 72) ** 2 > 36000000:
            raise ValueError("Crop too large. Select a smaller evidence region")
        engine = pdf_engine()
        filename = f"crop-{index}.png"
        with engine.open(str(ctx.source(source))) as pdf:
            bitmap = pdf[page - 1].get_pixmap(clip=engine.Rect(box), dpi=dpi,
                                              colorspace=engine.csRGB, alpha=False)
            if bitmap.is_unicolor:
                raise ValueError("No visible marks in the selected region")
            atomic(ctx.work / filename, bitmap.tobytes("png"))
            ctx.pin(filename)
            crops[key] = dict(region, file=filename, dpi=dpi, effective_box=box,
                              caption_box=caption_box, width=bitmap.width, height=bitmap.height,
                              sha256=ctx.pins[filename])
    return crops


def locate(documents, evidence):
    if not isinstance(evidence, list) or not evidence:
        raise ValueError("Each slide needs page-level source evidence")
    for link in evidence:
        name, number, quote = link["source"], link["page"], link["quote"]
        if name not in documents or type(number) is not int or not 1 <= number <= len(documents[name]):
            raise ValueError("The cited page does not exist")
        if link.get("role") not in ROLES:
            raise ValueError("Specify measured, schematic, baseline, method or model evidence")
        anchor = passage(documents[name][number - 1]["text"], quote, name.lower().endswith(".pdf"))
        if anchor is None:
            raise ValueError(f"Quote missing from {name}, page {number}")
        protected = link.get("protect", [])
        if not isinstance(protected, list) or any(not isinstance(t, str) or not t.strip() or
                                                  t not in anchor["normalized_quote"] for t in protected):
            raise ValueError("A protected qualifier must occur in the cited passage")
        link.update(anchor)


def mine(ctx, prior):
    """Index paper text and geometry, then extract high-resolution evidence crops."""
    if not ctx.task.strip():
        raise ValueError("Missing task description")
    documents = {name: extract(ctx.source(name)) for name in ctx.sources
                 if name != "task.md" and Path(name).suffix.lower() in (".pdf", ".md", ".txt")
                 and not name.startswith("environment/")}
    if not documents:
        raise ValueError("No research PDF, Markdown or plain text source found")
    save(ctx.work / "page_index.json", documents)
    ctx.pin("page_index.json")
    if "talk" in ctx.case:
        plan = ctx.case["talk"]
    else:
        if not (ctx.work / "talk.json").exists():
            raise ValueError("Use page_index.json to anchor source evidence in work/talk.json")
        ctx.pin("talk.json")
        plan = load(ctx.work / "talk.json")
    product = plan.setdefault("product", "seminar.pptx")
    if (not isinstance(product, str) or not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.pptx', product, re.I)
            or product.startswith(".")):
        raise ValueError("Expected a standalone PPTX filename")
    if plan.setdefault("render", "auto") not in ("auto", "required", "wireframe"):
        raise ValueError("Unknown preview strategy")
    if plan.get("template"):
        ctx.source(plan["template"])
    crops = clip(ctx, documents, plan.get("crops", []))
    pages = plan.get("slides")
    if not isinstance(pages, list) or not pages:
        raise ValueError("The storyboard cannot be empty")
    for i, slide in enumerate(pages, 1):
        if not isinstance(slide, dict) or (slide.get("kind") == "cover") != (i == 1):
            raise ValueError("Only the first slide may be the cover")
        locate(documents, slide.get("evidence"))
        if slide["kind"] == "figure":
            crop = crops.get(slide.get("crop"))
            if not crop or not any(ref["source"] == crop["source"] and ref["page"] == crop["page"]
                                   for ref in slide["evidence"]):
                raise ValueError("Crop source or page differs from the slide evidence")
    return {"plan": plan, "crops": crops, "resource_manifest": bool(ctx.resources.strip()),
            "documents": {name: {"page_count": len(body), "sha256": ctx.sources[name],
                                 "text_pages": sum(bool(compact(p["text"])) for p in body)}
                          for name, body in documents.items()}}


if __name__ == "__main__":
    run_stage(1, mine)
