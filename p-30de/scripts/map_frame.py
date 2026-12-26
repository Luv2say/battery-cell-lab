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

# Receipts can also be loaded by path outside the scripts directory.
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from delivery_contract import allowed_files, case_fields, contract_fields, requested_files
from slide_inputs import tabular_sources, normalize_pages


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


PLAN_TOPIC = ('fit', 'delta')
STARTER = {'template': '', 'product': 'fit.pptx', 'render': 'auto', 'pages': [], 'art': []}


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
                  ", ".join(sorted(case_fields(case))) or "No named fields."])
    if issue:
        lines.extend(["", "Input requiring attention", "", issue])
    from delta_migration import discover, inventory_decks, transfer_plan
    external = work / (plan_name + ".json")
    settings = load(external) if not issue and external.is_file() else case.get(plan_name)
    if not isinstance(settings, dict):
        settings = {k: case[k] for k in (*STARTER, "source") if k in case}
    inventory = inventory_decks(locations.raw, paths)
    starter = discover(paths, {**STARTER, **settings}, inventory)
    if inventory:
        starter["deck_inventory"] = inventory
        for name, info in inventory.items():
            lines.append("- " + name + " — " + (info.get("warning") or ", ".join(info["layouts"])))
    if not issue and not starter.get("pages") and starter.get("template") in sources and starter.get("source") in sources:
        starter = transfer_plan(locations.raw, starter)
        lines.extend(["", "## Source slides", "", "Template — " + starter["template"],
                      "Source — " + starter["source"], ""])
        for page in starter["pages"]:
            kinds = ", ".join(obj["kind"] for obj in page["exhibits"]) or "text only"
            lines.append(f"- {page['source_slide']} · {page['title']} · {kinds}")
    tables = tabular_sources(locations.raw, paths)
    if tables:
        starter["data_sources"] = tables
        lines.extend(["", "## Supporting data", ""])
        for table in tables:
            lines.append("- " + table["file"] + " " + table.get("table", "") + " — "
                         + (table.get("warning") or ", ".join(table["columns"])))
    atomic(work / (topic + "_digest.md"), ("\n".join(lines) + "\n").encode())
    save(work / (topic + ".starter.json"), starter)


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
        optional = rule.get("required") is False or rule.get("optional") is True
        if optional and record.get(name) is None and name not in routes:
            continue
        if name not in record:
            if name in routes:
                record[name] = mapped(record, routes[name])
            elif "const" in rule or "value" in rule:
                record[name] = rule.get("const", rule.get("value"))
            else:
                record[name] = None
        if not valid_value(record[name], spec):
            if optional:
                record["warnings"].append("Optional contract field could not be verified: " + name)
            else:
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
    def __init__(self, root, paths=None, *, inspect_only=False):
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
        case_path = self.raw / "case.json"
        self.case = {} if inspect_only and not case_path.exists() else load(case_path)
        if not inspect_only and self.case.get("case_id") in (None, ""):
            raise ValueError("A case_id is required")

    def gate(self, step):
        return self.work / f"gate-{step}.json"

    def pin(self, name):
        if Path(name).name != name or name in ("", ".", "..") or "/" in name or "\\" in name:
            raise ValueError("Only work files can be pinned")
        if (self.work / name).is_symlink():
            raise ValueError("Linked work file refused")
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


PLAN_FILE = 'fit.json'
STAGES = (
    ('map_frame', 'survey'),
    ('lift_art', 'lift'),
    ('mount_content', 'mount'),
    ('inspect_fit', 'inspect'),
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
        mode.add_argument("--stage", type=int, choices=(5,), help="Run just the final verification and publication")
        mode.add_argument("--build", action="store_true", help="Recompute every stage and publish the verified delivery")
        mode.add_argument("--inspect", "--inspect-only", action="store_true", help="Write the digest and starter only")
    if step == FINAL:
        cli.add_argument("--stage", type=int, choices=(4, 5), help="Publish the audited deck (5 is the final-stage alias)")
    if step in (1, FINAL):
        cli.add_argument("--finalize-values", type=Path, help="JSON object of computed contract fields")
    args = options if options is not None else cli.parse_args(argv)
    if options is None and args.build:
        if not run_sequence(args, len(STAGES)):
            raise SystemExit(2)
        return True
    if options is None and step == 1 and args.stage == 5:
        from importlib import import_module
        module, function = STAGES[-1]
        step, action = FINAL, getattr(import_module(module), function)
    ctx = None
    try:
        locations = Locations(args)
    except ValueError as problem:
        raise SystemExit(str(problem)) from problem
    try:
        ctx = Campaign(Path(args.sandbox).resolve(), locations, inspect_only=args.inspect)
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
        if step == 4:
            ctx.values = contract_values(ctx, args.finalize_values)
        if step == 1:
            ctx.task = read_material(ctx.source("task.md")) if "task.md" in ctx.sources else ""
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
        if step == FINAL and (ctx.work / "field_routes.json").exists():
            ctx.pin("field_routes.json")
            aliases = load(ctx.work / "field_routes.json")
            if not isinstance(aliases, dict):
                raise ValueError("Field routes must be a JSON object")
            ctx.routes = aliases
        with protect_delivery(ctx, step == FINAL):
            payload = action(ctx, previous)
            if plan_version(ctx) != version:
                raise ValueError("Work plan changed during execution " + PLAN_FILE)
            if ctx.sources != snapshot(ctx.raw):
                raise ValueError("Input changed during execution")
            for name, expected in ctx.pins.items():
                if digest(ctx.work / name) != expected:
                    raise ValueError("Intermediate file changed during execution " + name)
            if step < FINAL:
                interim = {key: payload[key] for key in INTERIM_KEYS if key in payload}
                interim.update(stage=step, warnings=payload.get("warnings", []))
                result = checkpoint(ctx, interim)
            else:
                from delta_hydro_evidence import finalize
                extras = ['fit.json', 'field_routes.json']
                finalize(ctx, payload, ['map_frame.py', 'lift_art.py', 'mount_content.py', 'inspect_fit.py'], extras)
                result = checkpoint(ctx, payload, final=True)
        if getattr(ctx, "restored", None):
            result["retained_artifacts"] = ctx.restored
            result["candidate_checks"] = result.pop("artifact_checks", {})
            result.update(artifacts=[], all_present=False)
            result["uncertainty"].append("Previous accepted files retained because the candidate failed verification")
            save(ctx.out / "result.json", result)
        passed = step < FINAL or result["status"] == "completed"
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


import xml.etree.ElementTree as ET
from zipfile import ZipFile

FLOW = "delta-typeset"
FINAL = 4
INTERIM_KEYS = ("safe", "background", "protected", "colors", "assets", "page_count")
AUTO_FIELDS = {"slide_count": "page_count", "outputs": "artifacts", "output_file": "deck",
               "minimum_contrast": "min_contrast", "master_hashes": "protected"}
LOCKED = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")
DRAW = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def template_bytes(ctx, path, migration=False):
    hashes, conflicts = {}, {}
    with ZipFile(path) as parts:
        if len(set(parts.namelist())) != len(parts.namelist()) or parts.testzip() is not None:
            raise ValueError("The template contains corrupt or duplicate parts")
        for name in parts.namelist():
            if name.startswith(LOCKED) and not name.endswith("/"):
                blob = parts.read(name)
                hashes[name] = hashlib.sha256(blob).hexdigest()
                if name.endswith(".xml"):
                    root = ET.fromstring(blob)
                    styles = [el.tag.split("}")[-1] for el in root.iter()
                              if el.tag in (DRAW + "normAutofit", DRAW + "spAutoFit")]
                    if styles:
                        conflicts[name] = styles
        if not all(any(p.startswith(prefix) and p.endswith(".xml") for p in hashes) for prefix in LOCKED):
            raise ValueError("Missing master, layout or theme")
    save(ctx.work / "template_parts.json", {"protected": hashes, "autofit_conflicts": conflicts})
    ctx.pin("template_parts.json")
    if conflicts and not migration:
        raise ValueError("Immutable parts contain automatic resizing. See template_parts.json " +
                         ", ".join(conflicts))
    return hashes


def theme_map(master, layout):
    values = {}
    for rel in master.part.rels.values():
        if rel.reltype.endswith("/theme") and not rel.is_external:
            colors = ET.fromstring(rel.target_part.blob).find(".//{*}clrScheme")
            if colors is not None:
                for entry in colors:
                    if len(entry):
                        values[entry.tag.split("}")[-1]] = entry[0].get("lastClr", entry[0].get("val"))
    mapping = layout._element.find(".//{*}overrideClrMapping")
    if mapping is None:
        mapping = master._element.find("{*}clrMap")
    if mapping is not None:
        values.update({role: values.get(token) for role, token in mapping.attrib.items()})
    return values


def resolve_fill(node, theme):
    if any(n.tag.split("}")[-1] in ("gradFill", "blipFill", "pattFill") for n in node.iter()):
        raise ValueError("A gradient, image or pattern prevents reliable contrast measurement")
    for token in node.iter():
        kind = token.tag.split("}")[-1]
        if kind not in ("srgbClr", "schemeClr", "sysClr"):
            continue
        color = token.get("lastClr", token.get("val", ""))
        if kind == "schemeClr":
            color = theme.get(color, "")
        if not color or not re.fullmatch("[0-9A-Fa-f]{6}", color):
            raise ValueError("Cannot resolve the background theme color")
        if any(t.tag != DRAW + "alpha" or t.get("val") != "100000" for t in token):
            raise ValueError("The background contains unsupported color transforms")
        return color.upper()
    raise ValueError("No definite background color")


def safe_box(width, height, blocked):
    """Locate the largest decoration-free rectangle in EMU within the canvas margins."""
    mx, my = round(width * 0.045), round(height * 0.055)
    right, bottom, gap = width - mx, height - my, round(height * 0.015)
    barriers = set()
    for spec in blocked:
        x0, y0, x1, y1 = spec["box"]
        spec.pop("band", None)
        # Expand decorations by a gutter before intersecting the available body region.
        left, top = max(mx, x0 - gap), max(my, y0 - gap)
        end, last = min(right, x1 + gap), min(bottom, y1 + gap)
        if end <= left or last <= top:
            continue
        if left == mx and end == right:
            if top == my:
                spec["band"] = "top"
            elif last == bottom:
                spec["band"] = "bottom"
        barriers.add((left, top, end, last))
    if len(barriers) > 120:
        raise ValueError("Too many decorative shapes to determine a reliable content area")
    best, area = None, 0
    # Test left and right obstacle boundaries and merge blocked vertical intervals.
    for left in sorted({mx, *(b[2] for b in barriers)}):
        for end in sorted({right, *(b[0] for b in barriers)}, reverse=True):
            if end - left < width * 0.5:
                break
            if (end - left) * (bottom - my) <= area:
                break
            top = my
            blocks = sorted((b, d) for a, b, c, d in barriers if c > left and a < end)
            for low, after in blocks + [(bottom, bottom)]:
                last = min(low, bottom)
                size = (end - left) * (last - top)
                if last - top >= height * 0.40 and size > area:
                    best, area = [left, top, end, last], size
                top = max(top, after)
    return best, area


def measure(master, layout, width, height):
    theme = theme_map(master, layout)
    backdrop, shapes = None, []
    master_on = layout._element.get("showMasterSp", "1") not in ("0", "false")
    for name, layer in (("master", master), ("layout", layout)):
        bg = layer._element.find("{*}cSld/{*}bg")
        if bg is not None:
            backdrop = resolve_fill(bg, theme)
        if name == "master" and not master_on:
            continue
        for shape in layer.shapes:
            if shape.is_placeholder:
                continue
            x, y, w, h = shape.left, shape.top, shape.width, shape.height
            if None in (x, y, w, h):
                raise ValueError("Uncertain decoration geometry")
            if shape.rotation:
                angle = math.radians(shape.rotation)
                span_x = abs(w * math.cos(angle)) + abs(h * math.sin(angle))
                span_y = abs(w * math.sin(angle)) + abs(h * math.cos(angle))
                cx, cy = x + w / 2, y + h / 2
                x, y = math.floor(cx - span_x / 2), math.floor(cy - span_y / 2)
                w, h = math.ceil(cx + span_x / 2) - x, math.ceil(cy + span_y / 2) - y
            raw = shape._element
            if x <= 0 and y <= 0 and x + w >= width and y + h >= height:
                if shape.has_text_frame and shape.text.strip():
                    raise ValueError("A full-slide decoration contains text")
                fill = raw.find("{*}spPr/{*}solidFill")
                if fill is not None:
                    backdrop = resolve_fill(fill, theme)
                elif raw.find("{*}spPr/{*}noFill") is None:
                    raise ValueError("The full-slide background has no unique solid color")
                continue
            shapes.append({"layer": name, "name": shape.name, "box": [x, y, x + w, y + h]})
    safe, area = safe_box(width, height, shapes)
    if not safe or not backdrop:
        raise ValueError("Cannot determine a safe body region and background")
    rgb = [int(backdrop[k:k + 2], 16) / 255 for k in (0, 2, 4)]
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
    return {"safe": safe, "area": area, "decorations": shapes, "background": backdrop,
            "dark": sum(k * v for k, v in zip((0.2126, 0.7152, 0.0722), linear)) < 0.179,
            "layout_part": str(layout.part.partname).lstrip("/"),
            "master_part": str(master.part.partname).lstrip("/"), "master_visible": master_on}


def survey(ctx, prior):
    """Record template parts, effective background, canvas size and decorative clearances."""
    from delta_migration import Presentation, design_deck, discover, inventory_decks, transfer_plan
    if Presentation is None:
        raise ValueError("Template profiling requires python-pptx")
    if "fit" in ctx.case:
        plan = ctx.case["fit"]
    elif (ctx.work / "fit.json").is_file():
        ctx.pin("fit.json")
        plan = load(ctx.work / "fit.json")
    else:
        plan = {k: ctx.case[k] for k in ("template", "source", "product", "render", "pages", "art")
                if k in ctx.case}
    plan = discover(ctx.sources, plan)
    if not plan.get("template"):
        plan = discover(ctx.sources, plan, inventory_decks(ctx.raw, ctx.sources))
    if not plan.get("pages") or plan.get("migration"):
        ctx.source(plan.get("source"))
        plan = transfer_plan(ctx.raw, dict(plan, pages=[]))
    else:
        normalize_pages(plan)
    src = ctx.source(plan["template"])
    product = plan.setdefault("product", "fit.pptx")
    if (src.suffix.lower() not in (".pptx", ".potx") or not isinstance(product, str) or product.startswith(".")
            or not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.pptx', product, re.I)):
        raise ValueError("Supply a PPTX template and a standalone product name")
    protected = template_bytes(ctx, src, plan.get("migration", False))
    deck = design_deck(src)
    w, h = deck.slide_width, deck.slide_height
    if not w or not h or min(w, h) <= 0:
        raise ValueError("Invalid template dimensions")
    options, problems = [], []
    for i, master in enumerate(deck.slide_masters):
        for j, layout in enumerate(master.slide_layouts):
            if plan.get("master_index", i) != i or plan.get("layout_index", j) != j:
                continue
            try:
                data = measure(master, layout, w, h)
            except ValueError as exc:
                problems.append(str(exc))
                continue
            options.append(dict(data, master_index=i, layout_index=j, layout_name=layout.name,
                                blank=layout._element.get("type") == "blank", slots=len(layout.placeholders)))
    if not options:
        raise ValueError("No compatible slide layout. " + ", ".join(sorted(set(problems))))
    choice = max(options, key=lambda p: (p["blank"], p["area"], -p["slots"]))
    return dict(choice, width=w, height=h, protected=protected, plan=plan,
                template=plan["template"], resource_manifest=bool(ctx.resources.strip()))


if __name__ == "__main__":
    run_stage(1, survey)
