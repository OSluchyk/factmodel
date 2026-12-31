"""Bind layer SQL to physical names, normalise it, and compare result sets."""

import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, ROUND_HALF_EVEN, Context, Decimal
from typing import Any

import sqlglot
from sqlglot import ErrorLevel, exp

from factmodel.equivalence.comments import uncommented


def bind(sql: str, tables: Mapping[str, str]) -> exp.Expr:
    """Parse neutral SQL, without its comments, and replace each table named by an entity id with
    its physical name."""
    tree = sqlglot.parse_one(uncommented(sql))
    for table in tree.find_all(exp.Table):
        entity = table.name
        physical = tables.get(entity)
        if physical is None or table.args.get("db") is not None:
            continue
        parts = physical.split(".")
        table.set("this", exp.to_identifier(parts[-1]))
        if len(parts) > 1:
            table.set("db", exp.to_identifier(parts[-2]))
        if len(parts) > 2:
            table.set("catalog", exp.to_identifier(parts[-3]))
        if not table.alias:
            # columns stay qualified by the entity id the consumer wrote
            table.set("alias", exp.TableAlias(this=exp.to_identifier(entity)))
    return tree


def count_query(mine: exp.Expr, theirs: exp.Expr) -> exp.Select:
    """Counts only: rows on each side, and rows only one side has (EXCEPT, so duplicates
    collapse). Built as an AST so every dialect gets its own set-operation syntax."""

    def wrapped(source: exp.Expr, alias: str) -> exp.Subquery:
        return exp.Subquery(this=source.copy(), alias=exp.TableAlias(this=exp.to_identifier(alias)))

    def count(source: exp.Expr, alias: str) -> exp.Expr:
        inner = exp.select(exp.Count(this=exp.Star())).from_(wrapped(source, alias))
        return exp.Subquery(this=inner)

    def side(source: exp.Expr, alias: str) -> exp.Select:
        # an operand of EXCEPT is a plain SELECT: a side that starts with WITH stays valid
        return exp.select(exp.Star()).from_(wrapped(source, alias))

    only_mine = exp.except_(side(mine, "m"), side(theirs, "t"), distinct=True)
    only_theirs = exp.except_(side(theirs, "t"), side(mine, "m"), distinct=True)
    return exp.select(
        exp.alias_(count(mine, "c"), "consumer_rows"),
        exp.alias_(count(theirs, "r"), "reference_rows"),
        exp.alias_(count(only_mine, "d"), "only_consumer"),
        exp.alias_(count(only_theirs, "e"), "only_reference"),
    )


def count_columns(tree: exp.Expr) -> frozenset[int]:
    """The positions of the output columns of a query that are a plain ``COUNT``: over no row
    such a column is 0, where another aggregate is NULL; ``COUNT(...) FILTER (...)`` is one too.
    A set operation has none here."""
    if not isinstance(tree, exp.Select):
        return frozenset()

    def plain(node: exp.Expr) -> bool:
        return isinstance(node.this if isinstance(node, exp.Filter) else node, exp.Count)

    return frozenset(i for i, column in enumerate(tree.selects) if plain(column.unalias()))


def value_query(theirs: exp.Expr) -> exp.Select:
    """One count: the distinct rows of the reference that hold a value. 0 says the reference
    read no row: it returned none, or one with NULL in every column, or 0 in a column that is
    a ``COUNT``, as an aggregate over no row does. Such a row is taken out with EXCEPT, which
    needs the number of columns; a reference that selects ``*`` has no number to read here,
    and then every row is counted."""

    def wrapped(source: exp.Expr, alias: str) -> exp.Subquery:
        return exp.Subquery(this=source.copy(), alias=exp.TableAlias(this=exp.to_identifier(alias)))

    rows: exp.Query = exp.select(exp.Star()).from_(wrapped(theirs, "v"))
    selects = theirs.selects if isinstance(theirs, exp.Query) else []
    if selects and not theirs.is_star:
        counts = count_columns(theirs)
        nothing = [
            exp.Literal.number(0) if i in counts else exp.Null() for i in range(len(selects))
        ]
        rows = exp.except_(rows, exp.select(*nothing), distinct=True)
    inner = exp.select(exp.Count(this=exp.Star())).from_(wrapped(rows, "w"))
    return exp.select(exp.alias_(exp.Subquery(this=inner), "reference_values"))


# Types that sqlglot reads as types with a fraction and writes for SQLite by a name SQLite does not
# know. The three left out are written as REAL.
NOT_REAL_ON_SQLITE = exp.DataType.REAL_TYPES - {
    exp.DType.DOUBLE,
    exp.DType.FLOAT,
    exp.DType.DECIMAL,
}


def _cast_divided_to_real(tree: exp.Expr) -> None:
    """For SQLite, cast a side of a division to REAL where it is cast to a type SQLite has not.

    In a layer ``a / b`` keeps its fraction. sqlglot adds no cast when a side is already cast to a
    type with a fraction, such as BIGDECIMAL, but SQLite keeps a whole number whole there. Only a
    side of a division changes: elsewhere a whole number that a float cannot hold stays exact."""
    for division in tree.find_all(exp.Div, exp.SafeDivide):
        if division.args.get("typed"):  # read in a dialect where whole numbers drop the fraction
            continue
        for side in (division.this, division.expression):
            if isinstance(side, exp.Cast) and side.to.this in NOT_REAL_ON_SQLITE:
                side.set("to", exp.DataType.build("double"))


def _written_as_its_argument(node: exp.Expr, dialect: str) -> exp.Expr:
    """What the text of the engine holds in place of a function of one argument that sqlglot writes
    as that argument alone, such as ``CONCAT(a)``; any other expression as it is."""

    def text(part: exp.Expr) -> str:
        return part.sql(dialect=dialect, comments=False, unsupported_level=ErrorLevel.IGNORE)

    while isinstance(node, exp.Func):
        arguments = list(node.iter_expressions())
        if len(arguments) != 1 or text(node) != text(arguments[0]):
            break
        node = arguments[0]
    return node


# The matches that sqlglot writes for PostgreSQL as an operator: ``x ~ p`` and ``x ~* p``.
MATCHES = (exp.RegexpLike, exp.RegexpILike)
# What PostgreSQL reads as one operand wherever it stands in a text join, as sqlglot writes it.
ONE_OPERAND = (
    exp.Boolean,
    exp.Case,
    exp.Cast,
    exp.Column,
    exp.Literal,
    exp.Null,
    exp.Paren,
    exp.Subquery,
)


def _is_join(node: exp.Expr) -> bool:
    """``||``, or ``CONCAT`` of two or more arguments, which sqlglot writes as ``||`` for
    PostgreSQL. ``CONCAT_WS``, for sqlglot a kind of ``CONCAT``, has no ``||`` there."""
    if isinstance(node, exp.Concat):
        return len(node.expressions) > 1 and not isinstance(node, exp.ConcatWs)
    return isinstance(node, exp.DPipe)


def _operands(join: exp.Expr) -> list[exp.Expr]:
    return list(join.expressions) or [join.this, join.expression]


def _enclose(node: exp.Expr, outer: exp.Expr) -> None:
    # the node itself and not a copy: a call or a join inside it is still to come
    node.replace(outer)
    outer.set("this", node)


def _under_collation(node: exp.Expr) -> tuple[exp.Expr, exp.Expr]:
    """The expression that a ``COLLATE`` stands on, or the node, and what PostgreSQL gets for it."""
    written = _written_as_its_argument(node, "postgres")
    while isinstance(written, exp.Collate):
        node = written.this
        written = _written_as_its_argument(node, "postgres")
    return node, written


def _enclose_join(node: exp.Expr, join: exp.Expr) -> None:
    """Put parentheses around a join, which is what PostgreSQL gets for ``node``.

    They change what an operator inside takes: in ``x ~ ('a' || j ->> k)`` it would take the joined
    text. So each operand that is not surely one for PostgreSQL gets its own. A match is left to
    ``_keep_match_whole``."""
    operands = _operands(join)
    while operands:
        operand, written = _under_collation(operands.pop())
        if _is_join(written):
            operands += _operands(written)
        elif not isinstance(written, (*ONE_OPERAND, *MATCHES)):
            _enclose(operand, exp.Paren())
    _enclose(node, exp.Paren())


def _keep_match_whole(match: exp.Expr, join: exp.Expr) -> None:
    """Make a match one operand of the join it stands in. An argument of ``CONCAT`` is taken as a
    text, so it is cast to one: PostgreSQL has no ``||`` for two truth values. An operand of ``||``
    gets parentheses only: PostgreSQL also appends a truth value to an array with it."""
    if isinstance(join, exp.Concat):
        _enclose(match, exp.Cast(to=exp.DataType.build("text")))
    else:
        _enclose(match, exp.Paren())


def _starts_with_a_match(join: exp.Expr) -> bool:
    """Whether the first operand of the innermost first ``||`` is a match, so a truth value."""
    first = join
    while _is_join(first):
        join = first
        first = _under_collation(_operands(join)[0])[1]
    return isinstance(join, exp.DPipe) and isinstance(first, MATCHES)


def _parenthesise_patterns_and_joins(tree: exp.Expr) -> None:
    """For PostgreSQL, keep a ``REGEXP_LIKE`` beside a text join in the order the tree has.

    sqlglot writes the call as ``x ~ p``. PostgreSQL gives ``~`` and ``||`` one rank and reads from
    the left. So a pattern that is a join, and a call that is an operand of a join, are kept whole.
    ``REGEXP_I_LIKE``, which is ``x ~* p``, has the same rank and gets the same: one may stand in
    the pattern of the other, and a change of one alone changes what the other takes.

    A call that is a truth value beside a text also needs the grouping that sqlglot drops when it
    writes ``CONCAT``: ``CONCAT(1, REGEXP_LIKE(x, p) || 'y')`` is ``1 || ((x ~ p) || 'y')``, and a
    join under ``COLLATE``, which binds tighter than ``||``, is ``(a || b) COLLATE c``. A query with
    no such call stays as it is."""
    if tree.find(*MATCHES) is None:
        return
    for collation in list(tree.find_all(exp.Collate)):
        written = _written_as_its_argument(collation.this, "postgres")
        if _is_join(written):
            _enclose_join(collation.this, written)
    for match in list(tree.find_all(*MATCHES)):
        written = _written_as_its_argument(match.expression, "postgres")
        if _is_join(written):
            _enclose_join(match.expression, written)
    for join in list(tree.find_all(exp.DPipe, exp.Concat)):
        if not _is_join(join):
            continue
        after_a_match = False
        for position, operand in enumerate(_operands(join)):
            node, written = _under_collation(operand)
            if isinstance(written, MATCHES):
                _keep_match_whole(node, join)
                after_a_match = isinstance(join, exp.DPipe)
            elif position and _is_join(written):
                if after_a_match or _starts_with_a_match(written):
                    _enclose_join(node, written)


def render(tree: exp.Expr, dialect: str) -> str:
    if dialect == "sqlite":
        tree = tree.copy()
        _cast_divided_to_real(tree)
    elif dialect == "postgres":
        tree = tree.copy()
        _parenthesise_patterns_and_joins(tree)
    return tree.sql(dialect=dialect, identify=True)


def _sorted_conjuncts(node: exp.Expr) -> exp.Expr:
    if isinstance(node, exp.And):
        parts = list(node.flatten())
        return exp.and_(*sorted((_sorted_conjuncts(p) for p in parts), key=lambda p: p.sql()))
    return node


def normalise(sql: str) -> str:
    """The predicate-level form of a query: lower-case identifiers, no quoting, conjunctions
    sorted, literals kept, no comment. Two queries with the same form ask the same thing."""
    tree = sqlglot.parse_one(uncommented(sql))
    for ident in tree.find_all(exp.Identifier):
        ident.set("this", ident.name.lower())
        ident.set("quoted", False)
    tree = tree.transform(_sorted_conjuncts)
    return tree.sql(pretty=False)


# How two numbers are the same (D-030). A whole number is compared exactly. Another number of
# size 1 or more is compared to six decimal places. A smaller one is compared to SMALL_DIGITS
# significant digits, so that two different small numbers are not both 0; below ZERO a number is
# what float arithmetic leaves of 0. NaN is the same as NaN, as EXCEPT has it on DuckDB, SQLite
# (which stores NaN as NULL) and PostgreSQL.
SMALL_DIGITS = 7
ZERO = 1e-12
# An integer and a Decimal do not become a float on the way, which holds whole numbers only up to
# 2**53: from size 1 up a Decimal is rounded as a Decimal, with as many digits as it has (the
# default context stops at 28).
SIX_PLACES = Decimal("0.000001")
DIGITS = Context(MAX_PREC, ROUND_HALF_EVEN, MIN_EMIN, MAX_EMAX)


class _NaN:
    """The one value every NaN becomes: equal to itself only."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "NaN"


NAN = _NaN()


def _number(number: float) -> int | float | _NaN:
    if math.isnan(number):
        return NAN
    if math.isinf(number):
        return number
    if number.is_integer():
        return int(number)
    if abs(number) >= 1:
        return round(number, 6)
    if abs(number) < ZERO:
        return 0
    return float(f"{number:.{SMALL_DIGITS}g}")


def _exact(number: int | Decimal) -> int | float | Decimal | _NaN:
    if isinstance(number, int):
        return number
    if number.is_infinite() or -1 < number < 1:
        return _number(float(number))
    return number.quantize(SIX_PLACES, context=DIGITS)


def _cell(value: Any, as_float: bool = False) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return _number(value)
    if isinstance(value, Decimal) and value.is_nan():  # no float and no order: it may signal
        return NAN
    if isinstance(value, int | Decimal):
        # through Decimal an integer above the range of a float is an infinity, not an error
        return _number(float(Decimal(value))) if as_float else _exact(value)
    return str(value)


def _float_columns(rows: Iterable[Sequence[Any]]) -> set[int]:
    """The columns a side returns as floats. Every value counts, NULL aside: SQLite has no type
    for a column, and there one float among integers says nothing about the integers."""
    floats: dict[int, bool] = {}
    for row in rows:
        for i, value in enumerate(row):
            if value is not None:
                floats[i] = floats.get(i, True) and isinstance(value, float)
    return {i for i, only in floats.items() if only}


def holds_a_value(rows: Iterable[Sequence[Any]], counts: frozenset[int] = frozenset()) -> bool:
    """Whether a result read a row: some row holds a value. NULL is no value, and neither is
    0 in a column that is a ``COUNT`` (``counts``, from ``count_columns``). So no rows, and
    the one row an aggregate over no row returns, both read none."""
    return any(
        value is not None and not (i in counts and value == 0)
        for row in rows
        for i, value in enumerate(row)
    )


def same_rows(left: Iterable[Sequence[Any]], right: Iterable[Sequence[Any]]) -> bool:
    """The same rows, as multisets: order does not matter, duplicates do.

    A column one side returns as a float is compared as floats, as ``EXCEPT`` does on DuckDB and
    PostgreSQL: a mean is a NUMERIC from ``AVG`` and a DOUBLE from ``SUM / COUNT``. So there an
    integer the float cannot hold is the same as the float beside it."""
    sides = [list(left), list(right)]
    floats = _float_columns(sides[0]) | _float_columns(sides[1])
    mine, theirs = (
        Counter(tuple(_cell(value, i in floats) for i, value in enumerate(row)) for row in rows)
        for rows in sides
    )
    return mine == theirs
