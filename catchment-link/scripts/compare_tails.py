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
from basin_plan import calculate, describe_tests, evidence, primary_caption
from safe_data import derive_rows, is_missing, reading_issue
from reconciliation import audit, explain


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


def group_order(labels, plan):
    levels = (plan or {}).get("levels")
    if levels is None:
        return sorted(labels)
    if (isinstance(levels, list) and plan.get("missing_policy") == "per_analysis"
            and "(missing)" in labels and "(missing)" not in levels):
        levels = [*levels, "(missing)"]
    if not isinstance(levels, list) or len(levels) != len(labels) or set(map(str, levels)) != set(labels):
        raise ValueError("Top-level levels must list each retained stratum once")
    return list(map(str, levels))


def summarize(path, plan=None):
    has_value = plan is None or plan.get("value") is not None
    groups, observations = {}, []
    counts = Counter()
    with path.open(encoding="utf-8", newline="") as stream:
        for entry in csv.DictReader(stream, strict=True):
            key = json.loads(entry["sample_key"])
            label, raw = entry["stratum"], entry["reading"]
            if not label or not isinstance(key, list) or not key:
                raise ValueError("Cleaned observations contain an invalid key or group")
            counts[label] += 1
            groups.setdefault(label, [])
            if not has_value or not raw:
                continue
            if reading_issue(raw):
                raise ValueError("Invalid measurement in cleaned observations")
            value = float(raw)
            observations.append((key, label, value))
            groups[label].append(value)
    if not counts:
        raise ValueError("No linked samples are available for analysis")
    if has_value and not observations and not (plan or {}).get("analyses"):
        raise ValueError("No valid primary readings are available for analysis")
    groups = {label: groups[label] for label in group_order(groups, plan)}
    strata, limits = [], {}
    for label, values in groups.items():
        if not values:
            empty = {"n": 0 if has_value else counts[label], "mean": None, "sd": None}
            strata.append({"label": label, "primary": empty, "sensitivity": dict(empty), "fences": None})
            continue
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
    linked_n = sum(counts.values())
    empty = {"n": 0 if has_value else linked_n, "mean": None, "sd": None}
    return {"linked_n": linked_n, "reading_missing_n": linked_n - len(observations) if has_value else 0,
            "primary_scope": "valid_readings" if has_value else "linked_coverage",
            "primary": describe([v for _, _, v in observations]) if observations else empty,
            "sensitivity": describe(inside) if inside else dict(empty),
            "strata": strata, "strata_by_label": {s["label"]: s for s in strata},
            "outlier_keys": tails}, groups


def label_text(s):
    return str(s).replace("\r", " ").replace("\n", " ").replace("|", "\\|")


def printed(x):
    return "Not estimable" if x is None else str(x)


def source_name(plan, field):
    if not field:
        return "unspecified"
    for link in plan["attach"]:
        if field.startswith(link["alias"] + "."):
            return link["sheet"] + " / " + field.split(".", 1)[1]
    derived = plan.get("derive", {})
    if isinstance(derived, list):
        derived = {d["name"]: d.get("expression", d.get("expr")) for d in derived}
    if field in derived:
        return field + " = " + str(derived[field])
    return plan["anchor"] + " / " + field


def check_summary(stats, paths):
    """Distinguish a direct numerical check from the separate whole-table mirror review."""
    checks = [c for c in stats["reconciliation_checks"] if c["kind"] == "sql"
              and isinstance(c["target"], str) and c["target"].startswith(paths)]
    if not checks:
        return "No direct SQL check."
    return "SQL checks — " + ", ".join(
        f"{label_text(c['id'])} ({'required' if c['required'] else 'optional'}, {c['status']})"
        for c in checks) + "."


def flow_notes(stats, plan):
    funnel = stats["funnel"]
    steps = [funnel[k] for k in ("original_n", "matched_n", "linked_n")]
    path = " → ".join(map(str, steps))
    lines = ["", "## Sample flow", "",
             f"{label_text(funnel['sheet'])} • original → matched → retained after source checks = {path}.",
             "Data rows are numbered from 1 after each header. Each excluded source row is counted once."]
    if plan.get("value"):
        lines.append(f"Valid readings = {stats['primary']['n']} of {stats['linked_n']}. "
                     f"Retained rows without a valid reading = {stats['reading_missing_n']}. "
                     + check_summary(stats, ("primary.",)))
    for entry in stats["source_exclusions"] + stats["reading_issues"]:
        disposition = "reading unavailable, row retained" if "column" in entry else "source row excluded"
        reason = ", ".join(entry["reasons"])
        if entry.get("missing_sheets"):
            reason += " (missing " + ", ".join(entry["missing_sheets"]) + ")"
        lines.append(f"- {label_text(entry['sheet'])} row {entry['line']} — {label_text(reason)} ({disposition})")
    if stats["analyses"]:
        lines += ["", "Each sequence continues from the retained rows to the analysis n. Paired n counts pairs."]
    for index, item in enumerate(stats["analyses"]):
        provenance = ", ".join(source_name(plan, col) for col in item["source_columns"])
        status = check_summary(stats, (f"analyses.{item['id']}.", f"analyses.{index}."))
        lines.append(f"- {label_text(item['id'])} ({label_text(provenance)}) — {path} → {item['n']}. {status}")
    return lines


def render(stats, plan):
    """Generate the report from the same verified measurements, cohorts and checks as the figures."""
    has_value = plan.get("value") is not None
    endpoints = list(dict.fromkeys(col for item in stats["analyses"] for col in item["source_columns"]))
    metric = label_text(plan["value"] if has_value else ", ".join(endpoints[:5]) or "sample coverage")
    if not has_value and len(endpoints) > 5:
        metric += " and other endpoints"
    group = label_text(plan.get("group") or "")
    card = label_text(plan.get("effective_cardinality") or "single")
    mode = label_text(plan.get("mode") or "confirmatory")
    sources = [plan["anchor"]] + [a["sheet"] + " (" + a["alias"] + ")" for a in plan["attach"]]
    topic = " ".join(sources + [metric, group]).casefold()
    hydro = any(w in topic for w in ("river", "basin", "catchment", "station", "hydro", "discharge",
                                     "nitrate", "streamflow", "站点", "流域", "断面", "水质"))
    title = "Catchment monitoring" if hydro else "Sample analysis"
    subtitle = f"{metric} by {group}" if group else metric
    lines = [f"# {title} — {subtitle}", "",
             f"Sources — {label_text(', '.join(sources))}. Join cardinality {card}. Study mode {mode}."]
    if plan.get("group"):
        lines.append("Grouping field — " + label_text(source_name(plan, plan["group"])) + ".")
    if has_value:
        unit = label_text(plan.get("unit") or "unit unspecified")
        lines += [f"Primary measurement — {label_text(source_name(plan, plan['value']))} ({unit}). "
                  "The arithmetic mean gives each valid reading equal weight. SD denotes sample standard deviation. "
                  "A singleton has no estimated SD. The figure shows measurements and means without error bars."]
    else:
        lines.append("No common measurement was specified. Both top-level counts show linked sample coverage. "
                     "Use the endpoint-specific estimates and denominators below.")
    lines.extend(flow_notes(stats, plan))
    lines += ["", "## Primary and sensitivity summaries", "",
              "| Scope | Primary n | Mean | Sample SD | Sensitivity n | Mean | Sample SD |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for row in [stats] + stats["strata"]:
        values = [label_text(row.get("label", "All eligible samples"))]
        values += [printed(row[track][key]) for track in ("primary", "sensitivity")
                   for key in ("n", "mean", "sd")]
        lines.append("| " + " | ".join(values) + " |")
    if mode == "exploratory":
        lines.extend(["", "Exploratory findings generate hypotheses for follow-up."])
    if has_value:
        lines.extend(["", "### Sensitivity criteria and figure key", "",
                      "Within each group, quartiles use linear interpolation. The fences are Q1 − 1.5 × IQR and "
                      "Q3 + 1.5 × IQR. Only sensitivity estimates omit readings strictly beyond the fences.",
                      "", "| Group | Lower fence | Upper fence | Temporarily omitted |", "|---|---:|---:|---:|"])
        for row in stats["strata"]:
            lo, hi = row["fences"] or (None, None)
            lines.append(f"| {label_text(row['label'])} | {printed(lo)} | {printed(hi)} | "
                         f"{row['primary']['n'] - row['sensitivity']['n']} |")
        lines += ["", "Both panels share a scale. Circles show observations, crosses flag readings outside "
                  "the fences and diamonds mark means. Vertical offsets separate overlapping observations.",
                  "Check flood peaks against station records." if hydro else "Check unusual values against source records."]
    else:
        lines += ["", "Bars show retained rows per group. No endpoint-wide fences were calculated."]
    lines += [describe_tests(stats.get("analyses", [])), "## Cross-source reconciliation", ""]
    checks = stats["reconciliation_checks"]
    if checks:
        if not stats["metrics_reconciled"]:
            lines.append("**Partial delivery. Required checks failed. Resolve differences before using affected estimates.**")
        elif any(check["required"] for check in checks):
            lines.append("Required checks passed.")
        else:
            lines.append("Only optional checks were requested.")
        lines.extend("- " + label_text(explain(check)) for check in checks)
    else:
        lines.append("No independent mirror or SQL checks were requested.")
    check_notes = {explain(c) for c in checks}
    notes = [w for w in stats["warnings"] if w not in check_notes]
    if notes:
        lines.extend(["", "## Review notes", ""])
        lines.extend("- " + label_text(w) for w in notes)
    return "\n".join(lines) + "\n"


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
    has_value = plan.get("value") is not None
    values = [v for group in groups.values() for v in group if v is not None]
    if values:
        low, high = min(values), max(values)
    else:
        low, high = 0.0, float(max((s["primary"]["n"] for s in stats["strata"]), default=1))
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

    title = (f'{plan["value"]} ({plan.get("unit") or "unit not provided"})'
             if has_value else "Multi-endpoint sample coverage")
    text(16, 24, title)
    for i, series in enumerate(stats["strata"]):
        text(16, 90 + i * 54, series["label"])
    for panel, track in enumerate(("primary", "sensitivity")):
        start = indent + 420 * panel
        text(start, 54, f'{track.capitalize()}    N = {stats[track]["n"]}')
        for i, series in enumerate(stats["strata"]):
            y = 86 + i * 54
            lines.append(f'<path d="M {start} {y} h 320" stroke="#b1cadb"/>')
            if has_value and series["fences"] is not None:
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
            elif not has_value:
                bar = max(0.0, (series[track]["n"] - low) / length * 320)
                lines.append(f'<path d="M {start} {y-6} h {bar} v 12 h {-bar} z" fill="#0072b2" fill-opacity="0.75"/>')
            text(start + 339, y + 4, f'n={series[track]["n"]}')
        text(start, height - 38, f"{low:.8g}")
        text(start + 320, height - 38, f"{high:.8g}", "end")
    text(16, height - 12, "Circle = observation     Cross = outside fences     Diamond = mean"
         if has_value else "Bar = eligible sample count per stratum")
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
    has_value = plan.get("value") is not None
    metric = str(plan["value"]) if has_value else "Eligible observations (count)"
    if has_value and plan.get("unit"):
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
            fig.text(left / width, 1 - .28 / height,
                     "Sample sensitivity" if has_value else "Sample coverage", color=ink,
                     fontsize=15, fontweight="bold", va="center")
            if has_value:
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
                    if has_value and row["fences"] is not None:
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
                    elif not has_value:
                        ax.barh(index, row[track]["n"], height=0.45, color=water, alpha=0.75, zorder=2)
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


def membership(analyses, source_exclusions, source_lines):
    members = [{"id": r["id"], "method": r["method"], "n": r["n"], "member_keys": r["member_keys"]}
               for r in analyses]
    excluded = list(source_exclusions)
    locations = {tuple(r["key"]): r["lines"] for r in source_lines}
    for result in analyses:
        for reason in result["exclusions"]:
            excluded.append(dict(reason, analysis=result["id"], source_lines=locations[tuple(reason["key"])]))
    return members, excluded


SVG_LIMIT = "Matplotlib unavailable. The comparison figure is available as SVG only."


def complete_record(ctx, profiles, joined, stats, source_exclusions, graphics):
    """Re-evaluate SQL against this snapshot on both passes, after all endpoints have been calculated."""
    stats.update(funnel=joined["funnel"], reading_issues=joined["reading_issues"],
                 source_exclusions=source_exclusions)
    stats.update(audit(ctx, profiles, stats))
    notes = stats["warnings"]
    for row in stats["analyses"]:
        notes.extend(f"{row['id']} · {message}" for message in row["warnings"])
    if "comparison.png" not in graphics:
        notes.append(SVG_LIMIT)
    if "font-warning.json" in graphics:
        notes.extend(load(ctx.work / "font-warning.json"))
    if stats["outlier_keys"]:
        notes.append(f"{len(stats['outlier_keys'])} readings outside group fences were omitted only in the sensitivity analysis")


def compare(ctx, prior):
    """Retain the primary analysis and compare group statistics within fences using aligned plots and a report."""
    stats, groups = summarize(ctx.work / "cleaned.csv", prior["plan"])
    if (stats["linked_n"] != prior["included"] or len(prior["reading_issues"]) != stats["reading_missing_n"]
            or (prior["plan"].get("value") and stats["primary"]["n"] != prior["funnel"]["reading_n"])):
        raise ValueError("Cleaned row count differs from the join gate")
    analyses, rows, keys = calculate(ctx.work / "cleaned.csv", prior["plan"])
    stats["analyses"] = analyses
    for name in evidence(ctx.work, analyses, rows, keys):
        ctx.pin(name)
    source_exclusions = load(ctx.work / "exclusions.json")
    members, exclusions = membership(analyses, source_exclusions, prior["source_lines"])
    save(ctx.work / "members.json", members)
    save(ctx.work / "analysis-exclusions.json", exclusions)
    ctx.pin("members.json")
    ctx.pin("analysis-exclusions.json")
    graphics = draw(ctx, groups, stats, prior["plan"])
    for name in graphics:
        ctx.pin(name)
    complete_record(ctx, ctx.prior(2), prior, stats, source_exclusions, graphics)
    save(ctx.work / "statistics.json", stats)
    atomic(ctx.work / "report.md", render(stats, prior["plan"]).encode("utf-8"))
    for name in ("statistics.json", "report.md"):
        ctx.pin(name)
    return stats


def insist(ok, note):
    if not ok:
        raise ValueError(note)


def verify_moments(observations, saved, scope):
    """Sum binary floats as exact fractions to verify the count, mean and sample variance."""
    n = len(observations)
    insist(type(saved["n"]) is int and saved["n"] == n, scope + " sample size mismatch")
    if not n:
        insist(saved["mean"] is None and saved["sd"] is None, scope + " has no usable readings")
        return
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


def verify_numbers(path, stats, plan=None):
    has_value = True if plan is None else (plan.get("value") is not None)
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream, strict=True))
    identifiers, values, labels = [], [], {}
    for index, row in enumerate(rows):
        identity = json.loads(row["sample_key"])
        insist(isinstance(identity, list) and identity and all(identity), "Empty sample key")
        identifiers.append(tuple(identity))
        if has_value and row["reading"]:
            x = float(row["reading"])
            insist(math.isfinite(x), "Nonfinite measurement")
            values.append(x)
        else:
            values.append(None)
        labels.setdefault(row["stratum"], []).append(index)
    insist(len(identifiers) == len(set(identifiers)), "The cleaned table counts a sample key twice")
    insist(group_order(labels, plan) == [r["label"] for r in stats["strata"]], "Stratum labels or their order changed")
    insist({r["label"]: r for r in stats["strata"]} == stats["strata_by_label"], "Stratum index changed")
    insist(len(rows) == stats["linked_n"] and (values.count(None) if has_value else 0) == stats["reading_missing_n"],
           "Linked or unavailable reading count mismatch")
    if not has_value:
        for layer in stats["strata"]:
            count = len(labels[layer["label"]])
            insist(layer["primary"] == {"n": count, "mean": None, "sd": None}
                   and layer["sensitivity"] == {"n": count, "mean": None, "sd": None}
                   and layer["fences"] is None, "Stratum count mismatch for " + layer["label"])
        insist(stats["primary"] == {"n": len(rows), "mean": None, "sd": None}
               and stats["sensitivity"] == {"n": len(rows), "mean": None, "sd": None}
               and stats["outlier_keys"] == [], "Pooled multi-endpoint count mismatch")
        return rows, set(identifiers)
    omit = set()
    for layer in stats["strata"]:
        label = layer["label"]
        indices = [i for i in labels[label] if values[i] is not None]
        if not indices:
            insist(layer["fences"] is None, "No fences can be estimated for " + label)
            for track in ("primary", "sensitivity"):
                verify_moments([], layer[track], label)
            continue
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
    verify_moments([x for x in values if x is not None], stats["primary"], "Primary analysis")
    verify_moments([x for i, x in enumerate(values) if i not in omit and x is not None], stats["sensitivity"], "Sensitivity analysis")
    insist([list(identifiers[i]) for i in sorted(omit)] == stats["outlier_keys"], "Sensitivity exclusions differ by key")
    return rows, set(identifiers)


def verify_coverage(ctx, plan, identities, excluded, rows):
    sources = get_tables(ctx.raw, ctx.work)
    active = {plan["anchor"]: (plan["key"], "")}
    for attach in plan.get("attach", []):
        active[attach["sheet"]] = (attach["on"], attach["alias"] + ".")
    many_sheet = plan.get("many_sheet")
    row_disambiguate = bool(many_sheet and plan["key"])
    indexed = {}
    for item in excluded:
        ref = (item["sheet"], item["line"])
        insist(item["sheet"] in active and ref not in indexed and item["reasons"], "Invalid exclusion source or repeated source row")
        indexed[ref] = item
    join_keys_in_output = ({tuple(k[:-1]) for k in identities} if row_disambiguate else set(identities))
    combined = {key: {} for key in identities}
    one_side_data = {}
    removed = 0
    for name, (keys, prefix) in active.items():
        has_key = bool(keys)
        is_many = (name == many_sheet)
        complete = set()
        for line, record in enumerate(sources[name], 1):
            base_key = tuple(record[k].strip() for k in keys) if has_key else (f"row:{line}",)
            full_key = (*base_key, f"row:{line}") if (is_many and row_disambiguate) else base_key
            entry = indexed.pop((name, line), None)
            failed = any(k.lower() == "qc_flag" and v.strip().upper() == "FAIL" for k, v in record.items())
            if entry:
                insist(tuple(entry["key"]) == base_key, "The exclusion key differs from its original row")
                if is_many or not many_sheet:
                    insist(full_key not in identities, "An excluded row also appears in cleaned output")
                else:
                    insist(base_key not in join_keys_in_output, "An excluded lookup key also appears in cleaned output")
                insist(not failed or "qc_fail" in entry["reasons"], "Missing quality-control failure")
                removed += 1
            else:
                if is_many or not many_sheet:
                    insist(full_key in identities and full_key not in complete and not failed,
                           "Missing exclusion or duplicate count in the join")
                    complete.add(full_key)
                    combined[full_key].update((prefix + k, v.strip()) for k, v in record.items())
                else:
                    insist(base_key in join_keys_in_output and base_key not in complete and not failed,
                           "Missing exclusion or duplicate count in lookup table")
                    complete.add(base_key)
                    one_side_data.setdefault(base_key, {}).update((prefix + k, v.strip()) for k, v in record.items())
        expected_set = identities if (is_many or not many_sheet) else join_keys_in_output
        insist(complete == expected_set, "The cleaned table does not retain one record per source sample")
    insist(not indexed and removed == len(excluded), "An exclusion cannot be traced to a source table")
    for ident in identities:
        if row_disambiguate:
            combined[ident].update(one_side_data.get(tuple(ident[:-1]), {}))
    derived = plan.get("derive", {})
    derived_names = set(derived) if isinstance(derived, dict) else {d["name"] for d in derived}
    for entry in rows:
        joined = combined[tuple(json.loads(entry["sample_key"]))]
        if plan.get("derive"):
            joined = derive_rows([joined], plan["derive"])[0]
        for field, value in joined.items():
            column = ("derived." if field in derived_names else "raw.") + field
            insist(entry[column].strip() == value, "Source column differs from its original value " + field)
        if plan.get("value") is not None:
            raw = joined[plan["value"]]
            if reading_issue(raw):
                insist(plan["missing_policy"] == "per_analysis" and entry["reading"] == "",
                       "Invalid measurement included in the primary summary")
            else:
                insist(entry["reading"] == raw.strip(), "Cleaned measurement differs from its original value")
        else:
            insist(not entry["reading"], "Unexpected top-level measurement")
        if plan.get("group"):
            group = joined[plan["group"]]
            expected = "(missing)" if is_missing(group) else group
            insist(expected == entry["stratum"], "Sample grouping differs from its original value")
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
        if "linkage.json" in ctx.pins:
            atomic(shadow.work / "linkage.json", (ctx.work / "linkage.json").read_bytes())
        shadow.prior = lambda step: {1: inventory, 2: fresh}[step]
        insist(weave(shadow, fresh) == joined, "Sample count or exclusion summary changed during replay")
        for name in ("cleaned.csv", "exclusions.json"):
            insist((shadow.work / name).read_bytes() == (ctx.work / name).read_bytes(),
                   "Row-level replay mismatch for " + name)
        recalculated, _ = summarize(shadow.work / "cleaned.csv", fresh["plan"])
        analyses, rows, keys = calculate(shadow.work / "cleaned.csv", fresh["plan"], verify=True)
        recalculated["analyses"] = analyses
        complete_record(ctx, fresh, joined, recalculated, load(shadow.work / "exclusions.json"),
                        load(ctx.gate(4))["pins"])
        insist(recalculated == stats, "Replay mismatch in membership, denominator, estimate, interval or p-value")
        members, exclusions = membership(analyses, load(shadow.work / "exclusions.json"), joined["source_lines"])
        insist(members == load(ctx.work / "members.json"), "Analysis members differ from the read-only source")
        insist(exclusions == load(ctx.work / "analysis-exclusions.json"), "Analysis exclusions differ from the original table")
        evidence(ctx.work, analyses, rows, keys, verify=True)
        insist(render(recalculated, fresh["plan"]).encode() == (ctx.work / "report.md").read_bytes(),
               "Report text or values differ during replay")
        return {"matched": True, "replayed_sha256": shadow.pins,
                "mirror_sets": len(fresh["reconciliation"]), "rows_checked": joined["source_rows"],
                "checks_repeated": len(recalculated["reconciliation_checks"]),
                "metrics_reconciled": recalculated["metrics_reconciled"]}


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
        return {"vector": True, "backend": "stdlib", "limitation": SVG_LIMIT}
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
           and all(draft[k] == v for k, v in stats.items() if k in draft and k not in ('warnings', 'uncertainty')),
           "Numerical records differ from the delivery checkpoint")
    cleaned, identities = verify_numbers(ctx.work / "cleaned.csv", stats, joined["plan"])
    exclusions = load(ctx.work / "exclusions.json")
    insist(len(exclusions) == joined["excluded"] and len(cleaned) == joined["included"], "Cleaning ledger counts changed")
    coverage = verify_coverage(ctx, joined["plan"], identities, exclusions, cleaned)
    report = (ctx.work / "report.md").read_bytes()
    insist(report == render(stats, joined["plan"]).encode("utf-8"), "Report and statistical records differ")
    for item in stats["analyses"]:
        insist(item["primary_p_value"] == item["p"] and primary_caption(item).encode("utf-8") in report,
               "Report primary statistic or probability differs for " + item["id"])
    repeated = replay(ctx, profiles, joined, stats)
    media = inspect_media(ctx.work, stats, "comparison.png" in ctx.pins)
    files = ["cleaned.csv", "exclusions.json", "statistics.json", "report.md", "comparison.svg", "members.json"]
    files.extend(row["figure"] for row in stats["analyses"])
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
            "members": "members.json", "mode": joined["plan"].get("mode", "confirmatory"),
            "cardinality": profiles["cardinality"], "change_record": dict(reasons), "artifacts": files,
            "published_sha256": {name: digest(ctx.out / name) for name in files},
            "verification": {**coverage, "replay": repeated, "recomputed_tracks": 2 * (1 + len(stats["strata"])),
                             "report_identical": True, "primary_captions_checked": len(stats["analyses"]), "media": media, "unique_keys": len(identities)}}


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
