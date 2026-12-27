"""PDF attribution must fail closed wherever the slide owns the ink or its footprint."""

from io import BytesIO
import sys
import unittest

from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches

if __package__:
    from . import test_tideway as tide
else:
    import test_tideway as tide

sys.path.insert(0, str(tide.SCRIPTS))
try:
    from inspect_fit import inspect_ink, visible_frames
finally:
    sys.path.pop(0)


class RenderRegions(unittest.TestCase):
    def setUp(self):
        doc = tide.pymupdf.open()
        self.addCleanup(doc.close)
        self.page = doc.new_page(width=500, height=300)
        self.layout = {"safe": [30, 60, 470, 265], "decorations": []}

    def audit(self, objects=(), frames=()):
        return inspect_ink(self.page, frames, strict=False, layout=self.layout, canvas=(500, 300), objects=objects)

    def test_full_footprints_include_picture_native_chart_and_empty_table_cell(self):
        deck = tide.Presentation()
        deck.slide_width, deck.slide_height = Inches(10), Inches(6)
        page = deck.slides.add_slide(deck.slide_layouts[6])
        for i, kind in enumerate(("title", "table", "chart", "picture")):
            box = tuple(map(Inches, (1 + 2 * i, 1, 2, 2)))
            if kind == "title":
                obj = page.shapes.add_textbox(*box)
                obj.text = "Heading"
            elif kind == "table":
                obj = page.shapes.add_table(1, 2, *box)
                obj.table.cell(0, 0).text = "Depth"
            elif kind == "chart":
                data = CategoryChartData()
                data.categories = ["Quay"]
                data.add_series("DO", [4.25])
                obj = page.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, *box, data)
            else:
                obj = page.shapes.add_picture(BytesIO(tide.reach_png()), *box)
            obj.name = kind
        with tide.hydrology_sandbox() as root:
            deck.save(root / "sample.pptx")
            (frames, objects), = visible_frames(root / "sample.pptx", with_objects=True)
        self.assertEqual(len(frames), 2)
        self.assertEqual([entry[0] for entry in objects], ["title", "table", "chart", "picture"])
        self.assertIn("Quay", objects[2][1])
        self.assertEqual([box[2] for _, _, box in objects], [0.3, 0.5, 0.7, 0.9])
        self.assertLess(frames[1][2][2], objects[1][2][2])
        self.layout["decorations"] = [{"layer": "master", "name": "mark", "box": [0, 40, 500, 145]}]
        for x in (65, 205, 261, 362):
            self.page.insert_text((x, 90), "Low", fontsize=14, color=(0.85,) * 3)
        result = self.audit(objects)
        self.assertEqual(len(result["low_contrast_spans"]), 4)
        self.assertEqual(result["inherited_render_warnings"], [])

    def test_partial_intersection_vetoes_decoration_and_clipping_always_blocks(self):
        self.layout["decorations"] = [{"layer": "layout", "name": "logo", "box": [0, 0, 500, 50]}]
        self.page.insert_text((55, 39), "Station", fontsize=16, color=(0.8,) * 3)
        frame = ("Heading", "Missing", (0.20, 0.1, 0.6, 0.25))
        result = self.audit(frames=[frame])
        self.assertEqual({i["kind"] for i in result["issues"]}, {"contrast", "clipping"})
        self.assertEqual(result["inherited_render_warnings"], [])

    def test_inherited_edge_overflow_and_overlap_require_both_words_to_be_frozen(self):
        self.page.insert_text((456, 25), "Footnote", fontsize=16)
        self.page.insert_text((16, 25), "Station", fontsize=16)
        self.page.insert_text((17, 26), "Reading", fontsize=16)
        result = self.audit()
        self.assertFalse(result["issues"])
        warnings = result["inherited_render_warnings"]
        self.assertEqual({w["kind"] for w in warnings}, {"overflow", "overlap"})
        self.assertTrue(all(w["foreground"] == "#000000" and w["background"] == "#FFFFFF"
                            and w["ratio"] >= 4.5 and w["reason"] for w in warnings))
        result = self.audit(objects=[("Chart", ["Reading", "Footnote"], (0.2, 0.3, 0.7, 0.8))])
        self.assertEqual({i["kind"] for i in result["issues"]}, {"overflow", "overlap"})

    def test_safe_area_and_watermark_cannot_exempt_unknown_body_text(self):
        self.layout["decorations"] = [dict(layer="master", name="Seal", box=[0, 0, 500, 300],
                                           background_layer=True, text="DRAFT")]
        for y, text in ((20, "Quay"), (90, "DRAFT"), (130, "Unknown")):
            self.page.insert_text((100, y), text, fontsize=14, color=(0.8,) * 3)
        result = self.audit(objects=[("Chart", ["Quay"], (0.3, 0.6, 0.5, 0.7))])
        self.assertEqual([w["text"] for w in result["inherited_render_warnings"]], ["DRAFT"])
        self.assertEqual([s["text"] for s in result["low_contrast_spans"]], ["Quay", "Unknown"])

    def test_short_light_patch_under_long_white_line_is_a_repairable_defect(self):
        self.layout["background_type"] = "image"
        self.page.draw_rect(self.page.rect, fill=(0, 0, 0))
        self.page.draw_rect((140, 65, 200, 107), fill=(0.9,) * 3, color=None)
        text = "Excess oxygen was recorded during the ebb"
        self.page.insert_text((42, 90), text, fontsize=18, color=(1, 1, 1))
        result = self.audit(frames=[("Heading", text, (0.08, 0.21, 0.94, 0.39))])
        defect, = result["low_contrast_spans"]
        self.assertLess(defect["ratio"], 1.5)
        self.assertEqual(defect["frame"], "Heading")
        self.assertEqual([i["kind"] for i in result["issues"]], ["contrast"])


if __name__ == "__main__":
    unittest.main()
