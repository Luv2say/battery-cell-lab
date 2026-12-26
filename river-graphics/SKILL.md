---
name: river-graphics
description: Plot hydrology and water quality samples by station, time, continuous coordinate or distribution. Audit counts, error bars, vector geometry and print legibility.
---

# Plot river observations

## Inspect and build

Run these commands from the skill directory. The installed directory is usually `/skills/weekly-skill`.
Use the same `--input DIR --work DIR --output DIR` overrides on either command for a local case.
The defaults are `/input`, `/app/work` and `/app/output`. You can also set their common root with `--sandbox ROOT`.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/read_series.py" --inspect
# Review /app/work/river.starter.json and save your choices as /app/work/visual.json.
python3 -B "$ROOT/scripts/read_series.py" --build
```

Inspection reads real CSV and TSV headers, SQLite tables and observed units. It writes `river_digest.md` and
`river.starter.json` in work. Empty input produces an empty starter. Inspection leaves the existing plan and delivery alone.
Read the task, the case contract and the digest before choosing the response and groups. Keep original inputs read-only.

Build runs all five stages, including an independent reread, figure checks and publication. A saved `visual.json`
takes priority over the inline `visual` object in `case.json`. After an edit, run `--build` again in the same directories.
The build refreshes its own gates and replaces previously accepted products after verification.

## Review the proposed plan

Use `sheet` for a relative filename. SQLite sheets include `::` followed by the exact table name.
Select the measured column with `value` and the horizontal coordinate with `x`. The starter proposes these from
observed data. Review them when more than one measurement or table could answer the task.

| Plan field | Accepted alternatives or defaults |
| --- | --- |
| `sheet` | `file`, `data`, `source` |
| `value` | `y`, `metric` |
| `series` | `group`, `hue`, `color`. Set to null for one series. |
| `chart` | `kind`, `type`, `family`. Defaults to automatic selection. |
| `error_kind` | `error`, `error_bar`. Choose SD, SEM or the default 95% CI. |
| `unit_column`, `unit` | A recognized unit column and its most frequent unit are inferred when available. |
| `title`, `x_label`, `y_label`, `dpi` | Generated from the selected columns, with a 320 dpi default. |

Check the unit before pooling observations. A different unit excludes that row. Quality failures, missing values
and exclusions appear in the evidence files. Exact duplicate rows remain in the sample and generate a warning.
Use category points or zero-based bars for sites, lines for timestamps and scatter for continuous coordinates.
For a single response, `structure` set to `distribution` shows the observations and adds boxes at five readings per cell.
Use up to eight series. A singleton has no estimable error bar. Student t intervals assume independent observations.

## Deliver the requested files

The builder reads `output_contract` as a flat mapping, nested descriptors, or JSON Schema with required properties.
It also reads `required_fields`, `required_files` and `allowed_files`. Standard figure, caption and report names bind
automatically. For example, `{"figure_png":"reach.png","caption_md":"caption.md"}` publishes those exact files.
The default set includes PNG, SVG, PDF, caption, report, audit, ledgers and a replay script. An explicit allowlist
limits delivery. A missing mandatory file or an unresolved required field prevents completion.

For independently computed fields, save a JSON object in `/app/work/contract_values.json` and append
`--finalize-values /app/work/contract_values.json` to the build command. To publish an existing audit with new values,
use either `read_series.py` or `test_legibility.py` with the stage-five option.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/read_series.py" --build --finalize-values /app/work/contract_values.json
# Or reuse a verified audit
python3 -B "$ROOT/scripts/test_legibility.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Check `/app/output/result.json` for `status` equal to `completed` and `all_present` true.
Intermediate stages use `partial`. Review `warnings` for optional renderer limitations and presentation notes.
For a failed build, use `uncertainty` and `needs_agent_mapping` to locate missing evidence.
See [scientific checks](handbook/stages.md) and [contract recovery](handbook/contracts.md).
