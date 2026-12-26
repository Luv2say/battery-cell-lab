import sys; sys.dont_write_bytecode = True

import csv
import json
import math
from xml.sax.saxutils import escape, quoteattr

from inference import analyze, holm
from map_feeds import atomic, save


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


def calculate(path, plan, *, verify=False):
    rows, keys = dataset(path)
    analyses, identifiers = [], set()
    for index, spec in enumerate(plan.get("analyses", []), 1):
        order = dict(spec)
        order.setdefault("kind", order.get("type", "describe"))
        if order["kind"] != "correlation":
            order.setdefault("value", order.get("y", order.get("metric", plan["value"])))
        if order["kind"] in ("group_compare", "paired_compare", "categorical"):
            for alias in ("group", "series", "hue", "color"):
                if alias in order:
                    order.setdefault("by", order[alias])
        name = order.get("id", f"test-{index}")
        if not isinstance(name, str) or not name.strip() or name in identifiers:
            raise ValueError("Analysis IDs must be nonempty and unique")
        identifiers.add(name)
        if order["kind"] in ("group_compare", "paired_compare", "categorical"):
            order.setdefault("by", plan["group"])
        result = analyze(rows, order, keys)
        result.update(id=name, order=order, figure=f"inference-{index}.svg",
                      ci_half_width=(result["ci"][1] - result["ci"][0]) / 2 if result["ci"] else None)
        if verify and result["n"]:
            from independent import verify_analysis
            verify_analysis(rows, order, keys, result)
        analyses.append(result)
    if analyses and not any(item["n"] and (item["kind"] == "describe" or item["p"] is not None)
                            for item in analyses):
        raise ValueError("No prespecified analysis is estimable. Check complete samples, factor levels and variance.")
    family = [item for item in analyses if item["kind"] != "describe"]
    for item, corrected in zip(family, holm([r["p"] for r in family])):
        item["p_holm"] = corrected
    return analyses, rows, keys


def observation_points(item, rows, keys):
    """Retrieve values by the exact included keys so excluded measurements cannot enter inference figures."""
    index = {tuple(key): row for key, row in zip(keys, rows)}
    order, kind = item["order"], item["kind"]
    levels = {}
    for position, key in enumerate(item["member_keys"]):
        row = index[tuple(key)]
        if kind == "correlation":
            x, y = float(row[order["x"]]), float(row[order["y"]])
        elif kind == "ols":
            x, y = float(row[order["terms"][0]]), float(row[order["value"]])
        elif kind == "categorical":
            x = int(row[order["by"]].strip() == str(order["exposed"]))
            y = int(row[order["value"]].strip() == str(order["event"]))
        elif kind in ("group_compare", "paired_compare"):
            level = row[order["by"]].strip()
            x = levels.setdefault(level, len(levels))
            y = float(row[order["value"]])
        else:
            x, y = position + 1, float(row[order["value"]])
        yield key, x, y


def chart(item, rows, keys):
    points = list(observation_points(item, rows, keys))
    spec = item["order"]
    kind = item["kind"]
    x_label = spec.get("x") or spec.get("by") or (spec.get("terms") or ["Sample index"])[0]
    y_label = spec.get("y") or spec.get("value")
    if kind == "categorical":
        x_label += "（1 = " + str(spec["exposed"]) + "）"
        y_label += "（1 = " + str(spec["event"]) + "）"
    x_values = [x for _, x, _ in points] or [0]
    y_values = [y for _, _, y in points] or [0]
    xmin, xmax, ymin, ymax = min(x_values), max(x_values), min(y_values), max(y_values)
    def scale(value, low, high):
        return (value - low) / (high - low) if high > low else .5
    lines = ['<svg xmlns="http://www.w3.org/2000/svg" width="840" height="470" viewBox="0 0 840 470">',
             '<rect width="840" height="470" fill="white"/>',
             '<g font-family="sans-serif" fill="#13314B">',
             f'<text x="40" y="36" font-size="21">{escape(item["id"])} · {item["method"]} · n={item["n"]}</text>',
             f'<text x="110" y="67" font-size="15">{escape(y_label)}</text>',
             f'<text x="440" y="448" text-anchor="middle">{escape(x_label)}</text>',
             '<path d="M100 82V380H795" fill="none" stroke="#435F74"/>']
    for v, y in [(ymin, 364), (ymax, 99)] if ymin != ymax else [(ymin, 232)]:
        lines.append(f'<text x="89" y="{y}" text-anchor="end">{v:.5g}</text>')
    levels = []
    if kind in ("paired_compare", "group_compare"):
        source = {tuple(k): row for k, row in zip(keys, rows)}
        levels = list(dict.fromkeys(source[tuple(key)][spec["by"]].strip() for key, _, _ in points))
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
        return "Not estimable" if v is None else f"{v:.7g}"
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
        lines.append(f"The analysis included {item['n']} units and excluded {len(item['exclusions'])} rows. See {item['figure']}.")
        if kind == "paired_compare":
            lines.append(f"For complete pairs, the contrast is {cell(order['levels'][1])} minus {cell(order['levels'][0])}. "
                         f"The mean paired difference is {val(item['mean_difference'])}. The difference between the available marginal means is "
                         f"{val(item['marginal_difference'])}. The denominators can differ.")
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
