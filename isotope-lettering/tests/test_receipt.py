import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import ExitStack, contextmanager

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "survey_art.py"
SPEC = importlib.util.spec_from_file_location("receipt_source", SOURCE)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class OutputReceipt(unittest.TestCase):
    def setUp(self):
        cleanup = ExitStack()
        self.addCleanup(cleanup.close)
        area = cleanup.enter_context(hydrology_sandbox())
        self.root = area.resolve()
        self.out = self.root / "app/output"
        self.out.mkdir(parents=True)
        self.case = {"case_id": "basin-007", "output_contract": {
            "required": ["all_present"], "properties": {"all_present": {"type": "boolean"}},
            "required_outputs": [{"path": "/app/output/temperature.tsv"}, {"name": "result.json"},
                                 {"path": "optional.md", "required": False}]}}
        self.ctx = SimpleNamespace(out=self.out, case=self.case, routes={}, aliases={}, sources={})

    def check_record(self, files, expected=None):
        record = {"artifacts": files, "status": "completed", "uncertainty": [],
                  "all_verified": True, "visual_verified": True, "published_sha256": expected or {}}
        return MODULE.checkpoint(self.ctx, record, final=True)

    def test_missing_empty_stale_and_changed_files_cannot_certify_delivery(self):
        item = self.out / "temperature.tsv"
        self.assertFalse(self.check_record([item.name])["all_present"])
        item.touch()
        self.assertFalse(self.check_record([item.name])["all_present"])
        item.write_bytes("station\tK\n007\t293.15\n".encode())
        self.assertFalse(self.check_record([])["all_present"])
        good = self.check_record([item.name])
        self.assertTrue(good["all_present"])
        self.assertEqual(good["status"], "completed")
        checksum = good["artifact_checks"][item.name]["sha256"]
        item.write_bytes("station\tK\n007\t273.15\n".encode())
        bad = self.check_record([item.name], {item.name: checksum})
        self.assertFalse(bad["all_present"])
        self.assertEqual(bad["status"], "partial")
        self.assertTrue(bad["uncertainty"])

    def test_nested_file_contract_and_unsafe_paths(self):
        self.case["output_contract"] = {"files": {"primary": {"filename": "station.csv"}},
                                        "result_json": {"required_files": ["depth.tsv"]}}
        self.assertEqual(MODULE.requested_files(self.case), {"station.csv", "depth.tsv"})
        self.case["required_outputs"] = ["../input/station.csv"]
        with self.assertRaises(ValueError):
            MODULE.requested_files(self.case)

    def test_materials_and_case_support_utf16_and_utf8_bom(self):
        path = self.root / "case.json"
        for encoding in ("utf-16", "utf-8-sig"):
            path.write_bytes(json.dumps(self.case, ensure_ascii=False).encode(encoding))
            self.assertEqual(MODULE.load(path), self.case)
            path.write_bytes("Report water temperature at station 007 in K.".encode(encoding))
            self.assertEqual(MODULE.read_material(path), "Report water temperature at station 007 in K.")


    def test_literal_equality_is_typed_and_only_normalizes_native_output_paths(self):
        self.assertFalse(MODULE.valid_value(False, {"value": 0}))
        self.assertFalse(MODULE.valid_value({"counts": [False]}, {"const": {"counts": [0]}}))
        self.assertFalse(MODULE.valid_value({"id": "TBD"}, {"type": "object", "required": ["id"]}))
        self.assertTrue(MODULE.valid_value("nitrate.png", {"value": "/app/output/nitrate.png"}, "figure"))
        self.assertFalse(MODULE.valid_value("nitrate.png", {"value": "/app/output/nitrate.png"}, "station"))
        self.assertFalse(MODULE.valid_value("x.png", {"const": "x.png", "value": "y.png"}, "figure"))
        spec = {"output_contract": {"properties": {"figure": {"const": "survey.png"},
                                                   "labels_check": {"value": "audit.json"}}}}
        self.assertEqual(MODULE.requested_files(spec), {"survey.png", "audit.json"})

    def test_top_level_and_named_output_must_both_exist(self):
        self.case["required_files"] = ["stations.tsv"]
        self.case["output_contract"]["output_filename"] = "actual.tsv"
        self.assertEqual(MODULE.requested_files(self.case),
                         {"temperature.tsv", "result.json", "stations.tsv", "actual.tsv"})
        for name in ("temperature.tsv", "stations.tsv"):
            (self.out / name).write_bytes(b"007")
        self.assertFalse(self.check_record(["temperature.tsv", "stations.tsv"])["all_present"])

    def test_failed_replacement_preserves_previous_bytes_and_success_retires_old_files(self):
        self.ctx.work = self.root / "app/work"
        self.ctx.work.mkdir()
        old = self.out / "temperature.tsv"
        self.case["output_contract"] = {"required_files": [old.name]}
        with MODULE.protect_delivery(self.ctx, True):
            (self.ctx.out / old.name).write_bytes(b"007 293.15")
            self.assertTrue(self.check_record([old.name])["all_present"])
        with MODULE.protect_delivery(self.ctx, True):
            self.assertNotEqual(self.ctx.out, self.out)
            (self.ctx.out / old.name).write_bytes(b"007 999.99")
            self.case["required_files"] = ["absent.csv"]
            failed = self.check_record([old.name])
            self.assertEqual(failed["status"], "partial")
        self.assertEqual(old.read_bytes(), b"007 293.15")
        self.assertEqual(self.ctx.restored, [old.name])
        with self.assertRaisesRegex(ValueError, "incomplete"):
            with MODULE.protect_delivery(self.ctx, True):
                (self.ctx.out / old.name).write_bytes(b"invalid")
                raise ValueError("incomplete")
        self.assertEqual(old.read_bytes(), b"007 293.15")
        self.case.pop("required_files")
        self.case["output_contract"] = {"required_files": ["revised.tsv"]}
        with MODULE.protect_delivery(self.ctx, True):
            (self.ctx.out / "revised.tsv").write_bytes(b"007 294.15")
            self.assertEqual(self.check_record(["revised.tsv"])["status"], "completed")
        self.assertFalse(old.exists())
        self.assertEqual((self.out / "revised.tsv").read_bytes(), b"007 294.15")


if __name__ == "__main__":
    unittest.main()
