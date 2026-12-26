# Operating notes for solute-ledger

## Requirements

Python 3.9+ with the standard sqlite3 module is sufficient for the stages, probes and tests. No downloaded reference files are used.

Use a UTF-8 terminal. The demonstration and tests use only temporary synthetic files.

## Paths and commands

Use a separate sandbox per case. The mounted package is `/skills/weekly-skill`. For a local run, append the same `--sandbox PATH` to each command in the stage guide.
The input directory contains the task, case and source files. The app/work directory holds `assay.json`, gate receipts, registered intermediates and the accepted-file manifest. The app/output directory contains the delivery and result.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/index_batches.py"
python3 -B "$ROOT/scripts/mend_cells.py"
python3 -B "$ROOT/scripts/align_measures.py"
python3 -B "$ROOT/scripts/balance_rows.py" --stage 4
python3 -B "$ROOT/scripts/balance_rows.py" --stage 5
```

## Process results

| Exit | Meaning | Follow-up |
| --- | --- | --- |
| 0 on inspection | Source inventory requested | Review assay_digest.md and the starter plan. |
| 0 on intake | Intake attempt recorded | Read the first gate and repair any listed issue. |
| 0 downstream | Requested verification passed | Read the gate and its warnings. |
| 2 downstream | Evidence or contract incomplete | Correct the disputed input or mapping and repeat the dependent stages. |

The final entry point runs stages four and five together when `--stage` is omitted. For a new custom result, use `--stage 5 --finalize-values PATH` with a flat JSON object whose values can include nested arrays and objects.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/qa/stage_probes.py"
python3 -B "$ROOT/walkthrough/verify_demo.py"
python3 -B -m unittest discover -s "$ROOT/tests" -v
```

The conversion engine covers the declared concentration, temperature and physical units. It requires a molar mass for the corresponding amount conversion. A repeating decimal cannot be represented as an exact finite decimal. The ledger keeps such cases available for review. Measurement counts after expanding a wide table are distinct from the number of sampling events. The workflow performs no imputation or population inference.
