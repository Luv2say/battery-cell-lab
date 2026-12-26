# Operating notes for river-graphics

## Requirements

Use Python 3.9+ with Matplotlib and Pillow. PyMuPDF and resvg-py provide independent PDF and SVG rendering. SciPy is optional for Student t quantiles. Install the same fonts on the rendering and reading systems.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B -m pip install --no-index --find-links /wheels matplotlib Pillow PyMuPDF resvg-py scipy
```

## Paths and commands

Use a separate sandbox per case. The mounted package is `/skills/weekly-skill`. For a local run, append the same `--sandbox PATH` to each command in the stage guide.
The input directory contains the task, case and source files. The app/work directory holds `visual.json`, gate receipts, registered intermediates and the accepted-file manifest. The app/output directory contains the delivery and result.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/read_series.py"
python3 -B "$ROOT/scripts/choose_marks.py"
python3 -B "$ROOT/scripts/draw_panels.py"
python3 -B "$ROOT/scripts/test_legibility.py" --stage 4
python3 -B "$ROOT/scripts/test_legibility.py" --stage 5
```

## Process results

| Exit | Meaning | Follow-up |
| --- | --- | --- |
| 0 on inspection | Source inventory requested | Review river_digest.md and the starter plan. |
| 0 on intake | Intake attempt recorded | Read the first gate and repair any listed issue. |
| 0 downstream | Requested verification passed | Read the gate and its warnings. |
| 2 downstream | Evidence or contract incomplete | Correct the disputed input or mapping and repeat the dependent stages. |

The final entry point runs stages four and five together when `--stage` is omitted. For a new custom result, use `--stage 5 --finalize-values PATH` with a flat JSON object whose values can include nested arrays and objects.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/qa/stage_probes.py"
python3 -B "$ROOT/walkthrough/verify_demo.py"
python3 -B -m unittest discover -s "$ROOT/tests" -v
```

The figure displays one response in a common unit. Interpret a 95% Student t interval only when independent sampling and the chosen model are justified. Repeated station visits can be correlated. A color confusion simulation is a screening aid. Readers may have different visual needs, and font substitution on another device can move SVG text. Inspect the final reproduction at its intended physical size.

## Refreshing the visual plan

Run `python3 -B "$ROOT/scripts/read_series.py" --inspect` using the package root in `$ROOT`. Review `river.starter.json` and save the case-specific plan as `/app/work/visual.json`. Run the same entry with `--build` for a full pass, including final contract checks. A downstream stage also recomputes prerequisites after a plan edit. Without a plan change the source, gate and artifact checks still apply.

The individual directory flags `--input`, `--work` and `--output` override `--sandbox` independently. Use disjoint directories. The defaults are `/input`, `/app/work` and `/app/output`.
