import sys; sys.dont_write_bytecode = True

import base64
import csv
import hashlib
import io
import json
import math
import os
import textwrap
import warnings
import zlib
from pathlib import Path
from statistics import mean
from uuid import uuid4


def write_replay(ctx, scripts, extras=()):
    """Embed local source and the pinned protocol, excluding the original observations."""
    folder = Path(__file__).resolve().parent
    sources = {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.py"))}
    inputs = {}
    for name in sorted(set(extras)):
        if not isinstance(name, str) or not name or Path(name).name != name or name in (".", ".."):
            raise ValueError("Replay material must be a work-area file name.")
        source = ctx.work / name
        if source.is_file() and not source.is_symlink():
            inputs[name] = source.read_bytes().hex()
    archive = zlib.compress(json.dumps(sources, ensure_ascii=False).encode("utf-8"), level=9)
    config = {"expected": ctx.sources, "code": base64.b64encode(archive).decode("ascii"),
              "plans": inputs, "entry": scripts[0]}
    header = "import sys; sys.dont_write_bytecode = True\n\n"
    launcher = header + RUNNER.replace("CONFIG_VALUE", repr(config), 1)
    _replace(ctx.out / "reproduce.py", launcher.encode("utf-8"))


RUNNER = '''import argparse
import base64
import hashlib
import json
import zlib
from pathlib import Path
import subprocess
import secrets
import shutil

CONFIG = CONFIG_VALUE


def main():
    cli = argparse.ArgumentParser(description="Repeat this statistical analysis against an identical input snapshot")
    cli.add_argument("--sandbox", default="/")
    for flag in ("--input", "--work", "--output"):
        cli.add_argument(flag, type=Path)
    args = cli.parse_args()
    root = Path(args.sandbox).resolve()
    folders = (args.input or root / "input", args.work or root / "app/work", args.output or root / "app/output")
    raw, work, output = (p.resolve() for p in folders)
    for a, b in ((raw, work), (raw, output), (work, output)):
        if a == b or a in b.parents or b in a.parents:
            raise SystemExit("Input, work and output must be disjoint directories")
    if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
           for folder in folders for p in (folder.absolute(), *folder.absolute().parents)):
        raise SystemExit("Sandbox links are not permitted.")
    found = {}
    for path in sorted(raw.rglob("*")):
        if path.is_symlink():
            raise SystemExit("The input tree contains a link.")
        if path.is_file():
            found[path.relative_to(raw).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    if found != CONFIG["expected"]:
        raise SystemExit("The input snapshot differs from the accepted source.")
    work.mkdir(parents=True, exist_ok=True)
    for name, data in CONFIG["plans"].items():
        dest = work / name
        if dest.is_symlink() or (dest.exists() and dest.read_bytes().hex() != data):
            raise SystemExit("A local plan with different content already exists. " + name)
        if not dest.exists():
            dest.write_bytes(bytes.fromhex(data))
    temp = work / ("replay-" + secrets.token_hex(6))
    temp.mkdir()
    try:
        sources = json.loads(zlib.decompress(base64.b64decode(CONFIG["code"])))
        for name, source in sources.items():
            (temp / name).write_bytes(source.encode("utf-8"))
        command = [sys.executable, "-B", str(temp / CONFIG["entry"]), "--build", "--sandbox", str(root),
                   "--input", str(raw), "--work", str(work), "--output", str(output)]
        if "final-values.json" in CONFIG["plans"]:
            command.extend(["--finalize-values", str(work / "final-values.json")])
        result = subprocess.run(command)
        if result.returncode:
            raise SystemExit(result.returncode)
    finally:
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    main()
'''


def _replace(path, data):
    temp = path.with_name("." + uuid4().hex)
    try:
        temp.write_bytes(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def primary_index(studies, plan=None):
    """Resolve a question ID or one-based ordinal, keeping the original study order."""
    plan = plan or {}
    requested = plan.get("primary_study", plan.get("primary_question"))
    if requested is not None:
        if type(requested) not in (str, int):
            raise ValueError("Specify the primary study by ID or one-based position.")
        matches = [i for i, s in enumerate(studies)
                   if str(s.get("id", s["order"].get("id", ""))) == str(requested)]
        if len(matches) == 1:
            return matches[0]
        if str(requested).isdigit() and 1 <= int(requested) <= len(studies):
            return int(requested) - 1
        raise ValueError("No unique primary study matches " + str(requested))
    selected = [i for i, s in enumerate(studies)
                if s.get("primary") is True or s["order"].get("primary") is True]
    if len(selected) > 1:
        raise ValueError("Only one study may be marked as primary.")
    return selected[0] if selected else next((i for i, s in enumerate(studies)
                                              if s.get("status") != "unavailable"), 0)


def finalize(ctx, payload, scripts, extras):
    """Render requested formats and bind aliases before applying the output allowlist."""
    from delivery_contract import allowed_files, case_fields, bind_artifacts, requested_files
    allowed = allowed_files(ctx.case)
    plan = getattr(ctx, "plan", ctx.case)
    main = primary_index(payload["studies"], plan)
    sources = {"report": "report.md", "stats_json": "analyses.json", "cleaned": "cleaned.csv",
               "svg": f"figures/study-{main+1:02d}.svg", "raw": "raw_snapshot.csv",
               "quality": "row_quality.csv", "descriptives": "descriptives.csv",
               "evidence": "analysis_evidence.json", "assumptions": "assumptions.json",
               "posthoc": "posthoc.csv", "reproduce": "reproduce.py"}
    fields = {key.casefold() for key in case_fields(ctx.case)}
    names = requested_files(ctx.case) | (allowed or set())
    bindings = plan.get("file_bindings", {})
    if isinstance(bindings, dict):
        names.update(name for name in (*bindings, *bindings.values()) if isinstance(name, str))
    for fmt in ("png", "pdf"):
        keys = {fmt, "figure_" + fmt, "plot_" + fmt, "chart_" + fmt}
        if fmt == "png":
            keys.add("figure_path")
        if not fields.intersection(keys) and not any(name.lower().endswith("." + fmt) for name in names):
            continue
        try:
            raster_study(ctx, payload["studies"][main], payload["warnings"], main + 1, fmt)
        except ImportError:
            payload["warnings"].append(f"{fmt.upper()} rendering requires Matplotlib. SVG figures remain available.")
        else:
            sources[fmt] = "figure." + fmt
            payload["artifacts"].append(sources[fmt])
    if "reproduce.py" in payload["artifacts"]:
        raise ValueError("Reserved replay script name.")
    write_replay(ctx, scripts, list(extras) + payload.get("generated_inputs", []))
    payload["artifacts"].append("reproduce.py")
    bind_artifacts(ctx, payload, sources)
    names = list(dict.fromkeys(payload["artifacts"]))
    retained = []
    hashes = payload.get("published_sha256", payload.get("artifact_hashes", {}))
    verified = {}
    for name in names:
        if (Path(name).name != name and not (name.startswith("figures/") and name.count("/") == 1 and name.endswith(".svg"))) or name in ("", ".", "..", "result.json"):
            raise ValueError("Invalid delivery path.")
        path = ctx.out / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("Missing registered output " + name)
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if name in hashes and hashes[name] != actual:
            raise ValueError("Output bytes changed" + name)
        if allowed is not None and name not in allowed and not (name.startswith("figures/") and "figures/*.svg" in allowed):
            path.unlink()
        else:
            retained.append(name)
            verified[name] = actual
    payload["artifacts"] = retained
    payload["published_sha256"] = verified
    if "artifact_hashes" in payload:
        payload["artifact_hashes"] = dict(verified)
    payload.setdefault("warnings", [])
    return payload


def write_table(path, headers, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)


_CHARTS = {
    "groups": ("boxplot_jitter_ci", "Show group spread, individual observations and uncertainty in each mean."),
    "paired_compare": ("paired_change", "Connect observations within subjects and show the distribution of changes."),
    "correlation": ("scatter_trend", "Show the form of association and potential outliers alongside a least-squares line."),
    "linear": ("regression_diagnostics", "Residuals against fitted values reveal patterns. Cook's D above 4/n flags influence."),
    "risk": ("stacked_proportions", "Compare outcome proportions across groups while retaining observed counts."),
    "unavailable": ("availability", "Show the estimation limit and available counts without an unsupported estimate."),
}


def chart_info(study):
    kind = study["order"]["kind"]
    if study.get("status") == "unavailable":
        kind = "unavailable"
    key = {"group_compare": "groups", "describe": "groups", "categorical": "risk", "ols": "linear"}.get(kind, kind)
    chart, reason = _CHARTS[key]
    return {"chart_type": chart, "chart_rationale": reason}


INK, TEAL, SOFT, ORANGE, GRID = "#17384d", "#007c80", "#d5eae9", "#c94e23", "#dce5eb"
PALETTE = (TEAL, "#42669d", "#ad522a", "#684c91", "#987023", "#346750", "#913b57", "#4c6070")


def _text(value, width=42):
    label = " ".join(str(value).split())
    return label if len(label) <= width else label[:width-3] + "..."


def _fmt(value):
    return "unavailable" if value is None else f"{value:.4g}"


def _limits(values, pad=.1):
    low, high = min(values), max(values)
    margin = (high - low or max(abs(low), 1.)) * pad
    return low - margin, high + margin


def _quartiles(values):
    ordered = sorted(values)
    def at(frac):
        pos = (len(ordered)-1) * frac
        i = int(pos)
        return ordered[i] + (ordered[math.ceil(pos)] - ordered[i]) * (pos-i)
    return [at(f) for f in (.25, .5, .75)]


def _fences(values):
    q1, _, q3 = _quartiles(values)
    return q1 - 1.5 * (q3-q1), q3 + 1.5 * (q3-q1)


def _observations(ctx, study, tables=None):
    """Recover exactly the included rows, preserving original keys through filtering."""
    order = study["order"]
    if study.get("status") == "unavailable" or order["kind"] in ("risk", "categorical", "paired_compare"):
        return []
    from tributary_data import derive_rows, read_sql
    if "sql" in order:
        rows = read_sql(ctx.raw / order["sheet"], order["sql"])[1]
    elif tables is not None:
        rows = tables[order["sheet"]]
    else:
        from scan_columns import fetch_tables
        rows = fetch_tables(ctx.raw)[order["sheet"]]
    if order.get("derive"):
        rows = derive_rows(rows, order["derive"])
    return [rows[key-1] for key in study["member_keys"]]


class _Panel:
    """Shared data coordinates make the SVG fallback and Matplotlib plots comparable."""
    def __init__(self, title, xlabel="", ylabel=""):
        self.title, self.xlabel, self.ylabel = title, xlabel, ylabel
        self.xlim, self.ylim = (0., 1.), (0., 1.)
        self.xticks = self.yticks = None
        self.lines, self.points, self.boxes, self.labels = [], [], [], []

    def line(self, x1, y1, x2, y2, color=INK, width=1.2, alpha=1., dashed=False):
        self.lines.append((((x1, y1), (x2, y2)), color, width, alpha, dashed))

    def scatter(self, values, color=TEAL, size=17, alpha=.68, marker="o"):
        if values:
            self.points.append((values, color, size, alpha, marker))

    def box(self, x, values, average, bounds):
        q1, med, q3 = _quartiles(values)
        low, high = _fences(values)
        inside = [v for v in values if low <= v <= high]
        self.boxes.append((x-.11, q1, .22, q3-q1, SOFT, TEAL))
        for a, b in ((min(inside), q1), (max(inside), q3)):
            self.line(x, a, x, b, TEAL)
            self.line(x-.055, a, x+.055, a, TEAL)
        self.line(x-.11, med, x+.11, med, INK, 1.7)
        plain, flagged = [], []
        for i, v in enumerate(values):
            # A low-discrepancy sequence separates ties without random jitter.
            offset = ((i+1)*.61803398875 % 1 - .5)*.2
            (plain if low <= v <= high else flagged).append((x-.26+offset, v))
        self.scatter(plain, size=14, alpha=.56)
        self.scatter(flagged, ORANGE, 25, .94)
        if bounds is not None:
            self.line(x+.24, bounds[0], x+.24, bounds[1], INK, 1.7)
            for y in bounds:
                self.line(x+.19, y, x+.29, y, INK)
        self.scatter([(x+.24, average)], INK, 33, 1, "D")


def _scene(study, index, rows):
    from tributary_data import numeric_part
    order, proof = study["order"], study["evidence"]
    kind, n = order["kind"], study["n"]
    method = order.get("method") or proof.get("primary") or {"linear": "OLS", "risk": "Fisher"}.get(kind, kind)
    name = study.get("id", order.get("id", f"Q{index}"))
    title = f"{_text(name, 22)}   /   {_text(method, 24)}   /   {_text(order['sheet'], 52)}"
    p = proof.get("p", proof.get("fisher_p"))
    if kind == "groups":
        p = (proof.get(proof.get("primary")) or {}).get("p")
    subtitle = f"n = {n}"
    if kind not in ("linear", "ols", "describe"):
        subtitle += "     p = " + _fmt(p)
    unit = _text(study.get("unit") or order.get("unit") or "unit unspecified", 25)
    value = _text(order.get("value", "Value"), 32)
    measure = f"{value} ({unit})" if unit not in value else value
    note = ""
    panels = []
    def col(key):
        return [float(numeric_part(row[key])) for row in rows]

    if study.get("status") == "unavailable":
        subtitle = f"Analysis unavailable     /     n = {n}"
        reason = " ".join(str(study.get("reason") or proof.get("reason") or "Insufficient observations.").split())
        counts = proof.get("counts_by_group") or {
            cell.get("level", cell.get("label")): cell["n"]
            for cell in proof.get("groups", proof.get("cells", []))}
        if not counts and proof.get("row_levels"):
            counts = {k: sum(row) for k, row in zip(proof["row_levels"], proof["table"])}
        note = "Available counts     " + "     ".join(f"{k}: {v}" for k, v in counts.items()) if counts else ""
        panels = [_Panel("Reason for withholding the estimate")]
        panels[0].labels = [(.5, .5, textwrap.fill(reason, 62), INK)]
        panels[0].xticks = panels[0].yticks = []
    elif kind in ("groups", "group_compare", "describe"):
        a = _Panel("Distribution and mean with 95% CI", _text(order.get("by", "")), measure)
        cells = proof.get("cells") or proof.get("groups") or [dict(proof, level=value)]
        buckets = {}
        for row, v in zip(rows, col(order["value"])):
            label = str(row[order["by"]]).strip() if "by" in order else value
            buckets.setdefault(label, []).append(v)
        a.xticks, ys = [], []
        for j, cell in enumerate(cells):
            label = cell.get("level", cell.get("label"))
            vector = buckets[str(label)]
            bounds = cell.get("ci", cell.get("mean95"))
            a.box(j, vector, cell["mean"], bounds)
            ys.extend(vector + (bounds or []))
            a.xticks.append((j, f"{_text(label, max(8, min(22, 82//len(cells))))}\nn = {len(vector)}"))
        a.xlim, a.ylim = (-.55, len(cells)-.5), _limits(ys)
        note = "Dots show observations. Orange marks values outside the 1.5 IQR fences. Diamonds show means."
        panels = [a]
    elif kind == "paired_compare":
        levels = order.get("levels") or [order["before"], order["after"]]
        a, b = _Panel("Within-subject trajectories", "", unit), _Panel("Paired differences and mean 95% CI", "", unit)
        a.xticks = [(j, _text(k, 20)) for j, k in enumerate(levels)]
        a.xlim = (-.2, 1.2)
        pairs = [pair["values"] for pair in proof["pairs"]]
        points = [(j, v) for pair in pairs for j, v in enumerate(pair)]
        for x, y in pairs:
            a.line(0, x, 1, y, TEAL, .95, max(.08, min(.6, 12/n)))
        a.scatter(points, size=15)
        a.ylim = _limits([v for _, v in points])
        deltas = proof["differences"]
        interval = proof.get("mean_ci95", proof.get("ci"))
        b.xlim, b.ylim = (-.55, .55), _limits(deltas + [0.] + (interval or []))
        b.xticks = [(0, f"{_text(levels[1], 20)} minus {_text(levels[0], 20)}")]
        b.line(-.55, 0, .55, 0, ORANGE, dashed=True)
        b.box(0, deltas, proof["mean_difference"], interval)
        note = "Each line represents one complete pair. The dashed reference marks zero change."
        panels = [a, b]
    elif kind == "correlation":
        x, y = col(order["x"]), col(order["y"])
        a = _Panel("Association and least-squares trend", _text(order["x"]), measure)
        lo, hi = _fences(x)
        bottom, top = _fences(y)
        plain, flagged = [], []
        for u, v in zip(x, y):
            (plain if lo <= u <= hi and bottom <= v <= top else flagged).append((u, v))
        a.scatter(plain, size=20)
        a.scatter(flagged, ORANGE, 28, .95)
        xm, ym = mean(x), mean(y)
        ss = math.fsum((u-xm)**2 for u in x)
        ends = []
        if ss:
            slope = math.fsum((u-xm)*(v-ym) for u, v in zip(x, y)) / ss
            ends = [ym+slope*(u-xm) for u in (min(x), max(x))]
            a.line(min(x), ends[0], max(x), ends[1], INK, 1.6)
        a.xlim, a.ylim = _limits(x, .06), _limits(y + ends)
        bounds = proof.get("ci")
        ci = "[" + ", ".join(map(_fmt, bounds)) + "]" if bounds else "unavailable"
        subtitle += f"     r = {_fmt(proof.get('estimate'))}     95% CI {ci}"
        note = "Orange marks observations outside the 1.5 IQR fences of either variable. The line is descriptive."
        panels = [a]
    elif kind in ("linear", "ols"):
        a = _Panel("Residuals vs fitted values", f"Fitted values ({unit})", f"Residuals ({unit})")
        b = _Panel("Cook's D and 4/n threshold", "Source row", "Cook's D")
        beta = proof.get("beta") or [t["estimate"] for t in proof["coefficients"]]
        fit = [beta[0] + math.fsum(c*v for c, v in zip(beta[1:], vs))
               for vs in zip(*(col(t) for t in order["terms"]))]
        residuals = [y-f for y, f in zip(col(order["value"]), fit)]
        cooks, cutoff = proof.get("cook_d") or proof["cooks_d"], 4/n
        a.xlim, a.ylim = _limits(fit, .06), _limits(residuals + [0.])
        a.line(a.xlim[0], 0, a.xlim[1], 0, INK, dashed=True)
        keys = study["member_keys"]
        b.xlim, b.ylim = _limits(keys, .04), (0., max(cooks + [cutoff])*1.12)
        for flag, color in ((False, TEAL), (True, ORANGE)):
            a.scatter([(x, y) for x, y, d in zip(fit, residuals, cooks) if (d > cutoff) == flag],
                      color, 12 if not flag else 20, .54 if not flag else .94)
        for key, d in zip(keys, cooks):
            b.line(key, 0., key, d, ORANGE if d > cutoff else TEAL, .9, .82)
        b.line(b.xlim[0], cutoff, b.xlim[1], cutoff, INK, 1.25, dashed=True)
        subtitle += f"     Response = {value}     R² = {_fmt(proof.get('r2'))}     4/n = {_fmt(cutoff)}"
        note = f"Orange marks {sum(d > cutoff for d in cooks)} observations with Cook's D above 4/n. All remain in the primary fit."
        panels = [a, b]
    else:
        a = _Panel("Outcome proportions by group", "Share within group", _text(order["by"]))
        groups = proof.get("arms") or proof["row_levels"]
        outcomes = proof.get("events") or proof["column_levels"]
        counts = proof.get("counts") or proof["table"]
        a.xlim, a.ylim = (0., 1.), (-.6, len(groups)-.4)
        a.xticks = [(v/4, f"{v*25}%") for v in range(5)]
        a.yticks, small_cells = [], []
        for i, (group, row) in enumerate(zip(groups, counts)):
            at, y = 0., len(groups)-1-i
            a.yticks.append((y, _text(group, 13) + f"\nn = {sum(row)}"))
            for k, count in enumerate(row):
                width = count/sum(row)
                a.boxes.append((at, y-.32, width, .64, PALETTE[k % len(PALETTE)], "white"))
                if width >= .04:
                    a.labels.append((at+width/2, y, str(count), "white"))
                else:
                    small_cells.append(f"{_text(group, 13)} / {_text(outcomes[k], 15)} = {count}")
                at += width
        note = "Left to right     " + "   /   ".join(_text(v, 20) for v in outcomes) + "     ·     Labels give observed counts."
        if small_cells:
            note += "   Small cells     " + "   ·   ".join(small_cells)
        panels = [a]
    return title, subtitle, panels, note


def _layout(panels):
    groups = max(len(a.xticks or []) for a in panels)
    levels = max(len(a.yticks or []) for a in panels)
    width = max(11.2 if len(panels) > 1 else 9.8, min(25., groups*1.08))
    height = max(5.55, min(24., 2.7 + levels*.52))
    rects = [(.105, .215, .85, .515)] if len(panels) == 1 else [
        (.085, .215, .38, .515), (.58, .215, .38, .515)]
    return width, height, rects


def _render(study, scene, fmt, work=None, alerts=None):
    """Avoid pyplot state, variable timestamps, and random SVG clip path identifiers."""
    title, subtitle, panels, note = scene
    info = chart_info(study)
    identity = str(study.get("id", study["order"].get("id", title)))
    description = " | ".join([identity, info["chart_type"], info["chart_rationale"], *(a.title for a in panels)])
    cache = os.environ.get("MPLCONFIGDIR")
    if work is not None and not cache:
        os.environ["MPLCONFIGDIR"] = str(work / "mpl-cache")
    try:
        import matplotlib as mpl
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.collections import LineCollection
        from matplotlib.figure import Figure
        from matplotlib.font_manager import fontManager
        from matplotlib.patches import Rectangle
        from matplotlib.ticker import MaxNLocator
    except ImportError:
        if fmt == "svg":
            return _standard_svg(scene, description)
        raise
    finally:
        if not cache and work is not None:
            os.environ.pop("MPLCONFIGDIR", None)
    available = {f.name for f in fontManager.ttflist}
    fonts = ["DejaVu Sans"]
    for family in ("Microsoft YaHei", "Noto Sans CJK SC", "PingFang SC", "WenQuanYi Zen Hei", "SimHei"):
        if family in available:
            fonts.append(family)
            break
    style = {"svg.hashsalt": "study-charts-v1", "svg.fonttype": "none", "text.usetex": False,
             "font.family": fonts, "font.size": 9.5, "text.color": INK,
             "axes.labelcolor": INK, "axes.edgecolor": GRID, "xtick.color": INK, "ytick.color": INK,
             "axes.spines.top": False, "axes.spines.right": False, "axes.formatter.useoffset": False}
    if "text.parse_math" in mpl.rcParams:
        style["text.parse_math"] = False
    width, height, rects = _layout(panels)
    with warnings.catch_warnings(record=True) as notices, mpl.rc_context(style):
        fig = Figure(figsize=(width, height), dpi=180, facecolor="white")
        FigureCanvasAgg(fig)
        fig.text(.042, .922, title, weight="bold", size=14.5)
        fig.text(.042, .864, subtitle, color=TEAL, weight="bold", size=10)
        fig.text(.042, .048, textwrap.fill(note, max(80, int(13*width))), size=8.7, color="#445e6a", va="center")
        for a, rect in zip(panels, rects):
            ax = fig.add_axes(rect)
            ax.set_title(a.title, loc="left", pad=11, fontsize=11, weight="bold")
            ax.set_xlabel(a.xlabel, labelpad=6)
            ax.set_ylabel(a.ylabel, labelpad=8)
            ax.set_axisbelow(True)
            ax.tick_params(axis="both", length=0, pad=6, labelsize=8.5)
            if a.xticks == a.yticks == []:
                ax.set_axis_off()
            elif a.yticks is None:
                ax.grid(axis="y", color=GRID, linewidth=.6)
            else:
                ax.grid(axis="x", color=GRID, linewidth=.6)
            for ticks, axis in ((a.xticks, ax.xaxis), (a.yticks, ax.yaxis)):
                if ticks is not None:
                    axis.set_ticks([v for v, _ in ticks])
                    axis.set_ticklabels([label for _, label in ticks])
                else:
                    axis.set_major_locator(MaxNLocator(nbins=5, integer=axis is ax.xaxis and a.xlabel == "Source row"))
            ax.set_xlim(*a.xlim)
            ax.set_ylim(*a.ylim)
            for x, y, w, h, fill, border in a.boxes:
                ax.add_patch(Rectangle((x, y), w, h, facecolor=fill, edgecolor=border, linewidth=1.1))
            # A collection keeps long influence and matched-pair series inexpensive.
            styles = {}
            for coords, *line_style in a.lines:
                styles.setdefault(tuple(line_style), []).append(coords)
            for (color, lw, opacity, dashed), segments in styles.items():
                ax.add_collection(LineCollection(segments, colors=color, linewidths=lw, alpha=opacity,
                                                 linestyles="dashed" if dashed else "solid"))
            for points, color, size, opacity, marker in a.points:
                x, y = zip(*points)
                ax.scatter(x, y, s=size, color=color, alpha=opacity, marker=marker, linewidths=0, zorder=3)
            for x, y, label, color in a.labels:
                ax.text(x, y, label, ha="center", va="center", color=color, weight="bold", fontsize=10)
        metadata = {"Title": title, "Creator": "Statistical analysis"}
        if fmt == "pdf":
            metadata.update(Subject=description, CreationDate=None, ModDate=None)
        else:
            metadata.update(Description=description)
            if fmt == "svg":
                metadata["Date"] = None
            else:
                metadata["Software"] = "Statistical analysis"
        stream = io.BytesIO()
        fig.savefig(stream, format=fmt, metadata=metadata, dpi=220)
        fig.clear()
    if alerts is not None and any("Glyph" in str(w.message) for w in notices):
        alerts.append(f"Some {fmt.upper()} labels need a local font. Consult the editable SVG.")
    return stream.getvalue()


def _standard_svg(scene, description):
    """Render the same data, intervals, guides and panels without optional dependencies."""
    from html import escape
    title, subtitle, panels, note = scene
    width, height, rects = _layout(panels)
    w, h = int(width * 110), int(height * 110)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">',
             f'<title>{escape(title)}</title><desc>{escape(description)}</desc>',
             '<rect width="100%" height="100%" fill="white"/><g font-family="sans-serif">']

    def label(x, y, value, size=14, anchor="start", color=INK):
        lines = value.splitlines()
        for i, part in enumerate(lines):
            origin = y + size*1.2*(i - (len(lines)-1)/2)
            parts.append(f'<text x="{x:g}" y="{origin:g}" font-size="{size}" text-anchor="{anchor}" '
                         f'fill="{color}">{escape(part)}</text>')

    def ticks(bounds):
        lo, hi = bounds
        values = [lo + (hi-lo)*k/4 for k in range(5)]
        return [(v, _fmt(v)) for v in values]

    label(40, 44, title, 22)
    label(40, 80, subtitle, 16, color=TEAL)
    label(40, h-30, textwrap.fill(note, max(85, w//8)), 13)
    for a, (left, bottom, width, height) in zip(panels, rects):
        x1, x2 = left*w, (left+width)*w
        y1, y2 = (1-bottom-height)*h, (1-bottom)*h
        def xx(value):
            return x1 + (value-a.xlim[0])*(x2-x1)/(a.xlim[1]-a.xlim[0])
        def yy(value):
            return y2 - (value-a.ylim[0])*(y2-y1)/(a.ylim[1]-a.ylim[0])
        label(x1, y1-22, a.title, 17)
        label((x1+x2)/2, y2+78, a.xlabel, 15, "middle")
        if a.ylabel:
            parts.append(f'<text transform="translate({x1-77:g},{(y1+y2)/2:g}) rotate(-90)" '
                         f'text-anchor="middle" font-size="14" fill="{INK}">{escape(a.ylabel)}</text>')
        for value, text in a.xticks if a.xticks is not None else ticks(a.xlim):
            label(xx(value), y2+30, text, 13, "middle")
        for value, text in a.yticks if a.yticks is not None else ticks(a.ylim):
            label(x1-10, yy(value)+4, text, 13, "end")
            parts.append(f'<path d="M{x1:g},{yy(value):g} H{x2:g}" stroke="{GRID}"/>')
        for x, y, dx, dy, fill, stroke in a.boxes:
            parts.append(f'<rect x="{xx(x):g}" y="{yy(y+dy):g}" width="{xx(x+dx)-xx(x):g}" '
                         f'height="{yy(y)-yy(y+dy):g}" fill="{fill}" stroke="{stroke}"/>')
        for ((x, y), (u, v)), color, size, alpha, dashed in a.lines:
            dash = ' stroke-dasharray="6 4"' if dashed else ""
            parts.append(f'<path d="M{xx(x):g},{yy(y):g} L{xx(u):g},{yy(v):g}" stroke="{color}" '
                         f'stroke-width="{size*1.35:g}" opacity="{alpha:g}"{dash}/>')
        for values, color, size, alpha, marker in a.points:
            r = math.sqrt(size)*.77
            for x, y in values:
                if marker == "D":
                    parts.append(f'<path d="M{xx(x):g},{yy(y)-r:g} l{r:g},{r:g} -{r:g},{r:g} '
                                 f'-{r:g},-{r:g} Z" fill="{color}"/>')
                else:
                    parts.append(f'<circle cx="{xx(x):g}" cy="{yy(y):g}" r="{r:g}" fill="{color}" opacity="{alpha:g}"/>')
        for x, y, text, color in a.labels:
            label(xx(x), yy(y)+4, text, 15, "middle", color)
    return ("\n".join(parts + ["</g></svg>"]) + "\n").encode("utf-8")


def raster_study(ctx, study, alerts, index=1, fmt="png"):
    """Use the same verified measurements, ordering and design in each publication format."""
    scene = _scene(study, index, _observations(ctx, study))
    _replace(ctx.out / ("figure." + fmt), _render(study, scene, fmt, ctx.work, alerts))


def plot_study(study, index, rows=None, work=None):
    return _render(study, _scene(study, index, rows or []), "svg", work)


def extra_evidence(ctx, record):
    from scan_columns import checked_sources, absent, save_json, check_tails
    raw, cleaned, quality, descr, posthoc = [], [], [], [], []
    tables = list(checked_sources(ctx.raw))
    by_sheet = {sheet: rows for sheet, _, rows in tables}
    names = list(dict.fromkeys(name for _, columns, _ in tables for name in columns))
    for sheet, columns, rows in tables:
        profile = record["sheets"][sheet]
        duplicates = {i: group[0] for group in profile["duplicate_sets"] for i in group[1:]}
        for i, row in enumerate(rows, 1):
            raw.append([sheet, i, *[row.get(name, "") for name in names]])
            cleaned.append([sheet, i, *["" if absent(row.get(k, "").strip()) else row[k].strip() for k in names]])
            flags = {k: [] for k in ("missing", "tukey", "modified_z", "mismatch")}
            for key in columns:
                col = profile["columns"][key]
                if i in col["missing"]:
                    flags["missing"].append(key)
                numeric = check_tails(profile["column_roles"][key])
                if i in col["outside"] and numeric:
                    flags["tukey"].append(key)
                if i in col.get("modified_z_outside", []) and numeric:
                    flags["modified_z"].append(key)
                if col["kind"] == "mixed" and i in col["non_numeric"]:
                    flags["mismatch"].append(key)
            quality.append([sheet, i, "|".join(flags["missing"]), duplicates.get(i, ""),
                            "|".join(flags["tukey"]), "|".join(flags["modified_z"]), "|".join(flags["mismatch"])])
        for key, col in profile["columns"].items():
            descr.append([sheet, key, profile["column_roles"][key], len(rows), len(col["missing"]),
                          col["n_numeric"], col.get("mean"), col.get("sd"), col.get("minimum"),
                          *col.get("quartiles", [None]*3), col.get("maximum")])
    files = ["raw_snapshot.csv", "cleaned.csv", "row_quality.csv", "descriptives.csv", "posthoc.csv",
             "assumptions.json", "analysis_evidence.json"]
    write_table(ctx.out/files[0], ["source_table", "source_row", *names], raw)
    write_table(ctx.out/files[1], ["source_table", "source_row", *names], cleaned)
    write_table(ctx.out/files[2], ["sheet", "row", "missing", "duplicate_of", "tukey", "modified_z", "mismatch"], quality)
    write_table(ctx.out/files[3], ["sheet", "column", "role", "n_rows", "missing", "numeric_n", "mean", "sd",
                                   "min", "q1", "median", "q3", "max"], descr)
    assumptions = []
    for i, study in enumerate(record["studies"], 1):
        proof, order = study["evidence"], study["order"]
        diagnostics = proof.get("assumptions", {})
        assumptions.append({"study": i, "design": order["kind"], "method": record["tests_used"][i-1],
                            "shapiro": diagnostics.get("shapiro", [
                                {"group": cell["label"], "test": cell.get("shapiro")}
                                for cell in proof.get("cells", [])]),
                            "levene": diagnostics.get("levene", proof.get("levene")),
                            "residual_shapiro": proof.get("residual_shapiro"),
                            "status": study.get("status"), "reason": study.get("reason"),
                            "reset_2": proof.get("reset2"), "cook_rows": proof.get("flagged"),
                            "expected_counts": proof.get("expected"), "warnings": study["limits"]})
        for pair in proof.get("pairs", []):
            if "left" not in pair:
                continue
            for name, key in (("welch_t", "welch"), ("mann_whitney", "mwu")):
                item = pair.get(key)
                if item:
                    posthoc.append([i, pair["left"], pair["right"], name, item["p"], item["holm"]])
        for pair in proof.get("comparisons", []):
            posthoc.append([i, *pair["levels"], pair["method"], pair["p"], pair["p_holm"]])
        filename = f"figures/study-{i:02d}.svg"
        (ctx.out/filename).parent.mkdir(exist_ok=True)
        observations = _observations(ctx, study, by_sheet)
        (ctx.out/filename).write_bytes(plot_study(study, i, observations, ctx.work))
        files.append(filename)
    write_table(ctx.out/files[4], ["study", "left", "right", "method", "p", "holm_p"], posthoc)
    save_json(ctx.out/files[5], assumptions)
    save_json(ctx.out/files[6], {k: record[k] for k in ("case_id", "sources", "studies", "column_roles",
                                                     "recalculation", "warnings")})
    return files


if __name__ == "__main__":
    # Direct execution of a support module defaults to the read-only case survey.
    from scan_columns import inspect_columns, run_stage
    flags = sys.argv[1:] or ["--help"]
    if "--build" not in flags:
        flags = ["--inspect", *flags]
    run_stage(1, inspect_columns, flags)
