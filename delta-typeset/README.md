# Fit research results to a protected slide master

`delta-typeset` moves an existing PPTX or a paper-based storyboard into a supplied PPTX or POTX design. It preserves the master, layout, theme and relationship bytes. Every generated slide and notes page uses fixed text sizing.

## Local workflow

Place the design and research materials under `/input`. Supply a distinct source PPTX for migration. `case.json` is optional. If no `case_id`, `id` or `task_id` is available, the receipt uses an identifier derived from the input snapshot. The input tree stays read-only.

Run this block from `/app` in the container or from the package root. For a local `case/input` folder, append `--sandbox case` to both commands. For a paper or ambiguous file roles, pause after inspection and save the reviewed `delta.starter.json` as `fit.json` in the work directory.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=/skills/delta-typeset
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/map_frame.py" --inspect
python3 -B "$ROOT/scripts/map_frame.py" --build
```

The digest indexes station data, paper headings, figure and table captions and sample measurements. With a source deck and empty `pages`, the transfer keeps page order, editable exhibits, Excel workbooks, signed baselines and speaker notes. For a new briefing use manual pages with optional paper citations and up to two exhibits. See [the plan examples](SKILL.md).

The first gate selects native layouts per page. It reserves Section Header for short chapter breaks, routes measured results to content layouts and records Blank fallbacks. The audit compares title hierarchy, safe bounds, per-cell contrast and figure aspect. LibreOffice exports a PDF when available. PyMuPDF checks the text layer and local pixels. A repair must improve the affected pages and preserve every untouched page's pixel hash.

A gradient, picture or pattern uses a representative background color. Check its local PDF readings and any solid backing added in repair. Review inherited headers, footers and watermarks in `render_checks[i].inherited_render_warnings`. Defects touching editable objects still block release until repaired.

## Evidence and acceptance

Review `/app/output/result.json`, `report.md` and `evidence_map.json` under the chosen sandbox. The standard bundle also includes the editable deck, speaker notes, detail and exclusion ledgers and `reproduce.py`. Successful real exports include a PDF subject to the allowlist. `fit_audit.json` is always available in work after a successful audit and can be requested in output. Wireframes leave rendered metrics unmeasured. Run the offline checks from the package root.

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
```

Full acceptance requires local Impress and PyMuPDF. The walkthrough checks four slides and eight files. The ten fault probes include a rendered contrast trap and a two-page repair comparison. The [operating notes](NOTES.md), [stage details](handbook/stages.md) and [contract guide](handbook/contracts.md) describe requirements and limits. See the [submission record](SUBMISSION.md) and [MIT license](LICENSE.txt).
