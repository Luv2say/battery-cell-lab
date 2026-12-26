# Sampling keys, source reconciliation and inference

## Identify a real observation

An anchor row might describe a station visit. A laboratory row might represent a bottle, a depth interval or a technical replicate. List the site, visit, depth and replicate fields needed to identify the intended observation. If measurements at different depths remain distinct, include depth in both keys. If the protocol requires one assay per bottle, document how technical replicates were combined before supplying the snapshot.

`key` lists anchor fields in order. An attachment can use `on` to identify the equivalent columns in its own header. For example, anchor `["site","visit"]` can pair with laboratory `["gauge","round"]`. Key comparison trims outer whitespace and preserves leading zeros. Treat station 007 and station 7 as distinct until the field dictionary documents their equivalence.

Each attachment has a unique alias. A laboratory column `COD` under alias `lab` becomes `lab.COD`. The same names are available in analysis plans and derived expressions. A mirror checks an active table by key. Reverse row ordering does not change the comparison. Differences preserve the source and mirror values for reconciliation. The authoritative source determines the sample.

## Quantify join expansion before fitting

For each common key, multiply the number of matching rows in each participating table. The sum gives the unfiltered join size. Two station rows and three laboratory rows for the same key contribute six possible joined rows. Only one shared key exists. The five additional combinations would inflate a sample-size estimate.

Use `cardinality.inflated_keys` to locate the key and inspect its per-source multiplicities. Reconcile duplicate active keys before building the joined sample. Missing components, failed quality control, incompatible units and invalid readings remain in the source ledger with their original row numbers. A key present on only one side can produce an `unmatched` reason. A valid row whose corresponding assay failed quality control can receive `peer_rejected`.

Count each source row once even when it has multiple reasons. For active sources the following identity must hold.

> Accepted sample count × number of active tables + excluded source rows = total rows in the active tables.

Independent backups and tables consulted only for reference fall outside this identity. A named SQL query contributes its actual result rows when used as an attachment.

## Derived measurements and outlier sensitivity

`derive` evaluates named operations in declaration order. Use `col("lab.COD")` for punctuation or spaces in column names. Permitted arithmetic includes addition, subtraction, multiplication, division, powers and the scalar functions `log`, `log10`, `sqrt`, `exp` and `abs`. Domain errors and unavailable operands leave derived values empty. The evaluator rejects object traversal, indexing and arbitrary calls.

Give each derived quantity the correct dimensions. A discharge in m³/s times a concentration in mg/L gives a mass rate in g/s. Converting that rate to a daily load assumes an appropriate integration period. A spot measurement alone cannot establish the entire day's load.

The primary summary weights each eligible observation equally. For each stratum, the sensitivity summary uses linearly interpolated quartiles and retains the range from Q1 − 1.5 IQR to Q3 + 1.5 IQR. Audit potential flood peaks against field notes. The ordinary inference sample still includes otherwise valid extremes.

## Which records enter each test?

A missing predictor can exclude one sample from OLS while leaving it eligible for the main concentration summary. Read `member_keys` for every test. A complete station pair contributes two row keys and one independent paired difference. The order of `levels` defines second minus first. A station missing the wet visit contributes to the available dry-season mean but has no complete paired change.

| Design | Scientific boundary |
|---|---|
| Independent groups | Welch accommodates unequal variances. Student pools variances. A rank effect alone does not establish a median shift under different distribution shapes. |
| Several groups | Use ordinary ANOVA, Welch ANOVA or Kruskal–Wallis according to the declared design. Pairwise contrasts have their own Holm adjustment. |
| Paired measurements | The paired t test concerns the mean change. Wilcoxon uses signed ranks. Repeated records for one subject and visit make the pair ambiguous. |
| Correlation | Pearson measures linear association. Spearman uses ranks. Fisher-z intervals require four or more observations and are approximate for ranks. |
| OLS | Coefficients include an intercept and HC3 uncertainty. Review the Cook's D threshold of 4/n, the influence refit and the fitted-square RESET-2 diagnostic. |
| Binary outcomes | Declare the exposure and event so risk difference has a direction. Sparse expected counts limit chi-square inference. An empty cell can preclude a finite odds ratio. |

The plan records raw and Holm-adjusted probabilities for inferential questions. Shared storms, nearby tributaries and repeat visits can create dependence across records. HC3 does not remove spatial or temporal correlation. Keep causal claims within the study design.
