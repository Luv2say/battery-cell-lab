# Catchment link

## 1. Task boundary

A catchment survey may distribute its evidence across a field register, a laboratory database and one or more exported backups. This package reconciles those sources and answers prespecified questions about the resulting monitoring sample. An accepted observation has a complete sampling key and one eligible record in each participating table. A backup supports comparison without increasing the denominator.

Typical questions include seasonal changes at the same station, concentration differences between reaches, association with discharge and the risk of an exceedance. The input must identify the intended sampling unit, authoritative tables, units, quality flags and study design. The package preserves station identifiers such as 007, exposes ambiguous joins and records the original rows behind quality exclusions.

The methods assume the stated sampling unit is suitable for inference. A duplicate visit may represent depth, a field replicate or a repeated laboratory measurement. The study protocol determines which interpretation applies. These routines do not resolve undocumented replicate rules, estimate spatial dependence or establish a causal effect of discharge.

## 2. Five stages, verification and limitations

Intake inventories CSV, TSV and immutable SQLite sources. A read-only inspection writes a digest and an editable starter. The first numbered stage also registers named queries under a restricted SQLite authorizer and rejects inconsistent database snapshots. The next stage profiles missing keys and duplicate patterns, compares each mirror with its authoritative source and predicts join expansion by multiplying matching key counts.

The third stage joins eligible records and writes a source-row exclusion ledger. Missing keys, mismatched units, failed quality flags and rejected peers retain distinct explanations. Source counts reconcile with the number of accepted observations and excluded source rows. Derived quantities use checked arithmetic on an analysis copy, with a separate column for each derived variable.

The fourth stage calculates primary and within-stratum sensitivity summaries. It fits each question on the subset that supplies its required fields. Complete subjects determine paired sample size. Per-question SVGs use the included member keys and measured values. The report distinguishes available visit means from within-station changes. The numerical methods include independent group comparisons, paired tests, rank and linear correlations, binary outcomes and OLS with HC3 uncertainty, Cook's distances and RESET-2 where estimable.

The final stage reconstructs the join from source, verifies membership and exclusions, recomputes estimates and checks interval widths, figure coordinates and report bytes. The default output includes the cleaned table, exclusion ledger, statistics, member list, figures, report, receipt and a standalone replay script. Matplotlib adds a print-resolution comparison PNG. An explicit required-file contract determines whether its absence blocks delivery.

Open result fields remain visible in `needs_agent_mapping`. A working alias map can project a verified measurement under the requested name. The final stage also accepts computed JSON through `--finalize-values`. Type and presence checks cannot establish the scientific meaning of external calculations. Keep the underlying sample selection and units available for review.

## 3. Offline synthetic tests and fault injections

The local suite contains **51 unit tests**. Its six offline synthetic probes rerun selected failure cases in temporary workspaces. These checks concern generated river surveys and carry no official hidden-case score.

| Exercise | Evidence checked |
|---|---|
| Two station records and three assay rows for one key | The profile predicted six combinations and five excess rows. The join rejected the inflated denominator. |
| Reordered station backup | Matching by full key preserved the authoritative sample. A changed backup value produced a reconciliation entry. |
| Floodplain sensitivity comparison | The primary sample had 16 readings with mean 929/16. The restricted set had 15 with mean 849/15. Station 008 in round A was flagged. |
| Dry and wet survey with a missed visit | The walkthrough kept 31 observations. Fifteen complete station pairs contributed 30 plotted source keys. |
| One missing discharge value | The descriptive load sample, group contrast, correlation and regression each used 30 observations. The binary question retained 31. |
| Recalculation without gate hashes | Inconsistent probabilities, interval widths and denominators were detected by numerical and membership checks. |
| Figure replacement | Point coordinates and member identifiers were verified against the included sample. SVG structure and PNG resolution were checked separately. |
| Standalone replay | The walkthrough compares cleaned rows, exclusions, statistics, member keys and report bytes in a second sandbox. |

The probe registry selects a changed exclusion reason with refreshed file digests, an edited mean, a rewritten cleaned value, a modified narrative, a duplicate database key and a denied upstream gate. Each injected fault must trigger its expected response. The probe runner requires six successful checks and rejects skipped cases.

```sh
python3 -B qa/stage_probes.py
python3 -B walkthrough/verify_demo.py
python3 -B -m unittest discover -s tests -v
```
