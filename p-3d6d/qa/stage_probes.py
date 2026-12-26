import sys; sys.dont_write_bytecode = True

"""Run six named offline fault injections against the installed hydrology pipeline."""
from pathlib import Path
import unittest


PROBES = (
    "test_ink_touching_edge_blocks_rehashed_bitmap",
    "test_changed_source_blocks_audit",
    "test_shifted_zero_reference_cannot_be_approved_by_updating_its_hash",
    "test_wrong_error_endpoints_fail_even_when_rehashed",
    "test_cloned_hatch_is_rejected_even_with_distinct_colors",
    "test_empty_valid_subset_never_becomes_a_zero_chart",
)


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def main():
    root = Path(__file__).resolve().parents[1]
    discovered = unittest.defaultTestLoader.discover(str(root / "tests"))
    chosen = [t for t in flatten(discovered) if t.id().split(".")[-1] in PROBES]
    if sorted(t.id().split(".")[-1] for t in chosen) != sorted(PROBES):
        raise SystemExit("The probe registry must resolve to exactly six unique tests")
    outcome = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(chosen))
    if outcome.testsRun != 6 or not outcome.wasSuccessful() or outcome.skipped or outcome.expectedFailures:
        raise SystemExit(1)
    print("STAGE PROBES: 6/6 passed")


if __name__ == "__main__":
    main()
