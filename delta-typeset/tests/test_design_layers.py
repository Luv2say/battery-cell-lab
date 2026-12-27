"""In-memory checks for inherited DrawingML fills and frozen decoration geometry."""
import sys
from io import BytesIO
from pathlib import Path
import unittest

from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls, qn
from pptx.util import Inches

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
try:
    from map_frame import layout_rank, measure, resolve_fill, safe_box
finally:
    sys.path.pop(0)


class DesignLayers(unittest.TestCase):
    def setUp(self):
        self.deck = Presentation()
        self.master, self.layout = self.deck.slide_master, self.deck.slide_layouts[0]
        self.slide = self.deck.slides.add_slide(self.layout)
        self.width, self.height = self.deck.slide_width, self.deck.slide_height

    def inspect(self):
        return measure(self.master, self.layout, self.width, self.height)

    def ground(self, xml):
        canvas = self.master._element.find("{*}cSld")
        old = canvas.find("{*}bg")
        if old is not None:
            canvas.remove(old)
        if xml:
            canvas.insert(0, parse_xml(
                f'<p:bg {nsdecls("p", "a", "r")}><p:bgPr>{xml}</p:bgPr></p:bg>'))

    def test_color_transform_order_linear_tints_hsl_and_transparency(self):
        for source, transform, expected in (
                ("FF0000", '<a:satMod val="0"/>', "808080"),
                ("000000", '<a:tint val="50000"/>', "BCBCBC"),
                ("FFFFFF", '<a:shade val="50000"/>', "BCBCBC"),
                ("000000", '<a:alpha val="50%"/>', "808080"),
                ("000000", '<a:lumMod val="50000"/><a:lumOff val="20000"/>', "333333"),
                ("000000", '<a:lumOff val="20000"/><a:lumMod val="50000"/>', "1A1A1A")):
            with self.subTest(transform=transform):
                node = parse_xml(f'<a:schemeClr {nsdecls("a")} val="accent1">{transform}</a:schemeClr>')
                self.assertEqual(resolve_fill(node, {"accent1": source, "bg1": "FFFFFF"}), expected)

    def test_default_and_overridden_theme_bg1(self):
        self.ground("")
        self.assertEqual(self.inspect()["background"], "FFFFFF")
        self.master._element.find("{*}clrMap").set("bg1", "dk1")
        data = self.inspect()
        self.assertEqual((data["background"], data["background_type"]), ("000000", "solid"))

    def test_gradient_all_stops_are_weighted_by_position_after_transforms(self):
        self.ground('<a:gradFill><a:gsLst>'
                    '<a:gs pos="0"><a:schemeClr val="bg1"><a:lumMod val="0"/></a:schemeClr></a:gs>'
                    '<a:gs pos="20000"><a:srgbClr val="FFFFFF"/></a:gs>'
                    '<a:gs pos="100000"><a:schemeClr val="bg1"/></a:gs>'
                    '</a:gsLst></a:gradFill>')
        data = self.inspect()
        self.assertEqual(data["background_type"], "gradient")
        self.assertEqual(data["background_luminance"], [0.0, 1.0])
        self.assertEqual(data["background"], "E6E6E6")
        self.assertTrue(any("gradient" in w for w in data["design_warnings"]))

    def test_theme_style_matrix_applies_placeholder_color_to_all_stops(self):
        self.master._element.find("{*}cSld/{*}bg/{*}bgRef").set("idx", "1002")
        data = self.inspect()
        self.assertEqual(data["background_type"], "gradient")
        self.assertLess(*data["background_luminance"])

    def test_pattern_uses_declared_background_and_keeps_extremes(self):
        self.ground('<a:pattFill prst="pct10"><a:fgClr><a:schemeClr val="dk1"/></a:fgClr>'
                    '<a:bgClr><a:srgbClr val="EEEEDD"/></a:bgClr></a:pattFill>')
        data = self.inspect()
        self.assertEqual((data["background_type"], data["background"]), ("pattern", "EEEEDD"))
        self.assertEqual(data["background_luminance"][0], 0)
        self.assertTrue(any("pattern" in w for w in data["design_warnings"]))

    def test_embedded_background_samples_safe_area_and_falls_back_for_unreadable_media(self):
        content = BytesIO()
        image = Image.new("RGB", (100, 100), "#162F42")
        image.paste("#FAFAFA", (0, 0, 100, 57))
        image.save(content, "PNG")
        part, rid = self.master.part.get_or_add_image_part(content)
        self.ground(f'<a:blipFill><a:blip r:embed="{rid}"/></a:blipFill>')
        band = self.slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, self.width, self.height // 3)
        self.master.shapes._spTree.append(band._element)
        data = self.inspect()
        self.assertEqual((data["background_type"], data["background"]), ("image", "162F42"))
        self.assertIn("image", " ".join(data["design_warnings"]))
        part._blob = b"invalid embedded image data"
        data = self.inspect()
        self.assertEqual(data["background"], "FFFFFF")
        self.assertIn("Cannot decode", " ".join(data["design_warnings"]))

    def test_near_full_layout_picture_and_empty_outline_do_not_obstruct_content(self):
        content = BytesIO()
        Image.new("RGB", (30, 30), "#176987").save(content, "PNG")
        picture = self.slide.shapes.add_picture(content, 0, 0, self.width, int(self.height * 0.94))
        _, key = self.layout.part.get_or_add_image_part(content)
        picture._element.find(".//{*}blip").set(qn("r:embed"), key)
        self.layout.shapes._spTree.append(picture._element)
        outline = self.slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, self.width, self.height * 3 // 4)
        outline.fill.background()
        self.master.shapes._spTree.append(outline._element)
        data = self.inspect()
        self.assertEqual(data["decorations"], [])
        self.assertEqual((data["background_type"], data["background"]), ("image", "176987"))

    def test_full_canvas_watermark_retains_text_evidence_without_blocking_safe_box(self):
        before = self.inspect()
        watermark = self.slide.shapes.add_textbox(0, 0, self.width, self.height)
        watermark.fill.background()
        watermark.text = "Estuary research group"
        self.layout.shapes._spTree.append(watermark._element)
        after = self.inspect()
        self.assertEqual(before["safe"], after["safe"])
        self.assertEqual(len(after["decorations"]), 1)
        item = after["decorations"][0]
        self.assertTrue(item["background_layer"])
        self.assertEqual(item["text"], watermark.text)
        self.assertEqual(item["box"], [0, 0, self.width, self.height])

    def test_group_is_one_barrier_and_incomplete_connector_is_warned(self):
        badge = self.slide.shapes.add_group_shape()
        for i in range(130):
            badge.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1 + i / 500), Inches(1),
                                   Inches(0.01), Inches(0.15))
        self.master.shapes._spTree.append(badge._element)
        line = self.slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, 0, 0, Inches(1), Inches(1))
        del line._element.find(".//{*}off").attrib["x"]
        self.layout.shapes._spTree.append(line._element)
        data = self.inspect()
        self.assertEqual(len(data["decorations"]), 1)
        self.assertEqual(data["decorations"][0]["box"],
                         [badge.left, badge.top, badge.left + badge.width, badge.top + badge.height])
        self.assertIn("missing geometry", " ".join(data["design_warnings"]))

    def test_separate_vector_paths_cluster_without_discarding_obstacles(self):
        paths = [{"box": [x, 9000, x + 490, 10000]} for x in range(4000, 95000, 500)]
        box, area = safe_box(100000, 75000, paths)
        self.assertGreater(area, 0)
        self.assertGreater(box[1], 10000)
        self.assertTrue(all(box[1] >= path["box"][3] for path in paths))

    def test_custom_no_placeholder_layout_has_lowest_nonnegative_rank(self):
        layout = dict(layout_type="cust", placeholders=[], blank=False, layout_name="Institution")
        for role in ("cover", "section", "content"):
            self.assertEqual(layout_rank(layout, role, False), 0)


if __name__ == "__main__":
    unittest.main()
