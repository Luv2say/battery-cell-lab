# From a station log to an estimand

## Establish the sampling unit

A field crew might visit the same station during low water and after a storm. The independent sample for a change estimate consists of stations with both visits. A second bottle from the same visit does not add another station. Define the rule for combining technical replicates before fitting. Repeated visits at the same declared level and subject are ambiguous and require a corrected plan.

A cross-sectional upstream versus downstream contrast assumes independent units. Shared flood events, nested tributaries and serial dependence can violate that assumption. These routines do not estimate mixed models or spatial covariance. Describe the hierarchy in the interpretation and limit generalization to the observed setting.

## Retain the field record

`raw_snapshot.csv` preserves decoded field text and source row numbers. `cleaned.csv` trims outer whitespace and normalizes recognized missing literals to empty fields in a separate copy. The four ledgers distinguish missing cells, repeated complete rows, numeric tails and mixed text/numeric values. A non-detect gives no observed concentration and cannot be substituted with zero without a measurement model.

Tukey flags use the linearly interpolated quartiles and 1.5 times the interquartile range. The modified Z score uses 0.67448975 times the deviation from the median divided by the median absolute deviation. A zero denominator gives no modified-Z flag. For a repeated integer measurement, set its `column_roles` entry to `measurement` so both checks apply. Group codes and identifiers are exempt. Check rapid discharge rises against the hydrograph before treating flagged values as mistakes. Keep exact duplicates in the primary fit. The supplementary fit retains the first occurrence of each complete original row.

## Match a design to the field question

| Question | Analysis and interpretation |
|---|---|
| What is typical COD? | `describe` summarizes observed values, the sample SD and a t interval for the mean. |
| Do two independent reaches differ? | Welch uses unequal variances. Student pools variance by design. Mann–Whitney reports U and a signed rank effect. |
| Do several catchments differ? | ANOVA tests equal means, Welch ANOVA accommodates different variances and Kruskal–Wallis compares ranks. Ties enter the rank correction. |
| Does a station change between visits? | The paired t interval describes the mean within-station change. Wilcoxon uses signed ranks and reports the sample median change. |
| How do concentration and flow covary? | Pearson measures linear association. Spearman uses average ranks. Fisher-z intervals require more than three complete pairs and are approximate for ranks. |
| Does an exceedance vary by zone? | Pearson chi-square uses an r × c table. Cramér's V divides the statistic by n and the smaller table dimension minus one before taking a square root. |
| Is the event more frequent in the exposed arm? | Specify exposure and event for the exact two-sided Fisher test. Read the risk difference and its Newcombe interval with the half-cell corrected odds ratio. |
| How does a concentration vary with several predictors? | OLS includes an intercept, HC3 errors and normal-reference intervals. Check leverage and the fitted-square RESET-2 test. |

For `method: "auto"`, the omnibus rule selects ANOVA when every group Shapiro check and the median-centered Levene check support that choice at 0.05. Otherwise it selects Kruskal–Wallis. The checks do not establish independence. The alternative estimands remain distinct, so label the choice when interpreting effects.

`protocol: "auto"` authorizes a separate exploratory screen. It inspects repeated categorical levels and varying measurements in table order, falls back to a supported Spearman pair, then to a descriptive sample. It never ranks possible questions by significance. Identify any exploratory result in subsequent scientific writing.

## Read the diagnostics

- The paired estimate uses complete subjects. The difference between all available visit means can be very different under dropout.
- Correlation families share Holm adjustment. Group contrasts retain raw and adjusted p-values. Report the family and direction.
- Expected counts below five suppress the asymptotic chi-square probability. Cramér's V and the observed table remain descriptive.
- Cook's D above 4/n defines a sensitivity refit. Review flagged stations and coefficient changes. A rank-deficient refit contributes a warning.
- A significant RESET-2 result suggests an omitted functional form. It does not identify a mechanism. The discharge–load relationship can include a built-in mathematical dependence.
