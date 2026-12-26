---
name: delta-typeset
description: Mount hydrology figures, native measurement charts and editable station tables in a supplied PPTX template. Preserve master, layout and theme bytes while checking safe bounds, placeholder geometry, aspect and contrast.
---

# Fit watershed results to a protected slide master
Read `/input/task.md`, `/input/case.json` and any resource manifest before choosing a plan.
Preserve the supplied `case_id` in the receipt and keep input files read-only.
Keep plans and gates in `/app/work`. Review the verified deck and receipt in `/app/output`.

## Inspect and build in two commands

Run these from the skill directory. Use the installed scripts path when working elsewhere.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/map_frame.py" --inspect
# Review /app/work/delta.starter.json and save your plan as /app/work/fit.json.
python3 -B "$ROOT/scripts/map_frame.py" --build
```

Inspection reads the actual files in `/input`, including supporting CSV, TSV and SQLite headers and sampled units.
It also works with an empty input directory. Look in `/app/work/delta_digest.md` for the inventory.
The work plan takes precedence over the inline `fit` object. After an edit, repeat `--build` in the same directories.
It regenerates the stages and checks the new delivery before replacing previously accepted files.
All scripts accept `--input DIR --work DIR --output DIR` or a common `--sandbox ROOT`.

## Choose the source and design

`deck_inventory` records the actual design layouts and slide titles. The starter identifies a POTX or a template PPTX
and the source deck when the choice is clear. Where the roles are ambiguous, set `template` and `source` explicitly.
Use filenames relative to `/input`. The source may also be named `file` or `source_deck`.
For whole-deck migration, leave `pages` absent or empty. The starter’s `migration` flag refreshes content from the source.
For a manual storyboard, omit `migration` and supply your own `pages`. With one unambiguous design, a minimal plan is

```json
{"pages":[{"title":"Oxygen sampling at South Quay","lines":["The probes share a calibration date."]}]}
```

The default product is `fit.pptx`. The renderer, layout indices, color choices and separate notes are optional.

## What the build checks automatically

### 1. Measure the template
Register the PPTX and record hashes of every master, layout, theme and their relationship parts.
Select zero-based `master_index` and `layout_index` when the laboratory requires a specific pair.
Omit those indices for automatic selection. Review the chosen layout and its effective background.
Read the largest usable rectangle in EMU after padding each inherited decoration.
A corner logo needs a local clearance. A full-width header reserves a band across the canvas.
Confirm that the original master has fixed text sizing and a measurable solid background.
### 2. Prepare the figures and palette
Register each image with a unique `id`. Reference that id from a page through `picture`.
Use a PNG or JPEG directly, or specify a PDF with a one-based page and displayed-point `box`.
For an older deck give the source PPTX, original page and numeric `shape_id`.
Preserve visible crop and quarter-turn orientation. Resolve mirrored or arbitrary rotations at source.
Use six-digit RGB values for `ink` and `accent` when the task supplies a palette.
Review `palette_assets.json` to confirm image dimensions, fingerprints and contrast adjustments.
### 3. Mount editable content
For a manual page use one title, up to five short lines and one `picture`, `table` or `chart`.
Whole-deck migration preserves slide order, titles, body lines, multiple pictures, native tables, editable charts with workbooks and notes.
Charts accept `column`, `bar` or `line` and one finite value per category in each named series. Category labels sit below negative values.
Write `notes` for a specific speaking cue. When omitted, the stage builds a cue from the actual exhibit.
Keep station identifiers and precision-bearing measurements as strings in a rectangular table.
A compatible layout slot receives explicit offsets and extents in `a:xfrm`.
Unused placeholders are removed, including any spare title prompt.
Headings wrap at 14–28 pt and sit at the vertical center of the assigned frame.
The image retains its original proportions across portrait, wide and standard templates.
Master, layout and theme parts are restored from their original bytes before reopening.
### 4. Inspect the finished slides
The auditor reopens the chart data cache, embedded workbook and notes, and checks active shapes, cell fills and source figure fingerprints.
Review contrast of at least 4.5 and aspect error of at most 3 percent.
Check the cover for obsolete measurements or identifiers inherited from the template.
Require real projection with `render: required` to check text placement. On timeout (`SOFFICE_TIMEOUT`, default 90 seconds), `auto` uses marked wireframes.
Request `fit_audit.json`, `fit.pdf` or `page-2.png` explicitly for separate proof.

## Deliver and verify

The bundle normally contains the editable PPTX, `speaker_notes.md`, `evidence_map.json`, `report.md`, audit tables
and a Python replay. Check `protected`, `safe`, `min_contrast` and `max_aspect_error` for the template transfer.
The contract accepts flat filenames or types, nested descriptors with `type`, `required` and `value`, or JSON Schema
`required` and `properties`. It also accepts `required_fields`, `required_files` and `allowed_files`.
Use `deck`, `pptx`, `revised_deck`, `adapted_deck`, `presentation`, `output_pptx`, `rebuilt_deck` or `slide_deck`
for the PPTX. Use `report` or `report_md`, `speaker_notes` or `notes`, and `pdf` or `deck_pdf` for related files.
A filename such as `{"output_pptx":"briefing.pptx"}` publishes that exact name. An allowlist limits the final bundle.

For extra computed fields, append `--finalize-values /app/work/contract_values.json` to `--build`.
Supply a JSON object of independently verified values. To fill a missing field after the audit, run

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/inspect_fit.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Here `--stage 5` is an alias for the fourth and final gate.
A verified `/app/output/result.json` has `status` set to `completed` and `all_present` set to true.
Check `needs_agent_mapping` and `uncertainty` for unresolved requirements. Optional preview limits appear in `warnings`.
In automatic mode the editable PPTX remains available if LibreOffice times out or the PDF software is missing.
An explicitly required PDF or strict rendering still needs a real export.

## Recovery guide
| Finding | Action |
| --- | --- |
| Master enables autosizing | Obtain a compatible fixed-size template and repeat profiling. |
| Missing figure | Match the registered asset id to the page and confirm its source. |
| Overlong heading | Shorten the claim while retaining the station, unit and qualifier. |
| Cell contrast below 4.5 | Review the measured background and the selected table fill. |
| Mandatory preview unavailable | Install the listed office and PDF tools and regenerate the projection. |

Budget 64 rounds / 900 seconds. Reserve the final quarter for independent checks and targeted corrections.
Read [stage rules](handbook/stages.md) and [contract recovery](handbook/contracts.md) for detailed examples.
