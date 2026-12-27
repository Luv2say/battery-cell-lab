import sys; sys.dont_write_bytecode = True

"""Run six offline fault injections against the command-line stages on synthetic river figures."""

from pathlib import Path
import unittest


PROBES = (
    ("Duplicated station identifiers and external art", "LockAndRender",
     "test_svg_excludes_ambiguous_ids_and_external_content"),
    ("Lost dissolved qualifier and flattened CO₂", "LockAndRender",
     "test_unapproved_language_qualifier_and_symbol_changes_are_blocked"),
    ("Repainted downstream hydrograph", "RasterProof",
     "test_large_outside_patch_blocks_candidate_before_readback"),
    ("Nitrate lettering at the border produces a review warning", "ProductionLettering",
     "test_outer_two_pixel_intrusion_warns_and_completes"),
    ("Reused proof after a local sensor-label patch", "ProductionLettering",
     "test_crop_composite_micro_patch_and_stale_proof_rejection"),
    ("Missing station key and false optical attestation", "ProductionLettering",
     "test_nested_contract_missing_basin_and_false_visual_attestation"),
)


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
    try:
        import test_water_labels as cases
    finally:
        sys.path.pop(0)
    passed = 0
    for label, group, method in PROBES:
        test = getattr(cases, group)(method)
        result = unittest.TestResult()
        test.run(result)
        valid = result.testsRun == 1 and result.wasSuccessful() and not result.skipped
        print(("PASS " if valid else "FAIL ") + label)
        if valid:
            passed += 1
        for _, message in result.failures + result.errors + result.skipped:
            print(message, file=sys.stderr)
    print(f"STAGE PROBES: {passed}/{len(PROBES)} passed")
    return 0 if passed == len(PROBES) == 6 else 1


if __name__ == "__main__":
    raise SystemExit(main())
