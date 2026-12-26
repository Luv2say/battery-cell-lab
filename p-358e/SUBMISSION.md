# Tributary inference

## 1. Task boundary

A monitoring team may ask how chemical oxygen demand differs among reaches, whether a storm changed conditions at the same gauges or how strongly discharge covaries with concentration. These questions use different denominators. This package identifies the observations behind each answer and carries them through a four-stage analysis, a readable report and a raw-source recount.

The input is a read-only snapshot of a hydrology task, a manifest and one or more CSV, TSV or SQLite tables. The sampling unit, event direction and design come from the task and study plan. A field dictionary can override candidate column roles. Identifiers, repeated integer group codes and numeric measurements receive distinct treatment. An exploratory screen requires explicit authorization and records its rule and choice in the result.

The package covers independent samples, complete pairs, correlations, contingency tables and numeric-predictor OLS. Spatial dependence, repeated trajectories, censoring models and mixed effects require separate designs. A laboratory non-detect does not establish a zero concentration. A station difference alone cannot establish a causal effect of land use.

## 2. Stages, evidence and limitations

Intake fingerprints the input tree and writes a digest, a starter plan and four quality ledgers. A duplicated heading or incomplete manifest produces a readable diagnosis with a failed gate. Tukey fences and modified Z scores identify readings for review. Exact duplicates remain in the primary sample and a first-occurrence refit measures their influence.

The fitting stage reads one plan with multiple questions. It can use scoped arithmetic and ordered SQLite queries under a read-only authorizer. It records complete-case membership, exclusions, contrasts and method-specific uncertainty. Independent and paired tests preserve their declared directions. A missing visit affects the paired estimate differently from a marginal visit mean. Pearson and Spearman results carry family-level Holm adjustments. Cramér's V accompanies the full contingency table, and sparse expected counts withhold the asymptotic probability.

The report presents results and interpretation limits in Markdown. Verification rereads original records, checks sample coverage, reconstructs group moments and statistical tests, and compares the report to the audited evidence. OLS checks include HC3 intervals, Cook's distances, an influence refit and a fitted-square RESET test where supported. The recount uses independent formulas for core statistics and repeats selected numerical-library calculations for extended designs. Rank-correlation Fisher-z intervals are approximate.

The default delivery includes five research CSVs for raw and cleaned rows, quality flags, descriptive statistics and post hoc contrasts. Membership and exclusion tables accompany assumptions, analysis evidence, editable SVG figures, the report, a JSON receipt and a standalone replay script. An explicit file whitelist narrows delivery. Missing contract fields remain in `needs_agent_mapping`. Additional computed JSON supplied through `--finalize-values` is checked against declared types, and cannot replace source identity or measured results. A reviewer remains responsible for the scientific meaning of custom extensions.

## 3. Offline synthetic tests and fault injections

The local run passed **62 unit tests**, the standalone walkthrough and **six offline synthetic probes**. No unit tests were skipped. These reproducible checks on generated monitoring records carry no official hidden-case score.

| Synthetic exercise | Observed result |
|---|---|
| Combined 60-row monitoring plan | Thirteen inferential methods plus descriptive and automatic group entries ran together. The 15 studies produced 15 editable figures. |
| Three catchment zones and an exceedance flag | The 3 × 2 table reproduced V = √(6.4/60) and p = exp(−3.2). |
| High COD observation | The row appeared in both Tukey and modified-Z columns. The valid observation remained available to the primary analysis. |
| Integer turbidity and matching station codes | The declared measurement received both tail flags. Identical integers in the identifier column remained unflagged. |
| Missing visit and shifted marginal means | Three complete pairs gave a mean change of 5/3. The unmatched row was excluded from that estimate. |
| Duplicate estuary sample | All three walkthrough fits used nine observations. Their sensitivity refits used eight. The second sandbox reproduced the study records. |
| Edited confidence bound and Holm probability | Recomputing a payload digest did not conceal inconsistent results from raw verification. |
| Read-only SQLite and arithmetic | Schema inspection worked. Mutating statements, unsafe formulas and unmerged journals failed validation. |
| Missing extension and typed recovery | Incomplete and mistyped objects stayed unresolved. Valid values survived repeated finalization and standalone replay. |
| Contract integrity | A forged sample size and a boolean substituted for a numerical literal failed validation. A valid extra catchment summary was accepted. |

The probe script separately injects duplicate headers, a changed discharge row, attribute access in a formula, a failed parent gate, an unsupported report sentence and a missing flow range. The final probe computes the range from observations and verifies two successful finalizations. All temporary observations and figures are removed after each run.

```sh
python3 -B qa/stage_probes.py
python3 -B walkthrough/verify_demo.py
python3 -B -m unittest discover -s tests -v
```
