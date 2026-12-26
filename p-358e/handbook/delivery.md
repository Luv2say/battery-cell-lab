# Recount, contract mapping and recovery

Intermediate stages write `partial` to `result.json`. Advance when the current gate has `passed: true`. A failed gate records the reason for recovery. Verified publication sets `status` to `completed`.

## Where the evidence comes from

1. `scan_columns.py` records each file's content digest and source table names. A plain CSV row key is the one-based data record after its header. For a query the key follows result order. Use an explicit stable ordering and include a station identifier when available.
2. `fit_protocol.py` pins any working plan, resolves named columns, filters each design separately and records exclusions. A domain error in a derived value affects analyses that need that expression. A malformed expression invalidates its plan.
3. `write_findings.py` pins the working alias map and the rendered report. Restricted publication can keep this report in the work directory for review.
4. `recount_source.py` rereads original rows, checks the membership partition, reconstructs sensitivity fits and compares the report bytes. It stages the evidence in a private work folder while validating the output contract.

The recount independently reconstructs group moments, variance and rank statistics, exact 2 × 2 probabilities, OLS diagnostics, correlation intervals and other statistical checks. Extended designs also rerun the same numerical library for selected probability calculations. The raw input provides an independent data source for the recount. A fingerprint verifies continuity of the local record and offers no external signature of authenticity.

## Mapping a result

Use `output_contract.required` or `required_fields` for required top-level names. A nested `result_json` can declare `properties` and JSON types. For a single analysis, `n_valid`, `method`, `p_value` and `confidence_interval` can map to its verified result. A multi-analysis receipt offers `sample_sizes` and `analyses`. Use an explicit path for a selected study when several results share a name.

For example, save the following mapping to `/app/work/field_routes.json` before rendering the report.

```json
{
  "n_gauges": "studies.0.n",
  "first_interval": "studies.0.evidence.ci",
  "report_matches": "recalculation.report_identical"
}
```

A path containing a literal period in a key can use an array, such as `["sheets","river.csv","count"]`. The recount validates declared data types. An absent path, a null, a blank string or a value of the wrong type leaves the field in `needs_agent_mapping`. Numeric zero and boolean false remain valid for the matching types.

The `value` and `const` descriptors both fix a literal. For a combined declaration they must agree, including inside nested objects and arrays. A boolean cannot stand in for a numerical zero or one. Calculated aliases such as `sample_sizes` retain their measured values. Give an external metric its own field name.

A custom computation can supply a new result. For example, a contract may require the measured discharge range as an ordered pair. Calculate that range on the defined member sample and put the JSON object with the contract's exact key in `/app/work/contract_values.json`.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/recount_source.py" --finalize-values /app/work/contract_values.json
```

The values file extends the receipt and travels with the standalone replay. Keep the calculation and units available to the reviewer. External additions are type-checked. The core pipeline does not independently derive an arbitrary new scientific quantity. Attempts to replace measured fields or the gate outcome fail.

## Publication and repair

`required_files` checks existence and content against the current run. `allowed_files` constrains which artifacts are published. The SVG wildcard `figures/*.svg` is accepted for an entire series. Without a whitelist the full evidence set includes raw and normalized snapshots, quality ledgers, member and exclusion tables, descriptives, post hoc contrasts, assumptions, detailed estimates, figures, the report and replay.

If input changes, repeat intake and downstream stages against the corrected snapshot. For a revised working protocol repeat from the model stage. For an alias change repeat from report generation. A final result awaiting extra mappings accepts another finalization attempt using the same parent receipt. An altered report requires a fresh report stage.

After acceptance, compare the report with `analysis_evidence.json` and check the `published_sha256` entries. A failed publication can restore the last accepted report for the same case. Read `rollback` in the result before interpreting any restored document. A previous report cannot certify a new run.
