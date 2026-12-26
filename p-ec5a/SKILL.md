---
name: river-graphics
description: Plot hydrology and water quality samples by station, time, continuous coordinate or distribution. Audit counts, error bars, vector geometry and print legibility.
---

# Plot river observations and verify the rendered evidence

Use one sampling question and one response per panel. Keep source row numbers through grouping so the caption, plotted points and excluded records can be reconciled. Choose the horizontal structure before choosing a chart. Station codes denote categories even when all of their characters are digits.

## Inspect, review the plan and build

Read `/input/task.md`, `/input/case.json`, the attachments and any resource notes. Preserve the actual `case_id`.
Keep originals read-only. Plans and numbered JSON gates live under `/app/work`. Delivery files go under `/app/output`.
Append `--sandbox ROOT` or override individual directories with `--input DIR --work DIR --output DIR`.
Budget 64 rounds / 900 seconds. Use the first ten rounds for inventory and reserve 180 seconds for verification and replay.
The inspection below writes `river_digest.md` and `river.starter.json` in work. It preserves existing gates. The work plan takes priority over inline settings. Edits trigger fresh calculations before the next stage.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/read_series.py" --inspect
# Choose the uncertainty measure and save /app/work/visual.json.
python3 -B "$ROOT/scripts/read_series.py" --build
```

## Prepare the `visual` plan

Place this object under `visual` in the case or save it as `visual.json` in work.
Use the fields site, season, COD and unit with optional qc_flag. Supply numeric COD measurements and one declared concentration unit.

```json
{
  "sheet": "river.csv",
  "structure": "category",
  "x": "site",
  "value": "COD",
  "series": "season",
  "unit": "mg/L",
  "unit_column": "unit",
  "chart": "bar",
  "error_kind": "SD",
  "title": "Seasonal oxygen demand by station",
  "x_label": "Monitoring station",
  "y_label": "COD (mg/L)"
}
```

## Optional step-by-step commands

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/read_series.py"
python3 -B "$ROOT/scripts/choose_marks.py"
python3 -B "$ROOT/scripts/draw_panels.py"
python3 -B "$ROOT/scripts/test_legibility.py" --stage 4
python3 -B "$ROOT/scripts/test_legibility.py" --stage 5
```

## 1. Profile the observations
Choose a CSV, TSV or SQLite table. A database sheet uses `river.db::samples` with the actual table name.
Review missing values, nonfinite numbers, quality failures and mismatched units in the exclusion ledger.
An exact repeated row is flagged and retained. Resolve its sampling meaning with the data owner.

## 2. Choose marks and uncertainty
Use `category` for unordered groups with `points` or zero-based `bar`. Use `time` for lines at actual timestamps.
Use `continuous` for numeric scatter. Choose `distribution` to show points and boxes for cells of at least five.
Choose `SD`, `SEM` or `95% CI`. Student t intervals assume appropriate independent observations.
Verify `cells`, including each n, mean and error half-width. Singletons have no estimable dispersion.

## 3. Draw the panel
Use the approved order, labels and units in `encoding.json`. Up to eight series have distinct visual encodings.
Inspect native SVG lettering, PDF vectors and the 320 DPI PNG at the intended print dimensions.
Check that the axis spacing preserves the observed coordinates and that dry-season zeros remain visible.

## 4. Audit the render
Inspect `accessibility.json` for the sample account, label extents, grayscale appearance and border margins.
Compare SVG marks, endpoints and error widths to the original cells after independently rereading the table.
Review similar color pairs using hatch patterns and marker shapes. Record optional renderer limitations.

## 5. Publish figure and caption
Read `caption.md` independently. Confirm the unit, total N, cell sizes, error definition and excluded observations.
Match `details.csv` and `exclusions.json` with the source lines, including exact repeats.
Read `report.md` and verify that the delivery contains each figure format requested by the contract.

## Resolve the delivery contract

After each command check `gate-N.json` for `passed`, including after a zero exit from intake.
Refresh downstream stages after changing an earlier plan. Each gate records the source inventory and its parent.
Intermediate receipts show `partial`. Advance on a passing gate. Check `result.json` for `status` equal to `completed`, `all_present` true and an empty `needs_agent_mapping` list.
Map a derived alias in `field_routes.json` with `{"station_observations":"n"}`.
For independent computed fields, supply a JSON object to the final stage. Retain the evidence supporting those values.
Use the following command when the contract calls for a computed overlay.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/test_legibility.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Only an explicit `allowed_files` list filters the evidence package. Verify each required file against its recorded digest.
Review `warnings` separately from missing evidence in `uncertainty`. Use `reproduce.py` with the original inputs for independent replay.

## Troubleshooting

| Finding | Next check |
| --- | --- |
| Wrong axis order | Check structure and date offsets. Use explicit categories for station IDs. |
| Missing glyph or overlap | Supply a compatible font, shorten axis text or split the study into panels. |
| Changed error endpoint | Rebuild from the verified cell plan and review the SVG coordinates. |

See [stage rules](handbook/stages.md) and [contract recovery](handbook/contracts.md) for worked checks.
