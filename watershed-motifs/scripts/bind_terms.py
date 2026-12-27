import sys; sys.dont_write_bytecode = True

import difflib
import re

from catalog_symbols import local, paint, read_svg, run_stage, visible, write_svg


def vocabulary(terms):
    """Compile both old phrases and already-normalized compounds into one scanner."""
    if not isinstance(terms, dict):
        raise ValueError("Map original terms to their standard forms in an object")
    if any(not isinstance(word, str) or not word.strip() or re.search(r"[\x00-\x1f]", word)
           for pair in terms.items() for word in pair):
        raise ValueError("Empty term or control character in term mapping")
    tokens = set(terms) | set(terms.values())
    choices = []
    boundary = r"[A-Za-z0-9_₀-₉⁰¹²³⁴-⁹⁺⁻₊₋]"
    for token in sorted(tokens, key=lambda word: (-len(word), word)):
        left = r"(?<!" + boundary + ")" if re.fullmatch(boundary, token[0]) else ""
        right = r"(?!" + boundary + ")" if re.fullmatch(boundary, token[-1]) else ""
        choices.append(left + re.escape(token) + right)
    return re.compile("|".join(choices)) if choices else None


def runs(node, shifted=False):
    yield node, "text", shifted
    for child in node:
        if local(child) in ("title", "desc", "metadata"):
            yield child, "tail", shifted
            continue
        if local(child) in ("script", "foreignObject", "set", "animate"):
            raise ValueError("Unsafe content in SVG label")
        shift = paint(child, "baseline-shift", "baseline").strip().lower()
        offset = shift not in ("normal", "baseline", "0", "0px", "0%") or bool(child.get("dy"))
        yield from runs(child, shifted or offset)
        yield child, "tail", shifted


def label_text(node):
    """Concatenate rendered runs, including the tails of non-rendered metadata."""
    return "".join(getattr(element, field) or "" for element, field, _ in runs(node))


def distribute(old, new, offset, owner, parts, slots):
    """Keep equal glyphs on their original runs, including shifted chemical indices."""
    for op, i, j, a, b in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op == "insert":
            gap = offset + i
            left = owner[gap - 1] if gap else 0
            right = owner[gap] if gap < len(owner) else len(parts) - 1
            # A suffix after a shifted index belongs on the regular baseline.
            # Empty tails between this glyph and the next are legal slots too.
            options = range(left, right + 1) if i == len(old) else range(right, left - 1, -1)
            chosen = next((slot for slot in options if not slots[slot][2]), options[0])
            parts[chosen].append(new[a:b])
        elif op != "delete":
            for k in range(b - a):
                position = i + k * (j - i) // (b - a)
                parts[owner[offset + position]].append(new[a + k])


def revise(node, scanner, terms, index):
    slots = list(runs(node))
    strings = [getattr(element, field) or "" for element, field, _ in slots]
    original = "".join(strings)
    hits = []
    if scanner is not None:
        for match in scanner.finditer(original):
            old = match.group()
            new = terms.get(old, old)
            if old != new:
                hits.append({"offset": match.start(), "old": old, "new": new})
    if hits:
        owner = [i for i, text in enumerate(strings) for _ in text]
        parts = [[] for _ in slots]
        cursor = 0
        expected = []
        for hit in hits:
            start = hit["offset"]
            for pos in range(cursor, start):
                parts[owner[pos]].append(original[pos])
            expected.extend([original[cursor:start], hit["new"]])
            distribute(hit["old"], hit["new"], start, owner, parts, slots)
            cursor = start + len(hit["old"])
        for pos in range(cursor, len(original)):
            parts[owner[pos]].append(original[pos])
        expected.append(original[cursor:])
        for (element, field, _), fragments in zip(slots, parts):
            setattr(element, field, "".join(fragments) or None)
        if label_text(node) != "".join(expected):
            raise ValueError("Text order changed across styled runs")
    return {"index": index, "id": node.get("id"), "before": original,
            "after": label_text(node), "hits": hits}


def apply(ctx, prior):
    """Match original labels once and record each replacement position."""
    from network_design import canonical
    terms = prior["plan"]["terms"]
    scanner = vocabulary(terms)
    items = []
    total = 0
    for number, item in enumerate(prior["items"], 1):
        root = canonical(ctx, prior["plan"], item)
        texts = (node for node in visible(root) if local(node) == "text")
        labels = [revise(node, scanner, terms, index) for index, node in enumerate(texts)]
        count = sum(len(entry["hits"]) for entry in labels)
        filename = f"terms-{number}.svg"
        write_svg(ctx, root, filename)
        items.append(dict(item, file=filename, labels=labels, replacement_count=count))
        total += count
    return {"items": items, "replacement_count": total}


if __name__ == "__main__":
    run_stage(2, apply)
