# Local installation and operating notes

Use Python 3.9 or newer. NumPy and SciPy supply statistical tests. Matplotlib is optional for the overall comparison PNG. The primary summary and editable SVG comparison have a standard-library path. For an offline environment, install compatible wheels from an existing local directory.

```sh
python3 -B -m pip install --no-index --find-links /path/to/wheels numpy scipy matplotlib
python3 -B qa/stage_probes.py
python3 -B walkthrough/verify_demo.py
python3 -B -m unittest discover -s tests -v
```

## Run with one sandbox

The sandbox root contains a read-only `input` directory and writable `app/work` and `app/output` directories. Set `RUN` to that root. The default mounted location is `/`. Keep a separate root for each independent survey snapshot.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
RUN=/
python3 -B "$ROOT/scripts/map_feeds.py" --sandbox "$RUN" --inspect
python3 -B "$ROOT/scripts/map_feeds.py" --sandbox "$RUN"
python3 -B "$ROOT/scripts/trace_keys.py" --sandbox "$RUN"
python3 -B "$ROOT/scripts/weave_samples.py" --sandbox "$RUN"
python3 -B "$ROOT/scripts/compare_tails.py" --sandbox "$RUN" --stage 4
python3 -B "$ROOT/scripts/compare_tails.py" --sandbox "$RUN" --stage 5
```

The inspector writes `basin_digest.md` and `basin.starter.json`. Review each numbered gate in the work directory after its corresponding command. The last program can execute stages 4 and 5 in order when no stage selector is supplied.

| Signal | Meaning |
|---|---|
| Intake exit 0 | Read the diagnostic files. The normal intake gate records whether the sources qualify. |
| Later exit 0 | Check the passing gate. The receipt remains `partial` until verification and publication return `completed`. |
| Later exit 2 | The failed gate and `uncertainty` identify a blocking data, design or contract issue. |
| Entries in `warnings` | Review mirror discrepancies, extreme values and optional rendering limitations alongside valid results. |

Use `linkage.json` in the work directory if the case has no linkage plan. Define custom field aliases in `field_routes.json` there. Stage 5 accepts `--finalize-values /app/work/contract_values.json` for extra computed values. Repeat the final stage after resolving required fields.

For an independent replay, place a byte-identical copy of the original `input` directory under another root and run `python3 -B /app/output/reproduce.py --sandbox /path/to/replay`. Compare the member keys, exclusions, numerical estimates and report with the accepted run.

## Refreshing the linkage plan

Run `python3 -B "$ROOT/scripts/map_feeds.py" --inspect` using the package root in `$ROOT`. Review `basin.starter.json` and save the case-specific plan as `/app/work/linkage.json`. Run the same entry with `--build` for a full pass, including final contract checks. A downstream stage also recomputes prerequisites after a plan edit. Without a plan change the source, gate and artifact checks still apply.

The individual directory flags `--input`, `--work` and `--output` override `--sandbox` independently. Use disjoint directories. The defaults are `/input`, `/app/work` and `/app/output`.
