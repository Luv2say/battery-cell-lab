import sys; sys.dont_write_bytecode = True

import ast
import csv
import json
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

from inference import STATISTIC_LABELS, analyze, holm, normalize_order
from map_feeds import atomic, unit_hint


def dataset(path):
    rows, keys = [], []
    with path.open(encoding="utf-8", newline="") as stream:
        for entry in csv.DictReader(stream, strict=True):
            key = json.loads(entry["sample_key"])
            row = {field.split(".", 1)[1]: value for field, value in entry.items()
                   if field.startswith(("raw.", "derived."))}
            row.setdefault("reading", entry["reading"])
            row.setdefault("stratum", entry["stratum"])
            rows.append(row)
            keys.append(key)
    return rows, keys


def _provenance(result, order, plan):
    """Trace derived operands back to source headers without assigning one endpoint's unit to another."""
    aliases = {entry["alias"]: entry["sheet"] for entry in plan.get("attach", [])}
    derived = plan.get("derive", {})
    if isinstance(derived, list):
        derived = {item["name"]: item.get("expression", item.get("expr")) for item in derived}
    fields, seen = [], set()

    def trace(column):
        if column in seen:
            return
        seen.add(column)
        if column in derived:
            tree = ast.parse(derived[column], mode="eval")
            functions = {node.func for node in ast.walk(tree) if isinstance(node, ast.Call)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node not in functions:
                    trace(node.id)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "col":
                    trace(node.args[0].value)
            return
        prefix, dot, suffix = column.partition(".")
        if dot and prefix in aliases:
            table, column = aliases[prefix], suffix
        else:
            table = plan.get("anchor", "")
        fields.append({"table": table, "column": column})

    for column in result["source_columns"]:
        trace(column)
    result["source_fields"] = fields
    result["source_tables"] = list(dict.fromkeys(entry["table"] for entry in fields))
    endpoint = order.get("value") or order.get("after")
    if "unit" in order:
        result["unit"] = order["unit"]
    elif result["kind"] in ("correlation", "categorical") or result["method"] in ("mann_whitney", "anova", "kruskal"):
        result["unit"] = "dimensionless"
    elif endpoint and endpoint == plan.get("value") and plan.get("unit"):
        result["unit"] = plan["unit"]
    elif endpoint:
        result["unit"] = unit_hint(endpoint, [], []).get("unit", "")


def calculate(path, plan, *, verify=False):
    rows, keys = dataset(path)
    analyses, identifiers = [], set()
    for index, spec in enumerate(plan.get("analyses", []), 1):
        order = normalize_order(spec, plan)
        name = order.get("id", f"test-{index}")
        if not isinstance(name, str) or not name.strip() or name in identifiers:
            raise ValueError("Analysis IDs must be nonempty and unique")
        identifiers.add(name)
        result = analyze(rows, order, keys)
        _provenance(result, order, plan)
        result.update(id=name, order=order, figure=f"inference-{index}.svg",
                      ci_half_width=(result["ci"][1] - result["ci"][0]) / 2 if result["ci"] else None)
        if verify:
            from independent import verify_analysis
            verify_analysis(rows, order, keys, result)
        analyses.append(result)
    if analyses and not any(item["status"] == "ok" for item in analyses):
        reasons = ", ".join(f"{r['id']} ({r['reason']})" for r in analyses)
        raise ValueError("No prespecified analysis is estimable. " + reasons)
    family = [item for item in analyses if item["kind"] not in ("describe", "exploratory")]
    for item, corrected in zip(family, holm([r["p"] for r in family])):
        item["p_holm"] = corrected
    return analyses, rows, keys


def observation_points(item, rows, keys):
    """Retrieve values by the exact included keys so excluded measurements cannot enter inference figures."""
    from inference import number
    index = {tuple(key): row for key, row in zip(keys, rows)}
    order, kind = item["order"], item["kind"]
    wide_paired = (kind == "paired_compare" and "before" in order and "after" in order and "levels" not in order)
    levels = {label: i for i, label in enumerate(item.get("levels", []))}
    first_col = (item.get("columns")[0]["column"] if kind == "exploratory" and item.get("columns") else None)
    for position, key in enumerate(item["member_keys"]):
        row = index[tuple(key)]
        if kind == "correlation":
            x, y = float(row[order["x"]]), float(row[order["y"]])
            yield key, x, y
        elif kind == "ols":
            x, y = float(row[order["terms"][0]]), float(row[order["value"]])
            yield key, x, y
        elif kind == "categorical":
            x = int(row[order["by"]].strip() == str(order["exposed"]))
            y = int(row[order["value"]].strip() == str(order["event"]))
            yield key, x, y
        elif wide_paired:
            yield key, 0, float(row[order["before"]])
            yield key, 1, float(row[order["after"]])
        elif kind in ("group_compare", "paired_compare"):
            level = row[order["by"]].strip()
            if not levels:
                levels = {v: i for i, v in enumerate(sorted({str(r[order["by"]]).strip() for r in rows}))}
            x = levels[level]
            y = float(row[order["value"]])
            yield key, x, y
        elif kind == "exploratory":
            if first_col is not None:
                val = number(row[first_col])
                if val is not None:
                    yield key, position + 1, val
        else:
            x, y = position + 1, float(row[order["value"]])
            yield key, x, y


def primary_caption(item):
    """The exact same primary result is printed in the narrative and in the SVG."""
    p = item["primary_p_value"]
    return f"{item['primary_statistic_label']} · p={p if p is not None else 'NA'}"


def chart(item, rows, keys):
    points = list(observation_points(item, rows, keys))
    spec = item["order"]
    kind = item["kind"]
    wide_paired = (kind == "paired_compare" and "before" in spec and "after" in spec and "levels" not in spec)
    if wide_paired:
        x_label = f"{spec['before']} vs {spec['after']}"
        y_label = spec.get("value") or spec.get("label") or f"{spec['after']} / {spec['before']}"
    elif kind == "exploratory":
        x_label = "Sample index"
        y_label = (item.get("columns")[0]["column"] if item.get("columns") else "Exploratory observations")
    else:
        x_label = spec.get("x") or spec.get("by") or (spec.get("terms") or ["Sample index"])[0]
        y_label = spec.get("y") or spec.get("value") or "Value"
    if kind == "categorical":
        x_label += "（1 = " + str(spec["exposed"]) + "）"
        y_label += "（1 = " + str(spec["event"]) + "）"
    x_values = [x for _, x, _ in points] or [0]
    y_values = [y for _, _, y in points] or [0]
    xmin, xmax, ymin, ymax = min(x_values), max(x_values), min(y_values), max(y_values)
    if len(item.get("levels", [])) > 1:
        xmin, xmax = 0, len(item["levels"]) - 1
    def scale(value, low, high):
        return (value - low) / (high - low) if high > low else .5
    lines = ['<svg xmlns="http://www.w3.org/2000/svg" width="840" height="470" viewBox="0 0 840 470">',
             '<rect width="840" height="470" fill="white"/>',
             '<g font-family="sans-serif" fill="#13314B">',
             f'<text x="40" y="26" font-size="20">{escape(item["id"])} · {item["method"]} · n={item["n"]}</text>',
             f'<text x="40" y="49" font-size="15" data-method={quoteattr(item["applied_method"])} '
             f'data-statistic={quoteattr(item["primary_statistic_label"])} '
             f'data-p={quoteattr(str(item["primary_p_value"]) if item["primary_p_value"] is not None else "NA")}>'
             f'{escape(primary_caption(item))}</text>',
             f'<text x="110" y="73" font-size="15">{escape(str(y_label))}</text>',
             f'<text x="440" y="448" text-anchor="middle">{escape(str(x_label))}</text>',
             '<path d="M100 82V380H795" fill="none" stroke="#435F74"/>']
    for v, y in [(ymin, 364), (ymax, 99)] if ymin != ymax else [(ymin, 232)]:
        lines.append(f'<text x="89" y="{y}" text-anchor="end">{v:.5g}</text>')
    levels = []
    if wide_paired:
        levels = [str(spec["before"]), str(spec["after"])]
    elif kind in ("paired_compare", "group_compare"):
        source = {tuple(k): row for k, row in zip(keys, rows)}
        levels = item.get("levels") or sorted({source[tuple(key)][spec["by"]].strip() for key, _, _ in points})
    ticks = list(enumerate(levels)) if levels else [(x, f"{x:.5g}") for x in dict.fromkeys((xmin, xmax))]
    for v, label in ticks:
        px = 125 + 645 * scale(v, xmin, xmax)
        lines.append(f'<text x="{px:.4f}" y="407" text-anchor="middle">{escape(label)}</text>')
    previous = None
    for i, (key, x, y) in enumerate(points):
        px, py = 125 + 645 * scale(x, xmin, xmax), 360 - 265 * scale(y, ymin, ymax)
        if kind in ("group_compare", "categorical"):
            px += ((i * 0.61803398875) % 1 - .5) * 21
        if kind == "paired_compare" and i % 2:
            lines.append(f'<path d="M{previous[0]:.4f} {previous[1]:.4f}L{px:.4f} {py:.4f}" stroke="#9DADB7"/>')
        previous = px, py
        tag = quoteattr(json.dumps(key, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
        lines.append(f'<circle data-key={tag} data-x="{x}" data-y="{y}" cx="{px:.4f}" cy="{py:.4f}" '
                     'r="4.2" fill="#00759B" fill-opacity=".75" stroke="white" stroke-width=".6"/>')
    if not points:
        lines.append('<text x="300" y="230">No complete observations</text>')
    lines.append("</g></svg>")
    return ("\n".join(lines) + "\n").encode()


def describe_tests(analyses):
    if not analyses:
        return ""
    def val(v):
        return "Not estimable" if v is None else str(v)
    def cell(text):
        return str(text).replace("|", "\\|").replace("\n", " ")
    def bounds(ci):
        return "Not applicable" if not ci else f"{val(ci[0])} to {val(ci[1])}"
    lines = ["", "## Prespecified analyses", "", "Each analysis uses complete observations for its required columns. Paired n counts complete pairs. Other counts refer to rows. "
             "The table reports two-sided p-values, within-family Holm adjustments and 95% intervals.", "",
             "| Analysis | Method | n | Estimate | Interval | p | Holm p |", "|---|---|---:|---:|---|---:|---:|"]
    for item in analyses:
        lines.append(f"| {cell(item['id'])} | {item['method']} | {item['n']} | {val(item['estimate'])} | "
                     f"{bounds(item['ci'])} | {val(item['p'])} | {val(item.get('p_holm'))} |")
    for item in analyses:
        lines += ["", "### " + cell(item["id"]), ""]
        order = item["order"]
        kind = item["kind"]
        source = ", ".join(f"{cell(entry['table'])} / {cell(entry['column'])}" for entry in item["source_fields"])
        columns = ", ".join(cell(col) for col in item["source_columns"])
        reasons = ", ".join(f"{cell(k)} ({v})" for k, v in item["exclusion_reasons"].items()) or "none"
        unit = cell(item["unit"] or "unspecified")
        lines += [f"Source fields {source or 'none'}. Analysis columns {columns or 'none'}. Unit {unit}.",
                  f"Linked rows {item['original_n']} → {item['n']} {'complete pairs' if kind == 'paired_compare' else 'observations'}. "
                  f"Excluded {item['excluded_n']} rows. Reasons {reasons}.",
                  f"Method {item['applied_method']}. {primary_caption(item)}. "
                  f"Statistic {val(item['primary_statistic'])}. Status {item['status']}. "
                  f"95% interval {bounds(item['ci'])}. {item['figure']} plots observed values without error bars."]
        if item.get("p_method"):
            lines.append(f"Probability calculation {item['p_method']}.")
        if item.get("contrast_direction"):
            lines.append(f"Contrast direction {cell(item['contrast_direction'])}.")
        if item["status"] == "not_estimable":
            lines += ["- " + cell(w) for w in item["warnings"]]
            continue
        if kind == "paired_compare":
            if item.get("format") == "wide" or ("before" in order and "after" in order and "levels" not in order):
                lhs, rhs = order["after"], order["before"]
            else:
                lhs, rhs = item["levels"][1], item["levels"][0]
            lines.append(f"For complete pairs, the contrast is {cell(lhs)} minus {cell(rhs)}. "
                         f"The mean paired difference is {val(item['mean_difference'])}. The difference between the available marginal means is "
                         f"{val(item['marginal_difference'])}. The denominators can differ.")
        elif kind == "exploratory":
            if item.get("columns"):
                lines += ["", "| Column | n | Missing | Mean | SD | Median | Min | Max |",
                          "|---|---:|---:|---:|---:|---:|---:|---:|"]
                for col in item["columns"]:
                    lines.append(f"| {cell(col['column'])} | {col['n']} | {col['missing']} | {val(col['mean'])} | "
                                 f"{val(col['sd'])} | {val(col['median'])} | {val(col['min'])} | {val(col['max'])} |")
            for corr in item.get("correlations", []):
                lines.append(f"- Exploratory Pearson r({cell(corr['x'])}, {cell(corr['y'])}) = {val(corr['r'])} "
                             f"(n={corr['n']}, p={val(corr['p'])}).")
        elif kind == "group_compare":
            for group in item["groups"]:
                lines.append(f"- {cell(group['level'])} includes {group['n']} observations, with mean {val(group['mean'])} "
                             f"and sample SD {val(group['sd'])}.")
            for pair in item.get("comparisons", []):
                lines.append(f"- {cell(pair['levels'][0])} versus {cell(pair['levels'][1])} uses {pair['method']}. "
                             f"The within-family Holm p-value is {val(pair['p_holm'])}.")
        elif kind == "correlation":
            lines.append(f"The correlation between {cell(order['x'])} and {cell(order['y'])} is {val(item['estimate'])}. "
                         "Fisher z intervals for rank correlations are approximate. Association does not establish causation.")
        elif kind == "ols" and "coefficients" in item:
            lines += ["", "| Variable | Coefficient | HC3 standard error | Interval |", "|---|---:|---:|---|"]
            for b in item["coefficients"]:
                lines.append(f"| {cell(b['term'])} | {val(b['estimate'])} | {val(b['hc3_se'])} | {bounds(b['ci'])} |")
            lines += ["", f"Cook’s distance exceeded 4/n for {len(item['influential_keys'])} rows. "
                      f"The RESET-2 p-value is {val((item['reset_2'] or {}).get('p'))}. The primary model retains these rows."]
        elif kind == "categorical":
            lines.append(f"The odds ratio for the exposed versus reference group is {val(item.get('odds_ratio'))}. The risk difference is "
                         f"{val(item.get('risk_difference'))}.")
        lines += ["- " + cell(w) for w in item["warnings"]]
    return "\n".join(lines) + "\n"


def evidence(work, analyses, rows, keys, verify=False):
    names = []
    for item in analyses:
        name = item["figure"]
        expected = chart(item, rows, keys)
        if verify:
            root = ET.parse(work / name).getroot()
            captions = root.findall(".//{*}text[@data-method]")
            p_value = str(item["p"]) if item["p"] is not None else "NA"
            if (len(captions) != 1 or captions[0].text != primary_caption(item)
                    or captions[0].get("data-method") != item["method"]
                    or captions[0].get("data-statistic") != STATISTIC_LABELS[item["method"]]
                    or captions[0].get("data-p") != p_value):
                raise ValueError("Inference figure primary statistic or p-value differs for " + name)
            if (work / name).read_bytes() != expected:
                raise ValueError("Inference figure membership, coordinates or sample size differ from the source calculation for " + name)
        else:
            atomic(work / name, expected)
        names.append(name)
    return names


if __name__ == "__main__":
    # Direct execution of a support module defaults to the read-only case survey.
    from map_feeds import discover, run_stage
    flags = sys.argv[1:] or ["--help"]
    if "--build" not in flags:
        flags = ["--inspect", *flags]
    run_stage(1, discover, flags)
