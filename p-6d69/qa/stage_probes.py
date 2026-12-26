import sys; sys.dont_write_bytecode = True

from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
try:
    from test_tideway import MountedSeries
except ImportError as exc:
    raise RuntimeError("Install the presentation test dependencies listed in NOTES.md") from exc


# Each scenario branches from a freshly constructed estuary fixture. The test
# injects a specific fault and verifies that the corresponding gate rejects it.
PROBES = (
    "test_rejects_a_whitespace_only_master_edit",
    "test_rejects_shift_into_header",
    "test_rejects_stretched_scientific_image",
    "test_rejects_a_header_unit_drift_in_the_editable_table",
    "test_rejects_a_dark_cell_on_the_dark_canvas",
    "test_rejects_an_empty_placeholder_on_the_cover",
)


def main():
    if len(set(PROBES)) != 6:
        raise RuntimeError("Expected six distinct fault injections")
    suite = unittest.TestSuite(MountedSeries(name) for name in PROBES)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.testsRun != 6 or not result.wasSuccessful() or result.skipped:
        return 1
    print("STAGE PROBES: 6/6 passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
