import sys; sys.dont_write_bytecode = True

"""Run six named offline fault injections against the installed hydrology pipeline."""
from pathlib import Path
import unittest


PROBES = (
    "test_invalid_units_and_incomplete_keys",
    "test_no_conflict_averaging_or_arbitrary_survival",
    "test_input_addition_invalidates_delivery",
    "test_edited_work_product_is_blocked",
    "test_recompute_catches_consistent_but_wrong_conversion",
    "test_rebuilt_first_gate_invalidates_old_descendants",
)


def flatten(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from flatten(item)
        else:
            yield item


def main():
    root = Path(__file__).resolve().parents[1]
    loader = unittest.TestLoader()
    discovered = loader.discover(str(root / "tests"))
    if loader.errors:
        raise SystemExit("\n".join(loader.errors))
    chosen = [t for t in flatten(discovered) if t.id().split(".")[-1] in PROBES]
    if sorted(t.id().split(".")[-1] for t in chosen) != sorted(PROBES):
        raise SystemExit("The probe registry must resolve to exactly six unique tests")
    outcome = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(chosen))
    if outcome.testsRun != 6 or not outcome.wasSuccessful() or outcome.skipped or outcome.expectedFailures:
        raise SystemExit(1)
    print("STAGE PROBES: 6/6 passed")


if __name__ == "__main__":
    main()
