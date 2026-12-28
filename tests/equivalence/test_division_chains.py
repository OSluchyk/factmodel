"""A division keeps its fraction in the SQL the harness runs, also inside a chain.

In a layer ``a / b`` keeps the fraction. PostgreSQL and SQLite drop it between two whole numbers,
so ``compare.render`` has to write each division of a chain in a form that does not. Each query
runs over whole numbers on three engines, and its row is compared with the value by D-030.
"""

import os
import sqlite3
from typing import Any

import duckdb
import pytest

from factmodel.equivalence import compare, harness

ROWS = (
    "(SELECT 2 AS a, 3 AS b, 2 AS c UNION ALL SELECT 3, 2, 2 UNION ALL SELECT 2, 5, 2) AS chain_t"
)
D = "CAST(b AS DECIMAL(10, 2))"
# name: what is selected, the row; the value of each division is worked out by hand
CHAINS: dict[str, tuple[str, tuple[float, ...]]] = {
    "by a decimal": (f"SUM(a / 2 / {D})", (77 / 60,)),
    "by a double": ("SUM(a / 2 / CAST(b AS DOUBLE))", (77 / 60,)),
    "three divisions": (f"SUM(a / 2 / c / {D})", (77 / 120,)),
    "of aggregates": ("SUM(a) / COUNT(b) / CAST(MAX(b) AS DECIMAL(10, 2))", (7 / 15,)),
    "the cast in the middle": (f"SUM(a / 2 / {D} / 3)", (77 / 180,)),
    "two casts": (f"SUM(a / 2 / {D} / {D})", (947 / 1800,)),
    "after a product": (f"SUM(a * 1 / 2 / {D})", (77 / 60,)),
    "in a condition": (f"SUM(CASE WHEN a / 2 / {D} > 0.6 THEN 1 ELSE 0 END)", (1,)),
}
# these were right before, and stay so
CONTROLS: dict[str, tuple[str, tuple[float, ...]]] = {
    "with parentheses": (f"SUM((a / 2) / {D})", (77 / 60,)),
    "one division": ("SUM(a / 2)", (3.5,)),
    "by a whole number": ("SUM(a / 2 / b)", (77 / 60,)),
    "by a literal with a fraction": ("SUM(a / 2 / 1.5)", (7 / 3,)),
    "the cast first": (f"SUM(a / {D} / 2)", (77 / 60,)),
    "times a decimal": (f"SUM(a / 2 * {D})", (11,)),
    "a weekly wage": ("SUM(a) / SUM((a + b + c) / 3.0) / 13", (21 / 299,)),
    "no division": ("SUM(a % 2), SUM(a * b - c)", (1, 16)),
}
ENGINES = [
    "duckdb",
    "sqlite",
    pytest.param(
        "postgres",
        marks=pytest.mark.skipif("FACT_PG_DSN" not in os.environ, reason="needs FACT_PG_DSN"),
    ),
]


def _run(engine: str, sql: str) -> list[tuple[Any, ...]]:
    text = compare.render(compare.bind(sql, {}), engine)
    if engine == "duckdb":
        return duckdb.execute(text).fetchall()
    if engine == "sqlite":
        return sqlite3.connect(":memory:").execute(text).fetchall()
    rows = harness._fetch(os.environ["FACT_PG_DSN"], text)
    assert rows is not None, text
    return rows


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", [*CHAINS, *CONTROLS])
def test_each_division_keeps_its_fraction(name: str, engine: str) -> None:
    selected, row = (CHAINS | CONTROLS)[name]
    assert compare.same_rows(_run(engine, f"SELECT {selected} FROM {ROWS}"), [row])


@pytest.mark.parametrize("engine", ENGINES)
def test_a_condition_keeps_the_rows_of_the_layer(engine: str) -> None:
    rows = _run(engine, f"SELECT COUNT(*) FROM {ROWS} WHERE a / 2 / {D} > 0.6")
    assert compare.same_rows(rows, [(1,)])


def test_only_a_chain_that_needs_it_gets_parentheses() -> None:
    def text(sql: str) -> str:
        return compare.render(compare.bind(f"SELECT {sql} AS x", {}), "duckdb")

    assert text(f"a / 2 / {D}") == 'SELECT ("a" / 2) / CAST("b" AS DECIMAL(10, 2)) AS "x"'
    assert text("a / 2 / b") == 'SELECT "a" / 2 / "b" AS "x"'


def test_the_query_that_is_rendered_does_not_change() -> None:
    tree = compare.bind(f"SELECT a / 2 / {D}", {})
    before = tree.copy()
    compare.render(tree, "postgres")
    assert tree == before
