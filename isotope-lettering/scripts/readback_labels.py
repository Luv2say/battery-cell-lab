import sys; sys.dont_write_bytecode = True

import argparse
import csv
import shutil
import subprocess
from io import StringIO
from pathlib import Path
from survey_art import (allowed_files, atomic, contract_fields, digest, label_action, load, native_name,
                        read_svg, requested_files, run_stage, save)


def local_reader(ctx, editions, drafts):
    """Read only the single-line regions of a rendered PNG proof."""
    if any(label["box"] is None for edition in editions for label in edition["labels"]):
        raise ValueError("Local line OCR needs label boxes. Supply a VLM reading of the overview for unboxed labels.")
    try:
        from PIL import Image
        import rapidocr
    except ImportError as exc:
        raise ValueError("Local readback requires Pillow, RapidOCR and deployed model weights") from exc
    weights = Path(rapidocr.__file__).parent / "models" / "PP-OCRv6_rec_small.onnx"
    if not weights.is_file():
        raise ValueError("Local PP-OCRv6 weights unavailable. Supply an external readback.")
    reader = rapidocr.RapidOCR(params={"Rec.model_path": str(weights)})
    results = []
    for edition, draft in zip(editions, drafts):
        for label, zoom in zip(edition["labels"], draft["zooms"]):
            if len(label["lines"]) != 1:
                raise ValueError("Multiline labels and erasures require independent visual review")
            with Image.open(ctx.work / zoom["file"]) as frame:
                page = frame.convert("RGBA")
                paper = Image.new("RGB", page.size, "white")
                paper.paste(page, mask=page.getchannel("A"))
            prediction = reader(paper, use_det=False, use_cls=False, use_rec=True)
            if not prediction.txts or len(prediction.txts) != 1:
                raise ValueError("Cannot read one line from the proof for " + label["id"])
            results.append({"product": edition["product"], "id": label["id"],
                            "source": "ocr", "engine": "RapidOCR PP-OCRv6",
                            "preview_sha256": draft["preview_sha256"], "zoom_sha256": zoom["sha256"],
                            "observed_text": prediction.txts[0], "confidence": float(prediction.scores[0])})
    return {"checks": results}


def equivalent(text):
    if not isinstance(text, str):
        return None
    text = text.replace("µ", "μ").replace("℃", "°C").replace("−", "-")
    return " ".join(text.translate(str.maketrans("：（），", ":(),")).split())


def tesseract_screen(work, drafts):
    """Read each pinned overview once, without using target strings to guide recognition."""
    executable = shutil.which("tesseract")
    if not executable:
        return []
    screens = []
    for draft in drafts:
        try:
            proc = subprocess.run([executable, str(work / draft["preview"]), "stdout", "--psm", "11"],
                                  capture_output=True, timeout=20,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired):
            continue
        text = proc.stdout.decode("utf-8", errors="replace").strip()
        if not proc.returncode and text:
            screens.append({"product": draft["product"], "preview_sha256": draft["preview_sha256"],
                            "engine": "Tesseract", "text": text})
    return screens


def _verify_locked_targets(editions, drafts):
    checks = []
    for edition, draft in zip(editions, drafts):
        ids = [row["id"] for row in edition["labels"]]
        if not ids or ids != [row["id"] for row in draft["audit"]["labels"]]:
            raise ValueError("The pixel audit does not cover the locked labels")
        for label, zoom in zip(edition["labels"], draft["zooms"]):
            target, lines = label["after"], label["lines"]
            if (len(lines) > 2 or label["joiner"].join(lines) != target
                    or any(atom not in target for atom in label.get("protect", []) + label.get("protected", []))):
                raise ValueError("The locked wording and layout differ for " + label["id"])
            checks.append({"product": edition["product"], "id": label["id"],
                           "preview_sha256": draft["preview_sha256"], "zoom_sha256": zoom["sha256"],
                           "semantic_verified": True, "visual_verified": False})
    return checks


def semantic_review(ctx, editions, drafts, warnings, screen):
    """Check the frozen text, proof association and pixel coverage, independently of optical claims."""
    checks = _verify_locked_targets(editions, drafts)
    screens = tesseract_screen(ctx.work, drafts) if screen else []
    warnings.append({"code": "SEMANTIC_PIXEL_REVIEW",
                     "reason": "Checks cover the locked text, proof bindings and pixel audit. "
                               "Individual glyphs and erasures have no independent visual confirmation."})
    result = label_receipt(editions, drafts, checks, warnings, "tesseract" if screens else "text_only")
    if screens:
        result["ocr_screening"] = screens
    return result


def label_receipt(editions, drafts, checks, warnings, status):
    """Summarize observations in source order, retaining failed and unread labels."""
    by_key = {(row["product"], row["id"]): row for row in checks}
    ordered, absent = [], []
    semantic = status in ("text_only", "tesseract")
    blocking = [dict(defect, product=draft["product"]) for draft in drafts
                for defect in draft["audit"].get("pixel_defects", [])]
    by_label = {}
    for defect in blocking:
        if "id" in defect:
            by_label.setdefault((defect["product"], defect["id"]), []).append(defect)
    for edition in editions:
        absent.extend(dict(row, product=edition["product"]) for row in edition.get("not_in_figure", []))
        for label in edition["labels"]:
            key = edition["product"], label["id"]
            item = dict(by_key[key])
            defects = by_label.get(key, [])
            item["pixel_audit_passed"] = not defects
            if defects:
                item.update(pixel_defects=defects, visual_verified=False)
            passed = not defects and (item["semantic_verified"] if semantic else item["visual_verified"])
            ordered.append({**item, "action": label_action(label), "before": label["before"], "after": label["after"],
                            "expected_text": label["after"], "box": label["box"],
                            "scenario": edition["scenario"], "target_language": edition["language"],
                            "verified": passed})
    verified = sum(row["verified"] for row in ordered)
    complete = bool(ordered) and verified == len(ordered) and not blocking
    scenarios = {row["scenario"] for row in ordered}
    languages = {row["target_language"] for row in ordered}
    audits = {draft["product"]: draft["audit"] for draft in drafts}
    protected = list(dict.fromkeys(term for edition in editions for term in edition.get("protected_terms", ())))
    scope = "semantic_and_pixel" if semantic else "visual_readback"
    return {"scenario": next(iter(scenarios)) if len(scenarios) == 1 else "mixed",
            "target_language": next(iter(languages)) if len(languages) == 1 else "mixed",
            "protected_terms": protected,
            "verification_scope": scope, "blocking_defects": blocking,
            "all_verified": complete, "visual_verified": complete and not semantic, "total_labels": len(ordered),
            "verified_count": verified, "verified_labels": verified, "readback_status": status,
            "pixel_audit": drafts[0]["audit"] if len(drafts) == 1 else audits,
            "labels": ordered, "checks": ordered, "not_in_figure": absent, "warnings": warnings}


def observation_rows(proof):
    """Accept lists and keyed records. Never use desired text as a reading."""
    defaults = {}
    if isinstance(proof, dict):
        for key in ("checks", "labels", "rows"):
            if key in proof:
                defaults = {k: proof[k] for k in ("product", "source", "engine", "preview_sha256", "zoom_sha256")
                            if k in proof}
                proof = proof[key]
                break
    if isinstance(proof, dict):
        if "id" in proof or "label_id" in proof:
            proof = [proof]
        else:
            proof = [dict({"id": key}, **(row if isinstance(row, dict) else {"observed_text": row}))
                     for key, row in proof.items()]
    if not isinstance(proof, list):
        return []
    rows = []
    for value in proof:
        row = {**defaults, **value} if isinstance(value, dict) else {}
        for field, aliases in (("id", ("label_id",)), ("engine", ("reader",)),
                               ("observed_text", ("observed", "actual_text", "text", "readback"))):
            if field not in row:
                for name in aliases:
                    if name in row:
                        row[field] = row[name]
                        break
        rows.append(row)
    return rows


def read_observations(ctx, editions, drafts, warnings, text_only):
    """Omitted observations permit a scoped audit. Supplied evidence is always evaluated."""
    paths = [ctx.work / name for name in ("labels_check.json", "readback.json")]
    present = [p for p in paths if p.is_file() and not p.is_symlink()]
    if present:
        path = max(present, key=lambda p: p.stat().st_mtime_ns)
        if len(present) > 1:
            warnings.append({"code": "MULTIPLE_READBACK_FILES", "reason": "Using newest observations in " + path.name})
        ctx.pin(path.name)
        try:
            return observation_rows(load(path))
        except (OSError, ValueError) as exc:
            warnings.append({"code": "INVALID_READBACK", "reason": str(exc)})
            return []
    if text_only:
        return None
    mode = ctx.case.get("readback", "external")
    if mode == "rapidocr":
        try:
            proof = local_reader(ctx, editions, drafts)
        except Exception as exc:
            # Optional OCR backends can fail while loading native libraries or model weights.
            warnings.append({"code": "OCR_UNAVAILABLE", "reason": str(exc)})
        else:
            save(paths[0], proof)
            ctx.pin(paths[0].name)
            return observation_rows(proof)
    elif mode not in ("external", None):
        warnings.append({"code": "READER_UNAVAILABLE", "reason": "No local adapter for the requested reader."})
    return None


def verify_observation(key, proof, obs, warnings):
    target, preview, zoom = proof
    item = {"product": key[0], "id": key[1], "visual_verified": False,
            "preview_sha256": preview, "zoom_sha256": zoom}

    def reject(code, reason, **details):
        item["reason"] = code
        warnings.append({"product": key[0], "id": key[1], "code": code, "reason": reason, **details})
        return item

    if not obs:
        return reject("MISSING_READBACK", "No unambiguous observation for this label.")
    for name in ("source", "engine", "observed_text"):
        if isinstance(obs.get(name), str):
            item[name] = obs[name]
    if type(obs.get("erased")) is bool:
        item["erased"] = obs["erased"]
    if type(obs.get("confidence")) in (int, float) and 0 <= obs["confidence"] <= 1:
        item["confidence"] = obs["confidence"]
    fields = ("preview_sha256", "zoom_sha256")
    missing = [name for name in fields if name not in obs]
    if missing:
        item["inferred_hashes"] = missing
    stale = {name: obs[name] for name in fields if name in obs and obs[name] != item[name]}
    failed_erasure = not target and item.get("erased") is False
    if stale:
        item["supplied_hashes"] = stale
        reject("STALE_READBACK_HASH", "Reading refers to a different proof. Review the current view.",
               fields=list(stale))
        if not failed_erasure:
            return item
    if failed_erasure:
        return reject("LABEL_READBACK_MISMATCH", "The reader still sees marks at the deletion target.",
                      expected_text="", observed_text=item.get("observed_text", ""))
    if obs.get("not_in_figure") is True:
        return reject("INVALID_ABSENCE_CLAIM", "A reading cannot remove a locked label.")
    source, engine = item.get("source", "").lower(), item.get("engine", "").strip()
    if (source not in ("vlm", "ocr") or len(engine) < 2
            or engine.lower() in {"none", "unknown", "manual", "self", "vlm", "ocr", "n/a", "dom", "generic", "vision"}):
        return reject("UNATTRIBUTED_READBACK", "Reading retained without a specific OCR or vision engine.")
    score = obs.get("confidence", 1)
    if type(score) not in (int, float) or not 0.8 <= score <= 1:
        return reject("LOW_READBACK_CONFIDENCE", "Invalid or insufficient recognition confidence.")
    if target:
        seen = item.get("observed_text")
        matched = (isinstance(seen, str) and obs.get("erased", False) is False
                   and equivalent(seen) == equivalent(target))
        item["exact_text_match"] = seen == target
    else:
        seen = obs.get("observed_text", "")
        matched = item.get("erased") is True and seen == ""
    if not matched:
        return reject("LABEL_READBACK_MISMATCH", "The independent reading differs from the locked label.",
                      expected_text=target, observed_text=item.get("observed_text", ""))
    if score < 0.9:
        warnings.append({"product": key[0], "id": key[1], "confidence": score,
                         "code": "CHECK_CONFIDENCE", "reason": "Readback matched with reduced confidence."})
    if target and seen != target:
        warnings.append({"product": key[0], "id": key[1], "code": "CHECK_GLYPHS",
                         "reason": "Reading matches after normalization only. Inspect the original characters."})
    item["visual_verified"] = True
    return item


def readback(ctx, prior, *, text_only=False):
    """Validate the actual proof, then disclose absent, stale or mismatched readings per label."""
    plan = ctx.prior(2)
    editions, drafts = plan["editions"], prior["drafts"]
    if len(editions) != len(drafts):
        raise ValueError("Edition and draft counts differ")
    expected, absent = {}, {}
    for edition, draft in zip(editions, drafts):
        if (edition["product"] != draft["product"] or
                digest(ctx.work / draft["preview"]) != draft["preview_sha256"] or
                digest(ctx.work / draft["file"]) != draft["sha256"]):
            raise ValueError("The artwork and proof are not paired")
        if len(edition["labels"]) != len(draft["zooms"]):
            raise ValueError("The number of proof views differs from the label count")
        for omitted in edition.get("not_in_figure", []):
            absent[(edition["product"], omitted["id"])] = draft["preview_sha256"]
        for row, zoom in zip(edition["labels"], draft["zooms"]):
            if row["box"] is None:
                valid_view = (zoom["scale"] == 1 and zoom["pixel_box"] is None
                              and zoom["file"] == draft["preview"] and zoom["sha256"] == draft["preview_sha256"])
            else:
                valid_view = (zoom["scale"] == 3 and zoom["pixel_box"] == row["box"]
                              and digest(ctx.work / zoom["file"]) == zoom["sha256"])
            if zoom["id"] != row["id"] or not valid_view:
                raise ValueError("A proof view changed or is out of order")
            expected[(edition["product"], row["id"])] = (row["after"], draft["preview_sha256"], zoom["sha256"])
    inventory = ctx.prior(1)
    warnings = list(inventory.get("warnings", []))
    warnings.extend(plan.get("warnings", []))
    warnings.extend(dict(warning, product=draft["product"]) for draft in drafts
                    for warning in draft["audit"].get("warnings", []))
    # A missing reader in the resource inventory does not waive visual review.
    fields = contract_fields(ctx.case.get("output_contract"))
    for key, expected_value in (("verification_scope", "semantic_and_pixel"),
                                ("readback_status", "text_only"), ("text_only", True)):
        rule = fields.get(key)
        if isinstance(rule, dict) and rule.get("const", rule.get("value")) == expected_value:
            text_only = True
    rows = read_observations(ctx, editions, drafts, warnings, text_only)
    if rows is None:
        result = semantic_review(ctx, editions, drafts, warnings,
                                 screen=not text_only and not inventory["resource_manifest"])
        result["text_only"] = text_only
        return result
    supplied = {}
    for row in rows:
        product = row.get("product", editions[0]["product"] if len(editions) == 1 else None)
        label_id = row.get("id")
        if not isinstance(product, str) or not isinstance(label_id, str):
            warnings.append({"code": "UNBOUND_READBACK", "reason": "Specify a label ID and edition for this reading."})
            continue
        key = product, label_id
        if key in absent and row.get("not_in_figure") is True and not row.get("observed_text"):
            continue
        if key not in expected or key in supplied:
            warnings.append({"code": "UNBOUND_READBACK", "product": product, "id": label_id,
                             "reason": "Unknown or duplicate observation. Check the edition and ID."})
            if key in supplied:
                supplied[key] = None
            continue
        supplied[key] = row
    checked = [verify_observation(key, proof, supplied.get(key), warnings) for key, proof in expected.items()]
    status = "verified" if all(row["visual_verified"] for row in checked) else "mismatch"
    return dict(label_receipt(editions, drafts, checked, warnings, status), text_only=False)


def publish(ctx, prior):
    """Recheck vector text, file fingerprints and output restrictions."""
    editions = ctx.prior(2)["editions"]
    drafts = ctx.prior(3)["drafts"]
    products = []
    pending = {}
    for edition, draft in zip(editions, drafts):
        product = edition["product"]
        if (Path(product).name != product or product != draft["product"]
                or product in pending or Path(product).suffix.lower() not in (".svg", ".png", ".jpg", ".jpeg")):
            raise ValueError("The product path or edition does not match")
        path = ctx.work / draft["file"]
        if digest(path) != draft["sha256"]:
            raise ValueError("The approved product changed")
        if path.suffix.lower() == ".svg":
            root = read_svg(path)
            texts = {n.get("id"): "".join(n.itertext()) for n in root.iter()
                     if n.tag.split("}")[-1] == "text" and n.get("id")}
            original = ctx.prior(1)["assets"][edition["source"]]["labels"]
            expected = {**original, **{r["id"]: r["after"] for r in edition["labels"]}}
            if texts != expected:
                raise ValueError("The SVG lettering differs from the authorized changes")
        pending[product] = path
        products.append({"name": product, "source": edition["source"], "sha256": draft["sha256"],
                         "language": edition["language"], "scene": edition["scene"], "audit": draft["audit"]})
    receipt = native_name(ctx.case, "labels_check", "labels_check.json")
    if receipt.casefold() == "exclusions.json":
        raise ValueError("The label receipt collides with exclusions.json")
    requested = requested_files(ctx.case) | (allowed_files(ctx.case) or set())
    supplements = sorted(requested & {"report.md", "details.csv", "exclusions.json"})
    names = list(pending) + [receipt] + supplements
    extra = {p.name for p in ctx.out.iterdir()} - set(names) - {"result.json"} - ({"reproduce.py"} & requested)
    if extra:
        raise ValueError("Unregistered files in the output directory: " + ", ".join(sorted(extra)))
    for name, path in pending.items():
        atomic(ctx.out / name, path.read_bytes())
        if digest(ctx.out / name) != digest(path):
            raise ValueError("The delivered file differs from its draft")
    save(ctx.out / receipt, {"case_id": ctx.case["case_id"], **prior})
    if supplements:
        write_supplements(ctx, prior, products, editions, supplements)
    return {"artifacts": names, "products": products, "figure": products[0]["name"],
            "labels_check": receipt, **prior}


def write_supplements(ctx, prior, products, editions, requested):
    if "exclusions.json" in requested:
        save(ctx.out / "exclusions.json", prior["not_in_figure"])
    stream = StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(["product", "id", "before", "after", "observed_text", "engine", "zoom_sha256"])
    scope = ("Locked wording and pixel checks" if prior["verification_scope"] == "semantic_and_pixel"
             else "Independent visual readings")
    report = ["# Estuary figure lettering", "",
              f"The audit covered {len(products)} figures. {scope} passed for "
              f"{prior['verified_labels']} of {len(prior['checks'])} label targets.",
              "", "| Figure | Label | Original | Target | Observation | Reader |", "|---|---|---|---|---|---|"]
    truth = {(ed["product"], row["id"]): row for ed in editions for row in ed["labels"]}
    for row in prior["checks"]:
        label = truth[row["product"], row["id"]]
        observed = row.get("observed_text") or ("Erased" if row.get("erased") else "Unverified")
        values = [row["product"], row["id"], label["before"], label["after"] or "Erase",
                  observed, row.get("engine", "Unavailable")]
        writer.writerow(values + [row["zoom_sha256"]])
        report.append("| " + " | ".join(v.replace("|", r"\|").replace("\n", "<br>") for v in values) + " |")
    report.extend(["", "## Protected background", ""])
    for product in products:
        audit = product["audit"]
        corr, color = (format(v, ".4f") if v is not None else "unavailable"
                       for v in (audit["structure_correlation"], audit["color_cos"]))
        report.append(f"- {product['name']} retained {audit['protected_pixels']} protected pixels. "
                      f"Structural correlation was {corr} and color cosine was {color}.")
    for defect in prior.get("blocking_defects", []):
        where = defect["product"] + (" / " + defect["id"] if "id" in defect else "")
        report.append(f"- {where} · {defect['code']} — {defect['reason']}")
    report.extend("- " + warning["reason"] for warning in prior["warnings"])
    if "report.md" in requested:
        atomic(ctx.out / "report.md", ("\n".join(report) + "\n").encode())
    if "details.csv" in requested:
        atomic(ctx.out / "details.csv", stream.getvalue().encode())


def text_readback(ctx, prior):
    """Validate label targets and proof bindings without claiming optical recognition."""
    return readback(ctx, prior, text_only=True)


def main():
    parser = argparse.ArgumentParser(description="Verify the proof once and deliver the approved editions.")
    from survey_art import add_paths, path_arguments
    add_paths(parser)
    parser.add_argument("--sandbox", default="/", help="Root containing input and app")
    parser.add_argument("--stage", type=int, choices=(4, 5), help="Run a single gate with its predecessors checked")
    parser.add_argument("--text-only", action="store_true", help="Record unverified optical readback explicitly")
    parser.add_argument("--finalize-values", metavar="FILE", help="Computed contract values for the final receipt")
    options = parser.parse_args()
    arguments = path_arguments(options)
    if options.text_only:
        arguments.append("--text-only")
    if options.stage in (None, 4):
        run_stage(4, text_readback if options.text_only else readback, arguments)
    if options.stage in (None, 5):
        if options.finalize_values:
            arguments.extend(["--finalize-values", options.finalize_values])
        run_stage(5, publish, arguments)


if __name__ == "__main__":
    main()
