# Harmonize a watershed diagram series and preserve its topology

## 1. Scientific scope

Use this workflow for diagrams of tributary flow, pollutant transport or wetland processes. Separate legacy figures, new topologies and externally supplied artwork by their intended products.

The series can combine an existing monitoring diagram with a new editable network and a figure supplied later by an author. The registry distinguishes a diagram from a reusable probe icon. A node can contain a symbol without becoming a second sampling location. Changes to labels, visual roles and positions are recorded separately so that a changed scientific relationship can be traced to the operation that introduced it.

Use `figures` for existing diagrams, `compose` for new geometry and `generated_svg` or `generated_image` for backfills. They may share a single plan. This plan builds an editable upstream-to-wetland diagram from the task and case alone. Supply an SVG source for each existing figure.

The case identifier follows the source through every stage. Review the units and sampling context for each new survey.

## 2. Staged pipeline and known limits

**1. Register figures and symbols.** Review `series_digest.md` and `starter.json`. Registered icons are excluded from automatic series discovery. An explicit work plan wins over automatic discovery. Declare `inherit_config` to preserve the supplied configuration. Inspect `style.json`, `assets_map.json` and `terms.csv`. Bind full labels to symbols and set `required_counts`. Review `generation_requests.json` for missing artwork. Record supplied originals separately from editable topology.

**2. Bind labels and terms.** Use source,target or old,new columns. Check the longest phrase first across adjacent text runs. The matcher scans the original wording once, respects identifier boundaries and protects already normalized phrases. Review `terms-1.svg`, formula indices and the replacement log. Verify that an axis qualifier still modifies its analyte.

**3. Normalize the series style.** Use `ink`, `water`, `land`, `activation` and `inhibition` as distinct color roles. Review resolved CSS variables, channel alpha, inherited opacity, stroke width, corner radii and the background. Check `styled-1.svg` for unchanged symbol interiors. Confirm arrowheads still describe the original effects.

**4. Measure geometry.** Review the actual label bounds and `geometry-issues.json`. Set `max_shift` in pixels to limit moves. Use `row`, `column` or `grid` for new networks. Separate labels without moving endpoints. Review `fit-1.svg` with the intended fonts. Geometry warnings identify limits of optional measurements.

**5. Recheck topology and publish.** Compare edge directions, node IDs, symbol counts, placements and terminology with the rebuilt source. Read `report.md`, `details.csv` and `exclusions.json`. Confirm every required diagram has a supplied or composed source. Use `render_png` for optional previews. A required PNG remains a file obligation until its actual image is verified.

Supported sources are static SVG documents with local references. A browser scripting environment and external stylesheets are outside the format. The renderer measures ink with installed fonts, so substitutions can alter spacing. A missing optional renderer leaves a disclosure in warnings. Raster supply proves visible image content, dimensions and file identity. The scientific meaning of a supplied bitmap still calls for human review.

Each stage reopens its predecessors and checks their source hashes, parent relationship and registered work files. The output contract is evaluated against current artifacts and computed results. An unresolved field appears in needs_agent_mapping. The final command accepts a JSON object through --finalize-values for independently computed values. Pipeline status and evidence identities remain protected. An advisory belongs in warnings and keeps a verified result usable.

The default delivery contains the registered figures, style.json, assets_map.json, terms.csv, generation_requests.json, details.csv, exclusions.json and report.md, reproduce.py and result.json. Only a declared allowed_files list narrows that set. The replay script carries stage code and approved plan material. It checks the original source inventory before execution. This makes source data and compatible local dependencies necessary for replay.

## 3. Offline synthetic tests and injected faults

The walkthrough generates a lead monitoring diagram and a two-color probe symbol, then composes a river-to-estuary network. It verifies two editable diagrams, three symbol instances and a single terminology change before comparing independent replay digests.

The local run passed 66 unit tests with no skipped cases. The six offline synthetic probes in qa/stage_probes.py ran successfully and printed `STAGE PROBES: 6/6 passed`. These checks are drawn from the regression suite and are counted once. This is local verification, not an official hidden-case score.

| Injected fault | Observed protection | Result |
| --- | --- | --- |
| Replaced intermediate SVG | Detect a substituted figure even after placement. | Pass |
| Stale gate chain | Require descendants of the current inventory. | Pass |
| Invalid alpha or shared arrowhead | Detect invalid channel opacity and incompatible marker roles. | Pass |
| Duplicate or external reference | Reject ambiguous identities and unresolved local links. | Pass |
| Missing requested diagram | Write a generation request and keep the obligation open. | Pass |
| Immovable label collision | Record geometry diagnostics and withhold an unverified candidate. | Pass |

The scripts generate their fixtures in disposable directories. A passing probe confirms that its injected fault produced the expected response.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/qa/stage_probes.py"
python3 -B "$ROOT/walkthrough/verify_demo.py"
python3 -B -m unittest discover -s "$ROOT/tests" -v
```
