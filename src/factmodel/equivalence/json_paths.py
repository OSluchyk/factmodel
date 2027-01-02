"""A ``JSON_EXTRACT`` with several paths, written for DuckDB as one call with a list of paths.

sqlglot writes such a call as an arrow with the first path alone. DuckDB gives one ``JSON[]`` cell
for ``json_extract(document, [path, ...])``. What stands in the document and the paths is handed to
DuckDB, which decides what it accepts: what is asked here is whether the text still holds each part
of the call. Where sqlglot leaves one out, or says that it cannot carry one over, the call is
refused. So is one with a parsed path that DuckDB has no form for, such as a slice."""

import re
from collections.abc import Iterator
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.dialects import DuckDB
from sqlglot.optimizer.annotate_types import annotate_types

from factmodel.equivalence.json_values import LIST, Values, above

WHAT = "JSON_EXTRACT with several paths cannot be written for DuckDB in full"


class NotWhole(ValueError):
    """A call that sqlglot cannot write with all its parts. The text names functions and kinds of
    SQL and of paths only, never a value of the query."""


# One step of a path: a key in quotes or not, a number or a star. A key without quotes goes on up to
# the next separator, also over a star that does not begin it, as DuckDB reads it.
_STEP = re.compile(
    r"""(?P<dot>\.\.|[.:]?)(?:\s*"(?P<quoted>(?:[^"\\]|\\.|"")*)"|(?P<bare>\*|[^*.:"'\[\]][^.:"'\[\]]*))"""
    r"""|\[\s*(?:"(?P<double>(?:[^"\\]|\\.|"")*)"|'(?P<single>(?:[^'\\]|\\.)*)'"""
    r"""|(?P<number>-?\s*[0-9]+)|(?P<star>\*))\s*\]|(?P<deep>\.\.)""",
    re.DOTALL,
)
_TEXT = "path_text"
_MATCHES = "gives a list of matches"
_CALL = "was a call with several paths"


def parse(sql: str) -> exp.Expr:
    """The tree of a neutral query, which also keeps the text of each path as it was written: the
    parsed path does not say which key was in quotes, and a backslash means another thing there.
    The text takes no part in a comparison of two trees."""
    neutral = sqlglot.Dialect()
    read = neutral.to_json_path

    def to_json_path(path: exp.Expr | None) -> exp.Expr | None:
        parsed = read(path)
        if isinstance(parsed, exp.JSONPath) and isinstance(path, exp.Literal):
            parsed.meta[_TEXT] = f"[{path.name}]" if path.is_number else path.name
        return parsed

    setattr(neutral, "to_json_path", to_json_path)  # noqa: B010 - of this one object
    return sqlglot.parse_one(sql, dialect=neutral)


def _several(node: exp.Expr) -> bool:
    return isinstance(node, exp.JSONExtract) and bool(node.expressions)


def _in_quotes(key: str) -> str:
    """A key in double quotes. What a backslash escapes stays as it is, and one at the end of the
    key escapes nothing."""
    escaped = re.sub(r'(\\.)|["\\]', lambda m: m[1] or f"\\{m[0]}", key, flags=re.DOTALL)
    return f'"{escaped}"'


def _unescaped(key: str, quote: str) -> str:
    """A key as the parser reads it: an escaped quote is a quote, each other escape stays."""
    pairs = r'\\.|""' if quote == '"' else r"\\."
    return re.sub(pairs, lambda m: quote if m[0].endswith(quote) else m[0], key, flags=re.DOTALL)


_KINDS = {
    exp.JSONPathSlice: "a slice",
    exp.JSONPathUnion: "a union",
    exp.JSONPathFilter: "a filter",
    exp.JSONPathScript: "a script",
}


def _plain(part: Any) -> str:
    """A part of a parsed path, to compare it with a step of the text."""
    if isinstance(part, exp.JSONPathRoot):
        return ""
    if isinstance(part, exp.JSONPathWildcard):
        return "*"
    if isinstance(part, exp.JSONPathRecursive):
        return ".." + _plain(part.this or "")
    return _plain(part.this) if isinstance(part, exp.Expr) else str(part)


def _path(path: exp.JSONPath) -> str:
    """The text of a path for DuckDB, from the text in the query: every key in quotes, so none runs
    into the part after it. DuckDB reads a path without a root as a key in quotes, so a backslash
    escapes there. A slice, a union, a filter and a script are refused here: DuckDB has none of
    them, and reads some of their texts as a key. A key that is a star alone stays a wildcard for
    DuckDB, also in quotes."""
    for kind, name in _KINDS.items():
        if path.find(kind):
            raise NotWhole(f"{WHAT}: a path with {name}")
    written = path.meta.get(_TEXT)
    if written is None:  # a tree that parse() did not make
        written = sqlglot.parse_one(path.sql()).name
        if "\\" in written:
            raise NotWhole(f"{WHAT}: a path that cannot be read for certain")
    start = re.match(r"\s*\$", written)
    at = start.end() if start else 0
    text, read = "$", ""
    while at < len(written) and (step := _STEP.match(written, at)):
        at = step.end()
        bare = step["bare"]
        if step["number"]:
            number = int("".join(step["number"].split()))
            text, read = f"{text}[{number}]", f"{read}{number}"
            continue
        if step["star"]:
            text, read = f"{text}[*]", f"{read}*"
            continue
        if bare and not step["dot"] and bare.isspace():
            continue
        down = ".." if step["deep"] or step["dot"] == ".." else ""
        read += down
        if bare and bare.strip() == "*":
            text, read = text + (down or (step["dot"] and ".")) + "*", f"{read}*"
        elif bare:
            key = bare.replace("\\", "\\\\") if start else bare
            text, read = f"{text}{down or '.'}{_in_quotes(key)}", read + bare
        elif step["deep"]:
            text += down
        else:
            quote = "'" if step["single"] is not None else '"'
            key = _unescaped(step["single"] or step["double"] or step["quoted"] or "", quote)
            text, read = f"{text}{down or '.'}{_in_quotes(key)}", read + key
    if at < len(written) or read != "".join(map(_plain, path.expressions)):
        raise NotWhole(f"{WHAT}: a path that cannot be read for certain")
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
            if node.parent and node.find(exp.JSONPathWildcard, exp.JSONPathRecursive):
                node.parent.meta[_MATCHES] = True
            # still a path in the tree: the writer takes the call for JSON by it
            node.set("expressions", [_path(node)])
        elif isinstance(node, exp.Array) and [type(e) for e in node.expressions] == [exp.Values]:
            # sqlglot knows ARRAY(SELECT ...) as a query and writes [VALUES ...] for this one
            _replace(node, exp.Anonymous(this="ARRAY", expressions=node.expressions))
        elif _several(node):
            paths = exp.Array(expressions=[node.expression, *node.expressions])
            new = _replace(node, exp.Anonymous(this="JSON_EXTRACT", expressions=[node.this, paths]))
            new.meta[_CALL] = True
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
    if isinstance(node, exp.Xor) and isinstance(above, exp.And | exp.Or):
        return True  # sqlglot writes the three as one chain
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
    """The function by the name that sqlglot has for it, which can be another than in the query. A
    function that it does not know has none: its name is text of the query."""
    listed = node.parent if isinstance(node, exp.Array) else node
    if isinstance(listed, exp.Anonymous) and listed.name == "JSON_EXTRACT":
        return "JSON_EXTRACT"  # made here, with the list of its paths
    if isinstance(node, exp.Anonymous | exp.AnonymousAggFunc):
        return "a function"
    if isinstance(node, exp.Func):
        return node.sql_name().replace("J_S_O_N", "JSON")
    return type(node).__name__.upper()


# Words of a clause that the tree holds as a plain value. The parser sets others by itself.
_WORDS = ("unique_keys", "null_handling", "percent", "with_ties", "outer", "side", "nocycle")
Place = tuple[exp.Expr, str, int | None]


def _places(node: exp.Expr) -> Iterator[Place]:
    """The places below a function or a query that hold a smallest part of it, down to the next
    function or query, whose own parts are looked at from there."""
    holders = [node]
    while holders:  # a chain of AND can be longer than Python recurses
        holder = holders.pop()
        for key, value in holder.args.items():
            left = value == "LEFT" and holder.args.get("kind") in ("SEMI", "ANTI")  # the same
            if key in _WORDS and value and not isinstance(value, exp.Expr) and not left:
                yield holder, key, None
            if isinstance(holder, exp.Pivot) and key == "columns":
                continue  # the parser adds the columns of a PIVOT
            for index, part in enumerate(value) if isinstance(value, list) else [(None, value)]:
                if not isinstance(part, exp.Expr):
                    continue
                below = next(part.iter_expressions(), None) is not None
                # ROWS ONLY is no part of its own: it says what is so without it
                if isinstance(part, exp.LimitOptions) or (below and not _has_own_check(part)):
                    holders.append(part)
                else:
                    yield holder, key, index


def _has_own_check(part: exp.Expr) -> bool:
    return isinstance(part, exp.Func | exp.Query | exp.Column) and not isinstance(
        part, exp.And | exp.Or
    )


def _stand_ins(part: Any, name: str, number: str) -> list[exp.Expr | None]:
    """What to put in place of a part that the text does not name. The writer may read a constant
    and no name, as the length in ``SHA2``: there another constant tells. For another part it does
    not: the writer takes no notice of a length that is a column."""
    if not isinstance(part, exp.Expr):
        return [None]
    if isinstance(part, exp.Literal) and not part.is_string:
        return [exp.column(name), exp.Literal.number(number)]
    if isinstance(part, exp.Literal | exp.Boolean | exp.Null | exp.Var | exp.DataType):
        return [exp.column(name), exp.Literal.string(name)]
    return [exp.column(name)]


def _put(place: Place, other: Any) -> Any:
    """Put another part in a place, and give back the one that stood there."""
    holder, key, index = place
    value = holder.args[key]
    if index is None:
        holder.args[key] = other
        return value
    part, value[index] = value[index], other
    return part


def _new(start: str, more: str, text: str) -> str:
    """A word that the text does not hold."""
    while start in text:
        start += more
    return start


def _not_named(
    node: exp.Expr, places: list[Place], name: str, dialect: sqlglot.Dialect
) -> list[Place]:
    """The places whose part does not show in the text when each has a name of its own: the part is
    lost, or the writer reads it."""
    named = [place for place in places if place[1] not in _WORDS]
    stood = [_put(place, exp.column(f"{name}_{i}")) for i, place in enumerate(named)]
    try:
        text = _write(node, dialect)[0]
    except Exception:  # the writer reads a part
        text = ""
    finally:
        for place, part in zip(named, stood, strict=True):
            _put(place, part)
    seen = {int(number) for number in re.findall(rf'"{name}_([0-9]+)"', text)}
    return [place for place in places if place[1] in _WORDS] + [
        place for i, place in enumerate(named) if i not in seen
    ]


def _said_of(node: exp.Expr, known: set[str], dialect: sqlglot.Dialect) -> exp.Expr:
    """The function of which sqlglot says that it cannot carry it over, when it is found: it can
    stand in ``RESPECT NULLS``, which is no function, below the one looked at. Else that one."""
    for part in reversed(list(node.walk())):
        if _write(part, dialect)[1] - known:
            inner = part.this if isinstance(part, exp.RespectNulls | exp.IgnoreNulls) else part
            return inner if isinstance(inner, exp.Func | exp.Query) else node
    return node


def _check(call: exp.Expr, dialect: sqlglot.Dialect, around: list[exp.Expr] | None = None) -> None:
    """Refuse a call of which the text leaves something out, or one of the functions ``around`` it:
    those only when a part is lost, since they are not the call. Each part gives its place to a name
    that the query does not hold, and the text has to show that name, or at least to change. This
    asks the writer, so it needs no list of functions, only one of the words in ``_WORDS``."""
    whole = _write(call, dialect)[0]
    name, number = _new("other", "_", whole), _new("97", "7", whole)
    known: set[str] = set()
    for node in around or reversed(list(call.find_all(exp.Func, exp.Query))):
        if isinstance(node, exp.And | exp.Or):
            continue
        text, said = _write(node, dialect)
        in_place = _as_it_is(node, text, known, dialect)
        if around:
            known = {one for part in node.iter_expressions() for one in _write(part, dialect)[1]}
        unsure = bool(said - known)
        if unsure and not in_place and not around:
            raise NotWhole(f"{WHAT}: {_name(_said_of(node, known, dialect))}")
        known |= said
        # an argument in its place is there; a word of a clause is no argument
        places = [p for p in _places(node) if not in_place or p[0] is not node or p[1] in _WORDS]
        for place in _not_named(node, places, name, dialect) if places else []:
            part = _put(place, None)
            for other in _stand_ins(part, name, number):
                _put(place, other)
                try:
                    now = _write(node, dialect)
                    # a complaint can quote the part that it leaves out
                    same = now[0] == text and (now[1] == said or unsure)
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


def _type(node: exp.Expr) -> exp.DType:
    found = annotate_types(node.copy(), dialect="duckdb").type
    return found.this if isinstance(found, exp.DataType) else exp.DType.UNKNOWN


# An index that only the engine can place writes its value twice, and so each index in that value.
# This is how many parts the value may have.
_MOST_PARTS = 10_000


def _plus(index: exp.Expr, more: exp.Expr) -> exp.Expr:
    simple = isinstance(index, exp.Column | exp.Literal | exp.TryCast | exp.Cast)
    return exp.Add(this=index if simple else exp.paren(index), expression=more)


def _placed_by_engine(node: exp.Bracket, index: exp.Expr, kind: exp.DType) -> None:
    """Leaves it to DuckDB whether the index counts from one, by the type of the value."""
    name = exp.Anonymous(this="TYPEOF", expressions=[node.this.copy()])
    as_it_is = exp.Anonymous(
        this="REGEXP_MATCHES", expressions=[name, exp.Literal.string(r"^(JSON|MAP\(.*\))$")]
    )
    if kind in exp.DataType.NUMERIC_TYPES:
        index = _plus(index, exp.case().when(as_it_is, "0").else_("1"))
    else:
        # it can be a key of a map, so it keeps its type, also where it is a number that moves
        text = exp.cast(index.copy(), exp.DType.VARCHAR)
        number = exp.TryCast(this=text, to=exp.DataType.build("BIGINT"))
        text = exp.cast(_plus(number, exp.Literal.number(1)), exp.DType.VARCHAR)
        moved = exp.Anonymous(this="CAST_TO_TYPE", expressions=[text, index.copy()])
        index = exp.case().when(as_it_is, index).else_(moved)
    node.set("expressions", [index])
    node.set("offset", 1)


def _count_from_zero(tree: exp.Expr, calls: list[exp.Expr], values: Values) -> None:
    """An index counts from zero in the neutral SQL. In DuckDB it does in a JSON value, and from
    one in a list, a text or a row. The key of a map is no such index. sqlglot adds one only where
    it knows a whole number, so not for a column, and also in a JSON value. Done here for what may
    come from a call, and for what stands inside one. Where the query does not say what the value
    is, DuckDB is asked for its type. A slice is left as it is."""
    inside = {id(node) for call in calls for node in call.find_all(exp.Bracket)}
    found = []
    for node in tree.find_all(exp.Bracket):
        if len(node.expressions) != 1 or isinstance(node.expressions[0], exp.Slice | exp.Null):
            continue
        if id(node) in inside or values.reads(node.this):
            found.append((node, values.kind(node.this)))
    for node, kind in reversed(found):  # the inner ones first
        index = node.expressions[0]
        type_ = _type(index)
        if (kind is None or kind.name == LIST) and type_ in exp.DataType.TEXT_TYPES:
            continue
        if kind is None:
            if sum(1 for _ in node.walk()) > _MOST_PARTS:
                raise NotWhole(WHAT)
            _placed_by_engine(node, index, type_)
            continue
        if kind.name == LIST:
            if isinstance(index, exp.Literal) and index.is_int:
                index = exp.Literal.number(int(index.name) + 1)
            else:
                index = _plus(index, exp.Literal.number(1))
            node.set("expressions", [index])
        node.set("offset", 1)  # sqlglot adds nothing then


_CLAUSES_OF_ROWS = ("from_", "joins", "laterals", "where", "group", "having", "qualify")


def _counts(tree: exp.Expr, calls: list[exp.Expr]) -> Iterator[exp.Expr]:
    """The aggregates over rows that a call chooses or gives."""
    chosen = set()
    for call in calls:
        below = call
        for holder in above(call):
            if isinstance(holder, exp.Select) and below.arg_key in _CLAUSES_OF_ROWS:
                chosen.add(id(holder))
            below = holder
    for node in tree.find_all(exp.AggFunc) if chosen else []:
        if id(node.parent_select) in chosen:
            yield node


def _around(readers: list[exp.Expr]) -> list[exp.Expr]:
    """The whole expressions in which the value of a call stands, or a count of its rows."""
    whole: dict[int, exp.Expr] = {}
    for reader in readers:
        top = None
        for node in (reader, *above(reader)):
            if isinstance(node, exp.Condition) and not isinstance(node, exp.Query):
                top = node
            elif top is not None:
                whole[id(top)], top = top, None
        if top is not None:
            whole[id(top)] = top
    return list(whole.values())


def _functions(readers: list[exp.Expr]) -> list[exp.Expr]:
    """The functions that take the value of a call, the inner ones first."""
    found: dict[int, exp.Expr] = {}
    for reader in readers:
        below = reader
        for node in above(reader):
            if isinstance(node, exp.Select) and below.arg_key != "expressions":
                break  # the value chooses rows, or goes on by the name of a column
            if isinstance(node, exp.Func) and not isinstance(node, exp.And | exp.Or):
                found[id(node)] = node
            below = node
    return list(found.values())


def _written_with_lists(tree: exp.Expr, dialect: sqlglot.Dialect) -> exp.Expr:
    calls = []
    for call in [node for node in tree.walk(prune=_several) if _several(node)]:
        whole = _listed(call)
        _grouped(whole, dialect)
        _check(whole, dialect)
        _check_calls(whole, dialect)
        tree = whole if call is tree else tree
        calls.append(whole)
    if not calls:
        return tree
    values = Values(lambda node: _CALL in node.meta, lambda node: _MATCHES in node.meta)
    inside = {id(node) for call in calls for node in call.walk()}
    readers: list[exp.Expr] = [
        node for node in tree.find_all(exp.Column) if id(node) not in inside and values.reads(node)
    ]
    counts = list(_counts(tree, calls))
    counted = {id(node) for node in counts}
    by_name = Values(lambda node: id(node) in counted, lambda node: False)
    counts += [node for node in tree.find_all(exp.Column) if counted and by_name.reads(node)]
    _count_from_zero(tree, calls, values)
    for expression in _around([*calls, *readers, *counts]):
        _grouped(expression, dialect)
    for node in _functions(calls + readers):
        _check(node, dialect, [node])
    return tree


def with_path_lists(tree: exp.Expr, name: str) -> exp.Expr:
    """The tree for the DuckDB dialect ``name``, with a list of paths in each ``JSON_EXTRACT`` that
    has several. In an expression that reads the value of one, the operands keep their grouping and
    an index of the list its meaning. One beside it is written as before. Raises ``NotWhole``."""
    dialect = sqlglot.Dialect.get_or_raise(name)
    if type(dialect) is not DuckDB:
        return tree
    try:
        return _written_with_lists(tree, dialect)
    except NotWhole:
        raise
    except Exception as error:  # the writer has no text for a part
        raise NotWhole(WHAT) from error
