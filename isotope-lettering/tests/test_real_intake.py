import sys; sys.dont_write_bytecode = True

import json
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

try:
    from PIL import Image
except ImportError:
    Image = None

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import survey_art as intake
finally:
    sys.path.pop(0)


class Intake(unittest.TestCase):
    def setUp(self):
        temp = Path(tempfile.gettempdir()) / f"iso_in_{secrets.token_hex(6)}"
        temp.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, temp, True)
        self.root = temp
        self.raw = self.root / "input"
        self.raw.mkdir()
        self.work = self.root / "app/work"

    def inspect(self):
        proc = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/survey_art.py"),
                               "--sandbox", str(self.root), "--inspect"], capture_output=True, timeout=40)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["inspected"], proc.stdout)
        return intake.load(self.work / "lettering.starter.json")

    def test_empty_and_case_free_input(self):
        self.assertIsNone(self.inspect()["source"])
        (self.raw / "basin.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="90">'
            '<text id="reach">Reach</text></svg>', encoding="utf-8")
        starter = self.inspect()
        self.assertEqual((starter["source"], starter["product"]), ("basin.svg", "figure.svg"))

    def test_all_structured_language_fields_in_case_and_capability_scope(self):
        for field, value, expected in (
                ("requested_language_mode", "zh", "zh"), ("language_mode", "zh-CN", "zh"),
                ("output_language", "English", "en"), ("target_language", "中文", "zh"),
                ("edition", {"language": "en"}, "en"), ("allowed_languages", ["zh"], "zh"),
                ("language_order", ["zh", "en"], "bilingual"), ("bilingual_order", "English first", "bilingual")):
            for case, scope in (({field: value}, {}), ({}, {field: value})):
                with self.subTest(case=case, scope=scope):
                    prior = {"language_scope": scope, "terms": {"Runoff": "径流", "Flow": "流量"}}
                    scenario, mode = intake.edition_settings({"title": "请修正水文流程图", **case},
                                                              {}, {}, "en", prior)
                    self.assertEqual(mode, expected)
                    self.assertEqual(scenario, "targeted_typo" if mode == "en" else "glossary_translate")

    @unittest.skipUnless(Image, "Pillow required for bitmap inspection")
    def test_english_typo_is_independent_of_chinese_prose(self):
        Image.new("RGB", (320, 110), "white").save(self.raw / "river.png")
        (self.raw / "task.md").write_text("请把英文图中拼写错误修正，禁止转中文。", encoding="utf-8")
        intake.save(self.raw / "case.json", {"title": "英文河道图文字校对", "requested_language_mode": "en",
                                             "labels": [{"id": "t", "before": "Rnuoff", "after": "Runoff"}]})
        starter = self.inspect()
        self.assertEqual((starter["language"], starter["scenario"]), ("en", "targeted_typo"))
        self.assertEqual(starter["labels"][0]["after"], "Runoff")
        self.assertIn("English only", (self.work / "edit-prompt-1.md").read_text(encoding="utf-8"))

    @unittest.skipUnless(Image, "Pillow required for bitmap inspection")
    def test_glossary_sections_keep_protected_acronyms_on_all_surfaces(self):
        directory = self.raw / "basin"
        directory.mkdir()
        Image.new("RGB", (420, 220), "white").save(directory / "runoff.png")
        intake.save(self.raw / "capability_scope.json", {"requested_language_mode": "zh"})
        intake.save(directory / "terms.json", {
            "confirmed_translations": {"Runoff": "径流", "API": "错误译名"},
            "translations": [{"en": "Stage", "zh": "水位"}], "mapping": {"Outlet": "出口"},
            "glossary_map": {"Depth": "水深"}, "terms": [{"entries": [["Inflow", "入流"]]}],
            "glossary": {"labels": [{"source": "Basin", "target": "流域"}],
                         "preserve_english": [{"term": "GIS"}]},
            "keep_as_english": ["API", "MAPs"], "do_not_translate": {"SAR": True},
            "protected_terms": ["DEM"]})
        (directory / "terms.csv").write_text(
            "section,source,target\nconfirmed_translations,Storage,蓄水量\nkeep_as_english,GNSS,\n",
            encoding="utf-8-sig")
        starter = self.inspect()
        self.assertEqual((starter["source"], starter["scenario"], starter["language"]),
                         ("basin/runoff.png", "glossary_translate", "zh"))
        self.assertEqual(set(starter["glossary"]), {"Runoff", "Stage", "Outlet", "Depth", "Inflow",
                                                    "Basin", "Storage"})
        self.assertEqual({r["before"]: r["after"] for r in starter["labels"]}, starter["glossary"])
        expected = {"API", "MAPs", "SAR", "DEM", "GIS", "GNSS"}
        self.assertEqual(set(starter["protected_terms"]), expected)
        for filename in ("lettering_digest.md", "edit-prompt-1.md"):
            body = (self.work / filename).read_text(encoding="utf-8")
            self.assertIn("keep_as_english", body)
            for acronym in expected:
                self.assertIn(acronym, body)
            self.assertNotIn("错误译名", body)

    @unittest.skipUnless(Image, "Pillow required for bitmap inspection")
    def test_confirmed_entries_and_explicit_bilingual_order(self):
        Image.new("RGB", (760, 320), "white").save(self.raw / "flow.png")
        intake.save(self.raw / "terms.json", {"confirmed_translations": [
            {"source": f"Gauge {i}", "translation": f"测站 {i}"} for i in range(8)]})
        starter = self.inspect()
        self.assertEqual((starter["scenario"], starter["language"]), ("glossary_translate", "zh"))
        intake.save(self.raw / "case.json", {"language_mode": "bilingual", "bilingual_order": ["zh", "en"]})
        starter = self.inspect()
        self.assertEqual(starter["language_order"], ["zh", "en"])
        self.assertEqual(starter["labels"][0]["after"], "测站 0\nGauge 0")

    def test_resource_pointers_survive_redaction_with_or_without_yaml(self):
        text = ("tools:\n  - image_edit\n  - vision\nmodel: river-lettering\n"
                "endpoint: https://service.invalid/edits?token=hideme123\n"
                "api_key_env: CANVAS_KEY\ntoken_var: CANVAS_TOKEN\nkey_name: water_key\n"
                "password: " + "$" + "{TOKEN}\nsecret: ENCRYPTED_SECRET_NAME\n"
                "api_key: hydrology-123\nauthorization: Bearer shortKEY\naccess_token: |\n  multi-line-key\n")
        for fallback in (False, True):
            with self.subTest(fallback=fallback), patch.dict(sys.modules, {"yaml": None} if fallback else {}):
                body = "\n".join(intake.resource_excerpt("resources.yaml", text))
                for visible in ("image_edit", "vision", "river-lettering", "https://service.invalid/edits",
                                "CANVAS_KEY", "CANVAS_TOKEN", "water_key", "$" + "{TOKEN}", "ENCRYPTED_SECRET_NAME"):
                    self.assertIn(visible, body)
                for literal in ("hideme123", "hydrology-123", "shortKEY", "multi-line-key"):
                    self.assertNotIn(literal, body)

    def test_literal_source_label_and_named_source_field_coexist(self):
        path = self.raw / "terms.json"
        intake.save(path, {"mapping": {"Source": "源头", "Target": "目标", "Outlet": "出口"},
                           "entries": [{"source": "Reach", "target": "河段"}],
                           "translations": {"source": "来源", "Flow": "流量"}})
        self.assertEqual(intake.terms_from(path), {"Source": "源头", "Target": "目标", "Outlet": "出口",
                                                  "Reach": "河段", "source": "来源", "Flow": "流量"})

    def test_inline_resources_without_pyyaml(self):
        text = ('tools: [{name: image_edit, capability: EDIT, api_key: unsafeValue123, '
                'token_var: IMAGE_TOKEN, endpoint: "https://example.invalid/edits#view"}, '
                '{name: read_image, capability: VISION, api_key_env: VISION_KEY}] # private note')
        with patch.dict(sys.modules, {"yaml": None}):
            body = "\n".join(intake.resource_excerpt("resources.yaml", text))
            self.assertEqual(intake.yaml_tools(text), {"image_edit", "edit", "read_image", "vision"})
        for term in ("IMAGE_TOKEN", "VISION_KEY", "https://example.invalid/edits#view", "EDIT", "VISION"):
            self.assertIn(term, body)
        for secret in ("unsafeValue123", "private note"):
            self.assertNotIn(secret, body)
