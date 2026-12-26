import sys; sys.dont_write_bytecode = True
import secrets
import tempfile
from contextlib import ExitStack, contextmanager

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import unittest
import xml.etree.ElementTree as ET

try:
    from PIL import Image, ImageDraw
except ImportError as exc:
    raise RuntimeError("位图回填测试需要 Pillow") from exc


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("series_demo", ROOT / "walkthrough/verify_demo.py")
DEMO = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DEMO)


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class DesignPaths(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        temp = cleanup.enter_context(hydrology_sandbox())
        self.root = temp / "流域"
        DEMO.example(self.root)
        self.raw = self.root / "input"
        self.work = self.root / "app/work"
        self.out = self.root / "app/output"
        self.case = DEMO.read(self.raw / "case.json")
        self.config = self.case["motifs"]
        self.contract = self.case["output_contract"]

    def flow(self, expected=0, quiet=False, until=4):
        DEMO.save(self.raw / "case.json", self.case)
        result = None
        for step, script in enumerate(DEMO.STEPS[:until], 1):
            proc = subprocess.run([sys.executable, "-B", *(["-S"] if quiet else []),
                                   str(DEMO.SCRIPTS / (script + ".py")), "--sandbox", str(self.root)],
                                  cwd=self.root, env=dict(os.environ, PYTHONUTF8="1"),
                                  capture_output=True, encoding="utf-8", timeout=60)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertNotIn("Warning:", proc.stderr)
            result = DEMO.read(self.out / "result.json")
            if step == 1:
                self.assertEqual(proc.returncode, 0, proc.stderr)
            if proc.returncode or (step == 1 and not DEMO.read(self.work / "gate-1.json")["passed"]):
                self.assertEqual(result["status"], "partial")
                self.assertEqual(step, expected, proc.stderr)
                self.assertTrue(result["uncertainty"])
                return result
        self.assertEqual(expected, 0)
        if until == 4:
            self.assertEqual(result["status"], "completed")
            self.assertTrue(result["all_present"])
        return result

    def test_explicit_settings_override_discovery_and_starter_separates_icons(self):
        self.config["font_size"] = 15
        self.config["terms"] = {"Diss. Pb": "Mobile Pb"}
        self.flow()
        starter = DEMO.read(self.work / "starter.json")
        self.assertEqual(starter["font_size"], 15)
        self.assertEqual(starter["terms"]["Diss. Pb"], "Mobile Pb")
        self.assertNotIn("probe.svg", [s["product"] for s in starter["figures"]])
        self.assertEqual(DEMO.read(self.out / "style.json")["font_size"], 15)
        self.assertEqual(DEMO.read(self.raw / "style.json")["font_size"], 16)
        self.assertIn("Mobile Pb", "".join(ET.parse(self.out / "river.svg").getroot().itertext()))

    def test_discover_assets_match_anonymous_groups_and_freeze_existing_config(self):
        self.config["font_size"] = 99
        self.config["inherit_config"] = True
        result = self.flow()
        self.assertEqual(result["figure_count"], 2)
        self.assertEqual(result["asset_counts"], {"probe": 3})
        self.assertFalse((self.out / "probe.svg").exists())
        self.assertEqual(result["figures"][1]["node_count"], 3)
        for name in ("assets_map.json", "style.json", "terms.csv"):
            self.assertEqual((self.out / name).read_bytes(), (self.raw / name).read_bytes())
        tree = ET.parse(self.out / "river.svg")
        self.assertEqual(len(tree.findall(".//{*}g/{*}use")), 2)
        self.assertEqual(len(tree.findall(".//{*}symbol")), 1)
        self.assertEqual(tree.find(".//{*}symbol/{*}circle").get("id"), "probe--dial")
        self.assertEqual(tree.find(".//{*}symbol/{*}circle").get("fill"), "#087e8b")
        self.assertEqual(tree.find(".//{*}text").get("font-size"), "16")
        self.assertIn("Dissolved lead", "".join(tree.getroot().itertext()))
        self.assertIn("COD 0.0 mg/L", "".join(tree.getroot().itertext()))

    def test_css_removed_hsl_resolved_and_width_background_corners_explicit(self):
        self.flow()
        tree = ET.parse(self.out / "river.svg")
        self.assertFalse(tree.findall(".//{*}style"))
        self.assertNotIn("var(", (self.out / "river.svg").read_text("utf8"))
        self.assertEqual(tree.find(".//{*}rect[@data-background]").get("fill"), "#ffffff")
        box = tree.find(".//{*}g/{*}rect")
        self.assertEqual((box.get("stroke"), box.get("stroke-width")), ("#336699", "2"))
        self.assertEqual((box.get("rx"), box.get("ry")), ("7", "7"))
        self.assertEqual(box.get("fill"), "#edf4f7")
        self.assertEqual(tree.find(".//{*}line").get("stroke-width"), "2")
        for word in tree.findall(".//{*}text") + tree.findall(".//{*}tspan"):
            self.assertEqual((word.get("font-family"), word.get("font-size")), ("Arial", "16"))

    def test_more_specific_selector_important_beats_inline_and_var_fallback(self):
        raw = DEMO.SERIES.replace("</style>",
            'g > rect {stroke:var(--missing,hsl(120,100%,50%)) !important}</style>')
        raw = raw.replace('x="10" y="14"', 'style="stroke:red" x="10" y="14"')
        (self.raw / "river.svg").write_bytes(raw.encode())
        self.flow()
        self.assertEqual(ET.parse(self.out / "river.svg").find(".//{*}g/{*}rect").get("stroke"), "#00ff00")

    def test_cyclic_variable_is_not_silently_discarded(self):
        text = DEMO.SERIES.replace("--line:hsl(210, 50%, 40%)", "--line:var(--loop);--loop:var(--line)")
        (self.raw / "river.svg").write_bytes(text.encode())
        self.assertIn("variable", str(self.flow(expected=1)["uncertainty"]))

    def test_required_counts_across_panels_and_per_product(self):
        data = DEMO.read(self.raw / "assets_map.json")
        data["required_counts"] = {"river.svg": {"probe": 2}, "network.svg": {"probe": 2}}
        DEMO.save(self.raw / "assets_map.json", data)
        self.assertIn("required_counts", str(self.flow(expected=4)["uncertainty"]))
        self.assertFalse((self.out / "network.svg").exists())

    def test_all_three_layouts_preserve_direction_and_inhibition(self):
        for layout in ("row", "column", "grid"):
            with self.subTest(layout=layout):
                self.config["compose"]["layout"] = layout
                self.flow()
                tree = ET.parse(self.out / "network.svg")
                groups = tree.findall(".//{*}g[@data-node]")
                self.assertEqual(len(groups), 3)
                xy = [g.get("transform").split("(")[1][:-1].split() for g in groups]
                self.assertEqual(len({x for x, y in xy}), {"row": 3, "column": 1, "grid": 2}[layout])
                self.assertEqual(len({y for x, y in xy}), {"row": 1, "column": 3, "grid": 2}[layout])
                links = tree.findall(".//{*}line")
                self.assertEqual([(x.get("data-from"), x.get("data-to")) for x in links],
                                 [("up", "pool"), ("pool", "sea")])
                self.assertIn("inhibition", links[1].get("marker-end"))
                self.assertEqual(links[1].get("stroke"), "#BD5027")

    def test_unknown_node_or_duplicate_id_is_a_blocker(self):
        self.config["compose"]["edges"][0]["to"] = "absent"
        self.assertIn("endpoint", str(self.flow(expected=1)["uncertainty"]))
        self.config["compose"]["nodes"][1]["id"] = "up"
        self.assertIn("duplicate", str(self.flow(expected=1)["uncertainty"]))

    def test_missing_renderer_discloses_limits_without_partial(self):
        self.config["render_png"] = True
        result = self.flow(quiet=True)
        self.assertTrue(result["warnings"])
        self.assertEqual(result["uncertainty"], [])
        self.assertEqual(result["figures"][0]["geometry_mode"], "structure")
        self.assertFalse((self.out / "river.png").exists())

    def test_required_png_cannot_be_claimed_without_renderer(self):
        self.contract["required_files"].append("river.png")
        result = self.flow(expected=4, quiet=True)
        self.assertFalse(result["all_present"])
        self.assertIn("river.png", str(result["uncertainty"]))

    def test_mild_geometry_notice_is_not_a_failure(self):
        source = DEMO.SERIES.replace("</svg>", '<rect x="450" y="152" width="11" height="10"/></svg>')
        (self.raw / "river.svg").write_bytes(source.encode())
        result = self.flow()
        self.assertIn("outside-canvas", str(result["warnings"]))
        self.assertFalse(result["uncertainty"])

    def test_contract_whitelist_is_explicit_and_exact(self):
        self.contract["required_files"] = ["network.svg", "river.svg"]
        self.contract["allowed_files"] = ["network.svg", "river.svg", "result.json"]
        result = self.flow()
        self.assertEqual({p.name for p in self.out.iterdir()}, set(self.contract["allowed_files"]))
        self.assertEqual(sorted(result["artifacts"]), ["network.svg", "river.svg"])

    def test_default_evidence_and_standalone_replay_in_fresh_environment(self):
        result = self.flow()
        expected = {"style.json", "assets_map.json", "details.csv", "terms.csv", "exclusions.json",
                    "generation_requests.json", "reproduce.py", "report.md", "network.svg", "river.svg"}
        self.assertEqual(set(result["artifacts"]), expected)
        self.assertIn("| Figure |", (self.out / "report.md").read_text("utf8"))
        self.assertNotIn("{'", (self.out / "report.md").read_text("utf8"))
        new = self.root.parent / "复现"
        shutil.copytree(self.raw, new / "input")
        subprocess.run([sys.executable, "-B", str(self.out / "reproduce.py"), "--sandbox", str(new)],
                       check=True, capture_output=True, cwd=new, timeout=90)
        for name in ("network.svg", "river.svg", "style.json", "details.csv"):
            self.assertEqual(DEMO.digest(self.out / name), DEMO.digest(new / "app/output" / name))

    def test_missing_vector_then_verified_work_area_backfill(self):
        self.contract["required_files"].append("marsh.svg")
        first = self.flow(expected=4)
        self.assertEqual(first["generation_requests"][0]["product"], "marsh.svg")
        self.config["generated_svg"] = {"marsh.svg": "generated-marsh.svg"}
        (self.work / "generated-marsh.svg").write_bytes(DEMO.ICON.encode())
        result = self.flow()
        self.assertEqual(result["figure_count"], 3)
        self.assertEqual(result["generation_requests"], [])
        new = self.root.parent / "转移后"
        shutil.copytree(self.raw, new / "input")
        subprocess.run([sys.executable, "-B", str(self.out / "reproduce.py"), "--sandbox", str(new)],
                       check=True, capture_output=True, cwd=new, timeout=90)
        self.assertEqual(DEMO.digest(new / "app/output/marsh.svg"), DEMO.digest(self.out / "marsh.svg"))

    def test_actual_png_preview_and_external_raster_backfill(self):
        self.contract["required_files"].extend(["network.png", "marsh.png"])
        self.config["generated_image"] = {"marsh.png": "restored.png"}
        with Image.new("RGB", (100, 60), "white") as canvas:
            ImageDraw.Draw(canvas).line((10, 10, 80, 50), fill="blue", width=4)
            canvas.save(self.raw / "restored.png")
        result = self.flow()
        self.assertEqual(DEMO.digest(self.out / "marsh.png"), DEMO.digest(self.raw / "restored.png"))
        self.assertEqual(result["figure_count"], 3)
        with Image.open(self.out / "network.png") as picture:
            self.assertEqual(picture.format, "PNG")
            self.assertGreater(picture.width, 400)
        self.assertEqual(result["generation_requests"], [])

    def test_unlisted_fill_is_still_a_request_and_not_a_series_icon(self):
        self.config["generated_svg"] = {"outlet.svg": "corrected.svg"}
        (self.raw / "corrected.svg").write_bytes(DEMO.ICON.encode())
        result = self.flow()
        self.assertEqual(result["figure_count"], 3)
        self.assertFalse((self.out / "corrected.svg").exists())
        self.assertTrue((self.out / "outlet.svg").is_file())

    def test_damaged_raster_cannot_fill_a_missing_panel(self):
        self.contract["required_files"].append("marsh.png")
        self.config["generated_image"] = {"marsh.png": "restored.png"}
        (self.raw / "restored.png").write_bytes(b"not pixels")
        self.flow(expected=1)
        self.assertFalse((self.out / "marsh.png").exists())


if __name__ == "__main__":
    unittest.main()
