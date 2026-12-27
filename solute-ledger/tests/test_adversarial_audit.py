"""End-to-end adversarial audits on generated data, including resealed work products."""
import sys
sys.dont_write_bytecode = True

from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from zipfile import ZipFile, ZipInfo

if __package__:
    from .test_reservoir import BIN, csv_bytes, execute, hashes, read_csv, read_json, write_json
else:
    from test_reservoir import BIN, csv_bytes, execute, hashes, read_csv, read_json, write_json


LONG = {"name": "metric", "amount": "value", "scale": "scale"}
FLAGS = ("conversion_exact", "display_rounded", "recoverable_from_display")


def workbook(path, names=("Lake",), fault=""):
    """A minimal OOXML workbook with inline, rich shared, numeric and omitted cells."""
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006/relationships"
    with ZipFile(path, "w") as archive:
        sheets, targets = [], []
        for i, name in enumerate(names, 1):
            sheets.append(f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>')
            target = f"worksheets/sheet{i}.xml"
            link = "../" + target if fault == "relationship" else target
            targets.append(f'<Relationship Id="rId{i}" Type="{rel}/worksheet" Target="{link}"/>')
            prefix = '<!DOCTYPE worksheet [<!ENTITY xx "001">]>' if fault == "entity" else ""
            formula = "<f>1+1</f>" if fault == "formula" else ""
            archive.writestr("xl/" + target, prefix + f'''<worksheet xmlns="{ns}"><sheetData>
              <row r="1"><c r="A1" t="inlineStr"><is><t>site</t></is></c>
                <c r="B1" t="inlineStr"><is><t>note</t></is></c>
                <c r="C1" t="inlineStr"><is><t>Pb</t></is></c></row>
              <row r="2"><c r="A2" t="s"><v>0</v></c><c r="C2">{formula}<v>{i}.2300</v></c></row>
              <row r="3"><c r="A3" t="inlineStr"><is><t>00008</t></is></c>
                <c r="B3" t="inlineStr"><is><t xml:space="preserve"> lab &amp; field </t></is></c>
                <c r="C3" t="inlineStr"><is><t>&lt;０．５０ mg/L</t></is></c></row>
              </sheetData></worksheet>''')
        archive.writestr("xl/workbook.xml", f'<workbook xmlns="{ns}" xmlns:r="{rel}">'
                         f'<sheets>{"".join(sheets)}</sheets></workbook>')
        archive.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{pkg}">'
                         f'{"".join(targets)}<Relationship Id="strings" Type="{rel}/sharedStrings" '
                         'Target="sharedStrings.xml"/></Relationships>')
        archive.writestr("xl/sharedStrings.xml", f'<sst xmlns="{ns}"><si>'
                         '<r><t>000</t></r><r><t>07</t></r></si></sst>')
        if fault == "traversal":
            archive.writestr("../outside.xml", "<x/>")
        if fault == "symlink":
            info = ZipInfo("xl/link")
            info.create_system = 3
            info.external_attr = 0o120777 << 16
            archive.writestr(info, "workbook.xml")


class AdversarialAudit(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.raw = self.root / "input"
        self.raw.mkdir()
        self.work, self.out = self.root / "app/work", self.root / "app/output"
        (self.raw / "task.md").write_bytes(b"Audit water monitoring records without imputation.")
        self.rules = {"keys": ["site"], "measures": {"Pb": {"from": "mg/L", "to": "mg/L"}}}
        self.case = {"case_id": "audit", "assay": self.rules}

    def invoke(self, script, *args):
        proc = subprocess.run([sys.executable, "-B", str(script), *map(str, args)],
                              cwd=self.root, capture_output=True, timeout=60)
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))

    def prepare(self, rows=None):
        if rows is not None:
            (self.raw / "sample.csv").write_bytes(csv_bytes(rows))
        write_json(self.raw / "case.json", self.case)

    def build(self, rows=None):
        self.prepare(rows)
        before = hashes(self.raw)
        self.invoke(BIN / "index_batches.py", "--sandbox", self.root, "--build")
        self.assertEqual(before, hashes(self.raw))
        result = read_json(self.out / "result.json")
        self.assertEqual(result["status"], "completed", result.get("uncertainty"))
        return result

    def replay(self):
        fresh = self.root / "independent"
        shutil.copytree(self.raw, fresh / "input")
        runner = shutil.copyfile(self.out / "reproduce.py", fresh / "reproduce.py")
        self.invoke(runner, "--sandbox", fresh)
        repeated = read_json(fresh / "app/output/result.json")
        self.assertEqual(repeated["status"], "completed")
        self.assertEqual(repeated["published_sha256"], read_json(self.out / "result.json")["published_sha256"])
        self.assertEqual(hashes(fresh / "app/output"), hashes(self.out))

    def test_eight_row_summary_preserves_row_grain_states_and_replay(self):
        self.rules.update(layout="wide_table", summary=True, keys=["site", "visit"], measures={
            "Pb": {"to": "mg/L"}, "pH": {"dimensionless": True, "to": "pH", "floor": 0, "ceiling": 14},
            "water": {"column": "temp", "to": "K"}})
        self.case["output_contract"] = {"output_filename": "summary.csv"}
        first = ["001", "A", "500 ug/L", "６．９", "25 ± 2 °C", "lake"]
        rows = [["site", "visit", "Pb", "pH", "temp", "note"], first, first,
                ["001", "B", "0 mg/L", "16.8", "20 – 30 °C", "river"],
                ["002", "A", "", "7", "[20, 30] °C", ""],
                ["003", "A", "－９９９", "7", "20 °C – 30 °C", ""],
                ["004", "A", "ND", "7", "25 °C ± 2 °C", ""],
                ["005", "A", "＜０．５０ mg/L", "7", "25 °C", ""],
                ["006", "A", ">100 mg/L", "7", "25 °C", ""]]
        result = self.build(rows)
        self.assertEqual(result["row_balance"], dict(source_rows=8, cleaned_rows=7, merged_rows=1, isolated_rows=0))
        self.assertEqual(result["imputed"], 0)
        clean = read_csv(self.out / "summary.csv")
        self.assertEqual(len(clean), 7)
        self.assertEqual(list(clean[0])[:6], rows[0])
        by_key = {(r["site"], r["visit"]): r for r in clean}
        a, b = by_key["001", "A"], by_key["001", "B"]
        self.assertEqual((a["Pb"], a["Pb_unit"], a["pH"], a["temp"], a["temp_spread"], a["temp_unit"]),
                         ("0.5", "mg/L", "6.9", "298.15", "2", "K"))
        self.assertEqual((b["Pb"], b["Pb_status"], b["pH"], b["pH_qc_flag"]), ("0", "zero", "16.8", "out_of_bounds"))
        self.assertEqual([r["temp"] for r in (b, by_key["002", "A"], by_key["003", "A"])], ["[293.15,303.15]"] * 3)
        self.assertEqual((by_key["004", "A"]["temp"], by_key["004", "A"]["temp_spread"]), ("298.15", "2"))
        special = [by_key[f"{i:03}", "A"] for i in range(2, 7)]
        self.assertTrue(all(r["Pb"] == "" for r in special))
        self.assertEqual([r["Pb_status"] for r in special], ["missing", "sentinel", "nd", "censored", "censored"])
        self.assertEqual([(r["Pb_bound_operator"], r["Pb_bound"]) for r in special[-2:]], [("<", "0.5"), (">", "100")])
        self.assertEqual(len(read_csv(self.out / "ledger.csv")), 24)
        self.assertEqual(len(read_csv(self.out / "cell_lineage.csv")), 48)
        self.assertEqual([r["line"] for r in read_csv(self.out / "row_lineage.csv")], list("12345678"))
        summary = result["metric_summary"]["Pb"]
        for field, count in dict(observations=8, measured=3, true_zero=1, missing=1, sentinel=1,
                                 not_detected=1, left_censored=1, right_censored=1, converted=2,
                                 repeat=1, isolated=0).items():
            self.assertEqual(summary[field], count, field)
        self.assertEqual(summary["rates"]["left_censored"], 1 / 8)
        self.assertEqual(result["metric_summary"]["pH"]["out_of_bounds"], 1)
        report = (self.out / "processing.md").read_text("utf-8")
        self.assertNotIn("measurements.The", report)
        self.assertIn("left", report.lower())
        self.assertIn("right", report.lower())
        self.replay()

    def compare_orders(self, wide):
        spec = {"to": "mg/L", "significant_digits": 3}
        if wide:
            self.rules["preserve_wide_table"] = True
            spec.update(column="value", unit_column="scale")
        else:
            self.rules["long"] = LONG
        self.rules["measures"] = {"Pb": spec}
        pairs = {"same_display": ["1.241", "1.244"], "different": ["1.241", "1.264"],
                 "limits": ["<0.50", "<0.80"], "copies": ["2.50", "2.50"],
                 "equivalent": ["<500 ug/L", "<0.50 mg/L"], "rounded": ["1.23456"],
                 "rounded_limits": ["<1.241", "<1.244"], "op": ["<0.5", "≤0.5"]}
        data = [[key, "Pb", value, "" if " " in value else "mg/L"] for key, pair in pairs.items() for value in pair]
        conclusions = []
        for ordered in (data, data[::-1]):
            result = self.build([["site", "metric", "value", "scale"]] + ordered)
            ledger = read_csv(self.out / "ledger.csv")
            groups = {key: [r for r in ledger if r["site"] == key] for key in pairs}
            contested = {"same_display", "different", "limits", "rounded_limits", "op"}
            conflicts = read_csv(self.out / "conflicts.csv")
            self.assertEqual(len(conflicts), len(contested) * 2)
            self.assertEqual({r["site"] for r in conflicts}, contested)
            self.assertTrue(all(r["decision"] not in {"repeat", "superseded"} for r in conflicts))
            self.assertEqual({r["exact_reading"] for r in groups["same_display"]}, {"1.241", "1.244"})
            self.assertEqual({r["reading"] for r in groups["same_display"]}, {"1.24"})
            self.assertEqual({r["exact_bound"] for r in groups["limits"]}, {"0.5", "0.8"})
            self.assertEqual({r["exact_bound"] for r in groups["equivalent"]}, {"0.5"})
            self.assertEqual({r["conflict_group"] for r in groups["equivalent"]}, {"0"})
            self.assertEqual(sorted(r["decision"] for r in groups["copies"]), ["keep", "repeat"])
            rounded, = groups["rounded"]
            self.assertEqual((rounded["reading"], rounded["exact_reading"]), ("1.23", "1.23456"))
            self.assertEqual(tuple(rounded[k] for k in FLAGS), ("True", "True", "False"))
            self.assertEqual(result["metric_summary"]["Pb"]["conflict"], 10)
            clean = read_csv(self.out / "cleaned.csv")
            self.assertEqual(sum(r["site"] == "copies" for r in clean), 1)
            if wide:
                self.assertEqual(sum(r["site"] == "equivalent" for r in clean), 1)
                self.assertEqual(sum(r["dedup_flag"] == "conflict" for r in clean), 10)
                self.assertEqual(result["row_balance"]["merged_rows"], 2)
            conclusions.append(sorted((r["site"], r["raw_reading"], r["decision"], r["conflict_group"]) for r in ledger))
        self.assertEqual(*conclusions)

    def test_long_exact_duplicates_and_censoring_are_permutation_invariant(self):
        self.compare_orders(False)

    def test_wide_exact_duplicates_and_censoring_are_permutation_invariant(self):
        self.compare_orders(True)

    def test_wide_disagreement_in_one_cell_prevents_partial_merge(self):
        self.rules.update(layout="wide_table", keys=["site", "lot"])
        self.rules["measures"]["pH"] = {"from": "pH", "to": "pH", "decimals": 1}
        data = [["A", "1", "1", v, "x"] for v in ("7 ± 0.11", "7 ± 0.11", "7 ± 0.12")]
        data += [["B", "1", "1", v, "x"] for v in ("[6.91,7]", "[6.92,7]")]
        data += [["C", "1", "1", "7", note] for note in ("wet", "dry")]
        data += [["D", "", "1", "7", "x"], ["A", "2", "1", "7", "x"]]
        for order in (data, data[::-1]):
            result = self.build([["site", "lot", "Pb", "pH", "note"]] + order)
            self.assertEqual(result["row_balance"], dict(source_rows=9, cleaned_rows=8, merged_rows=0, isolated_rows=1))
            clean = read_csv(self.out / "cleaned.csv")
            self.assertEqual(sum(r["dedup_flag"] == "conflict" for r in clean), 7)
            self.assertEqual(len(read_csv(self.out / "conflicts.csv")), 14)
            isolated = read_csv(self.out / "isolated.csv")
            self.assertEqual([r["qualifier"] for r in isolated], ["missing_key"] * 2)
            self.assertTrue(all(r["site"] != "D" for r in clean))

    def test_unit_disagreements_preserve_both_sources_and_original_reading(self):
        for wide in (False, True):
            self.rules = {"keys": ["site"], "measures": {"Pb": {"to": "mg/L", "from": "ug/L"}}}
            if wide:
                self.rules.update(layout="wide_table")
                self.rules["measures"]["Pb"].update(column="value", unit_column="scale")
            else:
                self.rules["long"] = LONG
            self.case["assay"] = self.rules
            rows = [["site", "metric", "value", "scale"], ["A", "Pb", "<0.50 mg/L", "ug/L"],
                    ["B", "Pb", "1 mg/L", ""], ["C", "Pb", "500", "ug/L"]]
            result = self.build(rows)
            warnings = [w for w in result["warnings"] if w["code"] == "unit_conflict"]
            self.assertEqual([(w["source"], w["row"], w["column"], w["inline_unit"], w["declared_unit"], w["raw_reading"])
                              for w in warnings], [("sample.csv", i, "value", "mg/L", "ug/L", rows[i][2]) for i in (1, 2)])
            self.assertEqual(result["metric_summary"]["Pb"]["unit_conflict"], 2)
            ledger = read_csv(self.out / "ledger.csv")
            self.assertEqual((ledger[0]["raw_reading"], ledger[0]["raw_unit"]), ("<0.50 mg/L", "ug/L"))
            self.assertTrue(all(r["qualifier"] == "unit_conflict" and not r["reading"] for r in ledger[:2]))
            if wide:
                clean = read_csv(self.out / "cleaned.csv")
                self.assertEqual(len(clean), 3)
                self.assertEqual((clean[0]["value"], clean[0]["value_qc_flag"]), ("", "unit_conflict"))
            else:
                self.assertEqual([r["decision"] for r in ledger[:2]], ["isolate", "isolate"])
            report = (self.out / "processing.md").read_text("utf-8")
            for token in ("unit_conflict", "sample.csv", "ug/L", "mg/L", "0.50"):
                self.assertIn(token, report)

    def test_fullwidth_repair_chain_can_be_reversed_per_cell(self):
        raws = ["６．９", "－９９９", "＜０．５０", "＞＝＋１", "[２，　３]", "＋４　±　１"]
        self.build([["site", "Pb"]] + [[str(i), v] for i, v in enumerate(raws)])
        rows = read_csv(self.out / "ledger.csv")
        self.assertEqual([r["raw_reading"] for r in rows], ["6.9", "-999", "<0.50", ">=+1", "[2, 3]", "+4 ± 1"])
        self.assertEqual([r["qualifier"] for r in rows], ["numeric", "sentinel", "censored", "censored", "interval", "numeric"])
        edits = [json.loads(line) for line in (self.out / "repairs.jsonl").read_text("utf-8").splitlines()]
        for line, row in enumerate(rows, 1):
            text = row["raw_reading"]
            for edit in reversed([e for e in edits if e["row"] == line]):
                self.assertEqual(edit["field"], "Pb")
                self.assertEqual(edit["after"], text)
                text = edit["before"]
            self.assertEqual(text, raws[line - 1])
        for irreversible in ("\x00", "\ufffd"):
            with self.subTest(irreversible=repr(irreversible)):
                self.prepare([["site", "Pb"], ["001", "６．９" + irreversible]])
                execute(self.root, 1)
                self.assertIn("Irreversible", str(execute(self.root, 2, False)["uncertainty"]))

        self.prepare([["site", "Pb"], ["A", "2"], ["site", "Pb"]])
        execute(self.root, 1)
        self.assertIn("repeats the header", str(execute(self.root, 2, False)["uncertainty"]))

    def test_standard_unit_families_are_exact_and_dimensionally_separate(self):
        # One unit of each source is expressed in target units. Values are fixed expectations.
        families = {
            "g": [("ng", "0.000000001"), ("ug", "0.000001"), ("mg", "0.001"), ("kg", "1000")],
            "L": [("uL", "0.000001"), ("mL", "0.001"), ("m³", "1000"), ("cm³", "0.001")],
            "mg/kg": [("ng/kg", "0.000001"), ("ug/kg", "0.001"), ("g/kg", "1000"), ("ug/g", "1"),
                      ("mg/g", "1000"), ("ppm", "1"), ("ppb", "0.001"), ("%", "10000"), ("‰", "1000")],
            "mol/L": [("M", "1"), ("mM", "0.001"), ("µM", "0.000001"), ("nM", "0.000000001")],
            "s": [("ms", "0.001"), ("min", "60"), ("h", "3600"), ("d", "86400")],
            "m": [("nm", "0.000000001"), ("um", "0.000001"), ("mm", "0.001"), ("cm", "0.01"), ("km", "1000")],
            "Pa": [("hPa", "100"), ("kPa", "1000"), ("MPa", "1000000"), ("bar", "100000"), ("mbar", "100")],
            "J": [("mJ", "0.001"), ("kJ", "1000"), ("MJ", "1000000")]}
        self.rules.update(long=LONG, measures={to: {"to": to} for to in [*families, "mg/L"]})
        pairs = [(to, src, val) for to, cases in families.items() for src, val in cases]
        rows = [["site", "metric", "value", "scale"]] + [[str(i), to, "1 " + src, ""] for i, (to, src, _) in enumerate(pairs)]
        self.build(rows + [["x", "mg/L", "1 mg/kg", ""], ["y", "J", "1 m", ""]])
        ledger = read_csv(self.out / "ledger.csv")
        self.assertEqual(len(ledger), len(pairs) + 2)
        for row, (to, src, expected) in zip(ledger, pairs):
            self.assertEqual((row["reading"], row["unit"]), (expected, to), src)
            self.assertEqual(tuple(row[k] for k in FLAGS), ("True", "False", "True"), src)
        self.assertEqual([r["qualifier"] for r in ledger[-2:]], ["incompatible_unit"] * 2)

    def test_dimensionless_indicators_retain_qc_without_independent_unit(self):
        labels = ["count", "ratio", "1", "unitless", "dimensionless", "pH"]
        measures = {label: {"from": label, "to": label} for label in labels}
        measures["pH"].update(floor=0, ceiling=14)
        measures["index"] = {"dimensionless": True}
        measures["cells"] = {"dimensionless": True, "from": "count"}
        self.rules["measures"] = measures
        self.build([["site", *labels, "index", "cells"], ["1", "0", "1", "2", "", "<4", "16", "5", "3"]])
        self.assertEqual(read_csv(self.out / "ledger.csv")[-1]["unit"], "count")
        self.assertEqual([r["qualifier"] for r in read_csv(self.out / "ledger.csv")],
                         ["zero", "numeric", "numeric", "missing", "censored", "out_of_bounds", "numeric", "numeric"])

    def test_custom_units_and_fahrenheit_offset_never_shift_uncertainty(self):
        self.rules.update(long=LONG, measures={
            "T": {"to": "K", "conversions": {"deg.lab": {"factor": "1", "offset": "273.15"}}},
            "Q": {"to": "flux", "conversions": {"m[Q]": "0.001", "tick": {"factor": "2", "offset": "-10"}}},
            "F": {"to": "°F"}})
        data = [("T", "25 deg.lab ± 2 deg.lab"), ("T", "[32, 212] °F"), ("T", "77 °F ± 1.8 °F"),
                ("Q", "1000 m[Q]"), ("Q", "6 tick ± 2 tick"), ("Q", "[0,2] tick"), ("F", "0 ± 5 °C")]
        self.build([["site", "metric", "value", "scale"]] + [[str(i), m, v, ""] for i, (m, v) in enumerate(data)])
        ledger = read_csv(self.out / "ledger.csv")
        self.assertEqual([(r["reading"], r["spread"]) for r in ledger],
                         [("298.15", "2"), ("[273.15,373.15]", ""), ("298.15", "1"), ("1", ""),
                          ("2", "4"), ("[-10,-6]", ""), ("32", "9")])

    def test_nonterminating_opt_in_and_qc_before_display_rounding(self):
        self.rules.update(long=LONG, measures={
            "strict": {"to": "°C", "decimals": 2},
            "no_precision": {"to": "°C", "allow_rounded_nonterminating": True},
            "open": {"to": "°C", "decimals": 2, "allow_rounded_nonterminating": True, "floor": "0.56"},
            "finite": {"to": "mg/L", "decimals": 2, "ceiling": "1.24"}})
        data = [("strict", "33 °F"), ("open", "33 ± 1 °F"), ("open", "<33 °F"), ("finite", "1.241 mg/L"),
                ("finite", "1.235 mg/L"), ("finite", "-1.235 mg/L"), ("finite", "1.23 mg/L"), ("no_precision", "33 °F")]
        self.build([["site", "metric", "value", "scale"]] + [[str(i), m, v, ""] for i, (m, v) in enumerate(data)])
        rows = read_csv(self.out / "ledger.csv")
        self.assertEqual([r["qualifier"] for r in (rows[0], rows[-1])], ["nonterminating"] * 2)
        self.assertEqual((rows[1]["reading"], rows[1]["spread"], rows[1]["exact_reading"], rows[1]["exact_spread"]),
                         ("0.56", "0.56", "5/9", "5/9"))
        self.assertEqual((rows[2]["reading_bound"], rows[2]["exact_bound"]), ("0.56", "5/9"))
        self.assertEqual([rows[i]["qualifier"] for i in (1, 3)], ["out_of_bounds"] * 2)
        self.assertEqual([r["reading"] for r in rows[3:-1]], ["1.24", "1.24", "-1.24", "1.23"])
        for row in rows[1:3]:
            self.assertEqual(tuple(row[k] for k in FLAGS), ("False", "True", "False"))
        self.assertEqual(tuple(rows[-2][k] for k in FLAGS), ("True", "False", "True"))

    def test_invalid_precision_and_conversion_rules_block_catalog(self):
        invalid = [{"decimals": -1}, {"decimals": True}, {"significant_digits": 0}, {"significant_digits": 2.5},
                   {"decimals": 2, "significant_digits": 3}, {"allow_rounded_nonterminating": "yes"},
                   {"dimensionless": 1}, {"conversions": {"a": "0"}},
                   {"conversions": {"a": {"factor": "1", "offset": "NaN"}}}]
        for prop in invalid:
            with self.subTest(rule=prop):
                self.rules["measures"]["Pb"] = {"to": "mg/L", **prop}
                self.prepare([["site", "Pb"], ["1", "2"]])
                execute(self.root, 1, False)

    def reseal(self, stage, gate, tables=None):
        for name, (header, rows) in (tables or {}).items():
            table = self.work / name
            table.write_bytes(csv_bytes([header, *[[r[k] for k in header] for r in rows]]))
            gate["pins"][name] = hashlib.sha256(table.read_bytes()).hexdigest()
        encoded = json.dumps(gate["payload"], ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        gate["seal"] = hashlib.sha256(encoded.encode()).hexdigest()
        write_json(self.work / f"gate-{stage}.json", gate)

    def test_resealed_display_tie_cannot_justify_a_false_merge(self):
        self.rules["measures"]["Pb"]["significant_digits"] = 3
        self.prepare([["site", "Pb"], ["A", "1.241"], ["A", "1.244"]])
        for stage in range(1, 4):
            execute(self.root, stage)
        gate = read_json(self.work / "gate-3.json")
        ledger = read_csv(self.work / "ledger.csv")
        self.assertEqual([r["reading"] for r in ledger], ["1.24", "1.24"])
        ledger[0].update(decision="keep", conflict_group="0")
        ledger[1].update(decision="repeat", conflict_group="0", kept_at="sample.csv#1")
        # Keep exports, counts and row dispositions mutually consistent with the forged decision.
        lineage = read_csv(self.work / "row_lineage.csv")
        for row, action in zip(lineage, ("keep", "repeat")):
            row["conflict"] = "0"
            row[action] = "1"
        gate["payload"]["counts"].update(keep=1, repeat=1, conflict=0)
        header = list(ledger[0])
        self.reseal(3, gate, {"ledger.csv": (header, ledger), "cleaned.csv": (header, ledger[:1]),
                              "conflicts.csv": (header, []), "row_lineage.csv": (list(lineage[0]), lineage)})
        result = execute(self.root, 4, False)
        self.assertIn("Illegal merge", str(result["uncertainty"]))
        self.assertFalse((self.out / "cleaned.csv").exists())

    def test_resealed_representative_cannot_cross_keys_or_override_priority(self):
        for priority in (False, True):
            with self.subTest(priority=priority):
                if priority:
                    self.rules["dedup"] = {"strategy": "authority", "authority_column": "lab", "priority": ["best", "other"]}
                rows = [["site", "Pb", "lab"], ["A", "1", "best"],
                        ["A", "2" if priority else "1", "other" if priority else "best"], ["B", "1", "best"]]
                self.prepare(rows)
                for stage in range(1, 4):
                    execute(self.root, stage)
                gate = read_json(self.work / "gate-3.json")
                records = read_csv(self.work / "ledger.csv")
                self.assertEqual(records[1]["decision"], "superseded" if priority else "repeat")
                if priority:
                    records[0].update(decision="superseded", kept_at="sample.csv#2")
                    records[1].update(decision="keep", kept_at="")
                else:
                    records[1]["kept_at"] = "sample.csv#3"
                self.reseal(3, gate, {"ledger.csv": (list(records[0]), records)})
                self.assertIn("Illegal merge", str(execute(self.root, 4, False)["uncertainty"]))

    def test_conflict_only_wide_table_has_traceable_retained_members(self):
        self.rules.update(layout="wide_table")
        result = self.build([["site", "Pb"], ["A", "<0.50"], ["A", "<0.80"]])
        self.assertEqual(result["row_balance"], dict(source_rows=2, cleaned_rows=2, merged_rows=0, isolated_rows=0))
        clean = read_csv(self.out / "cleaned.csv")
        self.assertEqual([(r["dedup_flag"], r["Pb"], r["Pb_bound"]) for r in clean],
                         [("conflict", "", "0.5"), ("conflict", "", "0.8")])
        lineage = read_csv(self.out / "row_lineage.csv")
        self.assertEqual([(r["destination"], r["line"], r["cleaned_row"]) for r in lineage],
                         [("conflict", "1", "1"), ("conflict", "2", "2")])

    def test_resealed_wide_lineage_and_balanced_but_wrong_totals_are_blocked(self):
        self.rules.update(layout="wide_table")
        self.prepare([["site", "Pb"], ["A", "1"], ["A", "1"], ["", "1"]])
        for stage in range(1, 4):
            execute(self.root, stage)
        gate = read_json(self.work / "gate-3.json")
        allocation = gate["payload"]["row_balance"]
        self.assertEqual(allocation, dict(source_rows=3, cleaned_rows=1, merged_rows=1, isolated_rows=1))
        allocation.update(merged_rows=2, isolated_rows=0)
        self.reseal(3, gate)
        self.assertIn("Wide totals", str(execute(self.root, 4, False)["uncertainty"]))
        allocation.update(merged_rows=1, isolated_rows=1)
        lineage = read_csv(self.work / "row_lineage.csv")
        self.assertEqual([r["destination"] for r in lineage], ["keep", "repeat", "isolate"])
        lineage[1]["kept_at"] = "sample.csv#3"
        self.reseal(3, gate, {"row_lineage.csv": (list(lineage[0]), lineage)})
        self.assertIn("lineage", str(execute(self.root, 4, False)["uncertainty"]))

    def test_resealed_display_recoverability_is_checked_independently(self):
        self.rules["measures"]["Pb"]["decimals"] = 2
        self.prepare([["site", "Pb"], ["A", "1.23456"]])
        for stage in range(1, 4):
            execute(self.root, stage)
        gate = read_json(self.work / "gate-3.json")
        rows = read_csv(self.work / "ledger.csv")
        self.assertEqual(rows[0]["recoverable_from_display"], "False")
        rows[0]["recoverable_from_display"] = "True"
        self.reseal(3, gate, {name: (list(rows[0]), rows) for name in ("ledger.csv", "cleaned.csv")})
        result = execute(self.root, 4, False)
        self.assertIn("recoverable_from_display", str(result["uncertainty"]))

    def test_resealed_metric_counts_are_rechecked_at_release(self):
        self.prepare([["site", "Pb"], ["A", "0"], ["B", ">100"], ["C", "1 ug/L"]])
        for stage in range(1, 5):
            execute(self.root, stage)
        gate = read_json(self.work / "gate-4.json")
        gate["payload"]["metric_summary"]["Pb"]["observations"] += 1
        self.reseal(4, gate)
        result = execute(self.root, 5, False)
        self.assertIn("metric", str(result["uncertainty"]).lower())
        self.assertFalse((self.out / "processing.md").exists())
        gate["payload"]["metric_summary"]["Pb"]["observations"] -= 1
        self.assertTrue(gate["payload"]["warnings"])
        gate["payload"]["warnings"] = []
        self.reseal(4, gate)
        result = execute(self.root, 5, False)
        self.assertIn("Warnings changed", str(result["uncertainty"]))

    def test_negative_affine_reverses_bounds_and_preserves_spread_scale(self):
        self.rules["measures"] = {"probe": {"to": "level", "conversions": {"tick": {"factor": "-2", "offset": "10"}}}}
        self.build([["site", "probe"], ["A", "3 ± 0.5 tick"], ["B", "1 tick – 3 tick"],
                    ["C", "≤ 2 tick"], ["D", ">3 tick"]])
        rows = read_csv(self.out / "ledger.csv")
        self.assertEqual((rows[0]["reading"], rows[0]["spread"]), ("4", "1"))
        self.assertEqual(rows[1]["reading"], "[4,8]")
        self.assertEqual([(r["bound_operator"], r["exact_bound"]) for r in rows[2:]], [("≥", "6"), ("<", "4")])
        self.assertTrue(all(r["recoverable_from_display"] == "True" for r in rows))

    def test_missing_key_keeps_cell_audit_and_original_conflict_warning(self):
        self.rules.update(layout="wide_table")
        self.rules["measures"]["pH"] = {"dimensionless": True, "ceiling": 14}
        result = self.build([["site", "Pb", "pH"], ["", "＜０．５０ ug/L", "16.8"], ["B", "5", "0"]])
        self.assertEqual(result["row_balance"]["isolated_rows"], 1)
        isolated = read_csv(self.out / "isolated.csv")
        self.assertEqual([r["qualifier"] for r in isolated], ["missing_key", "missing_key"])
        self.assertEqual([r["measurement_qualifier"] for r in isolated], ["unit_conflict", "out_of_bounds"])
        self.assertEqual(result["metric_summary"]["Pb"]["unit_conflict"], 1)
        self.assertEqual(result["metric_summary"]["pH"]["out_of_bounds"], 1)
        self.assertEqual(result["warnings"][0]["raw_reading"], "＜０．５０ ug/L")

    def test_equivalent_comparison_glyphs_and_summary_contract_use_whole_rows(self):
        self.rules.update(layout="wide_table", measures={"Pb": {"to": "mg/L"}, "pH": {"dimensionless": True}})
        self.case["output_contract"] = {"required": ["n_rows", "conflict_count"]}
        result = self.build([["site", "Pb", "pH"], ["A", "＜＝５００ ug/L", "0"], ["A", "≤0.5 mg/L", "0"],
                             ["B", ">0.5 mg/L", "7"], ["B", "≥0.5 mg/L", "7"]])
        self.assertEqual(result["row_balance"], dict(source_rows=4, cleaned_rows=3, merged_rows=1, isolated_rows=0))
        self.assertEqual((result["n_rows"], result["conflict_count"]), (3, 2))
        self.assertEqual(result["counts"]["total"], 8)

    def test_wide_annotations_cannot_shadow_context(self):
        self.rules.update(layout="wide_table")
        self.prepare([["site", "Pb", "Pb_status"], ["A", "1", "field notes"]])
        for step in (1, 2):
            execute(self.root, step)
        self.assertIn("overwrite", str(execute(self.root, 3, False)["uncertainty"]))
        self.assertFalse((self.out / "cleaned.csv").exists())

    def test_formulas_with_cached_xlsx_values_are_rejected(self):
        workbook(self.raw / "sample.xlsx", fault="formula")
        self.prepare()
        before = hashes(self.raw)
        execute(self.root, 1)
        self.assertIn("formula", str(execute(self.root, 2, False)["uncertainty"]))
        self.assertEqual(before, hashes(self.raw))

    def test_xlsx_single_sheet_text_and_replay(self):
        workbook(self.raw / "sample.xlsx")
        self.build()
        ledger = read_csv(self.out / "ledger.csv")
        self.assertEqual([(r["site"], r["source_table"], r["raw_reading"]) for r in ledger],
                         [("00007", "Lake", "1.2300"), ("00008", "Lake", "<0.50 mg/L")])
        self.assertEqual(ledger[1]["reading_bound"], "0.5")
        cells = read_csv(self.out / "cell_lineage.csv")
        self.assertEqual([r["original"] for r in cells if r["field"] == "note"], ["", " lab & field "])
        self.assertEqual(cells[-1]["original"], "<０．５０ mg/L")
        self.replay()

    def test_xlsx_multiple_sheets_require_explicit_selection(self):
        workbook(self.raw / "sample.xlsx", ("Lake", "River"))
        self.prepare()
        execute(self.root, 1, False)
        self.case["feeds"] = [{"source": "sample.xlsx", "sheet": "River"}]
        self.build()
        row, = read_csv(self.out / "cleaned.csv")
        self.assertEqual((row["source_table"], row["reading"]), ("River", "2.23"))

    def test_xlsx_rejects_unsafe_members_relationships_and_entities(self):
        for fault in ("traversal", "symlink", "relationship", "entity"):
            with self.subTest(fault=fault):
                workbook(self.raw / "sample.xlsx", fault=fault)
                self.prepare()
                before = hashes(self.raw)
                execute(self.root, 1, False)
                self.assertEqual(hashes(self.raw), before)
                self.assertFalse((self.root / "outside.xml").exists())

    def test_inspection_previews_all_formats_and_explicit_redaction(self):
        self.case.pop("assay")
        self.prepare([["site", "Pb"], ["SECRET-A", "＜０．５ mg/L"], ["SECRET-B", "ND"],
                      ["SECRET-C", "-999"], ["SECRET-D", "1 ± 2 mg/L"],
                      ["SECRET-5" + "x" * 150, "4"], ["SECRET-6", "5"]])
        (self.raw / "tab.tsv").write_bytes(csv_bytes([["tsv_site", "Zn"], ["SECRET-E", "NA"]], "utf-16", "\t"))
        with closing(sqlite3.connect(self.raw / "snapshot.sqlite")) as db:
            db.execute("CREATE TABLE Reservoir (db_site TEXT, Cd TEXT)")
            db.execute("INSERT INTO Reservoir VALUES ('SECRET-F', '2 ug/L')")
            db.commit()
        workbook(self.raw / "sample.xlsx")
        before = hashes(self.raw)
        self.invoke(BIN / "index_batches.py", "--inspect", "--sandbox", self.root)
        full = (self.work / "assay_digest.md").read_text("utf-8")
        for word in ("SECRET-A", "SECRET-D", "SECRET-5", "SECRET-E", "SECRET-F", "00007", "lab & field",
                     "＜０．５ mg/L", "6/6 distinct complete combinations", "7 total logical rows"):
            self.assertIn(word, full)
        for word in ("SECRET-6", "x" * 105, "(redacted)"):
            self.assertNotIn(word, full)
        drafts = read_json(self.work / "assay.starter.json")["tables"]
        self.assertEqual(len(drafts), 4)
        self.assertTrue(all(t["layout"] == "wide_table" for t in drafts))
        self.assertEqual(drafts[0]["measures"]["Pb"]["to"], "mg/L")
        self.invoke(BIN / "index_batches.py", "--inspect", "--redact-preview", "--sandbox", self.root)
        report = (self.work / "assay_digest.md").read_text("utf-8")
        for word in ("sample.csv", "tab.tsv", "snapshot.sqlite", "sample.xlsx", "Reservoir", "Lake",
                     "tsv_site", "db_site", "Pb", "mg/L", "ug/L", "utf-16", "delimiter", "sheet",
                     "6 data rows", "redacted", "missing", "sentinel", "censored", "fullwidth", "compound"):
            self.assertIn(word, report)
        preview = report.split("## Read-only previews", 1)[1]
        self.assertEqual(preview.count("(redacted)"), 3 + 2 + 1 + 1)
        for marker in ("-999", "ND", "&lt;", "yes", "±"):
            self.assertIn(marker, preview)
        for secret in ("SECRET-", "00007", "lab & field"):
            self.assertNotIn(secret, preview)
        self.assertEqual(hashes(self.raw), before)
        self.assertFalse(list(self.work.glob("gate-*.json")))
        self.assertFalse(hashes(self.out))


if __name__ == "__main__":
    unittest.main()
