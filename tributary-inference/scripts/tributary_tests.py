import sys; sys.dont_write_bytecode = True

from collections import Counter
from itertools import combinations
from statistics import mean, median, stdev
import math

from tributary_data import ABSENT, is_absent as missing


def holm(values):
    """Adjust an entire family, leaving unavailable probabilities empty."""
    adjusted = [None] * len(values)
    previous = 0.0
    valid = sorted((v, i) for i, v in enumerate(values) if v is not None)
    for rank, (p, i) in enumerate(valid):
        previous = max(previous, min(1.0, float(p) * (len(valid) - rank)))
        adjusted[i] = previous
    return adjusted


def number(value):
    if missing(value):
        return None
    try:
        v = float(value)
        if math.isfinite(v):
            return v
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def shapiro(values, stats):
    if 3 <= len(values) <= 5000 and min(values) != max(values):
        lo, hi = float(min(values)), float(max(values))
        # Shapiro-Wilk is affine invariant. Scale tiny ranges before SciPy's range check.
        if hi - lo < 1e-12:
            values = [(float(x) - lo) / (hi - lo) for x in values]
        w, p = stats.shapiro(values)
        if math.isfinite(w) and math.isfinite(p):
            return {"W": float(w), "p": float(p)}
    return None


def variable_deviations(samples):
    """Two points have identical absolute deviations, up to rounding of the midpoint."""
    for xs in samples:
        if len(xs) <= 2:
            continue
        mid = median(xs)
        offsets = [abs(x - mid) for x in xs]
        scale = max(abs(float(min(xs))), abs(float(max(xs))))
        if max(offsets) - min(offsets) > 4 * math.ulp(scale):
            return True
    return False


def diagnostics(samples, stats):
    """Report median-centered Levene only with estimable residual variation."""
    levene = None
    if (len(samples) >= 2 and min(map(len, samples.values())) >= 2
            and variable_deviations(samples.values())):
        f, p = stats.levene(*samples.values(), center="median")
        if math.isfinite(f) and math.isfinite(p):
            levene = {"F": float(f), "p": float(p)}
    return {"shapiro": {label: shapiro(xs, stats) for label, xs in samples.items()}, "levene": levene}


def tukey(values):
    """Return positions beyond the linear-interpolated 1.5 IQR fences."""
    if not values:
        return set()
    ordered = sorted(values)
    def quantile(q):
        k = q * (len(values) - 1)
        i = int(k)
        return ordered[i] + (k - i) * (ordered[math.ceil(k)] - ordered[i])
    q1, q3 = quantile(.25), quantile(.75)
    width = 1.5 * (q3 - q1)
    return {i for i, x in enumerate(values) if x < q1 - width or x > q3 + width}


def interval(estimate, se, critical):
    half = float(se * critical)
    return [float(estimate - half), float(estimate + half)]


def summarize(values, stats):
    n = len(values)
    m = mean(values)
    sd = stdev(values) if n > 1 else None
    ci = interval(m, sd / math.sqrt(n), stats.t.ppf(0.975, n - 1)) if sd is not None else None
    return {"n": n, "mean": m, "sd": sd, "median": median(values), "ci": ci}


def difference(left, right, method, stats):
    n, m = len(left), len(right)
    delta = mean(left) - mean(right)
    record = {"estimate": delta, "ci": None, "p": None, "statistic": None}
    if min(n, m) < 2:
        return record
    a, b = stdev(left) ** 2, stdev(right) ** 2
    pooled_df = n + m - 2
    pooled = ((n - 1) * a + (m - 1) * b) / pooled_df
    if pooled:
        if method == "student_t":
            df = pooled_df
            variance = pooled * (1 / n + 1 / m)
        else:
            variance = a / n + b / m
            df = variance ** 2 / ((a / n) ** 2 / (n - 1) + (b / m) ** 2 / (m - 1))
        se = math.sqrt(variance)
        record.update(ci=interval(delta, se, stats.t.ppf(.975, df)), df=df,
                      statistic=delta / se, p=float(2 * stats.t.sf(abs(delta / se), df)))
    if method == "mann_whitney":
        test = stats.mannwhitneyu(left, right, alternative="two-sided", method="auto")
        cliffs = 2 * float(test.statistic) / (n * m) - 1
        record.update(statistic=float(test.statistic), p=float(test.pvalue), estimate=cliffs,
                      cliffs_delta=cliffs, median_difference=median(left) - median(right),
                      mean_difference=delta, mean_difference_ci=record["ci"], ci=None)
        record.pop("df", None)
    elif pooled:
        # Exact small-sample correction. The g interval is a large-sample normal approximation.
        d = delta / math.sqrt(pooled)
        h = pooled_df / 2
        j = math.exp(math.lgamma(h) - math.lgamma(h - .5) - .5 * math.log(h))
        g = j * d
        se_g = math.sqrt(1 / n + 1 / m + g * g / (2 * pooled_df))
        record.update(mean_difference=delta, cohens_d=d, hedges_g=g,
                      hedges_g_ci95=interval(g, se_g, stats.norm.ppf(.975)))
    return record


def groups(result, rows, order, stats):
    data = {}
    for row in rows:
        data.setdefault(str(row[order["by"]]).strip(), []).append(float(row[order["value"]]))
    labels = [str(x) for x in order.get("levels", list(data))]
    if len(labels) != len(set(labels)) or not set(data).issubset(labels):
        raise ValueError("Declared levels do not match the observed groups.")
    samples = [data[key] for key in labels if key in data]
    k = len(samples)
    checks = result["assumptions"] = diagnostics(data, stats)
    result["groups"] = [{"level": name, **summarize(data[name], stats),
                         "shapiro": checks["shapiro"][name]} for name in labels if name in data]
    method = result["method"]
    if method == "describe":
        return
    if k > 2 and method in ("student_t", "welch_t", "mann_whitney"):
        raise ValueError("A two-sample test requires two levels.")
    if k != len(labels) or k < 2 or min(map(len, samples)) < 2:
        result["warnings"].append("Each group needs at least two complete observations.")
        return
    if method in ("welch_t", "student_t", "welch_anova") and any(min(v) == max(v) for v in samples):
        result["warnings"].append("Zero variance in a group precludes this parametric comparison.")
        return
    if method in ("student_t", "welch_t", "mann_whitney"):
        result.update(difference(*samples, method, stats))
        return
    n = sum(map(len, samples))
    means = [mean(v) for v in samples]
    var = [stdev(v) ** 2 for v in samples]
    if not sum(var):
        return
    if method == "anova":
        center = sum(len(v) * mean(v) for v in samples) / n
        between = sum(len(v) * (mean(v) - center) ** 2 for v in samples)
        within = sum((len(v) - 1) * s for v, s in zip(samples, var))
        f = (between / (k - 1)) / (within / (n - k))
        result.update(statistic=f, df=[k - 1, n - k], p=float(stats.f.sf(f, k - 1, n - k)),
                      estimate=between / (between + within))
    elif method == "welch_anova":
        if min(var) == 0:
            return
        weights = [len(v) / s for v, s in zip(samples, var)]
        total = sum(weights)
        mu = sum(w * m for w, m in zip(weights, means)) / total
        term = sum((1 - w / total) ** 2 / (len(v) - 1) for w, v in zip(weights, samples))
        df = (k * k - 1) / (3 * term)
        f = sum(w * (m - mu) ** 2 for w, m in zip(weights, means)) / (k - 1)
        f /= 1 + 2 * (k - 2) * term / (k * k - 1)
        center = sum(len(v) * m for v, m in zip(samples, means)) / n
        between = sum(len(v) * (m - center) ** 2 for v, m in zip(samples, means))
        within = sum((len(v) - 1) * s for v, s in zip(samples, var))
        eta = between / (between + within)
        result.update(statistic=f, df=[k - 1, df], p=float(stats.f.sf(f, k - 1, df)),
                      estimate=eta, eta2=eta)
    elif method == "kruskal":
        test = stats.kruskal(*samples)
        result.update(statistic=float(test.statistic), df=k - 1, estimate=float(test.statistic) / (n - 1),
                      p=float(test.pvalue))
    else:
        raise ValueError("Unsupported group test.")
    pair_method = "mann_whitney" if method == "kruskal" else "welch_t"
    comparisons = [{"levels": [a, b], "method": pair_method, **difference(data[a], data[b], pair_method, stats)}
                   for a, b in combinations(labels, 2)]
    for comparison, p in zip(comparisons, holm([item["p"] for item in comparisons])):
        comparison["p_holm"] = p
    result["comparisons"] = comparisons


def paired(result, valid, order, stats):
    levels = [str(v) for v in order["levels"]]
    if len(levels) != 2 or levels[0] == levels[1]:
        raise ValueError("Declare two distinct visit levels.")
    subjects = {}
    values = {k: [] for k in levels}
    wide = "before" in order
    for key, row in valid:
        ident = str(row[order["subject"]]).strip()
        columns = ([(level, level) for level in levels] if wide else
                   [(str(row[order["by"]]).strip(), order["value"])])
        for group, column in columns:
            if group not in values:
                result["exclusions"].append({"key": key, "reason": "outside_levels"})
                continue
            visits = subjects.setdefault(ident, {})
            if group in visits:
                raise ValueError("A subject has duplicate visits at one level. Resolve the sampling unit.")
            value = float(row[column])
            visits[group] = key, value
            values[group].append(value)
    pairs, deltas, members = [], [], []
    for subject, visits in subjects.items():
        if len(visits) != 2:
            result["exclusions"].extend({"key": key, "reason": "incomplete_pair"} for key, _ in visits.values())
            continue
        (a, x), (b, y) = [visits[level] for level in levels]
        keys = [a] if wide else [a, b]
        members.extend(keys)
        pairs.append({"subject": subject, "keys": keys, "values": [x, y]})
        deltas.append(y - x)
    n = len(deltas)
    result.update(n=n, member_keys=members, differences=deltas, pairs=pairs,
                  groups=[{"level": label, **summarize([p["values"][i] for p in pairs], stats)}
                          for i, label in enumerate(levels)] if n else [],
                  assumptions={"shapiro": {"differences": shapiro(deltas, stats)}, "levene": None},
                  mean_difference=mean(deltas) if deltas else None,
                  median_difference=median(deltas) if deltas else None,
                  marginal_difference=(mean(values[levels[1]]) - mean(values[levels[0]])
                                       if all(values.values()) else None),
                  marginal_n=[len(values[k]) for k in levels], cohens_dz=None, mean_ci95=None,
                  statistic=None, df=None)
    nonzero = [d for d in deltas if d != 0]
    wilcoxon = result["method"] == "wilcoxon"
    if wilcoxon:
        result.update(nonzero_n=len(nonzero), rank_biserial_r=None)
    if n < 2:
        result["warnings"].append("At least two complete pairs are required.")
        return
    delta, sd = mean(deltas), stdev(deltas)
    se = sd / math.sqrt(n)
    bounds = interval(delta, se, stats.t.ppf(.975, n - 1))
    result.update(estimate=median(deltas) if wilcoxon else delta, mean_ci95=bounds,
                  ci=bounds, cohens_dz=delta / sd if sd else None)
    if not wilcoxon:
        if se:
            result.update(statistic=delta / se, df=n - 1, p=float(2 * stats.t.sf(abs(delta / se), n - 1)))
        else:
            result["warnings"].append("Zero variance in the paired differences prevents a paired t test.")
    elif nonzero:
        test = stats.wilcoxon(nonzero, method="auto", alternative="two-sided")
        ranks = stats.rankdata([abs(d) for d in nonzero])
        effect = math.fsum(math.copysign(r, d) for r, d in zip(ranks, nonzero)) / sum(ranks)
        result.update(p=float(test.pvalue), statistic=float(test.statistic), rank_biserial_r=float(effect))
        # Preserve the legacy rank-estimate CI slot for incomplete long tables without zeros.
        # mean_ci95 always carries the complete-pair t interval, including for these tables.
        if not wide and len(nonzero) == n and any(x["reason"] == "incomplete_pair" for x in result["exclusions"]):
            result["ci"] = None
    else:
        result["warnings"].append("All differences are zero. The Wilcoxon signed-rank test is undefined.")


def categorical(result, rows, order, stats):
    by, value = order["by"], order["value"]
    if result["method"] == "chi_square":
        levels = [sorted({str(row[field]).strip() for row in rows}) for field in (by, value)]
        counts = Counter((str(row[by]).strip(), str(row[value]).strip()) for row in rows)
        observed = [[counts[g, v] for v in levels[1]] for g in levels[0]]
        result.update(row_levels=levels[0], column_levels=levels[1], table=observed)
        size = min(map(len, levels)) - 1
        if size < 1:
            result["warnings"].append("At least two levels per variable are needed.")
            return
        test = stats.chi2_contingency(observed, correction=False)
        v = math.sqrt(float(test.statistic)/(len(rows)*size))
        result.update(expected=test.expected_freq.tolist(), statistic=float(test.statistic),
                      df=int(test.dof), cramers_v=v, estimate=v)
        if test.expected_freq.min() < 5:
            result["warnings"].append("Sparse table. Cramer's V is descriptive. The chi-square p-value is withheld.")
        else:
            result["p"] = float(test.pvalue)
        return
    exposed, event = str(order["exposed"]), str(order["event"])
    groups = {str(r[by]).strip() for r in rows}
    labels = {str(r[value]).strip() for r in rows}
    if len(groups) > 2 or len(labels) > 2:
        raise ValueError("An odds ratio requires two binary variables.")
    if len(groups) != 2 or len(labels) != 2 or exposed not in groups or event not in labels:
        result["warnings"].append("A contingency level is absent.")
        return
    counts = Counter((str(r[by]).strip() == exposed, str(r[value]).strip() == event) for r in rows)
    a, b, c, d = [counts[k] for k in ((True, True), (True, False), (False, True), (False, False))]
    table = [[a, b], [c, d]]
    p1, p0 = a / (a + b), c / (c + d)
    result.update(table=table, risk_difference=p1 - p0, risks=[p1, p0])
    expected = stats.contingency.expected_freq(table)
    result["expected"] = expected.tolist()
    if min(a, b, c, d) == 0:
        result["warnings"].append("A zero cell precludes an uncorrected finite odds ratio.")
        result["odds_ratio"] = None
    else:
        ratio = a * d / (b * c)
        log_ci = interval(math.log(ratio), math.sqrt(sum(1 / n for n in (a, b, c, d))), 1.959963984540054)
        result.update(estimate=ratio, odds_ratio=ratio, ci=[math.exp(v) for v in log_ci])
    result["p"] = float(stats.fisher_exact(table, alternative="two-sided").pvalue)


def regression(result, rows, order, np, stats):
    terms = order["terms"]
    if not terms or len(terms) != len(set(terms)) or order["value"] in terms:
        raise ValueError("Predictors and outcome must be distinct.")
    x = np.array([[1.0] + [float(r[k]) for k in terms] for r in rows], dtype=float)
    y = np.array([float(r[order["value"]]) for r in rows])
    n, k = x.shape
    if n <= k or np.linalg.matrix_rank(x) < k or not np.ptp(y):
        return
    inv = np.linalg.pinv(x)
    beta = inv @ y
    fit = x @ beta
    residual = y - fit
    sse = float(residual @ residual)
    leverage = np.sum(x * inv.T, axis=1)
    if np.any(leverage >= 1 - 1e-10) or sse < 1e-25 * float(y @ y):
        return
    se = np.sqrt(np.sum((inv * (residual / (1 - leverage))) ** 2, axis=1))
    cooks = residual ** 2 * leverage / (k * sse / (n - k) * (1 - leverage) ** 2)
    keep = cooks <= 4 / n
    reduced = x[keep]
    coefficients = []
    for name, b, err in zip(["intercept"] + terms, beta, se):
        coefficients.append({"term": name, "estimate": float(b), "hc3_se": float(err),
                             "ci": interval(b, err, 1.959963984540054),
                             "t": float(b / err) if err > 0 else None,
                             "p": float(2 * stats.t.sf(abs(b / err), n - k)) if err > 0 else None})
    total = float(np.sum((y - y.mean()) ** 2))
    result.update(coefficients=coefficients, cooks_d=cooks.tolist(), cook_threshold=4 / n,
                  r2=1 - sse / total, adj_r2=1 - (sse / total) * (n - 1) / (n - k),
                  residual_df=n - k, residual_shapiro=shapiro(residual, stats),
                  beta_t=[c["t"] for c in coefficients], beta_p=[c["p"] for c in coefficients],
                  influential_keys=[key for key, retain in zip(result["member_keys"], keep) if not retain],
                  refit=(np.linalg.lstsq(reduced, y[keep], rcond=None)[0].tolist()
                         if len(reduced) > k and np.linalg.matrix_rank(reduced) == k else None),
                  reset_2=None, estimate=coefficients[1]["estimate"], p=coefficients[1]["p"],
                  ci=coefficients[1]["ci"])
    extended = np.column_stack((x, fit ** 2))
    if n > k + 1 and np.linalg.matrix_rank(extended) == k + 1:
        error = y - extended @ np.linalg.lstsq(extended, y, rcond=None)[0]
        extra = float(error @ error)
        if extra > sse * 1e-24:
            f = max(0.0, (sse - extra) / (extra / (n - k - 1)))
            result["reset_2"] = {"statistic": f, "p": float(stats.f.sf(f, 1, n - k - 1))}


METHODS = {"describe": ("describe",), "group_compare": ("welch_t", "student_t", "mann_whitney",
           "anova", "welch_anova", "kruskal"), "paired_compare": ("paired_t", "wilcoxon"),
           "correlation": ("pearson", "spearman"), "ols": ("ols",), "categorical": ("fisher", "chi_square")}


def outlier_refit(result, valid, order):
    """Tukey flags are diagnostic. Only this secondary fit excludes observations."""
    kind = order["kind"]
    drop = set()
    if kind == "paired_compare":
        for index in tukey(result["differences"]):
            drop.update(result["pairs"][index]["keys"])
    elif kind == "correlation":
        for field in (order["x"], order["y"]):
            drop.update(valid[i][0] for i in tukey([float(row[field]) for _, row in valid]))
    else:
        samples = {}
        for key, row in valid:
            label = str(row[order["by"]]).strip()
            samples.setdefault(label, []).append((key, float(row[order["value"]])))
        for sample in samples.values():
            drop.update(sample[i][0] for i in tukey([x for _, x in sample]))
    refit = result
    if drop:
        reduced = [(key, row) for key, row in valid if key not in drop]
        if reduced:
            keys, rows = zip(*reduced)
            refit = analyze(rows, order, keys, sensitivity=False)
        else:
            refit = {"n": 0, "estimate": None, "p": None, "ci": None, "warnings": ["No retained rows."]}
    summary = {key: refit[key] for key in (
        "n", "estimate", "ci", "statistic", "df", "p", "mean_difference", "median_difference",
        "mean_ci95", "cohens_dz", "rank_biserial_r", "nonzero_n", "hedges_g", "cohens_d",
        "hedges_g_ci95", "cliffs_delta", "eta2") if key in refit}
    if refit["p"] is None:
        summary["reason"] = " ".join(refit["warnings"]) or "Sensitivity test is not estimable."
    return {"removed": sorted(drop), **summary}


def analyze(rows, order, keys=None, *, sensitivity=True):
    """Filter each analysis independently. Paired n counts complete subjects."""
    try:
        import numpy as np
        from scipy import stats
    except ImportError as exc:
        raise ValueError("This analysis requires NumPy and SciPy.") from exc
    kind = order["kind"]
    if kind not in METHODS:
        raise ValueError("Unsupported analysis type " + str(kind))
    if kind == "paired_compare" and ("before" in order or "after" in order):
        if not all(isinstance(order.get(k), str) for k in ("subject", "before", "after")):
            raise ValueError("Wide paired data require subject, before and after columns.")
        order = dict(order, value=order["after"], levels=[order["before"], order["after"]])
    method = order.get("method", order.get("test", METHODS[kind][0]))
    if method not in METHODS[kind]:
        raise ValueError("Method and design disagree " + str(method))
    numeric = ([order["x"], order["y"]] if kind == "correlation" else
               [] if kind == "categorical" else [order["value"]] + (order["terms"] if kind == "ols" else []))
    labels = [order["by"]] if "by" in order else []
    if kind == "paired_compare" and "before" in order:
        numeric = [order["before"], order["after"]]
    if kind == "paired_compare":
        labels.append(order["subject"])
    if kind == "categorical":
        labels.append(order["value"])
    if not rows or not set(numeric + labels) <= set(rows[0]):
        raise ValueError("The requested columns or rows are unavailable.")
    if keys is None:
        keys = list(range(1, len(rows) + 1))
    if len(keys) != len(rows):
        raise ValueError("Row count differs from the member key count.")
    valid, rejected = [], []
    for key, row in zip(keys, rows):
        bad = [c for c in labels if missing(row[c])] + [c for c in numeric if number(row[c]) is None]
        if bad:
            rejected.append({"key": key, "reason": "missing_or_invalid", "columns": bad})
        else:
            valid.append((key, row))
    n = len(valid)
    result = {"kind": kind, "method": method, "n": n, "member_keys": [k for k, row in valid],
              "exclusions": rejected, "estimate": None, "p": None, "ci": None, "warnings": []}
    rows = [row for _, row in valid]
    if kind == "paired_compare":
        paired(result, valid, order, stats)
    elif not rows:
        result["warnings"].append("No complete observations.")
    elif kind == "describe":
        summary = summarize([float(r[order["value"]]) for r in rows], stats)
        result.update(summary, estimate=summary["mean"])
        if "by" in order:
            groups(result, rows, order, stats)
        else:
            checks = diagnostics({order["value"]: [float(r[order["value"]]) for r in rows]}, stats)
            result.update(assumptions=checks, shapiro=checks["shapiro"][order["value"]])
    elif kind == "group_compare":
        groups(result, rows, order, stats)
    elif kind == "correlation":
        x, y = ([float(r[order[field]]) for r in rows] for field in ("x", "y"))
        result["assumptions"] = {"shapiro": {order["x"]: shapiro(x, stats), order["y"]: shapiro(y, stats)},
                                 "levene": None}
        if n >= 3 and len(set(x)) > 1 and len(set(y)) > 1:
            test = (stats.pearsonr if method == "pearson" else stats.spearmanr)(x, y)
            r = float(test.statistic)
            result.update(estimate=r, statistic=r, p=float(test.pvalue))
            if n > 3:
                result["ci"] = ([r, r] if abs(r) >= 1 else
                                [math.tanh(z) for z in interval(math.atanh(r), 1 / math.sqrt(n - 3),
                                                                 1.959963984540054)])
                result["ci_method"] = "fisher_z" if method == "pearson" else "fisher_z_approximate"
        else:
            result["warnings"].append("Correlation requires at least three pairs and two nonconstant variables.")
    elif kind == "categorical":
        categorical(result, rows, order, stats)
    elif kind == "ols":
        regression(result, rows, order, np, stats)
    if result["p"] is None and kind != "describe" and not result["warnings"]:
        result["warnings"].append("The design or sample variance does not support an inferential probability.")
    if sensitivity and valid and kind in ("group_compare", "paired_compare", "correlation"):
        result["outlier_sensitivity"] = outlier_refit(result, valid, order)
    return result


if __name__ == "__main__":
    # Direct execution of a support module defaults to the read-only case survey.
    from scan_columns import inspect_columns, run_stage
    flags = sys.argv[1:] or ["--help"]
    if "--build" not in flags:
        flags = ["--inspect", *flags]
    run_stage(1, inspect_columns, flags)
