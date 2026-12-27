import sys; sys.dont_write_bytecode = True
import secrets
import shutil
from contextlib import ExitStack, contextmanager

import csv
import hashlib
import json
from pathlib import Path
from shutil import copytree
import sqlite3
import subprocess
import tempfile
import unittest


STEPS = ("scan_columns", "fit_protocol", "write_findings", "recount_source")
BIN = Path(__file__).resolve().parents[1] / "scripts"
DATABASE = "汛期 #2.db"


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def invoke(root, stage, *extra):
    if not extra:
        if __package__:
            from .stage_runner import run_local
        else:
            from stage_runner import run_local
        return run_local(root, stage)
    return subprocess.run(
        [sys.executable, "-B", str(BIN / (STEPS[stage - 1] + ".py")),
         "--sandbox", str(root), *extra],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=60, cwd=root,
    )


def load_json(location):
    return json.loads(location.read_text(encoding="utf-8"))


def store_json(location, obj):
    location.write_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def fingerprints(root):
    return {file.relative_to(root).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in root.rglob("*") if file.is_file()}


def sample_campaign(folder):
    folder.mkdir()
    (folder / "task.md").write_bytes("按预先指定的检验比较三处断面的 COD。".encode())
    plan = [
        dict(kind="groups", sheet="水质.csv", by="station", value="COD",
             test=method, unit="mg/L") for method in ("anova", "kruskal")
    ] + [
        dict(kind="risk", sheet=DATABASE + "::砷 超标", by="tributary",
             value="above", exposed="西", event="1"),
        dict(kind="linear", sheet="水质.csv", value="COD", terms=["temp", "ph"]),
    ]
    store_json(folder / "case.json", {
        "case_id": "淤湾-007", "protocol": plan,
        "output_contract": {
            "required": ["studies", "report", "monitoring_round"],
            "fields": {"monitoring_round": {"value": "03B", "required": True}},
        },
    })
    # 站点 3 的末次读数模拟短时排放，主分析必须保留它。
    cod = [2, 3, 4, 4, 5, 6, 7, 8, 5, 6, 7, 8, 8, 9, 10, 11,
           9, 10, 11, 12, 13, 14, 15, 85]
    with (folder / "水质.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["station", "COD", "temp", "ph", "note"])
        for i, reading in enumerate(cod):
            writer.writerow([1 + i // 8, reading, 11 + i % 7, 6.5 + (3*i % 11)/10, "复瓶,留样"])
        writer.writerow([2, "", 14, 7.0, "缺测"])
    db = sqlite3.connect(folder / DATABASE)
    try:
        db.execute('CREATE TABLE "砷 超标" (tributary TEXT, above INTEGER)')
        db.executemany('INSERT INTO "砷 超标" VALUES (?, ?)',
                       [("东", 0)] * 8 + [("西", 1)] * 6 + [("西", 0)] * 2)
        db.commit()
    finally:
        db.close()


class BasinTrials(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        tmp = cleanup.enter_context(hydrology_sandbox())
        cls.base = tmp
        cls.reference = cls.base / "基准"
        cls.reference.mkdir()
        sample_campaign(cls.reference / "input")
        cls.before = fingerprints(cls.reference / "input")
        cls.snapshots = []
        for stage in (1, 2, 3):
            process = invoke(cls.reference, stage)
            if process.returncode:
                raise AssertionError((stage, process.stdout, process.stderr))
            cls.snapshots.append(load_json(cls.reference / "app/output/result.json"))

    def setUp(self):
        self.root = copytree(self.reference, self.base / self._testMethodName)
        self.work = self.root / "app/work"
        self.out = self.root / "app/output"

    def gate(self, stage):
        return load_json(self.work / f"gate-{stage}.json")

    def reject(self, stage):
        process = invoke(self.root, stage)
        self.assertNotEqual(process.returncode, 0, process.stdout)
        self.assertFalse(self.gate(stage)["passed"])
        self.assertEqual(load_json(self.out / "result.json")["status"], "partial")

    def test_checkpoint_and_complete_inventory(self):
        for number, snapshot in enumerate(self.snapshots, start=1):
            self.assertEqual(snapshot["status"], "partial")
            self.assertEqual(snapshot["case_id"], "淤湾-007")
            self.assertEqual(snapshot["monitoring_round"], "03B")
            self.assertTrue(self.gate(number)["passed"])
        first = self.gate(1)
        tables = first["payload"]["sheets"]
        self.assertEqual(tables[DATABASE + "::砷 超标"]["count"], 16)
        self.assertIn(self.before[DATABASE], json.dumps(first))
        self.assertEqual(tables["水质.csv"]["count"], 25)
        cols = tables["水质.csv"]["columns"]
        self.assertEqual(set(cols), {"station", "COD", "temp", "ph", "note"})
        self.assertEqual(cols["station"]["kind"], "code")
        self.assertEqual(cols["COD"]["kind"], "number")
        self.assertEqual(cols["COD"]["outside"], [24])

    def test_prespecified_primary_despite_smaller_rank_p(self):
        param, rank = self.snapshots[-1]["studies"][:2]
        self.assertEqual((param["n"], param["omitted"]), (24, [25]))
        evidence = param["evidence"]
        self.assertEqual(evidence["primary"], "anova")
        self.assertEqual(rank["evidence"]["primary"], "kruskal")
        self.assertAlmostEqual(evidence["cells"][0]["mean"], 4.875)
        self.assertAlmostEqual(evidence["cells"][-1]["shapiro"]["W"], 0.494198918)
        self.assertAlmostEqual(evidence["levene"]["F"], 1.045010507)
        self.assertEqual(evidence["anova"]["df"], [2, 21])
        self.assertAlmostEqual(evidence["anova"]["F"], 2.630851456)
        self.assertAlmostEqual(evidence["anova"]["p"], 0.095589967)
        self.assertAlmostEqual(evidence["anova"]["eta2"], 0.200356501)
        self.assertAlmostEqual(evidence["anova"]["omega2"], 0.119644137)
        self.assertAlmostEqual(evidence["kruskal"]["H"], 16.670980778)
        self.assertAlmostEqual(evidence["kruskal"]["epsilon2"], 0.724825251)
        self.assertAlmostEqual(evidence["kruskal"]["p"], 0.000239851545)
        self.assertEqual(evidence["trim"]["removed"], [24])
        self.assertEqual(evidence["trim"]["n"], 23)
        self.assertAlmostEqual(evidence["trim"]["anova"]["F"], 22.354485497)
        self.assertAlmostEqual(evidence["trim"]["kruskal"]["H"], 15.528395785)

    def test_holm_separate_families_and_ties(self):
        pairs = self.snapshots[-1]["studies"][0]["evidence"]["pairs"]
        self.assertEqual(len(pairs), 3)
        first = pairs[0]
        self.assertAlmostEqual(first["welch"]["t"], -3.100868365)
        self.assertAlmostEqual(first["welch"]["holm"], 3 * 0.007820749742)
        self.assertAlmostEqual(first["mwu"]["U"], 8.5)
        self.assertAlmostEqual(first["mwu"]["holm"], 0.015106386318)
        self.assertAlmostEqual(first["g"], -1.465865045)
        self.assertAlmostEqual(first["g95"][0], -2.586205970)
        self.assertAlmostEqual(first["g95"][1], -0.345524120)

    def test_zero_cell_exposure_direction(self):
        risk = self.snapshots[-1]["studies"][2]["evidence"]
        self.assertEqual(risk["counts"], [[6, 2], [0, 8]])
        self.assertEqual(risk["arms"], ["西", "东"])
        self.assertAlmostEqual(risk["fisher_p"], 1/143)
        self.assertAlmostEqual(risk["risk_difference"], 0.75)
        self.assertAlmostEqual(risk["odds_ha"], 44.2)
        self.assertAlmostEqual(risk["odds95"][0], 1.795389225)
        self.assertAlmostEqual(risk["odds95"][1], 1088.142879120)

    def test_high_influence_refit_and_reset(self):
        item = self.snapshots[-1]["studies"][3]
        self.assertEqual(item["omitted"], [25])
        fit = item["evidence"]
        self.assertAlmostEqual(fit["beta"][1], -0.44447805)
        self.assertAlmostEqual(fit["hc3"][1], 0.84773833)
        self.assertAlmostEqual(fit["hc3"][2], 6.69427554)
        self.assertEqual(fit["flagged"], [24])
        self.assertGreater(fit["cook_d"][-1], 4/24)
        self.assertEqual(fit["refit"]["n"], 23)
        self.assertAlmostEqual(fit["refit"]["beta"][1], 0.15391835)
        self.assertEqual(fit["reset2"]["df"], [1, 20])
        self.assertAlmostEqual(fit["reset2"]["F"], 0.403971999)

    def test_intervals_cover_measured_contrasts_and_robust_coefficients(self):
        groups, _, risk, regression = [s["evidence"] for s in self.snapshots[-1]["studies"]]
        pair = groups["pairs"][0]
        self.assertLess(pair["difference95"][0], pair["difference"])
        self.assertLess(pair["difference95"][1], 0)
        self.assertTrue(0 < risk["risk_difference95"][0] < .75 < risk["risk_difference95"][1] <= 1)
        for beta, error, limits in zip(regression["beta"], regression["hc3"], regression["beta95"]):
            self.assertAlmostEqual(sum(limits) / 2, beta)
            self.assertAlmostEqual((limits[1] - beta) / error, 1.95996398)

    def test_source_replay_and_delivery(self):
        process = invoke(self.root, 4)
        self.assertEqual(process.returncode, 0, process.stderr + process.stdout)
        final = load_json(self.out / "result.json")
        self.assertTrue(self.gate(4)["passed"])
        self.assertEqual(final["case_id"], "淤湾-007")
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["monitoring_round"], "03B")
        self.assertEqual(final["studies"], self.snapshots[-1]["studies"])
        self.assertEqual(final["report"], "report.md")
        report = (self.out / final["report"]).read_text(encoding="utf-8")
        for word in ["COD", "mg/L", "medians", "individual", "equivalence"]:
            self.assertIn(word, report)
        self.assertEqual(fingerprints(self.root / "input"), self.before)

    def restart_after_success(self, new_filename=None, required_files=None):
        check = invoke(self.root, 4)
        self.assertEqual(check.returncode, 0, check.stderr)
        previous = (self.out / "report.md").read_bytes()
        manifest = load_json(self.root / "input/case.json")
        manifest["protocol"][0]["unit"] = "mg L⁻¹"
        if new_filename:
            manifest["output_contract"]["output_filename"] = new_filename
        if required_files:
            manifest["required_files"] = required_files
        store_json(self.root / "input/case.json", manifest)
        for stage in (1, 2, 3):
            status = invoke(self.root, stage)
            self.assertEqual(status.returncode, 0, status.stderr)
        self.assertNotEqual(previous, (self.out / "report.md").read_bytes())
        return previous

    def assert_restored(self, step, accepted):
        record = load_json(self.out / "result.json")
        self.assertEqual(record["status"], "partial")
        self.assertTrue(record["rollback"]["restored"])
        self.assertIn("previous accepted version", record["rollback"]["reason"])
        self.assertEqual(self.gate(step)["rollback"], record["rollback"])
        self.assertFalse(record["all_present"])
        self.assertNotIn("report.md", record.get("artifacts", []))
        self.assertEqual(accepted, (self.out / "report.md").read_bytes())
        self.assertEqual(record["rollback"]["sha256"], hashlib.sha256(accepted).hexdigest())
        self.assertFalse(list(self.out.glob("*.writing")))

    def test_failed_report_regeneration_restores_last_approved_bytes(self):
        accepted = self.restart_after_success()
        store_json(self.work / "field_routes.json", {"sample": []})
        self.reject(3)
        self.assert_restored(3, accepted)

    def test_rejected_recalculation_restores_last_approved_bytes(self):
        accepted = self.restart_after_success()
        (self.out / "report.md").write_bytes(b"tampered after rendering")
        self.reject(4)
        self.assert_restored(4, accepted)

    def test_missing_top_level_file_restores_old_report_after_contract_failure(self):
        accepted = self.restart_after_success(required_files=["report.md", "absent.csv"])
        self.reject(4)
        self.assert_restored(4, accepted)
        record = load_json(self.out / "result.json")
        self.assertFalse(record["artifact_checks"]["absent.csv"]["present"])

    def test_output_filename_is_a_file_requirement_not_a_result_field(self):
        accepted = self.restart_after_success(new_filename="analysis.md")
        self.reject(4)
        self.assert_restored(4, accepted)
        record = load_json(self.out / "result.json")
        self.assertNotIn("output_filename", record)
        self.assertFalse(record["artifact_checks"]["analysis.md"]["present"])

    def test_matching_output_filename_promotes_only_the_new_accepted_report(self):
        past = self.restart_after_success(new_filename="/app/output/report.md")
        accepted = (self.out / "report.md").read_bytes()
        check = invoke(self.root, 4)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertNotEqual(past, accepted)
        self.assertNotIn("output_filename", load_json(self.out / "result.json"))
        (self.out / "report.md").write_bytes(b"corrupt candidate")
        self.reject(4)
        self.assert_restored(4, accepted)

    def test_corrupt_backup_never_overwrites_working_report(self):
        self.restart_after_success()
        candidate = (self.out / "report.md").read_bytes()
        path = self.work / "accepted-report.json"
        metadata = load_json(path)
        metadata["content"] = "不可信内容"
        store_json(path, metadata)
        (self.root / "input/task.md").write_bytes(b"changed")
        self.reject(4)
        final = load_json(self.out / "result.json")
        self.assertFalse(final["rollback"]["restored"])
        self.assertEqual((self.out / "report.md").read_bytes(), candidate)

    def test_report_addition_blocks_delivery(self):
        with (self.out / "report.md").open("ab") as stream:
            stream.write(b"\nCOD = 111 mg/L\n")
        self.reject(4)

    def test_json_drift_blocks_delivery(self):
        data = load_json(self.out / "result.json")
        data["studies"][2]["evidence"]["odds_ha"] /= 10
        store_json(self.out / "result.json", data)
        self.reject(4)

    def test_source_drift_blocks_delivery(self):
        raw = self.root / "input/水质.csv"
        raw.write_bytes(raw.read_bytes().replace(b",85,", b",84,"))
        self.reject(4)

    def test_independent_formula_detects_a_consistent_but_wrong_estimate(self):
        # 模拟计算阶段本身发生错误。重新生成下游报告，使文件间仍然一致。
        gate = self.gate(2)
        gate["payload"]["studies"][2]["evidence"]["odds_ha"] += 1
        canonical = json.dumps(gate["payload"], ensure_ascii=False, sort_keys=True, allow_nan=False)
        gate["payload_sha256"] = hashlib.sha256(canonical.encode()).hexdigest()
        store_json(self.work / "gate-2.json", gate)
        third = invoke(self.root, 3)
        self.assertEqual(third.returncode, 0, third.stderr)
        self.reject(4)
        self.assertIn("odds_ha", self.gate(4)["reason"])

    def test_changed_contract_value_is_detected(self):
        result = load_json(self.out / "result.json")
        result["monitoring_round"] = "未经批准的批次"
        store_json(self.out / "result.json", result)
        self.reject(4)

    def test_recheck_and_stale_descendants(self):
        for _ in range(2):
            check = invoke(self.root, 4)
            self.assertEqual(check.returncode, 0, check.stderr)
            result = load_json(self.out / "result.json")
            self.assertGreater(result["recalculation"]["numeric_checks"], 200)
        self.assertEqual(invoke(self.root, 1).returncode, 0)
        self.reject(3)

    def test_cannot_bypass_negative_gate(self):
        saved = self.gate(2)
        saved["passed"] = False
        store_json(self.work / "gate-2.json", saved)
        self.reject(3)

    def test_no_data_driven_method_substitution(self):
        path = self.root / "input/case.json"
        campaign = load_json(path)
        campaign["protocol"][0]["test"] = "pick_lowest_probability"
        store_json(path, campaign)
        first = invoke(self.root, 1)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.reject(2)


class Diagnostics(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        temp = cleanup.enter_context(hydrology_sandbox())
        self.root = temp
        self.raw = self.root / "input"
        self.raw.mkdir()
        self.work, self.out = self.root / "app/work", self.root / "app/output"
        (self.raw / "task.md").write_bytes("审核断面来水，再按诊断比较浓度。".encode("utf-16"))

    def prepare(self, groups, method="auto"):
        rows = ["站点编码\tPb (μg/L)\t附注"]
        rows += [f"{group:02d}\t{value}\t平水" for group, values in enumerate(groups, 1) for value in values]
        (self.raw / "断面.tsv").write_bytes(("\n".join(rows) + "\n").encode("utf-16"))
        store_json(self.raw / "case.json", {"case_id": "潮沟-3", "protocol": [
            {"kind": "groups", "by": "站点编码", "value": "Pb (μg/L)", "test": method}]})

    def stages(self, final=4):
        for stage in range(1, final+1):
            result = invoke(self.root, stage)
            self.assertEqual(result.returncode, 0, result.stderr)
        return load_json(self.out / "result.json")

    def test_four_distinct_audits_before_analysis(self):
        self.prepare([[1, 1, 2, 3, "ND"], [1, 2, 3, 90, "校验失败"]])
        record = self.stages(1)
        tables, key, column = record["audit"], "断面.tsv", "Pb (μg/L)"
        self.assertEqual(tables["missing"][key][column], [5])
        self.assertEqual(tables["duplicates"][key], [[1, 2]])
        self.assertEqual(tables["outliers"][key][column], [9])
        self.assertEqual(tables["mismatches"][key][column], [10])
        self.assertNotIn("附注", tables["mismatches"][key])
        for name, ledger in tables.items():
            self.assertEqual(load_json(self.work / ("audit-" + name + ".json")), ledger)
        store_json(self.work / "audit-outliers.json", {})
        self.assertNotEqual(invoke(self.root, 2).returncode, 0)

    def test_diagnostics_choose_anova_and_preserve_integer_labels(self):
        self.prepare([[1, 2, 3, 4, 5, 6, 7], [3, 4, 5, 6, 7, 8, 9]])
        record = self.stages()
        item = record["studies"][0]["evidence"]
        self.assertEqual(item["primary"], "anova")
        self.assertEqual(item["cells"][0]["label"], "01")
        self.assertGreater(item["levene"]["p"], .05)
        self.assertEqual(record["sheets"]["断面.tsv"]["columns"]["站点编码"]["kind"], "code")
        report = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertIn("Raw column audit", report)
        self.assertIn("prespecified rule", report)

    def test_asymmetric_tail_routes_to_ranks(self):
        self.prepare([[1, 1, 1, 2, 2, 2, 300], [2, 3, 4, 5, 6, 7, 8]])
        study = self.stages()["studies"][0]
        self.assertLess(study["evidence"]["cells"][0]["shapiro"]["p"], .05)
        self.assertEqual(study["evidence"]["primary"], "kruskal")

    def test_unequal_variance_routes_to_ranks_even_if_each_group_is_normal(self):
        self.prepare([[1, 2, 3, 4, 5, 6, 7, 8], [100, 200, 300, 400, 500, 600, 700, 800]])
        evidence = self.stages()["studies"][0]["evidence"]
        self.assertTrue(all(item["shapiro"]["p"] > .05 for item in evidence["cells"]))
        self.assertLess(evidence["levene"]["p"], .05)
        self.assertEqual(evidence["primary"], "kruskal")

    def test_no_variance_keeps_report_without_claiming_an_estimable_test(self):
        self.prepare([[3, 3, 3], [3, 3, 3]])
        self.stages(3)
        self.assertNotEqual(invoke(self.root, 4).returncode, 0)
        final = load_json(self.out / "result.json")
        self.assertEqual(final["status"], "partial")
        self.assertIsNone(final["studies"][0]["evidence"]["kruskal"])
        self.assertTrue(final["uncertainty"])
        report = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertIn("Zero variance", report)
        self.assertIn("Insufficient variation", report)

    def test_thousand_row_mixed_unit_headings_and_independent_category_codes(self):
        self.prepare([list(range(500)), list(range(600))])
        first = self.stages(1)["sheets"]["断面.tsv"]
        self.assertEqual(first["count"], 1100)
        self.assertEqual(first["columns"]["站点编码"]["kind"], "code")
        self.assertEqual(first["columns"]["Pb (μg/L)"]["kind"], "number")

    def test_stdlib_fallback_covers_groups_fisher_and_linear_model(self):
        sample_campaign(self.raw / "并流")
        for file in (self.raw / "并流").iterdir():
            (self.raw / file.name).write_bytes(file.read_bytes())
            file.unlink()
        self.stages(1)
        second = subprocess.run([sys.executable, "-B", "-S", str(BIN / "fit_protocol.py"),
                                 "--sandbox", str(self.root)], cwd=self.root, capture_output=True, timeout=40)
        self.assertEqual(second.returncode, 0, second.stderr)
        for stage in (3, 4):
            result = invoke(self.root, stage)
            self.assertEqual(result.returncode, 0, result.stderr)
        record = load_json(self.out / "result.json")
        self.assertEqual({study["backend"] for study in record["studies"]}, {"stdlib"})
        self.assertGreater(record["recalculation"]["independent_anchor_checks"], 20)
        self.assertAlmostEqual(record["studies"][0]["evidence"]["anova"]["F"], 2.630851456)


class CommandBoundary(unittest.TestCase):
    def test_help_works_with_no_manifest(self):
        with hydrology_sandbox() as folder:
            for stage in range(1, 5):
                with self.subTest(stage=stage):
                    process = invoke(Path(folder), stage, "--help")
                    self.assertEqual(process.returncode, 0, process.stderr)
                    self.assertIn("--sandbox", process.stdout)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_fresh_sandbox_refuses_premature_report(self):
        with hydrology_sandbox() as folder:
            root = Path(folder)
            sample_campaign(root / "input")
            process = invoke(root, 3)
            self.assertNotEqual(process.returncode, 0)
            self.assertFalse((root / "app/output/report.md").exists())


class DissolvedLead(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        temp = cleanup.enter_context(hydrology_sandbox())
        cls.pool = temp
        cls.template = cls.pool / "样本"
        raw = cls.template / "input"
        (raw / "environment").mkdir(parents=True)
        (raw / "environment/resources.yaml").write_bytes(b"offline: true\n")
        (raw / "task.md").write_bytes("比较两个断面的铅浓度，按原计划做秩检验。".encode())
        (raw / "lead.tsv").write_bytes(
            ("site\tPb\tbottle\n01\t0\t001\n01\t0.0\t002\n02\t2\t003\n02\t4\t004\n"
             "02\tND\t005\n02\t<LOD\t006\n01\t-999.00\t007\n02\tNaN\t008\n"
             "02\tinf\t009\n02\t仪器故障\t010\n").encode("utf-8-sig"))
        store_json(raw / "case.json", {
            "case_id": "支流-Pb-0003",
            "output_contract": {"result_json": {
                "required": ["lead_total", "lead_n", "p_value", "n_rows", "report_path"],
                "properties": {"lead_n": {"type": "integer"}, "p_value": {"type": "number"},
                               "not_requested": {"type": "string"}}}},
            "field_routes": {"lead_total": ["sheets", "lead.tsv", "count"], "lead_n": "studies.0.n"}
        })
        first = invoke(cls.template, 1)
        if first.returncode:
            raise AssertionError(first.stderr)
        cls.plan = [dict(kind="groups", sheet="lead.tsv", by="site", value="Pb",
                         test="kruskal", unit="ug/L")]
        store_json(cls.template / "app/work/protocol.json", cls.plan)
        second = invoke(cls.template, 2)
        if second.returncode:
            raise AssertionError(second.stderr)

    def setUp(self):
        self.root = copytree(self.template, self.pool / self._testMethodName)
        self.work = self.root / "app/work"
        self.result = self.root / "app/output/result.json"

    def test_external_plan_small_groups_censoring_and_dynamic_fields(self):
        for stage in (3, 4):
            proc = invoke(self.root, stage)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        result = load_json(self.result)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["lead_total"], result["n_rows"])
        self.assertEqual((result["lead_total"], result["lead_n"]), (10, 4))
        self.assertNotIn("not_requested", result)
        self.assertEqual(result["report_path"], "report.md")
        item = result["studies"][0]
        self.assertEqual(item["omitted"], [5, 6, 7, 8, 9, 10])
        self.assertEqual(item["evidence"]["cells"][0]["label"], "01")
        self.assertEqual(item["evidence"]["cells"][0]["mean"], 0)
        self.assertIn(7, result["sheets"]["lead.tsv"]["columns"]["Pb"]["missing"])
        self.assertIsNone(item["evidence"]["cells"][0]["shapiro"])
        self.assertIsNone(item["evidence"]["levene"])
        self.assertTrue(item["limits"])
        self.assertAlmostEqual(result["p_value"], item["evidence"]["kruskal"]["p"])
        self.assertTrue(load_json(self.work / "gate-1.json")["payload"]["resources_seen"])

    def test_external_protocol_revision_recomputes_before_reporting_and_preserves_tamper_checks(self):
        old = load_json(self.work / "gate-2.json")
        store_json(self.work / "protocol.json", [dict(self.plan[0], test="anova")])
        process = invoke(self.root, 3)
        self.assertEqual(process.returncode, 0, process.stderr)
        revised = load_json(self.work / "gate-2.json")
        self.assertNotEqual(revised["run"], old["run"])
        self.assertEqual(revised["payload"]["studies"][0]["evidence"]["primary"], "anova")
        sha = fingerprints(self.work)["protocol.json"]
        for step in range(1, 4):
            self.assertEqual(load_json(self.work / f"gate-{step}.json")["plan_sha256"], sha)
        forged = load_json(self.result)
        forged["studies"][0]["evidence"]["anova"]["p"] = 0.000001
        store_json(self.result, forged)
        self.assertNotEqual(invoke(self.root, 4).returncode, 0)
        self.assertFalse(load_json(self.work / "gate-4.json")["passed"])
        self.assertEqual(load_json(self.work / "gate-2.json")["run"], revised["run"])
        self.assertEqual(load_json(self.result)["status"], "partial")

    def test_inspect_edit_and_build_lead_analysis_in_disjoint_locations(self):
        raw = copytree(self.root / "input", self.root / "archive" / "Pb bottles")
        work = self.root / "processing" / "round 2" / "fits"
        out = self.root / "deliveries" / "wet season"
        before, other_case = fingerprints(raw), fingerprints(self.root / "app")
        locations = ("--input", str(raw), "--work", str(work), "--output", str(out))
        inspect = invoke(self.root, 1, "--inspect-only", *locations)
        self.assertEqual(inspect.returncode, 0, inspect.stderr)
        self.assertIn("lead.tsv", (work / "tributary_digest.md").read_text(encoding="utf-8"))
        self.assertFalse(list(work.glob("gate-*.json")))
        self.assertFalse(fingerprints(out))
        protocol = load_json(work / "protocol.starter.json")
        protocol["analyses"] = self.plan
        store_json(work / "protocol.json", protocol)
        extra = work / "contract_values.json"
        store_json(extra, {"lead_protocol_size": len(protocol["analyses"])})
        build = invoke(self.root, 1, "--build", "--finalize-values", str(extra), *locations)
        self.assertEqual(build.returncode, 0, build.stderr)
        result = load_json(out / "result.json")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["lead_n"], 4)
        self.assertEqual(result["lead_protocol_size"], len(self.plan))
        self.assertEqual(result["studies"][0]["evidence"]["primary"], "kruskal")
        self.assertTrue((out / "report.md").is_file())
        for step in range(1, 5):
            gate = load_json(work / f"gate-{step}.json")
            self.assertTrue(gate["passed"])
            self.assertEqual(gate["sources"], before)
        self.assertEqual(fingerprints(raw), before)
        self.assertEqual(fingerprints(self.root / "app"), other_case)

    def test_work_mapping_from_audited_values_and_its_fingerprint(self):
        mapping = self.work / "field_routes.json"
        store_json(mapping, {"p_value": "studies.0.evidence.kruskal.p"})
        proc = invoke(self.root, 3)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("work/field_routes.json", load_json(self.work / "gate-3.json")["watched"])
        store_json(mapping, {"p_value": "studies.0.evidence.anova.p"})
        self.assertNotEqual(invoke(self.root, 4).returncode, 0)
        self.assertIn("field_routes.json", load_json(self.work / "gate-4.json")["reason"])

    def test_absent_plan_is_not_silently_inferred(self):
        (self.work / "protocol.json").unlink()
        self.assertNotEqual(invoke(self.root, 2).returncode, 0)
        self.assertFalse(load_json(self.work / "gate-2.json")["passed"])

    def test_unknown_required_field_keeps_partial(self):
        path = self.root / "input/case.json"
        manifest = load_json(path)
        manifest["output_contract"]["required_fields"] = ["assay_recovery"]
        store_json(path, manifest)
        for stage in (1, 2, 3):
            proc = invoke(self.root, stage)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotEqual(invoke(self.root, 4).returncode, 0)
        result = load_json(self.result)
        self.assertIsNone(result["assay_recovery"])
        self.assertEqual(result["status"], "partial")
        self.assertIn("assay_recovery", str(result["uncertainty"]))
        self.assertFalse(load_json(self.work / "gate-4.json")["passed"])
        self.assertIn("assay_recovery", load_json(self.work / "gate-4.json")["reason"])

    def test_bad_header_and_malformed_rows_block_intake(self):
        raw = self.root / "input/lead.tsv"
        for body in (b"id\tPb\tPb\n1\t1\t2\n", b"id\tPb\n1\t0.1\textra\n"):
            with self.subTest(body=body):
                raw.write_bytes(body)
                self.assertEqual(invoke(self.root, 1).returncode, 0)
                self.assertFalse(load_json(self.work / "gate-1.json")["passed"])
                self.assertEqual(load_json(self.result)["status"], "partial")

    def test_one_sided_request_is_not_replaced(self):
        store_json(self.work / "protocol.json", [dict(self.plan[0], alternative="less")])
        self.assertNotEqual(invoke(self.root, 2).returncode, 0)
        self.assertIn("two-sided", load_json(self.work / "gate-2.json")["reason"])

    def test_dependent_samples_are_not_treated_as_independent(self):
        for option in ({"cluster": "site"}, {"repeated_measures": True}, {"paired": True}):
            with self.subTest(option=option):
                store_json(self.work / "protocol.json", [dict(self.plan[0], **option)])
                self.assertNotEqual(invoke(self.root, 2).returncode, 0)
                self.assertIn("repeated measures", load_json(self.work / "gate-2.json")["reason"])
        store_json(self.work / "protocol.json", {"analyses": self.plan, "cluster": "site"})
        self.assertNotEqual(invoke(self.root, 2).returncode, 0)
        self.assertIn("clustered", load_json(self.work / "gate-2.json")["reason"])
