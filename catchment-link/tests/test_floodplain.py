import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import ExitStack, contextmanager

import csv
import importlib.util
import math
from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
from types import SimpleNamespace
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
from shutil import copytree
import sqlite3
from statistics import stdev
import struct
import subprocess
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
SPEC = spec_from_file_location("link_demo", ROOT / "walkthrough/verify_demo.py")
DEMO = module_from_spec(SPEC)
SPEC.loader.exec_module(DEMO)
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import compare_tails
    import trace_keys
    import weave_samples
    from inference import analyze, holm
    from independent import verify_analysis
    from map_feeds import Campaign, digest, load, save, snapshot as source_snapshot
    from safe_data import derive_rows, read_sql
finally:
    sys.path.pop(0)


SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "map_feeds.py"
RECEIPT_SPEC = importlib.util.spec_from_file_location("receipt_source", SOURCE)
MODULE = importlib.util.module_from_spec(RECEIPT_SPEC)
RECEIPT_SPEC.loader.exec_module(MODULE)


BIN = Path(__file__).resolve().parents[1] / "scripts"
PHASES = ("map_feeds", "trace_keys", "weave_samples", "compare_tails", "compare_tails")
BOOK = "汛期 #2.db"
ASSAY = BOOK + "::铅 复测"
ANCHOR = "断面.csv"
MIRROR = "备份.tsv"
UPPER = [0, 1, 2, 3, 4, 5, 6, 80]
LOWER = list(range(100, 108))


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def dump(path, obj):
    path.write_bytes((json.dumps(obj, ensure_ascii=False) + "\n").encode())


def read(path):
    return json.loads(path.read_bytes())


def table(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, strict=True))


def snapshot(path):
    return {entry.relative_to(path).as_posix(): hashlib.sha256(entry.read_bytes()).hexdigest()
            for entry in path.rglob("*") if entry.is_file()}


def run(root, number, ok=True, help_only=False, stdlib_only=False):
    cmd = [sys.executable, "-B", str(BIN / (PHASES[number - 1] + ".py")), "--sandbox", str(root), *(["--stage", str(number)] if number >= 4 else [])]
    if stdlib_only:
        cmd.insert(1, "-S")
    if help_only:
        cmd.append("--help")
    process = subprocess.run(cmd, cwd=root, text=True, capture_output=True, encoding="utf-8",
                             timeout=75, env=dict(os.environ, PYTHONUTF8="1", MPLBACKEND="Agg"))
    if process.returncode != (0 if ok or number == 1 else 2):
        raise AssertionError((number, process.returncode, process.stdout, process.stderr))
    if help_only:
        return process.stdout
    gate = read(root / f"app/work/gate-{number}.json")
    record = read(root / "app/output/result.json")
    wanted = "completed" if ok and number == len(PHASES) else "partial"
    if gate["passed"] is not ok or record["status"] != wanted:
        raise AssertionError((number, gate.get("reason"), record["status"]))
    return record


def make_input(root):
    raw = root / "input"
    (raw / "environment").mkdir(parents=True)
    (raw / "environment/resources.yaml").write_bytes(b"offline: true\n")
    (raw / "task.md").write_bytes("Match dissolved lead by station and sampling batch. Compare primary and regional sensitivity estimates.".encode())
    plan = {"anchor": ANCHOR, "key": ["站点", "批号"], "cardinality": "1:1",
            "attach": [{"sheet": ASSAY, "on": ["sid", "batch"], "alias": "lab"}],
            "mirrors": [{"sheet": MIRROR, "of": ANCHOR}],
            "value": "lab.Pb", "group": "zone", "unit": "ug/L"}
    dump(raw / "case.json", {"case_id": "sampling-09-07", "linkage": plan,
                            "output_contract": {"required": ["primary", "sensitivity", "round_code"],
                                                "fields": {"round_code": {"value": "07A"}}}})
    sites, lab = [], []
    for lot, zone, values in [("A", "Upper", UPPER), ("B", "Lower", LOWER)]:
        for index, value in enumerate(values, 1):
            station = f"{index:03}"
            sites.append([station, lot, zone, "PASS"])
            lab.append([station, lot, str(value), "PASS"])
    # Two anchor rows lack matches, one also fails quality control. The laboratory has two additional rows.
    for index in range(9, 18):
        sites.append([f"{index:03}", "A", "Upper", "FAIL" if index in (10, 16) else "PASS"])
    for index, value in [(10, "19"), (11, "20"), (12, "ND"), (13, "-999.00"),
                         (14, "bad"), (15, None), (17, "inf"), (18, "8"), (19, "0")]:
        lab.append([f"{index:03}", "A", value, "FAIL" if index in (11, 18) else "PASS"])
    for name, sep, codec in [(ANCHOR, ",", "utf-8-sig"), (MIRROR, "\t", "utf-8")]:
        with (raw / name).open("w", encoding=codec, newline="") as stream:
            writer = csv.writer(stream, delimiter=sep, lineterminator="\n")
            writer.writerow(["站点", "批号", "zone", "qc_flag"])
            writer.writerows(sites if name == ANCHOR else reversed(sites))
    with closing(sqlite3.connect(raw / BOOK)) as db:
        db.execute('CREATE TABLE "铅 复测" (sid TEXT, batch TEXT, Pb TEXT, qc_flag TEXT)')
        db.executemany('INSERT INTO "铅 复测" VALUES (?, ?, ?, ?)', reversed(lab))
        db.commit()


class FloodSurvey(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        pool = cleanup.enter_context(hydrology_sandbox())
        cls.base = pool
        cls.original = cls.base / "paired-sampling"
        make_input(cls.original)
        cls.before = snapshot(cls.original / "input")
        cls.history = [run(cls.original, stage) for stage in range(1, 5)]
        completed = copytree(cls.original, cls.base / "verified")
        cls.final = run(completed, 5)
        cls.output = completed / "app/output"
        cls.cleaned = table(cls.output / "cleaned.csv")
        cls.exclusions = read(cls.output / "exclusions.json")
        cls.completed = completed

    def branch(self):
        return copytree(self.original, self.base / self._testMethodName)

    def test_source_integrity_and_contract_checkpoints(self):
        self.assertEqual(snapshot(self.completed / "input"), self.before)
        for record in self.history + [self.final]:
            self.assertEqual(record["case_id"], "sampling-09-07")
            self.assertEqual(record["round_code"], "07A")
            self.assertEqual(record["sources"], self.before)
        self.assertEqual([r["status"] for r in self.history], ["partial"] * 4)
        self.assertEqual(self.final["status"], "completed")
        self.assertTrue(any("fence" in message for message in self.final["warnings"]))
        self.assertFalse(self.final["uncertainty"])

    def test_full_inventory_and_quality_profile(self):
        sheets = read(self.original / "app/work/gate-1.json")["payload"]["sheets"]
        self.assertEqual(set(sheets), {ANCHOR, MIRROR, ASSAY})
        self.assertEqual(sheets[ASSAY]["count"], 25)
        self.assertEqual(sheets[ANCHOR]["header"], ["站点", "批号", "zone", "qc_flag"])
        profiles = self.final["profiles"]
        self.assertEqual(len(profiles[ASSAY]["qc_fail"]), 2)
        self.assertEqual(len(profiles[ANCHOR]["qc_fail"]), 2)
        self.assertGreaterEqual(profiles[ASSAY]["missing"]["Pb"], 1)

    def test_exact_replay_of_source_rows_and_exclusion_ledger(self):
        repeated = self.final["verification"]["replay"]
        self.assertTrue(repeated["matched"])
        self.assertEqual((repeated["rows_checked"], repeated["mirror_sets"]), (50, 1))
        self.assertEqual(set(repeated["replayed_sha256"]), {"cleaned.csv", "exclusions.json"})
        for name, digest in repeated["replayed_sha256"].items():
            self.assertEqual(digest, hashlib.sha256((self.output / name).read_bytes()).hexdigest())
        self.assertEqual(self.final["cardinality"]["excess_rows"], 0)
        self.assertEqual(self.final["cardinality"]["common_keys"], 23)

    def test_sqlite_to_utf16_mirror_checks_fields_under_reordered_rows(self):
        root = self.branch()
        case = read(root / "input/case.json")
        name = "lab-mirror.csv"
        case["linkage"]["mirrors"].append({"sheet": name, "of": ASSAY})
        dump(root / "input/case.json", case)
        with closing(sqlite3.connect((root / "input" / BOOK).as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            rows = db.execute('SELECT batch, sid, Pb, qc_flag FROM "铅 复测" ORDER BY rowid DESC').fetchall()
        path = root / "input" / name
        with path.open("w", encoding="utf-16", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(["batch", "sid", "Pb", "qc_flag"])
            writer.writerows(rows)
        before = snapshot(root / "input")
        run(root, 1)
        run(root, 2)
        inventory = read(root / "app/work/gate-1.json")["payload"]["sheets"]
        self.assertIn("mode=ro&immutable=1", inventory[ASSAY]["access"])
        self.assertEqual(inventory[name]["access"], "utf-16")
        match = read(root / "app/work/gate-2.json")["payload"]["reconciliation"][name]
        self.assertTrue(match["identical"])
        self.assertEqual(match["common_keys"], 25)
        self.assertEqual(before, snapshot(root / "input"))
        text = path.read_text(encoding="utf-16").replace("A,001,0,PASS", "A,001,9,PASS")
        path.write_bytes(text.encode("utf-16"))
        run(root, 1)
        run(root, 2)
        issue = read(root / "app/work/gate-2.json")["payload"]["reconciliation"][name]
        self.assertFalse(issue["identical"])
        self.assertEqual(issue["differences"][0]["fields"]["Pb"], {"source": "0", "mirror": "9"})

    def test_many_to_many_expansion_is_measured_before_joining(self):
        root = self.branch()
        with (root / "input" / ANCHOR).open("ab") as stream:
            stream.write(b"001,A,Upper,PASS\n")
        with closing(sqlite3.connect(root / "input" / BOOK)) as db:
            db.executemany('INSERT INTO "铅 复测" VALUES (?,?,?,?)', [("001", "A", "55", "PASS")] * 2)
            db.commit()
        run(root, 1)
        run(root, 2)
        counts = read(root / "app/work/gate-2.json")["payload"]["cardinality"]
        self.assertEqual(counts["excess_rows"], 5)
        self.assertEqual(counts["inflated_keys"][0]["rows"], 6)
        self.assertTrue(counts["inflated_keys"][0]["many_to_many"])
        run(root, 3, ok=False)

    def test_replay_rejects_an_invented_reason_even_with_updated_pins(self):
        root = self.branch()
        work = root / "app/work"
        path = work / "exclusions.json"
        entries = read(path)
        next(entry for entry in entries if entry["reasons"] == ["missing_value"])["reasons"] = ["invalid_value"]
        dump(path, entries)
        for number in (3, 4):
            gate = read(work / f"gate-{number}.json")
            gate["pins"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
            if number == 4:
                gate["parent"] = hashlib.sha256((work / "gate-3.json").read_bytes()).hexdigest()
            dump(work / f"gate-{number}.json", gate)
        state = run(root, 5, ok=False)
        self.assertIn("Row-level replay mismatch", str(state["uncertainty"]))

    def test_figures_are_checked_against_sample_sizes_even_after_rehash(self):
        root = self.branch()
        work = root / "app/work"
        path = work / "comparison.svg"
        path.write_bytes(path.read_bytes().replace(b"N = 16", b"N = 19"))
        gate = read(work / "gate-4.json")
        gate["pins"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        dump(work / "gate-4.json", gate)
        record = run(root, 5, ok=False)
        self.assertIn("SVG total sample size mismatch", str(record["uncertainty"]))

    def test_reverse_order_mirror_is_never_appended(self):
        compared = self.final["reconciliation"][MIRROR]
        self.assertIs(compared["identical"], True)
        self.assertEqual(compared["differences"], [])
        self.assertEqual(len(self.cleaned), 16)
        self.assertNotIn(MIRROR, {r["sheet"] for r in self.exclusions})

    def test_compound_keys_preserve_leading_zero_and_sampling_round(self):
        found = {row["sample_key"]: (float(row["reading"]), row["stratum"]) for row in self.cleaned}
        self.assertEqual(len(found), len(self.cleaned))
        self.assertEqual(found['["001","A"]'], (0.0, "Upper"))
        self.assertEqual(found['["001","B"]'], (100.0, "Lower"))
        self.assertEqual(found['["008","A"]'], (80.0, "Upper"))

    def test_unmatched_ids_and_multiple_reasons_are_retained(self):
        causes = {(e["sheet"], tuple(e["key"])): e["reasons"] for e in self.exclusions}
        for sheet, key in [(ANCHOR, "009"), (ANCHOR, "016"), (ASSAY, "018"), (ASSAY, "019")]:
            self.assertIn("unmatched", causes[sheet, (key, "A")])
        for sheet, key in [(ANCHOR, "010"), (ANCHOR, "016"), (ASSAY, "011"), (ASSAY, "018")]:
            self.assertIn("qc_fail", causes[sheet, (key, "A")])
        self.assertIn("peer_rejected", causes[ASSAY, ("010", "A")])
        self.assertIn("peer_rejected", causes[ANCHOR, ("011", "A")])
        self.assertEqual(len({(e["sheet"], e["line"]) for e in self.exclusions}), len(self.exclusions))
        self.assertEqual(2 * len(self.cleaned) + len(self.exclusions), 50)

    def test_no_substitution_for_missing_and_nonfinite_values(self):
        lab = {e["key"][0]: e["reasons"] for e in self.exclusions if e["sheet"] == ASSAY}
        for key in ("012", "013", "015"):
            self.assertIn("missing_value", lab[key])
        for key in ("014", "017"):
            self.assertIn("invalid_value", lab[key])
        self.assertEqual(sum(float(r["reading"]) == 0 for r in self.cleaned), 1)

    def test_statistics_are_pooled_from_observations_not_group_means(self):
        full, trimmed = self.final["primary"], self.final["sensitivity"]
        self.assertEqual(full["n"], 16)
        self.assertAlmostEqual(full["mean"], 929 / 16)
        self.assertAlmostEqual(full["sd"], stdev(UPPER + LOWER))
        self.assertEqual(trimmed["n"], 15)
        self.assertAlmostEqual(trimmed["mean"], 849 / 15)
        self.assertAlmostEqual(trimmed["sd"], stdev(UPPER[:-1] + LOWER))
        self.assertEqual(self.final["outlier_keys"], [["008", "A"]])

    def test_stratum_specific_fences(self):
        strata = {s["label"]: s for s in self.final["strata"]}
        self.assertEqual(strata["Upper"]["fences"], [-3.5, 10.5])
        self.assertEqual(strata["Lower"]["fences"], [96.5, 110.5])
        self.assertEqual(strata["Upper"]["sensitivity"]["mean"], 3.0)
        self.assertEqual(strata["Lower"]["primary"], strata["Lower"]["sensitivity"])

    def test_delivered_statistics_and_report_are_consistent(self):
        saved = read(self.output / "statistics.json")
        for key in ("primary", "sensitivity", "strata", "outlier_keys"):
            self.assertEqual(saved[key], self.final[key])
        report = (self.output / "report.md").read_text(encoding="utf-8")
        for text in ("ug/L", "Pb", "Upper", "Lower", "56.6"):
            self.assertIn(text, report)

    def test_both_figure_formats_are_real_and_print_ready(self):
        png = (self.output / "comparison.png").read_bytes()
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack_from(">II", png, 16)
        self.assertGreater(min(width, height), 700)
        offset = 8
        physical = None
        while offset + 12 <= len(png):
            size, kind = struct.unpack_from(">I4s", png, offset)
            if kind == b"pHYs":
                physical = struct.unpack_from(">IIB", png, offset + 8)
            offset += 12 + size
        self.assertIsNotNone(physical)
        self.assertEqual(physical[2], 1)
        self.assertGreaterEqual(min(physical[:2]) * 0.0254, 299.99)
        svg = ET.parse(self.output / "comparison.svg").getroot()
        self.assertTrue(svg.tag.endswith("}svg"))
        self.assertGreater(len(svg.findall(".//{*}path")), 5)
        self.assertFalse(svg.findall(".//{*}image"))

    def test_modified_mean_blocks_finalization(self):
        root = self.branch()
        path = root / "app/work/statistics.json"
        changed = read(path)
        changed["sensitivity"]["mean"] = changed["primary"]["mean"]
        dump(path, changed)
        run(root, 5, ok=False)

    def test_independent_recount_catches_an_upstream_calculation_error(self):
        root = self.branch()
        work = root / "app/work"
        # Inject an upstream bias while keeping statistics, gate and delivery checkpoint mutually consistent.
        stats = read(work / "statistics.json")
        gate = read(work / "gate-4.json")
        interim = read(root / "app/output/result.json")
        stats["primary"]["mean"] += 0.125
        gate["payload"] = stats
        interim["primary"] = stats["primary"]
        dump(work / "statistics.json", stats)
        dump(root / "app/output/result.json", interim)
        canonical = json.dumps(stats, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        gate["seal"] = hashlib.sha256(canonical.encode()).hexdigest()
        gate["pins"]["statistics.json"] = hashlib.sha256((work / "statistics.json").read_bytes()).hexdigest()
        dump(work / "gate-4.json", gate)
        state = run(root, 5, ok=False)
        self.assertIn("mean mismatch", str(state["uncertainty"]))

    def test_result_checkpoint_must_agree_with_primary_analysis(self):
        root = self.branch()
        path = root / "app/output/result.json"
        interim = read(path)
        interim["primary"]["n"] *= 2
        dump(path, interim)
        run(root, 5, ok=False)

    def test_rewritten_cleaned_table_blocks_finalization(self):
        root = self.branch()
        path = root / "app/work/cleaned.csv"
        rows = table(path)
        rows[0]["reading"] = "0.25"
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        run(root, 5, ok=False)

    def test_edited_narrative_is_rejected(self):
        root = self.branch()
        with (root / "app/work/report.md").open("ab") as stream:
            stream.write(b"\nN = 12345\n")
        run(root, 5, ok=False)

    def test_changed_auxiliary_file_invalidates_snapshot(self):
        root = self.branch()
        (root / "input/environment/resources.yaml").write_bytes(b"offline: false\n")
        run(root, 5, ok=False)

    def test_denied_upstream_gate_blocks_later_steps(self):
        root = self.branch()
        path = root / "app/work/gate-2.json"
        saved = read(path)
        saved["passed"] = False
        dump(path, saved)
        run(root, 3, ok=False)
        run(root, 5, ok=False)

    def test_duplicate_sql_key_cannot_multiply_anchor_rows(self):
        root = self.branch()
        with closing(sqlite3.connect(root / "input" / BOOK)) as db:
            db.execute('INSERT INTO "铅 复测" VALUES (?,?,?,?)', ("001", "A", "250", "PASS"))
            db.commit()
        run(root, 1)
        run(root, 2)
        profile = read(root / "app/work/gate-2.json")["payload"]["profiles"][ASSAY]
        self.assertTrue(profile["duplicates"])
        run(root, 3, ok=False)

    def test_duplicate_anchor_is_not_silently_deduplicated(self):
        root = self.branch()
        with (root / "input" / ANCHOR).open("ab") as stream:
            stream.write(b"001,A,Upper,PASS\n")
        run(root, 1)
        run(root, 2)
        run(root, 3, ok=False)

    def test_discrepant_mirror_is_logged_without_overwriting_source(self):
        root = self.branch()
        path = root / "input" / MIRROR
        path.write_bytes(path.read_bytes().replace(b"001\tA\tUpper", b"001\tA\tWrong"))
        for step in (1, 2, 3):
            run(root, step)
        diff = read(root / "app/work/gate-2.json")["payload"]["reconciliation"][MIRROR]
        self.assertFalse(diff["identical"])
        self.assertTrue(any(d["key"] == ["001", "A"] and d["kind"] == "changed"
                            for d in diff["differences"]))
        self.assertEqual(table(root / "app/work/cleaned.csv"), self.cleaned)

    def test_unkeyed_sample_has_an_explicit_ledger_entry(self):
        root = self.branch()
        with (root / "input" / ANCHOR).open("ab") as stream:
            stream.write(b",A,Upper,FAIL\n")
        for step in (1, 2, 3):
            run(root, step)
        excluded = read(root / "app/work/exclusions.json")
        entry = next(e for e in excluded if e["sheet"] == ANCHOR and e["line"] == 26)
        self.assertTrue({"missing_key", "qc_fail"}.issubset(entry["reasons"]))
        self.assertEqual(len(table(root / "app/work/cleaned.csv")), 16)

    def test_revised_linkage_recomputes_group_fences_but_unchanged_plan_cannot_hide_tampering(self):
        root = self.base.resolve() / self._testMethodName
        raw, work, out = root / "field archive", root / "join review", root / "results" / "lead"
        copytree(self.original / "input", raw)
        before = snapshot(raw)

        def invoke(script, *options, expected=0):
            cmd = [sys.executable, "-B", str(BIN / (script + ".py")), "--input", str(raw),
                   "--work", str(work), "--output", str(out), *options]
            proc = subprocess.run(cmd, cwd=root, capture_output=True, timeout=90,
                                  env=dict(os.environ, PYTHONUTF8="1", MPLBACKEND="Agg"))
            self.assertEqual(proc.returncode, expected, (proc.stdout, proc.stderr))
            self.assertNotIn(b"Traceback", proc.stderr)

        invoke("map_feeds", "--inspect")
        self.assertIn(ANCHOR, (work / "basin_digest.md").read_text(encoding="utf-8"))
        self.assertFalse(list(work.glob("gate-*.json")))
        self.assertFalse((out / "result.json").exists())
        starter = read(work / "basin.starter.json")
        self.assertEqual(starter["group"], "zone")
        external = work / "linkage.json"
        dump(external, dict(starter, group="批号"))
        values = work / "contract_values.json"
        dump(values, {"assay_batches": sorted({"A", "B"})})
        invoke("map_feeds", "--build", "--finalize-values", str(values))
        first = read(out / "result.json")
        self.assertEqual(first["assay_batches"], ["A", "B"])
        self.assertEqual((first["status"], first["primary"]["n"], first["sensitivity"]["n"]),
                         ("completed", 16, 15))
        self.assertCountEqual([s["label"] for s in first["strata"]], ["A", "B"])
        original_run = read(work / "gate-1.json")["run"]

        # Pooling the two batches moves the upper fence above 80 ug/L.
        dump(external, dict(starter, group=None))
        invoke("compare_tails", "--stage", "5")
        pooled = read(out / "result.json")
        self.assertEqual((pooled["status"], pooled["primary"]["n"], pooled["sensitivity"]["n"]),
                         ("completed", 16, 16))
        self.assertEqual(pooled["outlier_keys"], [])
        self.assertEqual({r["stratum"] for r in table(out / "cleaned.csv")}, {"All"})
        self.assertTrue(pooled["verification"]["replay"]["matched"])
        self.assertNotEqual(read(work / "gate-1.json")["run"], original_run)
        for step in range(1, 6):
            gate = read(work / f"gate-{step}.json")
            self.assertTrue(gate["passed"])
            self.assertEqual(gate["plan_sha256"], digest(external))
            self.assertEqual(gate["pins"]["linkage.json"], digest(external))

        old_receipt, accepted = digest(work / "gate-1.json"), digest(out / "cleaned.csv")
        changed = read(work / "gate-2.json")
        changed["payload"]["plan"]["group"] = "zone"
        dump(work / "gate-2.json", changed)
        invoke("compare_tails", "--stage", "5", expected=2)
        self.assertFalse(read(work / "gate-5.json")["passed"])
        self.assertEqual(read(out / "result.json")["status"], "partial")
        self.assertEqual(digest(work / "gate-1.json"), old_receipt)
        self.assertEqual(digest(out / "cleaned.csv"), accepted)
        self.assertEqual(snapshot(raw), before)


class EntryPoints(unittest.TestCase):
    def test_without_optional_dependencies_report_and_real_svg_are_retained(self):
        with hydrology_sandbox() as folder:
            root = Path(folder)
            make_input(root)
            for number in range(1, 6):
                result = run(root, number, stdlib_only=True)
            self.assertEqual(result["verification"]["media"]["backend"], "stdlib")
            self.assertNotIn("comparison.png", result["artifacts"])
            self.assertEqual(result["primary"]["n"], 16)
            svg = ET.parse(root / "app/output/comparison.svg")
            self.assertTrue(svg.findall(".//{*}path"))
            self.assertEqual(len(svg.findall(".//{*}circle")), 30)

    def test_standard_library_fallback_does_not_claim_a_required_png(self):
        with hydrology_sandbox() as folder:
            root = Path(folder)
            make_input(root)
            case = read(root / "input/case.json")
            case["output_contract"]["required_outputs"] = ["comparison.png"]
            dump(root / "input/case.json", case)
            for number in range(1, 5):
                run(root, number, stdlib_only=True)
            result = run(root, 5, ok=False, stdlib_only=True)
            self.assertIn("comparison.png", str(result["uncertainty"]))
            self.assertFalse((root / "app/output/comparison.png").exists())

    def test_help_without_input_or_output(self):
        with hydrology_sandbox() as folder:
            root = Path(folder)
            for number, name in enumerate(PHASES, 1):
                with self.subTest(script=name):
                    self.assertIn("--sandbox", run(root, number, help_only=True))
            self.assertFalse(list(root.iterdir()))

    def test_reject_premature_statistics(self):
        with hydrology_sandbox() as folder:
            root = Path(folder)
            make_input(root)
            run(root, 4, ok=False)
            self.assertFalse((root / "app/output/comparison.png").exists())


class InferenceCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        area = cleanup.enter_context(hydrology_sandbox())
        cls.area = area
        cls.seed = cls.area / "seed"
        DEMO.inputs(cls.seed)
        for name in ("map_feeds", "trace_keys", "weave_samples", "compare_tails"):
            proc = subprocess.run([sys.executable, "-B", str(DEMO.SCRIPTS / (name + ".py")),
                                   "--sandbox", str(cls.seed)], capture_output=True, timeout=90)
            if proc.returncode or b"Warning:" in proc.stderr:
                raise AssertionError(proc.stderr)
        cls.out = cls.seed / "app/output"
        cls.report = load(cls.out / "result.json")

    def branch(self):
        root = copytree(self.seed, self.area / self._testMethodName)
        ctx = Campaign(root.resolve())
        ctx.sources = source_snapshot(ctx.raw)
        return ctx

    def test_replay_filters_missing_flow_per_question_and_preserves_pair_denominators(self):
        self.assertEqual([row["n"] for row in self.report["analyses"]], [30, 30, 15, 30, 30, 31])
        paired = self.report["analyses"][2]
        self.assertEqual(paired["marginal_n"], [16, 15])
        self.assertNotAlmostEqual(paired["mean_difference"], paired["marginal_difference"])
        self.assertEqual(len(paired["member_keys"]), 30)
        self.assertEqual(paired["exclusions"], [{"key": ["016", "dry"], "reason": "incomplete_pair"}])
        excluded = load(self.out / "exclusions.json")
        self.assertEqual({e["analysis"] for e in excluded}, {"mean", "zones", "visits", "association", "model"})
        self.assertNotIn("events", {e["analysis"] for e in excluded})
        self.assertTrue(self.report["all_present"])
        self.assertIn("reproduce.py", self.report["artifacts"])
        self.assertNotIn("{'", (self.out / "report.md").read_text("utf-8"))

    def test_svg_points_are_bound_to_members_and_values(self):
        members = load(self.out / "members.json")
        for record, member in zip(self.report["analyses"], members):
            root = ET.parse(self.out / record["figure"])
            points = root.findall(".//{*}circle")
            self.assertEqual([json.loads(pt.get("data-key")) for pt in points], record["member_keys"])
            self.assertEqual(member["member_keys"], record["member_keys"])
            self.assertTrue(all(math.isfinite(float(pt.get("data-y"))) for pt in points))

    def test_sql_authorizer_blocks_writes_functions_and_multiple_statements(self):
        path = self.seed / "input/river.db"
        original = digest(path)
        names, rows = read_sql(path, "WITH a AS (SELECT site,COD FROM lab) SELECT * FROM a")
        self.assertEqual((names, len(rows)), (["site", "COD"], 31))
        for sql in ("WITH a AS (SELECT 1) DELETE FROM lab", "SELECT load_extension('missing')",
                    "SELECT randomblob(1000)", "SELECT 1; DROP TABLE lab", "PRAGMA user_version=5"):
            with self.subTest(sql=sql), self.assertRaises((sqlite3.Error, ValueError)):
                read_sql(path, sql)
        self.assertEqual(digest(path), original)

    def test_sql_refuses_wal_even_for_readonly_select(self):
        ctx = self.branch()
        (ctx.raw / "river.db-wal").write_bytes(b"not checkpointed")
        with self.assertRaises(ValueError):
            read_sql(ctx.raw / "river.db", "SELECT * FROM lab")

    def test_ast_arithmetic_missing_propagation_and_rejected_operations(self):
        rows = [{"Pb (ug/L)": "3", "flow": "4"}, {"Pb (ug/L)": "ND", "flow": "0"}]
        result = derive_rows(rows, {"total": 'col("Pb (ug/L)")*flow', "root": "sqrt(total)"})
        self.assertAlmostEqual(float(result[0]["root"]), math.sqrt(12))
        self.assertEqual(result[1]["total"], "")
        self.assertNotIn("total", rows[0])
        for expr in ("__import__('os')", "flow.real", "flow[0]", "lambda: 5", "bad + 3"):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                derive_rows(rows, {"value": expr})
        with self.assertRaises(ValueError):
            derive_rows(rows, {"flow": "2"})

    def test_group_methods_and_holm_checked_against_independent_formulas(self):
        for method in ("student_t", "welch_t", "mann_whitney", "anova", "welch_anova", "kruskal"):
            with self.subTest(method=method):
                count = 2 if method in ("student_t", "welch_t", "mann_whitney") else 3
                rows = [{"zone": str(i), "COD": str(3 * i + k * k / (i + 2))}
                        for i in range(count) for k in range(7)]
                order = {"kind": "group_compare", "method": method, "by": "zone", "value": "COD"}
                result = analyze(rows, order)
                self.assertTrue(verify_analysis(rows, order, None, result))
                self.assertIsNotNone(result["p"])
                if count == 3:
                    self.assertEqual(len(result["comparisons"]), 3)
                    self.assertTrue(all(row["p_holm"] >= row["p"] for row in result["comparisons"]))
        self.assertEqual(holm([.04, .001, .02]), [.04, .003, .04])

    def test_correlations_ties_and_constant_columns(self):
        rows = [{"x": str(i // 2), "y": str(i % 5)} for i in range(14)]
        for method in ("pearson", "spearman"):
            order = {"kind": "correlation", "method": method, "x": "x", "y": "y"}
            result = analyze(rows, order)
            self.assertTrue(verify_analysis(rows, order, None, result))
            self.assertLess(result["ci"][0], result["estimate"])
            flat = analyze([dict(r, x=1) for r in rows], order)
            self.assertIsNone(flat["p"])
            self.assertTrue(flat["warnings"])

    def test_wilcoxon_and_duplicate_subject_level(self):
        rows = [{"site": str(i), "period": j, "y": i * i + (i + 1) * j}
                for i in range(9) for j in [0, 1]]
        order = {"kind": "paired_compare", "method": "wilcoxon", "subject": "site",
                 "by": "period", "levels": [0, 1], "value": "y"}
        result = analyze(rows, order)
        self.assertEqual(result["estimate"], 5)
        self.assertTrue(verify_analysis(rows, order, None, result))
        with self.assertRaises(ValueError):
            analyze(rows + [rows[0]], order)

    def test_categorical_sparse_stop_fisher_and_chi_square(self):
        rows = [{"zone": str(i % 2), "event": str(int(i % 3 == 1))} for i in range(90)]
        for method in ("fisher", "chi_square"):
            order = {"kind": "categorical", "method": method, "by": "zone", "value": "event",
                     "exposed": "1", "event": "1"}
            result = analyze(rows, order)
            self.assertTrue(verify_analysis(rows, order, None, result))
            self.assertEqual(result["odds_ratio"], 1)
            self.assertEqual(result["risk_difference"], 0)
        sparse = analyze(rows[:8], order)
        self.assertIsNone(sparse["p"])
        self.assertTrue(sparse["warnings"])

    def test_hc3_cook_refit_and_reset(self):
        rows = [{"flow": i, "Pb": 2 * i + (i % 4) + (48 if i == 27 else 0)} for i in range(28)]
        order = {"kind": "ols", "value": "Pb", "terms": ["flow"]}
        result = analyze(rows, order)
        self.assertTrue(verify_analysis(rows, order, None, result))
        self.assertIn(28, result["influential_keys"])
        self.assertIsNotNone(result["reset_2"])
        self.assertLess(abs(result["refit"][1] - 2), abs(result["estimate"] - 2))

    def test_recompute_catches_p_ci_or_n_without_using_a_gate_hash(self):
        ctx = self.branch()
        payload = load(ctx.work / "statistics.json")
        # Directly call the independent reader, deliberately bypassing the file hash layer.
        for key in ("p", "ci_half_width", "n"):
            changed = deepcopy(payload)
            changed["analyses"][1][key] += 1 if key == "n" else .125
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "denominator"):
                compare_tails.replay(ctx, ctx.prior(2), ctx.prior(3), changed)

    def test_figure_drift_detected_even_with_updated_metadata(self):
        ctx = self.branch()
        path = ctx.work / "inference-3.svg"
        tree = ET.parse(path)
        point = tree.find(".//{*}circle")
        point.set("data-key", '["016","dry"]')
        point.set("cy", "155")
        tree.write(path, encoding="utf-8")
        ctx.pin(path.name)
        with self.assertRaisesRegex(ValueError, "Inference figure"):
            compare_tails.replay(ctx, ctx.prior(2), ctx.prior(3), load(ctx.work / "statistics.json"))

    def test_allowed_files_only_and_missing_contract_conflict(self):
        ctx = self.branch()
        root = ctx.raw.parent
        allowed = ["report.md", "result.json", "inference-3.svg"]
        case = load(ctx.raw / "case.json")
        case["output_contract"]["allowed_files"] = allowed
        save(ctx.raw / "case.json", case)
        for entry in ("map_feeds", "trace_keys", "weave_samples", "compare_tails"):
            proc = subprocess.run([sys.executable, "-B", str(DEMO.SCRIPTS / (entry + ".py")),
                                   "--sandbox", str(root)], capture_output=True, timeout=90)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual({p.name for p in ctx.out.iterdir()}, set(allowed))
        self.assertTrue(load(ctx.out / "result.json")["all_present"])
        case["output_contract"]["required_files"] = ["members.json"]
        save(ctx.raw / "case.json", case)
        for entry in ("map_feeds", "trace_keys", "weave_samples", "compare_tails"):
            proc = subprocess.run([sys.executable, "-B", str(DEMO.SCRIPTS / (entry + ".py")),
                                   "--sandbox", str(root)], capture_output=True, timeout=90)
            self.assertEqual(proc.returncode, 2 if entry == "compare_tails" else 0, proc.stderr)
        final = load(ctx.out / "result.json")
        self.assertEqual(final["status"], "partial")
        self.assertIn("members.json", str(final["uncertainty"]))


class OutputReceipt(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        area = cleanup.enter_context(hydrology_sandbox())
        self.root = area.resolve()
        self.out = self.root / "app/output"
        self.out.mkdir(parents=True)
        self.case = {"case_id": "basin-007", "output_contract": {
            "required": ["all_present"], "properties": {"all_present": {"type": "boolean"}},
            "required_outputs": [{"path": "/app/output/temperature.tsv"}, {"name": "result.json"},
                                 {"path": "optional.md", "required": False}]}}
        self.ctx = SimpleNamespace(out=self.out, case=self.case, routes={}, aliases={}, sources={})

    def check_record(self, files, expected=None):
        record = {"artifacts": files, "status": "completed", "uncertainty": [],
                  "published_sha256": expected or {}}
        return MODULE.checkpoint(self.ctx, record, final=True)

    def test_open_contract_requires_typed_nested_values_and_preserves_zero(self):
        self.case["output_contract"] = {"required": ["runoff", "sample_flag"],
            "properties": {"runoff": {"type": "object", "required": ["peak"],
                                       "properties": {"peak": {"type": "number", "minimum": 0}}},
                           "sample_flag": {"type": "boolean"}}}
        flow = self.out / "flow.csv"
        flow.write_bytes(b"site,peak\n021,0\n")
        receipt = self.check_record([flow.name])
        self.assertEqual(receipt["status"], "partial")
        self.assertEqual(receipt["needs_agent_mapping"], ["runoff", "sample_flag"])
        self.ctx.values = {"runoff": {"peak": True}, "sample_flag": False}
        self.assertEqual(self.check_record([flow.name])["needs_agent_mapping"], ["runoff"])
        self.ctx.values["runoff"]["peak"] = 0
        self.assertEqual(self.check_record([flow.name])["needs_agent_mapping"], [])
        self.ctx.values["runoff"]["peak"] = -1
        self.assertEqual(self.check_record([flow.name])["status"], "partial")

        self.assertFalse(MODULE.valid_value("unknown", {"type": ["number", "null"]}))
        self.assertFalse(MODULE.valid_value(False, {"value": 0}))
        self.assertFalse(MODULE.valid_value({"peak": "TODO"}, {"required": ["peak"]}))
        self.ctx.routes = {"survey_files": "artifacts"}
        self.ctx.values = {"survey_files": ["a_different_file.csv"]}
        with self.assertRaisesRegex(ValueError, "measured result"):
            self.check_record([flow.name])

    def test_inspection_preserves_source_and_repeats_with_missing_plan(self):
        import subprocess
        raw = self.root / "input"
        raw.mkdir(exist_ok=True)
        (raw / "case.json").write_bytes(b'{"case_id":"gauge-023"}')
        (raw / "task.md").write_bytes(b"Study catchment runoff")
        before = {p.name: p.read_bytes() for p in raw.iterdir()}
        for _ in range(2):
            proc = subprocess.run([sys.executable, "-B", str(SOURCE), "--sandbox", str(self.root),
                                   "--inspect"], capture_output=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
        work = self.root / "app/work"
        self.assertTrue(list(work.glob("*_digest.md")))
        self.assertIsInstance(json.loads(next(work.glob("*.starter.json")).read_bytes()), dict)
        (work / "gate-1.json").write_bytes(b'{"passed":true}')
        (raw / "case.json").write_bytes(b'{"case_id":')
        proc = subprocess.run([sys.executable, "-B", str(SOURCE), "--sandbox", str(self.root),
                               "--inspect"], capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual((work / "gate-1.json").read_bytes(), b'{"passed":true}')
        self.assertEqual((raw / "case.json").read_bytes(), b'{"case_id":')
        (raw / "case.json").write_bytes(before["case.json"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in raw.iterdir()})

    def test_missing_empty_stale_and_changed_files_cannot_certify_delivery(self):
        item = self.out / "temperature.tsv"
        self.assertFalse(self.check_record([item.name])["all_present"])
        item.touch()
        self.assertFalse(self.check_record([item.name])["all_present"])
        item.write_bytes("station\tK\n007\t293.15\n".encode())
        self.assertFalse(self.check_record([])["all_present"])
        good = self.check_record([item.name])
        self.assertTrue(good["all_present"])
        self.assertEqual(good["status"], "completed")
        checksum = good["artifact_checks"][item.name]["sha256"]
        item.write_bytes("station\tK\n007\t273.15\n".encode())
        bad = self.check_record([item.name], {item.name: checksum})
        self.assertFalse(bad["all_present"])
        self.assertEqual(bad["status"], "partial")
        self.assertTrue(bad["uncertainty"])

    def test_nested_file_contract_and_unsafe_paths(self):
        self.case["output_contract"] = {"files": {"primary": {"filename": "station.csv"}},
                                        "result_json": {"required_files": ["depth.tsv"]}}
        self.assertEqual(MODULE.requested_files(self.case), {"station.csv", "depth.tsv"})
        self.case["required_outputs"] = ["../input/station.csv"]
        with self.assertRaises(ValueError):
            MODULE.requested_files(self.case)

    def test_materials_and_case_support_utf16_and_utf8_bom(self):
        path = self.root / "case.json"
        for encoding in ("utf-16", "utf-8-sig"):
            path.write_bytes(json.dumps(self.case, ensure_ascii=False).encode(encoding))
            self.assertEqual(MODULE.load(path), self.case)
            path.write_bytes("Retain the water temperature for station 007 in K.".encode(encoding))
            self.assertEqual(MODULE.read_material(path), "Retain the water temperature for station 007 in K.")


    def test_top_level_and_named_output_must_both_exist(self):
        self.case["required_files"] = ["stations.tsv"]
        self.case["output_contract"]["output_filename"] = "actual.tsv"
        self.assertEqual(MODULE.requested_files(self.case),
                         {"temperature.tsv", "result.json", "stations.tsv", "actual.tsv"})
        for name in ("temperature.tsv", "stations.tsv"):
            (self.out / name).write_bytes(b"007")
        self.assertFalse(self.check_record(["temperature.tsv", "stations.tsv"])["all_present"])

    def test_failed_replacement_preserves_previous_bytes_and_success_retires_old_files(self):
        self.ctx.work = self.root / "app/work"
        self.ctx.work.mkdir()
        old = self.out / "temperature.tsv"
        self.case["output_contract"] = {"required_files": [old.name]}
        with MODULE.protect_delivery(self.ctx, True):
            old.write_bytes(b"007 293.15")
            self.assertTrue(self.check_record([old.name])["all_present"])
        with MODULE.protect_delivery(self.ctx, True):
            self.assertNotEqual(self.ctx.out, self.out)
            (self.ctx.out / old.name).write_bytes(b"007 999.99")
            self.case["required_files"] = ["absent.csv"]
            failed = self.check_record([old.name])
            self.assertEqual(failed["status"], "partial")
        self.assertEqual(old.read_bytes(), b"007 293.15")
        self.assertEqual(self.ctx.restored, [old.name])
        with self.assertRaisesRegex(ValueError, "incomplete"):
            with MODULE.protect_delivery(self.ctx, True):
                (self.ctx.out / old.name).write_bytes(b"invalid")
                raise ValueError("incomplete")
        self.assertEqual(old.read_bytes(), b"007 293.15")
        self.case.pop("required_files")
        self.case["output_contract"] = {"required_files": ["revised.tsv"]}
        with MODULE.protect_delivery(self.ctx, True):
            (self.ctx.out / "revised.tsv").write_bytes(b"007 294.15")
            self.assertEqual(self.check_record(["revised.tsv"])["status"], "completed")
        self.assertFalse(old.exists())
        self.assertEqual((self.out / "revised.tsv").read_bytes(), b"007 294.15")


class FlexibleCardinalityAndEndpoints(unittest.TestCase):
    def _build(self, root, expected=0):
        proc = subprocess.run(
            [sys.executable, "-B", str(BIN / "map_feeds.py"), "--sandbox", str(root), "--build"],
            cwd=root, text=True, capture_output=True, encoding="utf-8",
            timeout=90, env=dict(os.environ, PYTHONUTF8="1", MPLBACKEND="Agg"),
        )
        self.assertEqual(proc.returncode, expected, (proc.stdout, proc.stderr))
        self.assertNotIn("Traceback (", proc.stderr)
        return read(root / "app/output/result.json")

    def test_auto_detected_one_to_many_join_and_replay(self):
        with hydrology_sandbox() as area:
            root = Path(area)
            raw = root / "input"
            raw.mkdir()
            (raw / "stations.csv").write_text(
                "station_id,zone\nS1,North\nS2,South\nS3,East\n", encoding="utf-8"
            )
            (raw / "readings.csv").write_text(
                "station_id,nitrate,qc_flag\n"
                "S1,2.0,PASS\nS1,2.4,PASS\nS1,99.0,FAIL\nS1,2.2,PASS\n"
                "S2,5.0,PASS\nS2,5.4,PASS\nS2,5.2,PASS\nS9,1.0,PASS\n",
                encoding="utf-8",
            )
            plan = {"anchor": "stations.csv", "key": ["station_id"],
                    "attach": [{"sheet": "readings.csv", "on": ["station_id"], "alias": "obs"}],
                    "value": "obs.nitrate", "group": "zone", "unit": "mg/L"}
            dump(raw / "case.json", {"case_id": "one-to-many-01", "linkage": plan})
            res = self._build(root)
            self.assertEqual(res["status"], "completed")
            self.assertTrue(res["all_present"])
            self.assertTrue(res["verification"]["replay"]["matched"])
            self.assertEqual(res["cardinality"]["detected"], "1:m")
            self.assertEqual(res["cardinality"]["effective"], "1:m")
            self.assertEqual(res["primary"]["n"], 6)
            self.assertIn("1:m", (root / "app/output/report.md").read_text(encoding="utf-8"))

    def test_auto_detected_many_to_one_join_and_replay(self):
        with hydrology_sandbox() as area:
            root = Path(area)
            raw = root / "input"
            raw.mkdir()
            (raw / "visits.csv").write_text(
                "station_id,flow\nS1,10.0\nS1,12.0\nS1,14.0\nS2,20.0\nS2,22.0\nS2,24.0\n",
                encoding="utf-8",
            )
            (raw / "meta.csv").write_text(
                "station_id,basin\nS1,Upper\nS2,Lower\n", encoding="utf-8"
            )
            plan = {"anchor": "visits.csv", "key": ["station_id"],
                    "attach": [{"sheet": "meta.csv", "on": ["station_id"], "alias": "meta"}],
                    "value": "flow", "group": "meta.basin", "unit": "m3/s"}
            dump(raw / "case.json", {"case_id": "many-to-one-01", "linkage": plan})
            res = self._build(root)
            self.assertEqual(res["status"], "completed")
            self.assertTrue(res["verification"]["replay"]["matched"])
            self.assertEqual(res["cardinality"]["detected"], "m:1")
            self.assertEqual(res["cardinality"]["effective"], "m:1")
            self.assertEqual(res["primary"]["n"], 6)

    def test_many_to_many_join_strictly_rejected_even_in_auto_mode(self):
        with hydrology_sandbox() as area:
            root = Path(area)
            raw = root / "input"
            raw.mkdir()
            (raw / "a.csv").write_text("sid,val\nS1,1\nS1,2\nS2,3\n", encoding="utf-8")
            (raw / "b.csv").write_text("sid,extra\nS1,10\nS1,20\nS2,30\n", encoding="utf-8")
            plan = {"anchor": "a.csv", "key": ["sid"],
                    "attach": [{"sheet": "b.csv", "on": ["sid"], "alias": "b"}],
                    "value": "val"}
            dump(raw / "case.json", {"case_id": "m2m-reject-01", "linkage": plan})
            res = self._build(root, expected=2)
            self.assertEqual(res["status"], "partial")
            self.assertIn("Many-to-many", str(res["uncertainty"]))

    def test_single_table_unkeyed_and_repeated_keys_succeed(self):
        for case_name, content, key in (
            ("unkeyed", "pre,post\n1.0,2.5\n1.5,3.2\n2.0,3.8\n2.5,4.1\n3.0,5.0\n", []),
            ("repeated", "site,pre,post\nS1,1.0,2.5\nS1,1.5,3.2\nS1,2.0,3.8\nS2,2.5,4.1\nS2,3.0,5.0\n", ["site"]),
        ):
            with self.subTest(case=case_name), hydrology_sandbox() as area:
                root = Path(area)
                raw = root / "input"
                raw.mkdir()
                (raw / "series.csv").write_text(content, encoding="utf-8")
                plan = {"anchor": "series.csv", "key": key, "value": "post"}
                dump(raw / "case.json", {"case_id": f"single-{case_name}", "linkage": plan})
                res = self._build(root)
                self.assertEqual(res["status"], "completed")
                self.assertTrue(res["all_present"])
                self.assertTrue(res["verification"]["replay"]["matched"])
                self.assertEqual(res["primary"]["n"], 5)

    def test_wide_paired_compare_optional_top_level_value_custom_task_and_metrics_json_contract(self):
        with hydrology_sandbox() as area:
            root = Path(area)
            raw = root / "input"
            raw.mkdir()
            (raw / "brief.txt").write_text("Evaluate pre/post dissolved oxygen and discharge.", encoding="utf-8")
            (raw / "trial.csv").write_text(
                "pre_do,post_do,flow,yield\n"
                "5.1,6.4,10.0,21.0\n5.5,6.9,12.0,25.5\n4.8,6.2,14.0,29.0\n"
                "5.0,6.5,16.0,33.2\n5.3,7.1,18.0,36.8\n4.9,6.3,20.0,41.1\n",
                encoding="utf-8",
            )
            plan = {
                "anchor": "trial.csv",
                "analyses": [
                    {"id": "paired_do", "kind": "paired_compare", "method": "paired_t",
                     "before": "pre_do", "after": "post_do"},
                    {"id": "corr_flow", "kind": "correlation", "method": "pearson",
                     "x": "flow", "y": "yield"},
                    {"id": "ols_yield", "kind": "ols", "outcome": "yield", "terms": ["flow"]},
                ],
            }
            contract = {
                "metrics": {"type": "file", "required": True, "value": "metrics.json"},
                "required_files": ["metrics.json", "report.md"],
            }
            dump(raw / "case.json", {"case_id": "wide-multi-01", "task_file": "brief.txt",
                                     "linkage": plan, "output_contract": contract})
            res = self._build(root)
            self.assertEqual(res["status"], "completed")
            self.assertTrue(res["all_present"])
            self.assertTrue(res["contract_valid"])
            self.assertTrue(res["verification"]["replay"]["matched"])
            self.assertEqual(res["metrics"], "metrics.json")
            self.assertTrue((root / "app/output/metrics.json").is_file())
            metrics = read(root / "app/output/metrics.json")
            self.assertEqual(len(metrics["analyses"]), 3)
            self.assertEqual(metrics["analyses"][0]["format"], "wide")
            self.assertEqual(metrics["analyses"][0]["n"], 6)
            self.assertGreater(metrics["analyses"][0]["mean_difference"], 1.0)
            self.assertLess(metrics["analyses"][0]["p"], 0.01)
            self.assertGreater(metrics["analyses"][1]["estimate"], 0.99)
            self.assertEqual(read(root / "app/work/gate-1.json")["payload"]["task_file"], "brief.txt")

    def test_exploratory_mode_missing_task_file_and_summary_stats_json_aliases(self):
        with hydrology_sandbox() as area:
            root = Path(area)
            raw = root / "input"
            raw.mkdir()
            (raw / "obs.csv").write_text(
                "temp,do,turbidity\n12.1,8.4,3.2\n14.5,7.9,4.1\n16.0,7.2,5.0\n18.2,6.8,6.3\n",
                encoding="utf-8",
            )
            contract = {
                "summary_json": {"type": "file", "required": True, "value": "summary.json"},
                "stats": {"type": "file", "required": True, "value": "stats.json"},
            }
            dump(raw / "case.json", {"case_id": "explore-01", "task_file": "nonexistent.md",
                                     "linkage": {"anchor": "obs.csv", "mode": "exploratory"},
                                     "output_contract": contract})
            res = self._build(root)
            self.assertEqual(res["status"], "completed")
            self.assertTrue(res["all_present"])
            self.assertTrue(res["contract_valid"])
            self.assertEqual(res["mode"], "exploratory")
            self.assertTrue(res["verification"]["replay"]["matched"])
            self.assertTrue((root / "app/output/summary.json").is_file())
            self.assertTrue((root / "app/output/stats.json").is_file())
            self.assertEqual(res["analyses"][0]["kind"], "exploratory")
            self.assertEqual(len(res["analyses"][0]["columns"]), 3)
            self.assertEqual(len(res["analyses"][0]["correlations"]), 3)


if __name__ == "__main__":
    unittest.main()
