---
name: isotope-lettering
description: Correct, translate, typeset or erase lettering on hydrology, estuary and isotope figures. Use for full-canvas PNG or JPEG edits, editable SVG text, bilingual labels, scientific glyph checks, blind readback and contract delivery.
---

# Isotope lettering

Keep the science fixed while changing only the requested lettering. A station suffix, a charge or the sign of a δ¹⁸O value can alter the interpretation of an entire transect.
Use the five JSON gates in order. Run commands from this skill directory with `PYTHONDONTWRITEBYTECODE=1` and Python `-B`.
For a local case, pass the same `--sandbox ROOT` or `--input DIR --work DIR --output DIR` to every command.

## 1. Survey the original

Read `/input/case.json`, the declared `task_file` (default `task.md`), `output_contract`, `capability_scope.json`, `font_rules.json` and any supplied glossary or resource manifest.
Keep `/input` read-only. Put the plan, prompts, candidates, crops, proofs and observations in `/app/work`. Reserve `/app/output` for delivery.

```sh
python -B scripts/survey_art.py --inspect --grid
```

Read `lettering_digest.md`, inspect the original at full size and use the grid to locate each label. Save a checked copy of `lettering.starter.json` as `/app/work/lettering.json`.
Lock the requested language before writing an edit prompt. A Chinese `task.md` never authorizes translating an English-locked figure.
Produce only the requested edition(s). For multiple products, use an `editions` list and start each from the same untouched source.

## 2. Lock every occurrence

```json
{
  "source": "estuary.png", "product": "figure.png", "language": "en",
  "protected_terms": ["DOMs", "DIC", "TDS", "δ¹⁸O"],
  "labels": [
    {"id":"upper","before":"DOMs","after":"POMs","box":[42,18,130,53],"override_protected":true},
    {"id":"lower","before":"DOMs","after":"DOMs","box":[42,152,130,187]},
    {"id":"carbon","before":"DIC","after":"DIC","box":[216,18,280,53]},
    {"id":"limit","before":"Threshold < 12","after":"","box":[310,76,472,112]},
    {"id":"base","before":"Baseflow","not_in_figure":true}
  ]
}
```

Give every visible occurrence of a repeated flowchart term its own `id` and `box`, including each Runoff node. Use source pixels `[left, top, right, bottom]` or `box_1000`.
Keep exempt English terms as retained rows (`before == after`). Mark confirmed absences `not_in_figure: true` and omit them from prompts. An empty `after` means deletion.
A protected correction needs one anchored row with `override_protected: true` or an exact `allow_changes` mapping. Keep all other occurrences protected.
Check case, trailing lowercase `s`, `0/O`, `l/1`, `α/a`, `μ/µ`, `−/-`, `×/x`, `≤/<`, `°C/℃`, `CO₂`, station IDs, decimal precision and charge positions.

```sh
python -B scripts/survey_art.py
python -B scripts/lock_phrases.py
```

Check `gate-1.json` and `gate-2.json` for `passed: true`. Compare `truth.json` and `edit-prompt-1.md` against the task and original.

### Fit labels without changing meaning

Keep all qualifiers, conditions, statistics and units, including `net`, `dissolved`, `(n = 6)`, `p < 0.05` and `2 × 10⁻³ mg/L`.
Center Chinese above English as one block unless another order is specified. Make the secondary line 1–2 pt smaller or lighter. Preserve rotated and vertical axis orientations.
Resolve crowding in this order.

1. Measure adjacent safe whitespace after deducting borders, ticks, curves, markers and arrows.
2. Break at a semantic boundary. Space values from units except `%`, `‰` and `°`. Never split value and unit, formulas or statistics, or start a line with closing punctuation.
3. Use about 1.2× line spacing. Reduce sibling labels uniformly, keeping the final size at least 8 pt.
4. Report the remaining trade-off. Never stretch glyphs, omit words or cover a data mark or arrow.

## 3. Edit and inspect the full canvas

**Route 1 (default for every raster task).** Attach the original PNG or JPEG to the image-editing model. Use the locked prompt or fill this template, removing unused lines.
Never substitute flat Pillow boxes for the image editor or deliver an unedited original as a correction.

```text
Edit the attached estuary figure in place at <width> × <height> px. Return one complete <language> edition.
Freeze the exact aspect ratio and both wide-banner margins. No crop, pad, stretch, redraw or reframe.
Keep axes, ticks, hydrographs, callout arrows, fills, textures, legends and every unlisted label pixel-identical.
Preserve DIC, TDS, δ¹⁸O, mg/L, 10⁻³ and CO₂ verbatim. Preserve DOMs except at the explicitly targeted upper node.
1. [<id>] at <box>, <spatial landmark>. Replace only this DOMs with POMs, retaining lowercase s.
2. [<id>] at <box>, <spatial landmark>. Replace only <before> with <after>. Match nearby type, baseline, color and orientation.
3. [<id>] at <box>, <spatial landmark>. Delete only <before> and dangling separators. Restore paper texture and trace each crossing line continuously between its original endpoints. Leave no ghost ink or solid patch.
For each edit keep every other occurrence of the source text pixel-identical except those separately listed.
Copy Unicode exactly. Keep value and unit together. Add no edit numbers, quotes, captions, borders or watermarks.
```

Save each full-resolution result as `/app/work/candidate-1.png`, `candidate-2.png` and so on. A custom single candidate can use `--candidate FILE`.
**Editable SVG.** For an SVG product, edit the matching `<text>` or `<tspan>` through the native stage. Preserve styles, `viewBox` and all unlisted geometry.
**Optional recovery.** If scope permits, use `--composite` to restore the exterior or `--clean PLATE` for a model-prepared clean plate and boxed typesetting. Neither runs by default.

```sh
python -B scripts/place_type.py
```

## 4. Read the rendered proof blind

Inspect `proof-1.png`, `diff_heatmap.png`, quadrant tiles, `pair-1-*.png` and exact 3× `zoom-1-*.png`. At width ≥ 1.8 × height inspect both `margin-1-*.png` strips. Repeat for every edition.
Copy `/app/work/readback_template.json` to `/app/work/labels_check.json`. Keep the template and its proof hashes intact.
Before consulting targets, fill **only** `observed_text` from visible glyphs or `erased` from the actual deletion. Record `false` for visible residue. Never invent a reading.
Compare every occurrence, including retained terms. Check line continuity, arrow endpoints, signs, subscripts, superscripts and both ends of a wide banner.

## 5. Publish and recover

```sh
python -B scripts/readback_labels.py
```

This runs gates 4 and 5. Alternatively run `python -B scripts/survey_art.py --build` with the same placement flags to recompute all five gates.
Check `result.json`, the label receipt and actual filenames. A valid package can be `needs_review`. Reserve `completed` for verified work within the requested scope.
Only a deliberate `--text-only` or semantic-only contract can waive visual confirmation. Never override a contract requiring `visual_verified: true`.

| Problem | Recovery |
| --- | --- |
| Missing editor | Preserve the plan and report the blocker. Without a genuine candidate, stop at `partial`. |
| Blurry source or glyph | Inspect the original crop and neighboring units. Leave unresolved readings for review. |
| Glossary conflicts with the task | Pause that edit, identify the exact wording conflict and resolve it before locking. |
| Aspect drift above 5% or grid correlation below 0.65 | Restart from the original at its exact dimensions. |
| Wrong occurrence, ink remnants or a cut line | Record defects, request a focused repair and repeat placement and blind review for every label. |
| Missing observation or unresolved defect | Report `needs_review` with the verification reason when the contract permits delivery. |
| Missing file or failed required field | Fix the evidence or supply grounded `--finalize-values FILE` data. Re-run the failed gate. |

**Harbor budget (900 s / 64 requests).** Aim for 120 s / 10 requests on intake and locking, 360 s / 22 on editing, 300 s / 24 on inspection and up to two repairs, then 120 s / 8 on delivery.
See the [stage guide](handbook/stages.md) for audit thresholds and repairs and the [contract guide](handbook/contracts.md) for observations, status and rollback.
