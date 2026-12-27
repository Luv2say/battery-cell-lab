# Study design and interpretation

## Define the sample

Choose the observational unit before fitting. Two readings on the same specimen usually form a pair. Two independent specimens may have identical measurements and must retain their separate identifiers. Resolve repeated technical measurements at a subject and visit before declaring one observation per visit. Shared experimental batches, spatial dependence and serial observations can violate the independent-sample assumptions. These routines do not fit mixed models or time-series covariance.

Review the inferred `column_roles` in the intake digest. Identifiers and group codes are exempt from numerical tail flags. Declare a repeated low-integer measurement as `measurement` when the dictionary supports it. CSV and TSV row keys count data records from one. SQLite keys follow the projected query order. Add a stable `ORDER BY` with an unambiguous tie breaker.

### Select rows and derived fields

Use `where` per question. Object entries combine by AND, with arrays denoting membership. A predicate list supports `==`, `!=`, `>`, `>=`, `<`, `<=`, `in` and `not_in`. Use a JSON number for numeric comparison and a string for a text code such as `"01"`. A missing operand fails the filter. The report records the predicate and number removed. Remaining rows retain their original keys.

```json
{
  "sheet": "specimens.csv",
  "analyses": [
    {"method": "welch_t", "value": "strength", "by": "arm",
     "where": {"age": 28, "arm": ["A", "B"]}, "levels": ["A", "B"]},
    {"method": "spearman", "x": "age", "y": "strength",
     "where": [{"column": "age", "op": ">=", "value": 28}]}
  ]
}
```

Use `derive` for bounded arithmetic, including `sqrt`, `abs`, `exp`, `log` and `log10`. A heading with spaces can be addressed as `col("strength (MPa)")`. Invalid operands leave a gap. A malformed formula blocks the plan. For SQLite, use one SELECT, WITH or approved metadata PRAGMA against a closed, checkpointed database. Functions include `IIF`, `GROUP_CONCAT`, `SQRT`, `LAG` and `LEAD` where available in the SQLite build. Write operations, random selection, unapproved pragmas and unmerged journals are rejected.

### Audit units and readings

Declare `"units":{"strength":"MPa"}` in the plan, `"unit":"MPa"` on a question or a structured column such as `"columns":{"strength":{"unit":"MPa"}}`. The pipeline also recognizes bracketed heading units, numeric reading suffixes and companion columns named `unit`, `units` or `<column>_unit`. Use `unit_column` for a different heading. A question about a 95% interval supplies no physical unit. The fallback is `unit unspecified`.

Spaces and the two forms of the micro symbol, µ and μ, normalize for comparison. SI case and prefixes remain significant. Mixed units within a measurement or between the two columns of a wide change block that question. Convert using the data dictionary, document the transformation and rerun on a consistent snapshot.

The audit treats blanks, `NA`, `N/A`, `#N/A`, `NULL`, `NONE`, `NAN`, `ND`, `<LOD`, `<LOQ`, `?`, `MISSING`, `.`, `未检出` and numeric −999 as absent. Zero is valid. A non-detect provides no numerical concentration. The raw snapshot preserves decoded source fields. A separate cleaned copy trims whitespace and normalizes missing codes. Audit ledgers separate missingness, inconsistent text, duplicate rows and extreme measurements.

## Choose the estimand

| Design | Estimate and uncertainty |
|---|---|
| `describe` | Report n, mean, sample SD, median and a t interval for the mean. Add `by` for group summaries. |
| `welch_t`, `student_t` | The contrast is `levels[0] minus levels[1]`. Welch permits unequal variances. Student uses a pooled variance. Both report Cohen's d and gamma-corrected Hedges' g with an approximate interval for g. |
| `mann_whitney` | Report U, Cliff's delta and the median difference. The reported t interval describes the raw mean difference. A rank test alone cannot establish a median shift. |
| `anova`, `welch_anova`, `kruskal` | Compare several groups by means or ranks. Inspect the omnibus statistic, effect size and Holm-adjusted pairwise tests. Welch ANOVA uses unequal variance weights and reports descriptive eta squared. |
| `pearson`, `spearman` | Interpret linear or rank association. Fisher-z intervals require more than three complete pairs and are approximate for ranks. Correlations sharing a `family` receive Holm adjustment. |
| `chi_square` | Review observed and expected counts and Cramér's V. An expected count below five suppresses the asymptotic p-value. |
| `fisher` | Specify `exposed` and `event`. Read the exact two-sided p-value, risk difference and Newcombe interval alongside the half-cell corrected odds ratio. |
| `ols` | Supply a response and numeric `terms`. The fit adds an intercept. The summary shows the first adjusted slope. Inspect all coefficients and the model diagnostics. |

The common aliases `t_test`, `pooled_t`, `mann_whitney_u`, `oneway_anova`, `kruskal_wallis`, `ttest_rel`, `signed_rank`, `pearsonr`, `spearmanr`, `chi2`, `fisher_exact`, `linear_regression` and `descriptives` resolve to canonical methods.

### Pair complete subjects

```json
[
  {"sheet": "wide.csv", "method": "paired_t", "subject": "sample_id",
   "before": "baseline", "after": "response"},
  {"sheet": "long.csv", "method": "wilcoxon", "subject": "sample_id",
   "by": "visit", "levels": ["baseline", "response"], "value": "reading"}
]
```

Both designs use response minus baseline. A wide pair contributes one source row, a long pair two. Count subjects with both values. Marginal visit means can include unmatched observations. A within-subject change answers a different question from an independent-arm comparison.

All complete pairs, including zeros, enter the mean, median, mean t interval and Cohen's dz when defined. For Wilcoxon, only nonzero differences enter the signed ranks, p-value and matched rank-biserial correlation. Check `nonzero_n` alongside `n`. All-zero changes leave the signed-rank test undefined. Read `mean_ci95` for the mean interval. For compatibility, long data with incomplete visits and no zero changes retain a null legacy Wilcoxon `ci` slot. Other estimable mean intervals also appear under `ci`.

## Interpret diagnostics and sensitivity

- Shapiro–Wilk assesses group measurements, paired differences, correlation variables or regression residuals where supported. Median-centered Levene assesses group spread. Neither diagnostic establishes independence.
- Primary estimates retain valid extremes. Tukey flags use linearly interpolated quartiles and 1.5 times the IQR. The audit also checks absolute modified Z above 3.5 when the median absolute deviation is positive. Inspect source measurements and study notes before treating any flagged point as an error.
- Compare the Tukey refit with the primary estimate, sample size, direction and p-value. Group comparisons use within-group fences, paired comparisons use the changes, and correlations flag either variable. The separate duplicate refit keeps the first occurrence of each exact source row.
- OLS retains normal-reference 95% HC3 intervals with critical value 1.95996398. Coefficient tests use HC3 standard errors and residual t degrees of freedom. Check adjusted R², residual normality and the fitted-square RESET-2 test. Cook's D above 4/n triggers an influence refit when estimable.
- Supply a nonnegative `practical_threshold` globally or per question on the scale of the reported estimate. Review both magnitude and interval. A p-value alone cannot establish practical relevance or equivalence.

## Keep exploratory and planned inference separate

With specified groups, `method: "auto"` selects ANOVA when every group normality check and the median-centered Levene check are estimable and have p ≥ 0.05. Otherwise it selects Kruskal–Wallis.

An exploratory screen uses `"protocol":"auto"`, `"auto_explore":true`, or a basic case with no plan under `--build`. Disable the implicit fallback with `"auto_explore":false`. Eligible comparisons follow source-column order, groups before correlations, up to 24 questions. When only a single measurement is supported, the screen can fall back to a description. No selection depends on significance. All estimable exploratory tests share one family. Review `exploratory_family_size` and `exploratory_holm`, and identify these analyses as exploratory in subsequent writing.
