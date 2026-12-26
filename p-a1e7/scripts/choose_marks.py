import sys; sys.dont_write_bytecode = True

import math
from datetime import datetime
from functools import lru_cache
from statistics import stdev

from read_series import run_stage, save


PIGMENTS = ("#0072B2", "#D55E00", "#009E73", "#CC79A7",
            "#E69F00", "#56B4E9", "#000000", "#F0E442")
MARKS = ("o", "s", "^", "D", "v", "P", "X", "<")
PATTERNS = ("//", "\\\\", "xx", "..", "++", "oo", "--", "||")
DASHES = ("-", "--", "-.", ":")
OPTIONS = {"category": ("points", "bar"), "time": ("line",),
           "continuous": ("scatter",), "distribution": ("distribution",)}
REASONS = {
    "points": "Categories follow first observation order. Individual points and means show within-group and between-group variation.",
    "bar": "Mean bars start at zero and retain observed points, uncertainty and hatch patterns.",
    "line": "Line segments connect each series at actual observation times to show temporal change.",
    "scatter": "Both axes preserve numeric distances. The plot shows observed associations without a fitted model.",
    "distribution": "Show individual measurements and add boxes only for cells with at least five readings."}
AVOID = {
    "category": ["Pie slices would imply that category values partition a whole.", "Lines imply a trajectory between unordered levels."],
    "time": ["Equally spaced bars would conceal differences in sampling intervals.", "Pie slices cannot describe time order."],
    "continuous": ["Categorical bars would distort continuous spacing.", "File order does not define a trajectory."],
    "distribution": ["One mean bar would obscure skew and tail behavior.", "The distribution does not represent parts of a whole."]}
INTERVALS = {"SD": "one sample standard deviation about the mean with denominator n−1",
             "SEM": "one standard error of the mean, equal to the sample standard deviation divided by √n",
             "95% CI": "a two-sided 95% confidence interval with half-width equal to the Student t quantile at n−1 degrees of freedom times the standard error"}


@lru_cache(maxsize=1024)
def critical(df):
    try:
        from scipy.stats import t
    except ImportError:
        return student_limit(df)
    return float(t.ppf(.975, df))


def student_limit(df):
    """Use t = sqrt(df) tan(theta) to integrate the central probability."""
    if df < 1:
        raise ValueError("Student t degrees of freedom must be a positive integer")
    left, right = 0., 16.
    for _ in range(55):
        x = (left + right) / 2
        theta = math.atan(x / math.sqrt(df))
        sine, cosine = math.sin(theta), math.cos(theta)
        exponent = (df - 1) % 2
        numerator, denominator = (sine, 1.) if exponent else (theta, math.pi / 2)
        power = cosine ** (exponent + 1)
        for k in range(exponent + 2, df, 2):
            numerator = (sine * power + (k - 1) * numerator) / k
            denominator *= (k - 1) / k
            power *= cosine * cosine
        if numerator / denominator < .95:
            left = x
        else:
            right = x
    return (left + right) / 2


def order_levels(labels, structure):
    if structure == "time":
        parsed = {label: datetime.fromisoformat(label.removesuffix("Z") + ("+00:00" if label.endswith("Z") else ""))
                  for label in labels}
        if len({v.tzinfo is None for v in parsed.values()}) > 1:
            raise ValueError("Sampling times mix offset-aware and offset-free timestamps")
    elif structure == "continuous":
        parsed = {label: float(label) for label in labels}
        if not all(math.isfinite(v) for v in parsed.values()):
            raise ValueError("Nonfinite horizontal coordinate")
    else:
        return list(labels)
    if len(set(parsed.values())) != len(parsed):
        raise ValueError("Different labels represent the same coordinate. Normalize them before plotting")
    return sorted(labels, key=parsed.__getitem__)


def group_measurements(series, x, values, kind):
    n = len(values)
    center = math.fsum(values) / n
    error = None
    if n > 1:
        error = stdev(values)
        if kind != "SD":
            error /= math.sqrt(n)
        if kind == "95% CI":
            error *= critical(n - 1)
    if not math.isfinite(center) or (error is not None and not math.isfinite(error)):
        raise ValueError("Mean or error outside the plotting range")
    return {"series": series, "x": x, "n": n, "values": values, "mean": center, "error": error}


def choose(ctx, prior):
    """Lock the mark type, observation order, cell counts, error definition and redundant visual encodings."""
    spec, rows = prior["spec"], prior["records"]
    structure = spec["structure"]
    if structure not in OPTIONS or not rows:
        raise ValueError("No eligible observations or undefined data structure")
    permitted = OPTIONS[structure]
    request = spec.get("chart", "auto")
    chart = permitted[0] if request == "auto" else request
    if chart not in permitted:
        raise ValueError(f"Unsupported chart {chart}. {' '.join(AVOID[structure])} Use {permitted[0]}.")
    kind = spec.get("error_kind", "95% CI")
    if kind not in INTERVALS:
        raise ValueError("Select SD, SEM or 95% CI")
    buckets, levels = {}, {}
    for row in rows:
        label, x, value = row["series"], row["x"], row["value"]
        if not label or not x or not math.isfinite(value):
            raise ValueError("The profile contains empty groups, missing coordinates or invalid readings")
        levels[x] = None
        buckets.setdefault(label, {}).setdefault(x, []).append(value)
    if len(buckets) > len(PIGMENTS):
        raise ValueError("More than eight series require separate panels to avoid repeating visual encodings")
    levels = order_levels(levels, structure)
    styles, cells = [], []
    for i, (series, observed) in enumerate(buckets.items()):
        styles.append({"series": series, "color": PIGMENTS[i], "marker": MARKS[i],
                       "hatch": PATTERNS[i], "dash": DASHES[i % len(DASHES)]})
        for x in levels:
            if x in observed:
                cells.append(group_measurements(series, x, observed[x], kind))
    plan = {key: spec[key] for key in ("sheet", "structure", "title", "x_label", "y_label", "unit", "dpi")}
    plan.update(chart=chart, levels=levels, styles=styles, cells=cells, n=len(rows),
                error_kind=kind, error_definition=INTERVALS[kind], palette="Okabe-Ito",
                baseline=0 if chart == "bar" else None, rationale=REASONS[chart],
                rejected=AVOID[structure], omissions=len(prior.get("excluded", [])),
                singletons=sum(cell["n"] == 1 for cell in cells))
    save(ctx.work / "encoding.json", plan)
    ctx.pin("encoding.json")
    return plan


if __name__ == "__main__":
    run_stage(2, choose)
