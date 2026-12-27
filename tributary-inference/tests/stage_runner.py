import sys; sys.dont_write_bytecode = True

"""Run repeated numerical unit-test stages with one numerical library import per suite."""
from contextlib import redirect_stderr, redirect_stdout
from importlib import import_module
from io import StringIO
from pathlib import Path
from subprocess import CompletedProcess


def run_local(root, number, *, binary=False):
    args = ["--sandbox", str(root)]
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    try:
        from scan_columns import STAGES, run_stage
        module, name = STAGES[number - 1]
        stdout, stderr = StringIO(), StringIO()
        code = 0
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                run_stage(number, getattr(import_module(module), name), args)
            except SystemExit as stop:
                code = stop.code
        out, err = stdout.getvalue(), stderr.getvalue()
        return CompletedProcess(args, code, out.encode() if binary else out, err.encode() if binary else err)
    finally:
        sys.path.pop(0)
