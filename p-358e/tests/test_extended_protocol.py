import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import ExitStack, contextmanager

import csv
import hashlib
import json
import math
from pathlib import Path
from shutil import copytree
import sqlite3
import subprocess
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
COMMANDS = ("scan_columns", "fit_protocol", "write_findings", "recount_source")
TABLE = """site,flow,COD,temp
01,2,3,12
01,3,2,13
01,4,4,15
01,6,6,14
02,4,5,19
02,5,7,18
02,8,9,21
02,7,6,20
02,7,6,20
02,6,ND,22
"""
PLAN = [{"kind": "correlation", "method": "pearson", "x": "flow", "y": "COD"},
        {"kind": "correlation", "method": "spearman", "x": "temp", "y": "load"}]


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def dump(path, obj):
    path.write_bytes(json.dumps(obj, ensure_ascii=False).encode())


def read(path):
    return json.loads(path.read_bytes())


def stage(root, n, ok=True):
    proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / (COMMANDS[n-1] + ".py")),
                           "--sandbox", str(root)], cwd=root, capture_output=True, timeout=90)
    result = read(root / "app/output/result.json")
    gate = read(root / f"app/work/gate-{n}.json")
    if (proc.returncode != (0 if ok or n == 1 else 2) or gate["passed"] is not ok
            or b"Warning:" in proc.stderr or b"Traceback (" in proc.stderr):
        raise AssertionError((n, proc.returncode, proc.stderr.decode(errors="replace"), gate.get("reason")))
    if result["status"] != ("completed" if ok and n == 4 else "partial"):
        raise AssertionError(result.get("uncertainty"))
    return result


class ExtendedProtocol(unittest.TestCase):
    def test_inspect_is_repeatable_and_keeps_previous_receipts(self):
        self.through(1)
        work = self.root / "app/work"
        gate = (work / "gate-1.json").read_bytes()
        receipt = (self.out / "result.json").read_bytes()
        for _ in range(2):
            proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / "scan_columns.py"), "--inspect",
                                   "--sandbox", str(self.root)], capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("river.csv", (work / "tributary_digest.md").read_text("utf8"))
            self.assertEqual(read(work / "protocol.starter.json")["analyses"][0]["sheet"], "river.csv")
            self.assertEqual((work / "gate-1.json").read_bytes(), gate)
            self.assertEqual((self.out / "result.json").read_bytes(), receipt)

    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        room = cleanup.enter_context(hydrology_sandbox())
        self.root = room
        self.raw, self.out = self.root / "input", self.root / "app/output"
        self.raw.mkdir()
        (self.raw / "river.csv").write_bytes(TABLE.encode("utf-16"))
        (self.raw / "task.md").write_bytes("分析断面流量与化学需氧量的关联。".encode())
        self.case = {"case_id": "河口-909", "derive": {"load": "flow * COD"}, "protocol": PLAN}
        self.manifest = self.raw / "case.json"

    def through(self, n=4):
        dump(self.manifest, self.case)
        for i in range(1, n + 1):
            result = stage(self.root, i)
        return result

    def test_complete_monitoring_plan_and_quality_ledgers(self):
        lines = ["site,side,visit,subject,flag,COD,flow,TSS"]
        for i in range(60):
            cod = 110.0 if i == 58 else 2 + (i % 7)*1.2 + (i//20)*2 + (i % 3)*.1
            flag = int(i % 20 < [6, 10, 14][i//20])
            lines.append(f"{1+i//20},{i%2},{('pre','post')[i%2]},{i//2},{flag},{cod},{1+i*.3},{i*i%17+.5}")
        (self.raw / "river.csv").write_bytes(("\n".join(lines)+"\n").encode())
        plan = [{"method": "describe", "value": "COD"}]
        plan += [{"method": m, "by": "side", "value": "COD"}
                 for m in ("welch_t", "student_t", "mann_whitney")]
        plan += [{"method": m, "by": "site", "value": "COD"}
                 for m in ("auto", "anova", "welch_anova", "kruskal")]
        plan += [{"method": m, "subject": "subject", "by": "visit", "levels": ["pre", "post"], "value": "COD"}
                 for m in ("paired_t", "wilcoxon")]
        plan += [{"method": m, "x": "flow", "y": "COD"} for m in ("pearson", "spearman")]
        plan += [{"method": "chi_square", "by": "site", "value": "flag"},
                 {"method": "fisher", "by": "side", "value": "flag", "event": 1, "exposed": 0},
                 {"method": "ols", "terms": ["flow", "TSS"], "value": "COD"}]
        self.case = {"case_id": "basin-monitor", "analysis_plan": {"analyses": plan},
                     "column_roles": {"subject": "identifier", "flow": "measurement"}}
        record = self.through()
        self.assertEqual(len(record["studies"]), 15)
        self.assertEqual(record["column_roles"]["river.csv"]["subject"], "identifier")
        self.assertEqual(len(list((self.out / "figures").glob("*.svg"))), 15)
        self.assertEqual(len(read(self.out / "assumptions.json")), 15)
        self.assertEqual(read(self.out / "analysis_evidence.json")["studies"], record["studies"])
        categorical = record["studies"][-3]["evidence"]
        self.assertAlmostEqual(categorical["cramers_v"], math.sqrt(6.4/60))
        self.assertAlmostEqual(categorical["p"], math.exp(-3.2))
        self.assertEqual(record["studies"][8]["n"], 30)
        model = record["studies"][-1]["evidence"]
        self.assertIsNotNone(model["reset2"])
        self.assertTrue(model["hc3"] and model["flagged"] and model["refit"])
        for name in ("raw_snapshot", "cleaned", "row_quality", "descriptives", "posthoc"):
            with (self.out / (name + ".csv")).open(encoding="utf8", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertTrue(rows, name)
            if name == "row_quality":
                self.assertEqual(len(rows), 60)
                self.assertIn("COD", rows[58]["tukey"])
                self.assertIn("COD", rows[58]["modified_z"])

    def test_approved_schema_metadata_and_forbidden_pragma(self):
        path = self.raw / "tributary.db"
        db = sqlite3.connect(path)
        try:
            db.execute("CREATE TABLE runoff (gauge TEXT, discharge REAL, salinity REAL)")
            db.commit()
        finally:
            db.close()
        original = path.read_bytes()
        sys.path.insert(0, str(SCRIPTS))
        try:
            from tributary_data import read_sql
            _, columns = read_sql(path, "PRAGMA table_info(runoff)")
            self.assertEqual([c["name"] for c in columns], ["gauge", "discharge", "salinity"])
            self.assertEqual(read_sql(path, "PRAGMA query_only")[1][0]["query_only"], "1")
            for sql in ("PRAGMA user_version=4", "PRAGMA query_only(0)", "PRAGMA writable_schema",
                        "PRAGMA journal_mode(WAL)", "PRAGMA table_info(runoff); DELETE FROM runoff"):
                with self.assertRaises(ValueError):
                    read_sql(path, sql)
        finally:
            sys.path.pop(0)
        self.assertEqual(path.read_bytes(), original)

    def test_empty_intake_has_digest_starter_and_nonpassing_gate(self):
        result = stage(self.root, 1, False)
        work = self.root / "app/work"
        self.assertTrue(result["uncertainty"])
        self.assertIn("case.json", (work / "tributary_digest.md").read_text("utf8"))
        self.assertTrue(read(work / "protocol.starter.json")["analyses"])

    def test_finalization_does_not_override_core_and_replays_typed_values(self):
        contract = {"required": ["flow_span"], "properties": {
            "flow_span": {"type": "object", "required": ["min", "max"],
                          "properties": {"min": {"type": "number"}, "max": {"type": "number"}}}}}
        self.case["output_contract"] = contract
        self.through(3)
        pending = stage(self.root, 4, False)
        self.assertEqual(pending["needs_agent_mapping"], ["flow_span"])
        path = self.root / "app/work/contract_values.json"
        cmd = [sys.executable, "-B", str(SCRIPTS / "recount_source.py"), "--sandbox", str(self.root),
               "--finalize-values", str(path)]
        for value in ({"min": 2}, {"min": False, "max": 8}, {"min": "2", "max": 8}):
            dump(path, {"flow_span": value})
            result = subprocess.run(cmd, capture_output=True, timeout=90)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(read(self.out / "result.json")["needs_agent_mapping"], ["flow_span"])
        dump(path, {"flow_span": {"min": 2, "max": 8}})
        for _ in range(2):
            result = subprocess.run(cmd, capture_output=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(read(self.out / "result.json")["flow_span"], {"min": 2, "max": 8})
        replay = self.root / "repeat-flow"
        copytree(self.raw, replay / "input")
        rerun = subprocess.run([sys.executable, "-B", str(self.out / "reproduce.py"), "--sandbox", str(replay)],
                               capture_output=True, timeout=90)
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        self.assertEqual(read(replay / "app/output/result.json")["flow_span"], {"min": 2, "max": 8})
        dump(path, {"status": "completed", "studies": []})
        self.assertEqual(subprocess.run(cmd, capture_output=True, timeout=90).returncode, 2)
        self.assertEqual(read(self.out / "result.json")["status"], "partial")

    def test_finalized_aliases_and_literal_descriptors_cannot_change_evidence(self):
        self.case["output_contract"] = {"fields": {
            "sample_sizes": {"type": "array"},
            "round": {"value": 0}, "baseline": {"const": {"wet": [False, 0]}},
            "flow_count": {"source": "studies.0.n", "type": "integer"}}}
        self.through(3)
        path = self.root / "app/work/additions.json"
        command = [sys.executable, "-B", str(SCRIPTS / "recount_source.py"), "--sandbox", str(self.root),
                   "--finalize-values", str(path)]
        for key, wrong in (("round", False), ("baseline", {"wet": [0, False]}), ("flow_count", 100)):
            dump(path, {key: wrong})
            proc = subprocess.run(command, capture_output=True, timeout=90)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            result = read(self.out / "result.json")
            self.assertEqual(result["needs_agent_mapping"], [key])
            self.assertIs(type(result["round"]), int)
            self.assertIs(result["baseline"]["wet"][0], False)
            self.assertEqual(result["flow_count"], 9)
        dump(path, {"round": 0, "baseline": {"wet": [False, 0]}, "flow_count": 9,
                    "catchment_summary": {"river": "Nile", "estimated": False, "visits": [9, 9]}})
        proc = subprocess.run(command, capture_output=True, timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = read(self.out / "result.json")
        self.assertEqual(result["sample_sizes"], [9, 9])
        self.assertIs(result["catchment_summary"]["estimated"], False)
        dump(path, {"sample_sizes": [100, 100]})
        proc = subprocess.run(command, capture_output=True, timeout=90)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("protected", str(read(self.out / "result.json")["uncertainty"]))

    def test_integer_measurement_override_controls_both_tail_flags(self):
        values = [1, 1, 1, 2, 2, 2, 3, 3, 3, 99]
        rows = ["station_code,turbidity"] + [f"{v},{v}" for v in values]
        (self.raw / "river.csv").write_bytes(("\n".join(rows)+"\n").encode())
        self.case = {"case_id": "stream-19", "column_roles": {"station_code": "identifier",
                                                               "turbidity": "measurement"},
                     "protocol": [{"kind": "describe", "value": "turbidity"}]}
        result = self.through()
        self.assertEqual(result["audit"]["outliers"]["river.csv"], {"turbidity": [10]})
        self.assertEqual(result["studies"][0]["n"], 10)
        with (self.out / "row_quality.csv").open(encoding="utf8", newline="") as stream:
            quality = list(csv.DictReader(stream))
        self.assertEqual(quality[-1]["tukey"], "turbidity")
        self.assertEqual(quality[-1]["modified_z"], "turbidity")

    def test_required_unions_and_boolean_number_literals(self):
        sys.path.insert(0, str(SCRIPTS))
        try:
            from scan_columns import valid_value
        finally:
            sys.path.pop(0)
        for rule in ({"type": ["null", "number"]}, {"type": ["number", "invalid"]}):
            self.assertTrue(valid_value(0, rule))
            for value in (False, "3", "river", {}, None):
                self.assertFalse(valid_value(value, rule))
        self.assertFalse(valid_value(8, {"type": "not_a_type"}))
        for descriptor in ("value", "const"):
            self.assertFalse(valid_value({"dry": [0, 1]}, {descriptor: {"dry": [False, True]}}))
            self.assertFalse(valid_value(1, {descriptor: True}))
            self.assertTrue(valid_value(False, {descriptor: False}))
        self.assertFalse(valid_value(0, {"value": 0, "const": False}))
        self.assertFalse(valid_value({"zone": [False]}, {"enum": [{"zone": [0]}]}))

    def test_correlation_fisher_z_holm_and_duplicate_sensitivity(self):
        record = self.through()
        first, second = record["studies"]
        self.assertEqual(first["member_keys"], list(range(1, 10)))
        self.assertEqual(first["omitted"], [10])
        self.assertEqual(first["duplicate_sensitivity"]["removed"], [9])
        self.assertEqual(first["duplicate_sensitivity"]["n"], 8)
        a, b = (item["evidence"] for item in (first, second))
        self.assertNotEqual(first["duplicate_sensitivity"]["evidence"]["estimate"], a["estimate"])
        self.assertAlmostEqual(math.atanh(a["ci"][1]) - math.atanh(a["estimate"]),
                               1.959963984540054 / math.sqrt(6))
        self.assertEqual(b["ci_method"], "fisher_z_approximate")
        lo, hi = sorted((a, b), key=lambda item: item["p"])
        self.assertAlmostEqual(lo["holm_p"], min(1., lo["p"] * 2))
        self.assertAlmostEqual(hi["holm_p"], max(hi["p"], lo["holm_p"]))
        self.assertNotIn("load", record["sheets"]["river.csv"]["columns"])
        self.assertTrue(record["warnings"])
        self.assertEqual(record["uncertainty"], [])
        self.assertGreater(record["recalculation"]["independent_anchor_checks"], 10)
        report = (self.out / "report.md").read_text("utf8")
        for term in ("Fisher-z", "Holm", "refit n = 8", "Spearman"):
            self.assertIn(term, report)
        self.assertNotIn("{'", report)

    def test_full_evidence_and_standalone_replay(self):
        self.case["output_contract"] = {"required_files": ["members.csv"]}
        record = self.through()
        self.assertEqual({p.name for p in self.out.iterdir()}, {
            "report.md", "result.json", "analyses.json", "members.csv", "exclusions.csv",
            "exclusions.json", "reproduce.py", "audit-missing.json", "audit-mismatches.json",
            "audit-outliers.json", "audit-duplicates.json", "figures", "descriptives.csv", "posthoc.csv",
            "raw_snapshot.csv", "cleaned.csv", "row_quality.csv", "assumptions.json", "analysis_evidence.json"})
        with (self.out / "members.csv").open(encoding="utf8", newline="") as stream:
            self.assertEqual(len(list(csv.DictReader(stream))), 18)
        self.assertEqual(len(read(self.out / "exclusions.json")), 2)
        recovered = self.root / "独立重放"
        copytree(self.raw, recovered / "input")
        cmd = [sys.executable, "-B", str(self.out / "reproduce.py"), "--sandbox", str(recovered)]
        proc = subprocess.run(cmd, cwd=recovered, capture_output=True, timeout=90)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        restored = read(recovered / "app/output/result.json")
        self.assertEqual(record["studies"], restored["studies"])
        (recovered / "input/river.csv").write_bytes(b"different")
        self.assertNotEqual(subprocess.run(cmd, cwd=recovered, capture_output=True, timeout=30).returncode, 0)

    def test_whitelist_only_result_and_no_unrequested_report(self):
        self.case["output_contract"] = {"allowed_files": ["result.json"], "required": ["sample_sizes"]}
        record = self.through()
        self.assertIsNone(record["report"])
        self.assertEqual(record["sample_sizes"], [9, 9])
        self.assertTrue(record["all_present"])
        self.assertTrue((self.root / "app/work/report.md").is_file())
        self.assertEqual([p.name for p in self.out.iterdir()], ["result.json"])

    def test_allowlist_cannot_bypass_required_artifacts(self):
        self.case["output_contract"] = {"allowed_files": ["result.json"], "required_files": ["report.md"]}
        self.through(3)
        bad = stage(self.root, 4, False)
        self.assertFalse(bad["all_present"])
        self.assertIn("report.md", str(bad["uncertainty"]))

    def test_contract_mapping_coverage_and_explicit_source(self):
        self.case["protocol"] = PLAN[:1]
        self.case["output_contract"] = {"required_fields": ["method", "p_value", "confidence_interval",
                                                             "n_valid", "p_adjusted", "r", "validated"],
                                        "fields": {"validated": {"source": "recalculation.report_identical",
                                                                  "type": "boolean"}},
                                        "allowed_files": ["result.json", "analyses.json"]}
        record = self.through()
        self.assertTrue(record["validated"])
        self.assertEqual(record["contract_coverage"]["unresolved"], [])
        self.assertEqual(record["method"], "pearson")
        self.assertEqual(record["n_valid"], 9)
        self.assertEqual(record["p_adjusted"], record["p_value"])
        self.assertEqual(record["r"], record["studies"][0]["evidence"]["estimate"])
        self.assertEqual(record["artifacts"], ["analyses.json"])

    def test_explicit_exploration_uses_repeated_integer_codes_as_groups(self):
        self.case = {"case_id": "断面-801", "auto_explore": True}
        result = self.through()
        order = result["studies"][0]["order"]
        self.assertTrue(order["exploratory"])
        self.assertEqual((order["kind"], order["by"], order["value"]), ("groups", "site", "flow"))
        self.assertTrue(any("Exploratory" in warning for warning in result["warnings"]))

    def test_auto_exploration_ignores_unique_station_and_bottle_ids(self):
        lines = ["station_id,bottle,depth,flow"]
        lines += [f"{100+i},{200+i},{i+0.5},{i*i+0.2}" for i in range(7)]
        (self.raw / "river.csv").write_bytes(("\n".join(lines) + "\n").encode())
        self.case = {"case_id": "河口-008", "protocol": "auto"}
        study = self.through()["studies"][0]
        self.assertEqual(study["order"]["kind"], "correlation")
        self.assertEqual((study["order"]["x"], study["order"]["y"]), ("depth", "flow"))

    def test_optional_unestimable_correlation_does_not_hide_valid_result(self):
        self.case["derive"] = {"constant": "1"}
        self.case["protocol"] = [PLAN[0], dict(PLAN[1], y="constant")]
        record = self.through()
        self.assertIsNone(record["studies"][1]["evidence"]["p"])
        self.assertTrue(record["warnings"])
        self.assertEqual(record["uncertainty"], [])

    def test_unsafe_derive_and_name_collision_are_refused(self):
        for expr in ({"load": "flow.__class__"}, {"load": "min(flow,COD)"}, {"COD": "42"},
                     {"load": "unknown * 2"}, {"load": "flow[0]"}):
            with self.subTest(expr=expr):
                self.case["derive"] = expr
                self.through(1)
                stage(self.root, 2, False)

    def test_unusual_heading_arithmetic_and_invalid_domains(self):
        (self.raw / "river.csv").write_bytes(TABLE.replace("COD", "COD (mg/L)").encode())
        self.case["derive"] = [{"name": "ratio", "expression": 'sqrt(col("COD (mg/L)") - 2) / (flow - 2)'}]
        self.case["protocol"] = [dict(PLAN[0], y="ratio")]
        study = self.through()["studies"][0]
        self.assertEqual(study["omitted"], [1, 10])
        self.assertEqual(study["n"], 8)

    def test_paired_statistics_use_complete_subjects_not_marginal_means(self):
        table = "station,visit,COD\n01,post,7\n02,pre,6\n03,pre,4\n01,pre,3\n02,post,8\n03,post,3\n04,pre,90\n"
        (self.raw / "river.csv").write_bytes(table.encode())
        self.case.pop("derive")
        self.case["protocol"] = [dict(kind="paired_compare", method=m, subject="station",
                                      by="visit", value="COD", levels=["pre", "post"])
                                 for m in ("paired_t", "wilcoxon")]
        records = self.through()["studies"]
        for item in records:
            self.assertEqual(item["n"], 3)
            self.assertEqual(item["omitted"], [7])
            evidence = item["evidence"]
            self.assertAlmostEqual(evidence["mean_difference"], 5/3)
            self.assertNotEqual(evidence["mean_difference"], evidence["marginal_difference"])
        self.assertIsNone(records[1]["evidence"]["ci"])
        self.assertIsNotNone(records[0]["evidence"]["ci"])

    def test_select_with_authorizer_and_preserved_snapshot(self):
        db = self.raw / "river.db"
        connection = sqlite3.connect(db)
        try:
            connection.execute("CREATE TABLE stations (id INTEGER, flow REAL, COD REAL)")
            connection.executemany("INSERT INTO stations VALUES (?,?,?)",
                                   [(1, 1., 3.), (2, 2., 4.), (3, 4., 3.), (4, 7., 9.), (5, 9., 7.)])
            connection.commit()
        finally:
            connection.close()
        old = db.read_bytes()
        self.case["protocol"] = [dict(PLAN[0], sheet="river.db",
                                     sql="WITH q AS (SELECT * FROM stations) SELECT * FROM q ORDER BY id")]
        record = self.through()
        self.assertEqual(record["studies"][0]["n"], 5)
        for sql in ("DELETE FROM stations", "WITH q AS (SELECT 1) DELETE FROM stations",
                    "SELECT random() FROM stations", "SELECT 1; SELECT 2"):
            self.case["protocol"][0]["sql"] = sql
            self.through(1)
            stage(self.root, 2, False)
            self.assertEqual(old, db.read_bytes())
        (self.raw / "river.db-wal").write_bytes(b"incomplete")
        stage(self.root, 1, False)

    def test_resealed_false_interval_and_holm_probability_are_recomputed(self):
        self.through(2)
        path = self.root / "app/work/gate-2.json"
        original = path.read_bytes()
        for key in ("ci", "holm_p"):
            saved = json.loads(original)
            spot = saved["payload"]["studies"][0]["evidence"]
            if key == "ci":
                spot[key][0] += .08
            else:
                spot[key] += .09
            canonical = json.dumps(saved["payload"], ensure_ascii=False, sort_keys=True, allow_nan=False)
            saved["payload_sha256"] = hashlib.sha256(canonical.encode()).hexdigest()
            dump(path, saved)
            stage(self.root, 3)
            self.assertIn("mismatch", str(stage(self.root, 4, False)["uncertainty"]))


if __name__ == "__main__":
    unittest.main()
