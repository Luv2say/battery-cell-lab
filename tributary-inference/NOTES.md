# Running the four-stage workflow

Use Python 3.9 or newer with compatible NumPy and SciPy builds for the full set of statistical methods. Matplotlib supplies PNG and PDF output and is needed for the complete offline test suite. When Matplotlib is absent, the standard-library renderer can still produce SVG figures.

## Commands and directories

Run from the package directory. Replace `ROOT` with a sandbox containing `input/case.json`, the source tables and any task or dictionary files. Without a sandbox the defaults are `/input`, `/app/work` and `/app/output`. Individual `--input`, `--work` and `--output` flags override those paths independently. Use disjoint directories.

```sh
python -B scripts/scan_columns.py --sandbox ROOT --inspect
python -B scripts/scan_columns.py --sandbox ROOT --build
```

Between these commands, review the digest and `protocol.starter.json`, then save the edited plan as `ROOT/app/work/protocol.json`. This file takes precedence over inline analyses. Put `field_routes.json` in the same work directory for custom result aliases. A basic case without any declared plan can invoke exploratory screening through `--build`. Declare the intended analysis explicitly for a planned comparison.

The four commands below run individual stages. Read the corresponding `app/work/gate-N.json` before running each successor. A standalone fit needs a plan or explicit exploration.

```sh
python -B scripts/scan_columns.py --sandbox ROOT
python -B scripts/fit_protocol.py --sandbox ROOT
python -B scripts/write_findings.py --sandbox ROOT
python -B scripts/recount_source.py --sandbox ROOT
```

## Status and recovery

| Process result | Interpretation |
|---|---|
| Standalone intake returns 0 | A diagnosis is available. Check gate 1 for missing or invalid inputs. |
| Later stage returns 0 | Its gate passed. Interim receipts are partial and verified delivery is completed. |
| Build or later stage returns 2 | Read the failed gate and the receipt. Repair the listed issue and repeat the affected stages. |
| Warnings present | Review sampling and interpretation limits, including individual unavailable questions. |

After a plan edit, repeat the build. After a change to the immutable snapshot, inspect the replacement sources and rebuild. If only external files or typed contract values are missing, see [delivery and recovery](handbook/delivery.md) for the stage 5 commands. The final recount checks accepted artifact hashes and independently reconstructs the analysis. A restored report belongs to the preceding accepted delivery.

Ordinary CSV and TSV files support UTF-8, UTF-8 with BOM and BOM-tagged UTF-16 and UTF-32. SQLite snapshots need a consistent main database file. A standalone replay checks all input fingerprints before running the pinned analysis. See [README.md](README.md) for offline verification commands.
