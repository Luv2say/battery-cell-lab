import sys; sys.dont_write_bytecode = True

from xml.etree import ElementTree as ET

from mine_pages import run_stage

try:
    from pptx import Presentation
except ImportError:
    Presentation = None


def swatches(master, layout):
    scheme = {}
    for relationship in master.part.rels.values():
        if relationship.reltype.endswith("/theme") and not relationship.is_external:
            root = ET.fromstring(relationship.target_part.blob)
            colors = root.find(".//{*}clrScheme")
            if colors is not None:
                for field in colors:
                    if len(field):
                        scheme[field.tag.split("}")[-1]] = field[0].get("lastClr", field[0].get("val"))
    mapping = master._element.find("{*}clrMap")
    override = layout._element.find(".//{*}overrideClrMapping")
    if override is not None:
        mapping = override
    if mapping is not None:
        scheme.update({key: scheme.get(value) for key, value in mapping.attrib.items()})
    return scheme


def rgb(node, colors):
    if node is None:
        return None
    for elem in node.iter():
        tag = elem.tag.split("}")[-1]
        if tag not in ("srgbClr", "sysClr", "schemeClr"):
            continue
        value = elem.get("lastClr", elem.get("val"))
        if tag == "schemeClr":
            value = colors.get(value)
        if value and len(value) == 6 and all(c in "0123456789abcdefABCDEF" for c in value):
            return value.upper()
    return None


def dark_background(color):
    values = [int(color[k:k + 2], 16) / 255 for k in (0, 2, 4)]
    linear = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in values]
    return sum(c * v for c, v in zip((0.2126, 0.7152, 0.0722), linear)) < 0.179


def clear_region(width, height, decorations):
    """Find the largest inset rectangle that misses all master and layout decorations."""
    left, top = round(width * 0.045), round(height * 0.055)
    right, bottom, gap = width - left, height - top, round(height * 0.014)
    blocks = [(max(left, a - gap), max(top, b - gap), min(right, c + gap), min(bottom, d + gap))
              for a, b, c, d in decorations]
    blocks = [(a, b, c, d) for a, b, c, d in blocks if a < c and b < d]
    if len(blocks) > 120:
        raise ValueError("Master decorations leave too little room for a readable layout")
    best, area = None, 0
    for x0 in {left, *(box[2] for box in blocks)}:
        for x1 in {right, *(box[0] for box in blocks)}:
            if x1 - x0 < width * 0.50:
                continue
            y0 = top
            occupied = sorted((b, d) for a, b, c, d in blocks if a < x1 and c > x0)
            for y1, end in occupied + [(bottom, bottom)]:
                size = (x1 - x0) * (y1 - y0)
                if size > area and y1 - y0 >= height * 0.45:
                    best, area = [x0, y0, x1, y1], size
                y0 = max(y0, end)
    return best, area


def profile(master, layout, width, height):
    colors = swatches(master, layout)
    background = None
    decorations = []
    layers = [("master", master), ("layout", layout)]
    show_master = layout._element.get("showMasterSp", "1") not in ("0", "false")
    for label, layer in layers:
        fill = layer._element.find("{*}cSld/{*}bg")
        if fill is not None:
            background = rgb(fill, colors)
        if label == "master" and not show_master:
            continue
        for shape in layer.shapes:
            if shape.is_placeholder:
                continue
            if any(val is None for val in (shape.left, shape.top, shape.width, shape.height)):
                raise ValueError("A decorative object lacks explicit dimensions")
            x, y = shape.left, shape.top
            box = [max(0, x), max(0, y), min(width, x + shape.width), min(height, y + shape.height)]
            if box[0] > box[2] or box[1] > box[3]:
                continue
            if box == [0, 0, width, height]:
                solid = shape._element.find("{*}spPr/{*}solidFill")
                background = rgb(solid, colors) or background
                continue
            decorations.append({"layer": label, "name": shape.name, "box": box})
    safe, area = clear_region(width, height, [d["box"] for d in decorations])
    return {"safe": safe, "available_area": area, "decorations": decorations,
            "background": background, "dark": dark_background(background or "FFFFFF")}


def measure(ctx, prior):
    """Measure the background, ornaments and usable scientific content area."""
    if Presentation is None:
        raise ValueError("Inspecting the slide master requires python-pptx")
    template = prior["plan"].get("template")
    deck = Presentation(str(ctx.source(template))) if template else Presentation()
    width, height = (deck.slide_width, deck.slide_height) if template else (12192000, 6858000)
    if not width or not height or min(width, height) <= 0:
        raise ValueError("Invalid template dimensions")
    options = []
    for m, master in enumerate(deck.slide_masters):
        for k, layout in enumerate(master.slide_layouts):
            entry = profile(master, layout, width, height)
            options.append(dict(entry, master_index=m, layout_index=k, layout_name=layout.name,
                                blank=layout._element.get("type") == "blank",
                                placeholders=len(layout.placeholders)))
    usable = [e for e in options if e["safe"]]
    if not usable:
        raise ValueError("No contiguous safe area clears the master and layout decorations")
    choice = max(usable, key=lambda e: (e["blank"], e["available_area"], -e["placeholders"]))
    return dict(choice, width=width, height=height, template=template, master_count=len(deck.slide_masters),
                layout_count=len(options), units="EMU", template_slide_count=len(deck.slides))


if __name__ == "__main__":
    run_stage(2, measure)
