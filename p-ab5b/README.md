# Controlled revisions to a tidal monitoring deck

Revise an existing hydrology PPTX by source slide and shape, synchronize native charts and workbooks, preserve untouched content and audit the published deck. Also supports new briefings.

[SKILL.md](SKILL.md) contains the M2 stage commands and a copyable plan. [NOTES.md](NOTES.md) lists the dependencies and return codes. Review the [stage rules](handbook/stages.md) and [contract guide](handbook/contracts.md) before preparing a new case.

## Offline verification

The walkthrough builds a corrected dissolved-metal label, COD series and reordered sampling slides inside an isolated temporary directory. It executes each numbered stage, checks the sources against their initial hashes and reopens the published presentation. The temporary directory is cleaned after the run.

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

The offline synthetic probes reuse six fault-injection tests from the suite. They are included in the 77 unit tests. The probe runner checks for six distinct scenarios, a clean result and zero skipped cases before printing `STAGE PROBES: 6/6 passed`.

The demonstration retains four of five source slides, orders them as 4, 1, 3, 2 and checks the omitted source page. The final deck includes a concentration table and a chart with a negative change.

## Delivered evidence

The default delivery includes `revised.pptx`, `content_map.json`, `evidence_map.json`, `change_log.md` and `reproduce.sh` alongside the JSON receipt, Markdown report, detail table, exclusion record and portable replay script `reproduce.py`. A case can explicitly narrow the evidence with an allowed-files list.

The [submission record](SUBMISSION.md) describes the tested scope and limitations. This package is distributed under the [MIT license](LICENSE.txt).
