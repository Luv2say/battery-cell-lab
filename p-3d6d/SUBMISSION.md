# Plot river observations and verify the rendered evidence

## 1. Scientific scope

Use one sampling question and one response per panel. Keep source row numbers through grouping so the caption, plotted points and excluded records can be reconciled.

The unit of inclusion is an eligible measurement row. A cell groups one coordinate within one series. This separates, for example, a season with two valid COD readings from a season with one valid reading and a nondetect. An observation can fail several checks, so exclusion reasons can overlap even though every input line has a single inclusion decision. The chart preserves unequal time spacing.

Choose the horizontal structure before choosing a chart. Station codes denote categories even when all of their characters are digits. Use the fields site, season, COD and unit with optional qc_flag. Supply numeric COD measurements and one declared concentration unit.

The case identifier follows the source through every stage. Review the units and sampling context for each new survey.

## 2. Staged pipeline and known limits

**1. Profile the observations.** Choose a CSV, TSV or SQLite table. A database sheet uses `river.db::samples` with the actual table name. Review missing values, nonfinite numbers, quality failures and mismatched units in the exclusion ledger. An exact repeated row is flagged and retained. Resolve its sampling meaning with the data owner.

**2. Choose marks and uncertainty.** Use `category` for unordered groups with `points` or zero-based `bar`. Use `time` for lines at actual timestamps. Use `continuous` for numeric scatter. Choose `distribution` to show points and boxes for cells of at least five. Choose `SD`, `SEM` or `95% CI`. Student t intervals assume appropriate independent observations. Verify `cells`, including each n, mean and error half-width. Singletons have no estimable dispersion.

**3. Draw the panel.** Use the approved order, labels and units in `encoding.json`. Up to eight series have distinct visual encodings. Inspect native SVG lettering, PDF vectors and the 320 DPI PNG at the intended print dimensions. Check that the axis spacing preserves the observed coordinates and that dry-season zeros remain visible.

**4. Audit the render.** Inspect `accessibility.json` for the sample account, label extents, grayscale appearance and border margins. Compare SVG marks, endpoints and error widths to the original cells after independently rereading the table. Review similar color pairs using hatch patterns and marker shapes. Record optional renderer limitations.

**5. Publish figure and caption.** Read `caption.md` independently. Confirm the unit, total N, cell sizes, error definition and excluded observations. Match `details.csv` and `exclusions.json` with the source lines, including exact repeats. Read `report.md` and verify that the delivery contains each figure format requested by the contract.

The figure displays one response in a common unit. Interpret a 95% Student t interval only when independent sampling and the chosen model are justified. Repeated station visits can be correlated. A color confusion simulation is a screening aid. Readers may have different visual needs, and font substitution on another device can move SVG text. Inspect the final reproduction at its intended physical size.

Each stage reopens its predecessors and checks their source hashes, parent relationship and registered work files. The output contract is evaluated against current artifacts and computed results. An unresolved field appears in needs_agent_mapping. The final command accepts a JSON object through --finalize-values for independently computed values. Pipeline status and evidence identities remain protected. An advisory belongs in warnings and keeps a verified result usable.

The default delivery contains figure.svg, figure.pdf, figure.png, caption.md, encoding.json, accessibility.json, report.md, details.csv and exclusions.json, reproduce.py and result.json. Only a declared allowed_files list narrows that set. The replay script carries stage code and approved plan material. It checks the original source inventory before execution. This makes source data and compatible local dependencies necessary for replay.

## 3. Offline synthetic tests and injected faults

The offline walkthrough builds two stations and two seasons with eight valid COD measurements and one nondetect. It exercises an unresolved station count, supplies a computed value, publishes twice and verifies the independent replay.

The local run passed 47 unit tests with no skipped cases. The six offline synthetic probes in qa/stage_probes.py ran successfully and printed `STAGE PROBES: 6/6 passed`. These checks are drawn from the regression suite and are counted once. This is local verification, not an official hidden-case score.

| Injected fault | Observed protection | Result |
| --- | --- | --- |
| Ink at the bitmap edge | Detect likely clipping even after the bitmap digest is replaced. | Pass |
| Changed source | Invalidate the dependent figure audit. | Pass |
| Shifted zero baseline | Compare the actual bar reference with the statistical plan. | Pass |
| Wrong error endpoints | Detect geometry that disagrees with recomputed dispersion. | Pass |
| Duplicate hatching | Reject indistinguishable series even with different colors. | Pass |
| Empty eligible set | Keep an excluded-only input from becoming a zero-valued chart. | Pass |

The scripts generate their fixtures in disposable directories. A passing probe confirms that its injected fault produced the expected response.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/qa/stage_probes.py"
python3 -B "$ROOT/walkthrough/verify_demo.py"
python3 -B -m unittest discover -s "$ROOT/tests" -v
```
