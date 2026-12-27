# tidal-revisions — Academic presentation generation, adaptation, and controlled revision

Create, adapt, and surgically edit academic PowerPoint presentations (`.pptx`/`.potx`) with read-only PDF/figure/table extraction, template inheritance, chart-workbook synchronization, cross-domain quantitative claim tracing, LibreOffice visual projection, and contract-verified delivery.

See [SKILL.md](SKILL.md) for the two-command workflow and copy-paste plan patterns, [NOTES.md](NOTES.md) for local dependencies and exit codes, [handbook/stages.md](handbook/stages.md) for stage schemas, and [handbook/contracts.md](handbook/contracts.md) for contract binding and recovery.

## Offline verification

All verification runs inside isolated temporary directories without mutating source files or leaving cached artifacts:

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

- **113 unit and integration tests** (`python -B -m unittest discover -s tests -v`): covers OPC/XML byte-locks, chart-workbook synchronization, 4:3/16:9/dark/low-contrast `.pptx`/`.potx` template inheritance with preserved footers, PDF/PNG/JPEG/embedded-media extraction and aspect-ratio verification, deep surgical edits (`replace`, `set_text`, `cell`, `chart`, `chart_title`, `image`, `notes replace_all`, grouped shapes, `append_pages`), cross-domain English/Chinese/dimensionless quantitative claims, `slide_plan.json` + `time_budget`, public contract delivery, and package hygiene. Run the targeted suites alone with `python -B -m unittest discover -s tests -p "test_tidal_*.py" -v`.
- **6 adversarial stage probes** (`python -B qa/stage_probes.py`): prints `STAGE PROBES: 6/6 passed` with zero skips.
- **Offline walkthrough** (`python -B walkthrough/verify_demo.py`): builds and audits an end-to-end 4-slide revision bundle offline.

## Key capabilities

- **Read-only intake (`inventory_deck.py --inspect`)**: indexes `.md`/`.txt`/`.json` work orders, `.pdf` papers (`P1..PN` & TOC), `.png`/`.jpg` figures (dimensions & aspect ratio), `.pptx`/`.potx` slides/groups/tables/charts/layouts (all masters)/embedded media (`deck.pptx!ppt/media/*`), and `.xlsx`/`.csv`/`.tsv`/`.sqlite` datasets.
- **Presentation composition & template adaptation (`apply_changes.py`)**: supports `subtitle`, `lines` (`**Bold lead-in:**` runs), `metrics` KPI cards, `columns` 2-panel comparisons, `takeaway` banners, `source_note`, editable native `chart` (`column`/`bar`/`line`) and `table`, aspect-preserved `image` insertion (including lossless carryover from `starting-deck.pptx!ppt/media/...`), and automatic font fitting + dark/light contrast adaptation on supplied templates.
- **Surgical revision & append (`mode: "edit"`)**: preserves untouched slides and notes byte-for-byte while supporting `replace`, `set_text`, `cell`, `chart`, `chart_title`, `image`, `notes` (`before`/`after`, `set`, `replace_all`), grouped child shapes, `order`, and `append_pages`.
- **Dual visual + factual audit (`tile_previews.py`, `audit_revision.py`)**: real LibreOffice PDF export + `overview.png`, text-frame ink checks, WCAG 4.5:1 contrast auditing (non-blocking on inherited template/source styles), figure aspect-ratio checks (`< 2.5%`), cross-domain claim verification (including `.pdf` `P1..PN` & dimensionless metrics), `stale_value_findings`, `workorder_checks`, `slide_plan.json`, and `time_budget`.

See [SUBMISSION.md](SUBMISSION.md) for the offline verification record and boundaries. Licensed under [MIT](LICENSE.txt).
