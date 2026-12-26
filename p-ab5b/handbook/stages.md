# Revising a tidal monitoring deck without losing provenance

## Specify changes in source coordinates

Run `--inspect` before choosing the edit source. In the linked JSON, `decks` lists all source presentations and `workbooks` includes standalone XLSX files and embedded parts under `deck!part`. The selected deck also exposes its `pages` directly. Follow nested `children` and `shape_path` entries to distinguish a group from its members. Use top-level shape IDs for revision operations. Chart records retain formula ranges and indexed points. Worksheet records use cell addresses and retain both the literal formula and any cached value without evaluating the workbook.

Begin with the inventory of the original presentation. Suppose its slides describe a dissolved metal, station readings, a COD chart, sampling conditions and an obsolete quality-control batch. An order of [4, 1, 3, 2] moves the field methods to the front and removes the obsolete batch. Page 1 in a replacement operation still refers to the original metal label. The object number comes from that original page. A numeric shape identifier may repeat on a different slide.

Use the least ambiguous text that spans the requested correction. In the synthetic deck “Dissol” and “ved Pb” are styled runs. Replacing “olved Pb” with “olved Cu” changes the requested span while leaving the first four letters and the station suffix intact. Updating one run at a time could miss the match or discard the second run's local formatting. A dynamic slide number interrupts the editable sequence. Verify jumps and hyperlinks as relationships, without retrieving external resources.

## Keep measurement semantics intact

A source table starts at row zero and column zero. At row 1, column 1, a requested change from the string “0.2” to 0 writes a genuine zero. Use strings for “0.0” or “007” when the printed representation is significant. A merged follower cell does not have an independent observation. Target the editable source cell after examining the merge. An update disables automatic resizing only in the modified text frame. The audit compares the style tree and dynamic field content of every surrounding object with the original.

The chart operation replaces a complete set of series in a chart-owned worksheet. Give the full category vector in measurement order. For each series, check the name, unit, length and signed readings. The audit resolves the workbook through the actual relationship, reads shared strings or inline strings and checks all category, header and data cells. The cache point count and indices must form the expected sequence. The source formula must address precisely the verified worksheet range. Text-formatted measurements and spreadsheet formulas cannot stand in for numeric observations.

A separate quality-control range or additional worksheet may serve another analysis. Preserve that material in the source and use a dedicated chart workbook when approving a replacement. Shared charts and reused embedded packages require a separately scoped change.

## Read the version history

The original deck is registered as v0. Only an independently verified candidate can become v1. A failed edit, projection or audit restores a trusted original when available. A new briefing has no original version and its failed candidate is quarantined. The rollback record identifies whether restoration succeeded. A restored candidate is distinct from a successful publication.

Reopen the final PPTX and compare its slide map to the audit. The last workbook check follows the delivered relationships, including changes near the tail of a second measurement series. Retained slide parts without text changes keep their exact bytes. Review the contact sheet for changes in sequence, missing legend keys and long identifiers. Real rendering checks visual text behavior. Wireframes cover object geometry only. The office conversion uses a separate profile and a 90-second deadline. Check the recorded contrast results against 4.5:1. Preserve inherited styles when editing the source and review any reported limitations before presenting.

## Compose a new report

Choose new mode for an original presentation with a nonempty pages list. Give each page a title, short lines and at most one native data object. Add speaker notes only where requested. Keep the case identifier out of audience-facing text. A new slide with no notes request gains no artificial notes content.
