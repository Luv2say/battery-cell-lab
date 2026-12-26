import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import contextmanager

from pathlib import Path
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
try:
    from test_estuary import advance, build, snapshot
except ImportError as exc:
    raise RuntimeError("Install the offline demo dependencies in NOTES.md") from exc


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def main():
    with hydrology_sandbox() as folder:
        root = Path(folder)
        build(root, external=True)
        original = snapshot(root / "input")
        result = advance(root, 5)[-1]
        out = root / "app/output"
        products = {"seminar.pptx", "speaker_notes.md", "evidence_map.json", "result.json",
                    "report.md", "details.csv", "exclusions.json", "reproduce.py"}
        if result["status"] != "completed" or original != snapshot(root / "input"):
            raise AssertionError("The demo did not preserve the estuary sources")
        if not (result["duration_seconds"] == 140 and result["pages"][1]["claim"].startswith("COD")):
            raise AssertionError("The measured output differs from the estuary plan")
        for name in products:
            if not (out / name).is_file() or not (out / name).stat().st_size:
                raise AssertionError("Missing evidence file " + name)
        with ZipFile(out / "seminar.pptx") as presentation:
            if presentation.testzip() is not None:
                raise AssertionError("The delivered presentation is unreadable")
        print(f"Offline estuary demo: {result['page_count']} slides, {len(products)} verified files")
    if root.exists():
        raise AssertionError("Demo cleanup failed")


if __name__ == "__main__":
    main()
