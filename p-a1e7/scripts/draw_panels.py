import sys; sys.dont_write_bytecode = True

import datetime as dt
import io
import math
import os
import re
import warnings
import xml.etree.ElementTree as ET

from read_series import atomic, digest, run_stage, save


INK = "#193449"
MUTED = "#425D6B"
EDGE = "#A5BAC4"


def typefaces(manager, freetype, text):
    missing = {ord(ch) for ch in text if not ch.isspace()}
    installed = {entry.name for entry in manager.fontManager.ttflist}
    preferred = ["DejaVu Sans", "Microsoft YaHei", "Noto Sans CJK SC", "Noto Sans SC",
                 "Source Han Sans SC", "PingFang SC", "DengXian", "SimHei", "WenQuanYi Zen Hei"]
    selection = []
    for candidate in preferred + sorted(installed - set(preferred)):
        if not missing:
            break
        if candidate not in installed:
            continue
        try:
            file = manager.findfont(candidate, fallback_to_default=False)
            glyphs = freetype.FT2Font(file).get_charmap()
        except (OSError, RuntimeError, ValueError):
            continue
        if missing.intersection(glyphs):
            selection.append(candidate)
            missing.difference_update(glyphs)
    if missing:
        raise ValueError("No available font provides " + "".join(map(chr, sorted(missing)[:12])))
    return selection


def descriptors(plan):
    labels = [plan["title"], plan["x_label"], plan["y_label"], *plan["levels"]]
    labels.extend(s["series"] for s in plan["styles"])
    zh = bool(re.search(r"[\u3400-\u9fff]", "".join(labels)))
    kind = plan["error_kind"]
    if kind == "95% CI":
        detail = "Mean and 95% CI" if zh else "Mean with 95% CI"
    else:
        detail = ("Mean ± " if zh else "Mean ± ") + kind
    if any(c["error"] is None for c in plan["cells"]):
        detail += "    No error bars for singletons" if zh else "    Error bars omitted for n = 1"
    return labels, detail


def coordinates(plan):
    levels = plan["levels"]
    if plan["chart"] == "line":
        dates = [dt.datetime.fromisoformat(value.replace("Z", "+00:00")) for value in levels]
        start = dates[0]
        return {label: (date - start).total_seconds() / 86400 for label, date in zip(levels, dates)}
    if plan["chart"] == "scatter":
        return {label: float(label) for label in levels}
    return {label: float(i) for i, label in enumerate(levels)}


def time_ticks(ax, levels, mapping, max_inch, space):
    """Place marks at real sampling times and thin only tick labels."""
    lo, hi = min(mapping.values()), max(mapping.values())
    if lo == hi:
        ax.set_xticks([lo], labels=[levels[0]])
        ax.set_xlim(lo - 1, hi + 1)
        return
    visible = [levels[0]]
    gap = (hi - lo) * 1.12 * (max_inch + .22) / space
    for key in levels[1:-1]:
        if mapping[key] - mapping[visible[-1]] >= gap and hi - mapping[key] >= gap:
            visible.append(key)
    visible.append(levels[-1])
    ax.set_xticks([mapping[key] for key in visible], labels=visible)
    ax.set_xlim(lo - .055 * (hi - lo), hi + .055 * (hi - lo))


def frame(ax, plan, positions, label_width, space, angle):
    chart = plan["chart"]
    levels = plan["levels"]
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#D8E4E9", lw=.7)
    ax.tick_params(axis="both", length=0, labelsize=9.5, colors=MUTED, pad=7)
    ax.spines["bottom"].set_color(EDGE)
    for spine in ("left", "top", "right"):
        ax.spines[spine].set_visible(False)
    for axis, label, name in ((ax.set_xlabel, plan["x_label"], "axis-x"),
                              (ax.set_ylabel, plan["y_label"], "axis-y")):
        axis(label, color=INK, fontsize=11, labelpad=12).set_gid(name)
    if chart == "line":
        time_ticks(ax, levels, positions, label_width, space)
    elif chart == "scatter":
        ax.margins(x=.08)
        ax.locator_params(axis="x", nbins=8)
    else:
        ax.set_xticks(list(range(len(levels))), labels=levels)
        ax.set_xlim(-.55, len(levels) - .45)
        if angle:
            for text in ax.get_xticklabels():
                text.set_ha("right")
                text.set_rotation(angle)
                text.set_rotation_mode("anchor")
    if chart == "bar":
        ax.axhline(0, color=INK, lw=1.05, zorder=2.2, gid="zero-line")


def marks(ax, plan, positions):
    chart, cells = plan["chart"], plan["cells"]
    order = {s["series"]: i for i, s in enumerate(plan["styles"])}
    count = len(order)
    nominal = chart in {"bar", "points", "distribution"}
    band = .78 / count
    rendered = []
    if chart == "line":
        for i, style in enumerate(plan["styles"]):
            means = {c["x"]: c["mean"] for c in cells if c["series"] == style["series"]}
            ax.plot([positions[x] for x in plan["levels"]],
                    [means.get(x, math.nan) for x in plan["levels"]],
                    color=style["color"], linestyle=style["dash"], lw=1.8,
                    zorder=2, gid=f"trail-{i}")
    for i, cell in enumerate(cells):
        series = order[cell["series"]]
        style = plan["styles"][series]
        x = positions[cell["x"]]
        if nominal:
            x += (series - (count - 1) / 2) * band
        color, marker = style["color"], style["marker"]
        data, center = cell["values"], cell["mean"]
        box = chart == "distribution" and cell["n"] >= 5
        if chart == "bar":
            bar = ax.bar(x, center, width=band * .70, bottom=0, color=color,
                         edgecolor=INK, linewidth=.9, hatch=style["hatch"], zorder=1.5)[0]
            bar.set_gid(f"cell-{i}")
            if bar.get_y() != 0:
                raise ValueError("Bars must start at zero")
        if box:
            artists = ax.boxplot([data], positions=[x], widths=[band * .52], manage_ticks=False,
                                 showfliers=False, patch_artist=True, zorder=1.7,
                                 boxprops={"facecolor": color, "edgecolor": INK, "alpha": .23},
                                 medianprops={"color": INK, "linewidth": 1.6},
                                 whiskerprops={"color": MUTED}, capprops={"color": MUTED})
            artists["boxes"][0].set_gid(f"box-{i}")
            artists["medians"][0].set_gid(f"median-{i}")
            for side, whisker in enumerate(artists["whiskers"]):
                whisker.set_gid(f"whisker-{i}-{side}")
        if len(data) > 1:
            scatter_x = [x + band * .52 * (((k + 1) * .61803398875) % 1 - .5)
                         if nominal else x for k in range(len(data))]
            ax.scatter(scatter_x, data, s=19, marker=marker, linewidths=.85,
                       facecolors="white", edgecolors=INK if chart == "bar" else color,
                       alpha=.82, zorder=2.6, gid=f"observations-{i}")
        if cell["error"] is not None:
            error = ax.errorbar([x], [center], yerr=[cell["error"]], fmt="none",
                                ecolor=INK, elinewidth=1.2, capsize=4, capthick=1.1, zorder=3)
            error.lines[2][0].set_gid(f"error-{i}")
        ax.plot([x], [center], ls="none", marker=marker, ms=7.4, markeredgecolor=INK,
                markeredgewidth=.95, markerfacecolor=color, zorder=4,
                gid=f"estimate-{i}" if chart == "bar" else f"cell-{i}")
        rendered.append({"index": i, "x": x, "y": center, "n": cell["n"], "box": box})
    ax.margins(y=.115)
    if chart == "bar":
        lo, hi = ax.get_ylim()
        low, high = ax.dataLim.ymin, ax.dataLim.ymax
        if low == high == 0:
            ax.set_ylim(0, 1)
        elif low >= 0:
            ax.set_ylim(0, hi)
        elif high <= 0:
            ax.set_ylim(lo, 0)
    return rendered


def compose(ctx, plan, manager, freetype, plt, line_type, patch_type, rc, bbox):
    labels, detail = descriptors(plan)
    resolution = plan["dpi"]
    families = typefaces(manager, freetype, "".join(labels) + detail + "N = 0123456789")
    opts = {"font.family": families, "axes.unicode_minus": False, "svg.fonttype": "none",
            "svg.hashsalt": "river-graphics", "axes.formatter.useoffset": False,
            "text.color": INK, "hatch.linewidth": .8, "pdf.fonttype": 42}
    if "text.parse_math" in plt.rcParams:
        opts["text.parse_math"] = False
    with warnings.catch_warnings(), rc(opts):
        warnings.filterwarnings("error", message="Glyph .* missing from font.*")
        fig = plt.figure(figsize=(8, 5), dpi=100, facecolor="white")
        try:
            renderer = fig.canvas.get_renderer()

            def span(text, size, weight="normal"):
                font = manager.FontProperties(family=families, size=size, weight=weight)
                return renderer.get_text_width_height_descent(str(text), font, ismath=False)[0] / fig.dpi

            positions = coordinates(plan)
            chart, levels, styles = plan["chart"], plan["levels"], plan["styles"]
            max_label = max(span(x, 9.5) for x in levels)
            space = max(6.6, span(plan["title"], 16, "bold") + 1.4, span(detail, 10) + .25,
                        span(plan["x_label"], 11) + .5)
            angle = 0
            if chart not in {"line", "scatter"}:
                needed = max(.85, .46 * len(styles), max_label + .28) * len(levels)
                if needed > 13 and max_label > .55:
                    angle = 48
                    needed = max(.65, .45 * len(styles), .76 * max_label + .2) * len(levels)
                space = max(space, needed)
            left = max(1.02, .58 + .76 * max_label if angle else 1.02)
            if chart == "line":
                left = max(left, max_label / 2 + .08)
            right = max(.45, max_label / 2 + .10) if chart == "line" else .45
            head = 1.03
            legend_cols = 1
            if len(styles) > 1:
                col_width = max(span(style["series"], 9.5) + .77 for style in styles)
                space = max(space, col_width)
                legend_cols = max(1, min(len(styles), int(space / col_width)))
                head += .29 * math.ceil(len(styles) / legend_cols) + .12
            body = max(3.55, span(plan["y_label"], 11) + .22, .36 * space)
            bottom = .92 + (.76 * max_label if angle else 0)
            width, height = left + space + right, head + body + bottom
            if width > 32 or height > 25:
                raise ValueError("Split the figure into panels to prevent label collisions")
            fig.set_size_inches(width, height)
            ax = fig.add_axes([left / width, bottom / height, space / width, body / height])
            frame(ax, plan, positions, max_label, space, angle)
            points = marks(ax, plan, positions)
            fig.text(left / width, 1 - .30 / height, plan["title"], va="center",
                     fontsize=16, fontweight="bold", gid="chart-title")
            fig.text((left + space) / width, 1 - .30 / height, f"N = {plan['n']}",
                     ha="right", va="center", fontsize=11, fontweight="bold", gid="sample-count")
            fig.text(left / width, 1 - .65 / height, detail, fontsize=10,
                     va="center", color=MUTED, gid="error-label")
            if len(styles) > 1:
                keys = []
                for s in styles:
                    if chart == "bar":
                        icon = patch_type(facecolor=s["color"], edgecolor=INK,
                                          hatch=s["hatch"], label=s["series"])
                    else:
                        icon = line_type([], [], color=s["color"], marker=s["marker"],
                                         markeredgecolor=INK, markersize=6.5, label=s["series"],
                                         linestyle=s["dash"] if chart == "line" else "none")
                    keys.append(icon)
                legend = fig.legend(handles=keys, loc="upper left", fontsize=9.5, frameon=False,
                                    bbox_to_anchor=(left / width, 1 - .88 / height), ncol=legend_cols,
                                    handlelength=1.7, columnspacing=1.3, handletextpad=.55, borderaxespad=0,
                                    labelspacing=.65, borderpad=0)
                legend.set_gid("series-key")
            fig.canvas.draw()
            bounds = fig.get_tightbbox(fig.canvas.get_renderer())
            x0, y0 = min(0, bounds.x0 - .15), min(0, bounds.y0 - .15)
            x1, y1 = max(width, bounds.x1 + .15), max(height, bounds.y1 + .15)
            extent = bbox.from_extents(x0, y0, x1, y1)
            labels = [*fig.texts, ax.xaxis.label, ax.yaxis.label,
                      ax.xaxis.get_offset_text(), ax.yaxis.get_offset_text(),
                      *(t for t in ax.get_xticklabels() if ax.get_xlim()[0] <= t.get_position()[0] <= ax.get_xlim()[1]),
                      *(t for t in ax.get_yticklabels() if ax.get_ylim()[0] <= t.get_position()[1] <= ax.get_ylim()[1]),
                      *(label for key in fig.legends for label in key.texts)]
            text_boxes = []
            for label in labels:
                if not label.get_visible() or not label.get_text().strip():
                    continue
                rect = label.get_window_extent(fig.canvas.get_renderer())
                text_boxes.append({"text": label.get_text(), "bounds": [
                    (rect.x0 / fig.dpi - x0) * 72, (y1 - rect.y1 / fig.dpi) * 72,
                    (rect.x1 / fig.dpi - x0) * 72, (y1 - rect.y0 / fig.dpi) * 72]})
            for ext in ("png", "svg", "pdf"):
                buf = io.BytesIO()
                metadata = {"svg": {"Date": None}, "pdf": {"CreationDate": None, "ModDate": None}}
                fig.savefig(buf, format=ext, dpi=resolution, bbox_inches=extent,
                            metadata=metadata.get(ext, {}))
                name = "figure." + ext
                if ext == "svg":
                    native_text = svg_layout(ET.fromstring(buf.getvalue()))
                atomic(ctx.work / name, buf.getvalue())
                ctx.pin(name)
            y_zero = y1 - float(ax.transData.transform((0, 0))[1]) / fig.dpi
            return {"chart": chart, "y_limits": list(map(float, ax.get_ylim())),
                    "x_limits": list(map(float, ax.get_xlim())),
                    "plot_top": (y1 - bottom - body) * 72, "plot_bottom": (y1 - bottom) * 72,
                    "zero_pixel_y": y_zero * 72 if chart == "bar" else None,
                    "zero_png_y": y_zero * resolution if chart == "bar" else None,
                    "cell_count": len(points), "marks": points, "fonts": families, "dpi": resolution,
                    "png_sha256": digest(ctx.work / "figure.png"),
                    "text_boxes": text_boxes, "svg_text_layout": native_text, "error_label": detail,
                    "canvas_pt": [extent.width * 72, extent.height * 72]}
        finally:
            plt.close(fig)


def svg_layout(root):
    positions = []

    def walk(node, transforms):
        path = transforms + ([node.get("transform")] if node.get("transform") else [])
        if node.tag.endswith("}text"):
            positions.append([node.get("x"), node.get("y"), path, node.get("style")])
        for child in node:
            walk(child, path)

    walk(root, [])
    return positions


def draw(ctx, prior):
    """Render live SVG text and print-resolution PNG and PDF from the approved plan."""
    os.environ["MPLCONFIGDIR"] = str(ctx.work / "mpl-cache")
    try:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import font_manager, ft2font, pyplot
        from matplotlib.lines import Line2D
        from matplotlib.patches import Patch
        from matplotlib.transforms import Bbox
    except ImportError as exc:
        raise RuntimeError("Matplotlib is required for figure generation") from exc
    result = compose(ctx, prior, font_manager, ft2font, pyplot, Line2D, Patch, matplotlib.rc_context, Bbox)
    save(ctx.work / "rendered.json", result)
    ctx.pin("rendered.json")
    return result


if __name__ == "__main__":
    run_stage(3, draw)
