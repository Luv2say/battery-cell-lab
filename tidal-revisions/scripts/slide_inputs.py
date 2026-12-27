import sys; sys.dont_write_bytecode = True

import csv
from contextlib import closing
from itertools import islice
import json
from pathlib import Path
import re
import sqlite3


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
                with closing(sqlite3.connect(uri, uri=True)) as db:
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


_WORKORDER = {
    "target_mode": ("mode", "target_mode", "task_mode", "目标模式", "模式"),
    "page_count": ("page_count", "slide_count", "target_pages", "target_page_count",
                   "target_slide_count", "num_slides", "pages", "页数", "目标页数"),
    "audience": ("audience", "target_audience", "受众", "听众"),
    "duration": ("duration", "duration_minutes", "duration_seconds", "duration_min", "time_limit", "时长"),
    "template": ("template", "template_path", "template_file", "模板路径", "模板"),
    "constraints": ("constraints", "requirements", "restrictions", "约束", "限制"),
}


def material_sources(raw, files, read_material):
    """Locate sampling records and work orders without treating their contents as a plan."""
    aliases = {key: field for field, keys in _WORKORDER.items() for key in keys}
    materials = []
    for name in sorted(files):
        path = raw / name
        if path.suffix.lower() not in (".md", ".txt", ".json"):
            continue
        segments, metadata = [], {}
        row = {"file": name, "segments": segments, "metadata": metadata}
        materials.append(row)

        def summary(key, value):
            key = re.sub(r"(?<=[a-z])(?=[A-Z])", "_", key.strip()).lower().replace("-", "_")
            field = aliases.get(key)
            if not field or value is None or value == "":
                return
            if field == "page_count" and isinstance(value, list):
                value = len(value)
            if field == "template" and isinstance(value, dict):
                value = value.get("path") or value.get("file") or value
            if key in ("duration_minutes", "duration_seconds", "duration_min"):
                value = f"{value} {key.split('_')[1]}"
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            metadata.setdefault(field, value[:360] if isinstance(value, str) else value)

        def index_json(value, locator="$"):
            if isinstance(value, dict):
                for key, item in value.items():
                    summary(key, item)
                for key, item in value.items():
                    index_json(item, locator + "." + key)
            elif isinstance(value, list):
                for i, item in enumerate(value):
                    index_json(item, f"{locator}[{i}]")
            elif value is not None:
                segments.append({"locator": locator, "text": str(value)[:200]})

        try:
            text = read_material(path)
            row["line_count"] = len(text.splitlines())
            if path.suffix.lower() == ".json":
                index_json(json.loads(text))
            else:
                for number, line in enumerate(text.splitlines(), 1):
                    line = line.strip()
                    if not line:
                        continue
                    segments.append({"line": number, "locator": f"L{number}", "text": line[:200]})
                    match = re.match(r"^[-*#\s]*([^:：]+)[:：]\s*(.+)$", line)
                    if match:
                        summary(*match.groups())
        except (OSError, UnicodeError, ValueError, RecursionError) as exc:
            row["warning"] = str(exc)
    return materials


def normalize_pages(plan):
    """Fill missing labels from the submitted content, keeping all explicit text and measurements."""
    for number, page in enumerate(plan.get("pages", []), 1):
        if not isinstance(page, dict):
            raise ValueError("Each planned slide must be an object")
        if "notes" not in page and "speaker_notes" in page:
            page["notes"] = page["speaker_notes"]
        if page.get("notes") in ("", None):
            page.pop("notes", None)
        if isinstance(page.get("lines"), str):
            page["lines"] = page["lines"].splitlines()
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
                heading = " · ".join(map(str, table["head"]))
            page["title"] = page.get("heading") or heading or (lines[0] if lines else None) or f"Slide {number}"


if __name__ == "__main__":
    from inventory_deck import scan, run_stage
    flags = sys.argv[1:] or ["--help"]
    if not {"--build", "--inspect", "--inspect-only", "--stage"}.intersection(flags):
        flags = ["--inspect", *flags]
    run_stage(1, scan, flags)
