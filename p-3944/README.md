# Clean water chemistry measurements and reconcile sampling records

Clean long or wide water quality tables, preserve zeros and detection bounds, convert units, resolve duplicate samples and verify cell lineage with exact arithmetic.

A laboratory result can be a measurement, a nondetect, a censored boundary, a missing entry or a value that cannot be parsed. These states remain separate through unit conversion. The workflow treats the submitted dictionary as a scientific decision and keeps the source cell available for review. A QC rejection is a disposition attached to a reading, so a measured zero stays identifiable even if the record is isolated.

## Offline use

Python 3.9+ with the standard sqlite3 module is sufficient for the stages, probes and tests. No downloaded reference files are used.

Follow [the stage guide](SKILL.md) for a runnable plan and separate stage commands. Use one sandbox per scientific case.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/qa/stage_probes.py"
python3 -B "$ROOT/walkthrough/verify_demo.py"
python3 -B -m unittest discover -s "$ROOT/tests" -v
```

The six offline synthetic probes in `qa/stage_probes.py` select named adversarial tests from the unit suite. They report `STAGE PROBES: 6/6 passed` when every injection produces the expected response.

The demonstration creates seven water measurements. Four are retained, one is an equivalent copy and two are censored. It checks all five gates and compares an independent replay.

Read [operating notes](NOTES.md) for installation, [stage rules](handbook/stages.md) for scientific limits and [contract handling](handbook/contracts.md) for recovery. The [validation record](SUBMISSION.md) describes local evidence.
