# Fit watershed results to a protected slide master

`delta-typeset` moves an existing PPTX or a paper-based storyboard into a supplied PPTX or POTX design. It preserves the master, layout, theme and relationship bytes. Every generated slide and notes page uses fixed text sizing.

## Local workflow

From this package directory, place a case with a `case_id`, a design and the research materials under `case/input`. Supply the source PPTX for a migration. The input tree stays read-only.

```sh
python3 -B scripts/map_frame.py --sandbox case --inspect
# Review case/app/work/delta.starter.json. Save the approved plan as case/app/work/fit.json.
python3 -B scripts/map_frame.py --sandbox case --build
```

The digest indexes station data, paper headings, figure and table captions and sample measurements. With a source deck and empty `pages`, the transfer keeps page order, editable exhibits, Excel workbooks, signed baselines and speaker notes. For a new briefing use manual pages with optional paper citations and up to two exhibits. See [the plan examples](SKILL.md).

The first gate selects native layouts per page. It reserves Section Header for short chapter breaks, routes measured results to content layouts and records Blank fallbacks. The audit compares title hierarchy, safe bounds, per-cell contrast and figure aspect. LibreOffice exports a PDF when available. PyMuPDF checks the text layer and local pixels. A repair must improve the affected pages and preserve every untouched page's pixel hash.

## Evidence and acceptance

Review `case/app/output/result.json`, `report.md` and `evidence_map.json`. The standard bundle also includes the editable deck, speaker notes, detail and exclusion ledgers and `reproduce.py`. Successful real exports include a PDF subject to the allowlist. `fit_audit.json` is always available in work after a successful audit and can be requested in output. Wireframes leave rendered metrics unmeasured.

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

Full acceptance requires local Impress and PyMuPDF. The walkthrough checks four slides and eight files. The ten fault probes include a rendered contrast trap and a two-page repair comparison. The [operating notes](NOTES.md), [stage details](handbook/stages.md) and [contract guide](handbook/contracts.md) describe requirements and limits. See the [submission record](SUBMISSION.md) and [MIT license](LICENSE.txt).
