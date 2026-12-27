# Preserving a watershed template while moving scientific content

Work from the package directory. Each stage reads the previous gate and verifies the original source snapshot, plan, pins and parent digest. To inspect before building, run `python3 -B scripts/map_frame.py --inspect --sandbox case`. Edit `case/app/work/fit.json` and use `python3 -B scripts/map_frame.py --build --sandbox case` for a complete run. The equivalent individual gates are

```sh
python3 -B scripts/map_frame.py --sandbox case
python3 -B scripts/lift_art.py --sandbox case
python3 -B scripts/mount_content.py --sandbox case
python3 -B scripts/inspect_fit.py --stage 4 --sandbox case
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

The safe region uses English Metric Units, 914400 per inch. Each inherited decoration has a clearance margin. The solver considers obstacle boundaries and vertical gaps so a small corner logo need not reserve a full-width band. A layout without sufficient room or a reliable solid ground is excluded. The original masters, layouts, themes and their relationship parts remain byte-identical.

## 2. Prepare the field evidence

Register each exhibit image by a unique ID. A PDF crop uses displayed points from the rotated page's top left. For an older PPTX supply the one-based page and its numeric shape ID. The pipeline honors the crop and quarter-turn rotation. Prepare arbitrary rotations and mirrored images separately. One uniform scale preserves the hydrograph slope. The audit checks the embedded hash, any second crop and aspect error against a 3% limit.

For manual plans, choose one legacy exhibit field or an ordered `exhibits` array of one or two entries. Each uses `picture`, `table`, `chart` or `lines`. See [the paper example](../SKILL.md). Use quoted station identifiers and strings for precision-bearing readings. Native charts accept one to eight named series with finite signed numbers paired to the same ordered categories. Supply units in the optional `unit` field.

## 3. Mount native content

Every populated text slot gets an explicit offset and extent within the selected safe rectangle. The mount removes unused prompts. All body text and exhibits start below the heading. Text uses theme and placeholder defaults, falling back to Arial and Microsoft YaHei. Covers target 36–44 pt, with up to 54 pt for larger native styles. Subtitles target 18–24 pt. Content headings target 24–36 pt, normally at least 20 pt and four points above body and table text. Long headings can wrap and fall to 14 pt with a warning. Review the original claim if an unbreakable token still will not fit.

Tables clear implicit style and banding properties. Use `style` equal to `transparent`, `solid` or `zebra`. Legacy `transparent` remains supported. For explicit fills, supply `header_fill`, `row_fill` and optionally `stripe_fill`. A transparent cell uses the page ground. Each solid cell uses its own color. Manual tables over 11 body rows paginate with repeated headers. Source banners can be one row. Separate comparison columns share the safe width.

Transfer preserves the baseline of each scientific run and paragraph levels. A fresh notes master uses the existing theme. Source notes are compared with the embedded body and exported script. Both slides and notes must contain zero automatic sizing elements. Frozen conflicts are retained and itemized.

## 4. Check data and projected pages

Reopen the package and compare all frozen digests. Verify the actual slide layout, slot ownership, centered wrapping, explicit geometry and title hierarchy across comparable pages. For manual charts the gate independently checks references, caches and worksheet cells. For migrated charts it compares ordered series, classifications, measurements, titles, units, formulas and workbook hashes. Changing chart paint is permitted. The chart and plot backgrounds, ticks, legends and headings must remain readable.

In real-render mode, each conversion runs serially in a private profile. PyMuPDF checks clipped words, overlap, missing frame or table text and the contrast of visible spans, including chart labels and inherited text. Each span's sRGB foreground is compared with the dominant nearby pixel color. A ratio under 4.5 triggers a defect. The audit stores the sample bounds, colors and minimum measured ratio per page.

At most two targeted passes can edit the affected slide XML and its private chart parts. Stage 3 stays sealed. Each candidate undergoes a new XML audit and projection. Every targeted page must improve and all untouched page pixel hashes must match. A remaining defect or a changed control page blocks delivery. The work audit records the before and after measurements. With only wireframes, PDF counts stay unmeasured and type anomalies are reported for review.

Compare the paper and the actual projected briefing before release. Confirm the sampling window, datum, uncertainty and interpretation. Rasterized labels, complex vector groups, animations, font substitutions, gradients and photographic backgrounds need human review.
