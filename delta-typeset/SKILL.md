---
name: delta-typeset
description: Migrate academic presentations or build paper-based research slides in a protected PPTX or POTX design. Preserve editable evidence and verify template bytes, geometry, scientific text and rendered contrast.
---

# Fit research presentations to a protected slide master

Use this workflow for academic presentations across disciplines. The watershed and estuary examples illustrate how to migrate a source deck or turn a paper into an editable storyboard. Read `/input/task.md`, `/input/case.json` and the resource manifest when supplied. Keep `/input` read-only and save intermediate products in work.

`case.json` is optional. The receipt uses the first nonempty `case_id`, `id` or `task_id`. Otherwise it records `auto-` plus eight hexadecimal digits from the input snapshot and adds a warning. A malformed case is reported during inspection and blocks the build. Keep the identifier off the cover, including inherited text.

## Inspect and build

Run this block from `/app` in the container or from the package root. The default directories are `/input`, `/app/work` and `/app/output`. For a local case append `--sandbox case` to both commands. Individual `--input DIR --work DIR --output DIR` flags take precedence. An unambiguous migration can run straight through. For a paper or ambiguous inputs, pause after inspection, review `/app/work/delta.starter.json` and save the approved plan as `/app/work/fit.json` before building.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=/skills/delta-typeset
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/map_frame.py" --inspect
python3 -B "$ROOT/scripts/map_frame.py" --build
```

`--inspect-only` aliases `--inspect`. Review `delta_digest.md`, `deck_inventory`, `data_sources` and `document_sources`. The inventory covers PPTX and POTX designs, CSV, TSV, SQLite, PDF, Markdown, plain text and TeX. Paper entries list page or logical-section locations, inferred headings, captions and examples of quantities with units. Check each proposed claim against the original. Extraction uses existing text layers and never executes TeX.

A work plan overrides inline `fit`. Repeat `--build` after edits. The four gates fingerprint the source snapshot, work plan, intermediate files and preceding gate. Failed replacements retain previously accepted artifacts.

## Migrate a field briefing

Place a POTX or an identifiable template PPTX alongside the old presentation. If either role is ambiguous, specify input-relative paths. A minimal migration plan is

```json
{"template":"estuary-template.potx","source":"tidal-survey.pptx","render":"auto"}
```

Leave `pages` absent or empty for transfer. The source also accepts `file` or `source_deck`. A starter marked `migration` refreshes all source pages during the build. Transfer preserves slide order, subtitle, paragraph levels, run baselines, native tables including single-row banners, chart caches and workbook bytes, pictures, and speaker notes. Evidence records the source hash, slide, object IDs and measured quantities. Inspect unsupported groups, annotations and vector details separately.

## Author from a paper

Omit `migration` and provide `pages`. This example assumes the named template, paper and image are present under input.

```json
{
  "template": "estuary-template.potx",
  "render": "required",
  "art": [{"id": "reach", "source": "transect.png"}],
  "pages": [
    {"title": "Oxygen at the estuary mouth", "subtitle": "Basin monitoring group"},
    {
      "title": "Oxygen readings at ebb tide",
      "exhibits": [
        {"picture": "reach"},
        {"table": {"head": ["Station", "DO (mg/L)"], "body": [["007", "4.25"], ["019", "6.75"]],
                   "style": "zebra", "header_fill": "153E4D", "row_fill": "D0D8E7", "stripe_fill": "E5F2F2"}}
      ],
      "provenance": {"file": "survey.pdf", "page": 4, "figure": "Fig. 2", "table": "Table 1",
                     "conditions": "Ebb tide", "uncertainty": "±0.05 mg/L"},
      "speaker_notes": "Both measurements share the same calibration."
    }
  ]
}
```

Use one legacy `picture`, `table` or `chart` field, or an ordered `exhibits` array with one or two entries. Each entry holds one of those fields or `lines` for a text column. A page can also supply top-level `lines`. A legacy table over 11 data rows repeats its header on continuation slides. More than five top-level lines paginate. Wide tables may need smaller type. Preserve codes and printed precision as strings.

A subtitle accepts nonempty lines separated by `\n`. Table cells can be empty or contain line breaks. Use literal strings for station codes and supply finite numbers for measurements.

A figure can reference a PNG, JPEG, BMP, TIFF, WebP, GIF, a PDF with one-based `page` and displayed-point `box`, or a PPTX with original `page` and `shape_id`. BMP, TIFF, WebP and GIF use the first frame converted to PNG. Mirrored and arbitrarily rotated source pictures are rendered to upright PNGs. Review the crop and orientation in the output. Use six-digit RGB values for optional `ink` and `accent`.

Manual charts accept `column`, `bar` and `line`, ordered `categories` and one to eight named series of finite values. Supply `title` and `unit` when needed. Include `notes` or `speaker_notes` for specific speaking cues. The default cue is derived from the page. Optional `provenance` accepts a source object or list of objects. The final audit verifies each file against the registered input snapshot. The reviewer confirms page numbers, interpretations and uncertainty.

## Read the four gates

1. **Measure the design.** `map_frame.py` catalogs the safe EMU rectangle, ground, fonts and native slots of each usable layout. Inspect `page_layouts` for the role and selected design per page. Covers favor Title Slide. Only isolated short chapter titles qualify for Section Header. Quantitative findings favor Title and Content or Title Only. Comparisons favor Two Content or Comparison. A Blank fallback records its reason. Zero-based plan indices lock a layout.
2. **Prepare evidence.** `lift_art.py` checks references, extracts figures and derives colors for each background. Tables use transparent, solid or zebra fills. The actual ground of each cell determines its foreground.
3. **Mount editable content.** `mount_content.py` positions native slots explicitly, removes unused prompts and wraps headings. Cover titles typically target 36–44 pt, up to 54 pt when the design permits. Subtitles target 18–24 pt. Content titles target 24–36 pt with at least four points above body and table text. Very long headings may fit down to 14 pt with a warning. Frozen masters, layouts, themes and their relationships retain their original bytes. AutoFit in those parts is logged. Generated slides and notes must have zero AutoFit.
4. **Verify and publish.** `inspect_fit.py` reopens the deck and checks relationships, geometry, text, notes, cache values, embedded workbooks, figure digests, aspect error up to 3% and text contrast of at least 4.5. Serial LibreOffice export enables real PDF span and pixel checks. At most two targeted repair passes may change defective pages. The audit requires better measurements and equal pixel hashes on untouched pages.

## Review the delivery

A missing background inherits theme `bg1`, falling back to white. For gradients, images and patterns the first gate estimates a representative color. Use `render: required` to check local PDF contrast. A poor reading on editable content triggers a targeted repair with a solid backing and a fresh export. Review textured areas, image labels and the full gradient by eye.

Check `render_checks[i].inherited_render_warnings` and the checklist in `report.md` for frozen headers, footers and watermarks. Problems confined to inherited regions stay out of the editable minimum. Any intersection with an editable object still requires a passing audit.

Check `/app/output/result.json` for `status` equal to `completed`, `all_present` and `contract_valid` true. Read `uncertainty`, `needs_agent_mapping`, `warnings` and `preview_limitations`. The standard bundle contains the deck, notes, evidence map, report, detail and exclusion tables and Python replay. A unique contract PPTX name is used directly when `product` is omitted. Otherwise the default is `fit.pptx`. Successful PDF exports publish by default unless excluded by `allowed_files`. Request `fit_audit.json` or numbered PNGs for separate proofs.

Use `render: required` for strict PDF checks. Missing software or a timeout in `auto` leaves the XML-checked deck and marked wireframes. A required PDF still needs a real export. The per-export `SOFFICE_TIMEOUT` default is 90 seconds.

For independently verified additional fields use `--build --finalize-values /app/work/contract_values.json`, or repeat the final gate after a successful mount.

```sh
python3 -B "$ROOT/scripts/inspect_fit.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Stage 5 aliases stage 4. See the [stage guide](handbook/stages.md), [contract guide](handbook/contracts.md) and [offline test commands](NOTES.md).
