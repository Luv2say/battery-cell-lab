import sys; sys.dont_write_bytecode = True

from contextlib import ExitStack
from io import BytesIO
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from lxml import etree as XML
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import PP_PLACEHOLDER as PH
from pptx.opc.constants import CONTENT_TYPE as CT
from pptx.util import Inches, Pt

from tests.test_channel import ROOT, dump, hashes, load, package, run_stage_cli, unpack

OFFICE = any(shutil.which(name) for name in ("soffice.com", "soffice.exe", "libreoffice", "soffice"))
PUBLIC_CONTRACT = ["case_id", "status", "editable_source", "export_artifact", "content_map",
                   "compliance_checks", "exceptions"]


def _make_png(width, height, color):
    buf = BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_jpg(width, height, color):
    buf = BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="JPEG", quality=92)
    return buf.getvalue()


def _make_low_contrast_footer_template(path, dark_cover=False):
    """Build a 4:3 POTX template with a low-contrast title color and valid footer placeholders."""
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(10), Inches(7.5)
    # Add an explicit in-bounds FOOTER placeholder onto layout 1 (Title and Content).
    layout1 = deck.slide_layouts[1]
    sp_tree = layout1.shapes._spTree
    p_ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
    a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
    ftr = XML.SubElement(sp_tree, f"{{{p_ns}}}sp")
    nv = XML.SubElement(ftr, f"{{{p_ns}}}nvSpPr")
    XML.SubElement(nv, f"{{{p_ns}}}cNvPr", id="99", name="Footer Placeholder 99")
    XML.SubElement(nv, f"{{{p_ns}}}cNvSpPr")
    nvpr = XML.SubElement(nv, f"{{{p_ns}}}nvPr")
    XML.SubElement(nvpr, f"{{{p_ns}}}ph", type="ftr", sz="quarter", idx="11")
    sppr = XML.SubElement(ftr, f"{{{p_ns}}}spPr")
    xfrm = XML.SubElement(sppr, f"{{{a_ns}}}xfrm")
    XML.SubElement(xfrm, f"{{{a_ns}}}off", x=str(int(Inches(0.5))), y=str(int(Inches(7.0))))
    XML.SubElement(xfrm, f"{{{a_ns}}}ext", cx=str(int(Inches(5.0))), cy=str(int(Inches(0.35))))
    geom = XML.SubElement(sppr, f"{{{a_ns}}}prstGeom", prst="rect")
    XML.SubElement(geom, f"{{{a_ns}}}avLst")
    tx = XML.SubElement(ftr, f"{{{p_ns}}}txBody")
    XML.SubElement(tx, f"{{{a_ns}}}bodyPr")
    XML.SubElement(tx, f"{{{a_ns}}}lstStyle")
    para = XML.SubElement(tx, f"{{{a_ns}}}p")
    run = XML.SubElement(para, f"{{{a_ns}}}r")
    tok = XML.SubElement(run, f"{{{a_ns}}}t")
    tok.text = "Annual Symposium 2026"
    if dark_cover:
        deck.slide_layouts[0].background.fill.solid()
        deck.slide_layouts[0].background.fill.fore_color.rgb = RGBColor.from_string("102234")
    # Add a retired sample slide that must be stripped.
    sample = deck.slides.add_slide(deck.slide_layouts[0])
    sample.shapes.title.text = "RETIRED TEMPLATE SAMPLE"
    sample.shapes.add_picture(BytesIO(_make_png(80, 40, "#445566")), Inches(1), Inches(1))
    buf = BytesIO()
    deck.save(buf)
    parts = unpack(buf)
    # Force a low-contrast inherited theme dk1 color (#9AA8B5 on #FFFFFF -> ~2.4:1 < 4.5:1).
    theme = "ppt/theme/theme1.xml"
    parts[theme] = parts[theme].replace(b'lastClr="000000"', b'lastClr="9AA8B5"')
    if path.suffix.lower() == ".potx":
        ct = "[Content_Types].xml"
        parts[ct] = parts[ct].replace(CT.PML_PRESENTATION_MAIN.encode(), CT.PML_TEMPLATE_MAIN.encode())
    path.write_bytes(package(parts))


def _make_pdf(path, page_texts):
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    doc = pymupdf.open()
    try:
        for text in page_texts:
            page = doc.new_page(width=595, height=842)
            page.insert_text((48, 72), text, fontsize=11)
        doc.save(str(path))
    finally:
        doc.close()


class AcademicDeckSuite(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        self.root = Path(cleanup.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.raw = self.root / "input"
        self.work = self.root / "app/work"
        self.out = self.root / "app/output"
        self.raw.mkdir(parents=True)

    def run_cli(self, flag, rc=0, office=False):
        before = hashes(self.raw)
        env = {} if office else {"PATH": ""}
        with patch.dict(os.environ, env):
            proc = run_stage_cli(self.root, ROOT / "scripts/inventory_deck.py",
                                 ["--sandbox", str(self.root), flag])
        self.assertEqual(proc.returncode, rc, (proc.stdout, proc.stderr))
        self.assertEqual(before, hashes(self.raw))
        return load(self.out / "result.json") if flag == "--build" else None

    def test_low_contrast_dark_template_preserves_footer_and_renders_rich_cards(self):
        _make_low_contrast_footer_template(self.raw / "conference.potx", dark_cover=True)
        dump(self.raw / "case.json", {"case_id": "CONF-2026-01",
                                      "output_contract": PUBLIC_CONTRACT if OFFICE else []})
        self.run_cli("--inspect")
        plan = {
            "mode": "new",
            "product": "presentation.pptx",
            "target_template": "conference.potx",
            "render": "auto",
            "target_duration_minutes": 4,
            "pages": [
                {
                    "title": "Sparse Routing Accelerates Folding",
                    "subtitle": "Oral Talk · Molecular ML Track",
                    "lines": ["Research Team · Systems Lab"],
                    "source_note": "Manuscript P1–P8",
                    "notes": "Welcome everyone. Today we examine sparse routing efficiency on long protein chains."
                },
                {
                    "title": "Latency drops 3.4x while preserving Cohort B accuracy",
                    "layout_index": 1,
                    "metrics": [
                        {"value": "3.4x", "label": "Speedup", "note": "A100 median"},
                        {"value": "93.6%", "label": "Accuracy", "note": "Cohort B"},
                        {"value": "0.94", "label": "Test AUC", "note": "n=120"}
                    ],
                    "bullets": [
                        "**Quadratic avoided:** routing caps attention span at 4k tokens.",
                        "**Drop-in weights:** zero fine-tuning required on baseline checkpoints.",
                        "**Memory saved:** peak VRAM falls from 38 GB to 14 GB.",
                        "**Calibration steady:** ECE remains 0.021 across five seeds.",
                        "**Caveat noted:** overhead appears below 512 residues."
                    ],
                    "takeaway": "Sparse routing matches dense accuracy with one-third the latency.",
                    "source_note": "Source: benchmark table, 5 seeds",
                    "notes": "Focus on the three headline cards first.\nNote the short-sequence limitation below 512 residues."
                },
                {
                    "title": "Runtime scales linearly across sequence lengths",
                    "layout_index": 1,
                    "chart": {
                        "kind": "line",
                        "unit": "Latency (ms)",
                        "categories": ["1k", "2k", "4k", "8k"],
                        "series": [
                            {"name": "Dense (ms)", "values": [42, 118, 390, 1420]},
                            {"name": "Sparse (ms)", "values": [38, 64, 115, 240]}
                        ]
                    },
                    "lines": ["**4k milestone:** 390 ms down to 115 ms."],
                    "notes": "Each curve reflects the median of five independent runs."
                },
                {
                    "title": "Strengths versus open methodological limits",
                    "layout_index": 1,
                    "columns": [
                        {"heading": "Validated Gains", "lines": ["**Speed:** 3.4x median reduction.", "**Stability:** zero divergence."]},
                        {"heading": "Open Limits", "lines": ["**Short chains:** minor router cost.", "**Wet-lab:** pending validation."]}
                    ],
                    "notes": "We conclude by contrasting validated speedups with two remaining limitations."
                }
            ]
        }
        dump(self.work / "revision.json", plan)
        result = self.run_cli("--build", office=OFFICE)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["contract_valid"] and result["all_present"])
        # Inherited low-contrast template must be reported honestly without aborting Stage 4.
        self.assertFalse(result["contrast_passed"])
        self.assertGreater(result["contrast"]["below_threshold"], 0)
        delivered = self.out / "presentation.pptx"
        deck = Presentation(str(delivered))
        self.assertEqual(len(deck.slides), 4)
        # Verify template layout FOOTER placeholder preserved intact on layout 1 slides.
        layout2_ph_types = {s.placeholder_format.type for s in deck.slides[1].slide_layout.placeholders}
        self.assertIn(PH.FOOTER, layout2_ph_types)
        # Verify **bold lead-in:** rendered as real bold runs with zero literal "**".
        all_text = "\n".join(s.text for sl in deck.slides for s in sl.shapes if s.has_text_frame)
        self.assertNotIn("**", all_text)
        bold_runs = [r.text for s in deck.slides[1].shapes if s.has_text_frame
                     for p in s.text_frame.paragraphs for r in p.runs if r.font.bold]
        self.assertTrue(any("Quadratic avoided:" in t for t in bold_runs))
        # Verify zero sample leaks.
        with ZipFile(delivered) as archive:
            self.assertFalse(any(b"RETIRED TEMPLATE SAMPLE" in archive.read(n) for n in archive.namelist()))
            self.assertFalse(any(n.startswith("ppt/media/") for n in archive.namelist()))
        if OFFICE:
            self.assertEqual(result["editable_source"], "presentation.pptx")
            self.assertEqual(result["export_artifact"], "presentation.pdf")
            self.assertEqual(result["deck_pdf"], "presentation.pdf")
            self.assertTrue((self.out / "presentation.pdf").read_bytes().startswith(b"%PDF-"))
            try:
                import pymupdf
            except ImportError:
                import fitz as pymupdf
            with pymupdf.open(str(self.out / "presentation.pdf")) as doc:
                self.assertEqual(len(doc), 4)
                self.assertIn("Sparse Routing", doc[0].get_text())

    def test_cross_domain_claims_english_dimensionless_and_pdf_locator(self):
        _make_pdf(self.raw / "paper.pdf", [
            "Method A achieved 93.6% accuracy and 85% recall on Cohort B (n=120). Held-out test AUC = 0.94.",
            "Baseline latency was 390 ms versus 115 ms for Sparse Routing (3.4x speedup)."
        ])
        dump(self.raw / "case.json", {"case_id": "CLAIM-PDF-02", "output_contract": []})
        self.run_cli("--inspect")
        inv = load(self.work / "inventory.json")
        self.assertEqual(inv["pdf_sources"][0]["page_count"], 2)
        self.assertEqual(inv["pdf_sources"][0]["pages"][0]["locator"], "P1")
        self.assertIn("93.6% accuracy", inv["pdf_sources"][0]["pages"][0]["text"])
        plan = {
            "mode": "new",
            "render": "wireframe",
            "pages": [
                {
                    "title": "Method A achieves 93.6% accuracy on Cohort B",
                    "lines": ["Cohort B accuracy is 93.6% with held-out AUC = 0.94; Sparse Routing reaches 115 ms latency."]
                }
            ],
            "claims": [
                {"page": 1, "metric": "accuracy", "subject": "Cohort B", "timepoint": "", "value": 93.6,
                 "unit": "%", "comparator": "=", "denominator": "", "source_file": "paper.pdf",
                 "locator": "P1", "quote": "Method A achieved 93.6% accuracy and 85% recall on Cohort B (n=120)."},
                {"page": 1, "metric": "AUC", "subject": "held-out", "timepoint": "", "value": 0.94,
                 "unit": "", "comparator": "=", "denominator": "", "source_file": "paper.pdf",
                 "locator": "P1", "quote": "Held-out test AUC = 0.94."},
                {"page": 1, "metric": "latency", "subject": "Sparse Routing", "timepoint": "", "value": 115,
                 "unit": "ms", "comparator": "=", "denominator": "", "source_file": "paper.pdf",
                 "locator": "P2", "quote": "115 ms for Sparse Routing"}
            ]
        }
        dump(self.work / "revision.json", plan)
        result = self.run_cli("--build")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["factual_verification_status"], "verified")
        # Swapping 85% recall into an 85% accuracy claim in the same sentence MUST block!
        bad_plan = dict(plan)
        bad_plan["pages"] = [{"title": "Cohort B results", "lines": ["Cohort B accuracy is 85%."]}]
        bad_plan["claims"] = [
            {"page": 1, "metric": "accuracy", "subject": "Cohort B", "timepoint": "", "value": 85,
             "unit": "%", "comparator": "=", "denominator": "", "source_file": "paper.pdf",
             "locator": "P1", "quote": "Method A achieved 93.6% accuracy and 85% recall on Cohort B (n=120)."}
        ]
        dump(self.work / "revision.json", bad_plan)
        failed = self.run_cli("--build", rc=2)
        self.assertEqual(failed["factual_verification_status"], "mismatch_detected")
        audit = load(self.work / "revision_audit.json")
        self.assertEqual(audit["claims"][0]["reason"], "metric_mismatch")

    def test_image_and_embedded_deck_media_adaptation_preserves_aspect_ratio(self):
        # 1) Standalone wide figure (AR 3.0)
        (self.raw / "wide_plot.png").write_bytes(_make_png(1200, 400, "#1D6F8A"))
        # 2) Starting deck with an embedded tall JPEG figure (AR 0.5)
        start = Presentation()
        s0 = start.slides.add_slide(start.slide_layouts[6])
        s0.shapes.add_textbox(Inches(0.5), Inches(0.4), Inches(8), Inches(0.8)).text = "Original diagram"
        s0.shapes.add_picture(BytesIO(_make_jpg(400, 800, "#8A3B1D")), Inches(1), Inches(1.5), height=Inches(4))
        start.save(str(self.raw / "starting-deck.pptx"))
        # 3) Target template
        _make_low_contrast_footer_template(self.raw / "target-template.pptx")
        dump(self.raw / "case.json", {"case_id": "ADAPT-FIG-03", "output_contract": []})
        self.run_cli("--inspect")
        starter = load(self.work / "tidal.starter.json")
        self.assertEqual(starter["image_sources"][0]["aspect_ratio"], 3.0)
        embedded_ref = starter["deck_media"]["starting-deck.pptx"][0]["ref"]
        self.assertTrue(embedded_ref.startswith("starting-deck.pptx!ppt/media/"))
        plan = {
            "mode": "new",
            "template": "target-template.pptx",
            "render": "wireframe",
            "pages": [
                {
                    "title": "Wide benchmark plot preserves aspect ratio",
                    "layout_index": 1,
                    "figure": {"path": "/input/wide_plot.png", "caption": "Fig. 1: Wide throughput curve"},
                    "lines": ["**No stretching:** contain-fit keeps exact 3:1 ratio."]
                },
                {
                    "title": "Carried-over vertical figure from starting deck",
                    "layout_index": 1,
                    "image": {"path": embedded_ref, "caption": "Fig. 2: Carried-over vertical diagram"},
                    "lines": ["**Lossless reuse:** copied directly from source ppt/media."]
                }
            ]
        }
        dump(self.work / "revision.json", plan)
        result = self.run_cli("--build")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["image_aspect_check"]["checked"], 2)
        self.assertLess(result["max_aspect_error"], 0.01)
        self.assertTrue(result["bounds_check"]["passed"])
        deck = Presentation(str(self.out / "revised.pptx"))
        self.assertEqual(sum(1 for sl in deck.slides for sh in sl.shapes if sh._element.tag.endswith("}pic")), 2)

    def test_deep_edit_ops_and_append_pages_keep_untouched_slides_byte_locked(self):
        (self.raw / "new_fig.png").write_bytes(_make_png(900, 450, "#1F7A6E"))
        (self.raw / "replace_fig.jpg").write_bytes(_make_jpg(600, 600, "#7A421F"))
        src = Presentation()
        # Slide 1: grouped child textbox + standalone textbox
        s1 = src.slides.add_slide(src.slide_layouts[6])
        grp = s1.shapes.add_group_shape()
        child_tb = grp.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(4.0), Inches(0.9))
        child_tb.text = "Draft metric 81.0%"
        main_tb = s1.shapes.add_textbox(Inches(0.5), Inches(2.0), Inches(4.0), Inches(1.5))
        main_tb.text = "Original summary block"
        # Slide 2: chart with chart title + existing notes + existing picture
        s2 = src.slides.add_slide(src.slide_layouts[6])
        cd = CategoryChartData()
        cd.categories = ["Base", "New"]
        cd.add_series("Accuracy (%)", (78.0, 81.0))
        ch_shape = s2.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.5), Inches(0.8),
                                       Inches(4.8), Inches(4.0), cd)
        ch_shape.chart.has_title = True
        ch_shape.chart.chart_title.text_frame.text = "Accuracy 81.0%"
        pic = s2.shapes.add_picture(BytesIO(_make_png(800, 400, "#334455")), Inches(5.6), Inches(1.0),
                                    width=Inches(3.6), height=Inches(1.8))
        s2.notes_slide.notes_text_frame.text = "Old script cites 81.0%."
        # Slide 3: completely untouched slide (must stay byte-identical!)
        s3 = src.slides.add_slide(src.slide_layouts[6])
        s3.shapes.add_textbox(Inches(1.0), Inches(1.0), Inches(7.0), Inches(1.0)).text = "Untouched reference slide"
        src.save(str(self.raw / "starting.pptx"))
        orig_parts = unpack(self.raw / "starting.pptx")

        dump(self.raw / "case.json", {"case_id": "DEEP-EDIT-04", "output_contract": []})
        self.run_cli("--inspect")
        plan = {
            "mode": "edit",
            "source": "starting.pptx",
            "render": "wireframe",
            "order": [1, 2, 3],
            "changes": [
                {"op": "replace", "page": 1, "shape_id": child_tb.shape_id, "before": "81.0%", "after": "93.6%"},
                {"op": "set_text", "page": 1, "shape_id": main_tb.shape_id,
                 "text": "**Revised finding:** Accuracy reached 93.6%\n**Sample:** n = 120"},
                {"op": "image", "page": 1, "path": "new_fig.png", "box": [0.52, 0.20, 0.43, 0.62],
                 "caption": "Fig. 1: New ablation curve"},
                {"op": "chart", "page": 2, "shape_id": ch_shape.shape_id,
                 "categories": ["Base", "New"], "series": [{"name": "Accuracy (%)", "values": [78.0, 93.6]}]},
                {"op": "chart_title", "page": 2, "shape_id": ch_shape.shape_id,
                 "before": "81.0%", "after": "93.6%"},
                {"op": "image", "page": 2, "shape_id": pic.shape_id, "path": "replace_fig.jpg"},
                {"op": "notes", "page": 2, "replace_all": "Updated script confirms 93.6% accuracy.\nLimitations noted."}
            ],
            "append_pages": [
                {
                    "title": "Appended summary and limitations",
                    "metrics": [{"value": "93.6%", "label": "Final accuracy"}],
                    "takeaway": "All metrics synchronized across charts, captions, and notes.",
                    "notes": "Closing slide appended cleanly after original content."
                }
            ]
        }
        dump(self.work / "revision.json", plan)
        result = self.run_cli("--build")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["page_count"], 4)
        self.assertEqual(result["stale_value_findings"], [])
        self.assertLess(result["max_aspect_error"], 0.01)
        delivered = unpack(self.out / "revised.pptx")
        # Untouched Slide 3 must be 100% byte-identical!
        self.assertEqual(delivered["ppt/slides/slide3.xml"], orig_parts["ppt/slides/slide3.xml"])
        deck = Presentation(str(self.out / "revised.pptx"))
        self.assertEqual(len(deck.slides), 4)
        self.assertEqual(deck.slides[1].notes_slide.notes_text_frame.text,
                         "Updated script confirms 93.6% accuracy.\nLimitations noted.")
        self.assertEqual(deck.slides[3].notes_slide.notes_text_frame.text,
                         "Closing slide appended cleanly after original content.")

    def test_public_contract_presentation_pptx_open_delivery_and_time_budget(self):
        contract = {"editable_source": "presentation.pptx",
                    "export_artifact": {"type": "file", "required": False, "value": "presentation.pdf"},
                    "content_map": "content_map.json", "slide_plan": "slide_plan.json"}
        dump(self.raw / "case.json", {"case_id": "PUB-CONTRACT-05", "output_contract": contract})
        self.run_cli("--inspect")
        plan = {
            "mode": "new",
            "product": "presentation.pptx",
            "render": "wireframe",
            "target_duration_minutes": 1.0,
            "pages": [
                {
                    "title": "Academic Talk Title",
                    "subtitle": "Benchmark Conference 2026",
                    "lines": ["Author Group"],
                    "notes": "Good afternoon everyone. Today we summarize our core benchmark results in one minute."
                },
                {
                    "title": "Proposed method improves F1 by 4.2 points",
                    "lines": ["**Precision:** 94.1% across held-out folds.", "**Recall:** 92.8% under domain shift."],
                    "notes": "Across held-out folds, precision reaches 94.1 percent and recall stays robust under domain shift."
                }
            ]
        }
        dump(self.work / "revision.json", plan)
        result = self.run_cli("--build", office=False)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["editable_source"], "presentation.pptx")
        self.assertEqual(result["slide_plan"], "slide_plan.json")
        for fname in ("presentation.pptx", "slide_plan.json", "overview.png", "speaker_notes.md",
                      "evidence_map.json", "content_map.json", "change_log.md", "report.md"):
            self.assertTrue((self.out / fname).is_file(), fname)
        slide_plan = load(self.out / "slide_plan.json")
        self.assertEqual(len(slide_plan["slides"]), 2)
        self.assertEqual(slide_plan["time_budget"]["target_seconds"], 60.0)
        self.assertGreater(slide_plan["time_budget"]["estimated_seconds"], 10.0)
        report_md = (self.out / "report.md").read_text(encoding="utf-8")
        self.assertNotIn("Tidal monitoring", report_md)
        self.assertNotIn("hydrological", report_md)
        # Tight target duration emits a non-blocking pacing warning without crashing.
        plan["target_duration_minutes"] = 0.05
        dump(self.work / "revision.json", plan)
        paced = self.run_cli("--build", office=False)
        self.assertTrue(paced["time_budget"]["warnings"])
        self.assertEqual(paced["status"], "completed")


if __name__ == "__main__":
    unittest.main()
