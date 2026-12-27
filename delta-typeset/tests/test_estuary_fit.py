"""Offline cross-canvas and rendered-ink regressions for estuary briefings."""

import os
from contextlib import ExitStack, contextmanager
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt

if __package__:
    from . import test_tideway as tide
    from .pdf_fixture import synthetic_export
else:
    import test_tideway as tide
    from pdf_fixture import synthetic_export

sys.path.insert(0, str(tide.SCRIPTS))
try:
    import inspect_fit
    from inspect_fit import inspect_ink, compare_renders
finally:
    sys.path.pop(0)


NS = dict(tide.NS, c="http://schemas.openxmlformats.org/drawingml/2006/chart")
TABLE = [["Reach", "DO (mg/L)", "Depth (m)"], ["Quay", "4.25", "2.37"], ["Mouth", "6.75", "1.52"]]
SUBTITLE = "River Basin Laboratory"
READING = "At ebb, DO reached 4.25 mg/L at 2.37 m."
NOTE = "Meter uncertainty was 0.05 mg/L at 21.6 °C."
TRANSFER = {"template": "design.pptx", "source": "source.pptx", "render": "required"}


def estuary_book(path):
    """A light 16:9 original. Its result slide deliberately uses a section layout."""
    source = tide.Presentation()
    source.slide_width, source.slide_height = Inches(40 / 3), Inches(7.5)
    cover = source.slides.add_slide(source.slide_layouts[0])
    cover.shapes.title.text = "Estuary oxygen"
    cover.placeholders[1].text = SUBTITLE
    finding = source.slides.add_slide(source.slide_layouts[2])
    finding.shapes.title.text = "Lower oxygen at ebb"
    finding.placeholders[1].text = READING
    finding.notes_slide.notes_text_frame.text = NOTE
    readings = source.slides.add_slide(source.slide_layouts[5])
    readings.shapes.title.text = "Oxygen by reach"
    table = readings.shapes.add_table(3, 3, *map(Inches, [1, 2, 10, 4])).table
    for r, values in enumerate(TABLE):
        for col, value in enumerate(values):
            table.cell(r, col).text = value
    plot = source.slides.add_slide(source.slide_layouts[5])
    plot.shapes.title.text = "Tidal cycle"
    data = CategoryChartData()
    data.categories = ["Quay", "Mouth"]
    data.add_series("Ebb", [4.25, 6.75])
    data.add_series("Flood", [5.34, 7.17])
    chart = plot.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED,
                                  *map(Inches, [1, 1.5, 11, 5]), data).chart
    chart.has_title = chart.has_legend = chart.value_axis.has_title = True
    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
    chart.chart_title.text_frame.text = "Dissolved oxygen"
    chart.value_axis.axis_title.text_frame.text = "mg/L"
    # Explicit dark labels on white ensure a theme-only switch cannot pass.
    for font in (chart.legend.font, chart.value_axis.tick_labels.font, chart.category_axis.tick_labels.font,
                 chart.chart_title.text_frame.paragraphs[0].runs[0].font,
                 chart.value_axis.axis_title.text_frame.paragraphs[0].runs[0].font):
        font.color.rgb = tide.RGBColor.from_string("111111")
        font.size = Pt(12)
    space = chart.part._element
    ground = OxmlElement("c:spPr")
    space.insert_element_before(ground, "c:txPr", "c:externalData")
    ground.append(OxmlElement("a:solidFill"))
    color = OxmlElement("a:srgbClr")
    color.set("val", "FFFFFF")
    ground[0].append(color)
    source.save(str(path))


def payloads(package):
    """Compare the workbook bytes, formulas, point indices, labels and values independently."""
    sheets = sorted(data for name, data in package.items() if name.endswith(".xlsx"))
    chart, = [tide.ET.fromstring(data) for name, data in package.items()
              if name.startswith("ppt/charts/chart") and name.endswith(".xml")]
    series = []
    for row in chart.findall(".//c:ser", NS):
        for key in ("tx", "cat", "val"):
            column = row.find("c:" + key, NS)
            series.append((key, column.findtext(".//c:f", namespaces=NS),
                           [(pt.get("idx"), pt.findtext("c:v", namespaces=NS))
                            for pt in column.findall(".//c:pt", NS)]))
    return sheets, series


def migration_inputs(root, mode):
    tide.rig(root, dict(TRANSFER, render=mode), clean=False, canvas=(Inches(10), Inches(7.5)),
             required={"required_files": ["fit.pptx", "fit_audit.json"]})
    estuary_book(root / "input/source.pptx")


@contextmanager
def simulated_office(export):
    # A synthetic converter never launches Impress. Use its own lock in the
    # fixture's private work directory so it can run alongside the live export.
    with patch.object(inspect_fit, "temp_roots", lambda work, shared: [work]), \
            patch.object(subprocess, "run", side_effect=export):
        yield


class MigrationSuite(unittest.TestSuite):
    """Start the one independent CLI build while the other regression cases run."""

    def run(self, result, debug=False):
        live = self.live
        with tide.hydrology_sandbox() as root:
            migration_inputs(root, "required")
            before = tide.snapshot(root / "input")
            command = [sys.executable, "-B", str(tide.SCRIPTS / "map_frame.py"),
                       "--build", "--sandbox", str(root)]
            with subprocess.Popen(command, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
                live.build = (root, before, process)
                try:
                    return super().run(result, debug)
                finally:
                    del live.build
                    if process.poll() is None:
                        process.communicate(timeout=125)


class FrameInspection(tide.FrameInspectionCases, unittest.TestCase):
    """Check the template and frame inputs while Impress exports the separate migration."""


def load_tests(loader, tests, pattern):
    cases = [case for group in tests for case in group]
    live = next((case for case in cases if case._testMethodName ==
                 "test_dark_four_by_three_migration_with_real_cell_and_chart_ink"), None)
    if live is None or len(cases) == 1:
        return tests
    cases.remove(live)
    suite = MigrationSuite([*cases, live])
    suite.live = live
    return suite


class EstuaryFit(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = self.build[0] if hasattr(self, "build") else stack.enter_context(tide.hydrology_sandbox())
        self.raw, self.work, self.out = (self.root / name for name in ("input", "app/work", "app/output"))

    def migrate(self, mode="required"):
        migration_inputs(self.root, mode)

    def test_dark_four_by_three_migration_with_real_cell_and_chart_ink(self):
        if hasattr(self, "build"):
            _, before, process = self.build
            _, stderr = process.communicate(timeout=125)
            self.assertEqual(process.returncode, 0, stderr)
            self.assertTrue(all(tide.gate(self.root, step)["passed"] for step in range(1, 5)))
            result = tide.loads(self.out / "result.json")
        else:
            self.migrate()
            before = tide.snapshot(self.raw)
            result = tide.through(self.root, 4)[-1]
        self.assertEqual(tide.snapshot(self.raw), before)
        self.assertEqual((result["render_mode"], result["status"], result["all_present"]),
                         ("libreoffice", "completed", True))
        self.assertEqual(result["autofit_count"], 0)
        self.assertGreater(result["inherited_autofit_count"], 0)
        self.assertIn("ppt/slideMasters/slideMaster1.xml", result["autofit_conflicts"])
        self.assertEqual(result["published_sha256"]["fit.pdf"], tide.sha((self.out / "fit.pdf").read_bytes()))
        self.assertTrue(result["artifact_checks"]["fit.pdf"]["present"])
        frame = tide.gate(self.root, 1)["payload"]
        catalog = frame["layout_catalog"]
        self.assertEqual(len(catalog), len(tide.Presentation(str(self.raw / "design.pptx")).slide_layouts))
        self.assertTrue({"title", "obj", "twoObj", "secHead", "blank"} <= {x["layout_type"] for x in catalog})
        self.assertEqual([x["role"] for x in frame["page_layouts"]], ["cover", "content", "table", "chart"])
        self.assertEqual([x["layout_name"] for x in frame["page_layouts"]],
                         ["Title Slide"] + ["Title and Content"] * 3)
        pptx = self.out / "fit.pptx"
        parts = tide.unpack(pptx)
        template = tide.unpack(self.raw / "design.pptx")
        self.assertEqual({k: v for k, v in template.items() if k.startswith(tide.VAULT)},
                         {k: v for k, v in parts.items() if k.startswith(tide.VAULT)})
        for name, data in parts.items():
            if name.startswith(("ppt/slides/", "ppt/notesSlides/")) and name.endswith(".xml"):
                self.assertFalse(tide.ET.fromstring(data).xpath("//a:normAutofit | //a:spAutoFit", namespaces=NS))
        expected = payloads(tide.unpack(self.raw / "source.pptx"))
        self.assertEqual((len(expected[0]), len(expected[1])), (1, 6))
        self.assertEqual(expected, payloads(parts))
        chart = tide.ET.fromstring(parts["ppt/charts/chart1.xml"])
        self.assertEqual(chart.find("c:spPr/a:solidFill/a:srgbClr", NS).get("val"), tide.DARK)
        deck = tide.Presentation(str(pptx))
        self.assertEqual((deck.slide_width, deck.slide_height), (Inches(10), Inches(7.5)))
        bindings = {s.element.find(".//p:ph", NS).get("type"): s.text for s in deck.slides[0].placeholders}
        self.assertEqual(bindings, {"ctrTitle": "Estuary oxygen", "subTitle": SUBTITLE})
        self.assertIn(READING, [s.text for s in deck.slides[1].shapes if s.has_text_frame])
        self.assertEqual(deck.slides[1].notes_slide.notes_text_frame.text, NOTE)
        sizes, positions = [], []
        for i, slide in enumerate(deck.slides):
            self.assertEqual(slide.slide_layout.name, frame["page_layouts"][i]["layout_name"])
            title = next(s for s in slide.shapes if s.name == "Heading")
            sizes.append(title.text_frame.paragraphs[0].runs[0].font.size.pt)
            positions.append(title.top)
            for shape in slide.shapes:
                if shape.name != "Heading" and (shape.has_table or shape.has_chart or
                                                (shape.has_text_frame and shape.text)):
                    self.assertGreaterEqual(shape.top, title.top + title.height)
        self.assertGreaterEqual(sizes[0], 36)
        self.assertGreaterEqual(sizes[0], max(sizes[1:]))
        self.assertGreaterEqual(sizes[1], 24)
        self.assertEqual(len(set(sizes[1:])), 1)
        self.assertEqual(len(set(positions[1:])), 1)
        audit = tide.loads(self.out / "fit_audit.json")
        self.assertGreater(audit["elapsed_seconds"], 0)
        self.assertEqual(audit["title_hierarchy_anomalies"], [])
        self.assertEqual(audit["quality_summary"]["low_contrast_cells"], 0)
        self.assertEqual(len(audit["render_checks"][2]["ink"]["cell_min_contrast"]), 9)
        self.assertTrue(all(n >= 4.5 for n in audit["render_checks"][2]["ink"]["cell_min_contrast"].values()))
        report = (self.out / "report.md").read_text(encoding="utf-8")
        for phrase in ("Title Slide", "Title and Content", "Bound slots", "Elapsed seconds",
                       "Low contrast cells", "Limits and manual review", "normAutofit"):
            self.assertIn(phrase, report)
        for i, row in enumerate(audit["pages"]):
            self.assertEqual(row["title_pt"], sizes[i])
            self.assertEqual(row["layout_name"], deck.slides[i].slide_layout.name)
            self.assertGreaterEqual(sizes[i], max(row["body_max_pt"] or 0, row["table_max_pt"] or 0) + 4)
        provenance = tide.loads(self.out / "evidence_map.json")["pages"][1]["provenance"]
        self.assertEqual((provenance["source"], provenance["sha256"], provenance["source_page"]),
                         ("source.pptx", before["source.pptx"], 2))
        self.assertTrue(provenance["source_object_ids"])
        self.assertIn("4.25", str(provenance["metrics"]))
        self.assertIn("0.05", str(provenance["metrics"]))
        # Require the expected labels in the actual file as well as in the measurements.
        with tide.pymupdf.open(str(self.out / "fit.pdf")) as doc:
            self.assertEqual(doc.page_count, 4)
            for index, labels in [(2, sum(TABLE, [])), (3, ["Quay", "Mouth", "Ebb", "Flood", "Dissolved oxygen", "mg/L"])]:
                report = result["render_checks"][index]
                self.assertGreaterEqual(report["min_contrast"], 4.5)
                self.assertEqual(report["low_contrast_spans"], [])
                spans = report["ink"]["spans"]
                actual = "".join(doc[index].get_text().split())
                measured = "".join("".join(span["text"].split()) for span in spans)
                for label in labels:
                    self.assertIn("".join(label.split()), actual)
                    self.assertIn("".join(label.split()), measured)
                for span in spans:
                    self.assertGreaterEqual(tide.contrast(span["foreground"].lstrip("#"),
                                                          span["background"].lstrip("#")), 4.5)

    def test_pale_stripe_white_numbers_are_blocked_by_pdf_audit(self):
        with tide.pymupdf.open() as pdf:
            page = pdf.new_page(width=360, height=160)
            for x0, reading, ink in [(10, "4.25", (1, 1, 1)), (180, "6.75", (0, 0, 0))]:
                page.draw_rect((x0, 40, x0 + 160, 100), fill=(208 / 255, 216 / 255, 231 / 255))
                page.insert_text((x0 + 35, 78), reading, fontsize=18, color=ink)
            pdf.save(str(self.root / "stripe.pdf"))
        with tide.pymupdf.open(str(self.root / "stripe.pdf")) as pdf:
            page = pdf[0]
            result = inspect_ink(page, [], strict=False)
            defect, = result["low_contrast_spans"]
            self.assertEqual((defect["page"], defect["text"]), (1, "4.25"))
            self.assertEqual(defect["foreground"].lstrip("#").upper(), "FFFFFF")
            self.assertAlmostEqual(defect["ratio"], tide.contrast("FFFFFF", "D0D8E7"), delta=0.04)
            self.assertEqual(result["min_contrast"], defect["ratio"])
            self.assertTrue(result["issues"])
            with self.assertRaisesRegex(ValueError, "(?i)contrast"):
                inspect_ink(page, [])

    def test_repair_only_the_striped_page_and_compare_real_proof_pixels(self):
        spec = dict(tide.plan(), render="required", ink="FFFFFF", accent="FFFFFF")
        spec["pages"] = spec["pages"][:2]
        tide.through(tide.rig(self.root, spec), 3)
        before = tide.unpack(self.work / "mounted.pptx")
        rendered = []
        def export(command, *args, **kwargs):
            response = synthetic_export(command, *args, stripe=True, **kwargs)
            if "--convert-to" not in command:
                return response
            pdf = Path(command[command.index("--outdir") + 1]) / (Path(command[-1]).stem + ".pdf")
            with tide.pymupdf.open(str(pdf)) as doc:
                rendered.append([tide.sha(page.get_pixmap(dpi=144, alpha=False).samples) for page in doc])
            return response
        # Only the PDF sees the inherited stripe. Stage 3 remains sealed.
        with simulated_office(export):
            result = tide.run(self.root, 4)
        log = result["repair_log"]
        self.assertIn(len(log), (1, 2))
        self.assertEqual(len(rendered), len(log) + 1)
        self.assertEqual(len({hashes[0] for hashes in rendered}), 1)
        self.assertNotEqual(rendered[0][1], rendered[-1][1])
        for attempt in log:
            self.assertEqual(attempt["pages"], [2])
            self.assertTrue(attempt["actions"]["2"])
            self.assertEqual(attempt["unchanged_pages"], [1])
            self.assertTrue(attempt["zero_regression"] and attempt["improved"])
            self.assertEqual(attempt["before"][0]["pixel_sha256"], attempt["after"][0]["pixel_sha256"])
        self.assertLess(log[0]["before"][1]["min_contrast"], 4.5)
        self.assertGreaterEqual(log[-1]["after"][1]["min_contrast"], 4.5)
        self.assertEqual(result["render_checks"][1]["low_contrast_spans"], [])
        final = tide.unpack(self.out / "fit.pptx")
        self.assertEqual(before["ppt/slides/slide1.xml"], final["ppt/slides/slide1.xml"])
        self.assertNotEqual(before["ppt/slides/slide2.xml"], final["ppt/slides/slide2.xml"])
        self.assertEqual(tide.unpack(self.work / "mounted.pptx"), before)
        ledger = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertIn("Verified pages = 1", ledger)
        self.assertIn("explicit #", ledger)

    def test_regression_on_an_untouched_page_invalidates_a_successful_repair(self):
        before = {"pages": [{"page": 1, "pixel_sha256": "unchanged"}, {"page": 2, "pixel_sha256": "pale"}]}
        after = {"pages": [{"page": 1, "pixel_sha256": "shifted"}, {"page": 2, "pixel_sha256": "legible"}]}
        result = compare_renders(before, after, {2: [{"kind": "contrast"}]}, {}, {"2": ["Recolor"]}, 1)
        self.assertTrue(result["improved"])
        self.assertFalse(result["zero_regression"])
        self.assertEqual(result["unchanged_pages"], [1])

    def test_collapsed_heading_is_repaired_and_the_previous_page_stays_identical(self):
        spec = dict(tide.plan(), render="required")
        spec["pages"] = spec["pages"][:2]
        tide.through(tide.rig(self.root, spec), 3)
        def shrink(tree):
            title = tree.xpath("//p:sp[p:nvSpPr/p:cNvPr[@name='Heading']]", namespaces=NS)[0]
            for style in title.findall(".//a:rPr", NS):
                style.set("sz", "1400")
        tide.forged(self.root, "ppt/slides/slide2.xml", shrink)
        with simulated_office(synthetic_export):
            result = tide.run(self.root, 4)
        self.assertEqual(result["title_hierarchy_anomalies"], [])
        entry, = result["repair_log"]
        self.assertEqual(entry["pages"], [2])
        self.assertEqual(entry["before_titles"][0]["title_pt"], 14)
        self.assertTrue(entry["zero_regression"])
        self.assertGreaterEqual(result["pages"][1]["title_pt"], 24)
        self.assertEqual(entry["before"][0]["pixel_sha256"], entry["after"][0]["pixel_sha256"])
        self.assertNotEqual(entry["before"][1]["pixel_sha256"], entry["after"][1]["pixel_sha256"])

    def test_first_delivery_rolls_back_after_late_contract_failure(self):
        tide.through(tide.rig(self.root, required={"required": ["signed_off"]}), 3)
        result = tide.run(self.root, 4, False)
        self.assertEqual(result["needs_agent_mapping"], ["signed_off"])
        self.assertFalse(result["all_present"])
        self.assertEqual(set(tide.snapshot(self.out)), {"result.json"})
        self.assertTrue(result["candidate_checks"]["fit.pptx"]["present"])
        self.assertTrue((self.work / "mounted.pptx").is_file())

    def test_axis_units_cannot_drift_during_an_allowed_recolor(self):
        self.migrate("wireframe")
        tide.through(self.root, 3)
        def change_units(tree):
            tree.find(".//c:valAx/c:title//a:t", NS).text = "mg/mL"
        tide.forged(self.root, "ppt/charts/chart1.xml", change_units)
        result = tide.run(self.root, 4, False)
        self.assertIn("cache", str(result["uncertainty"]))
        self.assertFalse((self.out / "fit.pptx").exists())

    def test_exact_contract_names_and_serial_timeout_modes(self):
        base = tide.plan()
        base.pop("product")
        base["pages"] = base["pages"][:1]
        names = ["presentation.pptx", "final proof.pdf"]
        case = {"required_files": names, "deck_pdf": names[1], "allowed_files": [*names, "result.json"]}
        root = tide.rig(self.root / "delivery", dict(base, render="required"), required=case)
        with simulated_office(synthetic_export):
            result = tide.through(root, 4)[-1]
        self.assertEqual(tide.gate(root, 1)["payload"]["plan"]["product"], names[0])
        self.assertEqual(result["deck_pdf"], names[1])
        self.assertEqual(set(tide.snapshot(root / "app/output")), set(case["allowed_files"]))
        self.assertEqual(set(result["published_sha256"]), set(names))
        for name in names:
            self.assertEqual(result["artifact_checks"][name]["sha256"], result["published_sha256"][name])
        launch = subprocess.run
        for mode in ("auto", "required"):
            with self.subTest(mode=mode):
                root = tide.rig(self.root / mode, dict(base, render=mode), required={"required_files": names[:1]})
                tide.through(root, 3)
                profiles = []
                def delay(command, *args, **kwargs):
                    if "--convert-to" not in command:
                        return launch(command, *args, **kwargs)
                    profiles.append(next(s for s in command if s.startswith("-env:UserInstallation=file:")))
                    self.assertEqual(kwargs["timeout"], 1)
                    raise subprocess.TimeoutExpired(command, kwargs["timeout"])
                with patch.dict(os.environ, SOFFICE_TIMEOUT="1"), simulated_office(delay):
                    result = tide.run(root, 4, mode == "auto")
                self.assertEqual(len(profiles), 1)
                target = root / "app/output" / names[0]
                if mode == "auto":
                    self.assertEqual(result["render_mode"], "wireframe")
                    self.assertIn("LibreOffice", result["preview_limitations"])
                    self.assertIn("1 second", str(result["warnings"]))
                    self.assertEqual(len(tide.Presentation(str(target)).slides), 1)
                    self.assertEqual(target.read_bytes(), (root / "app/work/mounted.pptx").read_bytes())
                else:
                    self.assertFalse(target.exists())
                    self.assertIn("1 second", str(result["uncertainty"]))

    def test_paper_inventory_provenance_and_two_native_columns(self):
        provenance = {"file": "field.pdf", "page": 2, "figure": "Fig. 2", "table": "Table 1",
                      "conditions": "Ebb tide, 21.6 °C", "uncertainty": "±0.05 mg/L"}
        page = {"title": "Survey transect and samples", "provenance": provenance,
                "exhibits": [{"picture": "delta"}, {"table": {"head": ["Station", "DO (mg/L)"],
                             "body": [["007", "4.25"], ["019", "6.75"]], "style": "zebra",
                             "header_fill": "14314C", "row_fill": "D0D8E7", "stripe_fill": "244E60"}}]}
        spec = dict(tide.plan(), pages=[page])
        tide.rig(self.root, spec, external=True)
        with tide.pymupdf.open() as pdf:
            pdf.new_page().insert_text((36, 72), "Monitoring the estuary", fontsize=20)
            leaf = pdf.new_page()
            leaf.insert_text((36, 72), "Fig. 2 Tidal transect", fontsize=14)
            leaf.insert_text((36, 98), "At station 007, oxygen was 4.25 mg/L.", fontsize=12)
            pdf.save(str(self.raw / "field.pdf"))
        (self.raw / "analysis.md").write_text("# Estuary\n## Results\nTable 1 Oxygen\n6.75 mg/L\n", encoding="utf-8")
        (self.raw / "transect.txt").write_text("图 3 采样断面\n表 2 水深\n深度 2.37 m", encoding="utf-8")
        (self.raw / "paper.tex").write_text(r"\section{Field results}" + "\n" + r"\caption{Figure 4 Reaches}" +
                                            "\nOxygen: 4.25 mg/L", encoding="utf-8")
        before = tide.snapshot(self.raw)
        proc = tide.run_stage_cli(self.root, tide.SCRIPTS / "map_frame.py",
                                  ["--inspect", "--sandbox", str(self.root)])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        inventory = tide.loads(self.work / "delta.starter.json")["document_sources"]
        docs = {item["file"]: item for item in inventory}
        self.assertTrue({"field.pdf", "analysis.md", "transect.txt", "paper.tex"} <= set(docs))
        self.assertEqual(docs["field.pdf"]["page_count"], 2)
        self.assertIn((2, "Results"), [(item["level"], item["text"]) for item in docs["analysis.md"]["headings"]])
        self.assertIn("Fig. 2", str(docs["field.pdf"]["captions"]))
        self.assertIn("Table 1", str(docs["analysis.md"]["captions"]))
        self.assertIn("图 3", str(docs["transect.txt"]["captions"]))
        self.assertIn("Field results", str(docs["paper.tex"]["headings"]))
        self.assertIn("4.25 mg/L", str(docs["field.pdf"]["measurements"]))
        digest = (self.work / "delta_digest.md").read_text(encoding="utf-8")
        for fragment in ("field.pdf", "Fig. 2", "4.25 mg/L", "Table 1", "6.75 mg/L"):
            self.assertIn(fragment, digest)
        self.assertFalse((self.work / "gate-1.json").exists())
        result = tide.through(self.root, 4)[-1]
        self.assertEqual(tide.snapshot(self.raw), before)
        row, = tide.loads(self.out / "evidence_map.json")["pages"]
        self.assertEqual(row["provenance"], provenance)
        self.assertEqual([obj["kind"] for obj in row["exhibits"]], ["picture", "table"])
        self.assertEqual((result["picture_count"], result["table_count"]), (1, 1))
        self.assertIn(row["layout_name"], ("Two Content", "Comparison"))
        deck = tide.Presentation(str(self.out / "fit.pptx"))
        slide = deck.slides[0]
        photo, = [s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
        grid, = [s for s in slide.shapes if s.has_table]
        self.assertLessEqual(photo.left + photo.width, grid.left)
        self.assertAlmostEqual(photo.width / photo.height, 600 / 180, places=4)
        self.assertEqual(photo.image.blob, (self.raw / "reach.png").read_bytes())
        fills = set()
        for cell in grid.element.findall(".//a:tc", NS):
            bg = cell.find("a:tcPr/a:solidFill/a:srgbClr", NS).get("val")
            fg = cell.find(".//a:rPr/a:solidFill/a:srgbClr", NS).get("val")
            fills.add(bg)
            self.assertGreaterEqual(tide.contrast(fg, bg), 4.5)
        self.assertEqual(fills, {"14314C", "D0D8E7", "244E60"})
        self.assertIsNone(grid.element.find(".//a:tableStyleId", NS))

    def test_superscripts_subscripts_notes_and_one_row_banner_survive(self):
        tide.rig(self.root, dict(TRANSFER, render="wireframe"))
        source = tide.Presentation()
        cover = source.slides.add_slide(source.slide_layouts[0])
        cover.shapes.title.text = "Nitrate in channel water"
        page = source.slides.add_slide(source.slide_layouts[1])
        page.shapes.title.text = "Measured area and nitrate"
        values = [("Area 56 m", None), ("2", "30000"), (" and NO", None), ("3", "-25000"),
                  ("−", "30000"), (" at 7.2 mg·L", None), ("−1", "30000")]
        def fill(frame, content):
            paragraph = frame.paragraphs[0]
            for value, baseline in content:
                run = paragraph.add_run()
                run.text = value
                if baseline:
                    run._r.get_or_add_rPr().set("baseline", baseline)
            return paragraph
        fill(page.placeholders[1].text_frame, values).level = 1
        band = page.shapes.add_table(1, 2, *map(Inches, [1, 4, 8, 1])).table
        band.cell(0, 0).text = "Station 007"
        fill(band.cell(0, 1).text_frame, [("2.1 × 10", None), ("−3", "30000"), (" mg/L", None)])
        fill(page.notes_slide.notes_text_frame, [("Repeat at 3.2 mg·L", None), ("−1", "30000")])
        source.save(str(self.raw / "source.pptx"))
        tide.through(self.root, 4)
        before, after = [tide.unpack(p) for p in (self.raw / "source.pptx", self.out / "fit.pptx")]
        def runs(root):
            return [(r.findtext("a:t", namespaces=NS), r.find("a:rPr", NS).get("baseline"))
                    for r in root.findall(".//a:r", NS) if r.find("a:rPr", NS) is not None
                    and r.find("a:rPr", NS).get("baseline")]
        for prefix in ("ppt/slides/", "ppt/notesSlides/"):
            def baseline_records(parts):
                return [item for name, data in parts.items() if name.startswith(prefix) and name.endswith(".xml")
                        for item in runs(tide.ET.fromstring(data))]
            self.assertTrue(baseline_records(before))
            self.assertEqual(baseline_records(before), baseline_records(after))
        migrated = tide.Presentation(str(self.out / "fit.pptx")).slides[1]
        body, = [s for s in migrated.shapes if s.has_text_frame and "Area 56" in s.text]
        self.assertEqual(body.text, "".join(value for value, _ in values))
        self.assertEqual(body.text_frame.paragraphs[0].level, 1)
        table, = [s.table for s in migrated.shapes if s.has_table]
        self.assertEqual(len(table.rows), 1)
        self.assertEqual([cell.text for cell in table.rows[0].cells], ["Station 007", "2.1 × 10−3 mg/L"])
        self.assertEqual(migrated.notes_slide.notes_text_frame.text, "Repeat at 3.2 mg·L−1")
        def change_exponent(tree):
            tree.find(".//a:rPr[@baseline]", NS).set("baseline", "-15000")
        tide.forged(self.root, "ppt/slides/slide2.xml", change_exponent)
        tide.run(self.root, 4, False)

    def test_rejects_relinked_layout_and_a_foreign_native_slot(self):
        self.migrate("wireframe")
        tide.through(self.root, 3)
        def change_layout(tree):
            rel = next(rel for rel in tree if rel.get("Type").endswith("/slideLayout"))
            rel.set("Target", "../slideLayouts/slideLayout7.xml")
        def change_slot(tree):
            tree.find(".//p:ph", NS).set("idx", "789")
        for folder, part, change in (("layout", "ppt/slides/_rels/slide2.xml.rels", change_layout),
                                     ("slot", "ppt/slides/slide2.xml", change_slot)):
            with self.subTest(fault=folder):
                target = self.root / folder
                tide.shutil.copytree(self.raw, target / "input")
                tide.shutil.copytree(self.root / "app", target / "app")
                tide.forged(target, part, change)
                tide.run(target, 4, False)
                self.assertFalse((target / "app/output/fit.pptx").exists())

    def test_rejects_modified_source_chart_values_even_with_original_workbook(self):
        self.migrate("wireframe")
        tide.through(self.root, 3)
        def drift(tree):
            tree.find(".//c:ser/c:val//c:pt/c:v", NS).text = "9.91"
        tide.forged(self.root, "ppt/charts/chart1.xml", drift)
        tide.run(self.root, 4, False)

    def test_rejects_an_untraceable_claim_and_a_third_exhibit(self):
        for i, page in enumerate(({"title": "Tidal discharge", "provenance": {"file": "missing.pdf", "page": 2}},
                                  {"title": "Station locations", "exhibits": [{"picture": "delta"}] * 3})):
            with self.subTest(index=i):
                root = tide.rig(self.root / str(i), dict(tide.plan(), pages=[page]))
                tide.refuse(root)
                self.assertFalse((root / "app/output/fit.pptx").exists())

    def test_two_native_charts_get_independent_workbook_checks(self):
        def gauge(station, values):
            return {"chart": {"type": "line", "categories": ["Flood", "Ebb"], "unit": "mg/L",
                              "series": [{"name": station, "values": values}]}}
        exhibits = [gauge("Quay", [5.34, 4.25]), gauge("Mouth", [7.17, 6.75])]
        spec = dict(tide.plan(), pages=[{"title": "DO by phase", "exhibits": exhibits}])
        result = tide.through(tide.rig(self.root, spec), 4)[-1]
        self.assertEqual(result["chart_count"], 2)
        charts = [item["chart"] for item in result["pages"][0]["exhibits"]]
        self.assertEqual([chart["checked_cells"] for chart in charts], [5, 5])
        self.assertEqual(len({chart["workbook_sha256"] for chart in charts}), 2)
        self.assertEqual(len({chart["workbook"] for chart in charts}), 2)
        self.assertEqual([chart["series"] for chart in charts], [item["chart"]["series"] for item in exhibits])
        def drift(tree):
            tree.find(".//c:ser/c:cat//c:pt/c:v", NS).text = "Not sampled"
        tide.forged(self.root, charts[1]["chart_part"], drift)
        tide.run(self.root, 4, False)

    def test_short_section_and_quantified_title_have_distinct_layouts(self):
        tide.rig(self.root, dict(TRANSFER, render="wireframe"))
        source = tide.Presentation()
        cover = source.slides.add_slide(source.slide_layouts[6])
        for x, y, label, size in [(2, 4, SUBTITLE, 18), (2, 2, "Salinity profiles", 40)]:
            box = cover.shapes.add_textbox(*map(Inches, [x, y, 6, 1]))
            box.text = label
            box.text_frame.paragraphs[0].runs[0].font.size = Pt(size)
        for text in ("Results", "DO reached 4.25 mg/L", "Dissolved oxygen (mg/L)", "流量（m³/s）"):
            source.slides.add_slide(source.slide_layouts[2]).shapes.title.text = text
        source.save(str(self.raw / "source.pptx"))
        tide.run(self.root, 1)
        payload = tide.gate(self.root, 1)["payload"]
        self.assertEqual([x["role"] for x in payload["page_layouts"]], ["cover", "section"] + ["content"] * 3)
        self.assertEqual([x["layout_name"] for x in payload["page_layouts"]],
                         ["Title Slide", "Section Header"] + ["Title and Content"] * 3)
        intro = payload["plan"]["pages"][0]
        self.assertEqual((intro["title"], intro["subtitle"]), ("Salinity profiles", SUBTITLE))
        self.assertEqual(intro["lines"], [])


if __name__ == "__main__":
    unittest.main()
