import sys; sys.dont_write_bytecode = True

import csv
import hashlib
import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "scripts/map_feeds.py"
DESCRIBE = [{"id": col, "type": "describe", "metric": col} for col in ("y", "x")]
RANK = {"id": "rank-test", "type": "Spearman", "x_col": "x", "y_col": "y"}
MISSING = "id,x,y\n01,1,10\n02,1,10\n03,2,13\n04,2,18\n05,3,20\n06,4,\n"
DUPLICATE = "group,x,y\nA,1,10\nA,1,10\nA,2,13\nB,2,18\nB,3,20\nB,4,25\n"
SQUARES = "id,x,y\n1,1,1\n2,2,4\n3,3,9\n4,4,16\n5,5,25\n"
SQL = {"source": "review.db", "sql": "SELECT AVG(y) AS m FROM t", "column": "m", "target": "primary.mean"}


def read(path):
    return json.loads(path.read_bytes())


def save(path, obj):
    path.write_bytes(json.dumps(obj, ensure_ascii=False, allow_nan=False).encode())


def database(raw, values):
    with closing(sqlite3.connect(raw / "review.db")) as db:
        db.execute("CREATE TABLE t(y INTEGER)")
        db.executemany("INSERT INTO t VALUES (?)", [(y,) for y in values])
        db.commit()


class ResearchWorkflow(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(area.cleanup)
        self.base = Path(area.name)

    def prepare(self, body, plan, **case):
        root = self.base / str(len(list(self.base.iterdir())))
        self.raw, self.work, self.out = root / "input", root / "app/work", root / "app/output"
        self.raw.mkdir(parents=True)
        self.work.mkdir(parents=True)
        (self.raw / "study.csv").write_bytes(body.encode())
        save(self.raw / "case.json", dict(case_id="study", **case))
        save(self.work / "linkage.json", dict(anchor="study.csv", **plan))
        self.root = root

    def run_cli(self, *flags, code=0, entry=ENTRY, root=None, portable=True):
        cmd = [sys.executable, "-B", *(["-S"] if portable else []), str(entry),
               "--sandbox", str(root or self.root), *flags]
        run = subprocess.run(cmd, cwd=root or self.root, capture_output=True, timeout=90)
        self.assertEqual(run.returncode, code, (run.stdout, run.stderr))
        self.assertNotIn(b"Traceback", run.stderr)
        return run

    def build(self, code=0, portable=True):
        self.run_cli("--build", code=code, portable=portable)
        receipt = read(self.out / "result.json")
        self.assertEqual(receipt["status"], "partial" if code else "completed")
        self.assertIs(receipt["contract_valid"], not code)
        self.assertIs(receipt["all_present"], True)
        self.assertTrue(receipt["verification"]["replay"]["matched"])
        self.assertEqual(read(self.work / "gate-5.json")["passed"], not code)
        return receipt

    def replay(self, code=0):
        restored = self.root / "restored"
        shutil.copytree(self.raw, restored / "input")
        self.assertEqual([p.name for p in restored.iterdir()], ["input"])
        self.run_cli(entry=self.out / "reproduce.py", root=restored, code=code)
        replay = restored / "app/output"
        expected = {f.relative_to(self.out): f.read_bytes() for f in self.out.rglob("*") if f.is_file()}
        actual = {f.relative_to(replay): f.read_bytes() for f in replay.rglob("*") if f.is_file()}
        self.assertEqual(set(expected), set(actual))
        for name in expected:
            self.assertEqual(actual[name], expected[name], str(name))

    def test_01_independent_denominators_with_and_without_primary(self):
        for primary in ({}, {"value": "y"}):
            with self.subTest(primary=primary):
                self.prepare(MISSING, dict(key=["id"], analyses=DESCRIBE, **primary))
                r = self.build()
                y, x = r["analyses"]
                self.assertEqual((y["n"], y["mean"], x["n"], x["mean"]), (5, 14.2, 6, 13/6))
                self.assertEqual((r["linked_n"], x["original_n"], y["original_n"]), (6, 6, 6))
                self.assertEqual((x["excluded_n"], y["excluded_n"]), (0, 1))
                self.assertEqual((x["source_columns"], x["member_keys"][-1]), (["x"], ["06"]))
                self.assertIn("unit", x)
                self.assertEqual(y["exclusion_reasons"], {"missing_or_invalid": 1})
                self.assertEqual(r["plan"]["value"], primary.get("value"))
                self.assertEqual(read(self.out / "exclusions.json")[0]["source_lines"], {"study.csv": 6})
                if primary:
                    self.assertEqual((r["primary"]["n"], r["sensitivity"]["n"], r["reading_missing_n"]), (5, 5, 1))
                    self.assertEqual(r["reading_issues"][0]["line"], 6)
                with (self.out / "cleaned.csv").open(encoding="utf8", newline="") as stream:
                    last = list(csv.DictReader(stream))[-1]
                self.assertEqual((last["raw.x"], last["reading"]), ("4", ""))

    def test_02_no_key_preserves_duplicate_rows_and_data_lineage(self):
        self.prepare(DUPLICATE, {"key": [], "value": "y"})
        self.run_cli("--inspect")
        self.assertEqual(read(self.work / "basin.starter.json")["key"], [])
        self.assertIn("duplicate", (self.work / "basin_digest.md").read_text("utf8").lower())
        r = self.build()
        self.assertEqual((r["linked_n"], r["primary"]["mean"]), (6, 16.0))
        self.assertEqual(r["source_lines"], [{"key": [f"row:{i}"], "lines": {"study.csv": i}} for i in range(1, 7)])
        self.assertEqual(read(self.out / "exclusions.json"), [])

    def test_03_exact_rank_and_identical_primary_caption(self):
        self.prepare(SQUARES, {"key": ["id"], "analyses": [RANK]})
        r = self.build()
        a = r["analyses"][0]
        self.assertEqual((a["estimate"], a["p"], a["p_method"]), (1.0, 2/120, "exact_permutation"))
        self.assertEqual((a["requested_method"], a["applied_method"], a["primary_p_value"]),
                         ("spearman", "spearman", a["p"]))
        caption = ElementTree.parse(self.out / a["figure"]).find(".//{*}text[@data-method]")
        self.assertEqual(caption.get("data-statistic"), a["primary_statistic_label"])
        self.assertEqual(caption.get("data-p"), str(2/120))
        self.assertIn(caption.text, (self.out / "report.md").read_text("utf8"))
        self.assertEqual(r["verification"]["primary_captions_checked"], 1)

    def test_04_contract_aliases_and_nested_delivery(self):
        for names in (["report.md", "cleaned_table.csv"],
                      ["findings.md", "processed_data.csv", "figures/comparison.svg"]):
            with self.subTest(names=names):
                self.prepare(DUPLICATE, {"key": [], "value": "y"}, output_contract={"required_files": names})
                r = self.build()
                for name, default in zip(names, ("report.md", "cleaned.csv", "comparison.svg")):
                    data = (self.out / name).read_bytes()
                    self.assertEqual(data, (self.work / default).read_bytes())
                    self.assertEqual(hashlib.sha256(data).hexdigest(), r["published_sha256"][name])

    def test_05_sql_agreement_blocking_mismatch_and_optional_warning(self):
        for last, required, code in ((25, True, 0), (31, True, 2), (31, False, 0)):
            with self.subTest(last=last, required=required):
                self.prepare(DUPLICATE, {"key": [], "value": "y"},
                             reconcile_checks=[dict(SQL, required=required)])
                database(self.raw, [10, 10, 13, 18, 20, last])
                r = self.build(code)
                self.assertEqual((r["primary"]["n"], r["primary"]["mean"]), (6, 16.0))
                check, = r["reconciliation_checks"]
                self.assertEqual(check["status"], "match" if last == 25 else "mismatch")
                self.assertEqual(check["difference"], 0.0 if last == 25 else 1.0)
                self.assertIs(r["metrics_reconciled"], not code)
                self.assertEqual(r["verification"]["replay"]["checks_repeated"], 1)
                self.assertTrue((self.out / "comparison.svg").is_file())
                self.assertIn("Matplotlib unavailable", str(r["warnings"]))
                if last == 31:
                    note = str(r["uncertainty"] if required else r["warnings"])
                    report = (self.out / "report.md").read_text("utf8")
                    for text in ("review.db", "primary.mean", "difference = 1.0", "Check the SQLite snapshot"):
                        self.assertIn(text, note)
                        self.assertIn(text, report)
                if code:
                    self.replay(code=code)

    def test_06_row_and_column_permutation_and_small_nonzero_mean(self):
        plan = {"key": ["id"], "group": "g", "value": "v",
                "analyses": [{"type": "Welch_t", "group_col": "g", "outcome": "v"}]}
        results = []
        for body in ("id,g,v\n1,A,.0001\n2,A,.0003\n3,B,.0007\n4,B,.0009\n",
                     "v,g,id\n.0009,B,4\n.0007,B,3\n.0003,A,2\n.0001,A,1\n"):
            self.prepare(body, plan)
            self.build(portable=False)
            stats = read(self.out / "statistics.json")
            report = (self.out / "report.md").read_text("utf8")
            a = stats["analyses"][0]
            self.assertEqual(stats["primary"]["mean"], 0.0005)
            self.assertIn("| 0.0005 |", report)
            self.assertNotIn("| 0.00 |", report)
            self.assertEqual(a["contrast_direction"], "A - B")
            self.assertIn("A - B", report)
            self.assertLess(a["estimate"], 0)
            self.assertEqual(list(stats["strata_by_label"]), ["A", "B"])
            results.append((stats["strata_by_label"], a["estimate"], a["p"]))
        self.assertEqual(*results)

    def test_07_source_funnel_and_exclusion_line_numbers(self):
        self.prepare("id,y\n1,1\n2,2\n3,3\n4,4\n5,-999.0\n6,6\n",
                     {"value": "y", "key": ["id"], "attach": ["lookup.csv"]})
        (self.raw / "lookup.csv").write_bytes(b"id,batch\n1,A\n2,A\n3,B\n4,B\n5,B\n")
        r = self.build()
        self.assertEqual([r["funnel"][k] for k in ("original_n", "matched_n", "linked_n")], [6, 5, 4])
        report = (self.out / "report.md").read_text("utf8")
        self.assertIn("6 → 5 → 4", report)
        ledger = read(self.out / "exclusions.json")
        for line, reason in ((6, "unmatched"), (5, "missing_value")):
            self.assertTrue(any(e["sheet"] == "study.csv" and e["line"] == line and reason in e["reasons"]
                                for e in ledger))
            self.assertIn(f"study.csv row {line} — {reason}", report)

    def test_08_empty_sandbox_replays_every_byte_with_registered_sql(self):
        self.prepare(SQUARES + "6,6,\n", {"key": ["id"], "value": "y", "analyses": DESCRIBE + [RANK],
                     "sql": {"review.db::average": SQL["sql"]},
                     "metric_reconciliations": [{"query": "review.db::average", "result_column": "m",
                                                "metric_path": "analyses.y.mean"}]})
        database(self.raw, [1, 4, 9, 16, 25])
        r = self.build(portable=False)
        self.assertEqual([a["n"] for a in r["analyses"]], [5, 6, 5])
        self.assertEqual(r["analyses"][2]["p"], 2/120)
        self.assertEqual(r["reconciliation_checks"][0]["observed"], 11)
        self.replay()

    def test_empty_primary_stratum_and_missing_group_do_not_erase_other_measurements(self):
        self.prepare("id,g,x,y\n1,A,1,ND\n2,B,2,未检出\n3,,3,NA\n",
                     {"key": ["id"], "group": "g", "levels": ["B", "A"], "value": "y",
                      "analyses": DESCRIBE})
        r = self.build()
        self.assertEqual(list(r["strata_by_label"]), ["B", "A", "(missing)"])
        self.assertEqual((r["linked_n"], r["primary"]["n"], r["reading_missing_n"]), (3, 0, 3))
        self.assertIsNone(r["sensitivity"]["mean"])
        self.assertEqual([a["status"] for a in r["analyses"]], ["not_estimable", "ok"])
        self.assertEqual(r["analyses"][1]["mean"], 2)
        self.assertFalse(ElementTree.parse(self.out / "comparison.svg").findall(".//{*}circle"))

    def test_sql_tolerance_and_optional_unavailable_endpoint_are_separate(self):
        self.prepare(DUPLICATE, {"key": [], "value": "y"}, sql_checks=[
            dict(SQL, id="rounding", sql="SELECT AVG(y)+1e-10 AS m FROM t"),
            dict(SQL, id="strict", sql="SELECT AVG(y)+1e-10 AS m FROM t", rel_tol=0, abs_tol=0, required=False),
            dict(SQL, id="other", target="analyses.unknown.mean", required=False)])
        database(self.raw, [10, 10, 13, 18, 20, 25])
        r = self.build()
        self.assertEqual([c["status"] for c in r["reconciliation_checks"]], ["match", "mismatch", "error"])
        self.assertTrue(r["metrics_reconciled"])
        self.assertEqual(r["uncertainty"], [])
        self.assertIn("Unknown target field", str(r["warnings"]))

    def test_required_png_alias_copies_real_raster_and_replays(self):
        names = ["report.md", "figures/plot-07.png", "reproduce.py"]
        self.prepare(DUPLICATE, {"key": [], "value": "y"},
                     output_contract={"required_files": names, "allowed_files": names})
        r = self.build(portable=False)
        self.assertEqual(set(r["artifacts"]), set(names))
        data = (self.out / names[1]).read_bytes()
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(hashlib.sha256(data).hexdigest(), r["published_sha256"][names[1]])
        self.replay()

    def test_registered_or_inline_check_failure_is_audited_without_side_effects(self):
        for check, required in (({"query": "review.db::broken"}, True),
                                (dict(SQL, sql="DELETE FROM t"), False),
                                (dict(SQL, sql="SELECT y FROM t"), True)):
            self.prepare(DUPLICATE, {"key": [], "value": "y", "sql_checks": [dict(check, required=required)]},
                         sql={"review.db::broken": "SELECT bad FROM"} if "query" in check else {})
            database(self.raw, [10, 20])
            before = (self.raw / "review.db").read_bytes()
            r = self.build(2 if required else 0)
            self.assertEqual(r["reconciliation_checks"][0]["status"], "error")
            self.assertEqual(before, (self.raw / "review.db").read_bytes())

    def test_required_unkeyed_mirror_compares_multiplicities(self):
        for last, required, code in ((25, True, 0), (31, True, 2), (31, False, 0)):
            self.prepare(DUPLICATE, {"key": [], "value": "y",
                         "mirrors": [{"sheet": "mirror.csv", "required": required}]})
            rows = DUPLICATE.replace("4,25", f"4,{last}").splitlines()
            (self.raw / "mirror.csv").write_bytes(("\n".join(rows[:1] + rows[:0:-1]) + "\n").encode())
            r = self.build(code)
            proof = r["reconciliation"]["mirror.csv"]
            self.assertEqual(proof["summaries"]["y"]["difference"], float(last != 25))
            self.assertEqual(proof["common_rows"], 6 if last == 25 else 5)
            self.assertEqual(r["metrics_reconciled"], not code)
            if last != 25:
                self.assertIn("mirror.csv", str(r["uncertainty"] if required else r["warnings"]))


if __name__ == "__main__":
    unittest.main()
