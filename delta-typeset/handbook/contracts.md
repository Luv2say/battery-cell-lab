# Contract mapping and recovery for delta-typeset

## Choose the destinations

With no explicit `product`, a unique PPTX name in `output_contract`, `required_files` or `required_outputs` becomes the main product. Otherwise the default is `fit.pptx`. The starter and build use the same rule. A plan that explicitly names its own product keeps that name. Additional required aliases may then produce additional copies.

Here is a complete case for a local survey deck and its design. Put the three files under `case/input`, with this object in `case.json`.

```json
{
  "case_id": "ESTUARY-04",
  "fit": {"template": "design.potx", "source": "survey.pptx", "render": "required"},
  "output_contract": {
    "deck": "presentation.pptx",
    "deck_pdf": {"type": "file", "required": true, "value": "field-proof.pdf"},
    "required_files": ["fit_audit.json", "report.md"],
    "allowed_files": ["presentation.pptx", "field-proof.pdf", "fit_audit.json", "report.md", "result.json"]
  }
}
```

Set `ROOT` using the [startup block](../SKILL.md), then run `python3 -B "$ROOT/scripts/map_frame.py" --sandbox case --build`. For an inline plan, omit any overriding work plan. The compact example allows exactly five files. To retain the full evidence bundle, omit the allowlist.

Deck aliases include `deck`, `pptx`, `output_pptx`, `revised_deck`, `adapted_deck`, `presentation`, `slide_deck` and `rebuilt_deck`. Use `pdf` or `deck_pdf` for the rendered proof, `report` or `report_md` for the report and `notes` or `speaker_notes` for the script. Flat fields, typed descriptors and JSON Schema `required` plus `properties` are supported. Use safe standalone names. A required list establishes obligations. An allowlist restricts publication and permits an optional file to be absent.

## Check the evidence

Each intermediate receipt is `partial`. Read the gate's `passed` field before advancing. On release require `status` equal to `completed`, `all_present` and `contract_valid` true. Verify current sizes and hashes in `artifact_checks` and `published_sha256`. Unregistered stale files cannot satisfy a new request. `protect_delivery` stages the candidate and preserves previously accepted artifacts if verification fails. Read `candidate_checks`, `retained_artifacts` and `uncertainty` before using a partial result.

The normal bundle contains the PPTX, `speaker_notes.md`, `evidence_map.json`, `report.md`, `details.csv`, `exclusions.json`, `reproduce.py` and `result.json`. A successful real export also publishes a PDF under the bound name or the deck stem. An allowlist must permit that PDF. Request numbered PNGs and `fit_audit.json` explicitly for copies in output. The work folder retains the audit, previews and, for a real export, `fit.pdf`.

The evidence map ties each page to the source deck or its original plan pointer. Migrated `provenance` records the path, SHA-256, source page, object IDs and extracted metrics. For paper-based pages, a provenance object or list can record a file, one-based page, figure, table, conditions and uncertainty. Referenced files must exist in the registered input tree. The build checks supplied digests and preserves the metadata. An expert verifies the scientific claim.

`min_contrast` measures the decoded XML. `render_checks` records actual PDF span measurements and each page's pixel SHA-256. `quality_summary` separates unmeasured values from zero defects. `repair_log` gives the before and after checks, affected page numbers, actions and untouched-page comparison. `elapsed_seconds` covers intake through the last audit and includes pauses between separate invocations. Aspect error is a fraction, so 0.02 means 2%.

## Recover a missing check

Inspect `warnings`, `preview_limitations` and `needs_agent_mapping`. Serial Impress export uses a separate user profile and `SOFFICE_TIMEOUT` in seconds, default 90. On a missing renderer or initial timeout, `auto` keeps the XML-verified editable presentation with labeled wireframes. If the contract requires the PDF it remains incomplete until a real export succeeds. `required` fails on unavailable rendering. Detected rendering defects require a verified repair or block publication.

A field route can expose a computed value under another name. Save `{"review_value":"min_contrast"}` in `case/app/work/field_routes.json` and rerun the final gate. Dotted paths support zero-based list indices. A case route takes precedence over a work route. Separately computed fields must be a JSON object with the prescribed names and verified values. They cannot overwrite measurements, status or hashes.

```sh
python3 -B "$ROOT/scripts/inspect_fit.py" --sandbox case --stage 5 --finalize-values case/app/work/contract_values.json
```

Stage 5 is an alias for the fourth gate. After a plan edit rerun `--build`. For replay, copy the unchanged input tree to `replica/input`, then run `python3 -B case/app/output/reproduce.py --sandbox replica` if the contract retained the replay script. Replay verifies the source snapshot before rebuilding. Font and office versions can change line breaks, so compare the new checks before release.
