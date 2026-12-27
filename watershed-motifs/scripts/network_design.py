import sys; sys.dont_write_bytecode = True

from collections import Counter
from hashlib import sha256
import math
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from catalog_symbols import COLORS, css_hex, extent, load, local, paint, read_svg, requested_files, visible
from catalog_symbols import fingerprint, parse_svg, read_material
from symbol_bounds import path_box


SVG = "{http://www.w3.org/2000/svg}"
XLINK = "{http://www.w3.org/1999/xlink}href"
STYLE_FIELDS = ("palette", "font_family", "font_size", "stroke_width", "corner_radius", "background",
                "node_fill", "max_shift", "icon_size", "rx", "ry", "font_sizes", "palette_list",
                "text_color", "connector_color", "connector_width", "stroke_color", "same_color_stroke",
                "color_remapping", "identity_colors", "role_colors", "class_colors", "inferred_colors")
STYLE_ALIASES = {"background_color": "background", "border_radius": "corner_radius",
                 "line_width": "stroke_width", "colors": "palette", "color_map": "color_remapping"}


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


def font_properties(value):
    """Expand a static CSS font shorthand before comparing its longhand priorities."""
    size = re.search(r"(?:^|\s)(\d*\.?\d+(?:px|pt|pc|in|cm|mm|em|rem|ex|ch|%)|0|"
                     r"xx?-small|small|medium|large|xx?-large|smaller|larger)"
                     r"(?:\s*/\s*([^\s]+))?\s+(.+)$", value.strip(), re.I)
    if not size:
        if value in ("inherit", "initial", "unset"):
            return dict.fromkeys(("font-family", "font-size", "font-style", "font-weight"), value)
        raise ValueError("Invalid CSS font shorthand " + value)
    result = {"font-family": size[3], "font-size": size[1], "font-style": "normal", "font-weight": "normal"}
    if size[2]:
        result["line-height"] = size[2]
    for token in value.strip()[:size.start()].lower().split():
        if token in ("italic", "oblique"):
            result["font-style"] = token
        elif token in ("bold", "bolder", "lighter") or re.fullmatch(r"\d{1,3}|1000", token):
            result["font-weight"] = token
        elif token == "small-caps":
            result["font-variant"] = token
        elif token.endswith(("condensed", "expanded")):
            result["font-stretch"] = token
        elif token != "normal":
            raise ValueError("Invalid CSS font modifier " + token)
    return result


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

        order = 0

        def add(props, rank):
            nonlocal order
            for key, value, important in props:
                order += 1
                priority = (important, *rank, order)
                if key not in chosen or priority >= chosen[key][0]:
                    chosen[key] = priority, value
        if "font" in node.attrib:
            add([("font", node.attrib.pop("font"), False)], (-1, 0, 0, 0))
        for tests, weight, props in rules:
            if matches(node, tests, parents):
                add(props, (0, *weight))
        add(declarations(node.attrib.pop("style", "")), (1, 0, 0, 0))
        inherited.update((key, value) for key, (_, value) in chosen.items() if key.startswith("--"))
        scope[node] = inherited
        if "font" in chosen:
            priority, value = chosen.pop("font")
            for key, part in font_properties(variable(value, inherited)).items():
                if key not in chosen or priority >= chosen[key][0]:
                    chosen[key] = priority, part
        for key, (_, value) in chosen.items():
            if key.startswith("--"):
                continue
            if key.startswith(("on", "data-")) or key in ("id", "href", "class", "aria-label"):
                raise ValueError("CSS cannot change identities, events, references or edge semantics")
            node.set(key, value)
        for key, value in list(node.attrib.items()):
            if "var(" in value:
                value = variable(value, inherited)
            if (key in ("fill", "stroke", "stop-color", "color") and value.lower().startswith("hsl(")
                    and "/" not in value and value.count(",") < 3):
                value = css_hex(value)
            if re.search(r"""url\s*\(\s*['"]?\s*(?!#)[^'"\s]""", value, re.I):
                raise ValueError("Only local style references are supported")
            node.set(key, value)
    for sheet in sheets:
        parents[sheet].remove(sheet)
    return root


def style_map(value, name):
    if not isinstance(value, dict) or any(not isinstance(k, str) or not k.strip() for k in value):
        raise ValueError(name + " needs named entries")
    return value


def normalize_style(plan, *layers):
    """Apply each layer's aliases before merging so inferred defaults cannot win."""
    palette, ordered, sizes = {}, [], {}
    maps = {key: {} for key in ("role_colors", "class_colors", "identity_colors", "inferred_colors",
                                 "color_remapping")}
    for source in layers:
        layer = dict(source)
        for old, new in STYLE_ALIASES.items():
            if old in layer:
                layer.setdefault(new, layer[old])
        for key in STYLE_FIELDS:
            if key in layer and key not in maps and key not in ("font_sizes", "palette", "palette_list"):
                plan[key] = layer[key]
        if "corner_radius" in layer:
            for key in ("rx", "ry"):
                plan[key] = layer.get(key, layer["corner_radius"])
        if "font_sizes" in layer:
            extra = style_map(layer["font_sizes"], "font_sizes")
            sizes.update(extra)
            for label in ("label", "body", "text", "default"):
                if label in extra:
                    plan["font_size"] = layer.get("font_size", extra[label])
                    break
        if "font_size" in layer:
            for label in ("label", "body", "text", "default"):
                if label in sizes and label not in layer.get("font_sizes", {}):
                    sizes[label] = layer["font_size"]
        if "palette" in layer or "palette_list" in layer:
            raw = layer.get("palette", {})
            if isinstance(raw, list):
                if not raw:
                    raise ValueError("A palette array cannot be empty")
                ordered = raw
                # A replacement array supplies new node slots, preserving explicit text and edge roles.
                for role in ("water", "land"):
                    palette.pop(role, None)
                maps["inferred_colors"].clear()
            else:
                palette.update(style_map(raw, "palette"))
                if "palette_list" in layer:
                    ordered = layer["palette_list"]
                    if not isinstance(ordered, list):
                        raise ValueError("palette_list must be an array")
                    maps["inferred_colors"].clear()
                elif not ordered:
                    ordered = [v for k, v in palette.items() if k not in ("ink", "activation", "inhibition")]
                for key in raw:
                    maps["role_colors"].pop(key, None)
        if "text_color" in layer:
            palette["ink"] = layer["text_color"]
            maps["role_colors"].pop("ink", None)
        for key in maps:
            if key in layer:
                for ident, value in style_map(layer[key], key).items():
                    if key == "color_remapping":
                        ident = css_hex(ident).lower()
                    maps[key][ident] = value

    ordered = [css_hex(color) for color in ordered]
    defaults = {**COLORS, **dict(zip(("water", "land"), ordered))}
    palette = {k: css_hex(v) for k, v in {**defaults, **palette}.items()}
    for key, entries in maps.items():
        plan[key] = {name: palette[v] if isinstance(v, str) and v in palette else css_hex(v)
                     for name, v in entries.items()}
    palette.update({k: v for k, v in plan["role_colors"].items() if k in COLORS})
    if palette["activation"].lower() == palette["inhibition"].lower():
        specified = set(plan["role_colors"])
        for layer in layers:
            raw = layer.get("palette", layer.get("colors"))
            if isinstance(raw, dict):
                specified.update(raw)
        if {"activation", "inhibition"} <= specified:
            raise ValueError("Activation and inhibition need distinct colors")
        implicit = "inhibition" if "activation" in specified else "activation"
        palette[implicit] = COLORS["activation" if implicit == "inhibition" else "inhibition"]
    plan["palette"] = palette
    plan["palette_list"] = ordered or [palette["water"], palette["land"]]
    plan["text_color"] = palette["ink"]
    plan["font_sizes"] = sizes
    plan.setdefault("connector_width", plan["stroke_width"])
    plan.setdefault("same_color_stroke", False)
    if type(plan["same_color_stroke"]) is not bool:
        raise ValueError("same_color_stroke must be boolean")
    for key in ("connector_color", "stroke_color"):
        value = plan.get(key)
        plan[key] = css_hex(value) if value is not None else None
    for value in (plan["connector_width"], *sizes.values()):
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 512:
            raise ValueError("Font sizes and connector width must be positive and finite")


def read_config(ctx, plan, explicit=None):
    """Resolve declared configuration before automatically discovered resources."""
    explicit = explicit or {}
    inherit = explicit.get("inherit_config") or explicit.get("inherit") or ctx.case.get("inherit")
    for key in ("style", "assets_map"):
        default = key + ".json"
        name = plan.get(key + "_file", default if default in ctx.sources else None)
        inline = plan.get(key, {})
        if isinstance(inline, str):
            name, inline = inline, {}
        disk = load(ctx.source(name)) if name else {}
        if not isinstance(disk, dict) or not isinstance(inline, dict):
            raise ValueError(key + " configuration must be an object")
        locked = bool(inherit or key + "_file" in explicit or isinstance(explicit.get(key), str))
        if name:
            plan[key + "_file"] = name
        if key == "style":
            # Start a locked file from built-in defaults, including keys omitted from that file.
            layers = (disk,) if locked and name else (disk, inline, explicit)
            normalize_style(plan, *layers)
            for layer in (disk, inline):
                for field in ("figures", "terms_file", "terms"):
                    if field not in explicit and field in layer:
                        plan[field] = layer[field]
        else:
            local = {k: explicit[k] for k in ("assets", "bindings", "required_counts") if k in explicit}
            plan[key] = {**inline, **local, **disk} if locked else {**disk, **inline, **local}
            if inherit and ("required_counts" in explicit or "required_counts" in inline):
                plan[key]["required_counts"] = explicit.get("required_counts", inline.get("required_counts"))
            if (inline or local) and not locked:
                plan.pop(key + "_file", None)
    data = plan["assets_map"]
    entries = data.get("assets", data.get("symbols", data.get("icons", plan.get("assets"))))
    if entries is None:
        entries = {key: value for key, value in data.items()
                   if key not in ("bindings", "required_counts", "label_to_asset", "matches", "version",
                                  "series_products")}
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
        if not isinstance(key, str) or not re.fullmatch(r"[\w.-]+", key):
            raise ValueError("Declare a symbol ID for every asset")
        if source is None:
            source = key + ".svg"
        if (not isinstance(source, str) or not source.lower().endswith(".svg")
                or "\\" in source or ":" in source or any(p in ("", ".", "..") for p in source.split("/"))):
            raise ValueError("A reusable symbol requires a relative SVG source " + key)
        assets[key] = {**row, "source": source}
        if "mode" not in row and "placement" not in row and any(
                flag in plan for flag in ("asset_mode", "binding_mode", "replace_placeholders")):
            assets[key]["mode"] = _placement(row, plan)
        # Validate the source even when a broken binding would otherwise result in zero uses.
        asset_snapshot(ctx, key, assets[key])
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
        if not isinstance(key, str) or key not in assets:
            raise MissingAsset(str(key), str(key) + ".svg", "unregistered binding for " + str(label))
        if label in bindings and bindings[label] != key:
            raise ValueError("Conflicting symbol binding " + str(label))
        bindings[label] = key
    plan["assets"] = assets
    plan["bindings"] = bindings
    plan["required_counts"] = data.get("required_counts", plan.get("required_counts", {}))
    if not isinstance(plan["required_counts"], dict):
        raise ValueError("Map required_counts from IDs to counts")
    inline_map = explicit.get("assets_map")
    plan["counts_explicit"] = ("required_counts" in explicit
                               or isinstance(inline_map, dict) and "required_counts" in inline_map)
    plan["inherited_counts"] = bool(plan.get("inherit") and not plan["counts_explicit"])
    products = data.get("series_products", [])
    if not isinstance(products, list) or not all(isinstance(name, str) for name in products):
        raise ValueError("series_products must list the previous delivery paths")


def auto_figures(ctx, plan):
    products = plan.get("figures")
    compose = plan.get("compose")
    if isinstance(compose, dict):
        compose = [compose]
    elif compose is True or ("nodes" in plan and not compose):
        compose = [{k: plan[k] for k in ("nodes", "edges", "layout", "product", "columns") if k in plan}]
    elif not compose:
        compose = []
    icons = {row["source"] for row in plan["assets"].values()}
    for field in ("generated_svg", "generated_image"):
        files = plan.get(field, {})
        icons.update(files.values() if isinstance(files, dict) else [files])
    req_svgs = sorted(r for r in requested_files(ctx.case) if r.lower().endswith(".svg"))
    req_by_base = {}
    for name in req_svgs:
        req_by_base.setdefault(Path(name).name.casefold(), []).append(name)

    def destination(name):
        matches = req_by_base.get(Path(name).name.casefold(), [])
        if name in matches:
            return name
        return matches[0] if len(matches) == 1 else Path(name).name

    candidates = [p for p in ctx.sources if p.lower().endswith(".svg") and p not in icons
                  and not set(a.lower() for a in Path(p).parts[:-1]) & {"icons", "assets", "symbols"}]
    if products is None:
        products = []
        for name in candidates:
            root = read_svg(ctx.source(name))
            standalone = root.get("data-asset") or root.get("data-role") in ("icon", "symbol")
            standalone = standalone or re.search(r"(?:^|[-_.])(icon|symbol|asset)(?:[-_.]|$)", Path(name).stem, re.I)
            if not standalone:
                products.append({"source": name, "product": destination(name)})
    if not isinstance(products, list) or not isinstance(compose, list):
        raise ValueError("figures and compose must list diagrams")
    result = []
    for row in products:
        if isinstance(row, str):
            if row in ctx.sources:
                row = {"source": row, "product": destination(row)}
            else:
                matches = [name for name in candidates if Path(name).name == Path(row).name]
                if len(matches) > 1:
                    raise ValueError("Ambiguous figure source for " + row)
                row = {"source": matches[0] if matches else row, "product": row}
        if not isinstance(row, dict):
            raise ValueError("Specify a source or product for each figure")
        if "source" in row and "product" not in row:
            row = {**row, "product": destination(row["source"])}
        if isinstance(row.get("compose"), dict):
            row = {**row, **row["compose"]}
        result.append(dict(row))
    for row in compose:
        result.append({"product": row.get("output", "network.svg"), **row})
    return result


class MissingAsset(ValueError):
    def __init__(self, key, source, reason):
        self.key, self.source = key, source
        super().__init__(f"Cannot use asset {key} ({source}): {reason}")


def _asset(ctx, key, row):
    """Parse portable and local sources with identical security and viewport checks."""
    source = row["source"]
    try:
        text = read_material(ctx.source(source)) if source in ctx.sources else row.get("inline_svg")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("missing source SVG and inline_svg")
        checksum = sha256(text.encode("utf-8")).hexdigest()
        if "sha256" in row and row["sha256"] != checksum:
            raise ValueError("SVG sha256 differs from the approved asset")
        icon = inline_styles(parse_svg(text))
        w, h = extent(icon)
        view = icon.get("viewBox", f"0 0 {w:.15g} {h:.15g}")
        if not _has_drawing(icon):
            raise ValueError("empty drawing")
    except (OSError, ValueError, ET.ParseError) as exc:
        raise MissingAsset(key, source, str(exc)) from exc
    return {**row, "inline_svg": text, "sha256": checksum, "viewBox": view}, icon


def asset_snapshot(ctx, key, row):
    return _asset(ctx, key, row)[0]


def _free_id(used, base):
    target = base
    serial = 1
    while target in used:
        serial += 1
        target = f"{base}-{serial}"
    used.add(target)
    return target


def _definition(ctx, plan, key, ident, used):
    """Create a deterministic, isolated copy of every approved shape and local link."""
    info, icon = _asset(ctx, key, plan["assets"][key])
    wrapper = ET.Element(SVG + "symbol", {"id": ident, "viewBox": info["viewBox"],
                        "data-asset": key, "data-source": info["sha256"]})
    for attr, value in icon.attrib.items():
        if attr not in ("id", "viewBox", "width", "height", "x", "y", "data-source", "data-asset"):
            wrapper.set(attr, value)
    wrapper.extend(icon)
    ids = {n.get("id"): _free_id(used, key + "--" + n.get("id"))
           for n in wrapper.iter() if n is not wrapper and n.get("id")}

    def resolve(name):
        if name not in ids:
            raise ValueError(f"Unresolved reference inside asset {key}: {name}")
        return ids[name]

    for node in wrapper.iter():
        for prop, value in list(node.attrib.items()):
            if prop == "id" and node is not wrapper:
                value = ids[value]
            elif prop.split("}")[-1] == "href" and value.startswith("#"):
                value = "#" + resolve(value[1:])
            elif prop in ("aria-labelledby", "aria-describedby"):
                value = " ".join(resolve(name) for name in value.split())
            elif "url(" in value.lower():
                value = re.sub(r"""url\(\s*['"]?#([^'")\s]+)['"]?\s*\)""",
                               lambda m: "url(#" + resolve(m[1]) + ")", value, flags=re.I)
            node.set(prop, value)
    return wrapper


def _verify_definition(root, definition, ctx, plan, key):
    used = {n.get("id") for n in root.iter() if n.get("id")}
    used.difference_update(n.get("id") for n in definition.iter() if n is not definition)
    expected = _definition(ctx, plan, key, definition.get("id"), used)
    if fingerprint(expected) != fingerprint(definition):
        raise ValueError("Embedded symbol differs from the original asset " + key)


def symbol(root, key, ctx, plan):
    """Return the actual local target ID, leaving unrelated IDs and legacy symbols alone."""
    defs = next((n for n in root if local(n) == "defs"), None)
    if defs is None:
        defs = ET.Element(SVG + "defs")
        root.insert(0, defs)
    if key not in plan["assets"]:
        raise MissingAsset(key, key + ".svg", "unregistered symbol")
    for node in defs:
        if local(node) == "symbol" and node.get("data-asset") == key:
            _verify_definition(root, node, ctx, plan, key)
            return node.get("id")
    used = {n.get("id") for n in root.iter() if n.get("id")}
    ident = _free_id(used, "wm-sym-" + key)
    defs.append(_definition(ctx, plan, key, ident, used))
    return ident


def number(value):
    value = float(str(value).removesuffix("px"))
    if not math.isfinite(value):
        raise ValueError("Invalid coordinates or dimensions")
    return value


def _placeholder(node):
    if local(node) not in ("rect", "circle", "ellipse", "path"):
        return False
    if any(node.get(k) for k in ("data-from", "data-to", "data-effect", "marker",
                                  "marker-start", "marker-mid", "marker-end")):
        return False
    return local(node) != "path" or paint(node, "fill") != "none"


def _box(node):
    if local(node) == "rect":
        return tuple(number(node.get(k, 0)) for k in ("x", "y", "width", "height"))
    if local(node) == "path":
        return path_box(node.get("d", ""))
    rx, ry = (number(node.get("r", node.get(k, 0))) for k in ("rx", "ry"))
    return number(node.get("cx", 0)) - rx, number(node.get("cy", 0)) - ry, 2*rx, 2*ry


def _placement(row, plan):
    mode = row.get("mode", row.get("placement", plan.get("asset_mode", plan.get("binding_mode", "auto"))))
    if row.get("replace_placeholder", plan.get("replace_placeholders", False)):
        return "replace"
    if mode in ("replace", "placeholder", "replace_placeholder"):
        return "replace"
    if mode in ("container", "embed", "inset"):
        return "embed"
    if mode != "auto":
        raise ValueError("Unrecognized asset placement " + str(mode))
    return "auto"


def _place_icon(group, key, target, plan, matched):
    """Replace one geometry in place, or insert an icon behind the label in a card."""
    row = plan["assets"][key]
    mode = _placement(row, plan)
    direct = local(group) == "svg"
    shapes = ([matched] if _placeholder(matched) else
              [] if direct else [node for node in group if _placeholder(node)])
    label = matched if local(matched) == "text" else next(
        (node for node in group if local(node) == "text"), None)
    if label is None and not direct:
        label = next((node for node in visible(group) if local(node) == "text"), None)
    if label is not None:
        lx, ly = (number(re.split(r"[,\s]+", label.get(k, "0").strip())[0]) for k in ("x", "y"))
    size = number(row.get("size", plan["icon_size"]))
    if size <= 0:
        raise ValueError("Icon size must be positive")
    use = ET.Element(SVG + "use", {"href": "#" + target, "data-asset": key})
    if shapes:
        shape = shapes[0]
        x, y, w, h = _box(shape)
        if min(w, h) <= 0:
            raise ValueError("A placeholder requires positive width and height")
        if shape.get("transform"):
            use.set("transform", shape.get("transform"))
        inside = label is not None and x <= lx <= x+w and y <= ly <= y+h
        index = list(group).index(shape)
        if mode == "replace" and len(shapes) > 1:
            raise ValueError("Specify which placeholder to replace in a multi-shape group")
        if mode == "replace" or (mode == "auto" and len(shapes) == 1 and not inside):
            for attr, value in shape.attrib.items():
                if attr != "data-asset" and (attr in ("id", "class", "opacity", "display", "visibility",
                        "clip-path", "mask", "role") or attr.startswith(("aria-", "data-"))):
                    use.set(attr, value)
            use.extend(shape)
            use.tail = shape.tail
            group.remove(shape)
        else:
            index += 1
            size = min(size, 0.8*w, 0.8*h)
            x += 0.1*size
            y += (h - size)/2
            w = h = size
    elif label is not None and mode != "replace":
        index = list(group).index(label) if label in group else len(group)
        x, y, w, h = max(0, lx-size-6), max(0, ly-size*0.8), size, size
    else:
        raise ValueError("No locatable placeholder or label for asset " + key)
    for attr, value in zip(("x", "y", "width", "height"), (x, y, w, h)):
        use.set(attr, format(value, ".15g"))
    group.insert(index, use)


def apply_bindings(root, ctx, plan):
    from bind_terms import label_text
    mapping, assets = plan["bindings"], plan["assets"]
    if not assets:
        return
    parents = {child: node for node in root.iter() for child in node}
    selected = {}
    for node in visible(root):
        tag = local(node)
        if tag not in ("g", "text", "use") and not _placeholder(node):
            continue
        names = [node.get(k) for k in ("id", "data-node", "data-asset", "data-label", "aria-label")]
        names.extend(node.get("class", "").split())
        if tag == "text":
            names.append(" ".join(label_text(node).split()))
        explicit = next((mapping[n] for n in names if n in mapping), None)
        key = explicit or next((n for n in names if n in assets), None)
        if key is None:
            continue
        group = node if tag == "g" else parents[node]
        if tag == "text" and group is not root:
            # A label-only subgroup still describes the enclosing card or placeholder.
            ancestor = group
            while ancestor is not root:
                if any(_placeholder(child) or local(child) == "use" for child in ancestor):
                    group = ancestor
                    break
                ancestor = parents[ancestor]
        slot = node if group is root else group
        prior = selected.get(slot)
        if prior:
            if bool(explicit) == prior[0] and key != prior[1]:
                raise ValueError("Several assets match one group. Declare explicit bindings")
            if prior[0] and not explicit or (prior[0] == bool(explicit) and tag not in ("use", "text")):
                continue
        selected[slot] = bool(explicit), key, group, node
    for _, key, group, matched in selected.values():
        target = symbol(root, key, ctx, plan)
        if local(matched) == "use":
            matched.attrib.pop(XLINK, None)
            matched.set("href", "#" + target)
            matched.set("data-asset", key)
        elif local(group) == "svg" or not any(
                n.get("href", n.get(XLINK)) == "#" + target for n in visible(group) if local(n) == "use"):
            _place_icon(group, key, target, plan, matched)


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
            target = symbol(root, key, ctx, plan)
            size = min(plan["icon_size"], h * 0.75, w * 0.35)
            ET.SubElement(group, SVG + "use", {"href": "#" + target, "x": "8", "y": f"{(h-size)/2:g}",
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


def canonical(ctx, plan, item, source_evidence=None):
    if item["route"] == "compose":
        root = compose(ctx, plan, item["spec"])
    else:
        name = item["source"]
        path = ctx.work / name if item["route"] == "work" else ctx.source(name)
        root = inline_styles(read_svg(path))
    if source_evidence is not None:
        from catalog_symbols import scientific_snapshot
        source_evidence.update(scientific_snapshot(root))
    if item["route"] != "compose":
        apply_bindings(root, ctx, plan)
    from catalog_symbols import view_box
    x0, y0, width, height = view_box(root) or [0, 0, *extent(root)]
    backdrop = None
    for node in root:
        if (local(node) == "rect" and number(node.get("x", 0)) == x0
                and number(node.get("y", 0)) == y0 and not node.get("transform")):
            if all(node.get(k) == "100%" or number(node.get(k, 0)) == v
                   for k, v in (("width", width), ("height", height))):
                backdrop = node
                break
    if backdrop is None:
        backdrop = ET.Element(SVG + "rect", {"width": f"{width:g}", "height": f"{height:g}",
                              "fill": plan["background"], "data-background": "true"})
        if x0 or y0:
            backdrop.attrib.update(x=str(x0), y=str(y0))
        root.insert(0, backdrop)
    else:
        backdrop.set("data-background", "true")
        if backdrop.get("fill") is None:
            backdrop.set("fill", plan["background"])
    if len({n.get("id") for n in root.iter() if n.get("id")}) != sum(bool(n.get("id")) for n in root.iter()):
        raise ValueError("Duplicate ID after namespacing")
    return root


def _hidden(node):
    value = paint(node, "opacity", "1").strip().removesuffix("%")
    return (paint(node, "display") == "none" or paint(node, "visibility") in ("hidden", "collapse")
            or (value not in ("inherit", "unset") and number(value) <= 0))


def _positive_length(value):
    return number(re.sub(r"(?:%|px|pt|mm|cm|in)$", "", value.strip())) > 0


def _has_drawing(root):
    """Check reachable painted primitives, excluding unused definitions and empty paths."""
    ids = {n.get("id"): n for n in root.iter() if n.get("id")}

    def drawn(node, inherited, active):
        if node in active or _hidden(node):
            return False
        tag = local(node)
        style = {k: node.get(k) if node.get(k) not in (None, "inherit", "unset") else v
                 for k, v in inherited.items()}
        if tag == "use":
            target = ids.get(node.get("href", node.get(XLINK, "")).removeprefix("#"))
            return target is not None and drawn(target, style, active | {node})
        if tag in ("svg", "symbol", "g", "a", "switch"):
            return any(drawn(child, style, active | {node}) for child in node if local(child) != "symbol")
        if tag in ("defs", "metadata", "title", "desc", "style"):
            return False
        def painted(channel):
            color = style[channel].lower()
            if color in ("none", "transparent") or not _positive_length(style[channel + "-opacity"]):
                return False
            if color.startswith(("#", "rgb", "hsl")):
                from tune_roles import alpha
                return alpha(color) > 0
            return True
        stroke = painted("stroke") and _positive_length(style["stroke-width"])
        if not stroke and not painted("fill"):
            return False
        if tag == "path":
            if not node.get("d", "").strip():
                return False
            _, _, w, h = path_box(node.get("d"))
            return min(w, h) > 0 or stroke and max(w, h) > 0
        if tag in ("rect", "circle", "ellipse"):
            fields = {"rect": ("width", "height"), "circle": ("r",), "ellipse": ("rx", "ry")}
            return all(_positive_length(node.get(k, "0")) for k in fields[tag])
        if tag == "line":
            return stroke and any(node.get(k+"1", "0") != node.get(k+"2", "0") for k in ("x", "y"))
        if tag in ("polygon", "polyline"):
            values = re.split(r"[\s,]+", node.get("points", "").strip())
            return len(values) >= (4 if stroke else 6) and len(values) % 2 == 0
        return False

    return drawn(root, {"fill": "black", "stroke": "none", "fill-opacity": "1",
                        "stroke-opacity": "1", "stroke-width": "1"}, set())


def counts(root, ctx=None, plan=None):
    """Count logical assets only after checking each visible use and its local definition."""
    symbols = {s.get("id"): s for d in root.iter() if local(d) == "defs" for s in d if local(s) == "symbol"}
    parents = {child: node for node in root.iter() for child in node}
    actual, verified = Counter(), set()
    for node in visible(root):
        if local(node) != "use":
            continue
        ref = node.get("href", node.get(XLINK, ""))
        if not ref.startswith("#") or node.get(XLINK, ref) != ref or ref[1:] not in symbols:
            raise ValueError("Missing or ambiguous local symbol " + ref)
        target = symbols[ref[1:]]
        key = node.get("data-asset", target.get("data-asset", ref[1:]))
        if not key or key != target.get("data-asset", ref[1:]):
            raise ValueError("Incorrect asset identity " + ref)
        ancestor = node
        while ancestor is not None:
            if _hidden(ancestor):
                raise ValueError("A hidden use cannot satisfy an asset count " + key)
            ancestor = parents.get(ancestor)
        if any(not _positive_length(node.get(attr, "1")) for attr in ("width", "height")):
            raise ValueError("Empty asset viewport " + key)
        if target not in verified:
            if not _has_drawing(target):
                raise ValueError("Symbol contains no visible drawing " + key)
            if plan is not None and key in plan["assets"]:
                _verify_definition(root, target, ctx, plan, key)
            verified.add(target)
        actual[key] += 1
    return dict(actual)


def _aliases(name):
    return {name, Path(name).name, Path(name).stem}


def _new_batch(plan, figures):
    """An exported count table describes its own panel set, unless explicitly reassigned."""
    if plan.get("counts_explicit"):
        return False
    previous = set(plan.get("assets_map", {}).get("series_products", []))
    current = {row["product"] for row in figures}
    if not previous:
        return bool(plan.get("inherited_counts"))
    return previous != current and (plan.get("inherited_counts") or previous.isdisjoint(current))


def delivery_counts(plan, figures):
    """Keep original count axes for this batch. Start the next handoff at the verified panels."""
    if _new_batch(plan, figures):
        return {row["product"]: row["asset_counts"] for row in figures if row.get("asset_counts")}
    return plan.get("required_counts", {})


def check_counts(plan, figures):
    """Resolve unique product aliases, then validate both orientations and series totals."""
    total, aliases = Counter(), {}
    for index, row in enumerate(figures):
        total.update(row.get("asset_counts", {}))
        for name in (row["product"], row.get("source")):
            if name:
                for alias in _aliases(name):
                    aliases.setdefault(alias, set()).add(index)
    previous = plan.get("assets_map", {}).get("series_products", [])
    historical = {a for name in previous for a in _aliases(name)}
    inherited = _new_batch(plan, figures)
    assets = set(plan.get("assets", {}))
    known = assets.union(total)
    requested = set()

    def require(key, expected, name=None):
        if type(expected) is not int or expected < 0:
            raise ValueError("required_counts expects nonnegative integers for " + key)
        if name is None:
            if inherited and previous:
                return
            actual, label = total, "entire series"
        else:
            matches = aliases.get(name, set())
            if not matches and inherited and (not previous or name in historical):
                return
            if len(matches) != 1:
                reason = "Ambiguous" if matches else "Missing"
                raise ValueError(f"{reason} figure for required_counts: {name}")
            row = figures[next(iter(matches))]
            actual, label = row.get("asset_counts", {}), row["product"]
        if expected and key not in known:
            raise MissingAsset(key, key + ".svg", "required_counts has no registered or embedded symbol")
        requested.add(key)
        observed = actual.get(key, 0)
        if observed != expected:
            raise ValueError(f"required_counts mismatch for {key} in {label}. Expected {expected}, observed {observed}")

    for key, value in plan.get("required_counts", {}).items():
        if not isinstance(value, dict):
            require(key, value)
            continue
        by_asset = key in known or (key not in aliases and any(k in aliases for k in value))
        if by_asset and key in aliases:
            if any(k in known and k in aliases for k in value):
                raise ValueError("Ambiguous figure and asset in required_counts: " + key)
            by_asset = any(k in aliases for k in value)
        for inner, expected in value.items():
            if by_asset:
                require(key, expected, inner)
            else:
                require(inner, expected, key)
    unused = assets - set(total) - requested
    if unused:
        raise ValueError("Registered asset has no visible use: " + ", ".join(sorted(unused)))
    return dict(total)


if __name__ == "__main__":
    # Direct execution of a support module defaults to the read-only case survey.
    from catalog_symbols import catalog, run_stage
    flags = sys.argv[1:] or ["--help"]
    if "--build" not in flags:
        flags = ["--inspect", *flags]
    run_stage(1, catalog, flags)
