# Preserving a watershed template while moving scientific content

Each stage reads the previous gate and verifies the original source snapshot, plan, pins and parent digest. Use the [container commands](../SKILL.md) to inspect and build. For a local `case/input` folder, append `--sandbox case` and save any work plan as `case/app/work/fit.json`. To run individual gates with the same `ROOT` setting, use the following commands.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=/skills/delta-typeset
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/map_frame.py" --sandbox case
python3 -B "$ROOT/scripts/lift_art.py" --sandbox case
python3 -B "$ROOT/scripts/mount_content.py" --sandbox case
python3 -B "$ROOT/scripts/inspect_fit.py" --stage 4 --sandbox case
```

## 1. Map the source and protected design

Leave `pages` empty for a complete transfer from `source` into `template`. For a paper-based plan, check the source captions, station names and measurement snippets in `delta_digest.md` and `delta.starter.json`. Document entries use PDF page numbers, outlines and inferred font levels. Text files use logical pages split by form feeds or TeX page breaks. The inventory samples up to 64 measured quantities per document. Scanned documents need a text layer. No TeX compilation or OCR occurs.

The first gate records all usable master/layout pairs in `layout_catalog`, with `unavailable_layouts` explaining rejected designs. Each slot includes its native index, type, available geometry, default size and Latin and East Asian faces. `page_layouts` follows slide order. The top-level layout describes the first page for older readers. A global zero-based index selection locks a single design. Omitting it enables per-page matching.

| Page | Preferred native slots |
| --- | --- |
| Cover | Centered title or title plus subtitle, preferably Title Slide |
| Short section break | Section Header for a heading alone, without measurements or exhibits |
| Results, tables, charts and figures | Title and Content, with Title Only as a fallback |
| Paired exhibits or side-by-side text and figure | Two Content or Comparison |

A forced or fallback Blank layout carries a reason. A quantitative results page cannot automatically use Section Header. Source title and subtitle slots take priority. Otherwise the largest text identifies the heading and the next cover block identifies the subtitle. Review ambiguous titles manually.

The safe region uses English Metric Units, 914400 per inch. The solver reserves clearance around decoration bounds, treats a group as one obstacle and clusters dense paths. A layout with insufficient space is excluded. A custom layout with no placeholders can serve as the last Blank fallback. The original masters, layouts, themes and their relationship parts remain byte-identical.

Without `p:bg`, the ground inherits theme `bg1` or white. `background_type` distinguishes solid, gradient, image and pattern fills. The representative color estimates the gradient from its stops, samples the safe area of an embedded image, or uses the native pattern palette. `background_luminance` gives the range for those stops or samples. Review the warning if an undecodable image forced a theme fallback.

## 2. Prepare the field evidence

Register each exhibit image by a unique ID. A PDF crop uses displayed points from the rotated page's top left. For an older PPTX supply the one-based page and its numeric shape ID. The pipeline crops the source, applies local flips and then rotates it clockwise on an expanded canvas. Review the orientation and transparent corners. BMP, TIFF, WebP and GIF inputs use the first frame as PNG. One uniform scale preserves the hydrograph slope. The audit checks the embedded hash, any second crop and aspect error against a 3% limit.

For manual plans, choose one legacy exhibit field or an ordered `exhibits` array of one or two entries. Each uses `picture`, `table`, `chart` or `lines`. See [the paper example](../SKILL.md). Use quoted station identifiers and strings for precision-bearing readings. Native charts accept one to eight named series with finite signed numbers paired to the same ordered categories. Supply units in the optional `unit` field.

## 3. Mount native content

Every populated text slot gets an explicit offset and extent within the selected safe rectangle. The mount removes unused prompts. All body text and exhibits start below the heading. Text uses theme and placeholder defaults, falling back to Arial and Microsoft YaHei. Covers target 36–44 pt, with up to 54 pt for larger native styles. Subtitles target 18–24 pt. Content headings target 24–36 pt, normally at least 20 pt and four points above body and table text. Long headings can wrap and fall to 14 pt with a warning. Review the original claim if an unbreakable token still will not fit.

Tables clear implicit style and banding properties. Use `style` equal to `transparent`, `solid` or `zebra`. Legacy `transparent` remains supported. For explicit fills, supply `header_fill`, `row_fill` and optionally `stripe_fill`. A transparent cell uses the page ground. Each solid cell uses its own color. Manual tables over 11 body rows paginate with repeated headers. Source banners can be one row. Separate comparison columns share the safe width.

Transfer preserves the baseline of each scientific run and paragraph levels. A fresh notes master uses the existing theme. Source notes are compared with the embedded body and exported script. Both slides and notes must contain zero automatic sizing elements. Frozen conflicts are retained and itemized.

## 4. Check data and projected pages

Reopen the package and compare all frozen digests. Verify the actual slide layout, slot ownership, centered wrapping, explicit geometry and title hierarchy across comparable pages. For manual charts the gate independently checks references, caches and worksheet cells. For migrated charts it compares ordered series, classifications, measurements, titles, units, formulas and workbook hashes. Changing chart paint is permitted. The chart and plot backgrounds, ticks, legends and headings must remain readable.

In real-render mode, each conversion runs serially in a private profile. PyMuPDF checks clipped words, overlap, missing frame or table text and the contrast of visible spans, including chart labels and inherited text. On variable backgrounds it checks multiple local samples across a long span. The lowest local contrast governs the 4.5 threshold.

`inherited_render_warnings` records problems confined to frozen artwork, with a 4 pt allowance for font metrics, and unmatched text wholly outside the safe area. A full-page watermark must match the recorded template text. Any intersection with a slide object keeps the defect in the repair path, including intersections with charts, pictures and empty cells. Missing or clipped editable text always fails the audit. Review inherited warnings in `report.md`.

At most two targeted passes can edit the affected slide XML and its private chart parts. Stage 3 stays sealed. Each candidate undergoes a new XML audit and projection. Every targeted page must improve and all untouched page pixel hashes must match. A remaining defect or a changed control page blocks delivery. The work audit records the before and after measurements. With only wireframes, PDF counts stay unmeasured and type anomalies are reported for review.

Compare the paper and the actual projected briefing before release. Confirm the sampling window, datum, uncertainty and interpretation. Rasterized labels, complex vector groups, animations, font substitutions, gradients and photographic backgrounds need human review.
