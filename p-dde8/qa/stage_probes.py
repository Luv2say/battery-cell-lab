import sys; sys.dont_write_bytecode = True

from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
try:
    from test_estuary import PreparedDeck
except ImportError as exc:
    raise RuntimeError("Install the presentation test dependencies listed in NOTES.md") from exc


# Each scenario branches from a freshly constructed estuary fixture. The test
# injects a specific fault and verifies that the corresponding gate rejects it.
PROBES = (
    "test_negative_chart_cache_cannot_be_reversed",
    "test_an_edited_embedded_workbook_cannot_hide_behind_a_correct_cache",
    "test_chart_axis_cannot_switch_mass_units",
    "test_measured_table_cannot_change_a_row",
    "test_notes_cannot_gain_an_unverified_measurement",
    "test_replaced_preview_with_rebound_digest_cannot_certify_a_station_plot",
)


def main():
    if len(set(PROBES)) != 6:
        raise RuntimeError("Expected six distinct fault injections")
    suite = unittest.TestSuite(PreparedDeck(name) for name in PROBES)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.testsRun != 6 or not result.wasSuccessful() or result.skipped:
        return 1
    print("STAGE PROBES: 6/6 passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
