# Station lettering and figure integrity

## Identify the scientific object

Match the station, analyte, unit and sampling interval before correcting a character. At a tidal station the difference between net and total uptake can reverse the interpretation. Include both words and symbols in the source transcript. Preserve CO₂, Greek letters and charge positions as Unicode. A font substitution that looks plausible at page scale can still obscure a subscript.

The first gate hashes every source file, records canvas dimensions and lists editable text IDs. A useful inventory requires no initial coordinates. The local manifests identify declared capabilities. They cannot prove that a reader or image editor is callable. The digest shows resource declarations as indented text. It removes lines matching key, token, secret or password regardless of case, including subordinate lines. It excludes credential and authorization lines as well. Place glossary and font rules under the read-only input root so that their hashes travel with the replay. The inventory separates image editors from readers. Tool declarations guide optical review and never alter the requested lettering. A failed inspection refreshes the diagnostic digest and starter while preserving earlier gate records and deliveries.

## Language and typography

Match the source language unless a requested edition explicitly changes it. Translate the longest matching glossary phrase first and replace it in one pass. Compare scientific numbers, units and formula fragments independently. An authorized local term can carry the scientific qualifier even if its conventional translation differs from the built-in synonym list. A same-language correction still needs its qualifier. In a Chinese edition a revised Latin code such as API generates a review warning. Use `keep_acronyms` or the glossary for intentionally unchanged identifiers.

Use `protect` for literal required text and `atoms` for phrases that cannot break across lines. The line fitter estimates widths in em and chooses a feasible balanced split. It preserves measurements and uses the stored joining character to reconstruct the target. The estimate cannot establish actual font availability or optical clarity. Render every SVG proof. Text on a path or manually styled runs that would require reflow need separate typesetting.

### Preparing a clean plate

A clean plate is a full-size image with the background already restored under each requested label. Keep curves, axes, tick marks and all unrequested text. Mark a glossary entry absent from the artwork with `"not_in_figure": true`. It stays in the separate absence record and does not count as an erasure or reading. Keep at least one applicable label. A source SVG text ID contradicting an absence declaration requires correction.

Store the plate in work and give each visible target a pixel or normalized box. With the plan ready, this command draws the locked lines, audits the rendered pixels and runs the remaining gates.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/survey_art.py" --build --clean clean-1.png
```

For a single stage, use the same `--clean` option on placement. For a candidate-only preview use the pixel helper with `--clean` after locking the plan. Supply an input TTF, TTC or OTF via `--font`, or name an installed family. If no family is specified the renderer tries local fonts and checks glyph availability. Review `typeset-1.json` for the actual family and pixel size. Set `family`, `allowed_families`, `min_size`, `max_size`, `color` and `align` in `font_rules.json` as needed. The renderer fits each locked line within its box and rejects unavailable mandatory fonts. It leaves erasure targets blank on the plate.

## Pixel coordinates and masks

The normalized frame runs from zero at the top left to 1000 at the lower right on each axis. Multiply a horizontal coordinate by the original width divided by 1000, and use the height for vertical coordinates. Round the first corner down and the second up. SVG labels require disjoint source rectangles. In a raster source, overlap up to 20% of the smaller rectangle is reported for review. Larger overlap and invalid coordinates fail. A raster label can omit both coordinate fields. It then uses a 36-character line target and the full proof with four quadrants. No region is exempted for that label.

After alignment, compute the largest absolute RGB difference per pixel on white. Differences above 12 form an eight-connected mask. A glossary translation or a mask covering more than 45% of the canvas keeps the whole candidate. Otherwise expand each component rectangle by 10 pixels and feather its edge with a 3-pixel Gaussian. Clipping the weight to the union of expanded rectangles restores all exterior source pixels exactly. Each component and its one-pixel antialiasing fringe keep the full edit. The inner seam of a located deletion receives a mild smoothing pass. Mixed unboxed edits retain only the outer feather because there is no reliable boundary between lettering and removal. With an empty mask, the source is restored and unchanged target labels receive a review warning when their location is known.

`pixel_audit.composite` records coverage, component count and restored pixels. At most 256 rectangles are listed, while every rectangle is processed. If pixels were restored, `candidate_audit` preserves measurements from the aligned candidate, and the main audit measures the delivered proof. The mask locates differences, including unintended edits, so review the heatmap and the label readings. PNG preserves exact exterior pixels. For a requested JPEG, inspect the decoded output because lossy compression can change pixels outside the edit.

The SVG route preserves exact exterior pixels. Raster comparison uses a white backing, a 20-pixel label halo and a 64 by 64 grid. A Gaussian filter of radius 0.6 cells is normalized by the unmasked area. Pearson correlation compares luminance. When both grids have a standard deviation below six intensity levels, the score instead uses one minus the absolute difference in mean luminance divided by 255. Foreground color cosine uses cells with a channel below 240 in either rendering. An empty foreground produces an unavailable score and a warning.

The review targets for correlation and color cosine are 0.78 and 0.85 for glossary translation, 0.84 and 0.90 for long titles and deletions, and 0.88 and 0.92 for typo or formula repairs. Raster fidelity blocks publication only below 0.65 correlation or above 5% aspect drift. The outer two pixels receive a separate high-contrast warning. Inspect the difference heatmap and tiles for changes to thin curves. A missing protected grid is disclosed as unmeasured.

## Repair without losing evidence

For a single difficult label, extract the locked crop, edit it at its exact dimensions and paste it back using the stored rectangle. An unboxed annotation needs full-canvas review or a new wording lock with a rectangle. A micro-patch operates on an existing full-size edited PNG. Each operation is confined to its label and can copy a texture, fill a rectangle, place an exact-size image or draw approved text with an inventoried font. Requiring an explicit rectangle prevents accidental figure-wide repainting.

Record defects in work and generate a separate prompt for each repair round. The prompt identifies the canvas hash, region, observed defect and target. Rebuild the proof, tiles and strips after changes. A previous observation cannot establish the new pixels. A 3× nearest-neighbor strip enlarges the actual glyphs without introducing a second interpolation step.
