# Station lettering and figure integrity

Each gate binds the case ID, source hashes, plan, previous gate and pinned work files. Review the gate's `passed` flag before advancing. A revised work plan rebuilds its prerequisites. Changed source data require a fresh inventory.

## Gate 1 · Identify the scientific object

Run `python -B scripts/survey_art.py --inspect --grid` for the digest, starter and optional raster grid. Inspection can precede transcription. It does not authorize edits or advance the gates. Run `survey_art.py` without `--inspect` to record gate 1.

Match each station, sampling interval, analyte, isotope, unit and qualifier to the original. Net uptake and total uptake can describe different processes at the same tidal station. Keep source art and confirmed glossary and font files in `/input`. The inventory hashes these files, records dimensions and identifies editable SVG text IDs.

The digest separates image editors from vision readers and redacts credential-like manifest entries. Tool declarations describe availability claims. Check that the host can actually open the source, edit a full canvas and read the returned proof. Keep prompts and working images in `/app/work`.

## Gate 2 · Lock the wording and location

Run `python -B scripts/lock_phrases.py`. Review `truth.json` and each `edit-prompt-N.md`. The language of the instructions never changes the requested edition. Use a separate original-based edit for each requested language.

Give repeated nodes individual IDs and boxes. The glossary uses the longest matching phrase first. For a Chinese flowchart, list each Runoff → 径流 occurrence and retain DIC as its own row. Mark an absent term `not_in_figure: true`. Absences stay out of the prompt and the reading count. An existing SVG ID contradicts an absence claim.

A protected word may change on one boxed row with `override_protected: true` or a matching `allow_changes` entry. The lock records `scoped_overrides`, and the prompt names the exception. Keep all other occurrences, including a lowercase trailing s, verbatim. Use `protect` for mandatory literal text and `atoms` for phrases that must stay on one line.

Pixel boxes use half-open source coordinates. With `box_1000`, multiply horizontal values by width/1000 and vertical values by height/1000. Round the first corner down and the second up. Use disjoint SVG rectangles. The raster lock warns on overlaps up to 20% of the smaller rectangle and rejects larger overlaps. An unboxed raster label uses the full proof for reading and cannot support a location-specific edit check.

Allow up to two balanced lines. Keep formulas, numbers and their units, statistical tests and qualifiers together. Find safe whitespace before breaking a line or reducing sibling sizes. Keep rotated axes legible and Chinese above the secondary English line unless the case specifies another order.

## Gate 3 · Place type and compare artwork

For PNG and JPEG, give the image-editing model the original and locked instructions. Save the full returned canvas as `candidate-N.png`. Run `python -B scripts/place_type.py`, optionally with `--candidate FILE` for one custom candidate. The default keeps the direct edit at the source resolution. Each proof represents the actual output, including JPEG encoding. Native SVG output uses the text nodes and requires exact exterior agreement after rendering.

### Optional recovery routes

- Use `--composite` only when permitted. An explicit boolean `composite: true` in the plan or case also opts in. A scope prohibition takes precedence. Translation or a change mask above 45% coverage keeps the full canvas. Otherwise the helper can register the edit, correct local tone and feather expanded difference regions. Inspect `pixel_audit.composite`. When pixels were restored, `candidate_audit` describes the incoming image and the main audit judges the delivered one.
- Use `--clean clean-1.png` with a full-size, model-prepared clean plate and boxed targets. Restore the paper and any data strokes under the old text before typesetting. Only edit and deletion regions are imported. Retained labels stay in the original. Inspect `typeset-1.json` for actual faces and sizes. Supply `--font` or font rules when needed. Explicit `color` or `font_color` wins. Otherwise the renderer takes the median RGB of at least eight interior ink pixels with contrast above 30 against the perimeter paper, falling back to black.

### Two scales of pixel inspection

Global comparison uses a white backing, a 20 px halo around label boxes and a proportional grid with a long side of 96 cells and a short side of at least 16. Mask-normalized Gaussian smoothing uses a 0.6-cell radius. Correlation compares luminance, with a bounded mean comparison on nearly uniform fields. Color cosine uses visible foreground cells. An empty protected region is recorded as unmeasured.

| Scenario | Review below grid correlation | Review below foreground cosine |
| --- | ---: | ---: |
| Glossary translation | 0.78 | 0.85 |
| Long title and deletion | 0.84 | 0.90 |
| Typo or formula correction | 0.88 | 0.92 |

Correlation below 0.65 or aspect drift above 5% stops raster placement. Smaller size changes are resampled to the source dimensions. At width ≥ 1.8 × height, drift above 2% also raises `WIDE_BANNER_ASPECT_DRIFT`. A change above 64 in the outer two pixels triggers a border advisory.

When every edit and deletion has a box, a second inspection excludes just those boxes plus a 2 px halo. A local defect can block verification even if grid correlation exceeds 0.99.

| Delivered raster | Exterior test for `EXTERIOR_DRIFT` |
| --- | --- |
| Clean plate or composite with restored pixels | At least 16 pixels in an eight-connected cluster with maximum RGB difference above 12. |
| Direct full canvas | Search ±2 px in both directions for the closest RGB match, ignoring the two-pixel border. Use the worse directional residual. Group strokes with a 3 × 3 maximum filter, then count only actual residuals above 45. At least 24 in one cluster triggers the defect. |

A boxed edit or deletion with zero changed pixels raises `NO_VISIBLE_EDIT`. The same applies to an unboxed edit when the entire visible canvas is unchanged. A retained box raises `RETAINED_LABEL_MUTATED` at `max(4, int(0.005 × area))` changed pixels. Keep retained boxes exact even when the exterior comparison accommodates small shifts.

For a deletion, estimate local paper from the dominant color in a 16-color quantization of the inner 3 px perimeter. Trace continuous strokes with contrast above 30 that reach two or more edges. Exclude these strokes and a one-pixel fringe from original ink with contrast above 25. Report `RESIDUAL_ERASE_INK` if at least four pixels and 8% of that ink still contrast by more than 18. Report `ERASE_CUT_LINE` when a nearly solid patch (maximum channel standard deviation below 2.5) preserves under 20% of a crossing stroke. Inspect irregular backgrounds and curved intersections manually.

## Gates 4 and 5 · Read, repair and deliver

Inspect `proof-N.png`, `diff_heatmap.png` (later editions use `diff_heatmap-N.png`) and quadrant tiles. Exact 3× zooms preserve the box pixels. Paired strips place the original above the edited region with 12 px of clipped context. Wide banners get left and right 3× strips covering the outer tenth or at least 24 px.

Copy `readback_template.json` to `labels_check.json` in work. Transcribe the proof before seeing target strings. Use `erased: true` only for a clean deletion. Run `python -B scripts/readback_labels.py --stage 4` to check readings, then `--stage 5` to publish, or omit `--stage` for both. Check [delivery and evidence](contracts.md) for `completed` and `needs_review`.

For a focused retry, record a list such as `[{"id":"limit","defect":"Faint 12 remains above the line"}]` in `defects.json`. Run `python -B scripts/patch_pixels.py --repair-round 1 --defects defects.json` on the edited candidate. Use the generated prompt for a new edit. If local repair is authorized, the helper can extract a locked crop, paste an exact-size edited patch or apply a confined micro-patch. Rebuild gate 3, copy the new template and read every label again. Never reuse stale hashes.
