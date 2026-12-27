import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import contextmanager

from pathlib import Path
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
try:
    from test_channel import advance, hashes, setup_case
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
        setup_case(root, external=True)
        original = hashes(root / "input")
        result = advance(root, 5)[-1]
        out = root / "app/output"
        products = {"revised.pptx", "content_map.json", "evidence_map.json", "change_log.md", "reproduce.sh", "result.json",
                    "report.md", "details.csv", "exclusions.json", "reproduce.py"}
        if result["status"] != "completed" or original != hashes(root / "input"):
            raise AssertionError("The demo did not preserve the estuary sources")
        if not (result["order"] == [4, 1, 3, 2] and result["removed"] == [5]):
            raise AssertionError("The measured output differs from the estuary plan")
        for name in products:
            if not (out / name).is_file() or not (out / name).stat().st_size:
                raise AssertionError("Missing evidence file " + name)
        with ZipFile(out / "revised.pptx") as presentation:
            if presentation.testzip() is not None:
                raise AssertionError("The delivered presentation is unreadable")
        print(f"Offline estuary demo: {result['page_count']} slides, {len(products)} verified files")
    if root.exists():
        raise AssertionError("Demo cleanup failed")


if __name__ == "__main__":
    main()
