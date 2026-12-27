import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import ExitStack, contextmanager

import hashlib
import json
from pathlib import Path
import unittest

if __package__:
    from .test_reservoir import csv_bytes, execute, hashes, read_csv, read_json, write_json
else:
    from test_reservoir import csv_bytes, execute, hashes, read_csv, read_json, write_json


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class WetlandLimits(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        area = cleanup.enter_context(hydrology_sandbox())
        self.root = area
        self.raw = self.root / "input"
        self.work = self.root / "app/work"
        self.out = self.root / "app/output"
        self.raw.mkdir()
        (self.raw / "task.md").write_bytes("核验采样前后的检测限，保持原始样本编号。".encode("utf-16"))
        self.rules = {"keys": ["站点"], "long": {"name": "指标", "amount": "读数", "scale": "单位"},
                      "measures": {"铅": {"to": "mg/L", "lod": "2.5", "uloq": "8000", "ceiling": "3"}}}
        self.case = {"case_id": "湿地与湖泊-008", "assay": self.rules}
        self.header = ["站点", "指标", "读数", "单位", "来源", "采样日期"]
        self.rows = [["001", "铅", "500", "ug/L", "监测站", "2026-03-04"]]

    def process(self, stop=5, failure=False):
        write_json(self.raw / "case.json", self.case)
        (self.raw / "河汊.csv").write_bytes(csv_bytes([self.header] + self.rows, "utf-16"))
        initial = hashes(self.raw)
        for i in range(1, stop + 1):
            result = execute(self.root, i, not (failure and i == stop))
        self.assertEqual(initial, hashes(self.raw))
        return result

    def test_five_states_and_bound_values_are_separate(self):
        for i, value in enumerate(("<LOD", ">ULOQ", "≤ 5", ">13", "<LOQ", "ND", "", "-999", "bad", "0"), 2):
            self.rows.append([str(i), "铅", value, "ug/L", "监测站", "2026-03-04"])
        result = self.process()
        self.assertEqual(result["states"], {"measured": 2, "missing": 2, "censored": 5,
                                             "not_detected": 1, "invalid": 1})
        ledger = read_csv(self.out / "ledger.csv")
        self.assertEqual([r["reading_bound"] for r in ledger[1:6]], ["0.0025", "8", "0.005", "0.013", ""])
        self.assertEqual([r["bound_operator"] for r in ledger[1:6]], ["<", ">", "≤", ">", "<"])
        self.assertTrue(all(r["bound_unit"] == "mg/L" for r in ledger[1:5]))
        self.assertTrue(all(r["reading"] == "" for r in ledger[1:-1]))
        self.assertEqual((ledger[-1]["qualifier"], ledger[-1]["raw_zero"]), ("zero", "1"))

    def test_unknown_limit_never_turns_into_a_measurement(self):
        self.rules["measures"]["铅"].pop("lod")
        self.rows += [["002", "铅", "<LOD", "ug/L", "", ""], ["003", "铅", "<LOD=30", "ug/L", "", ""]]
        result = self.process()
        self.assertEqual(result["counts"]["isolate"], 2)
        unknown, known = read_csv(self.out / "isolated.csv")
        self.assertEqual((unknown["reading"], unknown["reading_bound"]), ("", ""))
        self.assertEqual((known["reading"], known["reading_bound"]), ("", "0.03"))

    def test_print_scientific_notation_and_area_reciprocal(self):
        self.rules["measures"].update({"功率": {"to": "W"}, "面积": {"to": "m²"},
                                       "着生藻": {"to": "m⁻²"}, "沉降": {"to": "mg/m²"}})
        values = [("功率", "1.20×10⁻³ mW", ""), ("面积", "3.5±0.25", "cm²"),
                  ("着生藻", "0.012", "cm⁻²"), ("沉降", "0.05", "ug/cm²"),
                  ("面积", "7", "cm^-2"), ("功率", "2 MW", "mW")]
        self.rows += [[str(i), name, value, unit, "", ""] for i, (name, value, unit) in enumerate(values, 2)]
        self.process()
        ledger = read_csv(self.out / "ledger.csv")[1:]
        self.assertEqual([r["reading"] for r in ledger], ["0.0000012", "0.00035", "120", "0.5", "", ""])
        self.assertEqual(ledger[1]["spread"], "0.000025")
        self.assertEqual(ledger[-2]["qualifier"], "incompatible_unit")
        self.assertEqual(ledger[-1]["qualifier"], "unit_conflict")

    def test_only_embedded_units_are_used_without_assuming_target_unit(self):
        self.rules.pop("long")
        self.rules["measures"] = {"功率": {"column": "额定功率", "to": "W"},
                                  "水温": {"column": "监测仪温度", "to": "°C"},
                                  "着生藻": {"column": "单位密度", "to": "m⁻²"}}
        self.header = ["站点", "额定功率", "监测仪温度", "单位密度"]
        self.rows = [["007", "1.20×10⁻³ mW", "273.15±0.2 K", "0.012 cm⁻²"],
                     ["008", "1.20×10⁻³", "12±0.1 °C", "ND"]]
        result = self.process()
        self.assertEqual((result["counts"]["keep"], result["counts"]["isolate"]), (4, 2))
        entries = read_csv(self.out / "ledger.csv")
        self.assertEqual([r["reading"] for r in entries], ["0.0000012", "0", "120", "", "12", ""])
        self.assertEqual(entries[0]["raw_reading"], "1.20×10⁻³ mW")
        self.assertEqual(entries[1]["spread"], "0.2")
        self.assertEqual(entries[3]["qualifier"], "no_unit")
        self.assertEqual(entries[5]["qualifier"], "nd")

    def test_zero_protection_and_explicit_opt_out(self):
        self.rules["missing_codes"] = ["-0.0"]
        self.rows.append(["002", "铅", "0.00", "ug/L", "", ""])
        self.assertEqual(self.process()["counts"]["keep"], 2)
        self.rules["allow_zero_sentinel"] = True
        result = self.process()
        self.assertEqual(result["counts"]["keep"], 1)
        self.assertEqual(read_csv(self.out / "isolated.csv")[0]["qualifier"], "sentinel")

    def test_outlier_and_ambiguous_date_are_nonblocking(self):
        self.rows.append(["002", "铅", "9900", "ug/L", "监测站", "03/04/2026"])
        result = self.process()
        self.assertEqual({w["code"] for w in result["warnings"]}, {"ambiguous_date", "out_of_bounds"})
        self.assertFalse(result["uncertainty"])
        self.assertEqual(result["status"], "completed")
        row = read_csv(self.out / "isolated.csv")[0]
        self.assertEqual(json.loads(row["context"])["采样日期"], "03/04/2026")
        self.assertEqual(row["reading"], "9.9")

    def test_zero_usable_records_remains_partial_with_reasons(self):
        self.rows[0][2] = "ND"
        result = self.process(failure=True)
        self.assertEqual(result["counts"]["keep"], 0)
        self.assertTrue(result["uncertainty"])
        self.assertIn("No usable readings", (self.out / "processing.md").read_text("utf-8"))

    def test_most_complete_order_invariance_and_row_lineage(self):
        self.rules["dedup"] = "most_complete"
        self.rows.append(["001", "铅", "800", "ug/L", "", ""])
        for reverse in (False, True):
            if reverse:
                self.rows.reverse()
            result = self.process()
            self.assertEqual(result["counts"]["superseded"], 1)
            self.assertEqual(read_csv(self.out / "cleaned.csv")[0]["reading"], "0.5")
            self.assertEqual(result["checks"]["lineage"], {"rows": 2, "cells": 12})
            self.assertEqual(len(read_csv(self.out / "row_lineage.csv")), 2)
            self.assertEqual(len(read_csv(self.out / "cell_lineage.csv")), 12)

    def test_authoritative_source_precedes_complete_but_untrusted_record(self):
        self.rules["dedup"] = {"strategy": "authority", "authority_column": "来源", "priority": ["质控室", "监测站"]}
        self.rows.append(["001", "铅", "800", "ug/L", "质控室", ""])
        self.process()
        self.assertEqual(read_csv(self.out / "cleaned.csv")[0]["reading"], "0.8")
        self.assertEqual(read_csv(self.out / "ledger.csv")[0]["kept_at"], "河汊.csv#2")
        self.assertEqual(len(read_csv(self.out / "conflicts.csv")), 2)

    def test_equal_authority_conflict_is_not_decided_by_order(self):
        self.rules["dedup"] = {"strategy": "authority", "authority_column": "来源", "priority": ["监测站"]}
        self.rows.extend([["001", "铅", "800", "ug/L", "监测站", ""], ["002", "铅", "80", "ug/L", "监测站", ""]])
        result = self.process()
        self.assertEqual(result["counts"]["conflict"], 2)
        self.assertEqual(read_csv(self.out / "cleaned.csv")[0]["站点"], "002")

    def test_keep_all_keeps_both_valid_values_and_marks_both_as_contested(self):
        self.rules["dedup"] = {"strategy": "keep_all"}
        self.rows.append(["001", "铅", "800", "ug/L", "", ""])
        result = self.process()
        self.assertEqual(result["counts"]["keep"], 2)
        self.assertEqual(result["conflict_rows"], 2)
        self.assertEqual([r["conflict_group"] for r in read_csv(self.out / "cleaned.csv")], ["1", "1"])

    def test_resealed_false_bound_caught_by_independent_reconstruction(self):
        self.rows.append(["002", "铅", "<LOD", "ug/L", "", ""])
        self.process(3)
        gate = read_json(self.work / "gate-3.json")
        for table in ("isolated.csv", "ledger.csv"):
            path = self.work / table
            rows = read_csv(path)
            rows[-1]["reading_bound"] = "2.5"
            path.write_bytes(csv_bytes([list(rows[0])] + [list(r.values()) for r in rows]))
            gate["pins"][table] = hashlib.sha256(path.read_bytes()).hexdigest()
        write_json(self.work / "gate-3.json", gate)
        self.assertIn("Detection limit", str(execute(self.root, 4, False)["uncertainty"]))

    def test_cell_lineage_includes_actual_pre_repair_text(self):
        self.rows[0][0] = "００１\u200b"
        self.process()
        origin = read_csv(self.out / "cell_lineage.csv")[0]
        self.assertEqual((origin["original"], origin["normalized"]), ("００１\u200b", "001"))
        self.assertEqual(json.loads(read_csv(self.out / "ledger.csv")[0]["source_row"]), ["河汊.csv", "", 1])

    def test_whitelist_is_explicit_and_missing_required_file_is_still_checked(self):
        self.case["output_contract"] = {"allowed_files": ["cleaned.csv", "result.json"]}
        result = self.process()
        self.assertEqual(set(hashes(self.out)), {"result.json", "cleaned.csv"})
        self.assertEqual(result["artifacts"], ["cleaned.csv"])
        self.case["output_contract"]["required_files"] = ["ledger.csv"]
        failure = self.process(failure=True)
        self.assertFalse(failure["all_present"])
        self.assertIn("ledger.csv", str(failure["uncertainty"]))


if __name__ == "__main__":
    unittest.main()
