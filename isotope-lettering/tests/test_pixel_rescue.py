import sys; sys.dont_write_bytecode = True
"""Local synthetic registration targets and original, minimal cmap fixtures."""

from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

try:
    from PIL import Image, ImageChops, ImageDraw, ImageFont
except ImportError:
    Image = None

try:
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen
    from fontTools.ttLib import TTCollection
except ImportError:
    FontBuilder = None

if __package__:
    from . import test_water_labels as stages
else:
    import test_water_labels as stages


def synthetic_face(name, characters):
    """Make a tiny typeface with known coverage and a visible mark per encoded glyph."""
    cmap = {ord(char): f"uni{ord(char):04X}" for char in characters}
    order = [".notdef", *cmap.values()]
    font = FontBuilder(1000, isTTF=True)
    font.setupGlyphOrder(order)
    font.setupCharacterMap(cmap)
    glyphs = {}
    for n, glyph in enumerate(order):
        pen = TTGlyphPen(None)
        if n and glyph != "uni0020":
            pen.moveTo((50, 0))
            pen.lineTo((50, 710))
            pen.lineTo((380 + n, 710))
            pen.lineTo((380 + n, 0))
            pen.closePath()
        glyphs[glyph] = pen.glyph()
    font.setupGlyf(glyphs)
    font.setupHorizontalMetrics({glyph: (620, 50) for glyph in order})
    font.setupHorizontalHeader(ascent=850, descent=-150)
    font.setupNameTable({"familyName": name, "styleName": "Regular"})
    font.setupOS2(sTypoAscender=850, sTypoDescender=-150, usWinAscent=850, usWinDescent=150)
    font.setupPost()
    return font.font


@unittest.skipUnless(Image, "Pillow unavailable")
class RegisteredProof(unittest.TestCase):
    def setUp(self):
        directory = Path(tempfile.gettempdir()) / f"iso_res_{secrets.token_hex(6)}"
        directory.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, directory, True)
        self.root = directory
        self.work = self.root / "app/work"
        self.raw = self.root / "input"
        sys.path.insert(0, str(stages.SCRIPTS))
        self.addCleanup(sys.path.remove, str(stages.SCRIPTS))

    def run_cli(self, *options):
        result = subprocess.run([sys.executable, "-B", str(stages.SCRIPTS / "survey_art.py"),
                                 "--sandbox", str(self.root), *options], cwd=self.root,
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))

    def test_unboxed_native_edit_undoes_shift_and_matches_each_local_tone(self):
        plan = {"source": "river.png", "product": "fixed.png", "language": "en", "labels": [
            {"id": "gauge", "before": "Rainfal", "after": "Rainfall"}]}
        stages.prepare(self.root, plan, source=None)
        self.work.mkdir(parents=True)
        original = Image.new("RGB", (520, 212), (230, 225, 210))
        pen = ImageDraw.Draw(original)
        pen.line([(17, 130), (120, 187), (312, 90), (476, 179)], fill=(35, 122, 138), width=4)
        pen.rectangle((82, 81, 174, 120), outline=(70, 70, 70), width=3)
        original.save(self.raw / "river.png")
        edited = original.copy()
        for side, delta in enumerate(((8, -4, 7), (-6, 5, -2))):
            box = (side * 260, 0, (side + 1) * 260, 212)
            tile = original.crop(box).point([v + d for d in delta for v in range(256)])
            edited.paste(tile, box)
            x = side * 260 + 105
            edited.paste((10, 10, 10), (x, 29, x + 11, 43))
        ImageChops.offset(edited, 3, -2).save(self.work / "edited.png")
        self.run_cli("--build", "--composite")
        draft = stages.state(self.root, 3)["payload"]["drafts"][0]
        composite = draft["audit"]["composite"]
        self.assertEqual(composite["candidate_file"], "edited.png")
        reg = composite["registration"]
        self.assertEqual((reg["dx"], reg["dy"]), (-3, 2))
        self.assertLess(reg["mae_after"], reg["mae_before"])
        self.assertCountEqual(composite["tone_offsets_rgb"], [[-8, 4, -7], [6, -5, 2]])
        with Image.open(self.root / "app/output/fixed.png") as product:
            corrected = product.convert("RGB")
        for x in (105, 365):
            self.assertNotEqual(corrected.getpixel((x, 29)), original.getpixel((x, 29)))
            corrected.paste(original.crop((x, 29, x + 11, 43)), (x, 29))
        self.assertEqual(corrected.tobytes(), original.tobytes())

    def test_direct_edit_default_keeps_canvas_and_requires_an_independent_reading(self):
        plan = {"source": "river.png", "product": "fixed.png", "language": "en", "labels": [
            {"id": "gauge", "before": "Rainfal", "after": "Rainfall"}]}
        stages.prepare(self.root, plan, source=None)
        self.work.mkdir(parents=True)
        original = Image.new("RGB", (480, 200), "white")
        pen = ImageDraw.Draw(original)
        pen.line([(20, 140), (160, 170), (320, 95), (450, 150)], fill=(35, 122, 138), width=4)
        pen.text((24, 24), "Rainfal", fill="black")
        original.save(self.raw / "river.png")
        edited = Image.new("RGB", (480, 200), (253, 253, 253))
        pen = ImageDraw.Draw(edited)
        pen.line([(20, 140), (160, 170), (320, 95), (450, 150)], fill=(35, 122, 138), width=4)
        pen.text((24, 24), "Rainfall", fill="black")
        edited.save(self.work / "candidate-1.png")
        self.run_cli("--build")
        result = stages.read_json(self.root / "app/output/result.json")
        self.assertEqual(result["status"], "needs_review")
        self.assertTrue(result["contract_valid"])
        self.assertTrue(result["all_present"])
        self.assertTrue(result["all_verified"])
        self.assertFalse(result["visual_verified"])
        self.assertIn(result["readback_status"], ("text_only", "tesseract"))
        self.assertIn("SEMANTIC_PIXEL_REVIEW", [w.get("code") for w in result["warnings"]])
        self.assertFalse(result["pixel_audit"]["composite"]["applied"])
        self.assertEqual(result["pixel_audit"]["composite"]["reason"], "direct_edit_default")
        self.assertEqual(set(stages.snapshot(self.root / "app/output")), {"fixed.png", "labels_check.json", "result.json"})
        with Image.open(self.root / "app/output/fixed.png") as product:
            self.assertEqual(product.convert("RGB").tobytes(), edited.tobytes())
        checks = stages.read_json(self.work / "readback_template.json")["checks"]
        checks[0]["observed_text"] = "Rainfall"
        stages.provide(self.root, checks)
        self.run_cli("--build")
        verified = stages.read_json(self.root / "app/output/result.json")
        self.assertTrue(verified["visual_verified"])
        self.assertEqual(verified["status"], "completed")

    def test_identical_canvas_skips_search_and_clipped_exposure_leaves_no_patch(self):
        from patch_pixels import feather_changes
        original = Image.new("RGB", (126, 78), (249, 251, 248))
        with patch("place_type.register_translation", side_effect=AssertionError("No edits to align")):
            proof, info = feather_changes(original, original.copy(), "targeted_typo")
        self.assertEqual(proof.tobytes(), original.tobytes())
        self.assertEqual(info["changed_pixels"], 0)
        edited = Image.new("RGB", original.size, "white")
        edited.paste("black", (37, 31, 49, 51))
        proof, info = feather_changes(original, edited, "targeted_typo")
        self.assertEqual(info["tone_offsets_rgb"], [[-6, -4, -7]])
        self.assertEqual(proof.getpixel((40, 35)), (0, 0, 0))
        proof.paste(original.crop((37, 31, 49, 51)), (37, 31))
        self.assertEqual(proof.tobytes(), original.tobytes())

    @unittest.skipUnless(FontBuilder, "Synthetic font collections require fontTools")
    def test_grid_then_clean_uses_sc_cmap_and_exact_mask_after_plate_drift(self):
        value = "河流 CO₂ 10⁻³ μ µ Δ ± ≤"
        box, erase = (15, 15, 470, 75), (18, 91, 180, 125)
        plan = {"source": "water.png", "product": "figure.png", "language": "zh", "labels": [
            {"id": "units", "before": value + "?", "after": value, "box": box, "size": 24},
            {"id": "cutoff", "before": "旧阈值", "after": "", "box": erase}]}
        stages.prepare(self.root, plan, source=None)
        # Original fixtures named like the deployed fonts, with intentionally disjoint glyph coverage.
        collection = TTCollection()
        collection.fonts = [synthetic_face("Test JP", "A"), synthetic_face("Test KR", "B"),
                            synthetic_face("Test SC", "河流 CO10")]
        collection.save(self.raw / "NotoSansCJK-Regular.ttc")
        (self.raw / "fonts").mkdir()
        synthetic_face("Test Symbols", "₂⁻³μµΔ±≤").save(self.raw / "fonts/DejaVuSans.ttf")
        original = Image.new("RGBA", (520, 218), (196, 205, 210, 175))
        original.paste("black", erase)
        ImageDraw.Draw(original).line((15, 172, 328, 141, 501, 197), fill="navy", width=4)
        original.save(self.raw / "water.png")
        self.run_cli("--inspect", "--grid", "--step", "50")
        with Image.open(self.work / "grid-1.png") as grid:
            self.assertEqual(grid.size, original.size)
            self.assertNotEqual(grid.getpixel((250, 120)), original.getpixel((250, 120)))
        plate = Image.new("RGBA", original.size, (245, 250, 249, 255))
        plate.save(self.work / "clean.png")
        self.run_cli("--build", "--clean", "clean.png")
        audit = stages.read_json(self.root / "app/output/result.json")["pixel_audit"]
        self.assertEqual(audit["outside_changed_pixels"], 0)
        self.assertEqual(audit["clean_plate"]["outside_changed_pixels"], 0)
        lettering = audit["clean_plate"]["typeset"][0]
        self.assertEqual((lettering["family"], lettering["font_index"]), ("Test SC", 2))
        self.assertEqual(set(lettering["faces"][1]["glyphs"]), set("₂⁻³μµΔ±≤"))
        with Image.open(self.root / "app/output/figure.png") as product:
            copy = product.convert("RGBA")
        self.assertNotEqual(copy.crop(box).tobytes(), plate.crop(box).tobytes())
        self.assertEqual(copy.crop(erase).tobytes(), plate.crop(erase).tobytes())
        for region in (box, erase):
            copy.paste(original.crop(region), region)
        self.assertEqual(copy.tobytes(), original.tobytes())

        import patch_pixels
        from types import SimpleNamespace
        ctx = SimpleNamespace(raw=self.raw, sources=stages.snapshot(self.raw), source=lambda f: self.raw / f)
        for index, glyph in enumerate("AB"):
            label = {"id": "override", "size": 18, "lines": [glyph], "font_index": index}
            fonts, _, _, _ = patch_pixels._fit_font(ctx, label, (60, 30), {}, None)
            self.assertEqual(fonts[0].index, index)
        with patch.object(patch_pixels, "TTFont", None):
            primary = ImageFont.truetype(str(self.raw / "NotoSansCJK-Regular.ttc"), 20, index=2)
            self.assertEqual(patch_pixels._supported(primary, set("河CO₂⁻³")), set("河CO"))


if __name__ == "__main__":
    unittest.main()
