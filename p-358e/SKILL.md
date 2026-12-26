---
name: tributary-inference
description: Analyze hydrology and water-quality tables with explicit study designs, sampling-unit checks, reproducible statistics, editable figures, and a raw-data recount. Use for group contrasts, paired visits, correlations, contingency tables, or robust OLS in CSV, TSV, and SQLite monitoring records.
---

# Tributary inference

A reach comparison, a paired station survey and a time series have different sampling units.
Write down what one observation represents, which measurements have units and which labels define a visit.
Keep the original study question visible through all four stages.

## Working layout and time

- Read `/input/task.md`, `/input/case.json`, the monitoring data dictionary and any `environment/resources.yaml`.
- Treat `/input` as read-only. Place plans and receipts in `/app/work` and deliver evidence in `/app/output`.
- In a local package directory, append `--sandbox /path/to/run` to every command. That directory contains `input` and `app`.
- Within 64 rounds / 900 seconds, reserve the first 10 rounds for design and the last 180 seconds for verification.
- Each `gate-N.json` records the source inventory, observed files and upstream receipt. Inspect `passed` after every command.

## Stage 1. Read the monitoring record

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/scan_columns.py"
```

For a preview, append `--inspect` to write `tributary_digest.md` and `protocol.starter.json` without changing the gates.
Intake returns exit 0 for a readable diagnosis even if the manifest or a table needs repair.
A failed first gate explains the missing material in `reason`. Correct the source package and run intake again.
A passing first gate lists relative table names, row counts, column types, candidate roles and source hashes.
Use `stream.db::gauge` for a database table and `river.csv` for an ordinary file. Row keys start at one.
Match `column_roles` to the dictionary. Repeated integer codes can mark gauges, land uses or treatment arms.
Declare identifiers explicitly. Repeated low integer measurements can otherwise look like group codes.
Review missing cells, exact duplicates, mixed types and outliers in the four `audit-*.json` ledgers.
Tukey fences and absolute modified Z scores above 3.5 flag readings for review. Primary fits retain valid extremes.

## Stage 2. Specify the estimand and fit the plan

The example below uses `river.csv` with `site,flow,COD` and a unique identifier in `case_id`.
Use the supplied manifest as authoritative. For a prose-only task, write the analysis list to `/app/work/protocol.json`.
The generated starter is a suggestion. Check its measurements before using it as a plan.

```json
{
  "case_id": "Tidal-Bay-007",
  "column_roles": {"site": "group", "flow": "measurement"},
  "derive": {"load_index": "flow * COD"},
  "protocol": [
    {"method": "anova", "by": "site", "value": "COD", "unit": "mg/L"},
    {"method": "pearson", "x": "flow", "y": "COD"},
    {"method": "spearman", "x": "flow", "y": "load_index"}
  ],
  "output_contract": {
    "required": ["case_id", "analyses", "all_present", "sample_sizes"],
    "required_files": ["report.md", "members.csv", "reproduce.py"]
  }
}
```

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/fit_protocol.py"
```

Use `protocol` or `analysis_plan.analyses`. One list can contain all of the following designs.

| Method | Fields and interpretation |
|---|---|
| `describe` | `value` gives a mean, median, sample SD and a t interval when available. |
| `student_t`, `welch_t`, `mann_whitney` | Set `by` and `value`. Declare `levels` to fix the left and right arms. |
| `anova`, `welch_anova`, `kruskal` | Set `by` and `value`. Review group counts and Holm-adjusted contrasts. |
| `auto` | Set `by` and `value`. Shapiro and median-centered Levene checks direct the omnibus choice. |
| `paired_t`, `wilcoxon` | Set `subject`, `by`, `levels` and `value`. Changes run from the first visit to the second. |
| `pearson`, `spearman` | Provide `x`, `y` and an optional Holm `family`. Rank-correlation intervals are approximate. |
| `chi_square` | Set `by` and `value`. Read the full table, expected counts and Cramér's V. |
| `fisher` | Set `by`, `value`, `exposed` and `event` for a directed 2 × 2 comparison. |
| `ols` | Provide `value` and numeric `terms`. Inspect HC3 intervals, Cook's D, the influence refit and RESET-2. |

The `auto` method selects a test for specified groups. An exploratory search requires explicit `"protocol": "auto"`
or `"auto_explore": true`. It uses input order and support, records its choice and labels the analysis exploratory.
For SQLite, specify `sheet` and a single ordered `sql` query. SELECT, WITH and approved metadata PRAGMAs are available.
Use `derive` for named arithmetic. Address unusual headings with `col("COD (mg/L)")`. Invalid operands leave a gap.
For discharge in m³/s and concentration in mg/L, the product is g/s. Document any conversion before interpreting loads.
Verify `member_keys` and `exclusions` for each analysis. Paired `n` counts complete subjects, each with two row keys.

## Stage 3. Review the report

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/write_findings.py"
```

Check the contrast direction, units, denominators, uncertainty intervals and duplicate sensitivity in `report.md`.
A correlation between discharge and a load index shares a factor by construction. Explain that dependence.
Use `/app/work/field_routes.json` before this stage for exact aliases such as `{"tested_n":"studies.0.n"}`.

## Stage 4. Recount the source and publish

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/recount_source.py"
```

The recount reads source rows again and checks membership, estimates, intervals, probabilities and report text.
Inspect `result.json` for `status`, `all_present`, `contract_coverage` and `needs_agent_mapping`.
Resolve open fields with actual computed JSON in `/app/work/contract_values.json` and repeat the final command below.
That file can extend the receipt. The measured results, identity, audit and verification fields are protected.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/recount_source.py" --finalize-values /app/work/contract_values.json
```

Default evidence includes `raw_snapshot.csv`, `cleaned.csv`, `row_quality.csv`, `descriptives.csv` and `posthoc.csv`.
Read `assumptions.json`, `analysis_evidence.json`, `figures/*.svg`, membership and exclusion tables alongside the report.
`reproduce.py` embeds the code and selected work plans. Supply the identical input snapshot to its `--sandbox` option.
An explicit `allowed_files` limits publication. Include every required file in the list, including `result.json`.

## Repair guide

| Observation | Action |
|---|---|
| Intake identifies an open WAL | Supply a consistent standalone database snapshot and repeat intake. |
| A visit occurs twice for one station | Confirm the sampling unit and aggregation rule against the field log. |
| A sparse table lacks a p-value | Report the counts and descriptive association. Check eligibility for a prespecified exact test. |
| A source or watched plan changed | Rebuild the affected stage and its descendants from the verified source. |
| A required extension is unresolved | Check the spelling, type and nesting against the contract, then repeat finalization. |

Intermediate receipts show `partial`. Advance on a passing gate. A successful receipt has `status: "completed"` and a passing fourth gate. Review soft advisories in `warnings`.
See [method boundaries](handbook/methods.md) and [delivery rules](handbook/delivery.md) for details.
