import sys; sys.dont_write_bytecode = True

import itertools
import json
import math
import re
import warnings

from scan_columns import fetch_tables, read_json, run_stage
from tributary_data import DataIssue, filter_rows, is_absent as absent, numeric_part, study_units


METHOD_ALIASES = {
    name: method
    for method, names in {
        "welch_t": "t_test ttest ttest_ind welch welch_t_test",
        "student_t": "student_t_test pooled_t", "mann_whitney": "mann_whitney_u mwu rank_sum",
        "anova": "oneway_anova one_way_anova f_test", "kruskal": "kruskal_wallis kruskal-wallis kw",
        "paired_t": "paired_t_test ttest_rel", "wilcoxon": "wilcoxon_signed_rank signed_rank",
        "pearson": "pearson_r pearsonr", "spearman": "spearman_r spearmanr",
        "chi_square": "chi2 chisq chi_squared", "fisher": "fisher_exact",
        "ols": "linear_regression lm hc3", "describe": "summary descriptives",
    }.items() for name in names.split()
}


def canonical(value):
    name = str(value).strip().lower()
    return METHOD_ALIASES.get(name, name)


def check_design(spec):
    if spec.get("alternative", "two-sided") != "two-sided":
        raise ValueError("Only two-sided comparisons are supported.")
    dependent = ("paired", "cluster", "clusters", "cluster_by", "repeated",
                 "repeated_measures", "subject_id")
    if (any(spec.get(k) for k in dependent) or spec.get("weights") is not None
            or spec.get("design", "independent") != "independent"):
        raise ValueError("Paired, clustered, repeated measures or weighted samples require their declared design.")
    if spec.get("confidence", .95) != .95 or spec.get("confidence_level", .95) != .95:
        raise ValueError("Only 95% intervals are supported.")


def exploration(sheets, profiles):
    """Choose by column order and data quality, never by significance."""
    from tributary_tests import number
    groups, associations, descriptions = [], [], []
    for key, rows in sheets.items():
        columns = profiles[key]["columns"]
        identifier = re.compile(r"\u7f16\u53f7|\u5e8f\u53f7|\u7f16\u7801|\u6837\u54c1\u53f7|\u74f6\u53f7|\u65e5\u671f|\u65f6\u95f4|\u7ad9\u53f7|\u7ad9\u70b9|\u65ad\u9762|\u6279\u6b21|"
                                r"(?:^|[_ .-])(?:id|code|no|index|row|sample|station|site|bottle|batch|date|time)"
                                r"(?:$|[_ .-])|(?:sample|station|bottle|site)(?:id|code|no)$", re.I)
        values = [k for k, col in columns.items() if col["kind"] == "number" and not identifier.search(k)
                  and col["distinct"] > 1 and col["n_numeric"] >= 3]
        if not values:
            continue
        # Request order follows the original column sequence, even when a gate was key-sorted.
        values = [name for name in (rows[0] if rows else []) if name in values]
        if not values:
            continue
        descriptions.append({"kind": "describe", "sheet": key, "value": values[0], "exploratory": True})
        readings = {name: [number(numeric_part(row[name])) for row in rows] for name in values}
        for field in rows[0]:
            col = columns[field]
            if col["kind"] not in ("code", "text") or not 2 <= col["distinct"] <= 12:
                continue
            for y in values:
                count = {}
                for row, reading in zip(rows, readings[y]):
                    label = row[field].strip()
                    if not absent(label) and reading is not None:
                        count[label] = count.get(label, 0) + 1
                if len(count) >= 2 and min(count.values()) >= 2:
                    groups.append({"kind": "groups", "sheet": key, "by": field, "value": y,
                                   "test": "auto", "exploratory": True})
                    if len(groups) >= 24:
                        return groups
        for x, y in itertools.combinations(values, 2):
            if len(associations) >= 24:
                break
            paired = [(a, b) for a, b in zip(readings[x], readings[y]) if a is not None and b is not None]
            if len(paired) >= 3 and all(len(set(col)) > 1 for col in zip(*paired)):
                associations.append({"kind": "correlation", "method": "spearman", "sheet": key,
                                     "x": x, "y": y, "exploratory": True})
    if groups or associations:
        return (groups + associations)[:24]
    if descriptions:
        return descriptions[:1]
    raise ValueError("No varying measurements for exploration. Check column_roles and the protocol.")


def materialize(ctx, sheets, plan, raw):
    """Apply read-only SQL and calculate derived columns on an analysis copy."""
    from tributary_data import derive_rows, read_sql
    sheet = next((spec[key] for spec in (raw, plan) for key in ("sheet", "dataset", "source", "file", "data")
                  if key in spec), None)
    sql = raw.get("sql", plan.get("sql"))
    derive = raw.get("derive", plan.get("derive"))
    if sql is not None:
        owners = {key.split("::", 1)[0] for key in sheets if "::" in key}
        if sheet is None and len(owners) == 1:
            sheet = next(iter(owners))
        if not isinstance(sheet, str) or sheet.split("::", 1)[0] not in owners:
            raise ValueError("The query must reference a registered SQLite file.")
        sheet = sheet.split("::", 1)[0]
        _, rows = read_sql(ctx.raw / sheet, sql)
    else:
        if sheet is None and len(sheets) == 1:
            sheet = next(iter(sheets))
        if sheet not in sheets:
            raise ValueError(f"Specify one source table, received {sheet!r}.")
        rows = sheets[sheet]
    if not rows:
        raise ValueError("The table or query has no records.")
    config = {"sheet": sheet}
    if sql is not None:
        config["sql"] = sql
    if derive is not None:
        config["derive"] = derive
    return config, rows, derive_rows(rows, derive) if derive is not None else rows


def requested_orders(ctx, sheets, profiles):
    manifest = ctx.case
    script = manifest.get("protocol", manifest.get("analysis_plan", manifest.get("analysisPlan",
                          manifest.get("analyses"))))
    specified = any(k in manifest for k in ("protocol", "analysis_plan", "analysisPlan", "analyses"))
    if (ctx.work / "protocol.json").is_file():
        specified = True
        path = ctx.work / "protocol.json"
        ctx.watch(path)
        script = read_json(path)
    plan = dict(manifest)
    if isinstance(script, dict):
        plan.update(script)
        if any(key in script for key in ("protocol", "analyses", "questions")):
            check_design(script)
            script = script.get("protocol", script.get("analyses", script.get("questions")))
        elif any(key in script for key in ("kind", "type", "method", "test", "value", "y", "metric")):
            script = [script]
        else:
            script = None
    ctx.plan = plan
    implicit = not specified and getattr(ctx, "build", False) and plan.get("auto_explore") is not False
    if script == "auto" or (script is None and (implicit or plan.get("auto_explore") is True
                                                or plan.get("mode") in ("auto", "explore"))):
        profiles = {name: dict(profile, columns={column: dict(attributes) for column, attributes
                                                  in profile["columns"].items()}) for name, profile in profiles.items()}
        for name, info in profiles.items():
            for column, role in info.get("column_roles", {}).items():
                info["columns"][column]["kind"] = {"identifier": "identifier", "group": "code",
                                                   "categorical": "text", "measurement": "number"}.get(role, role)
        script = exploration(sheets, profiles)
    if not isinstance(script, list) or not script:
        raise ValueError("Declare protocol or enable auto_explore for an exploratory screen.")
    ids = set()
    for ordinal, raw in enumerate(script, 1):
        if not isinstance(raw, dict):
            raise ValueError("Each analysis must be a JSON object.")
        mode = canonical(raw.get("kind", raw.get("type", "")))
        method = canonical(raw.get("test", raw.get("method", "")))
        preset = {"anova": "groups", "kruskal": "groups", "kruskal_wallis": "groups",
                  "welch_t": "group_compare", "student_t": "group_compare",
                  "mann_whitney": "group_compare", "welch_anova": "group_compare",
                  "pearson": "correlation", "spearman": "correlation",
                  "paired_t": "paired_compare", "wilcoxon": "paired_compare", "chi_square": "categorical"}
        if not mode and not method and any(k in raw for k in ("value", "y", "metric", "target", "outcome")):
            mode = "describe"
        if mode == "auto" or (method == "auto" and not mode):
            mode, method = "groups", "auto"
        if not mode and method in ("describe", "ols", "fisher"):
            mode = method
        if mode in preset:
            if method and method != mode:
                raise ValueError("Conflicting primary tests.")
            method, mode = mode, preset[mode]
        elif not mode and method in preset:
            mode = preset[method]
        if mode in ("paired", "paired_compare"):
            if raw.get("design", "paired") not in ("paired", "matched"):
                raise ValueError("The paired method conflicts with its study design.")
            check_design({k: v for k, v in raw.items() if k not in ("paired", "subject_id", "design")})
        else:
            check_design(raw)
        source, original, rows = materialize(ctx, sheets, plan, raw)
        kind = {"group_comparison": "groups", "group_compare": "groups", "paired": "paired_compare",
                "ols": "linear", "fisher": "risk", "categorical_association": "risk"}.get(mode, mode)
        y = next((raw[k] for k in ("value", "outcome", "target", "y", "metric") if k in raw), None)
        if isinstance(y, dict):
            descriptor = y
            y = descriptor.get("name", descriptor.get("column"))
            raw = {**{k: descriptor[k] for k in ("unit", "unit_column") if k in descriptor}, **raw}
        ident = raw.get("id", raw.get("question_id", f"Q{ordinal}"))
        if type(ident) not in (str, int) or not str(ident).strip() or str(ident) in ids:
            raise ValueError("Each question needs a unique nonempty ID.")
        ids.add(str(ident))
        order = {"kind": kind, **source, "value": y, "id": ident}
        for key in ("primary", "question_text", "narrative", "where", "unit", "unit_column", "units", "columns"):
            if key in raw:
                order[key] = raw[key]
        if "primary" in order and type(order["primary"]) is not bool:
            raise ValueError("primary must be a boolean.")
        if "practical_threshold" in raw or "practical_threshold" in plan:
            threshold = raw.get("practical_threshold", plan.get("practical_threshold"))
            if type(threshold) not in (int, float) or not math.isfinite(threshold) or threshold < 0:
                raise ValueError("practical_threshold must be a finite nonnegative number.")
            order["practical_threshold"] = threshold
        if raw.get("exploratory"):
            order["exploratory"] = True
        fields = [y]
        if kind == "linear":
            terms = raw.get("terms", raw.get("predictors", raw.get("x")))
            if isinstance(terms, str):
                terms = [terms]
            if not isinstance(terms, list) or not terms or not all(isinstance(k, str) for k in terms):
                raise ValueError("OLS requires a nonempty list of numeric predictors.")
            if method not in ("", "ols", "hc3"):
                raise ValueError(f"Unsupported regression method {method}.")
            order["terms"] = terms
            fields += terms
        elif kind in ("groups", "risk", "categorical", "paired_compare"):
            order["by"] = next((raw[k] for k in ("by", "group", "series", "hue", "color", "x")
                                if k in raw), None)
            fields.append(order["by"])
            if kind == "groups":
                if method in ("welch_t", "student_t", "mann_whitney", "welch_anova"):
                    order.update(kind="group_compare", method=method)
                    if "levels" in raw:
                        levels = raw["levels"]
                        if (not isinstance(levels, list) or len(levels) < 2
                                or len(set(map(str, levels))) != len(levels)
                                or method != "welch_anova" and len(levels) != 2):
                            raise ValueError("Declare distinct ordered group levels compatible with the test.")
                        order["levels"] = list(map(str, levels))
                elif method in ("anova", "kruskal", "auto", ""):
                    order["test"] = method or "auto"
                else:
                    raise ValueError("Unknown prespecified group comparison.")
            elif kind == "paired_compare":
                if method not in ("paired_t", "wilcoxon"):
                    raise ValueError("Specify paired_t or wilcoxon.")
                subject = raw.get("subject", raw.get("subject_id"))
                if "before" in raw or "after" in raw:
                    if "before" not in raw or "after" not in raw or order["by"] is not None or "levels" in raw:
                        raise ValueError("Specify before and after columns for a wide paired design.")
                    levels = [raw["before"], raw["after"]]
                    order.pop("by")
                    order.update(before=levels[0], after=levels[1], value=levels[1])
                    fields = list(levels)
                else:
                    levels = raw.get("levels", [])
                if not isinstance(levels, list) or len(levels) != 2 or str(levels[0]) == str(levels[1]):
                    raise ValueError("Declare two distinct ordered visits.")
                order.update(method=method, subject=subject, levels=list(map(str, levels)))
                fields.append(subject)
            else:
                if method not in ("", "fisher", "fisher_exact", "chi_square"):
                    raise ValueError(f"Unknown categorical test {method}.")
                if method == "chi_square":
                    order.update(kind="categorical", method=method)
                else:
                    order.update(kind="risk")
                for key in ("exposed", "event"):
                    if key not in raw or raw[key] is None:
                        if method == "chi_square":
                            continue
                        raise ValueError("Declare exposed and event so the direction can be checked.")
                    order[key] = str(raw[key]).strip()
        elif kind == "correlation":
            if method not in ("pearson", "spearman"):
                raise ValueError("Specify pearson or spearman.")
            order.update(x=raw.get("x"), y=y, method=method, family=str(raw.get("family", "correlation")))
            fields.append(order["x"])
        elif kind == "describe" and method in ("describe", ""):
            order["method"] = "describe"
            if "by" in raw or "group" in raw:
                order["by"] = raw.get("by", raw.get("group"))
                fields.append(order["by"])
        else:
            raise ValueError(f"Unsupported analysis {kind!r}.")
        if any(not isinstance(k, str) or k not in rows[0] for k in fields):
            raise ValueError(f"{source['sheet']} has no records or lacks columns {fields}.")
        if len(set(fields)) != len(fields):
            raise ValueError("Response and design columns must be distinct.")
        columns = list(rows[0])
        selected, keys = filter_rows(rows, order.get("where"), columns, keys=True)
        order["filtered_count"] = len(rows) - len(selected)
        rows = [dict(row) for row in selected]
        try:
            order["unit"] = study_units(order, plan, rows, columns)
        except DataIssue as exc:
            order.update(unit="mixed units", unit_error=str(exc))
        yield order, [original[k - 1] for k in keys], rows, keys


def usable_records(rows, order, keys=None):
    data, lost = [], []
    mode = order["kind"]
    names = [order["value"]] + (order["terms"] if mode == "linear" else [order["by"]])
    for index, row in zip(keys if keys is not None else range(1, len(rows) + 1), rows):
        values = [str(row[k]).strip() for k in names]
        if any(absent(x) for x in values):
            lost.append(index)
            continue
        try:
            for j in range({"linear": len(values), "groups": 1, "risk": 0}[mode]):
                values[j] = float(values[j])
                if not math.isfinite(values[j]):
                    raise ValueError
        except (ValueError, OverflowError):
            lost.append(index)
            continue
        data.append((index, *values))
    if not data:
        raise DataIssue("No complete observations for the specified fields.")
    return data, lost


def omnibus(vectors):
    n, k = sum(map(len, vectors)), len(vectors)
    if any(len(a) < 2 for a in vectors):
        return None, None
    center = np.mean(np.concatenate(vectors))
    between = sum(len(a) * (a.mean() - center) ** 2 for a in vectors)
    within = sum(np.dot(a - a.mean(), a - a.mean()) for a in vectors if np.ptp(a) > 0)
    total = between + within
    parametric = ranks = None
    if within > 0:
        residual = within / (n - k)
        f = between / (k - 1) / residual
        parametric = {"F": f, "df": [k - 1, n - k], "p": stats.f.sf(f, k - 1, n - k),
                      "eta2": between / total,
                      "omega2": (between - (k - 1) * residual) / (total + residual)}
    if np.ptp(np.concatenate(vectors)) > 0:
        h, p = stats.kruskal(*vectors)
        ranks = {"H": h, "df": k - 1, "p": p, "epsilon2": h / (n - 1)}
    return parametric, ranks


def contrast_families(groups):
    contrasts = []
    for left, right in itertools.combinations(groups, 2):
        a, b = groups[left], groups[right]
        m, n = len(a), len(b)
        delta = a.mean() - b.mean()
        degrees = m + n - 2
        avar = a.var(ddof=1) if np.ptp(a) else 0.
        bvar = b.var(ddof=1) if np.ptp(b) else 0.
        pooled = ((m - 1) * avar + (n - 1) * bvar) / degrees
        welch = g = interval = difference95 = None
        if pooled > 0:
            sa, sb = avar / m, bvar / n
            dof = (sa + sb) ** 2 / (sa ** 2 / (m - 1) + sb ** 2 / (n - 1))
            t = delta / math.sqrt(sa + sb)
            margin = stats.t.ppf(.975, dof) * math.sqrt(sa + sb)
            difference95 = [delta - margin, delta + margin]
            welch = {"t": t, "df": dof, "p": 2 * stats.t.sf(abs(t), dof)}
            g = (1 - 3 / (4 * degrees - 1)) * delta / math.sqrt(pooled)
            half = stats.norm.ppf(.975) * math.sqrt(1 / m + 1 / n + g ** 2 / (2 * degrees))
            interval = [g - half, g + half]
        if np.ptp(a) == np.ptp(b) == 0 and a[0] == b[0]:
            u, p = m * n / 2, 1.0
        else:
            u, p = stats.mannwhitneyu(a, b, alternative="two-sided", method="asymptotic",
                                     use_continuity=True)
        contrasts.append({"left": left, "right": right, "difference": delta, "difference95": difference95,
                          "welch": welch,
                          "mwu": {"U": u, "p": p}, "g": g, "g95": interval})
    for family in ("welch", "mwu"):
        tests = [x[family] for x in contrasts if x[family] is not None]
        last = 0.0
        for position, test in enumerate(sorted(tests, key=lambda x: x["p"])):
            last = min(1.0, max(last, (len(tests) - position) * test["p"]))
            test["holm"] = last
    return contrasts


def compare_sets(records, order, caveats):
    grouped = {}
    for index, y, group in records:
        grouped.setdefault(group, []).append((index, y))
    if len(grouped) < 2 or min(map(len, grouped.values())) < 2:
        raise DataIssue("Two groups with two complete observations each are required.")
    if min(map(len, grouped.values())) < 5:
        caveats.append("A group has fewer than five observations. Asymptotic approximations may be unstable.")
    vectors, cells, removed, retained = {}, [], [], []
    for label, items in grouped.items():
        x = vectors[label] = np.array([v for _, v in items], dtype=float)
        n, mean, sd = len(x), x.mean(), x.std(ddof=1) if np.ptp(x) else 0.
        half = stats.t.ppf(.975, n - 1) * sd / math.sqrt(n)
        normal = None
        if 3 <= n <= 5000 and np.ptp(x) > 0:
            from tributary_tests import shapiro
            normal = shapiro(x, stats)
        else:
            caveats.append(f"{label} is constant or outside Shapiro's sample range of 3 to 5000.")
        cells.append({"label": label, "n": n, "mean": mean, "sd": sd, "median": float(np.median(x)),
                      "mean95": [mean - half, mean + half], "shapiro": normal})
        low, high = np.percentile(x, [25, 75])
        pad = 1.5 * (high - low)
        mask = (x >= low - pad) & (x <= high + pad)
        removed.extend(idx for (idx, _), keep in zip(items, mask) if not keep)
        retained.append(x[mask])
    lev = None
    from tributary_tests import variable_deviations
    if variable_deviations(vectors.values()):
        f, p = stats.levene(*vectors.values(), center="median")
        lev = {"F": f, "p": p}
    else:
        caveats.append("Levene is undefined for constant absolute deviations.")
    a, h = omnibus(list(vectors.values()))
    primary = order["test"]
    if primary == "auto":
        suitable = all(c["shapiro"] and c["shapiro"]["p"] >= .05 for c in cells)
        primary = "anova" if suitable and lev and lev["p"] >= .05 else "kruskal"
    if a is None:
        caveats.append("ANOVA lacks residual variation.")
    ta, th = omnibus(retained)
    if ta is None or th is None:
        caveats.append("Sparse or constant groups limit the within-group IQR sensitivity analysis.")
    pairs = contrast_families(vectors)
    if any(item["g"] is None for item in pairs):
        caveats.append("For zero pooled variance Welch and g are unavailable. Holm uses estimable comparisons.")
    return {"cells": cells, "levene": lev, "anova": a, "kruskal": h, "primary": primary,
            "pairs": pairs, "trim": {"removed": sorted(removed), "n": len(records) - len(removed),
                                      "anova": ta, "kruskal": th}}


def binary_risks(records, order):
    arms = {g for _, _, g in records}
    outcomes = {v for _, v, _ in records}
    exposed, event = order["exposed"], order["event"]
    if len(arms) != 2 or len(outcomes) != 2 or exposed not in arms or event not in outcomes:
        raise DataIssue("The 2x2 design requires both observed arms, both outcomes and the declared exposure and event.")
    arms = [exposed, (arms - {exposed}).pop()]
    outcomes = [event, (outcomes - {event}).pop()]
    cells = [[0, 0], [0, 0]]
    for _, y, g in records:
        cells[arms.index(g)][outcomes.index(y)] += 1
    (a, b), (c, d) = cells
    _, p = stats.fisher_exact(cells, alternative="two-sided")
    difference = a / (a + b) - c / (c + d)
    z = stats.norm.ppf(.975)
    def wilson(events, n):
        rate = events / n
        center = (rate + z*z / (2*n)) / (1 + z*z / n)
        half = z * math.sqrt(rate * (1-rate) / n + z*z / (4*n*n)) / (1 + z*z / n)
        return center - half, center + half
    first, second = a / (a+b), c / (c+d)
    low1, high1 = wilson(a, a+b)
    low2, high2 = wilson(c, c+d)
    diff95 = [difference - math.hypot(first - low1, high2 - second),
              difference + math.hypot(high1 - first, second - low2)]
    aa, bb, cc, dd = [z + .5 for z in (a, b, c, d)]
    odds = aa * dd / (bb * cc)
    half = stats.norm.ppf(.975) * math.sqrt(sum(1 / z for z in (aa, bb, cc, dd)))
    return {"counts": cells, "arms": arms, "events": outcomes, "fisher_p": p,
            "risk_difference": difference, "risk_difference95": diff95, "odds_ha": odds,
            "odds95": [odds * math.exp(-half), odds * math.exp(half)]}


def robust_fit(x, y):
    n, width = x.shape
    if n <= width or np.linalg.matrix_rank(x) != width:
        raise DataIssue("The OLS design is rank deficient or has no residual degrees of freedom.")
    q, r = np.linalg.qr(x, mode="reduced")
    inverse = np.linalg.solve(r, q.T)
    coefficients = inverse @ y
    fitted = x @ coefficients
    residuals = y - fitted
    rss = float(residuals @ residuals)
    total = float(np.sum((y - y.mean()) ** 2))
    leverage = np.sum(q * q, axis=1)
    if total == 0 or rss <= 1e-24 * max(1., total) or np.min(1 - leverage) <= 1e-12:
        raise DataIssue("A constant response, exact fit or unit leverage precludes influence diagnostics.")
    corrected = residuals / (1 - leverage)
    hc3 = np.linalg.norm(inverse * corrected, axis=1)
    cook = corrected ** 2 * leverage / (width * rss / (n - width))
    margin = stats.norm.ppf(.975) * hc3
    beta95 = np.column_stack((coefficients - margin, coefficients + margin)).tolist()
    from tributary_tests import shapiro
    dof = n - width
    scores = [float(b / se) if se else None for b, se in zip(coefficients, hc3)]
    probs = [float(2 * stats.t.sf(abs(t), dof)) if t is not None else None for t in scores]
    return ({"n": n, "beta": coefficients.tolist(), "beta95": beta95,
             "hc3": hc3.tolist(), "r2": 1 - rss / total,
             "adj_r2": 1 - rss / total * (n - 1) / dof, "residual_df": dof,
             "beta_t": scores, "beta_p": probs, "residual_shapiro": shapiro(residuals, stats)},
            fitted, rss, cook)


def adjusted_model(records, order, caveats):
    x = np.array([[1., *row[2:]] for row in records], dtype=float)
    y = np.array([row[1] for row in records], dtype=float)
    n, width = x.shape
    base, fitted, rss, cook = robust_fit(x, y)
    base.pop("n")
    keep = cook <= 4 / n
    try:
        second = robust_fit(x[keep], y[keep])[0]
    except (ValueError, np.linalg.LinAlgError) as exc:
        second = None
        caveats.append("Influence refit unavailable. " + str(exc))
    expanded = np.column_stack((x, fitted ** 2))
    df = n - width - 1
    reset = None
    if df > 0 and np.linalg.matrix_rank(expanded) == width + 1:
        coefficients = np.linalg.lstsq(expanded, y, rcond=None)[0]
        error = y - expanded @ coefficients
        rss2 = float(error @ error)
        if rss2 > 1e-24 * max(1., float(np.sum((y - y.mean()) ** 2))):
            f = max(0., (rss - rss2) / (rss2 / df))
            reset = {"F": f, "df": [1, df], "p": stats.f.sf(f, 1, df)}
    if reset is None:
        caveats.append("RESET-2 lacks variation or degrees of freedom.")
    base.update(names=["(intercept)", *order["terms"]], cook_d=cook.tolist(),
                flagged=[row[0] for row, ok in zip(records, keep) if not ok],
                refit=second, reset2=reset)
    return base


def native_estimate(rows, order, records, caveats, keys=None):
    """Use standard-library estimators if the numerical stack is absent."""
    from recount_source import rebuild
    if order["kind"] == "groups":
        from collections import Counter
        sizes = Counter(g for _, y, g in records)
        if len(sizes) < 2 or min(sizes.values()) < 2:
            raise DataIssue("Each independent group needs two complete observations.")
        if min(sizes.values()) < 5:
            caveats.append("Small samples may weaken asymptotic approximations.")
    elif order["kind"] == "risk":
        if (order["exposed"] not in {g for _, y, g in records}
                or order["event"] not in {y for _, y, g in records}):
            raise DataIssue("The exposure or event level is missing.")
    try:
        evidence = rebuild(rows, order, keys)["evidence"]
    except ValueError as exc:
        raise DataIssue(str(exc)) from exc
    caveats.append("Standard-library estimates used. Independent checks cover the sample and key statistics.")
    return evidence


def compute(rows, order, keys=None):
    """Retain member rows and exclusion reasons for each specified question."""
    global np, stats
    try:
        import numpy as np
        from scipy import stats
    except ImportError:
        np = stats = None
    kind = order["kind"]
    if order.get("unit_error"):
        raise DataIssue(order["unit_error"])
    if not rows:
        raise DataIssue("The filter retained no observations.")
    if kind not in ("groups", "risk", "linear"):
        from tributary_tests import analyze
        evidence = analyze(rows, order, keys)
        if not evidence["n"]:
            raise DataIssue("The analysis has no valid observations.")
        return {"n": evidence["n"], "backend": "scipy", "evidence": evidence,
                "member_keys": evidence["member_keys"], "exclusions": evidence["exclusions"],
                "omitted": [r["key"] for r in evidence["exclusions"]],
                "limits": list(evidence.get("warnings", []))}
    records, omitted = usable_records(rows, order, keys)
    caveats = []
    with warnings.catch_warnings(record=True) as notices:
        warnings.simplefilter("always", RuntimeWarning)
        if stats is None:
            evidence = native_estimate(rows, order, records, caveats, keys)
        elif kind == "groups":
            evidence = compare_sets(records, order, caveats)
        elif kind == "risk":
            evidence = binary_risks(records, order)
        else:
            try:
                evidence = adjusted_model(records, order, caveats)
            except np.linalg.LinAlgError as exc:
                raise DataIssue("The OLS design is numerically singular.") from exc
    caveats.extend(str(w.message) for w in notices)
    if kind == "groups":
        flat = [group["label"] for group in evidence["cells"] if group["sd"] == 0]
        if flat:
            caveats.append("Zero variance in " + ", ".join(flat) + ". Within-group variation is not identifiable.")
        if evidence[evidence["primary"]] is None:
            caveats.append("The primary test is not estimable. Descriptive results are retained.")
    return {"backend": "scipy" if stats is not None else "stdlib", "n": len(records),
            "member_keys": [r[0] for r in records], "omitted": omitted, "evidence": evidence,
            "exclusions": [{"key": i, "reason": "missing, censored or non-finite analysis value"} for i in omitted],
            "limits": caveats}


def keep_first(rows):
    seen, removed = set(), []
    for i, row in enumerate(rows, 1):
        key = tuple(row.items())
        if key in seen:
            removed.append(i)
        seen.add(key)
    return removed


def sensitivity(original, rows, order, keys=None):
    """Retain the full sample and refit with the first row of each exact duplicate set."""
    removed = keep_first(original)
    if not removed:
        return None
    drop = set(removed)
    selected = [r for i, r in enumerate(rows, 1) if i not in drop]
    retained = None
    if keys is not None and "where" in order:
        retained = [key for i, key in enumerate(keys, 1) if i not in drop]
        removed = [keys[i-1] for i in removed]
    result = {"removed": removed, "input_n": len(selected)}
    try:
        study = compute(selected, order, retained)
        result.update(n=study["n"], evidence=study["evidence"])
    except (ValueError, ArithmeticError) as exc:
        result.update(n=None, evidence=None, reason=str(exc))
    return result


def unavailable(rows, order, reason, keys=None):
    """Retain sample accounting without combining incompatible measurements."""
    from statistics import mean, median, stdev
    from tributary_tests import number
    keys = list(range(1, len(rows) + 1)) if keys is None else keys
    kind = order["kind"]
    numeric = [] if kind in ("risk", "categorical") else [order["value"]]
    numeric += order.get("terms", []) + [order[k] for k in ("before", "x") if k in order]
    labels = [order[k] for k in ("by", "subject") if k in order]
    if kind in ("risk", "categorical"):
        labels.append(order["value"])
    members, excluded, buckets = [], [], {}
    for key, row in zip(keys, rows):
        bad = [col for col in labels if absent(row[col])]
        bad.extend(col for col in numeric if number(numeric_part(row[col])) is None)
        if bad:
            excluded.append({"key": key, "reason": "missing_or_invalid", "columns": bad})
            continue
        if kind == "paired_compare" and not order.get("unit_error"):
            excluded.append({"key": key, "reason": "incomplete_pair"})
            continue
        members.append(key)
        label = str(row[order["by"]]).strip() if "by" in order else "all"
        buckets.setdefault(label, []).append(number(numeric_part(row[order["value"]])))
    summaries = []
    for name, values in buckets.items():
        summary = {"level": name, "n": len(values)}
        if numeric and not order.get("unit_error"):
            summary.update(mean=mean(values), median=median(values),
                           sd=stdev(values) if len(values) > 1 else None)
        summaries.append(summary)
    evidence = {"n": len(members), "p": None, "estimate": None, "ci": None, "groups": summaries,
                "counts_by_group": {name: len(v) for name, v in buckets.items()}}
    return {"backend": "descriptive", "n": len(members), "member_keys": members,
            "exclusions": excluded, "omitted": [row["key"] for row in excluded],
            "evidence": evidence, "limits": [reason], "status": "unavailable", "reason": reason}


def primary_p(study):
    order, result = study["order"], study["evidence"]
    if study.get("status") == "unavailable":
        return None
    if order["kind"] == "groups":
        return (result[result["primary"]] or {}).get("p")
    if order["kind"] == "risk":
        return result["fisher_p"]
    if order["kind"] == "linear":
        return result["beta_p"][1]
    return result.get("p")


def estimate(ctx, previous):
    """Fit the prespecified design or a disclosed exploratory screen."""
    from hydro_evidence import chart_info, primary_index
    from tributary_tests import holm
    sheets = fetch_tables(ctx.raw)
    if set(sheets) != set(previous["sheets"]):
        raise ValueError("The source inventory has changed.")
    studies, families = [], {}
    orders = list(requested_orders(ctx, sheets, previous["sheets"]))
    for order, original, rows, keys in orders:
        try:
            study = compute(rows, order, keys)
        except DataIssue as exc:
            if len(orders) == 1:
                raise
            study = unavailable(rows, order, str(exc), keys)
        study.update(order=order, id=order["id"], unit=order["unit"], filtered_count=order["filtered_count"])
        if (study.get("status") == "unavailable" or
                order["kind"] not in ("describe", "linear") and primary_p(study) is None):
            reason = " ".join(study["limits"]) or "The primary test is not estimable."
            study.update(status="unavailable", reason=reason)
        else:
            study["status"] = "completed"
        study["duplicate_sensitivity"] = (sensitivity(original, rows, order, keys)
                                          if study["backend"] != "descriptive" else None)
        if study["duplicate_sensitivity"]:
            study["limits"].append("Exact duplicate rows were retained. A first-occurrence sensitivity refit is reported.")
        if order.get("exploratory"):
            study["limits"].append("Exploratory screen selected by column order. This is not a confirmatory analysis.")
        if order["kind"] == "correlation" and study["status"] == "completed":
            families.setdefault(order["family"], []).append(study["evidence"])
        study.update(chart_info(study))
        studies.append(study)
    if len(studies) > 1 and all(s["status"] == "unavailable" for s in studies):
        raise DataIssue("No estimable questions. " + " ".join(s["reason"] for s in studies))
    main = primary_index(studies, ctx.plan)
    for i, study in enumerate(studies):
        study["primary"] = i == main
    for evidence in families.values():
        adjusted = holm([item["p"] for item in evidence])
        for item, p in zip(evidence, adjusted):
            item["holm_p"] = p
    screen = [s for s in studies if s["order"].get("exploratory") and primary_p(s) is not None]
    for study, adjusted in zip(screen, holm([primary_p(s) for s in screen])):
        for target in (study, study["evidence"]):
            target.update(exploratory_holm=adjusted, exploratory_family_size=len(screen))
    alerts = previous.get("warnings", []) + [f"Analysis {i}. {message}" for i, study in enumerate(studies, 1)
              for message in study["limits"]]
    return json.loads(json.dumps({"studies": studies, "audit": previous["audit"], "warnings": alerts},
                                 allow_nan=False, default=lambda x: x.item()))


if __name__ == "__main__":
    run_stage(2, estimate)
