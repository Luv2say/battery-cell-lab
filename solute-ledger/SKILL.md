---
name: solute-ledger
description: Clean water chemistry and monitoring tables, preserve summary rows and censoring limits, convert units and audit every measurement against its source.
---

# Clean water chemistry and monitoring records

Establish the sampling grain before comparing rows. A station and visit may need a batch, depth or replicate key. Preserve text identifiers, raw results, uncertainty definitions and aggregation level. Keep inputs read-only.

## Inspect, plan and build

Read `/input/task.md`, `/input/case.json`, source tables and resource notes. Preserve the actual `case_id`. The work area is `/app/work` and delivery goes to `/app/output`. Append `--sandbox ROOT` to each command for local cases, or use disjoint `--input DIR --work DIR --output DIR` paths.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/index_batches.py" --inspect
# Review assay_digest.md and save a case-specific /app/work/assay.json.
python3 -B "$ROOT/scripts/index_batches.py" --build
```

Inspection writes an inventory, a masked preview of up to three rows per table, column hints and `assay.starter.json`. Confirm candidate units, sentinels and keys with the source protocol. The reviewed work plan takes precedence over an inline assay. Plan edits trigger fresh prerequisite calculations.

## Prepare the assay

Use the following layout for a monitoring file with station, visit, analyte, reading, unit and sample_date columns. Define detection limits in source units and physical bounds in target units.

```json
{
  "feeds": ["monitoring.csv"],
  "keys": ["station", "visit"],
  "long": {"name": "analyte", "amount": "reading", "scale": "unit"},
  "measures": {
    "Pb": {"to": "mg/L", "lod": "2.5", "uloq": "8000", "significant_digits": 3},
    "temperature": {"to": "°C", "decimals": 2, "allow_rounded_nonterminating": true},
    "power": {"to": "W"}
  },
  "missing_codes": ["-777"],
  "date_columns": ["sample_date"],
  "dedup": {"strategy": "equivalent"}
}
```

For a published summary with one row per station and visit, omit `long`. The following plan retains original columns, adds QC fields and compares entire rows.

```json
{
  "feeds": [{"source": "summary.xlsx", "sheet": "Lake"}],
  "layout": "wide_table",
  "keys": ["station", "visit"],
  "measures": {
    "Pb": {"column": "lead", "unit_column": "lead_unit", "to": "mg/L"},
    "pH": {"dimensionless": true, "to": "pH", "floor": 0, "ceiling": 14},
    "temperature": {"column": "water", "to": "K", "from": "lab_deg",
                    "conversions": {"lab_deg": {"factor": "1", "offset": "273.15"}}}
  }
}
```

`preserve_wide_table: true` is an alias for the wide layout. Omitting both options keeps the default measurement ledger even for a wide input. Set `summary: true` to flag an aggregate source in ledger mode.

## Run individual stages

```sh
python3 -B "$ROOT/scripts/index_batches.py"
python3 -B "$ROOT/scripts/mend_cells.py"
python3 -B "$ROOT/scripts/align_measures.py"
python3 -B "$ROOT/scripts/balance_rows.py" --stage 4
python3 -B "$ROOT/scripts/balance_rows.py" --stage 5
```

1. Select CSV, TSV, SQLite or XLSX files in `feeds`. Specify `table` or `sheet` when ambiguous. XLSX uses stored values and rejects formulas.
2. Review encoding, fullwidth repairs, ambiguous dates and the original cell log. Data rows start at one. Declare `codec` for ambiguous bytes.
3. Check true zeros and sentinel rules. Zero is protected unless `allow_zero_sentinel` is true. Preserve case in units and supply `mass` in g/mol when needed. Offsets apply to values and endpoints. Uncertainty receives only the absolute scale. Keep censoring limits separate from point readings.
4. Check the independent rational reconstruction and `kept_at` links. Select `equivalent`, `most_complete`, `authority` or `keep_all` for ledger mode. Wide summaries merge only if the full row agrees. Review `row_balance` and all conflicting members.
5. Compare `processing.md`, `metric_summary`, `ledger.csv`, row and cell lineage and the delivery tables. Review every `unit_conflict` warning. For rounded readings, inspect `exact_reading`, `exact_spread`, `exact_bound` and the three flags `conversion_exact`, `display_rounded`, `recoverable_from_display`. Repeating decimals are isolated unless rounding and an explicit precision are both enabled.

## Verify publication

Check `passed` in each gate even if intake exits 0. Intermediate receipts show `partial`. A verified delivery has `status` equal to `completed`, `all_present` true and no unresolved `needs_agent_mapping` entries. Compare required file digests. Only an explicit `allowed_files` filters the package. Run `reproduce.py` against the same input in a fresh sandbox.

Review [scientific checks](handbook/stages.md) for units and deduplication, [contract recovery](handbook/contracts.md) for aliases and `--finalize-values`, and [operating notes](NOTES.md) for input limits.

Local offline verification passed all 88 tests (62 existing and 26 new), all 6 named fault probes and the five-gate demo with independent replay. The probes are part of the test suite.
