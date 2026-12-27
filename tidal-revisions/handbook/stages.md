# Stage rules and provenance guide for tidal-revisions

## Stage 1 — Read-only intake (`inventory_deck.py`)

Run `--inspect` before drafting `/app/work/revision.json`. Inspection indexes `/input` without mutating any source file:
- `material_sources`: Markdown, plain-text, and JSON files with line locators (`L1..LN`), JSON paths (`$.field[0]`), and extracted work-order metadata (`target_mode`, `page_count`, `audience`, `duration`, `template`, `starting_deck`, `constraints`).
- `pdf_sources`: supplied `.pdf` papers with page count, TOC outline, and page excerpts (`P1..PN`).
- `image_sources`: supplied `.png`/`.jpg` figures with pixel dimensions and natural aspect ratios.
- `decks`: every `.pptx`/`.potx` presentation's slide inventory, exact `shape_id`/`shape_path` tree (including nested `grpSp` children), tables, chart caches/formulas, `layouts` across **all** slide masters, and embedded slide figures (`deck.pptx!ppt/media/*`).
- `workbooks` and `data_sources`: standalone `.xlsx`/`.csv`/`.tsv`/`.sqlite` files and embedded chart workbooks (`deck!part`).

Digest excerpts are bounded for readability; always read the full underlying source record before writing claims or quotations.

## Stage 2 — Controlled edits or new composition (`apply_changes.py`)

### Surgical edit mode (`"mode": "edit"`)
Page numbers in `changes` refer to **original 1-based slide indices** from `inventory.json`, regardless of `order` reordering. Table coordinates (`row`, `column`) are zero-based.

| Operation | Required keys | Notes |
| --- | --- | --- |
| `replace` | `page`, `shape_id`, `before`, `after` | Exact unique span within one paragraph (crosses styled runs; supports grouped child shapes). |
| `set_text` | `page`, `shape_id`, `text` | Full text-box rewrite preserving paragraph/run template styling, supporting `**bold**` runs and safe font fit. |
| `cell` | `page`, `shape_id`, `row`, `column`, `before`, `after` | Exact full-cell replacement; keep leading/trailing zeros as strings (`"007"`, `"0.20"`). |
| `chart` | `page`, `shape_id`, `categories`, `series` | Synchronizes chart XML cache and dedicated embedded `.xlsx` workbook together. |
| `chart_title` | `page`, `shape_id`, (`before`+`after` or `text`) | Updates chart `<c:title>` rich text without touching series/workbook data. |
| `image` | `page`, `path`, optional `shape_id` / `box` / `caption` | Replaces an existing `p:pic` in-place or inserts a new aspect-preserved figure; supports `/input` files or `deck.pptx!ppt/media/...`. |
| `notes` | `page`, (`before`+`after`, `set`, or `replace_all`) | `set` requires empty notes; `replace_all` overwrites existing notes or creates a new notes slide. |
| `append_pages` | Top-level list of new slide specs | Appends composed slides inheriting source master/layouts while keeping untouched original slides byte-identical. |

An edit plan with no operations, no `append_pages`, and unchanged `order` requires `"allow_no_op": true`.

### New deck and template adaptation mode (`"mode": "new"`)
Supply a non-empty `pages` list (without `order`, `changes`, `source`, or `append_pages`). Optional `"template"` (or `"target_template"`) accepts a relative `.pptx` or `.potx` path:
- Preserves the template's exact canvas dimensions, slide masters, layouts, themes, and valid in-bounds `FOOTER`/`SLIDE_NUMBER`/`DATE` placeholders.
- Discards template example slides and unreferenced sample media.
- Supports `layout_index` (zero-based across all masters), `title`, `subtitle`, `lines` (up to 7 items with `**Bold lead-in:**` support), `metrics` (1–4 KPI callout cards), `columns` (2 side-by-side panels), `takeaway` (bottom callout banner), `source_note`, `notes`/`speaker_notes`, and at most one primary visual per slide: `table`, `chart` (`kind`: `"column"`, `"bar"`, or `"line"`), or `image` (`path` from `/input` or `deck.pptx!ppt/media/...`, optional `caption`).
- Automatically fits text inside template placeholders under `noAutofit` and adapts newly created textbox/card/banner colors for dark vs. light template backgrounds.

## Stage 3 — Visual projection (`tile_previews.py`)

Exports the candidate deck via LibreOffice Impress (`soffice`) using an isolated user profile and `SOFFICE_TIMEOUT` (default 90s), renders each page to PNG via PyMuPDF, runs text-bounds/overlap/clipping checks (`inspect_ink`), and builds `overview.png`.
- In `auto` mode without LibreOffice (or on timeout), falls back to geometry-only wireframes with explicit limitations recorded in `warnings`.
- In `auto` mode with a supplied `template`, inherited master ink anomalies are recorded as non-blocking warnings rather than aborting PDF export; `render: "required"` stays strict.

## Stage 4 — Independent audit (`audit_revision.py --stage 4`)

Reopens the candidate PPTX from disk and verifies:
1. **OPC & byte-lock integrity**: relationships, content types, dynamic fields, hyperlinks, untouched original slides/notes/charts byte-for-byte, and exact text/table/chart/workbook/image readback.
2. **Bounds & aspect ratio**: zero off-canvas overshoot on new/edited shapes (`bounds_check`) and `< 2.5%` aspect distortion on all inserted/replaced figures (`image_aspect_check`).
3. **Contrast**: WCAG 4.5:1 native text contrast audit (`audit_contrast`), enforced strictly on standalone new decks and reported non-destructively (`preserve_styles=True`) on edited decks and template-based decks.
4. **Quantitative claims (`claims`)**: binds `(page, metric, subject, timepoint, value, unit, comparator, denominator, source_file, locator, quote)` to both the source file (`.md`, `.txt`, `.json`, `.csv`, `.tsv`, or `.pdf` `P1..PN`) and the reopened slide/table/chart/notes. Supports cross-domain English/Chinese metrics and dimensionless quantities (`unit: ""`, e.g., `AUC = 0.94`). Conflicts (`metric_mismatch`, `unit_mismatch`, `subject_mismatch`, etc.) block publication; missing evidence marks `review_required` and `unverified_claims`.
5. **Work-order readback (`workorder_checks`) & stale-value scan (`stale_value_findings`)**: checks every explicit clause and flags residual pre-edit values on edited or summary slides.
6. **Narrative & pacing plan (`slide_plan.json` & `time_budget`)**: estimates speaking duration per slide (135 Latin words/min, 200 CJK chars/min) and checks against `target_duration_minutes` (±25% tolerance).

## Stage 5 — Verified publication & replay (`audit_revision.py --stage 5`)

Reopens the published PPTX bytes and confirms identical audit results before finalizing `/app/output/result.json`, `slide_plan.json`, `evidence_map.json`, `content_map.json`, `change_log.md`, `report.md`, `details.csv`, `exclusions.json`, `reproduce.sh`, and `reproduce.py`. In open delivery (no `allowed_files` restriction), also publishes `<product_stem>.pdf` (when rendered), `overview.png`, and `speaker_notes.md` (when notes exist or are requested).
