import sys; sys.dont_write_bytecode = True

from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
try:
    from test_channel import ReopenedDeck
except ImportError as exc:
    raise RuntimeError("Install the presentation test dependencies listed in NOTES.md") from exc


# Each scenario branches from a freshly constructed estuary fixture. The test
# injects a specific fault and verifies that the corresponding gate rejects it.
PROBES = (
    "test_rejects_changed_field_under_a_new_digest",
    "test_rejects_unrequested_station_reassignment",
    "test_rejects_incorrect_chart_cache_even_if_the_workbook_is_right",
    "test_chart_formula_cannot_point_at_the_wrong_column",
    "test_duplicate_cache_indices_are_not_a_valid_series",
    "test_rejects_workbook_drift_even_if_the_chart_cache_is_right",
)


def main():
    if len(set(PROBES)) != 6:
        raise RuntimeError("Expected six distinct fault injections")
    suite = unittest.TestSuite(ReopenedDeck(name) for name in PROBES)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.testsRun != 6 or not result.wasSuccessful() or result.skipped:
        return 1
    print("STAGE PROBES: 6/6 passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
