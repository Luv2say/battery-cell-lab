import sys; sys.dont_write_bytecode = True

import csv
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import unicodedata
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


REPORT_TITLE, REPORT_SCOPE = (
    'Academic presentation revision audit',
    'Review the delivered slide order, quantitative changes, chart workbooks and evidence anchors against the original sources.',
)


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
                   "Read the original source material alongside the delivery before interpreting quantitative or methodological changes."])
    _replace(ctx.out / files[0], ("\n".join(report) + "\n").encode())
    _replace(ctx.out / files[1], data.getvalue().encode())
    _replace(ctx.out / files[2], (json.dumps(excluded, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())
    payload["artifacts"].extend(files)
    payload.update(report=files[0], details=files[1], exclusions=files[2])


def finalize(ctx, payload, scripts, extras):
    """Filter only current products, then verify required files and fields independently."""
    from delivery_contract import allowed_files, bind_artifacts
    allowed = allowed_files(ctx.case)
    research_tables(ctx, payload)
    sources = {"deck": payload["deck"], "report": payload["report"]}
    if "speaker_notes.md" in payload["artifacts"]:
        sources["notes"] = "speaker_notes.md"
    if payload.get("deck_pdf") in payload["artifacts"]:
        sources["deck_pdf"] = payload["deck_pdf"]
    if "slide_plan.json" in payload["artifacts"]:
        sources["slide_plan"] = "slide_plan.json"
    if "evidence_map.json" in payload["artifacts"]:
        sources["claim_source_map"] = "evidence_map.json"
    if "change_log.md" in payload["artifacts"]:
        sources["change_log"] = "change_log.md"
    bind_artifacts(ctx, payload, sources)
    names = list(dict.fromkeys(payload["artifacts"]))
    if "reproduce.py" in names:
        raise ValueError("A product conflicts with the replay script")
    if allowed is None or "reproduce.py" in allowed:
        materials = [name for name in extras + ["computed_values.json"] if name in ctx.pins]
        write_replay(ctx, scripts, materials + payload.get("generated_inputs", []))
        names.append("reproduce.py")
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
    for field in ("speaker_notes", "evidence_map", "content_map", "deck_pdf", "slide_plan",
                  "change_log", "overview", "report", "details", "exclusions"):
        if payload.get(field) not in retained:
            payload.pop(field, None)
    payload["published_sha256"] = verified
    if "artifact_hashes" in payload:
        payload["artifact_hashes"] = dict(verified)
    payload.setdefault("warnings", [])
    return payload


# A reading is evaluated inside its own clause or native table/chart cell.
_NUMBER = re.compile(r"(?<![\d.])[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?(?!\d|\.\d)")
_SEPARATOR = re.compile(r"[，,；;。！？!?\n]|(?<!\d)\.(?!\d)")
_CLAUSE_SEP = re.compile(r"[，,；;。！？!?\n]|(?<!\d)\.(?!\d)(?=\s|$)|\s+(?:and|while|whereas|vs\.?|versus|but)\s+", re.I)
_DIRECTIONS = {
    ">=": ("≥", ">=", "至少", "不低于", "大于等于", "不少于", "atleast"),
    "<=": ("≤", "<=", "至多", "不高于", "小于等于", "不超过", "atmost"),
    ">": (">", "大于", "高于", "超过", "above", "over", "exceeds"),
    "<": ("<", "小于", "低于", "不足", "below", "under"),
    "up": ("↑", "上升", "上涨", "提升", "升高", "增加", "提高", "增长", "increase", "increased", "gain", "up"),
    "down": ("↓", "下降", "降低", "减少", "回落", "decrease", "decreased", "drop", "dropped", "down"),
    "=": ("=", "等于", "为", "equals"),
}
_METRICS = re.compile(
    r"回收率|回流率|产率|溶解氧|盐度|潮位|水位|浓度|准确率|精度|召回率|敏感度|特异度|效率|延迟|吞吐量|"
    r"recovery|yield|salinity|oxygen|accuracy|precision|recall|sensitivity|specificity|f1|auc|auroc|rmse|mae|latency|throughput|speedup|efficiency",
    re.I,
)
_STATIONS = re.compile(
    r"[\w-]{1,12}(?:站点?|组|湾|港|码头|断面|队列|模型|方法)|"
    r"(?:站点?|分组|断面|station|group|gauge|cohort|method|model|panel|split|baseline)[a-z0-9_-]+",
    re.I,
)
_BASIS = re.compile(r"(?:样本量|样本数|分母|(?<![a-z])n)[=:为]?(\d+)(?!\d)")
_UNIT_TOKEN = re.compile(
    r"ppt|ppm|ppb|pp|[%‰]|[μumkMGTn]?g/[lm]|mg/kg|psu|°c|°f|req/s|m/s|km/h|"
    r"ms|min|hz|khz|mhz|ghz|gb|mb|kb|nm|μm|um|mm|cm|km|ev|kev|mev|db|fold|×|x(?![a-z])",
    re.I,
)


def _compact(value):
    text = unicodedata.normalize("NFKC", str(value)).casefold().replace("−", "-")
    text = re.sub(r"[^\S\n]", "", text)
    return re.sub("percentagepoints?|个?百分点", "pp", text)


def _direction(text):
    text = re.sub(r"(?:至|到|了|by|to|:)$", "", text)
    return next((key for key, words in _DIRECTIONS.items() if text.endswith(words)), "=")


def _split_spaced_clauses(text):
    """Split English/Chinese coordinated clauses before whitespace compaction so 'and' separates paired metrics."""
    norm = unicodedata.normalize("NFKC", str(text)).replace("−", "-")
    parts = []
    pos = 0
    for sep in _CLAUSE_SEP.finditer(norm):
        parts.append((pos, norm[pos:sep.start()]))
        pos = sep.end()
    parts.append((pos, norm[pos:]))
    return parts


def _samples(text, value, start=0, end=None):
    """Restrict digits to the literal quote while retaining adjacent entity and metric labels."""
    end = len(text) if end is None else end
    for match in _NUMBER.finditer(text):
        # endpos on a regex can turn the beginning of 93.6 into a false reading of 93.
        if match.start() < start or match.end() > end or Decimal(match[0]) != value:
            continue
        previous = re.split(r"[。；;!?\n]", text[:match.start()])[-1]
        clauses = _SEPARATOR.split(previous)
        left = clauses[-1]
        # A preceding reading ends its own binding, even without a comma between the two.
        left = re.split(r"\d(?:%|‰|pp|mg/l|μg/l|psu|ms|x)", left)[-1]
        if len(clauses) > 1 and _METRICS.match(left):
            # In “北站回收率 93.6%，产率 85%” only the subject/station is shared.
            stations = _STATIONS.findall(_METRICS.split(clauses[-2])[0])
            if stations:
                left = stations[-1] + left
        following = _SEPARATOR.split(text[match.end():], 2)
        right = following[0]
        if len(following) > 1 and _BASIS.fullmatch(following[1].strip("()")):
            right += " " + following[1]
        yield left, right


def _samples_rich(raw_line, value, raw_start=0, raw_end=None):
    """Space-aware sentence and clause splitter for English/bilingual prose; falls back to _samples."""
    raw_end = len(raw_line) if raw_end is None else raw_end
    sent_breaks = [m.end() for m in re.finditer(r"[。！？；;\n]|(?<![0-9])\.(?=\s|$)", raw_line)]
    sent_bounds, prev = [], 0
    for pos in sent_breaks:
        if pos > prev:
            sent_bounds.append((prev, pos))
        prev = pos
    if prev < len(raw_line):
        sent_bounds.append((prev, len(raw_line)))

    for s_start, s_end in sent_bounds:
        if s_end <= raw_start or s_start >= raw_end:
            continue
        sent = raw_line[s_start:s_end]
        rel_start = max(0, raw_start - s_start)
        rel_end = min(len(sent), raw_end - s_start)
        if not re.search(r"\s+(?:and|while|whereas|vs\.?|versus|but)\s+", sent, re.I):
            before = _compact(sent[:rel_start])
            fragment = _compact(sent[rel_start:rel_end])
            after = _compact(sent[rel_end:])
            yield from _samples(before + fragment + after, value, len(before), len(before) + len(fragment))
            continue
        clauses = _split_spaced_clauses(sent)
        lead_raw = ""
        if clauses:
            first_c = clauses[0][1]
            fm = _NUMBER.search(first_c)
            lead_raw = first_c[:fm.start()] if fm else first_c
            lead_raw = re.sub(r"\b(?:achieved|reached|obtained|showed|had|has|recorded|yielded|was|is)\b.*$", "", lead_raw, flags=re.I)
        tail_raw = ""
        non_basis = [
            m for m in _NUMBER.finditer(sent)
            if not re.search(r"(?:n|样本量|样本数|分母)\s*[=:为]?\s*$", sent[max(0, m.start() - 12):m.start()], re.I)
        ]
        if non_basis:
            after_last = sent[non_basis[-1].end():]
            m_tail_qual = re.search(r"\b(?:on|in|for|at|across|under|with)\b.+", after_last, re.I)
            if m_tail_qual:
                tail_raw = m_tail_qual.group(0)
            elif re.search(r"\([^)]*n\s*=\s*\d+[^)]*\)", after_last, re.I):
                tail_raw = re.search(r"\([^)]*n\s*=\s*\d+[^)]*\)", after_last, re.I).group(0)
        for idx, (c_pos, clause) in enumerate(clauses):
            if c_pos + len(clause) <= rel_start or c_pos >= rel_end:
                continue
            for m in _NUMBER.finditer(clause):
                abs_s, abs_e = c_pos + m.start(), c_pos + m.end()
                if abs_s < rel_start or abs_e > rel_end:
                    continue
                try:
                    num = Decimal(m[0].replace("−", "-"))
                except InvalidOperation:
                    continue
                if num != value:
                    continue
                l_part = _compact((lead_raw + " " if idx > 0 else "") + clause[:m.start()])
                r_part = _compact(clause[m.end():] + (" " + tail_raw if idx < len(clauses) - 1 and tail_raw else ""))
                yield l_part, r_part


def _table_rows(rows, r, column=None):
    """Keep the subject/row label and this column's header. Never borrow a neighbouring metric."""
    if not rows or not 0 < r < len(rows) or not rows[r]:
        return
    row, headers = rows[r], rows[0]
    context = " ".join(str(cell) for j, cell in enumerate(row) if j < len(headers) and (
        j == 0 or re.search(r"站点|分组|采样期|日期|时间|指标|方法|模型|队列|station|group|date|time|period|metric|method|model|cohort", headers[j], re.I)))
    units = [v for h, v in zip(headers, row) if _compact(h) in ("单位", "unit", "units") and v]
    for j, cell in enumerate(row):
        if j < len(headers) and (column is None or j == column):
            unit = f" ({units[0]})" if len(units) == 1 else ""
            yield j, f"{context} {headers[j]}{unit} ", str(cell)


def _json_span(raw, key):
    """Find the exact spelling of one member in a previously parsed JSON container."""
    decoder = json.JSONDecoder()
    pos, index, span = 1, 0, None
    if raw[0] not in "[{":
        return None
    while True:
        while raw[pos] in " \r\n\t,":
            pos += 1
        if raw[pos] in "]}":
            return span
        if raw[0] == "{":
            name, pos = decoder.raw_decode(raw, pos)
            pos = raw.index(":", pos) + 1
            while raw[pos].isspace():
                pos += 1
        else:
            name = str(index)
        start = pos
        _, pos = decoder.raw_decode(raw, start)
        if name == key:
            if span is not None:
                return None
            span = start, pos
        index += 1


def _read_pdf_text(path, locator):
    import contextlib
    with contextlib.redirect_stdout(sys.stderr):
        try:
            import pymupdf
        except ImportError:
            import fitz as pymupdf
    page_match = re.fullmatch(r"(?:P|Page\s*)(\d+)(?:\s*[-–]\s*P?(\d+))?", locator, re.I)
    with pymupdf.open(str(path)) as doc:
        if page_match:
            first, last = int(page_match.group(1)), int(page_match.group(2) or page_match.group(1))
            if not (1 <= first <= last <= len(doc)):
                return ""
            return "\n".join(doc[i - 1].get_text("text") for i in range(first, last + 1))
        return "\n".join(p.get_text("text") for p in doc)


def _source_samples(source, claim, value):
    """Resolve one-based line ranges, PDF pages, Markdown headings, JSON paths and R2C3 table addresses."""
    locator, quote = str(claim["locator"]).strip(), claim["quote"]
    raw = source
    suffix = Path(claim["source_file"]).suffix.lower()
    if suffix == ".pdf":
        norm_raw = re.sub(r"\s+", " ", raw)
        norm_quote = re.sub(r"\s+", " ", quote).strip()
        if not norm_quote or norm_quote not in norm_raw:
            return
        for match in re.finditer(re.escape(norm_quote), norm_raw):
            yield from _samples_rich(norm_raw, value, match.start(), match.end())
        return
    if suffix == ".json":
        try:
            document = json.loads(raw)
        except json.JSONDecodeError:
            return
    column = None
    cell = re.fullmatch(r"R(\d+)C(\d+)", locator, re.I)
    line = re.fullmatch(r"(?:第|L(?:ines?)?|rows?)?\s*[:#]?\s*(\d+)(?:\s*[-–:]\s*L?(\d+))?行?", locator, re.I)
    if cell or line:
        first, last = (cell or line).groups()
        if cell:
            column, last = int(last) - 1, first
        lines = raw.splitlines(keepends=True)
        if not 1 <= int(first) <= int(last or first) <= len(lines):
            return
        raw = "".join(lines[int(first)-1:int(last or first)])
    elif suffix == ".json" and locator.startswith("$"):
        raw = raw.strip()
        keys = re.findall(r"[^.\[\]]+", locator[1:])
        if keys and keys[-1] == "value":
            keys.pop()
        for key in keys:
            span = _json_span(raw, key)
            if not span:
                return
            raw = raw[slice(*span)]
        item = json.loads(raw, parse_float=Decimal) if keys else document
        if isinstance(item, dict):
            span = _json_span(raw, "value")
            if not span or not quote.strip():
                return
            start, end = span
            if raw[start] == '"':
                start, end = start + 1, end - 1
            token = raw[start:end].casefold()
            if (not _NUMBER.fullmatch(token) or Decimal(token) != value
                    or not any(m.start() <= start and m.end() >= end for m in re.finditer(re.escape(quote), raw))):
                return
            left = " ".join(str(item.get(k) or "") for k in ("subject", "timepoint", "metric", "comparator"))
            basis = str(item.get("denominator") or "")
            if basis.isdecimal():
                basis = "n=" + basis
            yield _compact(left), _compact(str(item.get("unit") or "") + (" (" + basis + ")" if basis else ""))
            return
        if not isinstance(item, str):
            return
        raw = item
    else:
        heading = re.search(r"(?m)^[ \t]*(?:#+\s*)?" + re.escape(locator.lstrip("# ")) + r"[ \t]*\r?$", raw)
        if not heading:
            return
        raw = re.split(r"\n#{1,6}\s+", raw[heading.start():], 1)[0]
    if quote not in raw or not quote.strip():
        return
    if suffix in (".csv", ".tsv") and (line or cell):
        physical = source.splitlines()
        rows = list(csv.reader(physical, delimiter="\t" if suffix == ".tsv" else ","))
        for r in range(int(first)-1, int(last or first)):
            if r >= len(rows) or quote not in physical[r]:
                continue
            for j, prefix, contents in _table_rows(rows, r, column):
                if contents and contents in quote:
                    yield from _samples(_compact(prefix + contents), value, len(_compact(prefix)))
                elif quote in contents:
                    pos = contents.index(quote)
                    start = len(_compact(prefix + contents[:pos]))
                    yield from _samples(_compact(prefix + contents), value, start, start + len(_compact(quote)))
        return
    if cell:
        return
    # Match the exact bytes as decoded first. Normalization is only for comparing readings.
    for match in re.finditer(re.escape(quote), raw):
        begin = raw.rfind("\n", 0, match.start()) + 1
        end = raw.find("\n", match.end())
        line_raw = raw[begin:None if end == -1 else end]
        yield from _samples_rich(line_raw, value, match.start() - begin, match.end() - begin)


def _landings(package, page, value):
    from inventory_deck import NS, slide_title, walk_shapes
    from audit_revision import check_chart
    from xml.etree import ElementTree as ET
    heading = _compact(slide_title(page))
    for obj in walk_shapes(page["shapes"]):
        name = "shape " + "/".join(map(str, obj["shape_path"]))
        for left, right in _samples_rich(obj.get("text", ""), value):
            if (not left.strip(":=<>≤≥") and not _NUMBER.search(heading)) or (
                    _METRICS.match(left) and _STATIONS.search(heading) and not _STATIONS.search(left)):
                left = heading + left
            yield name, (left, right)
        rows = obj.get("rows", [])
        for r in range(1, len(rows)):
            for j, prefix, datum in _table_rows(rows, r):
                for sample in _samples(_compact(prefix + datum), value, len(_compact(prefix))):
                    yield f"{name} table[{r},{j}]", sample
        if obj["kind"] == "chart":
            checked = False
            for series in obj["series"]:
                for j, (category, datum) in enumerate(zip(series["categories"], series["values"])):
                    if not _NUMBER.fullmatch(datum.casefold()) or Decimal(datum) != value:
                        continue
                    if not checked:
                        check_chart(package, obj, {"categories": series["categories"], "series": obj["series"]})
                        root = ET.fromstring(package.read(obj["chart_part"]))
                        axis = "".join(t.text or "" for t in root.findall(".//c:valAx/c:title//a:t", NS))
                        checked = True
                    prefix = _compact(f"{category} {series['name']} ({axis})")
                    yield f"{name} chart {series['name']}[{j}] + workbook", (prefix, "")
    for sample in _samples_rich(page.get("notes", ""), value):
        yield "notes", sample


def _semantic_issue(sample, claim, *, landing=False, source=None):
    left, right = sample
    unit = _compact(claim.get("unit") or "")
    # Parenthesized header units apply to the corresponding data cell only.
    suffix = _UNIT_TOKEN.match(right)
    if unit:
        if suffix and _compact(suffix[0]) != unit:
            return "unit_mismatch"
        if not right.startswith(unit) and not re.search(r"[\[(]?" + re.escape(unit) + r"[\])]*(?:\(\))?[:=<>≥≤]*$", left):
            return "unit_mismatch"
        post_unit = right[len(unit):] if right.startswith(unit) else right
    else:
        if suffix and _compact(suffix[0]) in ("%", "pp", "‰"):
            return "unit_mismatch"
        post_unit = right

    metric, subject = _compact(claim["metric"]), _compact(claim["subject"])
    in_left = metric in left
    # Support English number-before-metric order (e.g. "93.6% accuracy", "3.4x speedup", "0.94 AUC")
    in_right = metric in post_unit[:max(len(metric) + 12, 24)]
    if not (in_left or in_right):
        return "metric_mismatch"
    if in_left:
        tail = left.rpartition(metric)[2].removeprefix("浓度")
        if _METRICS.search(metric) and _METRICS.search(tail):
            return "metric_mismatch"
    # Distinguish station A from the 'a' in station B, and gauge 1 from gauge 10.
    label = re.escape(subject) + (r"(?!\d)" if subject[-1].isdigit() else "")
    if re.fullmatch(r"[a-z]\d*", subject):
        label = r"(?:^|station|group|gauge|cohort|method|model|[^a-z0-9])" + label
    explicit_site = _STATIONS.search(left) or re.search(r"^[a-z]+[-_]?\d+|^[a-z](?=[\u3400-\u9fff])", left)
    if not re.search(label, left + " " + post_unit) and (not landing or explicit_site
                                                         or re.match(r"^[a-z]+(?:quay|bay|reach|port)", left)):
        return "subject_mismatch"
    period = _compact(claim.get("timepoint") or "")
    if period and period not in left + right and (not landing or re.search(r"潮|期|[年月日]|ebb|flood|cohort|split|panel|(?:19|20)\d\d", left + right)):
        return "timepoint_mismatch"
    basis = _compact(claim.get("denominator") or "")
    counts = _BASIS.findall(left + " " + right)
    source_counts = _BASIS.findall(" ".join(source)) if source else []
    if counts and source_counts and counts != source_counts:
        return "denominator_mismatch"
    if basis:
        wanted = _BASIS.fullmatch(basis)
        size = wanted[1] if wanted else (basis if basis.isdigit() else None)
        found = size in counts if size else basis in left + " " + right
        if not found and (not landing or counts or re.search(r"分母|口径|样本|总量|基数|sample", left + right)):
            return "denominator_mismatch"
    comparator = _compact(claim.get("comparator") or "")
    if comparator and not any(comparator in words for words in _DIRECTIONS.values()):
        return "comparator_mismatch"
    expected = _direction(comparator) if comparator else (_direction(source[0]) if source else None)
    if expected is not None and _direction(left) != expected:
        return "comparator_mismatch"
    return ""


def audit_claims(ctx, package, pages, plan):
    """Check source tuples separately from package validity. Never fill a missing quote from the plan."""
    from inventory_deck import read_material
    claims = plan.get("claims", [])
    if not isinstance(claims, list):
        raise ValueError("Quantitative claims must be an array")
    readings, review, conflicts, warnings, sources = [], [], [], [], {}
    for index, claim in enumerate(claims, 1):
        if not isinstance(claim, dict):
            raise ValueError("Each quantitative claim must be a JSON object")
        row = dict(claim, index=index, location=None)
        readings.append(row)
        key = "source_page" if plan["mode"] == "edit" and claim.get("page_basis") != "final" else "page"
        target = next((p for p in pages if type(claim.get("page")) is int and p[key] == claim["page"]), None)
        row["final_page"] = target["page"] if target else None
        name = claim.get("source_file")
        try:
            value = Decimal(str(claim.get("value")))
        except InvalidOperation:
            value = Decimal("NaN")
        issue, status = "", "verified"
        if not target:
            issue = "target_page_missing"
        elif (not value.is_finite()
              or any(not isinstance(claim.get(k), str) or not claim[k].strip() for k in ("subject", "metric"))
              or not isinstance(claim.get("unit", ""), str)):
            issue, status = "incomplete_claim", "review_required"
        else:
            cache_key = (name, str(claim.get("locator") or "")) if isinstance(name, str) and name.lower().endswith(".pdf") else name
            if isinstance(name, str) and name in ctx.sources and cache_key not in sources:
                try:
                    if name.lower().endswith(".pdf"):
                        sources[cache_key] = _read_pdf_text(ctx.source(name), str(claim.get("locator") or ""))
                    else:
                        sources[cache_key] = read_material(ctx.source(name))
                except Exception:
                    sources[cache_key] = ""
            samples = []
            if (isinstance(name, str) and cache_key in sources and claim.get("locator")
                    and isinstance(claim.get("quote"), str)):
                samples = list(_source_samples(sources[cache_key], claim, value))
            match = next((s for s in samples if not _semantic_issue(s, claim)), None)
            candidates = list(_landings(package, target, value))
            actual = []
            for loc, sample in candidates:
                issue_at_target = _semantic_issue(sample, claim, landing=True, source=match)
                if (not issue_at_target and (" table[" in loc or " chart " in loc)
                        and _compact(claim["subject"]) not in sample[0]):
                    issue_at_target = "subject_mismatch"
                actual.append((loc, issue_at_target))
            row["location"] = next((loc for loc, error in actual if not error), None)
            if samples and not match:
                issue = _semantic_issue(samples[0], claim)
            elif not actual:
                issue = "value_not_on_slide"
            elif not row["location"]:
                row["location"], issue = actual[0]
            elif not samples:
                issue, status = "source_value_unverified", "review_required"
        if issue and status == "verified":
            status = "mismatch_detected"
            conflicts.append(row)
        elif issue:
            review.append(row)
        if issue:
            warnings.append(f"Quantitative claim {index} on page {claim.get('page')} ({claim.get('metric')}): {issue}")
        row.update(status=status, reason=issue, review_required=bool(issue))
    overall = ("mismatch_detected" if conflicts else "review_required" if review else
               "verified" if readings else "not_applicable")
    return {"factual_verification_status": overall, "claims": readings, "unverified_claims": review,
            "review_items": review + conflicts, "review_required": bool(review or conflicts),
            "warnings": warnings, "exceptions": list(warnings)}


def estimate_speech_seconds(notes_text):
    """Estimate speaking duration using 200 CJK chars/min and 135 Latin words/min."""
    if not notes_text or not str(notes_text).strip():
        return 0.0
    cjk = len(re.findall(r"[\u4e00-\u9fff]", str(notes_text)))
    words = len(re.findall(r"[A-Za-z0-9][A-Za-z0-9_'-]*", str(notes_text)))
    return round((cjk / 200.0 + words / 135.0) * 60.0, 1)


def build_slide_plan(ctx, pages, plan):
    """Summarize narrative roles, source anchors and talk-duration budget per final slide."""
    from inventory_deck import slide_title
    target_sec = None
    if isinstance(plan.get("target_duration_seconds"), (int, float)) and plan["target_duration_seconds"] > 0:
        target_sec = float(plan["target_duration_seconds"])
    elif isinstance(plan.get("target_duration_minutes"), (int, float)) and plan["target_duration_minutes"] > 0:
        target_sec = float(plan["target_duration_minutes"]) * 60.0

    page_specs = plan.get("pages", []) if plan["mode"] == "new" else []
    appended_specs = plan.get("append_pages", []) if plan["mode"] == "edit" else []
    edit_sources = {
        item["page"]: item for item in plan.get("page_sources", [])
        if isinstance(item, dict) and type(item.get("page")) is int
    }
    retained_count = len(plan.get("order", [])) if plan["mode"] == "edit" else 0

    rows = []
    speech_total, planned_total = 0.0, 0.0
    for idx, page in enumerate(pages):
        src_page = page.get("source_page")
        if plan["mode"] == "new" and idx < len(page_specs):
            spec = page_specs[idx]
        elif plan["mode"] == "edit" and src_page is None and idx - retained_count < len(appended_specs):
            spec = appended_specs[idx - retained_count]
        else:
            spec = edit_sources.get(src_page, {})
        notes_text = page.get("notes", "")
        speech_sec = estimate_speech_seconds(notes_text)
        planned_sec = float(spec["estimated_seconds"]) if isinstance(spec.get("estimated_seconds"), (int, float)) else (speech_sec or 45.0)
        speech_total += speech_sec
        planned_total += planned_sec
        data_objs = [s["kind"] for s in page["shapes"] if s["kind"] in ("table", "chart", "pic")]
        rows.append({
            "page": page["page"],
            "source_page": src_page,
            "role": spec.get("role") or ("cover" if page["page"] == 1 else "content"),
            "title": slide_title(page),
            "data_objects": data_objs,
            "sources": spec.get("sources") or [],
            "source_note": spec.get("source_note"),
            "notes_present": bool(notes_text.strip()),
            "estimated_speech_seconds": speech_sec,
            "planned_seconds": round(planned_sec, 1),
        })

    basis = speech_total if speech_total > 0 else planned_total
    deviation, within, warnings = None, True, []
    if target_sec is not None:
        deviation = round((basis - target_sec) / target_sec, 3)
        within = abs(deviation) <= 0.25
        if not within:
            warnings.append(
                f"Estimated talk duration ({basis:.0f}s) deviates by {deviation * 100:+.0f}% from target ({target_sec:.0f}s)."
            )
    return {
        "case_id": ctx.case["case_id"],
        "audience": plan.get("audience"),
        "page_count": len(rows),
        "slides": rows,
        "time_budget": {
            "target_seconds": round(target_sec, 1) if target_sec is not None else None,
            "estimated_seconds": round(basis, 1),
            "estimated_speech_seconds": round(speech_total, 1),
            "planned_seconds": round(planned_total, 1),
            "deviation_ratio": deviation,
            "within_budget": within,
            "warnings": warnings,
        },
        "warnings": warnings,
    }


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
    from inventory_deck import scan, run_stage
    flags = sys.argv[1:] or ["--help"]
    if not {"--build", "--inspect", "--inspect-only", "--stage"}.intersection(flags):
        flags = ["--inspect", *flags]
    run_stage(1, scan, flags)
