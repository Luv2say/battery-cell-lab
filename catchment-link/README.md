# Catchment Link

Match station logs and laboratory assays by sampling key, check a separate backup, then trace each estimate to its source rows. The same five stages work with a single research table, repeated independent observations and named read-only SQLite queries.

## First run

Use Python 3.9 or newer. NumPy and SciPy support the full inference suite. Matplotlib adds a print-resolution PNG. Standard Python can produce a vector SVG, descriptive summaries and exact small-sample Spearman tests. Put `case.json` and the source data under `run/input`.

```sh
python -B scripts/map_feeds.py --sandbox run --inspect
# Review run/app/work/basin.starter.json and save the plan as run/app/work/linkage.json.
python -B scripts/map_feeds.py --sandbox run --build
```

The [workflow guide](SKILL.md) shows a hydrology join and a generic `x,y` study. Check `linked_n`, `primary.n` and the members of each analysis separately. The report traces source exclusions, contrasts and reference checks. A required discrepancy leaves the reviewed estimates available with `status=partial` and a nonzero exit. An optional warning can coexist with a valid delivery.

[Sampling and inference](handbook/stages.md) covers missing values, rank tests and group direction. [Delivery and recovery](handbook/contracts.md) covers SQL checks, file aliases, safe paths and independent replay.

## Offline checks

```sh
python -B -m unittest discover -s tests -v
python -B qa/stage_probes.py
python -B walkthrough/verify_demo.py
python -B qa/gain_ablation_check.py
```

On the local verification run, all four commands exited 0. All 98 tests passed with zero skips, all 6 probes passed and 5/5 ablation effects were observed. The nine synthetic fixtures and individual failure records are in [the saved JSON run](qa/gain_ablation_results.json).

The six adversarial probes cover rewritten measurements and reports, fabricated exclusions, a modified mean, duplicate assay keys and a denied parent gate. The walkthrough replays 31 samples, 15 complete pairs and six analyses in a second sandbox. The synthetic comparison prints JSON to stdout and a short summary to stderr. See [local notes](NOTES.md) for observed counts, scoring and limitations.
