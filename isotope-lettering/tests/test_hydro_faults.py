"""One synthetic catchment, with one injected fault per trial and no external fonts or OCR."""

import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFont
except ImportError:
    Image = None

if __package__:
    from . import test_water_labels as stages
else:
    import test_water_labels as stages


SIZE = (840, 400)
INK = (21, 77, 110)
BOXES = {
    "inlet": (24, 20, 165, 74), "outlet": (206, 20, 347, 74), "dic": (388, 20, 481, 74),
    "gas": (532, 20, 630, 74), "scale": (661, 20, 822, 74),
    "flow-a": (82, 120, 204, 160), "flow-b": (344, 120, 466, 160),
    "threshold": (95, 240, 295, 300),
}
SOURCE = {"inlet": "DOMs", "outlet": "DOMs", "dic": "DIC", "gas": "CO_2", "scale": "10^-3 ‰",
          "flow-a": "Runoff", "flow-b": "Runoff", "threshold": "Threshold < 12"}
PRINTED = {"inlet": "POMs", "outlet": "DOMs", "dic": "DIC", "gas": "CO₂", "scale": "10⁻³ ‰",
           "flow-a": "径流", "flow-b": "径流", "threshold": ""}


def plan():
    labels = [dict(id=key, box=list(box), before=SOURCE[key], after=PRINTED[key]) for key, box in BOXES.items()]
    labels[0]["override_protected"] = True
    for row in labels:
        if row["id"] in ("gas", "scale"):
            row["allow_changes"] = {row["before"]: row["after"]}
    labels.append({"id": "absent", "before": "Baseflow", "not_in_figure": True})
    return {"source": "catchment.png", "product": "estuary.png", "language": "zh",
            "scenario": "glossary_translate", "protected_terms": ["DOMs", "DIC"],
            "glossary": {"Runoff": "径流", "Baseflow": "基流"}, "labels": labels}


def runoff(pen, x, y):
    """Draw the two characters from strokes, so the fixture needs no installed CJK face."""
    for path in [
        [(6, 1), (0, 7)], [(7, 8), (0, 16)], [(4, 13), (4, 24)],
        [(10, 3), (20, 3), (15, 8), (8, 12)], [(15, 8), (23, 12)],
        [(9, 15), (22, 15)], [(15, 15), (15, 23)], [(7, 23), (24, 23)],
        [(31, 2), (35, 5)], [(30, 9), (34, 12)], [(30, 23), (35, 16)],
        [(43, 0), (46, 3)], [(37, 5), (54, 5)], [(44, 5), (39, 11), (51, 10)],
        [(49, 7), (54, 13)], [(40, 14), (39, 20), (36, 24)], [(45, 14), (45, 23)],
        [(50, 14), (50, 23), (55, 23), (55, 20)],
    ]:
        pen.line([(x + a, y + b) for a, b in path], fill=INK, width=2)


def catchment(words, *, arrow_shift=0, extra_node=False, cut_line=False, ghost=False):
    """Render original, clean control or fault from the same geometry and paint order."""
    image = Image.new("RGB", SIZE, "white")
    pen = ImageDraw.Draw(image)
    for x in (72, 334):
        pen.rectangle((x, 109, x + 142, 171), outline=INK, width=3)
    pen.line((214, 140, 334, 140), fill=INK, width=3)
    pen.polygon([(333, 140), (320, 132), (320, 148)], fill=INK)
    # The lower panel has ample fixed structure. A displaced callout barely changes Pearson r.
    for i, h in enumerate((82, 56, 103, 75, 129, 84, 140, 109, 93, 68, 117, 78, 120)):
        x = 357 + i * 34
        pen.rectangle((x, 364 - h, x + 23, 364), fill="#7babc2")
    pen.line([(30, 207), (30, 365), (817, 365)], width=3, fill=INK)
    pen.line([(30, 315), (72, 286), (312, 286), (410, 209), (545, 275), (790, 225)],
             width=3, fill="#235897")
    y = 148 + arrow_shift
    pen.line((606, y, 717, y), width=3, fill=INK)
    pen.polygon([(720, y), (702, y - 7), (702, y + 7)], fill=INK)
    if cut_line:
        image.paste("white", BOXES["threshold"])

    def draw(x, y, text, points=22, color=INK):
        pen.text((x, y), text, font=ImageFont.load_default(size=points), fill=color)

    for key, text in words.items():
        x, y, _, _ = BOXES[key]
        x, y = x + 9, y + 7
        if text == "径流":
            runoff(pen, x + 22, y)
        elif text == "CO₂":
            draw(x, y, "CO", 26)
            draw(x + 39, y + 17, "2", 15)
        elif key == "scale":
            if text.startswith("10⁻") or text.startswith("10³"):
                draw(x, y, "10", 26)
                draw(x + 30, y - 3, "-3" if "⁻" in text else "3", 16)
            else:
                draw(x, y, text.split()[0], 24)
            pen.line((x + 80, y + 23, x + 94, y + 6), width=2, fill=INK)
            for a, b in ((79, 5), (89, 16), (99, 16)):
                pen.ellipse((x + a, y + b, x + a + 7, y + b + 7), width=2, outline=INK)
        elif text:
            draw(x, y, text, 34 if key in ("inlet", "outlet", "dic") else 22)
    if extra_node:
        draw(542, 100, "Baseflow")
    if ghost:
        draw(104, 247, SOURCE["threshold"], color=(214, 214, 214))
    return image


def jitter(image, shift=1, amplitude=16):
    """Move the canvas and perturb each RGB channel outside all locked boxes."""
    moved = Image.new("RGB", SIZE, "white")
    moved.paste(image, (shift, shift))
    samples = random.Random(173).randbytes(image.width * image.height * 3)
    noise = Image.frombytes("RGB", SIZE, samples).point(lambda v: v % (2 * amplitude + 1))
    noisy = ImageChops.add(moved, noise, offset=-amplitude)
    for box in BOXES.values():
        noisy.paste(image.crop(box), box)
    return noisy


@unittest.skipUnless(Image, "Synthetic raster proofs need Pillow")
class CatchmentFaults(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.raw = self.root / "input"
        self.work = self.root / "app/work"
        self.out = self.root / "app/output"
        stages.prepare(self.root, plan(), source=None, task="按术语表翻译径流图，保留指定的英文缩写。")
        self.work.mkdir(parents=True)
        catchment(SOURCE).save(self.raw / "catchment.png")
        sys.path.insert(0, str(stages.SCRIPTS))
        self.addCleanup(sys.path.remove, str(stages.SCRIPTS))

    def advance(self, *numbers):
        for number in numbers:
            proc = stages.command(self.root, number)
            self.assertEqual(proc.returncode, 0, (number, proc.stdout, proc.stderr))
            self.assertTrue(stages.state(self.root, number)["passed"], proc.stdout)

    def prepare_proof(self, image):
        image.save(self.work / "candidate-1.png")
        self.advance(1, 2, 3)
        return stages.read_json(self.work / "readback_template.json")

    def review(self, image, readings=PRINTED):
        # Observations are fixture transcriptions, never read from the plan or the receipt.
        template = self.prepare_proof(image)
        if readings is not None:
            for row in template["checks"]:
                seen = readings[row["id"]]
                if "erased" in row:
                    row["erased"] = seen == ""
                else:
                    row["observed_text"] = seen
            stages.write_json(self.work / "labels_check.json", template)
        self.advance(4, 5)
        result = stages.read_json(self.out / "result.json")
        receipt = stages.read_json(self.out / "labels_check.json")
        self.assertEqual(receipt["blocking_defects"], result["blocking_defects"])
        self.assertTrue(result["all_present"] and result["contract_valid"])
        self.assertEqual(stages.digest(self.out / "estuary.png"), stages.digest(self.work / "candidate-1.png"))
        return result

    def assert_review(self, result):
        self.assertEqual(result["status"], "needs_review")
        self.assertTrue(result["uncertainty"])
        self.assertFalse(result["visual_verified"])

    def assert_blocked(self, result, code, key=None):
        self.assert_review(result)
        self.assertFalse(result["all_verified"])
        self.assertIn((code, key), [(d["code"], d.get("id")) for d in result["blocking_defects"]])
        if key:
            check = next(row for row in result["checks"] if row["id"] == key)
            self.assertIn(code, [d["code"] for d in check["pixel_defects"]])
            for field in ("verified", "visual_verified", "pixel_audit_passed"):
                self.assertFalse(check[field])

    def test_wrong_occurrence(self):
        wrong = dict(PRINTED, inlet="DOMs", outlet="POMs")
        result = self.review(catchment(wrong), wrong)
        self.assert_blocked(result, "NO_VISIBLE_EDIT", "inlet")
        self.assert_blocked(result, "EXTERIOR_DRIFT")

    def test_missed_second_flowchart_node(self):
        wrong = {**PRINTED, "flow-b": "Runoff"}
        self.assert_blocked(self.review(catchment(wrong), wrong), "NO_VISIBLE_EDIT", "flow-b")

    def test_absent_glossary_label_hallucinated(self):
        self.assert_blocked(self.review(catchment(PRINTED, extra_node=True)), "EXTERIOR_DRIFT")

    def test_protected_node_repainted_despite_matching_text(self):
        image = catchment(PRINTED)
        box = BOXES["dic"]
        image.paste(image.crop(box).point(lambda v: min(255, v + 7)), box)
        self.assert_blocked(self.review(image), "RETAINED_LABEL_MUTATED", "dic")

    def test_formula_losses_fail_exact_readback(self):
        for key, text in (("scale", "10³ ‰"), ("scale", "10-3 ‰"), ("gas", "CO2")):
            with self.subTest(observed=text):
                wrong = {**PRINTED, key: text}
                result = self.review(catchment(wrong), wrong)
                self.assert_review(result)
                self.assertEqual(result["blocking_defects"], [])
                self.assertEqual(result["readback_status"], "mismatch")
                self.assertEqual(next(row["reason"] for row in result["checks"] if row["id"] == key),
                                 "LABEL_READBACK_MISMATCH")

    def test_missing_observations_never_verify_formula_glyphs(self):
        result = self.review(catchment(dict(PRINTED, gas="CO2")), None)
        self.assert_review(result)
        self.assertIn(result["readback_status"], ("text_only", "tesseract"))
        self.assertIn("SEMANTIC_PIXEL_REVIEW", {w.get("code") for w in result["warnings"]})
        self.assertTrue(all(not row["visual_verified"] for row in result["checks"]))

    def test_residual_threshold_ink_overrules_positive_erasure_reading(self):
        result = self.review(catchment(PRINTED, ghost=True))
        self.assert_blocked(result, "RESIDUAL_ERASE_INK", "threshold")

    def test_solid_patch_cuts_hydrograph_line(self):
        result = self.review(catchment(PRINTED, cut_line=True))
        self.assert_blocked(result, "ERASE_CUT_LINE", "threshold")

    def test_negative_erasure_reading_overrules_clean_pixels(self):
        result = self.review(catchment(PRINTED), dict(PRINTED, threshold="Threshold < 12"))
        self.assert_review(result)
        self.assertEqual(result["blocking_defects"], [])
        check = next(row for row in result["checks"] if row["id"] == "threshold")
        self.assertEqual(check["action"], "delete")
        self.assertFalse(check["erased"])
        self.assertEqual(check["reason"], "LABEL_READBACK_MISMATCH")

    def test_shifted_callout_despite_high_correlation(self):
        result = self.review(catchment(PRINTED, arrow_shift=6))
        self.assertGreater(result["pixel_audit"]["grid_corr"], 0.99)
        self.assert_blocked(result, "EXTERIOR_DRIFT")

    def assert_clean(self, result):
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["blocking_defects"], [])
        self.assertTrue(result["all_verified"] and result["visual_verified"])
        self.assertFalse(result["pixel_audit"]["composite"]["applied"])
        self.assertEqual({row["action"] for row in result["checks"]}, {"edit", "retain", "delete"})

    def test_full_canvas_jitter_and_compression_noise(self):
        for shift, amplitude in ((1, 16), (-2, 18)):
            with self.subTest(shift=shift, amplitude=amplitude):
                result = self.review(jitter(catchment(PRINTED), shift, amplitude))
                self.assertGreater(result["pixel_audit"]["outside_changed_pixels"], 100000)
                self.assert_clean(result)

    def test_exterior_components_count_pixels_before_grouping(self):
        from place_type import _audit
        base = catchment(SOURCE)
        labels = [row for row in plan()["labels"] if row.get("box")]

        def defects(strict):
            return _audit(base, image, labels, mode="supplied-png", strict_exterior=strict)["pixel_defects"]

        image = catchment(PRINTED)
        # In strict mode the sixteenth pixel only touches the others diagonally.
        image.paste((242, 255, 255), (450, 91, 455, 94))
        self.assertEqual(defects(True), [])
        image.putpixel((455, 94), (242, 255, 255))
        self.assertEqual(defects(True)[0]["changed_pixels"], 16)
        self.assertEqual(defects(False), [])
        # Two short strokes with a one-pixel gap group together. Dilation adds no evidence.
        for x in (508, 512):
            image.paste((209, 255, 255), (x, 91, x + 3, 95))
        image.putpixel((514, 94), (210, 255, 255))
        self.assertEqual(defects(False), [])
        image.putpixel((514, 94), (209, 255, 255))
        self.assertEqual(defects(False)[0]["changed_pixels"], 24)

    def test_banner_aspect_drift_warns_below_the_hard_limit(self):
        self.prepare_proof(catchment(PRINTED).resize((865, SIZE[1])))
        audit = stages.state(self.root, 3)["payload"]["drafts"][0]["audit"]
        self.assertAlmostEqual(audit["aspect_drift"], 25 / SIZE[0])
        self.assertIn("WIDE_BANNER_ASPECT_DRIFT", {w.get("code") for w in audit["warnings"]})

    def test_clean_control_scoped_exception_and_blind_template(self):
        self.assert_clean(self.review(catchment(PRINTED)))
        edition = stages.state(self.root, 2)["payload"]["editions"][0]
        self.assertIn("DOMs", edition["labels"][0]["scoped_overrides"])
        self.assertFalse(edition["labels"][1].get("scoped_overrides"))
        prompt = (self.work / "edit-prompt-1.md").read_text(encoding="utf-8")
        self.assertIn("except explicitly targeted [inlet] at " + str(list(BOXES["inlet"])), prompt)
        self.assertIn('every other occurrence of "DOMs" pixel-identical', prompt)
        self.assertNotIn("Baseflow", prompt)
        self.assertNotIn("基流", prompt)
        checks = stages.read_json(self.work / "readback_template.json")["checks"]
        self.assertEqual([row["id"] for row in checks], list(BOXES))
        for index, row in enumerate(checks, 1):
            key = row["id"]
            answer = "erased" if key == "threshold" else "observed_text"
            action = "delete" if key == "threshold" else "retain" if key in ("outlet", "dic") else "edit"
            self.assertEqual(row, {"product": "estuary.png", "id": key, "action": action,
                                   "source": "vlm", "engine": "host-vision-review", answer: None,
                                   "preview_sha256": stages.digest(self.work / "proof-1.png"),
                                   "zoom_sha256": stages.digest(self.work / f"zoom-1-{index}.png")})
            a, b, c, d = BOXES[key]
            with Image.open(self.work / f"zoom-1-{index}.png") as zoom:
                self.assertEqual(zoom.size, (3 * (c - a), 3 * (d - b)))
            with Image.open(self.work / f"pair-1-{index}.png") as pair:
                self.assertEqual(pair.size, (3 * (c - a + 24), 6 * (d - b + 24)))
        for side in ("left", "right"):
            with Image.open(self.work / f"margin-1-{side}.png") as strip:
                self.assertEqual(strip.size, (3 * (SIZE[0] // 10), 6 * SIZE[1]))

    def test_template_covers_both_editions_with_repeated_ids(self):
        spec = {"editions": [plan(), dict(plan(), product="second.png")]}
        case = stages.read_json(self.raw / "case.json")
        stages.write_json(self.raw / "case.json", dict(case, lettering=spec))
        catchment(PRINTED).save(self.work / "candidate-2.png")
        rows = self.prepare_proof(catchment(PRINTED))["checks"]
        self.assertEqual([(r["product"], r["id"]) for r in rows],
                         [(p, k) for p in ("estuary.png", "second.png") for k in BOXES])

    def test_clean_plate_samples_colored_ink_and_respects_explicit_color(self):
        import patch_pixels
        from survey_art import Campaign
        self.advance(1, 2)
        ctx = Campaign(self.root)
        ctx.sources = stages.snapshot(self.raw)
        edition = stages.state(self.root, 2)["payload"]["editions"][0]
        label = edition["labels"][0]
        edition["labels"] = [label]
        Image.new("RGB", SIZE, "white").save(self.work / "clean.png")
        # Use Pillow's embedded face exclusively. No font file or host lookup is needed.
        with patch.object(patch_pixels, "_font_options", return_value=[(None, False, set(), None)]):
            for options, expected in (({}, INK), ({"color": "#781932"}, (120, 25, 50)),
                                      ({"font_color": "#486122"}, (72, 97, 34))):
                with self.subTest(options=options):
                    edition["labels"] = [dict(label, **options)]
                    patch_pixels.typeset_clean(ctx, 1, edition, SIZE, "clean.png")
                    with Image.open(self.work / "candidate-1.png") as frame:
                        tile = frame.convert("RGB").crop(BOXES["inlet"])
                    self.assertIn(expected, {rgb for _, rgb in tile.getcolors(tile.width * tile.height)})


if __name__ == "__main__":
    unittest.main()
