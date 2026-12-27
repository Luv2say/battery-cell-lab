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
    path.parent.mkdir(parents=True, exist_ok=True)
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


def safe_output_path(name):
    """Validate a safe relative POSIX path inside /app/output (allows clean subdirectories, blocks traversal)."""
    if not isinstance(name, str) or not name.strip() or name != name.strip():
        raise ValueError("A contract or product path must be a nonempty relative path")
    cleaned = name.removeprefix("/app/output/")
    if (not cleaned or cleaned.startswith("/") or "\\" in cleaned or ":" in cleaned
            or re.search(r'[*?"<>|\x00-\x1f]', cleaned)):
        raise ValueError("A contract or product path must stay inside the output directory")
    segments = cleaned.split("/")
    if any(not seg or seg != seg.strip() or seg in (".", "..") for seg in segments):
        raise ValueError("A contract or product path must stay inside the output directory")
    return cleaned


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


PLAN_TOPIC = ('motifs', 'series')
STARTER = {'figures': [], 'terms': {}, 'font_family': 'Arial', 'font_size': 16}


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
            if name == "result.json":
                raise ValueError("Invalid path in prior manifest")
            try:
                checked = safe_output_path(name)
            except ValueError as exc:
                raise ValueError("Invalid path in prior manifest") from exc
            if checked != name:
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


PLAN_FILE = 'motifs.json'
STAGES = (
    ('catalog_symbols', 'catalog'),
    ('bind_terms', 'apply'),
    ('tune_roles', 'style'),
    ('settle_bounds', 'settle'),
    ('settle_bounds', 'finish'),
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
        if not run_sequence(args, len(STAGES)):
            raise SystemExit(2)
        return True
    ctx = None
    try:
        locations = Locations(args)
    except ValueError as problem:
        raise SystemExit(str(problem)) from problem
    try:
        ctx = Campaign(Path(args.sandbox).resolve(), locations)
        if step == 1 and args.inspect:
            ctx.sources = snapshot(ctx.raw)
            write_intake(locations, ctx.case, ctx.sources)
            series_starter(ctx)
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
            checkpoint(ctx, {"stage": 0, "warnings": []})
        ctx.sources = snapshot(ctx.raw)
        if step == 1:
            write_intake(locations, ctx.case, ctx.sources)
            series_starter(ctx)
        if step == 5:
            ctx.values = contract_values(ctx, args.finalize_values)
        if step == 1:
            task_name = ctx.case.get("task_file")
            if isinstance(task_name, str):
                task_name = task_name.removeprefix("/input/").strip()
            if isinstance(task_name, str) and task_name in ctx.sources:
                ctx.task = read_material(ctx.source(task_name))
            elif "task.md" in ctx.sources:
                ctx.task = read_material(ctx.source("task.md"))
            else:
                ctx.task = ""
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
                from watershed_hydro_evidence import finalize
                extras = ['motifs.json', 'field_routes.json']
                finalize(ctx, payload, ['catalog_symbols.py', 'bind_terms.py', 'tune_roles.py', 'settle_bounds.py'], extras)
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
        requests = []
        if ctx and not args.inspect:
            from network_design import MissingAsset
            if isinstance(exc, MissingAsset):
                requests.append({"asset": exc.key, "source": exc.source, "product": exc.source,
                                 "state": "awaiting_artwork", "brief": reason,
                                 "constraints": ["Supply an approved static SVG with visible drawing elements"]})
                save(ctx.work / "generation_requests.json", {"requests": requests})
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
                             "generation_requests": requests, "warnings": [], "needs_agent_mapping": []})
            except (OSError, ValueError) as problem:
                print(str(problem), file=sys.stderr)
            print(json.dumps({"step": 1, "passed": False, "reason": reason}, ensure_ascii=True, allow_nan=False))
            return
        if ctx is not None:
            save(ctx.gate(step), {"step": step, "passed": False, "reason": reason})
            checkpoint(ctx, {"uncertainty": [reason], "generation_requests": requests})
        print(reason, file=sys.stderr)
        raise SystemExit(2)


def read_svg(path):
    return parse_svg(read_material(path))


def parse_svg(text):
    """Apply the same static SVG checks to a source file and its portable snapshot."""
    if re.search(r"<!DOCTYPE|<!ENTITY|<\?xml-stylesheet|@import", text, re.I):
        raise ValueError("Remove external stylesheets, entities and document type declarations")
    root = ET.fromstring(text)
    if root.tag.split("}")[-1] != "svg":
        raise ValueError("The document root must be SVG")
    ids = set()
    for node in root.iter():
        tag = node.tag.split("}")[-1]
        if "}" not in node.tag:
            node.tag = "{http://www.w3.org/2000/svg}" + tag
        if tag in ("script", "foreignObject", "animate", "animateTransform", "animateMotion", "set") or tag.lower() == "script":
            raise ValueError("Static artwork is required")
        for attr, value in node.attrib.items():
            key = attr.split("}")[-1].lower()
            if (key.startswith("on") or attr == "{http://www.w3.org/XML/1998/namespace}base"
                    or (key == "href" and not value.startswith("#"))):
                raise ValueError("External links and event handlers are unsupported")
            if key == "id":
                if not value or value in ids:
                    raise ValueError("Missing or duplicate element ID")
                ids.add(value)
        for value in list(node.attrib.values()) + ([node.text or ""] if tag == "style" else []):
            if re.search(r"""url\s*\(\s*['"]?\s*(?!#)[^'"\s]""", value, re.I):
                raise ValueError("Style references must use local IDs")
    return root


def view_box(root):
    raw = root.get("viewBox")
    if raw is None:
        return None
    box = [float(v) for v in re.split(r"\s*,\s*|\s+", raw.strip())]
    if len(box) != 4 or not all(math.isfinite(v) for v in box) or min(box[2:]) <= 0:
        raise ValueError("A viewBox needs a finite origin and positive dimensions")
    return box


def extent(root):
    """Return the rendered size in CSS pixels, keeping user coordinates separate."""
    box = view_box(root)
    units = {"": 1, "px": 1, "pt": 96 / 72, "mm": 96 / 25.4, "cm": 96 / 2.54, "in": 96}
    dims = []
    for name in ("width", "height"):
        raw = root.get(name)
        if raw is None and box:
            dims.append(None)
            continue
        part = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)(px|pt|mm|cm|in)?",
                            (raw or "").strip().lower())
        if not part:
            raise ValueError("Invalid SVG canvas length " + str(raw))
        dims.append(float(part[1]) * units[part[2] or ""])
    if box:
        w, h = box[2:]
        if dims == [None, None]:
            dims = [w, h]
        elif dims[0] is None:
            dims[0] = dims[1] * w / h
        elif dims[1] is None:
            dims[1] = dims[0] * h / w
    if not all(math.isfinite(v) and v > 0 for v in dims):
        raise ValueError("Canvas dimensions must be finite and positive")
    return dims


import xml.etree.ElementTree as ET
import csv
import io

FLOW = "watershed-motifs"
INTERIM_KEYS = ("inventory", "generation_requests", "replacement_count", "role_counts", "moves")
AUTO_FIELDS = {"outputs": "artifacts", "products": "figures", "svg_count": "figure_count",
               "output_file": "artifacts.0", "missing_assets": "generation_requests"}
COLORS = {"ink": "#26394A", "water": "#147AAB", "land": "#627D38",
          "activation": "#008365", "inhibition": "#BD5027"}
FROZEN = {"defs", "symbol", "marker", "clipPath", "mask", "pattern", "linearGradient",
          "radialGradient", "metadata", "title", "desc", "filter"}
ET.register_namespace("", "http://www.w3.org/2000/svg")
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")


def local(node):
    return node.tag.split("}")[-1]


def visible(root):
    if local(root) not in FROZEN:
        yield root
        for child in root:
            yield from visible(child)


def paint(node, key, default=None):
    value = node.get(key, default)
    for pair in node.get("style", "").split(";"):
        field, sep, setting = pair.partition(":")
        if sep and field.strip().lower() == key:
            value = setting.strip()
    return value


def write_svg(ctx, root, basename):
    path = ctx.work / basename
    atomic(path, ET.tostring(root, encoding="utf-8", xml_declaration=True))
    ctx.pin(basename)
    return basename


def fingerprint(node):
    return [node.tag, sorted(node.attrib.items()), node.text,
            [[fingerprint(child), child.tail] for child in node]]


NUMBER_TOKEN = r"[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?"
MEASUREMENT = re.compile(
    r"(?<![A-Za-z0-9_])" + NUMBER_TOKEN +
    r"(?:\s*(?:[µμnumkMGcd]?g|[µμnmckM]?m|[mkMµμ]?W|[mµμ]?L|[mk]?Pa|mol|°C|K|%|‰|h|s)"
    r"(?:[²³]|[⁰¹²³⁴-⁹⁺⁻]+)?(?:[/·][A-Za-zµμ]+[²³⁰¹⁴-⁹⁺⁻]*)*(?![A-Za-z]))?"
)


def scientific_snapshot(root):
    """Capture unbound labels, measurements, baseline shifts and directed geometry."""
    from bind_terms import label_text, runs
    parents = {child: node for node in root.iter() for child in node}

    def inherited(node, attr, default=None):
        while node is not None:
            value = paint(node, attr)
            if value is not None and value not in ("inherit", "unset"):
                return value
            node = parents.get(node)
        return default

    labels, edges, markers = [], [], {}
    shapes = 0
    for node in visible(root):
        tag = local(node)
        if tag == "text":
            text = label_text(node)
            labels.append({"id": node.get("id"), "text": text, "measurements": MEASUREMENT.findall(text),
                           "numbers": re.findall(NUMBER_TOKEN, text),
                           "indices": re.findall(r"[₀-₉⁰¹²³⁴-⁹⁺⁻₊₋]+", text),
                           "shifted": [getattr(el, field) or "" for el, field, shifted in runs(node) if shifted]})
        if tag not in ("line", "path", "polyline", "rect", "polygon", "circle", "ellipse", "use"):
            continue
        refs = [inherited(node, "marker-" + end, inherited(node, "marker")) for end in ("start", "mid", "end")]
        if (tag == "line" or any(refs) or any(node.get(k) for k in ("data-from", "data-to", "data-effect"))
                or (tag in ("path", "polyline") and inherited(node, "fill") == "none")):
            edge = {k: node.get(k) for k in ("id", "data-effect", "data-from", "data-to", "x1", "y1", "x2", "y2",
                                              "d", "points")}
            edge.update(tag=tag, markers=refs, transforms=[])
            for attr in ("stroke-dasharray", "stroke-dashoffset"):
                edge[attr] = inherited(node, attr)
            parent = node
            while parent is not None:
                if parent.get("transform"):
                    edge["transforms"].append(parent.get("transform"))
                parent = parents.get(parent)
            edges.append(edge)
        elif node.get("data-background") != "true":
            shapes += 1
    for marker in root.iter():
        if local(marker) == "marker" and marker.get("id"):
            markers[marker.get("id")] = [
                {"tag": local(n), "geometry": {k: v for k, v in n.attrib.items()
                                               if k not in ("fill", "stroke", "fill-opacity", "stroke-opacity")}}
                for n in marker.iter()]
    return {"labels": labels, "node_count": shapes, "edges": edges, "markers": markers}


def inspect_art(root):
    width, height = extent(root)
    if width * height > 24000000 or max(width, height) > 16000:
        raise ValueError("Canvas exceeds the audit budget")
    ids = {node.get("id") for node in root.iter() if node.get("id")}
    symbols, graphics, arrows = {}, [], []
    for node in root.iter():
        tag = local(node)
        if tag == "style" and (node.text or "").strip():
            raise ValueError("Expand stylesheet rules before checking the SVG")
        if tag == "symbol":
            key = node.get("id")
            if not key:
                raise ValueError("A symbol needs a stable ID")
            colors = {paint(e, prop) for e in node.iter() for prop in ("fill", "stroke")}
            symbols[key] = {"sha256": seal(fingerprint(node)),
                            "colors": sorted(colors - {None, "none", "inherit"})}
        for key, value in node.attrib.items():
            refs = re.findall(r"""url\(\s*['"]?#([^'")\s]+)""", value, re.I)
            if key.split("}")[-1] == "href":
                refs.append(value.lstrip("#"))
            if set(refs) - ids:
                raise ValueError("Unresolved local reference " + value)
    nested_icons = {icon for group in visible(root) if local(group) == "g" and
                    (group.get("data-node") is not None or group.get("data-role") == "node")
                    for icon in group.iter() if local(icon) == "use"}
    for i, node in enumerate(visible(root)):
        tag = local(node)
        if ((tag == "use" and node not in nested_icons) or node.get("data-node") is not None
                or node.get("data-role") == "node"):
            graphics.append({"index": i, "tag": tag, "id": node.get("id"), "node": node.get("data-node"),
                             "href": node.get("href", node.get("{http://www.w3.org/1999/xlink}href"))})
        markers = [paint(node, "marker-" + pos) for pos in ("start", "mid", "end")]
        if any(markers) or any(k in node.attrib for k in ("data-effect", "data-from", "data-to")):
            arrows.append({"index": i, "id": node.get("id"), "effect": node.get("data-effect"),
                           "from": node.get("data-from"), "to": node.get("data-to"), "markers": markers,
                           "stroke-dasharray": paint(node, "stroke-dasharray"),
                           "geometry": {k: node.get(k) for k in ("d", "points", "x1", "y1", "x2", "y2", "transform")}})
    return {"width": width, "height": height, "symbols": symbols, "nodes": graphics,
            "node_count": len(graphics), "arrows": arrows, "element_count": sum(1 for _ in root.iter())}


NAMED_COLORS = dict(entry.split(":") for entry in """
aliceblue:f0f8ff antiquewhite:faebd7 aqua:00ffff aquamarine:7fffd4 azure:f0ffff
beige:f5f5dc bisque:ffe4c4 black:000000 blanchedalmond:ffebcd blue:0000ff blueviolet:8a2be2
brown:a52a2a burlywood:deb887 cadetblue:5f9ea0 chartreuse:7fff00 chocolate:d2691e coral:ff7f50
cornflowerblue:6495ed cornsilk:fff8dc crimson:dc143c cyan:00ffff darkblue:00008b darkcyan:008b8b
darkgoldenrod:b8860b darkgray:a9a9a9 darkgreen:006400 darkgrey:a9a9a9 darkkhaki:bdb76b
darkmagenta:8b008b darkolivegreen:556b2f darkorange:ff8c00 darkorchid:9932cc darkred:8b0000
darksalmon:e9967a darkseagreen:8fbc8f darkslateblue:483d8b darkslategray:2f4f4f darkslategrey:2f4f4f
darkturquoise:00ced1 darkviolet:9400d3 deeppink:ff1493 deepskyblue:00bfff dimgray:696969
dimgrey:696969 dodgerblue:1e90ff firebrick:b22222 floralwhite:fffaf0 forestgreen:228b22
fuchsia:ff00ff gainsboro:dcdcdc ghostwhite:f8f8ff gold:ffd700 goldenrod:daa520 gray:808080
green:008000 greenyellow:adff2f grey:808080 honeydew:f0fff0 hotpink:ff69b4 indianred:cd5c5c
indigo:4b0082 ivory:fffff0 khaki:f0e68c lavender:e6e6fa lavenderblush:fff0f5 lawngreen:7cfc00
lemonchiffon:fffacd lightblue:add8e6 lightcoral:f08080 lightcyan:e0ffff lightgoldenrodyellow:fafad2
lightgray:d3d3d3 lightgreen:90ee90 lightgrey:d3d3d3 lightpink:ffb6c1 lightsalmon:ffa07a
lightseagreen:20b2aa lightskyblue:87cefa lightslategray:778899 lightslategrey:778899
lightsteelblue:b0c4de lightyellow:ffffe0 lime:00ff00 limegreen:32cd32 linen:faf0e6 magenta:ff00ff
maroon:800000 mediumaquamarine:66cdaa mediumblue:0000cd mediumorchid:ba55d3 mediumpurple:9370db
mediumseagreen:3cb371 mediumslateblue:7b68ee mediumspringgreen:00fa9a mediumturquoise:48d1cc
mediumvioletred:c71585 midnightblue:191970 mintcream:f5fffa mistyrose:ffe4e1 moccasin:ffe4b5
navajowhite:ffdead navy:000080 oldlace:fdf5e6 olive:808000 olivedrab:6b8e23 orange:ffa500
orangered:ff4500 orchid:da70d6 palegoldenrod:eee8aa palegreen:98fb98 paleturquoise:afeeee
palevioletred:db7093 papayawhip:ffefd5 peachpuff:ffdab9 peru:cd853f pink:ffc0cb plum:dda0dd
powderblue:b0e0e6 purple:800080 rebeccapurple:663399 red:ff0000 rosybrown:bc8f8f royalblue:4169e1
saddlebrown:8b4513 salmon:fa8072 sandybrown:f4a460 seagreen:2e8b57 seashell:fff5ee sienna:a0522d
silver:c0c0c0 skyblue:87ceeb slateblue:6a5acd slategray:708090 slategrey:708090 snow:fffafa
springgreen:00ff7f steelblue:4682b4 tan:d2b48c teal:008080 thistle:d8bfd8 tomato:ff6347
turquoise:40e0d0 violet:ee82ee wheat:f5deb3 white:ffffff whitesmoke:f5f5f5 yellow:ffff00 yellowgreen:9acd32
""".split())


def css_hex(value):
    """Normalize the RGB channels. Recoloring composes the original alpha separately."""
    if not isinstance(value, str):
        raise ValueError("Palette entries must be strings")
    value = value.strip()
    if re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", value):
        return value[:7]
    if re.fullmatch(r"#[0-9a-fA-F]{3,4}", value):
        return "#" + "".join(c * 2 for c in value[1:4])
    if value.lower() == "transparent":
        return "#000000"
    match = re.fullmatch(r"(rgb|hsl)a?\(([^()]+)\)", value, re.I)
    if match:
        def channel(token, maximum):
            percent = token.endswith("%")
            number = float(token.removesuffix("%"))
            limit = 100 if percent else maximum
            if not math.isfinite(number) or not 0 <= number <= limit:
                raise ValueError("Color channel outside range")
            return number / limit
        args = re.split(r"\s*[,/]\s*|\s+", match[2].strip())
        if len(args) not in (3, 4):
            raise ValueError("Invalid color channel count")
        if len(args) == 4:
            channel(args[3], 1)
        if match[1].lower() == "rgb":
            rgb = [channel(v, 255) for v in args[:3]]
        else:
            import colorsys
            hue = args[0].lower()
            scale = 1
            for unit, factor in (("turn", 360), ("grad", .9), ("rad", 180 / math.pi), ("deg", 1)):
                if hue.endswith(unit):
                    hue, scale = hue[:-len(unit)], factor
                    break
            degrees = float(hue) * scale
            if not math.isfinite(degrees) or not all(v.endswith("%") for v in args[1:3]):
                raise ValueError("Invalid HSL hue or percentage")
            rgb = colorsys.hls_to_rgb((degrees % 360) / 360, channel(args[2], 1), channel(args[1], 1))
        return "#%02x%02x%02x" % tuple(math.floor(c * 255 + .5 + 1e-10) for c in rgb)
    if value.lower() not in NAMED_COLORS:
        raise ValueError("Unsupported CSS color " + value)
    return "#" + NAMED_COLORS[value.lower()]


def read_terms(path, terms):
    raw = path.read_bytes()
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    rows = csv.reader(io.StringIO(raw.decode(encoding), newline=""), strict=True)
    header = [v.strip().casefold() for v in next(rows, [])]
    aliases = (("old", "new"), ("source", "target"), ("from", "to"), ("variant", "preferred"),
               ("alias", "standard"), ("raw", "canonical"), ("before", "after"), ("term", "preferred"))
    chinese_sources = ("原词", "原术语", "旧词", "旧术语", "术语", "原文", "源词", "源术语",
                       "别名", "变体", "变体词", "原名称", "原始术语", "替换前")
    chinese_targets = ("新词", "目标词", "统一术语", "统一词", "标准词", "标准术语", "推荐词",
                       "规范术语", "规范词", "新术语", "首选术语", "首选词", "目标术语", "译文", "标准名称", "替换后")
    pairs = [(a, b) for a, b in aliases if a in header and b in header]
    pairs.extend((a, b) for a in chinese_sources if a in header for b in chinese_targets if b in header)
    if len(pairs) != 1 or any(header.count(v) != 1 for v in pairs[0]):
        raise ValueError("Expected an unambiguous source and target header in terms.csv")
    columns = [header.index(v) for v in pairs[0]]
    result = dict(terms)
    for row in rows:
        if not row:
            continue
        if (len(row) > len(header) or max(columns) >= len(row)
                or any(not row[i].strip() or re.search(r"[\x00-\x1f\x7f-\x9f]", row[i]) for i in columns)):
            raise ValueError(f"Incomplete term or control character at CSV row {rows.line_num}")
        old, new = (row[i].strip() for i in columns)
        if old in result and result[old] != new:
            raise ValueError(f"Conflicting translations for {old}")
        result[old] = new
    return result


def series_starter(ctx):
    """List real diagram candidates without touching a source, stage gate or accepted figure."""
    plan = configure(ctx)
    from network_design import STYLE_FIELDS
    starter = {k: plan[k] for k in (*STYLE_FIELDS, "figures", "terms", "required_counts", "bindings",
                                     "assets", "inherit", "inherit_config", "generated_svg", "generated_image")
               if k in plan}
    for name in ("starter.json", "series.starter.json"):
        save(ctx.work / name, starter)
    digest_file = ctx.work / "series_digest.md"
    rows = ["", "## Candidate diagrams", ""]
    for entry in plan["figures"]:
        source = entry.get("source", "new topology" if entry.get("nodes") else "awaiting artwork")
        rows.append("- " + str(source) + " → " + str(entry.get("product", "")))
    rows.extend(["", "## Registered symbols", ""])
    rows.extend("- " + key + " — " + row["source"] +
                (" (inline snapshot)" if row["source"] not in ctx.sources else "")
                for key, row in plan["assets"].items())
    rows.extend(["", "## Approved inputs and contract", "",
                 "Configuration files — " + ", ".join(plan.get(k) or "inline / default" for k in
                                                       ("style_file", "assets_map_file", "terms_file")),
                 "Required files — " + (", ".join(sorted(requested_files(ctx.case))) or "none declared"),
                 "Required counts — " + json.dumps(plan["required_counts"], ensure_ascii=False),
                 "Term pairs — " + str(len(plan["terms"]))])
    atomic(digest_file, digest_file.read_bytes() + ("\n".join(rows) + "\n").encode())


def configure(ctx):
    if (ctx.work / "motifs.json").is_file():
        ctx.pin("motifs.json")
        settings = load(ctx.work / "motifs.json")
    else:
        settings = ctx.case.get("motifs", {})
    from network_design import STYLE_FIELDS, auto_figures, read_config
    if not isinstance(settings, dict):
        raise ValueError("Expected a motifs plan object")
    case_fields = (*STYLE_FIELDS, "figures", "compose", "generated_svg", "generated_image", "assets",
                   "assets_map", "bindings", "required_counts", "style", "style_file", "assets_map_file",
                   "terms", "terms_file", "inherit", "inherit_config", "color_map", "colors", "text_color",
                   "background_color", "border_radius", "line_width", "render_png",
                   "asset_mode", "binding_mode", "replace_placeholders")
    settings = {**{k: ctx.case[k] for k in case_fields if k in ctx.case}, **settings}
    plan = {"palette": COLORS, "font_size": 16, "font_family": "Arial", "max_shift": 24,
            "terms": {}, "stroke_width": 2, "corner_radius": 6, "background": "#ffffff",
            "node_fill": "#edf4f7", "icon_size": 26,
            **{k: v for k, v in settings.items() if k not in STYLE_FIELDS}}
    read_config(ctx, plan, settings)
    plan["figures"] = auto_figures(ctx, plan)
    for field in ("background", "node_fill"):
        plan[field] = css_hex(plan[field])
    for field in ("rx", "ry"):
        plan.setdefault(field, plan["corner_radius"])
    for field in ("rx", "ry", "icon_size"):
        value = plan[field]
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1024:
            raise ValueError("Invalid corner radius or icon dimension")
    if not isinstance(plan["figures"], list) or not isinstance(plan["terms"], dict):
        raise ValueError("figures must be a list and terms an object")
    terms_file = plan.get("terms_file", "terms.csv" if "terms.csv" in ctx.sources else None)
    if terms_file is not None:
        plan["terms_file"] = terms_file
        from_file = read_terms(ctx.source(terms_file), {})
        if plan.get("inherit_config") or plan.get("inherit"):
            plan["terms"] = from_file
        elif "terms_file" in settings:
            plan["terms"] = read_terms(ctx.source(terms_file), plan["terms"])
        else:
            plan["terms"] = {**from_file, **plan["terms"]}
        if plan["terms"] == from_file:
            plan["original_terms"] = terms_file
    for attr in ("font_size", "max_shift", "stroke_width"):
        v = plan[attr]
        if type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 512:
            raise ValueError("Font size or movement limit outside range")
    if (not plan["stroke_width"] or plan["font_size"] == 0 or not isinstance(plan["font_family"], str)
            or not plan["font_family"].strip() or re.search(r"[;{}()\x00-\x1f]", plan["font_family"])):
        raise ValueError("Invalid font")
    for old, new in plan["terms"].items():
        if any(not isinstance(v, str) or not v.strip() or re.search(r"[\x00-\x1f\x7f-\x9f]", v)
               for v in (old, new)):
            raise ValueError("Empty term mapping or control character")
    return plan


def product_name(name):
    cleaned = safe_output_path(name)
    if not cleaned.lower().endswith((".svg", ".png", ".jpg", ".jpeg", ".webp")):
        raise ValueError("A product must be a valid relative image path")
    return cleaned


def named_requirements(ctx):
    """Identify missing figures from file requirements and explicit drawing instructions."""
    names = set(requested_files(ctx.case))
    pattern = (r"(?:新增|补画|补绘|另绘|新绘|补充|新建|add|generate|create|draw)"
               r"[^\n。！？;；]{0,50}?[\s`“\"'：:]([\w.\-/]+\.(?:svg|png|jpe?g|webp))\b")
    for line in re.split(r"[。！？;；\n]", ctx.task):
        if not re.search(r"(?:无需|不要|禁止|严禁|不必|不再|不用|不允许|do not|never|don't)", line, re.I):
            for match in re.findall(pattern, line, re.I):
                try:
                    names.add(product_name(match))
                except ValueError:
                    continue
    return names


def catalog(ctx, prior):
    """Inventory the series, symbols, style sources and requested diagrams."""
    from network_design import canonical, counts
    from tune_roles import index_identities
    plan = configure(ctx)
    seen, items, inventory, missing = set(), [], {}, []
    attachments, generated_inputs = [], []
    def request(name, source, brief):
        missing.append({"product": name, "source": source, "brief": brief or ctx.task.strip()[:1200] or "Supply requested diagram",
                        "palette": plan["palette"], "font_family": plan["font_family"],
                        "font_size": plan["font_size"], "terms": plan["terms"],
                        "constraints": ["Preserve the internal colors of referenced symbols", "Preserve the scientific meaning of nodes and edges"],
                        "state": "awaiting_artwork"})

    figures = list(plan["figures"])
    reserved = {product_name(spec["product"]).casefold() for spec in figures}
    previews = {}
    requirements = named_requirements(ctx)
    for field in ("generated_svg", "generated_image"):
        supplied = plan.get(field, {})
        if isinstance(supplied, dict):
            for name in supplied:
                if product_name(name).casefold() not in reserved:
                    figures.append({"product": product_name(name)})
                    reserved.add(product_name(name).casefold())
    for spec in figures:
        product = product_name(spec["product"])
        if product.lower().endswith(".svg"):
            preview = Path(product).with_suffix(".png").as_posix()
            if preview.casefold() not in reserved and (preview in requirements or plan.get("render_png")):
                previews[product] = preview
                reserved.add(preview.casefold())
    for name in sorted(requirements):
        if name.lower().endswith((".svg", ".png", ".jpg", ".jpeg", ".webp")) and name.casefold() not in reserved:
            figures.append({"product": product_name(name)})
            reserved.add(name.casefold())
    for spec in figures:
        src, out = spec.get("source"), product_name(spec["product"])
        if out.casefold() in seen:
            raise ValueError("Duplicate product name")
        seen.add(out.casefold())
        if src is not None and (not isinstance(src, str) or "\\" in src or ":" in src
                                or src.startswith("/") or ".." in src.split("/")):
            raise ValueError("Invalid relative source path")
        is_svg = out.lower().endswith(".svg")
        if "nodes" in spec:
            if src or not is_svg:
                raise ValueError("Use compose for new SVG diagrams only")
            src, route = "compose:" + out, "compose"
        elif src in ctx.sources:
            route = "source"
        else:
            field = "generated_svg" if is_svg else "generated_image"
            fill = plan.get(field, {})
            supplied = spec.get(field) or (fill.get(out) if isinstance(fill, dict) else fill)
            if not supplied:
                request(out, src, spec.get("brief"))
                continue
            src = supplied
            if not isinstance(src, str):
                raise ValueError("A backfill must refer to an existing image")
            if src in ctx.sources:
                route = "generated"
            elif (Path(src).name == src and "/" not in src and "\\" not in src
                  and not src.startswith(".") and ":" not in src
                  and not re.fullmatch(r"(?:raw|terms|styled|fit)-[0-9]+\.svg", src, re.I)
                  and src.lower().endswith((".svg", ".png", ".jpg", ".jpeg", ".webp"))
                  and (ctx.work / src).is_file() and not (ctx.work / src).is_symlink()):
                route = "work"
                ctx.pin(src)
                generated_inputs.append(src)
            else:
                request(out, src, spec.get("brief"))
                continue
        item = {"source": src, "product": out, "route": route, "spec": spec}
        if not is_svg:
            try:
                from PIL import Image
            except ImportError as exc:
                raise ValueError("Pillow is required to verify raster backfills") from exc
            path = ctx.work / src if route == "work" else ctx.source(src)
            kind = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}[Path(out).suffix.lower()]
            with Image.open(path) as picture:
                if (picture.format != kind or getattr(picture, "n_frames", 1) != 1
                        or picture.width * picture.height > 24000000):
                    raise ValueError("Unsupported raster format, frame count or dimensions")
                picture.load()
                if all(lo == hi for lo, hi in picture.convert("RGB").getextrema()):
                    raise ValueError("The supplied raster has no visible content")
                if "A" in picture.getbands() and not picture.getchannel("A").getbbox():
                    raise ValueError("The supplied raster is fully transparent")
                attachments.append(dict(item, sha256=digest(path), width=picture.width, height=picture.height))
            continue
        if not src.lower().endswith(".svg"):
            raise ValueError("SVG delivery requires editable vector artwork")
        science = {}
        root = canonical(ctx, plan, item, source_evidence=science)
        bound = scientific_snapshot(root)
        if any(science[k] != bound[k] for k in ("labels", "edges")):
            raise ValueError("Asset binding changed a scientific label or connection in " + src)
        index_identities(root, plan)
        filename = f"raw-{len(items) + 1}.svg"
        if route == "compose":
            write_svg(ctx, root, filename)
            checksum = ctx.pins[filename]
        else:
            path = ctx.work / src if route == "work" else ctx.source(src)
            atomic(ctx.work / filename, path.read_bytes())
            ctx.pin(filename)
            checksum = digest(path)
        inventory[src] = {**inspect_art(root), "sha256": checksum, "asset_counts": counts(root),
                          "science": science, "bound_node_count": bound["node_count"]}
        items.append(dict(item, file=filename))
    plan.pop("identity_priorities", None)
    if not items and not missing and not attachments:
        raise ValueError("No series figures or requested additions were identified")
    save(ctx.work / "generation_requests.json", {"requests": missing})
    ctx.pin("generation_requests.json")
    return {"plan": plan, "inventory": inventory, "items": items, "missing": missing,
            "attachments": attachments, "previews": previews, "generated_inputs": sorted(set(generated_inputs)),
            "generation_requests": missing, "resource_manifest": bool(ctx.resources.strip())}


if __name__ == "__main__":
    run_stage(1, catalog)
