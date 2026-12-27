import sys; sys.dont_write_bytecode = True
"""Synthetic lettering plans exercise the same prompt path used by inspect and build."""

from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = ImageDraw = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    import lock_phrases as lettering
    import survey_art as intake
finally:
    sys.path.pop(0)


@unittest.skipIf(Image is None, "Synthetic PNG fixtures need Pillow")
class NativePrompts(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = stack.enter_context(intake.scratch_area(Path(tempfile.gettempdir()))).resolve()
        self.raw = self.root / "input"
        self.raw.mkdir()
        self.work = self.root / "app/work"

    def inspect(self, plan=None, *, size=(840, 480), flowchart=(), **case):
        image = Image.new("RGB", size, "white")
        draw = ImageDraw.Draw(image)
        draw.line((8, size[1] - 10, size[0] - 8, size[1] - 10), width=2, fill="#175785")
        for index, text in enumerate(flowchart):
            x = 15 + 155 * index
            if index:
                draw.line((x - 25, 35, x, 35), fill="#175785")
                draw.polygon([(x, 35), (x - 7, 30), (x - 7, 40)], fill="#175785")
            draw.rectangle((x, 15, x + 130, 55), outline="#155774")
            draw.text((x + 8, 27), text, fill="#102b32")
        if plan:
            case["lettering"] = plan
            for index, row in enumerate(plan["labels"]):
                draw.text((12, 10 + 30 * index), row["before"], fill="#222222")
        image.save(self.raw / "delta.png")
        intake.save(self.raw / "case.json", dict(case, case_id="river-delta"))
        self.ctx = intake.Campaign(self.root)
        self.ctx.sources = intake.snapshot(self.raw)
        self.prior = intake.survey(self.ctx, {})
        starter = intake.load(self.work / "lettering.starter.json")
        lettering.preview_prompts(self.ctx, self.prior, starter)
        return starter

    def prompt(self):
        return (self.work / "edit-prompt-1.md").read_text(encoding="utf-8")

    def lock(self, plan):
        self.ctx.case.pop("lettering", None)
        intake.save(self.work / "lettering.json", plan)
        return lettering.lock(self.ctx, self.prior)["editions"][0]

    def test_single_english_typo_ignores_chinese_prose_and_unrelated_dictionary(self):
        intake.save(self.raw / "terms.json", {"terms": {"Runoff": "径流"}})
        plan = {"labels": [{"id": "label", "before": "Runof", "after": "Runoff"}]}
        self.inspect(plan, title="仅修正拼写，保留英文和图中曲线", output_language="en")
        preview = self.prompt()
        locked = self.lock(plan)
        self.assertEqual(("en", "targeted_typo"), (locked["language"], locked["scenario"]))
        self.assertIsNone(locked["labels"][0]["box"])
        self.assertEqual(self.prompt(), preview)
        self.assertNotIn("径流", preview)
        for part in ("English only", "1. [label]", '"Runof" → "Runoff"', "candidate-1.png"):
            self.assertIn(part, preview)

    def test_chinese_flowchart_pins_all_protected_terms_even_if_the_work_plan_omits_them(self):
        intake.save(self.raw / "capability_scope.json", {"requested_language_mode": "zh"})
        intake.save(self.raw / "terms.json", {
            "confirmed_translations": {"Runoff": "径流", "Evaporation": "蒸发"},
            "mapping": {"Rainfall": "降雨"}, "keep_as_english": ["DIC", "TDS"],
            "entries": [{"do_not_translate": ["EC"]}]})
        self.inspect(flowchart=["Rainfall", "Evaporation", "Runoff (DIC)", "TDS", "EC"])
        self.assertIn("keep_as_english", self.prompt())
        plan = {"labels": [{"id": "water", "before": "Runoff (DIC)"}, {"id": "code", "before": "TDS"}]}
        locked = self.lock(plan)
        self.assertEqual(("zh", "glossary_translate"), (locked["language"], locked["scenario"]))
        self.assertEqual([r["after"] for r in locked["labels"]], ["径流 (DIC)", "TDS"])
        for token in ("DIC", "TDS", "EC"):
            self.assertIn(token, locked["protected_terms"])
            self.assertIn(token, self.prompt())
        self.assertIn("Rainfall → 降雨", self.prompt())
        plan["labels"][0]["after"] = "径流（指数）"
        with self.assertRaisesRegex(ValueError, "protected"):
            self.lock(plan)

    def test_banner_exact_codepoints_and_three_unboxed_fixes(self):
        plan = {"scenario": "formula_fix", "labels": [
            {"id": "carbon", "before": "CO2 flux", "after": "CO₂ flux"},
            {"id": "scale", "before": "10^-3 um", "after": "10⁻³ μm"},
            {"id": "units", "before": "-4 +/- 1 °C <= 3 ug/L", "after": "−4 ± 1 °C ≤ 3 µg/L"}]}
        self.inspect(plan, size=(1780, 250))
        locked = self.lock(plan)
        self.assertEqual([row["lines"] for row in locked["labels"]], [[r["after"]] for r in plan["labels"]])
        for part in ("wide banner", "exact aspect ratio", "1780 × 250", "CO₂", "10⁻³", "U+03BC", "U+00B5",
                     "MINUS SIGN", "PLUS-MINUS SIGN", "U+2264", "°C", "1. [carbon]", "2. [scale]", "3. [units]"):
            self.assertIn(part, self.prompt())

    def test_anchored_mapping_changes_only_the_named_token_and_uses_pixel_coordinates(self):
        plan = {"protected_terms": ["DOMs", "DIC"], "labels": [
            {"id": "estuary", "before": "DOMs (DIC)", "after": "POMs (DIC)",
             "box_1000": [100, 50, 360, 160], "allow_changes": {"DOMs": "POMs"}},
            {"id": "upland", "before": "DOMs", "after": "DOMs", "box": [500, 25, 600, 80]}]}
        self.inspect(plan, size=(900, 500))
        preview = self.prompt()
        edit, retain = self.lock(plan)["labels"]
        self.assertEqual(preview, self.prompt())
        self.assertIn("wide banner", preview)
        self.assertIn('except explicitly targeted [estuary] at [90, 25, 324, 80] for "DOMs"', preview)
        self.assertIn('every other occurrence of "DOMs (DIC)" pixel-identical', preview)
        self.assertIn('[upland] "DOMs" → RETAIN', preview)
        self.assertEqual(edit["scoped_overrides"], ["DOMs"])
        self.assertEqual(edit["atoms"], ["DIC"])
        self.assertEqual(retain["atoms"], ["DOMs"])
        self.assertNotIn("scoped_overrides", retain)
        plan["labels"][0]["after"] = "POMs (DOC)"
        with self.assertRaisesRegex(ValueError, "DIC"):
            self.lock(plan)

    def test_protected_term_exception_requires_a_box_and_matching_authorization(self):
        self.inspect()
        row = {"id": "gauge", "before": "DOMs", "after": "POMs"}
        for permission in ({"override_protected": True}, {"allow_changes": {"DOMs": "POMs"}},
                           {"box": [0, 0, 100, 50], "allow_changes": {"D": "P"}},
                           {"box": [0, 0, 100, 50], "allow_changes": {"DOMs": "POM"}},
                           {"box": [0, 0, 100, 50], "allow_changes": {"DOMs": ""}},
                           {"box": [0, 0, 100, 50], "override_protected": "true"},
                           {"box": [0, 0, 100, 50], "scoped_overrides": ["DOMs"]}):
            with self.subTest(permission=permission), self.assertRaisesRegex(ValueError, "protected"):
                self.lock({"protected_terms": ["DOMs"], "labels": [dict(row, **permission)]})

    def test_draft_for_incomplete_banner_uses_the_same_aspect_cutoff(self):
        self.inspect(size=(900, 500))
        lettering.preview_prompts(self.ctx, self.prior, {"labels": []})
        self.assertIn("DRAFT", self.prompt())
        self.assertIn("wide banner", self.prompt())

    def test_isotope_override_preserves_adjacent_measurements_and_excludes_absent_identifiers(self):
        self.inspect()
        row = {"id": "well", "before": "δ¹⁸O at 12 m", "after": "δ²H at 12 m",
               "box": [10, 10, 230, 55], "override_protected": True}
        plan = {"protected_terms": ["δ¹⁸O", "TDS"], "labels": [
            row, {"id": "salt", "before": "TDS", "not_in_figure": True}]}
        self.assertEqual(self.lock(plan)["labels"][0]["scoped_overrides"], ["δ¹⁸O"])
        self.assertNotIn("TDS", self.prompt())
        row["after"] = "δ²H at 10 m"
        with self.assertRaisesRegex(ValueError, "number or unit"):
            self.lock(plan)

    def test_roadmap_wrap_is_lossless_even_with_room_and_deletion_restores_texture(self):
        title = "Tracing CO₂ at 2 × 10⁻³ mg/L across tidal marshes"
        plan = {"labels": [
            {"id": "title", "before": "Marsh monitoring", "after": title, "box": [10, 10, 800, 80]},
            {"id": "limit", "before": "Threshold 1 mg/L", "after": ""}]}
        self.inspect(plan)
        first, erase = self.lock(plan)["labels"]
        self.assertEqual(len(first["lines"]), 2)
        self.assertEqual(first["joiner"].join(first["lines"]), title)
        self.assertTrue(any("2 × 10⁻³ mg/L" in line for line in first["lines"]))
        self.assertEqual(erase["lines"], [])
        for part in ("two balanced lines", "Line 1", "Line 2", "→ DELETE", "zero ghost strokes"):
            self.assertIn(part, self.prompt())
        for broken in ("Tidal CO\n₂ transport", "Comparing H₂\nO sources", "Rate 10⁻³\nmg/L during floods"):
            with self.assertRaisesRegex(ValueError, "line break"):
                lettering.split_lines(broken, None, 16, [])

    def test_bilingual_order_applies_to_glossary_and_protected_identifiers_stay_single(self):
        intake.save(self.raw / "capability_scope.json", {"bilingual_order": ["zh", "en"]})
        intake.save(self.raw / "terms.json", {"terms": {"Runoff": "径流"}, "protected_terms": ["DIC"]})
        self.inspect(flowchart=["Runoff", "DIC"])
        locked = self.lock({"labels": [{"id": "run", "before": "Runoff"}, {"id": "code", "before": "DIC"}]})
        self.assertEqual([r["lines"] for r in locked["labels"]], [["径流", "Runoff"], ["DIC"]])
        self.assertIn("zh → en", self.prompt())
        reversed_pair = self.lock({"labels": [{"id": "run", "before": "Runoff", "after": "Runoff\n径流"}]})
        self.assertEqual(reversed_pair["labels"][0]["after"], "径流\nRunoff")


if __name__ == "__main__":
    unittest.main()
