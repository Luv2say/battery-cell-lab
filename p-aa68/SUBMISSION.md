# Controlled revisions to a tidal monitoring deck

## 1. Task boundary

Revise an existing hydrology PPTX by source slide and shape, synchronize native charts and workbooks, preserve untouched content and audit the published deck. Also supports new briefings.

Begin with the inventory of the original presentation. Suppose its slides describe a dissolved metal, station readings, a COD chart, sampling conditions and an obsolete quality-control batch. An order of [4, 1, 3, 2] moves the field methods to the front and removes the obsolete batch. Page 1 in a replacement operation still refers to the original metal label. The object number comes from that original page. A numeric shape identifier may repeat on a different slide.

Use the least ambiguous text that spans the requested correction. In the synthetic deck “Dissol” and “ved Pb” are styled runs. Replacing “olved Pb” with “olved Cu” changes the requested span while leaving the first four letters and the station suffix intact. Updating one run at a time could miss the match or discard the second run's local formatting. A dynamic slide number interrupts the editable sequence. Verify jumps and hyperlinks as relationships, without retrieving external resources.

Inputs remain read-only. The case or a work plan records the scientific choices to check during conversion.

## 2. Staged pipeline and known limitations

| Gate | Entry point | Evidence produced or checked |
| --- | --- | --- |
| 1 | `inventory_deck.py` | Inventory slide order, objects and the original copy |
| 2 | `apply_changes.py` | Apply ordered changes or build a new deck |
| 3 | `tile_previews.py` | Project the candidate and assemble the contact sheet |
| 4 | `audit_revision.py --stage 4` | Check the original, candidate and workbook independently |
| 5 | `audit_revision.py --stage 5` | Publish the verified files and replay scripts |

Inspection writes a digest, starter plan and JSON inventory in work. It lists grouped shapes, tables, chart caches, workbook references and all supplied or embedded worksheet cells. A numbered gate binds the input snapshot, prior gate digest, stage payload and pinned work files. A new upstream result invalidates dependent gates. An incomplete plan has its own intake diagnostic, so a successful command exit alone cannot certify a scientific deliverable.

When a downstream archive requests the sampling order, read the source-to-target map and preserve the original page numbers in `order`. A request for the number of removed slides can be computed from `removed`. Do not equate that count with changed shapes. An edited chart can change a chart part and worksheet without rewriting the slide XML. Inspect `modified` and `unchanged` independently.

The workflow supports flat native category charts with a dedicated worksheet. It protects unplotted data and does not merge custom slide shows or infer intended edits from the new page number. A shared workbook, unsupported chart family or retained link to a deleted slide needs an amendment to the plan.

Choose new mode for an original presentation with a nonempty pages list. Give each page a title, short lines and at most one native data object. Add speaker notes only where requested. Keep the case identifier out of audience-facing text. A new slide with no notes request gains no artificial notes content.

Publication includes `revised.pptx`, `content_map.json`, `evidence_map.json`, `change_log.md` and `reproduce.sh`, a structured receipt, a Markdown report, a detail table, exclusions and a portable replay script `reproduce.py`. A restrictive allowed-files contract filters the bundle after verification. An unverified mandatory field remains visible in `needs_agent_mapping`. An independently calculated contract value can be supplied with `--finalize-values`. It cannot replace existing measured evidence. The 30-second office conversion limit and 4.5:1 WCAG contrast checks have separate diagnostics. The map records source pages, requested edits, checked chart series and delivered worksheet hashes.

## 3. Offline synthetic tests and fault injections

The local run passed 76 of 76 unit tests with zero failures, errors or skips. The demonstration exited successfully. All six offline synthetic probes passed. These are local engineering checks and do not constitute an official hidden-case score.

The walkthrough generates a corrected dissolved-metal label, COD series and reordered sampling slides in a temporary sandbox. The demonstration retains four of five source slides, orders them as 4, 1, 3, 2 and checks the omitted source page. The final deck includes a concentration table and a chart with a negative change. The checks compare the input inventory before and after execution, validate all expected files and reopen the exported archive. No permanent presentation, chart workbook or rendered image is distributed with the package.

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

| Probe | Injected fault | Observed rejection |
| ---: | --- | --- |
| 1 | Changed a dynamic page field and recorded a fresh digest | Field structure differs from the source |
| 2 | Moved a station label without an approved edit | Unapproved station text changed |
| 3 | Altered the cached COD reading while leaving the worksheet intact | Cache differs from the requested measurement |
| 4 | Redirected the chart formula to another column | Formula does not address the verified range |
| 5 | Duplicated a point index in the chart cache | Point order is no longer complete |
| 6 | Changed a workbook observation behind a correct cache | Worksheet drift is detected independently |

The six offline synthetic probes are included in the test count. A clean run prints `STAGE PROBES: 6/6 passed`.

Several tests update the digest of a changed file to exercise the independent content check.
