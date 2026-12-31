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
    if isinstance(column, exp.Subquery):
        return False  # sqlglot takes one that selects * for a star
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


def engine(dialect: str) -> str:
    """The engine a dialect names: settings can follow, as in ``duckdb, version=1.0``."""
    return dialect.split(",")[0].strip()


def width(tree: exp.Expr, dialect: str = "") -> int | None:
    """The number of columns a query returns, or None when its SQL does not say: a column of it
    can stand for more than one, or it puts two queries together by the names of their columns
    and leaves one to the engine to name."""
    names = _names(tree, engine(dialect))
    return None if names is None else len(names)


# The types whose values the script compares: numbers, booleans, texts, dates and times. Of a value
# of another type (a list, a struct, json, an interval, a UUID, a binary value) the engine can take
# two as equal and a local run not, or the other way round, and neither its text nor its type
# settles it. So the script counts the rows that hold one, and the item is not decided by it.
_KNOWN = {
    "sqlite": "TYPEOF({0}) <> 'blob'",
    "duckdb": (
        "(TYPEOF({0}) IN ('BOOLEAN', 'TINYINT', 'SMALLINT', 'INTEGER', 'BIGINT', 'HUGEINT', "
        "'UTINYINT', 'USMALLINT', 'UINTEGER', 'UBIGINT', 'UHUGEINT', 'FLOAT', 'DOUBLE', 'DATE', "
        "'TIME', 'TIMESTAMP', 'TIMESTAMP_S', 'TIMESTAMP_MS', 'TIMESTAMP WITH TIME ZONE', "
        "'VARCHAR') "
        "OR (SPLIT_PART(TYPEOF({0}), '(', 1) IN ('DECIMAL', 'ENUM') "
        "AND RIGHT(TYPEOF({0}), 1) = ')'))"
    ),
    # by the catalogue and not by the name: a schema can hold a row type named text or citext
    "postgres": (
        "CAST(PG_TYPEOF({0}) AS OID) IN (SELECT t.oid FROM pg_catalog.pg_type AS t "
        "WHERE t.typtype = 'e' OR (t.typtype = 'b' AND t.typcategory = 'S' "
        "AND t.typname = 'citext') "
        "OR (t.typnamespace = CAST('pg_catalog' AS REGNAMESPACE) AND t.typname IN ('bool', "
        "'int2', 'int4', 'int8', 'numeric', 'float4', 'float8', 'oid', 'date', 'time', "
        "'timestamp', 'timestamptz', 'text', 'varchar', 'bpchar', 'name')))"
    ),
}
# The engines the script is written for with a count of such rows.
OTHER_TYPES = frozenset(_KNOWN)

# Whether a value is there: a row that holds a NULL is no NULL, and IS NOT NULL of PostgreSQL says
# it is.
_VALUE = {"postgres": "CAST({0} AS TEXT) IS NOT NULL"}

# Whether a value of DuckDB is a text.
_TEXT = (
    "(TYPEOF({0}) = 'VARCHAR' "
    "OR (STARTS_WITH(TYPEOF({0}), 'ENUM(') AND RIGHT(TYPEOF({0}), 1) = ')'))"
)
# The Python driver of DuckDB has no infinite DATE or TIMESTAMP: it reads one as the first or the
# last value Python has, so the script takes the two as one value, and a local run takes a date and
# its text as one. This is that text for each of them, and NULL for any other value. A row with an
# infinite value of another type is not told (``_INFINITE``).
_ENDS = {
    "'DATE'": ("0001-01-01", "9999-12-31"),
    "'TIMESTAMP', 'TIMESTAMP_S', 'TIMESTAMP_MS'": (
        "0001-01-01 00:00:00",
        "9999-12-31 23:59:59.999999",
    ),
}
_END = (
    "CASE "
    + " ".join(
        f"WHEN TYPEOF({{0}}) IN ({types}) THEN CASE CAST({{0}} AS TEXT) "
        f"WHEN '-infinity' THEN '{first}' WHEN '{first}' THEN '{first}' "
        f"WHEN 'infinity' THEN '{last}' WHEN '{last}' THEN '{last}' END"
        for types, (first, last) in _ENDS.items()
    )
    + f" WHEN {_TEXT} AND CAST({{0}} AS TEXT) IN ("
    + ", ".join(f"'{end}'" for ends in _ENDS.values() for end in ends)
    + ") THEN CAST({0} AS TEXT) END"
)
_INFINITE = (
    "(TYPEOF({0}) IN ('TIMESTAMP_S', 'TIMESTAMP_MS', 'TIMESTAMP WITH TIME ZONE') "
    "AND CAST({0} AS TEXT) IN ('infinity', '-infinity'))"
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


# An engine works out as much of a query as the query around it needs, and in an order of its own:
# inside another query it can leave out a value, a join or an order that fails when the side is run
# alone, or read a value that a LIMIT leaves out. So on these engines each side is held first, by
# its own SQL, and the rest of the query reads what is held
_HOLDS = ("sqlite", "postgres")


def _held(source: exp.Expr, dialect: str) -> exp.Expr:
    """The body of the WITH that holds a side. SQLite reads the values of the rows that a LIMIT
    leaves out when it holds the query itself, and not when it holds the rows of one that has a
    LIMIT around it. Without a LIMIT of its own, only the query itself is run as it is alone."""
    if dialect != "sqlite" or not source.args.get("limit"):
        return source.copy()
    return exp.select(exp.Star()).from_(_wrapped(source, "v")).limit(exp.Literal.number(-1))


def _hold(query: exp.Select, held: dict[str, exp.Expr], dialect: str) -> exp.Select:
    for name, source in held.items():
        query = query.with_(name, as_=_held(source, dialect), materialized=True)
    return query


def count_query(
    mine: exp.Expr, theirs: exp.Expr, mode: str = "same_rows", dialect: str = ""
) -> exp.Select:
    """Counts only: the rows on each side and, for ``same_rows`` on two sides of one known width,
    the distinct rows of each side that the other does not hold the same number of times. Where a
    width is not known or the two differ, no query compares the rows, and the reader of the
    counts decides. A width read from the SQL is held against the engine: a side that returns
    another number of columns fails the query. Built as an AST so every dialect gets its own
    set-operation syntax; ``dialect`` names the functions that read a text without its collation.
    An engine of ``OTHER_TYPES`` gives one count more, ``untold_rows``: the rows of both sides that
    hold a value of a type not in ``_KNOWN``. Above 0, the two counts of unmatched rows prove
    nothing: they leave such a value out.

    A side is counted by a query that reads each of its values: with ``COUNT(*)`` over the side
    itself an engine can leave the values out, and a side that fails when it is run would be
    counted. SQLite and PostgreSQL hold the side first (``_HOLDS``), DuckDB takes a hash of it."""
    dialect = engine(dialect)

    def sql(form: str) -> exp.Expr:
        return sqlglot.parse_one(form, dialect=dialect)

    def count(source: exp.Expr, alias: str) -> exp.Expr:
        inner = exp.select(exp.Count(this=exp.Star())).from_(_wrapped(source, alias))
        return exp.Subquery(this=inner)

    def read(source: exp.Expr, part: str) -> exp.Expr:
        # the name of the table stands for the whole row, so it is no name of a column
        name = _name(part, source)
        form = "COUNT(*)"
        if dialect == "duckdb":  # the sum is a HUGEINT, which the shell prints as a text
            form = f"CAST(COUNT(*) + 0 * COALESCE(MAX(HASH({name})), 0) AS BIGINT)"
        return exp.Subquery(this=exp.select(sql(form)).from_(_wrapped(source, name)))

    def side(source: exp.Expr, alias: str) -> exp.Select:
        # an operand of a set operation is a plain SELECT: a side that starts with WITH stays valid
        return exp.select(exp.Star()).from_(_wrapped(source, alias))

    def named(source: exp.Expr, columns: int) -> exp.Expr:
        # no row, but a name for each column, and an error of the engine on another width
        head = exp.select(*(exp.alias_(exp.Null(), f"c{i}") for i in range(columns)))
        return exp.union(head.where(exp.false()), side(source, "s"), distinct=False)

    columns, others = width(mine, dialect), width(theirs, dialect)
    held: dict[str, exp.Expr] = {}
    if dialect in _HOLDS:
        held = {_name("held_consumer", mine): mine, _name("held_reference", theirs): theirs}
        mine, theirs = (exp.select(exp.Star()).from_(name) for name in held)

    if mode != "same_rows" or columns is None or columns != others:
        if mode == "same_rows" and columns is not None and others is not None:
            mine, theirs = named(mine, columns), named(theirs, others)
        query = exp.select(
            exp.alias_(read(mine, "consumer"), "consumer_rows"),
            exp.alias_(read(theirs, "reference"), "reference_rows"),
        )
        return _hold(query, held, dialect)

    names = [f"c{i}" for i in range(columns)]

    def row(form: str) -> exp.Expr:
        return sql(f"ROW({', '.join(form.format(c) for c in names)})")

    known = _KNOWN.get(dialect, "")
    keys: list[exp.Expr] = [exp.column(c) for c in names]
    if dialect == "sqlite":
        # no number is equal to a text, so the bytes of a text can stand in its place
        keys = [sql(f"CASE WHEN TYPEOF({c}) = 'text' THEN HEX({c}) ELSE {c} END") for c in names]
    elif dialect == "duckdb":
        keys = [sql(f"CASE WHEN {known.format(c)} THEN {c} END") for c in names]
        # beside a column of a type that is not compared, a value is one that is not NULL
        keys.append(
            row(
                f"CASE WHEN {_TEXT} THEN ENCODE(CAST({{0}} AS TEXT)) "
                f"WHEN {{0}} IS NOT NULL AND NOT {known} THEN ENCODE('') END"
            )
        )
    elif dialect == "postgres":
        # one key for the row: a result has 1664 columns at most. JSONB compares two numbers by
        # their value and two texts by their bytes, and any row of it can be grouped.
        # Beside a column of a type that is not compared, a value is one that is not NULL
        there = f"WHEN {_VALUE['postgres']} THEN TO_JSON(TRUE)"
        told = f"CASE WHEN {known} THEN TO_JSON({{0}}) {there} END"
        keys = [exp.func("TO_JSONB", row(told))]

    keyed = [exp.alias_(key, f"k{i}") for i, key in enumerate(keys)]
    others_held = None
    if known:
        # read on each side alone: beside a text of the other side, a list becomes a text
        other = f"({_VALUE.get(dialect, '{0} IS NOT NULL')} AND NOT {known})"
        if dialect == "duckdb":
            other += f" OR {_INFINITE}"
        any_other = " OR ".join(other.format(c) for c in names)
        if dialect == "sqlite":  # SQLite takes no chain of more than 1000 conditions
            any_other = f"'blob' IN ({', '.join(f'TYPEOF({c})' for c in names)})"
        others_held = exp.alias_(sql(f"CASE WHEN {any_other} THEN 1 ELSE 0 END"), "untold")
        keyed.append(exp.column("untold"))
    ends: list[exp.Expr] = []
    if dialect == "duckdb":
        # read on each side alone too: beside a TIMESTAMP, a DATE becomes one. The
        # column keeps its type and holds NULL there. The hash of the row reads each value
        ends = [sql(f"CASE WHEN {_END} IS NULL THEN {{0}} END".format(c)) for c in names]
        ends = [exp.alias_(end, c) for end, c in zip(ends, names, strict=True)]
        ends += [exp.alias_(row(_END), "ends"), sql("HASH(t) AS whole")]
        keyed += [exp.alias_(exp.column("ends"), f"k{len(keys)}"), exp.column("whole")]

    def alone(source: exp.Expr) -> exp.Expr:
        # what is read on each side before the engine puts the two together
        own = named(source, columns)
        if others_held is None:
            return own
        values = [*(end.copy() for end in ends or [exp.Star()]), others_held.copy()]
        return exp.select(*values).from_(_wrapped(own, "t"))

    def rows(source: exp.Expr, beside: exp.Expr) -> exp.Select:
        # no row of the other side, but its types: two values that are one value in the common
        # type of a column are counted together, as EXCEPT compares them
        none = side(beside, "o").where(exp.false())
        if others_held is not None:
            nulls = [exp.Null(), exp.Null()] if ends else []
            none = none.select(*nulls, exp.alias_(exp.Literal.number(0), "untold"))
        typed = exp.union(alone(source), none, distinct=False)
        return exp.select(*(key.copy() for key in keyed)).from_(_wrapped(typed, "g"))

    def grouped(table: str) -> exp.Select:
        found = exp.select(*(exp.column(key) for key in by), exp.Count(this=exp.Star()))
        return found.from_(table).group_by(*(exp.column(key) for key in by))

    consumer = _name("consumer", mine, theirs)
    reference = _name("reference", mine, theirs)
    by = [f"k{i}" for i in range(len(keys) + bool(ends))]

    def unmatched(one: str, two: str, name: str) -> exp.Expr:
        only = exp.except_(grouped(one), grouped(two), distinct=True)
        return exp.alias_(count(only, "d"), name)

    def untold(table: str) -> exp.Expr:
        rows = exp.select(exp.Star()).from_(table).where(exp.column("untold").eq(1))
        return count(rows, "u")

    def held_rows(table: str) -> exp.Expr:
        form = "CAST(COUNT(*) + 0 * COALESCE(MAX(whole), 0) AS BIGINT)" if ends else "COUNT(*)"
        return exp.Subquery(this=exp.select(sql(form)).from_(table))

    query = exp.select(
        exp.alias_(held_rows(consumer), "consumer_rows"),
        exp.alias_(held_rows(reference), "reference_rows"),
        unmatched(consumer, reference, "consumer_unmatched"),
        unmatched(reference, consumer, "reference_unmatched"),
    )
    query = _hold(query, held, dialect)
    if others_held is not None:
        both = exp.Add(this=untold(consumer), expression=untold(reference))
        query = query.select(exp.alias_(both, "untold_rows"))
    # each side is read once. DuckDB may put a WITH in each place that reads it if not told
    held_once = True if dialect == "duckdb" else None
    for name, one, two in ((consumer, mine, theirs), (reference, theirs, mine)):
        query = query.with_(name, as_=rows(one, two), materialized=held_once)
    return query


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
    # one expression over the cells and no filter: with a subquery or a WHERE here, DuckDB can leave
    # out a reference that fails when it is run alone
    "duckdb": (
        "SELECT COUNT(DISTINCT CASE WHEN LEN([i FOR i IN RANGE(1, LEN(w.cells) + 1) "
        "IF COALESCE(JSON_TYPE(LIST_EXTRACT(w.cells, i)), 'NULL') <> 'NULL' "
        "AND NOT (i IN ({counts}) "
        f"AND REGEXP_MATCHES(CAST(LIST_EXTRACT(w.cells, i) AS TEXT), {_ZERO}))]) > 0 "
        "THEN CAST(w.cells AS TEXT) END) FROM "
        "(SELECT LIST_VALUE(*COLUMNS(*)) AS cells FROM "
        # a UNION that holds NULL is NULL to a local run
        "(SELECT CASE WHEN STARTS_WITH(TYPEOF(COLUMNS(*)), 'UNION(') "
        "AND CAST(COLUMNS(*) AS TEXT) = 'NULL' "
        "AND RIGHT(RTRIM(CAST(TO_JSON(COLUMNS(*)) AS TEXT), '}'), 4) = 'null' THEN NULL "
        "ELSE TO_JSON(COLUMNS(*)) END FROM v) AS j) AS w"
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

    None when no query can tell: elsewhere the place of a ``COUNT`` beside a column that can
    stand for several, such as ``*``, is not known."""
    dialect = engine(dialect)
    counts = count_columns(theirs)
    if dialect not in _CELLS and counts and width(theirs, dialect) is None:
        return None
    columns = width(theirs, dialect)
    selects = len(theirs.selects) if isinstance(theirs, exp.Query) else 0
    held: dict[str, exp.Expr] = {}
    if dialect in _HOLDS:
        held = {_name("held_reference", theirs): theirs}
        theirs = exp.select(exp.Star()).from_(next(iter(held)))
    if dialect in _CELLS:
        places = ", ".join(str(i + 1) for i in sorted(counts)) or "0"
        inner = sqlglot.parse_one(_CELLS[dialect].replace("{counts}", places), dialect=dialect)
        for table in list(inner.find_all(exp.Table)):
            if table.name == "v":
                table.replace(_wrapped(theirs, "v"))
        query = exp.select(exp.alias_(exp.Subquery(this=inner), "reference_values"))
        return _hold(query, held, dialect)
    rows: exp.Query = exp.select(exp.Star()).from_(_wrapped(theirs, "v"))
    if counts or (selects and columns == selects):
        nothing = exp.select(
            *(exp.Literal.number(0) if i in counts else exp.Null() for i in range(selects))
        )
    else:
        one = exp.select(exp.alias_(exp.Literal.number(1), "one"))
        nothing = exp.select(exp.Column(this=exp.Star(), table=exp.to_identifier("n")))
        nothing = nothing.from_(_wrapped(one, "o")).join(
            _wrapped(theirs, "n"), on=exp.false(), join_type="left"
        )
    rows = exp.except_(rows, nothing, distinct=True)
    counted = exp.select(exp.Count(this=exp.Star())).from_(_wrapped(rows, "w"))
    query = exp.select(exp.alias_(exp.Subquery(this=counted), "reference_values"))
    return _hold(query, held, dialect)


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
    if engine(dialect) == "sqlite":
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
