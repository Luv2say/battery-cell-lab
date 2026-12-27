# Operating notes for solute-ledger

Use Python 3.9+ with the standard `sqlite3` module and a UTF-8 terminal. The scripts require no third-party packages, network access or spreadsheet application.

## Workspace

Run the commands in [SKILL.md](SKILL.md) from the package root. For a mounted package use `/skills/weekly-skill`. The default directories are `/input`, `/app/work` and `/app/output`. Append `--sandbox PATH` to use that layout under a case folder. Individual `--input`, `--work` and `--output` flags take precedence. Keep these directories disjoint and free of links.

- `--inspect` writes a masked survey and starter plan to work. It leaves existing gates and output files intact. Save the reviewed dictionary as `assay.json`. A normal build refreshes the inventory without the preview.
- `--build` runs all five stages. A revised work plan triggers prerequisite recomputation. A changed source needs a new inventory.
- Intake can exit 0 with a failed gate. Read `gate-1.json` and its reason. Downstream failure exits 2. Check the current receipt before using older output files.
- Omitting `--stage` from `balance_rows.py` runs stages 4 and 5. Use `--stage 5 --finalize-values PATH` for independently computed contract fields.

## Input and output limits

Use a consolidated SQLite snapshot, or XLSX with stored values. Give `feeds.sheet` for multiple worksheets and `feeds.table` for multiple database tables. Choose one sheet or table per registered file. Save formula results as values in a separate source before intake. Excel number formats and date styles are not rendered. Store zero-padded identifiers as strings. XLSX limits are 10,000 ZIP members, 256 MiB uncompressed and 8 million cells per selected sheet after filling omitted positions.

The [stage guide](handbook/stages.md) describes custom `conversions`, `dimensionless`, display precision and the three audit flags. An explicit `wide_table` plan preserves summary rows. Read `row_balance` for row counts and `metric_summary` for per-analyte counts. Review `unit_conflict` alongside the original cell and the declared unit. Never impute a point from a limit.

## Offline checks

Tests and the walkthrough generate disposable synthetic cases. On Windows, set `TEMP`, `TMP` and `TMPDIR` to a writable directory within the allowed workspace when local isolation is required.

```sh
python3 -B qa/stage_probes.py
python3 -B walkthrough/verify_demo.py
python3 -B -m unittest discover -s tests -v
```

Local offline verification passed all 88 tests (62 existing and 26 new), all 6 named fault probes and the five-gate demo with independent replay. The probes are part of the test suite.
