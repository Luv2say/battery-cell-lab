# Operating notes for estuary-talk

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
| `/app/work` | estuary_digest.md, estuary.starter.json, talk.json, gate files and local previews |
| `/app/output` | Accepted artifacts and result.json |

Run the following from the mounted skill root. Append `--sandbox /path/to/root` for a local case.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/mine_pages.py" --inspect
```

| Gate | Entry point | Purpose |
| --- | --- | --- |
| 1 | `mine_pages.py` | Mine source pages and crop referenced figures |
| 2 | `measure_canvas.py` | Measure the canvas and master clearances |
| 3 | `stage_claims.py` | Compose editable slides and notes |
| 4 | `project_pages.py --stage 4` | Render or inspect wireframes |
| 5 | `project_pages.py --stage 5` | Audit citations, measurements and projections |

An inspection returns zero after producing the inventory. The normal intake also returns zero on a missing plan, with a failed gate identifying the input needed. Check the gate before invoking the next command. Later successful stages return zero. A failed check returns 2 with an actionable receipt. A valid intermediate receipt has status `partial` and a verified final receipt has status `completed`.

The default publication includes `speaker_notes.md`, `evidence_map.json` and `reproduce.py`. Compare the map with the page index and the notes in presentation order. The deck audit checks a WCAG contrast ratio of at least 4.5 to 1. Office conversion uses a 90-second timeout.

The final entry point accepts `--finalize-values /app/work/contract_values.json`. Review any `needs_agent_mapping` entries before publishing.

## Offline checks

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

For a clean replay, provide the original input tree and run `python3 -B /app/output/reproduce.py --sandbox /path/to/fresh-root`. The launcher verifies source hashes and restores the recorded plan.

The tests create all data, slide parts and previews at runtime. Real rendering uses a private office profile. Every run clears its own temporary files.

## Refreshing the talk plan

Run `python3 -B "$ROOT/scripts/mine_pages.py" --inspect` using the package root in `$ROOT`. Review `estuary.starter.json` and save the case-specific plan as `/app/work/talk.json`. Run the same entry with `--build` for a full pass, including final contract checks. A downstream stage also recomputes prerequisites after a plan edit. Without a plan change the source, gate and artifact checks still apply.

The individual directory flags `--input`, `--work` and `--output` override `--sandbox` independently. Use disjoint directories. The defaults are `/input`, `/app/work` and `/app/output`.
