# Evidence from estuary papers to editable slides

Build a hydrology research talk from page-anchored papers, with cited figures, editable station charts, timed speaker notes and independent checks of units and attribution.

[SKILL.md](SKILL.md) contains the M2 stage commands and a copyable plan. [NOTES.md](NOTES.md) lists the dependencies and return codes. Review the [stage rules](handbook/stages.md) and [contract guide](handbook/contracts.md) before preparing a new case.

## Offline verification

The walkthrough builds a signed COD comparison and dissolved lead measurements inside an isolated temporary directory. It executes each numbered stage, checks the sources against their initial hashes and reopens the published presentation. The temporary directory is cleaned after the run.

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

The offline synthetic probes reuse six fault-injection tests from the suite. They are included in the 74 unit tests. The probe runner checks for six distinct scenarios, a clean result and zero skipped cases before printing `STAGE PROBES: 6/6 passed`.

On a four-slide run, the prescribed speaking time is 140 seconds. The separate PDF crop fixture adds a fifth slide and reaches 175 seconds.

## Delivered evidence

The default delivery includes `seminar.pptx`, `speaker_notes.md` and `evidence_map.json` alongside the JSON receipt, Markdown report, detail table, exclusion record and portable replay script `reproduce.py`. A case can explicitly narrow the evidence with an allowed-files list.

The [submission record](SUBMISSION.md) describes the tested scope and limitations. This package is distributed under the [MIT license](LICENSE.txt).
