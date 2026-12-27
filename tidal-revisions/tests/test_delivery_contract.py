import sys; sys.dont_write_bytecode = True

import importlib.util
from pathlib import Path
import secrets
import shutil
import tempfile
from types import SimpleNamespace
import unittest


MODULE = Path(__file__).resolve().parents[1] / "scripts" / "delivery_contract.py"
SPEC = importlib.util.spec_from_file_location("delivery_under_test", MODULE)
delivery = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(delivery)


class ContractBindings(unittest.TestCase):
    def setUp(self):
        temp = Path(tempfile.gettempdir()) / f"tid_dc_{secrets.token_hex(6)}"
        temp.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, temp, True)
        self.out = temp.resolve()

    def bind(self, sources, contract, **extra):
        for name in sources.values():
            (self.out / name).write_bytes(name.encode())
        ctx = SimpleNamespace(out=self.out, case=dict(output_contract=contract, **extra))
        payload = {"artifacts": list(sources.values()), "n": 4}
        delivery.bind_artifacts(ctx, payload, sources)
        return payload

    def test_aliases_use_current_artifacts_and_preserve_typed_results(self):
        for names, sources in [
                ({"png": "figure plot figure_png png plot_png chart_png", "svg": "svg figure_svg",
                  "pdf": "pdf figure_pdf", "caption": "caption caption_md caption_txt"},
                 {"png": "figure.png", "svg": "figure.svg", "pdf": "figure.pdf", "caption": "caption.md"}),
                ({"stats_json": "estimates results stats_json", "svg": "plot figure_svg"},
                 {"stats_json": "analyses.json", "svg": "study.svg"}),
                ({"deck": "deck pptx output_pptx revised_deck adapted_deck presentation slide_deck rebuilt_deck",
                  "deck_pdf": "pdf deck_pdf", "notes": "notes speaker_notes"},
                 {"deck": "review.pptx", "deck_pdf": "review.pdf", "notes": "talk.md"})]:
            names["report"] = "report report_md summary summary_md"
            sources["report"] = "report.md"
            expected = {alias: sources[role] for role, keys in names.items() for alias in keys.split()}
            with self.subTest(roles=list(names)):
                result = self.bind(sources, {"required": list(expected), "properties": {
                    name: {"type": "string"} for name in expected}})
                self.assertEqual({key: result[key] for key in expected}, expected)
        result = self.bind({"stats_json": "values.json"}, {"results": "array"})
        self.assertNotIn("results", result)

    def test_top_level_requirements_and_filtered_custom_names(self):
        case = {"required_fields": ["revised_deck"], "allowed_files": ["signed.pptx", "result.json"]}
        result = self.bind({"deck": "review.pptx"}, {}, **case)
        self.assertEqual(result["revised_deck"], "signed.pptx")
        self.assertEqual((self.out / "signed.pptx").read_bytes(), b"review.pptx")
        result = self.bind({"png": "figure.png"}, {"figure_png": {"type": "file", "value": None},
                           "required_files": ["/app/output/custom.png"]})
        self.assertEqual(result["figure_png"], "custom.png")
        self.assertIn("custom.png", result["artifacts"])
        stale = self.out / "old.pdf"
        stale.write_bytes(b"previous run")
        result = self.bind({"deck": "deck.pptx"}, {"deck_pdf": {"type": "file", "value": "old.pdf"}})
        self.assertIsNone(result["deck_pdf"])
        self.assertNotIn(stale.name, result["artifacts"])

    def test_no_collisions_traversal_or_mislabeled_content(self):
        for name in ("../outside.png", "/input/raw.png", r"subdir\plot.png", "wrong.svg", "report.md"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.bind({"png": "figure.png", "report": "report.md"}, {"chart_png": name})
        result = self.bind({"png": "figure.png"}, {"n": "fake.png"})
        self.assertEqual(result["n"], 4)
        self.assertNotIn("fake.png", result["artifacts"])
