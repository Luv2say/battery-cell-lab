"""Academic paper figures, native labels and source-deck edge cases."""

from copy import deepcopy
from io import BytesIO
import sys
import unittest

from PIL import Image
from pptx.util import Inches, Pt

if __package__:
    from . import test_tideway as tide
    from .pdf_fixture import simulated_office, synthetic_export
else:
    import test_tideway as tide
    from pdf_fixture import simulated_office, synthetic_export

sys.path.insert(0, str(tide.SCRIPTS))
try:
    from lift_art import bitmap, embedded_bytes, validate_plan, validate_table
    from mount_content import clear_unused_placeholders, font_budget, TextFitError
finally:
    sys.path.pop(0)


class AcademicInputs(unittest.TestCase):
    def test_synthetic_export_multiline_labels_blank_cells_long_doi_and_rasters(self):
        subtitle = "L. Chen\nEstuary Laboratory · 2026"
        doi = "10.5678/" + "estuaries2026" * 10
        data = {"head": ["", "Depth\n(m)", "DO\n(mg/L)"],
                "body": [["007", "2.50", ""], ["019\nEbb", "", "4.25"]]}
        pages = [{"title": "Monitoring at ebb tide", "subtitle": subtitle},
                 {"table": data},
                 {"title": doi, "exhibits": [{"picture": "a"}, {"picture": "b"}]}]
        art = [{"id": "a", "source": "basin.bmp"}, {"id": "b", "source": "channel.tiff"}]
        with tide.hydrology_sandbox() as root:
            tide.rig(root, {"template": "design.pptx", "render": "required", "pages": pages, "art": art},
                     required={"required_files": ["fit.pdf", "fit.pptx"]})
            with Image.open(BytesIO(tide.reach_png())) as image:
                image.save(root / "input/basin.bmp")
                image.transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(root / "input/channel.tiff")
            before = tide.snapshot(root / "input")
            with simulated_office(synthetic_export):
                result = tide.through(root, 4)[-1]
            self.assertEqual(before, tide.snapshot(root / "input"))
            self.assertEqual(result["render_mode"], "libreoffice")
            self.assertTrue(result["all_present"] and result["contract_valid"])
            self.assertEqual(result["autofit_count"], 0)
            warnings = "\n".join(result["warnings"])
            for token in ("BMP", "TIFF", "character-level"):
                self.assertIn(token, warnings)
            self.assertTrue(all(not row["ink"]["issues"] for row in result["render_checks"]))
            deck = tide.Presentation(root / "app/output/fit.pptx")
            self.assertEqual(next(s.text for s in deck.slides[0].shapes if s.name == "Subtitle"), subtitle)
            self.assertEqual(next(s.text for s in deck.slides[1].shapes if s.name == "Heading"),
                             "Depth (m) · DO (mg/L)")
            table = next(s.table for s in deck.slides[1].shapes if s.has_table)
            self.assertEqual([[c.text for c in r.cells] for r in table.rows], [data["head"], *data["body"]])
            self.assertEqual(next(s.text for s in deck.slides[2].shapes if s.name == "Heading"), doi)
            self.assertEqual([s.image.ext for s in deck.slides[2].shapes if s.name == "Evidence"], ["png", "png"])
            with tide.pymupdf.open(root / "app/output/fit.pdf") as book:
                self.assertIn(doi, "".join(book[2].get_text().split()))

    def test_synthetic_export_mirrored_rotated_picture_and_zero_row_source_table(self):
        with tide.hydrology_sandbox() as root:
            tide.rig(root, {"template": "design.pptx", "source": "source.pptx", "render": "required"},
                     required={"required_files": ["fit.pdf", "fit.pptx"]})
            source = tide.Presentation()
            page = source.slides.add_slide(source.slide_layouts[5])
            page.shapes.title.text = "Sampling transect"
            pic = page.shapes.add_picture(BytesIO(tide.reach_png()), Inches(1), Inches(2), Inches(6))
            pic.rotation = 33
            pic.element.find("./{*}spPr/{*}xfrm").set("flipH", "true")
            table = page.shapes.add_table(1, 1, *map(Inches, (0, 6, 3, 1))).table
            table._tbl.remove(table.rows[0]._tr)
            source.save(root / "input/source.pptx")
            with simulated_office(synthetic_export):
                result = tide.through(root, 4)[-1]
            self.assertEqual((result["render_mode"], result["autofit_count"]), ("libreoffice", 0))
            warnings = "\n".join(result["warnings"])
            for text in ("flipH=True", "33°", "zero rows"):
                self.assertIn(text, warnings)
            built = tide.Presentation(root / "app/output/fit.pptx")
            picture, = [s for s in built.slides[0].shapes if s.name == "Source-1-picture"]
            self.assertFalse(any(s.has_table for s in built.slides[0].shapes))
            self.assertEqual(picture.rotation, 0)
            with Image.open(BytesIO(tide.reach_png())) as original, Image.open(BytesIO(picture.image.blob)) as actual:
                expected = original.convert("RGBA").transpose(Image.Transpose.FLIP_LEFT_RIGHT).rotate(
                    -33, Image.Resampling.BICUBIC, expand=True)
                self.assertEqual(actual.size, expected.size)
                self.assertEqual(actual.tobytes(), expected.tobytes())

    def test_remove_prepopulated_footer_and_date_fields_but_keep_bound_labels(self):
        deck = tide.Presentation()
        layout = deck.slide_layouts[0]
        slide = deck.slides.add_slide(layout)
        for slot, name in zip(slide.placeholders, ("Heading", "Subtitle")):
            slot.name = name
            slot.text = "Estuary survey"
        for slot in layout.placeholders:
            marker = slot.element.find(".//{*}ph")
            if marker.get("type") in ("ftr", "dt", "sldNum"):
                if marker.get("type") == "ftr":
                    slot.text = "Do not publish this old footer"
                slide.shapes._spTree.append(deepcopy(slot.element))
        self.assertIn("Do not publish this old footer", [s.text for s in slide.placeholders])
        self.assertTrue(slide.element.findall(".//{*}fld"))
        clear_unused_placeholders(slide)
        self.assertEqual([s.name for s in slide.placeholders], ["Heading", "Subtitle"])
        self.assertFalse(slide.element.findall(".//{*}fld"))

    def test_first_frame_conversion_and_lossless_passthrough(self):
        for kind in ("BMP", "TIFF", "WEBP", "GIF", "PNG", "JPEG"):
            with self.subTest(kind=kind):
                raw = BytesIO()
                options = {"lossless": True} if kind == "WEBP" else {}
                if kind in ("TIFF", "GIF"):
                    options.update(save_all=True, append_images=[Image.new("RGB", (12, 7), "blue")])
                Image.new("RGB", (12, 7), "red").save(raw, format=kind, **options)
                warnings = []
                data, ext, size = bitmap(raw.getvalue(), warnings)
                self.assertEqual(size, (12, 7))
                if kind in ("PNG", "JPEG"):
                    self.assertEqual(data, raw.getvalue())
                    self.assertFalse(warnings)
                else:
                    self.assertIn(kind, warnings[0])
                    self.assertEqual(ext, "png")
                    with Image.open(BytesIO(data)) as result:
                        self.assertEqual(result.format, "PNG")
                        self.assertEqual(result.convert("RGB").getpixel((0, 0)), (255, 0, 0))
        with self.assertRaises((OSError, ValueError)):
            bitmap(b"not an image")

    def test_embedded_quarter_turns_flips_and_original_bytes(self):
        deck = tide.Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        png = tide.reach_png()
        shape = slide.shapes.add_picture(BytesIO(png), Inches(1), Inches(1))
        spec = {"page": 1, "shape_id": shape.shape_id}
        self.assertEqual(embedded_bytes(None, spec, deck=deck), png)
        with Image.open(BytesIO(png)) as image:
            for angle in (90, 180, 270):
                shape.rotation = angle
                with Image.open(BytesIO(embedded_bytes(None, spec, deck=deck))) as rotated:
                    expected = image.convert("RGBA").rotate(-angle, expand=True)
                    self.assertEqual(rotated.tobytes(), expected.tobytes())
            shape.rotation = 0
            shape.element.find("./{*}spPr/{*}xfrm").set("flipV", "1")
            with Image.open(BytesIO(embedded_bytes(None, spec, deck=deck))) as flipped:
                expected = image.convert("RGBA").transpose(Image.Transpose.FLIP_TOP_BOTTOM)
                self.assertEqual(flipped.tobytes(), expected.tobytes())

    def test_invalid_control_characters_nonfinite_readings_and_impossible_fit_still_fail(self):
        for text in ("", "A\n", "A\n\nB", "\nA", "A\tB", "A\rB", "A\x00B"):
            with self.subTest(subtitle=text), self.assertRaises(ValueError):
                validate_plan([{"title": "Oxygen", "subtitle": text}])
        for value in (float("inf"), float("-inf"), float("nan"), "A\tB", "A\rB", "A\x00B", "A\vB", "A\x85B"):
            with self.subTest(value=value):
                for head, body in (([value], [[""]]), ([""], [[value]])):
                    with self.assertRaises(ValueError):
                        validate_table({"head": head, "body": body})
        with self.assertRaises(TextFitError):
            font_budget("W" * 100, Pt(80), Pt(20), 32, 14)
