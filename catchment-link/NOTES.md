# Local installation and operating notes

Use Python 3.9 or newer. The full validation suite uses NumPy, SciPy and Matplotlib. Without site packages the summary, editable SVG, descriptive endpoints and exact small-sample rank test remain available. Other methods may require the scientific stack. A mandatory PNG requires Matplotlib.

## Local verification

Run the following commands from this package directory. On Windows, keep the temporary roots under the package for a self-contained check.

```powershell
$env:TEMP = (Get-Location).Path
$env:TMP = $env:TEMP
$env:TMPDIR = $env:TEMP
$env:PYTHONUTF8 = '1'
python -B -m unittest discover -s tests -v
python -B qa/stage_probes.py
python -B walkthrough/verify_demo.py
python -B qa/gain_ablation_check.py
```

All four commands exited 0 on this Windows host with Python 3.14.3. The suite ran 98 tests in 82.784 s, including 61 pre-existing tests and 37 additions. All passed with zero skips. All 6 stage probes passed in 5.255 s. The walkthrough reproduced 31 primary samples, 15 complete pairs and 6 analyses. The independent replay regression also compared every delivered byte for the combined denominator, rank and registered SQL case.

### Synthetic comparison

The [saved JSON run](qa/gain_ablation_results.json) contains the observed and expected tuples, failures, required-file checks, repair lists and stage outcomes. Running the script again prints fresh JSON on stdout and a concise summary on stderr. Timings vary.

| Workflow | Correct results | Required files | False completions | Estimated repair steps | Elapsed seconds |
|---|---:|---:|---:|---:|---:|
| Fixed-name baseline | 4/9 | 21/24 (87.5%) | 8 | 10 | 6.78851 |
| Catchment Link | 9/9 | 24/24 (100%) | 0 | 0 | 18.4134 |

Nine paired synthetic fixtures include a clean control and deliberately targeted failure cases. The script checks source digests and alternates run order. The baseline uses complete rows, exact-row deduplication, a large-sample rank approximation, encounter-order groups, fixed filenames and two-decimal reporting. It does not check cross-source agreement. One process per case is timed from launch through publication. Preparation, scoring and ablations are excluded. The full workflow spends additional time on rendering and verification. The results characterize these fixtures and this implementation only.

A main result counts when its prespecified tuple matches, including the sample count and, for Spearman, the probability. For the tiny mean the observation is the value rendered in Markdown. A many-to-many join should produce no estimate or required artifacts. A false completion means the receipt claims completion despite an incorrect main result, missing file or blocking condition. Repair steps count one action per incorrect endpoint, missing required artifact or wrong publication decision. They estimate corrections and exclude scientific review. No human operator time was measured.

All 5 ablations showed the expected effect. Each removes a single decision only in an isolated worker. Disabling independent denominators reduced x to n=5 and mean 1.8. The approximated rank probability fell to zero and was caught by independent enumeration. Removing alias binding left three required files absent. Suppressing required-check gating allowed a false completion. Suppressing the early many-to-many check delayed rejection from stage 3 to stage 5.

These synthetic cases cannot establish an official platform score, scientific independence of duplicate observations, correct sampling units or the validity of a proposed statistical design.

## Run with one sandbox

The sandbox root contains a read-only `input` directory and writable `app/work` and `app/output` directories. Set `RUN` to that root. Keep a separate root for each independent survey snapshot.

```sh
ROOT=.
RUN=run
python3 -B "$ROOT/scripts/map_feeds.py" --sandbox "$RUN" --inspect
python3 -B "$ROOT/scripts/map_feeds.py" --sandbox "$RUN"
python3 -B "$ROOT/scripts/trace_keys.py" --sandbox "$RUN"
python3 -B "$ROOT/scripts/weave_samples.py" --sandbox "$RUN"
python3 -B "$ROOT/scripts/compare_tails.py" --sandbox "$RUN" --stage 4
python3 -B "$ROOT/scripts/compare_tails.py" --sandbox "$RUN" --stage 5
```

The inspector writes `basin_digest.md` and `basin.starter.json`. Its process can exit 0 with a `partial` survey. Inspect `issues` for the table or query scope, especially `empty_input`, `empty_table`, `missing_column`, `sql_syntax`, `sql_read_only` and `sqlite_pending_wal`. When a query serves only as a reconciliation check, the audit handles an unavailable result without discarding estimates from other inputs. Review each numbered gate in the work directory after its corresponding command. The last program can execute stages 4 and 5 in order when no stage selector is supplied.

| Signal | Meaning |
|---|---|
| Intake exit 0 | Read the diagnostic files. The normal intake gate records whether the sources qualify. |
| Later exit 0 | Check the passing gate. The receipt remains `partial` until verification and publication return `completed`. |
| Later exit 2 | The failed gate and `uncertainty` identify a blocking data, design or contract issue. |
| Entries in `warnings` | Review optional mirror or metric differences, extreme values and rendering limitations alongside valid results. |

Use `linkage.json` in the work directory if the case has no linkage plan. Define custom field aliases in `field_routes.json` there. Stage 5 accepts `--finalize-values /app/work/contract_values.json` for extra computed values. Repeat the final stage after resolving required fields.

For an independent replay, place a byte-identical copy of the original `input` directory under another root and run `python -B run/app/output/reproduce.py --sandbox replay`. Compare the member keys, exclusions, numerical estimates and report with the accepted run.

## Refreshing the linkage plan

Run `python3 -B "$ROOT/scripts/map_feeds.py" --inspect` using the package root in `$ROOT`. Review `basin.starter.json` and save the case-specific plan as `/app/work/linkage.json`. Run the same entry with `--build` for a full pass, including final contract checks. A downstream stage also recomputes prerequisites after a plan edit. Without a plan change the source, gate and artifact checks still apply.

The individual directory flags `--input`, `--work` and `--output` override `--sandbox` independently. Use disjoint directories. The defaults are `/input`, `/app/work` and `/app/output`.
