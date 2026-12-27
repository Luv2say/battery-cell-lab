"""Offline acceptance tests for carrying a watershed series into a fresh case."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    from catalog_symbols import css_hex, extent, read_terms, seal
    from network_design import check_counts
finally:
    sys.path.pop(0)


BLUE = "#0072B2"
CONNECTOR = "#224466"
OUTLINE = "#404040"
PRODUCTS = ["figures/series_a.svg", "figures/series_b.svg"]
TUBE_PATH = "M5 2 H17 V24 Q11 34 5 24 Z"
TUBE = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 22 32">
  <path id="wall" d="{TUBE_PATH}" fill="#1b9399"/>
  <rect x="3" y="1" width="16" height="3" fill="#e3ac43"/>
</svg>"""
STYLE = {
    "palette": [BLUE, "#D55E00", "#009E73"], "font_family": "Arial",
    "font_sizes": {"label": 16, "title": 18}, "text_color": "#132435",
    "connector_color": CONNECTOR, "connector_width": 2.5,
    "stroke_width": 2, "stroke_color": OUTLINE, "max_shift": 20,
}
TERMS = "variant,preferred\nSample tube,Vial\nCO,Carbon monoxide\n"
EDGE = {"x1": "222", "y1": "50", "x2": "398", "y2": "50", "stroke-dasharray": "6 4",
        "marker-end": "url(#arrow)"}


def diagram(color, mass=10):
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="520" height="230" viewBox="0 0 520 230">
  <defs><marker id="arrow" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto">
    <path d="M0 0 L5 3 L0 6 Z" fill="gray"/>
  </marker></defs>
  <rect id="n" x="150" y="28" width="64" height="44" fill="{color}"
        fill-opacity="0.4" opacity="0.7" stroke="#404040" stroke-width="1"/>
  <line id="flow" x1="222" y1="50" x2="398" y2="50" stroke="#777"
        stroke-dasharray="6 4" marker-end="url(#arrow)"/>
  <g class="tube">
    <rect x="18" y="30" width="44" height="64" fill="#aaa"/>
    <text id="label" x="18" y="125">Sample <tspan font-style="italic">tube</tspan></text>
    <g transform="translate(0,0)"><text id="power" x="18" y="160">5 mW</text></g>
  </g>
  <text id="mass" x="150" y="103">CO {mass} mg</text>
  <text id="formula" x="150" y="135">CO2 10 mg / CO₂ 10 mg</text>
  <text id="shift" x="150" y="165">CO<tspan id="sub" baseline-shift="sub">2</tspan> / COD 0.0 mg/L / CO⁺ CO⁻ CO²</text>
  <text class="title" id="title" x="150" y="206">Wetland discharge</text>
</svg>"""


def save(path, data):
    path.write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode())


def load(path):
    return json.loads(path.read_bytes())


def ids(root):
    return {node.get("id"): node for node in root.iter() if node.get("id")}


def words(node):
    return "".join(node.itertext())


def run_cli(root, script="catalog_symbols", *flags):
    command = [sys.executable, "-B", str(SCRIPTS / (script + ".py")), "--sandbox", str(root), *flags]
    proc = subprocess.run(command, capture_output=True, encoding="utf-8", cwd=root, timeout=60,
                          env=dict(os.environ, PYTHONUTF8="1", TEMP=str(root), TMP=str(root), TMPDIR=str(root)))
    if "Traceback (" in proc.stderr:
        raise AssertionError(proc.stderr)
    return proc, load(root / "app/output/result.json")


def build(root):
    proc, result = run_cli(root, "catalog_symbols", "--build")
    if proc.returncode or result["status"] != "completed" or not result["all_present"]:
        raise AssertionError((proc.stdout, proc.stderr, result["uncertainty"]))
    return result


def fixture(root):
    raw = root / "input"
    raw.mkdir(parents=True)
    save(raw / "case.json", {"case_id": "wetland-AB", "output_contract": {"required_files": PRODUCTS}})
    save(raw / "style.json", STYLE)
    save(raw / "assets_map.json", {"assets": {"tube": {"source": "tube.svg"}},
                                   "required_counts": {"tube": {"series_a": 1, "series_b": 1}}})
    for name, content in (("tube.svg", TUBE), ("terms.csv", TERMS),
                          ("series_a.svg", diagram("rgba(255,70,0,0.5)")),
                          ("series_b.svg", diagram("rgba(0,190,230,0.5)"))):
        (raw / name).write_bytes(content.encode())
    return raw


def panels(root):
    for name in PRODUCTS:
        yield ET.parse(root / "app/output" / name).getroot()


class SeriesAcceptance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="wm-series-", dir=ROOT)
        cls.addClassCleanup(folder.cleanup)
        cls.area = Path(folder.name)
        cls.base = cls.area / "approved"
        fixture(cls.base)
        cls.result = build(cls.base)

    def fresh(self):
        root = self.area / self._testMethodName
        return root, fixture(root)

    def assert_tube(self, tree):
        uses = tree.findall(".//{*}use")
        self.assertEqual(len(uses), 1)
        use = uses[0]
        self.assertEqual(use.get("data-asset"), "tube")
        self.assertTrue(use.get("href", "").startswith("#wm-sym-tube"))
        symbol = tree.find(f".//{{*}}defs/{{*}}symbol[@id='{use.get('href')[1:]}']")
        self.assertIsNotNone(symbol)
        self.assertEqual(symbol.get("data-asset"), "tube")
        self.assertRegex(symbol.get("data-source", ""), r"^[0-9a-f]{64}$")
        self.assertEqual(symbol.find("{*}path").get("d"), TUBE_PATH)
        self.assertEqual(symbol.find("{*}path").get("fill"), "#1b9399")
        self.assertEqual(symbol.find("{*}rect").get("fill"), "#e3ac43")
        return use

    def test_subdirectory_delivery_preserves_directed_dashed_connections(self):
        self.assertEqual(self.result["asset_counts"], {"tube": 2})
        self.assertEqual({i["product"]: i["asset_counts"] for i in self.result["figures"]},
                         {name: {"tube": 1} for name in PRODUCTS})
        for tree in panels(self.base):
            self.assert_tube(tree)
            nodes = ids(tree)
            self.assertEqual({key: nodes["flow"].get(key) for key in EDGE}, EDGE)
            self.assertEqual(nodes["flow"].get("stroke").upper(), CONNECTOR)
            self.assertEqual(float(nodes["flow"].get("stroke-width")), 2.5)
            self.assertEqual(nodes["arrow"].get("orient"), "auto")
            self.assertEqual(nodes["arrow"][0].get("d"), "M0 0 L5 3 L0 6 Z")
            self.assertEqual(nodes["arrow"][0].get("fill").upper(), CONNECTOR)
        inventory = load(self.base / "app/work/gate-1.json")["payload"]["inventory"]
        for name in PRODUCTS:
            frozen = inventory[Path(name).name]["science"]
            labels = {row["id"]: row for row in frozen["labels"]}
            self.assertEqual(labels["label"]["text"], "Sample tube")
            self.assertEqual(labels["power"]["measurements"], ["5 mW"])
            self.assertIn("0.0 mg/L", labels["shift"]["measurements"])
            self.assertIn("2", labels["shift"]["shifted"])
            self.assertEqual(frozen["node_count"], 2)
            self.assertEqual(frozen["edges"][0]["x2"], "398")
            self.assertEqual(frozen["edges"][0]["stroke-dasharray"], "6 4")
            self.assertEqual(frozen["markers"]["arrow"][0]["geometry"]["orient"], "auto")

    def assert_node(self, tree, fill=BLUE):
        node = ids(tree)["n"]
        self.assertEqual(node.get("fill").upper(), fill)
        self.assertEqual(float(node.get("fill-opacity")), 0.2)
        self.assertEqual(float(node.get("opacity")), 0.7)
        self.assertEqual(node.get("stroke").upper(), OUTLINE)
        self.assertEqual(float(node.get("stroke-width")), 2)

    def test_unmarked_identity_keeps_one_fill_independent_of_outline_and_alpha(self):
        for tree in panels(self.base):
            self.assert_node(tree)
            nodes = ids(tree)
            self.assertEqual(nodes["label"].get("fill").upper(), STYLE["text_color"])
            self.assertEqual(float(nodes["label"].get("font-size")), 16)
            self.assertEqual(float(nodes["title"].get("font-size")), 18)

    def test_semantic_identity_survives_reordered_nodes_and_new_panel(self):
        root, raw = self.fresh()
        for i, name in enumerate(PRODUCTS):
            path = raw / Path(name).name
            source = path.read_text("utf-8")
            other = (f'<polygon id="bank-{i}" data-slot="bank" points="430,30 480,30 450,65" '
                     f'fill="{("teal", "purple")[i]}"/>')
            if i:
                source = source.replace('<rect id="n"', other + '<rect id="n"')
            else:
                source = source.replace("</svg>", other + "</svg>")
            path.write_bytes(source.encode())
        build(root)
        first, second = panels(root)
        self.assert_node(first)
        self.assert_node(second)
        bank = ids(first)["bank-0"].get("fill")
        self.assertNotEqual(bank.upper(), BLUE)
        self.assertEqual(ids(second)["bank-1"].get("fill").upper(), bank.upper())
        follow = self.inherited_case("reordered")
        shutil.copyfile(root / "app/output/style.json", follow / "input/style.json")
        path = follow / "input/series_c.svg"
        source = path.read_text("utf-8").replace('<rect id="n"', other.replace("bank-1", "bank-c") + '<rect id="n"')
        path.write_bytes(source.encode())
        build(follow)
        added = ET.parse(follow / "app/output/figures/series_c.svg").getroot()
        self.assert_node(added)
        self.assertEqual(ids(added)["bank-c"].get("fill").upper(), bank.upper())

    def test_explicit_identity_and_class_beat_remap_which_beats_palette(self):
        root, raw = self.fresh()
        save(raw / "style.json", dict(STYLE, palette=["#D55E00", BLUE],
                                     color_map={"#FF4600": BLUE, "#00bee6": BLUE}))
        build(root)
        for tree in panels(root):
            self.assert_node(tree)
        data = load(raw / "case.json")
        data["motifs"] = {"identity_colors": {"n": "#329966"}, "class_colors": {"bank": "#653C91"},
                          "font_family": "Verdana", "terms": {"Sample tube": "Sampler"}}
        save(raw / "case.json", data)
        for name in PRODUCTS:
            path = raw / Path(name).name
            source = path.read_text("utf-8").replace('id="n"', 'id="n" class="bank"')
            source = source.replace("</svg>", '<circle id="b" class="other bank" cx="450" cy="60" r="12" fill="#ff4600"/></svg>')
            path.write_bytes(source.encode())
        build(root)
        for tree in panels(root):
            self.assert_node(tree, "#329966")
            self.assertEqual(ids(tree)["b"].get("fill").upper(), "#653C91")
            self.assertEqual(ids(tree)["label"].get("font-family"), "Verdana")
            self.assertEqual(words(ids(tree)["label"]), "Sampler")

    def test_terms_cross_runs_without_expanding_carbon_dioxide_or_ions(self):
        for tree in panels(self.base):
            nodes = ids(tree)
            self.assertEqual(words(nodes["label"]), "Vial")
            self.assertEqual(nodes["label"][0].get("font-style"), "italic")
            self.assertEqual(words(nodes["mass"]), "Carbon monoxide 10 mg")
            self.assertEqual(words(nodes["formula"]), "CO2 10 mg / CO₂ 10 mg")
            self.assertEqual(words(nodes["shift"]), "CO2 / COD 0.0 mg/L / CO⁺ CO⁻ CO²")
            self.assertEqual((nodes["sub"].text, nodes["sub"].get("baseline-shift")), ("2", "sub"))

    def test_custom_palette_semantic_slots_and_inherited_opacity(self):
        root, raw = self.fresh()
        save(raw / "style.json", dict(STYLE, palette={"wetland": BLUE, "inlet": BLUE, "soil": "#D55E00"},
                                     identity_colors={"sediment": "#D55E00"}))
        for i, name in enumerate(PRODUCTS):
            path = raw / Path(name).name
            source = path.read_text("utf-8").replace(
                "</svg>", f'<g fill-opacity="60%" opacity="0.75"><ellipse id="point-{i}" data-slot="sediment" '
                'cx="460" cy="74" rx="12" ry="8" fill="#1238"/></g></svg>')
            path.write_bytes(source.encode())
        build(root)
        for i, tree in enumerate(panels(root)):
            node = ids(tree)[f"point-{i}"]
            self.assertEqual(node.get("fill").upper(), "#D55E00")
            self.assertAlmostEqual(float(node.get("fill-opacity")), 0.6 * 0x88 / 255)
            self.assertIs(tree.find(".//{*}g[@opacity='0.75']/{*}ellipse"), node)

    def test_unmarked_path_and_polyline_keep_dashes_and_coordinates(self):
        root, raw = self.fresh()
        extra = ('<g stroke-opacity="40%" opacity="0.75"><path id="ditch" d="M150 15 H390" fill="none" '
                 'stroke="rgba(1, 2, 3, 0.5)" marker-start="url(#arrow)" stroke-dasharray="7 2"/>'
                 '<polyline id="bank" points="405,25 480,25 480,72" fill="none" stroke="silver"/></g>')
        path = raw / "series_a.svg"
        source = path.read_text("utf-8").replace("</svg>", extra + "</svg>")
        source = source.replace('fill="gray"', 'fill="#1238" fill-opacity="60%" opacity="0.8"')
        path.write_bytes(source.encode())
        build(root)
        nodes = ids(next(panels(root)))
        for name in ("ditch", "bank"):
            self.assertEqual(nodes[name].get("stroke").upper(), CONNECTOR)
            self.assertEqual(float(nodes[name].get("stroke-width")), 2.5)
            self.assertEqual(nodes[name].get("fill"), "none")
        self.assertEqual(nodes["ditch"].get("d"), "M150 15 H390")
        self.assertEqual(nodes["ditch"].get("stroke-dasharray"), "7 2")
        self.assertEqual(nodes["ditch"].get("marker-start"), "url(#arrow)")
        self.assertEqual(float(nodes["ditch"].get("stroke-opacity")), 0.2)
        self.assertEqual(nodes["arrow"][0].get("fill").upper(), CONNECTOR)
        self.assertAlmostEqual(float(nodes["arrow"][0].get("fill-opacity")), 0.6 * 0x88 / 255)
        self.assertEqual(nodes["arrow"][0].get("opacity"), "0.8")
        self.assertEqual(nodes["bank"].get("points"), "405,25 480,25 480,72")

    def test_circle_ellipse_and_path_preserve_their_distinct_viewports(self):
        root, raw = self.fresh()
        groups = [
            ('data-node="tube"', '<circle cx="55" cy="50" r="22"/>', (33, 28, 44, 44)),
            ('data-label="tube"', '<ellipse cx="180" cy="50" rx="22" ry="32"/>', (158, 18, 44, 64)),
            ('data-asset="tube"', '<path d="M283 18 h44 v64 h-44 Z"/>', (283, 18, 44, 64)),
            ('aria-label="tube"', '<rect x="408" y="18" width="44" height="64"/>', (408, 18, 44, 64)),
        ]
        body = "".join(f'<g {attr}>{shape}<text x="{box[0]}" y="120">{index} mg</text></g>'
                       for index, (attr, shape, box) in enumerate(groups))
        (raw / "series_a.svg").write_bytes(
            f'<svg xmlns="http://www.w3.org/2000/svg" width="520" height="150">{body}</svg>'.encode())
        save(raw / "assets_map.json", {"assets": {"tube": "tube.svg"},
                                      "required_counts": {"series_a": {"tube": 4}, "series_b": {"tube": 1}}})
        build(root)
        tree = next(panels(root))
        self.assertEqual(len(tree.findall(".//{*}symbol")), 1)
        rendered = tree.findall("./{*}g")
        self.assertEqual(len(rendered), len(groups))
        for index, (group, (_, _, expected)) in enumerate(zip(rendered, groups)):
            use = group.find("{*}use")
            self.assertEqual(use.get("data-asset"), "tube")
            self.assertEqual(tuple(float(use.get(k)) for k in ("x", "y", "width", "height")), expected)
            self.assertEqual(words(group.find("{*}text")), f"{index} mg")
            self.assertEqual(len(group), 2)

    def test_explicit_binding_takes_precedence_over_class_and_keeps_two_symbols(self):
        root, raw = self.fresh()
        (raw / "gauge.svg").write_bytes(TUBE.replace("#1b9399", "#753145").encode())
        save(raw / "assets_map.json", {"assets": {"tube": "tube.svg", "gauge": "gauge.svg"},
                                       "bindings": {"station": "gauge"},
                                       "required_counts": {"gauge": 1, "tube": 1}})
        path = raw / "series_a.svg"
        path.write_bytes(path.read_bytes().replace(b'class="tube"', b'class="tube" aria-label="station"'))
        result = build(root)
        self.assertEqual(result["asset_counts"], {"gauge": 1, "tube": 1})
        first, second = panels(root)
        self.assertEqual(first.find(".//{*}use").get("data-asset"), "gauge")
        self.assertEqual(first.find(".//{*}symbol/{*}path").get("fill"), "#753145")
        self.assert_tube(second)

    def test_placeholder_replaced_in_place_with_nested_measurements_intact(self):
        for tree in panels(self.base):
            use = self.assert_tube(tree)
            group = tree.find(".//{*}g[@class='tube']")
            self.assertIs(group.find("{*}use"), use)
            self.assertIsNone(group.find("{*}rect"))
            self.assertEqual([float(use.get(k)) for k in ("x", "y", "width", "height")], [18, 30, 44, 64])
            self.assertEqual(words(group.find("{*}text")), "Vial")
            nested = group.find("{*}g")
            self.assertEqual(nested.get("transform"), "translate(0,0)")
            self.assertEqual(words(nested.find("{*}text")), "5 mW")

    def test_asset_and_generated_ids_can_already_belong_to_original_objects(self):
        root, raw = self.fresh()
        for i, name in enumerate(PRODUCTS):
            path = raw / Path(name).name
            source = path.read_text("utf-8").replace('<g class="tube">', '<g id="tube">')
            if i:
                source = source.replace("<defs>", '<defs><title id="wm-sym-tube">Original</title>')
            path.write_bytes(source.encode())
        build(root)
        for i, tree in enumerate(panels(root)):
            use = self.assert_tube(tree)
            self.assertIs(ids(tree)["tube"].find("{*}use"), use)
            keys = [node.get("id") for node in tree.iter() if node.get("id")]
            self.assertEqual(len(keys), len(set(keys)))
            if i:
                self.assertNotEqual(use.get("href"), "#wm-sym-tube")
                self.assertEqual(ids(tree)["wm-sym-tube"].text, "Original")
            else:
                self.assertEqual(use.get("href"), "#wm-sym-tube")

    def inherited_case(self, suffix, local=False, counts=None):
        root = self.area / self._testMethodName / suffix
        raw = root / "input"
        raw.mkdir(parents=True)
        for name in ("style.json", "assets_map.json", "terms.csv"):
            shutil.copyfile(self.base / "app/output" / name, raw / name)
        target = "figures/series_c.svg"
        case = {"case_id": "wetland-C", "inherit": True,
                "figures": [{"source": "series_c.svg", "product": target}],
                "output_contract": {"required_files": [target]}}
        if counts is not None:
            case["required_counts"] = counts
        save(raw / "case.json", case)
        (raw / "series_c.svg").write_bytes(diagram("hsla(120, 80%, 50%, 0.5)", mass=14).encode())
        if local:
            shutil.copyfile(self.base / "input/tube.svg", raw / "tube.svg")
        return root

    def test_export_includes_approved_svg_and_effective_palette_and_styles(self):
        out = self.base / "app/output"
        data = load(out / "assets_map.json")
        self.assertTrue({"assets", "bindings", "required_counts"} <= data.keys())
        asset = data["assets"]["tube"]
        self.assertEqual(ET.fromstring(asset["inline_svg"]).find("{*}path").get("d"), TUBE_PATH)
        self.assertRegex(asset["sha256"], r"^[0-9a-f]{64}$")
        self.assertTrue(asset["viewBox"])
        style = load(out / "style.json")
        self.assertTrue({"palette", "palette_list", "font_family", "font_size", "font_sizes", "background",
                         "stroke_width", "connector_color", "connector_width", "corner_radius",
                         "color_remapping", "identity_colors"} <= style.keys())
        self.assertEqual([v.upper() for v in style["palette_list"]], STYLE["palette"])
        self.assertEqual(style["font_size"], 16)
        self.assertEqual(style["font_sizes"]["title"], 18)

    def test_clean_handoff_with_inline_or_local_source_and_new_measurement(self):
        for local in (False, True):
            with self.subTest(local=local):
                root = self.inherited_case("local" if local else "inline", local,
                                           {"series_c.svg": {"tube": 1}} if local else None)
                result = build(root)
                self.assertEqual(result["figure_count"], 1)
                self.assertEqual(result["asset_counts"], {"tube": 1})
                tree = ET.parse(root / "app/output/figures/series_c.svg").getroot()
                self.assert_tube(tree)
                self.assert_node(tree)
                self.assertEqual(words(ids(tree)["mass"]), "Carbon monoxide 14 mg")
                self.assertEqual(words(ids(tree)["label"]), "Vial")
                self.assertEqual(words(ids(tree)["power"]), "5 mW")
                if not local:
                    replay = root.parent / "replay"
                    shutil.copytree(root / "input", replay / "input")
                    out = root / "app/output"
                    proc = subprocess.run([sys.executable, "-B", str(out / "reproduce.py"), "--sandbox", str(replay)],
                                          cwd=replay, capture_output=True, timeout=90,
                                          env=dict(os.environ, TEMP=str(replay), TMP=str(replay), TMPDIR=str(replay)))
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    for name in ("figures/series_c.svg", "style.json", "assets_map.json", "terms.csv"):
                        self.assertEqual((out / name).read_bytes(), (replay / "app/output" / name).read_bytes())
                    # A further clean handoff must not revive requirements for panels A and B.
                    follow = root.parent / "second-handoff"
                    raw = follow / "input"
                    raw.mkdir(parents=True)
                    for name in ("style.json", "assets_map.json", "terms.csv"):
                        shutil.copyfile(out / name, raw / name)
                    save(raw / "case.json", {"case_id": "wetland-D", "inherit": True,
                                             "output_contract": {"required_files": ["figures/series_d.svg"]}})
                    (raw / "series_d.svg").write_bytes(diagram("rgba(80,40,20,0.5)", mass=21).encode())
                    self.assertEqual(build(follow)["asset_counts"], {"tube": 1})
                    latest = ET.parse(follow / "app/output/figures/series_d.svg").getroot()
                    self.assert_tube(latest)
                    self.assert_node(latest)
                    self.assertEqual(words(ids(latest)["mass"]), "Carbon monoxide 21 mg")

    def test_inherited_configuration_can_override_counts_but_cannot_ignore_them(self):
        root = self.inherited_case("wrong", counts={"tube": {"figures/series_c.svg": 2}})
        _, result = run_cli(root, "catalog_symbols", "--build")
        self.assertEqual(result["status"], "partial")
        self.assertIn("required_counts", str(result["uncertainty"]))
        self.assertFalse((root / "app/output/figures/series_c.svg").exists())

    def test_missing_or_corrupt_inline_asset_blocks_clean_handoff(self):
        for missing in (True, False):
            with self.subTest(missing=missing):
                root = self.inherited_case("missing" if missing else "corrupt")
                path = root / "input/assets_map.json"
                data = load(path)
                asset = data["assets"]["tube"]
                if missing:
                    del asset["inline_svg"]
                else:
                    asset["inline_svg"] = asset["inline_svg"].replace(TUBE_PATH, "M1 1 H21 V31 Z")
                save(path, data)
                proc, result = run_cli(root, "catalog_symbols", "--build")
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(result["status"], "partial")
                self.assertIn("tube", str(result["uncertainty"]).lower())
                requests = load(root / "app/work/generation_requests.json")["requests"]
                self.assertEqual(result["generation_requests"], requests)
                self.assertEqual(requests[0]["asset"], "tube")
                self.assertEqual(requests[0]["state"], "awaiting_artwork")
                self.assertFalse((root / "app/output/figures/series_c.svg").exists())

    def test_unreferenced_registered_asset_cannot_claim_success_without_counts(self):
        root, raw = self.fresh()
        save(raw / "assets_map.json", {"assets": {"tube": "tube.svg"}})
        for name in PRODUCTS:
            path = raw / Path(name).name
            path.write_bytes(path.read_bytes().replace(b'class="tube"', b'class="unbound"'))
        _, result = run_cli(root, "catalog_symbols", "--build")
        self.assertEqual(result["status"], "partial")
        self.assertIn("tube", str(result["uncertainty"]).lower())

    def test_pt_scaled_viewbox_font_shorthand_and_nonrendering_text_metadata(self):
        root, raw = self.fresh()
        path = raw / "series_b.svg"
        source = path.read_text("utf-8").replace(
            'width="520" height="230" viewBox="0 0 520 230"',
            'width="468pt" height="207pt" viewBox="-10 -5 520 230"')
        source = source.replace('id="mass"', 'id="mass" style="font: italic bold 13px Arial"')
        source = source.replace(">CO 10 mg</text>",
                                "><title>CO reference</title><desc>CO</desc><metadata>10 mg</metadata>CO 10 mg</text>")
        path.write_bytes(source.encode())
        build(root)
        tree = ET.parse(root / "app/output" / PRODUCTS[1]).getroot()
        self.assertEqual(tree.get("viewBox"), "-10 -5 520 230")
        label = ids(tree)["mass"]
        self.assertEqual([child.text for child in label], ["CO reference", "CO", "10 mg"])
        self.assertEqual(label[-1].tail, "Carbon monoxide 10 mg")
        self.assertEqual(label.get("font-style"), "italic")
        self.assertIn(label.get("font-weight"), ("bold", "700"))
        self.assertEqual(label.get("font-family"), "Arial")
        self.assertEqual(float(label.get("font-size")), 16)

    def test_label_only_moves_within_budget_after_icon_replacement(self):
        root, raw = self.fresh()
        path = raw / "series_a.svg"
        path.write_bytes(path.read_bytes().replace(b'y="125"', b'y="97"'))
        result = build(root)
        figure = next(item for item in result["figures"] if item["product"] == PRODUCTS[0])
        self.assertEqual([move["id"] for move in figure["moves"]], ["label"])
        move = figure["moves"][0]
        self.assertLessEqual(move["dx"] ** 2 + move["dy"] ** 2, STYLE["max_shift"] ** 2)
        tree = next(panels(root))
        use = self.assert_tube(tree)
        self.assertEqual([float(use.get(k)) for k in ("x", "y", "width", "height")], [18, 30, 44, 64])
        self.assertEqual({key: ids(tree)["flow"].get(key) for key in EDGE}, EDGE)

    def test_explicit_figure_lists_and_locked_approval_survive_clean_handoff(self):
        for inherit in (True, False):
            with self.subTest(inherit=inherit):
                root = self.inherited_case("locked" if inherit else "defaults")
                raw = root / "input"
                (raw / "unused.svg").write_bytes(diagram("blue").encode())
                case = load(raw / "case.json")
                case["figures"] = ["series_c.svg"]
                if inherit:
                    case.update(font_size=70, terms={"CO": "Unapproved"}, identity_colors={"n": "red"})
                else:
                    del case["inherit"]
                save(raw / "case.json", case)
                out = root / "app/output"
                proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / "catalog_symbols.py"), "--inspect",
                                       "--sandbox", str(root)], cwd=root, capture_output=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertFalse(list(out.iterdir()))
                starter = load(root / "app/work/series.starter.json")
                self.assertEqual(starter["figures"], [{"source": "series_c.svg", "product": "figures/series_c.svg"}])
                result = build(root)
                self.assertEqual(result["figure_count"], 1)
                tree = ET.parse(out / "figures/series_c.svg").getroot()
                self.assert_tube(tree)
                self.assert_node(tree)
                self.assertEqual(words(ids(tree)["mass"]), "Carbon monoxide 14 mg")
                self.assertEqual(ids(tree)["mass"].get("font-size"), "16")
                self.assertFalse((out / "unused.svg").exists())

    def test_locked_original_bytes_have_a_portable_result_copy(self):
        root, raw = self.fresh()
        case = load(raw / "case.json")
        case["motifs"] = {"inherit_config": True, "color_map": {"#ff4600": "red"}}
        save(raw / "case.json", case)
        result = build(root)
        for name in ("assets_map.json", "style.json", "terms.csv"):
            self.assertEqual((raw / name).read_bytes(), (root / "app/output" / name).read_bytes())
        portable = result["portable_config"]
        self.assertEqual(portable["assets_map"]["assets"]["tube"]["inline_svg"], TUBE)
        self.assertEqual(portable["style"]["palette_list"], STYLE["palette"])
        self.assert_node(next(panels(root)))

    def test_scaled_viewport_measures_label_motion_in_output_pixels(self):
        root, raw = self.fresh()
        path = raw / "series_a.svg"
        source = path.read_text("utf-8").replace('width="520" height="230"', 'width="780pt" height="345pt"')
        source = source.replace('x="18" y="160"', 'x="-4" y="160"')
        path.write_bytes(source.encode())
        result = build(root)
        figure = next(f for f in result["figures"] if f["product"] == PRODUCTS[0])
        move, = figure["moves"]
        self.assertEqual(move["id"], "power")
        self.assertGreater(move["dx"], 0)
        self.assertLessEqual(move["dx"], STYLE["max_shift"])
        self.assertGreaterEqual(move["after"][0], 0)
        self.assertEqual(ids(next(panels(root)))["power"].get("transform"), f'translate({move["dx"]/2:g} 0)')

    def test_terms_cannot_authorize_removed_units_or_formula_indices(self):
        for i, pair in enumerate(("mg,ug", "CO₂,CO", "10 mg,14 mg")):
            with self.subTest(pair=pair):
                root = self.area / self._testMethodName / str(i)
                raw = fixture(root)
                (raw / "terms.csv").write_bytes(("old,new\n" + pair + "\n").encode())
                _, result = run_cli(root, "catalog_symbols", "--build")
                self.assertEqual(result["status"], "partial")
                self.assertFalse(load(root / "app/work/gate-5.json")["passed"])
                self.assertIn("unit", str(result["uncertainty"]))
                self.assertFalse((root / "app/output" / PRODUCTS[0]).exists())

    def test_audit_rejects_repinned_science_geometry_paint_and_symbol_edits(self):
        # Model a defective stage 4 that legitimately pins the bytes it produced.
        def clear_artwork(root, nodes):
            symbol = root.find(".//{*}symbol")
            for child in list(symbol):
                symbol.remove(child)

        edits = {
            "unchanged": lambda root, n: None,
            "unit": lambda root, n: setattr(n["mass"], "text", "Carbon monoxide 10 ug"),
            "number": lambda root, n: setattr(n["mass"], "text", "Carbon monoxide 100 mg"),
            "annotation": lambda root, n: root.find(".//{*}g/{*}g").remove(n["power"]),
            "subscript": lambda root, n: n["sub"].set("baseline-shift", "super"),
            "marker": lambda root, n: n["arrow"].set("orient", "180"),
            "marker-paint": lambda root, n: n["arrow"][0].set("fill", "#FF0000"),
            "endpoint": lambda root, n: n["flow"].set("x2", "399"),
            "dash": lambda root, n: n["flow"].set("stroke-dasharray", "none"),
            "fill": lambda root, n: n["n"].set("fill", "#FF0000"),
            "fill-and-ledger": lambda root, n: n["n"].set("fill", "#FF0000"),
            "width-and-ledger": lambda root, n: n["flow"].set("stroke-width", "5"),
            "stroke": lambda root, n: n["n"].set("stroke", BLUE),
            "alpha": lambda root, n: n["n"].set("fill-opacity", "0.5"),
            "empty-symbol": clear_artwork,
            "symbol-shape": lambda root, n: root.find(".//{*}symbol/{*}path").set("d", "M1 1 H21 V31 Z"),
        }
        for name, edit in edits.items():
            with self.subTest(name=name):
                root = self.area / self._testMethodName / name
                shutil.copytree(self.base / "input", root / "input")
                work = shutil.copytree(self.base / "app/work", root / "app/work",
                                       ignore=shutil.ignore_patterns("accepted-files.json", "gate-5.json"))
                state = load(work / "gate-4.json")
                path = work / state["payload"]["items"][0]["file"]
                tree = ET.parse(path)
                edit(tree.getroot(), ids(tree.getroot()))
                tree.write(path, encoding="utf-8", xml_declaration=True)
                state["pins"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
                if name.endswith("-and-ledger"):
                    ident, key, value = (("n", "fill", "#FF0000") if name == "fill-and-ledger"
                                         else ("flow", "stroke-width", "5"))
                    styles = state["payload"]["items"][0]["styles"]
                    next(record for record in styles if record["id"] == ident)["properties"][key] = value
                    state["seal"] = seal(state["payload"])
                save(work / "gate-4.json", state)
                proc, result = run_cli(root, "settle_bounds", "--stage", "5")
                if name == "unchanged":
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(result["status"], "completed")
                    continue
                self.assertEqual(proc.returncode, 2, proc.stdout)
                self.assertEqual(result["status"], "partial")
                self.assertTrue(result["uncertainty"])
                self.assertNotIn("digest mismatch", str(result["uncertainty"]))
                self.assertFalse((root / "app/output" / PRODUCTS[0]).exists())


class FormatsAndCounts(unittest.TestCase):
    def test_alpha_and_css_color_syntax_share_normalized_rgb_keys(self):
        for color in ("#f00", "#f008", "#ff0000", "#fF000080", "RED", "rgb(255, 0, 0)",
                      "rgba(255, 0, 0, .25)", "hsl(0, 100%, 50%)", "hsla(0, 100%, 50%, .25)"):
            with self.subTest(color=color):
                self.assertEqual(css_hex(color).lower(), "#ff0000")

    def test_absolute_lengths_and_nonfinite_viewports(self):
        for length in ("96px", "72pt", "25.4mm", "2.54cm", "1in"):
            with self.subTest(length=length):
                svg = ET.Element("svg", width=length, height=length, viewBox="-5 6 48 48")
                for dimension in extent(svg):
                    self.assertAlmostEqual(dimension, 96)
        for view in ("nan 0 1 2", "0 inf 1 2", "0 0 0 1", "0 0 1 -1"):
            with self.subTest(view=view), self.assertRaises(ValueError):
                extent(ET.Element("svg", width="100", height="50", viewBox=view))

    def test_count_axes_totals_and_ambiguous_short_names(self):
        rows = [{"product": "figures/river.svg", "source": "raw/upper.svg", "asset_counts": {"tube": 1}},
                {"product": "figures/marsh.svg", "source": "raw/lower.svg", "asset_counts": {"tube": 2}}]

        def validate(required):
            return check_counts({"assets": {"tube": {"source": "tube.svg"}}, "required_counts": required}, rows)

        for expected in ({"tube": 3}, {"tube": {"figures/river.svg": 1, "marsh": 2}},
                         {"river": {"tube": 1}, "marsh.svg": {"tube": 2}}):
            with self.subTest(expected=expected):
                self.assertEqual(validate(expected), {"tube": 3})
        for invalid in ({"tube": 2}, {"tube": {"river": 2}}, {"unknown": {"tube": 1}},
                        {"tube": {"marsh": True}}, {"tube": {"river.svg": -1}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate(invalid)
        rows[1]["product"] = "appendix/river.svg"
        for short in ("river", "river.svg"):
            with self.subTest(short=short), self.assertRaises(ValueError):
                validate({short: {"tube": 1}})
        self.assertEqual(validate({"tube": {"figures/river.svg": 1, "appendix/river.svg": 2}}), {"tube": 3})

    def test_named_csv_columns_in_any_order_and_rejected_invalid_terms(self):
        with tempfile.TemporaryDirectory(prefix="wm-terms-", dir=ROOT) as folder:
            path = Path(folder) / "terms.csv"
            for header in ("variant,preferred", "old,new", "source,target", "from,to", "alias,standard",
                           "raw,canonical", "before,after", "term,preferred", "原词,目标词", "原术语,统一术语"):
                with self.subTest(header=header):
                    old, new = header.split(",")
                    path.write_bytes(f"notes,{new},category,{old}\nwetland,Vial,station,Sample tube\n".encode("utf-8-sig"))
                    self.assertEqual(read_terms(path, {}), {"Sample tube": "Vial"})
            for bad in ("CO,,gas", ",Gas,gas", "C\x00O,Gas,gas", "CO,Gas,gas\nCO,Water,gas"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    path.write_bytes(("variant,preferred,notes\n" + bad).encode())
                    read_terms(path, {})


if __name__ == "__main__":
    unittest.main()
