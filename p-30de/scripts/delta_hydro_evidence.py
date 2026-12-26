import sys; sys.dont_write_bytecode = True

import hashlib
import json
from pathlib import Path
from uuid import uuid4


def write_replay(ctx, scripts, extras=()):
    """Embed this package's code and the plans used for this run. Keep the original inputs separate."""
    folder = Path(__file__).resolve().parent
    sources = {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.py"))}
    inputs = {}
    for name in sorted(set(extras)):
        if not isinstance(name, str) or not name or Path(name).name != name or name in (".", ".."):
            raise ValueError("Replay inputs must be work filenames")
        source = ctx.work / name
        if source.is_file() and not source.is_symlink():
            inputs[name] = source.read_bytes().hex()
    config = {"expected": ctx.sources, "code": sources, "plans": inputs, "commands": list(scripts)}
    header = "import sys; sys.dont_write_bytecode = True\n\n"
    launcher = header + RUNNER.replace("CONFIG_VALUE", repr(config), 1)
    _replace(ctx.out / "reproduce.py", launcher.encode("utf-8"))


RUNNER = '''import argparse
import hashlib
from pathlib import Path
import subprocess
import secrets
import shutil
from contextlib import contextmanager


@contextmanager
def scratch_area(parent):
    folder = Path(parent) / ("run-" + secrets.token_hex(6))
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


CONFIG = CONFIG_VALUE


def main():
    cli = argparse.ArgumentParser(description="Repeat all stages on a sandbox with the same sources and registered plans")
    cli.add_argument("--sandbox", default="/")
    for flag in ("--input", "--work", "--output"):
        cli.add_argument(flag, type=Path)
    args = cli.parse_args()
    root = Path(args.sandbox).resolve()
    folders = (args.input or root / "input", args.work or root / "app/work", args.output or root / "app/output")
    raw, work, output = (p.resolve() for p in folders)
    for a, b in ((raw, work), (raw, output), (work, output)):
        if a == b or a in b.parents or b in a.parents:
            raise SystemExit("Input, work and output must be disjoint directories")
    if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
           for folder in folders for p in (folder.absolute(), *folder.absolute().parents)):
        raise SystemExit("Sandbox links are not allowed")
    found = {}
    for path in sorted(raw.rglob("*")):
        if path.is_symlink():
            raise SystemExit("Input contains a symbolic link")
        if path.is_file():
            found[path.relative_to(raw).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    if found != CONFIG["expected"]:
        raise SystemExit("Input differs from the accepted snapshot")
    work.mkdir(parents=True, exist_ok=True)
    for name, data in CONFIG["plans"].items():
        dest = work / name
        if dest.is_symlink() or (dest.exists() and dest.read_bytes().hex() != data):
            raise SystemExit("A different work file already exists " + name)
        if not dest.exists():
            dest.write_bytes(bytes.fromhex(data))
    with scratch_area(work) as temp:
        for name, source in CONFIG["code"].items():
            (Path(temp) / name).write_bytes(source.encode("utf-8"))
        for entry in CONFIG["commands"]:
            arguments = [sys.executable, "-B", str(Path(temp) / entry), "--sandbox", str(root),
                         "--input", str(raw), "--work", str(work), "--output", str(output)]
            if entry == CONFIG["commands"][-1] and "computed_values.json" in CONFIG["plans"]:
                arguments.extend(["--finalize-values", str(work / "computed_values.json")])
            result = subprocess.run(arguments)
            if result.returncode:
                raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
'''


def _replace(path, data):
    temp = path.with_name("." + uuid4().hex)
    try:
        temp.write_bytes(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


REPORT_TITLE, REPORT_SCOPE = ('Delta template fit audit', 'The fit checks cover the protected template, slide geometry and the contrast of populated regions. Aspect error is reported as a fraction.')


def research_tables(ctx, payload):
    """Keep every audited scalar addressable, including nested chart series and cell records."""
    import csv
    import io
    def scalars(data, path=""):
        if isinstance(data, dict):
            for key, item in data.items():
                yield from scalars(item, (path + "." + str(key)).lstrip("."))
        elif isinstance(data, list):
            for index, item in enumerate(data, 1):
                yield from scalars(item, f"{path}[{index}]")
        elif data is not None:
            yield path, str(data)

    first = ctx.prior(1)
    rows = first.get("records", payload.get("pages", []))
    excluded = first.get("excluded", payload.get("removed", []))
    files = ["report.md", "details.csv", "exclusions.json"]
    if set(files).intersection(payload["artifacts"]):
        raise ValueError("A product name conflicts with the evidence tables")
    data = io.StringIO(newline="")
    writer = csv.writer(data, lineterminator="\n")
    writer.writerow(["observation_or_page", "field", "value"])
    for index, row in enumerate(rows, 1):
        for field, value in scalars(row):
            writer.writerow([index, field, value])
    limitations = payload.get("preview_limitations") or payload.get("reason")
    warnings = payload.setdefault("warnings", [])
    if limitations and limitations not in warnings:
        warnings.append(limitations)
    report = ["# " + REPORT_TITLE, "", "Case " + str(ctx.case["case_id"]), "", REPORT_SCOPE, "",
              "| Check | Finding |", "| --- | --- |", f"| Audited records or pages | {len(rows)} |",
              f"| Exclusions or removed pages | {len(excluded)} |"]
    for key in ("n", "page_count", "duration_seconds", "render_mode", "min_contrast", "max_aspect_error", "deck"):
        if key in payload and isinstance(payload[key], (int, float, str)):
            report.append(f"| {key.replace('_', ' ').capitalize()} | {payload[key]} |")
    report.extend(["", "## Audited material", "", "| Record | Evidence |", "| --- | --- |"])
    for index, row in enumerate(rows, 1):
        fields = list(scalars(row))
        shown = [(k, v) for k, v in fields if k in ("claim", "title", "x", "series", "value", "min_contrast",
                 "aspect_error", "page", "seconds", "number", "kind", "line", "source_page")]
        label = " · ".join(k + " = " + v for k, v in (shown or fields[:3]))
        report.append(f"| {index} | " + label.replace("|", "\\|").replace("\n", " ") + " |")
    if warnings:
        report.extend(["", "## Review notes", ""] + ["- " + v for _, v in scalars(warnings)])
    report.extend(["", "The detail ledger uses one-based record numbers. The exclusion ledger is a separate JSON list.",
                   "Read the original source material alongside the delivery before interpreting hydrological changes."])
    _replace(ctx.out / files[0], ("\n".join(report) + "\n").encode())
    _replace(ctx.out / files[1], data.getvalue().encode())
    _replace(ctx.out / files[2], (json.dumps(excluded, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())
    payload["artifacts"].extend(files)
    payload.update(report=files[0], details=files[1], exclusions=files[2])


def finalize(ctx, payload, scripts, extras):
    """Filter only current products, then verify required files and fields independently."""
    from delivery_contract import allowed_files, bind_artifacts
    allowed = allowed_files(ctx.case)
    research_tables(ctx, payload)
    sources = {"deck": payload["deck"], "report": payload["report"]}
    if "speaker_notes.md" in payload["artifacts"]:
        sources["notes"] = "speaker_notes.md"
    for name in payload["artifacts"]:
        if name.lower().endswith(".pdf"):
            sources["deck_pdf"] = name
            break
    bind_artifacts(ctx, payload, sources)
    names = list(dict.fromkeys(payload["artifacts"]))
    if "reproduce.py" in names:
        raise ValueError("A product conflicts with the replay script")
    if allowed is None or "reproduce.py" in allowed:
        materials = [name for name in extras + ["computed_values.json"] if name in ctx.pins]
        write_replay(ctx, scripts, materials + payload.get("generated_inputs", []))
        names.append("reproduce.py")
        payload["reproduce"] = "reproduce.py"
    retained = []
    hashes = payload.get("published_sha256", payload.get("artifact_hashes", {}))
    verified = {}
    for name in names:
        if Path(name).name != name or name in ("", ".", "..", "result.json"):
            raise ValueError("Invalid artifact name")
        path = ctx.out / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("Missing current artifact " + name)
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if name in hashes and hashes[name] != actual:
            raise ValueError("Changed artifact " + name)
        if allowed is not None and name not in allowed:
            path.unlink()
        else:
            retained.append(name)
            verified[name] = actual
    payload["verified_before_filter"] = len(names)
    payload["artifacts"] = retained
    for field in ("speaker_notes", "evidence_map", "report", "details", "exclusions"):
        if payload.get(field) not in retained:
            payload.pop(field, None)
    payload["published_sha256"] = verified
    if "artifact_hashes" in payload:
        payload["artifact_hashes"] = dict(verified)
    payload.setdefault("warnings", [])
    return payload


if __name__ == "__main__":
    # Direct execution of a support module defaults to the read-only case survey.
    from map_frame import survey, run_stage
    flags = sys.argv[1:] or ["--help"]
    if not {"--build", "--inspect", "--inspect-only", "--stage"}.intersection(flags):
        flags = ["--inspect", *flags]
    run_stage(1, survey, flags)
