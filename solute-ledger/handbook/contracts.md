# Delivery and recovery for solute-ledger

## Receipts and aliases

Intermediate `result.json` files show `partial`. Advance on `passed: true` in the current gate. Publication requires `completed`, verified required artifacts and resolved contract fields. Each gate binds the source inventory, predecessor, plan and registered work products.

A contract can specify required result fields, nested `result_json` rules, `required_files` and a cleaned `output_filename`. Use `field_routes.json` in work to alias measured values. For example, `{"retained_samples":"counts.keep"}` counts retained measurement slots in ledger mode. For wide delivery, map retained rows to `row_balance.cleaned_rows`. The standard `n_rows` and `conflict_count` aliases use source-row units in wide mode.

For independently computed fields, preserve the calculation and supply a JSON object. An overlay cannot replace contradictory measurements, case identity or pipeline evidence.

```sh
python3 -B scripts/balance_rows.py --stage 5 --finalize-values /app/work/contract_values.json
```

## Tables and evidence

| Artifact | Interpretation |
| --- | --- |
| `ledger.csv` | One slot per source observation. `raw_reading` and `raw_unit` are repaired source text. `source_unit` and `inline_unit` document the conversion inputs. `measurement_qualifier` retains the cell status even when `qualifier` becomes `missing_key`. |
| `cleaned.csv` | Eligible records by default. In `wide_table`, original columns remain in order, value and unit columns use target units, and suffixes `_status`, `_spread`, `_unit`, `_bound`, `_bound_operator` and `_qc_flag` accompany each indicator. `dedup_flag` identifies retained conflicts. |
| `conflicts.csv` | Every contested ledger member, including priority decisions. Membership can overlap the delivered table. |
| `isolated.csv` | Isolated measurement slots. An isolated invalid cell in a delivered summary does not count as a whole excluded row. |
| `row_lineage.csv` | File, sheet or table, data row and measurement dispositions. Wide mode adds `destination`, one-based `cleaned_row` and `kept_at` for merged copies. |
| `cell_lineage.csv` and `repairs.jsonl` | Original and normalized text plus reversible edits. An empty verified repair log is valid. |
| `processing.md` and `result.json` | QC counts and rates, warnings, row totals, checks and publication hashes. |
| `reproduce.py` | Embedded scripts and approved plans. Supply a fresh sandbox with an identical input tree. |

CSV, TSV, SQLite and XLSX all use this contract. A single physical unit column must have one target in wide mode. Generated annotations cannot overwrite unrelated columns.

## Precision and denominators

The `conversions` and `dimensionless` rules belong to each measure. `decimals` or `significant_digits` controls display. With explicit precision, `allow_rounded_nonterminating` permits a repeating result to be displayed. `exact_reading`, `exact_spread` and `exact_bound` preserve canonical decimals or reduced fractions. For an interval both endpoints are retained.

| Flag | Meaning when true |
| --- | --- |
| `conversion_exact` | Every converted component has a finite decimal expansion. |
| `display_rounded` | At least one displayed number differs numerically from its exact value. |
| `recoverable_from_display` | The displayed components and invertible rule suffice to recover the source numbers. Any rounding makes this false. |

Flags are blank for cells without a converted number. At three significant digits 1.23456 displays as 1.23 with flags `True, True, False`.

`counts` partitions ledger slots. `metric_summary` counts original observations, measured readings, source zeros, missing values, sentinels, nondetects, both censor directions, range failures, conversions, unit conflicts, copies, contested members and isolated cells. Each `rates` entry divides its count by that analyte's `observations` before any exclusion. Categories overlap and an empty denominator yields null. Only `row_balance` partitions wide source rows. Its cleaned count includes retained conflicting rows.

## Recovery

Check `uncertainty` and `needs_agent_mapping` for incomplete evidence. Review advisory `warnings` separately. A `unit_conflict` includes the original string and both units. Revisit the source protocol before changing a dictionary.

An explicit `allowed_files` narrows publication. A required artifact excluded by that list remains unresolved. Check `artifact_checks` and `retained_artifacts` after a failed replacement. A changed input invalidates descendants. Rerun the earliest affected stage, then verify the current receipt and independent replay hashes.

Local offline verification passed all 88 tests (62 existing and 26 new), all 6 named fault probes and the five-gate demo with independent replay. The probes are part of the test suite.
