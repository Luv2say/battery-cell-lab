# Operating notes

## Environment

Use Python 3.9 or newer. Install Pillow for all proofs, resvg-py for SVG sources and a local RapidOCR installation with ONNX Runtime for the optical demo. The demo expects the PP-OCRv6 recognition model in the installed package. PyYAML supports nested resource manifests. A local fallback reads simple declarations. The processing commands never fetch weights. Use a suitable local font for scientific and bilingual glyph coverage.

```sh
python3 -B -m pip install Pillow PyYAML resvg-py rapidocr onnxruntime
```

## Layout and commands

The sandbox contains `input`, `app/work`, `app/environment` and `app/output`. Pass `--sandbox` consistently to use a local sandbox instead of the default root. Source drawings and manifests stay in input, editable plans and observations stay in work. Keep the final canvas and receipts in output.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/survey_art.py"
python3 -B "$ROOT/scripts/lock_phrases.py"
python3 -B "$ROOT/scripts/place_type.py"
python3 -B "$ROOT/scripts/readback_labels.py"
```

Provide the full bitmap candidate after the wording lock. Review the composed proof after placement. If observations are absent and no resource manifest is available, a local Tesseract executable on PATH can screen the overview. Without it, the fallback checks the locked wording and pixel evidence. This is also the scope of `--text-only`. A passing semantic review still reports `visual_verified: false`. The last command checks gate 4 and then gate 5. Use `--stage 5 --finalize-values FILE` for computed fields. The optional `patch_pixels.py` command prepares local crops, composites, surgical repairs and defect prompts.

| Exit | Meaning |
|---|---|
| 0 at intake | The survey ran. Review its digest and gate for missing inputs. |
| 0 at a later stage | The requested stage passed its checks. |
| 2 | The plan, proof, readback, contract or invocation needs correction. |

Run `python3 -B qa/stage_probes.py`, `python3 -B walkthrough/verify_demo.py` and `python3 -B -m unittest discover -s tests -v` from this directory.

## Refreshing the lettering plan

Run `python3 -B "$ROOT/scripts/survey_art.py" --inspect` using the package root in `$ROOT`. Review `lettering.starter.json` and save the case-specific plan as `/app/work/lettering.json`. Run the same entry with `--build` for a full pass, including final contract checks. A downstream stage also recomputes prerequisites after a plan edit. Without a plan change the source, gate and artifact checks still apply.

The individual directory flags `--input`, `--work` and `--output` override `--sandbox` independently. Use disjoint directories. The defaults are `/input`, `/app/work` and `/app/output`.
