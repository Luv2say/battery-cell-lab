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


def write_intake(root, case, sources, issue=""):
    """Produce a read-only inventory and an editable plan in the work area."""
    work = root / "app/work"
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
    record["warnings"] = list(record.get("warnings", []))
    record["uncertainty"] = list(record.get("uncertainty", []))
    record.setdefault("warnings", [])
    inspect_delivery(ctx, record, final)
    routes = {"cleaned_data": "tables.cleaned", "cleaned_file": "tables.cleaned",
              "report_path": "report", "n_rows": "counts.keep", "conflict_count": "counts.conflict",
              "input_count": "source_rows", "outputs": "artifacts"}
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
    def __init__(self, root):
        self.raw = root / "input"
        self.work = root / "app" / "work"
        self.out = root / "app" / "output"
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


def run_stage(step, action, argv=None):
    cli = argparse.ArgumentParser(description=action.__doc__)
    cli.add_argument("--sandbox", default="/", help="Sandbox root containing input and app")
    if step == 1:
        cli.add_argument("--inspect", "--inspect-only", action="store_true", help="Write the digest and starter only")
    if step == 5:
        cli.add_argument("--finalize-values", type=Path, help="JSON object of computed contract fields")
    args = cli.parse_args(argv)
    ctx = None
    try:
        root = Path(args.sandbox).resolve()
        ctx = Campaign(root)
        if step == 1 and args.inspect:
            write_intake(root, ctx.case, snapshot(ctx.raw))
            print(json.dumps({"step": 1, "inspected": True}))
            return
        save(ctx.gate(step), {"step": step, "passed": False, "reason": "Processing"})
        if step == 1:
            checkpoint(ctx, {"progress": "Inspecting sources"})
        ctx.sources = snapshot(ctx.raw)
        if step == 1:
            write_intake(root, ctx.case, ctx.sources)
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
                              "sources": ctx.sources, "parent": parent, "run": uuid4().hex,
                              "pins": ctx.pins, "payload": payload, "seal": seal(payload)})
        print(json.dumps({"step": step, "passed": passed, "status": result["status"]}))
        if not passed:
            raise SystemExit(2)
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        if step == 1:
            # Inspection never changes a gate or an accepted result, even for malformed plans.
            case = ctx.case if ctx else {}
            sources = ctx.sources if ctx else {}
            try:
                try:
                    write_intake(root, case, sources, reason)
                except (TypeError, AttributeError, KeyError, ValueError):
                    write_intake(root, {}, sources, reason)
                if not args.inspect:
                    save(root / "app/work/gate-1.json", {"step": 1, "passed": False, "reason": reason})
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
    reserved = {"origin", "line", "analyte", "reading", "spread", "unit", "qualifier", "raw_zero",
                "raw_reading", "raw_unit", "source_table", "value_field", "unit_field", "context", "qc_block", "decision", "kept_at"}
    if long and long["name"] in keys:
        keys = [k for k in keys if k != long["name"]]
    reserved.update({"value_state", "reading_bound", "bound_operator", "bound_unit", "conflict_group",
                     "completeness", "authority", "source_row"})
    if not keys or reserved.intersection(keys):
        raise ValueError("Sampling keys conflict with reserved output fields or only identify the analyte")
    values, scales = [], set()
    if long:
        values = [long["name"], long["amount"]]
        if "scale" in long:
            scales.add(long["scale"])
    for label, spec in specs.items():
        if not label or not isinstance(spec, dict) or not isinstance(spec.get("to"), str) or not spec["to"]:
            raise ValueError(f"Missing target unit for {label}")
        if any(not isinstance(spec[k], str) or not spec[k].strip() or spec[k].strip() != spec[k]
               for k in ("to", "from") if k in spec):
            raise ValueError(f"Review source and target unit strings for {label}")
        if long and ("column" in spec or "unit_column" in spec):
            raise ValueError("Use long to identify reading and unit columns")
        if set(spec) - {"to", "from", "mass", "floor", "ceiling", "column", "unit_column", "lod", "loq", "uloq"}:
            raise ValueError(f"Unsupported assay rule for {label}")
        if not long:
            values.append(spec.get("column", label))
            if "unit_column" in spec:
                scales.add(spec["unit_column"])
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
            "summary": data.get("summary", False), "reject": reject, "warnings": warnings, "dedup": dedup,
            "date_columns": dates, "allow_zero_sentinel": permit_zero}


DB_SUFFIXES = {".sqlite", ".sqlite3", ".db"}


def sqlite_rows(path, table, inspect_only=False):
    """Enumerate physical tables in a fixed read-only snapshot."""
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")):
        raise ValueError("Provide a consolidated database snapshot without journals")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        tables = [name for name, sql in db.execute("SELECT name,sql FROM sqlite_master WHERE type='table'")
                  if not name.startswith("sqlite_") and sql and sql.upper().startswith("CREATE TABLE")]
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


def catalog(ctx, previous):
    """Register the assay dictionary, sampling grain and original file digests."""
    task = read_material(ctx.source("task.md"))
    if "environment/resources.yaml" in ctx.sources:
        read_material(ctx.source("environment/resources.yaml"))
    manifest = load(ctx.source("case.json"), exact=True)
    if not isinstance(manifest.get("field_routes", {}), dict):
        raise ValueError("field_routes must be a JSON object")
    data = manifest.get("assay", manifest.get("dictionary"))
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
        options = [p for p in ctx.sources if Path(p).suffix.lower() in DB_SUFFIXES | {".csv", ".tsv"}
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
        table = None
        if path.suffix.lower() in DB_SUFFIXES:
            table = sqlite_rows(path, info.get("table"), inspect_only=True)
        elif "table" in info:
            raise ValueError("Only database sources accept a table name")
        feeds.append({"source": info["source"], "codec": info.get("codec", "auto"), "table": table,
                      "separator": delimiter, "fix_mojibake": info.get("fix_mojibake", True)})
    if len({item["source"] for item in feeds}) != len(feeds):
        raise ValueError("A data file was registered twice")
    return {"feeds": feeds, "rules": rules, "task_length": len(task), "warnings": rules["warnings"],
            "resources_seen": "environment/resources.yaml" in ctx.sources}


if __name__ == "__main__":
    run_stage(1, catalog)
