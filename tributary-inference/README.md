# Tributary inference

This statistical workflow grew out of hydrology and water-quality monitoring. It now accepts scientific tables from any field, including materials tests, paired laboratory measurements and observational surveys. Each analysis links its estimate to the original rows, assumptions, exclusions and a reproducible report.

Four local command-line stages inspect CSV, TSV or SQLite sources, fit the study plan, render findings and check the results against the source snapshot. Use Python 3.9 or newer with NumPy and SciPy for the full statistical workflow. Matplotlib renders deterministic SVG, PNG and PDF figures. A standard-library SVG renderer is available when Matplotlib is missing.

Start with [SKILL.md](SKILL.md) for the six checks, a complete example plan and execution commands. See [methods](handbook/methods.md) for interpretation and [delivery](handbook/delivery.md) for file contracts, verification and recovery.

## Verify an installation

Run the following commands in the package directory. Each uses synthetic records in temporary directories. The tests of PNG and PDF delivery require Matplotlib.

```sh
python -B -m unittest discover -s tests -v
python -B qa/stage_probes.py
python -B walkthrough/verify_demo.py
```

The six probes inject a duplicate heading, changed source measurements, an unsafe formula, a failed parent gate, an altered report and an unresolved contract. The walkthrough creates an estuary survey, checks its three sample sizes and repeats the analysis in a second sandbox.

The default evidence bundle contains the source snapshot, quality flags, assumptions, contrasts, exclusions, a diagnostic SVG for each study, a report and an executable replay script. Use the full evidence files to review row-level records when a large study has a compact receipt.
