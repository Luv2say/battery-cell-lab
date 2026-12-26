# Operating notes for watershed-motifs

## Requirements

Use Python 3.9+. Install Pillow and resvg-py for raster validation, measured text bounds, previews and the full offline suite. Provide the declared font locally. Vector inventory and topology checks use the standard library.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B -m pip install --no-index --find-links /wheels Pillow resvg-py
```

## Paths and commands

Use a separate sandbox per case. The mounted package is `/skills/weekly-skill`. For a local run, append the same `--sandbox PATH` to each command in the stage guide.
The input directory contains the task, case and source files. The app/work directory holds `motifs.json`, gate receipts, registered intermediates and the accepted-file manifest. The app/output directory contains the delivery and result.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/catalog_symbols.py"
python3 -B "$ROOT/scripts/bind_terms.py"
python3 -B "$ROOT/scripts/tune_roles.py"
python3 -B "$ROOT/scripts/settle_bounds.py" --stage 4
python3 -B "$ROOT/scripts/settle_bounds.py" --stage 5
```

## Process results

| Exit | Meaning | Follow-up |
| --- | --- | --- |
| 0 on inspection | Source inventory requested | Review series_digest.md and the starter plan. |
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

Supported sources are static SVG documents with local references. A browser scripting environment and external stylesheets are outside the format. The renderer measures ink with installed fonts, so substitutions can alter spacing. A missing optional renderer leaves a disclosure in warnings. Raster supply proves visible image content, dimensions and file identity. The scientific meaning of a supplied bitmap still calls for human review.

## Refreshing the motifs plan

Run `python3 -B "$ROOT/scripts/catalog_symbols.py" --inspect` using the package root in `$ROOT`. Review `series.starter.json` and save the case-specific plan as `/app/work/motifs.json`. Run the same entry with `--build` for a full pass, including final contract checks. A downstream stage also recomputes prerequisites after a plan edit. Without a plan change the source, gate and artifact checks still apply.

The individual directory flags `--input`, `--work` and `--output` override `--sandbox` independently. Use disjoint directories. The defaults are `/input`, `/app/work` and `/app/output`.
