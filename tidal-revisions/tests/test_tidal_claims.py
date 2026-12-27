import sys; sys.dont_write_bytecode = True

from pathlib import Path
import tempfile
import unittest

from pptx import Presentation
from pptx.util import Inches

from tests.test_channel import ROOT, dump, load, run_stage_cli


READINGS = "基线站回收率 93.6%，新工艺产率 85%。"


def claim(**updates):
    return {**{"page": 1, "metric": "回收率", "subject": "基线站", "timepoint": "",
               "value": 93.6, "unit": "%", "comparator": "=", "denominator": "",
               "source_file": "观测.md", "locator": "L2", "quote": READINGS}, **updates}


class StationClaims(unittest.TestCase):
    def run_case(self, pages, claims, readings=READINGS, blocked=False, **sources):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            raw, work, out = root / "input", root / "app/work", root / "app/output"
            dump(raw / "case.json", {"case_id": "ESTUARY-TUPLES-96"})
            (raw / "观测.md").write_text("# 河口监测\n" + readings, encoding="utf-8")
            for name, content in sources.items():
                (raw / name).write_text(content, encoding="utf-8")
            dump(work / "revision.json", {"mode": "new", "render": "wireframe",
                                          "pages": pages, "claims": claims})
            proc = run_stage_cli(root, ROOT / "scripts/inventory_deck.py", ["--sandbox", str(root), "--build"])
            self.assertEqual(proc.returncode, 2 if blocked else 0, (proc.stdout, proc.stderr))
            result = load(out / "result.json")
            self.assertEqual(result["file_integrity_passed"], True)
            if blocked:
                self.assertFalse((out / "revised.pptx").exists())
                self.assertEqual(result["factual_verification_status"], "mismatch_detected")
            for report in (work / "revision_audit.json", (work if blocked else out) / "evidence_map.json"):
                actual = load(report)
                self.assertEqual(actual["claims"], result["claims"])
                self.assertEqual(actual["factual_verification_status"], result["factual_verification_status"])
                self.assertTrue(actual["file_integrity_passed"])
            return result

    def test_station_recovery_verified(self):
        result = self.run_case([{"title": "基线站回收率 93.6%"}], [claim()])
        self.assertEqual(result["factual_verification_status"], "verified")
        self.assertFalse(result["review_required"])

    def test_yield_cannot_support_recovery_in_same_sentence(self):
        for quote in (READINGS, "85%"):
            with self.subTest(quote=quote):
                result = self.run_case([{"title": "基线站回收率 85%"}], [claim(value=85, quote=quote)], blocked=True)
                self.assertEqual(result["claims"][0]["reason"], "metric_mismatch")

    def test_missing_observation_keeps_verified_edits(self):
        result = self.run_case([{"title": "基线站回收率 93.6%", "lines": ["复测站回收率 98.6%"]}],
                               [claim(), claim(subject="复测站", value=98.6)])
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["review_required"])
        self.assertEqual(result["factual_verification_status"], "review_required")
        self.assertEqual(result["claims"][0]["status"], "verified")
        self.assertEqual([r["index"] for r in result["unverified_claims"]], [2])
        for key in ("exceptions", "warnings"):
            self.assertIn("source_value_unverified", str(result[key]))

    def test_group_basis_period_unit_and_threshold_drift(self):
        source = "甲组退潮期回收率 ≥ 93.6%（n=20）"
        common = claim(quote=source, subject="甲组", timepoint="退潮期", denominator="n=20", comparator=">=")
        for key, wrong in (("subject", "乙组"), ("denominator", "n=2"), ("timepoint", "涨潮期"),
                           ("unit", "pp"), ("comparator", "<")):
            with self.subTest(key=key):
                row = {**common, key: wrong}
                result = self.run_case([{"title": source.replace(common[key], wrong)}], [row], source, blocked=True)
                self.assertEqual(result["claims"][0]["reason"], key + "_mismatch")

    def test_source_cannot_mask_wrong_slide_or_reversed_direction(self):
        source = "基线站回收率 ≥ 93.6%"
        for title, reason in (("基线站回收率 < 93.6%", "comparator_mismatch"),
                              ("基线站回收率 ≥ 93.1%", "value_not_on_slide"),
                              ("基线站产率 ≥ 93.6%", "metric_mismatch"),
                              ("基线站回收率 ≥ 93.6 个百分点", "unit_mismatch")):
            with self.subTest(title=title):
                result = self.run_case([{"title": title}], [claim(quote=source, comparator=">=")],
                                       source, blocked=True)
                self.assertEqual(result["claims"][0]["reason"], reason)

    def test_wrong_locator_and_fabricated_quote_need_review(self):
        result = self.run_case([{"title": "基线站回收率 93.6%"}],
                               [claim(locator="第1行"), claim(quote="基线站回收率 93.6%（复测）"),
                                claim(source_file="unobserved.json", locator="$.text"),
                                claim(source_file="damaged.json", locator="$.text")],
                               **{"damaged.json": "{incomplete"})
        self.assertEqual(len(result["unverified_claims"]), 4)
        self.assertEqual(result["factual_verification_status"], "review_required")

    def test_short_quote_cannot_truncate_an_observation(self):
        result = self.run_case([{"title": "基线站回收率 93%"}], [claim(value=93, quote="93")])
        self.assertEqual(result["factual_verification_status"], "review_required")

    def test_only_station_context_carries_to_next_metric(self):
        source = "北站回收率 93.6%，产率 85%"
        row = claim(metric="产率", subject="北站", value=85, quote="产率 85%")
        result = self.run_case([{"title": "北站产率 85%"}], [row], source)
        self.assertEqual(result["factual_verification_status"], "verified")
        wrong = self.run_case([{"title": "北站回收率 85%"}], [dict(row, metric="回收率")], source, blocked=True)
        self.assertEqual(wrong["claims"][0]["reason"], "metric_mismatch")

    def test_implicit_sample_size_and_unrelated_numerals(self):
        source = "基线站回收率 93.6%（n=40）"
        for text, reason in (("基线站回收率 93.6%（n=20）", "denominator_mismatch"),
                             ("潮闸开启比例 93.6%", "metric_mismatch")):
            with self.subTest(text=text):
                result = self.run_case([{"title": text}], [claim(quote=source)], source, blocked=True)
                self.assertEqual(result["claims"][0]["reason"], reason)
        row = claim(subject="Q7", quote="Q7 回收率 93.6%")
        result = self.run_case([{"title": "Q8 回收率 93.6%"}], [row], row["quote"], blocked=True)
        self.assertEqual(result["claims"][0]["reason"], "subject_mismatch")
        row = claim(subject="站点A", quote="站点A 回收率 93.6%")
        result = self.run_case([{"title": "站点B 回收率 93.6%"}], [row], row["quote"], blocked=True)
        self.assertEqual(result["claims"][0]["reason"], "subject_mismatch")
        result = self.run_case([{"title": "基线站回收率", "lines": ["产率 93.6%"]}], [claim()], blocked=True)
        self.assertEqual(result["claims"][0]["reason"], "metric_mismatch")
        swapped = self.run_case([{"title": "北港站", "lines": ["回收率 93.6%"]}], [claim()], blocked=True)
        self.assertEqual(swapped["claims"][0]["reason"], "subject_mismatch")

    def test_station_edit_follows_original_page_after_reorder(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            raw, work = root / "input", root / "app/work"
            dump(raw / "case.json", {"case_id": "ESTUARY-REORDER-19"})
            (raw / "观测.md").write_text("# 河口监测\n" + READINGS, encoding="utf-8")
            deck = Presentation()
            for title in ("基线站回收率 88.2%", "采样汇总 · 旧回收率 88.2%"):
                slide = deck.slides.add_slide(deck.slide_layouts[6])
                box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(1))
                box.text = title
            deck.save(str(raw / "estuary.pptx"))
            dump(work / "revision.json", {"order": [2, 1], "render": "wireframe",
                "changes": [{"page": 1, "op": "replace", "shape_id": 2, "before": "88.2", "after": "93.6"}],
                "claims": [claim(), claim(page=2, page_basis="final")]})
            proc = run_stage_cli(root, ROOT / "scripts/inventory_deck.py", ["--sandbox", str(root), "--build"])
            self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
            result = load(root / "app/output/result.json")
            self.assertEqual(result["factual_verification_status"], "verified")
            self.assertEqual([item["final_page"] for item in result["claims"]], [2, 2])
            finding, = result["stale_value_findings"]
            self.assertEqual((finding["page"], finding["old_value"]), (1, "88.2"))

    def test_json_notes_csv_table_and_linked_chart(self):
        pages = [{"title": "潮汐回收试验", "notes": "基线站回收率 93.6%"},
                 {"title": "退潮期观测", "table": {"head": ["站点", "回收率 (%)", "产率 (%)"],
                                                    "body": [["基线站", "93.6", "85"]]}},
                 {"title": "回收率记录", "chart": {"categories": ["基线站", "北港站"],
                                                  "series": [{"name": "回收率 (%)", "values": [93.6, 89]}]}},
                 {"title": "采样复核", "table": {"head": ["站点", "指标", "观测值", "单位"],
                                                "body": [["基线站", "回收率", "93.6", "%"]]}}]
        sample = '{"subject":"基线站", "metric":"回收率", "value": 93.6, "unit":"%"}'
        neighbor = sample.replace("基线站", "北港站")
        materials = '{"observations":[{"text":"' + READINGS + '"},\n ' + sample + ', ' + neighbor + ']}'
        rows = [claim(source_file="material.json", locator="$.observations[0].text"),
                claim(source_file="stations.csv", locator="R2C2", page=2, quote="基线站,93.6,85"),
                claim(page=3, locator="河口监测"), claim(page=4),
                claim(source_file="material.json", locator="$.observations[1]", quote=sample),
                claim(source_file="material.json", locator="$.observations[1].value", quote='"value": 93.6')]
        result = self.run_case(pages, rows, **{"material.json": materials,
                                              "stations.csv": "站点,回收率 (%),产率 (%)\n基线站,93.6,85\n"})
        self.assertEqual(result["factual_verification_status"], "verified")
        for record, part in zip(result["claims"], ("notes", "table", "workbook", "table")):
            self.assertIn(part, record["location"])
        unsupported = [dict(rows[-1], quote=quote) for quote in (neighbor, '"metric":"回收率"', "93")]
        result = self.run_case(pages[:1], unsupported, **{"material.json": materials})
        self.assertEqual(len(result["unverified_claims"]), 3)
        swapped = dict(rows[-1], locator="$.observations[2].value")
        result = self.run_case(pages[:1], [swapped], blocked=True, **{"material.json": materials})
        self.assertEqual(result["claims"][0]["reason"], "subject_mismatch")


if __name__ == "__main__":
    unittest.main()
