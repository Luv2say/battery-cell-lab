import sys; sys.dont_write_bytecode = True

import argparse
import csv
import io
import json
import math
import os
import statistics
import struct
import textwrap
import unicodedata
import warnings
import xml.etree.ElementTree as ET
from collections import Counter
from copy import copy
from fractions import Fraction
from map_feeds import atomic, digest, get_tables, load, run_stage, save
from pathlib import Path
import secrets
import shutil
from contextlib import contextmanager
from xml.sax.saxutils import escape
from basin_plan import calculate, describe_tests, evidence
from safe_data import derive_rows


@contextmanager
def scratch_area(parent):
    folder = Path(parent) / ("run-" + secrets.token_hex(6))
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def describe(values):
    n = len(values)
    if not n:
        raise ValueError("No measurements are available for analysis")
    return {"n": n, "mean": math.fsum(values) / n,
            "sd": statistics.stdev(values) if n > 1 else None}


def cut(sorted_values, fraction):
    position = (len(sorted_values) - 1) * fraction
    left = int(position)
    a, b = sorted_values[left], sorted_values[math.ceil(position)]
    return a + (b - a) * (position - left)


def summarize(path):
    groups, observations = {}, []
    with path.open(encoding="utf-8", newline="") as stream:
        for entry in csv.DictReader(stream, strict=True):
            key = json.loads(entry["sample_key"])
            label, value = entry["stratum"], float(entry["reading"])
            if not math.isfinite(value) or not label or not isinstance(key, list) or not key:
                raise ValueError("Cleaned observations contain an invalid key, group or nonfinite reading")
            observations.append((key, label, value))
            groups.setdefault(label, []).append(value)
    strata, limits = [], {}
    for label, values in groups.items():
        ordered = sorted(values)
        q1, q3 = cut(ordered, .25), cut(ordered, .75)
        margin = 1.5 * (q3 - q1)
        lo, hi = limits[label] = [q1 - margin, q3 + margin]
        core = [v for v in values if lo <= v <= hi]
        strata.append({"label": label, "primary": describe(values), "sensitivity": describe(core),
                       "fences": [lo, hi]})
    tails, inside = [], []
    for key, label, value in observations:
        lo, hi = limits[label]
        if value < lo or value > hi:
            tails.append(key)
        else:
            inside.append(value)
    return {"primary": describe([v for _, _, v in observations]), "sensitivity": describe(inside),
            "strata": strata, "outlier_keys": tails}, groups


def label_text(s):
    return str(s).replace("\r", " ").replace("\n", " ").replace("|", "\\|")


def printed(x):
    return "Not estimable" if x is None else str(x)


def render(stats, plan):
    """Generate each group row and the pooled summary from the same statistical record."""
    metric = label_text(plan["value"])
    unit = label_text(plan.get("unit") or "unit unspecified")
    group = label_text(plan.get("group") or "unstratified")
    lines = ["# River monitoring samples and sensitivity to extreme readings", "", f"The analysis measures {metric} ({unit}) and groups observations by {group}.",
             "The primary analysis retains all samples that pass linkage and quality checks. Each valid reading has equal weight in the pooled mean.", "",
             "| Scope | Primary n | Mean | Sample SD | Sensitivity n | Mean | Sample SD |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for row in [stats] + stats["strata"]:
        values = [label_text(row.get("label", "All eligible samples"))]
        values += [printed(row[track][key]) for track in ("primary", "sensitivity")
                   for key in ("n", "mean", "sd")]
        lines.append("| " + " | ".join(values) + " |")
    lines.extend(["", "SD is the sample standard deviation. A single observation cannot estimate an SD.", "",
                  "## Sensitivity analysis criteria", "",
                  "Within each group, quartiles use linear interpolation. The lower fence is Q1 − 1.5 × IQR and the upper fence is Q3 + 1.5 × IQR. "
                  "Observations on the fences remain eligible. Only the sensitivity analysis omits readings beyond the fences.", "",
                  "| Group | Lower fence | Upper fence | Temporarily omitted |", "|---|---:|---:|---:|"])
    for row in stats["strata"]:
        lo, hi = row["fences"]
        lines.append(f"| {label_text(row['label'])} | {lo} | {hi} | "
                     f"{row['primary']['n'] - row['sensitivity']['n']} |")
    lines += ["", f"The number of readings beyond the fences is {len(stats['outlier_keys'])}. "
              "See statistics.json for the affected keys and exclusions.json for linkage and quality exclusions.", "",
              "## How to read the figure", "",
              "Both panels use the same scale. Circles mark samples, crosses mark readings outside the fences and diamonds mark means. "
              "Vertical offsets separate overlapping marks. Each group label reports the number contributing to that panel.", "",
              "The comparison describes sensitivity to extreme readings. An observation outside a fence can represent a real hydrologic event. "
              "Check the sampling conditions and instrument log before interpreting it."]
    return "\n".join(lines) + "\n" + describe_tests(stats.get("analyses", []))


def families(font_manager, ft2font, words):
    """Choose installed fonts that cover the glyphs in the actual labels."""
    required = {ord(ch) for ch in words if not ch.isspace()}
    installed = {item.name for item in font_manager.fontManager.ttflist}
    preferred = ["DejaVu Sans", "Microsoft YaHei", "Noto Sans CJK SC", "Noto Sans SC",
                 "Source Han Sans SC", "WenQuanYi Zen Hei", "PingFang SC", "SimHei",
                 "DengXian", "Arial Unicode MS"]
    result = []
    for family in preferred + sorted(installed.difference(preferred)):
        if not required:
            break
        if family not in installed:
            continue
        try:
            path = font_manager.findfont(family, fallback_to_default=False)
            present = ft2font.FT2Font(path).get_charmap().keys()
        except (OSError, ValueError, RuntimeError):
            continue
        if required.intersection(present):
            required.difference_update(present)
            result.append(family)
    return result or ["DejaVu Sans"]


def portable_chart(ctx, groups, stats, plan):
    """Draw two aligned dot plots with the standard library and register only the generated vector file."""
    values = [v for group in groups.values() for v in group]
    low, high = min(values), max(values)
    length = high - low
    if not length:
        low, high, length = low - 1, high + 1, 2.
    indent = 36 + max(13 * len(name) for name in groups)
    width, height = indent + 850, len(groups) * 54 + 150
    lines = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
             f'viewBox="0 0 {width} {height}" font-family="sans-serif" font-size="13" fill="#17344a">',
             '<rect width="100%" height="100%" fill="white"/>']

    def text(x, y, value, anchor="start"):
        lines.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}">{escape(str(value))}</text>')

    text(16, 24, f'{plan["value"]} ({plan.get("unit") or "unit not provided"})')
    for i, series in enumerate(stats["strata"]):
        text(16, 90 + i * 54, series["label"])
    for panel, track in enumerate(("primary", "sensitivity")):
        start = indent + 420 * panel
        text(start, 54, f'{track.capitalize()}    N = {stats[track]["n"]}')
        for i, series in enumerate(stats["strata"]):
            y = 86 + i * 54
            lines.append(f'<path d="M {start} {y} h 320" stroke="#b1cadb"/>')
            lo, hi = series["fences"]
            for j, v in enumerate(groups[series["label"]]):
                x = start + (v - low) / length * 320
                cy = y + (j % 7 - 3) * 3
                if lo <= v <= hi:
                    lines.append(f'<circle cx="{x}" cy="{cy}" r="3" fill="#0072b2"/>')
                elif not panel:
                    lines.append(f'<path d="M {x-4} {cy-4} l 8 8 m -8 0 l 8 -8" stroke="#b34e13"/>')
            center = start + (series[track]["mean"] - low) / length * 320
            lines.append(f'<path d="M {center} {y-6} l 6 6 -6 6 -6 -6 z" stroke="white"/>')
            text(start + 339, y + 4, f'n={series[track]["n"]}')
        text(start, height - 38, f"{low:.8g}")
        text(start + 320, height - 38, f"{high:.8g}", "end")
    text(16, height - 12, "Circle = observation     Cross = outside fences     Diamond = mean")
    lines.append("</svg>")
    atomic(ctx.work / "comparison.svg", "\n".join(lines).encode("utf-8"))


def draw(ctx, groups, stats, plan):
    os.environ["MPLCONFIGDIR"] = str(ctx.work / "mpl-cache")
    try:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import font_manager, ft2font, pyplot as plt
        from matplotlib.lines import Line2D
    except ImportError:
        portable_chart(ctx, groups, stats, plan)
        return ["comparison.svg"]
    metric = str(plan["value"])
    if plan.get("unit"):
        metric += " (" + str(plan["unit"]) + ")"
    all_text = metric + "".join(groups) + "Monitoring data 0123456789"
    family = families(font_manager, ft2font, all_text)
    settings = {"font.family": family, "svg.fonttype": "none", "svg.hashsalt": "water-tails",
                "axes.unicode_minus": False, "axes.formatter.useoffset": False}
    if "text.parse_math" in matplotlib.rcParams:
        settings["text.parse_math"] = False
    ink, light, water, rust = "#17344A", "#DCE7ED", "#0072B2", "#B34E13"
    labels = [textwrap.fill(name, width=22, break_on_hyphens=False) for name in groups]
    left = .35 + .075 * max(sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in line)
                             for label in labels for line in label.split("\n"))
    spacing = max(.60, .21 * max(label.count("\n") + 1 for label in labels) + .2)
    axis_height = max(1.40, len(labels) * spacing)
    width, height = left + 10.5, axis_height + 2.0
    with warnings.catch_warnings(record=True) as notices, matplotlib.rc_context(settings):
        warnings.filterwarnings("always", message="Glyph .* missing from font.*")
        fig = plt.figure(figsize=(width, height), facecolor="white")
        try:
            fig.text(left / width, 1 - .28 / height, "Sample sensitivity", color=ink,
                     fontsize=15, fontweight="bold", va="center")
            handles = [Line2D([], [], ls="none", marker=m, ms=size, color=c, label=title)
                       for m, size, c, title in [("o", 5, water, "Observation"),
                                                 ("x", 6, rust, "Outside fences"),
                                                 ("D", 6, ink, "Mean")]]
            fig.legend(handles=handles, loc="center right", bbox_to_anchor=(.98, 1 - .28 / height),
                       ncol=3, columnspacing=1.1, handletextpad=.2, fontsize=9, frameon=False)
            first = None
            for panel, track in enumerate(("primary", "sensitivity")):
                x0 = left + panel * 5.30
                ax = fig.add_axes([x0 / width, .83 / height, 4.38 / width, axis_height / height],
                                  sharex=first)
                if first is None:
                    first = ax
                title = "A   All eligible samples" if not panel else "B   Within group fences"
                ax.set_title(title, loc="left", fontsize=11, color=ink, pad=13, fontweight="bold")
                ax.set_title(f"N = {stats[track]['n']}", loc="right", fontsize=10, color=ink, pad=13)
                ax.set_axisbelow(True)
                ax.grid(axis="x", color=light, lw=.85)
                ax.set_ylim(len(labels) - .5, -.5)
                ax.set_yticks(range(len(labels)))
                ax.set_yticklabels(labels if not panel else [""] * len(labels))
                ax.tick_params(axis="both", length=0, pad=7, colors=ink, labelsize=9)
                for side, spine in ax.spines.items():
                    spine.set_visible(side == "bottom")
                    spine.set_color("#AAC1CF")
                ax.margins(x=.08)
                ax.locator_params(axis="x", nbins=5)
                for index, row in enumerate(stats["strata"]):
                    if index % 2 == 0:
                        ax.axhspan(index - .5, index + .5, color="#F3F8FA", zorder=0)
                    lo, hi = row["fences"]
                    cloud, extremes = [], []
                    for value in groups[row["label"]]:
                        (cloud if lo <= value <= hi else extremes).append(value)
                    for points, symbol, color in ((cloud, "o", water), (extremes, "x", rust)):
                        if not points or (panel and symbol == "x"):
                            continue
                        # Deterministic offsets retain the same vertical position across panels.
                        offsets = [index + .44 * (((j * .61803398875 + .5) % 1) - .5)
                                   for j in range(len(points))]
                        ax.scatter(points, offsets, s=24 if symbol == "o" else 38, marker=symbol,
                                   alpha=.68 if symbol == "o" else 1, color=color, lw=1.3, zorder=2)
                    ax.scatter(row[track]["mean"], index, marker="D", color=ink, s=68,
                               edgecolors="white", linewidths=1.1, zorder=3)
                    ax.text(1.024, index, f"n={row[track]['n']}", transform=ax.get_yaxis_transform(),
                            fontsize=8.5, ha="left", va="center", color=ink)
            fig.text((left + 4.84) / width, .18 / height, metric, ha="center", fontsize=10, color=ink)
            for suffix in ("png", "svg"):
                buffer = io.BytesIO()
                options = {"metadata": {"Date": None}} if suffix == "svg" else {"dpi": 320}
                fig.savefig(buffer, format=suffix, bbox_inches="tight", pad_inches=.15, **options)
                atomic(ctx.work / ("comparison." + suffix), buffer.getvalue())
        finally:
            plt.close(fig)
    graphics = ["comparison.svg", "comparison.png"]
    if any("missing from font" in str(w.message) for w in notices):
        save(ctx.work / "font-warning.json", ["Some labels require a fallback font. Review the editable SVG."])
        graphics.append("font-warning.json")
    return graphics


def membership(analyses, source_exclusions):
    members = [{"id": r["id"], "method": r["method"], "n": r["n"], "member_keys": r["member_keys"]}
               for r in analyses]
    excluded = list(source_exclusions)
    for result in analyses:
        excluded.extend(dict(reason, analysis=result["id"]) for reason in result["exclusions"])
    return members, excluded


def compare(ctx, prior):
    """Retain the primary analysis and compare group statistics within fences using aligned plots and a report."""
    stats, groups = summarize(ctx.work / "cleaned.csv")
    if stats["primary"]["n"] != prior["included"]:
        raise ValueError("Cleaned row count differs from the join gate")
    analyses, rows, keys = calculate(ctx.work / "cleaned.csv", prior["plan"])
    stats["analyses"] = analyses
    for name in evidence(ctx.work, analyses, rows, keys):
        ctx.pin(name)
    members, exclusions = membership(analyses, load(ctx.work / "exclusions.json"))
    save(ctx.work / "members.json", members)
    save(ctx.work / "analysis-exclusions.json", exclusions)
    ctx.pin("members.json")
    ctx.pin("analysis-exclusions.json")
    save(ctx.work / "statistics.json", stats)
    atomic(ctx.work / "report.md", render(stats, prior["plan"]).encode("utf-8"))
    graphics = draw(ctx, groups, stats, prior["plan"])
    for name in ("statistics.json", "report.md", *graphics):
        ctx.pin(name)
    return stats


def insist(ok, note):
    if not ok:
        raise ValueError(note)


def verify_moments(observations, saved, scope):
    """Sum binary floats as exact fractions to verify the count, mean and sample variance."""
    n = len(observations)
    insist(n > 0 and type(saved["n"]) is int and saved["n"] == n, scope + " sample size mismatch")
    rational = list(map(Fraction.from_float, observations))
    total = sum(rational, Fraction(0))
    # Match publication precision by converting the exact sum to a float before division.
    insist(float(total) / n == saved["mean"], scope + " mean mismatch")
    if n == 1:
        insist(saved["sd"] is None, scope + " cannot report a sample standard deviation for a singleton")
    else:
        squares = sum(x * x for x in rational) - total ** 2 / n
        expected = math.sqrt(float(squares / (n - 1)))
        insist(math.isclose(saved["sd"], expected, rel_tol=2e-14, abs_tol=1e-15),
               scope + " sample standard deviation mismatch")


def verify_numbers(path, stats):
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream, strict=True))
    identifiers, values, labels = [], [], {}
    for index, row in enumerate(rows):
        identity = json.loads(row["sample_key"])
        insist(isinstance(identity, list) and identity and all(identity), "Empty sample key")
        identifiers.append(tuple(identity))
        x = float(row["reading"])
        insist(math.isfinite(x), "Nonfinite measurement")
        values.append(x)
        labels.setdefault(row["stratum"], []).append(index)
    insist(len(identifiers) == len(set(identifiers)), "The cleaned table counts a sample key twice")
    insist(list(labels) == [r["label"] for r in stats["strata"]], "Stratum labels or their order changed")
    omit = set()
    for layer in stats["strata"]:
        label = layer["label"]
        indices = labels[label]
        ordered = sorted(values[i] for i in indices)
        hinges = []
        for part in (1, 3):
            left, weight = divmod((len(ordered) - 1) * part, 4)
            edge = ordered[left]
            if weight:
                edge += (ordered[left + 1] - edge) * (weight / 4)
            hinges.append(edge)
        reach = (hinges[1] - hinges[0]) * 1.5
        edges = [hinges[0] - reach, hinges[1] + reach]
        insist(edges == layer["fences"], "Within-group fences changed for " + label)
        omit.update(i for i in indices if not edges[0] <= values[i] <= edges[1])
        verify_moments(ordered, layer["primary"], label)
        verify_moments([values[i] for i in indices if i not in omit], layer["sensitivity"], label)
    verify_moments(values, stats["primary"], "Primary analysis")
    verify_moments([x for i, x in enumerate(values) if i not in omit], stats["sensitivity"], "Sensitivity analysis")
    insist([list(identifiers[i]) for i in sorted(omit)] == stats["outlier_keys"], "Sensitivity exclusions differ by key")
    return rows, set(identifiers)


def verify_coverage(ctx, plan, identities, excluded, rows):
    sources = get_tables(ctx.raw)
    active = {plan["anchor"]: (plan["key"], "")}
    for attach in plan.get("attach", []):
        active[attach["sheet"]] = (attach["on"], attach["alias"] + ".")
    indexed = {}
    for item in excluded:
        ref = (item["sheet"], item["line"])
        insist(item["sheet"] in active and ref not in indexed and item["reasons"], "Invalid exclusion source or repeated source row")
        indexed[ref] = item
    combined = {key: {} for key in identities}
    removed = 0
    for name, (keys, prefix) in active.items():
        complete = set()
        for line, record in enumerate(sources[name], 1):
            key = tuple(record[k].strip() for k in keys)
            entry = indexed.pop((name, line), None)
            failed = any(k.lower() == "qc_flag" and v.strip().upper() == "FAIL" for k, v in record.items())
            if entry:
                insist(tuple(entry["key"]) == key and key not in identities, "The exclusion key differs from its original row")
                insist(not failed or "qc_fail" in entry["reasons"], "Missing quality-control failure")
                removed += 1
            else:
                insist(key in identities and key not in complete and not failed, "Missing exclusion or duplicate count in the join")
                complete.add(key)
                combined[key].update((prefix + k, v.strip()) for k, v in record.items())
        insist(complete == identities, "The cleaned table does not retain one record per source sample")
    insist(not indexed and removed == len(excluded), "An exclusion cannot be traced to a source table")
    for entry in rows:
        joined = combined[tuple(json.loads(entry["sample_key"]))]
        if plan.get("derive"):
            joined = derive_rows([joined], plan["derive"])[0]
        insist(float(joined[plan["value"]]) == float(entry["reading"]), "Cleaned measurement differs from its original value")
        if plan.get("group"):
            insist(joined[plan["group"]] == entry["stratum"], "Sample grouping differs from its original value")
    return {"linked_sources": len(active), "excluded_source_rows": removed,
            "scanned_rows": sum(len(sources[k]) for k in active)}


def replay(ctx, profiles, joined, stats):
    """Reindex read-only sources and replay cleaning and analysis in isolation without changing the saved gates."""
    from map_feeds import discover
    from trace_keys import profile
    from weave_samples import weave
    inventory = discover(ctx, {})
    insist(inventory == ctx.prior(1), "Source inventory mismatch during replay")
    fresh = profile(ctx, inventory)
    insist(fresh == profiles, "Mirror reconciliation, key frequencies or source profiles differ during replay")
    with scratch_area(ctx.work) as temp:
        shadow = copy(ctx)
        shadow.work, shadow.pins = Path(temp), {}
        shadow.prior = lambda step: {1: inventory, 2: fresh}[step]
        insist(weave(shadow, fresh) == joined, "Sample count or exclusion summary changed during replay")
        for name in ("cleaned.csv", "exclusions.json"):
            insist((shadow.work / name).read_bytes() == (ctx.work / name).read_bytes(),
                   "Row-level replay mismatch for " + name)
        recalculated, _ = summarize(shadow.work / "cleaned.csv")
        analyses, rows, keys = calculate(shadow.work / "cleaned.csv", fresh["plan"], verify=True)
        recalculated["analyses"] = analyses
        insist(recalculated == stats, "Replay mismatch in membership, denominator, estimate, interval or p-value")
        members, exclusions = membership(analyses, load(shadow.work / "exclusions.json"))
        insist(members == load(ctx.work / "members.json"), "Analysis members differ from the read-only source")
        insist(exclusions == load(ctx.work / "analysis-exclusions.json"), "Analysis exclusions differ from the original table")
        evidence(ctx.work, analyses, rows, keys, verify=True)
        insist(render(recalculated, fresh["plan"]).encode() == (ctx.work / "report.md").read_bytes(),
               "Report text or values differ during replay")
        return {"matched": True, "replayed_sha256": shadow.pins,
                "mirror_sets": len(fresh["reconciliation"]), "rows_checked": joined["source_rows"]}


def inspect_media(work, stats, has_png):
    root = ET.parse(work / "comparison.svg").getroot()
    insist(root.tag.endswith("svg") and root.findall(".//{*}path") and not root.findall(".//{*}image"),
           "SVG lacks vector content or substitutes raster graphics")
    text = ["".join(node.itertext()).strip() for node in root.findall(".//{*}text")]
    expected = Counter(f'n={layer[track]["n"]}' for layer in stats["strata"] for track in ("primary", "sensitivity"))
    insist(Counter(s for s in text if s.startswith("n=")) == expected, "SVG group sample size mismatch")
    totals = [f'N = {stats[track]["n"]}' for track in ("primary", "sensitivity")]
    insist([s[s.index("N = "):] for s in text if "N = " in s] == totals, "SVG total sample size mismatch")
    if not has_png:
        return {"vector": True, "backend": "stdlib", "limitation": "Matplotlib unavailable. The comparison figure is available as SVG only."}
    with (work / "comparison.png").open("rb") as stream:
        insist(stream.read(8) == b"\x89PNG\r\n\x1a\n", "Invalid PNG header")
        dpi, size = None, None
        while True:
            chunk = stream.read(8)
            insist(len(chunk) == 8, "Incomplete PNG")
            length, kind = struct.unpack(">I4s", chunk)
            data = stream.read(length)
            insist(len(data) == length and len(stream.read(4)) == 4, "Truncated PNG data")
            if kind == b"IHDR":
                size = list(struct.unpack(">II", data[:8]))
            if kind == b"pHYs" and data[-1] == 1:
                dpi = min(struct.unpack(">II", data[:8])) * .0254
            if kind == b"IEND":
                break
    insist(size and min(size) > 0 and dpi and dpi >= 300, "PNG dimensions or resolution below the required threshold")
    return {"pixels": size, "dpi": dpi, "vector": True, "backend": "matplotlib"}


def certify(ctx, previous):
    """Recompute both analyses and verify sampling units, report, figures and the output contract."""
    profiles, joined = ctx.prior(2), ctx.prior(3)
    stats = load(ctx.work / "statistics.json")
    draft = load(ctx.out / "result.json")
    insist(stats == previous and draft.get("case_id") == ctx.case["case_id"]
           and all(draft[k] == v for k, v in stats.items() if k in draft),
           "Numerical records differ from the delivery checkpoint")
    cleaned, identities = verify_numbers(ctx.work / "cleaned.csv", stats)
    exclusions = load(ctx.work / "exclusions.json")
    insist(len(exclusions) == joined["excluded"] and len(cleaned) == joined["included"], "Cleaning ledger counts changed")
    coverage = verify_coverage(ctx, joined["plan"], identities, exclusions, cleaned)
    report = (ctx.work / "report.md").read_bytes()
    insist(report == render(stats, joined["plan"]).encode("utf-8"), "Report and statistical records differ")
    repeated = replay(ctx, profiles, joined, stats)
    media = inspect_media(ctx.work, stats, "comparison.png" in ctx.pins)
    files = ["cleaned.csv", "exclusions.json", "statistics.json", "report.md", "comparison.svg", "members.json"]
    files.extend(row["figure"] for row in stats["analyses"])
    alerts = [f"{row['id']} · {message}" for row in stats["analyses"] for message in row["warnings"]]
    if "font-warning.json" in ctx.pins:
        alerts.extend(load(ctx.work / "font-warning.json"))
    if media.get("limitation"):
        alerts.append(media["limitation"])
    if stats["outlier_keys"]:
        alerts.append(f"{len(stats['outlier_keys'])} readings outside group fences were omitted only in the sensitivity analysis")
    for mirror, proof in profiles["reconciliation"].items():
        if not proof["identical"]:
            alerts.append(f"Mirror {mirror} differs from the authoritative source and was excluded from counts")
    if "comparison.png" in ctx.pins:
        files.append("comparison.png")
    for filename in files:
        target = ctx.out / filename
        material = "analysis-exclusions.json" if filename == "exclusions.json" else filename
        atomic(target, (ctx.work / material).read_bytes())
        insist(digest(target) == ctx.pins[material], "Incomplete output file " + filename)
    reasons = Counter(code for r in exclusions for code in r["reasons"])
    return {**stats, **joined, "profiles": profiles["profiles"], "reconciliation": profiles["reconciliation"],
            "report": "report.md", "cleaned": "cleaned.csv", "exclusions": "exclusions.json",
            "members": "members.json", "warnings": alerts,
            "cardinality": profiles["cardinality"], "change_record": dict(reasons), "artifacts": files,
            "published_sha256": {name: digest(ctx.out / name) for name in files},
            "verification": {**coverage, "replay": repeated, "recomputed_tracks": 2 * (1 + len(stats["strata"])),
                             "report_identical": True, "media": media, "unique_keys": len(identities)}}


def main():
    parser = argparse.ArgumentParser(description="Run the stage 4 analysis, then check prior gates before stage 5 publication.")
    from map_feeds import add_paths, path_arguments
    add_paths(parser)
    parser.add_argument("--sandbox", default="/", help="Sandbox root containing input and app")
    parser.add_argument("--stage", type=int, choices=(4, 5), help="Run only the selected stage and verify its predecessors")
    parser.add_argument("--finalize-values", type=str, help="Computed top-level contract values in JSON")
    options = parser.parse_args()
    arguments = path_arguments(options)
    if options.stage in (None, 4):
        run_stage(4, compare, arguments)
    if options.stage in (None, 5):
        if options.finalize_values:
            arguments.extend(["--finalize-values", options.finalize_values])
        run_stage(5, certify, arguments)


if __name__ == "__main__":
    main()
