---
name: isotope-lettering
description: Correct, translate, typeset or erase labels on hydrology figures. Use for SVG text, edited PNG and JPEG canvases, scientific glyph fidelity, bilingual labels, optical readback and audited figure delivery.
---

# Isotope lettering

Preserve station codes, units, scales, hydrographs and qualifiers. The final command verifies and publishes in one pass.

## 1. Inspect, prepare the lettering plan and build

Read `/input/task.md`, `/input/case.json` and the requested figures.
Keep sources read-only, candidates in `/app/work` and verified products with `result.json` in `/app/output`.
Append `--sandbox ROOT` or override individual directories with `--input DIR --work DIR --output DIR`.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/survey_art.py" --inspect
# Lock the wording and save /app/work/lettering.json and supply the edited bitmap or use --clean.
python3 -B "$ROOT/scripts/survey_art.py" --build
```

Read `lettering_digest.md` and `lettering.starter.json`. For stages, omit `--build` to create `gate-1.json`. Intake accepts zero boxes.
The digest shows redacted `resources.yaml` text and lists `EDIT` and `VISION` separately. Check both manifests and `capability_scope.json`.
Keep `terms.json`, `terms.csv` and `font_rules.json` under input. Nested folders, lists, maps and source/target or en/zh term pairs are supported.
Resolve conflicting translations, then repeat the affected stages. Explicit edition settings take precedence over the case title.
In `case.json`, a title requesting “转中文” selects Chinese translation. “长标题” or “阈值删除” selects layout and deletion, and “公式” selects formula repair.
Other Chinese wording alone leaves the source language unchanged. Confirm the scenario and language in the starter.

## 2. Lock lettering and prepare the editing request

The work plan takes priority over inline settings. Edits trigger fresh calculations before the next stage.
This complete example corrects one nitrate sensor label on a single canvas.

```json
{
  "source": "nitrate.png",
  "product": "figure.png",
  "language": "en",
  "labels": [
    {
      "id": "unit",
      "before": "Nitrte (mg/L)",
      "after": "Nitrate (mg/L)",
      "box_1000": [20, 40, 440, 280],
      "size": 16,
      "protect": ["mg/L"]
    }
  ]
}
```

Set `box_1000` on a 0–1000 grid from the upper left or use `box` for source pixels. The right and bottom edges are exclusive.
For multiple editions supply an `editions` array with unique products and independent `en`, `zh` or `bilingual` language locks.
Assign stable IDs and exact source text. PNG and JPEG labels may omit both boxes. Wrapping then targets 36 characters per line.
SVG sources require disjoint boxes and matching text IDs. Include characters inside styled spans in the source string.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/lock_phrases.py"
```

Review `truth.json`, `image_requests.json` and `edit-prompt-1.md` before editing.

1. **Single-character correction.** Keep the source language, alignment and nearby glyphs intact.
   The English prompt names every literal target and restricts additions to approved text.
2. **Glossary translation.** Read the numbered checklist and locate each term on the source figure.
   In Chinese editions, review retained Latin codes like API and MAPs. Authorize unchanged codes with `keep_acronyms: true` or a `glossary` entry.
   Preserve qualifiers such as relative and net. Mark absent terms with `"not_in_figure": true` to exclude them from drawing and verification counts.
3. **Formula or wide banner.** Check each code point, baseline, charge and subscript.
   Keep CO₂, μm, ± and ≤ distinct. Preserve the original width and every axis tick.
4. **Long title or erasure.** Balance two lines without splitting a value from its unit.
   Use `atoms` for phrases that must stay together. An empty `after` authorizes that label's erasure.
   Inspect texture continuity and remove ghost strokes without painting over hydrograph lines.

## 3. Edit, compare and repair

For PNG or JPEG delivery, use the host image editor with the source and the matching edit prompt.
Return a full canvas as `/app/work/candidate-1.png` or a single JPEG candidate for the same index.
For a clean plate, give each visible label a box. Add `--clean clean-1.png` to placement or `--build`. Pillow honors `font_rules.json` and accepts `--font` with a registered font or installed family.
For SVG, placement edits the identified text nodes and retains styled spans where possible. Check the rendered proof independently.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/place_type.py"
```

Review `gate-3.json`, `proof-1.png`, `diff_heatmap.png` and four `tile-1-ROW-COL.png` quadrants. Boxed labels also get a 3× strip.
An unboxed label uses the overview without masking any pixels. Overlap up to 20% of the smaller raster box raises a warning. Larger overlaps fail.
Placement aligns the candidate within 5% aspect drift and compares white-backed RGB. A maximum channel difference above 12 marks an edit.
At up to 45% coverage, placement smooths deletion edges, expands connected regions by 10 px and feathers them by 3 px onto the source. Glossary translations and larger edits keep the full candidate.
Use PNG for exact source pixels outside the expanded regions. JPEG encoding can change them. Inspect the final proof and `pixel_audit.composite`.
The 64×64 grid excludes supplied label boxes plus 20 px, then applies a mild Gaussian filter. Color cosine uses non-white foreground cells.

| Raster scenario | Review below grid_corr | Review below color_cos |
| --- | ---: | ---: |
| `glossary_translate` | 0.78 | 0.85 |
| `long_title_and_delete` | 0.84 | 0.90 |
| `targeted_typo` or `formula_fix` | 0.88 | 0.92 |

Only `grid_corr < 0.65` or `aspect_drift > 0.05` blocks raster fidelity approval. Review 2 px border ink and target misses in `warnings`.
SVG edits retain exact exterior pixel checks. Changed pixels alone cannot prove a label is correct.

### Optional local repair

Local crops, composites and micro-patches require a locked box. Use the full-canvas repair prompt for unboxed labels.
Edit the extracted crop locally and save the matching-size result as `corrected.png` in work.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/patch_pixels.py" --crop unit
python3 -B "$ROOT/scripts/patch_pixels.py" --composite unit --patch corrected.png
```

For a defect in an existing PNG candidate, write `defects.json` in work.
An example is `[{"id":"unit","defect":"The a in Nitrate is missing"}]`.
Use two or three focused rounds when needed. Each repair prompt binds the current candidate hash.
Use `operations.json` for surgical Pillow repairs inside the authorized box on the edited canvas.
A one-pixel texture repair can use `[{"id":"unit","box":[20,20,21,21],"copy_from":[21,20,22,21]}]`.
Choose only the matching action below and repeat placement after any pixel change.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/patch_pixels.py" --repair-round 2 --defects defects.json
python3 -B "$ROOT/scripts/patch_pixels.py" --micro-patch operations.json
python3 -B "$ROOT/scripts/place_type.py"
```

## 4. Read the exact rendered proof

Read each strip independently. For unboxed labels, inspect the overview and quadrants with a vision reader.
Write actual observations to `/app/work/labels_check.json` as a list or an object with a `checks` or `labels` list.
Include `id`, `source` (`vlm` or `ocr`), a specific `engine` and `observed_text`. Include `product` for multiple editions.
OCR requires `preview_sha256` and `zoom_sha256`. External VLM readings may omit either. The verifier binds missing hashes to current proof views and records `inferred_hashes`. Explicit hashes must match.
For a clean deletion require `erased: true` and no residual text. Inspect neighboring marks separately.
Comparison folds µ/μ, ℃/°C, −/-, full-width ：（）， and whitespace runs. CO₂ differs from CO2, and MAPs differs from MMPs.
For boxed single-line labels, `"readback":"rapidocr"` in the case uses installed local weights.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/readback_labels.py"
```

If both `resources.yaml` and observations are absent, use local Tesseract for an overview when available. Any supplied observations must pass validation.
When no reader is declared, or with `--text-only`, verify locked text, proof bindings and pixel coverage. Overview OCR is only a screening aid.
For `verification_scope: semantic_and_pixel`, passing checks give `all_verified: true`, `verified_count == total_labels` and `visual_verified: false`.
For isolated checks, `--stage 4` validates evidence and `--stage 5` publishes the checked draft.

## 5. Reconcile the output contract

The default delivery contains `figure.png`, `labels_check.json` and `result.json`. Honor `allowed_files` and required file roles.
A native contract may specify `{"figure":{"value":"reach.png"},"labels_check":{"value":"labels.json"}}`.
The receipt records `case_id`, `scenario`, `target_language`, `all_verified`, `total_labels`, `verified_count` and `pixel_audit`.
Both `labels` and `checks` retain active targets and flags. Lock absent terms with `not_in_figure: true` to list them separately and exclude them from the count.
Each raster mismatch issues `LABEL_READBACK_MISMATCH`. An otherwise valid delivery stays `completed` with `all_verified: false` and a reduced count.
More than one SVG mismatch, missing required evidence or a stale proof blocks publication. Explicit verification requirements remain binding.
Check `needs_agent_mapping`. Supply computed fields in `/app/work/contract_values.json`.
The `value` and `const` literals must agree with measured fields. Computed values cannot replace a count or its alias.
Use `field_routes.json` for direct paths to existing results such as `checks.0.observed_text`.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/readback_labels.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Verify `completed`, `all_present`, product hashes, warning details and the actual optical verification flag.
Revisions reuse the source snapshot and replace earlier accepted products after successful verification.
A failed gate records the reason in work. Correct the affected plan or evidence and replay its successors.

| Finding | Recovery |
|---|---|
| Missing candidate | Return the edited canvas under the exact requested index. |
| Structural drift | Inspect the heatmap and repair a smaller crop on the original background. |
| Misread subscript | Recheck the zoom, repair the glyph and obtain fresh observations. |
| Missing contract value | Compute it from verified evidence and rerun publication. |

Budget 64 turns or 900 seconds. Reserve the final quarter for independent readback and contract checks.
See [stage rules](handbook/stages.md) and [delivery rules](handbook/contracts.md) for detailed boundaries.
