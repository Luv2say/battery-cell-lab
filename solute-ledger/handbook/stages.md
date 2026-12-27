# Scientific checks for solute-ledger

## 1. Register sources and sampling grain

Set `keys` to the complete observation grain. Include batch, replicate or depth where they distinguish real observations. `long` names the analyte, reading and optional unit columns. Without it, each measure identifies a `column` and optionally a `unit_column` or fixed `from`.

Use `--inspect` for encoding, delimiter or sheet information, row counts, ordered headers, masked sample shapes and candidate markers. Choose CSV or TSV, a SQLite physical `table`, or an XLSX `sheet`. A lone table or worksheet can be selected automatically. XLSX reads shared and inline strings and stored scalar text. It rejects formulas, unsafe ZIP paths and links, external workbook relationships and DTDs in parsed XML. See [input limits](../NOTES.md).

## 2. Verify text repairs

Keep leading zeros in text identifiers. Each `repairs.jsonl` event links before and after text by source, data row and field. Header row zero precedes data row one. The log covers BOM removal, reversible decoding, invisible characters, fullwidth digits, decimal points, signs, comparison marks, commas, ideographic spaces and trimming. Ambiguous dates stay unchanged.

A contradictory BOM, ragged or empty row, duplicate or empty repaired header, null byte or replacement character blocks processing. Stage 4 reopens the original table and checks the repair chain and cell lineage.

## 3. Convert and classify

Use `to` for the target unit. Source units come from the cell, unit column or `from`. An embedded unit must agree with each available declaration. A disagreement isolates the value and records the source, row, field, original text and both units in `warnings` and the report.

| Family | Supported units and rules |
| --- | --- |
| Mass and volume | ng, ug, mg, g, kg and uL, mL, L, m³. Cubic length prefixes convert to litres. |
| Mass fraction | ng/kg, ug/kg, mg/kg, g/kg, ug/g, mg/g, ppm, ppb, %, ‰. Here ppm means mg/kg and ppb means ug/kg. Conversion to mg/L is blocked. |
| Concentration | g/L and mol/L with milli, micro and nano prefixes. M, mM, uM and nM are molar aliases. Crossing mass and amount concentration requires positive `mass` in g/mol. |
| Time, length and powers | ms, s, min, h, d and nm, um, mm, cm, m, km. Preserve area, volume, reciprocal powers and mass per area or volume. |
| Pressure, energy and power | Pa, hPa, kPa, MPa, bar, mbar and mJ, J, kJ, MJ and uW, mW, W, kW, MW. Case matters. |
| Temperature | °C, K and °F. Affine offsets apply to centers, endpoints and limits. A spread receives only the absolute scale. |
| Dimensionless | Set `dimensionless: true` for a named index. An omitted target defaults to `from` when supplied, otherwise `1`. Recognized labels include pH, count, ratio, 1, unitless and dimensionless. |

Both micro symbols µ and μ normalize to u. The parser accepts `[20, 30] °C`, `20 °C – 30 °C`, `25 °C ± 2 °C` and scientific notation. For a nonstandard unit use a per-measure map such as `"conversions":{"mFlux":"0.001","probe":{"factor":"2","offset":"-10"}}`. It maps the source to the declared target using `x × factor + offset`. A nonzero decreasing map reverses interval ends and comparison direction. Built-in transformations take precedence.

Compare `floor` and `ceiling` in target units before rounding. Dictionary `lod`, `loq` and `uloq` are source-unit limits. Blank, sentinel, ND, censored and invalid cells never receive imputed points. Zero is protected by default. Retain out-of-range values for review. See `raw_zero` for the source scale and `qualifier` for the target state.

## 4. Compare exact records and verify allocation

Stage 3 uses exact decimal operations and stores nonterminating results as reduced fractions only when explicitly allowed. Stage 4 independently reconstructs fractions, QC, display and merge eligibility. A measured signature includes exact center or both endpoints, uncertainty, unit, state and context. A limit uses qualifier, operator, exact target bound, target unit and context. Thus `<500 ug/L` agrees with `<0.50 mg/L` and differs from `<0.80 mg/L`. Left and right censoring remain distinct.

- Ledger mode groups by keys and analyte. `equivalent` merges equal usable measurements. Unresolved groups go to `conflicts.csv`. Equivalent limits remain outside the point table. `keep_all` retains usable conflicts. `most_complete` and `authority` require an unambiguous best group. For authority, declare `authority_column` and ordered `priority`. A `superseded` selection remains in the conflict evidence and never counts as an equivalent copy.
- With `layout: wide_table` or `preserve_wide_table: true`, compare the whole source row. A single differing measure or context field retains every member with `dedup_flag=conflict`. A missing key or an explicit row rejection excludes that row. A missing, censored or invalid cell stays blank. An outlier stays numeric and flagged. Stage 4 verifies each destination and the disjoint equation `source_rows = cleaned_rows + merged_rows + isolated_rows`.

Apply one display rule after classification, either `decimals` (0–2000) or `significant_digits` (1–2000), using half-up rounding. A repeating decimal requires both a rule and `allow_rounded_nonterminating: true`. Otherwise it is isolated. The [contract guide](contracts.md) defines the exact columns and audit flags.

## 5. Publish and interpret

Read `metric_summary` against the ledger and `processing.md`. Rate denominators cover all incoming observations of each analyte. Treat limits as boundaries and intervals as ranges. Resolve repeated keys before time-series plots. A summary row preserves its published grain and cannot recover individual observations.

Local offline verification passed all 88 tests (62 existing and 26 new), all 6 named fault probes and the five-gate demo with independent replay. The probes are part of the test suite.
