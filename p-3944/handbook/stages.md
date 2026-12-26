# Scientific checks for solute-ledger

A laboratory result can be a measurement, a nondetect, a censored boundary, a missing entry or a value that cannot be parsed. These states remain separate through unit conversion. The workflow treats the submitted dictionary as a scientific decision and keeps the source cell available for review. A QC rejection is a disposition attached to a reading, so a measured zero stays identifiable even if the record is isolated.

Declare the sampling grain before choosing a deduplication policy. Distinguish repeat visits, field replicates and repeated copies of one result.

## 1. Register the sampling grain

Select each file in `feeds`. For a database, name its physical table in a source and table object. For wide records, omit `long` and give each measure a column and a `unit_column` or a fixed `from` unit. Set `summary` for published aggregate tables. Counts there describe processing, never individual participants.

Review point — Keep the affected measurements outside the eligible table.

## 2. Decode and repair cells

Review detected encodings and separators. Declare `codec` explicitly for ambiguous source bytes. Preserve leading zeros. The source header is row zero, with observations starting at one. Review date warnings. An ambiguous date such as 03/04/2026 retains its original text.

Review point — Separate contradictory readings without averaging or using row order.

## 3. Standardize analytes

Read `value_state` with `qualifier` and `raw_zero`. A zero listed as missing stays measured by default. Set `allow_zero_sentinel` only when the field protocol explicitly identifies zero as a sentinel. Inspect `reading_bound`, `bound_operator` and `bound_unit` for censored results. A bound is never a point estimate. A temperature offset applies to the reading and interval endpoints. A spread receives only the scale factor. Use `mass` in g/mol for molar conversions. Preserve unit case, exponents and the meaning of ±.

Review point — Invalidate downstream gates when the original inventory changes.

## 4. Reconcile source and output

Review the independent fraction calculations and the individual repair histories. Use `equivalent`, `most_complete`, `authority` or `keep_all` according to the documented protocol. For `authority`, set `authority_column` and a unique `priority` array. Contradictory ties enter the conflict review.

Review point — Detect a changed working table before publication.

## 5. Publish the ledger

Read `processing.md` against `cleaned.csv`, `ledger.csv`, `conflicts.csv` and `isolated.csv`. Audit row and cell lineage alongside the repair log. Resolved conflicts may also appear in the conflict table. A retained conflict group can contain several records for one key. Account for this before downstream inference.

Review point — Recalculate the original measurement independently.

## Example and interpretation

The demonstration creates seven water measurements. Four are retained, one is an equivalent copy and two are censored. It checks all five gates and compares an independent replay.

The conversion engine covers the declared concentration, temperature and physical units. It requires a molar mass for the corresponding amount conversion. A repeating decimal cannot be represented as an exact finite decimal. The ledger keeps such cases available for review. Measurement counts after expanding a wide table are distinct from the number of sampling events. The workflow performs no imputation or population inference.

The output record documents a particular set of input bytes. A different sampling protocol, observed unit or diagram source needs its own inventory and dependent checks.
