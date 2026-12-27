import sys; sys.dont_write_bytecode = True

import atexit
import contextlib
from hashlib import sha256
from io import BytesIO
from math import ceil, cos, radians, sin, sqrt
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import secrets
from contextlib import contextmanager
from zipfile import ZipFile

from inventory_deck import atomic, digest, run_stage, slide_order

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None

_LO_PROFILE = None


def _drop_lo_profile():
    global _LO_PROFILE
    if _LO_PROFILE is not None:
        shutil.rmtree(_LO_PROFILE, ignore_errors=True)
        _LO_PROFILE = None


def _lo_profile():
    """Return a private per-process LibreOffice profile directory cleaned on exit or error."""
    global _LO_PROFILE
    if _LO_PROFILE is None or not _LO_PROFILE.is_dir():
        folder = Path(tempfile.gettempdir()) / f"hyd_lo_{os.getpid()}_{secrets.token_hex(6)}"
        folder.mkdir(parents=True, exist_ok=True)
        _LO_PROFILE = folder
    return _LO_PROFILE


atexit.register(_drop_lo_profile)


@contextmanager
def scratch_area():
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def encode(frame):
    stream = BytesIO()
    frame.save(stream, format="PNG", compress_level=1)
    return stream.getvalue()


def bind(ctx, name, data):
    atomic(ctx.work / name, data)
    ctx.pin(name)
    return digest(ctx.work / name)


def inspect_order(path, count):
    with ZipFile(path) as package:
        names = slide_order(package)
        if len(names) != count or not names or len(set(names)) != count:
            raise ValueError("The presentation order differs from the draft inventory")
        return [{"page": n, "part": key, "slide_sha256": sha256(package.read(key)).hexdigest()}
                for n, key in enumerate(names, 1)]


def page_image(ctx, record, image):
    if all(a == b for a, b in image.convert("RGB").getextrema()):
        raise ValueError(f"Slide {record['page']} has a blank or solid preview")
    name = f"page-{record['page']}.png"
    key = bind(ctx, name, encode(image))
    record.update(preview=name, preview_sha256=key, width=image.width, height=image.height)


def outlines(ctx, deck, rows):
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise ValueError("Wireframes require python-pptx") from exc
    presentation = Presentation(str(deck))
    if len(presentation.slides) != len(rows):
        raise ValueError("Incorrect slide count")
    scale = 960 / max(presentation.slide_width, presentation.slide_height)
    size = round(presentation.slide_width * scale), round(presentation.slide_height * scale)
    for slide, row in zip(presentation.slides, rows):
        sheet = Image.new("RGB", size, "#FAFCFE")
        pen = ImageDraw.Draw(sheet)
        objects = []
        for shape in slide.shapes:
            if shape.is_placeholder and shape.has_text_frame and not shape.text.strip():
                continue
            x, y, w, h = shape.left, shape.top, shape.width, shape.height
            if None in (x, y, w, h):
                if shape.is_placeholder:
                    continue
                raise ValueError(f"A shape on slide {row['page']} lacks geometry")
            theta = radians(shape.rotation or 0)
            dx = abs(w * cos(theta)) + abs(h * sin(theta))
            dy = abs(w * sin(theta)) + abs(h * cos(theta))
            bounds = [round(v * scale) for v in
                      (x + (w - dx) / 2, y + (h - dy) / 2, x + (w + dx) / 2, y + (h + dy) / 2)]
            if bounds[2] < 0 or bounds[3] < 0 or bounds[0] > size[0] or bounds[1] > size[1]:
                continue
            kind = ("CHART" if shape.has_chart else "TABLE" if shape.has_table else
                    "IMAGE" if shape._element.tag.endswith("}pic") else
                    "TEXT" if shape.has_text_frame and shape.text.strip() else "SHAPE")
            color = {"TEXT": "#174862", "CHART": "#007566", "TABLE": "#8B4F22",
                     "IMAGE": "#5A3D8A", "SHAPE": "#738BA6"}[kind]
            pen.rectangle(bounds, outline=color, width=3)
            if bounds[2] - bounds[0] > 94 and bounds[3] - bounds[1] > 21:
                pen.text((bounds[0] + 7, bounds[1] + 5), f"{kind}  {shape.shape_id}", fill=color)
            objects.append({"shape_id": shape.shape_id, "kind": kind, "box": bounds})
        if not objects or all(a == b for a, b in sheet.getextrema()):
            raise ValueError(f"Slide {row['page']} has no visible layout object")
        pen.rectangle((0, 0, 200, 22), fill="#912F1D")
        pen.text((8, 5), f"WIREFRAME ONLY  /  {row['page']}", fill="white")
        row["objects"] = objects
        page_image(ctx, row, sheet)


def visible_frames(deck, prepared):
    """Bind edits to source slide numbers and exclude cached dynamic page fields."""
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise ValueError("Text frame inspection requires python-pptx") from exc
    slides = Presentation(str(deck))
    pages = []
    managed_names = {"Heading", "Subtitle", "Takeaway", "SourceNote", "Caption"}
    managed_prefixes = ("Line-", "Col-", "Metric-")
    for index, page in enumerate(slides.slides):
        frames = []
        is_new_slide = prepared["mode"] == "new" or index >= len(prepared["order"])
        original = None if is_new_slide else prepared["order"][index]

        def track(name, text, left, top, width, height):
            if text.strip():
                frames.append((name, text, (left / slides.slide_width, top / slides.slide_height,
                               (left + width) / slides.slide_width, (top + height) / slides.slide_height)))

        def inspect_shapes(shapes, inside_group=False):
            for shape in shapes:
                if hasattr(shape, "shapes"):
                    inspect_shapes(shape.shapes, inside_group=True)
                    continue
                if shape.rotation:
                    continue
                x, y, w, h = shape.left, shape.top, shape.width, shape.height
                if None in (x, y, w, h) or min(w, h) <= 0:
                    continue
                if is_new_slide:
                    if (shape.name in managed_names or shape.name.startswith(managed_prefixes)) and shape.has_text_frame:
                        for paragraph in shape.text_frame.paragraphs:
                            track(shape.name, paragraph.text, x, y, w, h)
                    continue
                if inside_group:
                    continue
                edits = [item for item in prepared["changes"] if item["page"] == original
                         and item.get("shape_id") == shape.shape_id]
                if not edits:
                    continue
                if shape.has_text_frame and any(item["op"] in ("replace", "set_text") for item in edits):
                    for paragraph in shape.text_frame.paragraphs:
                        spans = []
                        for node in paragraph._p:
                            if node.tag.endswith("}r"):
                                spans.append("".join(t.text or "" for t in node.findall("{*}t")))
                            elif node.tag.endswith(("}fld", "}br")):
                                track(shape.name, "".join(spans), x, y, w, h)
                                spans = []
                        track(shape.name, "".join(spans), x, y, w, h)
                if shape.has_table:
                    table = shape.table
                    widths = [col.width for col in table.columns]
                    heights = [row.height for row in table.rows]
                    for r, c in {(item["row"], item["column"]) for item in edits if item["op"] == "cell"}:
                        cell = table.cell(r, c)
                        track(f"{shape.name}[{r},{c}]", cell.text, x + sum(widths[:c]), y + sum(heights[:r]),
                              sum(widths[c:c + cell.span_width]), sum(heights[r:r + cell.span_height]))

        inspect_shapes(page.shapes)
        pages.append(frames)
    return pages


def inspect_ink(page, frames):
    """Check the rendered PDF for overflow, overlapping words and missing text."""
    import unicodedata
    def norm(value):
        return "".join(unicodedata.normalize("NFKC", value).split()).replace("\u00ad", "")
    number = page.number + 1
    width, height = page.rect.width, page.rect.height
    words = sorted(page.get_text("words", clip=(-width, -height, 2 * width, 2 * height)),
                   key=lambda word: word[1])
    active = []
    for word in words:
        x0, y0, x1, y1 = word[:4]
        if x0 < -2 or y0 < -2 or x1 > width + 2 or y1 > height + 2:
            raise ValueError(f"Text outside page {number} bounds {word[4]!r}")
        active = [other for other in active if other[3] > y0]
        for other in active:
            if other[5:7] == word[5:7]:
                continue
            left, top, right, bottom = other[:4]
            overlap = max(0, min(x1, right) - max(x0, left)) * (min(y1, bottom) - y0)
            area = min((x1 - x0) * (y1 - y0), (right - left) * (bottom - top))
            if area > 0 and overlap > 0.6 * area:
                raise ValueError(f"Text overlap on page {number} between {other[4]!r} and {word[4]!r}")
        active.append(word)
    for name, expected, box in frames:
        x0, y0, x1, y1 = box
        actual = page.get_textbox((x0 * width - 3, y0 * height - 3, x1 * width + 3, y1 * height + 3))
        if norm(expected) not in norm(actual):
            raise ValueError(f"Page {number} text frame {name} has clipped or missing words")
    return {"words_checked": len(words), "frames_checked": len(frames), "page": number}


def print_slides(ctx, deck, tool, rows):
    frames = visible_frames(deck, ctx.prior(2))
    with contextlib.redirect_stdout(sys.stderr):
        try:
            import pymupdf
        except ImportError:
            try:
                import fitz as pymupdf
            except ImportError as exc:
                raise ValueError("Rendering PDF pages requires PyMuPDF") from exc
    # Give Windows a short, private profile even in deeply nested case folders.
    with scratch_area() as scratch:
        destination = Path(scratch).resolve()
        profile_dir = _lo_profile()
        # A fresh output directory and an isolated profile exclude stale exports.
        cmd = [tool, "-env:UserInstallation=" + profile_dir.resolve().as_uri(),
               "--headless", "--norestore", "--nolockcheck", "--nologo", "--nodefault",
               "--convert-to", "pdf:impress_pdf_Export", "--outdir", str(destination), str(deck)]
        try:
            proc = subprocess.run(cmd, cwd=destination, capture_output=True, stdin=subprocess.DEVNULL,
                                  env=dict(os.environ, SAL_DISABLE_OPENCL="1"),
                                  timeout=int(os.environ.get("SOFFICE_TIMEOUT", "90")),
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            _drop_lo_profile()
            raise
        pdf = destination / (deck.stem + ".pdf")
        if proc.returncode or not pdf.is_file() or not pdf.stat().st_size:
            _drop_lo_profile()
            raise ValueError(f"LibreOffice did not produce a new PDF, exit code {proc.returncode}")
        with pymupdf.open(str(pdf)) as document:
            if len(document) != len(rows):
                raise ValueError("PDF slide count differs. Check hidden slides and show settings")
            for row, page in zip(rows, document):
                dpi = min(144, int(216000 / max(page.rect.width, page.rect.height)))
                if dpi < 1:
                    raise ValueError("Unsupported preview page dimensions")
                pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
                if pix.is_unicolor:
                    raise ValueError(f"Page {page.number + 1} rendered as a solid color")
                plan = ctx.prior(1)["plan"]
                if bool(plan.get("template")) and plan.get("render", "auto") == "auto":
                    try:
                        row["ink"] = inspect_ink(page, frames[page.number])
                    except ValueError as exc:
                        row["ink"] = {"page": page.number + 1, "warning": str(exc)}
                else:
                    row["ink"] = inspect_ink(page, frames[page.number])
                image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                row.update(dpi=dpi, text_characters=len(page.get_text().strip()))
                page_image(ctx, row, image)
        return bind(ctx, "revised.pdf", pdf.read_bytes())


def contact_sheet(ctx, rows, mode):
    """Check each preview before arranging the numbered contact sheet in presentation order."""
    count = len(rows)
    columns = min(4, ceil(sqrt(count)))
    height = ceil(count / columns)
    ratio = rows[0]["height"] / rows[0]["width"]
    tile_w = min(540, round(460 / max(0.2, ratio)), int(sqrt(32000000 / (count * ratio))))
    tile_h = round(tile_w * ratio)
    if min(tile_w, tile_h) < 75:
        raise ValueError("The page count or aspect ratio would make the contact sheet illegible")
    gap, title = 16, 28
    stride_x, stride_y = tile_w + gap, tile_h + title + gap
    canvas = Image.new("RGB", (columns * stride_x + gap, height * stride_y + gap), "#E6EFF1")
    palette = "#174658" if mode == "libreoffice" else "#912F1D"
    title_text = "PDF" if mode == "libreoffice" else "WIREFRAME"
    brush = ImageDraw.Draw(canvas)
    for index, row in enumerate(rows):
        path = ctx.work / row["preview"]
        if (row["page"] != index + 1 or path.name != f"page-{index + 1}.png"
                or digest(path) != row["preview_sha256"]):
            raise ValueError("A preview changed or has an invalid position")
        x = gap + stride_x * (index % columns)
        y = gap + stride_y * (index // columns)
        brush.rectangle((x, y, x + tile_w - 1, y + title - 1), fill=palette)
        brush.text((x + 8, y + 7), f"{index + 1:02d} / {count:02d}   {title_text}", fill="white")
        with Image.open(path) as image:
            image.thumbnail((tile_w, tile_h), getattr(Image, "Resampling", Image).LANCZOS)
            left, top = x + (tile_w - image.width) // 2, y + title + (tile_h - image.height) // 2
            canvas.paste(image, (left, top))
            row["tile"] = [left, top, left + image.width, top + image.height]
    return bind(ctx, "overview.png", encode(canvas))


def preview(ctx, prior):
    """Render in presentation order and distinguish PDF-based previews from geometry checks."""
    if Image is None:
        raise ValueError("Generating previews requires Pillow")
    deck = ctx.work / prior["deck"]
    if digest(deck) != prior["deck_sha256"]:
        raise ValueError("The candidate differs from the preceding gate")
    rows = inspect_order(deck, prior["page_count"])
    choice = ctx.prior(1)["plan"].get("render", "auto")
    if choice not in ("required", "auto", "wireframe"):
        raise ValueError("Unknown rendering strategy")
    options = ("soffice.com", "soffice.exe") if os.name == "nt" else ("libreoffice", "soffice")
    paths = [shutil.which(name) for name in options] if os.environ.get("PATH") else []
    tool = next((name for name in paths if name), None)
    if choice == "required" and not tool:
        raise ValueError("Required rendering needs LibreOffice")
    if choice == "wireframe" or not tool:
        mode, pdf, pdf_sha = "wireframe", None, None
        why = "Wireframes requested" if choice == "wireframe" else "LibreOffice unavailable"
        reason = why + ". Only object geometry was checked. Text, charts and font substitution remain unverified"
        outlines(ctx, deck, rows)
    else:
        mode, pdf, reason = "libreoffice", "revised.pdf", ""
        try:
            pdf_sha = print_slides(ctx, deck, tool, rows)
        except subprocess.TimeoutExpired as exc:
            if choice == "required":
                raise ValueError(f"Required LibreOffice export timed out after {exc.timeout} seconds") from exc
            mode, pdf, pdf_sha = "wireframe", None, None
            reason = f"LibreOffice timed out after {exc.timeout} seconds. Preview covers geometry only."
            outlines(ctx, deck, rows)
        except ValueError as exc:
            if choice == "required" or not isinstance(exc.__cause__, ImportError):
                raise
            mode, pdf, pdf_sha = "wireframe", None, None
            reason = "Optional PDF renderer unavailable. Only object geometry was checked"
            outlines(ctx, deck, rows)
    sheet_sha = contact_sheet(ctx, rows, mode)
    if digest(deck) != prior["deck_sha256"]:
        raise ValueError("The deck changed during projection")
    warnings = [reason] if reason else []
    for row in rows:
        ink_warn = (row.get("ink") or {}).get("warning")
        if ink_warn:
            warnings.append(ink_warn)
    return {"mode": mode, "reason": reason, "warnings": warnings,
            "deck_sha256": prior["deck_sha256"],
            "sheet": "overview.png", "sheet_sha256": sheet_sha, "pdf": pdf, "pdf_sha256": pdf_sha,
            "previews": [r["preview"] for r in rows], "page_count": len(rows), "pages": rows}


if __name__ == "__main__":
    run_stage(3, preview)
