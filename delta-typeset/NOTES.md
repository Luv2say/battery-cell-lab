# Operating notes for delta-typeset

## Offline environment

Use Python 3.9+ with Pillow, python-pptx, lxml and PyMuPDF. The pipeline and tests operate on local data. No network installation, model or remote service is used. For full acceptance install LibreOffice with Impress and expose `soffice.com` or `soffice.exe` on Windows, or `libreoffice` or `soffice` on Unix. Provide fonts for the station names, Chinese text and scientific symbols.

Run from the package directory with `-B`. Keep `TEMP`, `TMP`, `TMPDIR` and any redirected test logs in the system temporary directory outside the package. Tests create and remove a separate folder for each fixture. If the configured temporary directory resolves inside the package or is unwritable, rendering can use the external work directory. The shared Impress lock stays in a stable system temporary location so concurrent jobs queue on the same file.

```sh
python3 -B walkthrough/verify_demo.py
python3 -B qa/stage_probes.py
python3 -B -m unittest discover -s tests -v
python3 -B -m unittest tests.test_real_templates -v
```

The last command isolates the real template exports already included in discovery. Full acceptance requires actual Impress exports. Fast repair and preview tests use `tests/pdf_fixture.py` to inject controlled PDF changes. Separate tests simulate missing software and timeouts. The ten probes require a clean result with zero skips.

## Working directories and commands

| Directory | Contents |
| --- | --- |
| `/input` | Read-only template, optional case metadata, instructions, source deck, research documents and figures |
| `/app/work` | Digest, starter, approved fit.json, gate files, mounted deck, audit and previews |
| `/app/output` | Published files and result.json |

```sh
ROOT=/skills/weekly-skill
[ -d "$ROOT/scripts" ] || ROOT=/skills/delta-typeset
[ -d "$ROOT/scripts" ] || ROOT=.
python3 -B "$ROOT/scripts/map_frame.py" --inspect
python3 -B "$ROOT/scripts/map_frame.py" --build
```

The block works from `/app` in the container and from the package root. Append `--sandbox case` to each command for a local case. When authoring or resolving ambiguous files, save the approved work plan between inspection and building. An identifiable template and source deck can run without `case.json`. The identifier falls back from `case_id` to `id`, `task_id`, then a deterministic input fingerprint. Malformed JSON blocks the build.

The `--input`, `--work` and `--output` flags override their respective sandbox paths. Keep the directories disjoint. Reuse `ROOT` to repeat the final audit after mounting. Stage 5 aliases stage 4. Supply independently verified fields as described in [contract recovery](handbook/contracts.md).

```sh
python3 -B "$ROOT/scripts/inspect_fit.py" --stage 5 --finalize-values /app/work/contract_values.json
```

Inspection supports an empty input folder and leaves accepted gates and products unchanged. Standalone stage 1 can return zero with a failed intake gate. Read `passed` before proceeding. A failed build or downstream gate returns 2. Intermediate receipts are `partial`. Require `completed`, `all_present` and `contract_valid` for release.

## Rendering limits

Each Impress conversion runs serially with a private profile. `SOFFICE_TIMEOUT` defaults to 90 seconds. Automatic mode falls back to marked wireframes on missing software or initial timeout. The editable deck still undergoes XML checks. Strict mode requires an actual PDF. A failed pixel audit cannot be cleared by switching to a wireframe during repair. The final gate accepts at most two targeted passes and records any failed comparison in the work directory.

Review `warnings`, `preview_limitations`, `title_hierarchy_anomalies` and the checklist in the report. For gradients, patterns and pictures, compare the representative ground with the PDF at each text span. Inspect `inherited_render_warnings` for frozen decorations outside the editable objects. Any editable intersection retains the 4.5 threshold. The pixel test cannot certify labels inside raster images or determine whether the scientific conclusions follow from the original data.
