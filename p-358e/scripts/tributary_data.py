import sys; sys.dont_write_bytecode = True

import ast
from contextlib import closing
import math
from pathlib import Path
import re
import sqlite3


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
                 "strftime", "datetime", "glob", "like", "typeof", "row_number", "rank", "dense_rank"}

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
            value = float(row[name])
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
