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
from pathlib import Path
from uuid import uuid4

# Support standalone execution and test harnesses loading only this file by path.
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from delivery_contract import allowed_files, case_fields, requested_files, requirements, inferred_role
from tributary_data import ABSENT, is_absent as absent, heading_unit, numeric_part, column_spec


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
    record["missing_files"] = [name for name, info in checks.items() if not info["present"]]
    record["all_present"] = bool(checks) and all(v["present"] for v in checks.values())
    if not checks and allowed_files(ctx.case) is not None and record.get("studies"):
        record["all_present"] = bool(record.get("recalculation", {}).get("numeric_checks"))
    if not record["all_present"]:
        record["status"] = "partial"
        if not checks:
            record["uncertainty"].append("No deliverables were registered.")


def report_location(ctx):
    allowed = allowed_files(ctx.case)
    folder = ctx.out if allowed is None or "report.md" in allowed else ctx.work
    return folder / "report.md"


def study_method(study):
    q = study["order"]
    return (q.get("method") or study["evidence"].get("primary") or q.get("test")
            or {"linear": "ols", "risk": "fisher"}.get(q["kind"], q["kind"]))


def register_supplied_files(ctx, record, destination):
    """Accept only explicitly outstanding artifacts from this case and sample."""
    prior = getattr(ctx, "prior", {})
    if prior.get("sources") != ctx.sources or prior.get("plan_sha256") != plan_version(ctx):
        return
    eligible = set(prior.get("missing_files", [])) | set(prior.get("external_files", []))
    allowed = allowed_files(ctx.case)
    for name in sorted(eligible & requested_files(ctx.case)):
        if (name in record["artifacts"] or name == "result.json" or inferred_role(name)
                or allowed is not None and name not in allowed):
            continue
        path = destination / name
        if not path.is_file():
            continue
        if (path.is_symlink() or path.resolve() != path or destination not in path.parents
                or path.stat().st_nlink != 1):
            raise ValueError("Unsafe supplied artifact " + name)
        data = path.read_bytes()
        if not data.strip():
            continue
        digest = hashlib.sha256(data).hexdigest()
        if name in prior.get("external_files", []) and digest != prior["delivery_sha256"].get(name):
            raise ValueError("A supplied artifact changed. " + name)
        atomic_write(ctx.out / name, data)
        record["artifacts"].append(name)
        record["published_sha256"][name] = digest
        record.setdefault("external_files", []).append(name)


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
            record["tests_used"] = [study_method(item) for item in record["studies"]]
            names.extend(extra_evidence(ctx, record))
            record["artifacts"] = names
            extras = [name for name, step in (("protocol.json", 2), ("field_routes.json", 3))
                      if "work/" + name in read_json(ctx.gate(step))["watched"]]
            if ctx.final_values:
                save_json(ctx.work / "final-values.json", ctx.final_values)
                extras.append("final-values.json")
            finalize(ctx, record, ["scan_columns.py", "fit_protocol.py", "write_findings.py",
                                   "recount_source.py"], extras)
            register_supplied_files(ctx, record, destination)
            if record.get("report") not in record["artifacts"]:
                record["report"] = None
            record = fulfill(ctx, record, True)
            old = ctx.work / "accepted-files.json"
            previous = read_json(old) if old.is_file() else {}
            known = previous.get("files", {}) if previous.get("case_id") == ctx.case["case_id"] else {}
            provisional = (record.get("missing_files") and not known
                           and record["recalculation"]["estimable_studies"] > 0)
            if record["status"] == "completed" or provisional:
                pending = set(record["artifacts"])
                retired = set(known) - pending
                for name in retired:
                    if (not isinstance(name, str) or name in ("", ".", "..", "result.json")
                            or (Path(name).name != name and not re.fullmatch(r"figures/study-\d+\.svg", name))
                            or ":" in name or "\\" in name):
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
                    if record["status"] == "completed":
                        save_json(old, {"case_id": ctx.case["case_id"], "files": record["published_sha256"]})
                except Exception:
                    for name, data in backups.items():
                        if data is None:
                            (destination / name).unlink(missing_ok=True)
                        else:
                            atomic_write(destination / name, data)
                    raise
            else:
                # A failed candidate is discarded with the staging directory. Its
                # custom report path must not appear as an accepted file on retry.
                record.update(all_present=False, artifacts=[], published_sha256={}, report=None)
            return record
        finally:
            ctx.out = destination
    finally:
        shutil.rmtree(area, ignore_errors=True)


def fulfill(ctx, record, final):
    record.setdefault("warnings", [])
    inspect_delivery(ctx, record, final)
    missing = []
    routes = {"report_path": "report", "analyses": "studies", "results": "studies", "estimates": "studies",
              "outputs": "artifacts", "input_hashes": "sources", "source_hashes": "sources",
              "analysis_results": "studies", "method_results": "studies", "quality_audit": "audit",
              "data_quality": "audit", "duplicate_rows": "audit.duplicates", "missing_values": "audit.missing",
              "outliers": "audit.outliers", "mismatches": "audit.mismatches",
              "verification": "recalculation", "analysis_count": "study_count",
              "sample_sizes": "sample_counts", "methods": "tests_used"}
    requested = case_fields(ctx.case)
    custom = {**ctx.aliases, **ctx.case.get("field_routes", {})}
    needed = set(requested) | set(custom)
    paths = list(custom.values()) + [r.get("source", r.get("path")) for r in requested.values()
                                     if isinstance(r, dict)]
    needed.update(v.split(".")[0] if isinstance(v, str) else v[0] for v in paths if v)
    specialized = dict(correlations="correlation_results", regression="linear_results",
                       group_comparisons="groups_results", paired_results="paired_compare_results")
    needed.update(v for k, v in specialized.items() if k in needed)
    if "studies" in record:
        record["study_count"] = len(record["studies"])
        record["sample_counts"] = [s["n"] for s in record["studies"]]
        record["tests_used"] = [study_method(s) for s in record["studies"]]
        for kind in ("describe", "correlation", "paired_compare", "groups", "risk", "linear", "categorical"):
            kinds = {"groups", "group_compare"} if kind == "groups" else {kind}
            selected = [s for s in record["studies"] if s["order"]["kind"] in kinds]
            if selected and kind + "_results" in needed:
                record[kind + "_results"] = [s["evidence"] for s in selected]
        routes.update(specialized)
    if record.get("studies"):
        index = next((i for i, s in enumerate(record["studies"]) if s.get("primary")), 0)
        one = record["studies"][index]
        base = f"studies.{index}."
        proof = base + "evidence."
        routes.update({k: base+"n" for k in ("n", "n_used", "sample_size", "n_valid", "n_included")})
        routes.update(method=f"tests_used.{index}", member_keys=base+"member_keys", exclusions=base+"exclusions",
                      duplicate_sensitivity=base+"duplicate_sensitivity", unit=base+"unit")
        for name in one["evidence"]:
            routes.setdefault(name, ["studies", index, "evidence", name])
        routes.update(p_value=proof+"p", correlation=proof+"estimate", coefficient=proof+"estimate",
                      r=proof+"estimate", confidence_interval=proof+"ci", p_adjusted=proof+"holm_p")
        kind = one["order"]["kind"]
        if kind == "groups" and "primary" in one["evidence"]:
            test = one["evidence"]["primary"]
            routes.update(p_value=proof+test+".p", estimate=proof+test+(".eta2" if test == "anova" else ".epsilon2"))
        elif kind == "risk":
            routes.update(p_value=proof+"fisher_p", estimate=proof+"risk_difference",
                          confidence_interval=proof+"risk_difference95")
        elif kind == "linear":
            routes.update(p_value=proof+"beta_p.1", estimate=proof+"beta.1",
                          coefficient=proof+"beta.1", confidence_interval=proof+"beta95.1")
        if "exploratory_holm" in one:
            routes["p_adjusted"] = base+"exploratory_holm"
        routes["p"] = routes["p_value"]
    if len(record.get("sheets", {})) == 1:
        sheet = next(iter(record["sheets"]))
        routes["n_rows"] = ["sheets", sheet, "count"]
    for alias, route in custom.items():
        routes.setdefault(alias, route)
    if final:
        values = getattr(ctx, "final_values", {})
        for name, value in values.items():
            rule = requested.get(name)
            if (name in record and isinstance(record[name], str) and record[name] in record.get("artifacts", [])
                    and matches_literal(record[name], value)):
                continue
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
            if isinstance(rule, dict) and rule.get("required") is False:
                record["warnings"].append("Optional contract field could not be verified: " + name)
                continue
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
    def __init__(self, sandbox, paths=None):
        root = Path(sandbox).resolve()
        self.raw = paths.raw if paths else root / "input"
        self.work = paths.work if paths else root / "app/work"
        self.out = paths.out if paths else root / "app/output"
        if any(loc.is_symlink() for loc in (self.raw, self.work, self.out)):
            raise ValueError("A case directory redirects outside the case.")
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
        task = self.raw / "task.md"
        self.task = read_material(task) if task.is_file() else ""
        resources = self.raw / "environment" / "resources.yaml"
        self.resources = read_material(resources) if resources.is_file() else ""
        self.plan = dict(self.case)
        plan_path = self.work / "protocol.json"
        if plan_path.is_symlink():
            raise ValueError("The work plan must not redirect.")
        inline = next((self.case[k] for k in ("protocol", "analysis_plan", "analysisPlan", "analyses")
                       if k in self.case), None)
        spec = read_json(plan_path) if plan_path.is_file() else inline
        if isinstance(spec, dict):
            self.plan.update(spec)
            for key in ("required_files", "allowed_files", "required_fields", "output_contract",
                        "field_routes", "file_bindings", "column_roles"):
                if key in spec:
                    self.case[key] = spec[key]
        self.watched = {}
        self.aliases = {}

    def watch(self, path):
        for prefix, folder in (("work", self.work), ("output", self.out)):
            if folder in path.resolve().parents:
                rel = path.resolve().relative_to(folder).as_posix()
                self.watched[prefix + "/" + rel] = fingerprint(path)
                return
        raise ValueError("Unregistered stage path")

    def observed(self, name):
        prefix, _, rel = name.partition("/")
        folder = {"work": self.work, "output": self.out}.get(prefix)
        if folder is None:
            raise ValueError("Unrecognized watch location")
        return inside(folder, rel)

    def gate(self, n):
        return self.work / ("gate-%d.json" % n)


def retain_report(ctx, record, gate):
    """Keep the most recent independently accepted report for this case."""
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


def observed_unit(column, info):
    candidates = [entry for name, entry in info.get("columns", {}).items()
                  if name.strip().casefold() in ("unit", "units", "单位", (column or "").casefold() + "_unit")]
    if len(candidates) == 1 and candidates[0]["distinct"] == 1:
        return candidates[0]["frequent"][0][0]
    return heading_unit(column)


def intake_material(locations, payload=None, error=None, inspect_only=False):
    """Always leave an actionable discovery note, including when the manifest is incomplete."""
    work, output = locations.work, locations.out
    if any(p.is_symlink() for p in (work, output, locations.raw)):
        raise ValueError("A sandbox directory is a symbolic link.")
    work.mkdir(parents=True, exist_ok=True)
    output.mkdir(parents=True, exist_ok=True)
    sheets = (payload or {}).get("sheets", {})
    lines = ["# Dataset intake digest", "", "Stage checkpoint: " + ("blocked" if error else "ready"), ""]
    lines += ["| Source | Rows | Field roles |", "|---|---:|---|"]
    for name, info in sheets.items():
        describe = ", ".join(f"{field} ({role})" for field, role in info["column_roles"].items())
        lines.append(f"| {name} | {info['count']} | {describe.replace('|', '/')} |")
    if error:
        lines.extend(["", "Input issue: " + error, "", "Supply a readable case.json, task.md and a source table."])
    lines.extend(["", "Review sample units, missing codes and identifiers before choosing a method.",
                  "Copy the starter to protocol.json in the work area after checking its column names."])
    starter = {"analyses": [{"kind": "describe"}]}
    proposals = []
    for name, info in sheets.items():
        for column, role in info["column_roles"].items():
            col = info["columns"][column]
            if not col["n_numeric"] or role == "identifier" or col.get("code_hint") == "column name":
                continue
            order = {"kind": "describe", "sheet": name, "value": column}
            unit = col.get("unit") or observed_unit(column, info)
            if unit:
                order["unit"] = unit
            proposals.append((role == "measurement", col["kind"] != "mixed", order))
    if proposals:
        starter["analyses"] = [max(proposals, key=lambda item: item[:2])[2]]
    elif sheets:
        name, info = next(iter(sheets.items()))
        starter["analyses"][0]["sheet"] = name
    if not proposals:
        lines.append("No numeric response was identified. Review the source before building.")
    from source_decks import deck_inventory
    decks = deck_inventory(locations.raw)
    if decks:
        starter["deck_inventory"] = decks
    save_json(work / "protocol.starter.json", starter)
    atomic_write(work / "tributary_digest.md", ("\n".join(lines) + "\n").encode())
    if error and not inspect_only:
        case_path = locations.raw / "case.json"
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


PLAN_FILE = "protocol.json"
STAGES = (
    ("scan_columns", "inspect_columns"),
    ("fit_protocol", "estimate"),
    ("write_findings", "typeset"),
    ("recount_source", "certify"),
)


def plan_version(ctx):
    plan = ctx.work / PLAN_FILE
    if plan.is_symlink():
        raise ValueError("The work plan must not redirect")
    return fingerprint(plan) if plan.is_file() else None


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
        gate = read_json(path)
        if index == 1:
            prior_sources = gate.get("sources")
        prior = gate.get("plan_sha256", gate.get("watched", {}).get("work/" + PLAN_FILE))
        if version is not None and prior != version:
            changed = True
    if changed and prior_sources is not None and prior_sources != inventory(ctx.raw):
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
        gate = read_json(work / f"gate-{number}.json")
        if number == 1:
            version = gate["plan_sha256"]
        if not gate["passed"] or gate["plan_sha256"] != version:
            raise SystemExit("The work plan changed during the build. Run --build again.")
    return True


def compact_study(study):
    if study["n"] <= 100:
        return study
    counts = {"member_keys": "member_count", "exclusions": "excluded_count", "omitted": "omitted_count",
              "flagged": "flagged_count", "influential_keys": "flagged_count", "removed": "removed_count",
              "differences": "difference_count", "pairs": "pair_count"}

    def summarize(data):
        if not isinstance(data, dict):
            return data
        result = {}
        for name, value in data.items():
            if name in counts and isinstance(value, list):
                result[counts[name]] = len(value)
            elif name in ("cook_d", "cooks_d") and isinstance(value, list):
                result["max_cooks_d"] = max(value, default=None)
            else:
                result[name] = summarize(value)
        return result

    return dict(summarize(study), full_evidence_file="analyses.json")


def receipt_view(record):
    """Keep full studies in the gates and evidence bundle, including all sensitivity vectors."""
    studies = record.get("studies") or []
    if not any(s["n"] > 100 for s in studies):
        return record
    view = dict(record, studies=[compact_study(s) for s in studies])
    view["change_record"] = [dict(operation=s["order"], omitted_count=len(s["omitted"]))
                             if s["n"] > 100 else entry
                             for s, entry in zip(studies, record["change_record"])]
    # The text and identifier columns can otherwise repeat the entire source as "non_numeric".
    view["sheets"] = {}
    for key, sheet in record["sheets"].items():
        if sheet["count"] <= 100:
            view["sheets"][key] = sheet
            continue
        cols = {name: {k: v for k, v in col.items() if k in ("kind", "distinct", "n_numeric", "mean",
                                                             "sd", "minimum", "maximum", "quartiles")}
                for name, col in sheet["columns"].items()}
        view["sheets"][key] = dict(count=sheet["count"], columns=cols, column_roles=sheet["column_roles"],
                                   duplicate_count=len(sheet["duplicate_sets"]))
    return view


def save_result(path, record):
    view = receipt_view(record)
    if view is record:
        save_json(path, view)
    else:
        atomic_write(path, (json.dumps(view, ensure_ascii=False, allow_nan=False,
                                       separators=(",", ":")) + "\n").encode())


def print_summary(ctx, record, target, args):
    from write_findings import summary, fmt
    print(f"case_id={record['case_id']} status={record['status']} "
          f"all_present={str(record.get('all_present', False)).lower()} result_bytes={target.stat().st_size}")
    print("id | method | n | estimate | p | status")
    for s in record.get("studies") or []:
        row = summary(s)
        print(f"{s['id']} | {row['method']} | {s['n']} | {fmt(row['estimate'])} | "
              f"{fmt(row['p'])} | {s.get('status', 'completed')}")
    print("published_files=" + ", ".join(["result.json", *record.get("artifacts", [])]))
    if record["status"] != "completed":
        values = Path(args.finalize_values).resolve() if args.finalize_values else ctx.work / "contract_values.json"
        cmd = (f'python -B "{Path(__file__).with_name("recount_source.py").resolve()}" --stage 5 '
               f'--input "{ctx.raw}" --work "{ctx.work}" --output "{ctx.out}"')
        details = [f"needs_agent_mapping={json.dumps(record.get('needs_agent_mapping', []), ensure_ascii=False)}",
                   f"missing_files={json.dumps(record.get('missing_files', []), ensure_ascii=False)}",
                   *record.get("uncertainty", [])]
        if not record.get("recalculation"):
            details.append("Correct the reported error and rebuild the affected stages before finalization.")
        if record.get("missing_files"):
            details.append("Supply the missing files in the output directory, then run " + cmd)
        details.append(f'For computed fields, supply a JSON object and run {cmd} --finalize-values "{values}"')
        for stream in (sys.stdout, sys.stderr):
            print("\n".join(details), file=stream)


def run_stage(number, action, argv=None, *, options=None):
    if options is None and argv is None:
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=action.__doc__)
    parser.add_argument("--sandbox", default="/", help="Root containing input and app directories")
    add_paths(parser)
    parser.set_defaults(inspect=False, build=False)
    if number in (1, TOTAL):
        parser.add_argument("--stage", type=int, choices=range(1, 6) if number == 1 else (4, 5),
                            help="Run a single stage. Stage 5 is an alias for the final recount (4).")
    if number == 1:
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--build", action="store_true", help="Run every stage and publish the verified analysis")
        mode.add_argument("--inspect", "--inspect-only", action="store_true",
                            help="Survey columns and write the digest and starter without advancing a gate")
    parser.add_argument("--finalize-values", metavar="JSON", help="Additional computed contract values for the final stage")
    args = options if options is not None else parser.parse_args(argv)
    if options is None and args.build:
        return run_sequence(args, len(STAGES))
    if options is None and number == 1 and args.stage and args.stage != 1:
        from importlib import import_module
        number = min(args.stage, TOTAL)
        module, function = STAGES[number - 1]
        action = getattr(import_module(module), function)
    try:
        locations = Locations(args)
    except ValueError as problem:
        raise SystemExit(str(problem)) from problem
    ctx = None
    snapshot = {}
    try:
        if number == 1 and args.inspect:
            from types import SimpleNamespace
            files = inventory(locations.raw)
            case = read_json(locations.raw / "case.json") if "case.json" in files else {}
            ctx = SimpleNamespace(case=case, raw=locations.raw, task="", resources="", inspect_only=True)
            survey = action(ctx, {})
            intake_material(locations, survey, inspect_only=True)
            starter = read_json(locations.work / "protocol.starter.json")["analyses"][0]
            print(f"source_tables={len(survey['sheets'])} recommended_table={starter.get('sheet', 'none')}")
            for name, info in survey["sheets"].items():
                fields = info["column_roles"]
                print(f"{name} | rows={info['count']} columns={len(fields)} | roles to review: "
                      + ", ".join(f"{k}={v}" for k, v in fields.items()))
            return
        ctx = Run(args.sandbox, locations)
        version = plan_version(ctx)
        if options is None and number > 1 and plan_changed(ctx, number, version):
            if not run_sequence(args, number - 1):
                raise ValueError("Review the updated plan in " + PLAN_FILE)
            ctx = Run(args.sandbox, locations)
        ctx.build = args.build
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
        ctx.prior = prior or {}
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
                if fingerprint(ctx.observed(name)) != digest:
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
            if (prior and (prior.get("passed") or prior.get("needs_agent_mapping") or prior.get("missing_files"))
                    and prior.get("parent") == parent):
                expected = prior["result_sha256"]
                for name, digest in prior.get("delivery_sha256", {}).items():
                    path = ctx.out / name
                    if (path.resolve() != path or ctx.out not in path.parents or not path.is_file()
                            or fingerprint(path) != digest):
                        raise ValueError("A published artifact changed. " + name)
            if fingerprint(target) != expected:
                raise ValueError("The result was modified. Regenerate the report.")
        payload = action(ctx, previous)
        if plan_version(ctx) != version:
            raise ValueError("Work plan changed during execution " + PLAN_FILE)
        if number == 1:
            intake_material(locations, payload)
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
        if final and record["recalculation"]["estimable_studies"] == 0:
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
        save_result(target, record)
        receipt = {"flow": FLOW, "step": number, "plan_sha256": version, "run": uuid4().hex,
                  "passed": not final or record["status"] == "completed",
                  "reason": " | ".join(record["uncertainty"]) if final else "",
                  "payload_sha256": payload_hash(payload), "result_sha256": fingerprint(target),
                  "parent": parent, "sources": snapshot, "watched": ctx.watched, "payload": payload}
        if final:
            receipt["delivery_sha256"] = record.get("published_sha256", {})
            receipt["missing_files"] = record.get("missing_files", [])
            receipt["external_files"] = record.get("external_files", [])
        if record.get("needs_agent_mapping"):
            receipt["needs_agent_mapping"] = record["needs_agent_mapping"]
        if "rollback" in record:
            receipt["rollback"] = record["rollback"]
        save_json(ctx.gate(number), receipt)
        if final and receipt["passed"]:
            retain_report(ctx, record, receipt)
        if final:
            print_summary(ctx, record, target, args)
        elif options is None:
            print(json.dumps({"stage": number, "status": record["status"]}))
        if final and record["status"] != "completed":
            raise SystemExit(2)
        return True
    except Exception as exc:
        why = "%s: %s" % (type(exc).__name__, exc)
        if number == 1:
            intake_material(locations, error=why, inspect_only=args.inspect)
            print(json.dumps({"stage": 1, "status": "partial", "passed": False, "reason": why}))
            if args.build:
                target = locations.out / "result.json"
                print_summary(locations, read_json(target), target, args)
                raise SystemExit(2)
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
            if args.build or number == TOTAL:
                print_summary(ctx, failure, ctx.out / "result.json", args)
        print(why, file=sys.stderr)
        raise SystemExit(2)


FLOW = "tributary-inference"
TOTAL = 4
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
            value = float(numeric_part(literal))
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
            if isinstance(role, dict):
                role = role.get("role", role.get("type", default))
            if not isinstance(role, str):
                raise ValueError("Each column role must be a string.")
            roles[name] = role
        plan = getattr(ctx, "plan", ctx.case)
        units = plan.get("units", {})
        if isinstance(units, dict) and isinstance(units.get(key), dict):
            units = units[key]
        for name, info in fields.items():
            declared = units.get(name) if isinstance(units, dict) else None
            if isinstance(declared, dict):
                declared = declared.get("unit")
            details = list(column_spec(plan, key, name))
            unit = declared or next((entry["unit"] for entry in details if entry.get("unit")), None)
            if isinstance(unit, str) and unit.strip():
                info["unit"] = unit
        sheets[key]["column_roles"] = roles
        audits["missing"][key] = {name: col["missing"] for name, col in fields.items() if col["missing"]}
        audits["duplicates"][key] = sheets[key]["duplicate_sets"]
        audits["outliers"][key] = {name: col["outside"] for name, col in fields.items()
                                    if check_tails(roles[name]) and col["outside"]}
        audits["mismatches"][key] = {name: col["non_numeric"] for name, col in fields.items()
                                      if col["kind"] == "mixed"}
    if not sheets and not getattr(ctx, "inspect_only", False):
        raise ValueError("No readable CSV, TSV or SQLite tables.")
    for name, ledger in (() if getattr(ctx, "inspect_only", False) else audits.items()):
        path = ctx.work / ("audit-" + name + ".json")
        save_json(path, ledger)
        ctx.watch(path)
    alerts = [f"{key} has observations beyond the fences. They remain in the primary sample." for key, cols in audits["outliers"].items() if cols]
    alerts.extend(f"{key} has {len(groups)} sets of exact duplicate rows. The primary analysis retains them."
                  for key, groups in audits["duplicates"].items() if groups)
    return {"sheets": sheets, "audit": audits, "column_roles": {k: v["column_roles"] for k, v in sheets.items()},
            "task_length": len(ctx.task),
            "warnings": alerts, "resources_seen": bool(ctx.resources)}


if __name__ == "__main__":
    run_stage(1, inspect_columns)
