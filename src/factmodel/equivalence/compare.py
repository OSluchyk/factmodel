"""Bind layer SQL to physical names, normalise it, and compare result sets."""

import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, ROUND_HALF_EVEN, Context, Decimal
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.dialects.sqlite import SQLite


def bind(sql: str, tables: Mapping[str, str]) -> exp.Expr:
    """Parse neutral SQL and replace each table named by an entity id with its physical name."""
    tree = sqlglot.parse_one(sql)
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


# what sqlglot reads ``UNNEST(...)`` and ``GENERATE_SERIES(...)`` as in a SELECT list
ROWS = (exp.Unnest, exp.Explode, exp.GenerateSeries)
# What gives a number made of the numbers inside it. Of VALUES only these arguments do.
ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod, exp.Neg, exp.Paren, exp.Abs)
CHOICES = (exp.Coalesce, exp.Nullif, exp.Greatest, exp.Least, exp.Sum, exp.Avg, exp.Min, exp.Max)
VALUES = {
    exp.Case: ("ifs", "default"),
    exp.If: ("true", "false"),
    exp.Filter: ("this",),
    exp.Window: ("this",),
}


def _round_as_a_double(node: exp.Expr) -> None:
    """Where the number of a chain is cast to a whole number, cast it to a double first: 2.5
    becomes 2 as in DuckDB, and as a decimal PostgreSQL makes it 3."""
    parent = node.parent
    while parent is not None and (
        isinstance(parent, ARITHMETIC + CHOICES) or node.arg_key in VALUES.get(type(parent), ())
    ):
        node, parent = parent, parent.parent
    if isinstance(parent, exp.Cast) and parent.to.is_type(*exp.DataType.INTEGER_TYPES):
        parent.set("this", exp.cast(node, exp.DType.DOUBLE, copy=False))


def _keep_fractions(tree: exp.Expr, sqlite: bool) -> None:
    """Keep the fraction in each chain of divisions that sqlglot leaves as it is.

    In a layer ``a / b`` keeps its fraction. For an engine that drops it between two whole
    numbers sqlglot casts the left side, unless a side is cast to a type with a fraction. It
    writes a chain in one pass and looks at its last division only, so in ``a / 2 / CAST(b AS
    DECIMAL)`` it leaves ``a / 2`` as it is. It is enough to change the first division, and that
    adds no level to a long chain.

    The types of ``a`` and ``b`` are not known here, and only a whole number may change its type:
    PostgreSQL has ``%`` and ``ROUND(x, 2)`` for a decimal and not for a double, and a REAL
    divided by a REAL is rounded to a REAL. There ``COALESCE`` with ``NULLIF(1.0, 1.0)``, a
    decimal that is NULL, makes a whole number a decimal and leaves a REAL, a double and a
    decimal what they are. It stands around the divisor, because the number before it may be an
    interval. SQLite has one type with a fraction, so a factor of 1.0 does it; so it has to on
    PostgreSQL for a divisor that returns rows, which ``COALESCE`` refuses."""
    real = exp.DataType.REAL_TYPES
    for first in list(tree.find_all(exp.Div)):
        if isinstance(first.this, exp.Div) or first.args.get("typed"):  # typed: as the engine does
            continue
        if first.this.is_type(*real) or first.expression.is_type(*real):
            continue
        node: exp.Expr = first
        while isinstance(node.parent, exp.Div) and node.arg_key == "this":
            node = node.parent
            if node.expression.is_type(*real):
                if sqlite or first.expression.find(*ROWS):
                    # on the right, so that ``a % 5 / 2`` stays grouped as it is
                    one = exp.Literal.number("1.0")
                    first.set("this", exp.Mul(this=first.this, expression=one))
                else:
                    one = exp.Literal.number("1.0")  # sqlglot reads the type of this as before
                    none = exp.Nullif(this=one, expression=one.copy())
                    divisor = exp.Coalesce(this=first.expression, expressions=[none])
                    first.set("expression", divisor)
                if not sqlite:
                    _round_as_a_double(node)
                break


def render(tree: exp.Expr, dialect: str) -> str:
    engine = sqlglot.Dialect.get_or_raise(dialect)
    if engine.TYPED_DIVISION:
        tree = tree.copy()
        _keep_fractions(tree, sqlite=isinstance(engine, SQLite))
    return tree.sql(dialect=dialect, identify=True)


def _sorted_conjuncts(node: exp.Expr) -> exp.Expr:
    if isinstance(node, exp.And):
        parts = list(node.flatten())
        return exp.and_(*sorted((_sorted_conjuncts(p) for p in parts), key=lambda p: p.sql()))
    return node


def normalise(sql: str) -> str:
    """The predicate-level form of a query: lower-case identifiers, no quoting, conjunctions
    sorted, literals kept. Two queries with the same form ask the same thing."""
    tree = sqlglot.parse_one(sql)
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
