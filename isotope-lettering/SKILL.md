---
name: isotope-lettering
description: Correct, translate, typeset, or erase labels on scientific and hydrology figures. Use for direct full-canvas PNG/JPEG image editing, native SVG XML text editing, scientific glyph fidelity, bilingual typesetting, blind visual readback, and clean contract delivery.
---

# Isotope Lettering

Primary route for raster figures (PNG/JPEG): **direct full-canvas image editing** with the platform's image-editing model — attach the original figure and keep canvas dimensions, aspect ratio, axes, hydrographs, curves, colors, and all non-target text frozen.
Primary route for editable SVG figures: **direct XML `<text>`/`<tspan>` editing** preserving inline styling, `viewBox`, and untouched vector geometry.
Keep clean-plate typesetting (`--clean`) or masked compositing (`--composite`) strictly optional: use only when explicitly permitted by `capability_scope` and needed after repeated tiny-glyph failures; never auto-composite unconditionally.

## Step 1 — Lock task, constraints, and workspace boundaries

Read `/input/case.json`, the declared `task_file` (default `/input/task.md`), `capability_scope.json`, `font_rules.json`, glossary tables (`terms.json`, `terms.csv`), and `output_contract`.
Keep `/input` strictly read-only. Store all drafts, prompts, crops, masks, difference heatmaps, and proof tiles in `/app/work`.
Publish **only** contract-declared files plus `result.json` into `/app/output` — never dump unrequested `report.md`, `details.csv`, or `reproduce.py` into `/app/output`.
All scripts accept `--sandbox ROOT` or explicit `--input DIR --work DIR --output DIR`.

```sh
ROOT=/skills/weekly-skill; [ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/survey_art.py" --inspect
```

Inspect `/app/work/lettering_digest.md` and `/app/work/lettering.starter.json`, then save the locked edition plan as `/app/work/lettering.json` (each label needs a stable `id`, verbatim `before`, and verbatim `after` or `""` for deletion; raster `box`/`box_1000` is optional):

```json
{
  "source": "nitrate.png", "product": "figure.png", "language": "en",
  "labels": [{"id": "unit", "before": "Nitrte (mg/L)", "after": "Nitrate (mg/L)"}]
}
```

## Step 2 — Freeze verbatim label ledger and typography rules

- **Verbatim characters & confusable glyphs:** Copy target strings verbatim; audit `0/O`, `l/1`, `α/a`, `μ/µ`, `×/x`, `−/-`, `≤/<`, `°C/℃`, `CO₂/CO2`, subscripts/superscripts, brackets, and decimal precision. Preserve protected scientific codes, acronyms (`API`, `MAPs`, `SVM`), station IDs, units (`mg/L`, `μm`), and qualifiers (`net`, `total`, `dissolved`, `relative`).
- **Strict language separation:** Monolingual editions replace source wording completely with zero leftover source language. Bilingual editions pair both languages cleanly (**Chinese above English** by default unless `bilingual_order`/`language_order` specifies otherwise). Multi-edition tasks start every edition fresh from the original source figure.
- **Line wraps, collisions & deletions:** Never split a number from its unit (`2 × 10⁻³ mg/L`) or break a chemical formula across lines. Keep text clear of rotated/vertical axis labels, callout arrows, leader lines, legends, outer 2 px margins, and data curves. For deletions (`"after": ""`), remove dangling separators or punctuation and cleanly restore underlying background fills, textures, and grid lines with zero ghost strokes.

## Step 3 — Run direct full-canvas edit (or native SVG XML edit)

For raster figures, invoke the platform's image-editing model with the original source image attached and save the full-resolution edited canvas to `/app/work/candidate-1.png` (or `candidate-N.png` for multi-edition jobs). Fill and send this prompt directly:

```text
Edit the attached scientific figure in place at its exact original pixel dimensions and aspect ratio (no crop, resize, stretch, pad, or redraw).
Keep all axes, tick marks, data curves, markers, hydrographs, callout arrows, legends, colors, background textures, and every unlisted label pixel-identical.
Target language mode: <en | zh | bilingual (Chinese line above English line)>.
Keep verbatim (do not translate, alter, or expand): <API, MAPs, CO₂, mg/L, station IDs>.
Apply ONLY these exact literal label edits (copy Unicode subscripts, superscripts, Greek letters, and units verbatim):
1. Replace "<exact_before_1>" -> "<exact_after_1>" (match local font, weight, color, and alignment; avoid colliding with curves, arrows, or rotated axis labels).
2. Replace "<exact_before_2>" -> "<exact_after_2>" (two balanced lines; keep number+unit and chemical formulas unbroken).
3. DELETE "<exact_before_3>" (remove all strokes and dangling separators; cleanly restore underlying background and grid lines with zero ghosts).
Output only the single complete edited figure without extra borders, captions, or watermarks.
```

For editable SVG sources, skip raster image generation — `survey_art.py --build` edits `<text>`/`<tspan>` XML directly and verifies exact exterior pixel invariance on the rendered proof.

## Step 4 — Blind visual readback and targeted repair loop

1. Open the generated `/app/work/candidate-1.png` (and 3× strips or 2×2 quadrant tiles when verifying tiny subscripts).
2. **Transcribe observed labels BEFORE looking at expected strings** so confirmation bias cannot hide typos, dropped qualifiers, or flattened subscripts (`CO2` vs `CO₂`).
3. Compare transcriptions character-by-character against the frozen ledger, confirm deletions left zero residual strokes or dangling punctuation, and verify non-target curves, axes, legends, and margins stayed intact.
4. Save independent observations in `/app/work/labels_check.json` (`id`, `source: "vlm"|"ocr"`, specific `engine`, `observed_text`, or `erased: true`).
5. If defects remain, run **at most 2 focused repair rounds** (`patch_pixels.py --repair-round 2 --defects defects.json`), targeting only failed labels while re-checking previously passed labels each round. Use `--clean` or `--composite` only if explicitly permitted by `capability_scope` after repeated tiny-glyph failure.

## Step 5 — Clean contract build and delivery

Run the single build-and-verify command (add `--candidate FILE` for a custom filename, `--finalize-values /app/work/contract_values.json` for extra computed contract fields, or `--text-only` only when deliberately waiving visual verification):

```sh
ROOT=/skills/weekly-skill; [ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/survey_art.py" --build
```

Verify `/app/output/result.json` reports `"status": "completed"`, `"contract_valid": true`, `"all_present": true`, `"all_verified": true`, and `"visual_verified": true`, and confirm `/app/output/` contains strictly the contract-declared files (`figure.png` or requested filename, `labels_check.json`, and `result.json`).

| Issue | Recovery |
| --- | --- |
| Aspect drift > 5% or `grid_corr < 0.65` | Re-run full-canvas edit from the original source image with dimensions locked. |
| Tiny subscript/symbol misread | Run one targeted repair round (max 2) and re-verify all labels blindly. |
| Unresolved contract field | Supply grounded values in `/app/work/contract_values.json` and re-run `--build`. |

See [stage rules](handbook/stages.md) and [delivery rules](handbook/contracts.md) for detailed boundaries.
