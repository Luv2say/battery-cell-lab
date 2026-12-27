---
name: tidal-revisions
description: Revise an existing hydrology PPTX by source slide and shape, synchronize native charts and workbooks, preserve untouched content and audit the published deck. Also supports new briefings.
---

# Controlled revisions to a tidal monitoring deck
Read `/input/task.md`, `/input/case.json` and any resource manifest before choosing a plan.
Preserve the supplied `case_id` in the receipt and keep input files read-only.
Keep plans and gates in `/app/work`. Review the verified deck and receipt in `/app/output`.

## Inspect and build in two commands

Run these from the skill directory. Use the installed scripts path when working elsewhere.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/inventory_deck.py" --inspect
# Review /app/work/tidal.starter.json and save your plan as /app/work/revision.json.
python3 -B "$ROOT/scripts/inventory_deck.py" --build
```

Inspection reads the actual files in `/input`, including supporting CSV, TSV and SQLite headers and sampled units.
Check `material_sources` in the inventory and starter for Markdown and text line numbers, JSON paths, and
work order details such as audience, duration, target slide count and template. The digest shows excerpts.
Read each cited observation in the original file. The excerpts can be shorter than the underlying record.
It also works with an empty input directory. Look in `/app/work/tidal_digest.md` for the inventory.
The work plan takes precedence over the inline `revision` object. After an edit, repeat `--build` in the same directories.
It regenerates the stages and checks the new delivery before replacing previously accepted files.
All scripts accept `--input DIR --work DIR --output DIR` or a common `--sandbox ROOT`.

## Choose the edits

`slide_inventory` lists the slide headings, parts and page numbers for each PPTX or POTX.
A single PPTX is selected automatically. With multiple candidates set `source` to the intended input filename.
Use `inventory.json` for shape IDs, group paths, table coordinates and workbook cells. A second inspection after a build
writes `tidal.inventory.json` separately to preserve the earlier audit.

For an existing deck, the smallest plan with one correction looks like this. Replace the example values with a unique span from the source.

```json
{"changes":[{"op":"replace","page":1,"shape_id":2,"before":"South Quay","after":"North Quay"}]}
```

Edit mode retains the original slide order by default. `file` and `source_deck` are accepted as source aliases.
An empty change list with the original order requires an explicit `"allow_no_op": true` for a reviewed copy.
The default product is `revised.pptx`. To compose a new briefing, use a separate `pages` list with content and notes.

### Tie a correction to the field log

For a field log containing `北站回收率 93.6%，新工艺产率 85%。` on line 2, the plan below updates the
reading and its speaker notes. Replace the sample IDs, original values and quotation with inspected evidence.

```json
{
  "changes": [
    {"op":"replace","page":2,"shape_id":4,"before":"92.1%","after":"93.6%"},
    {"op":"notes","page":2,"before":"92.1%","after":"93.6%"}
  ],
  "claims": [
    {"page":2,"metric":"回收率","subject":"北站","timepoint":"","value":93.6,"unit":"%",
     "comparator":"=","denominator":"","source_file":"观测.md","locator":"L2","quote":"北站回收率 93.6%"}
  ],
  "workorder_checks": [
    {"id":"DO-2","page":2,"target":"notes","expected":{"contains":"93.6%","absent":"92.1%"}}
  ]
}
```

Use `{"op":"notes","page":2,"set":"Review the ebb sample."}` only for an empty script.
Edit claims and work order checks use original pages unless `"page_basis":"final"` is supplied.
After updating a table or chart, review `stale_value_findings` for old readings in captions, titles and notes.

## What the build checks automatically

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
For a new briefing, supply `pages` with headings, lines, an optional table or chart, and notes.
Remove edit-specific source, order and changes keys when composing a new briefing.
Use `"template":"artifacts/estuary.potx"` or a relative PPTX path to keep the supplied canvas, masters,
theme and layouts. Example slides are discarded. Each page can select a zero-based `layout_index` and
provide `notes` or `speaker_notes`. Without a template the original 16:9 layout applies.
### 3. Project in presentation order
Compare the numbered `overview.png` contact sheet against each single-page preview.
Verify that reordered labels still describe the correct gauge, sampling window and unit.
LibreOffice defaults to 90 seconds per conversion. Set `SOFFICE_TIMEOUT` to override it. A wireframe confirms geometry. Use `required` to enforce real rendering.
### 4. Reopen the revised package
The audit checks every authorized replacement, dynamic field, style and untouched slide.
It follows each edited chart to its linked worksheet and verifies formulas and all cached points.
Review the WCAG 4.5:1 contrast checks. Flag inherited issues in existing slides and correct any new slides that fall below the threshold.
Inspect `bounds_check` for inherited overshoot. New or edited objects outside the canvas block delivery.
Optional `claims` bind each reading to a source clause and to the reopened slide. A conflicting metric,
station, unit, sampling basis or direction blocks approval. Missing support remains in `unverified_claims`
with `review_required` set to true. Inspect `revision_audit.json` and the work evidence map after a conflict.
A successful audit registers the verified candidate as v1. A failed edit restores the trusted source.
### 5. Publish and replay
The final check reopens the exported bytes and audits the resulting page and workbook records again.
Request `overview.png`, `page-2.png` or `revised.pdf` explicitly for visual evidence.
The portable Python replay captures the plan. The shell replay uses an installed skill directory.

## Deliver and verify

The bundle normally contains the editable PPTX, `content_map.json`, `evidence_map.json`, `change_log.md`, the report,
audit tables and replay scripts. Requested speaker notes are extracted from the delivered slide order.
The contract accepts flat filenames or types, nested descriptors with `type`, `required` and `value`, or JSON Schema
`required` and `properties`. It also accepts `required_fields`, `required_files` and `allowed_files`.
Use `editable_source`, `deck`, `pptx`, `revised_deck`, `adapted_deck`, `presentation`, `output_pptx`, `rebuilt_deck`
or `slide_deck` for the PPTX. Use `report` or `report_md`, `speaker_notes` or `notes`, and `export_artifact`,
`pdf` or `deck_pdf` for a real PDF. The publisher binds the current Stage 3 export automatically.
A filename such as `{"output_pptx":"briefing.pptx"}` publishes that exact name. An allowlist limits the final bundle.

For extra computed fields, append `--finalize-values /app/work/contract_values.json` to `--build`.
Supply a JSON object of independently verified values. To fill a missing field after the audit, run

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/audit_revision.py" --stage 5 --finalize-values /app/work/contract_values.json
```

A verified `/app/output/result.json` has `status` set to `completed` and `all_present` set to true.
Check `needs_agent_mapping` and `uncertainty` for unresolved requirements. Optional preview limits appear in `warnings`.
Read `content_map` when retained, `compliance_checks` and `exceptions`. Compare `file_integrity_passed` with
`factual_verification_status` independently. A completed delivery can contain readings awaiting evidence.
In automatic mode the editable PPTX remains available if LibreOffice times out or the PDF software is missing.
An explicitly required PDF or strict rendering still needs a real export.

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
