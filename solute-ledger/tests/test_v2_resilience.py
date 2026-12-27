"""Offline intake, quarantine, table routing and independent replay on synthetic sources."""
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from xml.sax.saxutils import escape
from zipfile import ZipFile

if __package__:
    from .test_reservoir import BIN, csv_bytes, execute, hashes, read_csv, read_json, write_json
else:
    from test_reservoir import BIN, csv_bytes, execute, hashes, read_csv, read_json, write_json


def book(path, sheets):
    """None represents a skipped physical row. Tuple cells have a formula and optional cache."""
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg = "http://schemas.openxmlformats.org/package/2006/relationships"
    names, links = [], []
    with ZipFile(path, "w") as out:
        for i, (name, rows) in enumerate(sheets.items(), 1):
            names.append(f'<sheet name="{name}" sheetId="{i}" r:id="id{i}"/>')
            part = f"worksheets/sheet{i}.xml"
            links.append(f'<Relationship Id="id{i}" Type="{rel}/worksheet" Target="{part}"/>')
            data = []
            for line, row in enumerate(rows, 1):
                if row is None:
                    continue
                data.append(f'<row r="{line}">')
                for j, cell in enumerate(row):
                    ref = f"{chr(65 + j)}{line}"
                    if isinstance(cell, tuple):
                        formula, cached = cell
                        value = "" if cached is None else f"<v>{cached}</v>"
                        data.append(f'<c r="{ref}"><f>{escape(formula)}</f>{value}</c>')
                    else:
                        data.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(cell)}</t></is></c>')
                data.append("</row>")
            out.writestr("xl/" + part, f'<worksheet xmlns="{ns}"><sheetData>{"".join(data)}</sheetData></worksheet>')
        out.writestr("xl/workbook.xml", f'<workbook xmlns="{ns}" xmlns:r="{rel}"><sheets>{"".join(names)}</sheets></workbook>')
        out.writestr("xl/_rels/workbook.xml.rels", f'<Relationships xmlns="{pkg}">{"".join(links)}</Relationships>')


class Resilience(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.raw = self.root / "input"
        self.work = self.root / "app/work"
        self.out = self.root / "app/output"
        for folder in (self.raw, self.work, self.out):
            folder.mkdir(parents=True)
        (self.raw / "task.md").write_text("Audit a transcribed summary without filling gaps.", encoding="utf-8")
        write_json(self.raw / "case.json", {"case_id": "transcript"})

    def invoke(self, script, *args, root=None):
        sandbox = root or self.root
        result = subprocess.run([sys.executable, "-B", str(script), "--sandbox", str(sandbox), *args],
                                cwd=sandbox, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))

    def inspect(self, *flags):
        before = hashes(self.raw)
        self.invoke(BIN / "index_batches.py", "--inspect", *flags)
        self.assertEqual(hashes(self.raw), before)
        return (self.work / "assay_digest.md").read_text("utf-8"), read_json(self.work / "assay.starter.json")

    def build(self, plan, *flags):
        write_json(self.work / "assay.json", plan)
        before = hashes(self.raw)
        self.invoke(BIN / "index_batches.py", "--build", *flags)
        self.assertEqual(hashes(self.raw), before)
        result = read_json(self.out / "result.json")
        self.assertEqual(result["status"], "completed", result["uncertainty"])
        self.assertIs(result["all_present"], True)
        self.assertTrue(all(read_json(self.work / f"gate-{i}.json")["passed"] for i in range(1, 6)))
        return result

    def replay(self):
        fresh = self.root / "independent"
        shutil.copytree(self.raw, fresh / "input")
        runner = shutil.copyfile(self.out / "reproduce.py", fresh / "reproduce.py")
        self.invoke(runner, root=fresh)
        self.assertEqual(hashes(self.out), hashes(fresh / "app/output"))

    def test_western_dirty_summary_starter_conservation_and_replay(self):
        header = ["site", "Pb", "temp", "pH", "n", "note"]
        data = [["Published results — Table 1"], header,
                ["001", "5 ± 1 µg/L", "25 °C", "7", "3", "first\npage"], [], header,
                ["002", "2 µg/L", "26 °C", "8", "4", "good"], ["bad", "width"],
                ["003", "ND", "27 °C", "6.9", "5", ""], ["Source: field notes"], []]
        (self.raw / "transcript.csv").write_bytes(csv_bytes(data, "cp1252"))
        digest, plan = self.inspect()
        for clue in ("cp1252", "encoding_fallback=True", "µg/L", "25 °C", "5 ± 1", "ragged rows=True"):
            self.assertIn(clue, digest)
        feed, = plan["feeds"]
        self.assertEqual(feed["skip_preamble_rows"], 1)
        self.assertTrue(feed["skip_blank_rows"] and feed["skip_repeated_headers"])
        self.assertEqual(feed["ragged_rows"], "quarantine")
        self.assertIn("Source:", feed["skip_footer_prefixes"])
        self.assertTrue(all(plan["measures"][key]["dimensionless"] for key in ("pH", "n")))
        result = self.build(plan)
        balance = dict(raw_file_lines=10, header_lines=1, data_rows=3, skipped_rows=6)
        self.assertEqual(result["raw_balance"], balance)
        self.assertEqual(read_json(self.work / "gate-4.json")["payload"]["raw_balance"], balance)
        self.assertIn("encoding_fallback", {w["code"] for w in result["warnings"]})
        skipped = read_csv(self.out / "skipped_rows.csv")
        self.assertEqual([(s["raw_line"], s["reason"]) for s in skipped],
                         [("1", "preamble"), ("5", "blank"), ("6", "repeated_header"),
                          ("8", "ragged"), ("10", "footer"), ("11", "blank")])
        self.assertEqual([r["raw_line"] for r in read_csv(self.out / "row_lineage.csv")], ["3", "7", "9"])
        self.assertEqual(skipped[3]["raw_content"], '"bad","width"')
        self.assertTrue(all(s["source"] == "transcript.csv" and s["source_table"] == "" for s in skipped))
        clean = read_csv(self.out / "cleaned.csv")
        self.assertEqual([r["site"] for r in clean], ["001", "002", "003"])
        self.assertEqual((clean[0]["Pb"], clean[0]["Pb_spread"], clean[2]["Pb_status"]), ("5", "1", "nd"))
        self.replay()

    def test_latin1_fallback_tracks_c1_bytes_without_fabricating_measurements(self):
        (self.raw / "western.csv").write_bytes(csv_bytes([
            ["site", "T", "unit", "note"], ["A", "12\x81", "K", "ok"],
            ["B", "19", "K\x8d", "lab"], ["C", "20", "K", "keep\x81"]], "latin-1"))
        plan = {"layout": "wide_table", "keys": ["site"], "feeds": ["western.csv"],
                "measures": {"T": {"unit_column": "unit", "to": "K"}}}
        result = self.build(plan)
        self.assertEqual(result["encodings"][0]["codec"], "latin-1")
        self.assertEqual([w["code"] for w in result["warnings"]],
                         ["encoding_fallback", "encoding_corrupt", "encoding_corrupt", "encoding_corrupt"])
        rows = read_csv(self.out / "cleaned.csv")
        self.assertEqual([r["T"] for r in rows], ["", "", "20"])
        self.assertEqual(rows[-1]["note"], "keep\x81")
        self.assertEqual([r["T_status"] for r in rows[:2]], ["encoding_corrupt"] * 2)

    def test_replacement_character_numeric_isolation_and_note_preservation(self):
        (self.raw / "corrupt.csv").write_bytes(csv_bytes([
            ["site", "Pb", "note"], ["A", "2 mg/L", "field\ufffdnotes"], ["B", "1\ufffd mg/L", "other"]]))
        _, plan = self.inspect()
        self.assertIs(plan["feeds"][0].pop("allow_replacement_char"), True)
        write_json(self.work / "assay.json", plan)
        execute(self.root, 1)
        self.assertIn("replacement", str(execute(self.root, 2, False)["uncertainty"]).lower())
        plan["feeds"][0]["allow_replacement_char"] = True
        result = self.build(plan)
        bad_cells = {(w["raw_line"], w["column"]) for w in result["warnings"] if w["code"] == "encoding_corrupt"}
        self.assertEqual(bad_cells, {(2, "note"), (3, "Pb")})
        a, b = read_csv(self.out / "cleaned.csv")
        self.assertEqual((a["note"], b["Pb"], b["Pb_status"]), ("field\ufffdnotes", "", "encoding_corrupt"))
        self.assertEqual(read_csv(self.out / "isolated.csv")[0]["raw_reading"], "1\ufffd mg/L")

    def test_xlsx_preamble_gap_cached_and_uncached_formulas(self):
        book(self.raw / "source.xlsx", {"Lake": [
            ["Temperature results"], ["site", "temp (°C)"], None,
            ["A", ("25+0.5", "25.5")], ["B", ("1+2", None)]]})
        digest, plan = self.inspect()
        self.assertIn("xlsx_cached_formula=1", digest)
        self.assertIn("xlsx_missing_formula_cache=1", digest)
        feed, = plan["feeds"]
        self.assertTrue(feed["skip_blank_rows"] and feed.pop("allow_cached_formulas"))
        self.assertEqual(feed["skip_preamble_rows"], 1)
        write_json(self.work / "assay.json", plan)
        execute(self.root, 1)
        self.assertIn("formula", str(execute(self.root, 2, False)["uncertainty"]).lower())
        feed["allow_cached_formulas"] = True
        result = self.build(plan)
        self.assertEqual([(w["code"], w["sheet"], w["cell"]) for w in result["warnings"]
                          if w["code"].startswith("xlsx_")],
                         [("xlsx_cached_formula", "Lake", "B4"), ("xlsx_missing_formula_cache", "Lake", "B5")])
        self.assertEqual([r["temp (°C)"] for r in read_csv(self.out / "cleaned.csv")], ["25.5", ""])
        self.assertEqual(result["raw_balance"], dict(raw_file_lines=5, header_lines=1, data_rows=2, skipped_rows=2))
        self.assertEqual([r["source_table"] for r in read_csv(self.out / "skipped_rows.csv")], ["Lake", "Lake"])

    def test_ragged_pad_logs_absent_cells_and_never_truncates_excess(self):
        (self.raw / "pad.csv").write_bytes(csv_bytes([
            ["site", "pH", "note"], ["A", "6.8"], ["B", "7", "ok"], ["C", "8", "extra", "retain me"]]))
        plan = {"layout": "wide_table", "keys": ["site"], "measures": {"pH": {"dimensionless": True}},
                "feeds": [{"source": "pad.csv", "ragged_rows": "pad"}]}
        result = self.build(plan)
        self.assertIn("ragged_pad", {w["code"] for w in result["warnings"]})
        repairs = [json.loads(s) for s in (self.out / "repairs.jsonl").read_text("utf-8").splitlines()]
        self.assertEqual([(r["field"], r["raw_line"]) for r in repairs if r["cause"] == "ragged_pad"], [("note", 2)])
        self.assertEqual([r["note"] for r in read_csv(self.out / "cleaned.csv")], ["", "ok"])
        self.assertIn("retain me", read_csv(self.out / "skipped_rows.csv")[0]["raw_content"])

    def test_two_sheets_custom_paths_registered_extra_and_replay(self):
        book(self.raw / "monitor.xlsx", {
            "Thermal": [["group", "n", "mean_temp", "sd_temp", "unit"], ["A", "4", "25", "2", "°C"]],
            "Chemistry": [["site", "pH", "note"], ["001", "7.2", "near shore"]]})
        extra = "reports/summary.json"
        required = ["cleaned/table_a.csv", "cleaned/table_b.csv", "reports/quality_summary.md", extra]
        write_json(self.raw / "case.json", {"case_id": "two-sheets", "output_contract": {"required_files": required}})
        digest, plan = self.inspect()
        self.assertIn("Thermal", digest)
        self.assertIn("Chemistry", digest)
        thermal, chemistry = plan["tables"]
        self.assertEqual([p["feeds"][0]["sheet"] for p in plan["tables"]], ["Thermal", "Chemistry"])
        thermal.update(id="a", output_filename=required[0])
        chemistry.update(id="b", output_filename=required[1])
        plan["delivery_names"] = {"report": required[2]}
        self.assertTrue(thermal["measures"]["sd_temp"]["scale_only"])
        for label in ("mean_temp", "sd_temp"):
            thermal["measures"][label]["to"] = "K"
        (self.out / extra).parent.mkdir()
        write_json(self.out / extra, {"source_tables": ["Thermal", "Chemistry"]})
        expected = hashes(self.out)[extra]
        result = self.build(plan, "--register-artifacts", extra)
        self.assertEqual(result["published_sha256"][extra], expected)
        self.assertTrue(set(required).issubset(result["artifacts"]))
        self.assertEqual(set(result["table_reports"]), {"a", "b"})
        for key, filename in zip(("a", "b"), required):
            report = result["table_reports"][key]
            self.assertEqual(report["tables"]["cleaned"], filename)
            self.assertEqual(report["row_balance"]["cleaned_rows"], 1)
            self.assertEqual(report["raw_balance"]["data_rows"], 1)
            self.assertTrue(report["metric_summary"])
            self.assertTrue((self.out / report["tables"]["ledger"]).is_file())
        row, = read_csv(self.out / required[0])
        self.assertEqual((row["mean_temp"], row["sd_temp"], row["unit"]), ("298.15", "2", "K"))
        self.assertEqual(read_csv(self.out / required[1])[0]["site"], "001")
        self.replay()

    def test_two_sqlite_tables_independent_metrics_and_orphan_keys(self):
        with closing(sqlite3.connect(self.raw / "samples.sqlite")) as db:
            db.executescript("CREATE TABLE chemistry(site, pH); INSERT INTO chemistry VALUES('A','7'),('B','6');"
                             "CREATE TABLE counts(site, n); INSERT INTO counts VALUES('A','5'),('C','8');")
            db.commit()
        _, plan = self.inspect()
        a, b = plan["tables"]
        self.assertEqual([t["feeds"][0]["table"] for t in (a, b)], ["chemistry", "counts"])
        a["id"], b["id"] = "chem", "population"
        plan["cross_table_checks"] = [{"left": "chem", "right": "population", "keys": ["site"]}]
        result = self.build(plan)
        self.assertEqual(set(result["table_reports"]["chem"]["metric_summary"]), {"pH"})
        self.assertEqual(set(result["table_reports"]["population"]["metric_summary"]), {"n"})
        check, = result["cross_table_checks"]
        self.assertEqual((check["left_only"], check["right_only"], check["shared"]), ([["B"]], [["C"]], 1))
        self.assertEqual((check["left_coverage"], check["right_coverage"]), (0.5, 0.5))
        self.assertEqual([r["n"] for r in read_csv(self.out / "cleaned_population.csv")], ["5", "8"])
        self.assertEqual(len(read_csv(self.out / "cleaned_chem.csv")), 2)

    def test_stage_four_reopens_source_after_skipped_table_is_rehashed(self):
        (self.raw / "study.csv").write_bytes(csv_bytes([["Title"], ["site", "pH"], ["A", "6.8"]]))
        _, plan = self.inspect()
        plan["feeds"][0]["skip_preamble_rows"] = "auto"
        write_json(self.work / "assay.json", plan)
        for stage in (1, 2, 3):
            execute(self.root, stage)
        path = self.work / "skipped_rows.csv"
        self.assertIn(b"Title", path.read_bytes())
        path.write_bytes(path.read_bytes().replace(b"Title", b"Altered"))
        # Update both the work-file pin and all downstream parent digests, leaving counts unchanged.
        for stage in (2, 3):
            gate_file = self.work / f"gate-{stage}.json"
            gate = read_json(gate_file)
            gate["parent"] = hashlib.sha256((self.work / f"gate-{stage - 1}.json").read_bytes()).hexdigest()
            if path.name in gate["pins"]:
                gate["pins"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
            write_json(gate_file, gate)
        result = execute(self.root, 4, False)
        reason = str(result["uncertainty"]).lower()
        self.assertNotIn("digest mismatch", reason)
        self.assertIn("skip", reason)
        self.assertFalse((self.out / "cleaned.csv").exists())

    def test_long_starter_infers_stat_key_and_preview_redaction(self):
        (self.raw / "data.csv").write_bytes(csv_bytes([
            ["site", "date", "metric", "stat", "reading", "unit"], ["SECRET", "2026/03/25", "temp", "mean", "25", "°C"],
            ["SECRET", "2026/03/25", "temp", "SD", "2", "°C"]], sep=";"))
        digest, plan = self.inspect()
        self.assertIn("SECRET", digest)
        self.assertIn("2026/03/25", digest)
        self.assertIn("2/2 distinct complete combinations", digest)
        self.assertEqual(plan["long"], {"name": "metric", "amount": "reading", "scale": "unit",
                                        "dispersion_column": "stat", "dispersion_values": ["SD"]})
        self.assertEqual(plan["keys"], ["site", "date", "stat"])
        self.assertEqual(plan["feeds"][0]["separator"], ";")
        masked, _ = self.inspect("--redact-preview")
        self.assertIn("(redacted)", masked)
        self.assertNotIn("SECRET", masked)
        self.assertNotIn("2026/03/25", masked)
        self.assertFalse(list(self.work.glob("gate-*.json")))
        plan["measures"]["temp"]["to"] = "K"
        self.build(plan)
        rows = read_csv(self.out / "cleaned.csv")
        self.assertEqual({r["stat"]: r["reading"] for r in rows}, {"mean": "298.15", "SD": "2"})
        self.assertEqual({r["date"] for r in rows}, {"2026-03-25"})


if __name__ == "__main__":
    unittest.main()

