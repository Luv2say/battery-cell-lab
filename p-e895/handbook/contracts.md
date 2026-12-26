# Mapping and recovery for watershed-motifs

Intermediate stages write `partial` to `result.json`. Advance when the current gate has `passed: true`. A failed gate records the reason for recovery. Verified publication sets `status` to `completed`.

## Field coverage

Start with the case contract. Lists of required names, field dictionaries and nested result_json blocks identify top-level result fields. A filename in required_files creates a separate file obligation. A generated filename mentioned in prose alone does not prove a file exists.

For example, a client may name a field `diagram_total` when the verified result already contains `figure_count`. Save the following object as field_routes.json in work.

```json
{
  "diagram_total": "figure_count"
}
```

For an independently calculated field, provide its value as JSON in contract_values.json. Retain the calculation and its source. Do not copy a requested target or an expected outcome from the task. A boolean false is a valid boolean, while zero is a numeric result. A null or a placeholder cannot satisfy an unknown scientific result.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/settle_bounds.py" --stage 5 --finalize-values /app/work/contract_values.json
```

The final receipt lists unresolved names under needs_agent_mapping. Supply evidence for each one and retry using the same approved inputs. The overlay cannot replace case identity, source digests, publication status, file verification or a contradictory measured result.

## Artifact coverage

Default products include the registered figures, style.json, assets_map.json, terms.csv, generation_requests.json, details.csv, exclusions.json and report.md, reproduce.py and result.json. An explicit allowed_files list narrows publication. A mandatory artifact that is excluded by that list remains a contract conflict. Check the actual file sizes and digests in artifact_checks. A stale file left from an earlier plan cannot satisfy a new obligation.

## Recovery exercise

- **Icon listed as a figure.** Register the source in the asset map or list series files explicitly.
- **Count mismatch.** Check label bindings and count every actual use of the symbol.
- **Missing diagram.** Supply the registered image or an authorized topology and repeat inventory.

Repeat the earliest affected stage. A changed source invalidates its descendants even if a later intermediate looks plausible. If an accepted file has changed externally, compare it with the last verified manifest before choosing a clean sandbox. A failed replacement may leave previous accepted artifacts available. Read the current status and retained_artifacts before using them.

Reproduction requires an exact copy of the original input tree, the local dependencies and any fonts used by the task. The replay script embeds the stage code and registered external plans. Inspect these materials before sharing a delivery outside the study team.
