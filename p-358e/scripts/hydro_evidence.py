import sys; sys.dont_write_bytecode = True

import csv
import hashlib
import json
from pathlib import Path
from uuid import uuid4


def write_replay(ctx, scripts, extras=()):
    """Embed local source and the pinned protocol, excluding the original observations."""
    folder = Path(__file__).resolve().parent
    sources = {p.name: p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.py"))}
    inputs = {}
    for name in sorted(set(extras)):
        if not isinstance(name, str) or not name or Path(name).name != name or name in (".", ".."):
            raise ValueError("Replay material must be a work-area file name.")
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

CONFIG = CONFIG_VALUE


def main():
    cli = argparse.ArgumentParser(description="Repeat this hydrology analysis against an identical input snapshot")
    cli.add_argument("--sandbox", default="/")
    root = Path(cli.parse_args().sandbox).resolve()
    raw, work = root / "input", root / "app/work"
    if any(p.is_symlink() for p in (raw, root / "app", work, root / "app/output")):
        raise SystemExit("Sandbox links are not permitted.")
    found = {}
    for path in sorted(raw.rglob("*")):
        if path.is_symlink():
            raise SystemExit("The input tree contains a link.")
        if path.is_file():
            found[path.relative_to(raw).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    if found != CONFIG["expected"]:
        raise SystemExit("The input snapshot differs from the accepted source.")
    work.mkdir(parents=True, exist_ok=True)
    for name, data in CONFIG["plans"].items():
        dest = work / name
        if dest.is_symlink() or (dest.exists() and dest.read_bytes().hex() != data):
            raise SystemExit("A local plan with different content already exists. " + name)
        if not dest.exists():
            dest.write_bytes(bytes.fromhex(data))
    temp = work / ("replay-" + secrets.token_hex(6))
    temp.mkdir()
    try:
        for name, source in CONFIG["code"].items():
            (Path(temp) / name).write_bytes(source.encode("utf-8"))
        for entry in CONFIG["commands"]:
            command = [sys.executable, "-B", str(Path(temp) / entry), "--sandbox", str(root)]
            if entry == CONFIG["commands"][-1] and "final-values.json" in CONFIG["plans"]:
                command.extend(["--finalize-values", str(work / "final-values.json")])
            result = subprocess.run(command)
            if result.returncode:
                raise SystemExit(result.returncode)
    finally:
        shutil.rmtree(temp, ignore_errors=True)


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
    """Filter only the declared artifacts of this run."""
    contract = ctx.case.get("output_contract", {})
    allowed = None
    if isinstance(contract, dict) and "allowed_files" in contract:
        values = contract["allowed_files"]
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError("allowed_files must be a file name list.")
        allowed = {v.removeprefix("/app/output/") for v in values}
        if any(not v.strip() or v in (".", "..") or ("/" in v and not (v.startswith("figures/") and v.count("/") == 1 and v.endswith(".svg"))) or "\\" in v or ":" in v for v in allowed):
            raise ValueError("Invalid file name in allowed_files.")
    names = list(dict.fromkeys(payload["artifacts"]))
    if "reproduce.py" in names:
        raise ValueError("Reserved replay script name.")
    if allowed is None or "reproduce.py" in allowed:
        write_replay(ctx, scripts, list(extras) + payload.get("generated_inputs", []))
        names.append("reproduce.py")
    retained = []
    hashes = payload.get("published_sha256", payload.get("artifact_hashes", {}))
    verified = {}
    for name in names:
        if (Path(name).name != name and not (name.startswith("figures/") and name.count("/") == 1 and name.endswith(".svg"))) or name in ("", ".", "..", "result.json"):
            raise ValueError("Invalid delivery path.")
        path = ctx.out / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("Missing registered output " + name)
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if name in hashes and hashes[name] != actual:
            raise ValueError("Output bytes changed" + name)
        if allowed is not None and name not in allowed and not (name.startswith("figures/") and "figures/*.svg" in allowed):
            path.unlink()
        else:
            retained.append(name)
            verified[name] = actual
    payload["artifacts"] = retained
    payload["published_sha256"] = verified
    if "artifact_hashes" in payload:
        payload["artifact_hashes"] = dict(verified)
    payload.setdefault("warnings", [])
    return payload


def write_table(path, headers, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)


def plot_study(study, index):
    """An editable point-and-interval plot in measurement or test-statistic units."""
    from html import escape
    proof, order = study["evidence"], study["order"]
    title = f"Study {index} | {order['sheet']} | {order['value']} | n = {study['n']}"
    marks = []
    if order["kind"] in ("groups", "group_compare"):
        for row in proof.get("cells", proof.get("groups", [])):
            marks.append((row.get("label", row.get("level")), row["mean"], row.get("mean95", row.get("ci"))))
        axis = "Group means and 95% intervals"
    elif order["kind"] == "linear":
        marks = list(zip(proof["names"], proof["beta"], proof["beta95"]))
        axis = "OLS estimates and HC3 intervals"
    elif order["kind"] == "risk":
        marks = [("Risk difference", proof["risk_difference"], proof["risk_difference95"])]
        axis = "Exposed minus reference risk"
    elif order["kind"] == "categorical":
        marks = [("Cramer's V", proof.get("cramers_v"), None)]
        axis = "Association strength"
    else:
        marks = [(order["method"], proof.get("estimate"), proof.get("ci"))]
        axis = "Estimate and 95% interval when available"
    marks = [(name, value, bounds) for name, value, bounds in marks if value is not None]
    scale = [0.] + [v for _, estimate, bounds in marks for v in (bounds or [estimate])]
    left, right = min(scale), max(scale)
    span = right - left or 1.
    def pos(value):
        return 200 + (value-left)*465/span
    height = max(166, 122+len(marks)*42)
    chart = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 820 {height}">',
             '<rect width="100%" height="100%" fill="#ffffff"/>',
             '<g fill="#163746" font-family="sans-serif" font-size="14">',
             f'<text x="18" y="26" font-size="17">{escape(title[:82])}</text>',
             f'<text x="18" y="49">{escape(axis)}. Units: {escape(order.get("unit", "see protocol"))}</text>',
             f'<path d="M{pos(0):.3f},62 V{height-36}" stroke="#acc2c8" stroke-dasharray="3 4"/>']
    for i, (name, value, bounds) in enumerate(marks):
        y = 81 + 42*i
        chart.append(f'<text x="18" y="{y+5}">{escape(str(name)[:20])}</text>')
        if bounds:
            a, b = map(pos, bounds)
            chart.append(f'<path d="M{a},{y} H{b} M{a},{y-5} v10 M{b},{y-5} v10" stroke="#056a82" stroke-width="2"/>')
        chart.append(f'<circle cx="{pos(value)}" cy="{y}" r="5" fill="#b04716"/>')
        chart.append(f'<text x="688" y="{y+5}">{value:.6g}</text>')
    if marks:
        chart += [f'<text x="200" y="{height-14}">{left:.6g}</text>',
                  f'<text x="665" text-anchor="end" y="{height-14}">{left+span:.6g}</text>']
    else:
        chart.append('<text x="18" y="100">Insufficient information for an estimate.</text>')
    return ("\n".join(chart + ["</g></svg>"]) + "\n").encode()


def extra_evidence(ctx, record):
    from scan_columns import checked_sources, absent, save_json, check_tails
    raw, cleaned, quality, descr, posthoc = [], [], [], [], []
    tables = list(checked_sources(ctx.raw))
    names = list(dict.fromkeys(name for _, columns, _ in tables for name in columns))
    for sheet, columns, rows in tables:
        profile = record["sheets"][sheet]
        duplicates = {i: group[0] for group in profile["duplicate_sets"] for i in group[1:]}
        for i, row in enumerate(rows, 1):
            raw.append([sheet, i, *[row.get(name, "") for name in names]])
            cleaned.append([sheet, i, *["" if absent(row.get(k, "").strip()) else row[k].strip() for k in names]])
            flags = {k: [] for k in ("missing", "tukey", "modified_z", "mismatch")}
            for key in columns:
                col = profile["columns"][key]
                if i in col["missing"]:
                    flags["missing"].append(key)
                numeric = check_tails(profile["column_roles"][key])
                if i in col["outside"] and numeric:
                    flags["tukey"].append(key)
                if i in col.get("modified_z_outside", []) and numeric:
                    flags["modified_z"].append(key)
                if col["kind"] == "mixed" and i in col["non_numeric"]:
                    flags["mismatch"].append(key)
            quality.append([sheet, i, "|".join(flags["missing"]), duplicates.get(i, ""),
                            "|".join(flags["tukey"]), "|".join(flags["modified_z"]), "|".join(flags["mismatch"])])
        for key, col in profile["columns"].items():
            descr.append([sheet, key, profile["column_roles"][key], len(rows), len(col["missing"]),
                          col["n_numeric"], col.get("mean"), col.get("sd"), col.get("minimum"),
                          *col.get("quartiles", [None]*3), col.get("maximum")])
    files = ["raw_snapshot.csv", "cleaned.csv", "row_quality.csv", "descriptives.csv", "posthoc.csv",
             "assumptions.json", "analysis_evidence.json"]
    write_table(ctx.out/files[0], ["source_table", "source_row", *names], raw)
    write_table(ctx.out/files[1], ["source_table", "source_row", *names], cleaned)
    write_table(ctx.out/files[2], ["sheet", "row", "missing", "duplicate_of", "tukey", "modified_z", "mismatch"], quality)
    write_table(ctx.out/files[3], ["sheet", "column", "role", "n_rows", "missing", "numeric_n", "mean", "sd",
                                   "min", "q1", "median", "q3", "max"], descr)
    assumptions = []
    for i, study in enumerate(record["studies"], 1):
        proof, order = study["evidence"], study["order"]
        assumptions.append({"study": i, "design": order["kind"], "method": record["tests_used"][i-1],
                            "shapiro": [{"group": cell["label"], "test": cell["shapiro"]}
                                        for cell in proof.get("cells", [])], "levene": proof.get("levene"),
                            "reset_2": proof.get("reset2"), "cook_rows": proof.get("flagged"),
                            "expected_counts": proof.get("expected"), "warnings": study["limits"]})
        for pair in proof.get("pairs", []):
            if "left" not in pair:
                continue
            for name, key in (("welch_t", "welch"), ("mann_whitney", "mwu")):
                item = pair.get(key)
                if item:
                    posthoc.append([i, pair["left"], pair["right"], name, item["p"], item["holm"]])
        for pair in proof.get("comparisons", []):
            posthoc.append([i, *pair["levels"], pair["method"], pair["p"], pair["p_holm"]])
        filename = f"figures/study-{i:02d}.svg"
        (ctx.out/filename).parent.mkdir(exist_ok=True)
        (ctx.out/filename).write_bytes(plot_study(study, i))
        files.append(filename)
    write_table(ctx.out/files[4], ["study", "left", "right", "method", "p", "holm_p"], posthoc)
    save_json(ctx.out/files[5], assumptions)
    save_json(ctx.out/files[6], {k: record[k] for k in ("case_id", "sources", "studies", "column_roles",
                                                     "recalculation", "warnings")})
    return files
