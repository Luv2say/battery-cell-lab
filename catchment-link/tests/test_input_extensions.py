import sys; sys.dont_write_bytecode = True

import csv
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    from safe_data import derive_rows, is_missing, normalize_checks, reading_issue
    from trace_keys import normalize_plan, profile
    from weave_samples import weave
finally:
    sys.path.pop(0)


class ObservationPolicies(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory(dir=ROOT, prefix="obs-")
        self.addCleanup(area.cleanup)
        self.raw = Path(area.name) / "input"
        self.work = self.raw.parent / "work"
        self.raw.mkdir()
        self.work.mkdir()
        self.sheets = {}

    def table(self, name, content):
        (self.raw / name).write_bytes(content.encode())
        rows = list(csv.reader(content.splitlines()))
        self.sheets[name] = {"header": rows[0], "count": len(rows) - 1}

    def stage(self, **plan):
        source = {"sheets": self.sheets}
        ctx = SimpleNamespace(raw=self.raw, work=self.work, prior=lambda step: source,
                              case={"linkage": {"anchor": "stream.csv", **plan}}, pin=lambda name: None)
        return ctx, profile(ctx, source)

    def clean(self, **plan):
        ctx, audit = self.stage(**plan)
        joined = weave(ctx, audit)
        with (self.work / "cleaned.csv").open(encoding="utf-8", newline="") as f:
            cleaned = list(csv.DictReader(f))
        rows = json.loads((self.work / "exclusions.json").read_bytes())
        return joined, cleaned, rows

    def test_missing_codes_and_derived_inputs_share_numeric_rules(self):
        missing = [None, "", "  nA ", "N/A", "null", "NONE", "NaN", "nd", "<LOD", "<loQ",
                   "\u672a\u68c0\u51fa", "-999.00", "-9.99e2", -999, -999.0]
        for token in missing:
            self.assertTrue(is_missing(token), token)
            self.assertEqual(reading_issue(token), "missing_value")
        for invalid in ("bad", "1_000", "inf", "1e-9999", "1e9999"):
            self.assertEqual(reading_issue(invalid), "invalid_value")
        self.assertFalse(is_missing("-999.00000000000000001"))
        self.assertIsNone(reading_issue("0"))
        inputs = [{"x": x} for x in missing + ["bad", "2", "-1000"]]
        rows = derive_rows(inputs, {"z": "x + 1", "zz": "z + 1"})
        self.assertEqual([r["zz"] for r in rows], [""] * (len(missing) + 1) + ["4.0", ""])

    def test_alias_endpoints_do_not_inject_a_primary_value(self):
        sheets = {"stream.csv": {"header": ["id", "x", "y"]}}
        tables = {"stream.csv": [{"id": "001", "x": "1", "y": "2"}]}
        specs = [{"type": "Spearman", "x_col": "x", "y_col": "y"},
                 {"type": "describe", "metric": "x"}]
        normalized = normalize_plan({"analyses": specs}, sheets, tables)
        self.assertNotIn("value", normalized)
        self.assertEqual(normalized["key"], ["id"])
        self.table("stream.csv", "id,x,y\n001,1,2\n")
        with self.assertRaisesRegex(ValueError, "test-flow.*ghost"):
            self.stage(analyses=[{"id": "test-flow", "metric": "ghost"}])

    def test_independent_readings_keep_raw_cells_and_still_reject_qc_and_units(self):
        self.table("stream.csv", "id,x,y,zone,qc_flag,unit\n"
                   "A,1,12,Upper,PASS,mg/L\nB,2,ND,,PASS,mg/L\nC,3,-999,Lower,FAIL,mg/L\n"
                   "D,4,bad,Lower,PASS,g/L\nE,5,bad,Lower,PASS,mg/L\nF,6,0,Lower,PASS,mg/L\n")
        base = {"key": ["id"], "value": "y", "unit": "mg/L", "group": "zone"}
        for options in ({"analyses": [{"type": "describe", "outcome": "x"}]},
                        {"missing_policy": "per_analysis"}):
            joined, cleaned, removed = self.clean(**base, **options)
            self.assertEqual(joined["plan"]["missing_policy"], "per_analysis")
            self.assertEqual(joined["funnel"], {"sheet": "stream.csv", "original_n": 6,
                             "matched_n": 6, "linked_n": 4, "reading_n": 2})
            self.assertEqual([r["reading"] for r in cleaned], ["12", "", "", "0"])
            self.assertEqual([r["raw.y"] for r in cleaned], ["12", "ND", "bad", "0"])
            self.assertEqual([r["line"] for r in joined["reading_issues"]], [2, 5])
            self.assertEqual([r["lines"]["stream.csv"] for r in joined["source_lines"]], [1, 2, 5, 6])
            self.assertEqual([(e["line"], e["reasons"]) for e in removed],
                             [(3, ["qc_fail"]), (4, ["unit_mismatch"])])
        for options in ({"analyses": [{"type": "describe", "outcome": "y"}]},
                        {"missing_policy": "drop_primary_value", "analyses": [{"metric": "x"}]}):
            joined, cleaned, removed = self.clean(**base, **options)
            self.assertEqual(joined["plan"]["missing_policy"], "drop_primary_value")
            self.assertEqual([r["raw.id"] for r in cleaned], ["A", "F"])
            self.assertIn("missing_value", removed[0]["reasons"])
        with self.assertRaisesRegex(ValueError, "missing_policy"):
            self.stage(**base, missing_policy="typo")

    def test_unreviewed_candidate_id_with_gaps_falls_back_to_row_numbers(self):
        self.table("stream.csv", "id,x,y\n1,1,10\n1,1,10\nNA,3,15\n")
        joined, cleaned, excluded = self.clean(value="y")
        self.assertEqual(joined["plan"]["key"], [])
        self.assertEqual([json.loads(r["sample_key"]) for r in cleaned],
                         [["row:1"], ["row:2"], ["row:3"]])
        self.assertEqual(excluded, [])
        _, cleaned, excluded = self.clean(value="y", key=["id"])
        self.assertEqual(len(cleaned), 2)
        self.assertEqual(excluded[0]["reasons"], ["missing_key"])

    def test_derived_reading_failure_does_not_exclude_a_second_endpoint(self):
        self.table("stream.csv", "x,y\n1,4\n2,0\n3,nd\n")
        base = {"key": [], "derive": {"rate": "x / y"}, "value": "rate"}
        joined, cleaned, excluded = self.clean(**base, analyses=[{"metric": "x"}])
        self.assertEqual([row["reading"] for row in cleaned], ["0.25", "", ""])
        self.assertEqual(excluded, [])
        self.assertEqual([r["key"] for r in joined["reading_issues"]], [["row:2"], ["row:3"]])
        joined, cleaned, excluded = self.clean(**base)
        self.assertEqual(joined["included"], 1)
        self.assertEqual([r["reasons"] for r in excluded], [["invalid_derived_value"]] * 2)

    def test_flow_counts_only_observation_rows_and_preserves_original_line_numbers(self):
        self.table("stream.csv", "id,y\n1,10\n2,12\n3,18\n4,20\n5,-999.0\n6,24\n")
        self.table("site.csv", "id,zone\n1,N\n2,N\n3,S\n4,S\n5,S\n")
        joined, cleaned, excluded = self.clean(value="y", key=["id"], attach=["site.csv"])
        self.assertEqual(joined["funnel"], {"sheet": "stream.csv", "original_n": 6, "matched_n": 5,
                                         "linked_n": 4, "reading_n": 4})
        self.assertEqual(len(cleaned), 4)
        self.assertEqual([(e["line"], e["step"], e["flow"]) for e in excluded if e["sheet"] == "stream.csv"],
                         [(5, "source_quality", {"from_n": 5, "to_n": 4}),
                          (6, "linkage", {"from_n": 6, "to_n": 5})])
        self.assertNotIn("flow", next(e for e in excluded if e["sheet"] == "site.csv"))

    def test_unkeyed_mirror_preserves_multiplicity_even_when_column_means_match(self):
        self.table("stream.csv", "code,x,y\n007,1,10\n007,1,10\n007,2,20\n")
        self.table("copy.csv", "y,code,x\n20.0,007,2\n10.0,007,1\n10.0,007,1\n")
        self.table("changed.csv", "code,x,y\n007,2,10\n007,1,10\n007,1,20\n")
        self.table("zeros.csv", "code,x,y\n7,1,10\n7,1,10\n7,2,20\n")
        _, audit = self.stage(value="y", key=[], mirrors=[
            "copy.csv", {"sheet": "changed.csv", "required": True}, "zeros.csv",
            {"sheet": "absent.csv", "required": True}])
        proofs = audit["reconciliation"]
        self.assertTrue(proofs["copy.csv"]["identical"])
        self.assertFalse(proofs["copy.csv"]["required"])
        self.assertFalse(proofs["zeros.csv"]["identical"])
        changed = proofs["changed.csv"]
        self.assertFalse(changed["identical"])
        self.assertTrue(changed["required"])
        self.assertEqual(changed["summaries"]["y"]["difference"], 0)
        self.assertEqual(changed["common_rows"], 1)
        self.assertTrue(any(d["source_lines"] == [1, 2] and d["mirror_lines"] == [2]
                            for d in changed["differences"]))
        self.assertIn("absent.csv", proofs["absent.csv"]["error"])

    def test_metric_aliases_tolerances_and_required_configuration(self):
        for field in ("reconcile_checks", "sql_checks", "metric_reconciliations"):
            request = {field: [{"query": "lab.db::mean", "metric": "analyses.y.mean", "result_column": "m"},
                               {"source": "lab.db", "query_name": "n", "required": False}]}
            for scopes in ((request, {}), ({}, request)):
                first, second = normalize_checks(*scopes)
                self.assertEqual(first, {"id": "sql-1", "source": "lab.db::mean", "column": "m",
                                 "target": "analyses.y.mean", "required": True, "rel_tol": 1e-9, "abs_tol": 1e-12})
                self.assertEqual(second["source"], "lab.db::n")
                self.assertFalse(second["required"])
        for bad in ([{"required": "false"}], [{"abs_tol": -1}], [{"rel_tol": float("nan")}],
                    [{"id": "same"}, {"id": "same"}]):
            with self.assertRaises(ValueError):
                normalize_checks({"reconcile_checks": bad}, {})


if __name__ == "__main__":
    unittest.main()
