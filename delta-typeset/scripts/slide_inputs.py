import sys; sys.dont_write_bytecode = True

import contextlib
import csv
from itertools import islice
from pathlib import Path
import sqlite3
import re


def _schema(filename, columns, sample, **metadata):
    unit_columns = [i for i, name in enumerate(columns) if name.strip().lower() in {"unit", "units", "单位"}]
    units = sorted({str(row[i]).strip() for row in sample for i in unit_columns
                    if i < len(row) and row[i] is not None and str(row[i]).strip()})
    return dict(file=filename, columns=columns, units=units, **metadata)


def tabular_sources(raw, files):
    """Inventory headers and a bounded sample of explicit units without modifying the inputs."""
    tables = []
    for filename in files:
        path = raw / filename
        ext = path.suffix.casefold()
        try:
            if ext in (".tsv", ".csv"):
                with path.open("rt", encoding="utf-8-sig", newline="") as stream:
                    rows = csv.reader(stream, delimiter="\t" if ext == ".tsv" else ",")
                    tables.append(_schema(filename, next(rows, []), islice(rows, 32)))
            elif ext in (".db", ".sqlite", ".sqlite3", ".db3"):
                uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
                with contextlib.closing(sqlite3.connect(uri, uri=True)) as db:
                    db.execute("PRAGMA trusted_schema = OFF")
                    names = db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                       "AND name NOT LIKE 'sqlite_%' ORDER BY name")
                    for (name,) in names:
                        quoted = '"' + name.replace('"', '""') + '"'
                        rows = db.execute("SELECT * FROM " + quoted + " LIMIT 32")
                        tables.append(_schema(filename, [d[0] for d in rows.description], rows, table=name))
        except (csv.Error, OSError, UnicodeError, sqlite3.Error) as exc:
            tables.append({"file": filename, "warning": str(exc), "columns": []})
    return tables


# Keep the matched spelling, precision, sign and exponent, including Unicode
# superscripts. These are locators for review, never inferred measurements.
_NUMBER = (r"[+−-]?(?:\d+(?:[.,]\d+)?|\.\d+)"
           r"(?:[⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹]+|\^\{?[+−-]?\d+\}?|[eE][+−-]?\d+|"
           r"\s*[×x]\s*10(?:\^?[+−-]?\d+|[⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹]+))?")
_POWER = r"(?:\^?\{?[−+-]?\d+\}?|[⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹]+)?"
_UNIT = (r"(?:[μµunkcdmMGK]?mol|[μµunkcdmMGK]?[gmLsWJVA]|[kMh]?Pa|Hz|ppm|ppb|ppt|"
         r"NTU|FNU|PSU|CFU|MPN|dB|min|sec|day[s]?|yr|year[s]?|ha|hr|h|d|t|K|°[CF]|℃|%|‰|"
         r"立方米|平方米|毫米|厘米|千米|米|秒|分钟|小时|毫克|微克|克|升|吨|天|年)")
_MEASURE = re.compile(
    rf"(?<![\d.]){_NUMBER}(?:\s*±\s*{_NUMBER})?\s*{_UNIT}{_POWER}"
    rf"(?:(?:\s*[·⋅*/⁄]\s*|\s+){_UNIT}{_POWER})*(?![A-Za-z])", re.I)
_CAPTION = re.compile(r"^(?:fig(?:ure)?s?\.?|tables?|图|表)\s*(?:[A-Z]?\d+|[一二三四五六七八九十]+)", re.I)
_TEX_HEADING = re.compile(r"\\(title|chapter|section|subsection|subsubsection|caption)\*?\s*\{(.+?)\}\s*$")


def measurements(text):
    return [match.group() for match in _MEASURE.finditer(text)]


def contains_unit(text):
    """Recognize unit-bearing headings even when the values appear only in notes."""
    return bool(re.search(rf"(?<![A-Za-z]){_UNIT}{_POWER}(?![A-Za-z])", text, re.I))


def _paper_pages(path, info):
    if path.suffix.lower() == ".pdf":
        with contextlib.redirect_stdout(sys.stderr):
            try:
                import pymupdf
            except ImportError:
                import fitz as pymupdf
        with pymupdf.open(str(path)) as pdf:
            info["page_count"] = len(pdf)
            if pdf.metadata and pdf.metadata.get("title"):
                info["title"] = pdf.metadata["title"]
            for level, title, page in pdf.get_toc():
                if page > 0:
                    info["headings"].append(dict(page=page, level=level, text=title))
            # A paper without a PDF outline often has identifiable section heads
            # larger than its body text. Weight sizes by actual character counts.
            for page in pdf:
                rows, weights = [], {}
                for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
                    for line in block.get("lines", []):
                        spans = line["spans"]
                        value = "".join(span["text"] for span in spans).strip()
                        if not value:
                            continue
                        size = round(max(span["size"] for span in spans), 1)
                        rows.append((value, size))
                        weights[size] = weights.get(size, 0) + len(value)
                body = max(weights, key=weights.get, default=0)
                sizes = sorted((size for size in weights if size > body * 1.10), reverse=True)
                for index, (text, size) in enumerate(rows):
                    level = sizes.index(size) + 1 if size in sizes and len(text) <= 180 else None
                    if page.number == 0 and index == 0 and size >= 15 and size == max(weights) and len(text) <= 180:
                        level = 1
                    yield page.number + 1, text, level
    else:
        raw = path.read_bytes()
        encoding = ("utf-32" if raw.startswith((b"\xff\xfe\0\0", b"\0\0\xfe\xff"))
                    else "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        pages = re.split(r"\f|\\(?:newpage|clearpage)\b", raw.decode(encoding))
        info.update(page_count=len(pages), pagination="logical")
        for page, body in enumerate(pages, 1):
            for line in body.splitlines():
                yield page, line.strip(), None


def document_sources(raw, files):
    """Index bounded examples from research papers. Never execute TeX or external links."""
    documents = []
    for name in files:
        path = raw / name
        if path.suffix.lower() not in (".pdf", ".md", ".txt", ".tex"):
            continue
        info = dict(file=name, page_count=0, headings=[], captions=[], measurements=[])
        documents.append(info)
        seen = set()
        try:
            for page, text, level in _paper_pages(path, info):
                if not text:
                    continue
                markdown = re.match(r"^(#{1,6})\s+(.+)", text)
                tex = _TEX_HEADING.search(text)
                if markdown:
                    level, text = len(markdown[1]), markdown[2]
                elif tex:
                    level = {"title": 1, "chapter": 1, "section": 2, "subsection": 3,
                             "subsubsection": 4}.get(tex[1])
                    text = tex[2]
                elif re.match(r"^\d+(?:\.\d+)*\.?\s+[A-Z\u4e00-\u9fff]", text) and len(text) < 120:
                    level = text.split()[0].rstrip(".").count(".") + 1
                elif re.match(r"^第[一二三四五六七八九十百0-9]+[章节]", text) and len(text) <= 80:
                    level = 1 if "章" in text[:10] else 2
                if _CAPTION.match(text) or (tex and tex[1] == "caption"):
                    info["captions"].append(dict(page=page, text=text[:500]))
                elif level:
                    if not seen:
                        seen.update((item["page"], item["text"]) for item in info["headings"])
                    if (page, text[:250]) not in seen:
                        info["headings"].append(dict(page=page, level=level, text=text[:250]))
                        seen.add((page, text[:250]))
                quota = 64 - len(info["measurements"])
                if quota:
                    for match in islice(_MEASURE.finditer(text), quota):
                        context = text[max(0, match.start() - 100):match.end() + 100]
                        info["measurements"].append(dict(page=page, text=match.group(), context=context))
            if info["headings"]:
                info.setdefault("title", info["headings"][0]["text"])
        except (OSError, ValueError, RuntimeError, ImportError) as exc:
            info["warning"] = str(exc)
    return documents


def normalize_pages(plan):
    """Fill missing labels and auto-paginate oversized manual tables (>11 rows) or body text (>5 lines)."""
    warnings = []
    raw_pages = plan.get("pages", [])
    if not isinstance(raw_pages, list):
        return warnings
    expanded, origins = [], []
    for number, page in enumerate(raw_pages, 1):
        if not isinstance(page, dict):
            raise ValueError("Each planned slide must be an object")
        page = dict(page)
        if "notes" not in page and "speaker_notes" in page:
            page["notes"] = page["speaker_notes"]
        if page.get("notes") in ("", None):
            page.pop("notes", None)
        if isinstance(page.get("lines"), str):
            page["lines"] = [ln for ln in page["lines"].splitlines() if ln.strip()]
        chart = page.get("chart", {})
        if isinstance(chart, dict) and chart:
            if "categories" not in chart and "labels" in chart:
                chart["categories"] = chart["labels"]
            if "series" not in chart and "values" in chart:
                chart["series"] = [{"name": chart.get("name") or chart.get("metric") or chart.get("unit")
                                     or chart.get("title") or "Value", "values": chart["values"]}]
        if not page.get("title"):
            lines = page.get("lines") or []
            table = page.get("table", {})
            heading = chart.get("title") or chart.get("name") or chart.get("metric") if isinstance(chart, dict) else None
            if not heading and isinstance(table, dict) and table.get("head"):
                labels = (" ".join(str(value).split()) for value in table["head"])
                heading = " · ".join(label for label in labels if label)
            page["title"] = page.get("heading") or heading or (lines[0] if lines else None) or f"Slide {number}"
        title = page["title"]
        lines = list(page["lines"]) if isinstance(page.get("lines"), list) else None
        table = page.get("table")
        max_rows, max_lines = 11, 5
        if isinstance(table, dict) and isinstance(table.get("head"), list) and len(table["head"]) > 8:
            warnings.append(
                f"Slide '{title}' has {len(table['head'])} table columns (>8); applied scaled table fitting."
            )
        if (isinstance(table, dict) and isinstance(table.get("body"), list)
                and len(table["body"]) > max_rows):
            body = table["body"]
            chunks = [body[i:i + max_rows] for i in range(0, len(body), max_rows)]
            total_parts = len(chunks)
            warnings.append(
                f"Auto-paginated table on '{title}' ({len(body)} rows) across {total_parts} slides."
            )
            first_lines = lines[:max_lines] if lines is not None else None
            extra_lines = lines[max_lines:] if (lines is not None and len(lines) > max_lines) else []
            for idx, chunk in enumerate(chunks, 1):
                sub = {k: v for k, v in page.items() if k not in ("table", "lines")}
                sub["title"] = title if idx == 1 else f"{title} ({idx}/{total_parts})"
                sub["table"] = {**table, "body": chunk}
                if idx == 1 and first_lines is not None:
                    sub["lines"] = first_lines
                expanded.append(sub)
            if extra_lines:
                line_chunks = [extra_lines[i:i + max_lines] for i in range(0, len(extra_lines), max_lines)]
                warnings.append(
                    f"Auto-paginated {len(lines)} body lines on '{title}' across {1 + len(line_chunks)} slides."
                )
                for idx, chunk in enumerate(line_chunks, 1):
                    sub = {k: v for k, v in page.items() if k not in ("table", "picture", "chart", "exhibits", "lines")}
                    sub["title"] = f"{title} (notes {idx})"
                    sub["lines"] = chunk
                    expanded.append(sub)
        elif lines is not None and len(lines) > max_lines:
            chunks = [lines[i:i + max_lines] for i in range(0, len(lines), max_lines)]
            total_parts = len(chunks)
            warnings.append(
                f"Auto-paginated {len(lines)} body lines on '{title}' across {total_parts} slides."
            )
            for idx, chunk in enumerate(chunks, 1):
                if idx == 1:
                    sub = dict(page, lines=chunk)
                else:
                    sub = {k: v for k, v in page.items() if k not in ("table", "picture", "chart", "exhibits", "lines")}
                    sub["title"] = f"{title} ({idx}/{total_parts})"
                    sub["lines"] = chunk
                expanded.append(sub)
        else:
            expanded.append(page)
        origins.extend([number - 1] * (len(expanded) - len(origins)))
    plan["pages"] = expanded
    plan["page_origins"] = origins
    return warnings


if __name__ == "__main__":
    from map_frame import survey, run_stage
    flags = sys.argv[1:] or ["--help"]
    if not {"--build", "--inspect", "--inspect-only", "--stage"}.intersection(flags):
        flags = ["--inspect", *flags]
    run_stage(1, survey, flags)
