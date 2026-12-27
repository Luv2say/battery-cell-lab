# Revising a tidal monitoring deck without losing provenance

## Specify changes in source coordinates

Run `--inspect` before choosing the edit source. In the linked JSON, `decks` lists all source presentations and `workbooks` includes standalone XLSX files and embedded parts under `deck!part`. The selected deck also exposes its `pages` directly. Follow nested `children` and `shape_path` entries to distinguish a group from its members. Use top-level shape IDs for revision operations. Chart records retain formula ranges and indexed points. Worksheet records use cell addresses and retain both the literal formula and any cached value without evaluating the workbook.

Begin with the inventory of the original presentation. Suppose its slides describe a dissolved metal, station readings, a COD chart, sampling conditions and an obsolete quality-control batch. An order of [4, 1, 3, 2] moves the field methods to the front and removes the obsolete batch. Page 1 in a replacement operation still refers to the original metal label. The object number comes from that original page. A numeric shape identifier may repeat on a different slide.

Use the least ambiguous text that spans the requested correction. In the synthetic deck “Dissol” and “ved Pb” are styled runs. Replacing “olved Pb” with “olved Cu” changes the requested span while leaving the first four letters and the station suffix intact. Updating one run at a time could miss the match or discard the second run's local formatting. A dynamic slide number interrupts the editable sequence. Verify jumps and hyperlinks as relationships, without retrieving external resources.

## Keep measurement semantics intact

A source table starts at row zero and column zero. At row 1, column 1, a requested change from the string “0.2” to 0 writes a genuine zero. Use strings for “0.0” or “007” when the printed representation is significant. A merged follower cell does not have an independent observation. Target the editable source cell after examining the merge. An update disables automatic resizing only in the modified text frame. The audit compares the style tree and dynamic field content of every surrounding object with the original.

The `material_sources` index covers Markdown, plain text and JSON, including `material.json` and `artifacts/slide-workorder.json`. Match the requested mode, page count, audience, duration, template and constraints to the work order before drafting the plan. Only the original input can substantiate a quotation. A digest excerpt is limited to 200 characters per segment.

An edit with no operations and the original order stops at intake unless `"allow_no_op":true` records permission for a reviewed copy. Reordering or dropping slides counts as a change. For a speaker correction, use the original page and one exact span across adjacent runs.

```json
{"op":"notes","page":3,"before":"6.1 mg/L","after":"6.4 mg/L"}
```

For an empty script, use `{"op":"notes","page":3,"set":"Confirm the ebb-tide sample."}`. Use one set operation per empty page. The audit checks the notes relationship back to the slide, compares the authorized text and locks other retained notes XML byte for byte. After a numeric body, cell or chart change, check `stale_value_findings` in captions, titles, other text boxes and speaker notes on the slide or a recognized summary page. Findings include the final page, location and actual text. Equal numbers can represent independent observations.

The chart operation replaces a complete set of series in a chart-owned worksheet. Give the full category vector in measurement order. For each series, check the name, unit, length and signed readings. The audit resolves the workbook through the actual relationship, reads shared strings or inline strings and checks all category, header and data cells. The cache point count and indices must form the expected sequence. The source formula must address precisely the verified worksheet range. Text-formatted measurements and spreadsheet formulas cannot stand in for numeric observations.

A separate quality-control range or additional worksheet may serve another analysis. Preserve that material in the source and use a dedicated chart workbook when approving a replacement. Shared charts and reused embedded packages require a separately scoped change.

## Check a quantitative claim

In `claims` specify `page`, `metric`, `subject`, `timepoint`, `value`, `unit`, `comparator`, `denominator`, `source_file`, `locator` and `quote`. Leave optional sampling time, comparison and denominator empty when inapplicable. Preserve the exact source spelling inside the quote. Include the entire bound observation when possible. The example in [SKILL.md](../SKILL.md) uses a station recovery rate. If its line also gives a yield of 85%, that yield cannot support a recovery claim of 85%.

Use a one-based line such as `L2`, a range such as `L2-L3`, a section heading, a JSON string path such as `$.observations[0].text`, or a CSV/TSV cell such as `R2C3` counted from one including the header. Write the source path relative to `/input`. Edited slides use the original number by default. Set `"page_basis":"final"` to address the delivered order. Newly composed slides always use final positions.

For a structured JSON record, cite the observation object or its numeric field, such as `$.observations[1].value`. Include the complete number in a literal excerpt from that record. The surrounding keys `subject`, `metric`, `unit`, `timepoint`, `comparator` and `denominator` define its meaning.

Both audit passes read real text, table cells, chart caches and linked workbook values, and speaker notes. Check the station or group, sampling window, denominator, comparison direction and unit within the observation. A percentage and a change in percentage points have different units. An inconsistent tuple or absent slide reading blocks approval. A missing or unmatched citation enters `unverified_claims` for review. Complex prose can require a shorter, more precisely located quotation.

## Read the version history

The original deck is registered as v0. Only an independently verified candidate can become v1. A failed edit, projection or audit restores a trusted original when available. A new briefing has no original version and its failed candidate is quarantined. The rollback record identifies whether restoration succeeded. A restored candidate is distinct from a successful publication.

Reopen the final PPTX and compare its slide map to the audit. The last workbook check follows the delivered relationships, including changes near the tail of a second measurement series. Retained slide parts without text changes keep their exact bytes. Review the contact sheet for changes in sequence, missing legend keys and long identifiers. Real rendering checks visual text behavior. Wireframes cover object geometry only. The office conversion uses a separate profile and a 90-second deadline. Check the recorded contrast results against 4.5:1. Preserve inherited styles when editing the source and review any reported limitations before presenting.

## Compose a new report

Choose new mode for an original presentation with a nonempty pages list. Give each page a title, short lines and at most one native data object. Add speaker notes only where requested. Keep the case identifier out of audience-facing text. A new slide with no notes request gains no artificial notes content.

```json
{
  "mode":"new", "template":"artifacts/estuary.potx",
  "pages":[
    {"title":"Quay stations","lines":["Ebb-tide observations"],"speaker_notes":"Introduce the two gauges."},
    {"title":"Salinity","layout_index":1,"table":{"head":["Station","PSU"],"body":[["Q7","23.0"]]}}
  ]
}
```

Omit `template` for the original 16:9 composition. A supplied PPTX or POTX retains its master, theme, fonts and actual dimensions. The builder removes sample slides and their private media, then chooses a title or content layout or falls back to a blank one. An explicit `layout_index` counts from zero on the first master. The exported main part uses the PPTX presentation type. Both audits check content, notes, template inheritance and `bounds_check`. New and edited objects must fit the canvas. Inherited overshoot appears in the findings.

Use `editable_source` and `export_artifact` to request the deck and PDF. Read `compliance_checks` and `exceptions` alongside the [contract guide](contracts.md).
