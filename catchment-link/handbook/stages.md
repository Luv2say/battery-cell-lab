# Sampling keys, source reconciliation and inference

## Identify a real observation

An anchor row might describe a station visit. A laboratory row might represent a bottle, a depth interval or a technical replicate. List the site, visit, depth and replicate fields needed to identify the intended observation. If measurements at different depths remain distinct, include depth in both keys. If the protocol requires one assay per bottle, document how technical replicates were combined before supplying the snapshot.

`key` lists anchor fields in order. An attachment can use `on` to identify the equivalent columns in its own header. For example, anchor `["site","visit"]` can pair with laboratory `["gauge","round"]`. Key comparison trims outer whitespace and preserves leading zeros. Treat station 007 and station 7 as distinct until the field dictionary documents their equivalence.

Each attachment has a unique alias. A laboratory column `COD` under alias `lab` becomes `lab.COD`. The same names are available in analysis plans and derived expressions. A mirror checks an active table by key. With `key: []` the comparison instead uses common-column summaries and row multiplicities. Reordering rows preserves the comparison. A repeated record contributes once per occurrence. Compare `common_rows`, source line numbers and the signed differences before interpreting a changed mean. A backup never contributes to the sample.

## Quantify join expansion before fitting

For each common key, multiply the number of matching rows in each participating table. The sum gives the unfiltered join size. Two station rows and three laboratory rows for the same key contribute six possible joined rows. Only one shared key exists. The five additional combinations would inflate a sample-size estimate.

Use `cardinality.inflated_keys` to locate the key and inspect its per-source multiplicities. Reconcile duplicate active keys before building the joined sample. Missing components, failed quality control, incompatible units and invalid readings remain in the source ledger with their original row numbers. A key present on only one side can produce an `unmatched` reason. A valid row whose corresponding assay failed quality control can receive `peer_rejected`.

Count each source row once even when it has multiple reasons. For a one-to-one join the following identity must hold.

> Accepted sample count × number of active tables + excluded source rows = total rows in the active tables.

For a one-to-many or many-to-one join, the observation side supplies the denominator. Add retained samples and rejected rows from this side to recover its original row count. Each lookup row has its own ledger entry or one or more matches. Mirrors stay outside the count. A named SQL query contributes its returned rows when used as an attachment.

## Read the sample flow

The digest lists the actual headers, inferred types, missing and distinct counts, unit hints and leading-zero warnings. Confirm whether a repeated row is a technical replicate. Without an identifier in a single table, `key: []` gives `row:1`, `row:2` and subsequent identities in source order. A row number starts at 1 after the header and identifies a record within that snapshot. Reordering a keyless file changes those identities.

`funnel` counts the observation table at intake, after the join, after source checks and, when applicable, after validating the primary reading. If row 6 lacks a lookup match and row 5 contains `-999`, the default single-endpoint path is 6 → 5 → 4. `exclusions.json` records `unmatched` and `missing_value` with the source table, original row, step and count transition. Lookup rows rejected with their peers do not reduce the denominator a second time.

| Missing policy | Treatment of an unusable primary measurement |
|---|---|
| `auto` | Use per-analysis filtering if an analysis can use other endpoints independently. Otherwise use the common primary-value cohort. |
| `per_analysis` | Keep the source columns, leave `reading` empty and log `reading_issues`. Each question checks its own columns. |
| `drop_primary_value` | Record the row in the source exclusion ledger and remove it from all analyses. |

Blank cells, NA, N/A, NULL, NONE, NaN, ND, <LOD, <LOQ, 未检出 and numeric equivalents of −999 share one missing-value rule. QC failures, incomplete keys and unit conflicts remain source exclusions. Malformed numeric cells and nonfinite measurements cannot enter estimates. An absent group is shown as `(missing)` in per-analysis coverage. A comparison requiring that group column still excludes the missing label.

When `value` is set, `linked_n = primary.n + reading_missing_n`. When every analysis declares an endpoint and no `value` is set, `primary_scope=linked_coverage`, both panel counts equal `linked_n`, means and fences are null, and no common reading is required. `strata_by_label` indexes the same summaries as `strata`.

## Derived measurements and outlier sensitivity

`derive` evaluates named operations in declaration order. Use `col("lab.COD")` for punctuation or spaces in column names. Permitted arithmetic includes addition, subtraction, multiplication, division, powers and the scalar functions `log`, `log10`, `sqrt`, `exp` and `abs`. Domain errors and unavailable operands leave derived values empty. The evaluator rejects object traversal, indexing and arbitrary calls.

Give each derived quantity the correct dimensions. A discharge in m³/s times a concentration in mg/L gives a mass rate in g/s. Converting that rate to a daily load assumes an appropriate integration period. A spot measurement alone cannot establish the entire day's load.

The primary summary weights each eligible observation equally. For each stratum, the sensitivity summary uses linearly interpolated quartiles and retains the range from Q1 − 1.5 IQR to Q3 + 1.5 IQR. Audit potential flood peaks against field notes. The ordinary inference sample still includes otherwise valid extremes.

## Which records enter each test?

A missing predictor can exclude one sample from OLS while leaving it eligible for the main concentration summary. Read `member_keys` for every test. A complete station pair contributes two row keys and one independent paired difference. For pairs, `levels` defines second minus first. Two independent groups use first minus second. Without a specified order, labels sort lexically. Review `contrast_direction` before interpreting a sign. A station missing the wet visit contributes to the available dry-season mean but has no complete paired change.

| Design | Scientific boundary |
|---|---|
| Independent groups | Welch accommodates unequal variances. Student pools variances. A rank effect alone does not establish a median shift under different distribution shapes. |
| Several groups | Use ordinary ANOVA, Welch ANOVA or Kruskal–Wallis according to the declared design. Pairwise contrasts have their own Holm adjustment. |
| Paired measurements | The paired t test concerns the mean change. Wilcoxon uses signed ranks. Repeated records for one subject and visit make the pair ambiguous. |
| Correlation | Pearson measures linear association. Spearman uses ranks. Fisher-z intervals require four or more observations and are approximate for ranks. |
| OLS | Coefficients include an intercept and HC3 uncertainty. Review the Cook's D threshold of 4/n, the influence refit and the fitted-square RESET-2 diagnostic. |
| Binary outcomes | Declare the exposure and event so risk difference has a direction. Sparse expected counts limit chi-square inference. An empty cell can preclude a finite odds ratio. |

Every analysis records `original_n`, `n`, `excluded_n`, `exclusion_reasons`, `unit`, `source_columns`, `source_fields` and `member_keys`. Long-format paired tests count excluded rows separately from complete pairs. A single zero-variance or undersized test receives `not_estimable` and a reason. A malformed design, ambiguous repeated subject visit or a completely unestimable family stops certification.

The primary method is bound to its own statistic, label and p-value. Stage 5 reconstructs the members and checks the report and SVG captions. For Spearman with 3–9 valid pairs, integer midrank scores count all labelled permutations including ties. An independent enumeration checks the absolute two-sided tail. For five perfectly monotone pairs, 2 of 120 permutations reach the observed magnitude. At 10 or more pairs the t approximation applies. Rank intervals use an approximate Fisher transformation, including when the p-value is exact.

The plan records raw and Holm-adjusted probabilities for inferential questions. Shared storms, nearby tributaries and repeat visits can create dependence across records. HC3 does not remove spatial or temporal correlation. Keep causal claims within the study design.
