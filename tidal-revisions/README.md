# Controlled revisions to a tidal monitoring deck

Revise an existing hydrology PPTX by source slide and shape, synchronize native charts and workbooks, preserve untouched content and audit the published deck. Also supports new briefings.

[SKILL.md](SKILL.md) contains the inspection and build commands and a sample plan. [NOTES.md](NOTES.md) lists the dependencies and return codes. Review the [stage rules](handbook/stages.md) and [contract guide](handbook/contracts.md) before preparing a new case.

## Offline verification

The walkthrough builds a corrected dissolved-metal label, COD series and reordered sampling slides inside an isolated temporary directory. It executes each numbered stage, checks the sources against their initial hashes and reopens the published presentation. The temporary directory is cleaned after the run.

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

The 108 offline tests include 26 new tidal monitoring checks and the six fault injections reused by the probe runner. The runner requires six distinct successes with zero skips before printing `STAGE PROBES: 6/6 passed`. Run just the 26 added checks with `python -B -m unittest discover -s tests -p "test_tidal_*.py" -v`. The full real-export checks require LibreOffice.

The demonstration retains four of five source slides, orders them as 4, 1, 3, 2 and checks the omitted source page. The final deck includes a concentration table and a chart with a negative change.

## Delivered evidence

Inspection indexes observation lines, JSON paths and work orders in `material_sources`. In edit mode use `"op":"notes"` for a speaker correction and check `stale_value_findings` for residual readings in the slide or summary. An unchanged copy requires `allow_no_op: true`. In new mode `template` accepts a relative PPTX or POTX path. Sample pages are removed, and the original canvas, masters and theme are retained.

Optional `claims` connect a station, metric, sampling window, reading, unit, comparison and denominator to a located source quotation. The audit reopens the candidate and final package. Conflicting readings block publication. Missing evidence sets `review_required`. The artifact roles `editable_source` and `export_artifact` bind the PPTX and real PDF. Read `compliance_checks`, `exceptions` and the individual `workorder_checks` before signing off.

The default delivery includes `revised.pptx`, `content_map.json`, `evidence_map.json`, `change_log.md` and `reproduce.sh` alongside the JSON receipt, Markdown report, detail table, exclusion record and portable replay script `reproduce.py`. A case can explicitly narrow the evidence with an allowed-files list.

The [submission record](SUBMISSION.md) describes the tested scope and limitations. This package is distributed under the [MIT license](LICENSE.txt).
