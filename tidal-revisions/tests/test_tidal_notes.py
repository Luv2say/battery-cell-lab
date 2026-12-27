import sys; sys.dont_write_bytecode = True

from contextlib import ExitStack
import unittest

from pptx import Presentation
from pptx.util import Inches

from tests.test_channel import (advance, check, dump, hashes, hydrology_sandbox, load, setup_case,
                                simulate_producer, unpack, update)


class TidalSpeakerNotes(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        self.root = cleanup.enter_context(hydrology_sandbox())
        self.source = self.root / "input/old.pptx"
        self.out = self.root / "app/output"

    def test_cross_run_notes_reordered_and_untouched_note_locked(self):
        plan = update()
        plan.update(order=[5, 4, 2, 1, 3], changes=[
            {"op": "notes", "page": 4, "before": "7.2 mg/L", "after": "8.3 mg/L"},
            {"op": "notes", "page": 1, "set": "Sample below the weir.\nCheck the ebb gauge."}])
        setup_case(self.root, plan)
        deck = Presentation(self.source)
        frame = deck.slides[3].notes_slide.notes_text_frame
        frame.clear()
        p = frame.paragraphs[0]
        p.add_run().text = "Dissolved oxygen 7."
        run = p.add_run()
        run.font.bold = True
        run.text = "2 mg/L at ebb"
        deck.save(self.source)
        original, raw = unpack(self.source), hashes(self.source.parent)
        advance(self.root, 5)
        delivered = unpack(self.out / "revised.pptx")
        self.assertEqual(raw, hashes(self.source.parent))
        for name in original:
            if name.startswith("ppt/slides/slide") or name == "ppt/notesSlides/notesSlide2.xml":
                self.assertEqual(delivered[name], original[name], name)
        revised = Presentation(self.out / "revised.pptx")
        note = revised.slides[1].notes_slide.notes_text_frame
        self.assertEqual(note.text, "Dissolved oxygen 8.3 mg/L at ebb")
        self.assertTrue(note.paragraphs[0].runs[1].font.bold)
        self.assertEqual(revised.slides[3].notes_slide.notes_text_frame.text, plan["changes"][1]["set"])
        evidence = load(self.out / "evidence_map.json")["pages"]
        self.assertEqual(evidence[1]["notes"], note.text)
        self.assertEqual(evidence[1]["changes"][0]["op"], "notes")

    def test_set_creates_missing_notes_master_and_rejects_overwrite(self):
        plan = update()
        plan.update(order=[2, 1], changes=[{"op": "notes", "page": 1, "set": "Read the tide gauge."},
                                            {"op": "notes", "page": 2, "set": "Record the salinity."}])
        setup_case(self.root, plan, external=True)
        deck = Presentation()
        for title in ("Estuary level", "Salt wedge"):
            slide = deck.slides.add_slide(deck.slide_layouts[6])
            slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text = title
        deck.save(self.source)
        self.assertFalse(any("notesMaster" in name for name in unpack(self.source)))
        advance(self.root, 5)
        final = Presentation(self.out / "revised.pptx")
        self.assertEqual([s.notes_slide.notes_text_frame.text for s in final.slides],
                         ["Record the salinity.", "Read the tide gauge."])
        deck.slides[0].notes_slide.notes_text_frame.text = "Original field observations."
        deck.save(self.source)
        check(self.root, 1, expected=False)

    def test_reject_note_text_or_relationship_tampering(self):
        for key, old, new in (
            ("ppt/notesSlides/notesSlide1.xml", b"Low tide", b"High tide"),
            ("ppt/notesSlides/notesSlide2.xml", b"Field notes", b"Flood sample"),
            ("ppt/notesSlides/_rels/notesSlide1.xml.rels", b"slide4.xml", b"slide5.xml"),
        ):
            with self.subTest(part=key), hydrology_sandbox() as root:
                plan = update()
                plan.update(order=[4, 5], changes=[{"op": "notes", "page": 4,
                                                    "before": "Field notes", "after": "Low tide"}])
                setup_case(root, plan)
                advance(root, 3)
                simulate_producer(root, lambda parts: parts.update({key: parts[key].replace(old, new)}))
                failed = check(root, 4, expected=False)
                self.assertTrue(failed["rollback"]["restored"])

    def test_body_table_chart_captions_and_summary_notes_stale_then_synchronized(self):
        plan = update()
        plan.update(order=[4, 3, 1, 2, 5])
        plan["changes"][0].update(before="7.2", after="8.3")
        setup_case(self.root, plan, external=True)
        deck = Presentation(self.source)
        slides = deck.slides
        slides[0].shapes[0].text = "Estuary dissolved oxygen 7.2 mg/L"
        slides[0].notes_slide.notes_text_frame.text = "Dissolved oxygen 7.20 mg/L"
        caption = slides[1].shapes.add_textbox(Inches(1), Inches(6), Inches(6), Inches(1))
        caption.text = "Lead at ebb 0.20 ug/L"
        slides[2].notes_slide.notes_text_frame.text = "Outlet COD 1.5 mg/L"
        slides[3].shapes[0].text = "Summary of ebb oxygen 7.2 mg/L and salinity 17.2 PSU"
        slides[4].shapes[0].text = "Independent salinity 7.2 PSU"
        deck.save(self.source)
        result = advance(self.root, 5)[-1]
        found = result["stale_value_findings"]
        self.assertEqual([(r["page"], r["old_value"]) for r in found],
                         [(1, "7.2"), (2, "1.5"), (3, "7.2"), (4, "0.2")])
        self.assertEqual(found[2]["location"], "notes")
        self.assertIn("Lead at ebb", found[-1]["text"])
        self.assertEqual(result["compliance_checks"]["stale_value_count"], 4)
        self.assertEqual(found, load(self.out / "evidence_map.json")["stale_value_findings"])
        plan["changes"].extend([
            {"op": "notes", "page": 1, "before": "7.20", "after": "8.30"},
            {"op": "replace", "page": 2, "shape_id": caption.shape_id, "before": "0.20", "after": "1.80"},
            {"op": "notes", "page": 3, "before": "1.5", "after": "2"},
            {"op": "replace", "page": 4, "shape_id": slides[3].shapes[0].shape_id, "before": "7.2 mg/L",
             "after": "8.3 mg/L"}])
        dump(self.root / "app/work/revision.json", plan)
        self.assertEqual(advance(self.root, 5)[-1]["stale_value_findings"], [])
        # A native chart title lives in the chart part, outside the slide's text boxes.
        chart = next(s.chart for s in slides[2].shapes if s.has_chart)
        chart.has_title = True
        chart.chart_title.text_frame.text = "Outlet COD 1.5 mg/L"
        deck.save(self.source)
        stale, = advance(self.root, 5)[-1]["stale_value_findings"]
        self.assertIn("caption", stale["location"])
        self.assertEqual((stale["page"], stale["old_value"]), (2, "1.5"))


if __name__ == "__main__":
    unittest.main()
