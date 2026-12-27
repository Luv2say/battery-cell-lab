"""Delivery contracts, replay and a paired experiment on the same source snapshots."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy

if __package__:
    from .test_reservoir import BIN, csv_bytes, execute, hashes, read_csv, read_json, write_json
    from .test_v2_resilience import book
else:
    from test_reservoir import BIN, csv_bytes, execute, hashes, read_csv, read_json, write_json
    from test_v2_resilience import book


class DeliveryV2(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.raw, self.work, self.out = (self.root / name for name in ("input", "app/work", "app/output"))
        for name in (self.raw, self.work, self.out):
            name.mkdir(parents=True)
        (self.raw / "task.md").write_bytes(b"Clean the reported values. Keep the original sampling grain.")
        self.plan = {"feeds": ["source.csv"], "keys": ["site"], "layout": "wide_table",
                     "measures": {"T": {"source_unit": "°C", "target_unit": "K"}}}
        self.case = {"case_id": "study", "output_contract": {"output_filename": "tables/main.csv"},
                     "delivery_names": {"report": "docs/quality.md", "conflicts": "review/conflicting.csv",
                                        "repairs": "review/edits.jsonl"}}
        self.prepare()

    def prepare(self):
        (self.raw / "source.csv").write_bytes(csv_bytes([["site", "T"], ["A", "25"], ["A", "26"], ["B", "1"]]))
        write_json(self.raw / "case.json", self.case)
        write_json(self.work / "assay.json", self.plan)

    def invoke(self, entry, *flags, code=0, root=None):
        root = root or self.root
        before = hashes(root / "input")
        p = subprocess.run([sys.executable, "-B", str(entry), "--sandbox", str(root), *map(str, flags)],
                           cwd=root, capture_output=True, timeout=60)
        self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
        self.assertEqual(before, hashes(root / "input"))
        result = read_json(root / "app/output/result.json")
        self.assertEqual(result["status"], "partial" if code else "completed", result.get("uncertainty"))
        return result

    def build(self, plan=None, *flags, code=0):
        write_json(self.work / "assay.json", plan if plan is not None else self.plan)
        return self.invoke(BIN / "index_batches.py", "--build", *flags, code=code)

    def replay(self):
        other = self.root / "replay"
        shutil.copytree(self.raw, other / "input")
        runner = shutil.copyfile(self.out / "reproduce.py", other / "reproduce.py")
        self.invoke(runner, root=other)
        self.assertEqual(hashes(self.out), hashes(other / "app/output"))

    def test_nested_replacement_registration_on_stage_five_and_replay(self):
        first = self.build()
        self.assertTrue(first["all_present"])
        self.assertEqual(len(read_csv(self.out / "review/conflicting.csv")), 2)
        self.assertTrue(first["artifact_checks"]["review/edits.jsonl"]["present"])
        extra = "docs/supplement.json"
        write_json(self.out / extra, {"laboratory": "A"})
        result = self.invoke(BIN / "balance_rows.py", "--stage", "5", "--register-artifacts", self.out / extra)
        self.assertEqual(result["registered_artifacts"], [extra])
        self.assertEqual(result["published_sha256"][extra], hashes(self.out)[extra])
        write_json(self.out / extra, {"laboratory": "B"})
        second = self.build(None, "--register-artifacts", extra)
        self.assertNotEqual(result["published_sha256"][extra], second["published_sha256"][extra])
        self.replay()

    def test_plan_supplement_allowed_files_and_no_unregistered_substitution(self):
        extra = "derived/summary.csv"
        self.plan["extra_artifacts"] = [extra]
        allowed = ["tables/main.csv", "docs/quality.md", extra, "result.json", "reproduce.py"]
        self.case["output_contract"].update(required_files=[extra, "docs/quality.md"], allowed_files=allowed)
        self.prepare()
        (self.out / "derived").mkdir()
        (self.out / extra).write_bytes(b"n\n3\n")
        result = self.build()
        self.assertEqual(set(result["artifacts"]), set(allowed) - {"result.json"})
        self.assertEqual(set(hashes(self.out)), set(allowed))
        self.replay()

    def test_unsafe_aliases_nonexistent_files_and_registration_collisions_are_refused(self):
        for path in ("../x.csv", "/absolute.csv", "X:/file.csv", "bad\\alias.csv", "bad//name.csv",
                     "here/./name.csv", "x/../name.csv", "aux.csv", "tables/MAIN.csv"):
            with self.subTest(path=path):
                plan = dict(self.plan, delivery_names={"conflicts": path})
                self.build(plan, code=2)
                self.assertFalse((self.out / "tables/main.csv").exists())
        path = self.out / "ledger.csv"
        path.write_bytes(b"External\n")
        for name in ("ledger.csv", "missing.csv", "../input/source.csv", "result.json"):
            with self.subTest(name=name):
                self.build(None, "--register-artifacts", name, code=2)
                self.assertEqual(path.read_bytes(), b"External\n")

    def test_unregistered_files_stay_unverified_and_an_accepted_table_is_protected(self):
        extra = "appendix.json"
        self.case["output_contract"].update(required_files=[extra])
        self.prepare()
        write_json(self.out / extra, {"rows": 3})
        failed = self.build(code=2)
        self.assertFalse(failed["artifact_checks"][extra]["present"])
        result = self.build(None, "--register-artifacts", extra)
        self.assertTrue(result["artifact_checks"][extra]["present"])
        original = hashes(self.out)
        failed = self.build(dict(self.plan, delivery_names={"ledger": extra}), code=2)
        self.assertFalse(failed["all_present"])
        for name, checksum in original.items():
            if name != "result.json":
                self.assertEqual(hashes(self.out)[name], checksum)
        (self.out / "tables/main.csv").write_bytes(b"edited")
        self.assertIn("modified", str(self.build(None, "--register-artifacts", extra, code=2)["uncertainty"]))

    def test_unknown_fields_conflicting_aliases_and_bad_tolerance_types_fail_intake(self):
        variants = [dict(self.plan, normalize_dattes=True), dict(self.plan, annotation_mode="sparse"),
                    dict(self.plan, dedup={"normalize_key": 1}), dict(self.plan, dedup={"normlize_key": True})]
        for invalid in ({"targt_unit": "K"}, {"to": "°C"}, {"scale_only": 1}, {"outlier_method": "mean"}):
            variants.append(dict(self.plan, measures={"T": dict(self.plan["measures"]["T"], **invalid)}))
        for invalid in ({"skip_preamble_rows": True}, {"skip_repeated_headers": 1},
                        {"skip_footer_prefixes": [""]}, {"ragged_rows": "discard"}, {"allow_cached_formula": True}):
            variants.append(dict(self.plan, feeds=[dict(source="source.csv", **invalid)]))
        for plan in variants:
            with self.subTest(plan=plan):
                write_json(self.work / "assay.json", plan)
                execute(self.root, 1, False)
        meta = {k: "reviewed" for k in ("note", "notes", "source_note", "rule_id", "description")}
        self.plan.update(meta)
        self.plan["measures"]["T"].update(meta, min=0, max=400)
        self.assertEqual(self.build()["rules"]["measures"]["T"]["ceiling"], 400)

    def test_mixed_grain_case_rechecks_each_set_of_pins(self):
        (self.raw / "obs.csv").write_bytes(csv_bytes([["station", "variable", "value"], ["A", "n", "5"],
                                                     ["A", "n", "5"], ["B", "n", ""]]))
        plan = {"tables": [dict(self.plan, id="summary"),
                           {"id": "individual", "keys": ["station"], "feeds": ["obs.csv"],
                            "long": {"name": "variable", "amount": "value"},
                            "measures": {"n": {"dimensionless": True}}}]}
        result = self.build(plan)
        reports = result["table_reports"]
        self.assertEqual((reports["summary"]["row_balance"]["cleaned_rows"],
                          reports["individual"]["row_balance"]["merged_rows"]), (3, 1))
        self.assertEqual(result["n_rows"], 4)
        self.assertEqual(result["raw_balance"]["data_rows"], 6)
        self.assertEqual(result["tables"]["summary"]["cleaned"], "tables/main.csv")
        self.replay()
        (self.work / "tables/individual/ledger.csv").write_bytes(b"changed")
        self.assertIn("digest mismatch", str(execute(self.root, 5, False)["uncertainty"]))

    def experiment(self):
        """A fixed dirty CSV and workbook. Only work-area plans change between paired runs."""
        header = ["site", "date", "mean", "sd", "unit", "Pb"]
        def row(key, date, pb):
            return [key, date, "25", "2", "°C", pb]
        iso = "2026-03-25"
        data = [["Supplement — measurements"], header, row("Site  A", "2026/03/25", "5 ± 1"),
                row("site a", "25-Mar-2026", "5 ± 1"), [], header, row("SITE-A", iso, "5 ± 1"),
                row("round", iso, "1.241"), row("round", iso, "1.244"), ["bad", "width"],
                row("limit", iso, "<0.50"), row("limit", iso, "<0.80"), ["Note: all Pb in µg/L"]]
        (self.raw / "source.csv").write_bytes(csv_bytes(data, "cp1252"))
        book(self.raw / "lab.xlsx", {"Report": [["site", "T"], None, ["A", ("25+0.5", "25.5")]]})
        write_json(self.raw / "case.json", {"case_id": "ablation"})
        before = hashes(self.raw)
        base = {"feeds": [{"source": "source.csv"}], "layout": "wide_table", "keys": ["site", "date"],
                "measures": {"mean": {"unit_column": "unit", "to": "K"}, "sd": {"unit_column": "unit", "to": "K"},
                             "Pb": {"from": "µg/L", "to": "µg/L", "significant_digits": 3}}}
        strict = self.build(base, code=2)
        self.assertFalse(read_json(self.work / "gate-2.json")["passed"])
        base["feeds"][0].update(skip_preamble_rows="auto", skip_blank_rows=True, skip_repeated_headers=True,
                                skip_footer_prefixes=["Note:"], ragged_rows="quarantine")
        forced = deepcopy(base)
        forced["feeds"][0]["codec"] = "utf-8"
        bad_codec = self.build(forced, code=2)
        self.assertIn("UnicodeDecodeError", str(bad_codec["uncertainty"]))
        pages = deepcopy(base)
        pages["feeds"][0]["skip_repeated_headers"] = False
        repeated = self.build(pages, code=2)
        self.assertIn("repeats the header", str(repeated["uncertainty"]))
        old = self.build(base)
        previous = read_csv(self.out / "cleaned.csv")
        full = deepcopy(base)
        full.update(normalize_dates=True, dedup={"normalize_key": True, "case_insensitive_keys": True})
        full["measures"]["sd"]["scale_only"] = True
        new = self.build(full)
        cleaned = read_csv(self.out / "cleaned.csv")
        skips = read_csv(self.out / "skipped_rows.csv")
        records = read_csv(self.out / "ledger.csv")
        def pair(key):
            return [r for r in records if r["site"] == key and r["analyte"] == "Pb"]
        # Naive dedup uses displayed readings alone. An empty point value hides both censoring limits.
        comparison = {}
        for label in ("round", "limit"):
            cells = pair(label)
            comparison[label] = {"naive_distinct": len({r["reading"] for r in cells}),
                                 "v2_conflict_members": sum(r["decision"] == "conflict" for r in cells),
                                 "display": [r["reading"] for r in cells],
                                 "exact": [r["exact_reading"] or r["exact_bound"] for r in cells]}
        formula = {"feeds": [{"source": "lab.xlsx", "sheet": "Report", "skip_blank_rows": True}],
                   "layout": "wide_table", "keys": ["site"], "measures": {"T": {"from": "°C", "to": "°C"}}}
        blocked = self.build(formula, code=2)
        self.assertIn("formula", str(blocked["uncertainty"]).lower())
        formula["feeds"][0]["allow_cached_formulas"] = True
        accepted = self.build(formula)
        self.assertEqual(hashes(self.raw), before)
        return dict(strict=strict["status"], forced_utf8=bad_codec["status"], repeated_off=repeated["status"],
                    raw=new["raw_balance"], codec=new["encodings"][0]["codec"],
                    encoding_warnings=sum(w["code"] == "encoding_fallback" for w in new["warnings"]),
                    repeated_headers=sum(r["reason"] == "repeated_header" for r in skips),
                    sd=[previous[0]["sd"], cleaned[0]["sd"]], mean=[previous[0]["mean"], cleaned[0]["mean"]],
                    dates=[len({r["date"] for r in rows}) for rows in (previous, cleaned)],
                    merged=[r["row_balance"]["merged_rows"] for r in (old, new)],
                    cleaned=[len(previous), len(cleaned)], formula=[blocked["status"], accepted["status"]],
                    cached=read_csv(self.out / "cleaned.csv")[0]["T"],
                    formula_warnings=sum(w["code"] == "xlsx_cached_formula" for w in accepted["warnings"]),
                    **comparison)

    def test_paired_ablation_matches_the_published_results(self):
        result = self.experiment()
        self.assertEqual(result, {
            "strict": "partial", "forced_utf8": "partial", "repeated_off": "partial",
            "raw": {"raw_file_lines": 13, "header_lines": 1, "data_rows": 7, "skipped_rows": 5},
            "codec": "cp1252", "encoding_warnings": 1, "repeated_headers": 1,
            "mean": ["298.15", "298.15"], "sd": ["275.15", "2"], "dates": [3, 1],
            "merged": [0, 2], "cleaned": [7, 5], "formula": ["partial", "completed"],
            "cached": "25.5", "formula_warnings": 1,
            "round": {"naive_distinct": 1, "v2_conflict_members": 2, "display": ["1.24", "1.24"],
                      "exact": ["1.241", "1.244"]},
            "limit": {"naive_distinct": 1, "v2_conflict_members": 2, "display": ["", ""],
                      "exact": ["0.5", "0.8"]}})


if __name__ == "__main__":
    if sys.argv[1:] == ["--ablation"]:
        case = DeliveryV2()
        case.setUp()
        try:
            print(json.dumps(case.experiment(), indent=2, ensure_ascii=False))
        finally:
            case.doCleanups()
    else:
        unittest.main()
