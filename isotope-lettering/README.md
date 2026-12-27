# Isotope lettering

Correct an estuary sensor label, translate river annotations or remove obsolete text while protecting the data marks. The five JSON gates bind the source inventory, wording, canvas, optical observations and delivery to one case. Start with [SKILL.md](SKILL.md). [NOTES.md](NOTES.md) lists dependencies and exit codes.

The standard single-figure delivery consists of a PNG, an independent label receipt and a result manifest. Editable SVG editions are available for artwork with stable text IDs. Raster placement keeps the direct edit by default. Use `--composite` to opt in to local restoration where permitted. When observations and the resource manifest are absent, local Tesseract can screen the overview. The scoped review checks the text plan and pixel evidence and reports `visual_verified: false`. Copy `readback_template.json` in work to `labels_check.json` for blind per-label readings. Missing observations normally yield `needs_review`. A contract requiring optical verification needs real per-label observations.

## Offline verification

Run these commands from the package directory. The demonstration constructs a nitrate figure and exercises a locally installed optical reader. Six offline synthetic probes inject failures into real command-line stages. They cover ambiguous SVG inputs, lost scientific qualifiers, a redrawn curve, clipping, stale proofs and invalid contract attestations.

```sh
python3 -B qa/stage_probes.py
python3 -B walkthrough/verify_demo.py
python3 -B -m unittest discover -s tests -v
```

Each run builds its own temporary hydrology fixtures and cleans them after execution. The probes reuse named regression cases and are included in the unit-test population. [SUBMISSION.md](SUBMISSION.md) describes their scope and limits.
