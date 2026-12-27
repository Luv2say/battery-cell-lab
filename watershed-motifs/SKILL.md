---
name: watershed-motifs
description: Harmonize a series of scientific SVG diagrams, reuse multicolor symbols, compose editable flow networks and audit watershed terminology, measurements and directed connections.
---

# Harmonize a watershed diagram series

Use this skill for tributary flow, pollutant transport and wetland process diagrams. Preserve sampling locations, measurements, units and flow directions across the series. A case may combine existing diagrams (`figures`), new networks (`compose`) and artwork supplied later (`generated_svg` or `generated_image`).

## Inspect the case and approve the plan

Keep originals read-only. The default directories are `/input`, `/app/work` and `/app/output`. For a local case, append `--sandbox ROOT` to every command, or specify three disjoint directories with `--input DIR --work DIR --output DIR`. Budget 64 rounds / 900 seconds. Use the first ten rounds for inventory and reserve 180 seconds for verification and replay.

Run the commands from the skill directory. Set `ROOT` to the installed skill path when starting elsewhere.

```sh
ROOT=.
python3 -B "$ROOT/scripts/catalog_symbols.py" --inspect
```

1. Read the task, resource notes and `case.json`. Preserve `case_id`. Check each `output_contract` field, required path, preview and any `allowed_files` restriction.
2. Compare `series_digest.md` and `series.starter.json` in work with the actual diagrams, `style.json`, `assets_map.json` and `terms.csv`. Exclude reusable icons from the panel list. Inspection preserves earlier gates.
3. Use `case.json` → `motifs` or save the reviewed plan as `motifs.json` in work. The work plan takes precedence. Explicit targets, colors, fonts, bindings and terms take priority over inference. Keep approved configuration locked with `inherit: true` for a new panel or `inherit_config: true` for byte-preserving delivery.
4. Use a stable `data-slot`, `data-node` or ID for the same scientific object in every panel. Check that each has the same fill and symbol, even if the input colors or drawing order differ.

For example, this plan assigns one probe to each of two monitoring panels. Both source diagrams must contain the matching group or label.

```json
{
  "figures": [
    {"source": "upper.svg", "product": "figures/upper.svg"},
    {"source": "marsh.svg", "product": "figures/marsh.svg"}
  ],
  "palette": ["#0072B2", "#D55E00", "#009E73"],
  "identity_colors": {"inlet": "#0072B2"},
  "font_family": "Arial",
  "font_sizes": {"label": 16, "title": 18},
  "text_color": "#26394A",
  "connector_color": "#405666",
  "connector_width": 2,
  "assets": {"probe": {"source": "probe.svg", "mode": "auto"}},
  "bindings": {"Sampling station": "probe"},
  "required_counts": {"probe": {"upper": 1, "marsh": 1}},
  "render_png": true
}
```

## Build and check all five gates

```sh
python3 -B "$ROOT/scripts/catalog_symbols.py" --build
```

Each `gate-N.json` links the previous gate, registered inputs, intermediate digests and sealed stage data. Check `passed` even when intake exits with code zero. Intermediate results are `partial`. A revised work plan causes dependent steps to recalculate.

| Stage | Review before publication |
| --- | --- |
| 1 · Register | Confirm each source, original label, measurement, node and directed edge in the inventory. Check the symbol source and expected count in each panel. |
| 2 · Bind | Inspect `terms-1.svg` and the edit log. Check split labels, station numbers, formula indices and units. |
| 3 · Style | Inspect `styled-1.svg`. Check node fill separately from outline and connector color, marker paint, line width, opacity and font hierarchy. |
| 4 · Fit | Check `fit-1.svg` and `geometry-issues.json`. Only labels may move, within `max_shift` output pixels. |
| 5 · Publish | Read the delivered SVGs, `details.csv`, `report.md` and `exclusions.json`. Match every `required_counts` entry to real local symbols and their source fingerprints. |

For individual steps, run these commands in order.

```sh
python3 -B "$ROOT/scripts/catalog_symbols.py"
python3 -B "$ROOT/scripts/bind_terms.py"
python3 -B "$ROOT/scripts/tune_roles.py"
python3 -B "$ROOT/scripts/settle_bounds.py" --stage 4
python3 -B "$ROOT/scripts/settle_bounds.py" --stage 5
```

## Review at delivery size and resolve gaps

Set `render_png: true` for previews. Open the rendered panels side by side at final size with the intended fonts. Check occlusion, cropped labels, visible arrowheads and inhibition bars, and the station or analyte each label belongs to. Review `warnings` if the renderer or measurements were unavailable. A required PNG needs an actual verified file.

Read `generation_requests.json` in work for missing artwork. Supply the approved SVG for a missing symbol. For a missing panel, use its brief, palette and constraints to generate or obtain artwork, inspect it, register the file in `generated_svg` or `generated_image`, and rebuild. Verify the request clears and the delivered geometry, labels and count match the case.

Confirm `status == "completed"`, `all_present == true`, `contract_valid == true` and empty `uncertainty` and `needs_agent_mapping` in `result.json`. Verify each recorded file digest. Use [contract recovery](handbook/contracts.md) for field aliases, computed values, filtering and rollback.

## Add a panel in a clean directory

1. Copy the approved `style.json`, `assets_map.json` and `terms.csv` into a fresh input directory. Add only the new SVG and its own `case.json`. For byte-locked legacy files without embedded icons, use the portable copies described in [the handoff guide](handbook/contracts.md).
2. Set `inherit: true`, a new `case_id`, the new `figures` list and its delivery contract. Specify current per-panel counts. Run inspection and build without the original icon files.
3. Check the real symbol paths, label edits and series colors. Confirm the new measurement, such as `14 mg`, survived unchanged. Repeat with the original icon available. Missing or invalid sources and snapshots must block acceptance.
4. For an exact replay of an accepted case, run its `reproduce.py --sandbox ROOT` on an identical input tree. Compare the output digests.

See [stage rules and examples](handbook/stages.md) for color precedence, count formats, editable networks and the limits of measured layout.
