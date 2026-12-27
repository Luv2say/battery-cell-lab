"""End-to-end Impress regressions for frozen institutional artwork and page grounds."""

from contextlib import ExitStack
from io import BytesIO
import unittest
from unittest.mock import patch

from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt

if __package__:
    from . import test_tideway as tide
    from .pdf_fixture import ImpressBatch, simulated_office, synthetic_export
else:
    import test_tideway as tide
    from pdf_fixture import ImpressBatch, simulated_office, synthetic_export


BANNER = "Estuary Research Institute"
CANVAS = (Inches(10), Inches(7.5))


def child(parent, name, **attributes):
    node = OxmlElement(name)
    node.attrib.update(attributes)
    parent.append(node)
    return node


def template(ground):
    deck = tide.Presentation()
    deck.slide_width, deck.slide_height = CANVAS
    set_background(deck.slide_master, ground)
    return deck


def set_background(owner, ground):
    common = owner._element.find("{*}cSld")
    for old in common.findall("{*}bg"):
        common.remove(old)
    if ground == "default":
        return
    bg = OxmlElement("p:bg")
    common.insert(0, bg)
    props = child(bg, "p:bgPr")
    if ground == "gradient":
        gradient = child(props, "a:gradFill")
        stops = child(gradient, "a:gsLst")
        for pos, color in (("0", "122330"), ("50000", "25485C"), ("100000", "30495F")):
            stop = child(stops, "a:gs", pos=pos)
            child(stop, "a:srgbClr", val=color)
        child(gradient, "a:lin", ang="5400000", scaled="1")
    elif ground == "theme":
        color = child(child(props, "a:solidFill"), "a:schemeClr", val="lt1")
        child(color, "a:lumMod", val="60000")
        child(color, "a:tint", val="80000")
    elif ground == "image":
        # Most of the safe region is dark. A light band behind the section title
        # requires a real second export with a solid ground on the text box.
        image = BytesIO()
        with tide.Image.new("RGB", (800, 600), "#" + tide.DARK) as bitmap:
            tide.ImageDraw.Draw(bitmap).rectangle((0, 195, 799, 365), fill="white")
            bitmap.save(image, "PNG")
        image.seek(0)
        _, rid = owner.part.get_or_add_image_part(image)
        fill = child(props, "a:blipFill")
        blip = child(fill, "a:blip")
        blip.set("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed", rid)
        child(child(fill, "a:stretch"), "a:fillRect")
    else:
        child(child(props, "a:solidFill"), "a:srgbClr", val=tide.DARK)
    child(props, "a:effectLst")


def banner_inputs(raw):
    design = template("dark")
    # Create a regular text box with no explicit font colour or theme fontRef.
    # Move it into each frozen layout used by the three source pages.
    for layout in (design.slide_layouts[0], design.slide_layouts[1]):
        temporary = design.slides.add_slide(layout)
        band = temporary.shapes.add_textbox(*map(Inches, (0.25, 0.12, 9, 0.52)))
        band.text = BANNER
        band.text_frame.paragraphs[0].runs[0].font.size = Pt(14)
        band.element.find(".//{*}cNvPr").set("id", "811")
        layout.shapes._spTree.append(band.element)

    source = tide.Presentation()
    source.slide_width, source.slide_height = Inches(40 / 3), Inches(7.5)
    labels = [["Tidal oxygen", "Field survey"], ["Ebb observations", "Oxygen reached 4.25 mg/L."],
              ["Oxygen by station", "Station", "DO (mg/L)", "Quay", "4.25", "Mouth", "6.75"]]
    for index, values in enumerate(labels):
        page = source.slides.add_slide(source.slide_layouts[(0, 1, 5)[index]])
        page.shapes.title.text = values[0]
        if index != 2:
            page.placeholders[1].text = values[1]
        else:
            table = page.shapes.add_table(3, 2, *map(Inches, (1, 2, 10, 4))).table
            for i, text in enumerate(values[1:]):
                table.cell(*divmod(i, 2)).text = text
    source.save(str(raw / "observations.pptx"))

    return design, {"source": "observations.pptx"}, labels


def background_inputs():
    design = template("default")
    # Keep Title, Title and Content, Two Content, and Title Only. The stock
    # Section Header carries its own title offsets in Impress.
    for i, layout in enumerate(list(design.slide_layouts)):
        if i not in (0, 1, 3, 5):
            design.slide_layouts.remove(layout)
    pages = []
    for index, kind in enumerate(("gradient", "theme", "default", "image")):
        set_background(design.slide_layouts[index], kind)
        pages.append({"title": "Estuary transect", "layout_index": index})

    return design, {"pages": pages}


EXPECTED = ["fit.pptx", "fit.pdf", "report.md", "fit_audit.json"]


def prepare(root, design, plan):
    raw = root / "input"
    raw.mkdir(exist_ok=True)
    design.save(str(raw / "design.pptx"))
    tide.dump(raw / "case.json", {
        "case_id": tide.KEY, "output_contract": {"required_files": EXPECTED},
        "fit": dict(template="design.pptx", render="required", **plan)})
    before = tide.snapshot(raw)
    tide.through(root, 3)
    return before


class TemplateDelivery(unittest.TestCase):
    def verify(self, root, before):
        self.raw = root / "input"
        self.out = root / "app/output"
        self.assertEqual(before, tide.snapshot(self.raw))
        for step in range(1, 5):
            self.assertTrue(tide.gate(root, step)["passed"])
        result = tide.loads(self.out / "result.json")
        self.assertEqual((result["status"], result["all_present"], result["contract_valid"]),
                         ("completed", True, True))
        self.assertEqual(result["render_mode"], "libreoffice")
        self.assertEqual(result["autofit_count"], 0)
        for name in EXPECTED:
            self.assertEqual(tide.sha((self.out / name).read_bytes()), result["published_sha256"][name])
        def frozen(path):
            return {name: blob for name, blob in tide.unpack(path).items() if name.startswith(tide.VAULT)}
        self.assertEqual(frozen(self.raw / "design.pptx"), frozen(self.out / "fit.pptx"))
        self.assertGreaterEqual(result["quality_summary"]["render_min_contrast"], 4.5)
        for check in result["render_checks"]:
            self.assertEqual(check["ink"]["issues"], [])
            self.assertEqual(check["low_contrast_spans"], [])
            self.assertGreaterEqual(check["min_contrast"], 4.5)
        return result, tide.gate(root, 1)["payload"]["page_layouts"]


class RealTemplates(TemplateDelivery):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        folder = cleanup.enter_context(tide.hydrology_sandbox())
        cls.banner, cls.backgrounds = folder / "banner", folder / "backgrounds"
        (cls.banner / "input").mkdir(parents=True)
        cls.backgrounds.mkdir()
        design, plan, cls.labels = banner_inputs(cls.banner / "input")
        cls.banner_before = prepare(cls.banner, design, plan)
        design, plan = background_inputs()
        cls.backgrounds_before = prepare(cls.backgrounds, design, plan)
        cls.batch = ImpressBatch(folder, [cls.banner, cls.backgrounds])

    def build(self, root, before):
        with patch("subprocess.run", side_effect=self.batch):
            tide.run(root, 4)
        return self.verify(root, before)

    def test_dark_layout_banner_does_not_hide_editable_ink(self):
        labels = self.labels
        result, layouts = self.build(self.banner, self.banner_before)
        self.assertEqual([row["role"] for row in layouts], ["cover", "content", "table"])
        self.assertTrue(result["migration"])
        self.assertEqual(result["repair_log"], [])
        book = tide.Presentation(str(self.out / "fit.pptx"))
        self.assertEqual((book.slide_width, book.slide_height), CANVAS)
        self.assertIn(BANNER, str(result["warnings"]))
        self.assertIn(BANNER, (self.out / "report.md").read_text(encoding="utf-8"))
        audit = tide.loads(self.out / "fit_audit.json")
        with tide.pymupdf.open(str(self.out / "fit.pdf")) as pdf:
            self.assertEqual(pdf.page_count, 3)
            for i, wanted in enumerate(labels):
                check = result["render_checks"][i]
                actual = pdf[i].get_text()
                self.assertIn(BANNER, actual)
                inherited = check["inherited_render_warnings"]
                self.assertEqual(inherited, audit["render_checks"][i]["inherited_render_warnings"])
                banner, = [w for w in inherited if BANNER in w["text"]]
                self.assertEqual(banner["page"], i + 1)
                self.assertEqual(banner["kind"], "contrast")
                self.assertIn("layout", banner["reason"].lower())
                self.assertEqual(banner["foreground"].upper(), "#000000")
                self.assertEqual(banner["background"].upper(), "#" + tide.DARK)
                self.assertAlmostEqual(banner["ratio"], tide.contrast("000000", tide.DARK), places=3)
                self.assertLess(banner["ratio"], 4.5)
                editable = [span for span in check["ink"]["spans"] if span.get("frame")]
                measured = "".join("".join(span["text"].split()) for span in editable)
                for text in wanted:
                    self.assertIn("".join(text.split()), "".join(actual.split()))
                    self.assertIn("".join(text.split()), measured)
                for span in editable:
                    self.assertGreaterEqual(tide.contrast(span["foreground"][1:], span["background"][1:]), 4.5)
        cells = result["render_checks"][2]["ink"]["cell_min_contrast"]
        self.assertEqual(len(cells), 6)
        self.assertGreaterEqual(min(cells.values()), 4.5)

    def test_four_layouts_repair_only_the_embedded_image_background(self):
        result, layouts = self.build(self.backgrounds, self.backgrounds_before)
        self.assertEqual([row["layout_index"] for row in layouts], [0, 1, 2, 3])
        self.assertEqual(result["background"], layouts[0]["background"])
        self.assertEqual(len(result["render_checks"]), 4)
        for i, expected in enumerate(("gradient", "solid", "solid", "image")):
            with self.subTest(page=i + 1, background=expected):
                layout = layouts[i]
                self.assertEqual(layout["background_type"], expected)
                self.assertEqual(result["pages"][i]["background"], layout["background"])
                self.assertRegex(layout["background"], r"^[0-9A-F]{6}$")
                self.assertIn("Estuary transect", str(result["render_checks"][i]["ink"]["spans"]))
                if expected != "solid":
                    self.assertIn(expected, str(result["warnings"]).lower())

        gradient, theme, implicit, image = layouts
        self.assertTrue(gradient["dark"])
        darkest, lightest = gradient["background_luminance"]
        self.assertLess(darkest, lightest)
        self.assertLess(lightest, 0.179)
        self.assertNotIn(gradient["background"], ("122330", "25485C", "30495F"))
        rgb = bytes.fromhex(theme["background"])
        self.assertEqual(len(set(rgb)), 1)
        self.assertTrue(153 < rgb[0] < 235, rgb)
        self.assertEqual(implicit["background"], "FFFFFF")
        self.assertEqual(image["background"], tide.DARK)

        attempt, = result["repair_log"]
        self.assertEqual(attempt["pages"], [4])
        self.assertEqual(attempt["unchanged_pages"], [1, 2, 3])
        self.assertEqual(attempt["after"], result["render_checks"])
        self.assertLess(attempt["before"][3]["min_contrast"], 4.5)
        self.assertIn("Estuary transect", str(attempt["before"][3]["low_contrast_spans"]))
        self.assertEqual(set(attempt["actions"]), {"4"})
        self.assertGreaterEqual(attempt["after"][3]["min_contrast"], 4.5)
        self.assertIn("Heading: explicit #" + tide.DARK, str(attempt["actions"]["4"]))
        self.assertTrue(attempt["improved"] and attempt["zero_regression"])
        for i in range(3):
            with self.subTest(unchanged_page=i + 1):
                self.assertGreaterEqual(attempt["before"][i]["min_contrast"], 4.5)
                original = attempt["before"][i]["pixel_sha256"]
                self.assertRegex(original, r"^[0-9a-f]{64}$")
                self.assertEqual(original, attempt["after"][i]["pixel_sha256"])
        self.assertNotEqual(attempt["before"][3]["pixel_sha256"], attempt["after"][3]["pixel_sha256"])


class CustomLayout(TemplateDelivery):
    def test_unmarked_custom_layout_with_no_placeholders(self):
        design = template("dark")
        keep = design.slide_layouts[0]
        for layout in list(design.slide_layouts)[1:]:
            design.slide_layouts.remove(layout)
        keep._element.set("type", "cust")
        keep.name = "Institute canvas"
        for ph in list(keep.placeholders):
            ph.element.getparent().remove(ph.element)
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        root = cleanup.enter_context(tide.hydrology_sandbox())
        before = prepare(root, design, {"pages": [{"title": "River monitoring"}]})
        with simulated_office(synthetic_export):
            tide.run(root, 4)
        result, (layout,) = self.verify(root, before)
        self.assertEqual((layout["layout_type"], layout["slots"], layout["blank"]), ("cust", 0, True))
        self.assertTrue(layout["fallback_reason"])
        self.assertIn(layout["fallback_reason"], str(result["warnings"]))
        self.assertIn("River monitoring", str(result["render_checks"][0]["ink"]["spans"]))


if __name__ == "__main__":
    unittest.main()
