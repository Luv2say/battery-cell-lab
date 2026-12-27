# solute-ledger validation record

## Scope

The package cleans water chemistry and general monitoring records using only Python 3.9+ standard-library modules. Five linked gates register the plan and source hashes, repair text, normalize measurements, verify evidence and publish the delivery. Independent replay uses the original input tree and the code and plans embedded in `reproduce.py`.

CSV, TSV, SQLite and stored-value XLSX inputs retain raw text in cell lineage. Workbook formulas are rejected. The dictionary supports `dimensionless`, custom affine `conversions`, `decimals` or `significant_digits`, and opt-in rounded repeating decimals. Unrounded measurements, spreads, endpoints and bounds drive QC and comparison. Delivery records `conversion_exact`, `display_rounded` and `recoverable_from_display` separately.

The default ledger mode evaluates one analyte at a time. Explicit `wide_table` mode compares every field under the declared keys. The result retains conflicting summary rows and reports disjoint row totals. See [scientific checks](handbook/stages.md) and [delivery fields](handbook/contracts.md) for definitions.

## Local verification

Local offline verification passed all 88 tests (62 existing and 26 new), all 6 named fault probes and the five-gate demo with independent replay. The probes are part of the test suite. The run used Python 3.14.3 on Windows. These results cover synthetic offline cases.

```sh
python3 -B qa/stage_probes.py
python3 -B walkthrough/verify_demo.py
python3 -B -m unittest discover -s tests -v
```

The demonstration reconciled 7 measurements, with 4 kept, 1 equivalent copy and 2 censored. All five gates passed and replay matched the published SHA-256 digests.

| Named fault injection | Observed result |
| --- | --- |
| Invalid units or missing keys | Affected readings were isolated. |
| Conflicting copies | All members remained available without averaging. |
| Added source file | The changed inventory blocked publication. |
| Edited intermediate | The registered digest check failed. |
| Wrong conversion with matching metadata | Independent uncertainty calculation caught the error. |
| Rebuilt first gate | Descendants of the old gate were rejected. |

The 26 additional tests in `tests/test_adversarial_audit.py` include the following cases.

- Eight wide source rows yielded seven delivered rows, one merged copy and zero excluded rows. The summary retained a true zero, a pH outlier, two censor directions, missing and ND states, converted spread and interval endpoints.
- Forward and reverse input order gave the same decisions. Values 1.241 and 1.244 both displayed as 1.24 and stayed in conflict. Equivalent limits in different units agreed.
- Resealed false merges, wrong representatives, forged recoverability, altered row lineage, false totals and changed metric counts failed verification.
- Unit families, custom and decreasing affine maps, no-unit indices, nonterminating results, fullwidth repairs and masked inspection were checked. Unsafe workbook members, relationships, XML entities and cached formulas were blocked.
- Wide summary and XLSX replays matched every delivery file hash, including the receipt.

## Interpretation

Use reviewed point measurements for point summaries. Censoring limits remain boundaries. Conflicts may leave multiple rows per key. Summary tables cannot establish individual outcomes. No missing values were filled.
