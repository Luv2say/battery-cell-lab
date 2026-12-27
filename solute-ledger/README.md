# solute-ledger

Clean water chemistry and monitoring tables offline with Python 3.9+ and the standard library. Keep text identifiers, true zeros, nondetects, censoring limits, uncertainty and the source of each cell. No rows are inferred from aggregate statistics.

## First run

From the package root, choose a case sandbox with `input/task.md`, `input/case.json` and the original tables. Supply a `case_id` in the case file.

```sh
python3 -B scripts/index_batches.py --sandbox CASE --inspect
# Review CASE/app/work/assay_digest.md and save the plan as CASE/app/work/assay.json.
python3 -B scripts/index_batches.py --sandbox CASE --build
```

The read-only survey covers CSV, TSV, SQLite and XLSX. Select a workbook with `{"source":"survey.xlsx","sheet":"Lake"}`. It reads stored text and numbers and rejects formulas.

The default delivery contains one record per eligible measurement. Omit `long` and set `"layout":"wide_table"` to keep summary rows and their original column order. Only identical whole rows merge. Every conflicting member stays visible. Check `row_balance` before counting samples.

Use per-analyte `conversions` for custom units and `dimensionless` for indices. Declare either `decimals` or `significant_digits` for half-up display. Repeating decimals require both a precision and `allow_rounded_nonterminating: true`. QC and duplicate checks use unrounded values. The ledger distinguishes `conversion_exact`, `display_rounded` and `recoverable_from_display`.

Read the [workflow and plan examples](SKILL.md), [scientific rules](handbook/stages.md), [delivery contract](handbook/contracts.md) and [operating notes](NOTES.md).

## Offline checks

```sh
python3 -B qa/stage_probes.py
python3 -B walkthrough/verify_demo.py
python3 -B -m unittest discover -s tests -v
```

Local offline verification passed all 88 tests (62 existing and 26 new), all 6 named fault probes and the five-gate demo with independent replay. The probes are part of the test suite. See the [validation record](SUBMISSION.md).
