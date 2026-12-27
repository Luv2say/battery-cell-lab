# Operating notes for tidal-revisions

## Local setup

Use Python 3.9 or newer with Pillow, python-pptx, lxml, and PyMuPDF (`pymupdf`). Install LibreOffice with Impress (`soffice`) on `PATH` for real PDF rendering, visual contact sheets, and PDF-required contracts.

```sh
python3 -B -m pip install Pillow python-pptx lxml PyMuPDF
```

For offline environments, install from a local wheel cache via `--no-index --find-links`. All pipeline operations run 100% locally with zero network access.

## Case layout

| Directory | Contents |
| --- | --- |
| `/input` | Read-only `case.json`, `task.md`, papers (`.pdf`/`.md`/`.txt`), figures (`.png`/`.jpg`), templates/decks (`.pptx`/`.potx`), and data tables (`.xlsx`/`.csv`/`.tsv`/`.sqlite`) |
| `/app/work` | `tidal_digest.md`, `tidal.starter.json`, `inventory.json`, `revision.json`, `slide_plan.json`, gate files, `v0.pptx`, `v1.pptx`, and page previews |
| `/app/output` | Accepted deliverables and `/app/output/result.json` |

## Commands and exit codes

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/inventory_deck.py" --inspect
python3 -B "$ROOT/scripts/inventory_deck.py" --build
```

| Gate | Script | Purpose |
| --- | --- | --- |
| 1 | `inventory_deck.py` | Inventory all inputs (decks, layouts, embedded media, PDFs, images, workbooks, work orders) and lock `v0.pptx` |
| 2 | `apply_changes.py` | Apply authorized surgical edits / appended slides, or compose a new/template-adapted deck |
| 3 | `tile_previews.py` | Export PDF via LibreOffice (or wireframe fallback), inspect ink bounds, and assemble `overview.png` |
| 4 | `audit_revision.py --stage 4` | Reopen candidate PPTX and verify OPC, XML locks, chart workbooks, aspect ratios, contrast, claims, work orders, and `slide_plan.json` |
| 5 | `audit_revision.py --stage 5` | Re-verify published bytes, bind contract roles/allowlist, write replay scripts, and finalize `result.json` |

- Exit `0`: `--inspect` completed, or stage/build passed (`status: "completed"` at Stage 5).
- Exit `2`: validation, contract, or evidence failure; inspect `result.json` (`uncertainty`, `needs_agent_mapping`, `rollback`) and `/app/work/revision_audit.json`.

## Pre-release review checklist

1. Confirm `material_sources`, `pdf_sources`, `image_sources`, `deck_layouts`, and `deck_media` in `inventory.json` against the actual source files.
2. In `edit` mode, verify untouched slides remain byte-identical, `stale_value_findings` is empty, and `workorder_checks` all pass.
3. In `new` / template mode, verify `overview.png` and `page-N.png` for legibility, clean spacing, preserved template footers, and `< 2.5%` figure aspect error.
4. Check `factual_verification_status`, `unverified_claims`, `time_budget`, `compliance_checks`, and `exceptions` in `/app/output/result.json`.

## Offline verification commands

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

Budget guidance: 64 model calls / 900 seconds per case. Prefer `--inspect` followed by a single `--build`, then 1–2 focused visual/factual revision passes if needed.
