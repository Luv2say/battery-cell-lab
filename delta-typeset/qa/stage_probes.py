import sys; sys.dont_write_bytecode = True

from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
try:
    from test_tideway import MountedSeries
    from test_estuary_fit import EstuaryFit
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


RENDER_AND_MIGRATION_PROBES = (
    "test_pale_stripe_white_numbers_are_blocked_by_pdf_audit",
    "test_repair_only_the_striped_page_and_compare_real_proof_pixels",
    "test_rejects_relinked_layout_and_a_foreign_native_slot",
    "test_rejects_modified_source_chart_values_even_with_original_workbook",
)


def main():
    count = len(set(PROBES + RENDER_AND_MIGRATION_PROBES))
    if count != 10:
        raise RuntimeError("Expected ten distinct fault injections")
    suite = unittest.TestSuite(MountedSeries(name) for name in PROBES)
    suite.addTests(EstuaryFit(name) for name in RENDER_AND_MIGRATION_PROBES)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.testsRun != count or not result.wasSuccessful() or result.skipped:
        return 1
    print(f"STAGE PROBES: {count}/{count} passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
