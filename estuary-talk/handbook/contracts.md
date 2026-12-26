# Contract mapping and recovery for estuary-talk

Intermediate stages write `partial` to `result.json`. Advance when the current gate has `passed: true`. A failed gate records the reason for recovery. Verified publication sets `status` to `completed`.

## Read the receipt

The case identifier and source digests connect the plan to the scientific evidence. Read the task and output contract together. A property can specify a type, constant or directly supplied value. A required field must resolve to a compatible value in the top-level receipt. Check `needs_agent_mapping` after the final audit to identify missing fields and invalid types. Read `uncertainty` for blockers and `warnings` for limited checks that leave the requested delivery usable.

The known alias `total_seconds` is derived from `duration_seconds`. To expose the same measured value under a laboratory-specific field name, store the following object in `/app/work/field_routes.json` and rerun the final command.

```json
{"review_value": "duration_seconds"}
```

Routes refer to keys in the computed receipt. Dotted paths can follow nested records, including zero-based list positions. A route embedded in the case takes precedence over a work-file route. Avoid aliases that change units or attach a different scientific meaning to the same number.

A request for a 140-second talk can be checked against the sum of page durations. For example, `pages.1.seconds` addresses the second slide because JSON arrays use zero-based indexing. The citation on that slide still uses a one-based source page. If a station label is absent from the passage, repair the evidence or the claim. Adding a numeric contract field cannot make an unsupported station assignment valid.

## Add a separately computed value

Use a JSON object with the exact top-level names required by the contract. Compute the values from verified observations and document their source and method. For a field campaign record, a structured sampling-window object might contain the season, station set and reporting unit. Keep it in `contract_values.json` and supply that file only at finalization.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/project_pages.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Computed data cannot override a measured result, the task identity, hashes, warnings or verification status. Check that the final receipt contains the expected JSON types. A Boolean is distinct from a count. Avoid placeholder strings or invented observations. Resolve discrepancies by returning to the earliest stage that owns the disputed quantity.

## Verify files independently

The usual bundle contains `seminar.pptx`, the verified timed notes in `speaker_notes.md` and `evidence_map.json`. The map binds the deck and notes digests to the document hashes, ordered claims, source quotations, time budget, contrast audit and crop records. The `evidence_map_file` field names that file. The `evidence_map` alias still resolves to the audited page list. A separate research report, a detailed CSV, an exclusion record and the portable replay accompany the result. The delivery check validates the current file paths and nonempty contents. Name optional outputs explicitly when the contract needs them. Compare slide order and durations against the embedded speaker notes. Check each quote against its one-based page and its zero-based offset in the recorded text view. A real PDF requires the office renderer. Geometry-only previews retain their limited verification scope in the receipt.

An explicit `allowed_files` list trims the artifact set. Keep all mandatory names in that list, including `result.json`. A request for two required files alone leaves the broader evidence bundle available. When a mandatory file is absent, inspect the latest gate and its registered inputs. Earlier accepted output may be retained for recovery, so compare the candidate checks and the current receipt before claiming a successful release.

## Replay a corrected case

Supply the same read-only input tree in a clean sandbox. Run the exported `reproduce.py` with `python3 -B` and the sandbox argument. The script checks the original inventory, recovers the recorded plan and runs the same stages using the installed dependencies. If a source changed, begin a new intake. Office versions and fonts can affect line breaks, so compare scientific content and verified rendering checks when comparing independent runs.
