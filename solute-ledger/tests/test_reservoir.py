import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import ExitStack, contextmanager

import codecs
import csv
import hashlib
import io
import json
import os
from pathlib import Path
from shutil import copytree
import subprocess
import unittest


BIN = Path(__file__).resolve().parents[1] / "scripts"
COMMANDS = ["index_batches", "mend_cells", "align_measures", "balance_rows", "balance_rows"]


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def write_json(path, value):
    path.write_bytes((json.dumps(value, ensure_ascii=False) + "\n").encode())


def read_json(path):
    return json.loads(path.read_bytes())


def hashes(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file()}


def csv_bytes(rows, codec="utf-8", sep=","):
    sink = io.StringIO(newline="")
    csv.writer(sink, lineterminator="\n", delimiter=sep, quoting=csv.QUOTE_ALL).writerows(rows)
    return sink.getvalue().encode(codec)


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, strict=True))


def execute(root, step, success=True, help_only=False):
    cmd = [sys.executable, "-B", str(BIN / (COMMANDS[step - 1] + ".py")), "--sandbox", str(root), *(["--stage", str(step)] if step >= 4 else [])]
    if help_only:
        cmd.append("--help")
    proc = subprocess.run(cmd, capture_output=True, cwd=root, timeout=35, text=True, encoding="utf-8",
                          env=dict(os.environ, PYTHONUTF8="1"))
    if proc.returncode != (0 if success or step == 1 else 2):
        raise AssertionError((step, proc.returncode, proc.stdout, proc.stderr))
    if help_only:
        return proc.stdout
    gate = read_json(root / f"app/work/gate-{step}.json")
    result = read_json(root / "app/output/result.json")
    if gate["passed"] is not success or result["status"] != ("completed" if success and step == 5 else "partial"):
        raise AssertionError((gate, result))
    return result


def source_case(root):
    raw = root / "input"
    (raw / "environment").mkdir(parents=True)
    (raw / "task.md").write_bytes("逐条对账，按水库断面、批次及指标去重。此表为发表的汇总表。".encode())
    (raw / "environment/resources.yaml").write_bytes(b"network: false\n")
    write_json(raw / "case.json", {
        "case_id": "水库-00027", "dictionary": "口径.json",
        "feeds": ["北岸.csv", "复测.tsv"],
        "field_routes": {"unique_usable": "counts.keep", "audited": "checks.input_unchanged"},
        "output_contract": {
            "required": ["case_id", "cleaned_data", "unique_usable", "audited", "report_path"],
            "result_json": {"required_fields": ["batch_id", "conflict_count"]},
            "fields": {"batch_id": {"type": "string", "value": "002-A"},
                       "unique_usable": {"type": "integer"}, "audited": {"type": "boolean"}},
            "output_filename": "可用测量.csv"}})
    write_json(raw / "口径.json", {
        "keys": ["site", "lot", "kind"], "summary": True, "sentinels": ["-777", "故障码"],
        "long": {"name": "kind", "amount": "value", "scale": "u"},
        "measures": {"Pb": {"to": "mg/L", "floor": 0, "ceiling": "5"},
                     "COD": {"to": "mg/L"}, "温度": {"to": "°C"}, "水温": {"to": "K"},
                     "Cu": {"to": "mg/L", "mass": "63.546"},
                     "溶质": {"to": "mmol/L", "mass": "3"},
                     "示踪剂": {"to": "umol/L", "mass": "50"}}})
    rows = [
        ["si\u200bte", "lot", "kind", "value", "u", "note"],
        [" ００１\u200b ", "01", "Pb", "１２５０Â±２０", "Âµg/L", "甲,乙"],
        ["001", "02", "Pb", "0.0", "mg/L", "甲,乙"],
        ["002", "02", "Pb", "0", "ug/L", "质控"],
        ["003", "01", "温度", "298.15 ± 0.20", "K", "水面"],
        ["004", "01", "水温", "0 ± 0.01", "℃", "冰点"],
        ["005", "01", "Pb", "0.001", "mg/L", ""],
        ["005", "01", "Pb", "2", "ug/L", ""],
        ["006", "01", "Cu", "1.1±0.2", "µmol/L", ""],
        ["007", "01", "示踪剂", "0.05", "mg/L", ""],
        ["008", "01", "溶质", "1", "mg/L", ""],
        ["009", "01", "COD", "2", "mmol/L", ""],
        ["010", "01", "COD", "123456789012345678901234567890123456789.123400", "ug/L", ""],
        ["011", "01", "Pb", "8", "mg/L", ""],
        ["012", "01", "Pb", "12±-1", "ug/L", ""],
        ["013", "01", "Pb", "50", "mg/kg", ""],
        ["014", "01", "Pb", "5", "", ""],
        ["", "01", "Pb", "1", "mg/L", ""],
        ["015", "01", "Ag", "1", "mg/L", ""],
        ["016", "01", "Pb", "0.25", "mg/L", "甲"],
        ["016", "01", "Pb", "0.25", "mg/L", "乙"],
        ["017", "01", "Pb", "10±2", "ug/L", ""],
        ["017", "01", "Pb", "10±3", "ug/L", ""],
        ["018", "01", "COD", "1E-4", "g/L", "多行\n原始备注"],
    ]
    tokens = ["", "N/A", "nd", "<LOD", "<LOQ", "-999.00", "-777", "故障码", "<0.01", "#VALUE!", "inf"]
    rows.extend([[str(20 + i).zfill(3), "01", "Pb", token, "mg/L", ""] for i, token in enumerate(tokens)])
    (raw / "北岸.csv").write_bytes(csv_bytes(rows, "utf-8-sig"))
    second = [["site", "lot", "kind", "value", "u", "note"],
              ["001", "01", "Pb", "1.25 ± 0.0200", "mg/L", "甲,乙"],
              ["001", "01", "COD", "0.040", "mg/L", "复测"]]
    (raw / "复测.tsv").write_bytes(csv_bytes(second, "gb18030", "\t"))


class Reservoir(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        temp = cleanup.enter_context(hydrology_sandbox())
        cls.pool = temp
        cls.base = cls.pool / "基准"
        source_case(cls.base)
        cls.before = hashes(cls.base / "input")
        cls.history = [execute(cls.base, i) for i in range(1, 6)]
        cls.final = cls.history[-1]
        cls.out = cls.base / "app/output"
        cls.ledger = read_csv(cls.out / "ledger.csv")
        cls.good = read_csv(cls.out / "可用测量.csv")

    def clone(self):
        return copytree(self.base, self.pool / self._testMethodName)

    def test_contract_and_early_checkpoint(self):
        for step, state in enumerate(self.history, 1):
            self.assertEqual(state["case_id"], "水库-00027")
            self.assertEqual(state["batch_id"], "002-A")
            self.assertIn("unique_usable", state)
            self.assertEqual(state["sources"], self.before)
            self.assertEqual(state["status"], "completed" if step == 5 else "partial")
            self.assertFalse(state["uncertainty"])
        self.assertEqual(self.final["cleaned_data"], "可用测量.csv")
        self.assertEqual(self.final["unique_usable"], len(self.good))
        self.assertEqual(self.final["conflict_count"], 6)
        self.assertIs(self.final["audited"], True)
        self.assertEqual(hashes(self.base / "input"), self.before)
        self.assertEqual(self.final["published_sha256"],
                         {k: v for k, v in hashes(self.out).items() if k != "result.json"})

    def test_string_integrity_and_reversible_repairs(self):
        edits = [json.loads(line) for line in (self.out / "repairs.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual({e["cause"] for e in edits}, {"bom", "invisible", "redecode", "digits", "trim"})
        self.assertEqual((edits[0]["row"], edits[0]["field"], edits[0]["before"][0]), (0, "site", "\ufeff"))
        chain = [e for e in edits if (e["field"], e["row"]) == ("site", 1)]
        self.assertEqual(chain[0]["before"], " ００１\u200b ")
        self.assertEqual(chain[-1]["after"], "001")
        self.assertEqual(self.good[0]["lot"], "01")
        self.assertEqual(json.loads(self.good[0]["context"]), {"note": "甲,乙"})
        self.assertEqual(json.loads(self.ledger[22]["context"])["note"], "多行\n原始备注")
        self.assertEqual(self.final["encodings"][1]["codec"], "gb18030")
        for path in self.out.iterdir():
            data = path.read_bytes()
            data.decode("utf-8")
            self.assertFalse(data.startswith(codecs.BOM_UTF8))
            self.assertNotIn(b"\r", data)

    def test_exact_unit_change_and_equivalent_retest(self):
        first, repeat = self.ledger[0], self.ledger[-2]
        self.assertEqual((first["reading"], first["spread"], first["unit"]), ("1.25", "0.02", "mg/L"))
        self.assertEqual(first["raw_unit"], "µg/L")
        self.assertEqual((repeat["decision"], repeat["kept_at"]), ("repeat", "北岸.csv#1"))
        self.assertEqual(self.ledger[1]["decision"], "keep")
        self.assertEqual(self.ledger[-1]["decision"], "keep")
        self.assertEqual(self.ledger[11]["reading"], "123456789012345678901234567890123456.7891234")
        self.assertEqual(self.ledger[22]["reading"], "0.1")

    def test_temperature_uses_offset_only_on_center(self):
        a, b = self.ledger[3:5]
        self.assertEqual((a["reading"], a["spread"]), ("25", "0.2"))
        self.assertEqual((b["reading"], b["spread"], b["raw_zero"]), ("273.15", "0.01", "1"))

    def test_moles_and_mass_require_dictionary_and_exact_decimal(self):
        copper, tracer, repeating, cod = self.ledger[7:11]
        self.assertEqual((copper["reading"], copper["spread"]), ("0.0699006", "0.0127092"))
        self.assertEqual(tracer["reading"], "1")
        self.assertEqual(repeating["qualifier"], "nonterminating")
        self.assertEqual(cod["qualifier"], "needs_mass")
        self.assertTrue(all(r["reading"] == "" and r["decision"] == "isolate" for r in (repeating, cod)))

    def test_zero_missing_detection_and_sentinels(self):
        for zero in self.ledger[1:3]:
            self.assertEqual((zero["qualifier"], zero["raw_zero"], zero["decision"]), ("zero", "1", "keep"))
        special = self.ledger[23:34]
        self.assertEqual([r["qualifier"] for r in special],
                         ["missing", "missing", "nd", "below_lod", "below_loq", "sentinel",
                          "sentinel", "sentinel", "censored", "invalid", "invalid"])
        self.assertTrue(all(r["decision"] == "isolate" and not r["reading"] for r in special))
        self.assertEqual(self.final["imputed"], 0)

    def test_invalid_units_and_incomplete_keys(self):
        self.assertEqual([r["qualifier"] for r in self.ledger[12:18]],
                         ["out_of_bounds", "negative_spread", "incompatible_unit", "no_unit",
                          "missing_key", "unknown_metric"])
        self.assertTrue(all(r["decision"] == "isolate" for r in self.ledger[12:18]))

    def test_no_conflict_averaging_or_arbitrary_survival(self):
        conflicts = read_csv(self.out / "conflicts.csv")
        self.assertEqual([r["site"] for r in conflicts], ["005", "005", "016", "016", "017", "017"])
        self.assertEqual([r["reading"] for r in conflicts[:2]], ["0.001", "0.002"])
        self.assertFalse({"005", "016", "017"} & {r["site"] for r in self.good})
        self.assertEqual(len(read_csv(self.out / "isolated.csv")) + len(self.good) + len(conflicts) + 1, 36)

    def test_published_counts_have_no_individual_inference(self):
        self.assertTrue(self.final["summary"])
        self.assertIs(self.final["population_inference"], False)
        report = (self.out / self.final["report_path"]).read_text(encoding="utf-8")
        self.assertIn("Published summary table", report)
        self.assertIn("do not support individual", report)
        self.assertIn("36 analyte measurements", report)
        self.assertEqual(self.final["checks"]["measurements"], 36)

    def test_input_addition_invalidates_delivery(self):
        root = self.clone()
        (root / "input/extra.csv").write_bytes(b"x\n1\n")
        result = execute(root, 5, False)
        self.assertIn("changed", str(result["uncertainty"]))

    def test_edited_work_product_is_blocked(self):
        root = self.clone()
        (root / "app/work/cleaned.csv").write_bytes(b"site,lead\n001,100\n")
        result = execute(root, 4, False)
        self.assertIn("cleaned.csv", str(result["uncertainty"]))
        execute(root, 5, False)

    def test_recompute_catches_consistent_but_wrong_conversion(self):
        root = self.clone()
        work = root / "app/work"
        gate = read_json(work / "gate-3.json")
        # 模拟执行端把温度误差也加了偏移，导出表和台账同步写错且指纹均正确。
        for name in ["ledger.csv", "cleaned.csv"]:
            path = work / name
            rows = read_csv(path)
            entry = next(row for row in rows if row["site"] == "003")
            entry["spread"] = "273.35"
            path.write_bytes(csv_bytes([list(rows[0])] + [list(row.values()) for row in rows]))
            gate["pins"][name] = hashlib.sha256(path.read_bytes()).hexdigest()
        write_json(work / "gate-3.json", gate)
        state = execute(root, 4, False)
        self.assertIn("Uncertainty", str(state["uncertainty"]))

    def test_rebuilt_first_gate_invalidates_old_descendants(self):
        root = self.clone()
        execute(root, 1)
        execute(root, 3, False)
        execute(root, 5, False)
