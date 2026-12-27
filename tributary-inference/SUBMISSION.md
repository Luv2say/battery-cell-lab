# Tributary inference

## Scope and scientific design

The original hydrology workflow compared water quality among reaches, measured changes at the same gauges and related concentration to discharge. These questions use different sampling units and denominators. The same design checks now apply to general scientific data, including material strength, paired specimen readings, categorical outcomes and regression with several predictors.

The package reads a task, a case manifest and CSV, TSV or SQLite tables from a read-only input snapshot. A reviewed plan records the sampling unit, direction, roles, physical units, filters, methods and primary question. The six checks in [SKILL.md](SKILL.md) cover the task contract, sources, design, quality, statistical plan and expected delivery.

A plan can supply a report title, study context, question text, interpretation and conclusions. These are author-supplied statements. The recount checks that they were rendered faithfully. The reviewer evaluates their scientific validity. A measured association alone cannot establish a causal mechanism. Clustered observations, repeated trajectories, mixed effects, spatial dependence and censoring models require designs beyond this package.

## Four stages

1. **Intake** fingerprints sources, proposes a table and roles, and records missing, duplicated, inconsistent and extreme observations. Inspection writes the digest and starter without advancing an existing gate.
2. **Fitting** applies approved SQLite queries, derived arithmetic and per-question filters. Each study retains the included source keys and exclusion reasons. Detecting mixed units blocks the affected calculation. A multi-question plan can retain estimable results alongside explicit reasons for unavailable analyses. A malformed plan or wholly unestimable set cannot complete.
3. **Reporting** summarizes direction, units, estimates, intervals, effect sizes, degrees of freedom and raw and adjusted probabilities. Method-specific details cover assumptions, pair completeness, robustness to flagged observations, regression influence and chart selection. The practical interpretation uses any declared threshold.
4. **Recount** rereads source records, checks inclusion and exclusion, recomputes statistics, verifies the exact report bytes and validates requested artifacts. Independent formulas check core quantities. Some extended tests also use the same numerical library for repeated fits. Local digests detect changes against the accepted record.

In a basic case, `--build` without a plan can initiate an exploratory screen. Setting `auto_explore` to false disables that fallback. Explicit exploration also works with `"protocol":"auto"` or `"auto_explore":true`. Candidate groups precede correlations in source-column order, with at most 24 questions. The estimable exploratory tests share one Holm family. The report labels the screen exploratory. A standalone fit still requires a plan or explicit exploration.

## Evidence and recovery

The default bundle includes raw and cleaned rows, quality ledgers, per-question membership, exclusions, descriptives, post hoc contrasts, assumptions, full analyses, diagnostic SVGs, a Markdown report, a JSON receipt and a standalone replay. Requested PNG or PDF figures follow the primary question. The receipt summarizes long vectors above 100 observations. `analyses.json` and `analysis_evidence.json` retain the full study records.

Common required filenames map automatically. `file_bindings` specifies an exact destination-to-source mapping. An allowlist limits publication. A first delivery with an unresolved custom file keeps the available standard products and identifies the missing file in a partial receipt. Supply it under the required safe name, then run `python -B scripts/recount_source.py --sandbox ROOT --stage 5`. Accepted custom files are hashed. Changes after acceptance invalidate verification.

For additional typed fields, append `--finalize-values ROOT/app/work/contract_values.json`. Values cannot override verified estimates or identity fields. A failed candidate can restore the previously accepted report for the same case. Check the receipt's `rollback` entry before using a restored document. See [delivery and recovery](handbook/delivery.md).

## Offline validation

Run these commands in the package directory with Python, NumPy, SciPy and Matplotlib installed.

```sh
python -B -m unittest discover -s tests -v
python -B qa/stage_probes.py
python -B walkthrough/verify_demo.py
```

The existing suite checks statistical reconstruction, sampling rules, receipt integrity, report recovery, field mapping and replay. The seven additional synthetic regression groups in `tests/test_q02_hardening.py` cover the following cases.

| Synthetic input | Verification target |
|---|---|
| Twelve rows with missing, invalid, repeated and extreme readings | Welch and wide paired inference, diagnostics, effect sizes and sensitivity refits |
| Long and wide observations with zero changes | Complete-pair summaries, nonzero signed ranks and undefined all-zero tests |
| Engineering materials | Domain-neutral artifacts, units, author context, threshold and exact report bytes |
| Valid, mixed-unit and constant measurements | Isolated unavailable questions and separate missing and mismatch ledgers |
| 1,030 rows, eight OLS predictors and two correlations | A receipt below 30,000 bytes, complete evidence, deterministic diagnostics and rejection of altered estimates |
| Required filenames and a custom memo | Automatic and explicit binding, partial publication, finalization and subsequent integrity |
| Multi-indicator screen, CSV filters and SQLite functions | Joint Holm correction, method aliases, original keys and primary figure selection |

Six separate probes exercise duplicate headers, source changes, unsafe formulas, an invalid parent gate, edited report text and recovery of missing contract values. The walkthrough replays a synthetic estuary survey in a fresh sandbox. All checks run locally.
