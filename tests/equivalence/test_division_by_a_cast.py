"""A division keeps its fraction on SQLite when a side is cast to a type SQLite does not know.

sqlglot reads ``BIGDECIMAL`` as a type with a fraction and adds no cast of its own. SQLite keeps a
whole number whole under that name, so ``compare.render`` has to write another one.
"""

import sqlite3
from typing import Any

import duckdb
import pytest
import sqlglot

from factmodel.equivalence import compare

ROWS = "(SELECT 2 AS a, 3 AS b UNION ALL SELECT 3, 2 UNION ALL SELECT 2, 5) AS div_t"
SUM = 2 / 3 + 3 / 2 + 2 / 5
# what is selected, the row; the value is worked out by hand
DIVISIONS: dict[str, tuple[str, float]] = {
    "literals": ("SELECT 3 / CAST(2 AS BIGDECIMAL)", 1.5),
    "on the right": (f"SELECT SUM(a / CAST(b AS BIGDECIMAL)) FROM {ROWS}", SUM),
    "bignumeric": (f"SELECT SUM(a / CAST(b AS BIGNUMERIC)) FROM {ROWS}", SUM),
    "on the left": (f"SELECT SUM(CAST(a AS BIGDECIMAL) / b) FROM {ROWS}", SUM),
    "on both sides": (
        f"SELECT SUM(CAST(a AS BIGDECIMAL) / CAST(b AS BIGDECIMAL)) FROM {ROWS}",
        SUM,
    ),
    "of aggregates": (f"SELECT SUM(a) / CAST(COUNT(b) AS BIGDECIMAL) FROM {ROWS}", 7 / 3),
    "with a precision": (f"SELECT SUM(a / CAST(b AS BIGDECIMAL(38, 5))) FROM {ROWS}", SUM),
    "in a condition": (f"SELECT COUNT(*) FROM {ROWS} WHERE a / CAST(b AS BIGDECIMAL) > 0.5", 2),
    "try_cast": (f"SELECT SUM(a / TRY_CAST(b AS BIGDECIMAL)) FROM {ROWS}", SUM),
    "safe_divide": (f"SELECT SUM(SAFE_DIVIDE(a, CAST(b AS BIGDECIMAL))) FROM {ROWS}", SUM),
    "divided again": (f"SELECT SUM(a / CAST(b AS BIGDECIMAL) / 2) FROM {ROWS}", SUM / 2),
}
# these were right before, and stay so
CONTROLS: dict[str, tuple[str, tuple[Any, ...]]] = {
    "decimal": (f"SELECT SUM(a / CAST(b AS DECIMAL(10, 2))) FROM {ROWS}", (SUM,)),
    "double": (f"SELECT SUM(a / CAST(b AS DOUBLE)) FROM {ROWS}", (SUM,)),
    "no cast": (f"SELECT SUM(a / b) FROM {ROWS}", (SUM,)),
    "no division": (
        f"SELECT SUM(CAST(a AS BIGDECIMAL)), SUM(CAST(a AS BIGDECIMAL) * b - 1) FROM {ROWS}",
        (7, 19),
    ),
    "a fraction": (f"SELECT SUM(CAST(1.5 AS BIGDECIMAL) * a) FROM {ROWS}", (10.5,)),
    "above 2**53": ("SELECT CAST(9007199254740993 AS BIGDECIMAL)", (9007199254740993,)),
    "remainder": (f"SELECT SUM(CAST(a AS BIGDECIMAL) % 2) FROM {ROWS}", (1,)),
}


def _run(engine: str, sql: str) -> list[tuple[Any, ...]]:
    text = compare.render(compare.bind(sql, {}), engine)
    if engine == "duckdb":
        return duckdb.connect().execute(text).fetchall()
    return sqlite3.connect(":memory:").execute(text).fetchall()


@pytest.mark.parametrize("name", DIVISIONS)
def test_a_division_by_a_cast_keeps_its_fraction(name: str) -> None:
    sql, value = DIVISIONS[name]
    on_duckdb = _run("duckdb", sql)
    assert compare.same_rows(on_duckdb, [(value,)])
    assert compare.same_rows(_run("sqlite", sql), on_duckdb)


@pytest.mark.parametrize(
    "kind", ["DECIMAL32", "DECIMAL64", "DECIMAL128", "DECIMAL256", "DECIMAL UNSIGNED"]
)
def test_a_type_that_duckdb_does_not_know_either(kind: str) -> None:
    rows = _run("sqlite", f"SELECT SUM(a / CAST(b AS {kind})) FROM {ROWS}")
    assert compare.same_rows(rows, [(SUM,)])


@pytest.mark.parametrize("kind", sorted(kind.value for kind in sqlglot.exp.DataType.REAL_TYPES))
def test_every_type_that_sqlglot_reads_with_a_fraction(kind: str) -> None:
    """A type name that a later sqlglot adds to its list fails here if SQLite drops the fraction."""
    division = sqlglot.parse_one("SELECT 3 / CAST(2 AS DOUBLE)")
    cast = division.find(sqlglot.exp.Cast)
    assert cast is not None
    cast.set("to", sqlglot.exp.DataType(this=sqlglot.exp.DType(kind)))
    text = compare.render(division, "sqlite")
    assert sqlite3.connect(":memory:").execute(text).fetchall() == [(1.5,)]


@pytest.mark.parametrize("engine", ["sqlite", "duckdb"])
@pytest.mark.parametrize("name", CONTROLS)
def test_the_rest_keeps_its_value(name: str, engine: str) -> None:
    sql, row = CONTROLS[name]
    assert compare.same_rows(_run(engine, sql), [row])


def test_only_a_side_of_a_division_changes_and_only_on_sqlite() -> None:
    tree = compare.bind("SELECT CAST(a AS BIGDECIMAL) + 3 / CAST(b AS BIGDECIMAL) AS x", {})
    before = tree.copy()
    assert compare.render(tree, "sqlite") == (
        'SELECT CAST("a" AS BIGDECIMAL) + 3 / CAST("b" AS REAL) AS "x"'
    )
    for dialect in ("duckdb", "postgres"):
        assert compare.render(tree, dialect) == tree.sql(dialect=dialect, identify=True)
    assert tree == before


def test_a_division_read_in_the_dialect_of_the_engine_stays_as_it_is() -> None:
    tree = sqlglot.parse_one("SELECT 3 / CAST(2 AS BIGDECIMAL) AS x", dialect="sqlite")
    assert compare.render(tree, "sqlite") == 'SELECT 3 / CAST(2 AS BIGDECIMAL) AS "x"'
