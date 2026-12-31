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


# The arithmetic and bitwise operators of two operands, which SQLite binds looser than ``||``. In
# the neutral dialect the first five bind tighter, and the other four have the rank of ``||``.
# Comparisons and logical operators are looser on SQLite too and are not treated here.
LOOSER_THAN_JOIN_ON_SQLITE = (
    exp.Add,
    exp.Sub,
    exp.Mul,
    exp.Div,
    exp.Mod,
    exp.BitwiseAnd,
    exp.BitwiseOr,
    exp.BitwiseLeftShift,
    exp.BitwiseRightShift,
)


def _joined(node: exp.Expr) -> list[exp.Expr]:
    """The operands of a text join: ``||``, or ``CONCAT`` of two or more arguments, which sqlglot
    writes as ``||`` for SQLite. ``CONCAT_WS``, for sqlglot a kind of ``CONCAT``, has no ``||``."""
    if isinstance(node, exp.DPipe):
        return [node.this, node.expression]
    if isinstance(node, exp.Concat) and not isinstance(node, exp.ConcatWs):
        return node.expressions if len(node.expressions) > 1 else []
    return []


def _stands_beside_a_join(node: exp.Expr) -> bool:
    """Whether the select item or the clause that holds this expression has a text join too."""
    while node.parent is not None and not isinstance(node.parent, exp.Query):
        node = node.parent
    return any(_joined(join) for join in node.find_all(exp.DPipe, exp.Concat))


def _parenthesise(node: exp.Expr) -> None:
    # not exp.paren: it copies the node, and what is still to be done inside it would be lost
    paren = exp.Paren()
    node.replace(paren)
    paren.set("this", node)


def _parenthesise_joined_operations(tree: exp.Expr) -> None:
    """For SQLite, put parentheses around an operation that is an operand of a text join.

    The tree says ``a || (b + 1)`` and sqlglot writes ``a || b + 1``, which SQLite reads as
    ``(a || b) + 1``. sqlglot also writes some calls as their first argument alone, such as
    ``GREATEST(b + 1)``. In an expression with a text join that argument gets parentheses first:
    else ``a || GREATEST(b + 1) * 2`` is right about the join and wrong about the product."""

    def text(node: exp.Expr) -> str:
        return node.sql(dialect="sqlite", comments=False, unsupported_level=ErrorLevel.IGNORE)

    for call in list(tree.find_all(exp.Func, exp.IgnoreNulls, exp.RespectNulls)):
        argument = next(call.iter_expressions(), None)
        if (
            argument is not None
            and (isinstance(argument, exp.Binary | exp.Predicate | exp.Not) or _joined(argument))
            and _stands_beside_a_join(call)
            and text(call) == text(argument)
        ):
            _parenthesise(argument)
    for join in list(tree.find_all(exp.DPipe, exp.Concat)):
        for operand in _joined(join):
            if isinstance(operand, LOOSER_THAN_JOIN_ON_SQLITE):
                _parenthesise(operand)
        if _joined(join) and isinstance(join.parent, exp.Neg | exp.BitwiseNot):
            _parenthesise(join)  # -CONCAT(a, b): a sign binds tighter than the join


def render(tree: exp.Expr, dialect: str) -> str:
    if dialect == "sqlite":
        tree = tree.copy()
        _cast_divided_to_real(tree)
        _parenthesise_joined_operations(tree)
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
