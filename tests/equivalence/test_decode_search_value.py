"""Each search value of a ``DECODE`` stays one operand in the text that an engine runs.

For these engines sqlglot writes ``DECODE(x, s, a, b)`` as a ``CASE`` with the condition ``x = s OR
(x IS NULL AND s IS NULL)``. Without parentheses around ``s`` an engine reads ``x = y IN (5)`` or
``NOT y IS NULL`` in another order and returns another branch, with no error.
"""

import itertools
import os
import sqlite3
from typing import Any

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from factmodel.equivalence import compare

PG_DSN = os.environ.get("FACT_PG_DSN")
needs_postgres = pytest.mark.skipif(PG_DSN is None, reason="needs FACT_PG_DSN")
ENGINES = ("sqlite", "duckdb", "postgres")


def _rows() -> str:
    """27 rows: ``flag``, ``j`` and ``t`` take each of three values, ``t`` changes fastest."""
    flags = ("TRUE", "FALSE", "CAST(NULL AS BOOLEAN)")
    js = ("5", "0", "CAST(NULL AS INT)")
    ts = ("'7'", "'8'", "CAST(NULL AS TEXT)")
    selects = (
        f"SELECT {n} AS n, {flag} AS flag, {j} AS j, {t} AS t, CAST(NULL AS BOOLEAN) AS nb"
        for n, (flag, j, t) in enumerate(itertools.product(flags, js, ts))
    )
    return "(" + " UNION ALL ".join(selects) + ") AS item"


ROWS = _rows()
EACH = "SELECT {} AS v FROM " + ROWS + " ORDER BY item.n"
AGGREGATE = "SELECT {} AS v FROM " + ROWS
WHERE = "SELECT COUNT(*) AS v FROM " + ROWS + " WHERE {}"
JOIN = "SELECT COUNT(*) AS v FROM " + ROWS + " JOIN (SELECT 'y' AS k) AS o ON {} = o.k"
CTE = "WITH c AS (SELECT item.n AS n, {} AS v FROM " + ROWS + ") SELECT c.v FROM c ORDER BY c.n"
SUBQUERY = "SELECT q.v FROM (SELECT item.n AS n, {} AS v FROM " + ROWS + ") AS q ORDER BY q.n"

# The query and its result: one character for each row, in groups of three rows with the same
# flag and j. ``-`` is NULL, T and F a truth value, which SQLite returns as 1 and 0.
Case = tuple[str, str, str]

# read in another order on SQLite only
ON_SQLITE: dict[str, Case] = {
    "in": (
        EACH,
        "DECODE(item.flag, item.j IN (5), 'y', 'n')",
        "yyy nnn nnn nnn yyy nnn nnn nnn yyy",
    ),
    "in a subquery": (
        EACH,
        "DECODE(item.flag, item.j IN (SELECT 5), 'y', 'n')",
        "yyy nnn nnn nnn yyy nnn nnn nnn yyy",
    ),
    "between": (
        EACH,
        "DECODE(item.flag, item.j BETWEEN 5 AND 9, 'y', 'n')",
        "yyy nnn nnn nnn yyy nnn nnn nnn yyy",
    ),
    "no default": (
        EACH,
        "DECODE(item.flag, item.j IN (5), 'y')",
        "yyy --- --- --- yyy --- --- --- yyy",
    ),
    "second search value": (
        EACH,
        "DECODE(item.flag, item.nb, 'a', item.j IN (5), 'y', 'n')",
        "yyy nnn nnn nnn yyy nnn aaa aaa aaa",
    ),
    "two search values": (
        EACH,
        "DECODE(item.flag, item.j IN (0), 'a', item.j BETWEEN 5 AND 9, 'y', 'n')",
        "yyy aaa nnn aaa yyy nnn nnn nnn aaa",
    ),
    "in of an in": (
        EACH,
        "DECODE(item.flag, item.j IN (5) IN (TRUE), 'y', 'n')",
        "yyy nnn nnn nnn yyy nnn nnn nnn yyy",
    ),
    "inside an aggregate": (
        AGGREGATE,
        "SUM(CASE WHEN DECODE(item.flag, item.j IN (5), 'y', 'n') = 'y' THEN 1 ELSE 0 END)",
        "9",
    ),
    "in where": (WHERE, "DECODE(item.flag, item.j IN (5), 'y', 'n') = 'y'", "9"),
    "in a cte": (
        CTE,
        "DECODE(item.flag, item.j BETWEEN 5 AND 9, 'y', 'n')",
        "yyy nnn nnn nnn yyy nnn nnn nnn yyy",
    ),
    "lower case": (
        EACH,
        "decode(item.flag, item.j in (5), 'y', 'n')",
        "yyy nnn nnn nnn yyy nnn nnn nnn yyy",
    ),
}
# the text starts with NOT: read in another order on each engine, wrong where the
# first argument is NULL
ON_EVERY_ENGINE: dict[str, Case] = {
    "not in": (
        EACH,
        "DECODE(item.flag, item.j NOT IN (5), 'y', 'n')",
        "nnn yyy nnn yyy nnn nnn nnn nnn yyy",
    ),
    "is not null": (
        EACH,
        "DECODE(item.flag, item.j IS NOT NULL, 'y', 'n')",
        "yyy yyy nnn nnn nnn yyy nnn nnn nnn",
    ),
    "not a column": (
        EACH,
        "DECODE(item.flag, NOT item.flag, 'y', 'n')",
        "nnn nnn nnn nnn nnn nnn yyy yyy yyy",
    ),
    "not an equality": (
        EACH,
        "DECODE(item.flag, NOT item.j = 5, 'y', 'n')",
        "nnn yyy nnn yyy nnn nnn nnn nnn yyy",
    ),
    "not exists": (
        EACH,
        "DECODE(item.flag, NOT EXISTS (SELECT 1 WHERE item.j = 5), 'y', 'n')",
        "nnn yyy yyy yyy nnn nnn nnn nnn nnn",
    ),
    "between is not null": (
        EACH,
        "DECODE(item.flag, item.j BETWEEN 5 AND 9 IS NOT NULL, 'y', 'n')",
        "yyy yyy nnn nnn nnn yyy nnn nnn nnn",
    ),
    "null expression": (
        EACH,
        "DECODE(item.nb, NOT item.flag, 'y', 'n')",
        "nnn nnn nnn nnn nnn nnn yyy yyy yyy",
    ),
    "after an equality": (
        EACH,
        "DECODE(item.flag, item.j = 0, 'a', item.j IS NOT NULL, 'y', 'n')",
        "yyy aaa nnn aaa nnn yyy nnn nnn aaa",
    ),
    "is not null, in where": (WHERE, "DECODE(item.flag, item.j IS NOT NULL, 'y', 'n') = 'y'", "9"),
    "not, in a subquery": (
        SUBQUERY,
        "DECODE(item.flag, NOT item.flag, 'y', 'n')",
        "nnn nnn nnn nnn nnn nnn yyy yyy yyy",
    ),
    "not like": (
        EACH,
        "DECODE(item.flag, NOT item.t LIKE '7', 'y', 'n')",
        "nyn nyn nyn ynn ynn ynn nny nny nny",
    ),
    "not in, in a join": (JOIN, "DECODE(item.flag, item.j NOT IN (5), 'y', 'n')", "9"),
}
# sqlglot writes the call as an operator for DuckDB, and the other engines do not have it
ON_DUCKDB: dict[str, Case] = {
    "equal_null": (
        EACH,
        "DECODE(item.flag, EQUAL_NULL(item.j, 5), 'y', 'n')",
        "yyy nnn nnn nnn yyy yyy nnn nnn nnn",
    ),
    "boolnot": (
        EACH,
        "DECODE(item.flag, BOOLNOT(item.flag), 'y', 'n')",
        "nnn nnn nnn nnn nnn nnn yyy yyy yyy",
    ),
}
# these were right before, and stay so
CONTROLS: dict[str, Case] = {
    "in, in parentheses": (
        EACH,
        "DECODE(item.flag, (item.j IN (5)), 'y', 'n')",
        "yyy nnn nnn nnn yyy nnn nnn nnn yyy",
    ),
    "not in, in parentheses": (
        EACH,
        "DECODE(item.flag, (item.j NOT IN (5)), 'y', 'n')",
        "nnn yyy nnn yyy nnn nnn nnn nnn yyy",
    ),
    "like": (
        EACH,
        "DECODE(item.flag, item.t LIKE '7', 'y', 'n')",
        "ynn ynn ynn nyn nyn nyn nny nny nny",
    ),
    "equality": (
        EACH,
        "DECODE(item.flag, item.j = 5, 'y', 'n')",
        "yyy nnn nnn nnn yyy nnn nnn nnn yyy",
    ),
    "is null": (
        EACH,
        "DECODE(item.flag, item.j IS NULL, 'y', 'n')",
        "nnn nnn yyy yyy yyy nnn nnn nnn nnn",
    ),
    "null column": (
        EACH,
        "DECODE(item.flag, item.nb, 'y', 'n')",
        "nnn nnn nnn nnn nnn nnn yyy yyy yyy",
    ),
    "in as the expression": (
        EACH,
        "DECODE(item.j IN (5), item.flag, 'y', 'n')",
        "yyy nnn nnn nnn yyy nnn nnn nnn yyy",
    ),
    "in as a result and as the default": (
        EACH,
        "DECODE(item.flag, TRUE, item.j IN (5), item.j NOT IN (5))",
        "TTT FFF --- FFF TTT --- FFF TTT ---",
    ),
}


def _shown(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "T" if value else "F"
    return str(value)


def _run(engine: str, case: Case) -> str:
    query, expression, _ = case
    text = compare.render(compare.bind(query.format(expression), {}), engine)
    if engine == "duckdb":
        rows = duckdb.connect().execute(text).fetchall()
    elif engine == "sqlite":
        rows = sqlite3.connect(":memory:").execute(text).fetchall()
    else:
        import psycopg

        assert PG_DSN is not None
        with psycopg.connect(PG_DSN) as connection:
            rows = connection.execute(text).fetchall()  # type: ignore[arg-type]
    return "".join(_shown(row[0]) for row in rows)


def _expected(engine: str, case: Case) -> str:
    pin = case[2].replace(" ", "")
    return pin.replace("T", "1").replace("F", "0") if engine == "sqlite" else pin


every_engine = pytest.mark.parametrize(
    "engine",
    [pytest.param(e, marks=needs_postgres) if e == "postgres" else e for e in ENGINES],
)


@pytest.mark.parametrize("name", ON_SQLITE)
def test_an_in_or_a_between_is_one_operand_on_sqlite(name: str) -> None:
    assert _run("sqlite", ON_SQLITE[name]) == _expected("sqlite", ON_SQLITE[name])


@every_engine
@pytest.mark.parametrize("name", ON_EVERY_ENGINE)
def test_a_search_value_that_starts_with_not_is_one_operand(name: str, engine: str) -> None:
    assert _run(engine, ON_EVERY_ENGINE[name]) == _expected(engine, ON_EVERY_ENGINE[name])


@pytest.mark.parametrize("name", ON_DUCKDB)
def test_a_call_written_as_an_operator_is_one_operand_on_duckdb(name: str) -> None:
    assert _run("duckdb", ON_DUCKDB[name]) == _expected("duckdb", ON_DUCKDB[name])


@every_engine
@pytest.mark.parametrize("name", CONTROLS)
def test_the_rest_keeps_its_value(name: str, engine: str) -> None:
    assert _run(engine, CONTROLS[name]) == _expected(engine, CONTROLS[name])


@pytest.mark.parametrize(
    ("dialect", "search", "bare"),
    [
        ("mysql", "item.j IN (5)", "AND `item`.`j` IN (5) IS NULL"),
        ("bigquery", "item.j NOT IN (5)", "AND NOT `item`.`j` IN (5) IS NULL"),
    ],
)
def test_a_dialect_without_decode_gets_the_parentheses_too(
    dialect: str, search: str, bare: str
) -> None:
    """No engine runs these texts here, so the text is read back."""

    def text(sql: str) -> str:
        return compare.render(compare.bind(sql, {}), dialect)

    written = text(f"SELECT DECODE(item.flag, {search}, 'y', 'n') AS v FROM item")
    alone = sqlglot.parse_one(text(f"SELECT {search} AS v FROM item"), dialect=dialect)
    value = alone.expressions[0].unalias()
    found = [node for node in sqlglot.parse_one(written, dialect=dialect).walk() if node == value]
    assert found
    assert all(isinstance(node.parent, exp.Paren) for node in found)
    assert bare not in written


def test_a_query_with_no_decode_keeps_its_text() -> None:
    sql = "SELECT item.flag = (item.j IN (5)) AS v, item.j NOT IN (5) AS w FROM item"
    assert compare.render(compare.bind(sql, {}), "sqlite") == (
        'SELECT "item"."flag" = ("item"."j" IN (5)) AS "v", NOT "item"."j" IN (5) AS "w" '
        'FROM "item"'
    )


def test_a_dialect_with_decode_keeps_the_call() -> None:
    sql = "SELECT DECODE(item.flag, item.j IN (5), 'y', 'n') AS v FROM item"
    text = compare.render(compare.bind(sql, {}), "oracle")
    assert text.startswith('SELECT DECODE("item"."flag", ')
    assert "CASE" not in text


def test_the_tree_that_is_rendered_stays_as_it_was() -> None:
    tree = compare.bind("SELECT DECODE(item.flag, item.j IN (5), 'y', 'n') AS v FROM item", {})
    before = tree.sql()
    for dialect in (*ENGINES, "oracle"):
        compare.render(tree, dialect)
    assert tree.sql() == before
