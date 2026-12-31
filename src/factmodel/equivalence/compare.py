"""Bind layer SQL to physical names, normalise it, and compare result sets."""

import math
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, ROUND_HALF_EVEN, Context, Decimal
from typing import Any

import sqlglot
from sqlglot import exp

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


COMPARISONS = (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE)
NULL_SAFE = (exp.NullSafeEQ, exp.NullSafeNEQ)
COMPARED = (*COMPARISONS, *NULL_SAFE)
# What sqlglot writes with a NOT in front when it is negated. ``x NOT LIKE p`` keeps its NOT inside.
NEGATED_IN_FRONT = (exp.In, exp.Between, exp.Glob, exp.SimilarTo, exp.RegexpLike)
# An operand that no operator beside it can split, and a quantifier, which takes no parentheses.
ONE_OPERAND = (
    exp.Column,
    exp.Literal,
    exp.Boolean,
    exp.Null,
    exp.Paren,
    exp.Subquery,
    exp.Tuple,
    exp.Any,
    exp.All,
)


def _null_safe_paren(node: exp.Expr) -> bool:
    """Whether a node is parentheses that sqlglot puts around ``<=>`` and each side of it."""
    return isinstance(node, exp.Paren) and (
        isinstance(node.this, NULL_SAFE) or isinstance(node.parent, NULL_SAFE)
    )


def _in_predicate(node: exp.Expr) -> bool:
    """Whether a node is an operator that holds a comparison together: not AND or OR, which bind
    looser than NOT, not parentheses of the query, and not a function such as ``REGEXP_LIKE``."""
    if isinstance(node, exp.Not | exp.Escape) or _null_safe_paren(node):
        return True
    return isinstance(node, exp.Predicate) and not isinstance(node, exp.Func)


def _in_condition(node: exp.Expr) -> bool:
    return isinstance(node, exp.And | exp.Or | exp.Paren) or _in_predicate(node)


def _negated_part(node: exp.Expr) -> bool:
    if not isinstance(node, exp.Not):
        return False
    negated = node.this.this if isinstance(node.this, exp.Escape) else node.this
    return isinstance(negated, NEGATED_IN_FRONT)


def _before_a_comparison(part: exp.Expr) -> bool:
    """Whether a comparison follows a node in the text, so that a NOT there would take it in."""
    while isinstance(part.parent, COMPARISONS):
        if part is part.parent.this:
            return True
        part = part.parent
    return False


def _operators(top: exp.Expr, inside: Callable[[exp.Expr], bool]) -> Iterator[exp.Expr]:
    """The nodes from ``top`` down to the operands, as long as they are ``inside``."""
    rest = [top]
    while rest:
        node = rest.pop()
        yield node
        rest += [child for child in node.iter_expressions() if inside(child)]


def _arguments(chain: exp.Expr) -> Iterator[exp.Expr]:
    """The conditions that are an argument of a function in a chain of comparisons, in functions of
    functions too, but not inside parentheses of the query."""

    def left_out(node: exp.Expr) -> bool:
        return isinstance(node, exp.Paren | exp.Query) and not _null_safe_paren(node)

    for node in chain.walk(prune=left_out):
        condition = isinstance(node, exp.Predicate | exp.Connector | exp.Not | exp.Escape)
        if condition and node is not chain and node.parent and not _in_condition(node.parent):
            yield node


def _looped(condition: exp.Expr) -> bool:
    """Whether sqlglot hung the FOR of a list comprehension on an operand of a condition."""
    return any(
        isinstance(child, exp.Comprehension)
        for operator in _operators(condition, _in_condition)
        for child in operator.iter_expressions()
    )


def _parenthesise(node: exp.Expr) -> None:
    """Put parentheses around a node inside a tree. The node itself moves and not a copy, so what
    a caller has found inside it is still in the tree."""
    paren = exp.Paren()
    node.replace(paren)
    paren.set("this", node)


def _parenthesise_negated_operands(tree: exp.Expr, chains: bool) -> None:
    """Keep a negated part, such as ``x NOT IN (1)``, one operand of a comparison.

    The tree of ``x NOT IN (1) < y`` says ``(NOT x IN (1)) < y`` and sqlglot writes
    ``NOT x IN (1) < y``, which every engine reads as ``NOT (x IN (1) < y)``.

    After the last comparison the NOT takes in nothing else, and the text stays as it is.

    The NOT in front also held together what follows it, so parentheses around the negated part
    alone would give a third reading: SQLite reads ``(NOT x IN (1)) = y LIKE z`` as
    ``((NOT x IN (1)) = y) LIKE z``, and in ``CONCAT('a', x NOT IN (1) = y)``, which is written with
    ``||``, it would join the text to the negated part. So the operands of the comparisons
    around such a part get parentheses, and so do each condition that is an argument of a function
    there, and the condition as a whole. What stands beside the comparisons with AND or OR, and
    what the query has in parentheses, was not held by the NOT and keeps its text.

    With ``chains``, so does a comparison that is an operand of a comparison. DuckDB and PostgreSQL
    refuse ``a = b = c``, and ``a = NOT x IN (1) = c`` runs there only because the NOT takes the
    second comparison with it. SQLite reads such a chain as the tree is, and a long one with
    parentheses is too deep for some versions of it.

    In ``[x NOT IN (1) = y FOR x IN z]`` sqlglot hangs the FOR on ``y``, inside the condition, so
    no parentheses are right there and the text stays as it is."""
    whole_conditions: dict[int, tuple[exp.Expr, bool]] = {}  # by id, with _looped
    for part in list(tree.find_all(exp.Not)):
        if part.parent is None or not _negated_part(part) or not _before_a_comparison(part):
            continue
        chain = part.parent
        while chain.parent is not None and _in_predicate(chain.parent):
            chain = chain.parent
        whole = chain
        while whole.parent is not None and _in_condition(whole.parent):
            whole = whole.parent
        if id(whole) not in whole_conditions:
            whole_conditions[id(whole)] = (whole, _looped(whole))
        if whole_conditions[id(whole)][1]:
            continue
        operands = [
            child
            for node in _operators(chain, _in_predicate)
            if isinstance(node, COMPARED)
            for child in node.iter_expressions()
            if chains or not isinstance(child, COMPARISONS)
        ]
        arguments = [node for node in _arguments(chain) if not _looped(node)]
        for node in operands + arguments:
            if not isinstance(node, ONE_OPERAND) and not isinstance(node.parent, exp.Paren):
                _parenthesise(node)
    for whole, looped in whole_conditions.values():
        if not looped and whole.parent is not None and not isinstance(whole, exp.Paren):
            _parenthesise(whole)


def render(tree: exp.Expr, dialect: str) -> str:
    tree = tree.copy()
    _parenthesise_negated_operands(tree, chains=dialect != "sqlite")
    if dialect == "sqlite":
        _cast_divided_to_real(tree)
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
