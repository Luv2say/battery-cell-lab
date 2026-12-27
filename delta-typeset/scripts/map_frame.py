import sys; sys.dont_write_bytecode = True

import argparse
import colorsys
from io import BytesIO
from contextlib import contextmanager
import shutil
import secrets
import time
from pathlib import Path
import hashlib
import json
import math
import re
from uuid import uuid4

# Receipts can also be loaded by path outside the scripts directory.
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from delivery_contract import allowed_files, case_fields, contract_fields, preferred_filename, requested_files
from slide_inputs import document_sources, normalize_pages, tabular_sources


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
        settings = {k: case[k] for k in (*STARTER, "source", "master_index", "layout_index") if k in case}
    inventory = inventory_decks(locations.raw, paths)
    product = case.get("product", preferred_filename(case, ".pptx", "fit.pptx"))
    starter = discover(paths, {**STARTER, "product": product, **settings}, inventory)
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
    documents = document_sources(locations.raw, paths)
    starter["document_sources"] = documents
    if documents:
        lines.extend(["", "## Research documents", ""])
        for paper in documents:
            lines.append(f"### {paper['file']} — {paper['page_count']} pages")
            if paper.get("warning"):
                lines.append("- " + paper["warning"])
            for group in ("headings", "captions", "measurements"):
                for item in paper[group]:
                    label = f"H{item['level']}" if group == "headings" else group
                    lines.append(f"- p. {item['page']} · {label} · {item['text']}")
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
        self.started_at = time.time()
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
        self.sources = snapshot(self.raw)
        case_path = self.raw / "case.json"
        self.case = load(case_path) if case_path.exists() else {}
        if not isinstance(self.case, dict):
            raise ValueError("case.json must contain a JSON object")
        self.identity_warnings = []
        for key in ("case_id", "id", "task_id"):
            value = self.case.get(key)
            if value is not None and str(value).strip():
                self.case["case_id"] = value
                if key != "case_id":
                    self.identity_warnings.append(f"Missing case_id. Using {key} from case.json.")
                break
        else:
            # Use the same ordered, input-relative snapshot as the fingerprint gates.
            identifier = "auto-" + seal(sorted(self.sources.items()))[:8]
            self.case["case_id"] = identifier
            self.identity_warnings.append(f"Automatically generated case_id {identifier} from the input snapshot.")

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
def protect_delivery(ctx, final, *, stage_initial=False):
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
        staged = bool(saved) or stage_initial
        if staged:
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
            elif staged:
                result["candidate_checks"] = result.pop("artifact_checks", {})
                result.update(artifacts=[], published_sha256={}, all_present=False)
                save(output / "result.json", result)
            return
        files = {name: row["sha256"] for name, row in result["artifact_checks"].items() if row["present"]}
        receipt = {"case_id": ctx.case["case_id"], "skill": FLOW, "files": files}
        if staged:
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
                save(manifest, receipt)
            except Exception:
                for name, backup in previous.items():
                    atomic(saved[name], backup.read_bytes())
                    shutil.copymode(backup, saved[name])
                for path in added:
                    path.unlink(missing_ok=True)
                raise
        else:
            save(manifest, receipt)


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
        mode.add_argument("--stage", type=int, choices=(4, 5), help="Run just the final verification and publication")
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
    if options is None and step == 1 and args.stage in (4, 5):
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
            write_intake(locations, ctx.case, ctx.sources)
            print(json.dumps({"step": 1, "inspected": True, "case_id": ctx.case["case_id"],
                              "warnings": ctx.identity_warnings}))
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
        if step == 1:
            write_intake(locations, ctx.case, ctx.sources)
        if step == 4:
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
        if step == FINAL and (ctx.work / "field_routes.json").exists():
            ctx.pin("field_routes.json")
            aliases = load(ctx.work / "field_routes.json")
            if not isinstance(aliases, dict):
                raise ValueError("Field routes must be a JSON object")
            ctx.routes = aliases
        with protect_delivery(ctx, step == FINAL, stage_initial=True):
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
INTERIM_KEYS = ("safe", "background", "background_type", "protected", "colors", "assets", "page_count")
AUTO_FIELDS = {"slide_count": "page_count", "outputs": "artifacts", "output_file": "deck",
               "minimum_contrast": "min_contrast", "master_hashes": "protected"}
LOCKED = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")
DRAW = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def template_bytes(ctx, path, migration=False, conflicts_out=None):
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
    if conflicts_out is not None:
        conflicts_out.update(conflicts)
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
    mapping = {"bg1": "lt1", "bg2": "lt2", "tx1": "dk1", "tx2": "dk2"}
    for layer in (master._element.find("{*}clrMap"), layout._element.find(".//{*}overrideClrMapping")):
        if layer is not None:
            mapping.update(layer.attrib)
    values.update({role: values.get(token) for role, token in mapping.items()})
    if not re.fullmatch("[0-9A-Fa-f]{6}", values.get("bg1") or ""):
        values["bg1"] = "FFFFFF"
    return values


def _rgb(color):
    return tuple(int(color[k:k + 2], 16) / 255 for k in (0, 2, 4))


def _clip(value):
    return max(0.0, min(1.0, value))


def _hex(rgb):
    return "".join(f"{round(_clip(c) * 255):02X}" for c in rgb)


def _linear(v):
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _srgb(v):
    return 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def _luminance(color):
    return sum(w * _linear(c) for w, c in zip((0.2126, 0.7152, 0.0722), _rgb(color)))


def _percent(value):
    return float(value[:-1]) / 100 if value.endswith("%") else int(value) / 100000


def resolve_fill(node, theme, ground=None):
    """Apply DrawingML transforms in document order, compositing alpha over the prior layer."""
    for token in node.iter():
        kind = token.tag.split("}")[-1]
        if kind not in ("srgbClr", "schemeClr", "sysClr"):
            continue
        color = token.get("lastClr", token.get("val", ""))
        if kind == "schemeClr":
            color = theme.get(color)
        if not color or not re.fullmatch("[0-9A-Fa-f]{6}", color):
            raise ValueError("Cannot resolve the background theme color")
        rgb, alpha = _rgb(color), 1.0
        for transform in token:
            op = transform.tag.split("}")[-1]
            value = _percent(transform.get("val", ""))
            if op in ("lumMod", "lumOff", "satMod", "satOff"):
                hue, lum, sat = colorsys.rgb_to_hls(*rgb)
                channel = lum if op.startswith("lum") else sat
                result = _clip(channel * value if op.endswith("Mod") else channel + value)
                if op.startswith("lum"):
                    lum = result
                else:
                    sat = result
                rgb = colorsys.hls_to_rgb(hue, lum, sat)
            elif op in ("tint", "shade"):
                # DrawingML mixes white or black in linear RGB; val is the retained fraction.
                amount = _clip(value)
                offset = 1 - amount if op == "tint" else 0
                rgb = tuple(_srgb(_linear(v) * amount + offset) for v in rgb)
            elif op in ("alpha", "alphaMod", "alphaOff"):
                alpha = _clip({"alpha": value, "alphaMod": alpha * value, "alphaOff": alpha + value}[op])
            else:
                raise ValueError("Unsupported background color transform " + op)
        if alpha < 1:
            base = _rgb(ground or theme.get("bg1") or "FFFFFF")
            rgb = (v * alpha + bg * (1 - alpha) for v, bg in zip(rgb, base))
        return _hex(rgb)
    raise ValueError("No definite background color")


def _gradient(fill, theme, ground):
    stops = fill.findall("{*}gsLst/{*}gs")
    if not stops:
        raise ValueError("Missing gradient stops")
    colors = [resolve_fill(stop, theme, ground) for stop in stops]
    points = [(_clip(_percent(stop.get("pos", "0"))), _rgb(color)) for stop, color in zip(stops, colors)]
    points.sort(key=lambda pair: pair[0])
    points = [(0, points[0][1]), *points, (1, points[-1][1])]
    # Integrate the piecewise-linear ramp. Dense stop clusters should not dominate the estimate.
    average = [sum((right - left) * (a[i] + b[i]) / 2
                   for (left, a), (right, b) in zip(points, points[1:])) for i in range(3)]
    return _hex(average), colors


def _sample_picture(fill, owner, bounds, safe, ground):
    """Map the safe rectangle through the image crop; never follow external relationships."""
    from PIL import Image, ImageStat
    blip = fill.find(".//{*}blip")
    key = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed") if blip is not None else None
    rel = owner.rels[key] if key else None
    if rel is None or rel.is_external or not rel.reltype.endswith("/image"):
        raise ValueError("no embedded image")
    with Image.open(BytesIO(rel.target_part.blob)) as image:
        src = fill.find("{*}srcRect")
        crop = [_percent(src.get(side, "0")) if src is not None else 0 for side in ("l", "t", "r", "b")]
        region = []
        for i, edge in enumerate(safe):
            axis = i % 2
            fraction = (edge - bounds[axis]) / (bounds[axis + 2] - bounds[axis])
            visible = 1 - crop[axis] - crop[axis + 2]
            region.append(image.size[axis] * _clip(crop[axis] + visible * _clip(fraction)))
        sample = image.resize((48, 48), Image.Resampling.NEAREST, box=tuple(region)).convert("RGBA")
        opaque = Image.new("RGB", sample.size, "#" + ground)
        opaque.paste(sample, mask=sample.getchannel("A"))
        median = bytes(ImageStat.Stat(opaque).median).hex().upper()
        colors = [bytes(rgb).hex().upper() for _, rgb in opaque.getcolors(48 * 48)]
        return median, colors


def _style_fill(ref, master, theme, ground):
    """Resolve bgRef/fillRef against the master's style matrix, including phClr and image parts."""
    index = int(ref.get("idx", "0"))
    tag = "bgFillStyleLst" if index >= 1001 else "fillStyleLst"
    index -= 1001 if index >= 1001 else 1
    for rel in master.part.rels.values():
        if rel.is_external or not rel.reltype.endswith("/theme"):
            continue
        styles = ET.fromstring(rel.target_part.blob).find(".//{*}" + tag)
        if styles is not None and 0 <= index < len(styles):
            return styles[index], rel.target_part, dict(theme, phClr=resolve_fill(ref, theme, ground))
    return ref, master.part, theme


def _background(layers, master, theme, safe, warnings):
    from PIL import Image
    ground = theme["bg1"].upper()
    kind, colors = "solid", [ground]
    for fill, owner, bounds in layers:
        palette = theme
        if fill.tag.endswith(("}bgRef", "}fillRef")):
            fill, owner, palette = _style_fill(fill, master, theme, ground)
        tag = fill.tag.split("}")[-1]
        if tag == "gradFill":
            kind = "gradient"
            ground, colors = _gradient(fill, palette, ground)
        elif tag in ("blipFill", "pattFill"):
            kind = "pattern" if tag == "pattFill" else "image"
            if tag == "pattFill" and fill.find(".//{*}blip") is None:
                # Native hatch patterns provide palette entries, not a raster relationship.
                swatches = [fill.find("{*}" + name) for name in ("bgClr", "fgClr")]
                colors = [resolve_fill(node, palette, ground) for node in swatches if node is not None]
                ground = colors[0] if colors else theme["bg1"].upper()
            else:
                try:
                    ground, colors = _sample_picture(fill, owner, bounds, safe, ground)
                except (KeyError, ValueError, OSError, SyntaxError, Image.DecompressionBombError):
                    ground = theme["bg1"].upper()
                    colors = [ground]
                    warnings.append(f"Cannot decode the embedded {kind} background. Used theme bg1 #{ground}.")
        else:
            kind = "solid"
            ground = resolve_fill(fill, palette, ground)
            colors = [ground]
    levels = [_luminance(c) for c in colors] or [_luminance(ground)]
    if kind != "solid":
        warnings.append(f"Estimated {kind} background #{ground}. Check local PDF contrast and review by eye.")
    return ground, kind, [min(levels), max(levels)]


def _cluster_barriers(barriers, width, height):
    """Merge nearby decorated regions conservatively; never discard a blocked point."""
    # First merge intersecting fragments along each axis. Avoid bounding an entire
    # L-shaped frame as one large box when the union would add substantial empty space.
    def area(box):
        return (box[2] - box[0]) * (box[3] - box[1])

    def union(a, b):
        return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])

    for axis in (0, 1):
        merged = []
        for box in sorted(barriers, key=lambda b: (b[axis], b[1 - axis])):
            if merged:
                previous = merged[-1]
                combined = union(previous, box)
                if (box[0] <= previous[2] and previous[0] <= box[2]
                        and box[1] <= previous[3] and previous[1] <= box[3]
                        and area(combined) <= 1.25 * (area(previous) + area(box))):
                    merged[-1] = combined
                    continue
            merged.append(box)
        barriers = merged
        if len(barriers) <= 120:
            return barriers
    # Bound search cost for thousands of separate, spatially scattered vector paths.
    cells = {}
    for a, b, c, d in barriers:
        cell = (6 * (a + c) // width, 5 * (b + d) // height)
        box = (a, b, c, d)
        cells[cell] = union(cells[cell], box) if cell in cells else box
    return list(cells.values())


def safe_box(width, height, blocked):
    """Locate the largest decoration-free rectangle in EMU within the canvas margins."""
    mx, my = round(width * 0.045), round(height * 0.055)
    right, bottom, gap = width - mx, height - my, round(height * 0.015)
    barriers = set()
    for spec in blocked:
        if spec.get("background_layer"):
            continue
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
        barriers = _cluster_barriers(barriers, width, height)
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


def _direct_fill(properties):
    if properties is not None:
        return next((node for node in properties if node.tag.split("}")[-1] in
                     ("solidFill", "gradFill", "blipFill", "pattFill", "noFill")), None)


def _decoration_box(shape):
    # A grpSp's own transform already bounds the group in the parent's EMU space.
    x, y, w, h = shape.left, shape.top, shape.width, shape.height
    if None in (x, y, w, h) or w < 0 or h < 0:
        raise ValueError("Missing decoration geometry")
    if not shape.rotation:
        return [x, y, x + w, y + h]
    angle = math.radians(shape.rotation)
    span_x = abs(w * math.cos(angle)) + abs(h * math.sin(angle))
    span_y = abs(w * math.sin(angle)) + abs(h * math.cos(angle))
    cx, cy = x + w / 2, y + h / 2
    return [math.floor(cx - span_x / 2), math.floor(cy - span_y / 2),
            math.ceil(cx + span_x / 2), math.ceil(cy + span_y / 2)]


def measure(master, layout, width, height):
    from pptx.exc import InvalidXmlError
    theme = theme_map(master, layout)
    backgrounds, shapes, warnings = [], [], []
    master_on = layout._element.get("showMasterSp", "1") not in ("0", "false")
    # Canvas fills sit behind both layers of shapes, even when a layout overrides p:bg.
    for layer in (master, layout):
        bg = layer._element.find("{*}cSld/{*}bg")
        if bg is not None:
            fill = bg.find("{*}bgRef")
            if fill is None:
                fill = _direct_fill(bg.find("{*}bgPr"))
            if fill is not None and not fill.tag.endswith("}noFill"):
                backgrounds.append((fill, layer.part, [0, 0, width, height]))

    for name, layer in (("master", master), ("layout", layout)):
        if name == "master" and not master_on:
            continue
        for shape in layer.shapes:
            if shape.is_placeholder:
                continue
            raw = shape._element
            label = raw.find(".//{*}cNvPr")
            title = label.get("name", "") if label is not None else raw.tag.split("}")[-1]
            try:
                box = _decoration_box(shape)
            except (AttributeError, InvalidXmlError, KeyError, TypeError, ValueError):
                warnings.append(f"Skipped {name} decoration {title!r} with missing geometry.")
                continue
            x, y, end, last = box
            covered = max(0, min(width, end) - max(0, x)) * max(0, min(height, last) - max(0, y))
            picture = raw.find("{*}blipFill")
            fill = picture if picture is not None else _direct_fill(raw.find("{*}spPr"))
            large = end - x > width * 0.5 and last - y > height * 0.5
            text = "".join(t.text or "" for t in raw.iter(DRAW + "t")).strip() if large else ""
            if large and fill is not None and fill.tag.endswith("}noFill") and not text:
                continue
            if covered >= width * height * 0.92:
                # Retain frozen watermark evidence for the PDF audit without blocking the canvas.
                if text:
                    shapes.append(dict(layer=name, name=title, box=box, background_layer=True, text=text))
                if fill is None:
                    fill = raw.find("{*}style/{*}fillRef")
                if fill is not None and not fill.tag.endswith("}noFill"):
                    backgrounds.append((fill, layer.part, box))
                else:
                    warnings.append(f"Review full-slide {name} decoration {title!r} over the inherited background.")
                continue
            shapes.append({"layer": name, "name": title, "box": box})
    safe, area = safe_box(width, height, shapes)
    if not safe:
        raise ValueError("Cannot determine a safe body region and background")
    backdrop, kind, levels = _background(backgrounds, master, theme, safe, warnings)
    return {"safe": safe, "area": area, "decorations": shapes, "background": backdrop,
            "background_type": kind, "background_luminance": levels, "design_warnings": warnings,
            "dark": _luminance(backdrop) < 0.179,
            "layout_part": str(layout.part.partname).lstrip("/"),
            "master_part": str(master.part.partname).lstrip("/"), "master_visible": master_on}


def validate_provenance(ctx, page):
    """Resolve only registered intake paths. Preserve the author's experimental context."""
    value = page.get("provenance")
    if value is None:
        return None
    entries = value if isinstance(value, list) else [value]
    if not entries:
        raise ValueError("Supply at least one source for provenance")
    for row in entries:
        if not isinstance(row, dict):
            raise ValueError("Page provenance must be an object or a list of objects")
        paths = [row[key] for key in ("file", "source", "path", "document", "source_file", "source_path", "paper")
                 if key in row]
        if not paths:
            raise ValueError("Provenance must reference a file in /input")
        for path in paths:
            if not isinstance(path, str):
                raise ValueError("Expected a filename in page provenance")
            relative = path.removeprefix("/input/")
            ref = ctx.source(relative)
            if not ref.is_file() or ref.resolve() != ref or ctx.raw not in ref.parents:
                raise ValueError("Invalid provenance file " + path)
            if "sha256" in row and row["sha256"] != ctx.sources[relative]:
                raise ValueError("Provenance source digest mismatch " + path)
        for field in ("page", "source_page"):
            if field in row and isinstance(row[field], int) and (isinstance(row[field], bool) or row[field] < 1):
                raise ValueError("Provenance pages are one-based")
    return value


def theme_fonts(master):
    """Resolve the theme related to this master, including the Chinese script override."""
    scheme = None
    for rel in master.part.rels.values():
        if rel.reltype.endswith("/theme") and not rel.is_external:
            scheme = ET.fromstring(rel.target_part.blob).find(".//{*}fontScheme")
            break
    result = {}
    for family in ("major", "minor"):
        node = scheme.find("{*}" + family + "Font") if scheme is not None else None
        def face(tag):
            font = node.find(tag) if node is not None else None
            return font.get("typeface", "").strip() if font is not None else ""
        result[family] = {"latin": face("{*}latin") or "Arial",
                          "ea": face("{*}ea") or face("{*}font[@script='Hans']") or "Microsoft YaHei"}
    return result


def slot_profile(shape, master, fonts):
    """Resolve explicit layout defaults before inherited font families and sizes."""
    ph = shape.element.find("./{*}nvSpPr/{*}nvPr/{*}ph")
    if ph is None:
        ph = shape.element.find(".//{*}ph")
    kind = ph.get("type", "obj")
    title = kind in ("title", "ctrTitle")
    base = "title" if title else "body" if kind in ("body", "obj", "subTitle") else kind
    style = base + "Style" if base in ("title", "body") else "otherStyle"
    family = "major" if title else "minor"
    defaults = []
    for owner in (shape, next((obj for obj in master.placeholders
                              if obj.element.find(".//{*}ph").get("type", "obj") == base), None)):
        if owner is None:
            continue
        for path in ("{*}p/{*}r/{*}rPr", "{*}p/{*}pPr/{*}defRPr", "{*}lstStyle/{*}lvl1pPr/{*}defRPr",
                     "{*}lstStyle/{*}defPPr/{*}defRPr"):
            node = owner.element.find("{*}txBody/" + path)
            if node is not None:
                defaults.append(node)
    for path in ("{*}lvl1pPr/{*}defRPr", "{*}defPPr/{*}defRPr"):
        node = master._element.find("{*}txStyles/{*}" + style + "/" + path)
        if node is not None:
            defaults.append(node)
    size = next((int(node.get("sz")) / 100 for node in defaults if node.get("sz")), 32 if title else 20)
    faces = {}
    for script in ("latin", "ea"):
        candidates = [node.find("{*}" + script) for node in defaults]
        face = next((node.get("typeface") for node in candidates if node is not None and node.get("typeface")), "")
        chosen = "major" if face.startswith("+mj") else "minor" if face.startswith("+mn") else family
        faces[script] = face if face and not face.startswith("+") else fonts[chosen][script]
    x, y, width, height = shape.left, shape.top, shape.width, shape.height
    box = None if None in (x, y, width, height) else [x, y, x + width, y + height]
    return dict(idx=int(ph.get("idx", "0")), type=kind, box=box, pt=size, **faces)


def paired_content(page):
    shows = page.get("exhibits") or []
    if len(shows) == 2:
        return True
    if page.get("source_slide") or not page.get("lines"):
        return False
    item = shows[0] if len(shows) == 1 and isinstance(shows[0], dict) else page
    table = item.get("table")
    return "picture" in item or (isinstance(table, dict) and isinstance(table.get("head"), list)
                                 and len(table["head"]) <= 3)


def layout_rank(layout, role, pair):
    """Rank actual text slots first. Never route a quantitative result to a section layout."""
    kinds = [slot["type"] for slot in layout["placeholders"]]
    heading = bool({"title", "ctrTitle"}.intersection(kinds))
    bodies = sum(kind in ("obj", "body") for kind in kinds)
    kind = layout["layout_type"]
    if layout["blank"] or not kinds:
        return 0
    if kind == "secHead" or re.fullmatch(r"section (?:header|divider)|章节标题|节标题|章节页",
                                         layout["layout_name"].strip(), re.I):
        return 120 if role == "section" and heading else -1
    if heading and "subTitle" in kinds and role == "cover":
        return 130 if kind == "title" or "ctrTitle" in kinds else 120
    if kind == "title" or "subTitle" in kinds:
        return 70 if role == "cover" and heading else -1
    if not heading:
        return -1
    if pair and bodies >= 2:
        return {"twoObj": 120, "twoTxTwoObj": 115}.get(kind, 105)
    if kind == "titleOnly":
        return 110 if role == "section" else 80
    if bodies:
        return 100 if kind in ("obj", "tx") else 90 if bodies == 1 and kind == "cust" else 60
    return 50


def assign_layouts(options, plan, warnings):
    """Honor a global index pair (including either index alone) as one fixed layout."""
    from delta_migration import semantic_role
    keys = ("master_index", "layout_index")
    profiles = [(semantic_role(page, i), paired_content(page)) for i, page in enumerate(plan["pages"], 1)]

    def choose(scope, targets):
        locks = {key: scope[key] for key in keys if key in scope}
        if any(type(index) is not int or index < 0 for index in locks.values()):
            raise ValueError("Layout and master indices must be nonnegative integers")
        pool = [layout for layout in options if all(layout[key] == val for key, val in locks.items())]
        if not pool:
            raise ValueError(f"No safe compatible slide layout for indices {locks}")

        def preference(layout):
            ranks = [layout_rank(layout, role, pair) for role, pair in targets]
            return min(ranks), sum(ranks), layout["area"], -layout["master_index"], -layout["layout_index"]

        selected = max(pool, key=preference)
        if preference(selected)[0] < 0 and "layout_index" not in locks:
            raise ValueError("No compatible native slide layout or safe Blank fallback for "
                             + ", ".join(sorted({role for role, _ in targets})))
        return selected

    fixed = choose(plan, profiles) if any(key in plan for key in keys) else None
    assigned = []
    for number, (page, (role, pair)) in enumerate(zip(plan["pages"], profiles), 1):
        selected = fixed or choose(page, [(role, pair)])
        reason = ""
        for warning in selected.get("design_warnings", []):
            message = f"{selected['layout_name']}: {warning}"
            if message not in warnings:
                warnings.append(message)
        if selected["blank"] or layout_rank(selected, role, pair) < 0:
            reason = ("Explicit layout selection" if "layout_index" in (plan if fixed else page) else
                      f"No safe native {role} layout with compatible slots")
            if not selected["placeholders"] and selected["layout_type"] != "blank":
                reason += ". Using a custom layout with no placeholders as the Blank fallback"
            warnings.append(f"Page {number}: {reason}. Using {selected['layout_name']}.")
        slots = selected["placeholders"]
        native = next((s["pt"] for s in slots if s["type"] in ("title", "ctrTitle")), 0)
        subtitle = next((s["pt"] for s in slots if s["type"] == "subTitle"), 21)
        target = (max(36, min(54, round(native or 42))) if role == "cover"
                  else max(24, min(36, round(native or 32))))
        assigned.append(dict(selected, page=number, role=role, title_pt=target, fallback_reason=reason,
                             subtitle_pt=max(18, min(24, round(subtitle))), paired=pair))
    return assigned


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
        plan = {k: ctx.case[k] for k in (*STARTER, "source", "master_index", "layout_index")
                if k in ctx.case}
    plan = discover(ctx.sources, plan)
    if not plan.get("template"):
        plan = discover(ctx.sources, plan, inventory_decks(ctx.raw, ctx.sources))
    survey_warnings = list(ctx.identity_warnings)
    if not plan.get("pages") or plan.get("migration"):
        ctx.source(plan.get("source"))
        plan = transfer_plan(ctx.raw, dict(plan, pages=[]), warnings=survey_warnings)
    else:
        survey_warnings.extend(normalize_pages(plan) or [])
    src = ctx.source(plan["template"])
    product = plan.setdefault("product", ctx.case.get("product", preferred_filename(ctx.case, ".pptx", "fit.pptx")))
    if (src.suffix.lower() not in (".pptx", ".potx") or not isinstance(product, str) or product.startswith(".")
            or not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.pptx', product, re.I)):
        raise ValueError("Supply a PPTX template and a standalone product name")
    autofit_conflicts = {}
    protected = template_bytes(ctx, src, plan.get("migration", False), conflicts_out=autofit_conflicts)
    if autofit_conflicts:
        survey_warnings.append(
            "Preserved inherited AutoFit settings in immutable template parts: "
            + ", ".join(sorted(autofit_conflicts))
        )
    deck = design_deck(src)
    w, h = deck.slide_width, deck.slide_height
    if not w or not h or min(w, h) <= 0:
        raise ValueError("Invalid template dimensions")
    options, problems = [], []
    for i, master in enumerate(deck.slide_masters):
        fonts = theme_fonts(master)
        for j, layout in enumerate(master.slide_layouts):
            try:
                data = measure(master, layout, w, h)
                placeholders = [slot_profile(shape, master, fonts) for shape in layout.placeholders]
            except ValueError as exc:
                problems.append(f"{i}/{j} {layout.name}: {exc}")
                continue
            layout_type = layout._element.get("type", "cust")
            options.append(dict(data, master_index=i, layout_index=j, layout_name=layout.name,
                                layout_type=layout_type, blank=layout_type == "blank" or not placeholders,
                                fonts=fonts,
                                slots=len(placeholders), placeholders=placeholders))
    if not options:
        raise ValueError("No compatible slide layout. " + ", ".join(sorted(set(problems))))
    pages = assign_layouts(options, plan, survey_warnings)
    return dict(pages[0], width=w, height=h, protected=protected, autofit_conflicts=autofit_conflicts,
                layout_catalog=options, page_layouts=pages, unavailable_layouts=problems,
                warnings=survey_warnings, plan=plan, started_at=getattr(ctx, "started_at", time.time()),
                template=plan["template"], resource_manifest=bool(ctx.resources.strip()))


if __name__ == "__main__":
    run_stage(1, survey)
