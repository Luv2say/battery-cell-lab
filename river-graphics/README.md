# Plot river observations and verify the rendered evidence

Plot hydrology and water quality samples by station, time, continuous coordinate or distribution. Audit counts, error bars, vector geometry and print legibility.

The unit of inclusion is an eligible measurement row. A cell groups one coordinate within one series. This separates, for example, a season with two valid COD readings from a season with one valid reading and a nondetect. An observation can fail several checks, so exclusion reasons can overlap even though every input line has a single inclusion decision. The chart preserves unequal time spacing.

## Offline use

Use Python 3.9+ with Matplotlib and Pillow. PyMuPDF and resvg-py provide independent PDF and SVG rendering. SciPy is optional for Student t quantiles. Install the same fonts on the rendering and reading systems.

Follow [the stage guide](SKILL.md) for a runnable plan and separate stage commands. Use one sandbox per scientific case.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/qa/stage_probes.py"
python3 -B "$ROOT/walkthrough/verify_demo.py"
python3 -B -m unittest discover -s "$ROOT/tests" -v
```

The six offline synthetic probes in `qa/stage_probes.py` select named adversarial tests from the unit suite. They report `STAGE PROBES: 6/6 passed` when every injection produces the expected response.

The offline walkthrough builds two stations and two seasons with eight valid COD measurements and one nondetect. It exercises an unresolved station count, supplies a computed value, publishes twice and verifies the independent replay.

Read [operating notes](NOTES.md) for installation, [stage rules](handbook/stages.md) for scientific limits and [contract handling](handbook/contracts.md) for recovery. The [validation record](SUBMISSION.md) describes local evidence.
