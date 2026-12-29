"""A division keeps its fraction in the SQL the harness runs, also inside a chain.

In a layer ``a / b`` keeps the fraction. PostgreSQL and SQLite drop it between two whole numbers,
so ``compare.render`` has to write each division of a chain in a form that does not. Each query
runs over whole numbers on three engines, and its row is compared with the value by D-030.
"""

import os
import sqlite3
from datetime import timedelta
from decimal import Decimal
from typing import Any

import duckdb
import pytest
import sqlglot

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
    "after a remainder": (f"SUM(a % 5 / 2 / {D})", (77 / 60,)),
    "a chain in a chain": (f"SUM(a / 2 / {D} * 3 / b / {D})", (1 / 9 + 9 / 16 + 3 / 125,)),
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


TYPED = (
    "(SELECT CAST(12 AS INTEGER) AS i, CAST(2.5 AS DECIMAL(10, 2)) AS n, "
    "CAST(12345678901.123456 AS DOUBLE) AS d, CAST(1 AS REAL) AS r) AS typed_t"
)
BY_2 = "CAST(2 AS DECIMAL(10, 2))"
# what stands around a chain, the value; PostgreSQL has these for a decimal and not for a double
AROUND = [
    (f"(12 / 2 / {BY_2}) % 2", 1),
    (f"(i / 2 / {BY_2}) % 2", 1),
    (f"MOD(i / 2 / {BY_2}, 2)", 1),
    (f"i / 2 / {BY_2} * 3 % 5", 4),
    (f"ROUND(i / 5 / {BY_2}, 1)", 1.2),
    (f"ROUND(SUM(i) / COUNT(*) / {BY_2}, 1)", 6),
    (f"(n / 2 / {BY_2}) % 2", 0.625),
    ("ROUND(12 / 5 / CAST(2 AS REAL), 1)", 1.2),
    ("ROUND(COUNT(*) / 4 / CAST(2 AS DOUBLE), 3)", 0.125),
]


@pytest.mark.parametrize("engine", [e for e in ENGINES if e != "sqlite"])
@pytest.mark.parametrize(("selected", "value"), AROUND, ids=[a[0] for a in AROUND])
def test_what_stands_around_a_chain_still_runs(selected: str, value: float, engine: str) -> None:
    assert compare.same_rows(_run(engine, f"SELECT {selected} FROM {TYPED}"), [(value,)])


@pytest.mark.skipif("FACT_PG_DSN" not in os.environ, reason="needs FACT_PG_DSN")
@pytest.mark.parametrize(
    ("chain", "kind"),
    [
        (f"i / 2 / {BY_2}", Decimal),
        (f"n / 2 / {BY_2}", Decimal),
        (f"d / 2 / {BY_2}", float),
        ("i / 2 / CAST(2 AS DOUBLE)", float),
    ],
)
def test_a_chain_has_the_type_of_its_numbers(chain: str, kind: type) -> None:
    ((value,),) = _run("postgres", f"SELECT {chain} FROM {TYPED}")
    assert type(value) is kind


@pytest.mark.parametrize("engine", [e for e in ENGINES if e != "sqlite"])
def test_a_chain_of_reals_stays_a_real(engine: str) -> None:
    """Equal to the same number in a REAL, which a double precision number is not."""
    chain = "r / CAST(3 AS REAL) / CAST(3 AS REAL)"
    sql = f"SELECT r / x / CAST(3 AS REAL) = {chain} FROM (SELECT r, CAST(3 AS REAL) AS x FROM "
    assert _run(engine, f"{sql}{TYPED}) AS u") == [(True,)]


REALS = "(SELECT CAST(1000 AS REAL) AS r, CAST(3 AS REAL) AS x) AS real_t"
BY_1 = "CAST(1 AS DECIMAL(10, 2))"


@pytest.mark.parametrize("divisor", [BY_1, "CAST(1 AS DOUBLE)", "CAST(1 AS REAL)"])
def test_a_quotient_of_reals_is_rounded_to_a_real(divisor: str) -> None:
    """As DuckDB has it: 1000 / 3 is 333.33334, a number that a REAL holds."""
    ((value,),) = _run("duckdb", f"SELECT CAST(r / x AS DOUBLE) FROM {REALS}")
    assert value > 333.33334
    for engine in ("duckdb", *(["postgres"] if "FACT_PG_DSN" in os.environ else [])):
        chain = f"r / x / {divisor}"
        assert compare.same_rows(
            _run(engine, f"SELECT CAST({chain} AS DOUBLE) FROM {REALS}"), [(value,)]
        )
        over = f"{chain} > CAST(333.33334 AS DOUBLE)"
        assert _run(engine, f"SELECT COUNT(*) FROM {REALS} WHERE {over}") == [(1,)]


@pytest.mark.parametrize("engine", [e for e in ENGINES if e != "sqlite"])
@pytest.mark.parametrize(
    ("number", "whole"),
    [
        ("{}", 2),
        ("-{}", -2),
        ("({} + 1) * 1", 4),
        ("COALESCE({}, 0)", 2),
        ("CASE WHEN {} > 1 THEN {} ELSE 0 END", 2),
        ("SUM({})", 2),
        ("SUM({}) OVER (PARTITION BY {})", 2),
        ("{} > 1", 1),
    ],
)
def test_a_half_is_cast_to_the_even_whole_number(number: str, whole: int, engine: str) -> None:
    text = number.replace("{}", f"(5 / 2 / {BY_1})")
    assert _run(engine, f"SELECT CAST({text} AS INTEGER)") == [(whole,)]


@pytest.mark.parametrize("engine", [e for e in ENGINES if e != "sqlite"])
def test_a_divisor_can_return_rows(engine: str) -> None:
    rows = _run(engine, f"SELECT 3 / UNNEST(ARRAY[1, 2]) / {BY_1}")
    assert compare.same_rows(rows, [(3,), (1.5,)])


@pytest.mark.skipif("FACT_PG_DSN" not in os.environ, reason="needs FACT_PG_DSN")
def test_an_interval_can_start_a_chain() -> None:
    chain = "(CAST('2026-01-02' AS TIMESTAMP) - CAST('2026-01-01' AS TIMESTAMP)) / 2 / "
    assert _run("postgres", f"SELECT {chain}CAST(3 AS DECIMAL(10, 2))") == [(timedelta(hours=4),)]


@pytest.mark.parametrize("engine", ENGINES)
def test_a_double_keeps_its_digits(engine: str) -> None:
    rows = _run(engine, f"SELECT d / 1 / CAST(1 AS DECIMAL(10, 2)) FROM {TYPED}")
    assert compare.same_rows(rows, [(12345678901.123456,)])


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("length", [180, 400])
@pytest.mark.parametrize(
    "start",
    ["3 / CAST(2 AS DOUBLE)", "3 / 2 / CAST(1 AS DOUBLE)"],
    ids=["a cast first", "whole numbers first"],
)
def test_a_long_chain_renders(start: str, length: int, engine: str) -> None:
    """With the recursion limit as Python sets it: a level per division would pass it."""
    rows = _run(engine, f"SELECT {start}" + " / CAST(1 AS DOUBLE)" * length)
    assert compare.same_rows(rows, [(1.5,)])


def test_only_a_chain_that_needs_it_gets_another_text() -> None:
    def text(sql: str, dialect: str) -> str:
        return compare.render(compare.bind(f"SELECT {sql} AS x", {}), dialect)

    by_b = 'CAST("b" AS DECIMAL(10, 2))'
    two = "COALESCE(2, NULLIF(1.0, 1.0))"
    assert text(f"a / 2 / {D}", "postgres") == f'SELECT "a" / {two} / {by_b} AS "x"'
    assert text("a / 2 / CAST(b AS DOUBLE)", "sqlite") == (
        'SELECT "a" * 1.0 / 2 / CAST("b" AS REAL) AS "x"'
    )
    assert text(f"a / {D} / {D}", "postgres") == f'SELECT "a" / {by_b} / {by_b} AS "x"'
    assert text(f"a / 2 / {D}", "duckdb") == f'SELECT "a" / 2 / {by_b} AS "x"'


def test_a_division_read_in_the_dialect_of_the_engine_stays_as_it_is() -> None:
    """There ``a / 2`` of whole numbers has no fraction, and a chain that starts with it neither."""
    tree = sqlglot.parse_one(f"SELECT 3 / 2 / {D.replace('b', '1')} AS x", dialect="postgres")
    assert compare.render(tree, "postgres") == 'SELECT 3 / 2 / CAST(1 AS DECIMAL(10, 2)) AS "x"'


def test_the_query_that_is_rendered_does_not_change() -> None:
    tree = compare.bind(f"SELECT a / 2 / {D}", {})
    before = tree.copy()
    compare.render(tree, "postgres")
    assert tree == before
