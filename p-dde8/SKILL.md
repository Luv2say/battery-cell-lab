---
name: estuary-talk
description: Build a hydrology research talk from page-anchored papers, with cited figures, editable station charts, timed speaker notes and independent checks of units and attribution.
---

# Evidence from estuary papers to editable slides
Use this M2 workflow when the requested deliverable is an editable scientific presentation.
Read `/input/task.md`, `/input/case.json` and any resource manifest before choosing a plan.
Preserve the supplied `case_id` in the receipt and keep input files read-only.
Use `/app/work/` for plans, source digests, previews and numbered JSON gates.
Use `/app/output/` for the verified deliverables and their machine-readable receipt.

## Inspect the case
```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/mine_pages.py" --inspect
```
Read `estuary_digest.md` and `estuary.starter.json` in the work directory.
Copy the starter to `talk.json` there and populate it with the exact evidence for this case.
An embedded `talk` plan in the case takes precedence. Inspection leaves the source files unchanged.
For local execution, append `--sandbox /path/to/case-root` to every command.

## Minimum plan
A matched-station paper reports falling COD upstream and rising COD downstream.
`study.md` must contain the two quoted passages on its first page. Use form feeds to delimit pages in text.

```json
{
  "product": "seminar.pptx",
  "render": "auto",
  "slides": [
    {"kind": "cover", "claim": "Water quality varies along the tidal reach",
     "seconds": 25, "points": ["Paired sampling across the estuary"],
     "notes": "Introduce the field campaign and the tidal phases at the two gauges.",
     "evidence": [{"source": "study.md", "page": 1, "role": "method",
                   "quote": "Compare stations along the reach."}]},
    {"kind": "chart", "claim": "COD changes in opposite directions by station",
     "seconds": 45, "points": ["Compare changes against the paired reference"],
     "notes": "Explain why a decrease can coexist with a positive concentration.",
     "chart": {"series": "COD", "categories": ["Upstream", "Downstream"],
               "values": [-2, 3], "unit": "mg/L"},
     "evidence": [{"source": "study.md", "page": 1, "role": "measured",
                   "quote": "Upstream COD changed by -2 mg/L, Downstream COD changed by 3 mg/L."}]}
  ]
}
```

## Run the stages
```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/mine_pages.py"
python3 -B "$ROOT/scripts/measure_canvas.py"
python3 -B "$ROOT/scripts/stage_claims.py"
python3 -B "$ROOT/scripts/project_pages.py" --stage 4
python3 -B "$ROOT/scripts/project_pages.py" --stage 5
```
Read each `gate-N.json` before advancing. Intake returns zero even when a plan needs correction.
A valid gate records `passed: true`, its input snapshot, predecessor hash and pinned files.
Correct a failed input or plan and regenerate affected gates. Repeat all later stages after changing a gate.
### 1. Locate evidence
Read the task, identify the audience and assign each slide a single defensible conclusion.
Use `page_index.json` to locate exact source quotations. Page numbering starts at one.
PDF matching joins wrapped words and expands typographic ligatures. Check signs, subscripts and units in the original passage.
Give each item a role of `method`, `measured`, `baseline`, `model` or `schematic`.
Carry every scientific qualifier forward. Add a `protect` list for critical phrases such as “Dissolved”.
Register figure `crops` with an id, PDF source, page, displayed-point box and 220–1200 dpi.
Link each figure to the same source and page as its evidence. Keep axis labels inside the crop.
### 2. Profile the canvas
Set `template` to a source PPTX when the talk must inherit a laboratory master.
Compare the available area, master decorations and background before allocating space.
Check the cover against inherited text. Keep the case identifier out of the presentation.
### 3. Compose the scientific argument
Place the cover first, followed by claim, chart, table or figure slides.
Use no more than three brief points per slide and positive integer seconds.
Use a native table with `headers` and `rows` for station IDs and reported precision.
A chart takes one series and up to twelve unique categories. Preserve negative signs.
A figure references a registered crop identifier through `crop`.
Use notes for sampling design, interpretation and limitations beyond the visible text.
### 4. Project and inspect
Review each station label, the axis units and any small numbers in the paper figures.
Read the rendered text audit for clipping and collisions. Check the exported notes against pacing.
LibreOffice has a 30-second conversion limit. A geometry preview leaves fonts and line breaks unverified. Select `required` for a real PDF.
### 5. Trace each claim
The audit rereads slides, notes, embedded measurements and original passages in presentation order.
It checks station assignments, source roles, baseline credit and measurement units.
Review the WCAG contrast check for visible lettering. The minimum ratio is 4.5 to 1.
Each preview is checked against the PDF or independently reconstructed wireframe.
Request `seminar.pdf` or `page-2.png` for separate visual proof. The optional `evidence.json` contains the page list.

## Deliver the result
The standard bundle includes `seminar.pptx`, matching `speaker_notes.md` and the source-linked `evidence_map.json`.
It also includes `report.md`, `details.csv`, `exclusions.json`, `reproduce.py` and `result.json`.
Only an explicit `output_contract.allowed_files` list narrows the published artifacts.
Check `evidence_map.json` against the deck and notes hashes. Audit the source offsets and station assignments in `pages`.
Check `duration_seconds` against the speaking slot. Run `reproduce.py` with the original input tree in a clean sandbox to repeat the talk.
Use `field_routes.json` in work to map aliases onto measured fields.
For independently computed values, append `--finalize-values /app/work/contract_values.json` to the final command.
Resolve each key in `needs_agent_mapping` against the task. Keep validated values and provenance intact.
Intermediate receipts show `partial`. Advance on a passing gate. Check that `status` is `completed`, `all_present` is true and each required output exists.
Report soft rendering limits in `warnings`. Read `uncertainty` for any incomplete mandatory evidence.

## Recovery guide
| Finding | Action |
| --- | --- |
| Quote cannot be located | Check the page number and extract the original sentence again. |
| Station assignment differs | Order categories and measurements together using the cited clauses. |
| Notes repeat the slide | Add context about sampling uncertainty and duration. |
| Source unit differs | Read the axis label and the paper again before editing the plan. |
| Mandatory preview unavailable | Install the listed office and PDF tools and regenerate the projection. |

Budget 64 rounds / 900 seconds. Reserve the final quarter for independent checks and targeted corrections.
Read [stage rules](handbook/stages.md) and [contract recovery](handbook/contracts.md) for detailed examples.
