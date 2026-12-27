import sys; sys.dont_write_bytecode = True
"""Freeze requested editions, including a lossless one- or two-line arrangement."""

import json
import math
import re
import unicodedata
from collections import Counter

from survey_art import (PROTECTION_KEYS, _protect, atomic, edition_settings, language_order, load,
                        native_name, run_stage, save)


HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
ENGLISH = re.compile(r"[A-Za-z]{2,}")
RASTER_SUFFIXES = (".png", ".jpg", ".jpeg")
SCIENCE = re.compile(
    r"[A-Za-z0-9]*[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ₀-₉₊₋₌₍₎][A-Za-z0-9⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ₀-₉₊₋₌₍₎]*"
    r"|°[CF]|[\u0370-\u03ff\u1f00-\u1fffµ±−≈≤≥<>‰%]"
)
NUMBER = r"[+−-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+−-]?[0-9]+)?"
UNIT = (
    r"(?:[cnumµμkM]?(?:mol|g|L|m|Pa|S|W|Hz|J)|°[CF]|K|ppm|ppb|NTU|min|h|s|d|yr|%|‰)"
    r"(?:[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]+)?(?:[·/ ](?:[cmnuµμk]?(?:mol|g|L|m)|s|h|d|yr)"
    r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]*)*"
)
MAGNITUDE = (NUMBER + r"(?:\s*±\s*" + NUMBER + r")?"
             r"(?:\s*[×·]\s*10)?(?:[⁺⁻]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+)?")
MEASUREMENT = re.compile(r"(?<![A-Za-z0-9.])" + MAGNITUDE + r"\s*" + UNIT + r"(?![a-zA-Z])")
UNITS = re.compile(r"(?<![a-zA-Z])" + UNIT + r"(?![a-zA-Z])")
QUANTITIES = re.compile(r"(?<![A-Za-z0-9.])" + NUMBER)
# These equivalents are used only to check submitted translations, never to generate one.
QUALIFIERS = (
    ("relative", "相对"), ("absolute", "绝对"), ("normalized", "normalised", "归一化"),
    ("significant", "significantly", "显著"), ("approximately", "about", "约", "大约"),
    ("dissolved", "溶解", "溶解态"), ("particulate", "颗粒", "颗粒态"),
    ("total", "总"), ("mean", "average", "平均"), ("median", "中位数"),
    ("estimated", "估算", "估计"), ("observed", "观测", "实测"),
    ("predicted", "预测"), ("adjusted", "校正", "调整"), ("unadjusted", "未校正"),
    ("apparent", "表观"), ("net", "净"), ("cumulative", "累积", "累计"),
    ("maximum", "最大"), ("minimum", "最小"), ("not", "不", "未"),
    ("dry weight", "干重"), ("wet weight", "湿重"), ("below", "低于"), ("above", "高于"),
)


def phrases(value, field):
    if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() for x in value):
        raise ValueError(f"{field} requires a list of nonempty strings")
    return value


def count_phrase(text, phrase):
    if HAN.search(phrase):
        return text.count(phrase)
    return len(re.findall(r"(?<![A-Za-z])" + re.escape(phrase) + r"(?![A-Za-z])", text, re.I))


def formula_key(value):
    """Compare repair notation only. Never normalize a stored, printed or rendered target."""
    text = unicodedata.normalize("NFKC", value).replace("℃", "°C").replace("µ", "μ").replace("−", "-").replace("×", "x")
    text = re.sub(r"[\^_]\{?([+-]?\d+)\}?", r"\1", text)
    text = re.sub(r"(?<![A-Za-z])u(?=(?:mol|g|m|L|S|M|A|V|W|Pa)\b)", "μ", text)
    return re.sub(r"\s+", "", text).replace("<=", "≤").replace(">=", "≥").replace("+/-", "±")


def keep_meaning(record, original, target, translated, glossary, *, formula=False):
    """Treat explicit corrections as simultaneous, so A→B and B→C cannot cascade."""
    protected = phrases(record.get("protect", []), "protect") + phrases(
        record.get("protected", []), "protected")
    for item in protected:
        if target.count(item) < max(1, original.count(item)):
            raise ValueError(f"Missing or altered protected phrase {item!r}")
    changes = record.get("allow_changes", {})
    if not isinstance(changes, dict):
        raise ValueError("allow_changes must map original fragments to authorized replacements")
    for old, new in changes.items():
        if not isinstance(old, str) or not old.strip() or old not in original:
            raise ValueError("allow_changes must refer to source text")
        if not isinstance(new, str) or new not in target:
            raise ValueError("allow_changes must match the target text")
    if not target:
        return protected
    source_words = original
    if changes:
        pattern = "|".join(re.escape(key) for key in sorted(changes, key=len, reverse=True))
        original = re.sub(pattern, lambda m: changes[m.group()], original)
    if record.get("override_protected") is True:
        # An explicitly relabelled isotope may itself contain scientific glyphs.
        # Keep checking every other symbol, value and unit on that row.
        for word in record.get("scoped_overrides", []):
            original = re.sub(term_pattern(word), "", original, count=1)
    if formula and formula_key(original) == formula_key(target):
        scripts = re.compile(r"[₀-₉⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]")
        if not (Counter(scripts.findall(original)) - Counter(scripts.findall(target))):
            original = target
    for pattern in (SCIENCE, QUANTITIES, UNITS):
        missing = Counter(pattern.findall(original)) - Counter(pattern.findall(target))
        if missing:
            raise ValueError(f"Unapproved change to a symbol, number or unit {list(missing)}")
    for synonyms in QUALIFIERS:
        for term in synonyms:
            required = max(count_phrase(source_words, term), count_phrase(original, term))
            if required and count_phrase(target, term) < required:
                if translated and any(count_phrase(target, alt) >= required for alt in synonyms):
                    continue
                if translated and any(count_phrase(old, term) >= required and old in source_words
                                      and new in target for old, new in glossary.items()):
                    continue
                raise ValueError(f"Missing scientific qualifier {term!r}")
    return protected


def width(line):
    """Approximate advances in em without requiring the rendering machine's font."""
    total = 0.0
    for char in line:
        if unicodedata.combining(char):
            continue
        if unicodedata.east_asian_width(char) in ("W", "F"):
            total += 1.0
        elif char in " ilIj.,:;'!|":
            total += 0.32
        elif char in "MWmw@%":
            total += 0.91
        else:
            total += 0.68 if char.isupper() else 0.57
    return total


def split_lines(text, box, size, atoms, *, force_two=False, keep_line=False):
    if not text:
        return [], ""
    # Without pixel coordinates, suggest a balanced break after about 36 characters.
    # A long protected identifier must remain intact even if it exceeds that target.
    room = (box[2] - box[0]) / size if box is not None else math.inf
    height = (box[3] - box[1]) / size if box is not None else math.inf
    if height < 1:
        raise ValueError("Box height is smaller than the requested font")
    flat = text.replace("\n", " ")
    blocked = set()
    for match in MEASUREMENT.finditer(flat):
        blocked.update(range(match.start() + 1, match.end()))
    for atom in atoms:
        if atom not in text:
            raise ValueError(f"The target lacks the indivisible phrase {atom!r}")
        for match in re.finditer(re.escape(atom), text):
            blocked.update(range(match.start() + 1, match.end()))
    if "\n" not in text and not force_two and (keep_line or (len(text) <= 36 if box is None else width(text) <= room)):
        return [text], ""
    if height < 2.25:
        raise ValueError("Two lines require at least 2.25 font heights")
    if "\n" in text:
        lines = text.split("\n")
        if (len(lines) != 2 or text.index("\n") in blocked or re.search(
                r"[A-Za-z0-9₀-₉]\n(?:[₀-₉⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]|[A-Z][a-z]?[₀-₉])"
                r"|[₀-₉⁰¹²³⁴⁵⁶⁷⁸⁹]\n[A-Z](?=[₀-₉]|\s|$)", text) or
                any(not line.strip() or width(line) > room for line in lines)):
            raise ValueError("The requested line break splits a phrase or exceeds the width or line budget")
        return lines, "\n"
    choices = []
    for pos in range(1, len(text)):
        if pos in blocked:
            continue
        joiner = " " if text[pos] == " " else ""
        if not joiner and not HAN.search(text[pos - 1:pos + 1]):
            continue
        left, right = text[:pos], text[pos + len(joiner):]
        if not left.strip() or not right.strip() or left[-1].isspace() or right[0].isspace():
            continue
        if left[-1] in "（([【“《" or right[0] in "）)]】”，。；：、,.!?》":
            continue
        a, b = width(left), width(right)
        if max(a, b) <= room:
            overflow = max(0, len(left) - 36, len(right) - 36) if box is None else 0
            # Prefer clause boundaries and keep an article or preposition with its object.
            penalty = 0 if (left[-1] in ",:;，：；" or re.match(
                r"(?i)(?:and|for|in|at|from|with|along|under|across|of)\b|(?:与|及|在|基于)", right)) else 1.5
            if re.search(r"(?i)\b(?:a|an|the|and|for|in|at|of|with|to)$", left):
                penalty += 3
            choices.append(((overflow, max(a, b) + penalty, abs(a - b)), [left, right], joiner))
    if not choices:
        if box is None:
            return [text], ""
        raise ValueError("Two lines cannot accommodate the protected phrases")
    _, lines, joiner = min(choices, key=lambda choice: choice[0])
    return lines, joiner


def numeric(x):
    return type(x) in (int, float) and math.isfinite(x)


SCIENCE_TOKENS = {
    "ph", "pka", "pkb", "eh", "mv", "db", "kpa", "hpa", "mpa", "gpa", "pa",
    "mg", "ug", "ng", "kg", "pg", "fg", "mol", "mmol", "umol", "nmol", "kmol",
    "km", "cm", "mm", "um", "nm", "pm", "ml", "ul", "nl", "dl", "cl",
    "yr", "hr", "min", "max", "sec", "ms", "ns", "hz", "khz", "mhz", "ghz",
    "ppm", "ppb", "ppt", "ntu", "psu", "wt", "vol", "vs", "log", "ln", "exp",
    "sin", "cos", "tan", "sd", "se", "cv", "iqr", "ci", "df", "na", "nd", "lod", "loq",
    "na", "cl", "ca", "mg", "fe", "cu", "zn", "mn", "pb", "cd", "as", "hg", "se",
    "al", "si", "he", "li", "be", "ne", "ar", "cr", "co", "ni", "br", "sr", "ba",
    "ag", "au", "pt", "ti", "sn", "sb", "bi", "ra", "th", "rn", "ch", "nh", "no", "po", "so",
}
ACRONYM_TOKEN = re.compile(r"^[A-Z]{2,}[a-z0-9]*(?:[-/][A-Za-z0-9]+)*$|^[A-Z][0-9]+(?:[-_][A-Za-z0-9]+)*$")


def is_scientific_latin(text):
    """Identify valid scientific acronyms, chemical formulas, units, and station codes."""
    if not text or not text.strip():
        return False
    tokens = [tok for tok in re.split(r"[\s()\[\]{},:;=/·×±−+\-<>≤≥≈°℃‰%]+", text.strip()) if tok]
    if not tokens:
        return False
    for tok in tokens:
        stripped = re.sub(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ₀-₉₊₋₌₍₎\u0370-\u03ff\u1f00-\u1fffµμ]+", "", tok)
        if not stripped or re.fullmatch(r"[0-9.]+(?:[eE][+-]?[0-9]+)?", stripped):
            continue
        if len(stripped) == 1 and stripped.isalpha():
            continue
        if UNITS.fullmatch(tok) or SCIENCE.fullmatch(tok) or ACRONYM_TOKEN.fullmatch(stripped):
            continue
        if stripped.casefold() in SCIENCE_TOKENS:
            continue
        return False
    return True


def label_plan(record, asset, language, translated, glossary, space, *, product=None, warnings=None,
               scenario=None, title=False, protected_terms=()):
    key = record["id"]
    before, after = record["before"], record["after"]
    if not isinstance(key, str) or not key.strip():
        raise ValueError("Every label requires a stable ID")
    if not isinstance(before, str) or not isinstance(after, str) or not (before or after):
        raise ValueError(f"{key} requires source and target text, with an empty target for erasure")
    if after and (not after.strip() or re.search(r"[\x00-\x09\x0b-\x1f\x7f]", after)):
        raise ValueError(f"{key} contains invalid whitespace or control characters")
    if asset.get("labels") is not None and asset["labels"].get(key) != before:
        raise ValueError(f"No matching source text and ID for {key}")
    if after:
        han, latin = HAN.search(after), ENGLISH.search(after)
        if language == "en" and han:
            raise ValueError(f"{key} contains Chinese text in an English edition")
        if language == "zh" and not han and latin:
            approved = bool(record.get("keep_acronyms") or after in glossary.values()
                            or after in protected_terms or is_scientific_latin(after))
            if approved:
                pass
            elif after != before:
                if warnings is not None:
                    warnings.append({"product": product, "id": key, "code": "RETAINED_LATIN_IDENTIFIER",
                                     "reason": f"Check the Latin identifier {after!r} in the Chinese edition."})
            elif HAN.search(before) or translated:
                raise ValueError(f"{key} lacks the requested Chinese translation")
        if language == "bilingual" and not (han and latin) and not record.get("keep_acronyms"):
            raise ValueError(f"{key} requires both languages")
    box, size = record.get("box_1000", record.get("box")), record.get("size", 16)
    unboxed = (asset.get("format") in ("png", "jpg", "jpeg") and box is None
               and record.get("box") is None)
    if not unboxed and ("box_1000" in record or space in ("grid_1000", "0-1000", "normalized", 1000, "1000")):
        if (not isinstance(box, list) or len(box) != 4 or not all(numeric(v) for v in box)
                or not (0 <= box[0] < box[2] <= 1000 and 0 <= box[1] < box[3] <= 1000)):
            raise ValueError(f"{key} requires an ordered box on the 0–1000 grid")
        record = dict(record, box_1000=box)
        box = [(math.floor if i < 2 else math.ceil)(v * asset[("width", "height")[i % 2]] / 1000)
               for i, v in enumerate(box)]
    elif not unboxed and space not in ("px", "pixels", "pixel"):
        raise ValueError("Use pixels or grid_1000 coordinates")
    if not unboxed:
        if not isinstance(box, list) or len(box) != 4 or not all(type(x) is int for x in box):
            raise ValueError(f"{key} requires four integer pixel coordinates")
        if not (0 <= box[0] < box[2] <= asset["width"] and 0 <= box[1] < box[3] <= asset["height"]):
            raise ValueError(f"{key} has an empty or out-of-canvas box")
    if not numeric(size) or size <= 0:
        raise ValueError(f"{key} requires a positive font size")
    protected = keep_meaning(record, before, after, translated, glossary, formula=scenario == "formula_fix")
    atoms = phrases(record.get("atoms", []), "atoms")
    try:
        lines, joiner = split_lines(after, box, size, protected + atoms, force_two=title,
                                    keep_line=unboxed and scenario == "formula_fix")
    except ValueError as exc:
        if asset.get("format") == "svg" or box is None:
            raise
        # Raster boxes identify a region. The actual font is fitted by the editor or the clean-plate renderer.
        lines, joiner = split_lines(after, None, size, protected + atoms, force_two=title,
                                    keep_line=scenario == "formula_fix")
        if warnings is not None:
            warnings.append({"code": "FIT_LABEL_TO_BOX", "product": product, "id": key, "reason": str(exc)})
    return dict(record, size=size, box=box, lines=lines, joiner=joiner,
                line_widths=[round(width(line) * size, 3) for line in lines])


def protection_instruction(terms, labels):
    exceptions = [
        f"except explicitly targeted [{row['id']}] at {row['box']} for "
        + ", ".join(json.dumps(word, ensure_ascii=False) for word in row["scoped_overrides"])
        for row in labels if row.get("scoped_overrides")
    ]
    return ("keep_as_english: " + json.dumps(list(terms), ensure_ascii=False, allow_nan=False)
            + ". Preserve every occurrence verbatim, including capitalization, without translation or expansion"
            + (", " + ", ".join(exceptions) if exceptions else "") + ".")


def directions(scene, language, source, product, labels, terms, font_rules, banner, *,
               protected_terms=(), language_order=(), dimensions=None, index=1):
    operation = {
        "erase": "Erase only the listed glyphs.",
        "translation": "Use the approved translations only at the listed edit locations.",
        "bilingual": "Keep both languages equally legible. Follow the locked line order.",
        "correction": "Correct only the specified lettering. Keep the original language.",
    }[scene]
    if scene == "bilingual" and language_order:
        operation += " Language order: " + " → ".join(language_order) + "."
    checklist = [f"{i}. {old} → {new}" for i, (old, new) in enumerate(terms.items(), 1)]
    ledger, symbols = [], []

    def quote(value):
        return json.dumps(value, ensure_ascii=False, allow_nan=False)

    for i, row in enumerate(labels, 1):
        position = f"box {row['box']}" if row.get("box") else "locate by exact text"
        retained = row["before"] == row["after"]
        target = "RETAIN" if retained else (quote(row["after"]) if row["after"] else "DELETE")
        line = f"{i}. [{row['id']}] {quote(row['before'])} → {target} ({position})"
        if retained:
            line += ". Keep this occurrence pixel-identical."
        else:
            line += (". Modify ONLY that specified occurrence and leave every other occurrence of "
                     + quote(row["before"]) + " pixel-identical (except those separately listed).")
        if not retained and len(row["lines"]) == 2:
            line += "\n   Line 1 " + quote(row["lines"][0]) + "\n   Line 2 " + quote(row["lines"][1])
        ledger.append(line)
        for part in SCIENCE.findall(row["after"]):
            detail = " + ".join(f"{c} (U+{ord(c):04X} {unicodedata.name(c, 'glyph')})" for c in part)
            symbols.append(f"{part} = {detail}")
    canvas = f" at {dimensions[0]} × {dimensions[1]} px" if dimensions else ""
    english = language == "en"
    instructions = [
        f"Edit the original full canvas of {source} directly{canvas}. Return one complete image as candidate-{index}.png. "
        "Use the existing typography, antialiasing, weight, color and alignment. Do not redraw the figure.",
        operation + ("\nNumbered terminology checklist\n" + "\n".join(checklist) if checklist else ""),
        ("English only. Keep all English labels in English regardless of the request language."
         if english else f"Use the locked {language} edition regardless of the language of the request.")
        + "\n" + protection_instruction(protected_terms, labels),
        "Numbered edits. Quoted text is literal data. Boxes are source pixels [left, top, right, bottom].\n"
        + ("\n".join(ledger) if ledger else "Identify the requested edits from the source and task before editing."),
        ("Preserve the wide banner. Freeze both outer margins and all edge labels. " if banner else "")
        + "Lock the exact aspect ratio and pixel dimensions. Never crop, stretch, pad or reframe. "
        "Keep numbers, units, qualifiers, baselines, subscripts and superscripts exactly as written. "
        "Copy the target Unicode characters without substitutions."
        + ("\nGlyph reference only. Do not print the code points.\n" + "\n".join(dict.fromkeys(symbols))
           if symbols else ""),
        "For a listed long-title edit, use exactly two balanced lines at the approved phrase boundary. "
        "Never split a number from its unit or break a chemical formula. Keep all other line breaks intact.",
        "For DELETE, remove every stroke and reconstruct the local background with zero ghost strokes. "
        "Restore any interrupted rule, texture or gradient. Leave no white box, blur or seam.",
        "Keep every unlisted label, tick, curve, marker, fill, arrow and margin unchanged. "
        "Add no numbering, quotation marks, captions, border, collage or watermark. "
        "Keep lettering clear of the outer two pixels."
        + ("\nFont rules " + json.dumps(font_rules, ensure_ascii=False, allow_nan=False) if font_rules else ""),
        "Check each numbered edit against the full image and its quadrants. Inspect small glyphs at 3× zoom. "
        "Return only the complete edited canvas.",
    ]
    if product and product.lower().endswith(".svg"):
        instructions[0] = f"Edit only the identified SVG text nodes in {source}. Preserve the viewBox and styles."
        instructions[-1] = f"Review the rendered proof at 3× zoom and retain editable text in {product}."
    if english:
        instructions = [HAN.sub(lambda m: f"\\u{ord(m.group()):04x}", line) for line in instructions]
    return [f"{i}. {section}" for i, section in enumerate(instructions, 1)]


def protected_vocabulary(*layers):
    words = []
    for layer in layers:
        for key in PROTECTION_KEYS:
            _protect(layer.get(key), words)
    return words


def term_pattern(term):
    """Keep Latin identifiers distinct, including mixed Chinese/English phrases."""
    left = r"(?<![a-zA-Z0-9])" if re.match(r"[a-zA-Z0-9]", term) else ""
    right = r"(?![a-zA-Z0-9])" if re.search(r"[a-zA-Z0-9]$", term) else ""
    return left + re.escape(term) + right


def bilingual_lines(text):
    """Only classify a pair with unambiguous script boundaries. Acronyms may occur on either line."""
    lines = text.split("\n") if isinstance(text, str) else []
    if len(lines) == 2 and sum(bool(HAN.search(s)) for s in lines) == 1:
        return {"zh" if HAN.search(s) else "en": s for s in lines}
    return {}


def covers_protected_change(changes, pattern, before, after):
    """Require a complete source token and the authorized replacement on this label."""
    if not isinstance(changes, dict):
        return False
    for old, new in changes.items():
        if not isinstance(old, str) or old not in before or not isinstance(new, str):
            continue
        if len(pattern.findall(old)) <= len(pattern.findall(new)):
            continue
        if old == before:
            if new == after:
                return True
        elif new and re.search(term_pattern(new), after):
            return True
        elif not new and before.replace(old, "", 1).strip() == after.strip():
            return True
    return False


def apply_vocabulary(rows, glossary, protected, language, order):
    vocabulary = {**glossary, **{word: word for word in protected}}
    matcher = (re.compile("|".join(term_pattern(k) for k in sorted(vocabulary, key=len, reverse=True)))
               if vocabulary else None)
    for row in rows:
        before = row["before"]
        # Only this pass can grant an exception. Never trust annotations copied from a previous lock.
        row.pop("scoped_overrides", None)
        if matcher:
            if "after" not in row:
                target = matcher.sub(lambda m: vocabulary[m.group()], before)
                if language == "bilingual" and target != before:
                    versions = {"en": before, "zh": target}
                    target = "\n".join(versions[lang] for lang in order)
                row["after"] = target
            elif row["after"] and any(m.group() not in protected and vocabulary[m.group()] not in row["after"]
                                      for m in matcher.finditer(before)):
                raise ValueError("The target conflicts with the glossary")
        keep = []
        after = row.get("after", "")
        anchored = row.get("box_1000") is not None or row.get("box") is not None
        changes = row.get("allow_changes", {})
        for word in protected:
            pattern = re.compile(term_pattern(word))
            count = len(pattern.findall(before))
            if not count:
                continue
            lost = count - len(pattern.findall(after))
            if lost <= 0:
                keep.append(word)
                continue
            mapped = covers_protected_change(changes, pattern, before, after)
            if lost != 1 or not anchored or not (row.get("override_protected") is True or mapped):
                raise ValueError(f"Missing or altered protected phrase {word!r}")
            row.setdefault("scoped_overrides", []).append(word)
        if keep:
            row["atoms"] = list(dict.fromkeys(phrases(row.get("atoms", []), "atoms") + keep))
            if before in keep:
                row["keep_acronyms"] = True


def absent_terms(rows):
    """Omit a declared absence unless the same term occurs on another visible label."""
    if not isinstance(rows, list):
        return set()
    named = [row for row in rows if isinstance(row, dict) and isinstance(row.get("before"), str)]
    visible = [row["before"] for row in named if not row.get("not_in_figure")]
    return {row["before"] for row in named if row.get("not_in_figure")
            and not any(re.search(term_pattern(row["before"]), text) for text in visible)}


def prepare_editions(ctx, prior, plan):
    """Use one lettering and layout calculation for inspection and locking."""
    if not isinstance(plan, dict):
        raise ValueError("The lettering plan must be an object")
    requests = plan.get("editions", [plan])
    if not isinstance(requests, list) or not requests:
        raise ValueError("Specify one or more output editions")
    editions, seen, warnings = [], set(), []
    for request in requests:
        source = request.get("source")
        if source is None and len(prior["assets"]) == 1:
            source = next(iter(prior["assets"]))
        native = native_name(ctx.case, "figure")
        if source not in prior["assets"]:
            raise ValueError("The requested source is absent from the figure inventory")
        ctx.source(source)
        vector = source.lower().endswith(".svg")
        product = request.get("product", native or ("figure.svg" if vector else "figure.png"))
        rows = request["labels"]
        if native and not editions and product != native:
            if product != "figure.png":
                raise ValueError("The first product conflicts with output_contract.figure")
            product = native
        if (not isinstance(product, str) or not product.strip() or product.strip() != product
                or re.search(r'[<>:"/\\|?*\x00-\x1f]', product)
                or product.casefold() in {"result.json", "labels_check.json"}
                or re.match(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])\.", product, re.I)
                or product.casefold() in seen):
            raise ValueError("Duplicate or unsafe product path")
        seen.add(product.casefold())
        if not (product.lower().endswith(RASTER_SUFFIXES) or (vector and product.lower().endswith(".svg"))):
            raise ValueError("Bitmap products require PNG or JPEG. Vector sources also permit SVG.")
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            raise ValueError("Each edition requires a label list")
        if any(not isinstance(r.get("id"), str) or not r["id"].strip() for r in rows):
            raise ValueError("Every label requires a stable ID")
        if len({r["id"] for r in rows}) != len(rows):
            raise ValueError("Label IDs must be unique per edition")
        if any(type(r.get("not_in_figure", False)) is not bool for r in rows):
            raise ValueError("not_in_figure must be a boolean")
        # A term absent from the source has no location, edit, erasure or readback target.
        excluded = absent_terms(rows)
        absent = [dict(r) for r in rows if r.get("not_in_figure")]
        rows = [dict(r) for r in rows if not r.get("not_in_figure")]
        if not rows:
            raise ValueError("Each edition needs at least one label present in the source figure")
        asset = dict(prior["assets"][source])
        if not vector:
            asset.pop("labels", None)
        elif any(r["id"] in asset["labels"] for r in absent):
            raise ValueError("A label declared absent is present in the source SVG")
        originals = list((asset.get("labels") or {}).values()) or [r["before"] for r in rows]
        inferred = "zh" if any(HAN.search(s) for s in originals) else "en"
        scenario, language = edition_settings(ctx.case, plan, request, inferred, prior)
        if language not in ("zh", "en", "bilingual"):
            raise ValueError("The language must be zh, en or bilingual")
        translated = language != inferred or (scenario == "glossary_translate" and language == "zh")
        protected = [word for word in protected_vocabulary(prior, ctx.case, plan, request) if word not in excluded]
        order = next((tags for level in (prior, request, plan, ctx.case)
                      for field in ("bilingual_order", "language_order")
                      if len(tags := language_order(level.get(field))) == 2), None)
        if not order:
            order = next((list(pair) for row in rows if (pair := bilingual_lines(row.get("after")))), ["zh", "en"])
        glossary = request.get("glossary", plan.get("glossary", {}))
        if not isinstance(glossary, dict) or not all(isinstance(k, str) and k.strip() and
                                                     isinstance(v, str) and v.strip() for k, v in glossary.items()):
            raise ValueError("glossary must map nonempty source text to nonempty target text")
        if translated:
            if any(item.get("invalid") for name, item in prior["references"].items()
                   if name.endswith(("terms.json", "terms.csv"))):
                raise ValueError("Correct the invalid glossary before translating the figure")
            glossary = {**prior.get("terms", {}), **glossary}
        glossary = {key: value for key, value in glossary.items()
                    if key not in protected and key not in excluded and not (language == "en" and HAN.search(value))}
        apply_vocabulary(rows, glossary, protected, language, order)
        if language == "bilingual":
            for row in rows:
                pair = bilingual_lines(row.get("after"))
                if pair and list(pair) != order:
                    row["after"] = "\n".join(pair[lang] for lang in order)
                    warnings.append({"code": "BILINGUAL_ORDER_APPLIED", "product": product, "id": row["id"],
                                     "reason": "Reordered the supplied lines to match the language lock."})
        font_index = request.get("font_index", plan.get("font_index"))
        if font_index is not None:
            for row in rows:
                row.setdefault("font_index", font_index)
        title = None
        if scenario == "long_title_and_delete":
            visible = [r for r in rows if r.get("after")]
            named = [r for r in visible if re.search(r"title|heading|标题", r.get("role", r["id"]), re.I)]
            title = max(named or visible, key=lambda r: width(r["after"]), default=None)
            if title and width(title["after"]) < (10 if named else 18):
                title = None
        space = request.get("coordinate_space", request.get("grid", plan.get("coordinate_space", "px")))
        labels = [label_plan(row, asset, language, translated, glossary, space,
                             product=product, warnings=warnings, scenario=scenario, title=row is title,
                             protected_terms=protected) for row in rows]
        if not any(row["after"] for row in labels):
            scene = "erase"
        elif language == "bilingual":
            scene = "bilingual"
        else:
            scene = "translation" if translated else "correction"
        editions.append(dict(source=source, product=product, language=language, scene=scene, scenario=scenario,
                             composite=request.get("composite", plan.get("composite")) is True,
                             labels=labels, not_in_figure=absent, protected_terms=protected,
                             language_order=order if language == "bilingual" else [language], instructions=directions(
                                 scene, language, source, product, labels, glossary, prior.get("font_rules", {}),
                                 asset["width"] >= 1.8 * asset["height"], protected_terms=protected,
                                 language_order=order, dimensions=(asset["width"], asset["height"]),
                                 index=len(editions) + 1)))
    return {"editions": editions, "warnings": warnings}


def write_prompt(ctx, index, instructions):
    prompt = f"edit-prompt-{index}.md"
    atomic(ctx.work / prompt, ("\n\n".join(instructions) + "\n").encode("utf-8"))
    return prompt


def preview_prompts(ctx, prior, starter):
    """Preview actual labels if available and provide a safe template for incomplete input."""
    if not prior.get("assets"):
        return
    try:
        editions = prepare_editions(ctx, prior, starter)["editions"]
    except (KeyError, ValueError, TypeError):
        # Inspection may precede transcription. Missing labels never authorize an edit.
        editions = []
        for index, item in enumerate(starter.get("editions", [starter]), 1):
            source = item.get("source") or (next(iter(prior["assets"])) if len(prior["assets"]) == 1 else None)
            asset = prior["assets"].get(source)
            if not asset or asset["format"] == "svg":
                continue
            language = prior.get("target_language") or item.get("language", "en")
            scene = {"zh": "translation", "bilingual": "bilingual"}.get(language, "correction")
            excluded = absent_terms(item.get("labels"))
            protected = [word for word in protected_vocabulary(prior, starter, item) if word not in excluded]
            terms = {k: v for k, v in prior.get("terms", {}).items()
                     if language != "en" and k not in protected and k not in excluded}
            instructions = directions(scene, language, source, item.get("product"), [], terms,
                                      prior.get("font_rules", {}), asset["width"] >= 1.8 * asset["height"],
                                      protected_terms=protected, language_order=prior.get("language_order", []),
                                      dimensions=(asset["width"], asset["height"]), index=index)
            instructions.insert(0, "DRAFT — Complete and check the numbered edits against the source before use.")
            write_prompt(ctx, index, instructions)
    for index, edition in enumerate(editions, 1):
        if edition["source"].lower().endswith(RASTER_SUFFIXES):
            write_prompt(ctx, index, edition["instructions"])


def lock(ctx, prior):
    """Lock the source, language, layout budget and label text for each edition."""
    if ctx.case.get("lettering"):
        plan = ctx.case["lettering"]
    else:
        plan = load(ctx.work / "lettering.json")
        ctx.pin("lettering.json")
    result = prepare_editions(ctx, prior, plan)
    editions = result["editions"]
    for index, edition in enumerate(editions, 1):
        ctx.pin(write_prompt(ctx, index, edition["instructions"]))
    save(ctx.work / "truth.json", result)
    ctx.pin("truth.json")
    jobs = [{"source": edition["source"], "product": edition["product"],
             "scenario": edition["scenario"], "target_language": edition["language"],
             "protected_terms": edition["protected_terms"], "language_order": edition["language_order"],
             "candidate": f"candidate-{index}.png", "instructions": edition["instructions"]}
            for index, edition in enumerate(editions, 1) if edition["product"].lower().endswith(RASTER_SUFFIXES)]
    save(ctx.work / "image_requests.json", {"jobs": jobs})
    ctx.pin("image_requests.json")
    return result


if __name__ == "__main__":
    run_stage(2, lock)
