---
name: solute-ledger
description: Clean long or wide water quality tables, preserve zeros and detection bounds, convert units, resolve duplicate samples and verify cell lineage with exact arithmetic.
---

# Clean water chemistry measurements and reconcile sampling records

Use this workflow when a station, sampling event and analyte together define one observation. Preserve text identifiers, qualifiers, source units and the meaning of each uncertainty. Declare the sampling grain before choosing a deduplication policy. Distinguish repeat visits, field replicates and repeated copies of one result.

## Prepare the sandbox

Read `/input/task.md`, `/input/case.json`, the attachments and any resource notes. Preserve the actual `case_id`.
Keep originals read-only. Plans and numbered JSON gates live under `/app/work`. Delivery files go under `/app/output`.
For local use, run from this package and append `--sandbox PATH` to every stage. PATH contains input and app.
Budget 64 rounds / 900 seconds. Use the first ten rounds for inventory and reserve 180 seconds for verification and replay.
The inspection below writes `assay_digest.md` and `assay.starter.json` in work. It leaves existing gates intact.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/index_batches.py" --inspect
```

## Prepare the `assay` plan

Place this object under `assay` in the case or save it as `assay.json` in work.
Use headers station, visit, analyte, reading, unit and sample_date in monitoring.csv. Set the numerical bounds in the source unit.

```json
{
  "feeds": ["monitoring.csv"],
  "keys": ["station", "visit"],
  "long": {"name": "analyte", "amount": "reading", "scale": "unit"},
  "measures": {
    "Pb": {"to": "mg/L", "lod": "2.5", "uloq": "8000"},
    "temperature": {"to": "°C"},
    "power": {"to": "W"}
  },
  "missing_codes": ["-777"],
  "date_columns": ["sample_date"],
  "dedup": {"strategy": "equivalent"},
  "summary": false
}
```

## Run the stages in order

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/index_batches.py"
python3 -B "$ROOT/scripts/mend_cells.py"
python3 -B "$ROOT/scripts/align_measures.py"
python3 -B "$ROOT/scripts/balance_rows.py" --stage 4
python3 -B "$ROOT/scripts/balance_rows.py" --stage 5
```

## 1. Register the sampling grain
Select each file in `feeds`. For a database, name its physical table in a source and table object.
For wide records, omit `long` and give each measure a column and a `unit_column` or a fixed `from` unit.
Set `summary` for published aggregate tables. Counts there describe processing, never individual participants.

## 2. Decode and repair cells
Review detected encodings and separators. Declare `codec` explicitly for ambiguous source bytes.
Preserve leading zeros. The source header is row zero, with observations starting at one.
Review date warnings. An ambiguous date such as 03/04/2026 retains its original text.

## 3. Standardize analytes
Read `value_state` with `qualifier` and `raw_zero`. A zero listed as missing stays measured by default.
Set `allow_zero_sentinel` only when the field protocol explicitly identifies zero as a sentinel.
Inspect `reading_bound`, `bound_operator` and `bound_unit` for censored results. A bound is never a point estimate.
A temperature offset applies to the reading and interval endpoints. A spread receives only the scale factor.
Use `mass` in g/mol for molar conversions. Preserve unit case, exponents and the meaning of ±.

## 4. Reconcile source and output
Review the independent fraction calculations and the individual repair histories.
Use `equivalent`, `most_complete`, `authority` or `keep_all` according to the documented protocol.
For `authority`, set `authority_column` and a unique `priority` array. Contradictory ties enter the conflict review.

## 5. Publish the ledger
Read `processing.md` against `cleaned.csv`, `ledger.csv`, `conflicts.csv` and `isolated.csv`.
Audit row and cell lineage alongside the repair log. Resolved conflicts may also appear in the conflict table.
A retained conflict group can contain several records for one key. Account for this before downstream inference.

## Resolve the delivery contract

After each command check `gate-N.json` for `passed`, including after a zero exit from intake.
Refresh downstream stages after changing an earlier plan. Each gate records the source inventory and its parent.
Intermediate receipts show `partial`. Advance on a passing gate. Check `result.json` for `status` equal to `completed`, `all_present` true and an empty `needs_agent_mapping` list.
Map a derived alias in `field_routes.json` with `{"retained_samples":"counts.keep"}`.
For independent computed fields, supply a JSON object to the final stage. Retain the evidence supporting those values.
Use the following command when the contract calls for a computed overlay.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/balance_rows.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Only an explicit `allowed_files` list filters the evidence package. Verify each required file against its recorded digest.
Review `warnings` separately from missing evidence in `uncertainty`. Use `reproduce.py` with the original inputs for independent replay.

## Troubleshooting

| Finding | Next check |
| --- | --- |
| Missing denominator | Check the visit and replicate keys, then compare row and analyte totals. |
| Unknown unit | Confirm the instrument unit and molar mass in the assay dictionary. |
| All readings isolated | Inspect QC flags, dictionary coverage and unresolved duplicate groups. |

See [stage rules](handbook/stages.md) and [contract recovery](handbook/contracts.md) for worked checks.
