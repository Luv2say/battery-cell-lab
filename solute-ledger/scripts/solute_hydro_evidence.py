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
    from index_batches import local_path
    supplements = {name: local_path(ctx.out, name).read_bytes().hex() for name in sorted(ctx.registered)}
    config = {"expected": ctx.sources, "code": sources, "plans": inputs, "commands": list(scripts),
              "supplements": supplements}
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
        if CONFIG["supplements"]:
            sys.path.insert(0, str(temp))
            from index_batches import local_path
            for name, data in CONFIG["supplements"].items():
                dest = local_path(output, name, True)
                if dest.exists() and dest.read_bytes().hex() != data:
                    raise SystemExit("A different supplemental file already exists " + name)
                if not dest.exists():
                    dest.write_bytes(bytes.fromhex(data))
        for entry in CONFIG["commands"]:
            arguments = [sys.executable, "-B", str(Path(temp) / entry), "--sandbox", str(root),
                         "--input", str(raw), "--work", str(work), "--output", str(output)]
            if entry == CONFIG["commands"][-1] and "computed_values.json" in CONFIG["plans"]:
                arguments.extend(["--finalize-values", str(work / "computed_values.json")])
            if entry == CONFIG["commands"][-1] and CONFIG["supplements"]:
                arguments.extend(["--register-artifacts", *CONFIG["supplements"]])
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


def finalize(ctx, payload, scripts, extras):
    """Filter only current products, then verify required files and fields independently."""
    from index_batches import relative_name, local_path, distinct_paths
    contract = ctx.case.get("output_contract", {})
    allowed = None
    if isinstance(contract, dict) and "allowed_files" in contract:
        values = contract["allowed_files"]
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError("allowed_files must be an array of filenames")
        allowed = {relative_name(v.removeprefix("/app/output/")) for v in values}
        if set(ctx.registered) - allowed:
            raise ValueError("A registered artifact is excluded by allowed_files")
    names = list(payload["artifacts"]) + sorted(ctx.registered)
    distinct_paths([*names, "reproduce.py", "result.json"])
    payload["published_sha256"].update(ctx.registered)
    if ctx.registered:
        payload["registered_artifacts"] = sorted(ctx.registered)
    if allowed is None or "reproduce.py" in allowed:
        materials = [name for name in extras + ["computed_values.json"] if name in ctx.pins]
        write_replay(ctx, scripts, materials + payload.get("generated_inputs", []))
        names.append("reproduce.py")
    retained = []
    hashes = payload.get("published_sha256", payload.get("artifact_hashes", {}))
    verified = {}
    for name in names:
        path = local_path(ctx.out, name)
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
    payload["published_sha256"] = verified
    if "artifact_hashes" in payload:
        payload["artifact_hashes"] = dict(verified)
    payload.setdefault("warnings", [])
    return payload


if __name__ == "__main__":
    # Direct execution of a support module defaults to the read-only case survey.
    from index_batches import catalog, run_stage
    flags = sys.argv[1:] or ["--help"]
    if "--build" not in flags:
        flags = ["--inspect", *flags]
    run_stage(1, catalog, flags)
