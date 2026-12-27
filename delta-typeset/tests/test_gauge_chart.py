import sys; sys.dont_write_bytecode = True

import importlib.util
from contextlib import ExitStack
from io import BytesIO
import os
import shutil
import subprocess
import unittest
from unittest.mock import patch

try:
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches
except ImportError as exc:
    raise RuntimeError("Deck migration tests require python-pptx") from exc

if __package__:
    from . import test_tideway as tide
else:
    import test_tideway as tide


def field_plan():
    chart = {"categories": ["007", "019", "041"], "type": "column", "unit": "cm",
             "series": [{"name": "Flood", "values": [3.25, 0, -1.5]},
                        {"name": "Ebb", "values": [1.0, -2.75, -4.5]}]}
    return dict(tide.plan(), pages=[{"title": "Water levels relative to the gauge datum",
                                    "chart": chart, "notes": "Read the gauge codes in order.\nZero is the datum."}])


def resign(root, parts):
    path = root / "app/work/mounted.pptx"
    tide.write_package(path, parts)
    gate = tide.gate(root, 3)
    gate["payload"]["deck_sha256"] = gate["pins"][path.name] = tide.sha(path.read_bytes())
    gate["seal"] = tide.sha(tide.json.dumps(gate["payload"], ensure_ascii=False, separators=(",", ":")).encode())
    tide.dump(root / "app/work/gate-3.json", gate)


class NativeGaugeChart(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        cls.base = cleanup.enter_context(tide.hydrology_sandbox())
        cls.seed = tide.rig(cls.base / "seed", field_plan(), external=True)
        tide.through(cls.seed, 3)

    def branch(self):
        return shutil.copytree(self.seed, self.base / self._testMethodName)

    def test_negative_chart_is_editable_and_all_source_cells_are_mapped(self):
        root = self.branch()
        result = tide.run(root, 4)
        out = root / "app/output"
        mapping = tide.loads(out / "evidence_map.json")
        self.assertEqual(mapping["case_id"], tide.KEY)
        self.assertEqual(mapping["deck_sha256"], tide.sha((out / "fit.pptx").read_bytes()))
        self.assertEqual(result["chart_count"], 1)
        self.assertGreaterEqual(result["min_contrast"], 4.5)
        row = mapping["pages"][0]
        self.assertEqual(row["source"]["pointer"], "/pages/0")
        self.assertEqual(row["source"]["sha256"], tide.sha((root / "app/work/fit.json").read_bytes()))
        self.assertEqual(row["chart"]["checked_cells"], 11)
        self.assertEqual(row["chart"]["category_label_position"], "low")
        deck = tide.Presentation(str(out / "fit.pptx"))
        slide = deck.slides[0]
        chart = next(shape.chart for shape in slide.shapes if shape.has_chart)
        self.assertEqual(list(chart.series[1].values), [1, -2.75, -4.5])
        self.assertFalse(chart.series[1].invert_if_negative)
        self.assertEqual([v.label for v in chart.plots[0].categories], ["007", "019", "041"])
        self.assertEqual(row["notes"], slide.notes_slide.notes_text_frame.text)
        self.assertIn(row["notes"], (out / "speaker_notes.md").read_text("utf8"))

    def test_replay_rebuilds_the_script_and_the_negative_series(self):
        root = self.branch()
        tide.run(root, 4)
        out = root / "app/output"
        replica = root / "replay"
        shutil.copytree(root / "input", replica / "input")
        proc = subprocess.run([sys.executable, "-B", str(out / "reproduce.py"), "--sandbox", str(replica)],
                              cwd=replica, timeout=60, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        repeated = replica / "app/output"
        self.assertEqual((repeated / "speaker_notes.md").read_bytes(), (out / "speaker_notes.md").read_bytes())
        for field in ("series", "categories", "unit", "checked_cells"):
            self.assertEqual(tide.loads(repeated / "evidence_map.json")["pages"][0]["chart"][field],
                             tide.loads(out / "evidence_map.json")["pages"][0]["chart"][field])

    def test_forged_last_workbook_value_fails_even_when_cache_matches(self):
        root = self.branch()
        parts = tide.unpack(root / "app/work/mounted.pptx")
        name = next(k for k in parts if k.endswith(".xlsx"))
        book = tide.unpack(BytesIO(parts[name]))
        sheet = tide.ET.fromstring(book["xl/worksheets/sheet1.xml"])
        sheet.find(".//{*}c[@r='C4']/{*}v").text = "4.5"
        book["xl/worksheets/sheet1.xml"] = tide.ET.tostring(sheet)
        data = BytesIO()
        tide.write_package(data, book)
        parts[name] = data.getvalue()
        resign(root, parts)
        self.assertIn("C4", str(tide.run(root, 4, False)["uncertainty"]))

    def test_negative_tick_and_cached_value_drift_are_independently_blocked(self):
        for i, (xpath, attribute, value) in enumerate([
                (".//{*}catAx/{*}tickLblPos", "val", "nextTo"),
                (".//{*}ser/{*}invertIfNegative", "val", "1"),
                (".//{*}val//{*}pt[@idx='2']/{*}v", None, "1.5")]):
            with self.subTest(path=xpath):
                root = shutil.copytree(self.seed, self.base / (self._testMethodName + str(i)))
                def mutate(tree):
                    node = tree.find(xpath)
                    if attribute:
                        node.set(attribute, value)
                    else:
                        node.text = value
                tide.forged(root, "ppt/charts/chart1.xml", mutate)
                tide.run(root, 4, False)

    def test_embedded_notes_are_checked_against_the_plan(self):
        root = self.branch()
        def change(tree):
            tree.find(".//{*}t").text = "Zero means missing."
        tide.forged(root, "ppt/notesSlides/notesSlide1.xml", change)
        self.assertIn("Speaker notes", str(tide.run(root, 4, False)["uncertainty"]))

    def test_chart_requires_finite_paired_values(self):
        spec = field_plan()
        spec["pages"][0]["chart"]["series"][1]["values"].pop()
        root = tide.rig(self.base / self._testMethodName, spec)
        tide.run(root, 1)
        self.assertIn("finite", str(tide.run(root, 2, False)["uncertainty"]))

    def test_allowlist_can_omit_sidecars(self):
        names = ["fit.pptx", "result.json"]
        root = tide.rig(self.base / self._testMethodName, field_plan(), required={"allowed_files": names})
        result = tide.through(root, 4)[-1]
        self.assertEqual(set(tide.snapshot(root / "app/output")), set(names))
        self.assertEqual(result["artifacts"], ["fit.pptx"])

    def test_optional_office_timeout_preserves_the_deck_but_required_render_is_strict(self):
        spec = importlib.util.spec_from_file_location("fit_probe", tide.SCRIPTS / "inspect_fit.py")
        module = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(tide.SCRIPTS))
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path.pop(0)
        root = self.branch()
        prior = tide.gate(root, 3)["payload"]
        class Context:
            work = root / "app/work"
            strategy = "auto"
            def prior(self, step):
                return {"plan": {"render": self.strategy}}
            def pin(self, name):
                pass
        ctx = Context()
        with patch.dict(os.environ, PATH="test"), patch.object(module.shutil, "which", return_value="soffice"), \
                patch.object(module.subprocess, "run", side_effect=subprocess.TimeoutExpired("soffice", 90)) as launch:
            os.environ.pop("SOFFICE_TIMEOUT", None)
            report = module.project(ctx, prior)
            self.assertEqual(report["mode"], "wireframe")
            self.assertIn("90 seconds", report["reason"])
            self.assertEqual(launch.call_args.kwargs["timeout"], 90)
            os.environ["SOFFICE_TIMEOUT"] = "47"
            launch.side_effect = subprocess.TimeoutExpired("soffice", 47)
            ctx.strategy = "required"
            with self.assertRaisesRegex(ValueError, "47 seconds"):
                module.project(ctx, prior)
            self.assertEqual(launch.call_args.kwargs["timeout"], 47)


class LegacyEstuary(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        self.root = cleanup.enter_context(tide.hydrology_sandbox())

    def original(self, potx=False, embedded=True):
        root = tide.rig(self.root, clean=not potx)
        raw = root / "input"
        case = tide.loads(raw / "case.json")
        case.pop("fit")
        if embedded:
            case["fit"] = {"render": "wireframe", "pages": []}
        tide.dump(raw / "case.json", case)
        template = raw / "design.pptx"
        if potx:
            parts = tide.unpack(template)
            parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
                b"presentationml.presentation.main+xml", b"presentationml.template.main+xml")
            tide.write_package(raw / "tidal.potx", parts)
            template.unlink()
        else:
            template.rename(raw / "water-template.pptx")
        source = tide.Presentation()
        intro = source.slides.add_slide(source.slide_layouts[0])
        intro.shapes.title.text = "Tidal channel monitoring"
        intro.placeholders[1].text = "Flood and ebb observations"
        intro.notes_slide.notes_text_frame.text = "Explain the shared datum."
        scene = source.slides.add_slide(source.slide_layouts[5])
        scene.shapes.title.text = "Both sensors record the same tidal cycle"
        scene.shapes.add_textbox(0, Inches(1), Inches(4), Inches(1)).text = "Station 007\nStation 019"
        for left in (1, 5):
            scene.shapes.add_picture(str(raw / "reach.png"), Inches(left), Inches(2), Inches(3))
        table = scene.shapes.add_table(2, 2, 0, Inches(4), Inches(4), Inches(2)).table
        for i, line in enumerate([["Gauge", "cm"], ["007", "-4.5"]]):
            for j, value in enumerate(line):
                table.cell(i, j).text = value
        data = CategoryChartData()
        data.categories = ["007", "019"]
        data.add_series("Ebb", [-4.5, 1.5])
        scene.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(5), Inches(4), Inches(4), Inches(2), data)
        scene.notes_slide.notes_text_frame.text = "The instrument reports centimetres.\nNegative values are valid."
        closing = source.slides.add_slide(source.slide_layouts[6])
        closing.shapes.add_picture(str(raw / "reach.png"), Inches(1), Inches(2), Inches(6))
        source.save(str(raw / "starter.pptx"))
        return raw

    def test_automatic_migration_preserves_mixed_page_and_picture_only_slide(self):
        raw = self.original()
        source = tide.Presentation(str(raw / "starter.pptx"))
        interlude = source.slides.add_slide(source.slide_layouts[6])
        interlude.notes_slide.notes_text_frame.text = "Pause here for the tide-gauge demonstration."
        source.save(str(raw / "starter.pptx"))
        before = tide.snapshot(raw)
        report = tide.through(self.root, 4)[-1]
        self.assertEqual(before, tide.snapshot(raw))
        self.assertTrue(report["migration"])
        self.assertEqual((report["page_count"], report["picture_count"], report["table_count"], report["chart_count"]),
                         (4, 3, 1, 1))
        deck = tide.Presentation(str(self.root / "app/output/fit.pptx"))
        self.assertEqual(len(deck.slides), 4)
        self.assertEqual(len(deck.slides[3].shapes), 0)
        self.assertEqual(deck.slides[3].notes_slide.notes_text_frame.text, "Pause here for the tide-gauge demonstration.")
        mixed = deck.slides[1]
        self.assertIn("Negative values are valid.", mixed.notes_slide.notes_text_frame.text)
        self.assertEqual(next(obj.table for obj in mixed.shapes if obj.has_table).cell(1, 0).text, "007")
        chart = next(obj.chart for obj in mixed.shapes if obj.has_chart)
        self.assertEqual(list(chart.series[0].values), [-4.5, 1.5])
        self.assertFalse(chart.series[0].invert_if_negative)
        self.assertEqual(len([obj for obj in mixed.shapes if obj.name.endswith("-picture")]), 2)
        self.assertEqual(len(deck.slides[2].shapes), 1)
        self.assertEqual(report["pages"][2]["source"]["slide"], 3)
        self.assertEqual(report["pages"][1]["lines"], ["Station 007", "Station 019"])

    def test_potx_without_a_plan_preserves_all_protected_bytes_and_notes(self):
        raw = self.original(potx=True, embedded=False)
        work, output = self.root / "new gates", self.root / "migrated deck"
        cmd = [sys.executable, "-B", str(tide.SCRIPTS / "map_frame.py"), "--build",
               "--input", str(raw), "--work", str(work), "--output", str(output)]
        # Exercise automatic POTX migration without an optional PDF export.
        proc = subprocess.run(cmd, cwd=self.root, timeout=130, capture_output=True, env=dict(os.environ, PATH=""))
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        self.assertTrue(all(tide.loads(work / f"gate-{n}.json")["passed"] for n in range(1, 5)))
        result = tide.loads(output / "result.json")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["render_mode"], "wireframe")
        self.assertTrue(result["migration"])
        self.assertGreater(result["inherited_autofit_count"], 0)
        deck = tide.unpack(output / "fit.pptx")
        self.assertIn(b"presentationml.presentation.main+xml", deck["[Content_Types].xml"])
        template = tide.unpack(raw / "tidal.potx")
        self.assertEqual({k: v for k, v in deck.items() if k.startswith(tide.VAULT)},
                         {k: v for k, v in template.items() if k.startswith(tide.VAULT)})
        self.assertEqual(result["pages"][0]["notes"], "Explain the shared datum.")
        self.assertEqual(result["pages"][2]["notes"], "")

    def test_discovery_exposes_the_book_and_an_explicit_plan_takes_precedence(self):
        raw = self.original()
        proc = tide.run_stage_cli(self.root, tide.SCRIPTS / "map_frame.py", ["--sandbox", str(self.root), "--inspect"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        starter = tide.loads(self.root / "app/work/delta.starter.json")
        self.assertEqual(starter["template"], "water-template.pptx")
        self.assertEqual(len(starter["pages"]), 3)
        self.assertEqual(len(starter["pages"][1]["exhibits"]), 4)
        case = tide.loads(raw / "case.json")
        case["fit"]["pages"] = [{"title": "Only the requested station", "lines": ["Station 041"]}]
        tide.dump(raw / "case.json", case)
        result = tide.through(self.root, 4)[-1]
        self.assertFalse(result["migration"])
        self.assertEqual(result["page_count"], 1)


if __name__ == "__main__":
    unittest.main()
