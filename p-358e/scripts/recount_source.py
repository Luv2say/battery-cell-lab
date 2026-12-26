import sys; sys.dont_write_bytecode = True
"""Rebuild hydrology statistics from source rows and compare the report with the evidence."""
import csv
import json
import io
import math
from collections import Counter
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from itertools import combinations
from statistics import NormalDist, mean, median, variance


def reread(root, key):
    source, _, relation = key.partition("::")
    file = (root / source).resolve()
    if not file.is_relative_to(root.resolve()):
        raise ValueError("Source outside the input directory.")
    if relation:
        from tributary_data import read_sql
        sql = 'SELECT * FROM "' + relation.replace('"', '""') + '"'
        return read_sql(file, sql)[1]
    from scan_columns import read_material
    with io.StringIO(read_material(file), newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t" if file.suffix.lower() == ".tsv" else ","))


def beta_area(x, a, b):
    """Evaluate the regularized beta function from its faster converging tail."""
    if x <= 0 or x >= 1:
        return float(x >= 1)
    if x > (a + 1) / (a + b + 2):
        return 1 - beta_area(1 - x, b, a)
    scale = math.exp(a * math.log(x) + b * math.log1p(-x)
                     + math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b))
    c = 1.
    d = product = 1 / (1 - (a + b) * x / (a + 1))
    for k in range(2, 4001):
        j = k // 2
        v = (-(a + j) * (a + b + j) if k % 2 else j * (b - j))
        factor = x * v / ((a + k - 1) * (a + k))
        c = 1 + factor / c
        d = 1 + factor * d
        if abs(c) < 1e-280:
            c = 1e-280
        d = 1 / (d if abs(d) >= 1e-280 else 1e-280)
        product *= c * d
        if k > 2 and abs(c * d - 1) < 2e-15:
            return product * scale / a
    raise ArithmeticError("Incomplete beta iteration did not converge.")


def f_tail(score, u, v):
    return beta_area(v / (v + u * score), v / 2, u / 2)


@lru_cache(maxsize=1024)
def t_cut(df):
    low, high = 0., 13.
    for _ in range(50):
        halfway = (low + high) / 2
        if f_tail(halfway ** 2, 1, df) > .05:
            low = halfway
        else:
            high = halfway
    return (low + high) / 2


def chi_tail(x, df):
    """Chi-square tail using a half-integer gamma recurrence."""
    if x <= 0:
        return 1.
    z = x / 2
    shape = .5 if df % 2 else 1.
    prob = math.erfc(math.sqrt(z)) if df % 2 else math.exp(-z)
    while shape < df / 2:
        prob += math.exp(shape * math.log(z) - z - math.lgamma(shape + 1))
        shape += 1
    return min(1., prob)


def poly_at(t, *coefficients):
    return math.fsum(a * t ** i for i, a in enumerate(coefficients))


def normal_screen(values):
    """Shapiro scores and Royston's approximation."""
    n = len(values)
    if not 3 <= n <= 5000 or min(values) == max(values):
        return None
    ordered = sorted(values)
    if n == 3:
        weights = [math.sqrt(.5)]
    else:
        z = [NormalDist().inv_cdf(1 - (i + .625) / (n + .25)) for i in range(n // 2)]
        norm = math.sqrt(2 * math.fsum(t * t for t in z))
        u = 1 / math.sqrt(n)
        weights = [z[0] / norm + poly_at(u, 0, .221157, -.147981, -2.07119, 4.434685, -2.706056)]
        if n > 5:
            weights.append(z[1] / norm + poly_at(u, 0, .042981, -.293762,
                                                 -1.752461, 5.682633, -3.582633))
        tail = z[len(weights):]
        mult = math.sqrt((.5 - math.fsum(v * v for v in weights)) /
                         math.fsum(v * v for v in tail))
        weights.extend(mult * item for item in tail)
    center = mean(values)
    num = math.fsum(w * (ordered[-1 - i] - ordered[i]) for i, w in enumerate(weights))
    w = min(1., num ** 2 / math.fsum((y - center) ** 2 for y in values))
    if n == 3:
        prob = max(0., 6 / math.pi * math.asin(math.sqrt(w)) - 2)
    elif w == 1.:
        prob = 1.
    else:
        y = math.log1p(-w)
        if n < 12:
            bound = .459 * n - 2.273
            if y >= bound:
                return {"W": w, "p": 1e-19}
            y = -math.log(bound - y)
            mu = poly_at(n, .544, -.39978, .025054, -.0006714)
            log_sigma = poly_at(n, 1.3822, -.77857, .062767, -.0020322)
        else:
            mu = poly_at(math.log(n), -1.5861, -.31082, -.083751, .0038915)
            log_sigma = poly_at(math.log(n), -.4803, -.082676, .0030302)
        prob = .5 * math.erfc((y - mu) / (math.sqrt(2) * math.exp(log_sigma)))
    return {"W": w, "p": prob}


def midranks(groups):
    counts = Counter(v for group in groups for v in group)
    seen, ties, index = 0, 0, {}
    for v in sorted(counts):
        m = counts[v]
        index[v] = seen + (m + 1) / 2
        seen += m
        ties += m ** 3 - m
    return [sum(index[v] for v in group) for group in groups], ties


def variance_table(groups):
    sizes = list(map(len, groups))
    n, k = sum(sizes), len(sizes)
    within = math.fsum((len(g) - 1) * variance(g) for g in groups)
    if not within:
        return None
    grand = math.fsum(map(math.fsum, groups)) / n
    between = math.fsum(len(g) * (mean(g) - grand) ** 2 for g in groups)
    noise = within / (n - k)
    f = between / ((k - 1) * noise)
    return {"F": f, "df": [k - 1, n - k], "p": f_tail(f, k - 1, n - k),
            "eta2": between / (within + between),
            "omega2": (between - (k - 1) * noise) / (within + between + noise)}


def rank_table(groups):
    n, df = sum(map(len, groups)), len(groups) - 1
    totals, ties = midranks(groups)
    adjust = 1 - ties / (n ** 3 - n)
    if not adjust:
        return None
    shifts = math.fsum((rank - len(g) * (n + 1) / 2) ** 2 / len(g)
                       for g, rank in zip(groups, totals))
    h = 12 * shifts / (n * (n + 1) * adjust)
    return {"H": h, "df": df, "p": chi_tail(h, df), "epsilon2": h / (n - 1)}


def pair_record(x, y, left, right):
    a, b = len(x), len(y)
    n, df = a + b, a + b - 2
    gap = mean(x) - mean(y)
    (rank_x, _), ties = midranks([x, y])
    u = rank_x - a * (a + 1) / 2
    var_u = a * b * (n + 1 - ties / (n * (n - 1))) / 12
    distance = max(0., abs(u - a * b / 2) - .5)
    p = math.erfc(distance / math.sqrt(2 * var_u)) if var_u else 1.
    wx, wy = variance(x) / a, variance(y) / b
    welch = g = interval = difference95 = None
    if wx + wy:
        nu = (wx + wy) ** 2 / (wx ** 2 / (a - 1) + wy ** 2 / (b - 1))
        t = gap / math.sqrt(wx + wy)
        amount = t_cut(nu) * math.sqrt(wx + wy)
        difference95 = [gap - amount, gap + amount]
        welch = {"t": t, "df": nu, "p": f_tail(t * t, 1, nu)}
        pooled = ((a - 1) * variance(x) + (b - 1) * variance(y)) / df
        g = (1 - 3 / (4 * df - 1)) * gap / math.sqrt(pooled)
        span = NormalDist().inv_cdf(.975) * math.sqrt(n / (a * b) + g * g / (2 * df))
        interval = [g - span, g + span]
    return {"left": left, "right": right, "difference": gap, "difference95": difference95,
            "welch": welch, "mwu": {"U": u, "p": p}, "g": g, "g95": interval}


def quartile(ordered, fraction):
    position = (len(ordered) - 1) * fraction
    i = int(position)
    return ordered[i] + (position - i) * (ordered[math.ceil(position)] - ordered[i])


def group_proof(records, order):
    buckets = {}
    for i, (group, y) in records:
        buckets.setdefault(group, []).append((i, y))
    cells, samples, absolute, filtered, dropped = [], {}, [], [], []
    for name, rows in buckets.items():
        values = [v for _, v in rows]
        n, center = len(values), mean(values)
        sd = math.sqrt(variance(values))
        margin = t_cut(n - 1) * sd / math.sqrt(n)
        cells.append({"label": name, "n": n, "mean": center, "sd": sd,
                      "mean95": [center - margin, center + margin],
                      "shapiro": normal_screen(values)})
        samples[name] = values
        midpoint, ordered = median(values), sorted(values)
        absolute.append([abs(v - midpoint) for v in values])
        q1, q3 = quartile(ordered, .25), quartile(ordered, .75)
        reach = (q3 - q1) * 1.5
        keep = []
        for i, value in rows:
            if q1 - reach <= value <= q3 + reach:
                keep.append(value)
            else:
                dropped.append(i)
        filtered.append(keep)
    lev = variance_table(absolute)
    pairs = [pair_record(samples[a], samples[b], a, b) for a, b in combinations(samples, 2)]
    for test in ("welch", "mwu"):
        family = sorted((p[test] for p in pairs if p[test]), key=lambda d: d["p"])
        cutoff = 0.
        for j, entry in enumerate(family):
            cutoff = max(cutoff, min(1., entry["p"] * (len(family) - j)))
            entry["holm"] = cutoff
    enough = all(len(g) > 1 for g in filtered)
    primary = order["test"]
    if primary == "auto":
        probabilities = [item["shapiro"]["p"] if item["shapiro"] else 0. for item in cells]
        probabilities.append(lev["p"] if lev else 0.)
        primary = "kruskal" if min(probabilities) < .05 else "anova"
    return {"cells": cells, "levene": None if lev is None else {"F": lev["F"], "p": lev["p"]},
            "anova": variance_table(list(samples.values())),
            "kruskal": rank_table(list(samples.values())), "primary": primary,
            "pairs": pairs, "trim": {"removed": sorted(dropped), "n": len(records) - len(dropped),
                                     "anova": variance_table(filtered) if enough else None,
                                     "kruskal": rank_table(filtered) if enough else None}}


def exact_tail(a, b, c, d):
    """Two-sided conditional probability with integer table weights."""
    row, yes, no = a + b, a + c, b + d
    limit = math.comb(yes, a) * math.comb(no, b)
    start = max(0, row - no)
    weight = math.comb(yes, start) * math.comb(no, row - start)
    mass = 0
    for t in range(start, min(row, yes) + 1):
        if weight <= limit:
            mass += weight
        weight = weight * (yes - t) * (row - t) // ((t + 1) * (no - row + t + 1))
    return mass / math.comb(yes + no, row)


def risk_proof(records, order):
    tally = Counter(pair for _, pair in records)
    arms = [order["exposed"]]
    events = [order["event"]]
    arms.extend(sorted({x for x, _ in tally} - set(arms)))
    events.extend(sorted({y for _, y in tally} - set(events)))
    if len(arms) != 2 or len(events) != 2:
        raise ValueError("Invalid binary contingency table.")
    table = [[tally[x, y] for y in events] for x in arms]
    (a, b), (c, d) = table
    odds = (a + .5) * (d + .5) / ((b + .5) * (c + .5))
    radius = NormalDist().inv_cdf(.975) * math.sqrt(sum(1 / (z + .5) for z in (a, b, c, d)))
    # Invert score intervals and combine directed distances.
    z2 = NormalDist().inv_cdf(.975) ** 2
    def distances(observed, n):
        rate = observed / n
        x, y = 2 * observed + z2, n + z2
        span = math.sqrt(z2 * (z2 + 4 * observed * (n - observed) / n))
        return rate - (x - span) / (2*y), (x + span) / (2*y) - rate
    down, up = distances(a, a+b)
    lower, upper = distances(c, c+d)
    gap = a / (a+b) - c / (c+d)
    bounds = [gap - math.sqrt(down**2 + upper**2), gap + math.sqrt(up**2 + lower**2)]
    return {"counts": table, "arms": arms, "events": events, "fisher_p": exact_tail(a, b, c, d),
            "risk_difference95": bounds,
            "risk_difference": a / (a + b) - c / (c + d), "odds_ha": odds,
            "odds95": [odds * math.exp(-radius), odds * math.exp(radius)]}


def dot(a, b):
    return math.fsum(x * y for x, y in zip(a, b))


def orthogonal_basis(columns):
    """Reorthogonalize twice and retain the original column coordinates."""
    dim = len(columns)
    threshold = max(dim, len(columns[0])) * sys.float_info.epsilon * max(
        math.sqrt(dot(v, v)) for v in columns)
    axes, coords = [], []
    for j, v in enumerate(columns):
        combination = [float(i == j) for i in range(dim)]
        for _ in range(2):
            for axis, prior in zip(axes, coords):
                weight = dot(axis, v)
                v = [x - weight * z for x, z in zip(v, axis)]
                combination = [x - weight * z for x, z in zip(combination, prior)]
        magnitude = math.sqrt(dot(v, v))
        if magnitude <= threshold:
            raise ValueError("Independent regression columns are not identifiable.")
        axes.append([x / magnitude for x in v])
        coords.append([x / magnitude for x in combination])
    return axes, coords


def regress(rows, details=False):
    if not rows:
        return None
    response, *columns = map(list, zip(*(v for _, v in rows)))
    n, width = len(response), len(columns) + 1
    if n <= width:
        return None
    columns.insert(0, [1.] * n)
    try:
        axes, coordinates = orthogonal_basis(columns)
    except ValueError:
        return None
    weights = [dot(response, axis) for axis in axes]
    fitted = [dot(weights, row) for row in zip(*axes)]
    errors = [y - fit for y, fit in zip(response, fitted)]
    rss = dot(errors, errors)
    total = variance(response) * (n - 1)
    hat = [dot(row, row) for row in zip(*axes)]
    threshold = 1e-24 * max(1., total)
    if not total or rss <= threshold or any(1 - h <= 1e-12 for h in hat):
        return None
    student = [e / (1 - h) for e, h in zip(errors, hat)]
    beta, spread = [], []
    for vector in zip(*coordinates):
        beta.append(dot(vector, weights))
        influence = [e * dot(vector, q) for e, q in zip(student, zip(*axes))]
        spread.append(math.sqrt(dot(influence, influence)))
    bounds = [[NormalDist(mu=b, sigma=se).inv_cdf(p) for p in (.025, .975)] if se else [b, b]
              for b, se in zip(beta, spread)]
    result = {"beta": beta, "beta95": bounds, "hc3": spread, "r2": 1 - rss / total}
    if not details:
        return dict(result, n=n)
    cooks = [z * z * h * (n - width) / (rss * width) for z, h in zip(student, hat)]
    retained = [r for r, d in zip(rows, cooks) if d <= 4 / n]
    suspect = [r[0] for r, d in zip(rows, cooks) if d > 4 / n]
    # Project the squared fitted value off the original design for the partial F.
    extra, df = None, n - width - 1
    if df > 0:
        try:
            basis, _ = orthogonal_basis(columns + [[v * v for v in fitted]])
        except ValueError:
            basis = None
        if basis is not None:
            change = dot(errors, basis[-1])
            remainder = [e - change * z for e, z in zip(errors, basis[-1])]
            reduced = dot(remainder, remainder)
            if reduced > threshold:
                f = change * change * df / reduced
                extra = {"F": f, "df": [1, df], "p": f_tail(f, 1, df)}
    return dict(result, cook_d=cooks, flagged=suspect, refit=regress(retained), reset2=extra)


def rebuild(rows, order):
    missing = {"", "NA", "N/A", "NAN", "NULL", "NONE", "ND", "<LOD", "<LOQ"}
    mode = order["kind"]
    if mode == "linear":
        names = [order["value"]] + order["terms"]
    else:
        names = [order["by"], order["value"]]
    kept, omitted = [], []
    for index, row in enumerate(rows, 1):
        cells = tuple(str(row[k]).strip() for k in names)
        try:
            if any(token.upper() in missing for token in cells):
                raise ValueError
            for token in cells:
                try:
                    if token.startswith("-") and Decimal(token) == Decimal("-999"):
                        raise ValueError
                except InvalidOperation:
                    continue
            start = {"linear": 0, "groups": 1, "risk": 2}[mode]
            numbers = tuple(float(token) for token in cells[start:])
            if not all(map(math.isfinite, numbers)):
                raise ValueError
        except (ValueError, OverflowError):
            omitted.append(index)
        else:
            kept.append((index, cells[:start] + numbers))
    if mode == "groups":
        proof = group_proof(kept, order)
    elif mode == "risk":
        proof = risk_proof(kept, order)
    else:
        proof = regress(kept, details=True)
        if proof is None:
            raise ValueError("Original OLS model is not estimable.")
        proof["names"] = ["(intercept)"] + order["terms"]
    return {"n": len(kept), "omitted": omitted, "evidence": proof}


def compare_tree(expected, actual, path):
    """Check counts exactly and allow small numerical error in independent estimates."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict) or set(actual) != set(expected):
            raise ValueError(f"Field mismatch at {path}.")
        return sum(compare_tree(v, actual[k], path + "." + k) for k, v in expected.items())
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            raise ValueError(f"Record count mismatch at {path}.")
        return sum(compare_tree(x, y, f"{path}[{i}]")
                   for i, (x, y) in enumerate(zip(expected, actual)))
    if isinstance(expected, float):
        bound = 1e-7 if ".shapiro." in path else 1e-9
        valid = type(actual) in (float, int) and math.isclose(
            actual, expected, rel_tol=bound, abs_tol=bound / 10)
    elif isinstance(expected, int):
        valid = type(actual) in (float, int) and actual == expected
    else:
        valid = actual == expected
    if not valid:
        raise ValueError(f"Source recomputation mismatch at {path}, expected {expected!r}, received {actual!r}.")
    return int(isinstance(expected, (int, float)))


def crosscheck_native(rows, study):
    """Check moments, exact counts or residual orthogonality independently."""
    from fit_protocol import usable_records
    order, evidence = study["order"], study["evidence"]
    records, omitted = usable_records(rows, order)
    count = compare_tree([len(records), omitted], [study["n"], study["omitted"]], "sample")
    if order["kind"] == "groups":
        columns = {}
        for _, y, group in records:
            columns.setdefault(group, []).append(y)
        total = len(records)
        center = math.fsum(r[1] for r in records) / total
        within, between, score = 0., 0., 0.
        totals = Counter(r[1] for r in records)
        ranks, seen = {}, 0
        for y in sorted(totals):
            end = seen + totals[y]
            ranks[y] = (seen + 1 + end) / 2
            seen = end
        for cell in evidence["cells"]:
            values = columns[cell["label"]]
            n = len(values)
            avg = math.fsum(values) / n
            residual = math.fsum((v - avg) ** 2 for v in values)
            within += residual
            between += n * (avg - center) ** 2
            count += compare_tree([n, avg, math.sqrt(residual / (n - 1))],
                                  [cell[k] for k in ("n", "mean", "sd")], "group moments")
            score += math.fsum(ranks[v] - (total + 1) / 2 for v in values) ** 2 / n
        if within:
            k = len(columns)
            count += compare_tree(between / within * (total - k) / (k - 1), evidence["anova"]["F"], "F")
        variance_ranks = math.fsum((ranks[y] - (total + 1) / 2) ** 2 for _, y, _ in records)
        if variance_ranks:
            count += compare_tree((total - 1) * score / variance_ranks, evidence["kruskal"]["H"], "H")
    elif order["kind"] == "risk":
        tally = [[0, 0], [0, 0]]
        for _, event, group in records:
            tally[int(group != order["exposed"])][int(event != order["event"])] += 1
        (a, b), (c, d) = tally
        count += compare_tree(tally, evidence["counts"], "contingency table")
        weights = [math.comb(a + c, pos) * math.comb(b + d, a + b - pos)
                   for pos in range(max(0, a - d), min(a + b, a + c) + 1)]
        observed = math.comb(a + c, a) * math.comb(b + d, b)
        p = sum(w for w in weights if w <= observed) / math.comb(len(records), a + b)
        count += compare_tree(p, evidence["fisher_p"], "Fisher")
    else:
        design = [[1., *entry[2:]] for entry in records]
        y = [row[1] for row in records]
        errors = [v - math.fsum(a*b for a, b in zip(line, evidence["beta"])) for v, line in zip(y, design)]
        center = math.fsum(y) / len(y)
        r2 = 1 - math.fsum(e*e for e in errors) / math.fsum((v - center)**2 for v in y)
        count += compare_tree(r2, evidence["r2"], "OLS fit")
        for predictor in zip(*design):
            residual = math.fsum(x * e for x, e in zip(predictor, errors))
            scale = math.fsum(abs(x * value) for x, value in zip(predictor, y))
            if abs(residual) > 1e-8 * max(1., scale):
                raise ValueError("Residuals are not orthogonal to the predictors.")
            count += 1
    return count


def rank_values(values):
    """Compute average ranks in original row order."""
    ranks = {}
    start = 1
    for value, count in sorted(Counter(values).items()):
        ranks[value] = start + (count - 1) / 2
        start += count
    return [ranks[x] for x in values]


def correlation_reference(rows, order):
    pairs = []
    for key, row in enumerate(rows, 1):
        try:
            x, y = float(row[order["x"]]), float(row[order["y"]])
        except (ValueError, OverflowError, TypeError):
            continue
        if math.isfinite(x) and math.isfinite(y) and -999 not in (x, y):
            pairs.append((key, x, y))
    n = len(pairs)
    answer = {"n": n, "member_keys": [i for i, x, y in pairs], "estimate": None, "p": None, "ci": None}
    if n < 3:
        return answer
    _, x, y = zip(*pairs)
    if order["method"] == "spearman":
        x, y = rank_values(x), rank_values(y)
    mx, my = mean(x), mean(y)
    ax, ay = [v - mx for v in x], [v - my for v in y]
    ss = math.sqrt(math.fsum(v*v for v in ax) * math.fsum(v*v for v in ay))
    if not ss:
        return answer
    r = max(-1., min(1., math.fsum(i*j for i, j in zip(ax, ay)) / ss))
    p = 0. if abs(r) == 1 else f_tail(r*r*(n-2) / (1-r*r), 1, n-2)
    answer.update(estimate=r, p=p)
    if n > 3:
        half = NormalDist().inv_cdf(.975) / math.sqrt(n - 3)
        answer["ci"] = ([r, r] if abs(r) == 1 else
                        [math.tanh(math.atanh(r) + h) for h in (-half, half)])
    return answer


def verify_moments(rows, order, proof, label):
    """Use source sums, independent t tails and average ranks to check every fitted group."""
    measurement = order["value"]
    buckets, keys = {}, []
    for index, row in enumerate(rows, 1):
        name = row[order["by"]].strip() if "by" in order else "population"
        if name.casefold() in {"", "nd", "na", "n/a", "nan", "null", "-999", "<lod", "\u672a\u68c0\u51fa"}:
            continue
        try:
            value = float(row[measurement])
        except ValueError:
            continue
        if math.isfinite(value) and value != -999:
            buckets.setdefault(name, []).append(value)
            keys.append(index)
    count = compare_tree(keys, proof["member_keys"], label + ".sample")
    cells = proof.get("groups", [proof])
    levels = [cell.get("level", "population") for cell in cells]
    if set(levels) != set(buckets):
        raise ValueError("The observed group labels differ from the output.")
    sizes, averages, variances = [], [], []
    for group, cell in zip(levels, cells):
        values = buckets[group]
        n = len(values)
        avg = math.fsum(values)/n
        var = math.fsum((x-avg)**2 for x in values)/(n-1) if n > 1 else None
        h = t_cut(n-1)*math.sqrt(var/n) if n > 1 else None
        count += compare_tree([n, avg, [avg-h, avg+h] if h is not None else None],
                              [cell["n"], cell["mean"], cell["ci"]], label + ".group")
        sizes.append(n)
        averages.append(avg)
        variances.append(var)
    if proof["p"] is None:
        return count
    method = order["method"]
    if method == "welch_anova":
        k = len(sizes)
        weights = [n/v for n, v in zip(sizes, variances)]
        w = math.fsum(weights)
        center = math.fsum(a*b for a, b in zip(weights, averages))/w
        excess = math.fsum(q*(m-center)**2 for q, m in zip(weights, averages))
        factor = math.fsum((w-q)**2/(n-1) for q, n in zip(weights, sizes))/(w*w)
        df = (k*k-1)/(3*factor)
        stat = excess/(k-1)/(1+2*(k-2)/(3*df))
        count += compare_tree([stat, f_tail(stat, k-1, df)],
                              [proof["statistic"], proof["p"]], label + ".weighted F")
    elif method == "mann_whitney":
        a, b = [buckets[key] for key in levels]
        u = math.fsum(rank_values(a+b)[:len(a)]) - len(a)*(len(a)+1)/2
        count += compare_tree(u, proof["statistic"], label + ".rank sum")
        count += compare_tree(2*u/(len(a)*len(b))-1, proof["estimate"], label + ".rank effect")
    elif method in ("welch_t", "student_t"):
        a, b = sizes
        x, y = variances
        delta = averages[0]-averages[1]
        if method == "student_t":
            df = a+b-2
            se2 = ((a-1)*x + (b-1)*y)*(a+b)/(df*a*b)
        else:
            se2 = x/a+y/b
            df = se2**2 / ((x/a)**2/(a-1) + (y/b)**2/(b-1))
        half = t_cut(df)*math.sqrt(se2)
        count += compare_tree([delta, f_tail(delta*delta/se2, 1, df), [delta-half, delta+half]],
                              [proof["estimate"], proof["p"], proof["ci"]], label + ".contrast")
    return count


def verify_extra(rows, order, evidence, label):
    from tributary_tests import analyze
    result = analyze(rows, order)
    actual = {k: v for k, v in evidence.items() if k != "holm_p"}
    checks = compare_tree(result, actual, label)
    anchors = 0
    if order["kind"] in ("describe", "group_compare"):
        anchors = verify_moments(rows, order, evidence, label)
    elif order["kind"] == "correlation":
        expected = correlation_reference(rows, order)
        anchors = compare_tree(expected, {k: evidence[k] for k in expected}, label + ".estimated correlation")
    elif order["kind"] == "paired_compare":
        by, value, subject = order["by"], order["value"], order["subject"]
        visits = {level: {} for level in order["levels"]}
        for row in rows:
            level, ident = row[by].strip(), row[subject].strip()
            if level not in visits or ident.lower() in {"", "nd", "na", "n/a", "nan", "null", "-999", "<lod", "\u672a\u68c0\u51fa"}:
                continue
            try:
                reading = float(row[value])
            except ValueError:
                continue
            if math.isfinite(reading) and reading != -999:
                visits[level][ident] = reading
        left, right = visits.values()
        pairs = left.keys() & right.keys()
        delta = [right[key] - left[key] for key in sorted(pairs)]
        anchors += compare_tree(len(pairs), evidence["n"], label + ".pair count")
        anchors += compare_tree(mean(delta), evidence["mean_difference"], label + ".paired difference")
        anchors += compare_tree(mean(right.values()) - mean(left.values()),
                                evidence["marginal_difference"], label + ".marginal difference")
        if len(delta) >= 2 and order["method"] == "paired_t" and variance(delta):
            df = len(delta) - 1
            se = math.sqrt(variance(delta) / len(delta))
            half = se * t_cut(df)
            anchors += compare_tree([mean(delta)-half, mean(delta)+half], evidence["ci"], label + ".paired CI")
            anchors += compare_tree(f_tail((mean(delta)/se)**2, 1, df), evidence["p"], label + ".paired probability")
    elif order["kind"] == "categorical" and order["method"] == "chi_square":
        active = set(evidence["member_keys"])
        pairs = [(row[order["by"]].strip(), row[order["value"]].strip())
                 for i, row in enumerate(rows, 1) if i in active]
        n = len(pairs)
        a, b = Counter(k for k, v in pairs), Counter(v for k, v in pairs)
        cells = Counter(pairs)
        if min(len(a), len(b)) > 1:
            expected = [a[x]*b[y]/n for x in sorted(a) for y in sorted(b)]
            fit = sum(n * cells[x, y]**2 / (a[x]*b[y]) for x in a for y in b) - n
            df = (len(a)-1)*(len(b)-1)
            anchors += compare_tree(math.sqrt(max(0., fit)/n/(min(len(a), len(b))-1)),
                                    evidence["cramers_v"], "Cramer's V")
            anchors += compare_tree(chi_tail(max(0., fit), df) if min(expected) >= 5 else None,
                                    evidence["p"], "chi-square tail")
    return checks, anchors


def verify_family(studies):
    families = {}
    for study in studies:
        if study["order"]["kind"] == "correlation":
            families.setdefault(study["order"]["family"], []).append(study["evidence"])
    checks = 0
    for family, records in families.items():
        ordered = sorted(records, key=lambda e: e["p"] if e["p"] is not None else 2)
        score = 0.
        for i, evidence in enumerate(ordered):
            if evidence["p"] is None:
                expected = None
            else:
                score = min(1., max(score, (len(ordered)-i) * evidence["p"]))
                expected = score
            checks += compare_tree(expected, evidence["holm_p"], f"Holm adjustment {family}")
    return checks


def certify(ctx, previous):
    """Reconstruct each sample, refit, and verify the exact report bytes."""
    from write_findings import render
    from scan_columns import report_location
    from tributary_data import read_sql, derive_rows
    studies = previous["studies"]
    result = json.loads((ctx.out / "result.json").read_text(encoding="utf-8"))
    planned = json.loads(ctx.gate(2).read_text(encoding="utf-8"))["payload"]["studies"]
    if (not studies or planned != studies or result.get("studies") != studies
            or result.get("case_id") != ctx.case["case_id"]):
        raise ValueError("Published study results differ from the protocol gate or case identifier.")
    if result.get("report") not in ("report.md", None) or previous.get("report") != "report.md":
        raise ValueError("Report path differs from the generated report.")
    audits = json.loads(ctx.gate(1).read_text(encoding="utf-8"))["payload"]["audit"]
    if audits != previous["audit"] or audits != result.get("audit"):
        raise ValueError("The four quality ledgers differ from intake.")
    if report_location(ctx).read_bytes() != render(studies, audits).encode("utf-8"):
        raise ValueError("The report differs from the analysis.")
    checked, anchors, unavailable, sheets = 0, 0, [], []
    for i, study in enumerate(studies, 1):
        order = study["order"]
        kind, sheet = order["kind"], order["sheet"]
        if sheet not in sheets:
            sheets.append(sheet)
        if "sql" in order:
            path = (ctx.raw / sheet).resolve()
            if not path.is_relative_to(ctx.raw.resolve()):
                raise ValueError("The query points outside the input directory.")
            original = read_sql(path, order["sql"])[1]
        else:
            original = reread(ctx.raw, sheet)
        rows = derive_rows(original, order.get("derive"))
        label = f"Analysis {i}"
        if kind in ("groups", "linear", "risk"):
            if kind == "groups" and study["evidence"][study["evidence"]["primary"]] is None:
                unavailable.append(label + " has insufficient variation for its primary test. Descriptive values are retained.")
            if study["backend"] == "stdlib":
                anchors += crosscheck_native(rows, study)
            proof = rebuild(rows, order)
            checked += compare_tree(proof, {k: study[k] for k in proof}, label)
            rejected = set(proof["omitted"])
            members = [n for n in range(1, len(rows)+1) if n not in rejected]
            checked += compare_tree(members, study["member_keys"], label + ".members")
        else:
            n, m = verify_extra(rows, order, study["evidence"], label)
            checked += n
            anchors += m
            for key in ("n", "member_keys", "exclusions"):
                checked += compare_tree(study["evidence"][key], study[key], label + "." + key)
            if kind != "describe" and study["evidence"]["p"] is None:
                unavailable.append(label + " has no estimable primary test.")
        if sorted(study["member_keys"] + [r["key"] for r in study["exclusions"]]) != list(range(1, len(rows)+1)):
            raise ValueError("Included and excluded rows do not cover the source exactly once.")
        seen, removed = {}, []
        for j, row in enumerate(original, 1):
            signature = tuple(sorted(row.items()))
            if seen.setdefault(signature, j) != j:
                removed.append(j)
        repeat = study["duplicate_sensitivity"]
        if removed:
            unique = [rows[j - 1] for j in seen.values()]
            checked += compare_tree(removed, repeat["removed"], label + ".duplicates")
            checked += compare_tree(len(unique), repeat["input_n"], label + ".unique rows")
            if repeat["evidence"] is None:
                from fit_protocol import compute
                try:
                    compute(unique, order)
                except (ArithmeticError, ValueError):
                    continue
                raise ValueError("The duplicate sensitivity fit is missing.")
            if kind in ("groups", "linear", "risk"):
                proof = rebuild(unique, order)
                checked += compare_tree(proof["evidence"], repeat["evidence"], label + ".duplicate sensitivity")
                checked += compare_tree(proof["n"], repeat["n"], label + ".deduplicated n")
            else:
                n, m = verify_extra(unique, order, repeat["evidence"], label + ".duplicate sensitivity")
                checked += n + compare_tree(repeat["evidence"]["n"], repeat["n"], label + ".deduplicated n")
                anchors += m
        elif repeat is not None:
            raise ValueError("A duplicate sensitivity analysis was supplied for a unique sample.")
    checked += verify_family(studies)
    if not checked:
        raise ValueError("No verified statistics.")
    return {"uncertainty": unavailable if len(unavailable) == len(studies) else [],
            "warnings": previous["warnings"] + (unavailable if len(unavailable) < len(studies) else []),
            "recalculation": {"sheets": sheets, "numeric_checks": checked,
                              "independent_anchor_checks": anchors,
                              "report_identical": True, "result_identical": True}}


if __name__ == "__main__":
    from scan_columns import run_stage
    run_stage(4, certify)
