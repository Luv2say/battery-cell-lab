import sys; sys.dont_write_bytecode = True

from contextlib import closing
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class PlotDelivery(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.gettempdir()) / f"riv_hb_{secrets.token_hex(6)}"
        root.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, root, True)
        self.root = root.resolve()
        self.raw, self.work, self.out = (self.root / x for x in ("inbox", "analysis work", "public"))
        self.raw.mkdir()

    def run_script(self, filename, *extra, expected=0):
        cmd = [sys.executable, "-B", str(SCRIPTS / filename), "--input", str(self.raw),
               "--work", str(self.work), "--output", str(self.out), *map(str, extra)]
        proc = subprocess.run(cmd, cwd=self.root, capture_output=True, timeout=120)
        self.assertEqual(proc.returncode, expected, (proc.stdout, proc.stderr))
        return json.loads(proc.stdout.splitlines()[-1])

    def receipt(self, bindings):
        result = json.loads((self.out / "result.json").read_bytes())
        self.assertEqual(result["status"], "completed", result.get("uncertainty"))
        self.assertIs(result["all_present"], True)
        self.assertFalse(result["uncertainty"])
        self.assertFalse(result["needs_agent_mapping"])
        self.assertEqual(result["n"], 4)
        for field, filename in bindings.items():
            self.assertEqual(result[field], filename)
            body = (self.out / filename).read_bytes()
            self.assertTrue(body)
            self.assertEqual(hashlib.sha256(body).hexdigest(), result["artifact_checks"][filename]["sha256"])
            if filename.endswith(".png"):
                self.assertTrue(body.startswith(b"\x89PNG"))
            if filename.endswith(".svg"):
                self.assertIn(b"<svg", body)
            if filename.endswith(".pdf"):
                self.assertTrue(body.startswith(b"%PDF-"))
        return result

    def test_empty_inspect_and_real_sqlite_unit_discovery_without_case(self):
        self.assertTrue(self.run_script("read_series.py", "--inspect")["inspected"])
        self.assertEqual(json.loads((self.work / "river.starter.json").read_bytes()), {})
        with closing(sqlite3.connect(self.raw / "field archive.sqlite")) as db:
            db.execute('CREATE TABLE "grab samples" (site TEXT, nitrate REAL, units TEXT)')
            db.executemany('INSERT INTO "grab samples" VALUES (?,?,?)', [("S1", 4, "mg/L"), ("S2", 3, "mg/L")])
            db.commit()
        self.run_script("read_series.py", "--inspect")
        starter = json.loads((self.work / "river.starter.json").read_bytes())
        self.assertEqual((starter["sheet"], starter["x"], starter["value"], starter["unit"]),
                         ("field archive.sqlite::grab samples", "site", "nitrate", "mg/L"))

    def test_retry_unresolved_custom_artifact_with_top_level_stage_five(self):
        (self.raw / "case.json").write_bytes(json.dumps({
            "case_id": "runoff-12", "output_contract": {"figure": "transect.png", "reach_count": "integer"}
        }, allow_nan=False).encode())
        (self.raw / "runoff.csv").write_bytes(b"site,flow\nU,11\nU,12\nD,13\nD,14\n")
        self.run_script("read_series.py", "--inspect")
        (self.work / "visual.json").write_bytes((self.work / "river.starter.json").read_bytes())
        self.assertFalse(self.run_script("read_series.py", "--build", expected=2)["passed"])
        self.assertEqual(json.loads((self.out / "result.json").read_bytes())["needs_agent_mapping"], ["reach_count"])
        values = self.work / "contract_values.json"
        values.write_bytes(b'{"reach_count":2}')
        self.run_script("read_series.py", "--stage", "5", "--finalize-values", values)
        result = self.receipt({"figure": "transect.png"})
        self.assertEqual(result["reach_count"], 2)

    def test_real_csv_and_tsv_three_contracts_with_edited_plan_and_overlay(self):
        contracts = [
            ({"figure_png": "figure.png", "caption": "caption.md"},
             {"figure_png": "figure.png", "caption": "caption.md"}),
            ({"plot_png": {"required": True, "type": "file", "value": "custom_plot.png"},
              "caption_txt": {"type": "string", "required": True, "value": "description.txt"},
              "report_md": {"type": "string", "value": "analysis.md"},
              "site_count": {"type": "integer", "required": True},
              "review_comment": {"type": "string", "required": False},
              "allowed_files": ["custom_plot.png", "description.txt", "analysis.md", "result.json"]},
             {"plot_png": "custom_plot.png", "caption_txt": "description.txt", "report_md": "analysis.md"}),
            ({"required": ["chart_png", "figure_svg", "figure_pdf", "site_count"],
              "properties": {"chart_png": {"type": "string"}, "figure_svg": {"type": "string"},
                             "figure_pdf": {"type": "string"}, "site_count": {"type": "integer"},
                             "optional_note": {"type": "string"}},
              "required_fields": ["caption_md"], "required_files": ["figure.svg", "figure.pdf"]},
             {"chart_png": "figure.png", "figure_svg": "figure.svg", "figure_pdf": "figure.pdf",
              "caption_md": "caption.md"})]
        (self.raw / "task.md").write_bytes(b"Compare nitrate across reaches by sampling season.")
        data = "site,season,nitrate,unit\nA,wet,2,mg/L\nA,wet,2,mg/L\nB,dry,4,mg/L\nB,wet,5,mg/L\n"
        for i, (contract, bindings) in enumerate(contracts):
            with self.subTest(schema=i):
                table = "reaches autumn.tsv" if i == 1 else "reaches autumn.csv"
                (self.raw / table).write_bytes((data.replace(",", "\t") if i == 1 else data).encode())
                (self.raw / "case.json").write_bytes(json.dumps({"case_id": "reach-4", "output_contract": contract}, allow_nan=False).encode())
                self.run_script("read_series.py", "--inspect")
                starter = json.loads((self.work / "river.starter.json").read_bytes())
                self.assertEqual((starter["sheet"], starter["x"], starter["value"], starter["unit_column"],
                                  starter["unit"]), (table, "site", "nitrate", "unit", "mg/L"))
                plan = {("file", "data", "source")[i]: table, ("y", "metric", "y")[i]: "nitrate",
                        ("kind", "type", "family")[i]: "bar", "x": "site"}
                if i:
                    plan[("group", "hue", "color")[i]] = "season"
                    plan[("error", "error", "error_bar")[i]] = "sd"
                external = self.work / "visual.json"
                external.write_bytes(json.dumps(plan, allow_nan=False).encode())
                values = self.work / "contract_values.json"
                values.write_bytes(b'{"site_count":2}')
                flags = ["--finalize-values", values] if i else []
                self.assertTrue(self.run_script("read_series.py", "--build", *flags)["passed"])
                result = self.receipt(bindings)
                self.assertTrue(any("repeat" in note for note in result["warnings"]))
                if i:
                    self.assertEqual(result["site_count"], 2)
                if i == 1:
                    self.assertEqual({p.name for p in self.out.iterdir()}, set(contract["allowed_files"]))
                    external.write_bytes(json.dumps(dict(plan, title="Nitrate in sampled reaches"), allow_nan=False).encode())
                    self.run_script("read_series.py", "--build", *flags)
                    self.assertEqual(self.receipt(bindings)["plan"]["title"], "Nitrate in sampled reaches")
                    self.run_script("test_legibility.py", "--stage", "5", *flags)
                    self.assertEqual(self.receipt(bindings)["site_count"], 2)
                (self.raw / table).unlink()


if __name__ == "__main__":
    unittest.main()
