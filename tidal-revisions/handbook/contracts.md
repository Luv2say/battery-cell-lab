# Contract mapping and recovery for tidal-revisions

Intermediate stages write `partial` to `result.json`. Advance when the current gate has `passed: true`. A failed gate records the reason for recovery. Verified publication sets `status` to `completed`.

## Public briefing contract

```json
{"output_contract":["case_id","status","editable_source","export_artifact","content_map","compliance_checks","exceptions"]}
```

| Field | What to check |
| --- | --- |
| `editable_source` | The current PPTX, including any filename selected by the contract. |
| `export_artifact` | The real Stage 3 PDF. `pdf`, `deck_pdf`, `presentation_pdf` and explicit PDF filenames select the same export. |
| `content_map` | The retained `content_map.json` containing the audited pages. |
| `compliance_checks` | `opc_valid`, `unchanged_slides_locked`, `bounds_passed`, `contrast_passed`, `file_integrity_passed`, `factual_verification_status`, `render_mode`, `stale_value_count` and `workorder_passed`. |
| `exceptions` | Actual limitations, review items and unmet delivery requirements. An empty array is valid. |

Automatic rendering falls back to wireframes if LibreOffice is unavailable. A required PDF then leaves the delivery partial, with the reason in `exceptions` and `uncertainty`. Missing mandatory PDF output or an inherited out-of-bounds shape sets `file_integrity_passed` to false. Set `"required":false` on the export descriptor to accept a warning. A PDF from an earlier campaign cannot satisfy a new receipt. A restrictive `allowed_files` list must include every required product.

### Distinguish file checks from observation checks

`file_integrity_passed` records the file checks on the current candidate. `factual_verification_status` is `not_applicable` when no `claims` were made, `verified` when all supplied tuples were supported, `review_required` for unsupported observations, or `mismatch_detected` for a conflict. A source citation missing from the field log enters `unverified_claims` and `review_items`. The receipt can still say `completed`. An explicit contradiction such as `metric_mismatch` blocks Stage 4 and leaves the audit and evidence map in the work directory, with the failed receipt in the output directory.

### Read back the work order

```json
{"workorder_checks":[
  {"id":"Q7-1","page":2,"target":"title","expected":"Quay"},
  {"id":"Q7-2","page":2,"target":"notes","expected":{"contains":"6.4 mg/L","absent":"6.1 mg/L"}},
  {"id":"Q7-3","page":2,"target":{"shape_id":4,"row":1,"column":1},"expected":{"equals":"6.4"}}
]}
```

Each clause has a unique id. Target the slide, title, body, text, notes, chart, table or a named shape. Use zero-based table coordinates. An expected string requests a contained excerpt. `equals` matches a complete text item, and `absent` checks for an obsolete excerpt. Edit addresses use source pages unless `page_basis` is `final`. Each clause records the actual reading, final page and pass result in `evidence_map.json` and `change_log.md` on delivery. A failed clause blocks approval.

For a notes correction, authorize `"op":"notes"` in the plan. Recheck `stale_value_findings` and the changed page's notes in the evidence map. A reviewed unchanged edit requires `allow_no_op: true`. For a new briefing using `template`, the evidence map records the template path and digest. See [stage rules](stages.md) for claim locators and examples.

## Read the receipt

The case identifier and source digests connect the plan to the scientific evidence. Read the task and output contract together. A property can specify a type, constant or directly supplied value. A required field must resolve to a compatible value in the top-level receipt. Check `needs_agent_mapping` after the final audit to identify missing fields and invalid types. Read `uncertainty` for blockers and `warnings` for limited checks that leave the requested delivery usable.

The known alias `slide_count` is derived from `page_count`. To expose the same measured value under a laboratory-specific field name, store the following object in `/app/work/field_routes.json` and rerun the final command.

```json
{"review_value": "page_count"}
```

Routes refer to keys in the computed receipt. Dotted paths can follow nested records, including zero-based list positions. A route embedded in the case takes precedence over a work-file route. Avoid aliases that change units or attach a different scientific meaning to the same number.

When a downstream archive requests the sampling order, read the source-to-target map and preserve the original page numbers in `order`. A request for the number of removed slides can be computed from `removed`. Do not equate that count with changed shapes. An edited chart can change a chart part and worksheet without rewriting the slide XML. Inspect `modified` and `unchanged` independently.

## Add a separately computed value

Use a JSON object with the exact top-level names required by the contract. Compute the values from verified observations and document their source and method. For a field campaign record, a structured sampling-window object might contain the season, station set and reporting unit. Keep it in `contract_values.json` and supply that file only at finalization.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/audit_revision.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Computed data cannot override a measured result, the task identity, hashes, warnings or verification status. Check that the final receipt contains the expected JSON types. A Boolean is distinct from a count. Avoid placeholder strings or invented observations. Resolve discrepancies by returning to the earliest stage that owns the disputed quantity.

## Verify files independently

The usual bundle contains `revised.pptx`, `content_map.json`, `evidence_map.json`, `change_log.md` and `reproduce.sh`. The evidence map binds final slide numbers to the source deck and plan, records authorized edits at their original addresses, and carries chart cache and worksheet hashes. Each preview digest corresponds to a work file, even if the output contract omits the preview image. A separate research report, a detailed CSV, an exclusion record and the portable replay accompany the result. The delivery check validates the current file paths and nonempty contents. Name optional outputs explicitly when the contract needs them. Verify the requested `content_map.json` if included. A real PDF requires the office renderer. Geometry-only previews retain their limited verification scope in the receipt.

An explicit `allowed_files` list trims the artifact set. Keep all mandatory names in that list, including `result.json`. A request for two required files alone leaves the broader evidence bundle available. When a mandatory file is absent, inspect the latest gate and its registered inputs. Earlier accepted output may be retained for recovery, so compare the candidate checks and the current receipt before claiming a successful release.

## Replay a corrected case

Supply the same read-only input tree in a clean sandbox. Run the exported `reproduce.py` with `python3 -B` and the sandbox argument. The script checks the original inventory, recovers the recorded plan and runs the same stages using the installed dependencies. If a source changed, begin a new intake. Office versions and fonts can affect line breaks, so compare scientific content and verified rendering checks when comparing independent runs.
