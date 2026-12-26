import sys; sys.dont_write_bytecode = True

import contextlib
import importlib.util
from pathlib import Path
import unittest

with contextlib.redirect_stdout(sys.stderr):
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError as exc:
            raise RuntimeError("Checking the PDF text layer requires PyMuPDF") from exc


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SPEC = importlib.util.spec_from_file_location("printed_page", SCRIPTS / "inspect_fit.py")
READER = importlib.util.module_from_spec(SPEC)
sys.path.insert(0, str(SCRIPTS))
try:
    SPEC.loader.exec_module(READER)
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


if __name__ == "__main__":
    unittest.main()
