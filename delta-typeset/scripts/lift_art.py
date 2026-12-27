import sys; sys.dont_write_bytecode = True

import contextlib
from io import BytesIO
import math
import re

from map_frame import atomic, digest, run_stage, save


def colour(value):
    if not isinstance(value, str) or not re.fullmatch(r"#?[0-9a-fA-F]{6}", value):
        raise ValueError("Use a six-digit hexadecimal RGB color")
    return value.lstrip("#").upper()


def luminance(value):
    levels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in levels]
    return sum(a * b for a, b in zip(linear, (0.2126, 0.7152, 0.0722)))


def contrast(a, b):
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def tokens(plan, background):
    bg = colour(background)
    dark = contrast("FFFFFF", bg) >= contrast("000000", bg)
    panel = "153E4D" if dark else "E5F2F2"
    choices = {"ink": ("F7FCFF" if dark else "122C38", bg),
               "accent": ("7CE7CB" if dark else "006453", bg),
               "panel_ink": ("F7FCFF" if dark else "122C38", panel)}
    result, scores, adjusted = {"panel": panel}, {}, []
    for field, (preferred, base) in choices.items():
        requested = colour(plan.get(field, preferred))
        candidates = (requested, preferred, "FFFFFF", "000000")
        value = next(fg for fg in candidates if contrast(fg, base) >= 4.5)
        if value != requested:
            adjusted.append({"field": field, "requested": requested, "chosen": value, "background": base})
        result[field] = value
        scores[field] = contrast(value, base)
    return result, scores, adjusted


def one_line(value):
    return (isinstance(value, str) and value.strip() == value and bool(value)
            and not re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", value))


def cell_text(value):
    """Empty cells and explicit paragraph breaks carry meaning in research tables."""
    return isinstance(value, str) and not re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029]", value)


def chart_spec(chart):
    """Preserve category labels as text and require a finite observation at every point."""
    if not isinstance(chart, dict):
        raise ValueError("A native chart needs a category and series specification")
    kind = chart.get("type", chart.get("kind", "column"))
    kind = {"column_clustered": "column", "bar_clustered": "bar"}.get(kind, kind)
    if kind not in ("column", "bar", "line"):
        raise ValueError("Use a column, bar or line chart")
    labels = chart.get("categories", chart.get("labels"))
    if not isinstance(labels, list) or not labels or not all(
            one_line(label) or (type(label) in (int, float) and math.isfinite(label)) for label in labels):
        raise ValueError("Supply the ordered station or interval labels for the chart")
    labels = [str(label) for label in labels]
    series = chart.get("series")
    if isinstance(series, dict):
        series = [series] if "values" in series else [{"name": k, "values": v} for k, v in series.items()]
    if series is None and "values" in chart:
        series = [{"name": chart.get("name", chart.get("series_name", "Value")), "values": chart["values"]}]
    if not isinstance(series, list) or not series or len(series) > 8:
        raise ValueError("Supply one to eight named measurement series")
    normalized = []
    for row in series:
        if not isinstance(row, dict) or not one_line(row.get("name")):
            raise ValueError("Each native chart series needs a name")
        values = row.get("values")
        if (not isinstance(values, list) or len(values) != len(labels) or
                any(type(v) not in (int, float) or not math.isfinite(v) for v in values)):
            raise ValueError("A chart requires one finite numeric value per category and series")
        normalized.append({"name": row["name"], "values": values})
    if any(name.startswith("=") for name in labels + [s["name"] for s in normalized]):
        raise ValueError("Workbook labels must be literal text, without formulas")
    result = {"type": kind, "categories": labels, "series": normalized}
    for field in ("title", "unit"):
        if field in chart:
            if not one_line(chart[field]):
                raise ValueError("Chart titles and units must be single-line text")
            result[field] = chart[field]
    return result


def manual_exhibits(page):
    """Resolve one legacy exhibit or one/two ordered comparison columns."""
    keys = ("picture", "table", "chart")
    legacy = [key for key in keys if key in page]
    if "exhibits" not in page:
        if len(legacy) > 1:
            raise ValueError("Use exhibits for two columns instead of combining legacy fields")
        return [{"kind": key, key: page[key]} for key in legacy]
    exhibits = page["exhibits"]
    if legacy or not isinstance(exhibits, list) or not 1 <= len(exhibits) <= 2:
        raise ValueError("Use one or two exhibits without legacy exhibit fields")
    result = []
    for item in exhibits:
        if not isinstance(item, dict):
            raise ValueError("Each exhibit needs exactly one picture, table, chart or lines field")
        present = [key for key in (*keys, "lines") if key in item]
        if len(present) != 1 or item.get("kind", present[0]) != present[0]:
            raise ValueError("Each exhibit needs exactly one matching picture, table, chart or lines field")
        result.append(dict(item, kind=present[0]))
    return result


def page_lines(page):
    """Keep top-level points first, followed by text columns in declaration order."""
    lines = list(page.get("lines", []))
    if "source_slide" not in page:
        for item in manual_exhibits(page):
            if item["kind"] == "lines":
                lines.extend(item["lines"])
    return lines


def table_fill(table, row, palette):
    """Resolve each cell ground explicitly. None denotes the unpainted slide ground."""
    fields = ("header_fill", "row_fill", "stripe_fill")
    colored = any(key in table for key in fields)
    style = table.get("style")
    if style is None:
        style = "zebra" if "stripe_fill" in table else (
            "solid" if colored or not table.get("transparent", True) else "transparent")
    if style not in ("transparent", "solid", "zebra"):
        raise ValueError("Table style must be transparent, solid or zebra")
    if (("transparent" in table and table["transparent"] != (style == "transparent"))
            or (style == "transparent" and colored)):
        raise ValueError("Conflicting table transparency and explicit cell fills")
    if style == "transparent":
        return None
    if row == 0:
        return colour(table.get("header_fill", palette["panel"]))
    if style == "zebra" and row % 2 == 0:
        return colour(table.get("stripe_fill", "244E60" if luminance(palette["panel"]) < 0.18 else "F6FAFA"))
    return colour(table.get("row_fill", palette["panel"]))


def speaker_text(page):
    """Use the supplied script, or build a delivery cue from the actual exhibit."""
    if "source_slide" in page:
        return page["notes"]
    if "notes" in page or "speaker_notes" in page:
        value = page.get("notes", page.get("speaker_notes"))
        if isinstance(value, list) and all(one_line(line) for line in value):
            value = "\n".join(value)
        if not isinstance(value, str) or not value.strip() or re.search(r"[\x00-\x09\x0b-\x1f]", value):
            raise ValueError("Use nonempty speaker notes with ordinary line breaks")
        return value.strip()
    if "exhibits" in page:
        cues = []
        for item in manual_exhibits(page):
            if item["kind"] == "lines":
                cues.append("Relate the field observations to the slide heading.")
            else:
                cues.append(speaker_text({item["kind"]: item[item["kind"]]}))
        return "\n".join(cues)
    if "chart" in page:
        spec = chart_spec(page["chart"])
        names = ", ".join(row["name"] for row in spec["series"])
        return f"Read {names} in category order, beginning with {spec['categories'][0]}. Check the sign of each value."
    if "table" in page:
        return "Read the column headings before comparing rows. The recorded fields are " + ", ".join(page["table"]["head"]) + "."
    if "picture" in page:
        return "Locate the original figure in the source material and explain how it supports the slide title."
    return "Introduce the question behind this heading and explain the scope of the observation. " + page["title"]


def validate_plan(pages):
    if not isinstance(pages, list) or not pages:
        raise ValueError("At least one slide is required")
    needed = set()
    for n, page in enumerate(pages, 1):
        if not isinstance(page, dict) or not one_line(page.get("title")):
            raise ValueError(f"Slide {n} needs a nonempty single-line title")
        lines = page.get("lines", [])
        if not isinstance(lines, list) or not all(map(one_line, lines)):
            raise ValueError(f"Supply the body of slide {n} as separate lines")
        if "subtitle" in page and (not isinstance(page["subtitle"], str)
                                   or not all(map(one_line, page["subtitle"].split("\n")))):
            raise ValueError(f"Supply nonempty subtitle lines for slide {n}")
        for item in manual_exhibits(page):
            kind = item["kind"]
            if kind == "lines":
                if not isinstance(item["lines"], list) or not item["lines"] or not all(map(one_line, item["lines"])):
                    raise ValueError("A text column requires nonempty single-line points")
            elif kind == "chart":
                chart_spec(item["chart"])
            elif kind == "picture":
                if not one_line(item["picture"]):
                    raise ValueError("Supply an image identifier")
                needed.add(item["picture"])
            elif kind == "table":
                validate_table(item["table"])
        speaker_text(page)
    return needed


def validate_table(table):
    if not isinstance(table, dict) or type(table.get("transparent", True)) is not bool:
        raise ValueError("Table transparency must be Boolean")
    for field in ("header_fill", "row_fill", "stripe_fill"):
        if field in table:
            colour(table[field])
    table_fill(table, 0, {"panel": "FFFFFF"})
    head, body = table.get("head"), table.get("body")
    if (not isinstance(head, list) or not head or not all(map(cell_text, head))
            or not isinstance(body, list) or not body):
        raise ValueError("Provide a nonempty header and data rows")
    for row in body:
        if not isinstance(row, list) or len(row) != len(head):
            raise ValueError("Each row must have the same width as the header")
        if any(not (cell_text(v) or (type(v) in (float, int) and math.isfinite(v))) for v in row):
            raise ValueError("Table entries must be finite numbers or text with ordinary line breaks")


def page_index(spec, count):
    number = spec.get("page")
    if type(number) is not int or not 1 <= number <= count:
        raise ValueError("Supply a valid one-based source page number")
    return number - 1


def pdf_bytes(path, spec, locator=None):
    with contextlib.redirect_stdout(sys.stderr):
        try:
            import pymupdf
        except ImportError:
            try:
                import fitz as pymupdf
            except ImportError as exc:
                raise ValueError("Extracting a PDF figure requires PyMuPDF") from exc
    box, dpi = spec.get("box"), spec.get("dpi", 300)
    if (not isinstance(box, list) or len(box) != 4
            or any(type(x) not in (float, int) or not math.isfinite(x) for x in box)):
        raise ValueError("Specify the PDF crop rectangle using four finite point coordinates")
    if type(dpi) is not int or not 72 <= dpi <= 1200:
        raise ValueError("Use an integer resolution of 72–1200 DPI")
    with pymupdf.open(str(path)) as source:
        page = source[page_index(spec, len(source))]
        # get_pixmap and page.rect both use the rotated display coordinates.
        # A second rotation can select a different panel or an empty area.
        display = page.rect
        clip = pymupdf.Rect(box)
        a, b, c, d = box
        if not (display.x0 <= a < c <= display.x1 and display.y0 <= b < d <= display.y1):
            raise ValueError("Empty or out-of-bounds PDF crop")
        ratio = (c - a) / (d - b)
        if (c - a) * (d - b) * (dpi / 72) ** 2 > 40000000:
            raise ValueError("Reduce the crop area or sampling resolution")
        pix = page.get_pixmap(dpi=dpi, clip=clip, colorspace=pymupdf.csRGB, alpha=False)
        if pix.is_unicolor or abs(pix.width / pix.height / ratio - 1) > 0.03:
            raise ValueError("The crop is blank or rounding changed its aspect ratio")
        if locator is not None:
            locator.update(coordinates="display_pt", rotation=page.rotation, dpi=dpi,
                           display_size=[display.width, display.height])
        return pix.tobytes("png")


def embedded_bytes(path, spec, locator=None, deck=None, warnings=None):
    try:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE
    except ImportError as exc:
        raise ValueError("Extracting an image from a deck requires python-pptx") from exc
    from delta_migration import flatten
    if deck is None:
        deck = Presentation(str(path))
    slide = deck.slides[page_index(spec, len(deck.slides))]
    key = spec.get("shape_id")
    found = [s for s in flatten(slide.shapes) if s.shape_id == key and
             (s.shape_type == MSO_SHAPE_TYPE.PICTURE or s.element.tag.endswith("}pic"))]
    if type(key) is not int or len(found) != 1:
        raise ValueError("Identify a unique embedded image on the source slide")
    pic = found[0]
    left, top, right, bottom = pic.crop_left, pic.crop_top, pic.crop_right, pic.crop_bottom
    if min(left, top, right, bottom) < 0 or left + right >= 1 or top + bottom >= 1:
        raise ValueError("The source crop is empty or extends beyond the picture")
    turn = pic.rotation % 360
    xfrm = pic.element.find("./{*}spPr/{*}xfrm")
    flip_h, flip_v = (xfrm is not None and xfrm.get(k) in ("1", "true") for k in ("flipH", "flipV"))
    arbitrary = turn not in (0, 90, 180, 270)
    if warnings is not None and (flip_h or flip_v or arbitrary):
        warnings.append(f"Source slide {spec['page']} picture {key}: applied flipH={flip_h}, "
                        f"flipV={flip_v} and {turn:g}° clockwise rotation to a PNG. Review the image bounds.")
    if locator is not None:
        locator.update(source_slide_emu=[deck.slide_width, deck.slide_height],
                       source_shape_emu=[pic.left, pic.top, pic.width, pic.height],
                       rotation=turn, crop=[left, top, right, bottom], placement="contain")
        if flip_h or flip_v:
            locator.update(flipH=flip_h, flipV=flip_v)
    # Avoid independent axis scaling. Preserve the original bytes when possible.
    if not any((left, top, right, bottom, turn, flip_h, flip_v)):
        return pic.image.blob
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError("Restoring source crop and rotation requires Pillow") from exc
    data, _, (width, height) = bitmap(pic.image.blob, warnings, f"Source slide {spec['page']} picture {key}")
    region = (round(left * width), round(top * height),
              round((1 - right) * width), round((1 - bottom) * height))
    if region[0] >= region[2] or region[1] >= region[3]:
        raise ValueError("The visible region contains less than one pixel")
    with Image.open(BytesIO(data)) as original:
        pixels = original.convert("RGBA").crop(region)
        transpose = getattr(Image, "Transpose", Image)
        # DrawingML mirrors in the cropped picture's own axes before rotating clockwise.
        if flip_h:
            pixels = pixels.transpose(transpose.FLIP_LEFT_RIGHT)
        if flip_v:
            pixels = pixels.transpose(transpose.FLIP_TOP_BOTTOM)
        if arbitrary:
            radians = math.radians(turn)
            c, s = abs(math.cos(radians)), abs(math.sin(radians))
            if ((math.ceil(pixels.width * c + pixels.height * s) + 1)
                    * (math.ceil(pixels.width * s + pixels.height * c) + 1) > 40000000):
                raise ValueError("Rotated image exceeds the pixel budget")
            pixels = pixels.rotate(-turn, resample=getattr(Image, "Resampling", Image).BICUBIC, expand=True)
        elif turn:
            operation = {90: transpose.ROTATE_270, 180: transpose.ROTATE_180, 270: transpose.ROTATE_90}
            pixels = pixels.transpose(operation[turn])
        output = BytesIO()
        pixels.save(output, format="PNG")
        return output.getvalue()


def bitmap(data, warnings=None, label="Figure"):
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise ValueError("Checking the source image size requires Pillow") from exc
    with Image.open(BytesIO(data)) as source:
        convert = source.format in ("BMP", "TIFF", "WEBP", "GIF")
        if not convert and (source.format not in ("PNG", "JPEG") or getattr(source, "n_frames", 1) != 1):
            raise ValueError("Supply a single-frame PNG or JPEG, BMP, TIFF, WebP or GIF")
        if source.width * source.height > 40000000:
            raise ValueError("Image exceeds the pixel budget")
        source.load()
        size = source.size
        ext = "png" if source.format == "PNG" else "jpg"
        if convert or source.getexif().get(274, 1) != 1:
            if convert and warnings is not None:
                warnings.append(f"{label}: converted the first frame of {source.format} to PNG.")
            image = ImageOps.exif_transpose(source)
            size = image.size
            buffer = BytesIO()
            image.convert("RGBA").save(buffer, format="PNG")
            ext, data = "png", buffer.getvalue()
    return data, ext, size


def lift(ctx, prior):
    """Validate page content, extract source figures and select contrasting colors."""
    plan = prior["plan"]
    old = None
    if plan.get("migration"):
        from delta_migration import Presentation
        old = Presentation(str(ctx.source(plan["source"])))
        required = {item["picture"] for page in plan["pages"] for item in page["exhibits"]
                    if item["kind"] == "picture"}
    else:
        required = validate_plan(plan.get("pages"))
    colors, scores, adjusted = tokens(plan, prior["background"])
    page_colors, page_scores = [], []
    for number, layout in enumerate(prior.get("page_layouts", []), 1):
        palette, ratios, changes = tokens(plan, layout["background"])
        page_colors.append(palette)
        page_scores.append(ratios)
        if layout["background"] != prior["background"]:
            adjusted.extend(dict(change, page=number) for change in changes)
    requests = plan.get("art", [])
    if not isinstance(requests, list):
        raise ValueError("Supply art as a list of source records")
    assets, identifiers, warnings = {}, set(), []
    for item in requests:
        if not isinstance(item, dict) or not one_line(item.get("id")) or item["id"] in identifiers:
            raise ValueError("Missing or duplicate image identifier")
        key = item["id"]
        identifiers.add(key)
        if key not in required:
            continue
        path = ctx.source(item["source"])
        suffix = path.suffix.lower()
        locator = {k: item[k] for k in ("page", "box", "shape_id", "dpi") if k in item}
        if suffix == ".pdf":
            data = pdf_bytes(path, item, locator)
        elif suffix == ".pptx":
            data = embedded_bytes(path, item, locator, old, warnings)
            locator["target_slide_emu"] = [prior["width"], prior["height"]]
        elif suffix in (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif"):
            data = path.read_bytes()
        else:
            raise ValueError("Unsupported figure source")
        data, ext, (width, height) = bitmap(data, warnings, item["source"])
        name = f"art-{len(assets) + 1}.{ext}"
        atomic(ctx.work / name, data)
        ctx.pin(name)
        assets[key] = {"file": name, "width": width, "height": height, "ratio": width / height,
                       "sha256": digest(ctx.work / name), "source": item["source"],
                       "locator": locator}
    missing = required - set(assets)
    if missing:
        raise ValueError("Unregistered image " + ", ".join(sorted(missing)))
    result = {"assets": assets, "colors": colors, "contrast": scores, "adjustments": adjusted,
              "page_colors": page_colors, "page_contrast": page_scores, "warnings": warnings}
    save(ctx.work / "palette_assets.json", result)
    ctx.pin("palette_assets.json")
    return result


if __name__ == "__main__":
    run_stage(2, lift)
