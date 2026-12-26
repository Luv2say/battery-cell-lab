# Running the tributary workflow

Use Python 3.9 or newer and install compatible NumPy and SciPy builds in the interpreter that runs the stages. A local wheel cache can supply both libraries on an isolated machine.

```sh
python3 -B -m pip install --no-index --find-links /path/to/wheels numpy scipy
python3 -B qa/stage_probes.py
python3 -B walkthrough/verify_demo.py
python3 -B -m unittest discover -s tests -v
```

## Stage commands

Run from the package directory locally. The mounted package is selected when available. Here `RUN` points to a folder containing `input/case.json`, `input/task.md` and the station tables. On the mounted system, `RUN=/` uses `/input` directly.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
RUN=/
python3 -B "$ROOT/scripts/scan_columns.py" --sandbox "$RUN"
python3 -B "$ROOT/scripts/fit_protocol.py" --sandbox "$RUN"
python3 -B "$ROOT/scripts/write_findings.py" --sandbox "$RUN"
python3 -B "$ROOT/scripts/recount_source.py" --sandbox "$RUN"
```

Read the corresponding `app/work/gate-N.json` before running each successor. The initial `tributary_digest.md` and `protocol.starter.json` help identify likely measurements. A supplied `protocol` takes precedence over a working `protocol.json`. Keep `field_routes.json` in that same work directory when the question uses custom labels.

| Process result | Interpretation |
|---|---|
| Intake returns 0 | A diagnosis is available. A failed gate identifies missing or invalid inputs. |
| Later stage returns 0 | Its gate passed. Interim results are `partial` and the verified delivery is `completed`. |
| Later stage returns 2 | Read `uncertainty` and the failed gate. Repair the listed requirement and repeat the affected stages. |
| `warnings` has entries | Review the sampling or interpretation caveat. Warnings alone leave the verified status intact. |

The final stage accepts `--finalize-values` with an object of additional computed values. Missing fields remain listed in `needs_agent_mapping`. The output directory contains only selected artifacts and the result receipt. For a fresh reproduction, copy the original input folder into a second sandbox and run `python3 -B /app/output/reproduce.py --sandbox /path/to/second-run`.

Ordinary CSV and TSV files can use UTF-8, UTF-8 with BOM or BOM-tagged UTF-16 and UTF-32. SQLite snapshots need a consistent main database file. Each standalone replay checks all input fingerprints and removes its temporary script directory.
