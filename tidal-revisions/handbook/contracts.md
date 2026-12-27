# Contract mapping and recovery for tidal-revisions

Intermediate stages write `status: "partial"` to `/app/output/result.json`. Verified Stage 5 publication writes `status: "completed"` and `contract_valid: true`.

## Public academic PPT contract

```json
{"output_contract":["case_id","status","editable_source","export_artifact","content_map","compliance_checks","exceptions"]}
```

| Field / Role | Bound output |
| --- | --- |
| `editable_source`, `deck`, `pptx`, `presentation`, `revised_deck`, `adapted_deck`, `output_pptx`, `slide_deck` | Current audited `.pptx` (renamed to match explicit contract filename if supplied). |
| `export_artifact`, `pdf`, `deck_pdf`, `presentation_pdf` | Real Stage 3 LibreOffice PDF (`<product_stem>.pdf`, or explicit contract filename). |
| `slide_plan`, `plan` | `slide_plan.json` (per-slide narrative role, visual type, source anchors, and `time_budget`). |
| `claim_source_map`, `claim_source`, `evidence_map` | `evidence_map.json` (slide parts, shape digests, chart workbooks, claim verification, aspect checks, time budget). |
| `content_map` | `content_map.json` (complete audited page/object inventory). |
| `change_log` | `change_log.md` (slide-by-slide revision history and work-order readbacks). |
| `speaker_notes`, `notes` | `speaker_notes.md` (extracted in final presentation order). |
| `overview` | `overview.png` (numbered contact sheet of rendered previews). |
| `compliance_checks` | `opc_valid`, `unchanged_slides_locked`, `bounds_passed`, `contrast_passed`, `file_integrity_passed`, `factual_verification_status`, `render_mode`, `stale_value_count`, `workorder_passed`. |
| `exceptions` | Actual limitations, review items, and unmet requirements (`[]` when clean). |

### Open delivery vs. allowlist delivery
- When `allowed_files` is omitted, Stage 5 publishes the full evidence bundle including `<product_stem>.pdf` (if LibreOffice succeeded), `overview.png`, `slide_plan.json`, `speaker_notes.md` (whenever any slide has notes), `evidence_map.json`, `content_map.json`, `change_log.md`, `report.md`, `details.csv`, `exclusions.json`, `reproduce.sh`, and `reproduce.py`.
- When `allowed_files` is supplied, only listed files are retained in `/app/output`, and filtered file keys are removed cleanly from `result.json` so no dangling paths remain.
- If a contract explicitly requires a PDF and LibreOffice is unavailable, Stage 5 reports `status: "partial"`, `file_integrity_passed: false`, and records the reason in `exceptions` and `uncertainty`.

## Work-order readbacks (`workorder_checks`)

```json
{"workorder_checks":[
  {"id":"WO-1","page":2,"target":"title","expected":"Cohort B"},
  {"id":"WO-2","page":2,"target":"notes","expected":{"contains":"93.6%","absent":"91.2%"}},
  {"id":"WO-3","page":2,"target":{"shape_id":5,"row":1,"column":2},"expected":{"equals":"93.6%"}}
]}
```

Each clause targets `slide`, `title`, `body`, `text`, `notes`, `chart`, `table`, or a shape name/ID (using original page numbers in edit mode unless `"page_basis": "final"` is set). Failed clauses block Stage 4 and record the diagnostic log in `/app/work/change_log.md`.

## Custom fields and late finalization

- Use `/app/work/field_routes.json` to map custom contract names to computed receipt paths (e.g. `{"total_slides": "page_count"}`).
- For independently computed fields reported in `needs_agent_mapping`, write them to `/app/work/contract_values.json` and run:

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/audit_revision.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Computed values cannot override measured pipeline evidence, hashes, warnings, or verification status.

## Replay

Run `python3 -B /app/output/reproduce.py --sandbox /path/to/clean_sandbox` (with the identical read-only `/input` tree) to verify input hashes, restore registered plans, and reproduce all five stages offline.
