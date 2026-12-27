import sys; sys.dont_write_bytecode = True
import secrets
import tempfile
from contextlib import ExitStack, contextmanager

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
import xml.etree.ElementTree as ET


COMMANDS = ("catalog_symbols", "bind_terms", "tune_roles", "settle_bounds", "settle_bounds")
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
PALETTE = {"water": "#2176ae", "land": "#998242", "ink": "#1b263b",
           "activation": "#007650", "inhibition": "#c74424"}
CASE_ID = "潮间带-008-B"
TARGET = "transect.svg"
EVIDENCE = {"style.json", "assets_map.json", "terms.csv", "generation_requests.json",
            "details.csv", "exclusions.json", "report.md", "reproduce.py"}
WATER = """<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
  width="480" height="245" viewBox="0 0 480 245">
  <defs>
    <symbol id="probe" viewBox="0 0 40 40">
      <rect x="8" y="3" width="24" height="34" rx="4" fill="#29a3bd"/>
      <path d="M10 10 H30 V20 H10 Z" fill="#ffc82e"/>
      <circle id="dial" cx="20" cy="27" r="4" fill="#cf4531"/>
      <title>Pb probe</title>
    </symbol>
    <marker id="stim" markerWidth="5" markerHeight="5" refX="4" refY="2" orient="auto">
      <path d="M0 0 L4 2 L0 4 Z" fill="#378343"/>
    </marker>
    <marker id="block" markerWidth="6" markerHeight="6" refX="4" refY="3" orient="auto">
      <path d="M4 0 V6" stroke="#922727" fill="none"/>
    </marker>
  </defs>
  <text id="sample" x="12" y="25" style="font-size:12px;fill:#888888;font-weight:bold">Diss. <tspan>Pb</tspan> 4 ug/L</text>
  <text id="series" x="12" y="52">NO3 NO3-N / Pb / lead / XL_PbA</text>
  <text id="isotope" x="12" y="80">Station 007 NO<tspan id="sub" baseline-shift="sub" font-size="10">3</tspan> 2 mg/L</text>
  <use id="inlet" data-node="u" xlink:href="#probe" x="13" y="105" width="40" height="40"/>
  <use id="outlet" data-node="v" xlink:href="#probe" x="395" y="105" width="40" height="40"/>
  <path id="increase" data-effect="activation" d="M60 115 H380" stroke-width="2"
        stroke="#212121" fill="none" marker-end="url(#stim)"/>
  <line id="suppress" data-effect="inhibition" x1="380" y1="136" x2="60" y2="136"
        stroke-width="2" style="stroke:#333333;stroke-dasharray:6 3" marker-end="url(#block)"/>
  <rect id="channel" x="18" y="167" width="180" height="34" data-role="water" fill="#aaaaaa"/>
  <rect id="soil" x="210" y="167" width="180" height="34" data-role="land" fill="#bbbbbb"/>
  <text id="hydro" x="12" y="232">Water 294 K / COD 0.0 mg/L</text>
</svg>
"""


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def plan():
    return {"figures": [{"source": "upstream.svg", "product": TARGET}],
            "terms": {"Pb": "lead", "lead": "Pb(II)", "Diss. Pb": "Dissolved lead", "NO3": "NO3-N"},
            "palette": dict(PALETTE), "font_size": 16, "font_family": "Arial", "max_shift": 24}


def chart(*parts):
    return '<svg xmlns="http://www.w3.org/2000/svg" width="230" height="110">' + "".join(parts) + "</svg>"


def fixture(root, source=WATER, config=None, contract=None, external=False):
    raw = root / "input"
    (raw / "environment").mkdir(parents=True)
    (raw / "environment/resources.yaml").write_bytes(b"network: false\n")
    (raw / "task.md").write_bytes("统一流域铅及硝酸盐监测图，保持促进和抑制关系。".encode())
    (raw / "upstream.svg").write_bytes(source.encode())
    case = {"case_id": CASE_ID, "output_contract": contract if contract is not None else
            {"required": ["transect", "figure_count"], "properties": {
                "transect": {"const": "A-02"}, "figure_count": {"type": "integer"}}}}
    config = config if config is not None else plan()
    if external:
        (root / "app/work").mkdir(parents=True)
        dump(root / "app/work/motifs.json", config)
    else:
        case["motifs"] = config
    dump(raw / "case.json", case)
    return root


def dump(path, record):
    path.write_bytes((json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot(folder):
    return {p.relative_to(folder).as_posix(): sha(p) for p in folder.rglob("*") if p.is_file()}


def gate(root, step):
    return read(root / "app/work" / f"gate-{step}.json")


def stage(root, step, passed=True):
    script = SCRIPTS / (COMMANDS[step - 1] + ".py")
    proc = subprocess.run([sys.executable, "-B", str(script), "--sandbox", str(root), *(["--stage", str(step)] if step >= 4 else [])],
                          env=dict(os.environ, PYTHONUTF8="1"), cwd=root,
                          capture_output=True, text=True, encoding="utf-8", timeout=45)
    if proc.returncode != (0 if passed or step == 1 else 2) or "Traceback (" in proc.stderr or "Warning:" in proc.stderr:
        raise AssertionError((script.name, proc.returncode, proc.stdout, proc.stderr))
    state = gate(root, step)
    result = read(root / "app/output/result.json")
    if state["passed"] is not passed or result["case_id"] != CASE_ID:
        raise AssertionError((state, result))
    if result["status"] != ("completed" if passed and step == 5 else "partial"):
        raise AssertionError(result)
    if not passed and not (state["reason"] and result["uncertainty"]):
        raise AssertionError("Rejected cases must explain why work stopped")
    return result


def through(root, last):
    return [stage(root, i) for i in range(1, last + 1)]


def drawing(root, index):
    return root / "app/work" / gate(root, index)["payload"]["items"][0]["file"]


def nodes(path):
    return {elem.get("id"): elem for elem in ET.parse(path).iter() if elem.get("id")}


def content(elem):
    return "".join(elem.itertext())


def property_value(elem, key):
    style = dict((k.strip(), v.strip()) for k, v in
                 (item.split(":", 1) for item in elem.get("style", "").split(";") if ":" in item))
    return style.get(key, elem.get(key))


def signature(node):
    return node.tag, node.attrib, node.text, [signature(child) for child in node]


class RiverNetwork(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        area = cleanup.enter_context(hydrology_sandbox())
        cls.base = fixture(area / "河口")
        cls.initial = snapshot(cls.base / "input")
        cls.results = through(cls.base, 4)

    def branch(self):
        return shutil.copytree(self.base, self.base.parent / self._testMethodName)

    def test_checkpoints_final_contract_and_read_only_inputs(self):
        root = self.branch()
        result = stage(root, 5)
        self.assertEqual(result["figure_count"], 1)
        self.assertEqual(len(result["figures"]), 1)
        self.assertEqual(set(snapshot(root / "app/output")), {TARGET, "result.json"} | EVIDENCE)
        self.assertEqual(sha(drawing(root, 4)), sha(root / "app/output" / TARGET))
        self.assertEqual(set(result["artifacts"]), {TARGET} | EVIDENCE)
        self.assertEqual(result["uncertainty"], [])
        for item in self.results + [result]:
            self.assertEqual(item["transect"], "A-02")
            self.assertEqual(item["sources"], self.initial)
        self.assertEqual(snapshot(root / "input"), self.initial)

    def test_longest_terms_across_runs_and_no_cascades(self):
        for index in (2, 3, 4):
            labels = nodes(drawing(self.base, index))
            self.assertEqual(content(labels["sample"]), "Dissolved lead 4 ug/L")
            self.assertEqual(content(labels["series"]), "NO3-N NO3-N / lead / Pb(II) / XL_PbA")
            self.assertEqual(content(labels["hydro"]), "Water 294 K / COD 0.0 mg/L")

    def test_style_overrides_preserve_subscripts_and_station_ids(self):
        labels = nodes(drawing(self.base, 3))
        self.assertEqual(labels["sub"].get("baseline-shift"), "sub")
        self.assertEqual(content(labels["sub"]), "3")
        self.assertEqual(content(labels["isotope"]), "Station 007 NO3-N 2 mg/L")
        self.assertEqual(property_value(labels["sample"], "font-weight"), "bold")
        for name in ("sample", "series", "isotope", "hydro"):
            self.assertEqual(float(property_value(labels[name], "font-size").removesuffix("px")), 16)
            self.assertIn("Arial", property_value(labels[name], "font-family"))

    def test_palette_uses_five_distinct_roles_including_inline_styles(self):
        current = nodes(drawing(self.base, 4))
        for key, attr, role in [("sample", "fill", "ink"), ("increase", "stroke", "activation"),
                                ("suppress", "stroke", "inhibition"), ("channel", "fill", "water"),
                                ("soil", "fill", "land")]:
            self.assertEqual(property_value(current[key], attr).lower(), PALETTE[role])
        self.assertEqual(property_value(current["suppress"], "stroke-dasharray"), "6 3")
        self.assertEqual(property_value(current["increase"], "fill"), "none")

    def test_definitions_and_multicolor_symbol_unchanged_in_every_stage(self):
        originals = nodes(self.base / "input/upstream.svg")
        for index in (1, 2, 3, 4):
            current = nodes(drawing(self.base, index))
            for key in (("probe", "stim", "block") if index <= 2 else ("probe",)):
                self.assertEqual(signature(current[key]), signature(originals[key]))
            for key, prop, role in (("stim", "fill", "activation"), ("block", "stroke", "inhibition")):
                if index >= 3:
                    self.assertEqual(current[key].attrib, originals[key].attrib)
                    self.assertEqual(current[key][0].attrib, {**originals[key][0].attrib, prop: PALETTE[role]})
            self.assertEqual({child.get("fill") for child in current["probe"] if child.get("fill")},
                             {"#29a3bd", "#ffc82e", "#cf4531"})

    def test_endpoints_marker_direction_and_node_instances_preserved(self):
        before = nodes(self.base / "input/upstream.svg")
        after = nodes(drawing(self.base, 4))
        self.assertEqual(set(before), set(after))
        for key in ("inlet", "outlet"):
            self.assertEqual(after[key].attrib, before[key].attrib)
        for key in ("increase", "suppress"):
            for attr in ("d", "x1", "y1", "x2", "y2", "marker-start", "marker-end", "data-effect"):
                self.assertEqual(after[key].get(attr), before[key].get(attr))

    def test_marker_paint_and_orientation_have_independent_checks(self):
        self.audit_altered_drawing(lambda root, elems: elems["stim"][0].set("fill", "#aa3300"))

    def test_marker_orientation_is_frozen(self):
        self.audit_altered_drawing(lambda root, elems: elems["stim"].set("orient", "180"))

    def test_added_input_changes_discovered_set(self):
        root = self.branch()
        (root / "input/rain.tsv").write_bytes(b"site\tmm\n008\t2\n")
        stage(root, 5, False)
        self.assertFalse((root / "app/output" / TARGET).exists())

    def test_changed_input_after_layout_is_not_published(self):
        root = self.branch()
        (root / "input/upstream.svg").write_bytes(WATER.replace("4 ug/L", "4 mg/L").encode())
        stage(root, 5, False)
        self.assertFalse((root / "app/output" / TARGET).exists())

    def test_replacing_intermediate_figure_even_after_layout_is_rejected(self):
        root = self.branch()
        drawing(root, 2).write_bytes(WATER.encode())
        stage(root, 5, False)

    def test_changed_gate_payload_does_not_authorize_new_palette(self):
        root = self.branch()
        state = gate(root, 1)
        state["payload"]["plan"]["palette"]["ink"] = "#dede00"
        dump(root / "app/work/gate-1.json", state)
        stage(root, 5, False)

    def test_stale_gate_chain_after_reprocessing_is_rejected(self):
        root = self.branch()
        stage(root, 2)
        stage(root, 5, False)

    def audit_altered_drawing(self, edit):
        # Simulate a defective geometry stage that pinned its own incorrect output.
        root = self.branch()
        path = drawing(root, 4)
        tree = ET.parse(path)
        current = {e.get("id"): e for e in tree.iter() if e.get("id")}
        edit(tree.getroot(), current)
        tree.write(path, encoding="utf-8", xml_declaration=True)
        state = gate(root, 4)
        state["pins"][path.name] = sha(path)
        dump(root / "app/work/gate-4.json", state)
        stage(root, 5, False)
        self.assertFalse((root / "app/output" / TARGET).exists())

    def test_audit_detects_reversed_activation_path(self):
        self.audit_altered_drawing(lambda root, elems: elems["increase"].set("d", "M380 115 H60"))

    def test_audit_detects_swapped_arrowhead(self):
        self.audit_altered_drawing(lambda root, elems: elems["suppress"].set("marker-end", "url(#stim)"))

    def test_audit_detects_deleted_node_instance(self):
        self.audit_altered_drawing(lambda root, elems: root.remove(elems["outlet"]))

    def test_audit_detects_false_stimulation(self):
        self.audit_altered_drawing(lambda root, elems: elems["suppress"].set("data-effect", "activation"))

    def test_audit_finds_recolored_symbol_in_defs(self):
        self.audit_altered_drawing(lambda root, elems: elems["dial"].set("fill", "#29a3bd"))

    def test_audit_detects_units_changed_after_styling(self):
        self.audit_altered_drawing(lambda root, elems: setattr(elems["hydro"], "text", "Water 294 K / COD 0.0 ug/L"))


class OtherPanels(unittest.TestCase):
    def test_named_css_colors_include_every_alias_in_pillow(self):
        try:
            from PIL import ImageColor
        except ImportError as exc:
            self.fail(str(exc))
        import importlib.util
        spec = importlib.util.spec_from_file_location("catalog_for_color_test", SCRIPTS / "catalog_symbols.py")
        catalog = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(catalog)
        self.assertGreaterEqual(len(ImageColor.colormap), 148)
        for name in ImageColor.colormap:
            self.assertEqual(catalog.css_hex(name.upper()), "#%02x%02x%02x" % ImageColor.getrgb(name))
        self.assertEqual(catalog.css_hex("RebeccaPurple"), "#663399")
        self.assertEqual(catalog.css_hex("grey"), catalog.css_hex("gray"))

    def test_translucent_edge_preserves_group_composition_and_syncs_marker(self):
        config = plan()
        config["palette"]["activation"] = "seagreen"
        config["stroke_width"] = 2.5
        scene = WATER.replace('stroke="#212121"', 'stroke="rgba(21,56,83,0.5)" stroke-opacity="60%" opacity="0.4"')
        scene = scene.replace('fill="#378343"', 'fill="#1234" fill-opacity="75%"')
        scene = scene.replace('stroke:#333333;', 'stroke:slategrey;stroke-width:3;')
        root = fixture(self.area, scene, config)
        through(root, 5)
        current = nodes(root / "app/output" / TARGET)
        self.assertEqual(current["increase"].get("stroke-opacity"), "0.3")
        self.assertEqual(current["increase"].get("opacity"), "0.4")
        self.assertEqual(current["increase"].get("stroke"), "#2e8b57")
        self.assertEqual(current["stim"][0].get("fill"), "#2e8b57")
        self.assertAlmostEqual(float(current["stim"][0].get("fill-opacity")), 0.2)
        for key in ("increase", "suppress"):
            self.assertEqual(property_value(current[key], "stroke-width"), "2.5")

    def test_hsl_alpha_preserves_inherited_opacity_on_flow_arrows(self):
        scene = WATER.replace('stroke="#212121"', 'stroke="hsl(210 50% 40% / 25%)" stroke-opacity="80%"')
        root = fixture(self.area, scene)
        through(root, 5)
        self.assertAlmostEqual(float(nodes(root / "app/output" / TARGET)["increase"].get("stroke-opacity")), 0.2)

    def test_invalid_alpha_and_ambiguous_shared_marker_do_not_pass(self):
        for i, scene in enumerate((WATER.replace("#212121", "rgba(0,0,1,120%)"),
                                   WATER.replace("url(#block)", "url(#stim)"))):
            with self.subTest(i=i):
                root = fixture(self.area / str(i), scene)
                through(root, 2)
                stage(root, 3, False)

    def test_utf16_csv_longest_match_across_spans_and_no_cascade(self):
        config = plan()
        terms = config.pop("terms")
        root = fixture(self.area, config=config)
        data = "source,target\r\n" + "".join(f"{old},{new}\r\n" for old, new in terms.items())
        (root / "input/terms.csv").write_bytes(data.encode("utf-16"))
        through(root, 5)
        graphic = nodes(root / "app/output" / TARGET)
        self.assertEqual(content(graphic["sample"]), "Dissolved lead 4 ug/L")
        self.assertEqual(content(graphic["series"]), "NO3-N NO3-N / lead / Pb(II) / XL_PbA")

    def test_conflicting_csv_and_case_or_malformed_rows_fail(self):
        for i, data in enumerate(("old,new\nPb,copper", "old,new\npH,", "old,new\nA,B,C")):
            with self.subTest(i=i):
                root = fixture(self.area / str(i))
                case = read(root / "input/case.json")
                case["motifs"]["terms_file"] = "terms.csv"
                dump(root / "input/case.json", case)
                (root / "input/terms.csv").write_bytes(data.encode("utf-8-sig"))
                stage(root, 1, False)

    def test_only_explicit_positive_new_artwork_instruction_creates_gap(self):
        root = fixture(self.area)
        (root / "input/task.md").write_bytes("补绘湿地图 `marsh.svg`。不要新增 lake.png。".encode())
        stage(root, 1)
        rows = read(root / "app/work/generation_requests.json")["requests"]
        self.assertEqual([r["product"] for r in rows], ["marsh.svg"])

    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        area = cleanup.enter_context(hydrology_sandbox())
        self.area = area

    def test_script_help_without_input(self):
        for name in COMMANDS:
            with self.subTest(command=name):
                proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / (name + ".py")), "--help"],
                                      cwd=self.area, env=dict(os.environ, PYTHONUTF8="1"),
                                      capture_output=True, timeout=30)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn(b"--sandbox", proc.stdout)
                self.assertEqual(list(self.area.iterdir()), [])

    def test_catalog_recognizes_symbol_colors_and_directed_edges(self):
        root = fixture(self.area)
        stage(root, 1)
        inventory = gate(root, 1)["payload"]["inventory"]["upstream.svg"]
        self.assertEqual(inventory["node_count"], 2)
        self.assertEqual(inventory["sha256"], sha(root / "input/upstream.svg"))
        self.assertEqual({x["effect"] for x in inventory["arrows"]}, {"activation", "inhibition"})
        self.assertEqual(len(inventory["symbols"]["probe"]["colors"]), 3)
        self.assertEqual(sha(drawing(root, 1)), inventory["sha256"])

    def test_duplicate_identifier_dangling_or_external_reference(self):
        for i, broken in enumerate([WATER.replace('id="outlet"', 'id="inlet"'),
                                    WATER.replace('href="#probe"', 'href="#absent"'),
                                    WATER.replace('href="#probe"', 'href="outside.svg#probe"'),
                                    WATER.replace('id="inlet"', 'id="inlet" onclick="go()"')]):
            with self.subTest(index=i):
                stage(fixture(self.area / str(i), broken), 1, False)

    def test_ambiguous_palette_invalid_terms_and_unsafe_destinations(self):
        same_color = dict(PALETTE, activation=PALETTE["inhibition"])
        for i, update in enumerate([{"palette": same_color}, {"terms": {"": "Cu"}},
                                    {"font_size": -3}, {"max_shift": -1},
                                    {"figures": [{"source": "upstream.svg", "product": "../outside.svg"}]},
                                    {"figures": [{"source": "upstream.svg", "product": "figures/../outside.svg"}]},
                                    {"figures": [{"source": "upstream.svg", "product": "/abs/outside.svg"}]},
                                    {"figures": [{"source": "upstream.svg", "product": "figures\\fig1.svg"}]},
                                    {"figures": [plan()["figures"][0], {"product": TARGET.upper()}]}]):
            with self.subTest(index=i):
                root = fixture(self.area / str(i), config=dict(plan(), **update))
                stage(root, 1, False)

    def test_subdirectory_contract_auto_matches_source_and_handles_missing_or_custom_task_file(self):
        # 1. Auto-discovered source fig1.svg matched cleanly to figures/fig1.svg without task.md.
        root = self.area / "subdir-auto"
        raw = root / "input"
        raw.mkdir(parents=True)
        (raw / "fig1.svg").write_bytes(WATER.encode())
        contract = {"fig1": {"type": "path", "required": True, "value": "figures/fig1.svg"}}
        dump(raw / "case.json", {"case_id": CASE_ID, "output_contract": contract,
                                 "motifs": {"terms": {"Diss. Pb": "Dissolved lead"}, "palette": dict(PALETTE)}})
        proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / "catalog_symbols.py"),
                               "--sandbox", str(root), "--build"],
                              env=dict(os.environ, PYTHONUTF8="1"), cwd=root,
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
        result = read(root / "app/output/result.json")
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["all_present"])
        self.assertTrue(result["contract_valid"])
        self.assertEqual(result["generation_requests"], [])
        self.assertEqual(result["fig1"], "figures/fig1.svg")
        delivered = root / "app/output/figures/fig1.svg"
        self.assertTrue(delivered.is_file())
        self.assertEqual(content(nodes(delivered)["sample"]), "Dissolved lead 4 ug/L")
        # 2. Custom task_file + subdirectory preview + allowed_files + standalone replay.
        root2 = self.area / "subdir-custom"
        raw2 = root2 / "input"
        raw2.mkdir(parents=True)
        (raw2 / "brief.md").write_text("Harmonize fig1 into panels/fig1.svg.", encoding="utf-8")
        (raw2 / "fig1.svg").write_bytes(WATER.encode())
        contract2 = {
            "fig1": {"type": "path", "required": True, "value": "panels/fig1.svg"},
            "required_files": ["panels/fig1.svg", "panels/fig1.png", "reproduce.py"],
            "allowed_files": ["panels/fig1.svg", "panels/fig1.png", "reproduce.py", "result.json"],
        }
        dump(raw2 / "case.json", {"case_id": CASE_ID, "task_file": "brief.md",
                                  "output_contract": contract2,
                                  "motifs": {"figures": [{"source": "fig1.svg", "product": "panels/fig1.svg"}],
                                             "palette": dict(PALETTE)}})
        proc2 = subprocess.run([sys.executable, "-B", str(SCRIPTS / "catalog_symbols.py"),
                                "--sandbox", str(root2), "--build"],
                               env=dict(os.environ, PYTHONUTF8="1"), cwd=root2,
                               capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(proc2.returncode, 0, (proc2.stdout, proc2.stderr))
        res2 = read(root2 / "app/output/result.json")
        self.assertEqual(res2["status"], "completed")
        self.assertTrue(res2["all_present"])
        self.assertTrue(res2["contract_valid"])
        self.assertTrue((root2 / "app/output/panels/fig1.svg").is_file())
        self.assertTrue((root2 / "app/output/panels/fig1.png").is_file())
        replay = self.area / "subdir-replay"
        shutil.copytree(raw2, replay / "input")
        proc3 = subprocess.run([sys.executable, "-B", str(root2 / "app/output/reproduce.py"),
                                "--sandbox", str(replay)],
                               cwd=replay, capture_output=True, timeout=60)
        self.assertEqual(proc3.returncode, 0, proc3.stderr)
        self.assertEqual(sha(root2 / "app/output/panels/fig1.svg"), sha(replay / "app/output/panels/fig1.svg"))

    def test_two_hydrological_panels_with_working_plan_and_custom_field(self):
        spec = plan()
        spec["figures"].append({"source": "estuary.svg", "product": "mouth.svg"})
        root = fixture(self.area, config=spec, contract={"required": ["series_length"]}, external=True)
        (root / "input/estuary.svg").write_bytes(WATER.replace("007", "010").encode())
        dump(root / "app/work/field_routes.json", {"series_length": "figure_count"})
        end = through(root, 5)[-1]
        self.assertEqual(end["series_length"], 2)
        self.assertEqual(set(end["artifacts"]), {TARGET, "mouth.svg"} | EVIDENCE)
        for output, code in [(TARGET, "007"), ("mouth.svg", "010")]:
            elems = nodes(root / "app/output" / output)
            self.assertIn("Station " + code, content(elems["isotope"]))
            self.assertEqual(property_value(elems["soil"], "fill").lower(), PALETTE["land"])

    def test_working_plan_revision_recomputes_and_unchanged_plan_still_protects_drawings(self):
        root = fixture(self.area, external=True)
        stage(root, 1)
        previous_run = gate(root, 1)["run"]
        revised = plan()
        revised["terms"]["Diss. Pb"] = "Dissolved Pb"
        location = root / "app/work/motifs.json"
        dump(location, revised)
        stage(root, 2)
        self.assertNotEqual(gate(root, 1)["run"], previous_run)
        self.assertEqual(gate(root, 1)["plan_sha256"], sha(location))
        self.assertEqual(gate(root, 2)["plan_sha256"], sha(location))
        self.assertEqual(content(nodes(drawing(root, 2))["sample"]), "Dissolved Pb 4 ug/L")
        bound_run = gate(root, 2)["run"]
        drawing(root, 2).write_bytes(WATER.replace("4 ug/L", "40 ug/L").encode())
        stage(root, 3, False)
        self.assertEqual(gate(root, 2)["run"], bound_run)
        self.assertFalse((root / "app/output" / TARGET).exists())

    def test_inspect_then_build_series_with_separate_source_work_and_publication_roots(self):
        root = fixture(self.area)
        raw = shutil.copytree(root / "input", root / "source archive" / "transect")
        work = root / "processing" / "upper basin" / "plans"
        output = root / "publications" / "figures"
        before = snapshot(raw)

        def catalog(option):
            proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / "catalog_symbols.py"), option,
                                   "--input", str(raw), "--work", str(work), "--output", str(output)],
                                  cwd=root, capture_output=True, timeout=45)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertNotIn(b"Traceback", proc.stderr)

        catalog("--inspect-only")
        self.assertIn("upstream.svg", (work / "series_digest.md").read_text(encoding="utf-8"))
        self.assertFalse(list(work.glob("gate-*.json")))
        self.assertFalse(snapshot(output))
        config = read(work / "series.starter.json")
        config["palette"]["water"] = "#086a89"
        dump(work / "motifs.json", config)
        catalog("--build")
        result = read(output / "result.json")
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["all_present"])
        self.assertEqual(result["figure_count"], 1)
        current = nodes(output / TARGET)
        self.assertEqual(property_value(current["channel"], "fill").lower(), "#086a89")
        self.assertEqual(content(current["sample"]), "Dissolved lead 4 ug/L")
        for number in range(1, 6):
            receipt = read(work / f"gate-{number}.json")
            self.assertTrue(receipt["passed"])
            self.assertEqual(receipt["plan_sha256"], sha(work / "motifs.json"))
        self.assertEqual(snapshot(raw), before)
        self.assertFalse((root / "app").exists())

    def test_omitted_stage_is_not_allowed(self):
        root = fixture(self.area)
        stage(root, 1)
        stage(root, 3, False)
        stage(root, 5, False)
        self.assertEqual(set(snapshot(root / "app/output")), {"result.json"})

    def test_missing_required_drawings_create_requests_without_fake_outputs(self):
        spec = plan()
        spec["figures"].append({"source": "not-supplied.svg", "product": "marsh.svg", "brief": "湿地截留示意图"})
        requested = [{"path": "/app/output/marsh.svg"}, TARGET, {"filename": "lowflow.png"}]
        root = fixture(self.area, config=spec, contract={"required_outputs": requested})
        through(root, 4)
        requests = read(root / "app/work/generation_requests.json")["requests"]
        self.assertEqual(len(requests), 2)
        lookup = {row["product"]: row for row in requests}
        self.assertEqual(set(lookup), {"marsh.svg", "lowflow.png"})
        self.assertEqual(lookup["marsh.svg"]["brief"], "湿地截留示意图")
        for row in requests:
            self.assertTrue(row["constraints"])
            self.assertEqual(row["palette"], PALETTE)
            self.assertEqual(row["state"], "awaiting_artwork")
        result = stage(root, 5, False)
        self.assertEqual(result["generation_requests"], requests)
        self.assertEqual(set(snapshot(root / "app/output")), {"result.json", TARGET} | EVIDENCE)

    def test_case_with_only_missing_panel_records_the_gap_early(self):
        root = fixture(self.area, config={"figures": [{"product": "evaporation.svg"}]})
        stage(root, 1)
        requests = read(root / "app/work/generation_requests.json")["requests"]
        self.assertEqual([row["product"] for row in requests], ["evaporation.svg"])
        self.assertEqual(set(snapshot(root / "app/output")), {"result.json"})

    def test_unresolved_contract_cannot_be_reported_as_success(self):
        root = fixture(self.area, contract={"required_fields": ["reviewer_code"]})
        through(root, 4)
        result = stage(root, 5, False)
        self.assertIsNone(result["reviewer_code"])
        self.assertIn("reviewer_code", " ".join(result["uncertainty"]))

    def test_adjacent_chinese_terms_use_longest_valid_literal_once(self):
        spec = dict(plan(), terms={"铅": "总铅", "溶解铅": "溶解态铅", "Cd(II)": "镉离子"})
        source = chart('<text id="lead" x="10" y="30">溶解铅与总铅 Cd(II) CdXII</text>')
        root = fixture(self.area, source, config=spec)
        through(root, 2)
        self.assertEqual(content(nodes(drawing(root, 2))["lead"]), "溶解态铅与总铅 镉离子 CdXII")


class Geometry(unittest.TestCase):
    def panel(self, *parts, distance=24):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        area = cleanup.enter_context(hydrology_sandbox())
        root = fixture(area, chart(*parts), config=dict(plan(), max_shift=distance))
        through(root, 3)
        return root

    def test_colliding_station_labels_separate_within_budget(self):
        root = self.panel('<text id="cod" x="8" y="32">COD 3 mg/L</text>',
                          '<text id="zn" x="8" y="32">Zn 8 ug/L</text>')
        stage(root, 4)
        info = gate(root, 4)["payload"]["items"][0]
        self.assertEqual(len(info["moves"]), 1)
        move = info["moves"][0]
        self.assertLessEqual(move["dx"] ** 2 + move["dy"] ** 2, 24 ** 2)
        self.assertNotEqual(move["before"], move["after"])
        a, b = [entry["bbox"] for entry in info["geometry"]["boxes"]]
        self.assertTrue(a[0] >= b[2] or a[1] >= b[3] or b[0] >= a[2] or b[1] >= a[3])
        stage(root, 5)

    def test_outside_text_is_nudged_into_canvas(self):
        root = self.panel('<text id="temp" x="-6" y="28">302 K</text>')
        stage(root, 4)
        move = gate(root, 4)["payload"]["items"][0]["moves"][0]
        self.assertLess(move["before"][0], 0)
        self.assertGreaterEqual(move["after"][0], 0)
        self.assertGreater(move["dx"], 0)
        self.assertEqual(content(nodes(drawing(root, 4))["temp"]), "302 K")

    def test_overlap_with_a_symbol_moves_only_the_label(self):
        root = self.panel('<defs><symbol id="meter" viewBox="0 0 12 12">'
                          '<circle cx="6" cy="6" r="6" fill="#248baa"/></symbol></defs>',
                          '<use id="device" x="9" y="17" width="12" height="12" href="#meter"/>',
                          '<text id="salinity" x="8" y="27">EC 50</text>')
        stage(root, 4)
        info = gate(root, 4)["payload"]["items"][0]
        self.assertEqual([m["id"] for m in info["moves"]], ["salinity"])
        self.assertEqual(nodes(drawing(root, 4))["device"].attrib, nodes(drawing(root, 3))["device"].attrib)

    def test_unmovable_collisions_have_diagnostics_and_block_delivery(self):
        root = self.panel('<text x="20" y="28">COD</text>', '<text x="20" y="28">TOC</text>', distance=0)
        stage(root, 4, False)
        problems = read(root / "app/work/geometry-issues.json")["problems"]
        self.assertIn("overlap", {row["issue"] for row in problems[0]["geometry"]["issues"]})
        stage(root, 5, False)

    def test_unrecoverable_clipping_and_shape_overflow_do_not_pass(self):
        for source in ['<text x="-300" y="30">TSS 22</text>', '<rect x="224" y="15" width="20" height="5"/>']:
            with self.subTest(source=source):
                root = self.panel(source)
                stage(root, 4, False)
                self.assertTrue(read(root / "app/work/geometry-issues.json")["problems"])


if __name__ == "__main__":
    unittest.main()
