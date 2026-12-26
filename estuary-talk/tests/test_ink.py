import sys; sys.dont_write_bytecode = True

import contextlib
import os
import importlib.util
from pathlib import Path
import unittest
from types import SimpleNamespace
import subprocess
from unittest import mock

try:
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches
except ImportError as exc:
    raise RuntimeError("Native contrast checks require python-pptx") from exc

with contextlib.redirect_stdout(sys.stderr):
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError as exc:
            raise RuntimeError("Checking the PDF text layer requires PyMuPDF") from exc


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SPEC = importlib.util.spec_from_file_location("printed_page", SCRIPTS / "project_pages.py")
READER = importlib.util.module_from_spec(SPEC)
sys.path.insert(0, str(SCRIPTS))
try:
    SPEC.loader.exec_module(READER)
    import estuary_hydro_evidence as PALETTE
    import stage_claims as BUILDER
finally:
    sys.path.pop(0)


class PrintedPage(unittest.TestCase):
    def setUp(self):
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        self.page = doc.new_page(width=500, height=300)
        self.page.insert_text((30, 75), "Station 007: Pb 3.8 ug/L", fontsize=16)

    def test_visible_words_must_fit_inside_assigned_frame(self):
        label = ("Heading", "Station 007: Pb 3.8 ug/L")
        frame = (*label, (0.03, 0.1, 0.9, 0.4))
        report = READER.inspect_ink(self.page, [frame])
        self.assertEqual(report["frames_checked"], 1)
        self.assertGreater(report["words_checked"], 2)
        with self.assertRaisesRegex(ValueError, "text frame"):
            READER.inspect_ink(self.page, [(*label, (0.03, 0.1, 0.16, 0.4))])

    def test_intersecting_words_from_different_lines_are_detected(self):
        self.page.insert_text((31, 76), "Station 019: Cd 0.7 ug/L", fontsize=16)
        with self.assertRaisesRegex(ValueError, "overlap"):
            READER.inspect_ink(self.page, [])

    def test_text_extending_past_page_edge_is_detected(self):
        self.page.insert_text((489, 234), "Dissolved lead", fontsize=14)
        with self.assertRaisesRegex(ValueError, "outside page"):
            READER.inspect_ink(self.page, [])


class NativeContrast(unittest.TestCase):
    def setUp(self):
        self.deck = Presentation()
        self.page = self.deck.slides.add_slide(self.deck.slide_layouts[6])
        self.box = (Inches(1), Inches(1), Inches(5), Inches(1))

    def label(self, ink):
        obj = self.page.shapes.add_textbox(*self.box)
        obj.name = "Reach"
        obj.text = "Upper gauge 007"
        obj.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor.from_string(ink)
        return obj

    def test_wcag_threshold_uses_linear_srgb_before_rounding(self):
        self.assertEqual(PALETTE.contrast_ratio("000000", "FFFFFF"), 21.0)
        self.assertAlmostEqual(PALETTE.contrast_ratio("777777", "FFFFFF"), 4.478089, places=5)
        self.assertGreater(PALETTE.contrast_ratio("767676", "FFFFFF"), 4.5)
        self.label("777777")
        with self.assertRaisesRegex(ValueError, "below 4.5"):
            PALETTE.audit_contrast(self.deck)

    def test_local_fill_and_table_cells_override_white_slide(self):
        obj = self.label("FFFFFF")
        obj.fill.solid()
        obj.fill.fore_color.rgb = RGBColor.from_string("133446")
        cell = self.page.shapes.add_table(1, 1, *self.box).table.cell(0, 0)
        cell.fill.solid()
        cell.fill.fore_color.rgb = RGBColor.from_string("16313E")
        cell.text = "0.0 mg/L"
        run = cell.text_frame.paragraphs[0].runs[0]
        run.font.color.rgb = RGBColor.from_string("FFFFFF")
        report = PALETTE.audit_contrast(self.deck)
        self.assertTrue(report["contrast_passed"])
        self.assertEqual(report["contrast"]["measured"], 2)
        run.font.color.rgb = RGBColor.from_string("173242")
        with self.assertRaisesRegex(ValueError, "cell 1,1"):
            PALETTE.audit_contrast(self.deck)

    def test_chart_caption_is_checked_apart_from_the_axes(self):
        data = CategoryChartData()
        data.categories = ["Upper", "Lower"]
        data.add_series("Tidal change", [-1, 2])
        chart = self.page.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, *self.box, data).chart
        chart.font.color.rgb = RGBColor.from_string("123145")
        chart.has_legend = True
        chart.legend.font.color.rgb = RGBColor.from_string("F4F6F7")
        with self.assertRaisesRegex(ValueError, "legend"):
            PALETTE.audit_contrast(self.deck)

    @mock.patch.dict(os.environ)
    def test_automatic_render_timeout_releases_profiles_and_falls_back_to_geometry(self):
        self.label("14374C")
        with READER.scratch_area() as folder:
            path = folder / "test.pptx"
            self.deck.save(str(path))
            prior = {"deck": path.name, "page_count": 1, "deck_sha256": READER.digest(path),
                     "order": [1], "mode": "new"}
            plan = {"render": "auto"}
            ctx = SimpleNamespace(work=folder, prior=lambda step: {"plan": plan} if step == 1 else prior,
                                  pin=lambda name: None)
            failure = subprocess.TimeoutExpired("soffice", 90)
            with mock.patch.object(READER.shutil, "which", return_value="soffice"), \
                    mock.patch.object(READER.subprocess, "run", side_effect=failure) as run:
                os.environ.pop("SOFFICE_TIMEOUT", None)
                report = READER.project(ctx, prior)
                self.assertEqual(report["mode"], "wireframe")
                self.assertIn("90 seconds", report["warnings"][0])
                self.assertIsNone(report["pdf"])
                self.assertEqual(run.call_args.kwargs["timeout"], 90)
                args = run.call_args.args[0]
                self.assertTrue(args[1].startswith("-env:UserInstallation=file:"))
                self.assertEqual(args[2:5], ["--headless", "--norestore", "--nolockcheck"])
                self.assertFalse(Path(run.call_args.kwargs["cwd"]).exists())
                plan["render"] = "required"
                os.environ["SOFFICE_TIMEOUT"] = "17"
                run.side_effect = subprocess.TimeoutExpired("soffice", 17)
                with self.assertRaisesRegex(ValueError, "timed out after 17 seconds"):
                    READER.project(ctx, prior)
                self.assertEqual(run.call_args.kwargs["timeout"], 17)

    def test_midtone_template_corrects_ink_and_native_labels_before_export(self):
        background = "777777"
        self.deck.slide_master.background.fill.solid()
        self.deck.slide_master.background.fill.fore_color.rgb = RGBColor.from_string(background)
        profile = {"background": background, "dark": False,
                   "safe": [0, 0, self.deck.slide_width, self.deck.slide_height]}
        slide = {"kind": "chart", "claim": "Depth changes at low tide", "points": ["Two reaches"],
                 "chart": {"categories": ["Upper", "Lower"], "values": [-1, 2], "series": "Depth", "unit": "m"}}
        BUILDER.draw(self.page, slide, profile, {}, None)
        report = PALETTE.audit_contrast(self.deck)
        self.assertTrue(report["contrast_passed"])
        self.assertGreaterEqual(report["min_contrast"], 4.5)
        self.assertEqual(report["contrast"]["pages"][0]["background"], background)
        self.assertGreaterEqual(report["contrast"]["measured"], 7)


if __name__ == "__main__":
    unittest.main()
