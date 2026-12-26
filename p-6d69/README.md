# Fit watershed results to a protected slide master

Mount hydrology figures, native measurement charts and editable station tables in a supplied PPTX template. Preserve master, layout and theme bytes while checking safe bounds, placeholder geometry, aspect and contrast.

To move an existing survey presentation, place its PPTX beside one POTX or a PPTX named with `template`, `master` or `theme`. Leave `pages` empty or omit the plan. The transfer keeps the full slide order and records per-page text, pictures, native tables, chart workbooks and speaker notes.

[SKILL.md](SKILL.md) contains the M2 stage commands and a copyable plan. [NOTES.md](NOTES.md) lists the dependencies and return codes. Review the [stage rules](handbook/stages.md) and [contract guide](handbook/contracts.md) before preparing a new case.

## Offline verification

The walkthrough builds a protected master, paired station results and a channel illustration inside an isolated temporary directory. It executes each numbered stage, checks the sources against their initial hashes and reopens the published presentation. The temporary directory is cleaned after the run.

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

The offline synthetic probes reuse six fault-injection tests from the suite. They also run during full test discovery. The probe runner checks for six distinct scenarios, a clean result and zero skipped cases before printing `STAGE PROBES: 6/6 passed`.

The four-page demonstration reuses a title-and-content layout. It checks a seasonal comparison, a native table, a proportional channel illustration and signed gauge levels in an editable chart.

## Delivered evidence

The default delivery includes `fit.pptx`, `speaker_notes.md`, `evidence_map.json` and `reproduce.py` alongside the JSON receipt, Markdown report, detail table and exclusion record. A case can explicitly narrow the evidence with an allowed-files list.

The [submission record](SUBMISSION.md) describes the tested scope and limitations. This package is distributed under the [MIT license](LICENSE.txt).
