# Evidence from estuary papers to editable slides

## 1. Task boundary

Build a hydrology research talk from page-anchored papers, with cited figures, editable station charts, timed speaker notes and independent checks of units and attribution.

Read the methods and the figure captions before drafting the slide order. A change of −2 mg/L at an upstream station has a different interpretation from a concentration of −2 mg/L. The first can be the difference between two valid measurements. The second requires a check of the analytical method, blank correction and reporting limit. Keep that distinction in the claim and the speaker notes. Report the original analyte name, fraction and unit throughout.

For each slide record a page number and an exact supporting passage. A plain text document has one page unless it contains form feeds. In a PDF, page numbers refer to the physical file, including any title sheet. Read the page index before using printed folios. A complete record might refer to a methods statement about sampling frequency, a paired result at two gauges or a baseline from an earlier campaign. The role follows the evidence used on that slide. PDF matching retains raw text, expands ligatures and checks wrapped quotations against the original page. The final audit checks text contrast against a WCAG ratio of 4.5 to 1. Office conversion has a 30-second timeout.

Inputs remain read-only. The case or a work plan records the scientific choices to check during conversion.

## 2. Staged pipeline and known limitations

| Gate | Entry point | Evidence produced or checked |
| --- | --- | --- |
| 1 | `mine_pages.py` | Mine source pages and crop referenced figures |
| 2 | `measure_canvas.py` | Measure the canvas and master clearances |
| 3 | `stage_claims.py` | Compose editable slides and notes |
| 4 | `project_pages.py --stage 4` | Render or inspect wireframes |
| 5 | `project_pages.py --stage 5` | Audit citations, measurements and projections |

The inspection command writes `estuary_digest.md` and `estuary.starter.json` in work. A numbered gate binds the input snapshot, prior gate digest, stage payload and pinned work files. A new upstream result invalidates dependent gates. An incomplete plan has its own intake diagnostic, so a successful command exit alone cannot certify a scientific deliverable.

A request for a 140-second talk can be checked against the sum of page durations. For example, `pages.1.seconds` addresses the second slide because JSON arrays use zero-based indexing. The citation on that slide still uses a one-based source page. If a station label is absent from the passage, repair the evidence or the claim. Adding a numeric contract field cannot make an unsupported station assignment valid.

The package handles text-bearing sources. Scanned paper pages need verified transcription before their claims can be matched. An image crop on its own cannot establish sample identity. The reader must decide whether a baseline is comparable across seasons and whether the stated result warrants a causal interpretation.

Inspect scientific meaning after the structural audit. The software can confirm exact quotes and distinguish supported values and units. It cannot independently determine whether the study design supports a causal claim or whether the paper's station network represents the whole watershed. Keep these judgments explicit in the narrative.

Publication includes `seminar.pptx`, `speaker_notes.md`, `evidence_map.json`, a structured receipt, a Markdown report, a detail table, exclusions and a portable replay script `reproduce.py`. A restrictive allowed-files contract filters the bundle after verification. An unverified mandatory field remains visible in `needs_agent_mapping`. An independently calculated contract value can be supplied with `--finalize-values`. It cannot replace existing measured evidence. Soft rendering limitations are retained in warnings.

## 3. Offline synthetic tests and fault injections

The local run passed 73 of 73 unit tests with zero failures, errors or skips. The demonstration exited successfully. All six offline synthetic probes passed. These are local engineering checks and do not constitute an official hidden-case score.

The walkthrough generates a signed COD comparison and dissolved lead measurements in a temporary sandbox. On a four-slide run, the prescribed speaking time is 140 seconds. The separate PDF crop fixture adds a fifth slide and reaches 175 seconds. The checks compare the input inventory before and after execution, validate all expected files and reopen the exported archive. No permanent presentation, chart workbook or rendered image is distributed with the package.

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

| Probe | Injected fault | Observed rejection |
| ---: | --- | --- |
| 1 | Reversed the sign of the upstream COD change in the chart cache | Chart disagrees with the registered source vector |
| 2 | Edited the source worksheet behind a correct cache | Workbook value differs from the verified series |
| 3 | Relabeled the mass unit on the chart axis | Axis unit differs from the paper |
| 4 | Altered a dissolved lead measurement in the native table | Cell text differs from the source record |
| 5 | Added a new measurement to the speaker notes | Embedded notes diverge from the approved narrative |
| 6 | Replaced a station chart preview and registered the replacement digest | Independent wireframe reconstruction detects the page swap |

The six offline synthetic probes are included in the test count. A clean run prints `STAGE PROBES: 6/6 passed`.

Several tests update the digest of a changed file to exercise the independent content check.
