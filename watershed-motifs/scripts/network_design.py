import sys; sys.dont_write_bytecode = True

from collections import Counter
from copy import deepcopy
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from catalog_symbols import css_hex, extent, load, local, paint, read_svg, visible


SVG = "{http://www.w3.org/2000/svg}"
XLINK = "{http://www.w3.org/1999/xlink}href"
STYLE_FIELDS = ("palette", "font_family", "font_size", "stroke_width", "corner_radius", "background",
                "node_fill", "max_shift", "icon_size", "rx", "ry")


def declarations(body):
    for part in body.split(";"):
        if not part.strip():
            continue
        key, sep, value = part.partition(":")
        key = key.strip()
        if not sep or not re.fullmatch(r"[-\w]+", key) or not value.strip():
            raise ValueError("Invalid CSS declaration " + part)
        important = bool(re.search(r"!\s*important\s*$", value, re.I))
        value = re.sub(r"!\s*important\s*$", "", value, flags=re.I).strip()
        yield key if key.startswith("--") else key.lower(), value, important


def component(token):
    """Compile tag, ID, class, attribute and static pseudo-class tests for one node."""
    tests = []
    specificity = [0, 0, 0]
    while token:
        match = re.match(r"""(\*|#[\w-]+|\.[\w-]+|:[\w-]+|\[[^\]]+\]|[\w-]+)""", token)
        if not match:
            raise ValueError("Unsupported CSS selector fragment " + token)
        item = match[0]
        token = token[len(item):]
        if item == "*":
            continue
        if item.startswith("#"):
            tests.append(("id", item[1:]))
            specificity[0] += 1
        elif item.startswith("."):
            tests.append(("class", item[1:]))
            specificity[1] += 1
        elif item.startswith("["):
            key, sep, value = item[1:-1].partition("=")
            tests.append(("attr", (key.strip(), value.strip().strip("'\"") if sep else None)))
            specificity[1] += 1
        elif item.startswith(":"):
            if item not in (":root", ":first-child", ":last-child"):
                raise ValueError("Only static CSS selectors are supported " + item)
            tests.append((item, None))
            specificity[1] += 1
        else:
            tests.append(("tag", item))
            specificity[2] += 1
    return tests, specificity


def selector(text):
    parts = re.findall(r"""(?:[^\s>\[]+|\[[^\]]*\])+|>""", text.strip())
    if not parts or parts[0] == ">" or parts[-1] == ">":
        raise ValueError("CSS selector has no subject")
    levels, specificity = [], [0, 0, 0]
    child = False
    for part in parts:
        if part == ">":
            if child:
                raise ValueError("Incomplete CSS child selector")
            child = True
            continue
        tests, weight = component(part)
        levels.append((tests, child))
        specificity = [a + b for a, b in zip(specificity, weight)]
        child = False
    return levels, tuple(specificity)


def matches(node, levels, parents, index=-1):
    if node is None:
        return False
    tests, direct = levels[index]
    parent = parents.get(node)
    for flag, arg in tests:
        if flag == "id" and node.get("id") != arg:
            return False
        if flag == "tag" and local(node) != arg:
            return False
        if flag == "class" and arg not in node.get("class", "").split():
            return False
        if flag == "attr" and (arg[0] not in node.attrib or
                               (arg[1] is not None and node.get(arg[0]) != arg[1])):
            return False
        if flag == ":root" and parent is not None:
            return False
        if flag in (":first-child", ":last-child"):
            if parent is None or parent[0 if flag == ":first-child" else -1] is not node:
                return False
    if index == -len(levels):
        return True
    while parent is not None:
        if matches(parent, levels, parents, index - 1):
            return True
        if direct:
            break
        parent = parents.get(parent)
    return False


def variable(text, variables, path=()):
    while "var(" in text:
        start = text.index("var(")
        depth = 1
        end = start + 4
        while end < len(text) and depth:
            depth += (text[end] == "(") - (text[end] == ")")
            end += 1
        if depth or len(path) > 32:
            raise ValueError("Malformed CSS variable nesting or parentheses")
        key, sep, fallback = text[start + 4:end - 1].partition(",")
        key = key.strip()
        if key in path or (key not in variables and not sep):
            raise ValueError("Circular or missing CSS variable " + key)
        value = variable(variables.get(key, fallback.strip()), variables, path + (key,))
        text = text[:start] + value + text[end:]
        if len(text) > 100000:
            raise ValueError("Expanded CSS variable exceeds its size limit")
    return text


def inline_styles(root):
    """Resolve declarations by importance, inline origin, specificity and source order."""
    parents = {child: node for node in root.iter() for child in node}
    sheets = [node for node in root.iter() if local(node) == "style"]
    rules = []
    for sheet in sheets:
        source = re.sub(r"/\*.*?\*/", "", sheet.text or "", flags=re.S)
        blocks = list(re.finditer(r"([^{}]+)\{([^{}]*)\}", source))
        if "".join(m[0] for m in blocks).strip() != source.strip():
            raise ValueError("Nested or malformed CSS rule")
        for block in blocks:
            props = list(declarations(block[2]))
            for query in block[1].split(","):
                tests, weight = selector(query)
                rules.append((tests, weight, props))
    scope = {}
    for node in root.iter():
        if local(node) == "style":
            continue
        chosen = {}
        inherited = dict(scope.get(parents.get(node), {}))

        def add(props, rank):
            for key, value, important in props:
                priority = (important, *rank)
                if key not in chosen or priority >= chosen[key][0]:
                    chosen[key] = priority, value
        for tests, weight, props in rules:
            if matches(node, tests, parents):
                add(props, (0, *weight))
        add(declarations(node.attrib.pop("style", "")), (1, 0, 0, 0))
        inherited.update((key, value) for key, (_, value) in chosen.items() if key.startswith("--"))
        scope[node] = inherited
        for key, (_, value) in chosen.items():
            if key.startswith("--"):
                continue
            if key.lower().startswith("on") or key in ("id", "href", "class", "data-node", "data-effect"):
                raise ValueError("CSS cannot change identities, events, references or edge semantics")
            node.set(key, value)
        for key, value in list(node.attrib.items()):
            if "var(" in value:
                value = variable(value, inherited)
            if key in ("fill", "stroke", "stop-color", "color") and value.lower().startswith("hsl(") and "/" not in value:
                value = css_hex(value)
            if re.search(r"""url\s*\(\s*['"]?\s*(?!#)[^'"\s]""", value, re.I):
                raise ValueError("Only local style references are supported")
            node.set(key, value)
    for sheet in sheets:
        parents[sheet].remove(sheet)
    return root


def read_config(ctx, plan, explicit=None):
    """Resolve declared configuration before automatically discovered resources."""
    explicit = explicit or {}
    for key in ("style", "assets_map"):
        default = key + ".json"
        name = plan.get(key + "_file", default if default in ctx.sources else None)
        inline = plan.get(key, {})
        if isinstance(inline, str):
            name, inline = inline, {}
        disk = load(ctx.source(name)) if name else {}
        if not isinstance(disk, dict) or not isinstance(inline, dict):
            raise ValueError(key + " configuration must be an object")
        locked = bool(explicit.get("inherit_config") or key + "_file" in explicit
                      or isinstance(explicit.get(key), str))
        if name:
            plan[key + "_file"] = name
        if not locked:
            # A file discovered by convention supplies defaults. Declared files stay immutable.
            overrides = STYLE_FIELDS if key == "style" else ("assets", "bindings", "required_counts")
            local = {k: explicit[k] for k in overrides if k in explicit}
            if inline or local:
                plan.pop(key + "_file", None)
                merged = {**disk, **inline, **local}
                if key == "style" and "palette" in merged:
                    merged["palette"] = {**disk.get("palette", {}), **inline.get("palette", {}),
                                         **local.get("palette", {})}
                inline, disk = merged, {}
        if key == "style":
            style = {**inline, **disk}
            for old, new in (("background_color", "background"), ("border_radius", "corner_radius"),
                             ("line_width", "stroke_width"), ("colors", "palette")):
                if old in style and new not in style:
                    style[new] = style[old]
            for attr in STYLE_FIELDS:
                if attr in style:
                    if attr == "palette":
                        plan[attr] = {**plan.get(attr, {}), **style[attr]}
                    else:
                        plan[attr] = style[attr]
        else:
            plan[key] = {**inline, **disk}
    data = plan["assets_map"]
    entries = data.get("assets", data.get("symbols", data.get("icons", plan.get("assets"))))
    if entries is None:
        entries = {key: value for key, value in data.items()
                   if key not in ("bindings", "required_counts", "label_to_asset", "matches", "version")}
    if isinstance(entries, list):
        keys = [row.get("id", row.get("name")) for row in entries]
        if len(set(keys)) != len(keys):
            raise ValueError("Duplicate asset ID")
        entries = dict(zip(keys, entries))
    if not isinstance(entries, dict):
        raise ValueError("Index assets by symbol ID")
    assets = {}
    bindings = {}
    for key, row in entries.items():
        row = {"source": row} if isinstance(row, str) else dict(row)
        source = row.get("source", row.get("file", row.get("path", row.get("svg", row.get("svg_file")))))
        if not isinstance(key, str) or not re.fullmatch(r"[\w.-]+", key) or not isinstance(source, str):
            raise ValueError("Declare a symbol ID and SVG source for every asset")
        if not source.lower().endswith(".svg"):
            raise ValueError("A reusable symbol requires SVG " + key)
        ctx.source(source)
        assets[key] = {**row, "source": source}
        labels = row.get("labels", row.get("label", row.get("match_labels", [])))
        for label in [labels] if isinstance(labels, str) else labels:
            if label in bindings and bindings[label] != key:
                raise ValueError("Ambiguous label binding " + label)
            bindings[label] = key
    mapping = data.get("bindings", data.get("label_to_asset", data.get("matches", plan.get("bindings", {}))))
    if isinstance(mapping, list):
        pairs = [(row.get("label", row.get("id")), row.get("asset", row.get("symbol"))) for row in mapping]
    else:
        pairs = list(mapping.items())
    for label, key in pairs:
        if isinstance(key, dict):
            key = key.get("asset", key.get("symbol"))
        if key not in assets or (label in bindings and bindings[label] != key):
            raise ValueError("Unregistered or conflicting symbol binding " + str(label))
        bindings[label] = key
    plan["assets"] = assets
    plan["bindings"] = bindings
    plan["required_counts"] = data.get("required_counts", plan.get("required_counts", {}))
    if not isinstance(plan["required_counts"], dict):
        raise ValueError("Map required_counts from IDs to counts")


def auto_figures(ctx, plan):
    products = plan.get("figures")
    compose = plan.get("compose")
    if isinstance(compose, dict):
        compose = [compose]
    elif compose is True or ("nodes" in plan and not compose):
        compose = [{k: plan[k] for k in ("nodes", "edges", "layout", "product", "columns") if k in plan}]
    elif not compose:
        compose = []
    if products is None:
        icons = {row["source"] for row in plan["assets"].values()}
        for field in ("generated_svg", "generated_image"):
            files = plan.get(field, {})
            icons.update(files.values() if isinstance(files, dict) else [files])
        candidates = [p for p in ctx.sources if p.lower().endswith(".svg") and p not in icons
                      and not set(a.lower() for a in Path(p).parts[:-1]) & {"icons", "assets", "symbols"}]
        products = []
        for name in candidates:
            root = read_svg(ctx.source(name))
            standalone = root.get("data-asset") or root.get("data-role") in ("icon", "symbol")
            standalone = standalone or re.search(r"(?:^|[-_.])(icon|symbol|asset)(?:[-_.]|$)", Path(name).stem, re.I)
            if not standalone:
                products.append({"source": name, "product": Path(name).name})
    if not isinstance(products, list) or not isinstance(compose, list):
        raise ValueError("figures and compose must list diagrams")
    result = []
    for row in products:
        if isinstance(row, str):
            row = {"source": row, "product": Path(row).name}
        if isinstance(row.get("compose"), dict):
            row = {**row, **row["compose"]}
        result.append(dict(row))
    for row in compose:
        result.append({"product": row.get("output", "network.svg"), **row})
    return result


def symbol(root, key, ctx, plan):
    """Embed referenced assets only and isolate internal IDs in each symbol."""
    defs = next((n for n in root if local(n) == "defs"), None)
    if defs is None:
        defs = ET.Element(SVG + "defs")
        root.insert(0, defs)
    existing = [node for node in root.iter() if node.get("id") == key]
    if existing:
        if len(existing) != 1 or local(existing[0]) != "symbol":
            raise ValueError("Reference collides with an existing ID " + key)
        if key not in plan["assets"]:
            return
        if existing[0].get("data-source") == ctx.sources[plan["assets"][key]["source"]]:
            return
        raise ValueError("Cannot replace an existing symbol with a different original " + key)
    if key not in plan["assets"]:
        raise ValueError("Unregistered symbol " + key)
    source = plan["assets"][key]["source"]
    icon = inline_styles(read_svg(ctx.source(source)))
    view = icon.get("viewBox")
    if not view:
        width, height = extent(icon)
        view = f"0 0 {width:g} {height:g}"
    parts = [float(v) for v in re.split(r"[\s,]+", view.strip())]
    if len(parts) != 4 or not all(math.isfinite(v) for v in parts) or min(parts[2:]) <= 0:
        raise ValueError("Invalid asset viewport " + key)
    wrapper = ET.SubElement(defs, SVG + "symbol", {"id": key, "viewBox": view,
                            "data-source": ctx.sources[source]})
    for attr, value in icon.attrib.items():
        if attr not in ("id", "viewBox", "width", "height", "x", "y"):
            wrapper.set(attr, value)
    for child in icon:
        wrapper.append(deepcopy(child))
    ids = {n.get("id"): key + "--" + n.get("id") for n in wrapper.iter() if n is not wrapper and n.get("id")}
    for node in wrapper.iter():
        for prop, value in list(node.attrib.items()):
            if prop == "id" and node is not wrapper:
                value = ids[value]
            elif prop.split("}")[-1] == "href" and value.startswith("#"):
                value = "#" + ids[value[1:]]
            elif "url(" in value:
                value = re.sub(r"""url\(\s*['"]?#([^'")\s]+)['"]?\s*\)""",
                               lambda m: "url(#" + ids[m[1]] + ")", value)
            node.set(prop, value)


def number(value):
    value = float(str(value).removesuffix("px"))
    if not math.isfinite(value):
        raise ValueError("Invalid coordinates or dimensions")
    return value


def apply_bindings(root, ctx, plan):
    mapping = plan["bindings"]
    if not mapping and not plan["assets"]:
        return
    parents = {child: node for node in root.iter() for child in node}
    selected = {}
    for node in list(visible(root)):
        key = next((mapping[name] for name in (node.get("id"), node.get("data-node"),
                   node.get("data-label"), node.get("aria-label"), *node.get("class", "").split())
                    if name in mapping), None)
        if local(node) == "text":
            label = " ".join("".join(node.itertext()).split())
            key = mapping.get(label, key or (label if label in plan["assets"] else None))
        if not key:
            continue
        group = node
        while group is not None and local(group) not in ("g", "svg"):
            group = parents.get(group)
        if group is None or group is root:
            raise ValueError("An asset label requires an enclosing group " + str(key))
        if group in selected and selected[group] != key:
            raise ValueError("Several assets match one group. Declare explicit bindings")
        selected[group] = key
    for group, key in selected.items():
        symbol(root, key, ctx, plan)
        if any(child.get("href", child.get(XLINK)) == "#" + key for child in group.iter()):
            continue
        bounds = next((n for n in group if local(n) in ("rect", "circle", "ellipse")), None)
        label = next((n for n in group.iter() if local(n) == "text"), None)
        size = number(plan["assets"][key].get("size", plan["icon_size"]))
        if size <= 0:
            raise ValueError("Icon size must be positive")
        if bounds is not None and local(bounds) == "rect":
            x, y = number(bounds.get("x", 0)), number(bounds.get("y", 0))
            height = number(bounds.get("height"))
            size = min(size, height * 0.8, number(bounds.get("width")) * 0.8)
            x, y = x + 0.1 * size, y + (height - size) / 2
        elif bounds is not None:
            rx = number(bounds.get("r", bounds.get("rx")))
            ry = number(bounds.get("r", bounds.get("ry")))
            size = min(size, 1.2 * min(rx, ry))
            x, y = number(bounds.get("cx", 0)) - size / 2, number(bounds.get("cy", 0)) - size / 2
        elif label is not None:
            x = max(0, number(label.get("x", 0)) - size - 6)
            y = max(0, number(label.get("y", 0)) - size * 0.8)
        else:
            raise ValueError("No locatable geometry or label in the bound group")
        use = ET.Element(SVG + "use", {"href": "#" + key, "width": f"{size:g}", "height": f"{size:g}",
                        "x": f"{x:g}", "y": f"{y:g}", "data-asset": key})
        group.insert(list(group).index(label) if label in list(group) else len(group), use)


def compose(ctx, plan, spec):
    """Intersect node boundaries in a shared coordinate system while preserving edge order and direction."""
    nodes, edges = spec["nodes"], spec.get("edges", [])
    if not isinstance(nodes, list) or not nodes or not isinstance(edges, list):
        raise ValueError("compose requires nodes and a list of edges")
    layout = spec.get("layout", "row")
    options = layout if isinstance(layout, dict) else {"type": layout}
    kind = options.get("type", options.get("mode", "row"))
    if kind not in ("row", "column", "grid"):
        raise ValueError("Unknown layout " + str(kind))
    cols = {"row": len(nodes), "column": 1,
            "grid": options.get("columns", spec.get("columns", math.ceil(math.sqrt(len(nodes)))))}[kind]
    if type(cols) is not int or not 1 <= cols <= len(nodes):
        raise ValueError("Grid columns must be a positive integer")
    rows = math.ceil(len(nodes) / cols)
    w = number(options.get("node_width", max(170, 4 * plan["icon_size"])))
    h = number(options.get("node_height", max(64, 1.5 * plan["icon_size"])))
    gap = number(options.get("gap", 70))
    if min(w, h, gap) <= 0:
        raise ValueError("Node sizes and spacing must be positive")
    width, height = 40 + cols * w + (cols - 1) * gap, 40 + rows * h + (rows - 1) * gap
    root = ET.Element(SVG + "svg", {"width": f"{width:g}", "height": f"{height:g}",
                                    "viewBox": f"0 0 {width:g} {height:g}"})
    defs = ET.SubElement(root, SVG + "defs")
    links = ET.SubElement(root, SVG + "g", {"data-layer": "edges"})
    centers = {}
    for i, row in enumerate(nodes):
        if isinstance(row, str):
            row = {"id": row}
        ident = row["id"]
        if not isinstance(ident, str) or not ident.strip() or ident in centers:
            raise ValueError("Missing or duplicate node ID")
        label = row.get("label", row.get("text", ident))
        if not isinstance(label, str) or not label.strip():
            raise ValueError("Missing node label " + ident)
        x, y = 20 + (i % cols) * (w + gap), 20 + (i // cols) * (h + gap)
        centers[ident] = x + w / 2, y + h / 2
        group = ET.SubElement(root, SVG + "g", {"data-node": ident, "transform": f"translate({x:g} {y:g})"})
        ET.SubElement(group, SVG + "rect", {"width": f"{w:g}", "height": f"{h:g}",
                      "fill": plan["node_fill"], "stroke": plan["palette"]["ink"]})
        key = row.get("asset", row.get("symbol", row.get("icon", plan["bindings"].get(label))))
        offset = 0
        if key:
            symbol(root, key, ctx, plan)
            size = min(plan["icon_size"], h * 0.75, w * 0.35)
            ET.SubElement(group, SVG + "use", {"href": "#" + key, "x": "8", "y": f"{(h-size)/2:g}",
                          "width": f"{size:g}", "height": f"{size:g}", "data-asset": key})
            offset = size + 12
        ET.SubElement(group, SVG + "text", {"x": f"{(w+offset)/2:g}",
                      "y": f"{h/2 + plan['font_size'] * 0.33:g}", "text-anchor": "middle"}).text = label
    types = {}
    for row in edges:
        start = row.get("from", row.get("source"))
        end = row.get("to", row.get("target"))
        effect = row.get("effect", row.get("type", "activation"))
        effect = {"activate": "activation", "inhibit": "inhibition"}.get(effect, effect)
        if start not in centers or end not in centers or start == end:
            raise ValueError("Invalid edge endpoint or self-loop")
        if effect not in ("activation", "inhibition", "flow"):
            raise ValueError("Unknown edge effect " + str(effect))
        role = "water" if effect == "flow" else effect
        color = plan["palette"][role]
        marker = "edge-" + effect
        if effect not in types:
            types[effect] = ET.SubElement(defs, SVG + "marker", {"id": marker, "markerWidth": "7",
                                         "markerHeight": "8", "refX": "6", "refY": "4", "orient": "auto"})
            shape = ({"d": "M6 0 V8", "stroke": color, "fill": "none"} if effect == "inhibition"
                     else {"d": "M0 0 L6 4 L0 8 Z", "fill": color})
            ET.SubElement(types[effect], SVG + "path", shape)
        a, b = centers[start]
        c, d = centers[end]
        dx, dy = c - a, d - b
        ratio = 0.5 / max(abs(dx) / w, abs(dy) / h)
        coords = (a + ratio * dx, b + ratio * dy, c - ratio * dx, d - ratio * dy)
        ET.SubElement(links, SVG + "line", {"data-from": start, "data-to": end, "data-effect": effect,
                      "data-role": role, "stroke": color, "marker-end": f"url(#{marker})",
                      **dict(zip(("x1", "y1", "x2", "y2"), (f"{n:g}" for n in coords)))})
    return root


def canonical(ctx, plan, item):
    if item["route"] == "compose":
        root = compose(ctx, plan, item["spec"])
    else:
        name = item["source"]
        path = ctx.work / name if item["route"] == "work" else ctx.source(name)
        root = inline_styles(read_svg(path))
        apply_bindings(root, ctx, plan)
    width, height = extent(root)
    backdrop = None
    for node in root:
        if local(node) == "rect" and node.get("x", "0") == "0" and node.get("y", "0") == "0":
            if all(node.get(k) == "100%" or number(node.get(k, 0)) == v
                   for k, v in (("width", width), ("height", height))):
                backdrop = node
                break
    if backdrop is None:
        backdrop = ET.Element(SVG + "rect", {"width": f"{width:g}", "height": f"{height:g}",
                              "fill": plan["background"], "data-background": "true"})
        root.insert(0, backdrop)
    else:
        backdrop.set("data-background", "true")
        if backdrop.get("fill") is None:
            backdrop.set("fill", plan["background"])
    if len({n.get("id") for n in root.iter() if n.get("id")}) != sum(bool(n.get("id")) for n in root.iter()):
        raise ValueError("Duplicate ID after namespacing")
    return root


def counts(root):
    return dict(Counter(node.get("href", node.get(XLINK, "")).lstrip("#")
                        for node in visible(root) if local(node) == "use"))


def check_counts(plan, figures):
    total = Counter()
    by_name = {}
    for row in figures:
        actual = row.get("asset_counts", {})
        total.update(actual)
        by_name[row["product"]] = actual
        by_name[row["source"]] = actual
    def require(actual, settings, label):
        for key, expected in settings.items():
            if type(expected) is not int or expected < 0 or actual.get(key, 0) != expected:
                raise ValueError(f"required_counts mismatch for {key} in {label}. Expected {expected}, observed {actual.get(key, 0)}")
    for key, value in plan["required_counts"].items():
        if isinstance(value, dict):
            if key not in by_name:
                raise ValueError("Missing figure for asset count " + key)
            require(by_name[key], value, key)
        else:
            require(total, {key: value}, "entire series")
    return dict(total)


if __name__ == "__main__":
    # Direct execution of a support module defaults to the read-only case survey.
    from catalog_symbols import catalog, run_stage
    flags = sys.argv[1:] or ["--help"]
    if "--build" not in flags:
        flags = ["--inspect", *flags]
    run_stage(1, catalog, flags)
