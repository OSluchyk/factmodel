"""Bind layer SQL to physical names, normalise it, and compare result sets."""

import hashlib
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


# The types whose values an engine takes as equal exactly when a local run does, a text aside: that
# is compared without its collation, which can take 'a' and 'A' as one. Of a value of another type
# (a list, a struct, json, an interval) only what the engine writes is compared: it can take two of
# them as equal and a local run not, or the other way round, so another text proves nothing.
_POSTGRES_TYPE = "CAST(PG_TYPEOF({0}) AS TEXT)"
_KNOWN = {
    "duckdb": (
        "(TYPEOF({0}) IN ('BOOLEAN', 'TINYINT', 'SMALLINT', 'INTEGER', 'BIGINT', 'HUGEINT', "
        "'UTINYINT', 'USMALLINT', 'UINTEGER', 'UBIGINT', 'UHUGEINT', 'FLOAT', 'DOUBLE', 'DATE', "
        "'TIME', 'TIMESTAMP', 'TIMESTAMP WITH TIME ZONE', 'UUID', 'BLOB', 'VARCHAR') "
        "OR (SPLIT_PART(TYPEOF({0}), '(', 1) IN ('DECIMAL', 'ENUM') "
        "AND RIGHT(TYPEOF({0}), 1) = ')'))"
    ),
    "postgres": (
        f"({_POSTGRES_TYPE} IN ('boolean', 'smallint', 'integer', 'bigint', 'numeric', 'real', "
        "'double precision', 'oid', 'date', 'time without time zone', "
        "'timestamp without time zone', 'timestamp with time zone', 'uuid', 'bytea', 'text', "
        f"'character varying', 'character', 'name', 'citext') "
        f"OR RIGHT({_POSTGRES_TYPE}, 7) = '.citext' "
        "OR CAST(PG_TYPEOF({0}) AS OID) IN (SELECT e.enumtypid FROM pg_catalog.pg_enum AS e))"
    ),
}
# The same text of two types is not the same value either (the lists ['1'] and [1] of DuckDB), so
# the type is read on each side, before the engine puts the two sides together in one.
# The engines with values of other types; SQLite has none.
WRITES = frozenset(_KNOWN)
_TYPE = {"duckdb": "TYPEOF({0})", "postgres": _POSTGRES_TYPE}
# DuckDB writes the number 1 and the text '1' alike in a UNION and in a VARIANT, so the same text
# proves nothing there: {side} makes such a value differ from every value of the other side.
_DUCKDB_WRITTEN = (
    "CASE WHEN STRPOS(TYPEOF({0}), 'VARIANT') > 0 OR STRPOS(TYPEOF({0}), 'UNION(') > 0 "
    "THEN CASE WHEN {0} IS NULL THEN NULL ELSE '{side}' END "
    "ELSE CONCAT(CAST({0} AS TEXT), ' ', CAST(TO_JSON({0}) AS TEXT)) END"
)


def _name(part: str, *trees: exp.Expr) -> str:
    """A name for a WITH, made from the SQL beside it: a table of that name would be hidden, also
    one that only a macro of the engine reads."""
    held = "\n".join(tree.sql() for tree in trees)
    return f"{part}_{hashlib.sha256(held.encode()).hexdigest()[:16]}"


def _wrapped(source: exp.Expr, alias: str) -> exp.Subquery:
    """A query as a table. A query in parentheses, or ``VALUES`` with a name, is one everywhere
    but no statement of every engine: as the body of a WITH it runs only where it runs alone, as
    a local run has it."""
    inner = source.copy()
    if not isinstance(source, exp.Select | exp.SetOperation):
        name = _name("side", source)
        inner = exp.select(exp.Star()).from_(name).with_(name, as_=inner)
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
    An engine that has values of other types than ``_KNOWN`` leaves them out of these two and gives
    one count more, ``written_unmatched``: the same for the consumer once such a value is compared
    as it is written. Where the engine must change the type of such a value to put the two sides
    together, the first two are 0 and this one is 1. Above 0 beside no other difference, nothing
    here can tell."""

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
    if mode != "same_rows" or columns is None or columns != others:
        if mode == "same_rows" and columns is not None and others is not None:
            mine, theirs = named(mine, columns), named(theirs, others)
        return exp.select(
            exp.alias_(count(mine, "c"), "consumer_rows"),
            exp.alias_(count(theirs, "r"), "reference_rows"),
        )

    names = [f"c{i}" for i in range(columns)]

    def sql(form: str) -> exp.Expr:
        return sqlglot.parse_one(form, dialect=dialect)

    def row(form: str) -> exp.Expr:
        return sql(f"ROW({', '.join(form.format(c) for c in names)})")

    known = _KNOWN.get(dialect, "")
    keys: list[exp.Expr] = [exp.column(c) for c in names]
    unlike: list[exp.Expr] = []
    if dialect == "sqlite":
        keys += [sql(f"CASE WHEN TYPEOF({c}) = 'text' THEN HEX({c}) END") for c in names]
    elif dialect == "duckdb":
        keys = [sql(f"CASE WHEN {known.format(c)} THEN {c} END") for c in names]
        text = (
            "(TYPEOF({0}) = 'VARCHAR' "
            "OR (STARTS_WITH(TYPEOF({0}), 'ENUM(') AND RIGHT(TYPEOF({0}), 1) = ')'))"
        )
        keys.append(row(f"CASE WHEN {text} THEN ENCODE(CAST({{0}} AS TEXT)) END"))
        unlike = [
            row(f"CASE WHEN NOT {known} THEN {_DUCKDB_WRITTEN.replace('{side}', side_)} END")
            for side_ in ("consumer", "reference")
        ]
    elif dialect == "postgres":
        # one key for the row: a result has 1664 columns at most. JSONB compares two numbers by
        # their value and two texts by their bytes, and any row of it can be grouped
        keys = [exp.func("TO_JSONB", row(f"CASE WHEN {known} THEN TO_JSON({{0}}) END"))]
        written = row(f"CASE WHEN NOT {known} THEN CAST({{0}} AS TEXT) END")
        unlike = [exp.func("TO_JSONB", written)] * 2

    keyed = [exp.alias_(key, f"k{i}") for i, key in enumerate(keys)]
    written_by = [[exp.alias_(other, "written")] for other in unlike] or [[], []]

    if unlike:
        # the type of each value of another type, as a text: "own" is read before the two sides are
        # put together and "types" after
        named_type = f"CASE WHEN CAST({{0}} AS TEXT) IS NOT NULL AND NOT {known} "
        named_type += f"THEN {_TYPE[dialect]} END"
        types = exp.cast(exp.func("TO_JSON", row(named_type)), "TEXT")
        changed = exp.case().when(exp.column("own").neq(types), exp.Literal.number(1))
        keyed += [exp.alias_(changed, "changed"), exp.column("own")]

    def rows(source: exp.Expr, beside: exp.Expr, written: list[exp.Expr]) -> exp.Select:
        # no row of the other side, but its types: two values that are one value in the common
        # type of a column are counted together, as EXCEPT compares them
        none = side(beside, "o").where(exp.false())
        own = named(source, columns)
        if unlike:
            own = exp.select(exp.Star(), exp.alias_(types.copy(), "own")).from_(_wrapped(own, "t"))
            none = none.select(exp.alias_(exp.cast(exp.Null(), "TEXT"), "own"))
        typed = exp.union(own, none, distinct=False)
        return exp.select(*(key.copy() for key in [*keyed, *written])).from_(_wrapped(typed, "g"))

    def grouped(table: str, by: list[str]) -> exp.Select:
        found = exp.select(*(exp.column(key) for key in by), exp.Count(this=exp.Star()))
        return found.from_(table).group_by(*(exp.column(key) for key in by))

    # each side is read once
    consumer = _name("consumer", mine, theirs)
    reference = _name("reference", mine, theirs)
    by = [f"k{i}" for i in range(len(keys))]

    def unmatched(one: str, two: str, by: list[str], name: str, untold: int) -> exp.Expr:
        only = count(exp.except_(grouped(one, by), grouped(two, by), distinct=True), "d")
        if unlike:
            found = [
                exp.select(exp.Literal.number(1)).from_(t).where(exp.column("changed").eq(1))
                for t in (consumer, reference)
            ]
            either = exp.or_(*(exp.Exists(this=f) for f in found))
            only = exp.case().when(either, exp.Literal.number(untold)).else_(only)
        return exp.alias_(only, name)

    query = exp.select(
        exp.alias_(count(exp.select(exp.Star()).from_(consumer), "c"), "consumer_rows"),
        exp.alias_(count(exp.select(exp.Star()).from_(reference), "r"), "reference_rows"),
        unmatched(consumer, reference, by, "consumer_unmatched", 0),
        unmatched(reference, consumer, by, "reference_unmatched", 0),
    )
    if unlike:
        query = query.select(
            unmatched(consumer, reference, [*by, "own", "written"], "written_unmatched", 1)
        )
    return query.with_(consumer, as_=rows(mine, theirs, written_by[0])).with_(
        reference, as_=rows(theirs, mine, written_by[1])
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


# The rows of ``v`` that hold a value, told from each cell as JSON: an engine knows how many
# columns a row has where the SQL does not say, NULL inside JSON is no value to a local run
# either, and no two values need to be compared, which PostgreSQL cannot do for each type. A cell
# has its place in the row, so a 0 in the place of a ``COUNT`` (``{counts}``) is told too.
_ZERO = "'^(-?0([.]0+)?|false)$'"
_CELLS = {
    "duckdb": (
        "SELECT COUNT(DISTINCT CAST(w.cells AS TEXT)) FROM "
        "(SELECT LIST_VALUE(*COLUMNS(*)) AS cells FROM "
        # a UNION that holds NULL is NULL to a local run
        "(SELECT CASE WHEN STARTS_WITH(TYPEOF(COLUMNS(*)), 'UNION(') "
        "AND CAST(COLUMNS(*) AS TEXT) = 'NULL' "
        "AND RIGHT(RTRIM(CAST(TO_JSON(COLUMNS(*)) AS TEXT), '}'), 4) = 'null' THEN NULL "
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


def render(tree: exp.Expr, dialect: str) -> str:
    if dialect == "sqlite":
        tree = tree.copy()
        _cast_divided_to_real(tree)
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
