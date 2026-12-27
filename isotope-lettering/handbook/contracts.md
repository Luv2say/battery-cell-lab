# Delivery, evidence and recovery

## File roles and gates

A minimal native contract can use `{"figure":{"value":"reach.png"},"labels_check":{"value":"readback.json"}}`. The usual raster delivery contains `figure.png`, `labels_check.json` and `result.json`. An editable SVG product keeps its SVG extension. Each additional edition has its own filename and proof hashes. All output names must resolve directly inside `/app/output`.

Declare required files directly or under the output contract. Field rules can use flat roles, named descriptors or nested `required` and `properties` schemas inside `result_json`. The `/app/output/` prefix is normalized only on delivery paths. Station identifiers retain their exact text. Include every mandatory artifact in any `allowed_files` restriction. Request `report.md`, `details.csv`, `exclusions.json` or `reproduce.py` only when needed.

Intermediate results remain `partial`. Check the relevant `gate-N.json` and its `passed` flag before advancing. The fifth gate stages the candidate package, checks that required files are current, nonempty and hash-matched, and validates the computed fields before replacing a delivery.

| Final result | Meaning | Gate 5 |
| --- | --- | --- |
| `completed` | All files and contract fields pass. All labels pass within the requested scope, with no blocking defects. Visual confirmation is required by default. | Publishes, exit 0 |
| `needs_review` | Files and contract fields pass, but visual evidence is missing, a reading disagrees or a pixel defect remains. `uncertainty` gives the reason. | Publishes, exit 0 |
| `partial` | Required files are missing or invalid, evidence has changed since a gate, or a required field or literal assertion fails. | Rejects the candidate, exit 2 |

A valid review package has `all_present: true` and `contract_valid: true`. These describe file and contract checks. Read `visual_verified` and `blocking_defects` separately. A required `visual_verified: {"const": true}`, `all_verified: {"value": true}` or restricted `status` must match the actual result. A review package cannot bypass such a rule.

## Independent observations

Gate 3 writes `/app/work/readback_template.json` for every active label in every edition. Copy it to `/app/work/labels_check.json`. The work file holds observations. The similarly named output is a receipt, with both expected and observed values. Never reuse that receipt as a blind reading.

```json
{
  "checks": [
    {
      "product": "reach.png", "id": "upper", "action": "edit",
      "preview_sha256": "<generated proof digest>", "zoom_sha256": "<generated view digest>",
      "source": "vlm", "engine": "host-vision-review", "observed_text": null
    }
  ]
}
```

The template contains no answer key. Use the host vision defaults only for an actual host vision review. For that workflow fill only `observed_text` or the deletion field `erased`. A separate OCR adapter must identify its actual engine. Inspect the full proof and every matching zoom, contextual pair and wide-banner margin strip before comparing against the ledger.

- Each `(product, id)` pair needs one reading. Unboxed labels use the overview for both hashes. A supplied stale digest rejects the observation. Older records without hashes use the pinned proof and list missing keys in `inferred_hashes`.
- A specific engine and `source` of `vlm` or `ocr` are required. Generic engine names fail. Optional confidence must be a number in [0.8, 1.0]. Scores below 0.9 carry `CHECK_CONFIDENCE`.
- Preserve the exact transcript. Comparison folds `μ/µ`, `°C/℃`, `−/-`, selected full-width punctuation and whitespace. A normalized-only match raises `CHECK_GLYPHS`. Case changes, `DOMs` versus `POMs`, `CO₂` versus `CO2` and `10⁻³` versus `10-3` remain mismatches.
- Deletion requires `erased: true` with no visible text. A blank transcript alone fails. Use `erased: false` when ink remains. The verifier records `LABEL_READBACK_MISMATCH`.
- Legacy observations can be a list, keyed records or a `checks`, `labels` or `rows` collection. A single edition can supply the product by inference. If both `readback.json` and `labels_check.json` exist in work, the newest takes precedence with a warning.

## Verification scope and pixel evidence

The receipt lists `checks` and `labels` in source order. Each row has `action` of `edit`, `retain` or `delete`. Confirmed absences stay under `not_in_figure`. A reader cannot remove an active label by declaring it absent. For several products, `pixel_audit` is keyed by product. The product and ID together distinguish repeated station and glossary labels.

The direct full-canvas route uses a bidirectional ±2 px exterior comparison when all edit and deletion boxes are known. `--composite` is opt-in. Restored composites and clean plates receive stricter exterior checks. Boxed deletions are checked for ghost ink and cut crossing lines. The [stage guide](stages.md) gives the thresholds.

A per-label defect sets `pixel_audit_passed`, `visual_verified` and `verified` false on the affected row. `EXTERIOR_DRIFT` blocks overall verification even when each reading matches. Consult `blocking_defects` in both the receipt and `result.json`. Advisory warnings alone do not prevent completion.

Omitted observations trigger a semantic and pixel review with `SEMANTIC_PIXEL_REVIEW`. A Tesseract overview, when available without a resource manifest, is recorded under `ocr_screening`. Neither `readback_status: "tesseract"` nor `"text_only"` establishes visual verification. Optional RapidOCR can provide independent per-label readings when configured with local weights and suitable single-line zooms.

A passing semantic review can set `all_verified: true` within `verification_scope: "semantic_and_pixel"` while `visual_verified` stays false. Automatic fallback yields `needs_review`. An explicit `--text-only` or a contract requiring semantic-only scope permits completion within that scope if all other checks pass. Supplied observations are evaluated even with `--text-only`. A mismatch or blocking defect always prevents completion.

## Field values, rollback and replay

Use `field_routes.json` to project a measured value such as `checks.0.observed_text` into a requested field. Pass additional grounded values through `--finalize-values FILE`. A required station object needs its declared ID and type. Empty placeholders, number/boolean substitutions and attempts to replace measured evidence fail.

When `needs_agent_mapping` lists unresolved fields, correct the evidence and run gate 5 again. Failed staged deliveries report `candidate_checks` and any `retained_artifacts`. Earlier accepted bytes cannot satisfy the new run. A contract-valid revision, including a review package, replaces the previous products and retires obsolete filenames.

A requested replay bundles the scripts, pinned plans, working candidates, observations, placement flags and computed values used for the run. It preserves the explicit text-only choice and verifies the original input snapshot in a separate sandbox. Changed inputs need a fresh survey.
