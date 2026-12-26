# Operating notes for tidal-revisions

## Local setup

Use Python 3.9 or newer with compatible builds of Pillow, python-pptx, lxml and PyMuPDF. Install LibreOffice with Impress for the real-render tests and any case that requires a rendered PDF. Expose the office command on PATH. Use fonts that cover the station names and scientific symbols in the case.

```sh
python3 -B -m pip install Pillow python-pptx lxml PyMuPDF
```

For an offline installation use a prepared wheel directory with pip's `--no-index --find-links` options. The pipeline itself works on local inputs.

## Case layout

| Directory | Contents |
| --- | --- |
| `/input` | Immutable case.json, task.md, environmental resources and supporting files |
| `/app/work` | tidal_digest.md, tidal.starter.json, inventory.json, revision.json, gate files and local previews |
| `/app/output` | Accepted artifacts and result.json |

Run the following from the mounted skill root. Append `--sandbox /path/to/root` for a local case.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/inventory_deck.py" --inspect
```

| Gate | Entry point | Purpose |
| --- | --- | --- |
| 1 | `inventory_deck.py` | Inventory slide order, objects and the original copy |
| 2 | `apply_changes.py` | Apply ordered changes or build a new deck |
| 3 | `tile_previews.py` | Project the candidate and assemble the contact sheet |
| 4 | `audit_revision.py --stage 4` | Check the original, candidate and workbook independently |
| 5 | `audit_revision.py --stage 5` | Publish the verified files and replay scripts |

Inspection returns zero after cataloguing slide objects, table cells, chart caches and workbook sheets. Inspecting after intake refreshes `tidal.inventory.json` without changing the pinned catalog. The normal intake also returns zero on a missing plan, with a failed gate identifying the input needed. Check the gate before invoking the next command. Later successful stages return zero. A failed check returns 2 with an actionable receipt. A valid intermediate receipt has status `partial` and a verified final receipt has status `completed`.

The final entry point accepts `--finalize-values /app/work/contract_values.json`. Review any `needs_agent_mapping` entries before publishing.

## Offline checks

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

The tests create all data, slide parts and previews at runtime. Real rendering uses a private office profile and a 90-second conversion timeout. Every run clears its own temporary files.

## Refreshing the revision plan

Run `python3 -B "$ROOT/scripts/inventory_deck.py" --inspect` using the package root in `$ROOT`. Review `tidal.starter.json` and save the case-specific plan as `/app/work/revision.json`. Run the same entry with `--build` for a full pass, including final contract checks. A downstream stage also recomputes prerequisites after a plan edit. Without a plan change the source, gate and artifact checks still apply.

The individual directory flags `--input`, `--work` and `--output` override `--sandbox` independently. Use disjoint directories. The defaults are `/input`, `/app/work` and `/app/output`.
