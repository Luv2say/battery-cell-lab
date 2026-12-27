import sys; sys.dont_write_bytecode = True

import codecs
import csv
import io
import json
import re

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
        decoded = raw.decode("gb18030")
        if not re.search(r"[\u3400-\u9fff]", decoded) or decoded.encode("gb18030") != raw:
            raise ValueError("Ambiguous text encoding. Specify codec")
        return decoded, "gb18030", False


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


def correct(value, permit):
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
    if "\ufffd" in value or "\x00" in value:
        raise ValueError("Irreversible replacement character or null byte. Check the source encoding")
    return value, edits


def recover(ctx, feed, repairs):
    name = feed["source"]
    if feed.get("sheet") is not None:
        reader = xlsx_rows(ctx.source(name), feed["sheet"])
        used, bom = "xlsx", False
    elif feed.get("table") is not None:
        reader = sqlite_rows(ctx.source(name), feed["table"])
        used, bom = "sqlite", False
    else:
        text, used, bom = decode(ctx.source(name).read_bytes(), feed["codec"])
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=feed["separator"], strict=True)
    header, records = [], []
    for line, cells in enumerate(reader):
        if not cells or (line and len(cells) != len(header)):
            raise ValueError(f"{name} row {line} is empty or differs from the header width")
        normalized = []
        for pos, raw in enumerate(cells):
            restored, changes = correct(raw, feed["fix_mojibake"])
            if not line and not pos and bom:
                changes.insert(0, ("\ufeff" + raw, raw, "bom"))
            field = header[pos] if line else restored
            for before, after, cause in changes:
                repairs.append({"source": name, "row": line, "field": field,
                                "before": before, "after": after, "cause": cause})
            normalized.append(restored)
        if not line:
            header = normalized
            if any(not h for h in header) or len(header) != len(set(header)):
                raise ValueError(f"{name} has empty or duplicate repaired headers")
        else:
            if not any(normalized):
                raise ValueError(f"{name} row {line} is empty after repair")
            if normalized == header:
                raise ValueError(f"{name} row {line} repeats the header")
            records.append(dict(zip(header, normalized)))
    if not records:
        raise ValueError(f"{name} contains no usable data rows")
    return {"source": name, "codec": used, "bom": bom, "table": feed.get("sheet") or feed.get("table"),
            "header": header, "rows": records}


def date_warnings(batch, columns):
    fields = set(columns)
    if not fields:
        fields = {key for key in batch["header"] if "日期" in key or "date" in key.casefold().split("_")}
    if not fields.issubset(batch["header"]):
        raise ValueError("Date column not found")
    for line, row in enumerate(batch["rows"], 1):
        for key in sorted(fields):
            value = row[key]
            match = re.fullmatch(r"([0-9]{1,2})([./-])([0-9]{1,2})\2([0-9]{2}|[0-9]{4})(?:[ T].*)?", value)
            if match and 1 <= int(match[1]) <= 12 and 1 <= int(match[3]) <= 12 and int(match[1]) != int(match[3]):
                yield {"code": "ambiguous_date", "source": batch["source"], "row": line, "column": key,
                       "value": value, "reason": "Ambiguous day and month order. The original date is retained"}


def mend(ctx, prior):
    """Decode strings and record header, identifier, encoding and invisible character repairs."""
    repairs = []
    batches = [recover(ctx, feed, repairs) for feed in prior["feeds"]]
    lines = "".join(json.dumps(edit, ensure_ascii=False) + "\n" for edit in repairs)
    atomic(ctx.work / "repairs.jsonl", lines.encode())
    ctx.pin("repairs.jsonl")
    warnings = list(prior["warnings"])
    for batch in batches:
        warnings.extend(date_warnings(batch, prior["rules"]["date_columns"]))
    return {"batches": batches, "repairs": repairs, "warnings": warnings,
            "source_rows": sum(len(t["rows"]) for t in batches)}


if __name__ == "__main__":
    run_stage(2, mend)
