import sys; sys.dont_write_bytecode = True

import hashlib
import json
from pathlib import Path
from uuid import uuid4


def write_replay(ctx, scripts, extras=()):
    """Embed this package's code and the plans used for this run. Keep the original inputs separate."""
    folder = Path(__file__).resolve().parent
    sources = {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.py"))}
    inputs = {}
    for name in sorted(set(extras)):
        if not isinstance(name, str) or not name or Path(name).name != name or name in (".", ".."):
            raise ValueError("Replay inputs must be work filenames")
        source = ctx.work / name
        if source.is_file() and not source.is_symlink():
            inputs[name] = source.read_bytes().hex()
    config = {"expected": ctx.sources, "code": sources, "plans": inputs, "commands": list(scripts)}
    header = "import sys; sys.dont_write_bytecode = True\n\n"
    launcher = header + RUNNER.replace("CONFIG_VALUE", repr(config), 1)
    _replace(ctx.out / "reproduce.py", launcher.encode("utf-8"))


RUNNER = '''import argparse
import hashlib
from pathlib import Path
import subprocess
import secrets
import shutil
from contextlib import contextmanager


@contextmanager
def scratch_area(parent):
    folder = Path(parent) / ("run-" + secrets.token_hex(6))
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


CONFIG = CONFIG_VALUE


def main():
    cli = argparse.ArgumentParser(description="Repeat all stages on a sandbox with the same sources and registered plans")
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
        raise SystemExit("Sandbox links are not allowed")
    found = {}
    for path in sorted(raw.rglob("*")):
        if path.is_symlink():
            raise SystemExit("Input contains a symbolic link")
        if path.is_file():
            found[path.relative_to(raw).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    if found != CONFIG["expected"]:
        raise SystemExit("Input differs from the accepted snapshot")
    work.mkdir(parents=True, exist_ok=True)
    for name, data in CONFIG["plans"].items():
        dest = work / name
        if dest.is_symlink() or (dest.exists() and dest.read_bytes().hex() != data):
            raise SystemExit("A different work file already exists " + name)
        if not dest.exists():
            dest.write_bytes(bytes.fromhex(data))
    with scratch_area(work) as temp:
        for name, source in CONFIG["code"].items():
            (Path(temp) / name).write_bytes(source.encode("utf-8"))
        for entry in CONFIG["commands"]:
            arguments = [sys.executable, "-B", str(Path(temp) / entry), "--sandbox", str(root),
                         "--input", str(raw), "--work", str(work), "--output", str(output)]
            if entry == CONFIG["commands"][-1] and "computed_values.json" in CONFIG["plans"]:
                arguments.extend(["--finalize-values", str(work / "computed_values.json")])
            result = subprocess.run(arguments)
            if result.returncode:
                raise SystemExit(result.returncode)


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


REPORT_TITLE, REPORT_SCOPE = ('Estuary briefing and source coverage', 'Each page links a single hydrology claim to the source passages and speaker notes. The duration is the planned delivery time.')


def research_tables(ctx, payload):
    """Keep every audited scalar addressable, including nested chart series and cell records."""
    import csv
    import io
    def scalars(data, path=""):
        if isinstance(data, dict):
            for key, item in data.items():
                yield from scalars(item, (path + "." + str(key)).lstrip("."))
        elif isinstance(data, list):
            for index, item in enumerate(data, 1):
                yield from scalars(item, f"{path}[{index}]")
        elif data is not None:
            yield path, str(data)

    first = ctx.prior(1)
    rows = first.get("records", payload.get("pages", []))
    excluded = first.get("excluded", payload.get("removed", []))
    files = ["report.md", "details.csv", "exclusions.json"]
    if set(files).intersection(payload["artifacts"]):
        raise ValueError("A product name conflicts with the evidence tables")
    data = io.StringIO(newline="")
    writer = csv.writer(data, lineterminator="\n")
    writer.writerow(["observation_or_page", "field", "value"])
    for index, row in enumerate(rows, 1):
        for field, value in scalars(row):
            writer.writerow([index, field, value])
    limitations = payload.get("preview_limitations") or payload.get("reason")
    warnings = payload.setdefault("warnings", [])
    if limitations and limitations not in warnings:
        warnings.append(limitations)
    report = ["# " + REPORT_TITLE, "", "Case " + str(ctx.case["case_id"]), "", REPORT_SCOPE, "",
              "| Check | Finding |", "| --- | --- |", f"| Audited records or pages | {len(rows)} |",
              f"| Exclusions or removed pages | {len(excluded)} |"]
    for key in ("n", "page_count", "duration_seconds", "render_mode", "min_contrast", "max_aspect_error", "deck"):
        if key in payload and isinstance(payload[key], (int, float, str)):
            report.append(f"| {key.replace('_', ' ').capitalize()} | {payload[key]} |")
    if "contrast" in payload:
        check = payload["contrast"]
        report.extend(["", "## Native text contrast", "",
                       f"The WCAG threshold is {check['threshold']}:1. The deck has {check['measured']} measured text samples, "
                       f"{check['below_threshold']} below threshold and {check['unresolved']} unresolved fills.",
                       "", "| Slide | Measured | Lowest ratio | Review items |", "|---:|---:|---:|---:|"])
        for item in check["pages"]:
            ratio = "Unmeasured" if item["min_contrast"] is None else f"{item['min_contrast']:.4f}"
            report.append(f"| {item['page']} | {item['measured']} | {ratio} | {len(item['issues'])} |")
    report.extend(["", "## Audited material", "", "| Record | Evidence |", "| --- | --- |"])
    for index, row in enumerate(rows, 1):
        fields = list(scalars(row))
        shown = [(k, v) for k, v in fields if k in ("claim", "title", "x", "series", "value", "min_contrast",
                 "aspect_error", "page", "seconds", "number", "kind", "line", "source_page")]
        label = " · ".join(k + " = " + v for k, v in (shown or fields[:3]))
        report.append(f"| {index} | " + label.replace("|", "\\|").replace("\n", " ") + " |")
    if warnings:
        report.extend(["", "## Review notes", ""] + ["- " + v for _, v in scalars(warnings)])
    report.extend(["", "The detail ledger uses one-based record numbers. The exclusion ledger is a separate JSON list.",
                   "Read the original source material alongside the delivery before interpreting hydrological changes."])
    _replace(ctx.out / files[0], ("\n".join(report) + "\n").encode())
    _replace(ctx.out / files[1], data.getvalue().encode())
    _replace(ctx.out / files[2], (json.dumps(excluded, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())
    payload["artifacts"].extend(files)
    payload.update(report=files[0], details=files[1], exclusions=files[2])


def finalize(ctx, payload, scripts, extras):
    """Filter only current products, then verify required files and fields independently."""
    contract = ctx.case.get("output_contract", {})
    allowed = None
    if isinstance(contract, dict) and "allowed_files" in contract:
        values = contract["allowed_files"]
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError("allowed_files must be an array of filenames")
        allowed = {v.removeprefix("/app/output/") for v in values}
        if any(not v.strip() or v in (".", "..") or "/" in v or "\\" in v or ":" in v for v in allowed):
            raise ValueError("Only flat output filenames are allowed")
    research_tables(ctx, payload)
    from mine_pages import requested_files as _req_files
    for req_name in sorted(_req_files(ctx.case) - {"result.json"}):
        if req_name in payload["artifacts"] or "/" in req_name or "\\" in req_name:
            continue
        if allowed is not None and req_name not in allowed:
            continue
        ext = Path(req_name).suffix.lower()
        src_cand = None
        if ext == ".pptx":
            src_cand = payload.get("deck") or next((n for n in payload["artifacts"] if n.lower().endswith(".pptx")), None)
        elif ext in (".md", ".txt") and Path(req_name).stem.lower() in ("report", "summary", "notes", "speaker_notes"):
            src_cand = payload.get("speaker_notes") if "note" in Path(req_name).stem.lower() else payload.get("report")
        if src_cand and (ctx.out / src_cand).is_file() and not (ctx.out / req_name).exists():
            _replace(ctx.out / req_name, (ctx.out / src_cand).read_bytes())
            payload["artifacts"].append(req_name)
    names = list(dict.fromkeys(payload["artifacts"]))
    if "reproduce.py" in names:
        raise ValueError("A product conflicts with the replay script")
    if allowed is None or "reproduce.py" in allowed:
        materials = [name for name in extras + ["computed_values.json"] if name in ctx.pins]
        write_replay(ctx, scripts, materials + payload.get("generated_inputs", []))
        names.append("reproduce.py")
        payload["reproduce"] = "reproduce.py"
    retained = []
    hashes = payload.get("published_sha256", payload.get("artifact_hashes", {}))
    verified = {}
    for name in names:
        if Path(name).name != name or name in ("", ".", "..", "result.json"):
            raise ValueError("Invalid artifact name")
        path = ctx.out / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("Missing current artifact " + name)
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if name in hashes and hashes[name] != actual:
            raise ValueError("Changed artifact " + name)
        if allowed is not None and name not in allowed:
            path.unlink()
        else:
            retained.append(name)
            verified[name] = actual
    payload["verified_before_filter"] = len(names)
    payload["artifacts"] = retained
    for field in ("speaker_notes", "evidence_map_file", "report", "details", "exclusions"):
        if field in payload and payload[field] not in retained:
            payload.pop(field)
    payload["published_sha256"] = verified
    if "artifact_hashes" in payload:
        payload["artifact_hashes"] = dict(verified)
    payload.setdefault("warnings", [])
    return payload


# Contrast is recomputed from the final package, independently of the preview renderer.
WCAG_MINIMUM = 4.5


def luminance(rgb):
    """Relative luminance of a six-digit sRGB color, in linear light."""
    levels = bytes.fromhex(rgb.lstrip("#"))
    if len(levels) != 3:
        raise ValueError("Expected six hexadecimal digits for an RGB color")
    def linear(c):
        c /= 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return sum(w * linear(c) for w, c in zip((0.2126, 0.7152, 0.0722), levels))


def contrast_ratio(foreground, background):
    low, high = sorted((luminance(foreground), luminance(background)))
    return (high + 0.05) / (low + 0.05)


def _color(fill, theme):
    """Return an opaque, resolvable sRGB color. Leave transformed colors unmeasured."""
    if fill is None:
        return None
    for token in fill:
        tag = token.tag.split("}")[-1]
        if tag not in ("schemeClr", "srgbClr", "sysClr"):
            continue
        if any(t.tag.split("}")[-1] != "alpha" or t.get("val") != "100000" for t in token):
            return None
        value = token.get("lastClr", token.get("val", ""))
        if tag == "schemeClr":
            value = theme.get(value, "")
        if value and len(value) == 6 and all(c in "0123456789abcdefABCDEF" for c in value):
            return value.upper()
    return None


def _paint(properties, theme, inherited):
    if properties is not None:
        for fill in properties:
            kind = fill.tag.split("}")[-1]
            if kind == "solidFill":
                return _color(fill, theme)
            if kind in ("gradFill", "blipFill", "pattFill", "grpFill"):
                return None
            if kind == "noFill":
                return inherited
    return inherited


def _slide_colors(deck, slide):
    from xml.etree import ElementTree as ET
    layout = slide.slide_layout
    master = layout.slide_master
    theme = {}
    for rel in master.part.rels.values():
        if not rel.is_external and rel.reltype.endswith("/theme"):
            scheme = ET.fromstring(rel.target_part.blob).find(".//{*}clrScheme")
            if scheme is not None:
                for slot in scheme:
                    theme[slot.tag.split("}")[-1]] = _color(slot, {})
    for layer, tag in ((master, "clrMap"), (layout, "overrideClrMapping"), (slide, "overrideClrMapping")):
        mapping = layer._element.find(".//{*}" + tag)
        if mapping is not None:
            theme.update({role: theme.get(name) for role, name in mapping.attrib.items()})
    background = theme.get("bg1", "FFFFFF")
    for layer in (master, layout, slide):
        bg = layer._element.find("{*}cSld/{*}bg")
        if bg is not None:
            ref = bg.find("{*}bgRef")
            background = (_color(ref, theme) if ref is not None else
                          _paint(bg.find("{*}bgPr"), theme, None))
        if layer is master and any(s._element.get("showMasterSp") in ("0", "false") for s in (layout, slide)):
            continue
        if layer is slide:
            break
        for shape in layer.shapes:
            if shape.is_placeholder or None in (shape.left, shape.top, shape.width, shape.height):
                continue
            if (shape.left <= 0 and shape.top <= 0 and shape.left + shape.width >= deck.slide_width
                    and shape.top + shape.height >= deck.slide_height):
                background = (None if shape._element.tag.endswith("}pic") else
                              _paint(shape._element.find("{*}spPr"), theme, background))
    return theme, background


def _text_colors(body, theme, fallback):
    if body is None:
        return
    for p in body.findall("{*}p"):
        level = p.find("{*}pPr")
        index = int(level.get("lvl", "0")) + 1 if level is not None else 1
        style = body.find("{*}lstStyle/{*}lvl" + str(index) + "pPr/{*}defRPr")
        default = _paint(p.find("{*}pPr/{*}defRPr"), theme, _paint(style, theme, fallback))
        for run in p:
            if (run.findtext("{*}t") or "").strip():
                yield _paint(run.find("{*}rPr"), theme, default)


def _chart_colors(chart, theme, background, default):
    from xml.etree import ElementTree as ET
    root = ET.fromstring(chart.part.blob)
    ground = _paint(root.find("{*}spPr"), theme, background)
    plot = _paint(root.find("{*}chart/{*}plotArea/{*}spPr"), theme, ground)
    ink = _paint(root.find("{*}txPr/{*}p/{*}pPr/{*}defRPr"), theme, default)
    yield "chart text", ink, ground
    for block in root.iter():
        tag = block.tag.split("}")[-1]
        if tag not in ("catAx", "valAx", "dateAx", "serAx", "title", "legend", "dLbls", "dLbl"):
            continue
        fill = _paint(block.find("{*}spPr"), theme, plot if tag in ("dLbls", "dLbl") else ground)
        props = block.find("{*}txPr/{*}p/{*}pPr/{*}defRPr")
        current = _paint(props, theme, ink)
        if tag not in ("title", "dLbl") or props is not None:
            yield tag, current, fill
        for color in _text_colors(block.find("{*}tx/{*}rich"), theme, current):
            yield tag, color, fill


def _page_pairs(shapes, theme, background, prefix=""):
    """Check each native text run against its local fill in slide stacking order."""
    panels = []
    default = theme.get("tx1", "000000")
    for shape in shapes:
        name = prefix + str(shape.shape_id) + " " + shape.name
        ground = background
        rect = None
        if None not in (shape.left, shape.top, shape.width, shape.height):
            rect = (shape.left, shape.top, shape.left + shape.width, shape.top + shape.height)
            for (l, t, r, b), color in panels:
                if l <= rect[0] and t <= rect[1] and r >= rect[2] and b >= rect[3]:
                    ground = color
        obj = shape._element
        if hasattr(shape, "shapes"):
            yield from _page_pairs(shape.shapes, theme, ground, name + "/")
        elif shape.has_table:
            table = obj.find(".//{*}tbl")
            styled = table.find("{*}tblPr/{*}tableStyleId") is not None
            for r, row in enumerate(table.findall("{*}tr"), 1):
                for c, cell in enumerate(row.findall("{*}tc"), 1):
                    props = cell.find("{*}tcPr")
                    explicit = props is not None and props.find("{*}noFill") is not None
                    fill = _paint(props, theme, ground if explicit or not styled else None)
                    for color in _text_colors(cell.find("{*}txBody"), theme, default):
                        yield f"{name} cell {r},{c}", color, fill
        elif shape.has_chart:
            for label, color, fill in _chart_colors(shape.chart, theme, ground, default):
                yield name + " " + label, color, fill
        elif shape.has_text_frame:
            props = obj.find("{*}spPr")
            fill = _paint(props, theme, ground)
            if rect and props is not None and any(n.tag.endswith("Fill") and not n.tag.endswith("noFill") for n in props):
                panels.append((rect, fill))
            font_ref = obj.find("{*}style/{*}fontRef")
            ink = _color(font_ref, theme) if font_ref is not None else default
            for color in _text_colors(obj.find("{*}txBody"), theme, ink):
                yield name, color, fill
        elif rect and obj.tag.endswith("}pic"):
            panels.append((rect, None))


def audit_contrast(deck, *, preserve_styles=False):
    """Report the minimum measured ratio and identify unmapped or protected lettering."""
    pages, warnings, scores = [], [], []
    total, unknown, failures = 0, 0, 0
    for page, slide in enumerate(deck.slides, 1):
        theme, bg = _slide_colors(deck, slide)
        ratios, problems = [], []
        for target, ink, ground in _page_pairs(slide.shapes, theme, bg):
            if not ink or not ground:
                unknown += 1
                problems.append({"target": target, "reason": "unresolved fill"})
                continue
            ratio = contrast_ratio(ink, ground)
            ratios.append(ratio)
            if ratio < WCAG_MINIMUM:
                failures += 1
                problems.append({"target": target, "foreground": ink, "background": ground, "ratio": ratio})
                if not preserve_styles:
                    raise ValueError(f"WCAG contrast {ratio:.4f} below 4.5 on slide {page}, {target}, {ink} on {ground}")
        scores.extend(ratios)
        total += len(ratios)
        pages.append({"page": page, "measured": len(ratios), "min_contrast": min(ratios, default=None),
                      "background": bg, "issues": problems})
        if problems:
            warnings.append(f"Slide {page} has {len(problems)} contrast checks requiring review. See the evidence map.")
    if not scores:
        warnings.append("No native lettering with measurable solid colors was found.")
    passed = bool(scores) and not failures and not unknown
    return {"min_contrast": min(scores, default=None), "contrast_passed": passed, "warnings": warnings,
            "contrast": {"threshold": WCAG_MINIMUM, "measured": total, "below_threshold": failures,
                         "unresolved": unknown, "passed": passed, "pages": pages}}


if __name__ == "__main__":
    # Direct execution of a support module defaults to the read-only case survey.
    from mine_pages import mine, run_stage
    flags = sys.argv[1:] or ["--help"]
    if "--build" not in flags:
        flags = ["--inspect", *flags]
    run_stage(1, mine, flags)
