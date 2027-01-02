"""A ``JSON_EXTRACT`` with several paths, written for DuckDB as one call with a list of paths.

sqlglot writes such a call as an arrow with the first path alone. DuckDB gives one ``JSON[]`` cell
for ``json_extract(document, [path, ...])``. What stands in the document and the paths is handed to
DuckDB, which decides what it accepts: the only thing asked here is whether the text still holds
each part of the call. Where sqlglot leaves one out, the call is refused."""

import re
from collections.abc import Iterator
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.dialects import DuckDB

WHAT = "JSON_EXTRACT with several paths cannot be written for DuckDB in full"


class NotWhole(ValueError):
    """A call that sqlglot cannot write with all its parts. The text names functions and kinds of
    SQL only, never a value of the query."""


# A path that DuckDB reads as the parser does, but for a star or a backslash in a key, where DuckDB
# decides. The parser ends a key at a colon too, and reads a key in brackets, which DuckDB does not.
_NATIVE = re.compile(
    r"""\$(\."([^"\\]|\\.)*"|\.[^.:"'\[\]*][^.:"'\[\]]*|\[-?[0-9]+\]|\[\*\]|\.\*)*""", re.DOTALL
)
_TEXT = "path_text"


def parse(sql: str) -> exp.Expr:
    """The tree of a neutral query, which also keeps the text of each path. The parsed path alone
    does not say whether a key was quoted, and a backslash means another thing in quotes. The text
    takes no part in a comparison of two trees."""
    neutral = sqlglot.Dialect()
    read = neutral.to_json_path

    def to_json_path(path: exp.Expr | None) -> exp.Expr | None:
        parsed = read(path)
        if isinstance(parsed, exp.JSONPath) and isinstance(path, exp.Literal):
            parsed.meta[_TEXT] = path.name
        return parsed

    setattr(neutral, "to_json_path", to_json_path)  # noqa: B010 - of this one object
    return sqlglot.parse_one(sql, dialect=neutral)


def _several(node: exp.Expr) -> bool:
    return isinstance(node, exp.JSONExtract) and bool(node.expressions)


def _segment(part: Any, quoted: bool) -> str:
    """A part of a path as it stands between brackets or after a dot. The parser leaves the
    backslashes of a quoted key as they are written."""
    if isinstance(part, str):
        escaped = part if quoted else part.replace("\\", "\\\\")
        escaped = escaped.replace('"', '\\"')
        return f'"{escaped}"'
    if isinstance(part, exp.JSONPathWildcard):
        return "*"
    if isinstance(part, exp.JSONPathFilter):
        return f"?{part.this}"
    if isinstance(part, exp.JSONPathScript):
        return f"({part.this}"
    if isinstance(part, exp.JSONPathSlice):
        ends = [part.args.get(key) for key in ("start", "end", "step")]
        return ":".join(
            "" if end is False else _segment(end, quoted) for end in ends if end is not None
        )
    return str(part)


def _path(path: exp.JSONPath) -> str:
    """The text of a parsed path. Every key is quoted, so none runs into the part after it. A part
    that DuckDB does not know, such as a slice, is written too: DuckDB refuses the path then."""
    written = path.meta.get(_TEXT, "")
    if _NATIVE.fullmatch(written):
        return str(written)
    quoted = '"' in written or "'" in written
    text = ""
    for part in path.expressions:
        if isinstance(part, exp.JSONPathRoot):
            text += "$"
        elif isinstance(part, exp.JSONPathKey):
            text += "." + _segment(part.this, quoted)
        elif isinstance(part, exp.JSONPathRecursive):
            text += ".." + (_segment(part.this, quoted) if part.this else "")
        elif isinstance(part, exp.JSONPathUnion):
            text += "[" + ",".join(_segment(one, quoted) for one in part.expressions) + "]"
        elif isinstance(part, exp.JSONPathSubscript | exp.JSONPathSelector):
            text += "[" + _segment(part.this, quoted) + "]"
        else:
            text += _segment(part, quoted)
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
            # still a path in the tree: the writer takes the call for JSON by it
            node.set("expressions", [_path(node)])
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


def _loose(node: exp.Expr, above: exp.Expr, dialect: sqlglot.Dialect) -> bool:
    """Whether a part of ``above`` can fall apart there without parentheses."""
    function = isinstance(node, exp.Func) and not isinstance(node, _PLAIN)
    if isinstance(above, exp.Func) and not isinstance(above, _PLAIN | exp.Binary):
        if function and not isinstance(node, _OPERATORS):
            return _an_operator(node, dialect)
        return isinstance(node, _OPERATORS)
    if isinstance(above, _OPERATORS | exp.Bracket) and not isinstance(above, exp.And | exp.Or):
        if node.arg_key in ("query", "unnest", "field") or isinstance(above, exp.Escape):
            return False
        # a chain such as a || b || c is read from the left, as the tree has it
        chain = type(node) is type(above) and node.arg_key == "this"
        return function or (isinstance(node, _OPERATORS) and not chain)
    return False


def _read(node: exp.Expr, dialect: sqlglot.Dialect) -> exp.Expr | None:
    """The text of a part, parsed as it stands alone. None when it is no expression."""
    try:
        return sqlglot.parse_one(_write(node, dialect)[0], dialect=dialect)
    except sqlglot.errors.SqlglotError:
        return None


def _an_operator(node: exp.Expr, dialect: sqlglot.Dialect) -> bool:
    alone = _read(node, dialect)
    return isinstance(alone, _OPERATORS) and not isinstance(alone, exp.Paren)


def _grouped(call: exp.Expr, dialect: sqlglot.Dialect) -> None:
    """Keep each argument of a function, and each part of an operator, one operand: sqlglot writes
    some functions as an operator, as ``CONCAT``, which DuckDB then reads by its rank."""
    for node in reversed(list(call.walk())):
        above = node.parent
        if above is None or isinstance(node, _NO_OPERATOR) or isinstance(above, _NO_OPERATOR):
            continue
        if _loose(node, above, dialect):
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
    if isinstance(node, exp.Func):
        return node.sql_name().replace("J_S_O_N", "JSON")
    return type(node).__name__.upper()


# Words of a clause that the tree holds as a plain value. The parser sets others by itself.
_WORDS = ("unique_keys", "null_handling", "percent", "with_ties")
Place = tuple[exp.Expr, str, int | None]


def _places(node: exp.Expr) -> Iterator[Place]:
    """The places below a function or a query that hold a smallest part of it, down to the next
    function or query, whose own parts are looked at from there."""
    for key, value in node.args.items():
        if key in _WORDS and value and not isinstance(value, exp.Expr):
            yield node, key, None
        for index, part in enumerate(value) if isinstance(value, list) else [(None, value)]:
            if not isinstance(part, exp.Expr) or (isinstance(node, exp.Pivot) and key == "columns"):
                continue  # the parser adds the columns of a PIVOT
            below = [] if _has_own_check(part) else list(_places(part))
            if below:
                yield from below
            elif not isinstance(part, exp.LimitOptions):  # ROWS ONLY says what is so without it
                yield node, key, index


def _has_own_check(part: exp.Expr) -> bool:
    return isinstance(part, exp.Func | exp.Query | exp.Column) and not isinstance(
        part, exp.And | exp.Or
    )


def _stand_ins(part: Any) -> list[exp.Expr | None]:
    """What to put in place of a part. The writer may read a constant and no name, as the length in
    ``SHA2``: there another constant tells too. For another part it does not: the writer takes no
    notice of a length that is a column."""
    if not isinstance(part, exp.Expr):
        return [None]
    name = exp.column("other")
    if isinstance(part, exp.Literal) and not part.is_string:
        return [name, exp.Literal.number(97)]
    if isinstance(part, exp.Literal | exp.Boolean | exp.Null | exp.Var | exp.DataType):
        return [name, exp.Literal.string("other")]
    return [name]


def _put(place: Place, other: Any) -> Any:
    """Put another part in a place, and give back the one that stood there."""
    holder, key, index = place
    value = holder.args[key]
    if index is None:
        holder.args[key] = other
        return value
    part, value[index] = value[index], other
    return part


_MANY = 30


def _not_seen(node: exp.Expr, places: list[Place], dialect: sqlglot.Dialect) -> list[Place]:
    """The places to look at one by one. Each look writes the whole function or query, so in a long
    one every part gets a name of its own first, and those that the text then names are kept."""
    if len(places) <= _MANY:
        return places
    plain = [place for place in places if place[1] not in _WORDS]
    stood = [_put(place, exp.column(f"other_{i}")) for i, place in enumerate(plain)]
    try:
        text = _write(node, dialect)[0]
    except Exception:  # the writer reads a part
        text = ""
    finally:
        for place, part in zip(plain, stood, strict=True):
            _put(place, part)
    seen = {int(number) for number in re.findall(r'"other_([0-9]+)"', text)}
    return [place for place in places if place[1] in _WORDS] + [
        place for i, place in enumerate(plain) if i not in seen
    ]


def _check(call: exp.Expr, dialect: sqlglot.Dialect) -> None:
    """Refuse a call of which the text leaves something out. A part is left out when the text is
    the same with another one in its place. This asks the writer, so it needs no list of
    functions."""
    known: set[str] = set()
    for node in reversed(list(call.find_all(exp.Func, exp.Query))):
        if isinstance(node, exp.And | exp.Or):
            continue
        text, said = _write(node, dialect)
        in_place = _as_it_is(node, text, known, dialect)
        if said - known and not in_place:
            raise NotWhole(f"{WHAT}: {_name(node)}")
        known |= said
        # an argument in its place is there; a word of a clause is no argument
        places = [p for p in _places(node) if not in_place or p[0] is not node or p[1] in _WORDS]
        for place in _not_seen(node, places, dialect):
            part = _put(place, None)
            for other in _stand_ins(part):
                _put(place, other)
                try:
                    same = _write(node, dialect) == (text, said)
                except Exception:  # the writer reads the part
                    same = False
                if not same:
                    break
            _put(place, part)
            if same:
                raise NotWhole(f"{WHAT}: {_name(node)} loses a part")


_CLAUSES = exp.Order | exp.Limit | exp.Fetch | exp.Distinct | exp.HavingMax | exp.Alias
_BARE = exp.Select | exp.SetOperation | exp.Values


def _check_calls(call: exp.Expr, dialect: sqlglot.Dialect) -> None:
    """Refuse a function written as an operator where SQL needs a call. An ``ORDER BY`` in its
    arguments would stand outside the parentheses, and an ``OVER`` after it would belong to its
    last operand alone."""

    for node in call.find_all(exp.Func, exp.Binary):
        inside = any(isinstance(part, _CLAUSES | _BARE) for part in node.iter_expressions())
        if inside and not isinstance(node, exp.Array):
            alone = _read(node, dialect)
            if alone is None or isinstance(alone, _CLAUSES | _BARE):
                raise NotWhole(f"{WHAT}: {_name(node)} is no call there")
    for after in call.find_all(exp.Filter, exp.Window, exp.WithinGroup, exp.IgnoreNulls):
        alone = _read(after.this, dialect)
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
        try:
            _grouped(whole, dialect)
            _check(whole, dialect)
            _check_calls(whole, dialect)
        except NotWhole:
            raise
        except Exception as error:  # the writer has no text for a part
            raise NotWhole(WHAT) from error
        if call is tree:
            return whole
    return tree
