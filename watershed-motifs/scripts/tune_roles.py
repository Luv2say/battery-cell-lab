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
    if not set(ROLES).issubset(palette) or any(
            not isinstance(value, str) or not re.fullmatch("#[a-fA-F0-9]{6}", value)
            for value in palette.values()):
        raise ValueError("Invalid normalized role palette")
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


def decide_role(node, parents, text, plan):
    for element in ancestors(node, parents):
        effect = EFFECTS.get(element.get("data-effect", "").strip().lower())
        declared = element.get("data-role", "").strip()
        role = declared.lower() if declared.lower() in ROLES else declared
        if effect and role in ("activation", "inhibition") and role != effect:
            raise ValueError("Color role contradicts the declared edge effect")
        if effect:
            return effect
        if role in plan["palette"] or role in plan["role_colors"]:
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


def marker_references(node, parents):
    for pos in ("start", "mid", "end"):
        for parent in ancestors(node, parents):
            ref = paint(parent, "marker-" + pos, paint(parent, "marker"))
            if ref is None or ref.strip() in ("inherit", "unset"):
                continue
            match = re.fullmatch(r"""url\(\s*['"]?#([^'")\s]+)['"]?\s*\)""", ref.strip())
            if match:
                yield match[1]
            break


def is_connector(node, parents):
    tag = local(node)
    return tag == "line" or (tag in ("path", "polyline") and (
        inherited(node, parents, "fill", "black") == "none" or any(marker_references(node, parents))))


def object_keys(node):
    """Selectors accept both bare keys and common #id or .class spellings."""
    for attr in ("id", "data-node", "data-slot", "data-role", "data-level"):
        value = node.get(attr)
        if value:
            yield value
            if attr == "id":
                yield "#" + value
    for value in node.get("class", "").split():
        yield value
        yield "." + value


def lookup(node, parents, maps, stop_at_text=False):
    for element in ancestors(node, parents):
        if local(element) == "svg":
            break
        for mapping in maps:
            for key in object_keys(element):
                if key in mapping:
                    return mapping[key]
        if stop_at_text and local(element) == "text":
            break


def semantic_key(node, parents):
    # A scientific slot can have panel-specific SVG IDs. Prefer the declared slot.
    lineage = [n for n in ancestors(node, parents) if local(n) != "svg"]
    for key in ("data-slot", "data-node", "id", "class"):
        for n in lineage:
            if n.get(key, "").strip():
                return key + ":" + n.get(key).split()[0]


def paintable(value):
    return value not in ("none", "transparent", "context-fill", "context-stroke") and not value.startswith("url(")


def source_color(node, parents, prop):
    color = inherited(node, parents, prop, "black" if prop == "fill" else "none")
    return inherited(node, parents, "color", "black") if color == "currentcolor" else color


def explicit_target(node, parents, plan, original, text=False, fallback=None):
    for rank, field in ((4, "identity_colors"), (3, "class_colors"), (2, "role_colors")):
        target = lookup(node, parents, (plan[field],), stop_at_text=text)
        if target:
            return rank, target
    if fallback:
        return 2, fallback
    if plan["color_remapping"] and paintable(original):
        target = plan["color_remapping"].get(css_hex(original).lower())
        if target:
            return 1, target
    return 0, None


def subjects(root, parents, plan):
    slot = 0
    for index, node in enumerate(visible(root)):
        tag = local(node)
        text = tag in ("text", "tspan")
        if (not text and tag not in PRIMITIVES) or node.get("data-background") == "true":
            continue
        role = decide_role(node, parents, text, plan)
        connector = is_connector(node, parents)
        identity = None
        if not text and not role and not connector and paintable(source_color(node, parents, "fill")):
            identity = semantic_key(node, parents)
            if not identity:
                card = tag == "rect" and any(local(c) == "text" for c in parents.get(node, ()))
                if not card or any(paint(n, "fill") for n in ancestors(node, parents)):
                    identity = "anonymous:" + str(slot)
                    slot += 1
        yield index, node, role, connector, identity


def index_identities(root, plan):
    """Assign once per series. A later explicit mapping also fixes earlier panels."""
    parents = {child: element for element in root.iter() for child in element}
    inferred, palette = plan["inferred_colors"], plan["palette_list"]
    if "identity_priorities" not in plan:
        locked = plan.get("inherit") or plan.get("inherit_config")
        plan["identity_priorities"] = dict.fromkeys(inferred, 5) if locked else {}
    priorities = plan["identity_priorities"]
    for _, node, _, _, identity in subjects(root, parents, plan):
        if not identity:
            continue
        rank, target = explicit_target(node, parents, plan, source_color(node, parents, "fill"))
        prior = priorities.get(identity, 0)
        if rank > prior:
            priorities[identity] = rank
            inferred[identity] = target
        elif rank and rank == prior and inferred[identity].lower() != target.lower():
            raise ValueError("Conflicting explicit colors for the same series identity " + identity)
        else:
            inferred.setdefault(identity, palette[len(inferred) % len(palette)])


def recolor(node, parents, role, connector, identity, plan):
    tag = local(node)
    text = tag in ("text", "tspan")
    changes = {}
    if text:
        changes["font-family"] = plan["font_family"]
        if not is_script(node, parents):
            size = lookup(node, parents, (plan["font_sizes"],)) or plan["font_size"]
            changes["font-size"] = format(size, "g")
    if tag == "rect":
        changes.update({key: format(plan[key], "g") for key in ("rx", "ry")})
    role_color = plan["role_colors"].get(role, plan["palette"].get(role))
    if not connector:
        original = source_color(node, parents, "fill")
        if paintable(original):
            if identity:
                # Resolve all panels against the approved series assignment, even for a later match.
                target = plan["inferred_colors"][identity]
            else:
                _, target = explicit_target(node, parents, plan, original, text, role_color)
            if not target and tag == "rect" and not any(paint(n, "fill") for n in ancestors(node, parents)):
                target = plan["node_fill"]
            if target:
                changes.update(paint_changes(node, parents, "fill", original, target))
    if text:
        return changes
    original = source_color(node, parents, "stroke")
    if connector and plan["connector_color"] and inherited(node, parents, "stroke", None) is None:
        original = "black"
    if paintable(original):
        width = plan["connector_width" if connector else "stroke_width"]
        changes["stroke-width"] = format(width, "g")
        if connector:
            _, target = explicit_target(node, parents, plan, original,
                                        fallback=role_color or plan["connector_color"])
        elif role or plan["same_color_stroke"]:
            target = changes.get("fill") or role_color
        else:
            target = plan["stroke_color"] or plan["connector_color"]
            if not target and plan["color_remapping"]:
                target = plan["color_remapping"].get(css_hex(original).lower())
        if target:
            changes.update(paint_changes(node, parents, "stroke", original, target))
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


def sync_arrows(root, parents, edge_colors):
    """Synchronize marker paint with the exact targets chosen for the edges."""
    markers = {n.get("id"): n for n in root.iter() if local(n) == "marker"}
    users = {}
    for edge in root.iter():
        if local(edge) in PRIMITIVES:
            for name in marker_references(edge, parents):
                users.setdefault(name, set()).add(edge_colors.get(edge))
    changes = []
    for name, roles in users.items():
        if roles == {None}:
            continue
        if len(roles) != 1:
            raise ValueError(f"Marker {name} is shared by different edge roles. Assign separate markers")
        marker = markers.get(name)
        if marker is None or any(local(p) == "symbol" for p in ancestors(marker, parents)):
            raise ValueError("Missing marker or marker inside a protected symbol")
        role, color = next(iter(roles))
        for index, child in enumerate(marker.iter()):
            if local(child) not in PRIMITIVES or any(local(p) == "symbol" for p in ancestors(child, parents)):
                continue
            props = {}
            for key in ("fill", "stroke"):
                if key == "fill" and local(child) == "line":
                    continue
                old = source_color(child, parents, key)
                if not paintable(old):
                    continue
                props.update(paint_changes(child, parents, key, old, color))
            if props:
                stamp(child, props)
                changes.append({"marker": name, "index": index, "role": role, "properties": props})
    return changes


def style_records(root, plan):
    """Compute an independently repeatable ledger, applying only marker edits."""
    parents = {child: node for node in root.iter() for child in node}
    records, edge_colors = [], {}
    for index, node, role, connector, identity in subjects(root, parents, plan):
        props = recolor(node, parents, role, connector, identity, plan)
        if not props:
            continue
        role = role or ("connector" if connector else "geometry")
        if "stroke" in props:
            edge_colors[node] = (role, props["stroke"])
        records.append({"index": index, "id": node.get("id"), "role": role, "properties": props})
    return records, sync_arrows(root, parents, edge_colors)


def style(ctx, prior):
    """Apply roles and body fonts without modifying protected symbol interiors."""
    plan = ctx.prior(1)["plan"]
    verify_tokens(plan)
    counts = dict.fromkeys(ROLES, 0)
    items = []
    for number, item in enumerate(prior["items"], 1):
        root = read_svg(ctx.work / item["file"])
        records, arrows = style_records(root, plan)
        elements = list(visible(root))
        for row in records:
            if row["role"] in counts:
                counts[row["role"]] += 1
            stamp(elements[row["index"]], row["properties"])
        filename = f"styled-{number}.svg"
        write_svg(ctx, root, filename)
        items.append(dict(item, file=filename, styles=records, marker_styles=arrows))
    return {"items": items, "role_counts": counts}


if __name__ == "__main__":
    run_stage(3, style)
