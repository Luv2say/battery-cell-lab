import sys; sys.dont_write_bytecode = True
from contextlib import ExitStack

import contextlib
from functools import lru_cache
import hashlib
from importlib import import_module
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED

try:
    from lxml import etree as ET
    from PIL import Image, ImageDraw
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches
except ImportError as exc:
    raise RuntimeError("Template tests require lxml, Pillow and python-pptx") from exc

with contextlib.redirect_stdout(sys.stderr):
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError as exc:
            raise RuntimeError("PDF figure extraction tests require PyMuPDF") from exc


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    from delta_temp import scratch_area as hydrology_sandbox
finally:
    sys.path.pop(0)

PIPE = ("map_frame", "lift_art", "mount_content", "inspect_fit")
VAULT = ("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/")
KEY = "BASIN-WQ-641"
DARK = "0E2438"
LIGHT = "FBFBF8"
TOP = Inches(1)
BOTTOM = Inches(0.7)
WIDTH, HEIGHT = Inches(12), Inches(8)
NS = {"p": "http://schemas.openxmlformats.org/presentationml/2006/main",
      "a": "http://schemas.openxmlformats.org/drawingml/2006/main"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def loads(path):
    return json.loads(path.read_bytes())


def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode())


def snapshot(root):
    return {p.relative_to(root).as_posix(): sha(p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def unpack(file):
    with ZipFile(file) as archive:
        if len(set(archive.namelist())) != len(archive.namelist()):
            raise AssertionError("Duplicate OOXML part")
        return {p: archive.read(p) for p in archive.namelist()}


def write_package(path, files):
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)


@lru_cache(maxsize=16)
def style_guide(color=DARK, clean=True, header="", top=TOP, bottom=BOTTOM,
                canvas=(WIDTH, HEIGHT), obstacles=None):
    """Cache immutable template bytes. Each test gets its own files and presentation objects."""
    deck = Presentation()
    deck.slide_width, deck.slide_height = canvas
    width, height = canvas
    master = deck.slide_master
    master.background.fill.solid()
    master.background.fill.fore_color.rgb = RGBColor.from_string(color)
    old = deck.slides.add_slide(deck.slide_layouts[0])
    old.shapes.title.text = "Discard this obsolete concentration"
    old.shapes.add_textbox(0, 0, Inches(2), Inches(1)).text = "Duplicate 44 mg/L"
    if obstacles is None:
        obstacles = [(0, 0, width, top), (0, height - bottom, width, bottom)]
    for i, (x, y, w, h) in enumerate(obstacles, 1):
        band = old.shapes.add_shape(MSO_SHAPE.RECTANGLE, x, y, w, h)
        band.fill.solid()
        band.fill.fore_color.rgb = RGBColor.from_string("1A6577")
        band.line.fill.background()
        band.name = f"Watershed strip {i}"
        if header and i == 1:
            band.text = header
        band.element.find(".//{*}cNvPr").set("id", str(810 + i))
        master.shapes._spTree.append(band.element)
    buffer = BytesIO()
    deck.save(buffer)
    files = unpack(buffer)
    if clean:
        for name in files:
            if name.startswith(VAULT) and name.endswith(".xml"):
                files[name] = re.sub(rb"<a:(?:normAutofit|spAutoFit)\b[^>]*/>", b"<a:noAutofit/>", files[name])
        # Distinguish byte identity from an equivalent XML reserialization.
        files["ppt/theme/theme1.xml"] += b"\n  \n"
        files["ppt/slideLayouts/slideLayout7.xml"] += b"\n \n"
        files["ppt/slideMasters/slideMaster1.xml"] += b"\n\n"
    output = BytesIO()
    write_package(output, files)
    return output.getvalue()


@lru_cache(maxsize=1)
def reach_png():
    with Image.new("RGB", (600, 180), "white") as image:
        pen = ImageDraw.Draw(image)
        pen.line([(20, 48), (200, 56), (380, 145), (594, 80)], fill="#1183A0", width=8)
        pen.ellipse([190, 46, 210, 66], fill="#A95822")
        pen.text((175, 20), "007", fill="black")
        output = BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()


def plan():
    return {"template": "design.pptx", "product": "fit.pptx", "render": "wireframe", "ink": "111111", "accent": "16222F",
            "art": [{"id": "delta", "source": "reach.png"}],
            "pages": [
                {"title": "Water quality in a tidal reach", "lines": ["Matched wet and dry season samples"]},
                {"title": "Dissolved lead differs by station", "lines": ["QC batch A retains true zero"],
                 "table": {"head": ["Station", "Pb (ug/L)", "COD (mg/L)"],
                           "body": [["007", "2.5", "0.0"], ["019", "4.0", "8.2"]], "transparent": True}},
                {"title": "Runoff follows a tidal channel", "picture": "delta",
                 "lines": ["Sensor 007 records water temperature in °C"]}]}


def rig(root, spec=None, external=False, required=None, **template):
    raw = root / "input"
    (raw / "environment").mkdir(parents=True)
    (raw / "task.md").write_bytes(b"Use the master and preserve station codes, detection results and units.")
    (raw / "environment/resources.yaml").write_bytes(b"network: false\n")
    if template.get("obstacles") is not None:
        template["obstacles"] = tuple(map(tuple, template["obstacles"]))
    (raw / "design.pptx").write_bytes(style_guide(**template))
    (raw / "reach.png").write_bytes(reach_png())
    contract = required if required is not None else {
        "required": ["page_count", "sampling_round"],
        "properties": {"page_count": {"type": "integer"}, "sampling_round": {"const": "Wet-02"}},
        "required_outputs": ["fit.pptx"]}
    record = {"case_id": KEY, "output_contract": contract}
    detail = plan() if spec is None else spec
    if external:
        dump(root / "app/work/fit.json", detail)
    else:
        record["fit"] = detail
    dump(raw / "case.json", record)
    return root


def gate(root, index):
    return loads(root / "app/work" / f"gate-{index}.json")


def run_stage_cli(root, script, args):
    """Reuse the imported stage code, running the CLI parser and all gates on every invocation."""
    from contextlib import redirect_stderr, redirect_stdout
    from io import StringIO
    from types import SimpleNamespace

    out, err = StringIO(), StringIO()
    previous = Path.cwd()
    try:
        os.chdir(root)
        with patch.object(sys, "path", [str(script.parent), *sys.path]), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                from map_frame import STAGES, run_stage
                index = PIPE.index(script.stem)
                module, action = STAGES[index]
                run_stage(index + 1, getattr(import_module(module), action), argv=args)
                code = 0
            except SystemExit as stop:
                code = stop.code or 0
                if not isinstance(code, int):
                    print(code, file=err)
                    code = 1
    finally:
        os.chdir(previous)
    return SimpleNamespace(returncode=code, stdout=out.getvalue(), stderr=err.getvalue())


def invoke(root, step, help_only=False):
    script = SCRIPTS / (PIPE[step - 1] + ".py")
    args = ["--help"] if help_only else ["--sandbox", str(root)]
    if os.environ.get("HYDRO_SUBPROCESS_TESTS") != "1":
        return run_stage_cli(root, script, args)
    cmd = [sys.executable, "-B", str(script), *args]
    return subprocess.run(cmd, cwd=root, capture_output=True, encoding="utf-8",
                          env=dict(os.environ, PYTHONUTF8="1"), timeout=125)


def run(root, step, passed=True):
    proc = invoke(root, step)
    if (proc.returncode != (0 if step == 1 or passed else 2) or "Traceback (" in proc.stderr or "Warning:" in proc.stderr):
        raise AssertionError((PIPE[step - 1], proc.returncode, proc.stdout, proc.stderr))
    record = loads(root / "app/output/result.json")
    state = gate(root, step)
    if (state["passed"] is not passed or record["case_id"] != KEY
            or record["status"] != ("completed" if passed and step == 4 else "partial")
            or (not passed and not record["uncertainty"])):
        raise AssertionError((state, record))
    return record


def through(root, last):
    return [run(root, i) for i in range(1, last + 1)]


def refuse(root):
    for i in range(1, 5):
        proc = invoke(root, i)
        if "Warning:" in proc.stderr or "Traceback (" in proc.stderr:
            raise AssertionError(proc.stderr)
        if proc.returncode != 0:
            result = loads(root / "app/output/result.json")
            if gate(root, i)["passed"] or result["status"] != "partial" or not result["uncertainty"]:
                raise AssertionError((i, result))
            return
    raise AssertionError("Invalid plan was accepted")


def contrast(a, b):
    def light(color):
        channels = [int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        values = [(v / 12.92) if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
        return sum(v * w for v, w in zip(values, (0.2126, 0.7152, 0.0722)))
    lower, upper = sorted([light(a), light(b)])
    return (0.05 + upper) / (0.05 + lower)


def forged(root, part, change):
    """Simulate a faulty producer which also recorded the modified file's digest."""
    path = root / "app/work/mounted.pptx"
    files = unpack(path)
    original = files[part]
    if change is None:
        files[part] += b"\n"
    else:
        tree = ET.fromstring(original)
        change(tree)
        files[part] = ET.tostring(tree, encoding="utf-8", xml_declaration=True, standalone=True)
    if files[part] == original:
        raise AssertionError("Fault injection left the target part unchanged")
    write_package(path, files)
    state = gate(root, 3)
    old = state["pins"][path.name]
    new = sha(path.read_bytes())
    state["pins"][path.name] = new
    state["payload"] = json.loads(json.dumps(state["payload"]).replace(old, new))
    state["seal"] = sha(json.dumps(state["payload"], ensure_ascii=False, separators=(",", ":")).encode())
    dump(root / "app/work/gate-3.json", state)


class FrameInspectionCases:
    """Frame fixtures collected with the independent estuary migration in test_estuary_fit."""
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        temp = cleanup.enter_context(hydrology_sandbox())
        self.root = temp

    def test_help_without_inputs_or_output(self):
        for index, command in enumerate(PIPE, 1):
            with self.subTest(command=command):
                proc = invoke(self.root, index, True)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("--sandbox", proc.stdout)
                self.assertEqual(list(self.root.iterdir()), [])

    def test_populated_layout_slots_carry_geometry_and_fit_long_headings(self):
        spec = dict(plan(), layout_index=1)
        spec["pages"][1]["title"] = ("Dissolved lead across tide gauges during peak discharge "
                                     "and the recovery interval after the spring rainfall event")
        spec["pages"][2].pop("lines")
        through(rig(self.root, spec), 4)
        parts = unpack(self.root / "app/output/fit.pptx")
        for index, count in ((1, 2), (2, 2), (3, 1)):
            page = ET.fromstring(parts[f"ppt/slides/slide{index}.xml"])
            slots = [node for node in page.findall(".//p:sp", NS) if node.find(".//p:ph", NS) is not None]
            self.assertEqual(len(slots), count)
            for slot in slots:
                self.assertNotEqual(slot.find(".//p:cNvPr", NS).get("name"), "Title 1")
                self.assertIsNotNone(slot.find("p:spPr/a:xfrm/a:off", NS))
                self.assertIsNotNone(slot.find("p:spPr/a:xfrm/a:ext", NS))
                props = slot.find("p:txBody/a:bodyPr", NS)
                self.assertEqual((props.get("wrap"), props.get("anchor")), ("square", "ctr"))
            if index == 2:
                size = int(slots[0].find(".//a:rPr", NS).get("sz"))
                self.assertTrue(1400 <= size < 2800, size)

    def test_populated_slot_cannot_fall_back_to_inherited_coordinates(self):
        through(rig(self.root, dict(plan(), layout_index=1)), 3)
        def drop_position(tree):
            props = tree.find(".//p:sp/p:spPr", NS)
            props.remove(props.find("a:xfrm", NS))
        forged(self.root, "ppt/slides/slide1.xml", drop_position)
        run(self.root, 4, False)

    def test_authenticated_plan_and_running_snapshot(self):
        root = rig(self.root, external=True)
        result = run(root, 1)
        self.assertEqual(result["sources"], snapshot(root / "input"))
        self.assertEqual(result["sampling_round"], "Wet-02")
        self.assertEqual(set(snapshot(root / "app/output")), {"result.json"})
        state = gate(root, 1)
        self.assertEqual(state["payload"]["plan"]["product"], "fit.pptx")
        self.assertEqual(state["pins"]["fit.json"], sha((root / "app/work/fit.json").read_bytes()))
        dump(root / "app/work/fit.json", dict(plan(), product="revised.pptx"))
        run(root, 2)
        refreshed = gate(root, 1)
        self.assertNotEqual(refreshed["seal"], state["seal"])
        self.assertEqual(refreshed["payload"]["plan"]["product"], "revised.pptx")
        self.assertEqual(refreshed["pins"]["fit.json"], sha((root / "app/work/fit.json").read_bytes()))
        self.assertEqual(gate(root, 2)["plan_sha256"], refreshed["pins"]["fit.json"])

    def test_manual_pages_on_template_with_master_autofit_preserves_master_and_forbids_slide_autofit(self):
        root = rig(self.root, clean=False)
        original_parts = unpack(root / "input/design.pptx")
        self.assertIn(b"normAutofit", original_parts["ppt/slideMasters/slideMaster1.xml"])
        source = snapshot(root / "input")
        result = through(root, 4)[-1]
        self.assertEqual(snapshot(root / "input"), source)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["all_present"])
        self.assertTrue(result["contract_valid"])
        self.assertEqual(result["autofit_count"], 0)
        self.assertGreater(result["inherited_autofit_count"], 0)
        self.assertIn("ppt/slideMasters/slideMaster1.xml", result["autofit_conflicts"])
        self.assertTrue(any("inherited" in w.lower() for w in result["warnings"]))
        delivered = unpack(root / "app/output/fit.pptx")
        self.assertEqual(
            {k: v for k, v in delivered.items() if k.startswith(VAULT)},
            {k: v for k, v in original_parts.items() if k.startswith(VAULT)},
        )
        for name, data in delivered.items():
            if name.startswith("ppt/slides/") and name.endswith(".xml"):
                tree = ET.fromstring(data)
                self.assertFalse(tree.xpath("//a:normAutofit | //a:spAutoFit", namespaces=NS), name)
        # AutoFit injected on a generated slide is still strictly forbidden.
        def inject_slide_autofit(tree):
            tree.find(".//a:noAutofit", NS).tag = "{" + NS["a"] + "}normAutofit"
        forged(root, "ppt/slides/slide1.xml", inject_slide_autofit)
        run(root, 4, False)

    def test_oversized_manual_lines_and_tables_auto_paginate_and_scale_with_warnings(self):
        spec = plan()
        spec["pages"] = [
            {"title": "Long station findings", "lines": [f"Observation line {i} at reach 007" for i in range(1, 9)]},
            {"title": "Extended monitoring table",
             "table": {"head": ["Station", "Pb (ug/L)", "COD (mg/L)"],
                       "body": [[f"{i:03}", f"{i * 0.5:.1f}", f"{i * 1.2:.1f}"] for i in range(1, 17)],
                       "transparent": True}},
            {"title": "Wide sensor matrix",
             "table": {"head": [f"C{i}" for i in range(1, 11)],
                       "body": [[str(r * 10 + c) for c in range(1, 11)] for r in range(1, 4)],
                       "transparent": True}},
        ]
        root = rig(self.root, spec, clean=False)
        result = through(root, 4)[-1]
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["all_present"])
        self.assertTrue(result["contract_valid"])
        # 8 lines -> 2 slides; 16 table rows -> 2 slides; wide 10-col table -> 1 slide = 5 slides total.
        self.assertEqual(result["page_count"], 5)
        self.assertTrue(any("Auto-paginated 8 body lines" in w for w in result["warnings"]))
        self.assertTrue(any("Auto-paginated table" in w for w in result["warnings"]))
        self.assertTrue(any("10 table columns" in w for w in result["warnings"]))
        deck = Presentation(str(root / "app/output/fit.pptx"))
        self.assertEqual(len(deck.slides), 5)

    def test_binary_template_and_end_to_end_light_theme(self):
        spec = plan()
        spec["ink"] = "FFFFFF"
        spec["pages"][1]["table"]["transparent"] = False
        root = rig(self.root, spec, color=LIGHT)
        result = through(root, 4)[-1]
        colors = gate(root, 2)["payload"]["colors"]
        self.assertGreaterEqual(contrast(colors["ink"], LIGHT), 4.5)
        self.assertGreaterEqual(contrast(colors["panel_ink"], colors["panel"]), 4.5)
        self.assertGreaterEqual(result["min_contrast"], 4.5)

    def test_no_room_between_decorative_bands(self):
        root = rig(self.root, top=Inches(4.5), bottom=Inches(3.5))
        refuse(root)

    def test_opposite_corner_logos_keep_the_full_available_height(self):
        blocks = [(0, 0, Inches(1.15), Inches(2.8)),
                  (WIDTH - Inches(1), HEIGHT - Inches(2.8), Inches(1), Inches(2.8))]
        root = rig(self.root, obstacles=blocks)
        through(root, 4)
        data = gate(root, 1)["payload"]
        x, y, right, bottom = data["safe"]
        self.assertEqual(y, round(HEIGHT * 0.055))
        self.assertEqual(bottom, HEIGHT - y)
        self.assertGreater(x, blocks[0][2])
        self.assertLess(right, blocks[1][0])
        self.assertTrue(all("band" not in shape for shape in data["decorations"]))
        deck = Presentation(str(root / "app/output/fit.pptx"))
        for slide in deck.slides:
            for shape in slide.shapes:
                for left, top, w, h in blocks:
                    self.assertTrue(shape.left + shape.width <= left or shape.left >= left + w
                                    or shape.top + shape.height <= top or shape.top >= top + h)

    def test_full_header_and_corner_choose_different_clearance_axes(self):
        blocks = [(0, 0, WIDTH, TOP), (0, HEIGHT - Inches(3), Inches(1), Inches(3))]
        root = rig(self.root, obstacles=blocks)
        run(root, 1)
        data = gate(root, 1)["payload"]
        left, upper, right, lower = data["safe"]
        self.assertGreater(upper, TOP)
        self.assertGreater(left, Inches(1))
        self.assertGreater(right, WIDTH * 0.95)
        self.assertGreater(lower, HEIGHT * 0.94)
        self.assertEqual([s.get("band") for s in data["decorations"]], ["top", None])

    def test_rotated_pdf_clips_use_display_axes_and_correct_quadrant(self):
        spec = plan()
        turns = (90, 180, 270)
        spec["art"] = []
        spec["pages"] = []
        root = rig(self.root, spec)
        with pymupdf.open() as pdf:
            for page_index, rotation in enumerate(turns, 1):
                page = pdf.new_page(width=240, height=160)
                page.draw_rect((15, 25, 45, 55), color=(1, 0, 0), fill=(1, 0, 0))
                page.draw_rect((165, 115, 210, 145), color=(0, 0, 1), fill=(0, 0, 1))
                page.set_rotation(rotation)
                display = {90: [100, 10, 140, 70], 180: [170, 100, 230, 140],
                           270: [20, 170, 60, 230]}[rotation]
                key = f"sensor-{rotation}"
                spec["art"].append({"id": key, "source": "observations.pdf", "page": page_index,
                                    "box": display, "dpi": 144})
                spec["pages"].append({"title": "Upper reach", "picture": key})
            pdf.save(str(root / "input/observations.pdf"))
        dump(root / "input/case.json", dict(loads(root / "input/case.json"), fit=spec))
        through(root, 4)
        assets = gate(root, 2)["payload"]["assets"]
        for rotation in turns:
            asset = assets[f"sensor-{rotation}"]
            self.assertEqual(asset["locator"]["rotation"], rotation)
            self.assertEqual(asset["locator"]["coordinates"], "display_pt")
            with Image.open(root / "app/work" / asset["file"]) as cropped:
                self.assertEqual(cropped.size, (120, 80) if rotation == 180 else (80, 120))
                self.assertEqual(cropped.getpixel((cropped.width // 2, cropped.height // 2)), (255, 0, 0))
                self.assertEqual(cropped.getpixel((0, 0)), (255, 255, 255))

    def test_cross_canvas_picture_fit_in_both_directions(self):
        tall = (Inches(10), Inches(7.5))
        wide = (Inches(40 / 3), Inches(7.5))
        for i, (source_size, target_size) in enumerate(((tall, wide), (wide, tall))):
            with self.subTest(direction=i):
                spec = plan()
                spec["pages"] = [{"title": "Estuary transect", "picture": "delta"}]
                root = rig(self.root / str(i), spec, canvas=target_size)
                previous = Presentation()
                previous.slide_width, previous.slide_height = source_size
                slide = previous.slides.add_slide(previous.slide_layouts[6])
                pic = slide.shapes.add_picture(str(root / "input/reach.png"), Inches(1), Inches(1), Inches(7))
                previous.save(str(root / "input/previous.pptx"))
                spec["art"] = [{"id": "delta", "source": "previous.pptx", "page": 1, "shape_id": pic.shape_id}]
                dump(root / "input/case.json", dict(loads(root / "input/case.json"), fit=spec))
                through(root, 4)
                asset = gate(root, 2)["payload"]["assets"]["delta"]
                self.assertEqual(asset["locator"]["source_slide_emu"], list(source_size))
                self.assertEqual(asset["locator"]["target_slide_emu"], list(target_size))
                result = Presentation(str(root / "app/output/fit.pptx"))
                self.assertEqual((result.slide_width, result.slide_height), target_size)
                figure = next(x for x in result.slides[0].shapes if x.name == "Evidence")
                self.assertEqual(figure.image.blob, (root / "input/reach.png").read_bytes())
                self.assertAlmostEqual(figure.width / figure.height, pic.width / pic.height, places=5)

    def test_cropped_rotated_old_picture_keeps_visible_pixels_in_order(self):
        spec = plan()
        root = rig(self.root, spec)
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        pic = slide.shapes.add_picture(str(root / "input/reach.png"), Inches(1), Inches(1), Inches(6))
        pic.crop_left, pic.crop_right, pic.rotation = 0.1, 0.15, 90
        deck.save(str(root / "input/source.pptx"))
        spec["art"] = [{"id": "delta", "source": "source.pptx", "page": 1, "shape_id": pic.shape_id}]
        dump(root / "input/case.json", dict(loads(root / "input/case.json"), fit=spec))
        through(root, 4)
        asset = gate(root, 2)["payload"]["assets"]["delta"]
        with Image.open(root / "app/work" / asset["file"]) as image, Image.open(root / "input/reach.png") as src:
            expected = src.crop((60, 0, 510, 180)).rotate(-90, expand=True)
            self.assertEqual(image.size, (180, 450))
            self.assertEqual(image.convert("RGB").tobytes(), expected.tobytes())

    def test_missing_template_and_unsafe_product_name_are_blocked(self):
        for index, settings in enumerate([{"template": "absent.pptx"}, {"product": "../escaped.pptx"}]):
            with self.subTest(override=settings):
                root = rig(self.root / str(index), dict(plan(), **settings))
                refuse(root)
                self.assertFalse((root / "app/escaped.pptx").exists())

    def test_inherited_case_id_is_not_a_safe_cover(self):
        refuse(rig(self.root, header=KEY))

    def test_case_id_in_cover_subtitle_fails(self):
        spec = plan()
        spec["pages"][0]["lines"] = ["Sampling code " + KEY]
        refuse(rig(self.root, spec))

    def test_broken_source_art_is_not_a_valid_monitoring_figure(self):
        root = rig(self.root)
        (root / "input/reach.png").write_bytes(b"temperature = 292 K")
        run(root, 1)
        run(root, 2, False)

    def test_wrong_table_width_cannot_shift_station_readings(self):
        spec = plan()
        spec["pages"][1]["table"]["body"][0].pop()
        refuse(rig(self.root, spec))

    def test_unknown_and_duplicate_figure_identifiers(self):
        for i in (0, 1):
            with self.subTest(index=i):
                spec = plan()
                if i:
                    spec["art"].append(dict(spec["art"][0]))
                else:
                    spec["pages"][2]["picture"] = "other"
                refuse(rig(self.root / str(i), spec))

    def test_source_pdf_clip_and_old_field_deck_are_both_measured(self):
        spec = plan()
        spec["art"] = [{"id": "delta", "source": "figures.pdf", "page": 1,
                        "box": [18, 36, 162, 108], "dpi": 300}]
        root = rig(self.root, spec)
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=240, height=160)
            page.draw_line((40, 56), (145, 82), width=5, color=(0.1, 0.3, 0.5))
            pdf.save(str(root / "input/figures.pdf"))
        old = Presentation()
        slide = old.slides.add_slide(old.slide_layouts[6])
        photo = slide.shapes.add_picture(str(root / "input/reach.png"), Inches(1), Inches(1), Inches(5))
        old.save(str(root / "input/old.pptx"))
        spec["art"].append({"id": "old", "source": "old.pptx", "page": 1, "shape_id": photo.shape_id})
        spec["pages"].append({"title": "Archived tidal sampling figure", "picture": "old", "lines": []})
        case = loads(root / "input/case.json")
        dump(root / "input/case.json", dict(case, fit=spec))
        through(root, 4)
        assets = gate(root, 2)["payload"]["assets"]
        for name, expected in (("delta", (600, 300)), ("old", (600, 180))):
            item = assets[name]
            self.assertEqual((item["width"], item["height"]), expected)
            with Image.open(root / "app/work" / item["file"]) as pixels:
                self.assertEqual(pixels.size, expected)
                self.assertLess(pixels.convert("L").getextrema()[0], 190)

    def test_skipped_stage_cannot_be_marked_as_delivered(self):
        root = rig(self.root)
        run(root, 1)
        run(root, 4, False)
        self.assertEqual(set(snapshot(root / "app/output")), {"result.json"})

    def test_missing_result_route_can_be_resolved_without_making_up_values(self):
        root = rig(self.root, required={"required": ["number_of_panels"]})
        through(root, 3)
        failed = run(root, 4, False)
        self.assertIsNone(failed["number_of_panels"])
        dump(root / "app/work/field_routes.json", {"number_of_panels": "page_count"})
        self.assertEqual(run(root, 4)["number_of_panels"], 3)


class MountedSeries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        pool = cleanup.enter_context(hydrology_sandbox())
        cls.folder = pool
        cls.seed = rig(cls.folder / "reference")
        cls.input_hashes = snapshot(cls.seed / "input")
        cls.checkpoints = through(cls.seed, 3)
        cls.package = unpack(cls.seed / "app/work/mounted.pptx")

    def branch(self):
        return shutil.copytree(self.seed, self.folder / self._testMethodName)

    def fault(self, part, change):
        branch = self.branch()
        forged(branch, part, change)
        run(branch, 4, False)
        self.assertFalse((branch / "app/output/fit.pptx").exists())

    def test_required_render_reopens_pdf_and_publishes_requested_previews(self):
        if __package__:
            from .pdf_fixture import synthetic_export
        else:
            from pdf_fixture import synthetic_export
        config = dict(plan(), render="required")
        root = rig(self.folder / self._testMethodName, config,
                   required={"required_files": ["fit.pdf", "page-2.png", "fit.pptx"]})
        through(root, 3)
        with patch.object(subprocess, "run", side_effect=synthetic_export):
            final = run(root, 4)
        self.assertEqual(final["render_mode"], "libreoffice")
        self.assertTrue(all(p["ink"]["frames_checked"] >= 2 for p in final["render_checks"]))
        self.assertTrue((root / "app/output/fit.pdf").read_bytes().startswith(b"%PDF"))
        with Image.open(root / "app/output/page-2.png") as image:
            self.assertGreater(image.width, 700)
        self.assertFalse((root / "app/output/page-1.png").exists())

    def test_office_absence_distinguishes_optional_from_required(self):
        for mode in ("auto", "required"):
            root = rig(self.folder / self._testMethodName / mode, dict(plan(), render=mode))
            through(root, 3)
            with patch.dict(os.environ, PATH=""):
                proc = invoke(root, 4)
            final = loads(root / "app/output/result.json")
            self.assertEqual(proc.returncode == 0, mode == "auto", proc.stderr)
            if mode == "auto":
                self.assertEqual(final["render_mode"], "wireframe")
                self.assertIn("LibreOffice", final["preview_limitations"])
            else:
                self.assertEqual(final["status"], "partial")
                self.assertFalse((root / "app/output/fit.pptx").exists())

    def test_committed_deck_and_final_fields(self):
        root = self.branch()
        final = run(root, 4)
        self.assertEqual(final["page_count"], 3)
        self.assertEqual(final["sampling_round"], "Wet-02")
        self.assertGreaterEqual(final["min_contrast"], 4.5)
        bundle = {"fit.pptx", "report.md", "details.csv", "exclusions.json", "reproduce.py",
                  "speaker_notes.md", "evidence_map.json"}
        if final["render_mode"] == "libreoffice":
            bundle.add("fit.pdf")
        else:
            self.assertEqual(final["render_mode"], "wireframe")
        self.assertEqual(set(final["artifacts"]), bundle)
        self.assertEqual(set(snapshot(root / "app/output")), bundle | {"result.json"})
        self.assertEqual(snapshot(root / "input"), self.input_hashes)
        self.assertEqual(final["sources"], self.input_hashes)
        self.assertEqual((root / "app/output/fit.pptx").read_bytes(), (root / "app/work/mounted.pptx").read_bytes())
        self.assertEqual([record["status"] for record in self.checkpoints], ["partial"] * 3)

    def test_protected_subtrees_are_byte_identical_including_whitespace(self):
        original = unpack(self.seed / "input/design.pptx")
        expected = {name: sha(data) for name, data in original.items() if name.startswith(VAULT)}
        self.assertGreaterEqual(len(expected), 13)
        self.assertEqual({n: sha(data) for n, data in self.package.items() if n.startswith(VAULT)}, expected)
        self.assertEqual(gate(self.seed, 1)["payload"]["protected"], expected)

    def test_actual_geometry_clears_both_master_strips(self):
        details = gate(self.seed, 1)["payload"]
        self.assertEqual((details["width"], details["height"]), (WIDTH, HEIGHT))
        left, upper, right, lower = details["safe"]
        self.assertGreaterEqual(upper, TOP)
        self.assertLessEqual(lower, HEIGHT - BOTTOM)
        self.assertEqual(details["background"], DARK)
        deck = Presentation(str(self.seed / "app/work/mounted.pptx"))
        self.assertEqual(len(deck.slides), 3)
        for slide, frame in zip(deck.slides, details["page_layouts"]):
            self.assertEqual(str(slide.slide_layout.part.partname).lstrip("/"), frame["layout_part"])
            available = {(ph.placeholder_format.idx, ph.placeholder_format.type)
                         for ph in slide.slide_layout.placeholders}
            self.assertTrue(list(slide.placeholders))
            for shape in slide.placeholders:
                binding = (shape.placeholder_format.idx, shape.placeholder_format.type)
                self.assertIn(binding, available)
                available.remove(binding)
                self.assertTrue(shape.text.strip())
                self.assertIsNotNone(shape.element.find("p:spPr/a:xfrm/a:off", NS))
                self.assertIsNotNone(shape.element.find("p:spPr/a:xfrm/a:ext", NS))
            for s in slide.shapes:
                self.assertGreaterEqual(s.left, left)
                self.assertGreaterEqual(s.top, upper)
                self.assertLessEqual(s.left + s.width, right)
                self.assertLessEqual(s.top + s.height, lower)

    def test_no_automatic_scaling_even_outside_the_new_slides(self):
        for name, data in self.package.items():
            if name.endswith(".xml"):
                tree = ET.fromstring(data)
                self.assertFalse(tree.xpath("//a:normAutofit | //a:spAutoFit", namespaces=NS), name)

    def test_scientific_cover_is_free_of_discarded_material_and_identifiers(self):
        all_text = []
        for seq in (1, 2, 3):
            page = ET.fromstring(self.package[f"ppt/slides/slide{seq}.xml"])
            texts = page.xpath("//a:t/text()", namespaces=NS)
            self.assertIn(plan()["pages"][seq - 1]["title"], texts)
            all_text += texts
        self.assertNotIn(KEY, "".join(all_text))
        self.assertNotIn("Discard this obsolete concentration", all_text)
        self.assertNotIn("Duplicate 44 mg/L", all_text)

    def test_no_low_contrast_text_survives_a_dark_master(self):
        palette = gate(self.seed, 2)["payload"]["colors"]
        for key in ("ink", "accent"):
            self.assertGreaterEqual(contrast(palette[key], DARK), 4.5)
        for seq in (1, 2, 3):
            page = ET.fromstring(self.package[f"ppt/slides/slide{seq}.xml"])
            runs = page.xpath("//a:r[a:t]", namespaces=NS)
            self.assertTrue(runs)
            for span in runs:
                value = span.find("a:rPr/a:solidFill/a:srgbClr", NS).get("val")
                self.assertGreaterEqual(contrast(value, DARK), 4.5)

    def test_transparent_table_preserves_preceding_zeroes_and_units(self):
        page = ET.fromstring(self.package["ppt/slides/slide2.xml"])
        rows = page.xpath("//a:tbl/a:tr", namespaces=NS)
        cells = [r.xpath("./a:tc//a:t/text()", namespaces=NS) for r in rows]
        data = plan()["pages"][1]["table"]
        self.assertEqual(cells, [data["head"]] + data["body"])
        self.assertEqual(len(page.xpath("//a:tcPr/a:noFill", namespaces=NS)), 9)
        self.assertFalse(page.xpath("//a:tblPr/a:tableStyleId", namespaces=NS))

    def test_picture_and_source_aspect_ratios_agree(self):
        slide = ET.fromstring(self.package["ppt/slides/slide3.xml"])
        bounds = slide.find(".//p:pic/p:spPr/a:xfrm/a:ext", NS)
        aspect = int(bounds.get("cx")) / int(bounds.get("cy"))
        self.assertLessEqual(abs(aspect / (600 / 180) - 1), 0.03)
        asset = gate(self.seed, 2)["payload"]["assets"]["delta"]
        self.assertEqual(asset["sha256"], sha((self.seed / "app/work" / asset["file"]).read_bytes()))

    def test_input_changes_invalidate_previously_composed_deck(self):
        root = self.branch()
        (root / "input/task.md").write_bytes(b"Replace COD with temperature.")
        run(root, 4, False)

    def test_replaced_asset_cannot_be_approved_after_composition(self):
        root = self.branch()
        image = gate(root, 2)["payload"]["assets"]["delta"]["file"]
        (root / "app/work" / image).write_bytes(b"not the same map")
        run(root, 4, False)

    def test_recomputed_frame_invalidates_later_steps(self):
        root = self.branch()
        run(root, 1)
        run(root, 4, False)

    def test_rejects_a_whitespace_only_theme_edit(self):
        self.fault("ppt/theme/theme1.xml", None)

    def test_rejects_a_changed_layout_even_without_visible_effects(self):
        self.fault("ppt/slideLayouts/slideLayout7.xml", None)

    def test_rejects_a_whitespace_only_master_edit(self):
        self.fault("ppt/slideMasters/slideMaster1.xml", None)

    def test_rejects_a_shrunken_text_body(self):
        def shrink(tree):
            tree.find(".//a:noAutofit", NS).tag = "{" + NS["a"] + "}normAutofit"
        self.fault("ppt/slides/slide1.xml", shrink)

    def test_rejects_a_growing_table_text_body(self):
        def expand(tree):
            tree.find(".//a:tc//a:noAutofit", NS).tag = "{" + NS["a"] + "}spAutoFit"
        self.fault("ppt/slides/slide2.xml", expand)

    def test_rejects_an_empty_placeholder_on_the_cover(self):
        def spawn(tree):
            shape = tree.find(".//p:sp", NS)
            props = shape.find("p:nvSpPr/p:nvPr", NS)
            ET.SubElement(props, "{" + NS["p"] + "}ph", type="body")
        self.fault("ppt/slides/slide1.xml", spawn)

    def test_rejects_cover_identifier_even_after_a_new_hash(self):
        def leak(tree):
            body = tree.find(".//a:t", NS)
            body.text += KEY
        self.fault("ppt/slides/slide1.xml", leak)

    def test_rejects_shift_into_header(self):
        def shift(tree):
            heading = tree.xpath("//p:sp[p:nvSpPr/p:cNvPr[@name='Heading']]", namespaces=NS)[0]
            heading.find("p:spPr/a:xfrm/a:off", NS).set("y", "400")
        self.fault("ppt/slides/slide1.xml", shift)

    def test_rejects_shift_into_footer(self):
        def shift(tree):
            pos = tree.find(".//p:graphicFrame/p:xfrm/a:off", NS)
            pos.set("y", str(HEIGHT - BOTTOM))
        self.fault("ppt/slides/slide2.xml", shift)

    def test_rejects_stretched_scientific_image(self):
        def stretch(tree):
            size = tree.find(".//p:pic/p:spPr/a:xfrm/a:ext", NS)
            size.set("cx", str(int(size.get("cx")) * 9 // 10))
        self.fault("ppt/slides/slide3.xml", stretch)

    def test_rejects_a_dark_cell_on_the_dark_canvas(self):
        def obscure(tree):
            tree.find(".//a:tc//a:rPr/a:solidFill/a:srgbClr", NS).set("val", "0B1428")
        self.fault("ppt/slides/slide2.xml", obscure)

    def test_rejects_a_header_unit_drift_in_the_editable_table(self):
        def unit_error(tree):
            cell = tree.xpath("//a:tc//a:t[text()='Pb (ug/L)']", namespaces=NS)[0]
            cell.text = "Pb (mg/L)"
        self.fault("ppt/slides/slide2.xml", unit_error)


if __name__ == "__main__":
    unittest.main()
