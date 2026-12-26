# Harmonize a watershed diagram series and preserve its topology

Harmonize scientific SVG diagrams, reuse multicolor symbols, compose editable flow networks and audit supplied artwork against hydrology terminology and directed connections.

The series can combine an existing monitoring diagram with a new editable network and a figure supplied later by an author. The registry distinguishes a diagram from a reusable probe icon. A node can contain a symbol without becoming a second sampling location. Changes to labels, visual roles and positions are recorded separately so that a changed scientific relationship can be traced to the operation that introduced it.

## Offline use

Use Python 3.9+. Install Pillow and resvg-py for raster validation, measured text bounds, previews and the full offline suite. Provide the declared font locally. Vector inventory and topology checks use the standard library.

Follow [the stage guide](SKILL.md) for a runnable plan and separate stage commands. Use one sandbox per scientific case.

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/qa/stage_probes.py"
python3 -B "$ROOT/walkthrough/verify_demo.py"
python3 -B -m unittest discover -s "$ROOT/tests" -v
```

The six offline synthetic probes in `qa/stage_probes.py` select named adversarial tests from the unit suite. They report `STAGE PROBES: 6/6 passed` when every injection produces the expected response.

The walkthrough generates a lead monitoring diagram and a two-color probe symbol, then composes a river-to-estuary network. It verifies two editable diagrams, three symbol instances and a single terminology change before comparing independent replay digests.

Read [operating notes](NOTES.md) for installation, [stage rules](handbook/stages.md) for scientific limits and [contract handling](handbook/contracts.md) for recovery. The [validation record](SUBMISSION.md) describes local evidence.
