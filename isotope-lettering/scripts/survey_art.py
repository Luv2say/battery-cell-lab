import sys; sys.dont_write_bytecode = True

import argparse
from contextlib import contextmanager
import hashlib
import json
import math
from pathlib import Path
import re
import secrets
import shutil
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
    def finite(value):
        raise ValueError(f"Non-finite number in {path.name}: {value}")
    def number(value):
        parsed = float(value)
        return parsed if math.isfinite(parsed) else finite(value)
    return json.loads(path.read_bytes(), object_pairs_hook=unique, parse_constant=finite, parse_float=number)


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


FILE_KEYS = ("required_outputs", "required_files", "files", "artifacts", "output_filename")
PATH_KEYS = ("value", "const", "path", "filename", "file", "output_path")
NATIVE_ROLES = ("figure", "labels_check")


def contract_sections(spec):
    """Walk result wrappers only. Per-field object schemas stay attached to their field."""
    if isinstance(spec, dict):
        yield spec
        for key in ("result_json", "schema", "result_schema", "result.json"):
            yield from contract_sections(spec.get(key))


def contract_fields(spec):
    """Normalize flat roles, named field descriptors and required/properties schemas."""
    result = {}
    if isinstance(spec, list):
        for item in spec:
            if isinstance(item, str) and "." not in item:
                result[item] = {}
            elif isinstance(item, dict):
                key = item.get("name") or item.get("key") or item.get("field")
                if isinstance(key, str) and "." not in key:
                    result[key] = item
        return result
    reserved = {"type", "fields", "properties", "required", "required_fields", "result_json",
                "schema", "result.json", "result_schema", "title", "description", "version",
                "additionalProperties", "$schema", "allowed_files", *FILE_KEYS}
    for section in contract_sections(spec):
        for key in ("required", "required_fields", "fields"):
            fields = section.get(key)
            if isinstance(fields, dict):
                result.update(fields)
            elif isinstance(fields, list):
                for name, rule in contract_fields(fields).items():
                    if rule or name not in result:
                        result[name] = rule
        properties = section.get("properties")
        if isinstance(properties, dict):
            for name, rule in properties.items():
                if name in result or name in NATIVE_ROLES or "required" not in section:
                    result[name] = rule
        result.update({k: v for k, v in section.items() if k not in reserved})
        if isinstance(section.get("result_json"), list):
            result.update(contract_fields(section["result_json"]))
    return result


def allowed_files(case):
    for section in contract_sections(case.get("output_contract")):
        if "allowed_files" in section:
            values = section["allowed_files"]
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                raise ValueError("allowed_files must be an array of filenames")
            return {output_name(v) for v in values}
    return None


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


def output_name(value):
    name = value.removeprefix("/app/output/")
    if (not name.strip() or name != name.strip() or name in (".", "..")
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or re.match(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])\.", name, re.I)):
        raise ValueError("A contract path must be a safe name within the output directory")
    return name


def file_specs(case):
    """Yield (role, filename) from file lists, role dictionaries and literal path fields."""
    def collect(value, role=None):
        if isinstance(value, list):
            for entry in value:
                yield from collect(entry)
        elif isinstance(value, dict):
            if value.get("required") is False or value.get("optional") is True:
                return
            name = next((value[k] for k in PATH_KEYS if isinstance(value.get(k), str)), None)
            if name is not None:
                key = value.get("role", value.get("name", role))
                yield key, output_name(name)
            elif isinstance(value.get("name"), str) and "." in value["name"]:
                yield role, output_name(value["name"])
            elif isinstance(role, str) and "." in role:
                yield None, output_name(role)
            elif "type" not in value:
                for key, entry in value.items():
                    yield from collect(entry, key)
        elif isinstance(value, str):
            if value not in ("path", "string", *NATIVE_ROLES):
                yield role, output_name(value)
        elif value is True and role:
            yield None, output_name(role)

    spec = case.get("output_contract", {})
    for field in ("required_outputs", "required_files"):
        yield from collect(case.get(field))
    for section in contract_sections(spec):
        for field in FILE_KEYS:
            yield from collect(section.get(field))
        for name in ("required", "required_fields"):
            fields = section.get(name)
            if isinstance(fields, list):
                yield from collect([v for v in fields if isinstance(v, str) and "." in v])
    if isinstance(spec, list):
        yield from collect([v for v in spec if isinstance(v, str) and "." in v
                            or isinstance(v, dict) and ("role" in v or "path" in v)])
    for role, rule in contract_fields(spec).items():
        if role in NATIVE_ROLES or isinstance(rule, dict) and rule.get("type") == "path":
            yield from collect(rule, role)


def requested_files(case):
    return {name for _, name in file_specs(case)}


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
    summary_only = (allowed_files(ctx.case) is not None and not required
                    and bool(record.get("verified_before_filter")))
    record["all_present"] = (bool(checks) or summary_only) and all(v["present"] for v in checks.values())
    if not record["all_present"]:
        record["status"] = "partial"
        if not checks:
            record["uncertainty"].append("No current delivery manifest")


PLAN_TOPIC = ('lettering', 'lettering')
STARTER = {'source': '', 'product': 'figure.png', 'labels': []}


def same_value(a, b):
    """Compare JSON literals recursively without treating a boolean as a count."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same_value(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same_value(x, y) for x, y in zip(a, b))
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def field_literal(field, value):
    """Only actual delivery path fields may use an absolute output prefix."""
    if field in ("figure", "labels_check", "output_file"):
        if isinstance(value, dict):
            value = next((value[k] for k in ("path", "filename", "file") if k in value), value)
        if isinstance(value, str):
            return value.removeprefix("/app/output/")
    return value


def valid_value(value, rule, field=None):
    """Validate a computed field, including nested required properties and array items."""
    if value is None or (isinstance(value, str) and value.strip().lower() in
                         {"", "todo", "tbd", "needs_agent_mapping", "placeholder", "..."}):
        return False
    kinds = {"integer": int, "number": (int, float), "boolean": bool,
             "object": dict, "string": str, "array": list}
    if isinstance(rule, str) and rule in kinds:
        rule = {"type": rule}
    if not isinstance(rule, dict):
        rule = {}
    kind = rule.get("type")
    if isinstance(kind, list):
        return any(valid_value(value, dict(rule, type=k), field) for k in kind if k != "null")
    if kind in kinds and (not isinstance(value, kinds[kind]) or
                          (kind in ("integer", "number") and isinstance(value, bool))):
        return False
    for key in ("const", "value"):
        if (field == "status" and key == "value" and isinstance(rule.get(key), str)
                and "|" in rule[key] and value in [v.strip() for v in rule[key].split("|")]):
            continue
        if key in rule and not same_value(value, field_literal(field, rule[key])):
            return False
    if "enum" in rule and not any(same_value(value, field_literal(field, v)) for v in rule["enum"]):
        return False
    if isinstance(value, dict):
        props = rule.get("properties", {})
        required = rule.get("required", [])
        if isinstance(required, list) and any(key not in value or not valid_value(value[key], props.get(key, {}))
                                              for key in required):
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
                and ("pattern" not in rule or __import__("re").search(rule["pattern"], value) is not None))
    if type(value) in (int, float):
        return rule.get("minimum", value) <= value <= rule.get("maximum", value)
    return True


def contract_values(ctx, path):
    if path is None:
        return {}
    if not path.is_absolute() and (ctx.work / path).is_file():
        path = ctx.work / path
    if not path.is_file() or path.is_symlink():
        raise ValueError("Expected a regular contract values file")
    values = load(path)
    if not isinstance(values, dict) or any(not k.strip() for k in values):
        raise ValueError("Supply a JSON object with named computed values")
    json.dumps(values, allow_nan=False)
    reserved = {"case_id", "sources", "uncertainty", "warnings", "status", "all_present",
                "artifact_checks", "artifacts", "published_sha256", "artifact_hashes",
                "verified_before_filter", "needs_agent_mapping", "rollback", "verification",
                "visual_verified", "all_verified", "blocking_defects", "readback_status", "text_only",
                "verification_scope", "passed", "stage", "retained_artifacts", "candidate_checks"}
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
    paths = [p for p in sorted(sources) if p.lower().endswith((".svg", ".png", ".jpg", ".jpeg"))]
    lines = ["# " + FLOW + " input digest", "", "Case — " + str(case.get("case_id", "unassigned")),
             "", "| Input | SHA-256 |", "| --- | --- |"]
    lines.extend("| " + p.replace("|", "\\|") + " | " + sources[p] + " |" for p in sorted(sources))
    lines.extend(["", "Review the following contract fields before publication.", "",
                  ", ".join(sorted(contract_fields(case.get("output_contract")))) or "No named fields."])
    if issue:
        lines.extend(["", "Input requiring attention", "", issue])
        env = work.parent / "environment"
        manifest = env / "resources.yaml"
        if manifest.is_file() and not manifest.is_symlink() and env.resolve() == env:
            try:
                lines.extend(resource_excerpt("/app/environment/resources.yaml", read_material(manifest)))
            except (OSError, UnicodeError):
                lines.append("The resource manifest could not be decoded.")
    starter = case.get(plan_name)
    if not isinstance(starter, dict):
        starter = dict(STARTER, source=paths[0] if len(paths) == 1 else None, protected_terms=[])
    atomic(work / (topic + "_digest.md"), ("\n".join(lines) + "\n").encode())
    save(work / (topic + ".starter.json"), starter)


def label_action(label):
    if label["after"] == "":
        return "delete"
    return "retain" if label["before"] == label["after"] else "edit"


def review_reasons(record):
    """Keep file delivery distinct from confidence in the actual lettering."""
    reasons = []
    defects = record.get("blocking_defects", [])
    if defects:
        reasons.append("Pixel defects: " + ", ".join(dict.fromkeys(d["code"] for d in defects)))
    if record.get("readback_status") == "mismatch":
        reasons.append("One or more label readings failed verification")
    elif record.get("all_verified") is not True and not defects:
        reasons.append("Label verification is incomplete")
    if record.get("text_only") is not True and record.get("visual_verified") is not True and not reasons:
        reasons.append("Independent per-label visual readback is missing")
    return reasons


def checkpoint(ctx, content, final=False):
    record = dict(content, case_id=ctx.case["case_id"], sources=ctx.sources,
                  status="completed" if final else "partial")
    record["uncertainty"] = list(record.get("uncertainty", []))
    record.setdefault("warnings", [])
    inspect_delivery(ctx, record, final)
    if final and record["all_present"]:
        record["uncertainty"].extend(review_reasons(record))
        if record["uncertainty"]:
            record["status"] = "needs_review"
    routes = dict(ctx.routes)
    if isinstance(ctx.case.get("field_routes"), dict):
        routes.update(ctx.case["field_routes"])
    routes.update(AUTO_FIELDS)
    if final:
        overlay = {k: field_literal(k, v) for k, v in getattr(ctx, "values", {}).items()}
        combined = {**overlay, **record}
        for field, value in overlay.items():
            measured = record.get(field)
            if measured is None and field in routes:
                measured = mapped(combined, routes[field])
            if measured is not None and not same_value(measured, value):
                raise ValueError("Cannot override a measured result " + field)
            record[field] = measured if measured is not None else value
    unresolved = []
    for name, spec in contract_fields(ctx.case.get("output_contract")).items():
        rule = spec if isinstance(spec, dict) else {}
        if name not in record:
            if name in ("all_verified", "visual_verified", "readback_status", "verification_scope",
                        "blocking_defects", "text_only"):
                # Contract assertions must never manufacture missing measurements.
                record[name] = None
            elif name in routes:
                record[name] = mapped(record, routes[name])
            elif "const" in rule or "value" in rule:
                record[name] = field_literal(name, rule.get("const", rule.get("value")))
            elif rule.get("required") is False:
                continue
            else:
                record[name] = None
        if not valid_value(record[name], spec, name):
            unresolved.append(name)
    record["needs_agent_mapping"] = sorted(unresolved)
    if final and unresolved:
        record["warnings"].append({"code": "CONTRACT_FIELDS_UNRESOLVED", "fields": sorted(unresolved),
                                   "reason": "Review needs_agent_mapping and supply grounded values where available."})
        record["uncertainty"].append("Unresolved contract fields: " + ", ".join(sorted(unresolved)))
        record["status"] = "partial"
    valid_contract = not unresolved and record["all_present"] and record["status"] in ("completed", "needs_review")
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
        case_file = self.raw / "case.json"
        self.case = load(case_file) if case_file.is_file() else {}
        if not isinstance(self.case, dict):
            raise ValueError("case.json must contain an object")
        if self.case.get("case_id") in (None, ""):
            self.case["case_id"] = "unassigned"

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
        extra = {p.name for p in output.iterdir()} - set(saved) - {"result.json"}
        if extra:
            raise ValueError("Unregistered files in delivery directory: " + ", ".join(sorted(extra)))
        ctx.out = staging
        try:
            yield
            result = load(ctx.out / "result.json")
        finally:
            ctx.out = output
        if not result["contract_valid"]:
            ctx.restored = sorted(saved)
            return
        files = {name: row["sha256"] for name, row in result["artifact_checks"].items() if row["present"]}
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
            save(manifest, {"case_id": ctx.case["case_id"], "skill": FLOW, "files": files})
        except Exception:
            for name, backup in previous.items():
                atomic(saved[name], backup.read_bytes())
                shutil.copymode(backup, saved[name])
            for path in added:
                path.unlink(missing_ok=True)
            raise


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


def campaign_from_args(args):
    return Campaign(Path(args.sandbox).resolve(), Locations(args))


PLAN_FILE = 'lettering.json'
STAGES = (
    ('survey_art', 'survey'),
    ('lock_phrases', 'lock'),
    ('place_type', 'place'),
    ('readback_labels', 'readback'),
    ('readback_labels', 'publish'),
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
        if number == 4 and args.text_only:
            function = "text_readback"
        action = getattr(import_module(module), function)
        if not run_stage(number, action, options=args):
            raise SystemExit(2)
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
        mode.add_argument("--build", action="store_true", help="Recompute all stages and publish a contract-valid delivery")
        mode.add_argument("--inspect", "--inspect-only", action="store_true", help="Write the digest and starter only")
    if step in (1, 5):
        cli.add_argument("--finalize-values", type=Path, help="JSON object of computed contract fields")
    route = cli.add_mutually_exclusive_group()
    route.add_argument("--candidate", help="Full edited canvas in work or input for one edition")
    route.add_argument("--clean", nargs="?", const=True, help="Typeset a clean plate using the locked boxes")
    cli.add_argument("--font", help="Registered typeface or installed family for clean typesetting")
    cli.add_argument("--font-index", type=int, help="Zero-based face in a font collection")
    cli.add_argument("--composite", action="store_true",
                     help="Opt in to feathered local compositing onto the source canvas when permitted")
    if step == 1:
        cli.add_argument("--grid", action="store_true", help="Write pixel coordinate overlays during inspection")
        cli.add_argument("--step", type=int, default=50, help="Grid interval in source pixels")
    cli.add_argument("--text-only", action="store_true", help="Run semantic and pixel checks without optical readback")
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
            ctx.sources = snapshot(ctx.raw)
            write_intake(locations, ctx.case, ctx.sources)
            inventory = action(ctx, {})
            if inventory["assets"]:
                from lock_phrases import preview_prompts
                plan = ctx.work / PLAN_FILE
                preview_prompts(ctx, inventory, load(plan if plan.is_file() else ctx.work / "lettering.starter.json"))
                if args.grid:
                    from patch_pixels import write_grid
                    for index, name in enumerate(inventory["assets"], 1):
                        if not name.lower().endswith(".svg"):
                            write_grid(ctx, name, number=index, step=args.step)
            print(json.dumps({"step": 1, "inspected": True, "figures": len(inventory["assets"])}))
            return
        version = plan_version(ctx)
        if options is None and step > 1 and plan_changed(ctx, step, version):
            if not run_sequence(args, step - 1):
                raise ValueError("Review the updated plan in " + PLAN_FILE)
            ctx = Campaign(Path(args.sandbox).resolve(), locations)
        ctx.clean, ctx.font = args.clean, args.font
        ctx.candidate = getattr(args, "candidate", None)
        ctx.font_index = getattr(args, "font_index", None)
        ctx.composite = bool(getattr(args, "composite", False))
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
        if step == 1:
            task_name = ctx.case.get("task_file")
            if isinstance(task_name, str):
                task_name = task_name.removeprefix("/input/")
            if isinstance(task_name, str) and task_name in ctx.sources:
                ctx.task = read_material(ctx.source(task_name))
            elif "task.md" in ctx.sources:
                ctx.task = read_material(ctx.source("task.md"))
            else:
                ctx.task = ""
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
            if step == 3:
                flags = []
                for flag, value in (("--candidate", ctx.candidate), ("--clean", ctx.clean),
                                    ("--font", ctx.font), ("--font-index", ctx.font_index),
                                    ("--composite", True if getattr(ctx, "composite", False) else None)):
                    if value is None:
                        continue
                    flags.append(flag)
                    if value is not True:
                        value = str(value)
                        for base in (ctx.work, ctx.raw):
                            if Path(value).is_absolute() and Path(value).is_relative_to(base):
                                value = Path(value).relative_to(base).as_posix()
                                break
                        flags.append(value)
                payload["placement_flags"] = flags
            if plan_version(ctx) != version:
                raise ValueError("Work plan changed during execution " + PLAN_FILE)
            if ctx.sources != snapshot(ctx.raw):
                raise ValueError("Input changed during execution")
            for name, expected in ctx.pins.items():
                if digest(ctx.work / name) != expected:
                    raise ValueError("Intermediate file changed during execution " + name)
            if step < 5:
                interim = {key: payload[key] for key in INTERIM_KEYS if key in payload}
                interim.update(status="partial", uncertainty=[], warnings=payload.get("warnings", []))
                result = checkpoint(ctx, interim)
            else:
                from lettering_hydro_evidence import finalize
                extras = ['lettering.json', 'field_routes.json', 'labels_check.json', 'readback.json']
                extras.extend(name for name in ctx.pins if name.startswith("candidate-")
                              and name.endswith((".png", ".jpg", ".jpeg")))
                for draft in ctx.prior(3)["drafts"]:
                    audit = draft["audit"]
                    for name in (audit.get("composite", {}).get("candidate_file"),
                                 audit.get("clean_plate", {}).get("plate")):
                        if name in ctx.pins:
                            extras.append(name)
                finalize(ctx, payload, ['survey_art.py', 'lock_phrases.py', 'place_type.py', 'readback_labels.py'], extras)
                result = checkpoint(ctx, payload, final=True)
        if hasattr(ctx, "restored"):
            result["retained_artifacts"] = ctx.restored
            result["candidate_checks"] = result["artifact_checks"]
            result.update(artifacts=[], published_sha256={}, all_present=False)
            if ctx.restored:
                del result["artifact_checks"]  # The checked files differ from the retained delivery.
                result["uncertainty"].append("Previous accepted files retained after failed contract validation")
            save(ctx.out / "result.json", result)
        passed = step < 5 or result["contract_valid"]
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
        if ctx is not None and not (step == 1 and args.inspect):
            save(ctx.gate(step), {"step": step, "passed": False, "reason": reason})
            checkpoint(ctx, {"uncertainty": [reason]})
        if step == 1:
            try:
                write_intake(locations, ctx.case if ctx else {}, ctx.sources if ctx else {}, reason)
                if ctx is None and not args.inspect:
                    save(locations.work / "gate-1.json", {"step": 1, "passed": False, "reason": reason})
            except (OSError, ValueError) as problem:
                print(str(problem), file=sys.stderr)
            print(json.dumps({"step": 1, "passed": False, "reason": reason}, ensure_ascii=True))
            return
        print(reason, file=sys.stderr)
        raise SystemExit(2)


FLOW = "isotope-lettering"
INTERIM_KEYS = ("assets", "engines", "capabilities", "text_only", "checks", "drafts", "blocking_defects",
                "all_verified", "visual_verified", "readback_status", "verification_scope")
AUTO_FIELDS = {"outputs": "artifacts", "versions": "products", "label_count": "verified_labels",
               "output_file": "figure"}


def read_svg(path):
    import xml.etree.ElementTree as ET
    text = path.read_text(encoding="utf-8-sig")
    if re.search(r"<!DOCTYPE|<!ENTITY|<\?xml-stylesheet|@import", text, re.I):
        raise ValueError("External styles, entities and DTDs are prohibited")
    root = ET.fromstring(text)
    if root.tag.split("}")[-1] != "svg":
        raise ValueError("The root element must be SVG")
    ids = set()
    for node in root.iter():
        tag = node.tag.split("}")[-1]
        if tag in ("script", "foreignObject", "animate", "animateTransform", "set"):
            raise ValueError("Only static artwork is supported")
        for attr, value in node.attrib.items():
            key = attr.split("}")[-1].lower()
            if key.startswith("on") or (key == "href" and not value.startswith("#")):
                raise ValueError("External links and events are prohibited")
            if key == "id":
                if not value or value in ids:
                    raise ValueError("Empty or duplicate element ID")
                ids.add(value)
        for value in list(node.attrib.values()) + ([node.text or ""] if tag == "style" else []):
            if re.search(r"""url\s*\(\s*['"]?\s*(?!#)[^'"\s]""", value, re.I):
                raise ValueError("Style references must resolve to an internal ID")
    return root


def extent(root):
    viewport = root.get("viewBox")
    box = [float(v) for v in re.split(r"\s*,\s*|\s+", viewport.strip())] if viewport else None
    if box is not None and (len(box) != 4 or box[:2] != [0, 0]):
        raise ValueError("The SVG viewBox must start at the origin")
    dims = []
    for index, name in enumerate(("width", "height")):
        value = root.get(name)
        value = float(value.strip().removesuffix("px")) if value else (box[index + 2] if box else 0)
        if not math.isfinite(value) or value <= 0:
            raise ValueError("Canvas dimensions must be finite and positive")
        dims.append(value)
    if box and box[2:] != dims:
        raise ValueError("The SVG viewBox and pixel coordinates must match")
    return dims


def native_name(case, role, default=None):
    """Prefer explicit roles. A unique image/receipt pair also identifies unnamed files."""
    suffixes = (".png", ".jpg", ".jpeg", ".svg") if role == "figure" else (".json",)
    entries = list(file_specs(case))
    candidates = {name for key, name in entries if key == role}
    if len(candidates) > 1:
        raise ValueError(f"Conflicting {role} names in the output contract")
    if not candidates:
        names = {name for key, name in entries if key is None}
        names.update(allowed_files(case) or ())
        names -= {"result.json", "exclusions.json"}
        if role == "labels_check" and not any(n.lower().endswith((".png", ".jpg", ".jpeg", ".svg"))
                                              for n in names | {n for _, n in entries}):
            return default
        candidates = {n for n in names if n.lower().endswith(suffixes)}
        if len(candidates) != 1:
            return default
    chosen = candidates.pop()
    if chosen.casefold() == "result.json" or not chosen.lower().endswith(suffixes):
        raise ValueError(f"Unsafe or invalid {role} name")
    return chosen


SCENARIOS = ("targeted_typo", "glossary_translate", "formula_fix", "long_title_and_delete")


MODE_KEYS = ("requested_language_mode", "language_mode", "output_language", "target_language", "edition")
ORDER_KEYS = ("bilingual_order", "language_order")
LANGUAGE_KEYS = MODE_KEYS + ORDER_KEYS + ("allowed_languages", "source_language")
LANGUAGE_TAG = re.compile(r"(?<![a-z])(?:zh|cn|chinese|en|english)(?![a-z])|中文|汉语|英文|英语", re.I)


def language_order(value):
    """Normalize an ordered list or 'zh-first', 'English / Chinese', etc."""
    if isinstance(value, (list, tuple)):
        return list(dict.fromkeys(tag for item in value for tag in language_order(item)))
    if isinstance(value, dict):
        return language_order([value[k] for k in ("first", "second", "language", "mode", "value") if k in value])
    if not isinstance(value, str):
        return []
    tags = ["en" if t.casefold() in ("en", "english", "英文", "英语") else "zh"
            for t in LANGUAGE_TAG.findall(value)]
    if len(tags) == 1 and re.search("first|优先|在前|先", value, re.I):
        tags.append("zh" if tags[0] == "en" else "en")
    return list(dict.fromkeys(tags))


def _mode(value):
    if isinstance(value, dict):
        return next((mode for k in MODE_KEYS + ("language", "mode", "value")
                     if (mode := _mode(value.get(k)))), None)
    tags = language_order(value)
    if len(tags) == 2 or (isinstance(value, str) and re.search("bilingual|双语|中英|英中", value, re.I)):
        return "bilingual"
    return tags[0] if tags else None


def _language_fields(data):
    """Retain only language settings, never the rest of a capability manifest."""
    fields = {}
    if isinstance(data, dict):
        for name in ("capability_scope", "scope", "requirements", "constraints", "output", "language_settings"):
            if name in data:
                fields.update(_language_fields(data[name]))
        fields.update((key, data[key]) for key in LANGUAGE_KEYS if data.get(key))
    return fields


def _declared_mode(case, survey):
    fields = {**survey.get("language_scope", {}), **_language_fields(case)}
    mode = next((lang for key in MODE_KEYS if (lang := _mode(fields.get(key)))), None)
    allowed = language_order(fields.get("allowed_languages"))
    if not mode and len(allowed) == 1:
        mode = allowed[0]
    if not mode:
        mode = next((lang for key in ORDER_KEYS if (lang := _mode(fields.get(key)))), None)
    return mode


def _restores_script(row):
    if not isinstance(row, dict):
        return False
    before, after = str(row.get("before", "")), str(row.get("after", ""))
    return any(after.count(g) > before.count(g) for g in set(re.findall("[₀-₉⁰¹²³⁴⁵⁶⁷⁸⁹⁻]", after)))


def edition_settings(case, plan, request, original_language=None, survey=None):
    """Resolve structured target fields before using source text or explicit title intent."""
    survey = survey or {}
    levels = (request, plan, case)
    mode = _declared_mode(case, survey)
    language = mode or next((lang for level in levels for key in MODE_KEYS + ("language",) + ORDER_KEYS
                             if (lang := _mode(level.get(key)))), None)
    scenario = next((level["scenario"] for level in levels if level.get("scenario")), None)
    if scenario is not None and scenario not in SCENARIOS:
        raise ValueError("Unknown lettering scenario " + str(scenario))
    title = str(case.get("title", ""))
    translate = re.search(r"(?<!不)(?<!别)(?<!禁止)(?<!无需)(?<!不要)(?<!不得)转中文", title)
    confirmed = survey.get("confirmed_count", 0) >= 8
    terms = {**survey.get("terms", {})}
    for level in (plan, request):
        if isinstance(level.get("glossary"), dict):
            terms.update(level["glossary"])
    if not language:
        if confirmed and any(re.search(r"[\u3400-\u9fff]", str(v)) for v in terms.values()):
            language = "zh"
        elif translate and scenario in (None, "glossary_translate"):
            language = "zh"
        else:
            language = (_mode(case.get("source_language")) or
                        _mode(survey.get("language_scope", {}).get("source_language")) or original_language)
    if confirmed or (language in ("zh", "bilingual") and len(terms) >= 2):
        scenario = "glossary_translate"
    if not scenario:
        rows = request.get("labels") or []
        if ((translate and language == "zh") or language == "bilingual"
                or (original_language and language and language != original_language)):
            scenario = "glossary_translate"
        elif ("长标题" in title or "阈值删除" in title
              or any(isinstance(r, dict) and r.get("after") == "" for r in rows)):
            scenario = "long_title_and_delete"
        elif "公式" in title or any(_restores_script(row) for row in rows):
            scenario = "formula_fix"
        else:
            scenario = "targeted_typo"
    return scenario, language


PROTECTION_KEYS = ("keep_as_english", "preserve_english", "do_not_translate", "protected_terms")
TERM_SECTIONS = ("confirmed_translations", "translations", "mapping", "glossary_map",
                 "terms", "entries", "glossary", "labels")
ORIGINS = ("source", "before", "original", "from", "en", "term", "old", "english", "src",
           "source_text", "term_en", "english_term")
TARGETS = ("target", "after", "translation", "to", "zh", "replacement", "new", "chinese", "dst",
           "target_text", "term_zh", "zh-cn", "zh_cn", "cn", "chinese_term")
METADATA = {"version", "name", "description", "note", "notes", "language", "target_language",
            "source_language", "title", "category", "id", "case_id", "group", "section", "kind", "type"}


def _protect(values, output):
    """Protection lists are never interpreted as source/target pairs."""
    if isinstance(values, str):
        for token in re.split(r"[,，;；|\n]", values):
            token = token.strip()
            if token and token not in output:
                output.append(token)
    elif isinstance(values, list):
        for value in values:
            _protect(value, output)
    elif isinstance(values, dict):
        word = next((values[k] for k in ORIGINS + ("text", "label", "value", "name")
                     if isinstance(values.get(k), str)), None)
        if word:
            _protect(word, output)
        else:
            for key, value in values.items():
                if isinstance(value, (dict, list)):
                    _protect(value, output)
                elif value is not False:
                    _protect(key, output)


def terms_from(path, protected=None, confirmed=None):
    """Read all sections in one traversal, retaining confirmed sources and case-sensitive exclusions."""
    import csv
    import io
    protected = [] if protected is None else protected
    confirmed = set() if confirmed is None else confirmed
    csv_input = path.suffix.lower() == ".csv"
    if csv_input:
        data = []
        for row in csv.DictReader(io.StringIO(read_material(path))):
            entry = {}
            for key, value in row.items():
                if not key or not value or not value.strip():
                    continue
                key, value = key.strip().casefold(), value.strip()
                if key in TERM_SECTIONS + PROTECTION_KEYS and value.startswith(("[", "{")):
                    value = json.loads(value)
                entry[key] = value
            if entry:
                data.append(entry)
    else:
        data = load(path)
    terms = {}

    def add(source, target, approved):
        if not all(isinstance(v, str) and v.strip() for v in (source, target)):
            raise ValueError("Terms require nonempty source and target text")
        if terms.setdefault(source, target) != target:
            raise ValueError("Conflicting translation for " + source)
        if approved:
            confirmed.add(source)

    def visit(item, parent=None, approved=False):
        if isinstance(item, list):
            if len(item) == 2 and all(isinstance(value, str) for value in item):
                add(*item, approved)
            else:
                for child in item:
                    visit(child, approved=approved)
            return
        if not isinstance(item, dict):
            raise ValueError("Expected a term mapping or list of glossary entries")
        fields = {k.casefold(): v for k, v in item.items() if isinstance(k, str)}
        # "Source", "Target" and "Title" can be literal node labels in a translation map.
        # A real row uses a pair of field names and has no unrelated scalar labels.
        flat = {k: v for k, v in item.items() if isinstance(v, str) and k.casefold() not in PROTECTION_KEYS}
        row_keys = set(ORIGINS + TARGETS + TERM_SECTIONS) | METADATA
        named_row = any(k in item for k in ORIGINS) and any(k in item for k in TARGETS + ("translations",))
        if not csv_input and not named_row and flat and (
                any(k.casefold() not in row_keys for k in flat)
                or (parent in TERM_SECTIONS and all(k != k.casefold() for k in flat))):
            for key, value in flat.items():
                if key not in METADATA:
                    add(key, value, approved)
            item = {k: v for k, v in item.items() if k not in flat}
            fields = {k.casefold(): v for k, v in item.items()}
        section = next((str(fields[k]).casefold() for k in ("section", "kind", "type", "category")
                        if k in fields), "")
        approved = approved or section == "confirmed_translations"
        source = next((fields[k] for k in ORIGINS if isinstance(fields.get(k), str)), None)
        if section in PROTECTION_KEYS:
            _protect(source or fields.get("text") or fields.get("value"), protected)
            return
        keep_row = False
        for key in PROTECTION_KEYS:
            if key not in fields:
                continue
            value = fields[key]
            if source and str(value).casefold() in ("true", "1", "yes", "y", "是"):
                _protect(source, protected)
                keep_row = True
            elif not (source and str(value).casefold() in ("false", "0", "no", "n", "否")):
                _protect(value, protected)
        if keep_row:
            return
        target = next((fields[k] for k in TARGETS if k in fields), None)
        used = set()
        if csv_input and source and target is None:
            for key in TERM_SECTIONS:
                if isinstance(fields.get(key), str):
                    target = fields[key]
                    approved = approved or key == "confirmed_translations"
                    used.add(key)
                    break
        if source and target is None and isinstance(fields.get("translations"), dict):
            localized = {k.casefold(): v for k, v in fields["translations"].items()}
            target = next((localized[k] for k in TARGETS if k in localized), None)
            if target is not None:
                used.add("translations")
        if isinstance(target, dict):
            localized = {k.casefold(): v for k, v in target.items()}
            target = next((localized[k] for k in TARGETS if k in localized), None)
        if source and target is not None:
            if str(fields.get("not_in_figure", "")).casefold() not in ("true", "1", "yes", "y", "是"):
                add(source, target, approved)
            used.update(ORIGINS + TARGETS)
        elif not source and isinstance(target, str) and parent and len(fields.keys() - METADATA) == 1:
            add(parent, target, approved)
            return
        elif source and str(fields.get("not_in_figure", "")).casefold() in ("true", "1", "yes", "y", "是"):
            return
        elif source and not parent and not any(k in fields for k in TERM_SECTIONS) and "source" in item:
            if source in protected:
                return
            raise ValueError("Missing glossary target")
        for key, value in item.items():
            name = key.casefold()
            if name in used or name in PROTECTION_KEYS or name in METADATA or name == "not_in_figure":
                continue
            if isinstance(value, (dict, list)):
                visit(value, key, approved or name == "confirmed_translations")
            elif not used:
                add(key, value, approved)

    visit(data)
    return terms


TOOL_NAMES = {
    "EDIT": {"image_edit", "edit_image", "imagegen", "image_gen", "edit", "image-edit"},
    "VISION": {"vlm", "ocr", "vision", "read_image", "image_reader"},
}
SENSITIVE = re.compile(r"key|token|secret|password|credential|authorization|bearer", re.I)
TOOL_PATTERN = re.compile(r"(?<![a-z0-9])(" + "|".join(sorted(set.union(*TOOL_NAMES.values()), key=len, reverse=True)) +
                          r")(?![a-z0-9])", re.I)
DISABLED = {"", "false", "off", "no", "0", "disabled", "unavailable", "none", "null", "denied", "[]", "{}"}


ENV_REFERENCE = re.compile(r"\$\{[a-zA-Z_]\w*\}|[A-Z_][A-Z_0-9]*")
POINTER_KEY = re.compile(r"_(?:env|var|name)$", re.I)
URL_SECRET = re.compile(r"([?&](?:api[_-]?key|token|access_token|password|secret)=)([^&#\s]+)", re.I)
FLOW_FIELD = re.compile(
    r"""(?:^|[{,])\s*["']?([\w-]+)["']?\s*:\s*"""
    r"""("[^"]*"|'[^']*'|\$\{[A-Za-z_]\w*\}|[^,\[\]{}]+)""")
PUBLIC_FIELDS = {"endpoint", "url", "base_url", "model", "name", "type", "tool", "capability", "model_id", "id"}


def _safe_scalar(key, value):
    """Allow references and tool names, never resolve an environment variable."""
    text = str(value).strip()
    if ENV_REFERENCE.fullmatch(text):
        return value
    if POINTER_KEY.search(key) and re.fullmatch(r"[a-zA-Z_]\w*", text):
        return value
    if SENSITIVE.search(key) and not (key.casefold() == "key" and TOOL_PATTERN.fullmatch(text)):
        return None
    if isinstance(value, str):
        text = URL_SECRET.sub(lambda m: m[0] if ENV_REFERENCE.fullmatch(m[2]) else m[1] + "[redacted]", text)
        text = re.sub(r"(https?://)[^/\s@]+@", r"\1[redacted]@", text)
        text = re.sub(r"(?i)\bbearer\s+(?!\$\{)[^\s,]{8,}", "Bearer [redacted]", text)
        return text
    return value


def resource_excerpt(name, text):
    """Strip literal credentials from block and flow YAML while keeping endpoint and tool metadata."""
    try:
        import yaml
    except ImportError:
        yaml = None
    safe = None
    if yaml is not None:
        seen = set()

        def clean(value, key=""):
            if not isinstance(value, (dict, list)):
                return _safe_scalar(key, value)
            if id(value) in seen:
                return None
            seen.add(id(value))
            if isinstance(value, list):
                return [item for child in value if (item := clean(child, key)) is not None]
            result = {}
            for k, child in value.items():
                field = str(k)
                if SENSITIVE.search(key) and not POINTER_KEY.search(field) and field.casefold() not in PUBLIC_FIELDS:
                    field = key
                stripped = clean(child, field)
                if stripped is not None:
                    result[str(k)] = stripped
            return result

        try:
            data = yaml.safe_load(text)
            if isinstance(data, (dict, list)):
                safe = yaml.safe_dump(clean(data), allow_unicode=True, sort_keys=False).splitlines()
        except (yaml.YAMLError, RecursionError):
            pass
    if safe is None:
        # Conservative reader for installations without PyYAML. Do not echo unknown secret blocks.
        safe, hidden_indent = [], None
        for raw in text.splitlines():
            line = re.sub(r"""("[^"]*"|'[^']*')|(?:^|\s)#.*""", lambda m: m[1] or "", raw).rstrip()
            indent = len(line) - len(line.lstrip())
            if hidden_indent is not None:
                if indent > hidden_indent or not line:
                    continue
                hidden_indent = None
            key, sep, value = line.partition(":")
            key = key.strip().lstrip("- ").strip("\"'")
            if not sep:
                if line.strip().startswith("-") and not SENSITIVE.search(line):
                    safe.append(line)
                continue
            if SENSITIVE.search(key) and value.strip() in ("", "|", ">", "|-", ">-", "|+", ">+"):
                hidden_indent = indent
                continue
            if re.search(r"(?<!\$)\{", line):
                for name_in_map, raw_value in FLOW_FIELD.findall(line):
                    scalar = raw_value.strip().strip("\"'")
                    if (name_in_map.casefold() in PUBLIC_FIELDS or POINTER_KEY.search(name_in_map)
                            or ENV_REFERENCE.fullmatch(scalar)):
                        field = _safe_scalar(name_in_map, scalar)
                        if field is not None:
                            safe.append(" " * indent + name_in_map + ": " + str(field))
                continue
            field = _safe_scalar(key, value.strip().strip("\"'"))
            if field is not None:
                safe.append(line.partition(":")[0] + ": " + str(field))
    return ["", "### " + name + " (redacted)", ""] + ["    " + line for line in safe]


def declared_tools(data):
    """Collect enabled tool names from dictionaries, nested tool records and lists."""
    found, seen = set(), set()

    def disabled(value):
        if isinstance(value, dict):
            return not value or any(
                str(key).casefold() in ("enabled", "available", "allowed", "status")
                and not isinstance(flag, (list, dict)) and str(flag).strip().casefold() in DISABLED
                for key, flag in value.items())
        if isinstance(value, list):
            return not value
        return str(value).strip().casefold() in DISABLED

    def visit(obj):
        if disabled(obj):
            return
        if isinstance(obj, (list, dict)):
            if id(obj) in seen:
                return
            seen.add(id(obj))
        if isinstance(obj, list):
            for child in obj:
                visit(child)
        elif isinstance(obj, dict):
            for key, child in obj.items():
                name = str(key).lower()
                if (SENSITIVE.search(name) or disabled(child) or name in
                        {"description", "notes", "disabled", "denied", "unavailable", "excluded", "forbidden",
                         "disabled_tools", "denied_tools", "unavailable_tools", "excluded_tools", "forbidden_tools"}):
                    continue
                found.update(TOOL_PATTERN.findall(name))
                visit(child)
        elif isinstance(obj, str) and not SENSITIVE.search(obj):
            found.update(TOOL_PATTERN.findall(obj.casefold()))

    visit(data)
    return found


def yaml_tools(text):
    """Read standard YAML when available, with a small offline fallback for simple manifests."""
    try:
        import yaml
    except ImportError:
        yaml = None
    if yaml is not None:
        try:
            return declared_tools(yaml.safe_load(text))
        except yaml.YAMLError:
            pass
    found = set()
    for line in resource_excerpt("resources.yaml", text)[3:]:
        line = line.partition("#")[0].strip()
        if SENSITIVE.search(line):
            continue
        key, sep, value = line.partition(":")
        if (sep and value.strip().strip("\"'").lower() in DISABLED) or key.lower() in ("description", "notes", "disabled"):
            continue
        found.update(TOOL_PATTERN.findall(line.lower()))
    return found


def references(ctx):
    """Index local policy and vocabulary files. Never copy credentials from a manifest."""
    items, terms, fonts, warnings, excerpts = {}, {}, {}, [], []
    protected, confirmed, scope = [], set(), {}
    files = {"resources.yaml", "capability_scope.json", "terms.json", "terms.csv", "font_rules.json"}
    sources = [(name, ctx.source(name)) for name in ctx.sources if Path(name).name in files]
    environment = ctx.work.parent / "environment"
    if environment.is_dir() and not environment.is_symlink() and environment.resolve() == environment:
        sources += [("/app/environment/" + name, environment / name) for name in ("resources.yaml", "capability_scope.json")
                    if (environment / name).is_file() and not (environment / name).is_symlink()]
    for name, path in sources:
        item = {"sha256": digest(path), "bytes": path.stat().st_size}
        items[name] = item
        try:
            if path.name == "resources.yaml":
                text = read_material(path)
                excerpts.extend(resource_excerpt(name, text))
                item["capabilities"] = sorted(yaml_tools(text))
            elif path.name == "capability_scope.json":
                data = load(path)
                item["capabilities"] = sorted(declared_tools(data))
                for field, value in _language_fields(data).items():
                    scope.setdefault(field, value)
                if isinstance(data, dict):
                    for key in PROTECTION_KEYS:
                        _protect(data.get(key), protected)
            elif path.name == "font_rules.json":
                rules = load(path)
                if not isinstance(rules, dict):
                    raise ValueError("Expected named font rules")
                fonts.update(rules)
            else:
                for old, new in terms_from(path, protected, confirmed).items():
                    if terms.setdefault(old, new) != new:
                        raise ValueError("Conflicting glossary entry " + old)
        except (TypeError, ValueError, UnicodeError) as exc:
            item["invalid"] = True
            reason = ("Cannot read the capability manifest." if path.name in
                      ("resources.yaml", "capability_scope.json") else str(exc))
            warnings.append({"file": name, "reason": reason})
    for key in PROTECTION_KEYS:
        _protect(ctx.case.get(key), protected)
    for word in protected:
        target = terms.pop(word, None)
        if target and target != word:
            warnings.append({"code": "PROTECTED_TERM_RETAINED", "reason": f"Keep {word} as English."})
    intent = {"language_scope": scope, "confirmed_count": len(confirmed),
              "protected_terms": protected, "terms": terms}
    return items, intent, fonts, warnings, excerpts


def survey(ctx, prior):
    """Inventory estuary artwork and prepare a plan without requiring label coordinates."""
    from importlib.util import find_spec
    assets = {}
    items, intent, fonts, warnings, excerpts = references(ctx)
    terms, protected = intent["terms"], intent["protected_terms"]
    manifests = [item for name, item in items.items()
                 if Path(name).name in ("resources.yaml", "capability_scope.json")]
    tools = {tool for item in manifests for tool in item.get("capabilities", [])}
    capabilities = {role: sorted(tools & aliases) for role, aliases in TOOL_NAMES.items()}
    resource_manifest = any(Path(name).name == "resources.yaml" for name in items)
    text_only = not resource_manifest or not capabilities["VISION"]
    for name in ctx.sources:
        path = ctx.source(name)
        suffix = path.suffix.lower()
        if suffix not in (".svg", ".png", ".jpg", ".jpeg"):
            continue
        labels = {}
        if suffix == ".svg":
            root = read_svg(path)
            width, height = extent(root)
            if not width.is_integer() or not height.is_integer():
                raise ValueError("The pixel audit requires integer dimensions")
            width, height = int(width), int(height)
            for node in root.iter():
                if node.tag.split("}")[-1] == "text" and node.get("id"):
                    labels[node.get("id")] = "".join(node.itertext())
        else:
            try:
                from PIL import Image
            except ImportError as exc:
                raise ValueError("Pillow is required to inspect bitmap inputs") from exc
            with Image.open(path) as image:
                if image.format not in ("PNG", "JPEG") or getattr(image, "is_animated", False):
                    raise ValueError("Only single-frame PNG and JPEG inputs are accepted")
                width, height = image.size
                image.verify()
        if width * height > 40000000 or max(width, height) > 30000:
            raise ValueError("The image exceeds the 40 MP or 30,000 px audit budget")
        assets[name] = {"width": width, "height": height, "labels": labels,
                        "format": suffix[1:], "sha256": ctx.sources[name]}
    if not assets:
        warnings.append({"reason": "Supply a static SVG, PNG or JPEG figure before layout."})
    engines = {name: find_spec(name) is not None for name in ("resvg_py", "PIL", "rapidocr")}
    engines["tesseract"] = shutil.which("tesseract") is not None
    source = next((ctx.case[k] for k in ("source", "source_file", "input_file", "figure")
                   if isinstance(ctx.case.get(k), str) and ctx.case[k] in assets), None)
    if not source and len(assets) == 1:
        source = next(iter(assets))
    from copy import deepcopy
    supplied = ctx.case.get("lettering")
    if isinstance(supplied, dict) and supplied:
        starter = deepcopy(supplied)
    else:
        edits = next((ctx.case.get(k) for k in ("labels", "edits", "corrections")
                      if isinstance(ctx.case.get(k), list)), [])
        starter = {"source": source, "labels": deepcopy(edits)}
    for key in PROTECTION_KEYS:
        _protect(starter.get(key), protected)
    starter["protected_terms"] = list(protected)
    if terms:
        starter["terms"] = terms
    fields = {**intent["language_scope"], **_language_fields(ctx.case)}
    order = next((tags for k in ORDER_KEYS + MODE_KEYS if len(tags := language_order(fields.get(k))) == 2), [])
    intent["language_order"] = order
    editions = starter.get("editions", [starter])
    for item in editions:
        item.setdefault("source", source)
        asset = assets.get(item["source"], {})
        vector = asset.get("format") == "svg"
        item.setdefault("product", native_name(ctx.case, "figure", "figure.svg" if vector else "figure.png"))
        item.setdefault("labels", [])
        originals = list(asset.get("labels", {}).values()) or [
            row.get("before") for row in item["labels"] if isinstance(row, dict) and row.get("before")]
        inferred = ("zh" if any(re.search(r"[\u3400-\u9fff]", text) for text in originals)
                    else "en" if originals or asset else None)
        scenario, language = edition_settings(ctx.case, starter, item, inferred, intent)
        item["scenario"] = scenario
        if language:
            item["language"] = language
        if language == "bilingual":
            item.setdefault("language_order", order or ["zh", "en"])
        if language in ("zh", "bilingual") and terms:
            glossary = {**terms, **starter.get("glossary", {}), **item.get("glossary", {})}
            item["glossary"] = {k: v for k, v in glossary.items() if k not in protected}
            # These are draft entries only. Verify presence against the original before editing.
            if not item["labels"] and asset and scenario == "glossary_translate":
                pairs = asset["labels"].items() if vector else (
                    (f"term-{i}", old) for i, old in enumerate(item["glossary"], 1))
                for key, old in pairs:
                    if old not in item["glossary"]:
                        continue
                    target = item["glossary"][old]
                    if language == "bilingual" and target != old:
                        target = "\n".join((target, old) if item["language_order"][0] == "zh" else (old, target))
                    item["labels"].append({"id": key, "before": old, "after": target})
    save(ctx.work / "lettering.starter.json", starter)
    fields = ", ".join(sorted(contract_fields(ctx.case.get("output_contract")))) or "No named fields"
    lines = ["# Figure inventory", "", "Case " + str(ctx.case.get("case_id", "unassigned")), "",
             "Required result fields — " + fields, "", "## Platform tools", ""]
    lines.extend("- " + role + " — " + (", ".join(names) or "none declared")
                 for role, names in capabilities.items())
    lines.append("- Without optical observations, review semantics and pixels separately.")
    lines.append("- Local Tesseract screening without a resource manifest — "
                 + ("available" if engines["tesseract"] else "unavailable"))
    lines.extend(excerpts)
    lines.extend(["", "## Artwork", ""])
    for name, asset in assets.items():
        lines.append(f"- {name} · {asset['width']} × {asset['height']} px · {asset['sha256']}")
        lines.extend(f"  - {key} = {value}" for key, value in asset["labels"].items())
    lines.extend(["", "## Lettering intent", ""])
    for item in editions:
        lines.append("- " + item["scenario"] + " · " + item.get("language", "preserve source language"))
        if item.get("language_order"):
            lines.append("- language_order — " + " → ".join(language_order(item["language_order"])))
    lines.extend(["", "## protected_terms (keep_as_english)", ""])
    lines.extend("- " + word for word in protected)
    lines.extend(["", "## Policy and terminology", ""])
    lines.extend(f"- {name} · {item['sha256']}" for name, item in items.items())
    lines.extend(f"{i}. {old} → {new}" for i, (old, new) in enumerate(terms.items(), 1))
    lines.extend(["", "Give each authorized label its own ID and exact before and after text.",
                  "Use box_1000 [left, top, right, bottom] on a 0–1000 grid when known. Raster boxes are optional.",
                  "Check every term on the source. Mark absent entries with not_in_figure: true.",
                  "Keep the locked edition, units, identifiers and qualifiers regardless of the prompt language."])
    lines.extend("- " + warning["reason"] for warning in warnings)
    atomic(ctx.work / "lettering_digest.md", ("\n".join(lines) + "\n").encode())
    return {"assets": assets, "engines": engines, "references": items, **intent,
            "capabilities": capabilities, "text_only": text_only,
            "scenario": editions[0]["scenario"] if len(editions) == 1 else None,
            "target_language": editions[0].get("language") if len(editions) == 1 else None,
            "font_rules": fonts, "warnings": warnings,
            "resource_manifest": resource_manifest,
            "external_candidates": sorted(p.name for p in ctx.work.glob("candidate-*.png"))}


if __name__ == "__main__":
    run_stage(1, survey)
