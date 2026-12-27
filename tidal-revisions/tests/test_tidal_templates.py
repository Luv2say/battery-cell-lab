import sys; sys.dont_write_bytecode = True

from io import BytesIO
import shutil
import unittest
from zipfile import ZipFile

from lxml import etree as XML
from PIL import Image
from pptx import Presentation
from pptx.opc.constants import CONTENT_TYPE as CT
from pptx.util import Inches

if __package__:
    from . import test_channel as channel
else:
    import test_channel as channel

sys.path.insert(0, str(channel.ROOT / "scripts"))
try:
    from audit_revision import bounds_check, verify_opc
finally:
    sys.path.pop(0)


def tidal_template(path, width=10, height=7.5):
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(width), Inches(height)
    sample = deck.slides.add_slide(deck.slide_layouts[0])
    sample.shapes.title.text = "DEMO ONLY"
    sample.notes_slide.notes_text_frame.text = "DEMO ONLY at old tide gauge"
    stamp = BytesIO()
    Image.new("RGB", (64, 36), "#245F78").save(stamp, "PNG")
    sample.shapes.add_picture(stamp, Inches(1), Inches(1))
    stream = BytesIO()
    deck.save(stream)
    parts = channel.unpack(stream)
    theme = "ppt/theme/theme1.xml"
    parts[theme] = parts[theme].replace(b"4F81BD", b"007D83").replace(b"Calibri", b"Verdana")
    if path.suffix == ".potx":
        name = "[Content_Types].xml"
        parts[name] = parts[name].replace(CT.PML_PRESENTATION_MAIN.encode(), CT.PML_TEMPLATE_MAIN.encode())
        # A field team's notes master with no body must still produce editable notes.
        name = "ppt/notesMasters/notesMaster1.xml"
        master = XML.fromstring(parts[name])
        for placeholder in master.findall(".//{*}sp"):
            if placeholder.find(".//{*}ph[@type='body']") is not None:
                placeholder.getparent().remove(placeholder)
        parts[name] = XML.tostring(master)
    path.write_bytes(channel.package(parts))
    return parts


class MonitoringTemplate(unittest.TestCase):
    def run_template(self, extension, real_render=True):
        office = real_render and any(shutil.which(name) for name in ("soffice.com", "soffice.exe", "soffice", "libreoffice"))
        pages = [{"title": "Tide watch", "lines": ["Upper estuary"], "notes": "Open at high water."},
                 {"title": "Oxygen", "lines": ["Ebb tide", "Low flow"], "layout_index": 1,
                  "chart": {"categories": ["Quay", "Bay"], "series": [{"name": "DO (mg/L)", "values": [6, 7]}]},
                  "speaker_notes": "Compare the two gauges.\nCheck salinity."},
                 {"title": "Salinity", "table": {"head": ["Station", "Salinity (PSU)"],
                                                 "body": [["Quay", "24.7"], ["Bay", "26.2"]]}}]
        plan = {"mode": "new", "template": "Estuary" + extension,
                "render": "required" if office else "wireframe", "pages": pages}
        with channel.hydrology_sandbox() as root:
            channel.setup_case(root, plan, external=True, contract=["pdf"] if office else [])
            original = tidal_template(root / "input" / plan["template"])
            before = channel.hashes(root / "input")
            receipt = channel.advance(root, 5)[-1]
            self.assertEqual(before, channel.hashes(root / "input"))
            output = root / "app/output"
            product = output / receipt["deck"]
            with ZipFile(product) as archive:
                self.assertEqual(len(verify_opc(archive)), len(pages))
                self.assertFalse(any(n.startswith("ppt/media/") for n in archive.namelist()))
                self.assertFalse(any(b"DEMO ONLY" in archive.read(n) for n in archive.namelist()))
                self.assertIn(CT.PML_PRESENTATION_MAIN.encode(), archive.read("[Content_Types].xml"))
                for key in ("ppt/slideMasters/slideMaster1.xml", "ppt/slideLayouts/slideLayout2.xml",
                            "ppt/theme/theme1.xml"):
                    self.assertEqual(archive.read(key), original[key])
            result = Presentation(str(product))
            self.assertEqual((result.slide_width, result.slide_height), (Inches(10), Inches(7.5)))
            self.assertEqual([slide.shapes.title.text for slide in result.slides], [p["title"] for p in pages])
            self.assertEqual(result.slides[0].slide_layout, result.slide_layouts[0])
            self.assertEqual(result.slides[1].slide_layout, result.slide_layouts[1])
            self.assertEqual(result.slides[1].placeholders[1].text, "Ebb tide\nLow flow")
            self.assertEqual(result.slides[0].notes_slide.notes_text_frame.text, pages[0]["notes"])
            self.assertEqual(result.slides[1].notes_slide.notes_text_frame.text, pages[1]["speaker_notes"])
            self.assertFalse(result.slides[2].has_notes_slide)
            self.assertTrue(any(s.has_chart for s in result.slides[1].shapes))
            self.assertTrue(any(s.has_table for s in result.slides[2].shapes))
            for slide in result.slides:
                for shape in slide.shapes:
                    self.assertGreaterEqual(min(shape.left, shape.top), 0)
                    self.assertLessEqual(shape.left + shape.width, result.slide_width)
                    self.assertLessEqual(shape.top + shape.height, result.slide_height)
            if office:
                try:
                    import pymupdf
                except ImportError:
                    import fitz as pymupdf
                with pymupdf.open(str(output / receipt["pdf"])) as document:
                    self.assertEqual(len(document), len(pages))
                    for i in (0, -1):
                        self.assertIn(pages[i]["title"], document[i].get_text())

    def test_four_by_three_pptx_and_retired_sample(self):
        self.run_template(".pptx", real_render=False)

    def test_four_by_three_potx_and_missing_notes_body(self):
        self.run_template(".potx", real_render=False)

    def test_custom_canvas_with_blank_fallback_and_no_notes(self):
        plan = {"mode": "new", "template": "Quay.pptx", "render": "wireframe",
                "pages": [{"title": "Quay readings", "layout_index": 6, "lines": ["Low tide"]},
                          {"title": "Flood tide", "lines": ["Return flow"]}]}
        with channel.hydrology_sandbox() as root:
            channel.setup_case(root, plan)
            tidal_template(root / "input/Quay.pptx", 8, 6.75)
            channel.advance(root, 5)
            deck = Presentation(str(root / "app/output/revised.pptx"))
            self.assertEqual((deck.slide_width, deck.slide_height), (Inches(8), Inches(6.75)))
            self.assertEqual(deck.slides[0].slide_layout, deck.slide_layouts[6])
            self.assertFalse(any(s.has_notes_slide for s in deck.slides))

    def test_canvas_limits_distinguish_inherited_and_changed_gauges(self):
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        group = slide.shapes.add_group_shape()
        label = group.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(1))
        label.text = "Salinity at ebb tide"
        group.left = deck.slide_width - Inches(1)
        pages = [{"page": 1, "source_page": 3}]
        plan = {"mode": "edit", "changes": []}
        report = bounds_check(deck, pages, plan)
        self.assertFalse(report["passed"])
        self.assertEqual(report["findings"][0]["shape_path"], [group.shape_id, label.shape_id])
        plan["changes"].append({"page": 3, "shape_id": group.shape_id})
        with self.assertRaisesRegex(ValueError, "bounds"):
            bounds_check(deck, pages, plan)
        with self.assertRaisesRegex(ValueError, "bounds"):
            bounds_check(deck, pages, {"mode": "new"})


if __name__ == "__main__":
    unittest.main()
