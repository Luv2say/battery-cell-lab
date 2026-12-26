import sys; sys.dont_write_bytecode = True

import math
import re
from decimal import Decimal, InvalidOperation

from catalog_symbols import css_hex, local, paint, read_svg, run_stage, visible, write_svg


ROLES = ("ink", "water", "land", "activation", "inhibition")
PRIMITIVES = {"circle", "ellipse", "line", "path", "polygon", "polyline", "rect"}
EFFECTS = {"activation": "activation", "activate": "activation", "positive": "activation",
           "inhibition": "inhibition", "inhibit": "inhibition", "negative": "inhibition"}


def verify_tokens(plan):
    palette = plan["palette"]
    if set(palette) != set(ROLES) or any(
            not isinstance(value, str) or not re.fullmatch("#[a-fA-F0-9]{6}", value)
            for value in palette.values()):
        raise ValueError("Specify the five color roles with six-digit hexadecimal values")
    if palette["activation"].lower() == palette["inhibition"].lower():
        raise ValueError("Activation and inhibition need distinct colors")
    size, family = plan["font_size"], plan["font_family"]
    if type(size) not in (int, float) or not math.isfinite(size) or size <= 0:
        raise ValueError("Font size must be finite and positive")
    if not isinstance(family, str) or not family.strip() or re.search(r"[;{}()\x00-\x1f]", family):
        raise ValueError("Invalid font family")


def ancestors(node, parents):
    while node is not None:
        yield node
        node = parents.get(node)


def inherited(node, parents, key, fallback):
    for element in ancestors(node, parents):
        value = paint(element, key)
        if value is not None:
            value = value.partition("!")[0].strip().lower()
            if value not in ("inherit", "unset"):
                return value
    return fallback


def decide_role(node, parents, text):
    for element in ancestors(node, parents):
        effect = EFFECTS.get(element.get("data-effect", "").strip().lower())
        role = element.get("data-role", "").strip().lower()
        if effect and role in ("activation", "inhibition") and role != effect:
            raise ValueError("Color role contradicts the declared edge effect")
        if effect:
            return effect
        if role in ROLES:
            return role
        if text and local(element) == "text":
            break
    return "ink" if text else None


def is_script(node, parents):
    for element in ancestors(node, parents):
        if local(element) != "tspan":
            break
        shift = paint(element, "baseline-shift", "baseline").strip().lower()
        if shift not in ("normal", "baseline", "0", "0px", "0%") or element.get("dy"):
            return True
    return False


def opacity(value):
    token = value.strip()
    try:
        amount = Decimal(token.removesuffix("%"))
    except InvalidOperation as exc:
        raise ValueError("Invalid opacity " + value) from exc
    if not amount.is_finite() or not 0 <= amount <= (100 if token.endswith("%") else 1):
        raise ValueError("Opacity must be between 0 and 1 or between 0% and 100%")
    return amount / 100 if token.endswith("%") else amount


def alpha(color):
    color = color.strip().lower()
    if color == "transparent":
        return Decimal(0)
    hsl = re.fullmatch(r"hsla?\(([^()]*)\)", color)
    if hsl:
        values = re.split(r"[\s,/]+", hsl[1].strip())
        if len(values) not in (3, 4):
            raise ValueError("Invalid HSL channel count")
        css_hex("hsl(" + ",".join(values[:3]) + ")")
        return opacity(values[3]) if len(values) == 4 else Decimal(1)
    if re.fullmatch(r"#[0-9a-f]{4}|#[0-9a-f]{8}", color):
        return Decimal(int(color[-1] * 2 if len(color) == 5 else color[-2:], 16)) / 255
    match = re.fullmatch(r"rgba?\(([^()]*)\)", color)
    if match:
        args = re.split(r"[\s,/]+", match.group(1).strip())
        if len(args) not in (3, 4):
            raise ValueError("Wrong number of color channels")
        for token in args[:3]:
            if not 0 <= float(token.removesuffix("%")) <= (100 if token.endswith("%") else 255):
                raise ValueError("Color channel outside range")
        return opacity(args[3]) if len(args) == 4 else Decimal(1)
    if color != "currentcolor":
        css_hex(color)
    return Decimal(1)


def paint_changes(node, parents, prop, original, target):
    factor = alpha(original)
    attr = prop + "-opacity"
    layer = opacity(inherited(node, parents, attr, "1"))
    result = {prop: target}
    if factor != 1:
        result[attr] = format((layer * factor).normalize(), "f")
    return result


def recolor(node, parents, role, plan):
    tag = local(node)
    text = tag in ("text", "tspan")
    changes = {}
    if text:
        if paint(node, "font") is not None:
            raise ValueError("Expand the font shorthand into individual properties")
        changes["font-family"] = plan["font_family"]
        if not is_script(node, parents):
            changes["font-size"] = format(plan["font_size"], "g")
    for prop in ("fill", "stroke"):
        if prop == "fill" and tag == "line":
            continue
        if prop == "stroke" and text:
            continue
        original = inherited(node, parents, prop, "black" if prop == "fill" else "none")
        if original in ("none", "transparent") or original.startswith("url("):
            continue
        if (prop == "fill" and tag in ("path", "polyline") and
                role in ("activation", "inhibition") and paint(node, "fill") is None):
            continue
        changes.update(paint_changes(node, parents, prop, original, plan["palette"][role]))
        if prop == "stroke":
            changes["stroke-width"] = format(plan["stroke_width"], "g")
    return changes


def stamp(node, changes):
    style = node.get("style")
    for key, value in changes.items():
        node.set(key, value)
        if not style:
            continue
        css = value + "px" if key == "font-size" else value
        pattern = r"((?:^|;)\s*" + re.escape(key) + r"\s*:\s*)[^;!]*"
        style = re.sub(pattern, lambda match: match.group(1) + css, style, flags=re.I)
    if style:
        node.set("style", style)


def sync_arrows(root, plan):
    """Recolor edges without changing marker geometry, alpha or references."""
    parents = {child: node for node in root.iter() for child in node}
    markers = {n.get("id"): n for n in root.iter() if local(n) == "marker"}
    users = {}
    for edge in root.iter():
        if local(edge) not in PRIMITIVES:
            continue
        protected = any(local(p) in ("marker", "symbol", "defs") for p in ancestors(edge, parents))
        role = None if protected else decide_role(edge, parents, False)
        stroke = inherited(edge, parents, "stroke", "none")
        if stroke in ("none", "transparent") or stroke.startswith("url("):
            role = None
        for pos in ("start", "mid", "end"):
            for parent in ancestors(edge, parents):
                ref = paint(parent, "marker-" + pos, paint(parent, "marker"))
                if ref is None or ref.strip() in ("inherit", "unset"):
                    continue
                match = re.fullmatch(r"""url\(\s*['"]?#([^'")\s]+)['"]?\s*\)""", ref.strip())
                if match:
                    users.setdefault(match[1], set()).add(role)
                break
    changes = []
    for name, roles in users.items():
        if roles == {None}:
            continue
        if len(roles) != 1:
            raise ValueError(f"Marker {name} is shared by different edge roles. Assign separate markers")
        marker = markers.get(name)
        if marker is None or any(local(p) == "symbol" for p in ancestors(marker, parents)):
            raise ValueError("Missing marker or marker inside a protected symbol")
        role = next(iter(roles))
        for index, child in enumerate(marker.iter()):
            if local(child) not in PRIMITIVES or any(local(p) == "symbol" for p in ancestors(child, parents)):
                continue
            props = {}
            for key in ("fill", "stroke"):
                if key == "fill" and local(child) == "line":
                    continue
                old = inherited(child, parents, key, "black" if key == "fill" else "none")
                if old in ("none", "transparent", "context-stroke", "context-fill") or old.startswith("url("):
                    continue
                props.update(paint_changes(child, parents, key, old, plan["palette"][role]))
            if props:
                stamp(child, props)
                changes.append({"marker": name, "index": index, "role": role, "properties": props})
    return changes


def style(ctx, prior):
    """Apply roles and body fonts without modifying protected symbols or marker instances."""
    plan = ctx.prior(1)["plan"]
    verify_tokens(plan)
    counts = dict.fromkeys(ROLES, 0)
    items = []
    for number, item in enumerate(prior["items"], 1):
        root = read_svg(ctx.work / item["file"])
        parents = {child: element for element in root.iter() for child in element}
        records = []
        arrows = sync_arrows(root, plan)
        elements = list(visible(root))
        for index, node in enumerate(elements):
            tag = local(node)
            text = tag in ("text", "tspan")
            if not text and tag not in PRIMITIVES:
                continue
            role = decide_role(node, parents, text)
            if node.get("data-background") == "true":
                continue
            properties = recolor(node, parents, role, plan) if role else {}
            if not text and inherited(node, parents, "stroke", "none") not in ("none", "transparent"):
                properties["stroke-width"] = format(plan["stroke_width"], "g")
            if tag == "rect":
                properties.update({key: format(plan[key], "g") for key in ("rx", "ry")})
                if role is None and not any(paint(n, "fill") for n in ancestors(node, parents)):
                    properties["fill"] = plan["node_fill"]
            if properties and role is None:
                role = "geometry"
            if properties:
                if role in counts:
                    counts[role] += 1
                records.append({"index": index, "id": node.get("id"),
                                "role": role, "properties": properties})
        for row in records:
            stamp(elements[row["index"]], row["properties"])
        filename = f"styled-{number}.svg"
        write_svg(ctx, root, filename)
        items.append(dict(item, file=filename, styles=records, marker_styles=arrows))
    return {"items": items, "role_counts": counts}


if __name__ == "__main__":
    run_stage(3, style)
