import sys; sys.dont_write_bytecode = True

import argparse
import re
from contextlib import contextmanager
import shutil
import secrets
from pathlib import Path
import csv
import hashlib
import json
from uuid import uuid4

# Support standalone execution and test harnesses loading only this file by path.
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from delivery_contract import allowed_files, case_fields, requested_files, contract_fields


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
                "visual_verified", "passed", "stage", "retained_artifacts", "candidate_checks"}
    if values.keys() & reserved:
        raise ValueError("Contract values cannot replace pipeline evidence or status")
    save(ctx.work / "computed_values.json", values)
    ctx.pin("computed_values.json")
    return values


def unit_hint(column, names, rows):
    """A unique observed unit or an explicit bracketed unit in the heading."""
    found = [name for name in names if name.strip().casefold() in ("unit", "units", "单位")]
    if len(found) == 1:
        values = {row[found[0]].strip() for row in rows if row[found[0]].strip()}
        if len(values) == 1:
            return {"unit_column": found[0], "unit": values.pop()}
        return {"unit_column": found[0]}
    match = re.search(r"[\[(]([^\[\]()]+)[\])]$", column or "")
    return {"unit": match.group(1)} if match else {}


def suggest_link(sheet, columns, rows, value=None):
    """Rank real measurements and sample identifiers. Never synthesize a row key."""
    from itertools import combinations
    from math import isfinite
    identifiers = re.compile(r"(?:^|[_. -])(id|key|code|sample|gauge|station|site|reach|visit|date|time|"
                             r"bottle|batch|transect|round|replicate|year|month|day|timestamp)(?:$|[_. -])"
                             r"|(?:id|code)$|站点|样品|编号|断面|批号|日期|时间", re.I)
    keys = [c for c in columns if identifiers.search(c)]
    numeric = []
    for col in columns:
        if col in keys or col.casefold() in ("unit", "units", "单位", "qc_flag"):
            continue
        for row in rows:
            try:
                x = float(row[col])
            except ValueError:
                continue
            if isfinite(x) and x != -999:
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
            if sample and all(all(key) for key in sample) and len(set(sample)) == len(sample):
                selected = list(combo)
                break
        if selected:
            break
    return {"anchor": sheet, "key": selected or keys, "attach": [], "value": value,
            **unit_hint(value, columns, rows)}


def write_intake(locations, case, sources, issue=""):
    """Write a source-backed proposal, preserving the user's reviewed plan."""
    work = locations.work
    if work.resolve() != work or work.is_symlink():
        raise ValueError("Unsafe intake directory")
    work.mkdir(exist_ok=True, parents=True)
    lines = ["# Catchment input digest", "", "Case — " + str(case.get("case_id", "unassigned")),
             "", "| Input | SHA-256 |", "| --- | --- |"]
    lines.extend("| " + p.replace("|", "\\|") + " | " + sources[p] + " |" for p in sorted(sources))
    lines.extend(["", "## Tables", ""])
    proposals = {}
    inline = case.get("linkage")
    if not issue:
        for label, columns, rows in checked_sources(locations.raw):
            proposal = suggest_link(label, columns, rows)
            proposals[label] = proposal
            lines.append(f"- {label} ({len(rows)} rows) — " + ", ".join(columns))
            if "unit" in proposal:
                lines.append("  Observed unit " + proposal["unit"])
    best = max(proposals.values(), key=lambda q: (bool(q["value"]), bool(q["key"])), default={})
    starter = dict(best)
    if isinstance(inline, dict) and inline.get("anchor") in proposals:
        starter = {**proposals[inline["anchor"]], **inline}
        if starter["value"] != proposals[inline["anchor"]]["value"]:
            for key in ("unit", "unit_column"):
                if key not in inline:
                    starter.pop(key, None)
    lines.extend(["", "Review the sampling key and measurement. Add attachments only after checking their grain.",
                  "", "Contract fields", "", ", ".join(sorted(case_fields(case))) or "None."])
    if issue:
        lines.extend(["", "Input requiring attention", "", issue])
    atomic(work / "basin_digest.md", ("\n".join(lines) + "\n").encode())
    from source_decks import deck_inventory
    decks = deck_inventory(locations.raw)
    if decks:
        starter["deck_inventory"] = decks
    save(work / "basin.starter.json", starter)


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
            write_intake(locations, case, sources)
            print(json.dumps({"step": 1, "inspected": True}))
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
                interim.update(status="partial", uncertainty=[], warnings=payload.get("warnings", []))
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
            if args.build:
                raise SystemExit(2)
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
    """Keep column order, quote SQL identifiers and authorize each query as read-only."""
    from safe_data import read_sql
    options = load(root / "case.json") if (root / "case.json").is_file() else {}
    plan = options.get("linkage", {})
    queries = options.get("sql", plan.get("sql", {}))
    if not isinstance(queries, (list, dict)):
        raise ValueError("Provide sql as a list of queries or a mapping by name")
    if isinstance(queries, dict):
        if "source" in queries and "sql" in queries:
            queries = [queries]
        else:
            queries = [dict(q, name=name) if isinstance(q, dict) else
                       {"source": name.split("::")[0], "name": name.split("::")[-1], "sql": q}
                       for name, q in queries.items()]
    remaining = {q["source"] for q in queries}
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
                        raise ValueError(f"{key} has an unexpected number of fields on line {reader.line_num}")
                    rows.append(dict(zip(names, cells)))
                yield key, names, rows
        elif suffix in (".sqlite3", ".db", ".sqlite"):
            if any(Path(str(path) + side).exists() for side in ("-wal", "-journal")):
                raise ValueError(f"{key} may contain unmerged transactions. Supply a consistent read-only snapshot.")
            remaining.discard(key)
            _, tables = read_sql(path, "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                                        "AND name NOT GLOB 'sqlite_*' ORDER BY name")
            for record in tables:
                table = record["name"]
                names, rows = read_sql(path, 'SELECT * FROM "' + table.replace('"', '""') + '"')
                yield key + "::" + table, names, rows
            for query in queries:
                if query["source"] == key:
                    name = query.get("name", "query")
                    if not isinstance(name, str) or not name.strip() or "::" in name:
                        raise ValueError("Give each query a unique, nonempty name")
                    names, rows = read_sql(path, query["sql"])
                    yield key + "::" + name, names, rows
    if remaining:
        raise ValueError("Query sources missing from the read-only database inventory " + ", ".join(sorted(remaining)))


def checked_sources(root):
    for key, names, rows in sources_in(root):
        if not names or len(names) != len(set(names)) or any(not s.strip() for s in names):
            raise ValueError(f"{key} has missing or duplicate column names")
        yield key, names, rows


def get_tables(root):
    return {key: rows for key, names, rows in checked_sources(root)}



FLOW = "catchment-link"
INTERIM_KEYS = ("sheets", "profiles", "reconciliation", "included", "excluded",
                "primary", "sensitivity", "outlier_keys", "strata", "analyses")
AUTO_FIELDS = {"sample_size": "primary.n", "n": "primary.n", "mean": "primary.mean",
               "n_rows": "primary.n", "cleaned_data": "cleaned", "report_path": "report",
               "outputs": "artifacts", "input_hashes": "sources", "results": "analyses", "estimates": "analyses",
               "p_value": "analyses.0.p", "estimate": "analyses.0.estimate"}


def discover(ctx, previous):
    """Inventory CSV, TSV and read-only SQLite tables, input hashes and runtime conditions."""
    task = read_material(ctx.source("task.md")) if "task.md" in ctx.sources else ""
    resources = "environment/resources.yaml" in ctx.sources
    if resources:
        read_material(ctx.source("environment/resources.yaml"))
    sheets = {}
    for label, header, rows in checked_sources(ctx.raw):
        if label in sheets:
            raise ValueError("Duplicate table identifier " + label)
        sheets[label] = {"header": header, "count": len(rows),
                         "access": ("mode=ro&immutable=1; query_only=ON" if "::" in label
                                    else table_codec(ctx.source(label)))}
    if not sheets:
        raise ValueError("No readable data tables found in the input directory")
    return {"sheets": sheets, "task_length": len(task), "resources_seen": resources}


if __name__ == "__main__":
    run_stage(1, discover)
