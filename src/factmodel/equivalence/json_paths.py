"""A ``JSON_EXTRACT`` with several paths, written for DuckDB as one call with a list of paths.

sqlglot writes such a call as an arrow with the first path alone. DuckDB gives one ``JSON[]`` cell
for ``json_extract(document, [path, ...])``. What stands in the document and the paths is handed to
DuckDB, which decides what it accepts: the only thing asked here is whether the text still holds
each part of the call. Where sqlglot leaves one out, the call is refused."""

from collections.abc import Iterator
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.dialects import DuckDB

WHAT = "JSON_EXTRACT with several paths cannot be written for DuckDB in full"


class NotWhole(ValueError):
    """A call that sqlglot cannot write with all its parts. The text names functions and kinds of
    SQL only, never a value of the query."""


def _several(node: exp.Expr) -> bool:
    return isinstance(node, exp.JSONExtract) and bool(node.expressions)


def _segment(part: Any) -> str:
    """A part of a path as it stands between brackets or after a dot."""
    if isinstance(part, str):
        escaped = part.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    if isinstance(part, exp.JSONPathWildcard):
        return "*"
    if isinstance(part, exp.JSONPathFilter):
        return f"?{part.this}"
    if isinstance(part, exp.JSONPathScript):
        return f"({part.this}"
    if isinstance(part, exp.JSONPathSlice):
        ends = [part.args.get(key) for key in ("start", "end", "step")]
        return ":".join("" if end is False else _segment(end) for end in ends if end is not None)
    return str(part)


def _path(path: exp.JSONPath) -> str:
    """The text of a parsed path. Every key is quoted, so none runs into the part after it. A part
    that DuckDB does not know, such as a slice, is written too: DuckDB refuses the path then."""
    text = ""
    for part in path.expressions:
        if isinstance(part, exp.JSONPathRoot):
            text += "$"
        elif isinstance(part, exp.JSONPathKey):
            text += "." + _segment(part.this)
        elif isinstance(part, exp.JSONPathRecursive):
            text += ".." + (_segment(part.this) if part.this else "")
        elif isinstance(part, exp.JSONPathUnion):
            text += "[" + ",".join(_segment(one) for one in part.expressions) + "]"
        elif isinstance(part, exp.JSONPathSubscript | exp.JSONPathSelector):
            text += "[" + _segment(part.this) + "]"
        else:
            text += _segment(part)
    return text


def _replace(node: exp.Expr, new: exp.Expr) -> exp.Expr:
    if node.parent is not None:
        node.replace(new)
    return new


def _listed(call: exp.Expr) -> exp.Expr:
    """The call, and each one inside it, with a list of paths."""
    for node in reversed(list(call.walk())):
        if isinstance(node, exp.Hint):
            node.pop()  # it asks for a way to run the query and changes no row
        elif isinstance(node, exp.JSONPath):
            _replace(node, exp.Literal.string(_path(node)))
        elif isinstance(node, exp.Array) and [type(e) for e in node.expressions] == [exp.Values]:
            # sqlglot knows ARRAY(SELECT ...) as a query and writes [VALUES ...] for this one
            _replace(node, exp.Anonymous(this="ARRAY", expressions=node.expressions))
        elif _several(node):
            paths = exp.Array(expressions=[node.expression, *node.expressions])
            new = _replace(node, exp.Anonymous(this="JSON_EXTRACT", expressions=[node.this, paths]))
            if node is call:
                call = new
    return call


# Written with their arguments as they are, so nothing in or around them needs parentheses.
_PLAIN = exp.Anonymous | exp.AnonymousAggFunc | exp.Case | exp.If | exp.Cast | exp.And | exp.Or
# Binary in the tree and no operator in the text.
_NO_OPERATOR = exp.Paren | exp.PropertyEQ | exp.Kwarg | exp.Slice | exp.Dot
_OPERATORS = exp.Binary | exp.Unary | exp.Between | exp.In | exp.AtTimeZone


def _grouped(call: exp.Expr) -> None:
    """Keep each argument of a function, and each function under an operator, one operand: sqlglot
    writes some functions as an operator, as ``CONCAT``, which DuckDB then reads by its rank."""
    for node in list(call.walk()):
        above = node.parent
        if above is None or isinstance(node, _NO_OPERATOR) or isinstance(above, _NO_OPERATOR):
            continue
        argument = isinstance(above, exp.Func) and not isinstance(above, _PLAIN)
        operand = isinstance(above, _OPERATORS | exp.Bracket) and node.arg_key in (
            "this",
            "expression",
            "low",
            "high",
        )
        if (argument and isinstance(node, _OPERATORS)) or (
            operand and isinstance(node, exp.Func) and not isinstance(node, _PLAIN)
        ):
            paren = exp.Paren()
            node.replace(paren)
            paren.set("this", node)


def _write(node: exp.Expr, dialect: sqlglot.Dialect) -> tuple[str, set[str]]:
    """The text, and what sqlglot says it could not carry over."""
    writer = dialect.generator(identify=True, unsupported_level=sqlglot.ErrorLevel.IGNORE)
    return writer.generate(node, copy=True), set(writer.unsupported_messages)


def _as_it_is(function: exp.Expr, text: str, known: set[str], dialect: sqlglot.Dialect) -> bool:
    """Whether the text is one call with each argument of the function whole and in its place. Then
    nothing is lost, whatever sqlglot says of the function, and DuckDB decides."""
    if not isinstance(function, exp.Func):
        return False
    written = [_write(part, dialect) for part in function.iter_expressions()]
    arguments = ", ".join(one for one, _ in written)
    return text.endswith(f"({arguments})") and all(said <= known for _, said in written)


def _name(node: exp.Expr) -> str:
    """The function by its name in SQL, and a function that sqlglot does not know by none."""
    if isinstance(node, exp.Anonymous | exp.AnonymousAggFunc):
        return "a function"
    return node.sql_name() if isinstance(node, exp.Func) else type(node).__name__.upper()


def _parts(node: exp.Expr) -> Iterator[tuple[exp.Expr, str, int | None]]:
    """The places below a function or a query that hold a part of it, down to the next function or
    query, whose own parts are looked at from there."""
    for key, value in node.args.items():
        for index, part in enumerate(value) if isinstance(value, list) else [(None, value)]:
            if not isinstance(part, exp.Expr):
                continue
            yield node, key, index
            if not isinstance(part, exp.Func | exp.Query | exp.Column):
                yield from _parts(part)


def _unread(node: exp.Expr, key: str, part: exp.Expr) -> bool:
    """A part that the parser adds, or that says what is so without it."""
    if isinstance(node, exp.Pivot) and key == "columns":
        return True
    return isinstance(part, exp.LimitOptions) and not (
        part.args.get("percent") or part.args.get("with_ties")
    )


def _another(part: exp.Expr) -> exp.Expr:
    """A value of the same kind: the writer may read a number and no name, as in ``SHA2``."""
    if isinstance(part, exp.Literal) and not part.is_string:
        return exp.Literal.number(97)
    return exp.Literal.string("other")


def _check(call: exp.Expr, dialect: sqlglot.Dialect) -> None:
    """Refuse a call of which the text leaves something out. A part is left out when the text is
    the same with another one in its place. This asks the writer, so it needs no list of
    functions."""
    known: set[str] = set()
    for node in reversed(list(call.find_all(exp.Func, exp.Query))):
        text, said = _write(node, dialect)
        in_place = _as_it_is(node, text, known, dialect)
        if said - known and not in_place:
            raise NotWhole(f"{WHAT}: {_name(node)}")
        known |= said
        for holder, key, index in list(_parts(node)):
            if in_place and holder is node:
                continue
            value = holder.args[key]
            part = value if index is None else value[index]
            if _unread(holder, key, part):
                continue
            for other in (exp.column("other"), _another(part)):
                if index is None:
                    holder.args[key] = other
                else:
                    holder.args[key] = [*value[:index], other, *value[index + 1 :]]
                try:
                    same = _write(node, dialect) == (text, said)
                except Exception:  # the writer reads the part
                    same = False
                finally:
                    holder.args[key] = value
                if not same:
                    break
            else:
                raise NotWhole(f"{WHAT}: {_name(node)} loses a part")


_CLAUSES = exp.Order | exp.Limit | exp.Fetch | exp.Distinct | exp.HavingMax | exp.Alias
_BARE = exp.Select | exp.SetOperation | exp.Values


def _check_calls(call: exp.Expr, dialect: sqlglot.Dialect) -> None:
    """Refuse a function written as an operator where SQL needs a call. An ``ORDER BY`` in its
    arguments would stand outside the parentheses, and an ``OVER`` after it would belong to its
    last operand alone."""

    def read(node: exp.Expr) -> exp.Expr | None:
        try:
            return sqlglot.parse_one(_write(node, dialect)[0], dialect=dialect)
        except sqlglot.errors.SqlglotError:
            return None

    for node in call.find_all(exp.Func, exp.Binary):
        inside = any(isinstance(part, _CLAUSES | _BARE) for part in node.iter_expressions())
        if inside and not isinstance(node, exp.Array):
            alone = read(node)
            if alone is None or isinstance(alone, _CLAUSES | _BARE):
                raise NotWhole(f"{WHAT}: {_name(node)} is no call there")
    for after in call.find_all(exp.Filter, exp.Window, exp.WithinGroup, exp.IgnoreNulls):
        alone = read(after.this)
        if isinstance(alone, _OPERATORS) and not isinstance(alone, exp.Func | exp.Paren):
            raise NotWhole(f"{WHAT}: {_name(after.this)} is no call there")


def with_path_lists(tree: exp.Expr, name: str) -> exp.Expr:
    """The tree for the DuckDB dialect ``name``, with a list of paths in each ``JSON_EXTRACT`` that
    has several. Nothing else in the tree changes. Raises ``NotWhole``."""
    dialect = sqlglot.Dialect.get_or_raise(name)
    if type(dialect) is not DuckDB:
        return tree
    for call in list(tree.walk(prune=_several)):
        if not _several(call):
            continue
        whole = _listed(call)
        _grouped(whole)
        try:
            _check(whole, dialect)
            _check_calls(whole, dialect)
        except NotWhole:
            raise
        except Exception as error:  # the writer has no text for a part
            raise NotWhole(WHAT) from error
        if call is tree:
            return whole
    return tree
