import sys; sys.dont_write_bytecode = True

from collections import Counter
from itertools import combinations
from statistics import mean, median, stdev
import math

from safe_data import is_missing, reading_issue


def holm(values):
    """Adjust over the full family of planned tests and leave unavailable estimates empty."""
    adjusted = [None] * len(values)
    previous = 0.0
    valid = sorted((v, i) for i, v in enumerate(values) if v is not None)
    for rank, (p, i) in enumerate(valid):
        previous = max(previous, min(1.0, float(p) * (len(values) - rank)))
        adjusted[i] = previous
    return adjusted


def number(value):
    return float(value) if reading_issue(value) is None else None


# Retain the public helper for callers of earlier releases.
missing = is_missing


def interval(estimate, se, critical):
    half = float(se * critical)
    return [float(estimate - half), float(estimate + half)]


def summarize(values, stats):
    n = len(values)
    m = mean(values)
    sd = stdev(values) if n > 1 else None
    ci = interval(m, sd / math.sqrt(n), stats.t.ppf(0.975, n - 1)) if sd is not None and stats is not None else None
    return {"n": n, "mean": m, "sd": sd, "median": median(values), "ci": ci}


def difference(left, right, method, stats):
    n, m = len(left), len(right)
    delta = mean(left) - mean(right)
    record = {"estimate": delta, "ci": None, "p": None, "statistic": None}
    if min(n, m) < 2:
        return record
    a, b = stdev(left) ** 2, stdev(right) ** 2
    if not a + b:
        return record
    if method == "student_t":
        df = n + m - 2
        variance = ((n - 1) * a + (m - 1) * b) / df * (1 / n + 1 / m)
    else:
        variance = a / n + b / m
        df = variance ** 2 / ((a / n) ** 2 / (n - 1) + (b / m) ** 2 / (m - 1))
    se = math.sqrt(variance)
    record.update(ci=interval(delta, se, stats.t.ppf(.975, df)), df=df,
                  statistic=delta / se, p=float(2 * stats.t.sf(abs(delta / se), df)))
    if method == "mann_whitney":
        test = stats.mannwhitneyu(left, right, alternative="two-sided", method="auto")
        record.update(statistic=float(test.statistic), p=float(test.pvalue),
                      estimate=2 * float(test.statistic) / (n * m) - 1,
                      mean_difference=delta, mean_difference_ci=record["ci"], ci=None)
        record.pop("df")
    return record


def groups(result, rows, order, stats):
    data = {}
    for row in rows:
        data.setdefault(str(row[order["by"]]).strip(), []).append(float(row[order["value"]]))
    labels = [str(x) for x in order.get("levels", sorted(data))]
    if len(labels) != len(set(labels)) or not set(data) <= set(labels):
        raise ValueError("Planned group levels differ from the included levels")
    result["levels"] = labels
    result["groups"] = [{"level": name, **summarize(data[name], stats)} for name in labels if name in data]
    if len(labels) == 2:
        result["contrast_direction"] = f"{labels[0]} - {labels[1]}"
    if set(labels) != set(data):
        result["warnings"].append("A planned group has no complete records")
        return
    samples = [data[key] for key in labels]
    k = len(samples)
    method = result["method"]
    if k < 2:
        result["warnings"].append("At least two observed groups are required")
        return
    if min(map(len, samples)) < 2:
        result["warnings"].append("Each group requires two or more complete records")
        return
    if method in ("student_t", "welch_t", "mann_whitney"):
        if k != 2:
            raise ValueError("A two-group comparison requires exactly two levels")
        result.update(difference(*samples, method, stats))
        if result["p"] is None:
            result["warnings"].append("Zero within-group variance prevents this comparison")
        return
    n = sum(map(len, samples))
    means = [mean(v) for v in samples]
    var = [stdev(v) ** 2 for v in samples]
    if not sum(var):
        result["warnings"].append("All groups have zero within-group variance")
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
            result["warnings"].append("Welch ANOVA requires positive variance in every group")
            return
        weights = [len(v) / s for v, s in zip(samples, var)]
        total = sum(weights)
        mu = sum(w * m for w, m in zip(weights, means)) / total
        term = sum((1 - w / total) ** 2 / (len(v) - 1) for w, v in zip(weights, samples))
        df = (k * k - 1) / (3 * term)
        f = sum(w * (m - mu) ** 2 for w, m in zip(weights, means)) / (k - 1)
        f /= 1 + 2 * (k - 2) * term / (k * k - 1)
        result.update(statistic=f, df=[k - 1, df], p=float(stats.f.sf(f, k - 1, df)))
    elif method == "kruskal":
        test = stats.kruskal(*samples)
        result.update(statistic=float(test.statistic), df=k - 1, estimate=float(test.statistic) / (n - 1),
                      p=float(test.pvalue))
    else:
        raise ValueError("Unknown group comparison method")
    pair_method = "mann_whitney" if method == "kruskal" else "welch_t"
    comparisons = [{"levels": [a, b], "method": pair_method, "contrast_direction": f"{a} - {b}",
                    **difference(data[a], data[b], pair_method, stats)}
                   for a, b in combinations(labels, 2)]
    for comparison, p in zip(comparisons, holm([item["p"] for item in comparisons])):
        comparison["p_holm"] = p
    result["comparisons"] = comparisons


def paired(result, valid, order, stats):
    wide = "before" in order and "after" in order and "levels" not in order
    if wide:
        before_col, after_col = order["before"], order["after"]
        result["contrast_direction"] = f"{after_col} - {before_col}"
        pairs, deltas, members, xs, ys = [], [], [], [], []
        for key, row in valid:
            x, y = float(row[before_col]), float(row[after_col])
            ident = str(row[order["subject"]]).strip() if order.get("subject") else str(key)
            members.append(key)
            pairs.append({"subject": ident, "keys": [key], "values": [x, y]})
            xs.append(x)
            ys.append(y)
            deltas.append(y - x)
        n = len(deltas)
        result.update(n=n, format="wide", member_keys=members, differences=deltas, pairs=pairs,
                      mean_difference=mean(deltas) if deltas else None,
                      marginal_difference=(mean(ys) - mean(xs) if deltas else None),
                      marginal_n=[len(xs), len(ys)])
    else:
        levels = ([str(v) for v in order["levels"]] if "levels" in order
                  else sorted({str(row[order["by"]]).strip() for _, row in valid}))
        result["levels"] = levels
        if len(levels) < 2 and "levels" not in order:
            result["exclusions"].extend({"key": key, "reason": "incomplete_pair"} for key, _ in valid)
            result.update(n=0, member_keys=[], pairs=[], differences=[], format="long",
                          mean_difference=None, marginal_difference=None, marginal_n=[len(valid), 0])
            result["warnings"].append("A paired comparison requires two observed levels")
            return
        if len(levels) != 2 or levels[0] == levels[1]:
            raise ValueError("Specify two different levels for a paired comparison")
        result["contrast_direction"] = f"{levels[1]} - {levels[0]}"
        subjects = {}
        values = {k: [] for k in levels}
        for key, row in valid:
            ident = str(row[order["subject"]]).strip()
            group = str(row[order["by"]]).strip()
            if group not in values:
                result["exclusions"].append({"key": key, "reason": "outside_levels"})
                continue
            visits = subjects.setdefault(ident, {})
            if group in visits:
                raise ValueError("A subject has multiple records at one level. Define a unique sampling unit.")
            value = float(row[order["value"]])
            visits[group] = key, value
            values[group].append(value)
        pairs, deltas, members = [], [], []
        for subject, visits in subjects.items():
            if len(visits) != 2:
                result["exclusions"].extend({"key": key, "reason": "incomplete_pair"} for key, _ in visits.values())
                continue
            (a, x), (b, y) = [visits[level] for level in levels]
            members.extend([a, b])
            pairs.append({"subject": subject, "keys": [a, b], "values": [x, y]})
            deltas.append(y - x)
        n = len(deltas)
        result.update(n=n, format="long", member_keys=members, differences=deltas, pairs=pairs,
                      mean_difference=mean(deltas) if deltas else None,
                      marginal_difference=(mean(values[levels[1]]) - mean(values[levels[0]])
                                           if all(values.values()) else None),
                      marginal_n=[len(values[k]) for k in levels])
    if n < 2:
        result["warnings"].append("At least two complete pairs are required")
        return
    if stats is None:
        return
    if result["method"] == "paired_t":
        delta = mean(deltas)
        result["estimate"] = delta
        se = stdev(deltas) / math.sqrt(n)
        if se:
            result.update(statistic=delta / se, df=n - 1, p=float(2 * stats.t.sf(abs(delta / se), n - 1)),
                          ci=interval(delta, se, stats.t.ppf(.975, n - 1)))
        else:
            result["warnings"].append("The paired differences have zero variance")
    elif any(deltas):
        test = stats.wilcoxon(deltas, method="auto", alternative="two-sided")
        result.update(estimate=median(deltas), p=float(test.pvalue), statistic=float(test.statistic))
    else:
        result["warnings"].append("All paired differences are zero")


def categorical(result, rows, order, stats):
    by, value = order["by"], order["value"]
    exposed, event = str(order["exposed"]), str(order["event"])
    groups = {str(r[by]).strip() for r in rows}
    labels = {str(r[value]).strip() for r in rows}
    if len(groups) > 2 or len(labels) > 2:
        raise ValueError("Odds ratios and risk differences require binary variables")
    if len(groups) != 2 or len(labels) != 2 or exposed not in groups or event not in labels:
        result["warnings"].append("A level is missing from the two-by-two table. The effect is not estimable.")
        return
    counts = Counter((str(r[by]).strip() == exposed, str(r[value]).strip() == event) for r in rows)
    a, b, c, d = [counts[k] for k in ((True, True), (True, False), (False, True), (False, False))]
    table = [[a, b], [c, d]]
    p1, p0 = a / (a + b), c / (c + d)
    result.update(table=table, risk_difference=p1 - p0, risks=[p1, p0])
    expected = stats.contingency.expected_freq(table)
    result["expected"] = expected.tolist()
    if result["method"] == "chi_square" and float(expected.min()) < 5:
        result["warnings"].append("Expected counts below five preclude this chi-square estimate. Prespecify Fisher’s exact test.")
        return
    if min(a, b, c, d) == 0:
        result["warnings"].append("A zero cell precludes a finite odds ratio. The exact test and risk difference are retained.")
        result["odds_ratio"] = None
    else:
        ratio = a * d / (b * c)
        log_ci = interval(math.log(ratio), math.sqrt(sum(1 / n for n in (a, b, c, d))), 1.959963984540054)
        result.update(estimate=ratio, odds_ratio=ratio, ci=[math.exp(v) for v in log_ci])
    if result["method"] == "fisher":
        result["p"] = float(stats.fisher_exact(table, alternative="two-sided").pvalue)
    else:
        chi = stats.chi2_contingency(table, correction=False)
        result.update(statistic=float(chi.statistic), p=float(chi.pvalue))


def regression(result, rows, order, np, stats):
    terms = order["terms"]
    if not terms or len(terms) != len(set(terms)) or order["value"] in terms:
        raise ValueError("Use distinct predictors and a separate response in the regression")
    x = np.array([[1.0] + [float(r[k]) for k in terms] for r in rows], dtype=float)
    y = np.array([float(r[order["value"]]) for r in rows])
    n, k = x.shape
    if n <= k:
        result["warnings"].append("OLS needs more complete rows than fitted coefficients")
        return
    if np.linalg.matrix_rank(x) < k or not np.ptp(y):
        result["warnings"].append("OLS requires independent predictors and nonzero response variance")
        return
    inv = np.linalg.pinv(x)
    beta = inv @ y
    fit = x @ beta
    residual = y - fit
    sse = float(residual @ residual)
    leverage = np.sum(x * inv.T, axis=1)
    if np.any(leverage >= 1 - 1e-10) or sse < 1e-25 * float(y @ y):
        result["warnings"].append("Unit leverage or a perfect fit prevents HC3 inference")
        return
    se = np.sqrt(np.sum((inv * (residual / (1 - leverage))) ** 2, axis=1))
    cooks = residual ** 2 * leverage / (k * sse / (n - k) * (1 - leverage) ** 2)
    keep = cooks <= 4 / n
    reduced = x[keep]
    coefficients = []
    for name, b, err in zip(["intercept"] + terms, beta, se):
        coefficients.append({"term": name, "estimate": float(b), "hc3_se": float(err),
                             "ci": interval(b, err, 1.959963984540054),
                             "p": float(2 * stats.norm.sf(abs(b / err))) if err > 0 else None})
    result.update(coefficients=coefficients, cooks_d=cooks.tolist(), cook_threshold=4 / n,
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


def _quantile(ordered, frac):
    pos = (len(ordered) - 1) * frac
    lo = int(pos)
    a, b = ordered[lo], ordered[math.ceil(pos)]
    return a + (b - a) * (pos - lo)


def exploratory_summary(result, rows, order, stats):
    candidates = order.get("columns")
    if candidates is None:
        raw_cols = [c for c in rows[0] if c not in ("reading", "stratum")]
        candidates = sorted(raw_cols or rows[0])
    summaries, numeric_cols = [], []
    for col in candidates:
        if col not in rows[0]:
            raise ValueError("Unregistered exploratory column " + str(col))
        vals = [v for r in rows if (v := number(r[col])) is not None]
        if not vals:
            continue
        ordered = sorted(vals)
        q25, q75 = _quantile(ordered, 0.25), _quantile(ordered, 0.75)
        summaries.append({"column": col, "n": len(vals), "missing": len(rows) - len(vals),
                          "mean": mean(vals), "sd": stdev(vals) if len(vals) > 1 else None,
                          "median": median(vals), "min": ordered[0], "max": ordered[-1],
                          "q25": q25, "q75": q75, "iqr": q75 - q25})
        numeric_cols.append(col)
    correlations = []
    for a, b in combinations(numeric_cols[:10] if stats is not None else [], 2):
        paired_vals = [(va, vb) for r in rows
                       if (va := number(r[a])) is not None and (vb := number(r[b])) is not None]
        if len(paired_vals) >= 3:
            xs, ys = zip(*paired_vals)
            if len(set(xs)) > 1 and len(set(ys)) > 1:
                test = stats.pearsonr(xs, ys)
                correlations.append({"x": a, "y": b, "n": len(paired_vals),
                                     "r": float(test.statistic), "p": float(test.pvalue)})
    result.update(exploratory=True, columns=summaries, correlations=correlations,
                  estimate=summaries[0]["mean"] if summaries else None)
    result["warnings"].append("Exploratory summary only; findings are hypothesis-generating and not confirmatory.")


METHODS = {"describe": ("describe",), "group_compare": ("welch_t", "student_t", "mann_whitney",
           "anova", "welch_anova", "kruskal"), "paired_compare": ("paired_t", "wilcoxon"),
           "correlation": ("pearson", "spearman"), "ols": ("ols",), "categorical": ("fisher", "chi_square"),
           "exploratory": ("exploratory",)}


STATISTIC_LABELS = {
    "describe": "Mean", "exploratory": "Exploratory mean",
    "pearson": "Pearson r", "spearman": "Spearman rho",
    "welch_t": "Welch t", "student_t": "Student t", "mann_whitney": "Mann-Whitney U",
    "anova": "ANOVA F", "welch_anova": "Welch ANOVA F", "kruskal": "Kruskal-Wallis H",
    "paired_t": "Paired t", "wilcoxon": "Wilcoxon W", "fisher": "Fisher exact (odds ratio)",
    "chi_square": "Pearson chi-square", "ols": "OLS first slope (HC3)",
}
METHOD_KINDS = {method: kind for kind, methods in METHODS.items() for method in methods}


def normalize_order(spec, plan=None):
    """Resolve study design and endpoint aliases without changing the source plan."""
    order, plan = dict(spec), plan or {}
    def token(value):
        return str(value).strip().casefold().replace("-", "_").replace(" ", "_")
    supplied = [token(order[field]) for field in ("kind", "type") if field in order]
    methods = [token(order[field]) for field in ("method", "test") if field in order]
    if not supplied:
        supplied = [methods[0] if methods else "describe"]
    kinds = {METHOD_KINDS.get(name, name) for name in supplied}
    if len(kinds) != 1 or not kinds <= METHODS.keys():
        raise ValueError("Unknown or conflicting analysis type " + ", ".join(supplied))
    kind = kinds.pop()
    methods += [name for name in supplied if name in METHOD_KINDS]
    method = methods[0] if methods else METHODS[kind][0]
    if method not in METHODS[kind] or len(set(methods)) > 1:
        raise ValueError("Method incompatible with the study design " + str(methods))
    order.update(kind=kind, method=method)
    for canonical, aliases in (("x", ("x_col",)), ("y", ("y_col",)),
                               ("by", ("group_col", "group", "series", "hue", "color")),
                               ("value", ("outcome", "metric"))):
        for alias in aliases:
            if alias in order:
                order.setdefault(canonical, order[alias])
    wide = kind == "paired_compare" and "before" in order and "after" in order and "levels" not in order
    if kind == "correlation":
        if "value" in order:
            order.setdefault("y", order["value"])
    elif kind != "exploratory" and not wide:
        fallback = order.get("y", plan.get("value"))
        if fallback is not None:
            order.setdefault("value", fallback)
        if kind in ("group_compare", "paired_compare", "categorical") and plan.get("group") is not None:
            order.setdefault("by", plan["group"])
        if kind == "ols" and "x" in order:
            order.setdefault("terms", [order["x"]])
    return order


def required_columns(order):
    """Return the numeric endpoints and factor/ID columns needed by one normalized test."""
    kind = order["kind"]
    wide = kind == "paired_compare" and "before" in order and "after" in order and "levels" not in order
    try:
        if kind == "exploratory":
            numeric, labels = [], []
        elif kind == "correlation":
            numeric, labels = [order["x"], order["y"]], []
        elif kind == "categorical":
            numeric, labels = [], [order["by"], order["value"]]
        elif wide:
            numeric = [order["before"], order["after"]]
            labels = [order["subject"]] if order.get("subject") else []
        else:
            numeric = [order["value"]]
            if kind == "ols":
                if not isinstance(order["terms"], list):
                    raise ValueError("OLS terms must be a list of predictors")
                numeric += order["terms"]
            labels = [order["by"]] if kind in ("group_compare", "paired_compare") else []
            if kind == "paired_compare":
                labels.append(order["subject"])
    except KeyError as exc:
        raise ValueError(f"Missing {kind} field {exc.args[0]}") from exc
    if not all(isinstance(c, str) and c for c in numeric + labels):
        raise ValueError("Specify nonempty analysis column names")
    return numeric, labels


def _rank_scores(values):
    """Twice each centered midrank, exactly integral even with ties."""
    indices = sorted(range(len(values)), key=values.__getitem__)
    scores = [0] * len(values)
    start = 0
    while start < len(values):
        stop = start + 1
        while stop < len(values) and values[indices[stop]] == values[indices[start]]:
            stop += 1
        for i in indices[start:stop]:
            scores[i] = start + stop - len(values)
        start = stop
    return scores


def _exact_rank_p(x, y, observed):
    """Count labelled permutations by subset and integer score, including tied assignments."""
    states = {0: Counter({0: 1})}
    for a in x:
        following = {}
        for used, counts in states.items():
            for j, b in enumerate(y):
                if used & (1 << j):
                    continue
                target = following.setdefault(used | (1 << j), Counter())
                for score, count in counts.items():
                    target[score + a*b] += count
        states = following
    distribution = states[(1 << len(y)) - 1]
    return sum(count for score, count in distribution.items() if abs(score) >= abs(observed)) / math.factorial(len(y))


def correlation(x, y, method="spearman"):
    """Two-sided association with an exact finite permutation null for small rank samples."""
    method = method.strip().casefold()
    if method not in METHODS["correlation"] or len(x) != len(y):
        raise ValueError("Specify a correlation method and equal length samples")
    n = len(x)
    if n < 3 or len(set(x)) < 2 or len(set(y)) < 2:
        raise ValueError("Correlation needs at least three pairs and variation in both columns")
    if method == "spearman":
        a, b = _rank_scores(x), _rank_scores(y)
        dot = sum(i*j for i, j in zip(a, b))
        r = dot / math.sqrt(sum(i*i for i in a) * sum(j*j for j in b))
        if n <= 9:
            p, p_method = _exact_rank_p(a, b, dot), "exact_permutation"
        else:
            from scipy import stats
            t = abs(r) * math.sqrt((n-2) / ((1-r)*(1+r))) if abs(r) < 1 else math.inf
            p, p_method = float(2*stats.t.sf(t, n-2)), "asymptotic_t"
    else:
        from scipy import stats
        test = stats.pearsonr(x, y)
        r, p, p_method = float(test.statistic), float(test.pvalue), "pearson_beta"
    result = dict(estimate=r, statistic=r, p=p, p_method=p_method, ci=None)
    if n > 3:
        result["ci"] = ([r, r] if abs(r) >= 1 else
                        [math.tanh(z) for z in interval(math.atanh(r), 1 / math.sqrt(n - 3),
                                                       1.959963984540054)])
        result["ci_method"] = "fisher_z" if method == "pearson" else "fisher_z_approximate"
    return result


def analyze(rows, order, keys=None):
    """Select complete observations for each question. Paired n counts subjects."""
    order = normalize_order(order)
    kind, method = order["kind"], order["method"]
    numeric, labels = required_columns(order)
    if not rows or not set(numeric + labels) <= set(rows[0]):
        raise ValueError("No data or unregistered analysis columns")
    if keys is None:
        keys = list(range(1, len(rows) + 1))
    if len(keys) != len(rows):
        raise ValueError("The row count differs from the sample key count")
    valid, rejected = [], []
    for key, row in zip(keys, rows):
        bad = [c for c in labels if is_missing(row[c])] + [c for c in numeric if number(row[c]) is None]
        if bad:
            rejected.append({"key": key, "reason": "missing_or_invalid", "columns": bad})
        else:
            valid.append((key, row))
    n = len(valid)
    result = {"kind": kind, "method": method, "n": n, "member_keys": [k for k, row in valid],
              "original_n": len(rows), "unit": order.get("unit", ""),
              "source_columns": list(dict.fromkeys(numeric + labels)),
              "exclusions": rejected, "estimate": None, "p": None, "ci": None, "warnings": []}
    rows = [row for _, row in valid]
    try:
        import numpy as np
        from scipy import stats
    except ImportError:
        stats = None
    if stats is None and not (method == "spearman" and n <= 9):
        result["warnings"].append("NumPy and SciPy are unavailable. Inference requiring them was omitted.")
    if kind == "paired_compare":
        paired(result, valid, order, stats)
    elif not rows:
        result["warnings"].append("No complete records")
    elif kind == "exploratory":
        exploratory_summary(result, rows, order, stats)
        result["source_columns"] = [item["column"] for item in result["columns"]]
        if not result["columns"]:
            result["warnings"].append("No numeric observations are available")
    elif kind == "describe":
        summary = summarize([float(r[order["value"]]) for r in rows], stats)
        result.update(summary, estimate=summary["mean"])
    elif kind == "correlation":
        x, y = ([float(r[order[field]]) for r in rows] for field in ("x", "y"))
        if n < 3:
            result["warnings"].append("Correlation requires at least three complete observations")
        elif len(set(x)) < 2 or len(set(y)) < 2:
            result["warnings"].append("Zero variance in a correlation endpoint")
        elif stats is not None or (method == "spearman" and n <= 9):
            result.update(correlation(x, y, method))
    elif stats is not None:
        if kind == "group_compare":
            groups(result, rows, order, stats)
        elif kind == "categorical":
            categorical(result, rows, order, stats)
        elif kind == "ols":
            regression(result, rows, order, np, stats)
    estimable = result["estimate"] is not None if kind in ("describe", "exploratory") else result["p"] is not None
    if not estimable and not result["warnings"]:
        result["warnings"].append("Insufficient data, zero variance or a degenerate design prevents a valid p-value")
    result.update(status="ok" if estimable else "not_estimable",
                  reason=None if estimable else result["warnings"][-1],
                  requested_method=method, applied_method=method, primary_statistic_label=STATISTIC_LABELS[method],
                  primary_statistic=result.get("statistic", result["estimate"]),
                  primary_p_value=result["p"], excluded_n=len(rejected),
                  exclusion_reasons=dict(Counter(item["reason"] for item in rejected)))
    return result


if __name__ == "__main__":
    # Direct execution of a support module defaults to the read-only case survey.
    from map_feeds import discover, run_stage
    flags = sys.argv[1:] or ["--help"]
    if "--build" not in flags:
        flags = ["--inspect", *flags]
    run_stage(1, discover, flags)
