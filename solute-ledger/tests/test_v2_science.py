"""Offline V2 science tests. Exercise the public commands and the independent audit."""
import json
import unittest

if __package__:
    from . import test_adversarial_audit as audit
    from .test_reservoir import execute, read_csv, read_json
else:
    import test_adversarial_audit as audit
    from test_reservoir import execute, read_csv, read_json


class ScienceV2(unittest.TestCase):
    def setUp(self):
        # Reuse the isolated command-line fixture without inheriting its test cases.
        self.job = audit.AdversarialAudit()
        self.addCleanup(self.job.doCleanups)
        self.job.setUp()
        self.rules = self.job.rules
        self.out, self.work = self.job.out, self.job.work

    def test_summary_sd_preserves_grain_and_never_gets_an_origin_shift(self):
        self.rules.update(keys=["group"], layout="wide_table", annotation_mode="compact", note="summary",
                          measures={"n": {"dimensionless": True, "description": "sample count"},
                                    "mean_temp": {"unit_column": "unit", "target_unit": "K", "rule_id": "mean"},
                                    "sd_temp": {"unit_column": "unit", "to": "K", "scale_only": True}})
        header = ["group", "n", "mean_temp", "sd_temp", "unit"]
        state = self.job.build([header, ["A", "8", "25", "2", "°C"], ["B", "9", "77", "1.8", "°F"]])
        clean = read_csv(self.out / "cleaned.csv")
        self.assertEqual(list(clean[0]), header + ["dedup_flag"])
        self.assertEqual([(r["mean_temp"], r["sd_temp"], r["unit"]) for r in clean],
                         [("298.15", "2", "K"), ("298.15", "1", "K")])
        self.assertEqual((state["checks"]["exact_values"], state["row_balance"]["cleaned_rows"]), (6, 2))
        self.job.replay()

    def test_long_statistics_are_distinct_even_when_stat_is_not_an_explicit_key(self):
        self.rules.update(keys=["context"], safe_keys=True,
                          long={"name": "metric", "amount": "value", "scale": "units",
                                "dispersion_column": "stat", "dispersion_values": ["SD", "SE", "IQR"]},
                          measures={"T": {"to": "K", "outlier_method": "iqr"}})
        state = self.job.build([["context", "metric", "value", "units", "stat"],
                                ["A", "T", "25", "°C", "mean"], ["A", "T", "2", "°C", "SD"],
                                ["A", "T", "1.8", "°F", "SE"], ["A", "T", "[1,3]", "°C", "IQR"]])
        self.assertEqual(state["ledger_row_balance"]["cleaned_rows"], 4)
        # Temperature levels and dispersion must never enter the same distribution.
        self.assertEqual({tuple(json.loads(k)): (v["n"], v["median"]) for k, v in state["distributions"].items()},
                         {("T", "mean"): (1, "298.15"), ("T", "SD"): (1, "2"),
                          ("T", "SE"): (1, "1"), ("T", "IQR"): (0, None)})
        self.assertEqual([(r["key_context"], r["stat"], r["reading"]) for r in read_csv(self.out / "cleaned.csv")],
                         [("A", "mean", "298.15"), ("A", "SD", "2"), ("A", "SE", "1"), ("A", "IQR", "[1,3]")])

    def test_negative_custom_gain_scales_dispersion_and_preserves_bound_direction(self):
        self.rules.update(layout="wide_table", measures={
            "sd": {"role": "dispersion", "source_unit": "tick", "target_unit": "flux",
                   "conversions": {"tick": {"factor": "-2", "offset": "10"}}}})
        self.job.build([["site", "sd"], ["A", "3 ± 0.5"], ["B", "≤ 2"], ["C", "[1,3]"]])
        a, b, c = read_csv(self.out / "cleaned.csv")
        self.assertEqual((a["sd"], a["sd_spread"], b["sd_bound_operator"], b["sd_bound"], c["sd"]),
                         ("6", "1", "≤", "4", "[2,6]"))

    def test_normalized_match_keeps_key_spelling_zeroes_and_reserved_names(self):
        self.rules.update(layout="wide_table", keys=["unit", "line", "context", "key_unit"],
                          dedup={"normalize_key": True, "case_insensitive_keys": True})
        names = ["Site  A", "site\u00a0a", "SITE-A", "site\u2009A", "Site A", "Site B", "SITE-B"]
        rows = [[name, "1" if i == 4 else "01", "Q", "z", "2" if i == 6 else "1"] for i, name in enumerate(names)]
        state = self.job.build([["unit", "line", "context", "key_unit", "Pb"], *rows])
        self.assertEqual(state["row_balance"], dict(source_rows=7, cleaned_rows=4, merged_rows=3, isolated_rows=0))
        clean = read_csv(self.out / "cleaned.csv")
        self.assertEqual([(r["unit"], r["line"]) for r in clean[:2]], [("Site  A", "01"), ("Site A", "1")])
        self.assertEqual([r["dedup_flag"] for r in clean[2:]], ["conflict", "conflict"])
        ledger = read_csv(self.out / "ledger.csv")
        self.assertEqual([r["key_key_unit"] for r in ledger], names)
        self.assertEqual((ledger[0]["key_context"], ledger[0]["key_line"], ledger[0]["key_unit"]), ("Q", "01", "z"))
        self.assertTrue(all(json.loads(r["match_key"]) == ["site a", "01", "q", "z"] for r in ledger[:4]))
        self.assertEqual([r["original"] for r in read_csv(self.out / "cell_lineage.csv") if r["field"] == "unit"], names)

    def test_compact_annotations_follow_observed_states_and_avoid_existing_names(self):
        self.rules.update(layout="wide_table", annotation_mode="compact", collision_prefix="qc_")
        self.rules["measures"]["Pb"].update(physical_min=0, physical_max=10)
        self.rules["measures"]["flat"] = {"dimensionless": True}
        header = ["site", "Pb", "flat", "Pb_status", "qc_Pb_status", "dedup_flag"]
        rows = [[str(i), value, "2", "local", "external", "field"] for i, value in enumerate(("0", "3 ± 1", "<5", "-1"))]
        self.job.build([header, *rows])
        clean = read_csv(self.out / "cleaned.csv")
        self.assertEqual(list(clean[0]), header + ["qc_qc_Pb_status", "Pb_spread", "Pb_bound", "Pb_bound_operator",
                                                  "Pb_qc_flag", "qc_dedup_flag"])
        self.assertEqual([clean[0][k] for k in header[-3:]], ["local", "external", "field"])
        self.assertEqual((clean[1]["Pb_spread"], clean[2]["Pb_bound"], clean[2]["Pb_bound_operator"],
                          clean[3]["Pb_qc_flag"], clean[3]["Pb"]), ("1", "5", "<", "out_of_bounds", "-1"))

    def test_iso_dates_keep_timezone_ambiguity_and_the_original_repair_chain(self):
        self.rules.update(layout="wide_table", normalize_dates=True)
        dates = ["2026/03/25", "2026.03.25", "25-Mar-2026", "Mar 25, 2026", "2026-03-25 14:30+08:00",
                 "03/04/2026", "2026-02-30"]
        state = self.job.build([["site", "sample_date", "Pb"], *[[str(i), d, "1"] for i, d in enumerate(dates)]])
        expected = ["2026-03-25"] * 4 + ["2026-03-25T14:30+08:00", "03/04/2026", "2026-02-30"]
        self.assertEqual([r["sample_date"] for r in read_csv(self.out / "cleaned.csv")], expected)
        edits = [json.loads(line) for line in (self.out / "repairs.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(e["before"], e["after"]) for e in edits if e["cause"] == "normalize_date"],
                         list(zip(dates[:5], expected[:5])))
        self.assertEqual([w["value"] for w in state["warnings"] if w["code"] == "ambiguous_date"], [dates[5]])

    def test_grouping_commas_are_numeric_only_and_decimal_commas_stay_invalid(self):
        self.rules.update(layout="wide_table")
        values = ["1,250.5", "12,000", "1,250 ± 25", "[1,000, 2,000]", "1,25", "12,34,567", "[1,250]"]
        self.job.build([["site", "Pb", "note"], *[[f"1,00{i}", v, "12,000"] for i, v in enumerate(values)]])
        clean = read_csv(self.out / "cleaned.csv")
        self.assertEqual([r["Pb"] for r in clean], ["1250.5", "12000", "1250", "[1000,2000]", "", "", "[1,250]"])
        self.assertEqual([r["Pb_status"] for r in clean[4:6]], ["invalid", "invalid"])
        self.assertEqual((clean[2]["Pb_spread"], clean[0]["site"], clean[0]["note"]), ("25", "1,000", "12,000"))
        edits = [json.loads(line) for line in (self.out / "repairs.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([e["before"] for e in edits if e["cause"] == "thousands_separator"], values[:4])

    def test_missing_nondetect_and_symbolic_limits_do_not_become_point_estimates(self):
        self.rules.update(layout="wide_table", missing_codes=["absent"])
        self.rules["measures"]["Pb"].update(to="ug/L", dl="0.01", mdl="0.1", ulod=3)
        values = ["-", "—", "--", "NR", "not reported", "N.D.", "not detected", "undetected", "BDL", "BLQ",
                  "trace", "<DL", "<MDL", "<RL", "<MQL", ">ULOD", "<MDL=1.5 mg/L", "trace mg/L", "absent"]
        state = self.job.build([["site", "Pb"], *[[str(i), v] for i, v in enumerate(values)]])
        clean = read_csv(self.out / "cleaned.csv")
        self.assertEqual([r["Pb_status"] for r in clean], ["missing"] * 5 + ["nd"] * 6 + [
            "below_dl", "below_mdl", "below_rl", "below_mql", "above_ulod", "below_mdl", "nd", "sentinel"])
        self.assertEqual([r["Pb_bound"] for r in clean[11:17]], ["10", "100", "", "", "3000", "1500"])
        self.assertTrue(all(not r["Pb"] for r in clean))
        self.assertEqual(state["imputed"], 0)

    def test_iqr_and_mad_exclude_physical_failures_limits_intervals_and_qc_blocks(self):
        self.rules.update(layout="wide_table", annotation_mode="compact", reject={"qc": ["bad"]},
                          measures={m: {"dimensionless": True, "outlier_method": m, "min": 0}
                                    for m in ("iqr", "mad")})
        values = ["0", "1", "2", "3", "4", "5", "100", "-1", "[90,99]", "<MDL", "ND", "1000"]
        rows = [[str(i), x, x, "bad" if x == "1000" else "ok"] for i, x in enumerate(values)]
        state = self.job.build([["site", "iqr", "mad", "qc"], *rows])
        for name, summary in state["distributions"].items():
            self.assertEqual(summary, {"n": 7, "median": "3", "q1": "1.5", "q3": "4.5", "iqr": "3", "mad": "2",
                                       "method": name, "min": "0", "max": "100", "outliers": 1})
        self.assertEqual(sorted(w["code"] for w in state["warnings"]), ["out_of_bounds"] * 2 + ["statistical_outlier"] * 2)
        clean = read_csv(self.out / "cleaned.csv")
        self.assertEqual(len(clean), len(values) - 1)
        for name in ("iqr", "mad"):
            self.assertEqual((clean[6][name], clean[6][name + "_stat_outlier_flag"], clean[6][name + "_qc_flag"]),
                             ("100", name.upper() + "_OUTLIER", ""))
            self.assertEqual((clean[7][name], clean[7][name + "_stat_outlier_flag"], clean[7][name + "_qc_flag"]),
                             ("-1", "", "out_of_bounds"))
        self.job.replay()

    def test_diagnostics_require_variation_and_at_least_five_observations(self):
        self.rules.update(layout="wide_table", annotation_mode="compact",
                          measures={k: {"dimensionless": True, "outlier_method": m}
                                    for k, m in (("flat", "iqr"), ("same", "mad"), ("short", "mad"), ("none", "iqr"))})
        rows = [[str(i), "1" if i < 4 else "99", "1" if i < 4 else "99", v, ""] for i, v in enumerate(("1", "2", "3", "99", ""))]
        state = self.job.build([["site", "flat", "same", "short", "none"], *rows])
        diagnostics = state["distributions"]
        self.assertEqual([diagnostics[k]["n"] for k in ("flat", "same", "short", "none")], [5, 5, 4, 0])
        self.assertEqual((diagnostics["flat"]["iqr"], diagnostics["same"]["mad"]), ("0", "0"))
        self.assertFalse(state["warnings"])
        self.assertFalse(any("outlier" in k for k in read_csv(self.out / "cleaned.csv")[0]))

    def test_diagnostics_use_fractional_values_before_display_rounding(self):
        self.rules.update(measures={"width": {"from": "°F", "to": "K", "scale_only": True, "decimals": 0,
                                               "allow_rounded_nonterminating": True, "outlier_method": "iqr"}})
        values = ["0.001", "0.002", "0.003", "0.004", "0.1"]
        state = self.job.build([["site", "width"], *[[str(i), x] for i, x in enumerate(values)]])
        rows = read_csv(self.out / "ledger.csv")
        self.assertEqual([r["reading"] for r in rows], ["0"] * 5)
        self.assertEqual(state["distributions"]["width"]["median"], "1/600")
        self.assertEqual([r["stat_outlier_flag"] for r in rows], [""] * 4 + ["IQR_OUTLIER"])

    def test_resealed_sd_key_flags_and_statistics_are_checked_before_release(self):
        self.rules.update(dedup={"normalize_key": True},
                          measures={"sd": {"from": "°C", "to": "K", "role": "dispersion", "outlier_method": "mad"}})
        self.job.prepare([["site", "sd"], *[[f"Site  {i}", str(v)] for i, v in enumerate((1, 2, 3, 4, 99))]])
        for step in range(1, 4):
            execute(self.job.root, step)
        gate = read_json(self.work / "gate-3.json")
        ledger = read_csv(self.work / "ledger.csv")
        for edits, reason in (({"reading": "274.15", "exact_reading": "274.15"}, "conversion"),
                              ({"match_key": '["other"]'}, "normalized key"),
                              ({"stat_outlier_flag": "MAD_OUTLIER"}, "diagnostic")):
            with self.subTest(forgery=edits):
                forged = [{**ledger[0], **edits}, *ledger[1:]]
                self.job.reseal(3, gate, {name: (list(ledger[0]), forged) for name in ("ledger.csv", "cleaned.csv")})
                self.assertIn(reason, str(execute(self.job.root, 4, False)["uncertainty"]).lower())
        self.job.reseal(3, gate, {name: (list(ledger[0]), ledger) for name in ("ledger.csv", "cleaned.csv")})
        execute(self.job.root, 4)
        verified = read_json(self.work / "gate-4.json")
        verified["payload"]["distributions"]["sd"]["median"] = "999"
        self.job.reseal(4, verified)
        self.assertIn("Distribution statistics", str(execute(self.job.root, 5, False)["uncertainty"]))
