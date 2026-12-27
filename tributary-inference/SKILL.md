---
name: tributary-inference
description: Analyze scientific CSV, TSV and SQLite datasets using declared or exploratory designs. Use for group contrasts, paired changes, correlations, contingency tables, HC3 OLS, diagnostic figures, reproducible reports and raw-source verification.
---

# Tributary inference

Run from this package with Python, NumPy and SciPy. Matplotlib adds PNG and PDF output.
Defaults are `/input`, `/app/work` and `/app/output`. A sandbox root contains the same three relative paths.
Every stage accepts `--sandbox ROOT` or individual `--input DIR --work DIR --output DIR` overrides.

## Six checks before fitting

1. Read the task, `case.json`, data dictionary and output contract. Identify the case ID and required files.
2. Inspect the read-only sources. Match the table, row count, headings and stable order to the intended population.
3. Define one independent sampling unit. Identify subjects, paired visits, technical replicates and exclusions.
4. Review inferred roles, missing codes, duplicate rows, outliers, unit columns and numerical measurement scales.
5. Specify each estimand, direction, method, family, filter and any practical threshold before examining tests.
6. Confirm the primary question, report wording, file bindings, allowed outputs and any extra fields to supply.

```sh
python -B scripts/scan_columns.py --inspect --sandbox ROOT
# Review ROOT/app/work/protocol.starter.json and save the edited plan as protocol.json beside it.
python -B scripts/scan_columns.py --build --sandbox ROOT
```

Inspection writes `tributary_digest.md` and a starter without advancing gates or replacing an accepted result.
Read the recommended table and candidate roles. Set `column_roles` for identifiers, groups and measurements.
Use the exact `filename::table` for a SQLite table, or a database filename and an ordered read-only `sql` query.
Input row keys start at one after the header or follow query order. Use `derive` for named arithmetic.

## Declare a study

The work-area `protocol.json` takes precedence over inline `protocol` or `analysis_plan`.
A single question works directly. Omit `sheet` for one source, or set a default and override it by question.

```json
{
  "title": "Specimen strength", "study_context": "Independent specimens from two treatments.",
  "sheet": "samples.csv", "units": {"strength": "MPa"}, "primary_study": "contrast",
  "analyses": [
    {"id": "contrast", "method": "welch_t", "by": "arm", "levels": ["A", "B"],
     "value": "strength", "where": {"age": 28}, "practical_threshold": 2},
    {"id": "change", "method": "paired_t", "subject": "sample_id", "before": "pre", "after": "post"}
  ]
}
```

Use `title`, `study_context`, `conclusions` and per-question `question_text` or `narrative` for reviewed text.
Set `primary_study` or `primary_question` by ID or one-based position, or flag one question with `primary: true`.
The first estimable study is the default for the main figure and single-result aliases.

| Method | Required fields and interpretation |
|---|---|
| `describe` | `value`, optionally `by`. Review the median, mean, SD and mean interval. |
| `welch_t`, `student_t`, `mann_whitney` | `by`, `value`. Ordered `levels` fix the first minus second direction. |
| `anova`, `welch_anova`, `kruskal`, `auto` | `by`, `value`. Review omnibus checks and Holm contrasts. |
| `paired_t`, `wilcoxon` | Wide `subject, before, after` or long `subject, by, levels, value`. Change is later minus earlier. |
| `pearson`, `spearman` | `x`, `y` and optional Holm `family`. Rank intervals are approximate. |
| `chi_square`, `fisher` | `by`, `value`. Fisher also requires `exposed` and `event`. |
| `ols` | `value` and numeric `terms`. Review HC3 inference, residuals, Cook's D, refit and RESET-2. |

A paired `n` counts complete subjects. Zero changes remain in summaries and leave only the signed-rank calculation.
Use `where` per question. A dictionary combines equalities and membership lists. Explicit predicates also combine by AND.
Example `[{"column":"age","op":">=","value":28}]`. Operators are `==`, `!=`, `>`, `>=`, `<`, `<=`, `in` and `not_in`.
Use `units`, a question's `unit`, structured column metadata, a heading like `strength (MPa)` or `unit_column`.
The scanner checks `unit`, `units`, `<column>_unit` and reading suffixes. Undeclared units stay `unit unspecified`.
Mixed units block that question. Standardize according to the dictionary first. SI letter case matters.
Set `practical_threshold` globally or per question. Statistical significance alone cannot establish practical importance.

`method: "auto"` chooses an omnibus test for specified groups. For exploratory screening use `auto_explore: true`
or `protocol: "auto"`. A basic case with no plan also enters exploration through `--build` unless disabled.
Up to 24 tests follow column order, group comparisons first, then correlations, with a shared exploratory Holm family.
Treat them as exploratory. A standalone fit requires a plan or explicit exploration. An explicit empty plan fails.

## Verify and finalize

Check `result.json` for `completed`, `all_present` and empty `needs_agent_mapping` and `missing_files`.
Review per-study status, filters, warnings, chart rationale and sensitivity. Full row evidence lives in `analyses.json`
and `analysis_evidence.json`. Above 100 observations the receipt summarizes long vectors.
Use `required_fields`, `required_files` and `allowed_files` in the contract. Keep required products on the allowlist.
Map result aliases in `field_routes.json`. Map files in the plan, e.g. `"file_bindings":{"detail.csv":"descriptives.csv"}`.
For a partial delivery, place missing safe, nonempty custom files in the output directory and repeat the final recount.
For extra computed values, save a JSON object in the work directory and use the second command.

```sh
python -B scripts/recount_source.py --sandbox ROOT --stage 5
python -B scripts/recount_source.py --sandbox ROOT --stage 5 --finalize-values ROOT/app/work/contract_values.json
```

Stage 5 repeats gate 4. Extra values cannot replace verified results. After plan edits rerun `--build`.
See [method boundaries](handbook/methods.md) and [delivery and recovery](handbook/delivery.md).
