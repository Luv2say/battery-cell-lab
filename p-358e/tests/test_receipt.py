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


SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "scan_columns.py"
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
        self.case = {"case_id": "流域-007", "output_contract": {
            "required": ["all_present"], "properties": {"all_present": {"type": "boolean"}},
            "required_outputs": [{"path": "/app/output/水温.tsv"}, {"name": "result.json"},
                                 {"path": "optional.md", "required": False}]}}
        self.ctx = SimpleNamespace(out=self.out, case=self.case, routes={}, aliases={}, sources={})

    def check_record(self, files, expected=None):
        record = {"artifacts": files, "status": "completed", "uncertainty": [],
                  "published_sha256": expected or {}}
        return MODULE.fulfill(self.ctx, record, True)

    def test_missing_empty_stale_and_changed_files_cannot_certify_delivery(self):
        item = self.out / "水温.tsv"
        self.assertFalse(self.check_record([item.name])["all_present"])
        item.touch()
        self.assertFalse(self.check_record([item.name])["all_present"])
        item.write_bytes("站点\tK\n007\t293.15\n".encode())
        self.assertFalse(self.check_record([])["all_present"])
        good = self.check_record([item.name])
        self.assertTrue(good["all_present"])
        self.assertEqual(good["status"], "completed")
        checksum = good["artifact_checks"][item.name]["sha256"]
        item.write_bytes("站点\tK\n007\t273.15\n".encode())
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
            self.assertEqual(MODULE.read_json(path), self.case)
            path.write_bytes("断面 007 的水温仍以 K 报告。".encode(encoding))
            self.assertEqual(MODULE.read_material(path), "断面 007 的水温仍以 K 报告。")


if __name__ == "__main__":
    unittest.main()
