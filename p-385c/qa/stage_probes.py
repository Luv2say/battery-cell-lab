import sys; sys.dont_write_bytecode = True

"""Run six named offline fault injections against the installed hydrology pipeline."""
from pathlib import Path
import unittest


PROBES = (
    "test_replay_rejects_an_invented_reason_even_with_updated_pins",
    "test_modified_mean_blocks_finalization",
    "test_rewritten_cleaned_table_blocks_finalization",
    "test_edited_narrative_is_rejected",
    "test_duplicate_sql_key_cannot_multiply_anchor_rows",
    "test_denied_upstream_gate_blocks_later_steps",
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
