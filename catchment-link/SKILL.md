---
name: catchment-link
description: Reconcile station logs, laboratory assays and backup tables by sampling key. Use this hydrology workflow to prevent duplicate joins, track exclusions, fit prespecified analyses and verify each figure and result against CSV, TSV or SQLite sources.
---

# Catchment linkage and inference

Read `/input/case.json`, the declared `task_file` (default `/input/task.md`, optional if absent), and the field dictionary. Identify what one observation represents before joining tables.
Keep inputs read-only. The defaults are `/input`, `/app/work` and `/app/output`.
Every script accepts individual `--input DIR --work DIR --output DIR` overrides or `--sandbox ROOT`.

## Inspect and build

```sh
ROOT=.
python3 -B "$ROOT/scripts/map_feeds.py" --inspect
# Review /app/work/basin.starter.json and save the edited object as /app/work/linkage.json.
python3 -B "$ROOT/scripts/map_feeds.py" --build
```

Inspection reads CSV, TSV and read-only SQLite tables, including named queries from the case.
Read `basin_digest.md` for each actual header, inferred type and unit, missing and distinct counts, leading-zero identifiers and possible repeats. Confirm ambiguous fields and sampling units before adopting `basin.starter.json`.
An empty input produces a digest and an empty proposal. Inspection preserves existing gates and results.
Review the key against the sampling protocol. A unique identifier can denote a station, a bottle or a visit.
Save just the linkage object in `linkage.json`. A work plan takes precedence over `case.json`’s inline `linkage`.
After editing the plan, repeat `--build` in the same directories. It refreshes all five gates and checks the result.

## Build a linkage plan

Use the exact relative filename or `database::table` shown in the digest. For example, if the log and assay share two keys,

```json
{
  "anchor": "visits.tsv", "key": ["reach_id", "collected_at"],
  "attach": [{"sheet": "assays.sqlite::nitrate", "alias": "lab"}],
  "value": "lab.concentration", "group": "zone",
  "analyses": [{"kind": "group_compare", "method": "welch_t", "by": "zone"}]
}
```

- For one table, omit `attach`; single-table datasets work with unique keys, repeated keys, or no `key` at all. Omit `group` for a pooled estimate and `analyses` for the standard sensitivity report.
- Join `cardinality` supports `"1:1"`, `"1:m"`, `"m:1"`, or `"auto"` (default: auto-detected from key uniqueness and recorded transparently in `cardinality` and `report.md`). Many-to-many (`m:m`) joins are strictly rejected to prevent Cartesian denominator inflation.
- `sheet`, `file`, `data` or `source` can identify the anchor. `metric`, `y`, or `outcome` selects the value. Top-level `value` is optional when `analyses` supplies endpoint columns (`x`/`y`/`before`/`after`/`value`/`outcome`) or when `mode: "exploratory"` is set. `series`, `hue` and `color` select a group.
- For differently named keys, give the attachment an `on` list in anchor-key order. Prefix attached columns with the alias and a period.
- The unique observed unit is inferred from a unit column. For mixed units specify the target `unit` and review `unit_mismatch` exclusions.
- `mirrors` compare backups without adding samples. Set `required` on each binding. Without a key, compare column summaries and a multiset of rows that preserves repeated observations.
- Use `derive` for named arithmetic and `col("lab.concentration")` for punctuated names. Document conversions and resulting units.
- Register read-only SELECT or WITH queries in the case’s `sql` array, with `source`, `name` and `sql`. Use a consistent database snapshot.

## Transfer the plan to a research table

For a table with headers `id,x,y` and an independent SQLite reference, the following linkage object asks three separate questions. Replace these fields and table names with those in the digest.

```json
{
  "anchor": "study.csv", "key": ["id"], "value": "y",
  "missing_policy": "auto",
  "analyses": [
    {"id": "outcome", "type": "describe", "metric": "y"},
    {"id": "predictor", "type": "describe", "value": "x"},
    {"id": "rank-test", "type": "Spearman", "x_col": "x", "y_col": "y"}
  ],
  "reconcile_checks": [
    {"source": "review.db", "sql": "SELECT AVG(y) AS m FROM t",
     "column": "m", "target": "analyses.outcome.mean", "required": true}
  ]
}
```

Remove the check when the study has no independent reference. A missing `y` leaves `x` eligible. `auto` selects `per_analysis` when another analysis can use the row independently. `drop_primary_value` requires the primary measurement across the cohort. Keys, QC failures and unit conflicts still govern the source sample. When every question declares its endpoints, `value` may be omitted. The top-level panels then report coverage.

Use `key: []` for independent observations in a single table with no identifier. Row numbers preserve exact repeats. Verify their meaning against the protocol.

## Optional analyses

| Kind | Method and required fields |
|---|---|
| `describe` | Summarize `value` with its observed count. |
| `group_compare` | Set `by` and `value` for `welch_t`, `student_t`, `mann_whitney`, `anova`, `welch_anova` or `kruskal`. |
| `paired_compare` | For `paired_t` or `wilcoxon` specify either long format (`subject`, `by`, two ordered `levels`, `value`) or wide format (`before`, `after`, optional `subject`). |
| `correlation` | `pearson` or `spearman` uses `x` and `y`. |
| `ols` | Set `value` (or `outcome`) and numeric `terms`. Review HC3, Cook's D, the influence refit and RESET-2. |
| `categorical` | For `fisher` or `chi_square` specify `by`, `value`, `exposed` and `event`. |
| `exploratory` | Set `mode: "exploratory"` or `kind: "exploratory"` for hypothesis-generating per-column numeric summaries and pairwise Pearson screens. |

Analysis names are case-insensitive. Write the specific method in `kind` or `type`, or give a design and compatible `method`. Use `x_col`/`x`, `y_col`/`y`, `group_col`/`group`/`by` and `outcome`/`metric`/`value`. Independent two-group contrasts use first minus second. Specify `levels` for a planned order. Otherwise labels sort lexically. Paired changes use second minus first.

Spearman uses the exact two-sided permutation distribution for 3–9 complete, nonconstant pairs, including ties. From 10 pairs it uses the asymptotic t test. Inspect `primary_statistic_label`, `primary_p_value` and `p_method` alongside the figure caption. A non-estimable question has its own reason. If all requested questions fail, the stage stops.

Compare `members.json` and `statistics.json` with each `inference-N.svg`. Paired n counts subjects. Each complete pair contributes two plotted visits. Changes run from the first level to the second.
The primary summary includes valid extremes. Group-specific Tukey fences define the separate sensitivity summary.

## Review the delivery

Check `status`, `all_present`, `metrics_reconciled` and `contract_valid` together in `result.json`. A required mirror or SQL failure produces `partial` and exit 2 at stage 5, keeping verified evidence for review. See `uncertainty` for the affected conclusion and next check. Optional discrepancies and SVG fallback appear in `warnings`.
Review `warnings`, `artifact_checks`, `cardinality` and `verification.replay`. Intermediate receipts remain partial during a build.
The report, cleaned data, exclusions, figures and `statistics.json` are checked against the original observations.
Many-to-many (`m:m`) duplicate joins are blocked automatically, and explicit `cardinality: "1:1"` rejects duplicates on either side. Leading zeros in identifiers matter.

The case’s `output_contract` accepts JSON Schema `required` and `properties`, per-field descriptors, or flat filenames and types.
`report`, `report_md` and `summary_md` select the report. `metrics`, `metrics_json`, `stats`, `stats_json`, `summary_json`, `estimates` and string-valued `results` select statistics and materialize under the exact contract filename (such as `metrics.json`, `summary.json`, or `stats.json`).
`plot`, `figure_png` and `figure_svg` select a comparison figure. The portable renderer provides SVG when Matplotlib is unavailable.
For example, `{"figure_png":{"type":"file","required":true,"value":"comparison-final.png"}}` publishes that name.
Use `required_fields` for values, `required_files` for artifacts and `allowed_files` to restrict publication.
Keep required files on the allowlist. For example, `["findings.md", "processed_data.csv", "figures/comparison.svg"]` binds an exact report, cleaned table and comparison chart. Review each digest in the receipt.

If the contract requires additional computed fields, save a JSON object in `/app/work/contract_values.json`.
Append `--finalize-values /app/work/contract_values.json` to `--build`, or repeat only the final check after a verified analysis.

```sh
python3 -B "$ROOT/scripts/compare_tails.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Values cannot replace measured results or verification evidence. Use `field_routes.json` for extra mappings into measured data.
The local checks ran 98 tests without skips, 6 probes, the 31-sample walkthrough and 5 ablations. Run the four commands in [the offline checklist](README.md) when adapting the workflow. Review the [synthetic run](qa/gain_ablation_results.json) for individual errors and limitations.

For detailed diagnostics, see [stage rules](handbook/stages.md), [contract recovery](handbook/contracts.md) and [local checks](NOTES.md).
