"""Fast PDF export for the small text, table and picture fixtures in test_tideway."""

import sys; sys.dont_write_bytecode = True

import contextlib
from pathlib import Path
from subprocess import CompletedProcess, run

try:
    from pptx import Presentation
    from pptx.enum.dml import MSO_FILL
    from pptx.enum.shapes import MSO_SHAPE_TYPE
except ImportError as exc:
    raise RuntimeError("PDF fixtures require python-pptx") from exc

with contextlib.redirect_stdout(sys.stderr):
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf


def _rgb(value):
    return tuple(channel / 255 for channel in bytes.fromhex(str(value)))


def _label(page, frame, box):
    if not frame.text.strip():
        return
    # These fixtures have a single styled run per shape or cell.
    font = frame.paragraphs[0].runs[0].font
    face = "hebo" if font.bold else "helv"
    advance = pymupdf.get_text_length(frame.text, fontname=face, fontsize=1)
    size = min(font.size.pt, (box.width - 6) / advance, box.height * 0.67)
    baseline = (box.y0 + box.y1) / 2 + 0.38 * size
    page.insert_text((box.x0 + 3, baseline), frame.text, fontsize=size,
                     fontname=face, color=_rgb(font.color.rgb))


def synthetic_export(command, *args, stripe=False, **kwargs):
    """Replace only the external converter. Re-read the candidate deck on each pass."""
    if "--convert-to" not in command:
        return run(command, *args, **kwargs)
    source = Path(command[-1])
    target = Path(command[command.index("--outdir") + 1]) / (source.stem + ".pdf")
    deck = Presentation(str(source))
    ground = _rgb(deck.slide_master.background.fill.fore_color.rgb)
    with pymupdf.open() as pdf:
        for slide in deck.slides:
            page = pdf.new_page(width=deck.slide_width.pt, height=deck.slide_height.pt)
            page.draw_rect(page.rect, color=None, fill=ground)
            for band in deck.slide_master.shapes:
                if band.name.startswith("Watershed strip "):
                    x, y = band.left.pt, band.top.pt
                    page.draw_rect((x, y, x + band.width.pt, y + band.height.pt),
                                   color=None, fill=_rgb(band.fill.fore_color.rgb))
            for shape in slide.shapes:
                x, y = shape.left.pt, shape.top.pt
                bounds = pymupdf.Rect(x, y, x + shape.width.pt, y + shape.height.pt)
                if shape.has_table:
                    for index, row in enumerate(shape.table.rows):
                        x = bounds.x0
                        for column, cell in zip(shape.table.columns, row.cells):
                            box = pymupdf.Rect(x, y, x + column.width.pt, y + row.height.pt)
                            # A theme stripe affects transparent cells until repaired explicitly.
                            if cell.fill.type == MSO_FILL.SOLID:
                                page.draw_rect(box, color=None, fill=_rgb(cell.fill.fore_color.rgb))
                            elif stripe and index == 1:
                                page.draw_rect(box, color=None, fill=_rgb("D0D8E7"))
                            _label(page, cell.text_frame, box)
                            x = box.x1
                        y += row.height.pt
                elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    page.insert_image(bounds, stream=shape.image.blob)
                elif shape.has_text_frame:
                    _label(page, shape.text_frame, bounds)
        # Keep the vector geometry and text layer at half scale. The audit maps
        # frames by page fractions, and even the reduced previews are 864 px wide.
        with pymupdf.open() as proof:
            for page in pdf:
                reduced = proof.new_page(width=page.rect.width / 2, height=page.rect.height / 2)
                reduced.show_pdf_page(reduced.rect, pdf, page.number)
            proof.save(str(target))
    return CompletedProcess(command, 0, stdout=b"", stderr=b"")
