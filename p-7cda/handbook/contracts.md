# Delivery contracts and recovery

Intermediate stages write `partial` to `result.json`. Advance when the current gate has `passed: true`. A failed gate records the reason for recovery. Verified publication sets `status` to `completed`.

## Intake and staged evidence

Use `--inspect` on the source inventory command to write `basin_digest.md` and `basin.starter.json` under `/app/work`. Read the source list and review all fields against the study question. Run the normal inventory after inspection to establish the first gate.

A named SQL query belongs in the top level of `case.json` before intake. For example, the following declaration selects accepted lead assays.

```json
{
  "sql": [
    {"source": "water.db", "name": "checked",
     "sql": "WITH valid AS (SELECT * FROM assays WHERE valid=1) SELECT site,visit,Pb FROM valid"}
  ]
}
```

Refer to the resulting table as `water.db::checked`. Giving it alias `lab` exposes `lab.Pb`. Use unique query names and explicit row ordering when original query positions matter. A working `linkage.json` supplies the object for stage 2. Queries come from the original manifest and remain part of the intake snapshot.

| Receipt | Review |
|---|---|
| `gate-1.json` | File digests, headers, source counts, Unicode decoding and immutable database mode. |
| `gate-2.json` | Active tables, mirror reconciliation, duplicate/missing keys and join cardinality. |
| `gate-3.json` | Joined sample, traceable source rows, one source exclusion per rejected row. |
| `gate-4.json` | Primary and sensitivity summaries, method-specific samples, report and chart evidence. |
| `gate-5.json` | Raw-source reconstruction, numerical and visual checks, selected files and complete contract. |

`cleaned.csv` stores each `sample_key` as a JSON array to preserve the component boundaries. The prefixes `raw.` and `derived.` distinguish original fields from new measurements. In the analysis plan use the names without these prefixes. The delivered `exclusions.json` combines source-row exclusions with per-analysis omissions. Only the first category belongs in the source-row accounting identity.

## Resolve an open contract

The receipt uses the supplied `case_id`. The aliases `n`, `sample_size` and `n_rows` describe the shared primary sample. `results` references the list of analyses. The single-value aliases `p_value` and `estimate` point to the first analysis. A descriptive first analysis has no test probability. Use an explicit mapping for later questions.

If the third analysis is paired, the following work-area `field_routes.json` exposes its complete-pair count and change alongside the overall concentration mean. Array indices start at zero.

```json
{
  "paired_n": "analyses.2.n",
  "paired_change": "analyses.2.mean_difference",
  "main_mean": "primary.mean"
}
```

Required top-level names may be declared through `required`, `required_fields`, `fields`, `properties` or a nested `result_json`. Review `needs_agent_mapping` for unresolved entries. A missing value and a numerical zero have different meanings. Use the exact requested type, nesting and units.

Additional computed quantities can be supplied as a JSON object with `--finalize-values`. Check the requested cohort before calculating any additional metric and retain its derivation. Protected evidence and pipeline status remain under stage control. The program validates supplied values against declared constraints. The scientific origin of external additions still requires review.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/compare_tails.py" --stage 5 --finalize-values /app/work/contract_values.json
```

An explicit `allowed_files` limits the final set. Ensure every required output is included. If the contract requires a PNG, install Matplotlib and regenerate the comparison. Otherwise a vector-only comparison can satisfy the contract with a renderer warning.

## What the final verifier checks

The last stage rereads the underlying sources in a separate workspace, reconstructs the join and compares the cleaned table and source ledger. It recalculates the primary and sensitivity summaries and rebuilds each analysis. It verifies the exact sample keys, plotted values, confidence limits and interval half-widths. The report must match the regenerated text. The comparison figure must contain the correct primary and sensitivity counts, and every inference panel follows its own member list.

When an input changes, repeat intake. A revised field plan requires new key profiles and downstream work. Changes to a report or figure require regeneration from the corresponding unmodified statistical evidence. If a candidate publication fails, review `retained_artifacts` and `candidate_checks` before opening an older file. A retained report documents its own accepted run.

To replay an accepted run, create a fresh root with only the original `input` snapshot. Run the exported `reproduce.py` with that root's `--sandbox` option. The launcher verifies the entire input inventory, including the task and auxiliary materials.
