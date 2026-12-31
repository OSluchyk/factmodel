"""The third argument of ``REGEXP_LIKE`` reaches the engine, or the query fails.

sqlglot writes ``REGEXP_LIKE(x, p, flag)`` as ``x ~ p`` for PostgreSQL and as ``x REGEXP p`` for
SQLite, and drops the flag with no error. ``compare.render`` keeps the call.
"""

import re
import sqlite3
from collections.abc import Iterator
from typing import Any

import duckdb
import psycopg
import pytest
import sqlglot

from factmodel.equivalence import compare
from tests.engines import PG_DSN

needs_postgres = pytest.mark.skipif(not PG_DSN, reason="FACT_PG_DSN is not set")

FAILS = "fails"
TWO_LINES = "'a' || CHR(10) || 'b'"
# the expression, and what PostgreSQL 16 returns for it as it is written here
SAME_ON_DUCKDB: dict[str, tuple[str, Any]] = {
    "i": ("REGEXP_LIKE('Abc', 'a', 'i')", True),
    "c, a match": ("REGEXP_LIKE('Abc', 'A', 'c')", True),
    "c, no match": ("REGEXP_LIKE('abc', 'A', 'c')", False),
    "ic": ("REGEXP_LIKE('Abc', 'a', 'ic')", False),
    "ci": ("REGEXP_LIKE('Abc', 'a', 'ci')", True),
    "an empty flag": ("REGEXP_LIKE('Abc', 'a', '')", False),
    "a subject of NULL": ("REGEXP_LIKE(NULL, 'a', 'i')", None),
    "a pattern of NULL": ("REGEXP_LIKE('Abc', NULL, 'i')", None),
    "a flag that is an expression": ("REGEXP_LIKE('Abc', 'a', LOWER('I'))", True),
    "under NOT": ("NOT REGEXP_LIKE('Abc', 'a', 'i')", False),
    "before IN": ("REGEXP_LIKE('Abc', 'a', 'i') IN (TRUE)", True),
    "beside AND": ("REGEXP_LIKE('Abc', 'a', 'i') AND REGEXP_LIKE('Abc', 'B', 'i')", True),
    "in a CASE": ("CASE WHEN REGEXP_LIKE('Abc', 'a', 'i') THEN 1 ELSE 0 END", 1),
    "with ||": ("REGEXP_LIKE('A' || 'bc', 'b' || 'C$', 'i')", True),
    "one inside another": (
        "REGEXP_LIKE(CASE WHEN REGEXP_LIKE('Abc', 'a', 'i') THEN 'Yes' ELSE 'No' END, 'y', 'i')",
        True,
    ),
    "beside one with no flag": (
        "REGEXP_LIKE('Abc', 'a', 'i') AND NOT REGEXP_LIKE('Abc', 'a')",
        True,
    ),
}
POSTGRES_ONLY: dict[str, tuple[str, Any]] = {
    "a flag of NULL": ("REGEXP_LIKE('Abc', 'a', NULL)", None),
    "a flag that is a column": ("REGEXP_LIKE(t.s, 'a', t.f)", True),
    "n": (f"REGEXP_LIKE({TWO_LINES}, 'a.b', 'n')", False),
    "m": (f"REGEXP_LIKE({TWO_LINES}, '^b', 'm')", True),
    "x": ("REGEXP_LIKE('abc', 'a b c', 'x')", True),
    "q": ("REGEXP_LIKE('abc', 'a.c', 'q')", False),
    "g, which PostgreSQL refuses": ("REGEXP_LIKE('Abc', 'a', 'g')", FAILS),
    "z, which PostgreSQL refuses": ("REGEXP_LIKE('Abc', 'a', 'z')", FAILS),
    "a fourth argument, which PostgreSQL refuses": ("REGEXP_LIKE('Abc', 'a', 'i', 'c')", FAILS),
}
ON_POSTGRES = SAME_ON_DUCKDB | POSTGRES_ONLY

ONE_ROW = "(SELECT 'Abc' AS s, 'i' AS f) AS t"
TWO_ROWS = "(SELECT 'Abc' AS s UNION ALL SELECT 'abc') AS t"
COUNTS = compare.count_query(
    compare.bind(f"SELECT t.s FROM {TWO_ROWS} WHERE REGEXP_LIKE(t.s, 'a', 'i')", {}),
    compare.bind(f"SELECT t.s FROM {TWO_ROWS} WHERE REGEXP_LIKE(t.s, 'a')", {}),
)


def _text(expression: str, engine: str) -> str:
    return compare.render(compare.bind(f"SELECT {expression} FROM {ONE_ROW}", {}), engine)


def _on_postgres(sql: str) -> Any:
    assert PG_DSN
    with psycopg.connect(PG_DSN) as connection:
        try:
            return connection.execute(sql).fetchall()
        except psycopg.Error as error:
            assert error.sqlstate, error  # the query failed, not the connection
            return FAILS


@pytest.fixture
def sqlite_with_regexp() -> Iterator[sqlite3.Connection]:
    """SQLite with a function behind REGEXP. Python's own driver has none; SQLAlchemy, through
    which ``fact equivalence run`` reads, and the ``sqlite3`` shell each bring one."""

    def regexp(pattern: str | None, value: str | None) -> int | None:
        if pattern is None or value is None:
            return None
        return int(re.search(pattern, value) is not None)

    connection = sqlite3.connect(":memory:")
    connection.create_function("regexp", 2, regexp)
    yield connection
    connection.close()


@needs_postgres
@pytest.mark.parametrize("name", ON_POSTGRES)
def test_postgres_returns_what_it_returns_for_the_expression_as_written(name: str) -> None:
    expression, value = ON_POSTGRES[name]
    wanted = FAILS if value == FAILS else [(value,)]
    assert _on_postgres(f"SELECT {expression} FROM {ONE_ROW}") == wanted
    got = _on_postgres(_text(expression, "postgres"))
    assert got == wanted
    if got != FAILS:
        assert type(got[0][0]) is type(value)


@pytest.mark.parametrize("name", SAME_ON_DUCKDB)
def test_duckdb_returns_the_value_that_postgres_returns(name: str) -> None:
    expression, value = SAME_ON_DUCKDB[name]
    assert duckdb.connect().execute(_text(expression, "duckdb")).fetchall() == [(value,)]


@needs_postgres
def test_the_counts_on_postgres_tell_a_flag_from_none() -> None:
    assert _on_postgres(compare.render(COUNTS, "postgres")) == [(2, 1, 1, 0)]


def test_the_counts_on_duckdb_tell_a_flag_from_none() -> None:
    assert duckdb.connect().execute(compare.render(COUNTS, "duckdb")).fetchall() == [(2, 1, 1, 0)]


@pytest.mark.parametrize("name", ON_POSTGRES)
def test_sqlite_has_no_value_for_a_flag(name: str, sqlite_with_regexp: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.OperationalError, match="no such function: REGEXP_LIKE"):
        sqlite_with_regexp.execute(_text(ON_POSTGRES[name][0], "sqlite"))


def test_sqlite_has_no_counts_for_a_flag(sqlite_with_regexp: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.OperationalError, match="no such function: REGEXP_LIKE"):
        sqlite_with_regexp.execute(compare.render(COUNTS, "sqlite"))


@pytest.mark.parametrize(
    ("expression", "postgres", "sqlite", "on_duckdb"),
    [
        (
            "REGEXP_LIKE('Abc', 'a')",
            "'Abc' ~ 'a'",
            "'Abc' REGEXP 'a'",
            "REGEXP_MATCHES('Abc', 'a')",
        ),
        (
            "NOT REGEXP_LIKE('Abc', 'a')",
            "NOT 'Abc' ~ 'a'",
            "NOT 'Abc' REGEXP 'a'",
            "NOT REGEXP_MATCHES('Abc', 'a')",
        ),
        ("'Abc' RLIKE 'A'", "'Abc' ~ 'A'", "'Abc' REGEXP 'A'", "REGEXP_MATCHES('Abc', 'A')"),
    ],
)
def test_without_a_flag_the_text_stays(
    expression: str, postgres: str, sqlite: str, on_duckdb: str
) -> None:
    tree = compare.bind(f"SELECT {expression}", {})
    assert compare.render(tree, "postgres") == f"SELECT {postgres}"
    assert compare.render(tree, "sqlite") == f"SELECT {sqlite}"
    assert compare.render(tree, "duckdb") == f"SELECT {on_duckdb}"


def test_the_flag_is_written_and_the_tree_stays_as_it_is() -> None:
    tree = compare.bind("SELECT a FROM t WHERE REGEXP_LIKE(a, 'x', 'i') /* why */ AND b", {})
    before = tree.copy()
    call = 'SELECT "a" FROM "t" WHERE REGEXP_LIKE("a", \'x\', \'i\') /* why */ AND "b"'
    assert compare.render(tree, "postgres") == call
    assert compare.render(tree, "sqlite") == call
    assert compare.render(tree, "duckdb") == tree.sql(dialect="duckdb", identify=True)
    assert tree == before


def test_an_expression_that_is_no_query() -> None:
    tree = sqlglot.parse_one("REGEXP_LIKE(a, 'x', 'i')")
    assert compare.render(tree, "postgres") == "REGEXP_LIKE(\"a\", 'x', 'i')"
