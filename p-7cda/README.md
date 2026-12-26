# Catchment link

A station log, a chemistry database and a backup often describe overlapping fieldwork. This workflow matches the authoritative sources by the full sampling key, checks the backup separately and traces each statistical result to the measurements it used.

The [workflow guide](SKILL.md) gives a working JSON example, the five stages and their review points. Install compatible NumPy and SciPy builds for inference. Matplotlib adds a print-resolution comparison PNG. The [local notes](NOTES.md) cover installation and replay.

## Offline checks

Run from this package directory.

```sh
python3 -B qa/stage_probes.py
python3 -B walkthrough/verify_demo.py
python3 -B -m unittest discover -s tests -v
```

The six offline synthetic probes inject a false exclusion reason, a modified mean, a rewritten joined table, an edited report, a duplicate assay key and a failed parent gate. The run prints `STAGE PROBES: 6/6 passed` when all six checks succeed.

The walkthrough generates station visits, a reverse-order TSV backup and a SQLite assay table. It checks 31 joined samples, 15 complete station pairs and six analyses, then reproduces the evidence in another sandbox. Its synthetic results carry no official hidden-case score.

[Sampling and inference](handbook/stages.md) explains joining and analysis assumptions. [Delivery and recovery](handbook/contracts.md) covers receipts, field mappings, extra computed values and reproducible output.
