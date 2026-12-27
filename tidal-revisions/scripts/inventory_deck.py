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
from io import BytesIO
from uuid import uuid4

# Receipts can also be loaded by path outside the scripts directory.
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from delivery_contract import allowed_files, case_fields, contract_fields, requested_files
from slide_inputs import image_sources, material_sources, normalize_pages, pdf_sources, tabular_sources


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


PLAN_TOPIC = ('revision', 'tidal')
STARTER = {'source': '', 'mode': 'edit', 'product': 'revised.pptx', 'render': 'auto', 'changes': []}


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
                "visual_verified", "passed", "stage", "retained_artifacts", "candidate_checks",
                "file_integrity_passed", "factual_verification_status", "compliance_checks", "exceptions",
                "claims", "review_items", "review_required", "unverified_claims", "stale_value_findings",
                "workorder_checks", "editable_source", "export_artifact", "content_map", "bounds_check"}
    if values.keys() & reserved:
        raise ValueError("Contract values cannot replace pipeline evidence or status")
    save(ctx.work / "computed_values.json", values)
    ctx.pin("computed_values.json")
    return values


def revision_plan(settings, paths):
    if not isinstance(settings, dict):
        raise ValueError("The revision plan must be a JSON object")
    plan = dict(settings)
    if "target_template" in plan and "template" not in plan:
        plan["template"] = plan.pop("target_template")
    plan.setdefault("mode", "new" if plan.get("pages") else "edit")
    plan.setdefault("product", STARTER["product"])
    plan.setdefault("render", "auto")
    if plan["mode"] == "edit" and not plan.get("source"):
        decks = [name for name in paths if name.lower().endswith(".pptx")]
        explicit = next((plan[k] for k in ("source_deck", "starting_deck", "file", "data", "deck")
                         if plan.get(k)), None)
        if explicit or len(decks) == 1:
            plan["source"] = explicit or decks[0]
    return plan


def slide_title(page):
    texts = [s for s in walk_shapes(page["shapes"]) if s.get("text", "").strip()]
    heading = next((s for s in texts if s.get("placeholder", {}).get("type") in ("title", "ctrTitle")), None)
    if heading or texts:
        return (heading or texts[0])["text"].strip().splitlines()[0]
    return next((s["name"] for s in page["shapes"] if s.get("name")), page["part"])


def write_intake(locations, case, sources, issue="", inspect_only=False):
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
    settings = case.get(plan_name)
    if not isinstance(settings, dict):
        settings = {k: case[k] for k in (*STARTER, "pages", "order", "source_deck", "starting_deck",
                                        "template", "target_template", "claims", "workorder_checks",
                                        "allow_no_op", "append_pages", "target_duration_minutes",
                                        "target_duration_seconds", "audience", "page_sources") if k in case}
    starter = revision_plan(settings, paths)
    inventory = inspect_inputs(locations.raw, sources, starter.get("source"))
    starter["material_sources"] = inventory["material_sources"]
    if inventory.get("pdf_sources"):
        starter["pdf_sources"] = inventory["pdf_sources"]
    if inventory.get("image_sources"):
        starter["image_sources"] = inventory["image_sources"]
    if starter.get("mode") == "edit":
        if starter.get("source") not in inventory["decks"] and inventory["source"]:
            starter["source"] = inventory["source"]
        starter.setdefault("changes", [])
        if inventory["pages"]:
            starter.setdefault("order", [p["page"] for p in inventory["pages"]])
    if inventory["decks"]:
        starter["slide_inventory"] = {
            filename: [{"page": p["page"], "title": slide_title(p), "part": p["part"]}
                       for p in deck["pages"]]
            for filename, deck in inventory["decks"].items()
        }
        starter["deck_layouts"] = {filename: deck.get("layouts", []) for filename, deck in inventory["decks"].items()}
        media_index = {filename: deck.get("media", []) for filename, deck in inventory["decks"].items() if deck.get("media")}
        if media_index:
            starter["deck_media"] = media_index
    # A second inspection must not overwrite a pinned inventory from a running audit.
    name = "tidal.inventory.json" if inspect_only and (work / "gate-1.json").is_file() else "inventory.json"
    save(work / name, inventory)
    lines.extend(inventory_summary(inventory, name))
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
    # An optional export warning belongs to this receipt, never mutate a sealed audit payload.
    record["warnings"] = list(record.get("warnings", []))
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
    if final and "exceptions" in record:
        record["exceptions"] = list(dict.fromkeys(record["exceptions"] + record["uncertainty"]))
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


def version_path(ctx, name):
    """Allow ordinary files within the version directory only."""
    folder = ctx.work / "versions"
    if folder.is_symlink() or folder.resolve() != folder:
        raise ValueError("Version directory redirects to another location")
    folder.mkdir(exist_ok=True)
    if not re.fullmatch(r"(?:v[01]\.(?:json|pptx)|rejected-[0-9a-f]{32}\.pptx)", name):
        raise ValueError("Invalid snapshot name")
    path = folder / name
    if path.is_symlink() or path.resolve() != path or (path.exists() and not path.is_file()):
        raise ValueError("Unexpected version path")
    return path


def rotate_versions(ctx):
    """Isolate the previous snapshot when starting a new source inventory."""
    paths = [version_path(ctx, name) for name in ("v0.json", "v0.pptx", "v1.json", "v1.pptx")]
    if any(path.exists() for path in paths):
        folder = paths[0].parent / ("previous-" + uuid4().hex)
        folder.mkdir()
        for path in paths:
            if path.exists():
                path.replace(folder / path.name)


def record_version(ctx, step, payload):
    base = payload if step == 1 else ctx.prior(1)
    plan = base["plan"]
    source = plan.get("source")
    label = "v0" if step == 1 else "v1"
    if step == 1:
        rotate_versions(ctx)
    name = label + ".pptx"
    expected = ctx.sources.get(source) if step == 1 else payload["deck_sha256"]
    if expected:
        current = ctx.work / ("v0.pptx" if step == 1 else "revised.pptx")
        data = current.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("Snapshot differs from the audited deck")
        target = version_path(ctx, name)
        atomic(target, data)
        if digest(target) != expected:
            raise ValueError("Snapshot did not survive readback")
    info = {"version": label, "case_id": ctx.case["case_id"], "mode": plan["mode"],
            "source": source, "source_sha256": ctx.sources.get(source), "plan_sha256": seal(plan),
            "file": name if expected else None, "sha256": expected, "step": step,
            "pages": [row["sha256"] for row in payload["pages"]]}
    if step == 4:
        info["preview_mode"] = payload["render_mode"]
        info["audit_sha256"] = digest(ctx.work / "revision_audit.json")
    save(version_path(ctx, label + ".json"), info)
    return info


def validate_version(ctx, gate):
    step = gate["step"]
    label = "v0" if step == 1 else "v1"
    info = load(version_path(ctx, label + ".json"))
    base = ctx.prior(1)
    plan = base["plan"]
    expected = gate["sources"].get(plan.get("source")) if step == 1 else gate["payload"]["deck_sha256"]
    if (gate.get("version") != info or info.get("version") != label or info.get("sha256") != expected
            or info.get("plan_sha256") != seal(plan) or info.get("case_id") != ctx.case["case_id"]
            or info.get("pages") != [row["sha256"] for row in gate["payload"]["pages"]]):
        raise ValueError("Version metadata differs from this run " + label)
    if expected and digest(version_path(ctx, label + ".pptx")) != expected:
        raise ValueError("Version digest mismatch " + label)


def rollback_draft(ctx, step):
    """Restore only the working deck. Never publish a backup as a deliverable."""
    outcome = {"step": step, "restored": False, "version": None}
    try:
        first = load(ctx.gate(1))
        if (first.get("skill") != FLOW or not first.get("passed") or first.get("step") != 1
                or first.get("case_id") != ctx.case["case_id"] or first.get("seal") != seal(first["payload"])):
            raise ValueError("No trusted source registration for this run")
        plan = first["payload"]["plan"]
        draft = ctx.work / "revised.pptx"
        if draft.is_symlink() or draft.resolve() != draft:
            raise ValueError("Cannot restore a working copy through a link")
        if plan["mode"] == "edit":
            expected = first["sources"][plan["source"]]
            if first["pins"].get("v0.pptx") != expected:
                raise ValueError("Source digest disagrees with stage one")
            paths = [version_path(ctx, "v0.pptx"), ctx.work / "v0.pptx"]
            label = "v0"
        else:
            # New decks have no v0. A publication failure can restore the audited v1.
            if step < FINAL:
                if draft.is_file():
                    target = version_path(ctx, "rejected-" + uuid4().hex + ".pptx")
                    draft.replace(target)
                    outcome["quarantined"] = target.name
                outcome["reason"] = "A new deck has no original. The unverified candidate is excluded from the working set."
                return outcome
            checked = load(ctx.gate(4))
            if (not checked.get("passed") or checked.get("skill") != FLOW
                    or checked.get("sources") != first["sources"] or checked.get("step") != 4
                    or checked.get("seal") != seal(checked["payload"])):
                raise ValueError("No audited revision for this run")
            validate_version(ctx, checked)
            expected = checked["payload"]["deck_sha256"]
            paths, label = [version_path(ctx, "v1.pptx")], "v1"
        for source in paths:
            if source.is_file() and not source.is_symlink() and source.resolve() == source:
                data = source.read_bytes()
                if hashlib.sha256(data).hexdigest() == expected:
                    atomic(draft, data)
                    if digest(draft) != expected:
                        raise ValueError("Restored deck digest mismatch")
                    return dict(outcome, restored=True, version=label, sha256=expected)
        raise ValueError("No restorable copy matches the recorded digest")
    except (KeyError, TypeError, ValueError, OSError) as error:
        outcome["reason"] = str(error)
        return outcome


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


def resume_mapping(ctx, failed):
    """Resume only the exact audited candidate that a mapping failure rolled back."""
    rollback = failed.get("rollback", {})
    if not (failed.get("needs_agent_mapping") and rollback.get("restored")
            and rollback.get("version") == "v0" and failed.get("step") == FINAL
            and failed.get("passed") is False and failed.get("sources") == ctx.sources
            and failed.get("case_id") == ctx.case["case_id"] and failed.get("skill") == FLOW
            and failed.get("parent") == digest(ctx.gate(4))):
        return
    original, audited = load(ctx.gate(1)), load(ctx.gate(4))
    for gate in (original, audited):
        if (gate.get("passed") is not True or gate.get("sources") != ctx.sources
                or gate.get("seal") != seal(gate["payload"])):
            raise ValueError("The saved deck no longer matches the audited run")
        validate_version(ctx, gate)
    path = ctx.work / "revised.pptx"
    source_hash = ctx.sources[original["payload"]["plan"]["source"]]
    if path.is_symlink() or digest(path) != source_hash or rollback.get("sha256") != source_hash:
        raise ValueError("The restored working deck changed before finalization")
    candidate = version_path(ctx, "v1.pptx").read_bytes()
    if hashlib.sha256(candidate).hexdigest() != audited["payload"]["deck_sha256"]:
        raise ValueError("The audited revision changed during recovery")
    atomic(path, candidate)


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


PLAN_FILE = 'revision.json'
STAGES = (
    ('inventory_deck', 'scan'),
    ('apply_changes', 'apply'),
    ('tile_previews', 'preview'),
    ('audit_revision', 'audit'),
    ('audit_revision', 'publish'),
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
        mode.add_argument("--inspect", "--inspect-only", action="store_true",
                         help="Inspect all slide objects, chart caches and workbooks without changing gates")
    if step in (1, 5):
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
            ctx.sources = snapshot(ctx.raw)
            write_intake(locations, ctx.case, ctx.sources, inspect_only=True)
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
        retry = load(ctx.gate(FINAL)) if step == FINAL and options is None and ctx.gate(FINAL).is_file() else {}
        save(ctx.gate(step), {"step": step, "passed": False, "reason": "Processing"})
        if step == 1:
            checkpoint(ctx, {"progress": "Inspecting sources"})
        ctx.sources = snapshot(ctx.raw)
        if step == 1:
            write_intake(locations, ctx.case, ctx.sources)
        if step == 5:
            ctx.values = contract_values(ctx, args.finalize_values)
            resume_mapping(ctx, retry)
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
            if index in (1, 4):
                validate_version(ctx, gate)
            previous, parent = gate["payload"], digest(path)
            for name, expected in gate["pins"].items():
                ctx.pin(name)
                if ctx.pins[name] != expected:
                    raise ValueError("Intermediate digest mismatch " + name)
        if step > 1:
            verify_backups(ctx, ctx.prior(1))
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
                from tidal_hydro_evidence import finalize
                extras = ['revision.json', 'field_routes.json']
                finalize(ctx, payload, ['inventory_deck.py', 'apply_changes.py', 'tile_previews.py', 'audit_revision.py'], extras)
                if "evidence_map.json" not in payload["artifacts"]:
                    payload.pop("evidence_map", None)
                if "reproduce.py" in payload["artifacts"]:
                    payload["reproduce"] = "reproduce.py"
                result = checkpoint(ctx, payload, final=True)
        if getattr(ctx, "restored", None):
            result["retained_artifacts"] = ctx.restored
            result["candidate_checks"] = result.pop("artifact_checks", {})
            result.update(artifacts=[], all_present=False)
            result["uncertainty"].append("Previous accepted files retained because the candidate failed verification")
            save(ctx.out / "result.json", result)
        passed = step < FINAL or result["status"] == "completed"
        detail = {}
        if passed and step in (1, 4):
            detail["version"] = record_version(ctx, step, payload)
        if not passed:
            detail["needs_agent_mapping"] = result.get("needs_agent_mapping", [])
            detail["rollback"] = rollback_draft(ctx, step)
            result.update(detail)
            save(ctx.out / "result.json", result)
        save(ctx.gate(step), {**detail, "step": step, "case_id": ctx.case["case_id"], "passed": passed,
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
                    write_intake(locations, case, sources, reason, inspect_only=args.inspect)
                except (TypeError, AttributeError, KeyError, ValueError):
                    write_intake(locations, {}, sources, reason, inspect_only=args.inspect)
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
            detail = {"rollback": rollback_draft(ctx, step)} if 2 <= step <= FINAL else {}
            save(ctx.gate(step), {**detail, "step": step, "passed": False, "reason": reason})
            failed = getattr(ctx, "audit_failure", {})
            if step in (3, 4, 5) and not failed:
                failed = {"file_integrity_passed": False, "factual_verification_status": "not_applicable",
                          "exceptions": [reason], "warnings": []}
            checkpoint(ctx, {**detail, **failed, "uncertainty": [reason]})
        print(reason, file=sys.stderr)
        raise SystemExit(2)


import posixpath
import xml.etree.ElementTree as ET


def unquote(value):
    """Read UTF-8 percent escapes in local OOXML package relationships."""
    raw = re.sub(rb"%([0-9a-fA-F]{2})", lambda m: bytes([int(m[1], 16)]), value.encode("utf-8"))
    return raw.decode("utf-8")

from zipfile import BadZipFile, ZipFile


NS = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
      "x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
RID = "{" + NS["r"] + "}"


def relationships_path(part):
    folder, tail = posixpath.split(part)
    return posixpath.join(folder, "_rels", tail + ".rels")


def target_path(part, target):
    value = unquote(target.split("#", 1)[0])
    name = posixpath.normpath(posixpath.join(posixpath.dirname(part), value)).lstrip("/")
    if not name or name.startswith("../") or "\\" in name:
        raise ValueError("Package part reference escapes the deck")
    return name


def links(package, part):
    path = relationships_path(part)
    mapping = {}
    if path in package.namelist():
        for rel in ET.fromstring(package.read(path)):
            key = rel.get("Id")
            if key in mapping or not key:
                raise ValueError("Missing or duplicate relationship ID")
            if rel.get("TargetMode") != "External":
                name = target_path(part, rel.get("Target"))
                if name not in package.namelist():
                    raise ValueError("Missing relationship target " + name)
                mapping[key] = (rel.get("Type").split("/")[-1], name)
    return mapping


def slide_order(package):
    index = "ppt/presentation.xml"
    refs = links(package, index)
    nodes = ET.fromstring(package.read(index)).findall("p:sldIdLst/p:sldId", NS)
    order = []
    for entry in nodes:
        kind, target = refs[entry.get(RID + "id")]
        if kind != "slide" or target in order:
            raise ValueError("Invalid or duplicate slide in presentation order")
        order.append(target)
    return order


FLOW = "tidal-revisions"
FINAL = 5
INTERIM_KEYS = ("mode", "page_count", "order", "removed", "reason", "unchanged_count",
                "file_integrity_passed", "factual_verification_status", "review_required", "exceptions",
                "compliance_checks", "unverified_claims", "review_items", "stale_value_findings")
AUTO_FIELDS = {"outputs": "artifacts", "output_file": "deck", "presentation": "deck",
               "slide_count": "page_count", "slides": "pages", "edit_log": "changes",
               "minimum_contrast": "min_contrast", "editable_source": "deck", "export_artifact": "deck_pdf",
               "content_map": "content_map", "compliance_checks": "compliance_checks", "exceptions": "exceptions",
               "slide_plan": "slide_plan", "plan": "slide_plan", "claim_source_map": "evidence_map",
               "claim_source": "evidence_map", "change_log": "change_log", "time_budget": "time_budget",
               "overview": "overview"}


def page_copy(ctx, part):
    folder = ctx.work / "v0"
    if folder.is_symlink() or folder.resolve() != folder:
        raise ValueError("The original backup directory is redirected")
    folder.mkdir(exist_ok=True)
    if not re.fullmatch(r"ppt/slides/slide[0-9]+\.xml", part):
        raise ValueError("Unexpected OOXML name for the source slide")
    path = folder / posixpath.basename(part)
    if path.is_symlink():
        raise ValueError("The source backup cannot be a link")
    return path


def read_text(body):
    if body is None:
        return ""
    lines = []
    for para in body.findall("a:p", NS):
        chunks = []
        for node in para:
            if node.tag in ("{" + NS["a"] + "}r", "{" + NS["a"] + "}fld"):
                chunks.append(node.findtext("a:t", "", NS))
            elif node.tag == "{" + NS["a"] + "}br":
                chunks.append("\n")
        lines.append("".join(chunks))
    return "\n".join(lines)


def cached(parent, branch):
    return [pt.findtext("c:v", "", NS) for pt in parent.findall(branch + "/.//c:pt", NS)]


def shape_record(node, package, refs, parents=()):
    meta = node.find("./*/p:cNvPr", NS)
    record = {"shape_id": int(meta.get("id")), "name": meta.get("name"),
              "kind": node.tag.split("}")[-1]}
    path = (*parents, record["shape_id"])
    record["shape_path"] = list(path)
    transform = node.find("./*/a:xfrm", NS)
    if transform is None:
        transform = node.find("p:xfrm", NS)
    if transform is not None:
        record["transform_emu"] = {item.tag.split("}")[-1]: dict(item.attrib) for item in transform}
    placeholder = node.find("./*/p:nvPr/p:ph", NS)
    if placeholder is not None:
        record["placeholder"] = dict(placeholder.attrib)
    if record["kind"] == "grpSp":
        record["children"] = [shape_record(child, package, refs, path) for child in node
                              if child.find("./*/p:cNvPr", NS) is not None]
        return record
    body = node.find("p:txBody", NS)
    if body is not None:
        record.update(text=read_text(body),
                      dynamic_fields=[{"type": fld.get("type"), "value": fld.findtext("a:t", "", NS)}
                                      for fld in body.findall(".//a:fld", NS)])
    table = node.find(".//a:tbl", NS)
    chart = node.find(".//c:chart", NS)
    if table is not None:
        record.update(kind="table", rows=[[read_text(tc.find("a:txBody", NS))
                                           for tc in row.findall("a:tc", NS)]
                                          for row in table.findall("a:tr", NS)])
        record["cells"] = [{"row": i, "column": j, "text": record["rows"][i][j], **cell.attrib}
                           for i, row in enumerate(table.findall("a:tr", NS))
                           for j, cell in enumerate(row.findall("a:tc", NS))]
    if chart is not None:
        kind, name = refs[chart.get(RID + "id")]
        if kind != "chart":
            raise ValueError("Chart relationship type mismatch")
        root = ET.fromstring(package.read(name))
        captions = []
        for node in root.findall(".//c:title/c:tx", NS) + root.findall(".//c:dLbl/c:tx", NS):
            caption = read_text(node.find("c:rich", NS)) or " ".join(
                v.text or "" for v in node.findall(".//c:pt/c:v", NS))
            if caption.strip():
                captions.append(caption)
        if captions:
            record["captions"] = captions
        series = []
        for s in root.findall(".//c:ser", NS):
            labels = cached(s, "c:tx")
            cache = {}
            for branch in ("tx", "cat", "val", "xVal", "yVal", "bubbleSize"):
                data = s.find("c:" + branch, NS)
                if data is None:
                    continue
                cache[branch] = {"formula": data.findtext(".//c:f", None, NS),
                                 "points": [{"index": pt.get("idx"), "value": pt.findtext("c:v", "", NS)}
                                            for pt in data.findall(".//c:pt", NS)]}
            series.append({"name": labels[0] if labels else s.findtext("c:tx/c:v", "", NS),
                           "categories": cached(s, "c:cat") or cached(s, "c:xVal"),
                           "values": cached(s, "c:val") or cached(s, "c:yVal"), "cache": cache})
        chart_links = links(package, name)
        record.update(kind="chart", series=series, chart_part=name,
                      chart_types=[item.tag.split("}")[-1] for item in root.findall(".//c:plotArea/*", NS)
                                   if item.tag.endswith("Chart")],
                      chart_sha256=hashlib.sha256(package.read(name)).hexdigest(),
                      workbooks=[part for kind, part in chart_links.values()
                                 if kind == "package" and part.lower().endswith(".xlsx")])
    return record


def inspect_pages(package):
    pages = []
    for index, part in enumerate(slide_order(package), 1):
        raw = package.read(part)
        root, refs = ET.fromstring(raw), links(package, part)
        shapes = [shape_record(node, package, refs) for node in root.find("p:cSld/p:spTree", NS)
                  if node.find("./*/p:cNvPr", NS) is not None]
        if len({s["shape_id"] for s in shapes}) != len(shapes):
            raise ValueError(f"Duplicate shape identifier on slide {index}")
        notes = []
        notes_part = None
        for kind, target in refs.values():
            if kind == "notesSlide":
                if notes_part:
                    raise ValueError(f"Multiple speaker note parts on monitoring slide {index}")
                notes_part = target
                tree = ET.fromstring(package.read(target))
                notes.extend(read_text(obj.find("p:txBody", NS)) for obj in tree.findall(".//p:sp", NS)
                             if obj.find(".//p:ph[@type='body']", NS) is not None)
        pages.append({"page": index, "part": part, "sha256": hashlib.sha256(raw).hexdigest(),
                      "shapes": shapes, "notes": "\n".join(notes), "notes_part": notes_part})
    return pages


def walk_shapes(shapes):
    for shape in shapes:
        yield shape
        yield from walk_shapes(shape.get("children", []))


def workbook_inventory(data):
    """Read cached values and formula text directly, including hidden sheets. Never evaluate formulas."""
    result = {"sha256": hashlib.sha256(data).hexdigest(), "sheets": []}
    with ZipFile(BytesIO(data)) as book:
        path = "xl/workbook.xml"
        root = ET.fromstring(book.read(path))
        refs = links(book, path)
        shared = []
        if "xl/sharedStrings.xml" in book.namelist():
            strings = ET.fromstring(book.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in entry.findall(".//x:t", NS))
                      for entry in strings.findall("x:si", NS)]
        for tab in root.findall("x:sheets/x:sheet", NS):
            kind, part = refs[tab.get(RID + "id")]
            sheet = {"name": tab.get("name"), "state": tab.get("state", "visible"),
                     "part": part, "type": kind, "cells": {}}
            result["sheets"].append(sheet)
            root_sheet = ET.fromstring(book.read(part))
            for node in root_sheet.findall("x:sheetData/x:row/x:c", NS):
                key, cell_type = node.get("r"), node.get("t", "n")
                if not key or key in sheet["cells"]:
                    raise ValueError("Invalid or repeated worksheet address")
                value = node.findtext("x:v", None, NS)
                if cell_type == "s":
                    if not value or not value.isdigit() or int(value) >= len(shared):
                        raise ValueError("Invalid shared string index")
                    value = shared[int(value)]
                elif cell_type == "inlineStr":
                    value = "".join(t.text or "" for t in node.findall("x:is//x:t", NS))
                sheet["cells"][key] = {"type": cell_type, "value": value,
                                       "formula": node.findtext("x:f", None, NS)}
    return result


def deck_layouts(package):
    """List zero-based layout entries across all slide masters in presentation order."""
    main = "ppt/presentation.xml"
    refs = links(package, main)
    layouts = []
    for master_id in ET.fromstring(package.read(main)).findall("p:sldMasterIdLst/p:sldMasterId", NS):
        kind, master = refs[master_id.get(RID + "id")]
        if kind != "slideMaster":
            continue
        master_refs = links(package, master)
        for entry in ET.fromstring(package.read(master)).findall("p:sldLayoutIdLst/p:sldLayoutId", NS):
            lkind, part = master_refs[entry.get(RID + "id")]
            if lkind != "slideLayout":
                continue
            tree = ET.fromstring(package.read(part))
            csld = tree.find("p:cSld", NS)
            phs = [ph.get("type", "obj") for ph in tree.findall(".//p:ph", NS)]
            layouts.append({"index": len(layouts), "part": part,
                            "name": csld.get("name", "") if csld is not None else "",
                            "type": tree.get("type", ""), "placeholders": phs})
    return layouts


def deck_media(package, deck_name, pages):
    """Index embedded raster figures on slides so adaptation workflows can reuse them."""
    by_part = {}
    for page in pages:
        for kind, target in links(package, page["part"]).values():
            if kind == "image" and target.lower().endswith((".png", ".jpg", ".jpeg")):
                by_part.setdefault(target, []).append(page["page"])
    items = []
    for target, page_nums in sorted(by_part.items()):
        items.append({"ref": f"{deck_name}!{target}", "part": target,
                      "pages": page_nums, "bytes": len(package.read(target))})
    return items


def inspect_inputs(raw, sources, preferred):
    """Index every deck, workbook, PDF, figure and material file without mutating inputs."""
    decks, workbooks, warnings = {}, {}, []
    errors = (OSError, BadZipFile, ET.ParseError, ValueError, KeyError, IndexError, TypeError, AttributeError)

    def register(name, data, deck=None, part=None):
        try:
            workbooks[name] = dict(workbook_inventory(data), deck=deck, part=part)
        except errors as exc:
            warnings.append({"source": name, "reason": str(exc)})

    for name in sorted(sources):
        path = raw / name
        if name.lower().endswith(".xlsx"):
            register(name, path.read_bytes())
        elif name.lower().endswith((".pptx", ".potx")):
            try:
                with ZipFile(path) as package:
                    pages = inspect_pages(package)
                    size = ET.fromstring(package.read("ppt/presentation.xml")).find("p:sldSz", NS)
                    decks[name] = {"sha256": sources[name], "pages": pages,
                                   "layouts": deck_layouts(package),
                                   "media": deck_media(package, name, pages),
                                   "canvas_emu": dict(size.attrib) if size is not None else {}}
                    for part in package.namelist():
                        if part.lower().endswith(".xlsx"):
                            register(name + "!" + part, package.read(part), name, part)
            except errors as exc:
                warnings.append({"source": name, "reason": str(exc)})
    source = preferred if isinstance(preferred, str) and preferred in decks else None
    candidates = [name for name in decks if name.lower().endswith(".pptx")]
    if source is None and len(candidates) == 1:
        source = candidates[0]
    return {"source": source, "pages": decks.get(source, {}).get("pages", []),
            "decks": decks, "workbooks": workbooks, "warnings": warnings,
            "material_sources": material_sources(raw, sources, read_material),
            "pdf_sources": pdf_sources(raw, sorted(sources)),
            "image_sources": image_sources(raw, sorted(sources))}


def inventory_summary(inventory, file_name):
    lines = ["", "## Source materials and work orders", ""]
    for item in inventory["material_sources"]:
        lines.append(f"- {item['file']} · {len(item['segments'])} indexed passages")
        if "warning" in item:
            lines.append("  - Review " + item["warning"])
        for field, value in item["metadata"].items():
            lines.append(f"  - {field} — {value}")
        for segment in item["segments"][:3]:
            lines.append(f"  - {segment['locator']} · {segment['text']}")
    if inventory.get("pdf_sources"):
        lines.extend(["", "## PDF source documents", ""])
        for doc in inventory["pdf_sources"]:
            lines.append(f"- {doc['file']} · {doc['page_count']} pages")
            if "warning" in doc:
                lines.append("  - Review " + doc["warning"])
            for page in doc.get("pages", [])[:3]:
                lines.append(f"  - {page['locator']} · {page['text']}")
    if inventory.get("image_sources"):
        lines.extend(["", "## Supplied image figures", ""])
        for img in inventory["image_sources"]:
            if "warning" in img:
                lines.append(f"- {img['file']} · Review {img['warning']}")
            else:
                lines.append(f"- {img['file']} · {img['width']}x{img['height']} (AR {img['aspect_ratio']})")
    lines.extend(["", "## Slide objects and workbook inventory", "",
                  "Complete shape paths, table cells, chart caches and worksheet addresses are in " + file_name + "."])
    for name, deck in inventory["decks"].items():
        lines.extend(["", "### " + name, ""])
        if deck["canvas_emu"]:
            lines.append("- Canvas (EMU) " + str(deck["canvas_emu"]))
        if deck.get("layouts"):
            layout_names = ", ".join(f"{l['index']}:{l['name'] or l['type'] or 'layout'}" for l in deck["layouts"][:12])
            lines.append("- Layouts: " + layout_names)
        if deck.get("media"):
            lines.append("- Embedded figures: " + ", ".join(f"{m['ref']} (p.{m['pages']})" for m in deck["media"][:10]))
        for page in deck["pages"]:
            lines.append(f"- Page {page['page']} ({page['part']})")
            if page["notes"]:
                lines.append("  - Speaker notes · " + page["notes"].replace("\n", " / "))
            for obj in walk_shapes(page["shapes"]):
                label = "/".join(map(str, obj["shape_path"]))
                prefix = f"  - Shape {label} · {obj['name']} · {obj['kind']}"
                lines.append(prefix + (" · " + obj["text"].replace("\n", " / ") if obj.get("text") else ""))
                for index, row in enumerate(obj.get("rows", [])):
                    lines.append(f"    - Row {index} · " + " | ".join(v.replace("\n", " / ") for v in row))
                for series in obj.get("series", []):
                    lines.append("    - " + series["name"] + " · categories " + ", ".join(series["categories"])
                                 + " · values " + ", ".join(series["values"]))
    for name, workbook in inventory["workbooks"].items():
        lines.extend(["", "### XLSX " + name, ""])
        for sheet in workbook["sheets"]:
            lines.append(f"- {sheet['name']} · {len(sheet['cells'])} cells · {sheet['state']}")
    lines.extend("- Review " + row["source"] + " · " + row["reason"] for row in inventory["warnings"])
    return lines


def verify_backups(ctx, base):
    if base["plan"]["mode"] == "edit":
        for item in base["pages"]:
            if digest(page_copy(ctx, item["part"])) != item["sha256"]:
                raise ValueError("Invalid slide backup " + item["part"])


def validate_image_ref(ctx, ref):
    """Validate an input PNG/JPEG file or an embedded ppt/media/* figure inside a source PPTX."""
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError("Image reference must be a non-empty relative path")
    ref = ref.removeprefix("/input/")
    if "!" in ref:
        deck_name, inner = ref.split("!", 1)
        if deck_name not in ctx.sources or not deck_name.lower().endswith((".pptx", ".potx")):
            raise ValueError("Unknown source presentation for embedded image " + ref)
        if not inner.startswith("ppt/media/") or not inner.lower().endswith((".png", ".jpg", ".jpeg")):
            raise ValueError("Embedded image reference must target a PNG/JPEG under ppt/media/")
        with ZipFile(ctx.source(deck_name)) as archive:
            if inner not in archive.namelist():
                raise ValueError("Embedded image part not found: " + ref)
        return ref
    if ref not in ctx.sources or not ref.lower().endswith((".png", ".jpg", ".jpeg")):
        raise ValueError("Image path must reference a supplied PNG/JPEG input file: " + ref)
    return ref


def validate_page_extras(ctx, page, max_layouts=None):
    if "layout_index" in page:
        if max_layouts is None or type(page["layout_index"]) is not int or not 0 <= page["layout_index"] < max_layouts:
            raise ValueError("Use a valid zero-based layout_index for the supplied template or deck")
    if "image" in page:
        img = page["image"]
        if not isinstance(img, dict) or not img.get("path"):
            raise ValueError("Page image must specify a valid path")
        img["path"] = validate_image_ref(ctx, img["path"])
        if "caption" in img and (not isinstance(img["caption"], str) or not img["caption"].strip()):
            raise ValueError("Image caption must be a non-empty string")
    if "columns" in page:
        cols = page["columns"]
        if not isinstance(cols, list) or len(cols) != 2 or any(not isinstance(c, dict) for c in cols):
            raise ValueError("Page columns must be a two-item list of column objects")
    if "metrics" in page:
        metrics = page["metrics"]
        if not isinstance(metrics, list) or not 1 <= len(metrics) <= 4 or any(not isinstance(m, dict) for m in metrics):
            raise ValueError("Page metrics must contain 1 to 4 metric card objects")


def scan(ctx, prior):
    """Inventory slides, shapes and measurements. Preserve the source package and each slide XML."""
    pending = False
    if "revision" in ctx.case:
        plan = ctx.case["revision"]
    elif (ctx.work / "revision.json").exists():
        ctx.pin("revision.json")
        plan = load(ctx.work / "revision.json")
    else:
        decks = [name for name in ctx.sources if name.lower().endswith(".pptx")]
        if len(decks) != 1:
            raise ValueError("Specify a new deck or a unique source in revision.json")
        plan, pending = {"mode": "edit", "source": decks[0]}, True
    plan = revision_plan(plan, ctx.sources)
    if plan.get("mode") not in ("edit", "new"):
        raise ValueError("Choose edit or new explicitly")
    product = plan.setdefault("product", "revised.pptx")
    if (not isinstance(product, str) or product.startswith(".") or
            not re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.pptx', product, re.I)):
        raise ValueError("Use a standalone PPTX product name")
    if plan.setdefault("render", "auto") not in ("auto", "required", "wireframe"):
        raise ValueError("Unknown preview mode")
    for field in ("claims", "workorder_checks"):
        rows = plan.get(field, [])
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError(f"Provide {field} as a list of records")
    pages, order = [], []
    if plan["mode"] == "edit":
        original = ctx.source(plan.get("source"))
        if original.suffix.lower() != ".pptx" or "pages" in plan or "template" in plan:
            raise ValueError("Edit mode requires a source PPTX without a new-page plan")
        atomic(ctx.work / "v0.pptx", original.read_bytes())
        ctx.pin("v0.pptx")
        with ZipFile(original) as package:
            if len(package.namelist()) != len(set(package.namelist())) or package.testzip():
                raise ValueError("Corrupt deck or duplicate package part")
            pages = inspect_pages(package)
            source_layouts = deck_layouts(package)
            for rec in pages:
                part = rec["part"]
                atomic(page_copy(ctx, part), package.read(part))
                order.append(part)
        inventory = load(ctx.work / "inventory.json")
        inventory.update(pages=pages, source=plan["source"])
        save(ctx.work / "inventory.json", inventory)
        ctx.pin("inventory.json")
        if pending:
            raise ValueError("Complete revision.json from inventory.json and repeat intake")
        selection = plan.setdefault("order", list(range(1, len(order) + 1)))
        if (not isinstance(selection, list) or not selection or
                any(type(i) is not int or i < 1 or i > len(order) for i in selection)
                or len(set(selection)) != len(selection)):
            raise ValueError("Use a nonempty order of unique source slide numbers")
        operations = plan.setdefault("changes", [])
        if not isinstance(operations, list):
            raise ValueError("Expected an array of changes")
        append_pages = plan.get("append_pages", [])
        if append_pages:
            if not isinstance(append_pages, list) or not all(isinstance(p, dict) for p in append_pages):
                raise ValueError("append_pages must be a list of slide specifications")
            normalize_pages({"pages": append_pages})
            for new_spec in append_pages:
                validate_page_extras(ctx, new_spec, max_layouts=len(source_layouts))
        if (not operations and not append_pages and selection == list(range(1, len(order) + 1))
                and plan.get("allow_no_op") is not True):
            raise ValueError("No revision, appended page or slide order change. Set allow_no_op to true for a reviewed copy")
        for op in operations:
            if isinstance(op, dict) and op.get("op") == "notes":
                number = op.get("page")
                if type(number) is not int or number not in selection:
                    raise ValueError("Select a retained source slide for the speaker notes")
                if "set" in op:
                    if ("before" in op or "after" in op or "replace_all" in op
                            or not isinstance(op["set"], str)
                            or not op["set"].strip() or pages[number - 1]["notes"].strip()):
                        raise ValueError("Use notes set only for an empty speaker notes script")
                elif "replace_all" in op:
                    if ("before" in op or "after" in op or not isinstance(op["replace_all"], str)
                            or not op["replace_all"].strip() or "\r" in op["replace_all"]):
                        raise ValueError("Specify a non-empty newline-separated string for notes replace_all")
                elif (not isinstance(op.get("before"), str) or not op["before"].strip()
                      or not isinstance(op.get("after"), str)):
                    raise ValueError("Specify an exact notes excerpt and its replacement")
                continue
            if isinstance(op, dict) and op.get("op") == "image":
                number = op.get("page")
                if type(number) is not int or number not in selection:
                    raise ValueError("Select a retained source slide for the image edit")
                op["path"] = validate_image_ref(ctx, op.get("path"))
                page = pages[number - 1]
                if "shape_id" in op and op["shape_id"] is not None:
                    by_id = {s["shape_id"]: s for s in page["shapes"]}
                    if type(op["shape_id"]) is not int or op["shape_id"] not in by_id or by_id[op["shape_id"]]["kind"] != "pic":
                        raise ValueError("Image replacement shape_id must target a picture shape in inventory.json")
                elif "box" in op:
                    box = op["box"]
                    if (not isinstance(box, list) or len(box) != 4
                            or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
                            or box[0] < 0 or box[1] < 0 or box[2] <= 0 or box[3] <= 0
                            or box[0] + box[2] > 1.001 or box[1] + box[3] > 1.001):
                        raise ValueError("Image box must be four fractional coordinates [x, y, w, h] within [0, 1]")
                continue
            if isinstance(op, dict) and op.get("op") == "chart":
                normalize_pages({"pages": [{"chart": op}]})
            if (not isinstance(op, dict)
                    or op.get("op") not in ("replace", "set_text", "cell", "chart", "chart_title")
                    or type(op.get("page")) is not int or op["page"] not in selection
                    or type(op.get("shape_id")) is not int):
                raise ValueError("Unknown action or missing target slide")
            page = pages[op["page"] - 1]
            all_shapes = {s["shape_id"]: s for s in walk_shapes(page["shapes"])}
            top_shapes = {s["shape_id"]: s for s in page["shapes"]}
            if op["op"] in ("chart", "chart_title"):
                if op["shape_id"] not in top_shapes or top_shapes[op["shape_id"]]["kind"] != "chart":
                    raise ValueError("Find the top-level chart shape identifier in inventory.json")
                if op["op"] == "chart_title":
                    has_sub = isinstance(op.get("before"), str) and op["before"].strip() and isinstance(op.get("after"), str)
                    has_full = isinstance(op.get("text"), str) and op["text"].strip() and "\r" not in op["text"]
                    if not (has_sub or has_full):
                        raise ValueError("Specify before/after or text for chart_title")
            elif op["shape_id"] not in all_shapes:
                raise ValueError("Find the original shape identifier in inventory.json")
            if op["op"] == "set_text":
                text_val = op.get("text")
                if isinstance(text_val, list) and text_val and all(isinstance(t, str) and t.strip() for t in text_val):
                    op["text"] = "\n".join(text_val)
                elif not isinstance(text_val, str) or not text_val.strip() or "\r" in text_val:
                    raise ValueError("set_text requires non-empty text without carriage returns")
            if op["op"] == "cell" and any(type(op.get(k)) is not int or op[k] < 0 for k in ("row", "column")):
                raise ValueError("Table indices must be zero-based integers")
    else:
        if (not isinstance(plan.get("pages"), list) or not plan["pages"]
                or any(k in plan for k in ("order", "changes", "source", "append_pages"))):
            raise ValueError("A new deck requires a separate nonempty pages list")
        inventory = load(ctx.work / "inventory.json")
        normalize_pages(plan)
        max_layouts = None
        if "template" in plan:
            template = plan["template"]
            if (not isinstance(template, str) or not template.lower().endswith((".pptx", ".potx"))
                    or template not in inventory["decks"] or template not in ctx.sources):
                raise ValueError("Choose a readable PPTX or POTX template relative to the input directory")
            inventory["template"] = template
            max_layouts = len(inventory["decks"][template].get("layouts", []))
        for page in plan["pages"]:
            validate_page_extras(ctx, page, max_layouts=max_layouts)
        inventory.update(pages=[], source=None)
        save(ctx.work / "inventory.json", inventory)
        ctx.pin("inventory.json")
    return {"plan": plan, "mode": plan["mode"], "order": order, "pages": pages, "page_count": len(pages),
            "resource_manifest": bool(ctx.resources.strip())}


if __name__ == "__main__":
    run_stage(1, scan)
