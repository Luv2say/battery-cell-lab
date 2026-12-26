import sys; sys.dont_write_bytecode = True

import csv
from contextlib import closing
from itertools import islice
from pathlib import Path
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
