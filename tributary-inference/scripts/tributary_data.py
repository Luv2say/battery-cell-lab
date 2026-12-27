import sys; sys.dont_write_bytecode = True

import ast
from contextlib import closing
import math
import operator
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import sqlite3


ABSENT = frozenset({"", "NA", "N/A", "#N/A", "NULL", "NONE", "NAN", "ND", "<LOD", "<LOQ",
                    "?", "MISSING", ".", "未检出", -999})


def is_absent(value):
    if value is None:
        return True
    text = str(value).strip()
    if text.upper() in ABSENT:
        return True
    if text.startswith("-"):
        try:
            return Decimal(numeric_part(text)) in ABSENT
        except InvalidOperation:
            pass
    return False


class DataIssue(ValueError):
    """A valid design can be unestimable for a particular sample."""


def filter_rows(rows, where, columns, *, keys=False):
    """Conjunctive predicates. Preserve original one-based keys, including for SQL projections."""
    if where is None:
        where = []
    if isinstance(where, dict):
        where = [dict(column=k, op="in" if isinstance(v, list) else "==", value=v)
                 for k, v in where.items()]
    if not isinstance(where, list):
        raise ValueError("where must be an object or a list of predicates.")
    ops = {"==": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt,
           ">=": operator.ge, "<=": operator.le}
    rules = []
    for spec in where:
        if not isinstance(spec, dict) or set(spec) != {"column", "op", "value"}:
            raise ValueError("A where predicate needs column, op and value.")
        field, op, target = spec["column"], spec["op"], spec["value"]
        if not isinstance(field, str) or field not in columns or op not in (*ops, "in", "not_in"):
            raise ValueError("Unknown where field or operation.")
        multiple = op in ("in", "not_in")
        if multiple != isinstance(target, list):
            raise ValueError("Only in and not_in require an array of values.")
        items = target if multiple else [target]
        if any(type(item) not in (str, int, float) or
               (isinstance(item, float) and not math.isfinite(item)) for item in items):
            raise ValueError("where requires finite numeric or text literals.")
        rules.append((field, op, items))

    def matches(value, op, items):
        if is_absent(value):
            return False
        value = str(value).strip()
        def compare(target):
            if isinstance(target, str):
                left = value
            else:
                try:
                    left = Decimal(numeric_part(value))
                    if not left.is_finite():
                        return False
                except InvalidOperation:
                    return False
                target = Decimal(str(target))
            return ops.get(op, operator.eq)(left, target)
        if op == "not_in" and items and all(type(t) in (int, float) for t in items):
            try:
                if not Decimal(numeric_part(value)).is_finite():
                    return False
            except InvalidOperation:
                return False
        hit = any(map(compare, items))
        return not hit if op == "not_in" else hit

    chosen, indices = [], []
    for i, row in enumerate(rows, 1):
        if all(matches(row[k], op, items) for k, op, items in rules):
            chosen.append(row)
            indices.append(i)
    return (chosen, indices) if keys else chosen


# Only a numeric reading with a trailing unit is eligible. Free-form prose is never searched.
_SUFFIX = re.compile(r"([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*"
                     r"([^\W\d_]|[%°µμ‰Ω])([\w°%‰µμ/·.*^⁻⁺²³−+-]*(?:\s*[/·*]\s*[\w°%⁻⁺²³−+-]+|\s+[a-zA-Zµμ]+[⁻⁺²³−+-]*\d*)*)")


def split_reading(value):
    text = str(value).strip()
    try:
        float(text)
        return text, None
    except ValueError:
        pass
    match = _SUFFIX.fullmatch(text)
    if not match or match[2].lower() == "e" and not match[3]:
        return text, None
    return match[1], match[2] + match[3]


def numeric_part(value):
    return split_reading(value)[0]


def normalize_unit(unit):
    if not isinstance(unit, str) or not unit.strip():
        raise ValueError("A declared unit must be nonempty text.")
    return re.sub(r"\s+", "", unit).replace("µ", "μ")


def column_spec(plan, sheet, column):
    for name in ("columns", "column_roles", "column_metadata", "data_dictionary", "fields"):
        entries = plan.get(name, {})
        if isinstance(entries, dict):
            entries = entries.get(sheet, entries)
        if isinstance(entries, list):
            entries = {e.get("name", e.get("column")): e for e in entries if isinstance(e, dict)}
        if isinstance(entries, dict) and isinstance(entries.get(column), dict):
            yield entries[column]


def heading_unit(column):
    match = re.search(r"[\[(（]([^\[\]()（）]+)[\])）]\s*$", column or "")
    if match and not re.search(r"\b(?:CI|confidence|mean|median|SD|pre|post|before|after|baseline|follow-up)\b", match[1], re.I):
        return match[1].strip()
    return None


def measurement_dependencies(names, derive):
    """Check the operands of referenced formulas, including nested derived columns."""
    if not derive:
        return list(names)
    expressions = derive if isinstance(derive, dict) else {
        spec["name"]: spec.get("expression", spec.get("expr")) for spec in derive}
    result = list(names)
    for name in result:
        if name not in expressions:
            continue
        tree = ast.parse(expressions[name], mode="eval")
        functions = {node.func for node in ast.walk(tree) if isinstance(node, ast.Call)}
        for node in ast.walk(tree):
            source = None
            if isinstance(node, ast.Name) and node not in functions:
                source = node.id
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "col":
                source = node.args[0].value
            if source and source not in result:
                result.append(source)
    return result


def study_units(q, protocol, rows, columns):
    """Check each numeric channel separately. Strip suffixes only on the analysis copy."""
    if q["kind"] in ("risk", "categorical"):
        return "unit unspecified"
    response = q["value"]
    wide = "before" in q and "after" in q
    targets = [q["before"], q["after"]] if wide else [response]
    predictors = q.get("terms", []) if q["kind"] == "linear" else []
    if q["kind"] == "correlation":
        predictors = [q["x"]]
    available = {name.strip().casefold(): name for name in columns}
    units = q.get("units", protocol.get("units", {}))
    if not isinstance(units, dict):
        raise ValueError("units must map column names to unit strings.")
    units = units.get(q.get("sheet"), units)
    if not isinstance(units, dict):
        raise ValueError("Invalid per-table units mapping.")
    found, changes, conflicts = {}, [], {}
    for col in measurement_dependencies(targets + predictors, q.get("derive")):
        specs = [*column_spec(q, q.get("sheet"), col), *column_spec(protocol, q.get("sheet"), col)]
        declared = units.get(col)
        if isinstance(declared, dict):
            specs.insert(0, declared)
            declared = declared.get("unit")
        explicit = q.get("unit_column", protocol.get("unit_column"))
        if isinstance(explicit, dict):
            explicit = explicit.get(col)
        elif col not in targets:
            explicit = None
        explicit = explicit or next((s["unit_column"] for s in specs if "unit_column" in s), None)
        if explicit is not None and (not isinstance(explicit, str) or explicit not in columns or explicit == col):
            raise ValueError("Invalid unit_column for " + col)
        companion = explicit or available.get(col.casefold() + "_unit") or available.get(col.casefold() + "_units")
        if not companion and col in targets:
            companion = next((available[k] for k in ("unit", "units", "单位") if k in available), None)
        observed = {}
        for row in rows:
            if is_absent(row[col]):
                continue
            raw, suffix = split_reading(row[col])
            if suffix:
                observed[normalize_unit(suffix)] = suffix
                changes.append((row, col, raw))
            if companion and not is_absent(row[companion]):
                token = str(row[companion]).strip()
                observed[normalize_unit(token)] = token
        if len(observed) > 1:
            conflicts[col] = sorted(observed.values())
        declared = declared or next((s.get("unit", s.get("units")) for s in specs
                                     if s.get("unit", s.get("units"))), None)
        direct = q.get("unit", protocol.get("unit")) if col in targets else None
        if direct == "unit unspecified":
            direct = None
        unit = direct or declared or heading_unit(col) or next(iter(observed.values()), None)
        if unit:
            normalize_unit(unit)
            found[col] = unit
            if observed and normalize_unit(unit) not in observed:
                conflicts[col] = sorted({unit, *observed.values()})
    if wide and len({normalize_unit(found[col]) for col in targets if col in found}) > 1:
        conflicts[" / ".join(targets)] = [found[k] for k in targets]
    if conflicts:
        raise DataIssue("Mixed units detected in " + "; ".join(k + " (" + ", ".join(v) + ")"
                        for k, v in conflicts.items()) + ". 请先按数据字典统一单位后再分析")
    for row, col, value in changes:
        row[col] = value
    return next((found[k] for k in targets if k in found), "unit unspecified")


def read_sql(path, sql):
    """Execute a single read-only statement under an SQLite authorizer."""
    path = Path(path)
    if not path.is_file() or any(Path(str(path) + ext).exists() for ext in ("-wal", "-journal")):
        raise ValueError("SQLite snapshot missing or accompanied by an unmerged journal.")
    metadata = {"table_info", "table_xinfo", "index_info", "index_list", "database_list",
                "schema_version", "user_version", "query_only", "page_count"}
    pragma = (isinstance(sql, str) and re.fullmatch(
        r'\s*PRAGMA\s+(?:(?:main|temp)\.)?(\w+)\s*(?:\(\s*("[^"]+"|[A-Za-z0-9_]+)\s*\))?\s*;?\s*',
        sql, re.I))
    if pragma and (pragma[1].lower() not in metadata or
                   (pragma[2] and pragma[1].lower() not in {"table_info", "table_xinfo", "index_info", "index_list"})):
        raise ValueError("PRAGMA must be read-only schema metadata")
    if not isinstance(sql, str) or (not pragma and not re.match(r"^\s*(SELECT|WITH)\b", sql, re.I)):
        raise ValueError("Use one SELECT, WITH or approved read-only PRAGMA.")
    operations = {sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT}
    functions = {"count", "sum", "avg", "min", "max", "total", "coalesce", "ifnull", "nullif",
                 "abs", "round", "length", "trim", "lower", "upper", "substr", "replace", "date",
                 "strftime", "datetime", "glob", "like", "typeof", "row_number", "rank", "dense_rank",
                 "iif", "group_concat", "printf", "instr", "unicode", "sign", "sqrt", "pow", "power",
                 "log", "log10", "exp", "floor", "ceil", "ceiling", "mod", "cast", "julianday",
                 "unixepoch", "time", "lag", "lead", "first_value", "last_value"}

    def authorize(code, first, second, db_name, origin):
        if pragma and code == sqlite3.SQLITE_PRAGMA and first.lower() == pragma[1].lower():
            return sqlite3.SQLITE_OK
        if code in operations or (code == sqlite3.SQLITE_FUNCTION and (second or "").lower() in functions):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA query_only").fetchone() != (1,):
            raise ValueError("SQLite query-only mode was not enabled.")
        db.set_authorizer(authorize)
        budget = iter(range(20000))
        db.set_progress_handler(lambda: next(budget, None) is None, 1000)
        cursor = db.execute(sql)
        names = [entry[0] for entry in cursor.description]
        if not names or any(not n.strip() for n in names) or len(set(names)) != len(names):
            raise ValueError("Query columns require unique, nonempty names.")
        rows = [dict(zip(names, ("" if x is None else str(x) for x in row))) for row in cursor]
        return names, rows


FUNCTIONS = {"log": math.log, "log10": math.log10, "sqrt": math.sqrt, "exp": math.exp, "abs": abs}
BINARY = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b,
          ast.Div: lambda a, b: a / b, ast.Pow: math.pow}


def formula(expression, fields):
    """Compile only bounded arithmetic on registered columns."""
    if not isinstance(expression, str) or len(expression) > 1024:
        raise ValueError("Invalid or oversized expression.")
    tree = ast.parse(expression, mode="eval")
    if sum(1 for _ in ast.walk(tree)) > 96:
        raise ValueError("Expression tree is too complex.")

    def column(name):
        if name not in fields:
            raise ValueError("Unknown input column " + str(name))
        def read(row):
            if is_absent(row[name]):
                raise ValueError("missing observation")
            value = float(numeric_part(row[name]))
            if not math.isfinite(value) or value == -999:
                raise ValueError("missing observation")
            return value
        return read

    def build(node):
        if isinstance(node, ast.Name):
            return column(node.id)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float) and math.isfinite(node.value):
            return lambda row: float(node.value)
        if isinstance(node, ast.BinOp) and type(node.op) in BINARY:
            op, left, right = BINARY[type(node.op)], build(node.left), build(node.right)
            return lambda row: op(left(row), right(row))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            operand = build(node.operand)
            sign = -1 if isinstance(node.op, ast.USub) else 1
            return lambda row: sign * operand(row)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and len(node.args) == 1 and not node.keywords):
            key, arg = node.func.id, node.args[0]
            if key == "col" and isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                return column(arg.value)
            if key in FUNCTIONS:
                operand = build(arg)
                return lambda row: FUNCTIONS[key](operand(row))
        raise ValueError("Unsupported syntax in a derived variable.")
    return build(tree.body)


def derive_rows(rows, derive):
    result = [dict(row) for row in rows]
    if not derive:
        return result
    specs = ([{"name": name, "expression": expr} for name, expr in derive.items()]
             if isinstance(derive, dict) else derive)
    fields = set(rows[0]) if rows else set()
    for item in specs:
        name = item["name"]
        if not isinstance(name, str) or not name.strip() or name in fields:
            raise ValueError("A derived name is blank or shadows another column.")
        calc = formula(item.get("expression", item.get("expr")), fields)
        for row in result:
            try:
                value = calc(row)
                row[name] = str(value) if math.isfinite(value) else ""
            except (ValueError, TypeError, ArithmeticError):
                row[name] = ""
        fields.add(name)
    return result


if __name__ == "__main__":
    # Direct execution of a support module defaults to the read-only case survey.
    from scan_columns import inspect_columns, run_stage
    flags = sys.argv[1:] or ["--help"]
    if "--build" not in flags:
        flags = ["--inspect", *flags]
    run_stage(1, inspect_columns, flags)
