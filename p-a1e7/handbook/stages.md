# Scientific checks for river-graphics

The unit of inclusion is an eligible measurement row. A cell groups one coordinate within one series. This separates, for example, a season with two valid COD readings from a season with one valid reading and a nondetect. An observation can fail several checks, so exclusion reasons can overlap even though every input line has a single inclusion decision. The chart preserves unequal time spacing.

Choose the horizontal structure before choosing a chart. Station codes denote categories even when all of their characters are digits.

## 1. Profile the observations

Choose a CSV, TSV or SQLite table. A database sheet uses `river.db::samples` with the actual table name. Review missing values, nonfinite numbers, quality failures and mismatched units in the exclusion ledger. An exact repeated row is flagged and retained. Resolve its sampling meaning with the data owner.

Review point — Detect likely clipping even after the bitmap digest is replaced.

## 2. Choose marks and uncertainty

Use `category` for unordered groups with `points` or zero-based `bar`. Use `time` for lines at actual timestamps. Use `continuous` for numeric scatter. Choose `distribution` to show points and boxes for cells of at least five. Choose `SD`, `SEM` or `95% CI`. Student t intervals assume appropriate independent observations. Verify `cells`, including each n, mean and error half-width. Singletons have no estimable dispersion.

Review point — Invalidate the dependent figure audit.

## 3. Draw the panel

Use the approved order, labels and units in `encoding.json`. Up to eight series have distinct visual encodings. Inspect native SVG lettering, PDF vectors and the 320 DPI PNG at the intended print dimensions. Check that the axis spacing preserves the observed coordinates and that dry-season zeros remain visible.

Review point — Compare the actual bar reference with the statistical plan.

## 4. Audit the render

Inspect `accessibility.json` for the sample account, label extents, grayscale appearance and border margins. Compare SVG marks, endpoints and error widths to the original cells after independently rereading the table. Review similar color pairs using hatch patterns and marker shapes. Record optional renderer limitations.

Review point — Detect geometry that disagrees with recomputed dispersion.

## 5. Publish figure and caption

Read `caption.md` independently. Confirm the unit, total N, cell sizes, error definition and excluded observations. Match `details.csv` and `exclusions.json` with the source lines, including exact repeats. Read `report.md` and verify that the delivery contains each figure format requested by the contract.

Review point — Reject indistinguishable series even with different colors.

## Example and interpretation

The offline walkthrough builds two stations and two seasons with eight valid COD measurements and one nondetect. It exercises an unresolved station count, supplies a computed value, publishes twice and verifies the independent replay.

The figure displays one response in a common unit. Interpret a 95% Student t interval only when independent sampling and the chosen model are justified. Repeated station visits can be correlated. A color confusion simulation is a screening aid. Readers may have different visual needs, and font substitution on another device can move SVG text. Inspect the final reproduction at its intended physical size.

The output record documents a particular set of input bytes. A different sampling protocol, observed unit or diagram source needs its own inventory and dependent checks.
