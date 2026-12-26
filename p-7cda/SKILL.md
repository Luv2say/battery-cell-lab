---
name: catchment-link
description: Reconcile station logs, laboratory assays and backup tables by sampling key. Use this hydrology workflow to prevent duplicate joins, track exclusions, fit prespecified analyses and verify each figure and result against CSV, TSV or SQLite sources.
---

# Catchment linkage and inference

Read `/input/task.md`, `case.json` and the field dictionary. Identify what one observation represents before joining tables.
Keep inputs read-only. The defaults are `/input`, `/app/work` and `/app/output`.
Every script accepts individual `--input DIR --work DIR --output DIR` overrides or `--sandbox ROOT`.

## Inspect and build

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/map_feeds.py" --inspect
# Review /app/work/basin.starter.json and save the edited object as /app/work/linkage.json.
python3 -B "$ROOT/scripts/map_feeds.py" --build
```

Inspection reads CSV, TSV and read-only SQLite tables, including named queries from the case.
Find column names, counts and sources in `basin_digest.md`. The starter proposes a measurement, sample key and any clear units.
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

- For one table, omit `attach`. Omit `group` for a pooled estimate and `analyses` for the standard sensitivity report.
- `sheet`, `file`, `data` or `source` can identify the anchor. `metric` or `y` selects the value. `series`, `hue` and `color` select a group.
- For differently named keys, give the attachment an `on` list in anchor-key order. Prefix attached columns with the alias and a period.
- The unique observed unit is inferred from a unit column. For mixed units specify the target `unit` and review `unit_mismatch` exclusions.
- Optional `mirrors` compare backup tables to originals by key without adding samples. Check `reconciliation` for differences.
- Use `derive` for named arithmetic and `col("lab.concentration")` for punctuated names. Document conversions and resulting units.
- Register read-only SELECT or WITH queries in the case’s `sql` array, with `source`, `name` and `sql`. Use a consistent database snapshot.

## Optional analyses

| Kind | Method and required fields |
|---|---|
| `describe` | Summarize `value` with its observed count. |
| `group_compare` | Set `by` and `value` for `welch_t`, `student_t`, `mann_whitney`, `anova`, `welch_anova` or `kruskal`. |
| `paired_compare` | For `paired_t` or `wilcoxon` specify `subject`, `by`, two ordered `levels` and `value`. |
| `correlation` | `pearson` or `spearman` uses `x` and `y`. |
| `ols` | Set `value` and numeric `terms`. Review HC3, Cook's D, the influence refit and RESET-2. |
| `categorical` | For `fisher` or `chi_square` specify `by`, `value`, `exposed` and `event`. |

Compare `members.json` and `statistics.json` with each `inference-N.svg`. Paired n counts subjects. Each complete pair contributes two plotted visits. Changes run from the first level to the second.
The primary summary includes valid extremes. Group-specific Tukey fences define the separate sensitivity summary.

## Review the delivery

The final `/app/output/result.json` should show `status: "completed"` and `all_present: true`.
Review `warnings`, `artifact_checks`, `cardinality` and `verification.replay`. Intermediate receipts remain partial during a build.
The report, cleaned data, exclusions, figures and `statistics.json` are checked against the original observations.
Repeated sample keys block a one-to-one join. Review the key before combining rows. Leading zeros in identifiers matter.

The case’s `output_contract` accepts JSON Schema `required` and `properties`, per-field descriptors, or flat filenames and types.
`report`, `report_md` and `summary_md` select the report. `stats_json`, `estimates` and string-valued `results` select statistics.
`plot`, `figure_png` and `figure_svg` select a comparison figure. The portable renderer provides SVG when Matplotlib is unavailable.
For example, `{"figure_png":{"type":"file","required":true,"value":"comparison-final.png"}}` publishes that name.
Use `required_fields` for values, `required_files` for artifacts and `allowed_files` to restrict publication.
Keep required files on the allowlist. Review each file’s digest in the receipt.

If the contract requires additional computed fields, save a JSON object in `/app/work/contract_values.json`.
Append `--finalize-values /app/work/contract_values.json` to `--build`, or repeat only the final check after a verified analysis.

```sh
python3 -B "$ROOT/scripts/compare_tails.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Values cannot replace measured results or verification evidence. Use `field_routes.json` for extra mappings into measured data.
For detailed diagnostics, see [stage rules](handbook/stages.md), [contract recovery](handbook/contracts.md) and [local checks](NOTES.md).
