---
name: watershed-motifs
description: Harmonize scientific SVG diagrams, reuse multicolor symbols, compose editable flow networks and audit supplied artwork against hydrology terminology and directed connections.
---

# Harmonize a watershed diagram series and preserve its topology

Use this workflow for diagrams of tributary flow, pollutant transport or wetland processes. Separate legacy figures, new topologies and externally supplied artwork by their intended products. Use `figures` for existing diagrams, `compose` for new geometry and `generated_svg` or `generated_image` for backfills. They may share a single plan.

## Inspect, review the plan and build

Read `/input/task.md`, `/input/case.json`, the attachments and any resource notes. Preserve the actual `case_id`.
Keep originals read-only. Plans and numbered JSON gates live under `/app/work`. Delivery files go under `/app/output`.
Append `--sandbox ROOT` or override individual directories with `--input DIR --work DIR --output DIR`.
Budget 64 rounds / 900 seconds. Use the first ten rounds for inventory and reserve 180 seconds for verification and replay.
The inspection below writes `series_digest.md` and `series.starter.json` in work. It preserves existing gates. The work plan takes priority over inline settings. Edits trigger fresh calculations before the next stage.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/catalog_symbols.py" --inspect
# Map each symbol and save /app/work/motifs.json.
python3 -B "$ROOT/scripts/catalog_symbols.py" --build
```

## Prepare the `motifs` plan

Place this object under `motifs` in the case or save it as `motifs.json` in work.
This plan builds an editable upstream-to-wetland diagram from the task and case alone. Supply an SVG source for each existing figure.

```json
{
  "figures": [],
  "font_family": "Arial",
  "font_size": 16,
  "compose": {
    "product": "network.svg",
    "layout": "row",
    "nodes": [
      {"id": "up", "label": "River"},
      {"id": "pool", "label": "Wetland"}
    ],
    "edges": [
      {"from": "up", "to": "pool", "effect": "flow"}
    ]
  }
}
```

## Optional step-by-step commands

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/catalog_symbols.py"
python3 -B "$ROOT/scripts/bind_terms.py"
python3 -B "$ROOT/scripts/tune_roles.py"
python3 -B "$ROOT/scripts/settle_bounds.py" --stage 4
python3 -B "$ROOT/scripts/settle_bounds.py" --stage 5
```

## 1. Register figures and symbols
Review `series_digest.md` and `starter.json`. Registered icons are excluded from automatic series discovery.
An explicit work plan wins over automatic discovery. Declare `inherit_config` to preserve the supplied configuration.
Inspect `style.json`, `assets_map.json` and `terms.csv`. Bind full labels to symbols and set `required_counts`.
Review `generation_requests.json` for missing artwork. Record supplied originals separately from editable topology.

## 2. Bind labels and terms
Use source,target or old,new columns. Check the longest phrase first across adjacent text runs.
The matcher scans the original wording once, respects identifier boundaries and protects already normalized phrases.
Review `terms-1.svg`, formula indices and the replacement log. Verify that an axis qualifier still modifies its analyte.

## 3. Normalize the series style
Use `ink`, `water`, `land`, `activation` and `inhibition` as distinct color roles.
Review resolved CSS variables, channel alpha, inherited opacity, stroke width, corner radii and the background.
Check `styled-1.svg` for unchanged symbol interiors. Confirm arrowheads still describe the original effects.

## 4. Measure geometry
Review the actual label bounds and `geometry-issues.json`. Set `max_shift` in pixels to limit moves.
Use `row`, `column` or `grid` for new networks. Separate labels without moving endpoints.
Review `fit-1.svg` with the intended fonts. Geometry warnings identify limits of optional measurements.

## 5. Recheck topology and publish
Compare edge directions, node IDs, symbol counts, placements and terminology with the rebuilt source.
Read `report.md`, `details.csv` and `exclusions.json`. Confirm every required diagram has a supplied or composed source.
Use `render_png` for optional previews. A required PNG remains a file obligation until its actual image is verified.

## Resolve the delivery contract

After each command check `gate-N.json` for `passed`, including after a zero exit from intake.
Refresh downstream stages after changing an earlier plan. Each gate records the source inventory and its parent.
Intermediate receipts show `partial`. Advance on a passing gate. Check `result.json` for `status` equal to `completed`, `all_present` true and an empty `needs_agent_mapping` list.
Map a derived alias in `field_routes.json` with `{"diagram_total":"figure_count"}`.
For independent computed fields, supply a JSON object to the final stage. Retain the evidence supporting those values.
Use the following command when the contract calls for a computed overlay.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/settle_bounds.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Only an explicit `allowed_files` list filters the evidence package. Verify each required file against its recorded digest.
Review `warnings` separately from missing evidence in `uncertainty`. Use `reproduce.py` with the original inputs for independent replay.

## Troubleshooting

| Finding | Next check |
| --- | --- |
| Icon listed as a figure | Register the source in the asset map or list series files explicitly. |
| Count mismatch | Check label bindings and count every actual use of the symbol. |
| Missing diagram | Supply the registered image or an authorized topology and repeat inventory. |

See [stage rules](handbook/stages.md) and [contract recovery](handbook/contracts.md) for worked checks.
