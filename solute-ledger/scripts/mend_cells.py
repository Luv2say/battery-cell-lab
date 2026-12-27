import sys; sys.dont_write_bytecode = True

import codecs
import csv
import io
import json
import re
from collections import Counter
from datetime import date, datetime

from index_batches import atomic, run_stage, sqlite_rows, xlsx_rows


SIGNATURES = ((codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be"),
              (codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"),
              (codecs.BOM_UTF16_BE, "utf-16-be"))
INVISIBLE = dict.fromkeys(map(ord, "\ufeff\u200b\u200c\u200d\u2060"))
DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
FULLWIDTH = dict(zip("．＋－＜＞＝，\u3000", ".+-<>=, "))
CONTINUATION = r"[\u0080-\u00bf€‚ƒ„…†‡ˆ‰Š‹ŒŽ‘’“”•–—˜™š›œžŸ]"
CORRUPT = re.compile(r"[\u00c2-\u00df]" + CONTINUATION
                     + r"|[\u00e0-\u00ef]" + CONTINUATION + "{2}"
                     + r"|[\u00f0-\u00f4]" + CONTINUATION + "{3}")


def decode(raw, choice):
    requested = None if choice == "auto" else codecs.lookup(choice).name
    if requested == "utf-8-sig":
        requested = "utf-8"
    for sig, codec in SIGNATURES:
        if raw.startswith(sig):
            if requested and requested not in (codec, codec.rsplit("-", 1)[0]):
                raise ValueError("The BOM conflicts with the declared encoding")
            return raw[len(sig):].decode(codec), codec, True
    if requested:
        return raw.decode(requested), requested, False
    try:
        return raw.decode("utf-8"), "utf-8", False
    except UnicodeDecodeError:
        pass
    try:
        decoded = raw.decode("gb18030")
        # Western unit pairs such as degree + C can themselves round-trip as one rare Han glyph.
        han = re.finditer(r"[\u3400-\u9fff]", decoded)
        if decoded.encode("gb18030") == raw and any(
                not re.fullmatch(rb"\xb0[CF]|\xb5[gGmMlLsSW]", m[0].encode("gb18030")) for m in han):
            return decoded, "gb18030", False
    except UnicodeError:
        pass
    if re.search(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", raw):
        raise ValueError("Control characters in a single-byte source. Check the source encoding")
    try:
        return raw.decode("cp1252"), "cp1252", False
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1", False


def undo_fragment(fragment):
    piece = fragment.group()
    for legacy in ("cp1252", "latin-1"):
        try:
            plain = piece.encode(legacy).decode("utf-8")
            if plain.encode().decode(legacy) == piece and not any(ord(ch) < 32 for ch in plain):
                return plain
        except UnicodeError:
            continue
    return piece


def correct(value, permit, allow_replacement_char=False):
    edits = []
    def replace(after, reason):
        nonlocal value
        if value != after:
            edits.append((value, after, reason))
            value = after
    if permit:
        replace(CORRUPT.sub(undo_fragment, value), "redecode")
    replace(value.translate(INVISIBLE), "invisible")
    replace(value.translate(DIGITS), "digits")
    for pos, symbol in enumerate(value):
        if symbol in FULLWIDTH:
            replace(value[:pos] + FULLWIDTH[symbol] + value[pos + 1:], "fullwidth")
    replace(value.strip(), "trim")
    if ("\ufffd" in value and not allow_replacement_char) or "\x00" in value:
        raise ValueError("Irreversible replacement character or null byte. Check the source encoding")
    return value, edits


FOOTERS = ("Note:", "Notes:", "Source:", "Sources:", "注：", "注:", "备注：", "来源：", "数据来源：")
SKIP_FIELDS = ["source", "source_table", "raw_line", "reason", "raw_content"]


def header_offset(rows, requested, skip_blank_rows=False, workbook=False):
    """Infer a leading title block only when explicitly requested by the feed or inspection."""
    if requested != "auto":
        offset = requested
        if skip_blank_rows:
            while offset < len(rows) and not any(c.translate(INVISIBLE).strip() for c in rows[offset]):
                offset += 1
        # A single title cell often precedes the real XLSX columns after a sheet break.
        if not (workbook and skip_blank_rows and not requested and offset < len(rows)
                and sum(bool(c.strip()) for c in rows[offset]) == 1):
            return offset
    sample = [(i, [c.translate(INVISIBLE).strip() for c in row]) for i, row in enumerate(rows[:256])
              if any(c.translate(INVISIBLE).strip() for c in row)]
    candidates = [(i, r) for i, r in sample if len(r) >= 2 and all(r) and len(set(r)) == len(r)]
    if not candidates:
        return sample[0][0] if sample else 0
    counts = Counter(len(r) for i, r in sample)
    def score(candidate):
        i, cells = candidate
        labels = sum(bool(re.search(r"[^\W\d_]", c)) for c in cells)
        return (labels == len(cells), min(3, counts[len(cells)]), labels / len(cells), -i)
    return max(candidates, key=score)[0]


def footer_match(cells, prefixes):
    first = next((c.strip() for c in cells if c.strip()), "")
    return next((p for p in prefixes if first.casefold().startswith(p.casefold())), None)


def probe_rows(rows):
    """Return the inferred header position, minimum feed exceptions and unedited sample records."""
    start = header_offset(rows, "auto")
    options = {"skip_preamble_rows": start} if start else {}
    if not rows:
        return start, options, []
    header = [correct(c, True, True)[0] for c in rows[start]]
    data = []
    for row in rows[start + 1:]:
        if not any(c.translate(INVISIBLE).strip() for c in row):
            options["skip_blank_rows"] = True
        elif (prefix := footer_match(row, FOOTERS)):
            prefixes = options.setdefault("skip_footer_prefixes", [])
            if prefix not in prefixes:
                prefixes.append(prefix)
        elif len(row) != len(header):
            options["ragged_rows"] = "quarantine"
        else:
            restored = [correct(c, True, True)[0] for c in row]
            if restored == header:
                options["skip_repeated_headers"] = True
                continue
            if any("\ufffd" in c for c in restored):
                options["allow_replacement_char"] = True
            data.append(row)
    if any(not any(c.translate(INVISIBLE).strip() for c in row) for row in rows[:start]):
        options["skip_blank_rows"] = True
    return start, options, data


MONTHS = {label: i for i, name in enumerate(
    "january february march april may june july august september october november december".split(), 1)
          for label in (name, name[:3])}


def date_fields(header, declared):
    fields = set(declared) or {key for key in header if "日期" in key or "时间" in key or
                              re.search(r"(?:^|[\W_])(?:date|datetime|timestamp)(?:$|[\W_])", key, re.I)}
    if not fields.issubset(header):
        raise ValueError("Date column not found")
    return fields


def iso_date(text):
    """Normalize only explicit calendar dates. Never infer a time zone or ambiguous month."""
    year_first = re.fullmatch(r"([0-9]{4})([./-])([0-9]{1,2})\2([0-9]{1,2})"
                              r"(?:[ T]([0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?"
                              r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?))?", text)
    day_first = re.fullmatch(r"([0-9]{1,2})[- ]([A-Za-z]{3,9})[- ]([0-9]{4})", text)
    month_first = re.fullmatch(r"([A-Za-z]{3,9}) ([0-9]{1,2}),? ([0-9]{4})", text)
    numeric = re.fullmatch(r"([0-9]{1,2})([./-])([0-9]{1,2})\2([0-9]{4})", text)
    try:
        if year_first:
            day = date(int(year_first[1]), int(year_first[3]), int(year_first[4])).isoformat()
            if not year_first[5]:
                return day
            stamp = day + "T" + year_first[5].replace("Z", "+00:00")
            # Pad only for parsing on Python 3.9. Keep the source precision in the output.
            datetime.fromisoformat(re.sub(r"\.([0-9]+)", lambda m: "." + m[1].ljust(6, "0"), stamp))
            return stamp
        if day_first or month_first:
            m = day_first or month_first
            month, day = (m[2], m[1]) if day_first else (m[1], m[2])
            return date(int(m[3]), MONTHS[month.casefold()], int(day)).isoformat()
        if numeric:
            a, b = int(numeric[1]), int(numeric[3])
            if a == b or max(a, b) > 12:
                return date(int(numeric[4]), min(a, b), max(a, b)).isoformat()
    except (ValueError, KeyError):
        pass
    return text


GROUPED = re.compile(r"(?<![0-9.,Ee])(?<![Ee][+-])([0-9]{1,3}(?:,[0-9]{3})+)(?![0-9,])")
ENDPOINT = r"[+-]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]*)?(?:[Ee][+-]?[0-9]+)?"


def ungroup_numbers(text):
    """Strip verified grouping commas only in measurement fields, never in identifiers."""
    if "," not in text:
        return text
    if text.startswith("["):
        # Keep the interval delimiter even when the upper endpoint has three digits.
        m = re.fullmatch(rf"(\[\s*)({ENDPOINT})(\s*,\s*)({ENDPOINT})(\s*\].*)", text)
        if not m:
            return text
        return m[1] + m[2].replace(",", "") + m[3] + m[4].replace(",", "") + m[5]
    return GROUPED.sub(lambda m: m[1].replace(",", ""), text)


def numeric_fields(rules):
    if rules["long"]:
        return {rules["long"]["amount"]}
    return {spec.get("column", label) for label, spec in rules["measures"].items()}


def encoding_warning(name, codec):
    return {"source": name, "code": "encoding_fallback", "codec": codec,
            "reason": "Used a Western single-byte encoding after UTF-8 and GB18030 checks"}


def delimited_records(text, separator):
    # csv.reader can span several physical lines. Preserve their exact quoting in skipped_rows.csv.
    physical = io.StringIO(text, newline="").readlines()
    reader = csv.reader(physical, strict=True, delimiter=separator)
    start = 0
    for row in reader:
        yield row, start + 1, "".join(physical[start:reader.line_num]).rstrip("\r\n")
        start = reader.line_num


def recover(ctx, feed, repairs, rules, warnings, skipped):
    name, table = feed["source"], feed.get("sheet") or feed.get("table")
    prefix = feed.get("skip_preamble_rows", 0)
    mode = feed.get("ragged_rows", "error")
    allow_bad = feed.get("allow_replacement_char", False)
    skip_blank = feed.get("skip_blank_rows", False)
    path = ctx.source(name)
    if feed.get("sheet") is not None:
        rows = xlsx_rows(path, table, skip_blank_rows=skip_blank, skip_preamble_rows=prefix,
                         allow_cached_formulas=feed.get("allow_cached_formulas", False),
                         warnings=warnings, ragged_rows=mode, source=name)
        used, bom = "xlsx", False
    elif feed.get("table") is not None:
        rows = sqlite_rows(path, table)
        used, bom = "sqlite", False
    else:
        text, used, bom = decode(path.read_bytes(), feed["codec"])
        if feed["codec"] == "auto" and used in {"cp1252", "latin-1"}:
            warnings.append(encoding_warning(name, used))
        raw = list(delimited_records(text, feed["separator"]))
        rows = [row for row, _, _ in raw]
    start = header_offset(rows, prefix, skip_blank, used == "xlsx")
    header, records, indices = [], [], []
    numerics = numeric_fields(rules)
    fields = set()
    skipped_before = len(skipped)
    for index, cells in enumerate(rows):
        raw_line = index + 1 if table else raw[index][1]
        location = dict(source=name, source_table=table or "", raw_line=raw_line)
        reason = ""
        if index < start:
            reason = "blank" if skip_blank and not any(c.translate(INVISIBLE).strip() for c in cells) else "preamble"
        elif index > start:
            if skip_blank and not any(c.translate(INVISIBLE).strip() for c in cells):
                reason = "blank"
            elif footer_match(cells, feed.get("skip_footer_prefixes", [])):
                reason = "footer"
            elif len(cells) != len(header):
                if mode == "quarantine" or (mode == "pad" and len(cells) > len(header)):
                    reason = "ragged"
                elif mode != "pad":
                    raise ValueError(f"{name} row {raw_line} is empty or differs from the header width")
            elif feed.get("skip_repeated_headers") and [
                    correct(c, feed["fix_mojibake"], allow_bad)[0] for c in cells] == header:
                reason = "repeated_header"
        if reason:
            content = json.dumps(cells, ensure_ascii=False) if table else raw[index][2]
            if not index and bom:
                content = "\ufeff" + content
            skipped.append({**location, "reason": reason, "raw_content": content})
            continue
        line = len(records) + 1 if index > start else 0
        normalized = []
        width = len(cells) if not line else len(header)
        if len(cells) < width:
            warnings.append({**location, "row": line, "code": "ragged_pad",
                             "reason": "Padded missing trailing columns with empty strings",
                             "columns": header[len(cells):]})
        for pos in range(width):
            value = cells[pos] if pos < len(cells) else ""
            restored, changes = correct(value, feed["fix_mojibake"], bool(line and allow_bad))
            if not index and not pos and bom:
                changes.insert(0, ("\ufeff" + value, value, "bom"))
            field = header[pos] if line else restored
            if pos >= len(cells):
                changes.append(("", "", "ragged_pad"))
            if re.search(r"[\x80-\x9f\ufffd]", restored):
                warnings.append({**location, "row": line, "column": field, "code": "encoding_corrupt",
                                 "reason": ("Corrupt reading isolated without imputation" if field in numerics
                                            else "Replacement or control character retained in the source text")})
            elif line and field in fields and rules.get("normalize_dates"):
                stamp = iso_date(restored)
                if stamp != restored:
                    changes.append((restored, stamp, "normalize_date"))
                    restored = stamp
            elif line and field in numerics:
                amount = ungroup_numbers(restored)
                if amount != restored:
                    changes.append((restored, amount, "thousands_separator"))
                    restored = amount
            for before, after, cause in changes:
                edit = {**location, "row": line, "field": field,
                        "before": before, "after": after, "cause": cause}
                if cause == "ragged_pad":
                    edit["absent"] = True
                repairs.append(edit)
            normalized.append(restored)
        if not line:
            header = normalized
            if not header or any(not h for h in header) or len(header) != len(set(header)):
                raise ValueError(f"{name} has empty or duplicate repaired headers")
            fields = date_fields(header, rules["date_columns"])
        else:
            if not any(normalized):
                raise ValueError(f"{name} row {raw_line} is empty after repair")
            if normalized == header:
                raise ValueError(f"{name} row {raw_line} repeats the header")
            records.append(dict(zip(header, normalized)))
            indices.append(raw_line)
    if not records:
        raise ValueError(f"{name} contains no usable data rows")
    return {"source": name, "codec": used, "bom": bom, "table": table, "header": header,
            "rows": records, "raw_lines": indices,
            "raw_balance": dict(raw_file_lines=len(rows), header_lines=1, data_rows=len(records),
                                skipped_rows=len(skipped) - skipped_before)}


def date_warnings(batch, columns):
    fields = date_fields(batch["header"], columns)
    for line, row in enumerate(batch["rows"], 1):
        for key in sorted(fields):
            value = row[key]
            match = re.fullmatch(r"([0-9]{1,2})([./-])([0-9]{1,2})\2([0-9]{2}|[0-9]{4})(?:[ T].*)?", value)
            if match and 1 <= int(match[1]) <= 12 and 1 <= int(match[3]) <= 12 and int(match[1]) != int(match[3]):
                yield {"code": "ambiguous_date", "source": batch["source"], "source_table": batch["table"] or "",
                       "row": line, "raw_line": batch["raw_lines"][line - 1], "column": key,
                       "value": value, "reason": "Ambiguous day and month order. The original date is retained"}


def mend(ctx, prior):
    """Decode strings and record header, identifier, encoding and invisible character repairs."""
    repairs, skipped, warnings = [], [], list(prior["warnings"])
    batches = [recover(ctx, feed, repairs, prior["rules"], warnings, skipped) for feed in prior["feeds"]]
    sink = io.StringIO(newline="")
    writer = csv.DictWriter(sink, fieldnames=SKIP_FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(skipped)
    atomic(ctx.work / "skipped_rows.csv", sink.getvalue().encode())
    ctx.pin("skipped_rows.csv")
    lines = "".join(json.dumps(edit, ensure_ascii=False) + "\n" for edit in repairs)
    atomic(ctx.work / "repairs.jsonl", lines.encode())
    ctx.pin("repairs.jsonl")
    for batch in batches:
        warnings.extend(date_warnings(batch, prior["rules"]["date_columns"]))
    totals = {key: sum(b["raw_balance"][key] for b in batches) for key in batches[0]["raw_balance"]}
    return {"batches": batches, "repairs": repairs, "warnings": warnings, "raw_balance": totals,
            "source_rows": sum(len(t["rows"]) for t in batches)}


if __name__ == "__main__":
    run_stage(2, mend)
