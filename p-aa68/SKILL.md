---
name: tidal-revisions
description: Revise an existing hydrology PPTX by source slide and shape, synchronize native charts and workbooks, preserve untouched content and audit the published deck. Also supports new briefings.
---

# Controlled revisions to a tidal monitoring deck
Use this M2 workflow when the requested deliverable is an editable scientific presentation.
Read `/input/task.md`, `/input/case.json` and any resource manifest before choosing a plan.
Preserve the supplied `case_id` in the receipt and keep input files read-only.
Use `/app/work/` for plans, source digests, previews and numbered JSON gates.
Use `/app/output/` for the verified deliverables and their machine-readable receipt.

## Inspect the case
```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/inventory_deck.py" --inspect
```
Read `tidal_digest.md`, `tidal.starter.json` and the linked `inventory.json` in work.
After gate 1, inspection writes `tidal.inventory.json` separately to preserve the pinned inventory.
Follow each `shape_path` through its groups. Check table cells, chart caches, formulas and all embedded or supplied XLSX sheets.
Copy the starter to `revision.json` there and populate it with the exact evidence for this case.
An embedded `revision` plan in the case takes precedence. Inspection leaves the source files unchanged.
For local execution, append `--sandbox /path/to/case-root` to every command.

## Minimum plan
A field team corrected the dissolved metal label and replaced the paired COD changes.
Use the demo deck or match all source names, object IDs, original text and station labels to `inventory.json`.

```json
{
  "mode": "edit",
  "source": "old.pptx",
  "product": "revised.pptx",
  "render": "auto",
  "order": [4, 1, 3, 2],
  "changes": [
    {"op": "replace", "page": 1, "shape_id": 2,
     "before": "olved Pb", "after": "olved Cu"},
    {"op": "cell", "page": 2, "shape_id": 2,
     "row": 1, "column": 1, "before": "0.2", "after": "1.8"},
    {"op": "chart", "page": 3, "shape_id": 2,
     "categories": ["Upper", "Lower"],
     "series": [{"name": "COD (mg/L)", "values": [-3, 2]}]}
  ]
}
```

## Run the stages
```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/inventory_deck.py"
python3 -B "$ROOT/scripts/apply_changes.py"
python3 -B "$ROOT/scripts/tile_previews.py"
python3 -B "$ROOT/scripts/audit_revision.py" --stage 4
python3 -B "$ROOT/scripts/audit_revision.py" --stage 5
```
Read each `gate-N.json` before advancing. Intake returns zero even when a plan needs correction.
A valid gate records `passed: true`, its input snapshot, predecessor hash and pinned files.
Correct a failed input or plan and regenerate affected gates. Repeat all later stages after changing a gate.
### 1. Map the original deck
Register the source PPTX before choosing edit targets. Use `inventory.json` for exact shape IDs.
The presentation order determines one-based original page numbers. Table positions start at zero.
List each retained source page once in `order`. Omitted pages are removed together with orphan parts.
Inspect links into those pages, including jumps from slides that stay in the deck.
Review the immutable `v0.pptx` copy and original slide XML digests when tracing a disputed change.
### 2. Apply only authorized changes
Use `replace` for one exact span. Matching can cross styled runs within one paragraph.
A dynamic field, line break or hyperlink boundary can affect the intended selection. Inspect the source.
Use `cell` for a complete table entry. Keep station codes and trailing decimal zeros as strings.
Use `chart` for a complete ordered category vector and all named measurement series.
Each series must contain one finite value per category. Include units in its name.
Automatic resizing is disabled in the edited text body. Untouched bodies retain their original XML.
For `mode: new`, supply only `pages` with titles, lines, optional table or chart and notes.
Remove edit-specific source, order and changes keys when composing a new briefing.
### 3. Project in presentation order
Compare the numbered `overview.png` contact sheet against each single-page preview.
Verify that reordered labels still describe the correct gauge, sampling window and unit.
LibreOffice gets 30 seconds per conversion. A wireframe confirms geometry. Use `required` to enforce real rendering.
### 4. Reopen the revised package
The audit checks every authorized replacement, dynamic field, style and untouched slide.
It follows each edited chart to its linked worksheet and verifies formulas and all cached points.
Review the WCAG 4.5:1 contrast checks. Flag inherited issues in existing slides and correct any new slides that fall below the threshold.
A successful audit registers the verified candidate as v1. A failed edit restores the trusted source.
### 5. Publish and replay
The final check reopens the exported bytes and audits the resulting page and workbook records again.
Request `overview.png`, `page-2.png` or `revised.pdf` explicitly for visual evidence.
The portable Python replay captures the plan. The shell replay uses an installed skill directory.

## Deliver the result
The standard bundle includes `revised.pptx`, `content_map.json`, `evidence_map.json`, `change_log.md` and `reproduce.sh`.
Use `evidence_map.json` to trace every page to its source, authorized edits, checked series and final workbook hashes.
It also includes `report.md`, `details.csv`, `exclusions.json`, `reproduce.py` and `result.json`.
Only an explicit `output_contract.allowed_files` list narrows the published artifacts.
Read `order`, `removed` and `changes` alongside the source-to-output page map. Confirm all requested readings in the final workbook.
Use `field_routes.json` in work to map aliases onto measured fields.
For independently computed values, append `--finalize-values /app/work/contract_values.json` to the final command.
Resolve each key in `needs_agent_mapping` against the task. Keep validated values and provenance intact.
Intermediate receipts show `partial`. Advance on a passing gate. Check that `status` is `completed`, `all_present` is true and each required output exists.
Report soft rendering limits in `warnings`. Read `uncertainty` for any incomplete mandatory evidence.

## Recovery guide
| Finding | Action |
| --- | --- |
| Ambiguous text | Select a longer unique source phrase within the intended paragraph. |
| Workbook includes extra cells | Preserve the source and use a dedicated chart workbook. |
| Missing jump target | Restore the target in the retained page order. |
| Version digest changed | Rebuild from the verified input and regenerate later gates. |
| Mandatory preview unavailable | Install the listed office and PDF tools and regenerate the projection. |

Budget 64 rounds / 900 seconds. Reserve the final quarter for independent checks and targeted corrections.
Read [stage rules](handbook/stages.md) and [contract recovery](handbook/contracts.md) for detailed examples.
