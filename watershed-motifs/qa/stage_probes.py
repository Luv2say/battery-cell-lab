import sys; sys.dont_write_bytecode = True

"""Run six named offline fault injections against the installed hydrology pipeline."""
from pathlib import Path
import unittest


PROBES = (
    "test_replacing_intermediate_figure_even_after_layout_is_rejected",
    "test_stale_gate_chain_after_reprocessing_is_rejected",
    "test_invalid_alpha_and_ambiguous_shared_marker_do_not_pass",
    "test_duplicate_identifier_dangling_or_external_reference",
    "test_missing_required_drawings_create_requests_without_fake_outputs",
    "test_unmovable_collisions_have_diagnostics_and_block_delivery",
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
