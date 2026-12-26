import sys; sys.dont_write_bytecode = True

from scan_columns import atomic_write, fingerprint, report_location, run_stage


def cell(value):
    return str(value).replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def fmt(x):
    return "not estimable" if x is None else format(x, ".9g")


def ci(pair):
    return "[" + ", ".join(map(fmt, pair)) + "]" if pair is not None else "not available"


def describe_groups(data, order):
    lines = [f"Stations are grouped by {cell(order['by'])}. The primary test is {data['primary']}.",
             "", "| Group | n | Mean | SD | Mean 95% CI | Shapiro p |",
             "|---|---:|---:|---:|---:|---:|"]
    for row in data["cells"]:
        normal = row["shapiro"]
        lines.append(f"| {cell(row['label'])} | {row['n']} | {fmt(row['mean'])} | {fmt(row['sd'])} | "
                     f"{ci(row['mean95'])} | {fmt(normal['p'] if normal else None)} |")
    lines += ["", "Median-centered Levene p = " + fmt((data.get("levene") or {}).get("p")) + "."]
    if order["test"] == "auto":
        lines += ["The prespecified rule selects ANOVA only when all normality and variance checks "
                  "are estimable and have p ≥ 0.05. Otherwise it selects Kruskal–Wallis."]
    for method, stat, effect in (("anova", "F", "eta2"), ("kruskal", "H", "epsilon2")):
        test = data[method]
        if test:
            lines += [f"- {method} gives {stat} = {fmt(test[stat])}, p = {fmt(test['p'])}, "
                      f"{effect} = {fmt(test[effect])}."]
    if not data[data["primary"]]:
        lines += ["Insufficient variation for the primary test. The group summaries remain descriptive."]
    lines += ["", "| Left vs right | Difference | Welch 95% CI | Welch Holm p | U Holm p | Hedges g |",
              "|---|---:|---:|---:|---:|---:|"]
    for row in data["pairs"]:
        lines += [f"| {cell(row['left'])} vs {cell(row['right'])} | {fmt(row['difference'])} | "
                  f"{ci(row['difference95'])} | {fmt((row['welch'] or {}).get('holm'))} | "
                  f"{fmt(row['mwu']['holm'])} | {fmt(row['g'])} |"]
    trim = data["trim"]
    lines += ["", f"Within-group Tukey sensitivity retained {trim['n']} observations. "
              f"The primary sample retains all valid readings. Differences run left minus right."]
    return lines


def describe_model(data, order):
    kind = order["kind"]
    if kind == "groups":
        return describe_groups(data, order)
    if kind == "risk":
        return [f"The event was {cell(order['event'])} in the exposed group {cell(order['exposed'])}. "
                f"Fisher p = {fmt(data['fisher_p'])}. Risk difference = {fmt(data['risk_difference'])} "
                f"with Newcombe 95% CI {ci(data['risk_difference95'])}. "
                f"The half-cell corrected odds ratio is {fmt(data['odds_ha'])} with CI {ci(data['odds95'])}."]
    if kind == "linear":
        refit = data["refit"]
        lines = [f"OLS includes an intercept. R² = {fmt(data['r2'])}.", "",
                 "| Predictor | Coefficient | HC3 SE | 95% CI | Refit |", "|---|---:|---:|---:|---:|"]
        for i, name in enumerate(data["names"]):
            lines += [f"| {cell(name)} | {fmt(data['beta'][i])} | {fmt(data['hc3'][i])} | "
                      f"{ci(data['beta95'][i])} | {fmt(refit['beta'][i] if refit else None)} |"]
        lines += ["", "Rows with Cook's D above 4/n: " + (", ".join(map(str, data["flagged"])) or "none") + ".",
                  "RESET-2 p = " + fmt((data.get("reset2") or {}).get("p")) + "."]
        return lines
    if kind == "correlation":
        return [f"Association between {cell(order['x'])} and {cell(order['y'])} in complete records.", "",
                "| Method | Coefficient | Fisher-z 95% CI | Two-sided p | Holm p | Family |",
                "|---|---:|---:|---:|---:|---|",
                f"| {order['method'].title()} | {fmt(data['estimate'])} | {ci(data['ci'])} | "
                f"{fmt(data['p'])} | {fmt(data['holm_p'])} | {cell(order['family'])} |", "",
                "Spearman intervals are approximate. No Fisher-z interval is reported when n ≤ 3."]
    if kind == "paired_compare":
        first, second = map(cell, order["levels"])
        return [f"Pairs use {cell(order['subject'])}. The difference is {second} minus {first}. "
                f"The complete-pair mean difference is {fmt(data['mean_difference'])}. "
                f"The marginal mean difference is {fmt(data['marginal_difference'])}. "
                f"{order['method']} gives p = {fmt(data['p'])} and interval {ci(data['ci'])}. "
                "Marginal means can include unmatched observations."]
    if kind == "categorical":
        return [f"Pearson chi-square = {fmt(data.get('statistic'))} with {fmt(data.get('df'))} degrees of freedom. "
                f"Cramer's V = {fmt(data.get('cramers_v'))}. Estimated p = {fmt(data.get('p'))}."]
    return [f"Method {order['method']} yielded estimate {fmt(data.get('estimate'))}, "
            f"95% CI {ci(data.get('ci'))}, and p = {fmt(data.get('p'))}."]


def render(studies, audit):
    lines = ["# Tributary monitoring results", "", "## Raw column audit", "",
             "| Source | Missing cells | Duplicate sets | Tukey flags | Mixed-type cells |",
             "|---|---:|---:|---:|---:|"]
    for sheet in audit["missing"]:
        counts = [sum(map(len, audit[k][sheet].values())) for k in ("missing", "outliers", "mismatches")]
        lines.append(f"| {cell(sheet)} | {counts[0]} | {len(audit['duplicates'][sheet])} | {counts[1]} | {counts[2]} |")
    lines += ["", "Outlier flags prompt review of the hydrograph and sampling notes. Primary estimates retain these observations."]
    for i, study in enumerate(studies, 1):
        order = study["order"]
        unit = f" ({cell(order['unit'])})" if "unit" in order else ""
        lines += ["", f"## {i}. {cell(order['value'])}{unit}", "",
                  f"Source {cell(order['sheet'])}. Included n = {study['n']}. "
                  f"Excluded rows = {len(study['omitted'])}.", ""]
        lines.extend(describe_model(study["evidence"], order))
        repeat = study.get("duplicate_sensitivity")
        if repeat:
            lines += ["", "### Duplicate sensitivity", "",
                      f"The primary analysis retains exact duplicates. Removing later copies gives refit n = "
                      f"{fmt(repeat['n'])}."]
            other = repeat.get("evidence")
            if other:
                probability = (other.get(other.get("primary")) or {}).get("p", other.get("fisher_p", other.get("p")))
                lines += [f"Refit p = {fmt(probability)}. "
                          f"Refit estimate or R² = {fmt(other.get('estimate', other.get('r2')))}."]
            else:
                lines.append(cell(repeat.get("reason", "Refit not estimable.")))
        if study["limits"]:
            lines.extend(["", "Interpretation limits", ""] + ["- " + cell(w) for w in study["limits"]])
    lines.extend(["", "## Interpretation", "",
                  "Rank differences do not by themselves identify a difference in medians. Mean intervals describe "
                  "uncertainty about the mean, not individual observations. A large p-value does not demonstrate equivalence. "
                  "Confirm that the station sampling design supports independent observations before interpreting these estimates."])
    return "\n".join(lines) + "\n"


def typeset(ctx, previous):
    """Generate a readable Markdown report using only verified stage records."""
    studies = previous["studies"]
    if not studies:
        raise ValueError("No studies available for reporting.")
    path = report_location(ctx)
    encoded = render(studies, previous["audit"]).encode("utf-8")
    atomic_write(path, encoded)
    if path.read_bytes() != encoded:
        raise ValueError("Written report differs from the statistical evidence.")
    ctx.watch(path)
    return {"studies": studies, "report": path.name, "audit": previous["audit"],
            "warnings": previous["warnings"], "published_sha256": {path.name: fingerprint(path)}}


if __name__ == "__main__":
    run_stage(3, typeset)
