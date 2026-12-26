# Scientific checks for watershed-motifs

The series can combine an existing monitoring diagram with a new editable network and a figure supplied later by an author. The registry distinguishes a diagram from a reusable probe icon. A node can contain a symbol without becoming a second sampling location. Changes to labels, visual roles and positions are recorded separately so that a changed scientific relationship can be traced to the operation that introduced it.

Use `figures` for existing diagrams, `compose` for new geometry and `generated_svg` or `generated_image` for backfills. They may share a single plan.

## 1. Register figures and symbols

Review `series_digest.md` and `starter.json`. Registered icons are excluded from automatic series discovery. An explicit work plan wins over automatic discovery. Declare `inherit_config` to preserve the supplied configuration. Inspect `style.json`, `assets_map.json` and `terms.csv`. Bind full labels to symbols and set `required_counts`. Review `generation_requests.json` for missing artwork. Record supplied originals separately from editable topology.

Review point — Detect a substituted figure even after placement.

## 2. Bind labels and terms

Use source,target or old,new columns. Check the longest phrase first across adjacent text runs. The matcher scans the original wording once, respects identifier boundaries and protects already normalized phrases. Review `terms-1.svg`, formula indices and the replacement log. Verify that an axis qualifier still modifies its analyte.

Review point — Require descendants of the current inventory.

## 3. Normalize the series style

Use `ink`, `water`, `land`, `activation` and `inhibition` as distinct color roles. Review resolved CSS variables, channel alpha, inherited opacity, stroke width, corner radii and the background. Check `styled-1.svg` for unchanged symbol interiors. Confirm arrowheads still describe the original effects.

Review point — Detect invalid channel opacity and incompatible marker roles.

## 4. Measure geometry

Review the actual label bounds and `geometry-issues.json`. Set `max_shift` in pixels to limit moves. Use `row`, `column` or `grid` for new networks. Separate labels without moving endpoints. Review `fit-1.svg` with the intended fonts. Geometry warnings identify limits of optional measurements.

Review point — Reject ambiguous identities and unresolved local links.

## 5. Recheck topology and publish

Compare edge directions, node IDs, symbol counts, placements and terminology with the rebuilt source. Read `report.md`, `details.csv` and `exclusions.json`. Confirm every required diagram has a supplied or composed source. Use `render_png` for optional previews. A required PNG remains a file obligation until its actual image is verified.

Review point — Write a generation request and keep the obligation open.

## Example and interpretation

The walkthrough generates a lead monitoring diagram and a two-color probe symbol, then composes a river-to-estuary network. It verifies two editable diagrams, three symbol instances and a single terminology change before comparing independent replay digests.

Supported sources are static SVG documents with local references. A browser scripting environment and external stylesheets are outside the format. The renderer measures ink with installed fonts, so substitutions can alter spacing. A missing optional renderer leaves a disclosure in warnings. Raster supply proves visible image content, dimensions and file identity. The scientific meaning of a supplied bitmap still calls for human review.

The output record documents a particular set of input bytes. A different sampling protocol, observed unit or diagram source needs its own inventory and dependent checks.
