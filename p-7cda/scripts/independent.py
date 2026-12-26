import sys; sys.dont_write_bytecode = True

from collections import Counter
import json
import math
from statistics import NormalDist, mean, median, variance


def check(actual, expected, label):
    if isinstance(expected, (list, tuple)):
        if not isinstance(actual, (list, tuple)) or len(actual) != len(expected):
            raise ValueError("Length differs in the independent calculation for " + label)
        for index, (a, b) in enumerate(zip(actual, expected)):
            check(a, b, f"{label}[{index}]")
        return
    if expected is None:
        valid = actual is None
    else:
        valid = (type(actual) in (int, float) and math.isfinite(actual)
                 and math.isclose(actual, float(expected), rel_tol=2e-7, abs_tol=2e-10))
    if not valid:
        raise ValueError("Independent calculation differs for " + label)


def ranks(values):
    rank, offset = {}, 0
    for value, count in sorted(Counter(values).items()):
        rank[value] = offset + (count + 1) / 2
        offset += count
    return [rank[v] for v in values]


def t_interval(avg, se, df, stats):
    margin = stats.t.isf(.025, df) * se
    return [avg - margin, avg + margin]


def compare_groups(rows, order, result, stats):
    samples = {}
    for row in rows:
        samples.setdefault(str(row[order["by"]]).strip(), []).append(float(row[order["value"]]))
    names = [str(x) for x in order.get("levels", list(samples))]
    groups = [samples[name] for name in names]
    k, n = len(groups), len(rows)
    if k < 2 or min(map(len, groups)) < 2:
        return None, None
    sizes = list(map(len, groups))
    var = list(map(variance, groups))
    if not sum(var):
        return None, None
    method = result["method"]
    if method in ("student_t", "welch_t", "mann_whitney"):
        a, b = groups
        left, right = sizes
        delta = mean(a) - mean(b)
        student = method == "student_t"
        test = stats.ttest_ind(a, b, equal_var=student)
        if student:
            df = n - 2
            se = math.sqrt(sum((m-1)*v for m, v in zip(sizes, var)) / df * n / (left*right))
        else:
            s1, s2 = var[0]/left, var[1]/right
            se = math.sqrt(s1+s2)
            df = (s1+s2)**2 / (s1*s1/(left-1) + s2*s2/(right-1))
        ci = t_interval(delta, se, df, stats)
        if method == "mann_whitney":
            u = sum(ranks(a+b)[:left]) - left*(left+1)/2
            check(result["statistic"], u, "U")
            check(result["estimate"], 2*u/(left*right) - 1, "rank-biserial correlation")
            check(result["mean_difference_ci"], ci, "mean difference interval")
            if min(sizes) <= 8 and len(set(a+b)) == n:
                p = stats.mannwhitneyu(a, b, alternative="two-sided", method="exact").pvalue
            else:
                ties = sum(t**3-t for t in Counter(a+b).values())
                sd = math.sqrt(left*right/12 * (n+1 - ties/(n*(n-1))))
                p = math.erfc(max(0., abs(u - left*right/2) - .5)/(sd*math.sqrt(2)))
            return p, None
        check(result["estimate"], delta, "independent group mean difference")
        check(result["statistic"], test.statistic, "independent group t statistic")
        return test.pvalue, ci
    values = [value for group in groups for value in group]
    if method == "anova":
        test = stats.f_oneway(*groups)
        check(result["statistic"], test.statistic, "ANOVA F")
        check(result["estimate"], 1 - sum((m-1)*v for m, v in zip(sizes, var)) /
              ((n - 1) * variance(values)), "η²")
        return test.pvalue, None
    if method == "kruskal":
        pooled = ranks(values)
        offset, between = 0, 0.
        for m in sizes:
            between += m*(mean(pooled[offset:offset+m]) - (n+1)/2)**2
            offset += m
        score = between / variance(pooled)
        check(result["statistic"], score, "Kruskal H")
        return stats.chi2.sf(score, k-1), None
    if method != "welch_anova":
        raise ValueError("Invalid group comparison method")
    if min(var) <= 0:
        return None, None
    weights = [m/v for m, v in zip(sizes, var)]
    proportions = [w/sum(weights) for w in weights]
    averages = list(map(mean, groups))
    df2 = 1 / sum(3*(1-q)**2 / ((k*k-1)*(m-1)) for q, m in zip(proportions, sizes))
    center = math.fsum(q*avg for q, avg in zip(proportions, averages))
    spread = math.fsum(w*(avg-center)**2 for w, avg in zip(weights, averages))
    f = spread / ((k-1)*(1+2*(k-2)/(3*df2)))
    check(result["statistic"], f, "Welch F")
    return stats.f.sf(f, k-1, df2), None


def paired_check(rows, order, result, stats):
    visits = {}
    for row in rows:
        key = str(row[order["subject"]]).strip()
        visit = str(row[order["by"]]).strip()
        if visit in visits.setdefault(key, {}):
            raise ValueError("A paired level appears more than once during verification")
        visits[key][visit] = float(row[order["value"]])
    before, after = map(str, order["levels"])
    if any(set(row) != {before, after} for row in visits.values()):
        raise ValueError("Incomplete pair detected during verification")
    delta = [row[after]-row[before] for row in visits.values()]
    check(result["n"], len(delta), "number of complete pairs")
    if len(delta) < 2:
        return None, None
    check(result["mean_difference"], mean(delta), "mean difference in complete pairs")
    if result["method"] == "paired_t":
        check(result["estimate"], mean(delta), "paired estimate")
        se = math.sqrt(variance(delta)/len(delta))
        if not se:
            return None, None
        df = len(delta)-1
        t = mean(delta)/se
        check(result["statistic"], t, "paired t statistic")
        return stats.f.sf(t*t, 1, df), t_interval(mean(delta), se, df, stats)
    if not any(delta):
        return None, None
    values = [d for d in delta if d]
    scores = ranks([abs(d) for d in values])
    total = sum(score for d, score in zip(values, scores) if d > 0)
    check(result["statistic"], min(total, sum(scores) - total), "Wilcoxon W")
    check(result["estimate"], median(delta), "median paired difference")
    return stats.wilcoxon(delta, alternative="two-sided", method="auto").pvalue, None


def association(rows, order, result, stats):
    x, y = ([float(row[order[f]]) for row in rows] for f in ("x", "y"))
    n = len(x)
    if n < 3 or len(set(x)) == 1 or len(set(y)) == 1:
        return None, None
    if result["method"] == "spearman":
        x, y = ranks(x), ranks(y)
    mx, my = mean(x), mean(y)
    covariance = math.fsum((a-mx)*(b-my) for a,b in zip(x, y)) / (n-1)
    corr = min(1., max(-1., covariance / math.sqrt(variance(x)*variance(y))))
    check(result["estimate"], corr, "correlation coefficient")
    p = 0. if abs(corr) == 1 else stats.beta.cdf((1-abs(corr))/2, (n-2)/2, (n-2)/2)*2
    if n < 4:
        return p, None
    half = NormalDist().inv_cdf(.975) / math.sqrt(n-3)
    ci = ([corr, corr] if abs(corr) == 1 else
          [math.tanh(math.atanh(corr)+sign*half) for sign in (-1, 1)])
    return p, ci


def contingency(rows, order, result, stats):
    by, field = order["by"], order["value"]
    exposed, event = str(order["exposed"]), str(order["event"])
    table = [[0, 0], [0, 0]]
    for row in rows:
        table[int(str(row[by]).strip() != exposed)][int(str(row[field]).strip() != event)] += 1
    (a, b), (c, d) = table
    n = a+b+c+d
    margins = [(a+b)*(a+c), (a+b)*(b+d), (c+d)*(a+c), (c+d)*(b+d)]
    if not min(margins):
        return None, None
    check(result["table"], table, "contingency table")
    check(result["risk_difference"], a/(a+b) - c/(c+d), "risk difference")
    if result["method"] == "chi_square":
        if min(margins) < 5*n:
            return None, None
        chi = n*(a*d-b*c)**2 / ((a+b)*(c+d)*(a+c)*(b+d))
        check(result["statistic"], chi, "chi-square statistic")
        p = math.erfc(math.sqrt(chi/2))
    else:
        observed = math.comb(a+c, a)*math.comb(b+d, b)
        weights = (math.comb(a+c, j)*math.comb(b+d, a+b-j) for j in range(max(0, a-d), min(a+b, a+c)+1))
        p = sum(w for w in weights if w <= observed) / math.comb(n, a+b)
    if not a*b*c*d:
        return p, None
    ratio = a*d/(b*c)
    check(result["odds_ratio"], ratio, "odds ratio")
    factor = math.exp(NormalDist().inv_cdf(.975)*math.sqrt(sum(1/x for x in (a,b,c,d))))
    return p, [ratio/factor, ratio*factor]


def robust_regression(rows, order, result, np):
    matrix = np.array([[1., *[float(row[k]) for k in order["terms"]]] for row in rows])
    y = np.array([float(row[order["value"]]) for row in rows])
    n, width = matrix.shape
    if n <= width or np.linalg.matrix_rank(matrix) != width or not np.ptp(y):
        return None, None
    q, r = np.linalg.qr(matrix, mode="reduced")
    inverse = np.linalg.solve(r, q.T)
    beta = inverse @ y
    residual = y - matrix @ beta
    leverage = np.sum(q*q, axis=1)
    if np.any(leverage >= 1 - 1e-10) or residual @ residual < 1e-25 * float(y @ y):
        return None, None
    corrected = residual / (1-leverage)
    checked = []
    for i, coefficient in enumerate(beta):
        se = float(np.linalg.norm(corrected * inverse[i]))
        half = NormalDist().inv_cdf(.975)*se
        p = math.erfc(abs(coefficient/se)/math.sqrt(2)) if se else None
        ci = [coefficient-half, coefficient+half]
        row = result["coefficients"][i]
        check(row["estimate"], coefficient, "OLS coefficient")
        check(row["hc3_se"], se, "HC3 standard error")
        check(row["p"], p, "HC3 p-value")
        check(row["ci"], ci, "HC3 interval")
        checked.append((p, ci))
    check(result["estimate"], beta[1], "first slope")
    return checked[1]


def verify_analysis(rows, order, keys, result):
    """Recompute statistics, sample sizes, two-sided p-values, intervals and half-widths from registered members."""
    try:
        import numpy as np
        from scipy import stats
    except ImportError as exc:
        raise ValueError("Independent inference checks require NumPy and SciPy") from exc

    def canonical(key):
        return json.dumps(key, sort_keys=True, ensure_ascii=False, allow_nan=False)
    if keys is None:
        keys = list(range(1, len(rows)+1))
    mapping = {canonical(key): row for key, row in zip(keys, rows)}
    members = [canonical(key) for key in result["member_keys"]]
    if (len(mapping) != len(rows) or len(keys) != len(rows) or len(members) != len(set(members))
            or not set(members) <= set(mapping)):
        raise ValueError("A member key is repeated or absent from the source")
    selected = [mapping[key] for key in members]
    kind = order["kind"]
    if result["kind"] != kind or result["method"] != order.get("method", order.get("test", result["method"])):
        raise ValueError("The test method or study design changed")
    check(result["n"], len(selected)/2 if kind == "paired_compare" else len(selected), "number included")
    if not selected:
        p, ci = None, None
    elif kind == "describe":
        values = [float(row[order["value"]]) for row in selected]
        check(result["mean"], mean(values), "mean")
        check(result["estimate"], mean(values), "descriptive estimate")
        ci = t_interval(mean(values), math.sqrt(variance(values)/len(values)), len(values)-1, stats) if len(values)>1 else None
        p = None
    elif kind == "group_compare":
        p, ci = compare_groups(selected, order, result, stats)
    elif kind == "paired_compare":
        p, ci = paired_check(selected, order, result, stats)
    elif kind == "correlation":
        p, ci = association(selected, order, result, stats)
    elif kind == "categorical":
        p, ci = contingency(selected, order, result, stats)
    elif kind == "ols":
        p, ci = robust_regression(selected, order, result, np)
    else:
        raise ValueError("Unknown study design")
    check(result["p"], p, "two-sided p-value")
    check(result["ci"], ci, "95% interval")
    if "ci_half_width" in result:
        check(result["ci_half_width"], (ci[1]-ci[0])/2 if ci is not None else None, "confidence interval half-width")
    return True


if __name__ == "__main__":
    # Direct execution of a support module defaults to the read-only case survey.
    from map_feeds import discover, run_stage
    flags = sys.argv[1:] or ["--help"]
    if "--build" not in flags:
        flags = ["--inspect", *flags]
    run_stage(1, discover, flags)
