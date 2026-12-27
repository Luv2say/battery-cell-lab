# Verification, contract mapping and recovery

## Run the four stages

A sandbox root contains `input`, `app/work` and `app/output`. Replace `ROOT` with the root path. Alternatively pass `--input`, `--work` and `--output` individually. Use disjoint real directories and keep input immutable during a build.

```sh
python -B scripts/scan_columns.py --sandbox ROOT --inspect
# Review app/work/tributary_digest.md and save the edited starter as app/work/protocol.json.
python -B scripts/scan_columns.py --sandbox ROOT --build
```

Inspection reports source counts, a recommended table, dimensions and proposed roles. It leaves existing gates and accepted results intact. A missing or incomplete manifest can still be inspected. A build requires `case.json` with a case ID. A working plan takes precedence over inline `protocol` or `analysis_plan`. Review the [exploration rules](methods.md) before running a build without a plan.

| Gate | Entry point | What to check |
|---|---|---|
| 1 | `scan_columns.py` | Source fingerprints, table profiles, roles and four quality ledgers |
| 2 | `fit_protocol.py` | Plan version, filtering, units, membership, exclusions and estimability by question |
| 3 | `write_findings.py` | Pinned field routes, summary and detailed Markdown findings |
| 4 | `recount_source.py` | Recomputed samples, statistics, sensitivity, report bytes and delivered files |

`--build` runs the same stages in order. Direct stage calls use the same directories. Intermediate receipts are partial. Advance only after the preceding `gate-N.json` passes. A changed source requires a fresh build. After editing the protocol, rebuild from intake. After changing field routes, repeat stages 3 and 4. A standalone stage 2 requires a plan or explicit exploration.

A valid multi-question design can contain unavailable questions. Review each `reason` and the available counts, even in a completed delivery. Structural errors, unsafe paths or a wholly unestimable set prevent completion. Verification rereads the raw snapshot, checks inclusion and exclusion and compares regenerated report bytes. Core numerical checks use independent formulas. Extended calculations may also reuse the numerical library. Local hashes verify continuity with a recorded delivery.

## Attach context and select the primary result

Use `title` to override the default report heading. Supply `study_context` and `conclusions` as text or lists of paragraphs. Add `question_text` and `narrative` to individual questions. These statements become part of the verified report. Review their meaning against the estimates before publication.

```json
{
  "title": "Strength after curing",
  "study_context": "Specimens were assigned to two curing schedules.",
  "primary_study": "contrast",
  "analyses": [
    {"id": "summary", "method": "describe", "value": "strength"},
    {"id": "contrast", "method": "welch_t", "by": "arm", "levels": ["A", "B"],
     "value": "strength", "unit": "MPa", "question_text": "How large is the A minus B contrast?"}
  ],
  "file_bindings": {"detail.csv": "descriptives.csv", "methods.md": "report.md"}
}
```

Select by ID or one-based position using `primary_study` or `primary_question`. A single question can instead set `"primary":true`. The default is the first estimable question. The primary choice controls single-result aliases and figure roles without reordering studies. Each full study has `chart_type` and `chart_rationale`. Review the SVG for each question and request PNG or PDF when needed.

## Map values and files

Use `output_contract.required` or `required_fields` for top-level names. A nested `result_json` can declare `properties` and JSON types. The primary result can supply `n_valid`, `method`, `p_value` and `confidence_interval` where defined. Request `sample_sizes` for all questions. Detailed method aliases such as `linear_results` and `correlation_results` are included on request.

A field route selects an exact result path. Save the mapping in `app/work/field_routes.json` before rendering. Include the destination names in the output contract. Study indices in paths start at zero.

```json
{
  "first_n": "studies.0.n",
  "contrast_interval": "studies.1.evidence.ci",
  "source_rows": ["sheets", "specimens.csv", "count"],
  "report_matches": "recalculation.report_identical"
}
```

Array paths preserve periods inside a key. An absent path, null, blank string or wrong type leaves the field in `needs_agent_mapping`. Numeric zero and boolean false remain valid for their own types. The `const` and `value` descriptors fix literal content and must agree if combined. Custom fields cannot replace identity, measured results or verification evidence.

Use `required_files` for mandatory products and `allowed_files` to limit publication. Keep every required file on the allowlist. The wildcard `figures/*.svg` permits the whole study series. In the plan, `file_bindings` maps a destination filename to a generated product. Keep extensions compatible. Use simple safe filenames without parent paths or links.

| Required name or pattern | Source product |
|---|---|
| Report, analysis or summary Markdown | `report.md` |
| `quality_report.json`, `evidence.json` | `analysis_evidence.json` |
| `assumptions*.json` | `assumptions.json` |
| CSV names containing raw, clean or quality | `raw_snapshot.csv`, `cleaned.csv` or `row_quality.csv` |
| CSV names containing desc or posthoc | `descriptives.csv` or `posthoc.csv` |
| Python scripts | `reproduce.py` |
| SVG, PNG or PDF figures | Primary study in the requested format |

The unrestricted bundle includes `members.csv`, exclusions, four audit ledgers and the full `analyses.json` and `analysis_evidence.json` study records. For questions above 100 observations, `result.json` replaces long row vectors with counts and summaries. Use the full records to trace individual observations. If an allowlist restricts evidence, include the full files needed by the reviewer.

## Recover a partial delivery

Read the terminal summary, `missing_files`, `needs_agent_mapping`, `uncertainty` and the failed gate. Correct the specific issue before retrying.

1. For an unrecognized required file on a first delivery, the available standard products remain published with a partial receipt. Supply a nonempty file such as `custom_memo.txt` under the declared name in `app/output`. Repeat the final recount.
2. For a missing computed value, calculate it on the declared sample, document the calculation and save a JSON object with the exact keys under `app/work/contract_values.json`. Pass the values file during finalization. The values are checked against the declared types and included in replay.
3. For a changed source, plan, verified file or report, review the cause and regenerate the affected stages. Preserve prior accepted evidence. A failed publication can restore the last accepted report for that case. A restored document belongs to the previous run. Check `rollback`.

```sh
python -B scripts/recount_source.py --sandbox ROOT --stage 5
python -B scripts/recount_source.py --sandbox ROOT --stage 5 --finalize-values ROOT/app/work/contract_values.json
```

Stage 5 repeats gate 4. Use the first command for file-only recovery and the second when additional values are needed. A successful receipt has `status` equal to `completed`, `all_present` true and no unresolved files or values. Check `published_sha256`, including accepted custom files. A subsequent change invalidates the final recount.

For replay, copy the identical input snapshot to a fresh sandbox and run `python -B ROOT/app/output/reproduce.py --sandbox REPLAY_ROOT`. Review any external material separately. The replay checks the input fingerprints before executing the pinned analysis.
