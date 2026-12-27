import sys; sys.dont_write_bytecode = True
import secrets
import tempfile
from contextlib import contextmanager

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
STEPS = ("catalog_symbols", "bind_terms", "tune_roles", "settle_bounds")
ICON = """<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 20 20">
<circle id="dial" cx="10" cy="10" r="9" fill="#087e8b"/>
<path d="M4 9 H16 V12 H4 Z" fill="#ffc65a"/></svg>"""
SERIES = """<svg xmlns="http://www.w3.org/2000/svg" width="460" height="180">
<style>:root{--line:hsl(210, 50%, 40%);--family:serif}
g > rect{stroke:var(--line);stroke-width:1}
text, tspan{font-size:8px;font-family:var(--family)}
g.station text{fill:red} #control{fill:green} [data-role="land"]{fill:khaki}</style>
<g><rect x="10" y="14" width="208" height="62"/>
<text x="58" y="50">Diss. <tspan>Pb</tspan></text></g>
<g class="station"><rect x="241" y="14" width="204" height="62" data-role="land"/>
<text id="control" x="295" y="50">Station 007</text></g>
<line x1="30" y1="112" x2="425" y2="112" stroke="#123456"/>
<text x="30" y="148">Station 019 / COD 0.0 mg/L</text></svg>"""


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def save(path, value):
    path.write_bytes((json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def example(root):
    raw = root / "input"
    raw.mkdir(parents=True)
    (raw / "task.md").write_bytes("Harmonize the river lead monitoring series and draw the estuary process network.".encode())
    (raw / "river.svg").write_bytes(SERIES.encode())
    (raw / "probe.svg").write_bytes(ICON.encode())
    (raw / "terms.csv").write_bytes(b"source,target\nDiss. Pb,Dissolved lead\n")
    save(raw / "style.json", {"font_size": 16, "font_family": "Arial", "corner_radius": 7,
                              "stroke_width": 2, "palette": {"water": "hsl(196, 75%, 35%)"}})
    save(raw / "assets_map.json", {"assets": {"probe": "probe.svg"},
        "bindings": {"Diss. Pb": "probe", "Station 007": "probe"}, "required_counts": {"probe": 3}})
    save(raw / "case.json", {
        "case_id": "DELTA-007",
        "motifs": {"compose": {
            "product": "network.svg", "layout": "row",
            "nodes": [{"id": "up", "label": "River", "asset": "probe"},
                      {"id": "pool", "label": "Wetland"}, {"id": "sea", "label": "Estuary"}],
            "edges": [{"from": "up", "to": "pool", "effect": "flow"},
                      {"from": "pool", "to": "sea", "effect": "inhibition"}]}},
        "output_contract": {"required": ["figure_count", "asset_counts", "all_present"],
                            "required_files": ["river.svg", "network.svg", "report.md", "reproduce.py"]}})


def main():
    with hydrology_sandbox() as folder:
        root = Path(folder) / "monitoring"
        example(root)
        raw, out = root / "input", root / "app/output"
        before = {p.name: digest(p) for p in raw.iterdir()}
        env = dict(os.environ, PYTHONUTF8="1")
        for script in STEPS:
            subprocess.run([sys.executable, "-B", str(SCRIPTS / (script + ".py")), "--sandbox", str(root)],
                           cwd=root, env=env, check=True, timeout=60)
        report = read(out / "result.json")
        if report["status"] != "completed" or not report["all_present"] or report["figure_count"] != 2:
            raise RuntimeError("Figure coverage differs from the contract")
        if report["asset_counts"] != {"probe": 3} or report["replacement_count"] != 1:
            raise RuntimeError("Symbol or terminology counts differ")
        if before != {p.name: digest(p) for p in raw.iterdir()}:
            raise RuntimeError("Source files changed")
        if "Dissolved lead" not in "".join(ET.parse(out / "river.svg").getroot().itertext()):
            raise RuntimeError("Split-run term replacement failed")
        rerun = Path(folder) / "replay"
        shutil.copytree(raw, rerun / "input")
        subprocess.run([sys.executable, "-B", str(out / "reproduce.py"), "--sandbox", str(rerun)],
                       cwd=rerun, env=env, check=True, timeout=120)
        for name in ("river.svg", "network.svg", "details.csv", "report.md"):
            if digest(out / name) != digest(rerun / "app/output" / name):
                raise RuntimeError("Replay mismatch for " + name)
        print("Verified two vector figures, three symbol instances and one term edit with matching replay digests.")


if __name__ == "__main__":
    main()
