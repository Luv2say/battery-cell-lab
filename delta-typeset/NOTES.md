# Operating notes for delta-typeset

## Offline environment

Use Python 3.9+ with Pillow, python-pptx, lxml and PyMuPDF. The pipeline and tests operate on local data. No network installation, model or remote service is used. For full acceptance install LibreOffice with Impress and expose `soffice.com` or `soffice.exe` on Windows, or `libreoffice` or `soffice` on Unix. Provide fonts for the station names, Chinese text and scientific symbols.

Run from the package directory with `-B`. Keep `TEMP`, `TMP`, `TMPDIR` and any redirected test logs in the system temporary directory outside the package. Tests create and remove a separate folder for each fixture. If the configured temporary directory resolves inside the package or is unwritable, rendering can use the external work directory. The shared Impress lock stays in a stable system temporary location so concurrent jobs queue on the same file.

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
python3 -B -m unittest tests.test_estuary_fit -v
```

The last command isolates the new cases already included in discovery. The acceptance suite runs real exports and deliberately tests both an unavailable renderer and a subprocess timeout. The ten probes require a clean result with zero skips.

## Working directories and commands

| Directory | Contents |
| --- | --- |
| `/input` | Read-only case, instructions, template, optional deck, research documents and figures |
| `/app/work` | Digest, starter, approved fit.json, gate files, mounted deck, audit and previews |
| `/app/output` | Published files and result.json |

```sh
python3 -B scripts/map_frame.py --inspect-only --sandbox case
python3 -B scripts/map_frame.py --build --sandbox case
python3 -B scripts/inspect_fit.py --stage 4 --sandbox case
```

Save the approved work plan between inspection and building. An unambiguous migration can also use the input case alone. The third command repeats the final audit. The individual `--input`, `--work` and `--output` flags override their respective sandbox paths. Keep the directories disjoint. Stage 5 aliases the final gate. See [contract recovery](handbook/contracts.md) for `--finalize-values`.

Inspection supports an empty input folder and leaves accepted gates and products unchanged. Standalone stage 1 can return zero with a failed intake gate. Read `passed` before proceeding. A failed build or downstream gate returns 2. Intermediate receipts are `partial`. Require `completed`, `all_present` and `contract_valid` for release.

## Rendering limits

Each Impress conversion runs serially with a private profile. `SOFFICE_TIMEOUT` defaults to 90 seconds. Automatic mode falls back to marked wireframes on missing software or initial timeout. The editable deck still undergoes XML checks. Strict mode requires an actual PDF. A failed pixel audit cannot be cleared by switching to a wireframe during repair. The final gate accepts at most two targeted passes and records any failed comparison in the work directory.

Review `warnings`, `preview_limitations`, `title_hierarchy_anomalies` and the checklist in the report. The pixel test measures local backgrounds for PDF text spans. It cannot certify labels inside raster images or determine whether the scientific conclusions follow from the original data.
