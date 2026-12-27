import sys; sys.dont_write_bytecode = True

import json

from scan_columns import atomic_write, fingerprint, report_location, run_stage, study_method


def cell(value):
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def fmt(x):
    return "not estimable" if x is None else format(x, ".9g")


def ci(pair):
    return "[" + ", ".join(map(fmt, pair)) + "]" if pair is not None else "not available"


def df_text(value):
    return ", ".join(map(fmt, value)) if isinstance(value, list) else fmt(value)


def summary(study):
    """Use a single estimand and matching interval for each summary row."""
    q, d = study["order"], study["evidence"]
    kind, y = q["kind"], q["value"]
    method = study_method(study)
    direction = str(y)
    estimate, interval, prob = d.get("estimate"), d.get("ci"), d.get("p")
    stat, df, effect = d.get("statistic"), d.get("df"), "—"
    stat_name = {"mann_whitney": "U", "wilcoxon": "W", "welch_anova": "F",
                 "chi_square": "χ²", "anova": "F", "kruskal": "H"}.get(method, "t")
    if kind == "groups":
        result = d.get(method) or {}
        direction = f"{y} across {q['by']}"
        key = "eta2" if method == "anova" else "epsilon2"
        estimate = result.get(key)
        effect = f"{key} = {fmt(estimate)}"
        stat, df, prob = result.get(stat_name), result.get("df"), result.get("p")
    elif kind == "group_compare":
        levels = q.get("levels", [row["level"] for row in d.get("groups", [])])
        direction = f"{y} across {q['by']}"
        if method == "welch_anova":
            effect = "eta2 = " + fmt(d.get("eta2"))
        elif len(levels) == 2:
            direction = f"{levels[0]} minus {levels[1]} ({y})"
            if method == "mann_whitney":
                estimate, interval = d.get("mean_difference"), d.get("mean_difference_ci")
                effect = "Cliff’s δ = " + fmt(d.get("cliffs_delta"))
            else:
                effect = "Hedges’ g = " + fmt(d.get("hedges_g"))
    elif kind == "paired_compare":
        direction = f"{q['levels'][1]} minus {q['levels'][0]}"
        estimate, interval = d.get("mean_difference"), d.get("mean_ci95")
        effect = ("Rank r = " + fmt(d.get("rank_biserial_r")) if method == "wilcoxon"
                  else "Cohen’s dz = " + fmt(d.get("cohens_dz")))
    elif kind == "correlation":
        direction = f"{q['x']} vs {q['y']}"
        effect = ("ρ" if method == "spearman" else "r") + " = " + fmt(estimate)
        stat_name, stat = ("ρ" if method == "spearman" else "r"), estimate
        df = study["n"] - 2 if estimate is not None else None
    elif kind == "linear":
        direction = f"{y} per unit of {q['terms'][0]} (adjusted)"
        if "beta" in d:
            estimate, interval, prob = d["beta"][1], d["beta95"][1], d["beta_p"][1]
            stat, df = d["beta_t"][1], d["residual_df"]
            effect = "R² = " + fmt(d["r2"])
    elif kind == "risk":
        direction = f"{q['event']} risk in {q['exposed']} minus reference"
        estimate, interval, prob = d.get("risk_difference"), d.get("risk_difference95"), d.get("fisher_p")
        effect = "Corrected OR = " + fmt(d.get("odds_ha"))
    elif kind == "categorical":
        direction = f"{q['by']} × {y}"
        effect = "Cramér’s V = " + fmt(d.get("cramers_v"))
    return dict(method=method, direction=direction, estimate=estimate, ci=interval, p=prob,
                adjusted=study.get("exploratory_holm", d.get("holm_p")), effect=effect,
                statistic=f"{stat_name} = {fmt(stat)}" if stat is not None else "—", df=df)


def sample_table(cells):
    lines = ["| Group | n | Mean | SD | Median | Mean 95% CI | Shapiro–Wilk p |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for row in cells:
        name = row.get("level", row.get("label", "All"))
        shapiro = row.get("shapiro") or {}
        lines.append(f"| {cell(name)} | {row['n']} | {fmt(row.get('mean'))} | {fmt(row.get('sd'))} | "
                     f"{fmt(row.get('median'))} | {ci(row.get('mean95', row.get('ci')))} | "
                     f"{fmt(shapiro.get('p'))} |")
    return lines


def describe_groups(data, order):
    lines = [f"Observations are grouped by {cell(order['by'])}. The primary test is {data['primary']}.",
             "", *sample_table(data["cells"]), "",
             "Median-centered Levene p = " + fmt((data.get("levene") or {}).get("p")) + "."]
    if order["test"] == "auto":
        lines.append("The prespecified rule selects ANOVA only when all normality and variance checks "
                     "are estimable and have p ≥ 0.05. Otherwise it selects Kruskal–Wallis.")
    for method, stat, effect in (("anova", "F", "eta2"), ("kruskal", "H", "epsilon2")):
        test = data[method]
        if test:
            lines.append(f"- {method} gives {stat} = {fmt(test[stat])}, df = {df_text(test['df'])}, "
                         f"p = {fmt(test['p'])}, {effect} = {fmt(test[effect])}.")
    if not data[data["primary"]]:
        lines.append("Insufficient variation for the primary test. The group summaries remain descriptive.")
    lines += ["", "| Contrast | Mean difference | Welch 95% CI | Welch p | Welch p_holm | U | U p_holm | Hedges g |",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for row in data["pairs"]:
        welch = row["welch"] or {}
        lines.append(f"| {cell(row['left'])} minus {cell(row['right'])} | {fmt(row['difference'])} | "
                     f"{ci(row['difference95'])} | {fmt(welch.get('p'))} | {fmt(welch.get('holm'))} | "
                     f"{fmt(row['mwu']['U'])} | {fmt(row['mwu']['holm'])} | {fmt(row['g'])} |")
    trim = data["trim"]
    lines += ["", f"Within-group Tukey sensitivity retained {trim['n']} observations. "
              f"The primary sample retains all valid readings. Differences run left minus right.",
              f"Primary p = {fmt((data[data['primary']] or {}).get('p'))}. "
              f"After screening, p = {fmt((trim[data['primary']] or {}).get('p'))}."]
    return lines


def diagnostic_text(d):
    checks = d.get("assumptions", {})
    parts = [f"{cell(k)} p = {fmt((v or {}).get('p'))}" for k, v in checks.get("shapiro", {}).items()]
    return "Shapiro–Wilk " + ", ".join(parts) + "." if parts else "Shapiro–Wilk unavailable."


def describe_model(study, row):
    data, order = study["evidence"], study["order"]
    kind, method = order["kind"], row["method"]
    if study.get("backend") == "descriptive":
        return sample_table(data["groups"]) if data.get("groups") else ["No complete observations."]
    if kind == "groups":
        return describe_groups(data, order)
    if kind in ("describe", "group_compare"):
        rows = data.get("groups") or [dict(data, shapiro=next(iter(
                data.get("assumptions", {}).get("shapiro", {}).values()), None))]
        lines = []
        if "by" in order:
            lines.extend([f"Observations are grouped by {cell(order['by'])}.", ""])
        lines.extend(sample_table(rows))
        lev = (data.get("assumptions", {}).get("levene") or {}).get("p")
        lines += ["", "Median-centered Levene p = " + (fmt(lev) if len(rows) > 1 else "not applicable") + "."]
        if kind == "describe":
            lines.append(f"Overall mean = {fmt(data.get('mean'))} {cell(study['unit'])}, "
                         f"95% CI {ci(data.get('ci'))}. These estimates describe the observed sample.")
            return lines
        if method in ("student_t", "welch_t"):
            lines += [f"Cohen’s d = {fmt(data.get('cohens_d'))}. Hedges’ g = {fmt(data.get('hedges_g'))} "
                      f"with approximate 95% CI {ci(data.get('hedges_g_ci95'))}. "
                      "The standardized effect uses the pooled SD and the exact gamma correction for g."]
        elif method == "mann_whitney":
            lines += [f"Cliff’s delta = {fmt(data.get('cliffs_delta'))}. Median difference = "
                      f"{fmt(data.get('median_difference'))}. The interval is for the mean difference. "
                      "The U test assesses ranks."]
        else:
            lines.append("The ordinary between-group share of total variation gives eta2 = " + fmt(data.get("eta2")) + ".")
        if data.get("comparisons"):
            lines += ["", "### Pairwise comparisons", "",
                      "| Direction | Method | Mean difference | 95% CI | Hedges g | t | df | Raw p | p_holm |",
                      "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
            for item in data["comparisons"]:
                lines.append(f"| {cell(' minus '.join(item['levels']))} | {item['method']} | {fmt(item['estimate'])} | "
                             f"{ci(item['ci'])} | {fmt(item.get('hedges_g'))} | {fmt(item['statistic'])} | "
                             f"{df_text(item.get('df'))} | {fmt(item['p'])} | {fmt(item['p_holm'])} |")
        return lines
    if kind == "risk":
        return [f"The event was {cell(order['event'])} in the exposed group {cell(order['exposed'])}. "
                f"Fisher p = {fmt(data['fisher_p'])}. Risk difference = {fmt(data['risk_difference'])} "
                f"with Newcombe 95% CI {ci(data['risk_difference95'])}. "
                f"The half-cell corrected odds ratio is {fmt(data['odds_ha'])} with CI {ci(data['odds95'])}."]
    if kind == "linear":
        refit = data["refit"]
        normal = data["residual_shapiro"] or {}
        lines = [f"OLS includes an intercept. R² = {fmt(data['r2'])}, adj_r2 = {fmt(data['adj_r2'])}, "
                 f"residual_df = {data['residual_df']}. HC3 tests use residual t degrees of freedom. "
                 "The 95% intervals use the normal critical value 1.95996398.", "",
                 "| Predictor | Coefficient | HC3 SE | 95% CI | t | p | Influence Refit |",
                 "|---|---:|---:|---:|---:|---:|---:|"]
        for i, name in enumerate(data["names"]):
            lines += [f"| {cell(name)} | {fmt(data['beta'][i])} | {fmt(data['hc3'][i])} | "
                      f"{ci(data['beta95'][i])} | {fmt(data['beta_t'][i])} | {fmt(data['beta_p'][i])} | "
                      f"{fmt(refit['beta'][i] if refit else None)} |"]
        lines += ["", "Rows with Cook's D above 4/n include " + (", ".join(map(str, data["flagged"])) or "none") + ".",
                  f"Influence refit n = {fmt(refit.get('n') if refit else None)}. "
                  f"RESET-2 p = {fmt((data.get('reset2') or {}).get('p'))}.",
                  f"Residual normality (residual_shapiro) gives W = {fmt(normal.get('W'))}, p = {fmt(normal.get('p'))}."]
        return lines
    if kind == "correlation":
        return [f"Association between {cell(order['x'])} and {cell(order['y'])} in complete records.", "",
                "| Method | Coefficient | Fisher-z 95% CI | Two-sided p | Holm p | Family |",
                "|---|---:|---:|---:|---:|---|",
                f"| {method.title()} | {fmt(data['estimate'])} | {ci(data['ci'])} | "
                f"{fmt(data['p'])} | {fmt(data.get('holm_p'))} | {cell(order['family'])} |", "",
                diagnostic_text(data), "Spearman intervals are approximate. No Fisher-z interval is reported when n ≤ 3."]
    if kind == "paired_compare":
        lines = [f"Pairs use {cell(order['subject'])}. The difference is {cell(row['direction'])}. "
                 "配对差衡量样本内变化，不能替代独立组间差。", ""]
        if data.get("groups"):
            lines += sample_table(data["groups"]) + [""]
        lines += ["| Complete pairs | Mean difference | Median difference | Mean 95% t CI | Cohen’s dz | Statistic | df | Raw p |",
                  "|---:|---:|---:|---:|---:|---:|---:|---:|",
                  f"| {study['n']} | {fmt(data.get('mean_difference'))} | {fmt(data.get('median_difference'))} | "
                  f"{ci(data.get('mean_ci95'))} | {fmt(data.get('cohens_dz'))} | {row['statistic']} | "
                  f"{df_text(row['df'])} | {fmt(row['p'])} |", "",
                  diagnostic_text(data),
                  f"The marginal mean difference is {fmt(data.get('marginal_difference'))}. "
                  "Marginal means can include unmatched observations."]
        if method == "wilcoxon":
            lines.append(f"All complete pairs, including zero differences, contribute to the summaries. "
                         f"Only nonzero differences (nonzero_n = {data['nonzero_n']}) enter the signed ranks "
                         f"and rank-biserial r = {fmt(data.get('rank_biserial_r'))}.")
        return lines
    if kind == "categorical":
        return [f"Pearson chi-square = {fmt(data.get('statistic'))} with {fmt(data.get('df'))} degrees of freedom. "
                f"Cramer's V = {fmt(data.get('cramers_v'))}. Estimated p = {fmt(data.get('p'))}."]
    raise ValueError("Unknown study design " + kind)


def sensitivity_text(d):
    refit = d["outlier_sensitivity"]
    a, b = d.get("estimate"), refit.get("estimate")
    p, q = d.get("p"), refit.get("p")
    detail = [f"Tukey 1.5×IQR sensitivity retained n = {refit['n']} of {d['n']} after excluding flagged observations. "
              f"The primary fit retains all valid observations."]
    if a is None or b is None:
        detail.append("The estimate change cannot be determined.")
    else:
        sign = lambda x: (x > 0) - (x < 0)
        direction = "unchanged" if sign(a) == sign(b) else "changed"
        scale = {"mann_whitney": "Cliff’s δ", "wilcoxon": "median difference",
                 "welch_anova": "eta2"}.get(d.get("method"), "estimate")
        detail.append(f"The {scale} changed from {fmt(a)} to {fmt(b)}. Direction was {direction}. "
                      f"Change in absolute magnitude = {fmt(abs(b)-abs(a))}.")
    stable = ("unavailable" if None in (p, q) else "stable" if (p < .05) == (q < .05) else "changed")
    detail.append(f"Raw p changed from {fmt(p)} to {fmt(q)}. The decision at 0.05 was {stable}.")
    return " ".join(detail)


def practical(row, threshold):
    estimate, interval = row["estimate"], row["ci"]
    if threshold is None:
        return "未预设实际意义阈值，统计显著性不能单独证明差异具有实际或科学决策意义。"
    text = f"Practical threshold = {fmt(threshold)} in the estimate’s units. "
    if estimate is None:
        return text + "No estimate is available for this comparison."
    text += "The absolute estimate " + ("reaches" if abs(estimate) >= threshold else "falls below") + " the threshold. "
    if not interval:
        return text + "No interval is available to assess uncertainty relative to the threshold."
    low, high = interval
    if low >= threshold or high <= -threshold:
        return text + "The entire 95% interval reaches the threshold in one direction."
    if max(abs(low), abs(high)) < threshold:
        return text + "The entire 95% interval is below the threshold in magnitude."
    return text + "The 95% interval includes values on both sides of the magnitude threshold."


def paragraphs(value):
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    if not all(isinstance(item, str) for item in items):
        raise ValueError("Report text must be a string or a list of strings.")
    return [line for item in items for line in ("", item.strip())]


def render(studies, audit, plan=None):
    plan = plan or {}
    title = plan.get("title", "Statistical analysis report")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("Report title must be nonempty text.")
    lines = ["# " + cell(title.strip()), *paragraphs(plan.get("study_context")), "", "## Study summary", ""]
    if any(s["order"].get("exploratory") for s in studies):
        lines += ["> **探索性筛查，不可冒充预设验证。** Exploratory tests share one Holm family. "
                  "Questions follow source order and sample support.", ""]
    lines += ["| Study | Source | Method | Direction / Contrast | Unit | N (excluded) | Estimate | 95% CI | "
              "Effect Size | Statistic | df | Raw p | Adjusted p |",
              "|---|---|---|---|---|---:|---:|---:|---|---:|---:|---:|---:|"]
    for s in studies:
        q, row = s["order"], summary(s)
        identity = str(s["id"]) + (" (primary)" if s.get("primary") else "")
        if s.get("status") == "unavailable":
            identity += " (unavailable)"
        lines.append("| " + " | ".join(map(cell, [identity, q["sheet"], row["method"], row["direction"],
                     s["unit"], f"{s['n']} ({len(s['omitted'])})", fmt(row["estimate"]), ci(row["ci"]),
                     row["effect"], row["statistic"], df_text(row["df"]) if row["df"] is not None else "—",
                     fmt(row["p"]) if row["p"] is not None else "—",
                     fmt(row["adjusted"]) if row["adjusted"] is not None else "—"])) + " |")
    lines += ["", "N counts observations or complete pairs. Parentheses count excluded source rows after filtering. "
              "Dashes indicate unavailable or inapplicable tests. OLS rows show the first adjusted slope. "
              "Rank-test rows show mean contrasts and their t intervals alongside rank-based tests.",
              "", "## Raw column audit", "", "| Source | Missing cells | Duplicate sets | Tukey flags | Mixed-type cells |",
              "|---|---:|---:|---:|---:|"]
    for sheet in audit["missing"]:
        counts = [sum(map(len, audit[k][sheet].values())) for k in ("missing", "outliers", "mismatches")]
        lines.append(f"| {cell(sheet)} | {counts[0]} | {len(audit['duplicates'][sheet])} | {counts[1]} | {counts[2]} |")
    lines += ["", "Outlier flags prompt review of the source measurements and study notes. Primary estimates retain valid observations."]
    for s in studies:
        order, data, row = s["order"], s["evidence"], summary(s)
        lines += ["", f"## {cell(s['id'])}. {cell(order['value'])} ({cell(s['unit'])})",
                  *paragraphs(order.get("question_text")), "",
                  f"Source {cell(order['sheet'])}. Included n = {s['n']}. Excluded rows = {len(s['omitted'])}."]
        if "where" in order:
            lines += ["", "The where filter " + json.dumps(order["where"], ensure_ascii=False, sort_keys=True)
                      + f" removed {s['filtered_count']} rows before analysis."]
        if s.get("status") == "unavailable":
            lines += ["", "**Unavailable.** " + cell(s["reason"])]
        elif order["kind"] in ("paired_compare", "group_compare"):
            metric = "eta2" if row["method"] == "welch_anova" else "mean difference"
            reported_df = df_text(row["df"]) if row["df"] is not None else "not applicable"
            lines += ["", f"{cell(row['direction'])}. {row['method']} gives {metric} = {fmt(row['estimate'])}, "
                      f"95% CI {ci(row['ci'])}, {row['statistic']}, df = {reported_df}, raw p = {fmt(row['p'])}."]
        lines += ["", *describe_model(s, row)]
        if "exploratory_holm" in s:
            lines += ["", f"Exploratory Holm p = {fmt(s['exploratory_holm'])} across {s['exploratory_family_size']} estimable tests."]
        if data.get("outlier_sensitivity"):
            lines += ["", "### Outlier sensitivity", "", sensitivity_text(data)]
        repeat = s.get("duplicate_sensitivity")
        if repeat:
            lines += ["", "### Duplicate sensitivity", "",
                      f"The primary analysis retains exact duplicates. Removing later copies gives refit n = {fmt(repeat['n'])}."]
            if repeat.get("evidence"):
                other = summary(dict(s, evidence=repeat["evidence"]))
                lines.append(f"Refit p = {fmt(other['p'])}. Refit estimate = {fmt(other['estimate'])}.")
            else:
                lines.append(cell(repeat.get("reason", "Refit not estimable.")))
        lines += ["", f"Chart type = {s['chart_type']}. Chart selection (chart_rationale) — {s['chart_rationale']}",
                  "", practical(row, order.get("practical_threshold")), *paragraphs(order.get("narrative"))]
        if s["limits"]:
            lines.extend(["", "Interpretation limits", ""] + ["- " + cell(w) for w in s["limits"]])
    lines.extend(["", "## Interpretation", "",
                  "Rank differences do not by themselves identify a difference in medians. Mean intervals describe "
                  "uncertainty about the mean. They do not predict individual observations. A large p-value does not demonstrate equivalence. "
                  "Confirm that the study sampling design supports the independence assumptions for each test."])
    if plan.get("conclusions"):
        lines += ["", "## Conclusions", *paragraphs(plan["conclusions"])]
    return "\n".join(lines) + "\n"


def typeset(ctx, previous):
    """Generate a readable Markdown report using only verified stage records."""
    studies = previous["studies"]
    if not studies:
        raise ValueError("No studies available for reporting.")
    path = report_location(ctx)
    encoded = render(studies, previous["audit"], ctx.plan).encode("utf-8")
    atomic_write(path, encoded)
    if path.read_bytes() != encoded:
        raise ValueError("Written report differs from the statistical evidence.")
    ctx.watch(path)
    return {"studies": studies, "report": path.name, "audit": previous["audit"],
            "warnings": previous["warnings"], "published_sha256": {path.name: fingerprint(path)}}


if __name__ == "__main__":
    run_stage(3, typeset)
