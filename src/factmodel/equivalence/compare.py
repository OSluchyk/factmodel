"""Bind layer SQL to physical names, normalise it, and compare result sets."""

import math
import string
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, ROUND_HALF_EVEN, Context, Decimal
from typing import Any

import sqlglot
from sqlglot import exp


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


def _casts_to_list(node: exp.Expr) -> bool:
    return isinstance(node, exp.Cast) and bool(node.to.is_type(exp.DataType.Type.ARRAY))


def _expands(column: exp.Expr, dialect: str) -> bool:
    """Whether a column of a SELECT can stand for more columns than one: ``*``, ``COLUMNS(...)``,
    or ``UNNEST`` of anything but a list written out or cast to one, as DuckDB makes a column of
    each field of a struct; on PostgreSQL ``UNNEST`` is one column. A subquery in the column is
    one value."""
    if column.is_star:
        return True
    for node in column.walk(prune=lambda n: isinstance(n, exp.Query)):
        if isinstance(node, exp.Columns):
            return True
        if isinstance(node, exp.Unnest | exp.Explode) and dialect != "postgres":
            of = [node.this] if isinstance(node, exp.Explode) else node.expressions
            if len(of) != 1 or not (isinstance(of[0], exp.Array) or _casts_to_list(of[0])):
                return True
    return False


# DuckDB folds the letters A-Z of a name and no other: "A" is "a", and "É" is not "é"
_FOLD = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def _names(tree: exp.Expr, dialect: str) -> list[str] | None:
    """The names of the columns of a query, an empty text for one the engine names, or None when
    the SQL does not say how many there are. ``UNION BY NAME`` returns each name of its two sides
    once, and takes two names as one that differ in the case of A-Z only (``_FOLD``)."""
    if isinstance(tree, exp.Subquery):
        return _names(tree.this, dialect)
    if isinstance(tree, exp.Values):
        sizes = {len(row.expressions) for row in tree.expressions if isinstance(row, exp.Tuple)}
        return [""] * sizes.pop() if len(sizes) == 1 else None
    if isinstance(tree, exp.SetOperation):
        left, right = _names(tree.this, dialect), _names(tree.expression, dialect)
        if left is None or right is None:
            return None
        if not tree.args.get("by_name"):
            return left if len(left) == len(right) else None
        return list(dict.fromkeys(left + right)) if all(left + right) else None
    if not isinstance(tree, exp.Select) or any(
        _expands(column, dialect) for column in tree.selects
    ):
        return None
    named = (exp.Alias, exp.Column)
    return [
        c.alias_or_name.translate(_FOLD) if isinstance(c, named) else "" for c in tree.selects
    ] or None


def width(tree: exp.Expr, dialect: str = "") -> int | None:
    """The number of columns a query returns, or None when its SQL does not say: a column of it
    can stand for more than one, or it puts two queries together by the names of their columns
    and leaves one to the engine to name."""
    names = _names(tree, dialect)
    return None if names is None else len(names)


# A text in a form no collation reads, and NULL for another value: an engine groups 'a' and 'A'
# under a collation that takes them as one, and a local run compares the text itself.
_CATEGORY = (
    "CAST(PG_TYPEOF({0}) AS OID) IN "
    "(SELECT t.oid FROM pg_catalog.pg_type AS t WHERE t.typcategory IN (%s))"
)
_IS_TEXT = {
    "sqlite": "TYPEOF({0}) = 'text'",
    "duckdb": "TYPEOF({0}) = 'VARCHAR'",
    "postgres": _CATEGORY % "'S'",
}
_BYTES = {
    "sqlite": "HEX({0})",
    "duckdb": "ENCODE(CAST({0} AS TEXT))",
    "postgres": "CONVERT_TO(CONCAT({0}), 'UTF8')",
}
# A value made of others: a list, a struct, a row, a range. An engine can take two of them as equal
# that it writes in two ways ('a' and 'A' under a collation, an interval of 1 day and one of 24
# hours), and only a local run says whether they are the same. SQLite has none.
_IS_NESTED = {
    "duckdb": (
        "(STRPOS(TYPEOF({0}), '[') > 0 "
        "OR SPLIT_PART(TYPEOF({0}), '(', 1) IN ('STRUCT', 'MAP', 'UNION', 'VARIANT'))"
    ),
    "postgres": _CATEGORY % "'A', 'C', 'P', 'R'",
}
NESTS = frozenset(_IS_NESTED)


def _wrapped(source: exp.Expr, alias: str) -> exp.Subquery:
    """A query as a table. A query in parentheses, or ``VALUES`` with a name, is one everywhere
    but no statement of every engine: as the body of a WITH it runs only where it runs alone, as
    a local run has it."""
    inner = source.copy()
    if not isinstance(source, exp.Select | exp.SetOperation):
        inner = exp.select(exp.Star()).from_("fact_side").with_("fact_side", as_=inner)
    return exp.Subquery(this=inner, alias=exp.TableAlias(this=exp.to_identifier(alias)))


def count_query(
    mine: exp.Expr, theirs: exp.Expr, mode: str = "same_rows", dialect: str = ""
) -> exp.Select:
    """Counts only: the rows on each side and, for ``same_rows`` on two sides of one known width,
    the distinct rows of each side that the other does not hold the same number of times. Where a
    width is not known or the two differ, no query compares the rows, and the reader of the
    counts decides. A width read from the SQL is held against the engine: a side that returns
    another number of columns fails the query. Built as an AST so every dialect gets its own
    set-operation syntax; ``dialect`` names the functions that read a text without its collation.
    An engine that has nested values gives one count more, ``nested_unmatched``: the distinct rows
    with such a value that the reference does not hold the same number of times once these are
    compared as they are written. Above 0 beside no other difference, no one can tell here."""

    def count(source: exp.Expr, alias: str) -> exp.Expr:
        inner = exp.select(exp.Count(this=exp.Star())).from_(_wrapped(source, alias))
        return exp.Subquery(this=inner)

    def side(source: exp.Expr, alias: str) -> exp.Select:
        # an operand of a set operation is a plain SELECT: a side that starts with WITH stays valid
        return exp.select(exp.Star()).from_(_wrapped(source, alias))

    def named(source: exp.Expr, columns: int) -> exp.Expr:
        # no row, but a name for each column, and an error of the engine on another width
        head = exp.select(*(exp.alias_(exp.Null(), f"c{i}") for i in range(columns)))
        return exp.union(head.where(exp.false()), side(source, "s"), distinct=False)

    columns, others = width(mine, dialect), width(theirs, dialect)
    known = mode == "same_rows" and columns is not None and others is not None
    query = exp.select(
        exp.alias_(count(named(mine, columns or 0) if known else mine, "c"), "consumer_rows"),
        exp.alias_(count(named(theirs, others or 0) if known else theirs, "r"), "reference_rows"),
    )
    if not known or columns is None or columns != others:
        return query

    names = [f"c{i}" for i in range(columns)]

    def sql(form: str) -> exp.Expr:
        return sqlglot.parse_one(form, dialect=dialect)

    def written(*kinds: str) -> list[exp.Expr]:
        # a value of one of the kinds as it is written, NULL for another
        texts = [
            f"CASE WHEN {' OR '.join(kind.format(c) for kind in kinds)} "
            f"THEN {_BYTES[dialect].format(c)} END"
            for c in names
        ]
        # one key where the engine has a row: PostgreSQL returns 1664 columns at most
        return [sql(f"ROW({', '.join(texts)})")] if dialect in NESTS else [sql(t) for t in texts]

    def grouped(
        source: exp.Expr, other: exp.Expr, texts: list[exp.Expr], where: exp.Expr | None = None
    ) -> exp.Select:
        # no row of the other side, but its types: two values that are one value in the common
        # type of a column are counted together, as EXCEPT compares them
        none = side(other, "o").where(exp.false())
        typed = exp.union(named(source, columns), none, distinct=False)
        # the keys are grouped by position, so that each is written once
        keys = [*(exp.column(c) for c in names), *(t.copy() for t in texts)]
        rows = exp.select(*keys, exp.Count(this=exp.Star())).from_(_wrapped(typed, "g"))
        if where is not None:
            rows = rows.where(where.copy())
        return rows.group_by(*(exp.Literal.number(i) for i in range(1, len(keys) + 1)))

    texts = written(_IS_TEXT[dialect]) if dialect in _IS_TEXT else []
    only_mine = exp.except_(
        grouped(mine, theirs, texts), grouped(theirs, mine, texts), distinct=True
    )
    only_theirs = exp.except_(
        grouped(theirs, mine, texts), grouped(mine, theirs, texts), distinct=True
    )
    query = query.select(
        exp.alias_(count(only_mine, "d"), "consumer_unmatched"),
        exp.alias_(count(only_theirs, "e"), "reference_unmatched"),
    )
    if dialect not in NESTS:
        return query
    nested = _IS_NESTED[dialect]
    texts = written(_IS_TEXT[dialect], nested)
    where = sql(" OR ".join(nested.format(c) for c in names))
    other = exp.except_(
        grouped(mine, theirs, texts, where), grouped(theirs, mine, texts, where), distinct=True
    )
    return query.select(exp.alias_(count(other, "f"), "nested_unmatched"))


def count_columns(tree: exp.Expr) -> frozenset[int]:
    """The positions of the output columns of a query that are a plain ``COUNT``: over no row
    such a column is 0, where another aggregate is NULL; ``COUNT(...) FILTER (...)`` is one too.
    A set operation has none here."""
    if not isinstance(tree, exp.Select):
        return frozenset()

    def plain(node: exp.Expr) -> bool:
        return isinstance(node.this if isinstance(node, exp.Filter) else node, exp.Count)

    return frozenset(i for i, column in enumerate(tree.selects) if plain(column.unalias()))


# The rows of ``v`` that hold a value, told from each cell as JSON: an engine knows how many
# columns a row has where the SQL does not say, NULL inside JSON is no value to a local run
# either, and no two values need to be compared, which PostgreSQL cannot do for each type. A cell
# has its place in the row, so a 0 in the place of a ``COUNT`` (``{counts}``) is told too.
_ZERO = "'^(-?0([.]0+)?|false)$'"
_CELLS = {
    "duckdb": (
        "SELECT COUNT(DISTINCT CAST(w.cells AS TEXT)) FROM "
        "(SELECT LIST_VALUE(*COLUMNS(*)) AS cells FROM "
        # of a UNION a local run reads the value it holds
        "(SELECT CASE WHEN STARTS_WITH(TYPEOF(COLUMNS(*)), 'UNION(') "
        "THEN LIST_EXTRACT(JSON_EXTRACT(TO_JSON(COLUMNS(*)), '$.*'), 1) "
        "ELSE TO_JSON(COLUMNS(*)) END FROM v) AS j) AS w "
        "WHERE EXISTS(SELECT 1 FROM RANGE(1, LEN(w.cells) + 1) AS e(i) "
        "WHERE COALESCE(JSON_TYPE(LIST_EXTRACT(w.cells, e.i)), 'NULL') <> 'NULL' "
        "AND NOT (e.i IN ({counts}) "
        f"AND REGEXP_MATCHES(CAST(LIST_EXTRACT(w.cells, e.i) AS TEXT), {_ZERO})))"
    ),
    # json can hold the escape of a character no text of PostgreSQL holds, and JSON_EACH stops at it
    "postgres": (
        "SELECT COUNT(DISTINCT CAST(ROW_TO_JSON(ROW(v.*)) AS TEXT)) FROM v "
        "WHERE EXISTS(SELECT 1 FROM JSON_EACH(CAST(REGEXP_REPLACE("
        "CAST(ROW_TO_JSON(ROW(v.*)) AS TEXT), '\\\\u[0-9a-fA-F]{4}', "
        "'\\\\u0001', 'g') AS JSON)) AS e "
        "WHERE JSON_TYPEOF(e.value) <> 'null' "
        "AND NOT (CAST(SUBSTRING(e.key, 2) AS INTEGER) IN ({counts}) "
        f"AND CAST(e.value AS TEXT) ~ {_ZERO}))"
    ),
}


def value_query(theirs: exp.Expr, dialect: str = "") -> exp.Select | None:
    """One count: the distinct rows of the reference that hold a value. 0 says the reference
    read no row: it returned none, or one with NULL in every column, or 0 in a column that is
    a ``COUNT``, as an aggregate over no row does. DuckDB and PostgreSQL look at each cell of a
    row (``_CELLS``). Elsewhere such a row is taken out with EXCEPT: it is written out where the
    SQL says how many columns there are (``width``), and where it does not, an outer join that
    meets nothing gives NULL in each column of the reference.

    None when no query can tell: elsewhere the place of a ``COUNT`` beside a ``*`` is not known."""
    counts = count_columns(theirs)
    if dialect in _CELLS:
        places = ", ".join(str(i + 1) for i in sorted(counts)) or "0"
        inner = sqlglot.parse_one(_CELLS[dialect].replace("{counts}", places), dialect=dialect)
        for table in list(inner.find_all(exp.Table)):
            if table.name == "v":
                table.replace(_wrapped(theirs, "v"))
        return exp.select(exp.alias_(exp.Subquery(this=inner), "reference_values"))
    if counts and theirs.is_star:
        return None
    rows: exp.Query = exp.select(exp.Star()).from_(_wrapped(theirs, "v"))
    selects = theirs.selects if isinstance(theirs, exp.Query) else []
    if counts or (selects and width(theirs, dialect) == len(selects)):
        nothing = exp.select(
            *(exp.Literal.number(0) if i in counts else exp.Null() for i in range(len(selects)))
        )
    else:
        one = exp.select(exp.alias_(exp.Literal.number(1), "one"))
        nothing = exp.select(exp.Column(this=exp.Star(), table=exp.to_identifier("n")))
        nothing = nothing.from_(_wrapped(one, "o")).join(
            _wrapped(theirs, "n"), on=exp.false(), join_type="left"
        )
    rows = exp.except_(rows, nothing, distinct=True)
    counted = exp.select(exp.Count(this=exp.Star())).from_(_wrapped(rows, "w"))
    return exp.select(exp.alias_(exp.Subquery(this=counted), "reference_values"))


def render(tree: exp.Expr, dialect: str) -> str:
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
