# Clean water chemistry measurements and reconcile sampling records

## 1. Scientific scope

Use this workflow when a station, sampling event and analyte together define one observation. Preserve text identifiers, qualifiers, source units and the meaning of each uncertainty.

A laboratory result can be a measurement, a nondetect, a censored boundary, a missing entry or a value that cannot be parsed. These states remain separate through unit conversion. The workflow treats the submitted dictionary as a scientific decision and keeps the source cell available for review. A QC rejection is a disposition attached to a reading, so a measured zero stays identifiable even if the record is isolated.

Declare the sampling grain before choosing a deduplication policy. Distinguish repeat visits, field replicates and repeated copies of one result. Use headers station, visit, analyte, reading, unit and sample_date in monitoring.csv. Set the numerical bounds in the source unit.

The case identifier follows the source through every stage. Review the units and sampling context for each new survey.

## 2. Staged pipeline and known limits

**1. Register the sampling grain.** Select each file in `feeds`. For a database, name its physical table in a source and table object. For wide records, omit `long` and give each measure a column and a `unit_column` or a fixed `from` unit. Set `summary` for published aggregate tables. Counts there describe processing, never individual participants.

**2. Decode and repair cells.** Review detected encodings and separators. Declare `codec` explicitly for ambiguous source bytes. Preserve leading zeros. The source header is row zero, with observations starting at one. Review date warnings. An ambiguous date such as 03/04/2026 retains its original text.

**3. Standardize analytes.** Read `value_state` with `qualifier` and `raw_zero`. A zero listed as missing stays measured by default. Set `allow_zero_sentinel` only when the field protocol explicitly identifies zero as a sentinel. Inspect `reading_bound`, `bound_operator` and `bound_unit` for censored results. A bound is never a point estimate. A temperature offset applies to the reading and interval endpoints. A spread receives only the scale factor. Use `mass` in g/mol for molar conversions. Preserve unit case, exponents and the meaning of ±.

**4. Reconcile source and output.** Review the independent fraction calculations and the individual repair histories. Use `equivalent`, `most_complete`, `authority` or `keep_all` according to the documented protocol. For `authority`, set `authority_column` and a unique `priority` array. Contradictory ties enter the conflict review.

**5. Publish the ledger.** Read `processing.md` against `cleaned.csv`, `ledger.csv`, `conflicts.csv` and `isolated.csv`. Audit row and cell lineage alongside the repair log. Resolved conflicts may also appear in the conflict table. A retained conflict group can contain several records for one key. Account for this before downstream inference.

The conversion engine covers the declared concentration, temperature and physical units. It requires a molar mass for the corresponding amount conversion. A repeating decimal cannot be represented as an exact finite decimal. The ledger keeps such cases available for review. Measurement counts after expanding a wide table are distinct from the number of sampling events. The workflow performs no imputation or population inference.

Each stage reopens its predecessors and checks their source hashes, parent relationship and registered work files. The output contract is evaluated against current artifacts and computed results. An unresolved field appears in needs_agent_mapping. The final command accepts a JSON object through --finalize-values for independently computed values. Pipeline status and evidence identities remain protected. An advisory belongs in warnings and keeps a verified result usable.

The default delivery contains processing.md, cleaned.csv, ledger.csv, conflicts.csv, isolated.csv, repair records, row and cell lineage tables, reproduce.py and result.json. Only a declared allowed_files list narrows that set. The replay script carries stage code and approved plan material. It checks the original source inventory before execution. This makes source data and compatible local dependencies necessary for replay.

## 3. Offline synthetic tests and injected faults

The demonstration creates seven water measurements. Four are retained, one is an equivalent copy and two are censored. It checks all five gates and compares an independent replay.

The local run passed 61 unit tests with no skipped cases. The six offline synthetic probes in qa/stage_probes.py ran successfully and printed `STAGE PROBES: 6/6 passed`. These checks are drawn from the regression suite and are counted once. This is local verification, not an official hidden-case score.

| Injected fault | Observed protection | Result |
| --- | --- | --- |
| Invalid units or absent key | Keep the affected measurements outside the eligible table. | Pass |
| Conflicting copies | Separate contradictory readings without averaging or using row order. | Pass |
| Added source file | Invalidate downstream gates when the original inventory changes. | Pass |
| Edited intermediate | Detect a changed working table before publication. | Pass |
| Wrong conversion with matching metadata | Recalculate the original measurement independently. | Pass |
| Rebuilt first gate | Reject descendants from an obsolete gate chain. | Pass |

The scripts generate their fixtures in disposable directories. A passing probe confirms that its injected fault produced the expected response.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/qa/stage_probes.py"
python3 -B "$ROOT/walkthrough/verify_demo.py"
python3 -B -m unittest discover -s "$ROOT/tests" -v
```
