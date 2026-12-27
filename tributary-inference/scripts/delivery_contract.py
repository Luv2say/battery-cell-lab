import sys; sys.dont_write_bytecode = True

"""Interpret result fields and bind file roles to verified products before publication."""
from pathlib import Path
import re
from uuid import uuid4


_ROLES = {
    "png": ("png", "figure_png", "plot_png", "chart_png", "figure_path"),
    "svg": ("svg", "figure_svg", "plot_svg", "chart_svg"),
    "pdf": ("pdf", "figure_pdf", "plot_pdf", "chart_pdf"),
    "caption": ("caption", "caption_md", "caption_txt", "caption_path"),
    "report": ("report", "report_md", "report_path", "summary", "summary_md"),
    "stats_json": ("stats_json", "estimates", "results", "results_json", "estimates_json", "statistics", "stats"),
    "deck": ("deck", "pptx", "output_pptx", "revised_deck", "adapted_deck", "presentation",
             "slide_deck", "rebuilt_deck", "output_file"),
    "deck_pdf": ("deck_pdf", "presentation_pdf"),
    "notes": ("notes", "speaker_notes", "speaker_notes_md", "notes_md"),
    "cleaned": ("cleaned", "cleaned_data", "cleaned_csv"),
}
_ALIAS = {alias: role for role, names in _ROLES.items() for alias in names}
_FILE_KEYS = ("path", "filename", "file", "output_path")
_SECTIONS = ("required_outputs", "required_files", "files", "artifacts", "output_filename")
_META = {"type", "properties", "required", "fields", "required_fields", "allowed_files",
         "result_json", "title", "description", "version", "additionalProperties", "$schema",
         "$id", "$defs", "definitions", "examples", *_SECTIONS}
_TYPES = {"string", "integer", "number", "boolean", "array", "object", "null"}
_PATH_TYPES = {"file", "path", "filepath", "file_path", "filename", "artifact", "image",
               "png", "svg", "pdf", "pptx", "markdown", "md", "txt", "csv", "json"}


def _name(value, *, wildcard=False):
    name = value.removeprefix("/app/output/")
    if wildcard and name == "figures/*.svg":
        return name
    if (not name.strip() or name != name.strip() or name in (".", "..")
            or any(c in name for c in "\\:*?\x00")
            or ("/" in name and not re.fullmatch(r"figures/[\w-]+\.svg", name))):
        raise ValueError("A contract path must stay within the output directory")
    return name


def _looks_like_file(value):
    return isinstance(value, str) and Path(value).suffix.lower() in {
        ".png", ".svg", ".pdf", ".pptx", ".md", ".txt", ".csv", ".tsv", ".json", ".xlsx", ".py"}


def _rule(spec):
    if isinstance(spec, str):
        if _looks_like_file(spec):
            return {"type": "string", "value": _name(spec)}
        spec = {"type": spec} if spec in _TYPES | _PATH_TYPES else {}
    rule = dict(spec) if isinstance(spec, dict) else {}
    if rule.get("optional") is True:
        rule["required"] = False
    if isinstance(rule.get("type"), str) and rule["type"] in _PATH_TYPES:
        rule["type"] = "string"
    # Some descriptor templates leave 'value' empty until publication.
    if rule.get("value") in (None, ""):
        rule.pop("value", None)
    for key in ("value", "const", *_FILE_KEYS):
        if _looks_like_file(rule.get(key)):
            value = _name(rule[key])
            if key in _FILE_KEYS:
                rule.pop(key)
                rule.setdefault("value", value)
            else:
                rule[key] = value
    return rule


def contract_fields(spec):
    """Normalize flat fields, descriptors and required JSON Schema properties."""
    if isinstance(spec, str):
        return {spec: {}}
    if isinstance(spec, list):
        fields = {}
        for item in spec:
            if isinstance(item, str):
                fields[item] = {}
            elif isinstance(item, dict) and isinstance(item.get("name"), str):
                fields[item["name"]] = _rule(item)
        return fields
    if not isinstance(spec, dict):
        return {}
    fields = {}
    for key in ("result_json", "required", "required_fields"):
        fields.update(contract_fields(spec.get(key)))
    extra = spec.get("fields", {})
    if isinstance(extra, dict):
        fields.update({k: _rule(v) for k, v in extra.items()})
    else:
        fields.update(contract_fields(extra))
    props = spec.get("properties", {})
    if not isinstance(props, dict):
        raise ValueError("Contract properties must form an object")
    for key, value in props.items():
        if key in fields or "required" not in spec:
            fields[key] = _rule(value)
    fields.update({k: _rule(v) for k, v in spec.items() if k not in _META})
    return fields


requirements = contract_fields


def case_fields(case):
    fields = contract_fields(case.get("required_fields"))
    fields.update(contract_fields(case.get("output_contract")))
    return fields


def _sections(case):
    yield case
    spec = case.get("output_contract")
    while isinstance(spec, dict):
        yield spec
        spec = spec.get("result_json")


def allowed_files(case):
    for section in _sections(case):
        if "allowed_files" in section:
            names = section["allowed_files"]
            if not isinstance(names, list) or not all(isinstance(v, str) for v in names):
                raise ValueError("allowed_files must be an array of filenames")
            return {_name(v, wildcard=True) for v in names} | {"result.json"}
    return None


def _files(value, role=None):
    """Yield (role, path) pairs, distinguishing role maps from file descriptors."""
    if isinstance(value, str):
        yield role, _name(value)
    elif isinstance(value, list):
        for item in value:
            yield from _files(item)
    elif isinstance(value, dict):
        if value.get("required") is False or value.get("optional") is True:
            return
        for key in (*_FILE_KEYS, "value", "name"):
            if isinstance(value.get(key), str):
                yield value.get("role", role or value.get("name")), _name(value[key])
                return
        if role and "." in role:
            yield None, _name(role)
        elif "type" not in value:
            for key, item in value.items():
                yield from _files(item, key)
    elif role and value is True:
        yield None, _name(role)
    elif value is not False and value is not None:
        raise ValueError("Invalid required artifact declaration")


def _declared(case):
    for section in _sections(case):
        for key in (("required_outputs", "required_files") if section is case else _SECTIONS):
            yield from _files(section.get(key, []))


def _target(rule):
    return next((rule[k] for k in ("value", "const") if _looks_like_file(rule.get(k))), None)


def requested_files(case):
    names = {name for _, name in _declared(case)}
    for rule in case_fields(case).values():
        if rule.get("required") is not False and _target(rule):
            names.add(_target(rule))
    return names


def _role(field, target, sources):
    key = str(field or "").casefold()
    if key in ("figure", "plot", "chart"):
        if target:
            return Path(target).suffix[1:].lower()
        return "png" if sources.get("png") else "svg"
    if key == "pdf" and "deck" in sources:
        return "deck_pdf"
    if key in _ALIAS or key in sources:
        return _ALIAS.get(key, key)
    if target:
        if Path(target).suffix.lower() in (".txt", ".md"):
            tokens = set(re.split(r"[\W_]+", Path(target).stem.lower()))
            matches = {_ALIAS[word] for word in tokens & {"notes", "report", "summary", "caption"}}
            if len(matches) == 1:
                return matches.pop()
        # Binary products have an unambiguous format even if a file list omits the role.
        ext = Path(target).suffix.lower()
        if ext == ".pptx":
            return "deck"
        if ext == ".pdf" and "deck" in sources:
            return "deck_pdf"
        if ext in (".png", ".svg", ".pdf"):
            return ext[1:]
    return None


def inferred_role(name):
    """Only infer content for required file lists, preserving literal output_filename contracts."""
    stem, ext = Path(name).stem.casefold(), Path(name).suffix.casefold()
    if ext == ".json":
        if stem in {"quality_report", "evidence", "analysis_evidence"}:
            return "evidence"
        if stem.startswith("assumptions"):
            return "assumptions"
    if ext == ".csv":
        for token, role in (("posthoc", "posthoc"), ("quality", "quality"), ("clean", "cleaned"),
                            ("desc", "descriptives"), ("raw", "raw")):
            if token in stem:
                return role
    if ext == ".md" and any(word in stem for word in ("report", "analysis", "summary")):
        return "report"
    if ext == ".py":
        return "reproduce"
    if ext in (".svg", ".png", ".pdf"):
        return ext[1:]
    return None


def _compatible(source, target):
    a, b = Path(source).suffix.lower(), Path(target).suffix.lower()
    return a == b or {a, b} == {".txt", ".md"}


def bind_artifacts(ctx, payload, sources):
    """Bind only files produced in this run. The publisher hashes and filters the copies too."""
    fields = case_fields(ctx.case)
    allowed = allowed_files(ctx.case)
    products = payload["artifacts"]
    originals = set(products)
    copies = {}

    def publish(source, name):
        if name == source or copies.get(name) == source:
            return
        if name in products or name in ("result.json", "reproduce.py"):
            raise ValueError("Contract filename conflicts with another product " + name)
        if not _compatible(source, name):
            raise ValueError("Contract format does not match generated file " + name)
        path, dest = ctx.out / source, ctx.out / _name(name)
        if (source not in originals or not path.is_file() or path.resolve() != path
                or ctx.out not in path.parents or dest.resolve() != dest or dest.is_symlink()):
            raise ValueError("Unsafe or missing delivery source for " + name)
        dest.parent.mkdir(exist_ok=True)
        temp = dest.with_name("." + uuid4().hex)
        try:
            with temp.open("xb") as stream:
                stream.write(path.read_bytes())
            temp.replace(dest)
        finally:
            temp.unlink(missing_ok=True)
        products.append(name)
        copies[name] = source

    bindings = getattr(ctx, "plan", ctx.case).get("file_bindings", {})
    if not isinstance(bindings, dict):
        raise ValueError("file_bindings must map destination filenames to products.")
    for target, choice in bindings.items():
        if not isinstance(choice, str):
            raise ValueError("Invalid file binding for " + target)
        if target in sources and _looks_like_file(choice):
            target, choice = choice, target
        target = _name(target)
        source = choice if choice in originals else sources.get(_ALIAS.get(choice, choice))
        if not source:
            raise ValueError("Unknown file binding source " + choice)
        publish(source, target)
    required_names = {name for section in _sections(ctx.case)
                      for _, name in _files(section.get("required_files", []))}
    for field, target in _declared(ctx.case):
        if target in originals or target in copies:
            continue
        role = _role(field or Path(target).stem, target, sources)
        if target in required_names and (not role or not sources.get(role)
                                         or not _compatible(sources[role], target)):
            role = inferred_role(target) or role
        if sources.get(role) and _compatible(sources[role], target):
            publish(sources[role], target)
    # An allowlist may be the only place specifying a custom deck or image name.
    # Do not invent mandatory artifacts from permissions or duplicate a role
    # when its canonical file is already allowed.
    for target in sorted((allowed or set()) - originals - {"result.json", "figures/*.svg"}):
        role = _role(Path(target).stem, target, sources)
        source = sources.get(role)
        if (source and source not in allowed and target not in copies and _compatible(source, target)
                and not any(_target(spec) == target for spec in fields.values())):
            publish(source, target)
    for field, rule in fields.items():
        target = _target(rule)
        kind = rule.get("type", "string")
        if not (kind == "string" or isinstance(kind, list) and "string" in kind):
            continue
        if field in payload and payload[field] is not None and (
                not isinstance(payload[field], str) or payload[field] not in originals):
            continue
        if target in copies:
            payload[field] = target
            continue
        role = _role(field, target, sources)
        if role is None:
            continue
        if (field in ("figure", "plot", "chart") and not target and allowed is not None
                and not any(name.lower().endswith(".png") for name in allowed)
                and any(name.lower().endswith(".svg") for name in allowed)):
            role = "svg"
        source = sources.get(role)
        optional = rule.get("required") is False
        if not source or source not in originals:
            payload[field] = None
            if optional:
                payload.setdefault("warnings", []).append("Optional artifact unavailable: " + field)
            continue
        if not target:
            specified = [name for name, original in copies.items() if original == source
                         and (allowed is None or name in allowed)]
            if len(specified) == 1 and (allowed is None or source not in allowed):
                target = specified[0]
        if target is None and allowed is not None and source not in allowed:
            choices = [name for name in allowed if name != "result.json" and "*" not in name
                       and _compatible(source, name) and name not in originals
                       and copies.get(name, source) == source]
            if len(choices) == 1:
                target = choices[0]
        destination = target or source
        if allowed is not None and destination not in allowed and not (
                destination.startswith("figures/") and "figures/*.svg" in allowed):
            # With no declared file or type, the analysis engines can also expose
            # the actual list of measured results in result.json.
            if field == "results" and target is None and "type" not in rule:
                continue
            payload[field] = None
            continue
        publish(source, destination)
        payload[field] = destination
    if allowed is not None:
        for key, value in list(payload.items()):
            if isinstance(value, str) and value in originals and value not in allowed:
                replacement = next((k for k, v in copies.items() if v == value and k in allowed), None)
                if replacement:
                    payload[key] = replacement


if __name__ == "__main__":
    from scan_columns import inspect_columns, run_stage
    flags = sys.argv[1:] or ["--help"]
    if not {"--build", "--inspect", "--inspect-only", "--stage"}.intersection(flags):
        flags = ["--inspect", *flags]
    run_stage(1, inspect_columns, flags)
