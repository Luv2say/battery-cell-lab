---
name: catchment-link
description: Reconcile station logs, laboratory assays and backup tables by sampling key. Use this hydrology workflow to prevent duplicate joins, track exclusions, fit prespecified analyses and verify each figure and result against CSV, TSV or SQLite sources.
---

# Catchment linkage and inference

Define the sampling unit before joining sources. A station visit, a bottle and a laboratory replicate can have different keys.
Read `/input/task.md`, `/input/case.json`, the field dictionary and any `environment/resources.yaml`.
Keep the source tree read-only. Working plans and gates belong in `/app/work`. Deliverables belong in `/app/output`.
Append `--sandbox ROOT` or override individual directories with `--input DIR --work DIR --output DIR`.
Within 64 rounds / 900 seconds, allocate 12 rounds to keys and mirrors and reserve 15 for recount, figures and publication.

## Inspect, review the linkage and build
```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/map_feeds.py" --inspect
# Check the join keys and save /app/work/linkage.json.
python3 -B "$ROOT/scripts/map_feeds.py" --build
```

Inspection writes `basin_digest.md` and `basin.starter.json` to the work directory. Review the proposed keys against field records.
For staged work, omit `--build` to run intake alone. Read `gate-1.json` even when intake exits 0.
Read `passed` in the gate before advancing. Check each table's column names, row count and read mode in `payload.sheets`.
CSV and TSV sources use relative paths. SQLite tables and named queries use `database::name`.
Declare a single read-only SELECT or WITH per query in the manifest. Supply a consistent database without open journals.

## Stage 2. Define roles and check key counts

The walkthrough links a station log to valid laboratory assays by station and visit, then checks a reverse-order backup.
The work plan takes priority over inline settings. Edits trigger fresh calculations before the next stage.

```json
{
  "case_id": "basin-016",
  "sql": [{"source": "river.db", "name": "checked",
           "sql": "SELECT site, visit, COD FROM lab WHERE valid=1"}],
  "linkage": {
    "anchor": "stations.csv", "key": ["site", "visit"],
    "attach": [{"sheet": "river.db::checked", "alias": "lab"}],
    "mirrors": ["backup.tsv"],
    "value": "lab.COD", "group": "zone", "unit": "mg/L",
    "derive": {"load": "flow * col(\"lab.COD\")"},
    "analyses": [
      {"id": "zones", "kind": "group_compare", "method": "welch_t", "by": "zone", "value": "load"},
      {"id": "visits", "kind": "paired_compare", "method": "paired_t",
       "subject": "site", "by": "visit", "levels": ["dry", "wet"], "value": "lab.COD"},
      {"id": "flow", "kind": "correlation", "method": "spearman", "x": "flow", "y": "load"}
    ]
  },
  "output_contract": {"required": ["n", "results", "all_present"]}
}
```
```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/trace_keys.py"
```

Use `on` in an attachment to name differently labeled keys in anchor order. Keep leading zeros in station identifiers.
Review `profiles`, `reconciliation` and `cardinality`. A key repeated twice and three times would yield six joined rows.
A mirror checks the authoritative source and contributes no new observations. Record any differences for the reviewer.

## Stage 3. Join eligible samples
```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/weave_samples.py"
```

Review `cleaned.csv` and the source-row `exclusions.json`. Check matching keys, quality flags, units and missing groups.
For each accepted key, one source row must exist in every active table. Count each excluded source row once.
Use `raw.` and `derived.` columns to trace concentrations and discharge. Give derived loads their own units.

## Stage 4. Fit each question on its own members
```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/compare_tails.py" --stage 4
```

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

## Stage 5. Verify and deliver
```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/compare_tails.py" --stage 5
```

Inspect `verification.replay` for source reconciliation, exact joins, estimates, interval half-widths, plot membership and report checks.
Default outputs include tables, members, exclusions, statistics, figures, `report.md`, `reproduce.py` and `result.json`.
Only an explicit `allowed_files` restricts publication. A required PNG needs Matplotlib. Optional rendering limits go to `warnings`.
Use `field_routes.json` for aliases. Compute outstanding `needs_agent_mapping` values and repeat stage 5 with `--finalize-values /app/work/contract_values.json`.
Confirm a passing fifth gate, `status: "completed"` and `all_present: true`. Intermediate receipts show `partial`. Advance only on a passing gate.

| Observation | Repair |
|---|---|
| Repeated sample key | Check depth, visit and bottle number against the sampling protocol. |
| Too few complete pairs | Check unmatched visits and each question's exclusion reasons. |
| Changed inputs or report | Rebuild from the affected stage and compare the new receipt with its source. |

See [stage rules](handbook/stages.md), [contract recovery](handbook/contracts.md) and [local checks](NOTES.md).
