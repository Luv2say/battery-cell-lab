# Mapping and recovery for river-graphics

Intermediate stages write `partial` to `result.json`. Advance when the current gate has `passed: true`. A failed gate records the reason for recovery. Verified publication sets `status` to `completed`.

## Field coverage

Start with the case contract. Lists of required names, field dictionaries and nested result_json blocks identify top-level result fields. A filename in required_files creates a separate file obligation. A generated filename mentioned in prose alone does not prove a file exists.

For example, a client may name a field `station_observations` when the verified result already contains `n`. Save the following object as field_routes.json in work.

```json
{
  "station_observations": "n"
}
```

For an independently calculated field, provide its value as JSON in contract_values.json. Retain the calculation and its source. Do not copy a requested target or an expected outcome from the task. A boolean false is a valid boolean, while zero is a numeric result. A null or a placeholder cannot satisfy an unknown scientific result.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/test_legibility.py" --stage 5 --finalize-values /app/work/contract_values.json
```

The final receipt lists unresolved names under needs_agent_mapping. Supply evidence for each one and retry using the same approved inputs. The overlay cannot replace case identity, source digests, publication status, file verification or a contradictory measured result.

## Artifact coverage

Default products include figure.svg, figure.pdf, figure.png, caption.md, encoding.json, accessibility.json, report.md, details.csv and exclusions.json, reproduce.py and result.json. An explicit allowed_files list narrows publication. A mandatory artifact that is excluded by that list remains a contract conflict. Check the actual file sizes and digests in artifact_checks. A stale file left from an earlier plan cannot satisfy a new obligation.

## Recovery exercise

- **Wrong axis order.** Check structure and date offsets. Use explicit categories for station IDs.
- **Missing glyph or overlap.** Supply a compatible font, shorten axis text or split the study into panels.
- **Changed error endpoint.** Rebuild from the verified cell plan and review the SVG coordinates.

Repeat the earliest affected stage. A changed source invalidates its descendants even if a later intermediate looks plausible. If an accepted file has changed externally, compare it with the last verified manifest before choosing a clean sandbox. A failed replacement may leave previous accepted artifacts available. Read the current status and retained_artifacts before using them.

Reproduction requires an exact copy of the original input tree, the local dependencies and any fonts used by the task. The replay script embeds the stage code and registered external plans. Inspect these materials before sharing a delivery outside the study team.
