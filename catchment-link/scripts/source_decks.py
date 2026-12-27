import sys; sys.dont_write_bytecode = True

import argparse
import json
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile
import zlib


def inspect_deck(path):
    """Read only slide and layout names. No extraction or external relationships."""
    with ZipFile(path) as archive:
        budget = 64 << 20

        def xml(part):
            nonlocal budget
            size = archive.getinfo(part).file_size
            budget -= size
            if budget < 0 or size > 8 << 20:
                raise ValueError("Presentation XML exceeds survey limits")
            body = archive.read(part)
            if b"<!DOCTYPE" in body.upper():
                raise ValueError("Unsupported document type")
            return ET.fromstring(body)

        parts = set(archive.namelist())
        slides = [p for p in parts if re.fullmatch(r"ppt/slides/slide\d+\.xml", p)]
        layouts = [p for p in parts if re.fullmatch(r"ppt/slideLayouts/slideLayout\d+\.xml", p)]
        if not slides and not layouts:
            raise ValueError("No presentation parts")
        slides.sort(key=lambda p: int(re.search(r"\d+", p)[0]))
        rels = "ppt/_rels/presentation.xml.rels"
        if rels in parts and "ppt/presentation.xml" in parts:
            links = {r.get("Id"): r.get("Target", "").removeprefix("/ppt/") for r in xml(rels)
                     if r.get("TargetMode") != "External"}
            order = []
            for slide in xml("ppt/presentation.xml").findall(".//{*}sldId"):
                rid = next((v for k, v in slide.attrib.items() if k.endswith("}id")), None)
                part = "ppt/" + links.get(rid, "")
                if part in slides:
                    order.append(part)
            if order:
                slides = order
        titles, names = [], []
        for part in slides:
            root = xml(part)
            content = root.find("{*}cSld")
            label = content.get("name", "") if content is not None else ""
            for shape in root.findall(".//{*}sp"):
                text = "".join(node.text or "" for node in shape.findall(".//{*}t")).strip()
                ph = shape.find(".//{*}ph")
                if text and ph is not None and ph.get("type") in {"title", "ctrTitle"}:
                    label = text
                    break
                label = label or text
            titles.append(label[:512] or None)
        for part in sorted(layouts, key=lambda p: int(re.search(r"\d+", p)[0])):
            root = xml(part)
            content = root.find("{*}cSld")
            label = content.get("name") if content is not None else None
            names.append(label or root.get("matchingName") or root.get("type"))
        return {"slide_titles": titles, "layout_names": names}


def deck_inventory(folder):
    def linked(path):
        return path.is_symlink() or getattr(path, "is_junction", lambda: False)()

    root = Path(folder).absolute()
    result = {}
    if any(linked(p) for p in (root, *root.parents)):
        return result
    for base, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not linked(Path(base) / d))
        for name in sorted(files):
            path = Path(base) / name
            if path.suffix.lower() not in {".pptx", ".potx"} or linked(path) or not path.is_file():
                continue
            key = path.relative_to(root).as_posix()
            try:
                result[key] = inspect_deck(path)
            except (BadZipFile, OSError, RuntimeError, ValueError, ET.ParseError, EOFError, LookupError, zlib.error):
                result[key] = {"warning": "Unable to inspect optional presentation"}
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Print the read-only survey of companion presentations.")
    cli.add_argument("--sandbox", type=Path, default=Path("/"))
    cli.add_argument("--input", type=Path)
    cli.add_argument("--work", type=Path, help="Accepted for shared command lines. No work files are written.")
    cli.add_argument("--output", type=Path, help="The survey writes JSON to stdout only.")
    cli.add_argument("--inspect", action="store_true", help="Survey input presentations (default)")
    args = cli.parse_args()
    print(json.dumps(deck_inventory(args.input or args.sandbox / "input"), allow_nan=False))
