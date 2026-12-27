import sys; sys.dont_write_bytecode = True

import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    from basin_plan import calculate, describe_tests, evidence, primary_caption
    from independent import verify_analysis
    from inference import METHODS, analyze, normalize_order, number
finally:
    sys.path.pop(0)


class InferenceExtensions(unittest.TestCase):
    def test_short_design_names_and_column_aliases(self):
        for kind, methods in METHODS.items():
            for method in methods:
                with self.subTest(method=method):
                    spec = {"type": method.upper(), "x_col": "x", "y_col": "y", "group_col": "arm"}
                    order = normalize_order(spec)
                    self.assertEqual((order["kind"], order["method"]), (kind, method))
                    self.assertEqual((order["x"], order["y"], order["by"]), ("x", "y", "arm"))
                    self.assertNotIn("kind", spec)
                    if method == "ols":
                        self.assertEqual((order["terms"], order["value"]), (["x"], "y"))
        self.assertEqual(normalize_order({"kind": "DESCRIBE", "metric": "flow"})["value"], "flow")
        self.assertEqual(normalize_order({"kind": "Welch_T", "outcome": "flow"})["value"], "flow")
        with self.assertRaisesRegex(ValueError, "incompatible"):
            normalize_order({"type": "Spearman", "method": "Pearson"})

    def test_exact_permutation_ties_sign_threshold_and_primary_binding(self):
        for x, y, p in [
            ([1, 2, 3, 4, 5], [1, 4, 9, 16, 25], 2/120),
            ([1, 2, 3, 4, 5], [25, 16, 9, 4, 1], 2/120),
            ([1, 2, 2, 4], [4, 4, 3, 1], 1/3),
            (list(range(9)), list(range(9)), 2/362880),
            (list(range(10)), list(range(10)), 0.0),
        ]:
            with self.subTest(x=x, y=y):
                rows = [dict(x=i, y=j) for i, j in zip(x, y)]
                spec = {"type": "Spearman", "x_col": "x", "y_col": "y"}
                result = analyze(rows, spec)
                self.assertEqual(result["p_method"], "exact_permutation" if len(x) <= 9 else "asymptotic_t")
                self.assertEqual(result["p"], p)
                self.assertEqual(result["primary_p_value"], p)
                self.assertEqual(result["primary_statistic_label"], "Spearman rho")
                self.assertTrue(verify_analysis(rows, spec, None, result))
                for field, wrong in (("applied_method", "pearson"), ("primary_statistic_label", "Pearson r"),
                                     ("primary_p_value", .75), ("p_method", "unverified")):
                    with self.assertRaises(ValueError):
                        verify_analysis(rows, spec, None, dict(result, **{field: wrong}))

    def test_denominator_sentinels_and_membership_verification(self):
        codes = ["", " NA ", "n/a", "Null", "NONE", "nAn", "ND", "<LOD", "<loq", "未检出",
                 "-999", "-999.00", "-9.99E2", None, "Infinity", "1_2", "1e-999"]
        self.assertTrue(all(number(v) is None for v in codes))
        rows = [{"x": 1, "y": v} for v in codes + ["12", "24"]]
        order = {"kind": "DESCRIBE", "outcome": "y", "unit": "mg/L"}
        result = analyze(rows, order)
        self.assertEqual((result["original_n"], result["n"], result["excluded_n"]), (len(rows), 2, len(codes)))
        self.assertEqual(result["exclusion_reasons"], {"missing_or_invalid": len(codes)})
        self.assertEqual(result["source_columns"], ["y"])
        self.assertEqual(result["unit"], "mg/L")
        self.assertTrue(verify_analysis(rows, order, None, result))
        with self.assertRaises(ValueError):
            verify_analysis(rows, order, None, dict(result, member_keys=[1, 2]))

    def test_two_group_order_and_requested_direction(self):
        rows = [{"arm": v, "y": y} for v, y in [("Z", 10), ("Z", 14), ("A", 3), ("A", 5)]]
        for data in [rows, rows[::-1]]:
            for levels, delta, direction in [(None, -8, "A - Z"), (["Z", "A"], 8, "Z - A")]:
                order = {"kind": "welch_t", "group": "arm", "metric": "y"}
                if levels:
                    order["levels"] = levels
                result = analyze(data, order)
                self.assertEqual((result["estimate"], result["contrast_direction"]), (delta, direction))
                self.assertTrue(verify_analysis(data, order, None, result))

    def test_implicit_paired_levels_complete_pairs_and_row_ledger(self):
        order = {"type": "PAIRED_T", "group_col": "visit", "subject": "site", "metric": "y"}
        rows = [{"visit": period, "site": site, "y": y}
                for period, site, y in [("wet", 1, 5), ("dry", 1, 2), ("dry", 2, 1), ("wet", 2, 3), ("dry", 3, 7)]]
        result = analyze(rows, order)
        self.assertEqual(result["contrast_direction"], "wet - dry")
        self.assertEqual((result["original_n"], result["n"], result["excluded_n"]), (5, 2, 1))
        self.assertEqual(result["estimate"], 2.5)
        self.assertTrue(verify_analysis(rows, order, None, result))

    def test_failed_analyses_isolated_and_captions_verified(self):
        with TemporaryDirectory(dir=ROOT) as folder:
            work = Path(folder)
            path = work / "cleaned.csv"
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(["sample_key", "reading", "stratum", "raw.x", "raw.y", "raw.flat", "raw.missing"])
                for i in range(1, 6):
                    writer.writerow([json.dumps([str(i)]), i, "All", i, i*i, 3, "ND"])
            plan = {"anchor": "obs.csv", "analyses": [
                {"id": "rank-test", "type": "Spearman", "x_col": "x", "y_col": "y"},
                {"id": "zero-variance", "type": "pearson", "x": "x", "y": "flat"},
                {"id": "missing", "type": "describe", "value": "missing"},
            ]}
            analyses, rows, keys = calculate(path, plan, verify=True)
            self.assertEqual([a["status"] for a in analyses], ["ok", "not_estimable", "not_estimable"])
            self.assertEqual(analyses[0]["estimate"], 1.0)
            self.assertEqual(analyses[0]["p"], 2/120)
            self.assertIn("variance", analyses[1]["reason"])
            self.assertEqual(analyses[2]["excluded_n"], 5)
            report = describe_tests(analyses)
            self.assertIn("obs.csv / x", report)
            evidence(work, analyses, rows, keys)
            evidence(work, analyses, rows, keys, verify=True)
            for result in analyses:
                self.assertIn(primary_caption(result), report)
                svg = ET.parse(work / result["figure"])
                self.assertEqual(svg.find(".//{*}text[@data-method]").text, primary_caption(result))
            target = work / analyses[0]["figure"]
            target.write_bytes(target.read_bytes().replace(b"Spearman rho", b"Pearson r"))
            with self.assertRaisesRegex(ValueError, "primary statistic"):
                evidence(work, analyses, rows, keys, verify=True)
            with self.assertRaisesRegex(ValueError, "No prespecified analysis is estimable"):
                calculate(path, dict(plan, analyses=plan["analyses"][1:]), verify=True)

    def test_degenerate_samples_have_a_reason_for_each_inferential_method(self):
        for kind, methods in METHODS.items():
            if kind in ("describe", "exploratory"):
                continue
            for method in methods:
                spec = {"type": method, "metric": "y", "group_col": "g", "x_col": "x",
                        "exposed": "A", "event": "1"}
                if kind == "paired_compare":
                    spec.update(before="y", after="x")
                if kind == "group_compare":
                    spec.update(levels=["A", "B"])
                for n in (1, 2, 8):
                    for condition in ("missing_group", "flat", "missing"):
                        with self.subTest(method=method, n=n, condition=condition):
                            rows = [{"x": 1, "y": "" if condition == "missing" else 1,
                                     "g": "A" if i % 2 or condition == "missing_group" else "B"}
                                    for i in range(n)]
                            result = analyze(rows, spec)
                            self.assertEqual(result["status"], "not_estimable")
                            self.assertTrue(result["reason"])
                            self.assertTrue(verify_analysis(rows, spec, None, result))

    def test_stdlib_rank_and_mean_when_scientific_packages_are_absent(self):
        rows = [{"x": i, "y": i*i} for i in range(1, 6)]
        with patch.dict(sys.modules, {"scipy": None, "numpy": None}):
            for order in [{"kind": "Spearman", "x_col": "x", "y_col": "y"},
                          {"type": "describe", "metric": "x"}]:
                result = analyze(rows, order)
                self.assertEqual(result["status"], "ok")
                self.assertTrue(verify_analysis(rows, order, None, result))


if __name__ == "__main__":
    unittest.main()
