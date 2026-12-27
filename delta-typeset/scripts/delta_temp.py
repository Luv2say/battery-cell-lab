import sys; sys.dont_write_bytecode = True

from contextlib import contextmanager, suppress
import os
from pathlib import Path
import tempfile


# Replays unpack the scripts directly into a private run directory under work.
_HERE = Path(__file__).resolve().parent
_PACKAGE = _HERE.parent if _HERE.name == "scripts" else _HERE


def _outside_package(path):
    root = Path(path).resolve()
    return None if root.is_relative_to(_PACKAGE) else root


def _default_temp():
    try:
        # On first use gettempdir() probes environment candidates by writing a file.
        if tempfile.tempdir is None:
            for name in ("TMPDIR", "TEMP", "TMP"):
                value = os.environ.get(name)
                if value and _outside_package(value) is None:
                    return None
        return tempfile.gettempdir()
    except (OSError, RuntimeError, ValueError):
        return None


def temp_roots(work=None, *, shared=False):
    """Resolve paths before any creation, including through junctions and symlinks."""
    if os.name == "nt":
        system = [Path(os.environ[key]) / "Temp" for key in ("LOCALAPPDATA", "SystemRoot")
                  if os.environ.get(key)]
    else:
        system = [Path("/tmp"), Path("/var/tmp")]
    # The queue must use the same path across jobs with different work and TMP.
    choices = [*system, _default_temp(), work] if shared else [_default_temp(), work, *system]
    for candidate in choices:
        if not candidate:
            continue
        try:
            root = _outside_package(candidate)
            if root and root.is_dir() and os.access(root, os.W_OK):
                yield root
        except (OSError, RuntimeError, ValueError):
            continue


def temporary_directory(work=None, prefix="hyd_"):
    for root in temp_roots(work):
        try:
            # ACLs and read-only mounts can still reject an apparently writable path.
            return tempfile.TemporaryDirectory(prefix=prefix, dir=root)
        except OSError:
            continue
    raise PermissionError("No writable temporary directory outside the skill")


@contextmanager
def scratch_area(work=None):
    area = temporary_directory(work)
    try:
        yield Path(area.name)
    except BaseException:
        # A Windows worker can briefly hold its profile after the launcher times out.
        # Preserve the export error so auto/required still handle TimeoutExpired.
        with suppress(OSError):
            area.cleanup()
        raise
    else:
        area.cleanup()
