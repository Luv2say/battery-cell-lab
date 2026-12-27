"""End-to-end offline tests with synthetic source tables and real stage gates."""
import sys
sys.dont_write_bytecode = True

from contextlib import closing, redirect_stderr, redirect_stdout
import csv
import hashlib
from io import StringIO
import json
import math
from pathlib import Path
import random
import sqlite3
from statistics import mean, median, stdev
import tempfile
import unittest
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]


def dump(path, value):
    path.write_bytes((json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


def load(path):
    return json.loads(path.read_bytes())


class Hardening(unittest.TestCase):
    def sandbox(self, plan=None, contract=None, **case):
        folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.raw, self.work, self.out = (self.root / s for s in ("input", "app/work", "app/output"))
        self.raw.mkdir()
        self.work.mkdir(parents=True)
        if plan is not None:
            dump(self.work / "protocol.json", plan)
        if contract:
            case["output_contract"] = contract
        dump(self.raw / "case.json", {"case_id": "material-42", **case})
        self.result = self.out / "result.json"

    def table(self, header, rows, name="samples.csv"):
        with (self.raw / name).open("w", encoding="utf8", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(header.split(","))
            writer.writerows(rows)

    def invoke(self, *flags, expected=0):
        """Exercise the CLI parser in process to reuse numerical and plotting imports."""
        sys.path.insert(0, str(ROOT / "scripts"))
        try:
            from scan_columns import run_stage, inspect_columns
            from recount_source import certify
            first = flags[0] in ("--build", "--inspect")
            stage, action = (1, inspect_columns) if first else (4, certify)
            out, err = StringIO(), StringIO()
            code = 0
            with redirect_stdout(out), redirect_stderr(err):
                try:
                    run_stage(stage, action, ["--sandbox", str(self.root), *flags])
                except SystemExit as stop:
                    code = stop.code
        finally:
            sys.path.pop(0)
        self.stdout, self.stderr = out.getvalue(), err.getvalue()
        self.assertEqual(code, expected, (self.stdout, self.stderr))
        if flags[0] == "--inspect":
            return
        result = load(self.result)
        self.assertEqual(result["status"], "completed" if expected == 0 else "partial")
        gate = load(self.work / "gate-4.json")
        self.assertEqual(gate["passed"], expected == 0)
        if not expected:
            self.assertTrue(result["all_present"])
            self.assertTrue(result["recalculation"]["report_identical"])
            self.assertGreater(result["recalculation"]["numeric_checks"], 0)
        return result

    def report(self):
        return (self.out / "report.md").read_text(encoding="utf8")

    def test_01_welch_and_wide_pair_diagnostics(self):
        self.sandbox({"analyses": [
            {"method": "welch_t", "by": "arm", "levels": ["A", "B"], "value": "value"},
            {"method": "paired_t", "subject": "sample_id", "before": "baseline", "after": "response"}]})
        left, right = [10, 10, 11, 12, 110], [4, 5, 6, 7, 8]
        values = [*left, "?", *right, "bad"]
        delta = [1, 1, 0, 3, 99, 0, 1, 2, 0, 2, 3, 1]
        self.table("sample_id,arm,value,baseline,response", [
            (f"S{i}", "AB"[i // 6], v, 10, 10 + delta[i]) for i, v in enumerate(values)])
        result = self.invoke("--build")
        welch, paired = result["studies"]
        self.assertEqual(result["tests_used"], ["welch_t", "paired_t"])
        self.assertEqual((welch["n"], paired["n"]), (10, 12))
        self.assertEqual(welch["omitted"], [6, 12])
        self.assertTrue({1, 2}.issubset(welch["member_keys"]))
        self.assertEqual(load(self.out / "audit-missing.json")["samples.csv"]["value"], [6])
        self.assertEqual(load(self.out / "audit-mismatches.json")["samples.csv"]["value"], [12])
        g, p = welch["evidence"], paired["evidence"]
        diff = mean(left) - mean(right)
        d = diff / math.sqrt((stdev(left) ** 2 + stdev(right) ** 2) / 2)
        self.assertAlmostEqual(g["estimate"], diff)
        self.assertAlmostEqual(g["cohens_d"], d)
        self.assertAlmostEqual(g["hedges_g"], d * math.gamma(4) / (2 * math.gamma(3.5)))
        self.assertLess(g["hedges_g_ci95"][0], g["hedges_g"])
        self.assertGreater(g["hedges_g_ci95"][1], g["hedges_g"])
        self.assertTrue(0 <= g["assumptions"]["levene"]["p"] <= 1)
        for group, data in zip(g["groups"], (left, right)):
            self.assertEqual(group["n"], 5)
            self.assertEqual(group["mean"], mean(data))
            self.assertEqual(group["median"], median(data))
            self.assertAlmostEqual(group["sd"], stdev(data))
            self.assertEqual(len(group["ci"]), 2)
        self.assertEqual(p["differences"], delta)
        self.assertEqual([g["n"] for g in p["groups"]], [12, 12])
        self.assertEqual(len(p["pairs"]), 12)
        self.assertAlmostEqual(p["mean_difference"], mean(delta))
        self.assertAlmostEqual(p["cohens_dz"], mean(delta) / stdev(delta))
        self.assertEqual(p["df"], 11)
        for evidence, count, trimmed in ((g, 9, mean(left[:-1]) - mean(right)),
                                         (p, 11, mean(delta[:4] + delta[5:]))):
            self.assertLess(evidence["ci"][0], evidence["estimate"])
            self.assertGreater(evidence["ci"][1], evidence["estimate"])
            self.assertGreater(evidence["df"], 0)
            self.assertTrue(math.isfinite(evidence["statistic"]))
            self.assertTrue(0 <= evidence["p"] <= 1)
            diagnostics = evidence["assumptions"]["shapiro"]
            self.assertTrue(diagnostics)
            for test in diagnostics.values():
                self.assertTrue(0 <= test["p"] <= 1)
            refit = evidence["outlier_sensitivity"]
            self.assertEqual(refit["removed"], [5])
            self.assertEqual(refit["n"], count)
            self.assertAlmostEqual(refit["estimate"], trimmed)
            self.assertNotEqual(refit["p"], evidence["p"])
        report = self.report()
        self.assertIn("retained n = 9 of 10", report)
        self.assertIn("retained n = 11 of 12", report)
        for field in ("Direction was", "absolute magnitude", "Raw p changed", "Complete pairs"):
            self.assertIn(field, report)
        self.assertIn("Study | Source | Method | Direction / Contrast | Unit | N (excluded) | Estimate | "
                      "95% CI | Effect Size | Statistic | df | Raw p | Adjusted p", report)
        for label in ("A minus B", "response minus baseline", "Shapiro", "Levene", "Hedges",
                      "sensitivity", "配对差衡量样本内变化，不能替代独立组间差",
                      "未预设实际意义阈值，统计显著性不能单独证明差异具有实际或科学决策意义"):
            self.assertIn(label.casefold(), report.casefold())
        self.invoke("--stage", "4")

    def test_02_signed_rank_zeros_in_long_and_wide_pairs(self):
        common = {"method": "wilcoxon", "subject": "specimen"}
        self.sandbox({"analyses": [
            dict(common, sheet="wide.csv", before="pre", after="post"),
            dict(common, sheet="long.csv", by="visit", levels=["pre", "post"], value="reading"),
            dict(common, sheet="wide.csv", before="pre", after="unchanged")]})
        delta = [0, 0, 0, 1, -2, 3, 4, 0]
        self.table("specimen,pre,post,unchanged",
                   [(i, 10 + i, 10 + i + d, 10 + i) for i, d in enumerate(delta)], "wide.csv")
        self.table("specimen,visit,reading", [(i, visit, 10 + i + (d if visit == "post" else 0))
                   for i, d in enumerate(delta) for visit in ("post", "pre")], "long.csv")
        studies = self.invoke("--build")["studies"]
        half = 2.3646242516 * stdev(delta) / math.sqrt(8)
        for study in studies[:2]:
            e = study["evidence"]
            self.assertEqual((study["n"], e["n"], e["nonzero_n"]), (8, 8, 4))
            self.assertAlmostEqual(e["mean_difference"], mean(delta))
            self.assertEqual(e["median_difference"], median(delta))
            self.assertAlmostEqual(e["cohens_dz"], mean(delta) / stdev(delta))
            self.assertAlmostEqual(e["ci"][0], mean(delta) - half)
            self.assertAlmostEqual(e["ci"][1], mean(delta) + half)
            self.assertEqual(e["statistic"], 2)
            self.assertAlmostEqual(e["p"], 6 / 16)
            self.assertAlmostEqual(e["rank_biserial_r"], 6 / 10)
        zero = studies[2]["evidence"]
        self.assertEqual((zero["n"], zero["nonzero_n"], zero["mean_difference"]), (8, 0, 0))
        for field in ("statistic", "p", "rank_biserial_r"):
            self.assertIsNone(zero[field])
        self.assertRegex(self.report().lower(), r"undefined|未定义")
        self.invoke("--stage", "4")

    def test_03_context_and_neutral_artifacts(self):
        self.sandbox({"title": "Compression study", "study_context": "Two curing schedules.",
                      "conclusions": ["Check the longer schedule.", "Review the failure modes."],
                      "practical_threshold": 1.75, "analyses": [
                          {"method": "welch_t", "by": "cure", "value": "strength (MPa)",
                           "question_text": "Did strength change?", "narrative": "Use equal specimen sizes."},
                          {"method": "describe", "value": "strength (MPa)"}]})
        self.table("cure,strength (MPa)", [("AB"[i % 2], 8 + (i % 2) * 5 + .11 * i) for i in range(12)])
        result = self.invoke("--build")
        self.assertEqual(result["studies"][0]["unit"], "MPa")
        report = self.report()
        self.assertIn("entire 95% interval reaches the threshold", report)
        self.assertTrue(report.startswith("# Compression study"))
        for phrase in ("Two curing schedules.", "Check the longer schedule.", "Review the failure modes.",
                       "Did strength change?", "Use equal specimen sizes.", "1.75", "MPa", "median"):
            self.assertIn(phrase, report)
        for path in (self.out / "report.md", self.work / "tributary_digest.md",
                     self.out / "figures/study-01.svg", self.result):
            content = path.read_text(encoding="utf8").casefold()
            for term in ("tributary", "hydrograph", "stations", "catchment"):
                self.assertNotIn(term, content, path.name)
        self.assertTrue((self.work / "tributary_digest.md").read_text("utf8").startswith("# Dataset intake digest"))
        self.invoke("--stage", "4")
        (self.out / "report.md").write_bytes(report.replace("Two curing", "Three curing").encode())
        self.invoke("--stage", "4", expected=2)

    def test_04_mixed_units_and_unavailable_questions(self):
        self.sandbox({"analyses": [{"id": f"Q{i}", "method": "welch_t", "by": "arm", "value": col}
                                   for i, col in enumerate(("strength", "dust", "flat", "residue"), 1)]})
        (self.raw / "task.md").write_bytes(b"Report the mean contrast with its 95% CI.")
        self.table("arm,strength,dust,dust_unit,flat,residue", [
            ("AB"[i % 2], "?" if i == 3 else 1.5 + i, i + 1, ("mg/m3", "ug/m3")[i % 2], 4,
             f"{1 + i} " + ("mg/kg", "ug/kg")[i % 2]) for i in range(12)])
        result = self.invoke("--build")
        good, mixed, flat, suffix = result["studies"]
        self.assertEqual(good["unit"], "unit unspecified")
        self.assertEqual(good["n"], 11)
        self.assertIsNotNone(good["evidence"]["p"])
        self.assertEqual(result["recalculation"]["estimable_studies"], 1)
        self.assertIn("unit unspecified", self.report())
        self.assertTrue(self.report().startswith("# Statistical analysis report"))
        for item in (mixed, flat, suffix):
            self.assertEqual(item["status"], "unavailable")
            self.assertTrue(item["reason"])
        self.assertRegex(flat["reason"].casefold(), r"variance|constant|variation|方差")
        for study, units in ((mixed, ("mg/m3", "ug/m3")), (suffix, ("mg/kg", "ug/kg"))):
            for token in (*units, "请先按数据字典统一单位后再分析"):
                self.assertIn(token, study["reason"])
                self.assertIn(token, self.report())
        self.assertEqual(load(self.out / "audit-missing.json")["samples.csv"]["strength"], [4])
        self.assertNotIn("strength", load(self.out / "audit-mismatches.json")["samples.csv"])
        for i in range(1, 5):
            ElementTree.parse(self.out / f"figures/study-{i:02d}.svg")
        self.invoke("--stage", "4")
        # Verify compatible typography and case-sensitive SI scales in a separate snapshot.
        plan = {"units": {"a": "MPa"}, "columns": {"b": {"unit": "kPa"}}, "analyses": [
            {"method": "welch_anova", "by": "arm", "value": "a"},
            {"method": "describe", "by": "arm", "value": "b"},
            {"method": "describe", "value": "c"},
            {"method": "describe", "value": "d", "unit_column": "scale"}]}
        self.sandbox(plan)
        self.table("arm,a,b,c,d,scale", [
            ("ABC"[i % 3], 2 + i, 5 + i, str(3.4 + i) + (" μg / m3" if i % 2 else "µg/m3"),
             i + 1, "MPa" if i % 2 else "mPa") for i in range(24)])
        omnibus, description, micro, conflict = self.invoke("--build")["studies"]
        self.assertEqual((omnibus["unit"], description["unit"]), ("MPa", "kPa"))
        self.assertEqual(len(description["evidence"]["groups"]), 3)
        self.assertAlmostEqual(omnibus["evidence"]["eta2"], 16 / 1150)
        comparisons = omnibus["evidence"]["comparisons"]
        self.assertEqual(len(comparisons), 3)
        self.assertTrue(all(row["p"] <= row["p_holm"] <= 1 for row in comparisons))
        self.assertIn("p_holm", self.report())
        self.assertEqual(micro["unit"].replace(" ", "").replace("µ", "μ"), "μg/m3")
        self.assertEqual(micro["n"], 24)
        self.assertEqual(conflict["status"], "unavailable")
        self.assertTrue(all(u in conflict["reason"] for u in ("MPa", "mPa")))

        # A derived measurement inherits unit conflicts from its operands, never from unrelated fields.
        self.sandbox({"derive": {"ratio": "dose / mass", "doubled": "ratio * 2"},
                      "analyses": [{"method": "describe", "value": {"name": "mass", "unit": "g"}},
                                   {"method": "describe", "value": "doubled"},
                                   {"method": "ols", "terms": ["x", "x2"], "value": "mass"},
                                   {"method": "describe", "where": {"x": 99}, "value": "mass"}]})
        self.table("mass,dose,x,x2", [(f"{i}e-1", f"{i} " + ("mg" if i % 2 else "ug"), i, 2*i)
                                      for i in range(1, 11)])
        valid, units, rank, empty = self.invoke("--build")["studies"]
        self.assertAlmostEqual(valid["evidence"]["mean"], .55)
        self.assertEqual(valid["unit"], "g")
        self.assertEqual([s["status"] for s in (units, rank, empty)], ["unavailable"] * 3)
        self.assertIn("dose", units["reason"])
        self.assertIn("rank", rank["reason"].lower())
        self.assertEqual(empty["filtered_count"], 10)
        self.invoke("--stage", "4")

    def test_05_compact_ols_receipt_and_deterministic_diagnostics(self):
        terms = [f"x{i}" for i in range(8)]
        self.sandbox({"analyses": [{"method": "ols", "terms": terms, "value": "response"},
                                   {"method": "pearson", "x": "x0", "y": "response"},
                                   {"method": "spearman", "x": "x2", "y": "response"}]},
                     {"required_files": ["figure.png"]})
        rng = random.Random(603)
        rows = []
        for i in range(1030):
            xs = [rng.uniform(-3, 3) for _ in terms]
            y = 1 + sum((j - 2) * a / 5 for j, a in enumerate(xs)) + rng.gauss(0, 1)
            rows.append([*xs, y + (8 if i == 11 else 0)])
        self.table(",".join([*terms, "response"]), rows)
        self.invoke("--inspect")
        self.assertIn("samples.csv", self.stdout)
        self.assertIn("1030", self.stdout)
        result = self.invoke("--build")
        self.large_result_bytes = self.result.stat().st_size
        self.assertLess(self.large_result_bytes, 30000)
        for token in ("case_id", "material-42", "completed", "all_present", "result_bytes",
                      "ols", "pearson", "spearman", "figure.png"):
            self.assertIn(token, self.stdout)
        for key in ("linear_results", "correlation_results"):
            self.assertNotIn(key, result)
        full = load(self.out / "analyses.json")
        self.assertEqual(full, load(self.out / "analysis_evidence.json")["studies"])
        for complete, compact in zip(full, result["studies"]):
            self.assertEqual(len(complete["member_keys"]), 1030)
            self.assertNotIn("member_keys", compact)
            self.assertEqual(compact["member_count"], 1030)
            self.assertEqual(compact["full_evidence_file"], "analyses.json")
            self.assertTrue(complete["chart_type"] and complete["chart_rationale"])
            self.assertIn(complete["chart_rationale"], self.report())
        model = result["studies"][0]["evidence"]
        self.assertNotIn("cook_d", model)
        self.assertEqual(len(full[0]["evidence"]["cook_d"]), 1030)
        self.assertEqual(model["max_cooks_d"], max(full[0]["evidence"]["cook_d"]))
        self.assertEqual(model["flagged_count"], len(full[0]["evidence"]["flagged"]))
        for study in full[1:]:
            e = study["evidence"]
            self.assertEqual(len(e["assumptions"]["shapiro"]), 2)
            refit = e["outlier_sensitivity"]
            self.assertEqual(1030 - refit["n"], len(refit["removed"]))
            self.assertIn(12, refit["removed"])
        self.assertEqual(model["residual_df"], 1021)
        self.assertAlmostEqual(model["adj_r2"], 1 - (1 - model["r2"]) * 1029 / 1021)
        self.assertTrue(0 <= model["residual_shapiro"]["p"] <= 1)
        self.assertEqual(len(model["beta_p"]), 9)
        for i, b in enumerate(model["beta"]):
            self.assertAlmostEqual(model["beta_t"][i], b / model["hc3"][i])
            self.assertTrue(0 <= model["beta_p"][i] <= 1)
        for label in ("adj_r2", "HC3 SE", "95% CI", "Influence Refit", "residual_shapiro", "chart_rationale"):
            self.assertIn(label, self.report())
        svg = (self.out / "figures/study-01.svg").read_bytes()
        png = (self.out / "figure.png").read_bytes()
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        for image in (svg, png):
            for token in (b"residual", b"cook", b"4/n"):
                self.assertTrue(token in image.lower(), token)
        self.invoke("--build")
        self.assertEqual(svg, (self.out / "figures/study-01.svg").read_bytes())
        self.assertEqual(png, (self.out / "figure.png").read_bytes())
        # Reseal the receipt hash to exercise the numerical comparison itself.
        path = self.work / "gate-4.json"
        before, seal = self.result.read_bytes(), path.read_bytes()
        for key in ("beta", "beta_p", "p", "case_id"):
            with self.subTest(key=key):
                changed, gate = json.loads(before), json.loads(seal)
                if key == "case_id":
                    changed[key] = "other"
                elif key == "p":
                    changed["studies"][1]["evidence"][key] += .01
                else:
                    changed["studies"][0]["evidence"][key][2] += .01
                dump(self.result, changed)
                gate["result_sha256"] = hashlib.sha256(self.result.read_bytes()).hexdigest()
                dump(path, gate)
                self.invoke("--stage", "4", expected=2)
                self.result.write_bytes(before)
                path.write_bytes(seal)
        self.invoke("--stage", "4")

    def test_06_automatic_bindings_and_external_file_finalization(self):
        mapping = {"analysis_report.md": "report.md", "cleaned_data.csv": "cleaned.csv",
                   "quality_report.json": "analysis_evidence.json", "diagnostic_plot.png": "figure.png",
                   "run_analysis.py": "reproduce.py", "details.csv": "descriptives.csv",
                   "raw_readings.csv": "raw_snapshot.csv", "quality_flags.csv": "row_quality.csv",
                   "assumptions_v2.json": "assumptions.json", "posthoc_tests.csv": "posthoc.csv"}
        plan = {"analyses": [{"method": "describe", "value": "response"}]}
        rows = [(x + .25,) for x in range(10)]
        self.sandbox(dict(plan, file_bindings={"details.csv": "descriptives.csv"}),
                     {"required_files": list(mapping)})
        self.table("response", rows)
        result = self.invoke("--build")
        for name, source in mapping.items():
            self.assertEqual((self.out / name).read_bytes(), (self.out / source).read_bytes())
            self.assertIn(name, result["published_sha256"])
        self.sandbox(plan, {"required_files": ["custom_memo.txt"]})
        self.table("response", rows)
        pending = self.invoke("--build", expected=2)
        self.assertFalse(pending["all_present"])
        self.assertEqual(pending["missing_files"], ["custom_memo.txt"])
        for stream in (self.stdout, self.stderr):
            for token in ("custom_memo.txt", "needs_agent_mapping", "--finalize-values"):
                self.assertIn(token, stream)
        for name in ("analyses.json", "report.md", "reproduce.py", "figures/study-01.svg",
                     "analysis_evidence.json", "row_quality.csv"):
            self.assertIn(name, pending["artifacts"])
            self.assertTrue((self.out / name).stat().st_size)
        memo = self.out / "custom_memo.txt"
        memo.write_bytes(b"All ten specimens passed the intake review.\n")
        final = self.invoke("--stage", "5")
        self.assertEqual(final["published_sha256"][memo.name], hashlib.sha256(memo.read_bytes()).hexdigest())
        self.assertEqual(final["studies"], pending["studies"])
        memo.write_bytes(b"Modified after acceptance.\n")
        self.invoke("--stage", "5", expected=2)

    def test_07_exploration_sql_filters_aliases_and_primary_study(self):
        self.sandbox(auto_explore=True)
        self.table("material,strength,hardness", [("ABC"[i % 3], 3 + i % 3 + math.cos(i),
                    14 + (7 * i) % 11 + .02 * i) for i in range(36)])
        studies = self.invoke("--build")["studies"]
        self.assertEqual([q["order"]["kind"] for q in studies], ["groups", "groups", "correlation"])
        self.assertIn("探索性筛查，不可冒充预设验证", self.report())
        family = []
        for study in studies:
            e = study["evidence"]
            raw = e[e["primary"]]["p"] if "primary" in e else e["p"]
            self.assertEqual(e["exploratory_family_size"], 3)
            family.append((raw, e["exploratory_holm"]))
        bound = 0
        for rank, (raw, adjusted) in enumerate(sorted(family)):
            bound = min(1, max(bound, raw * (3 - rank)))
            self.assertAlmostEqual(adjusted, bound)
        self.invoke("--stage", "4")
        # A basic manifest may enter screening only through the full build.
        dump(self.raw / "case.json", {"case_id": "material-42"})
        implicit = self.invoke("--build")
        self.assertEqual(implicit["studies"], studies)
        self.invoke("--stage", "4")

        analyses = [
            {"method": "t_test", "by": "arm", "value": "strength", "where": {"age": 28, "arm": ["A", "B"]}},
            {"method": "mann_whitney_u", "by": "arm", "value": "strength",
             "where": [{"column": "age", "op": ">=", "value": 28}]},
            {"method": "oneway_anova", "by": "type", "value": "strength"},
            {"method": "kruskal_wallis", "by": "type", "value": "strength"},
            {"method": "chi2", "by": "arm", "value": "failure"},
            {"method": "fisher_exact", "by": "arm", "value": "failure", "exposed": "A", "event": 1},
            {"id": "adjusted", "method": "linear_regression", "terms": ["age"], "value": "strength"},
            {"method": "describe", "sheet": "specimens.db", "value": "reading",
             "sql": "SELECT IIF(GROUP_CONCAT(label) IS NULL, 0, SQRT(i*i)) AS reading "
                    "FROM specimens GROUP BY i ORDER BY i"}]
        self.sandbox({"sheet": "samples.csv", "primary_study": "adjusted", "analyses": analyses},
                     {"required_files": ["figure.png", "figure.pdf"],
                      "fields": {"method": "string", "n": "integer", "figure_svg": "selected.svg"}})
        rows = [("AB"[i % 2], "ABC"[i % 3], 26 + (i // 2) % 4, int((i // 2 + i % 2) % 5 < 2),
                 10 + math.sin(i) + .2 * i + i % 3) for i in range(48)]
        self.table("arm,type,age,failure,strength", rows)
        with closing(sqlite3.connect(self.raw / "specimens.db")) as db:
            db.execute("CREATE TABLE specimens (i INT, label TEXT)")
            db.executemany("INSERT INTO specimens VALUES (?,?)", [(i, "AB"[i % 2]) for i in range(1, 7)])
            db.commit()
        result = self.invoke("--build")
        self.assertEqual(result["tests_used"], ["welch_t", "mann_whitney", "anova", "kruskal",
                                                 "chi_square", "fisher", "ols", "describe"])
        self.assertEqual((result["method"], result["n"]), ("ols", 48))
        studies = result["studies"]
        self.assertAlmostEqual(studies[-1]["evidence"]["mean"], 3.5)
        self.assertEqual([s["id"] for s in studies if s["primary"]], ["adjusted"])
        rank = studies[1]["evidence"]
        left, right = ([r[4] for r in rows if r[0] == arm and r[2] >= 28] for arm in ("A", "B"))
        self.assertAlmostEqual(rank["median_difference"], median(left) - median(right))
        signed = sum((a > b) - (a < b) for a in left for b in right)
        self.assertAlmostEqual(rank["cliffs_delta"], signed / (len(left) * len(right)))
        for study, keep in zip(studies[:2], (lambda age: age == 28, lambda age: age >= 28)):
            keys = [i for i, row in enumerate(rows, 1) if keep(row[2])]
            self.assertEqual(study["member_keys"], keys)
            self.assertEqual(study["n"], len(keys))
            self.assertEqual(study["filtered_count"], 48 - len(keys))
        self.assertIn('{"age": 28, "arm": ["A", "B"]}', self.report())
        self.assertIn("removed 36 rows", self.report())
        self.assertIn("removed 24 rows", self.report())
        self.assertEqual((self.out / "selected.svg").read_bytes(), (self.out / "figures/study-07.svg").read_bytes())
        png = (self.out / "figure.png").read_bytes()
        self.assertTrue(b"adjusted" in png)
        self.assertTrue(b"regression_diagnostics" in png)
        self.assertTrue((self.out / "figure.pdf").read_bytes().startswith(b"%PDF-"))
        self.invoke("--stage", "4")


if __name__ == "__main__":
    unittest.main()
