# Fit watershed results to a protected slide master

## 1. Task boundary

Mount hydrology figures, native measurement charts and editable station tables in a supplied PPTX template. Preserve master, layout and theme bytes while checking safe bounds, placeholder geometry, aspect and contrast.

A laboratory deck may contain a full-width header, a footer key and two small corner logos. Compute the safe body region from their actual coordinates. Treating a corner as a full-width band needlessly shortens every figure. Ignoring a full-width header can put the title over the laboratory identity. The layout analysis expands decorative bounds by a gutter, evaluates available horizontal spans and measures the remaining vertical intervals. The selected region uses English Metric Units (EMU), with 914400 EMU per inch.

Confirm the selected master and layout together. An explicit index is zero-based. With automatic selection the pipeline favors a blank layout and available area. Review the effective color inherited by the page. A gradient, pattern or picture background cannot support a reliable single contrast measurement. Obtain a solid-ground variant when a numeric guarantee is required. The source master, layout and theme are protected byte for byte, including relationship parts.

Inputs remain read-only. The case or a work plan records the scientific choices to check during conversion.

## 2. Staged pipeline and known limitations

| Gate | Entry point | Evidence produced or checked |
| --- | --- | --- |
| 1 | `map_frame.py` | Profile the locked template and usable rectangle |
| 2 | `lift_art.py` | Extract source figures and select contrasting colors |
| 3 | `mount_content.py` | Mount native content within safe bounds |
| 4 | `inspect_fit.py` | Inspect final geometry, template bytes and projections |

The inspection command writes `delta_digest.md` and `delta.starter.json` in work. A numbered gate binds the input snapshot, prior gate digest, stage payload and pinned work files. A new upstream result invalidates dependent gates. An empty page plan with a POTX or named template and a source PPTX migrates every page, including grouped text, pictures, editable tables, chart workbooks and notes.

A contract can request the minimum measured contrast, aspect error or protected master digests. The aspect field is a fraction. An error of 0.02 corresponds to two percent. If the contract expects a percentage, compute that value from the verified fraction under a distinct key and record the unit. A supplied value cannot change the measured geometry or background.

The transfer assumes a known solid background and a compatible template with fixed sizing in protected parts. The process can reproduce a visible axis-aligned crop and a quarter turn. Unresolved theme effects, mirrored source pictures and arbitrary rotation need a separately approved source figure.

Compare the package inventory and protected digests with the source. Visually inspect every numbered preview against the selected safe area, especially the boundary between the figure and a long caption. Geometry previews can identify misplaced objects. Only a rendered PDF provides the text layer used for clipping and overlap checks. Keep the inherited template identifier and discarded example text off the new cover. Confirm that the content corresponds to the intended season and station, a judgment beyond the geometry measurements.

Publication includes `fit.pptx`, `speaker_notes.md`, `evidence_map.json`, `reproduce.py`, a structured receipt, a report, details and exclusions. The final gate compares the script to embedded notes and verifies each native chart against its cached points and linked workbook cells. Automatic rendering uses marked wireframes on timeout (`SOFFICE_TIMEOUT`, default 90 seconds). Required physical projection still needs a successful export. A restrictive allowed-files contract filters the bundle after verification. An unverified mandatory field remains visible in `needs_agent_mapping`. An independently calculated contract value can be supplied with `--finalize-values`. It cannot replace existing measured evidence. Soft rendering limitations are retained in warnings.

## 3. Offline synthetic tests and fault injections

All 67 unit tests passed without failures, errors or skips, including template migration, native chart, replay, notes and timeout checks. The demonstration exited successfully. All six offline synthetic probes passed. These are local engineering checks and do not constitute an official hidden-case score.

The walkthrough generates a protected master, paired station results and a channel illustration in a temporary sandbox. The four-page demonstration reuses a title-and-content layout. It checks a seasonal comparison, a native table, a proportional channel illustration and signed gauge levels in an editable chart. The checks compare the input inventory before and after execution, validate all expected files and reopen the exported archive. No permanent presentation, chart workbook or rendered image is distributed with the package.

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

| Probe | Injected fault | Observed rejection |
| ---: | --- | --- |
| 1 | Added only whitespace to the protected master XML | Protected bytes differ from the source |
| 2 | Shifted content into the inherited header | Geometry crosses the master clearance |
| 3 | Stretched the source channel figure | Displayed ratio exceeds the figure tolerance |
| 4 | Changed the table header from ug/L to mg/L | Header no longer agrees with the plan |
| 5 | Placed a dark cell on a dark background | Measured cell contrast falls below the threshold |
| 6 | Added a blank placeholder to the cover | Placeholder cannot bind to a populated plan slot |

The six offline synthetic probes are included in the test count. A clean run prints `STAGE PROBES: 6/6 passed`.

Fault injections change the last workbook cell, a negative tick position and a note while updating the package hash. Independent checks detect each change.
