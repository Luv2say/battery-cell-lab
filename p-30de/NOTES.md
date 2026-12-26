# Operating notes for delta-typeset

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
| `/app/work` | delta_digest.md, delta.starter.json, fit.json, gate files and local previews |
| `/app/output` | Accepted artifacts and result.json |

Run the following from the mounted skill root. Append `--sandbox /path/to/root` for a local case.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/map_frame.py" --inspect
```

| Gate | Entry point | Purpose |
| --- | --- | --- |
| 1 | `map_frame.py` | Profile the locked template and usable rectangle |
| 2 | `lift_art.py` | Extract source figures and select contrasting colors |
| 3 | `mount_content.py` | Mount native content within safe bounds |
| 4 | `inspect_fit.py` | Inspect final geometry, template bytes and projections |

An inspection returns zero after producing the inventory. The normal intake also returns zero on a missing plan, with a failed gate identifying the input needed. Check the gate before invoking the next command. Later successful stages return zero. A failed check returns 2 with an actionable receipt. A valid intermediate receipt has status `partial` and a verified final receipt has status `completed`.

The default bundle includes a checked slide script in `speaker_notes.md`, page and source links in `evidence_map.json`, and `reproduce.py` for an isolated replay against identical inputs. Native measurement charts retain their Excel data. The final entry point accepts `--finalize-values /app/work/contract_values.json`. Review any `needs_agent_mapping` entries before publishing.

## Offline checks

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

The tests create all data, slide parts and previews at runtime. Real rendering uses a private office profile. Office export uses `SOFFICE_TIMEOUT` in seconds, default 90. Automatic preview falls back to an explicitly labeled wireframe on timeout. Every run clears its own temporary files.

## Refreshing the fit plan

Run `python3 -B "$ROOT/scripts/map_frame.py" --inspect` using the package root in `$ROOT`. Review `delta.starter.json` and save the case-specific plan as `/app/work/fit.json`. Run the same entry with `--build` for a full pass, including final contract checks. A downstream stage also recomputes prerequisites after a plan edit. Without a plan change the source, gate and artifact checks still apply.

The individual directory flags `--input`, `--work` and `--output` override `--sandbox` independently. Use disjoint directories. The defaults are `/input`, `/app/work` and `/app/output`.
