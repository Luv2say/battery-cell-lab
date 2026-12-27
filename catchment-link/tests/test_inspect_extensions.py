import sys; sys.dont_write_bytecode = True

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    from delivery_contract import artifact_path, bind_artifacts, permitted, requested_files
finally:
    sys.path.pop(0)


class IntakeAndAliases(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.raw = self.root / "input"
        self.raw.mkdir()
        self.work = self.root / "app/work"
        self.out = self.root / "app/output"

    def case(self, **kwargs):
        (self.raw / "case.json").write_text(json.dumps(dict(case_id="survey", **kwargs)), encoding="utf-8")

    def run_cli(self, flag="--inspect", code=0):
        result = subprocess.run([sys.executable, "-B", "-S", str(SCRIPTS / "map_feeds.py"),
                                 "--sandbox", str(self.root), flag], capture_output=True, timeout=40)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        if flag == "--inspect":
            return json.loads(result.stdout)
        return json.loads((self.out / "result.json").read_bytes())

    def test_real_profiles_missing_codes_duplicate_rows_and_identifier_text(self):
        (self.raw / "samples.csv").write_text(
            "id,x,flux [mg/L]\n007,1,0.5\n007,1,0.5\n011,未检出,1\n012,-999.0,2\n", encoding="utf-8")
        (self.raw / "labels.tsv").write_text("zone\tlabel\nA\tUpper\nB\tLower\n", encoding="utf-8")
        self.assertEqual(self.run_cli()["status"], "inspected")
        digest = (self.work / "basin_digest.md").read_text("utf-8")
        for text in ("samples.csv (4 rows)", "labels.tsv (2 rows)", "| id | text | 0 | 3 | yes",
                     "| x | integer | 2 | 1 |", "| flux [mg/L] | number | 0 | 3 | no | mg/L |",
                     "No unique key", "Exact duplicate observations", "Ambiguous fields"):
            self.assertIn(text, digest)
        plan = json.loads((self.work / "basin.starter.json").read_bytes())
        self.assertEqual((plan["anchor"], plan["key"], plan["value"]), ("samples.csv", [], "x"))
        self.assertNotIn("analyses", plan)
        self.assertFalse(self.out.exists())

    def test_unavailable_analysis_column_never_enters_the_starter(self):
        (self.raw / "real.csv").write_text("id,x\n01,4\n02,5\n", encoding="utf-8")
        self.case(linkage={"anchor": "real.csv", "analyses": [{"type": "describe", "value": "ghost"}]})
        status = self.run_cli()
        self.assertEqual(status["status"], "partial")
        self.assertEqual(status["issues"][0]["category"], "missing_column")
        self.assertNotIn("ghost", (self.work / "basin.starter.json").read_text("utf-8"))

    def test_empty_directory_table_header_and_malformed_records_have_distinct_diagnostics(self):
        self.assertEqual(self.run_cli()["issues"][0]["category"], "empty_input")
        self.assertEqual(self.run_cli("--build", 2)["issues"][0]["category"], "empty_input")
        self.case(linkage={"anchor": "samples.csv", "value": "x"})
        for body, category in (("", "empty_table"), ("id,x\n", "empty_table"), ("id,,x\n1,2,3\n", "missing_column"),
                               ("id,x\n1\n", "missing_column")):
            with self.subTest(body=body):
                (self.raw / "samples.csv").write_text(body, encoding="utf-8")
                for result in (self.run_cli(), self.run_cli("--build", 2)):
                    self.assertEqual(result["status"], "partial")
                    self.assertEqual(result["issues"][0]["category"], category)
                    self.assertEqual(result["issues"][0]["scope"], "samples.csv")

    def test_sql_syntax_denied_write_and_unmerged_transactions(self):
        source = self.raw / "survey.db"
        with closing(sqlite3.connect(source)) as db:
            db.execute("CREATE TABLE sample(x)")
            db.execute("INSERT INTO sample VALUES (10)")
            db.commit()
        before = source.read_bytes()
        for sql, category in (("SELECT FROM sample", "sql_syntax"), ("DELETE FROM sample", "sql_read_only"),
                              ("WITH a AS (SELECT 1) DELETE FROM sample", "sql_read_only"),
                              ("SELECT x FROM sample", "sqlite_pending_wal")):
            with self.subTest(sql=sql):
                self.case(sql={"survey.db::measured": sql}, linkage={"anchor": "survey.db::sample", "value": "x"})
                if category == "sqlite_pending_wal":
                    (self.raw / "survey.db-wal").write_bytes(b"pending")
                for result in (self.run_cli(), self.run_cli("--build", 2)):
                    self.assertEqual(result["status"], "partial")
                    self.assertEqual(result["issues"][0]["category"], category)
                    self.assertIn("survey.db", result["issues"][0]["scope"])
                self.assertEqual(source.read_bytes(), before)

    def test_filtered_subdirectory_artifacts_survive_hashing_and_rebuild(self):
        (self.raw / "real.csv").write_text("id,x\n01,4\n02,5\n", encoding="utf-8")
        for figure in ("figures/comparison.svg", "figures/second.report-2.svg"):
            names = ["brief.md", "observations.csv", "analysis.json", figure]
            contract = {"required_files": names, "allowed_files": [*names[:3], "figures/*.svg"],
                        "plot": {"type": "file", "value": figure}}
            self.case(linkage={"anchor": "real.csv", "value": "x"}, output_contract=contract)
            result = self.run_cli("--build")
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["plot"], figure)
            self.assertTrue(result["all_present"] and result["contract_valid"])
            files = {f.relative_to(self.out).as_posix() for f in self.out.rglob("*") if f.is_file()}
            self.assertEqual(files, {*names, "result.json"})
            for name in names:
                material = (self.out / name).read_bytes()
                self.assertEqual(hashlib.sha256(material).hexdigest(), result["published_sha256"][name])

    def test_rebuild_with_required_mismatch_publishes_current_audit_and_preserves_other_metrics(self):
        (self.raw / "raw.csv").write_text("id,x\n01,4\n02,6\n", encoding="utf-8")
        with closing(sqlite3.connect(self.raw / "check.db")) as db:
            db.execute("CREATE TABLE t(x)")
            db.executemany("INSERT INTO t VALUES (?)", [(4,), (6,)])
            db.commit()
        self.case(linkage={"anchor": "raw.csv", "value": "x"},
                  sql_checks=[{"source": "check.db", "sql": "SELECT AVG(x) AS v FROM t",
                               "column": "v", "target": "primary.mean"}],
                  output_contract={"required_files": ["figures/a.svg", "report.md", "statistics.json"]})
        first = self.run_cli("--build")
        self.assertTrue(first["contract_valid"])
        previous = (self.out / "report.md").read_bytes()
        with closing(sqlite3.connect(self.raw / "check.db")) as db:
            db.execute("UPDATE t SET x = x + 1")
            db.commit()
        current = self.run_cli("--build", 2)
        self.assertEqual(current["status"], "partial")
        self.assertTrue(current["all_present"])
        self.assertFalse(current["contract_valid"] or current["metrics_reconciled"])
        self.assertNotIn("retained_artifacts", current)
        report = (self.out / "report.md").read_bytes()
        self.assertNotEqual(previous, report)
        self.assertIn(b"difference = 1.0", report)
        stats = json.loads((self.out / "statistics.json").read_bytes())
        self.assertEqual(stats["primary"]["mean"], 5.0)
        self.assertFalse(stats["metrics_reconciled"])
        for name, expected in current["published_sha256"].items():
            self.assertEqual(hashlib.sha256((self.out / name).read_bytes()).hexdigest(), expected)

    def test_natural_aliases_and_single_unknown_csv_are_format_bound(self):
        self.out.mkdir(parents=True)
        sources = {"report": "report.md", "cleaned": "cleaned.csv", "stats_json": "statistics.json",
                   "png": "comparison.png", "svg": "comparison.svg"}
        for name in sources.values():
            (self.out / name).write_bytes(name.encode())
        expected = {"cleaned": ["filtered.csv", "processed_data.csv", "cleaned_table.csv", "long-data.csv"],
                    "report": ["main_findings.md", "analysis.md", "brief.md", "short-summary.md"],
                    "stats_json": ["study_metrics.json", "analysis.json", "estimates.json", "results.json"],
                    "png": ["figures/anything.png"], "svg": ["figures/chart.svg"]}
        ctx = SimpleNamespace(out=self.out, case={"required_files": sum(expected.values(), [])})
        bind_artifacts(ctx, {"artifacts": list(sources.values())}, sources)
        for role, names in expected.items():
            for name in names:
                self.assertEqual((self.out / name).read_bytes(), sources[role].encode())
        ctx.case = {"required_files": ["one.csv", "two.csv"]}
        payload = {"artifacts": list(sources.values())}
        bind_artifacts(ctx, payload, sources)
        self.assertNotIn("one.csv", payload["artifacts"])
        self.assertTrue(permitted("figures/anything.png", {"figures/*.png"}))
        self.assertFalse(permitted("figures/anything.png", {"figures/*.svg"}))

    def test_unsafe_paths_and_linked_figure_parent_are_rejected(self):
        for name in ("..", "../sample.png", "/tmp/a.svg", "C:/image.svg", "figures/../a.svg",
                     "figures/sub/a.png", "figures/unsafe.csv", "figures/*.svg", "figures/NUL.png",
                     r"figures\test.svg", "figures/test.svg:zone", "figures/a..b.svg"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                requested_files({"required_files": [name]})
        # Same behavior without depending on Windows symlink creation privileges.
        with patch.object(Path, "is_symlink", lambda p: p.name == "figures"):
            with self.assertRaisesRegex(ValueError, "redirect"):
                artifact_path(self.root, "figures/safe.svg")
