import sys; sys.dont_write_bytecode = True

import contextlib
import importlib.util
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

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
    import delta_temp
    SPEC.loader.exec_module(READER)
finally:
    sys.path.pop(0)


class OfficeIsolation(unittest.TestCase):
    def test_busy_profile_does_not_mask_export_timeout(self):
        area = delta_temp.temporary_directory()
        self.addCleanup(area.cleanup)
        with patch.object(delta_temp, "temporary_directory", return_value=area), \
                patch.object(area, "cleanup", side_effect=PermissionError("profile in use")) as cleanup:
            with self.assertRaises(subprocess.TimeoutExpired) as caught:
                with READER.scratch_area():
                    raise subprocess.TimeoutExpired("soffice", 47)
            cleanup.assert_called_once()
            self.assertEqual(caught.exception.timeout, 47)

    def test_package_temp_is_rejected_and_timeout_cleans_both_directories(self):
        with READER.scratch_area() as root:
            package, work = root / "skill", root / "work"
            nested = package / "scripts"
            nested.mkdir(parents=True)
            work.mkdir()
            for invalid in (package, nested):
                with self.subTest(invalid=invalid), patch.object(delta_temp, "_PACKAGE", package), \
                        patch.object(tempfile, "gettempdir", return_value=str(invalid)), \
                        patch.object(READER, "visible_frames", return_value=[]), \
                        patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("soffice", 1)) as run:
                    with self.assertRaises(subprocess.TimeoutExpired):
                        READER.render(SimpleNamespace(work=work), "soffice", work / "sample.pptx", 1)
                    args, kwargs = run.call_args
                    folder = kwargs["cwd"]
                    self.assertEqual(folder.parent, work)
                    for name in ("TEMP", "TMP", "TMPDIR"):
                        self.assertEqual(kwargs["env"][name], str(folder))
                    self.assertTrue(args[0][1].startswith("-env:UserInstallation=" + work.as_uri() + "/"))
                    self.assertEqual(list(work.glob("hyd_*")), [])
                    self.assertEqual(list(package.rglob("*")), [nested])

    def test_unwritable_temp_and_failed_discovery_fall_back_to_work(self):
        with READER.scratch_area() as work:
            denied = work / "denied"
            denied.mkdir()
            create = tempfile.TemporaryDirectory
            def reject_denied(**kwargs):
                if kwargs["dir"] == denied:
                    raise PermissionError("read-only")
                return create(**kwargs)
            with patch.object(tempfile, "gettempdir", return_value=str(denied)), \
                    patch.object(tempfile, "TemporaryDirectory", side_effect=reject_denied), \
                    READER.scratch_area(work) as folder:
                self.assertEqual(folder.parent, work)
            with patch.object(tempfile, "gettempdir", side_effect=FileNotFoundError), \
                    READER.scratch_area(work) as folder:
                self.assertEqual(folder.parent, work)
            self.assertEqual(list(work.iterdir()), [denied])

    def test_processes_with_different_work_dirs_share_one_queue(self):
        contender = """
import subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from inspect_fit import office_queue
tempfile.tempdir = sys.argv[2]
try:
    with office_queue(0.2, Path(sys.argv[2])):
        print("acquired")
except subprocess.TimeoutExpired as exc:
    print(exc.cmd, exc.timeout)
"""
        with READER.scratch_area() as first, READER.scratch_area() as second:
            cmd = [sys.executable, "-B", "-c", contender, str(SCRIPTS), str(second)]
            with READER.office_queue(5, first):
                blocked = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=10)
                self.assertEqual(blocked.stdout.strip(), "LibreOffice queue 0.2")
            released = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=10)
            self.assertEqual(released.stdout.strip(), "acquired")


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
