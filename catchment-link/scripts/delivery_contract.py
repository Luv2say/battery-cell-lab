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
    "stats_json": ("stats_json", "estimates", "results", "results_json", "estimates_json",
                   "statistics", "statistics_json", "stats", "summary_json", "metrics",
                   "metrics_json", "analysis_summary", "analysis_json"),
    "deck": ("deck", "pptx", "output_pptx", "revised_deck", "adapted_deck", "presentation",
             "slide_deck", "rebuilt_deck", "output_file"),
    "deck_pdf": ("deck_pdf", "presentation_pdf"),
    "notes": ("notes", "speaker_notes", "speaker_notes_md", "notes_md"),
    "cleaned": ("cleaned", "cleaned_data", "cleaned_csv", "cleaned_data_csv", "clean_csv", "clean_data"),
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


_FIGURE_PATTERNS = {"figures/*.svg", "figures/*.png"}


def _name(value, *, wildcard=False):
    # Retain the historical sandbox URI in contract declarations only.
    name = value.removeprefix("/app/output/")
    if wildcard and name in _FIGURE_PATTERNS:
        return name
    if (not name.strip() or name != name.strip() or name.endswith(".") or ".." in name
            or any(c in name for c in '\\:*?"<>|') or any(ord(c) < 32 for c in name)
            or ("/" in name and not re.fullmatch(r"figures/[\w-][\w.-]*\.(?i:svg|png)", name))
            or re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", Path(name).name)):
        raise ValueError("A contract path must stay within the output directory")
    return name


def artifact_path(root, name):
    """All reads, hashes, writes and rollbacks accept the same two path shapes."""
    if _name(name) != name:
        raise ValueError("Artifact paths must be relative")
    path = root / name
    for part in (root, path.parent, path):
        if part.is_symlink() or getattr(part, "is_junction", lambda: False)() or part.resolve() != part:
            raise ValueError("Artifact paths cannot redirect " + name)
    return path


def permitted(name, allowed):
    if allowed is None or name in allowed:
        return True
    return (name.startswith("figures/") and "figures/*" + Path(name).suffix.lower() in allowed)


def _looks_like_file(value):
    return isinstance(value, str) and Path(value).suffix.lower() in {
        ".png", ".svg", ".pdf", ".pptx", ".md", ".txt", ".csv", ".tsv", ".json", ".xlsx"}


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
        mapped_role = _ALIAS.get(key, key)
        if target and mapped_role in ("report", "stats_json") and sources.get(mapped_role) and not _compatible(sources[mapped_role], target):
            ext = Path(target).suffix.lower()
            if ext == ".json" and sources.get("stats_json"):
                return "stats_json"
            if ext in (".md", ".txt") and sources.get("report"):
                return "report"
        return mapped_role
    if target:
        ext = Path(target).suffix.lower()
        tokens = set(re.split(r"[\W_]+", Path(target).stem.lower()))
        if ext in (".txt", ".md"):
            matches = tokens & {"notes", "caption"}
            if tokens & {"report", "summary", "findings", "brief", "analysis"}:
                matches.add("report")
            if len(matches) == 1:
                return matches.pop()
        if ext == ".json" and sources.get("stats_json"):
            if tokens & {"metrics", "stats", "statistics", "summary", "estimates", "results", "analysis"}:
                return "stats_json"
        if ext == ".csv" and sources.get("cleaned"):
            if tokens & {"cleaned", "clean", "processed", "filtered", "table", "data"}:
                return "cleaned"
        # Binary products have an unambiguous format even if a file list omits the role.
        if ext == ".pptx":
            return "deck"
        if ext == ".pdf" and "deck" in sources:
            return "deck_pdf"
        if ext in (".png", ".svg", ".pdf"):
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
        path, dest = artifact_path(ctx.out, source), artifact_path(ctx.out, name)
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

    csv_targets = {name for name in requested_files(ctx.case) if name.lower().endswith(".csv")}

    def requested_role(field, target):
        role = _role(field, target, sources)
        # A single unnamed CSV can only be the cleaned product. Avoid guessing
        # among several CSVs or redirecting an explicitly different role.
        if role is None and target and csv_targets == {target} and sources.get("cleaned"):
            return "cleaned"
        return role

    for field, target in _declared(ctx.case):
        if target in originals:
            continue
        role = requested_role(field, target)
        if sources.get(role) and _compatible(sources[role], target):
            publish(sources[role], target)
    # An allowlist may be the only place specifying a custom deck or image name.
    # Do not invent mandatory artifacts from permissions or duplicate a role
    # when its canonical file is already allowed.
    for target in sorted((allowed or set()) - originals - {"result.json"} - _FIGURE_PATTERNS):
        role = _role(None, target, sources)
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
        role = requested_role(field, target)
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
                         and permitted(name, allowed)]
            if len(specified) == 1 and (allowed is None or source not in allowed):
                target = specified[0]
        if target is None and allowed is not None and source not in allowed:
            choices = [name for name in allowed if name != "result.json" and "*" not in name
                       and _compatible(source, name) and name not in originals
                       and copies.get(name, source) == source]
            if len(choices) == 1:
                target = choices[0]
            elif not choices and role in ("png", "svg") and "figures/*." + role in allowed:
                target = "figures/" + Path(source).name
        destination = target or source
        if not permitted(destination, allowed):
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
            if isinstance(value, str) and value in originals and not permitted(value, allowed):
                replacement = next((k for k, v in copies.items() if v == value and permitted(k, allowed)), None)
                if replacement:
                    payload[key] = replacement


if __name__ == "__main__":
    from map_feeds import discover, run_stage
    flags = sys.argv[1:] or ["--help"]
    if not {"--build", "--inspect", "--inspect-only", "--stage"}.intersection(flags):
        flags = ["--inspect", *flags]
    run_stage(1, discover, flags)
