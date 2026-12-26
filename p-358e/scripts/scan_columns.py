import sys; sys.dont_write_bytecode = True
import argparse
import secrets
import shutil
from statistics import median, mean, stdev
import csv
import hashlib
import io
import json
import math
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def inventory(folder):
    entries = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            raise ValueError("Symbolic links are not allowed in input.")
        if path.is_file():
            entries[path.relative_to(folder).as_posix()] = fingerprint(path)
    return entries


def inside(folder, name):
    path = (folder / name).resolve()
    if path == folder.resolve() or folder.resolve() not in path.parents:
        raise ValueError("Path escapes this stage.")
    return path


def read_json(path):
    return json.loads(path.read_bytes())


def atomic_write(path, data):
    """Replace a file atomically with a sibling scratch file."""
    pending = path.with_name("." + uuid4().hex + ".writing")
    stream = pending.open("xb")
    try:
        with stream:
            stream.write(data)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def save_json(path, content):
    data = json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False)
    atomic_write(path, (data + "\n").encode("utf-8"))


def payload_hash(content):
    encoded = json.dumps(content, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def requirements(spec):
    """Parse nested and array-based output declarations without changing field names."""
    fields = {}
    if isinstance(spec, list):
        for key in spec:
            if isinstance(key, str):
                fields[key] = {}
            elif isinstance(key, dict) and isinstance(key.get("name"), str):
                fields[key["name"]] = key
        return fields
    if not isinstance(spec, dict):
        return fields
    structural = {"required", "required_fields", "fields", "properties", "result_json",
                  "required_outputs", "required_files", "artifacts", "type", "description", "additionalProperties",
                  "$schema", "title", "files", "version", "output_filename", "allowed_files"}
    for key in ("required", "required_fields", "result_json"):
        fields.update(requirements(spec.get(key)))
    for key in ("properties", "fields"):
        value = spec.get(key, {})
        if isinstance(value, dict):
            for name, rule in value.items():
                if key == "properties" and "required" in spec and name not in fields:
                    continue
                fields[name] = rule
        elif isinstance(value, list):
            fields.update(requirements(value))
    fields.update({k: v for k, v in spec.items() if k not in structural})
    return fields


def project(record, route):
    parts = route if isinstance(route, list) else route.split(".")
    current = record
    for part in parts:
        if isinstance(current, list) and str(part).isdigit() and int(part) < len(current):
            current = current[int(part)]
        elif isinstance(current, dict):
            current = current.get(part)
        else:
            return None
    return current


def read_material(path):
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return raw.decode("utf-32")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def requested_files(case):
    """Collect file names from paths, descriptors and nested result contracts."""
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
            raise ValueError("Invalid required file declaration.")
        name = name.removeprefix("/app/output/")
        if (not name.strip() or name.startswith("/") or "\\" in name or ":" in name
                or any(seg in ("", ".", "..") for seg in name.split("/"))):
            raise ValueError("Contract paths must remain inside the delivery directory.")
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
    """Check only artifacts declared and generated during this run."""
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
        actual = fingerprint(path) if size else None
        present = bool(actual and (name not in expected or expected[name] == actual))
        checks[name] = {"present": present, "bytes": size, "sha256": actual, "required": name in required}
        if not present:
            record["uncertainty"].append("Missing or changed artifact " + name)
    record["artifact_checks"] = checks
    record["all_present"] = bool(checks) and all(v["present"] for v in checks.values())
    if not checks and allowed_files(ctx.case) is not None and record.get("studies"):
        record["all_present"] = bool(record.get("recalculation", {}).get("numeric_checks"))
    if not record["all_present"]:
        record["status"] = "partial"
        if not checks:
            record["uncertainty"].append("No deliverables were registered.")


def allowed_files(case):
    spec = case.get("output_contract")
    if not isinstance(spec, dict) or "allowed_files" not in spec:
        return None
    names = spec["allowed_files"]
    if not isinstance(names, list) or any(not isinstance(item, str) for item in names):
        raise ValueError("allowed_files must be an array of file names.")
    names = {name.removeprefix("/app/output/") for name in names}
    if any(name in ("", ".", "..") or ("/" in name and not re.fullmatch(r"figures/(?:[a-zA-Z0-9_-]+|\*)\.svg", name)) or "\\" in name or ":" in name for name in names):
        raise ValueError("Allowed names must be safe output-relative paths.")
    return names | {"result.json"}


def report_location(ctx):
    allowed = allowed_files(ctx.case)
    folder = ctx.out if allowed is None or "report.md" in allowed else ctx.work
    return folder / "report.md"


def evidence_bundle(ctx, record):
    """Validate all candidate values and files before replacing prior evidence."""
    from hydro_evidence import finalize, extra_evidence
    report = report_location(ctx)
    destination = ctx.out
    audit = record["audit"]
    area = ctx.work / ("delivery-" + secrets.token_hex(6))
    area.mkdir()
    try:
        ctx.out = area.resolve()
        try:
            names = ["report.md", "analyses.json", "members.csv", "exclusions.csv", "exclusions.json"]
            atomic_write(ctx.out / "report.md", report.read_bytes())
            save_json(ctx.out / "analyses.json", record["studies"])
            for key, table in audit.items():
                name = f"audit-{key}.json"
                save_json(ctx.out / name, table)
                names.append(name)
            included, excluded = io.StringIO(), io.StringIO()
            members, losses = (csv.writer(stream, lineterminator="\n") for stream in (included, excluded))
            members.writerow(["study", "sheet", "row"])
            losses.writerow(["study", "sheet", "row", "reason"])
            all_losses = []
            for index, study in enumerate(record["studies"], 1):
                sheet = study["order"]["sheet"]
                for key in study["member_keys"]:
                    members.writerow([index, sheet, key])
                for loss in study["exclusions"]:
                    losses.writerow([index, sheet, loss["key"], loss["reason"]])
                    all_losses.append({**loss, "study": index, "sheet": sheet})
            save_json(ctx.out / "exclusions.json", all_losses)
            atomic_write(ctx.out / "members.csv", included.getvalue().encode())
            atomic_write(ctx.out / "exclusions.csv", excluded.getvalue().encode())
            record["tests_used"] = [item["order"].get("method") or item["evidence"].get("primary")
                                    or {"linear": "ols", "risk": "fisher"}.get(item["order"]["kind"])
                                    for item in record["studies"]]
            names.extend(extra_evidence(ctx, record))
            record["artifacts"] = names
            extras = [name for name, step in (("protocol.json", 2), ("field_routes.json", 3))
                      if "work/" + name in read_json(ctx.gate(step))["watched"]]
            if ctx.final_values:
                save_json(ctx.work / "final-values.json", ctx.final_values)
                extras.append("final-values.json")
            finalize(ctx, record, ["scan_columns.py", "fit_protocol.py", "write_findings.py",
                                   "recount_source.py"], extras)
            if "report.md" not in record["artifacts"]:
                record["report"] = None
            record = fulfill(ctx, record, True)
            if record["status"] == "completed":
                old = ctx.work / "accepted-files.json"
                previous = read_json(old) if old.is_file() else {}
                known = previous.get("files", {}) if previous.get("case_id") == ctx.case["case_id"] else {}
                pending = set(record["artifacts"])
                retired = set(known) - pending
                for name in retired:
                    if (not isinstance(name, str) or (name not in names + ["reproduce.py"]
                            and not re.fullmatch(r"figures/study-\d+\.svg", name))):
                        raise ValueError("Invalid prior artifact receipt.")
                    path = destination / name
                    if path.exists() and fingerprint(path) != known[name]:
                        raise ValueError("A previously accepted artifact has been modified. " + name)
                backups = {name: (destination / name).read_bytes() if (destination / name).is_file() else None
                           for name in pending | retired}
                try:
                    for name in pending:
                        target = destination / name
                        target.parent.mkdir(exist_ok=True)
                        if target.is_symlink() or target.resolve() != target:
                            raise ValueError("Unsafe delivery path " + name)
                        atomic_write(target, (ctx.out / name).read_bytes())
                        if fingerprint(target) != record["published_sha256"][name]:
                            raise ValueError("Digest changed during delivery. " + name)
                    for name in retired:
                        (destination / name).unlink(missing_ok=True)
                    save_json(old, {"case_id": ctx.case["case_id"], "files": record["published_sha256"]})
                except Exception:
                    for name, data in backups.items():
                        if data is None:
                            (destination / name).unlink(missing_ok=True)
                        else:
                            atomic_write(destination / name, data)
                    raise
            else:
                record.update(all_present=False, artifacts=[], published_sha256={})
            return record
        finally:
            ctx.out = destination
    finally:
        shutil.rmtree(area, ignore_errors=True)


def fulfill(ctx, record, final):
    record.setdefault("warnings", [])
    inspect_delivery(ctx, record, final)
    missing = []
    routes = {"report_path": "report", "analyses": "studies", "results": "studies",
              "outputs": "artifacts", "input_hashes": "sources", "source_hashes": "sources",
              "analysis_results": "studies", "method_results": "studies", "quality_audit": "audit",
              "data_quality": "audit", "duplicate_rows": "audit.duplicates", "missing_values": "audit.missing",
              "outliers": "audit.outliers", "mismatches": "audit.mismatches",
              "verification": "recalculation", "analysis_count": "study_count",
              "sample_sizes": "sample_counts", "methods": "tests_used"}
    if "studies" in record:
        record["study_count"] = len(record["studies"])
        record["sample_counts"] = [s["n"] for s in record["studies"]]
        record["tests_used"] = [s["order"].get("method") or s["evidence"].get("primary")
                                or {"linear": "ols", "risk": "fisher"}.get(s["order"]["kind"])
                                for s in record["studies"]]
        for kind in ("describe", "correlation", "paired_compare", "groups", "risk", "linear", "categorical"):
            kinds = {"groups", "group_compare"} if kind == "groups" else {kind}
            selected = [s for s in record["studies"] if s["order"]["kind"] in kinds]
            if selected:
                record[kind + "_results"] = [s["evidence"] for s in selected]
        routes.update(correlations="correlation_results", regression="linear_results",
                      group_comparisons="groups_results", paired_results="paired_compare_results")
    if len(record.get("studies", [])) == 1:
        one = record["studies"][0]
        routes.update(n="studies.0.n", n_used="studies.0.n", sample_size="studies.0.n",
                      n_valid="studies.0.n", n_included="studies.0.n", method="tests_used.0",
                      member_keys="studies.0.member_keys", exclusions="studies.0.exclusions",
                      duplicate_sensitivity="studies.0.duplicate_sensitivity")
        for name in one["evidence"]:
            routes.setdefault(name, ["studies", 0, "evidence", name])
        routes.update(p_value="studies.0.evidence.p", correlation="studies.0.evidence.estimate",
                      coefficient="studies.0.evidence.estimate", r="studies.0.evidence.estimate",
                      confidence_interval="studies.0.evidence.ci", p_adjusted="studies.0.evidence.holm_p")
        if one["order"]["kind"] == "groups":
            routes["p_value"] = "studies.0.evidence." + one["evidence"]["primary"] + ".p"
        elif one["order"]["kind"] == "risk":
            routes["p_value"] = "studies.0.evidence.fisher_p"
    if len(record.get("sheets", {})) == 1:
        sheet = next(iter(record["sheets"]))
        routes["n_rows"] = ["sheets", sheet, "count"]
    if len(record.get("studies", [])) == 1 and "p_value" in routes:
        routes["p"] = routes["p_value"]
    for alias, route in {**ctx.aliases, **ctx.case.get("field_routes", {})}.items():
        routes.setdefault(alias, route)
    requested = requirements(ctx.case.get("output_contract", {}))
    if final:
        values = getattr(ctx, "final_values", {})
        for name, value in values.items():
            rule = requested.get(name)
            if isinstance(rule, dict) and any(k in rule for k in ("value", "const", "source", "path")):
                # An extension may acknowledge an existing declaration, but cannot substitute a different value.
                if "source" in rule or "path" in rule:
                    expected = project(record, rule.get("path", rule.get("source")))
                else:
                    expected = rule.get("const", rule.get("value"))
                if not matches_literal(value, expected):
                    missing.append(name)
                continue
            if (name in record or name in routes or name in {"case_id", "status", "all_present", "artifacts",
                    "needs_agent_mapping", "contract_coverage", "rollback", "recalculation", "warnings",
                    "sources", "uncertainty", "studies", "sheets", "audit", "artifact_checks"}
                    or name in {"p", "p_value", "n", "n_used", "estimate", "confidence_interval", "method",
                                "source_hashes", "sample_size", "sample_sizes", "tests_used", "published_sha256"}
                    or name.startswith("_")):
                raise ValueError("Computed core field is protected: " + name)
            record[name] = value
    for name, rule in requested.items():
        if name not in record:
            if isinstance(rule, dict) and rule.get("required") is False and not routes.get(name):
                continue
            if routes.get(name):
                record[name] = project(record, routes[name])
            elif isinstance(rule, dict) and ("value" in rule or "const" in rule):
                record[name] = rule.get("value", rule.get("const"))
            elif isinstance(rule, dict) and ("path" in rule or "source" in rule):
                record[name] = project(record, rule.get("path", rule.get("source")))
            elif isinstance(rule, dict) and rule.get("required") is False:
                continue
            else:
                record[name] = None
        if record[name] is None and isinstance(rule, dict) and rule.get("required") is False:
            record.pop(name, None)
            continue
        if final and not valid_value(record[name], rule):
            missing.append(name)
    if final:
        record["contract_coverage"] = {"required_fields": sorted(k for k, rule in requested.items()
                                                              if not isinstance(rule, dict) or rule.get("required") is not False), "unresolved": sorted(set(missing)),
                                       "mapped": sorted(k for k in requested if k in record and k not in missing)}
    record["needs_agent_mapping"] = sorted(set(missing))
    if missing:
        record["uncertainty"].append("Unresolved contract fields " + ", ".join(sorted(set(missing))))
        record["status"] = "partial"
    return record


class Run:
    def __init__(self, sandbox):
        root = Path(sandbox).resolve()
        self.raw = root / "input"
        if any(loc.is_symlink() for loc in (self.raw, root / "app", root / "app/work", root / "app/output")):
            raise ValueError("A sandbox directory redirects outside the case.")
        self.work = root / "app" / "work"
        self.out = root / "app" / "output"
        for folder in (self.work, self.out):
            if self.raw.resolve() in (folder.resolve(), *folder.resolve().parents):
                raise ValueError("Work and input directories overlap.")
            folder.mkdir(parents=True, exist_ok=True)
        for folder in (self.work, self.out):
            if any(entry.is_symlink() for entry in folder.iterdir()):
                raise ValueError("A work or output entry redirects elsewhere.")
        self.case = read_json(self.raw / "case.json")
        if self.case.get("case_id") in (None, ""):
            raise ValueError("Missing case_id.")
        self.task = read_material((self.raw / "task.md"))
        if not self.task.strip():
            raise ValueError("task.md is empty.")
        resources = self.raw / "environment" / "resources.yaml"
        self.resources = read_material(resources) if resources.is_file() else ""
        self.watched = {}
        self.aliases = {}

    def watch(self, path):
        rel = path.resolve().relative_to(self.work.parent.resolve()).as_posix()
        self.watched[rel] = fingerprint(path)

    def gate(self, n):
        return self.work / ("gate-%d.json" % n)


def retain_report(ctx, record, gate):
    """Keep the most recent independently accepted report for this catchment case."""
    if (gate.get("flow") != FLOW or gate.get("step") != TOTAL or not gate.get("passed")
            or gate.get("result_sha256") != fingerprint(ctx.out / "result.json")
            or record.get("case_id") != ctx.case["case_id"] or record.get("status") != "completed"
            or not record.get("all_present") or record.get("report") != "report.md"):
        return
    report = (ctx.out / "report.md").read_bytes()
    digest = hashlib.sha256(report).hexdigest()
    if not report or record["artifact_checks"]["report.md"]["sha256"] != digest:
        raise ValueError("The accepted report digest changed before it could be retained.")
    save_json(ctx.work / "accepted-report.json", {
        "case_id": record["case_id"], "run": gate["run"], "result_sha256": gate["result_sha256"],
        "sha256": digest, "content": report.decode("utf-8")})


def restore_report(ctx, record):
    """Restore only verified report bytes and preserve the failed receipt."""
    backup = ctx.work / "accepted-report.json"
    if not backup.is_file():
        return
    try:
        if report_location(ctx).parent != ctx.out:
            return
        previous = read_json(backup)
        if previous["case_id"] != ctx.case["case_id"]:
            return
        data = previous["content"].encode("utf-8")
        checksum = hashlib.sha256(data).hexdigest()
        if (not data or previous["sha256"] != checksum
                or not re.fullmatch("[0-9a-f]{32}", previous["run"])
                or not re.fullmatch("[0-9a-f]{64}", previous["result_sha256"])):
            raise ValueError("The retained report does not match its digest.")
        destination = ctx.out / "report.md"
        atomic_write(destination, data)
        if fingerprint(destination) != checksum:
            raise ValueError("Restored report differs from the previous accepted version.")
        info = {"restored": True, "sha256": checksum, "accepted_run": previous["run"],
                "reason": "Restored report.md to the previous accepted version. It does not represent this run."}
        record["artifacts"] = []
        record["published_sha256"] = {}
        record.get("artifact_checks", {}).pop("report.md", None)
        record["all_present"] = False
    except (KeyError, ValueError, AttributeError, TypeError, OSError) as error:
        info = {"restored": False, "reason": "Report restoration unavailable. " + str(error)}
    record["rollback"] = info
    record["uncertainty"].append(info["reason"])


def intake_material(root, payload=None, error=None, inspect_only=False):
    """Always leave an actionable discovery note, including when the manifest is incomplete."""
    work = root / "app/work"
    output = root / "app/output"
    if any(p.is_symlink() for p in (root / "app", work, output, root / "input")):
        raise ValueError("A sandbox directory is a symbolic link.")
    work.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    sheets = (payload or {}).get("sheets", {})
    lines = ["# Tributary intake digest", "", "Stage checkpoint: " + ("blocked" if error else "ready"), ""]
    lines += ["| Source | Rows | Field roles |", "|---|---:|---|"]
    for name, info in sheets.items():
        describe = ", ".join(f"{field} ({role})" for field, role in info["column_roles"].items())
        lines.append(f"| {name} | {info['count']} | {describe.replace('|', '/')} |")
    if error:
        lines.extend(["", "Input issue: " + error, "", "Supply a readable case.json, task.md and a source table."])
    lines.extend(["", "Review sample units, missing codes and station identifiers before choosing a method.",
                  "Copy the starter to protocol.json in the work area after checking its column names."])
    protocol = []
    for name, info in sheets.items():
        candidates = [k for k, v in info["column_roles"].items() if v == "measurement"]
        if candidates:
            protocol = [{"kind": "describe", "value": candidates[0], "sheet": name}]
            break
    starter = {"analyses": protocol or [{"kind": "describe", "sheet": "river.csv", "value": "flow"}]}
    save_json(work / "protocol.starter.json", starter)
    atomic_write(work / "tributary_digest.md", ("\n".join(lines) + "\n").encode())
    if error and not inspect_only:
        case_path = root / "input/case.json"
        try:
            data = read_json(case_path) if not case_path.is_symlink() else {}
        except (OSError, ValueError):
            data = {}
        case_id = data.get("case_id") if isinstance(data, dict) else None
        save_json(work / "gate-1.json", {"step": 1, "passed": False, "reason": error, "case_id": case_id})
        save_json(output / "result.json", {"case_id": case_id, "status": "partial", "all_present": False,
                                          "warnings": [], "uncertainty": [error], "needs_agent_mapping": []})


def value_overlay(ctx, path):
    """Read additional computed fields only. System and measured fields are reserved."""
    if path is None:
        return {}
    source = Path(path)
    if source.is_symlink() or not source.is_file():
        raise ValueError("Supply a regular JSON values file.")
    obj = read_json(source)
    if not isinstance(obj, dict):
        raise ValueError("Final values must be an object of computed output fields.")
    if any(not name.strip() for name in obj):
        raise ValueError("Final values require nonempty field names.")
    json.dumps(obj, allow_nan=False)
    return obj


def matches_literal(value, expected):
    """Compare JSON literals recursively. In particular, true and 1 have different types."""
    if isinstance(expected, dict):
        return (isinstance(value, dict) and value.keys() == expected.keys()
                and all(matches_literal(value[k], v) for k, v in expected.items()))
    if isinstance(expected, list):
        return (isinstance(value, list) and len(value) == len(expected)
                and all(matches_literal(a, b) for a, b in zip(value, expected)))
    return value == expected and isinstance(value, bool) == isinstance(expected, bool)


def valid_value(value, spec):
    if value is None or (isinstance(value, str) and value.strip().casefold() in
                         {"", "tbd", "todo", "placeholder", "...", "needs_agent_mapping"}):
        return False
    if isinstance(spec, str) and spec in ("number", "integer", "boolean", "array", "object", "string"):
        spec = {"type": spec}
    if not isinstance(spec, dict):
        return True
    if any(not matches_literal(value, spec[k]) for k in ("const", "value") if k in spec):
        return False
    if "enum" in spec and not any(matches_literal(value, v) for v in spec["enum"]):
        return False
    kind = spec.get("type")
    if isinstance(kind, list):
        return any(valid_value(value, {**spec, "type": form}) for form in kind
                   if isinstance(form, str) and form != "null")
    types = {"integer": int, "number": (int, float), "array": list, "boolean": bool,
             "object": dict, "string": str}
    if "type" in spec and (not isinstance(kind, str) or kind not in types):
        return False
    if kind in types and (not isinstance(value, types[kind]) or (kind != "boolean" and isinstance(value, bool))):
        return False
    if isinstance(value, dict):
        if len(value) < spec.get("minProperties", 0) or (isinstance(spec.get("required"), list) and
                not all(k in value and value[k] is not None for k in spec["required"])):
            return False
        if spec.get("additionalProperties") is False and value.keys() - spec.get("properties", {}).keys():
            return False
        return all(valid_value(v, spec.get("properties", {}).get(k, {})) for k, v in value.items()
                   if k in spec.get("properties", {}))
    if isinstance(value, list):
        if not spec.get("minItems", 0) <= len(value) <= spec.get("maxItems", len(value)):
            return False
        return all(valid_value(v, spec["items"]) for v in value) if "items" in spec else True
    if isinstance(value, str):
        return (spec.get("minLength", 0) <= len(value) <= spec.get("maxLength", len(value))
                and ("pattern" not in spec or re.search(spec["pattern"], value) is not None))
    if type(value) in (float, int):
        return math.isfinite(value) and spec.get("minimum", -math.inf) <= value <= spec.get("maximum", math.inf)
    return True


def run_stage(number, action):
    parser = argparse.ArgumentParser(description=action.__doc__)
    parser.add_argument("--sandbox", default="/", help="Root containing input and app directories")
    if number == 1:
        parser.add_argument("--inspect", "--inspect-only", action="store_true",
                            help="Survey columns and write the digest and starter without advancing a gate")
    parser.add_argument("--finalize-values", metavar="JSON", help="Additional computed contract values for the final stage")
    args = parser.parse_args()
    ctx = None
    snapshot = {}
    try:
        ctx = Run(args.sandbox)
        if number == 1 and args.inspect:
            ctx.inspect_only = True
            intake_material(ctx.work.parent.parent, action(ctx, {}), inspect_only=True)
            print(json.dumps({"stage": 1, "inspected": True}))
            return
        final = number == TOTAL
        ctx.final_values = value_overlay(ctx, args.finalize_values) if final else {}
        target = ctx.out / "result.json"
        prior = None
        # Retain an older verified delivery before replacing interim receipts.
        if (not (ctx.work / "accepted-report.json").exists() and ctx.gate(TOTAL).is_file()
                and target.is_file() and (ctx.out / "report.md").is_file()):
            try:
                retain_report(ctx, read_json(target), read_json(ctx.gate(TOTAL)))
            except (KeyError, TypeError, ValueError, AttributeError):
                pass
        if final and ctx.gate(number).is_file():
            prior = read_json(ctx.gate(number))
        base = {"case_id": ctx.case["case_id"], "status": "partial", "uncertainty": []}
        save_json(ctx.gate(number), {"passed": False, "step": number, "reason": "processing"})
        if number == 1:
            save_json(target, fulfill(ctx, base, False))
        snapshot = inventory(ctx.raw)
        ctx.sources = snapshot
        previous = {}
        parent = None
        for idx in range(1, number):
            gate = read_json(ctx.gate(idx))
            if (not gate.get("passed") or gate.get("step") != idx or gate.get("flow") != FLOW
                    or gate.get("parent") != parent or gate.get("sources") != snapshot
                    or gate.get("payload_sha256") != payload_hash(gate.get("payload"))):
                raise ValueError("Invalid upstream gate or modified input. Rerun the affected stages.")
            previous = gate["payload"]
            for name, digest in gate.get("watched", {}).items():
                if fingerprint(inside(ctx.work.parent, name)) != digest:
                    raise ValueError("An observed file changed. " + name)
            parent = fingerprint(ctx.gate(idx))
        mapping = ctx.work / "field_routes.json"
        if number == 3 and mapping.is_file():
            ctx.watch(mapping)
            aliases = read_json(mapping)
            if not isinstance(aliases, dict) or any(
                    not isinstance(v, (str, list)) or not v or
                    (isinstance(v, list) and not all(isinstance(p, (str, int)) for p in v))
                    for v in aliases.values()):
                raise ValueError("field_routes.json must map names to nonempty paths.")
            ctx.aliases = aliases
        if final:
            ctx.aliases = previous.get("_routes", {})
            expected = gate["result_sha256"]
            if (prior and (prior.get("passed") or prior.get("needs_agent_mapping"))
                    and prior.get("parent") == parent):
                expected = prior["result_sha256"]
            if fingerprint(target) != expected:
                raise ValueError("The result was modified. Regenerate the report.")
        payload = action(ctx, previous)
        if number == 1:
            intake_material(ctx.work.parent.parent, payload)
        if number == 3:
            payload["_routes"] = ctx.aliases
        if inventory(ctx.raw) != snapshot:
            raise ValueError("A source changed during execution.")
        published = {k: v for k, v in payload.items() if not k.startswith("_")}
        if final:
            published = {**{k: v for k, v in previous.items() if not k.startswith("_")}, **published}
        record = {**published, "case_id": ctx.case["case_id"], "sources": snapshot,
                  "status": "completed" if final else "partial",
                  "uncertainty": list(published.get("uncertainty", []))}
        if not final:
            record["stage"] = number
        if final and record["uncertainty"]:
            record["status"] = "partial"
        if number >= 2:
            record["sheets"] = read_json(ctx.gate(1))["payload"]["sheets"]
            record["column_roles"] = {k: v["column_roles"] for k, v in record["sheets"].items()}
            record["change_record"] = [{"operation": entry["order"], "omitted": entry["omitted"]}
                                       for entry in record["studies"]]
            record["artifacts"] = ["report.md"] if number >= 3 and report_location(ctx).parent == ctx.out else []
        record = evidence_bundle(ctx, record) if final else fulfill(ctx, record, False)
        if final and record["status"] != "completed" and not record.get("needs_agent_mapping"):
            restore_report(ctx, record)
        save_json(target, record)
        receipt = {"flow": FLOW, "step": number, "run": uuid4().hex,
                  "passed": not final or record["status"] == "completed",
                  "reason": " | ".join(record["uncertainty"]) if final else "",
                  "payload_sha256": payload_hash(payload), "result_sha256": fingerprint(target),
                  "parent": parent, "sources": snapshot, "watched": ctx.watched, "payload": payload}
        if record.get("needs_agent_mapping"):
            receipt["needs_agent_mapping"] = record["needs_agent_mapping"]
        if "rollback" in record:
            receipt["rollback"] = record["rollback"]
        save_json(ctx.gate(number), receipt)
        if final and receipt["passed"]:
            retain_report(ctx, record, receipt)
        print(json.dumps({"stage": number, "status": record["status"]}))
        if final and record["status"] != "completed":
            raise SystemExit(2)
    except Exception as exc:
        why = "%s: %s" % (type(exc).__name__, exc)
        if number == 1:
            intake_material(Path(args.sandbox).resolve(), error=why, inspect_only=args.inspect)
            print(json.dumps({"stage": 1, "status": "partial", "passed": False, "reason": why}))
            return
        if ctx is not None:
            failure = {"case_id": ctx.case["case_id"], "status": "partial",
                       "sources": snapshot, "uncertainty": [why]}
            if number in (3, TOTAL):
                restore_report(ctx, failure)
            refusal = {"passed": False, "step": number, "reason": " | ".join(failure["uncertainty"])}
            if "rollback" in failure:
                refusal["rollback"] = failure["rollback"]
            save_json(ctx.gate(number), refusal)
            save_json(ctx.out / "result.json", fulfill(ctx, failure, False))
        print(why, file=sys.stderr)
        raise SystemExit(2)


FLOW = "tributary-inference"
TOTAL = 4
ABSENT = {"", "NA", "N/A", "NULL", "NONE", "NAN", "ND", "<LOD", "<LOQ"}


def absent(value):
    if value.upper() in ABSENT:
        return True
    if value.startswith("-"):
        try:
            return Decimal(value) == -999
        except InvalidOperation:
            pass
    return False


def sources_in(root):
    """Preserve column order and quote SQLite identifiers."""
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        key = path.relative_to(root).as_posix()
        if suffix in (".csv", ".tsv"):
            with io.StringIO(read_material(path), newline="") as stream:
                reader = csv.reader(stream, delimiter="\t" if suffix == ".tsv" else ",", strict=True)
                names = next(reader, [])
                rows = []
                for cells in reader:
                    if not cells:
                        continue
                    if len(cells) != len(names):
                        raise ValueError(f"{key} has an unexpected field count at row {reader.line_num}.")
                    rows.append(dict(zip(names, cells)))
                yield key, names, rows
        elif suffix in (".sqlite3", ".db", ".sqlite"):
            from tributary_data import read_sql
            _, tables = read_sql(path, "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                                 "AND name NOT GLOB 'sqlite_*' ORDER BY name")
            for item in tables:
                table = item["name"]
                names, rows = read_sql(path, 'SELECT * FROM "' + table.replace('"', '""') + '"')
                yield key + "::" + table, names, rows


def checked_sources(root):
    for key, names, rows in sources_in(root):
        if not names or len(names) != len(set(names)) or any(not s.strip() for s in names):
            raise ValueError(f"{key} has empty or duplicate field names.")
        yield key, names, rows


def fetch_tables(root):
    return {key: rows for key, names, rows in checked_sources(root)}


def interpolate(ordered, fraction):
    at = fraction * (len(ordered) - 1)
    lower = math.floor(at)
    return ordered[lower] + (at - lower) * (ordered[math.ceil(at)] - ordered[lower])


def portrait(name, raw):
    gaps, bad, numbers, seen = [], [], [], Counter()
    for idx, cell in enumerate(raw, 1):
        literal = cell.strip()
        if absent(literal):
            gaps.append(idx)
            continue
        seen[literal] += 1
        try:
            value = float(literal)
            if not math.isfinite(value):
                raise ValueError
            numbers.append((idx, value))
        except (ValueError, OverflowError):
            bad.append(idx)
    descriptor = {"kind": "text" if seen else "empty", "distinct": len(seen),
                  "missing": gaps, "n_numeric": len(numbers), "outside": [],
                  "non_numeric": bad, "frequent": seen.most_common(6)}
    if not numbers:
        return descriptor
    ordered = sorted(v for _, v in numbers)
    lo, mid, hi = (interpolate(ordered, q) for q in (.25, .5, .75))
    reach = 1.5 * (hi - lo)
    bounds = [lo - reach, hi + reach]
    mad = median(abs(x - mid) for x in ordered)
    descriptor.update(mean=mean(ordered), sd=stdev(ordered) if len(ordered) > 1 else None,
                      mad=mad, modified_z_outside=[idx for idx, v in numbers
                          if mad and abs(.6744897501960817*(v-mid)/mad) > 3.5],
                      quartiles=[lo, mid, hi], fences=bounds,
                      minimum=ordered[0], maximum=ordered[-1],
                      outside=[i for i, v in numbers if v < bounds[0] or v > bounds[1]])
    if not bad:
        descriptor["kind"] = "number"
        integer = all(x.is_integer() for x in ordered)
        semantic = re.search(r"\u7ad9\u70b9|\u70b9\u4f4d|\u65ad\u9762|\u7f16\u7801|\u5206\u7ec4|\u6279\u6b21|\u7c7b\u522b|station|site|group|batch|code|(^|_)id($|_)", name, re.I)
        repeated = 2 <= len(seen) <= 12 and len(seen) * 2 <= len(ordered)
        if integer and (semantic or repeated):
            descriptor["kind"] = "code"
            descriptor["code_hint"] = "column name" if semantic else "repeated integer levels"
    else:
        descriptor["kind"] = "mixed"
    return descriptor


def check_tails(role):
    """Use the reviewed role so low integer measurements can retain their quality flags."""
    return role not in {"identifier", "categorical", "group", "code", "text", "empty"}


def inspect_columns(ctx, previous):
    """Audit original columns, grouping candidates and tails before fitting."""
    sheets = {}
    audits = {kind: {} for kind in ("missing", "duplicates", "outliers", "mismatches")}
    for key, names, rows in checked_sources(ctx.raw):
        repeated = {}
        for i, row in enumerate(rows, 1):
            repeated.setdefault(tuple(row.values()), []).append(i)
        sheets[key] = {
            "count": len(rows),
            "columns": {name: portrait(name, [row[name] for row in rows]) for name in names},
            "duplicate_sets": [indices for indices in repeated.values() if len(indices) > 1],
            "access": "mode=ro, immutable=1, query_only=ON" if "::" in key else "Unicode",
        }
        fields = sheets[key]["columns"]
        declarations = ctx.case.get("column_roles", {})
        declarations = declarations.get(key, declarations)
        roles = {}
        for name, info in fields.items():
            default = {"number": "measurement", "code": "group", "text": "categorical"}.get(info["kind"], info["kind"])
            if re.search(r"(^|[_ .-])(id|station_id|sample_id|bottle|index|record_id)$", name, re.I):
                default = "identifier"
            role = declarations.get(name, default)
            if not isinstance(role, str):
                raise ValueError("Each column role must be a string.")
            roles[name] = role
        sheets[key]["column_roles"] = roles
        audits["missing"][key] = {name: col["missing"] for name, col in fields.items() if col["missing"]}
        audits["duplicates"][key] = sheets[key]["duplicate_sets"]
        audits["outliers"][key] = {name: col["outside"] for name, col in fields.items()
                                    if check_tails(roles[name]) and col["outside"]}
        audits["mismatches"][key] = {name: col["non_numeric"] for name, col in fields.items()
                                      if col["kind"] == "mixed"}
    if not sheets:
        raise ValueError("No readable CSV, TSV or SQLite tables.")
    for name, ledger in (() if getattr(ctx, "inspect_only", False) else audits.items()):
        path = ctx.work / ("audit-" + name + ".json")
        save_json(path, ledger)
        ctx.watch(path)
    alerts = [f"{key} has observations beyond the fences. They remain in the primary sample." for key, cols in audits["outliers"].items() if cols]
    return {"sheets": sheets, "audit": audits, "column_roles": {k: v["column_roles"] for k, v in sheets.items()},
            "task_length": len(ctx.task),
            "warnings": alerts, "resources_seen": bool(ctx.resources)}


if __name__ == "__main__":
    run_stage(1, inspect_columns)
