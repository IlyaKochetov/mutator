"""Find PostgreSQL expression mutations without connecting to a database."""

from bisect import bisect_right

from pglast import ast, enums, parse_plpgsql, parse_sql, scan, split
from pglast.parser import ParseError

from mutator.sites import RawSite

_QUERIES = (ast.SelectStmt, ast.InsertStmt, ast.UpdateStmt, ast.DeleteStmt, ast.MergeStmt)
_SWAPS = {
    "=": ("<>", "equality"), "!=": ("=", "equality"), "<>": ("=", "equality"),
    ">": (">=", "comparison"), ">=": (">", "comparison"),
    "<": ("<=", "comparison"), "<=": ("<", "comparison"),
    "+": ("-", "arithmetic"), "-": ("+", "arithmetic"),
    "*": ("/", "arithmetic"), "/": ("*", "arithmetic"),
    "AND": ("OR", "logical"), "OR": ("AND", "logical"),
    "TRUE": ("FALSE", "boolean"), "FALSE": ("TRUE", "boolean"),
    "0": ("1", "constant"), "1": ("0", "constant"),
}


def _binary_locations(stmt):
    """Exclude SELECT *, count(*), SET assignments and unary signs."""
    locations = set()
    pending = [stmt]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Node):
            if isinstance(node, ast.A_Expr) and node.lexpr is not None and node.rexpr is not None:
                locations.add(node.location)
            pending.extend(getattr(node, key) for key in node)
        elif isinstance(node, tuple):
            pending.extend(node)
    return locations


def _routine_region(stmt, text):
    options = stmt.args if isinstance(stmt, ast.DoStmt) else stmt.options
    opts = {o.defname: o for o in options or ()}
    default = "plpgsql" if isinstance(stmt, ast.DoStmt) else ""
    language = opts["language"].arg.sval.lower() if "language" in opts else default
    if isinstance(stmt, ast.CreateFunctionStmt) and stmt.sql_body is not None:
        # SQL-standard RETURN body. Do not mutate the function signature.
        start = next((t.end + 1 for t in scan(text) if t.name == "RETURN"), None)
        if start is not None:
            yield start, text[start:], _binary_locations(stmt.sql_body), start
        return
    if language not in {"sql", "plpgsql"} or "as" not in opts:
        return
    option = opts["as"]
    body = option.arg.sval if isinstance(stmt, ast.DoStmt) else option.arg[0].sval
    start = option.arg_location
    if start is None:
        return
    if text[start] == "$":
        start = text.index("$", start + 1) + 1
    elif text[start] == "'":
        start += 1
    else:
        return
    # Decoding escape sequences would move byte offsets. Only use a verbatim body.
    if not text.startswith(body, start):
        return
    if language == "plpgsql":
        parse_plpgsql(text)
        yield start, body, None, 0
    else:
        yield start, body, _binary_locations(parse_sql(body)), 0


def _regions(stmt, text):
    if isinstance(stmt, (ast.CreateFunctionStmt, ast.DoStmt)):
        yield from _routine_region(stmt, text)
    elif isinstance(stmt, _QUERIES + (ast.ViewStmt,)) or (
        isinstance(stmt, ast.CreateTableAsStmt) and stmt.objtype == enums.ObjectType.OBJECT_MATVIEW
    ):
        yield 0, text, _binary_locations(stmt), 0


def _procedural_binary(words, index):
    # PL/pgSQL expressions do not carry absolute operator offsets. Restrict
    # arithmetic to expression operands, and leave '=' assignments alone.
    word = words[index]
    previous = words[index - 1] if index else ""
    if word == "=":
        # Only mutate equality in a predicate or returned expression. A plain
        # equals sign at statement level can assign to a variable or column.
        for j in range(index - 1, -1, -1):
            if words[j] in {";", "BEGIN", "THEN", "ELSE", "LOOP", "SET", "UPDATE"}:
                return False
            if words[j] in {"IF", "ELSIF", "WHEN", "WHILE", "WHERE", "HAVING", "RETURN"}:
                return True
        return False
    if word in {"+", "-", "*", "/"}:
        return previous not in {
            "", "(", ",", ".", "SELECT", "RETURN", "PERFORM", "THEN", "ELSE",
            "WHEN", "IF", "ELSIF", "WHILE", "BY", "DISTINCT", "ALL", ":=", "=", ";",
        } and previous not in _SWAPS.keys() - {"0", "1", "TRUE", "FALSE"}
    return True


def _changes(body, locations, shift):
    tokens = [t for t in scan(body) if t.name not in {"SQL_COMMENT", "C_COMMENT"}]
    words = [body[t.start:t.end + 1].upper() for t in tokens]
    between = 0
    for i, token in enumerate(tokens):
        word = words[i]
        if word == "BETWEEN":
            between += 1
        if word == "AND" and between:
            between -= 1
            continue
        if word == "OR" and i and words[i - 1] == "CREATE":
            continue
        if word not in _SWAPS:
            continue
        replacement, category = _SWAPS[word]
        if category in {"arithmetic", "equality", "comparison"}:
            if locations is not None and token.start + shift not in locations:
                continue
            if locations is None and not _procedural_binary(words, i):
                continue
        if body[token.start:token.end + 1].islower():
            replacement = replacement.lower()
        yield token.start, token.end + 1, replacement, category


def sql_sites(source: str) -> list[RawSite]:
    """Use the same statement boundaries as Crapper and translate characters to UTF-8."""
    try:
        sections = split(source, with_parser=False, only_slices=True)
    except ParseError:
        return []
    newlines = [i for i, char in enumerate(source) if char == "\n"]
    found = []
    last = byte = 0
    for span in sections:
        text = source[span]
        try:
            parsed = parse_sql(text)
            if not parsed:
                continue
            for offset, body, locations, shift in _regions(parsed[0].stmt, text):
                for left, right, replacement, category in _changes(body, locations, shift):
                    start = span.start + offset + left
                    end = span.start + offset + right
                    byte += len(source[last:start].encode("utf-8"))
                    last = start
                    line = bisect_right(newlines, start) + 1
                    found.append(RawSite(line, byte, byte + end - start, source[start:end],
                                         replacement, category, line))
        except ParseError:
            # Crapper reports invalid statements and leaves them out of its forms.
            continue
    return found
