# Contract mapping and recovery for delta-typeset

Intermediate stages write `partial` to `result.json`. Advance when the current gate has `passed: true`. A failed gate records the reason for recovery. Verified publication sets `status` to `completed`.

## Read the receipt

The case identifier and source digests connect the plan to the scientific evidence. Read the task and output contract together. A property can specify a type, constant or directly supplied value. A required field must resolve to a compatible value in the top-level receipt. Check `needs_agent_mapping` after the final audit to identify missing fields and invalid types. Read `uncertainty` for blockers and `warnings` for limited checks that leave the requested delivery usable.

The known alias `minimum_contrast` is derived from `min_contrast`. To expose the same measured value under a laboratory-specific field name, store the following object in `/app/work/field_routes.json` and rerun the final command.

```json
{"review_value": "min_contrast"}
```

Routes refer to keys in the computed receipt. Dotted paths can follow nested records, including zero-based list positions. A route embedded in the case takes precedence over a work-file route. Avoid aliases that change units or attach a different scientific meaning to the same number.

A contract can request the minimum measured contrast, aspect error or protected master digests. The aspect field is a fraction. An error of 0.02 corresponds to two percent. If the contract expects a percentage, compute that value from the verified fraction under a distinct key and record the unit. A supplied value cannot change the measured geometry or background.

## Add a separately computed value

Use a JSON object with the exact top-level names required by the contract. Compute the values from verified observations and document their source and method. For a field campaign record, a structured sampling-window object might contain the season, station set and reporting unit. Keep it in `contract_values.json` and supply that file only at finalization.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/inspect_fit.py" --finalize-values /app/work/contract_values.json
```

Computed data cannot override a measured result, the task identity, hashes, warnings or verification status. Check that the final receipt contains the expected JSON types. A Boolean is distinct from a count. Avoid placeholder strings or invented observations. Resolve discrepancies by returning to the earliest stage that owns the disputed quantity.

## Verify files independently

The usual bundle contains `fit.pptx`, `speaker_notes.md` and `evidence_map.json`. Each map entry records the originating plan path, its digest and the page pointer. The map includes figure locators, table cells, chart values and checked workbook references where applicable. A separate research report, a detailed CSV, an exclusion record and the portable replay accompany the result. The delivery check validates the current file paths and nonempty contents. Name optional outputs explicitly when the contract needs them. Verify the requested `fit_audit.json` if included. A real PDF requires the office renderer. The isolated office process reads `SOFFICE_TIMEOUT` in seconds and defaults to 90. A timeout allows a wireframe in automatic mode and fails a mandatory projection. Geometry-only previews retain their limited verification scope in the receipt.

An explicit `allowed_files` list trims the artifact set. Keep all mandatory names in that list, including `result.json`. A request for two required files alone leaves the broader evidence bundle available. When a mandatory file is absent, inspect the latest gate and its registered inputs. Earlier accepted output may be retained for recovery, so compare the candidate checks and the current receipt before claiming a successful release.

## Replay a corrected case

Supply the same read-only input tree in a clean sandbox. Run the exported `reproduce.py` with `python3 -B` and the sandbox argument. The script checks the original inventory, recovers the recorded plan and runs the same stages using the installed dependencies. If a source changed, begin a new intake. Office versions and fonts can affect line breaks, so compare scientific content and verified rendering checks when comparing independent runs.
