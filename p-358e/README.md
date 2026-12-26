# Tributary inference

Turn discharge and water-quality records into a traceable statistical report. Four command-line stages inventory the observations, fit a declared plan, write the report and verify the result against the original measurements. The package runs locally with Python 3.9 or newer, NumPy and SciPy.

Start with [SKILL.md](SKILL.md) for a complete monitoring plan and commands. [NOTES.md](NOTES.md) covers installation, working directories and exit codes.

## Verify an installation

Run the following in the package directory. Each command works with synthetic records in temporary directories.

```sh
python3 -B qa/stage_probes.py
python3 -B walkthrough/verify_demo.py
python3 -B -m unittest discover -s tests -v
```

The six offline synthetic probes inject a duplicate heading, changed runoff observations, an unsafe formula, a failed parent gate, an altered report and an unresolved contract. Success prints `STAGE PROBES: 6/6 passed`. The walkthrough creates a short estuary survey, checks the three sample sizes and replays the analysis with the same inputs in a second directory.

The evidence bundle contains the source snapshot, quality flags, assumptions, contrasts, exclusion reasons, an editable SVG for each study and an executable replay. Results belong to these synthetic checks. They provide no official hidden-case score.
