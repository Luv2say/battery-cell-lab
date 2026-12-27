import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import ExitStack, contextmanager

import hashlib
import sqlite3
import subprocess
from contextlib import closing
import json
from pathlib import Path
import unittest

if __package__:
    from .test_reservoir import COMMANDS, csv_bytes, execute, hashes, read_csv, read_json, write_json
else:
    from test_reservoir import COMMANDS, csv_bytes, execute, hashes, read_csv, read_json, write_json


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class FieldBook(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        temp = cleanup.enter_context(hydrology_sandbox())
        self.root = temp
        self.raw = self.root / "input"
        self.raw.mkdir()
        self.work = self.root / "app" / "work"
        self.output = self.root / "app" / "output"
        (self.raw / "task.md").write_bytes("按断面与批次清洗湿地采样记录。".encode())
        self.case = {
            "case_id": "沼泽-A1",
            "assay": {"keys": ["断面", "批号"], "measures": {
                "Pb": {"column": "铅", "unit_column": "铅单位", "to": "ug/L"},
                "COD": {"column": "耗氧量", "from": "mg/L", "to": "mg/L"},
                "温度": {"column": "水温", "from": "K", "to": "°C"}}}}
        self.rows = [["断面", "批号", "铅", "铅单位", "耗氧量", "水温", "保留信息"],
                     ["0001", "A", "0.005", "mg/L", "3", "280.15", "α-CO₂"],
                     ["0001", "A", "5", "ug/L", "4", "280.15", "α-CO₂"],
                     ["0001", "B", "10", "μg/L", "ND", "273.15", "下游"]]
        self.table = self.raw / "survey.csv"
        self.table.write_bytes(csv_bytes(self.rows, "utf-16"))

    def run_to(self, last=5, fail=False):
        write_json(self.raw / "case.json", self.case)
        for stage in range(1, last + 1):
            state = execute(self.root, stage, not (fail and stage == last))
        return state

    def test_signed_intervals_and_offsets_have_no_fabricated_midpoint(self):
        self.rows[1][5], self.rows[2][5], self.rows[3][5] = "[271.15, 275.15]", "271.15–275.15", "280–279"
        self.table.write_bytes(csv_bytes(self.rows, "utf-32"))
        result = self.run_to()
        ledger = [r for r in read_csv(self.output / "ledger.csv") if r["analyte"] == "温度"]
        self.assertEqual([r["reading"] for r in ledger], ["[-2,2]", "[-2,2]", ""])
        self.assertEqual([r["decision"] for r in ledger], ["repeat", "keep", "isolate"])
        self.assertEqual(ledger[-1]["qualifier"], "reversed_interval")
        self.assertEqual(result["qualifiers"]["interval"], 2)
        self.assertTrue(all(r["value_field"] == "水温" and r["raw_zero"] == "" for r in ledger))

    def test_power_prefixes_are_case_sensitive_and_spread_is_scaled(self):
        self.case["assay"]["measures"] = {"电功率": {"column": "读数", "unit_column": "单位", "to": "W"}}
        self.table.write_bytes(csv_bytes([["断面", "批号", "读数", "单位"],
                                          ["1", "1", "1±0.5", "mW"], ["2", "1", "1±0.5", "MW"],
                                          ["3", "1", "-2~-1", "kW"], ["4", "1", "2", "mw"]], "gb18030"))
        self.run_to()
        ledger = read_csv(self.output / "ledger.csv")
        self.assertEqual([(r["reading"], r["spread"]) for r in ledger],
                         [("0.001", "0.0005"), ("1000000", "500000"), ("[-2000,-1000]", ""), ("", "")])
        self.assertEqual(ledger[-1]["qualifier"], "incompatible_unit")
        self.assertEqual(ledger[0]["unit_field"], "单位")

    def test_database_snapshot_attribution_and_no_sidecars(self):
        database = self.raw / "河滩 #3.db"
        with closing(sqlite3.connect(database)) as db:
            db.execute('CREATE TABLE "夏巡" (断面 TEXT, 批号, 铅, 铅单位, 耗氧量, 水温)')
            db.execute('INSERT INTO "夏巡" VALUES (?,?,?,?,?,?)', ("００１", "A", "3±1", "mg/L", None, "273.15"))
            db.commit()
        self.case["feeds"] = [{"source": database.name, "table": "夏巡"}]
        write_json(self.raw / "case.json", self.case)
        before = hashes(self.raw)
        self.run_to()
        self.assertEqual(before, hashes(self.raw))
        ledger = read_csv(self.output / "ledger.csv")
        self.assertEqual((ledger[0]["断面"], ledger[0]["source_table"], ledger[0]["reading"]), ("001", "夏巡", "3000"))
        self.assertEqual(ledger[1]["qualifier"], "missing")
        self.assertEqual(ledger[2]["qualifier"], "zero")

    def test_ambiguous_database_table_is_not_selected(self):
        database = self.raw / "archive.sqlite"
        with closing(sqlite3.connect(database)) as db:
            db.execute("CREATE TABLE wet(sample)")
            db.execute("CREATE TABLE dry(sample)")
        self.case["feeds"] = [database.name]
        self.run_to(last=1, fail=True)

    def test_reordered_equivalent_rows_keep_the_same_original_value(self):
        self.case["assay"]["measures"] = {"Pb": self.case["assay"]["measures"]["Pb"]}
        rows = [["断面", "批号", "铅", "铅单位"], ["001", "B", "0.015", "mg/L"], ["001", "B", "15", "ug/L"]]
        for pair in [rows[1:], rows[:0:-1]]:
            self.table.write_bytes(csv_bytes([rows[0]] + pair))
            self.run_to()
            winner, = read_csv(self.output / "cleaned.csv")
            self.assertEqual((winner["raw_unit"], winner["raw_reading"]), ("mg/L", "0.015"))
            self.assertEqual(pair[int(winner["line"]) - 1][2], winner["raw_reading"])

    def test_reordered_feeds_preserve_the_same_representative(self):
        self.case["feeds"] = ["z.csv", "survey.csv"]
        self.table.write_bytes(csv_bytes(self.rows[:2]))
        (self.raw / "z.csv").write_bytes(self.table.read_bytes())
        self.run_to()
        self.assertEqual({r["kept_at"] for r in read_csv(self.output / "ledger.csv") if r["decision"] == "repeat"},
                         {"survey.csv#1"})
        self.case["feeds"].reverse()
        self.run_to()
        self.assertEqual({r["origin"] for r in read_csv(self.output / "cleaned.csv")}, {"survey.csv"})

    def test_wide_table_is_audited_by_measurement(self):
        state = self.run_to()
        self.assertEqual(state["counts"], {"total": 9, "keep": 4, "repeat": 2,
                                            "conflict": 2, "isolate": 1})
        self.assertEqual(state["source_rows"], 3)
        self.assertIn(state["encodings"][0]["codec"], ("utf-16-le", "utf-16-be"))
        retained = read_csv(self.output / "cleaned.csv")
        self.assertEqual([r["reading"] for r in retained], ["5", "7", "10", "0"])
        self.assertEqual(json.loads(retained[0]["context"]), {"保留信息": "α-CO₂"})
        self.assertEqual(retained[3]["raw_zero"], "0")
        self.assertEqual(retained[3]["qualifier"], "zero")
        self.assertEqual({r["analyte"] for r in read_csv(self.output / "conflicts.csv")}, {"COD"})

    def test_dictionary_csv_and_exact_fixed_units(self):
        self.case["assay"]["measures"] = "量纲.csv"
        (self.raw / "量纲.csv").write_bytes(csv_bytes([
            ["analyte", "column", "from", "unit_column", "to"],
            ["Pb", "铅", "", "铅单位", "ug/L"], ["COD", "耗氧量", "mg/L", "", "ug/L"],
            ["温度", "水温", "K", "", "°C"]]))
        state = self.run_to()
        self.assertEqual(state["counts"]["total"], 9)
        self.assertEqual([r["reading"] for r in read_csv(self.output / "conflicts.csv")], ["3000", "4000"])

    def test_external_dictionary_and_dotted_contract_route(self):
        self.work.mkdir(parents=True)
        write_json(self.work / "assay.json", self.case.pop("assay"))
        self.case["output_contract"] = {"result_json": {"required": ["num_measures", "has_no_fill"]}}
        write_json(self.work / "field_routes.json", {"num_measures": "counts.total",
                                                     "has_no_fill": ["checks", "no_imputation"]})
        state = self.run_to()
        self.assertEqual(state["num_measures"], 9)
        self.assertIs(state["has_no_fill"], True)
        (self.work / "assay.json").write_bytes(b"{}")
        self.assertIn("assay.json", str(execute(self.root, 2, False)["uncertainty"]))

    def test_inspect_build_and_revise_lead_units_across_disjoint_locations(self):
        # Keep context identical for the two equivalent Pb readings in batch A.
        self.rows[2][4] = self.rows[1][4]
        self.table.write_bytes(csv_bytes(self.rows, "utf-16"))
        write_json(self.raw / "case.json", self.case)
        raw = shutil.copytree(self.raw, self.root / "archive" / "wetland bottles")
        work = self.root / "analyst" / "winter" / "scratch"
        output = self.root / "reports" / "lead survey"
        before = hashes(raw)
        scripts = Path(__file__).resolve().parents[1] / "scripts"

        def call(name, *args, code=0):
            proc = subprocess.run([sys.executable, "-B", str(scripts / (name + ".py")), *args,
                                   "--input", str(raw), "--work", str(work), "--output", str(output)],
                                  capture_output=True, cwd=self.root, timeout=45)
            self.assertEqual(proc.returncode, code, proc.stderr)
            self.assertNotIn(b"Traceback", proc.stderr)

        call("index_batches", "--inspect")
        self.assertIn("survey.csv", (work / "assay_digest.md").read_text(encoding="utf-8"))
        self.assertFalse(list(work.glob("gate-*.json")))
        self.assertFalse(hashes(output))
        rules = read_json(work / "assay.starter.json")
        rules["measures"] = {"Pb": rules["measures"]["Pb"]}
        write_json(work / "assay.json", rules)
        call("index_batches", "--build")
        self.assertEqual(read_json(output / "result.json")["counts"]["total"], 3)
        self.assertEqual([r["reading"] for r in read_csv(output / "cleaned.csv")], ["5", "10"])
        earlier = read_json(work / "gate-3.json")["run"]
        rules["measures"]["Pb"]["to"] = "mg/L"
        write_json(work / "assay.json", rules)
        call("balance_rows", "--stage", "5")
        revised = read_json(work / "gate-3.json")
        self.assertNotEqual(revised["run"], earlier)
        self.assertEqual(read_json(output / "result.json")["status"], "completed")
        self.assertEqual([r["reading"] for r in read_csv(output / "cleaned.csv")], ["0.005", "0.01"])
        plan_digest = hashes(work)["assay.json"]
        for number in range(1, 6):
            state = read_json(work / f"gate-{number}.json")
            self.assertTrue(state["passed"])
            self.assertEqual(state["plan_sha256"], plan_digest)
        (work / "ledger.csv").write_bytes(b"altered lead entries\n")
        call("balance_rows", "--stage", "5", code=2)
        self.assertEqual(read_json(output / "result.json")["status"], "partial")
        self.assertIn("ledger.csv", read_json(work / "gate-5.json")["reason"])
        self.assertEqual(read_json(work / "gate-3.json")["run"], revised["run"])
        self.assertEqual(hashes(raw), before)
        self.assertFalse((self.root / "app").exists())

    def test_missing_required_field_is_explicit(self):
        self.case["output_contract"] = {"required_fields": ["detection_method"]}
        result = self.run_to(5, fail=True)
        self.assertIn("detection_method", result)
        self.assertIsNone(result["detection_method"])
        self.assertIn("detection_method", read_json(self.work / "gate-5.json")["reason"])
        self.assertTrue((self.output / "processing.md").is_file())

    def test_reject_output_escape(self):
        self.case["delivery_names"] = {"cleaned": "../overwritten.csv"}
        self.run_to(5, fail=True)
        self.assertFalse((self.root / "app/overwritten.csv").exists())

    def test_qc_dictionary_is_applied_before_deduplication(self):
        self.case["assay"]["reject"] = {"质控": ["FAIL"]}
        for row, qc in zip(self.rows, ["质控", "PASS", "FAIL", "PASS"]):
            row.append(qc)
        self.table.write_bytes(csv_bytes(self.rows))
        state = self.run_to()
        self.assertEqual(state["counts"], {"total": 9, "keep": 5, "isolate": 4, "repeat": 0, "conflict": 0})
        self.assertEqual(state["checks"]["qc_rejected"], 3)
        self.assertTrue(all(json.loads(r["context"])["质控"] == "PASS"
                            for r in read_csv(self.output / "cleaned.csv")))
        self.assertEqual(read_csv(self.output / "isolated.csv")[0]["reading"], "5")

    def test_failed_nd_sentinel_invalid_and_outlier_never_displace_pass(self):
        self.case["assay"] = {"keys": ["site", "lot"], "reject": {"qc": ["FAIL"]},
                              "measures": {"Pb": {"from": "mg/L", "to": "mg/L", "floor": "0"}}}
        rows = [["site", "lot", "Pb", "qc"]]
        for site, value in enumerate(["1.2", "ND", "<LOD", "-999", "bad", "-0.05"]):
            rows.extend([[f"{site:03}", "01", "0.5", "PASS"], [f"{site:03}", "01", value, "FAIL"]])
        self.table.write_bytes(csv_bytes(rows))
        state = self.run_to()
        self.assertEqual(state["counts"], {"total": 12, "keep": 6, "isolate": 6, "repeat": 0, "conflict": 0})
        self.assertEqual(state["checks"]["qc_rejected"], 6)
        blocked = read_csv(self.output / "isolated.csv")
        self.assertEqual([row["qualifier"] for row in blocked],
                         ["numeric", "nd", "below_lod", "sentinel", "invalid", "out_of_bounds"])
        self.assertTrue(all(json.loads(row["qc_block"]) == ["qc"] for row in blocked))
        self.assertTrue(all(row["reading"] == "0.5" for row in read_csv(self.output / "cleaned.csv")))

    def test_missing_promised_file_is_not_marked_complete(self):
        self.case["output_contract"] = {"required_outputs": ["cleaned.csv", "lab_certificate.pdf"]}
        state = self.run_to(5, fail=True)
        self.assertIn("lab_certificate.pdf", str(state["uncertainty"]))
        self.assertFalse((self.output / "lab_certificate.pdf").exists())

    def test_missing_numeric_key_does_not_create_a_sample(self):
        self.rows[1][0] = "-999.00"
        self.table.write_bytes(csv_bytes(self.rows))
        state = self.run_to()
        self.assertEqual(state["qualifiers"]["missing_key"], 3)
        self.assertFalse(any(r["断面"] == "-999.00" for r in read_csv(self.output / "cleaned.csv")))

    def test_coexisting_censored_and_positive_values_are_not_resolved_by_order(self):
        self.rows[1][2] = "<LOQ"
        self.table.write_bytes(csv_bytes(self.rows))
        self.run_to()
        conflict = [r for r in read_csv(self.output / "conflicts.csv") if r["analyte"] == "Pb"]
        self.assertEqual([r["raw_reading"] for r in conflict], ["<LOQ", "5"])
        self.assertEqual(conflict[0]["reading"], "")

    def test_forbid_misclassifying_true_zero(self):
        self.case["assay"]["sentinels"] = ["0.00"]
        self.rows[3][2] = "0.000"
        self.table.write_bytes(csv_bytes(self.rows))
        result = self.run_to()
        self.assertEqual(result["warnings"][0]["code"], "zero_protected")
        self.assertTrue(any(r["raw_zero"] == "1" and r["reading"] == "0"
                            for r in read_csv(self.output / "cleaned.csv")))
        self.assertFalse(result["uncertainty"])

    def test_refuse_aliasing_headers(self):
        self.rows[0][-1] = " 断\u200b面 "
        self.table.write_bytes(csv_bytes(self.rows))
        self.assertIn("duplicate", str(self.run_to(2, fail=True)["uncertainty"]))

    def test_ragged_blank_and_replacement_character(self):
        for data in [csv_bytes(self.rows + [["0001", "B"]]), csv_bytes(self.rows) + b"\n",
                     csv_bytes(self.rows).replace(b"0001", "\ufffd".encode())]:
            with self.subTest(length=len(data)):
                self.table.write_bytes(data)
                self.run_to(2, fail=True)
                self.assertFalse((self.output / "cleaned.csv").exists())

    def test_dictionary_and_key_are_mandatory(self):
        original = self.case.pop("assay")
        self.run_to(1, fail=True)
        original["keys"] = []
        self.case["assay"] = original
        self.run_to(1, fail=True)
        original["keys"] = ["断面", "not found"]
        self.assertIn("not found", str(self.run_to(3, fail=True)["uncertainty"]))

    def test_multiple_candidates_require_explicit_selection(self):
        (self.raw / "suspect.csv").write_bytes(b"a,b\n1,2\n")
        self.run_to(1, fail=True)
        self.case["feeds"] = ["survey.csv"]
        result = self.run_to(1)
        self.assertIn("suspect.csv", result["sources"])

    def test_explicit_codec_must_agree_with_signature(self):
        self.case["feeds"] = [{"source": "survey.csv", "codec": "utf-8"}]
        self.assertIn("encoding", str(self.run_to(2, fail=True)["uncertainty"]))

    def test_empty_repair_log_and_no_forced_character_change(self):
        self.table.write_bytes(csv_bytes(self.rows))
        state = self.run_to()
        self.assertEqual(state["change_record"]["edits"], 0)
        self.assertTrue(state["all_present"])
        log = state["artifact_checks"]["repairs.jsonl"]
        self.assertEqual((log["bytes"], log["present"], log["sha256"]), (0, True, hashlib.sha256(b"").hexdigest()))
        self.assertEqual((self.output / "repairs.jsonl").read_bytes(), b"")

    def test_partial_result_survives_bad_parent_and_fresh_start(self):
        write_json(self.raw / "case.json", self.case)
        execute(self.root, 5, False)
        self.run_to(3)
        path = self.work / "gate-2.json"
        parent = read_json(path)
        parent["passed"] = False
        write_json(path, parent)
        execute(self.root, 4, False)
        self.assertFalse((self.output / "cleaned.csv").exists())

    def test_independent_no_imputation_check(self):
        self.run_to(3)
        gate = read_json(self.work / "gate-3.json")
        for name in ("ledger.csv", "isolated.csv"):
            path = self.work / name
            rows = read_csv(path)
            next(r for r in rows if r["qualifier"] == "nd")["reading"] = "0"
            path.write_bytes(csv_bytes([list(rows[0])] + [list(r.values()) for r in rows]))
            gate["pins"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
        write_json(self.work / "gate-3.json", gate)
        self.assertIn("Unapproved imputation", str(execute(self.root, 4, False)["uncertainty"]))

    def test_tampered_source_file_never_published(self):
        self.run_to(4)
        self.table.write_bytes(csv_bytes(self.rows[:2]))
        before = hashes(self.raw)
        execute(self.root, 5, False)
        self.assertEqual(hashes(self.raw), before)
        self.assertEqual(set(hashes(self.output)), {"result.json"})

    def test_all_commands_offer_help_without_side_effects(self):
        before = hashes(self.root)
        for step in range(1, len(COMMANDS) + 1):
            with self.subTest(stage=step):
                self.assertIn("--sandbox", execute(self.root, step, help_only=True))
        self.assertEqual(hashes(self.root), before)
