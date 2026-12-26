import sys; sys.dont_write_bytecode = True
import secrets
import shutil
import tempfile
from contextlib import contextmanager

from pathlib import Path
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
try:
    from test_tideway import plan, rig, snapshot, through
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
        migration = dict(plan(), layout_index=1)
        migration["pages"].append({"title": "Water level falls below the gauge reference",
                                  "notes": "The signed readings share one local datum.",
                                  "chart": {"categories": ["007", "019"], "unit": "cm",
                                            "series": [{"name": "Level", "values": [-2, 4]}]}})
        rig(root, migration, external=True)
        original = snapshot(root / "input")
        result = through(root, 4)[-1]
        out = root / "app/output"
        products = {"fit.pptx", "result.json",
                    "report.md", "details.csv", "exclusions.json", "reproduce.py",
                    "evidence_map.json", "speaker_notes.md"}
        if result["status"] != "completed" or original != snapshot(root / "input"):
            raise AssertionError("The demo did not preserve the estuary sources")
        if not (result["page_count"] == 4 and result["chart_count"] == 1 and result["min_contrast"] >= 4.5):
            raise AssertionError("The measured output differs from the estuary plan")
        for name in products:
            if not (out / name).is_file() or not (out / name).stat().st_size:
                raise AssertionError("Missing evidence file " + name)
        with ZipFile(out / "fit.pptx") as presentation:
            if presentation.testzip() is not None:
                raise AssertionError("The delivered presentation is unreadable")
        print(f"Offline estuary demo: {result['page_count']} slides, {len(products)} verified files")
    if root.exists():
        raise AssertionError("Demo cleanup failed")


if __name__ == "__main__":
    main()
