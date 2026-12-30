"""A division keeps its fraction in the SQL the harness runs, also inside a chain.

In a layer ``a / b`` keeps the fraction. PostgreSQL and SQLite drop it between two whole numbers,
so ``compare.render`` has to write each division of a chain in a form that does not, and leave the
value of any other division as it was. The rows of an engine are compared by D-030.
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
    "in a divisor": (f"SUM(a / (c / 4 / {D}))", (44,)),
    "divided again": (f"SUM(a / 2 / {D} / 2 / c)", (77 / 240,)),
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
NEEDS_PG = pytest.mark.skipif("FACT_PG_DSN" not in os.environ, reason="needs FACT_PG_DSN")
ENGINES = ["duckdb", "sqlite", pytest.param("postgres", marks=NEEDS_PG)]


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


BY_1 = "CAST(1 AS DECIMAL(10, 2))"
BIG = "(SELECT CAST({} AS BIGINT) AS n) AS big_t"
ONE_TO_THREE = "(SELECT 1 AS a UNION ALL SELECT 2 UNION ALL SELECT 3) AS t"
# the query, its rows on each engine
WHOLE: dict[str, tuple[str, list[tuple[Any, ...]]]] = {
    "a third of a large number": (
        f"COUNT(*) FROM {BIG.format(3000000000000001)} WHERE n / 3 / {BY_1} > 1000000000000000",
        [(1,)],
    ),
    "no remainder": (f"4 / 2 / {BY_1}", [(2,)]),
    "a sum": (f"SUM(a) / 4 / {BY_1} FROM {ONE_TO_THREE}", [(1.5,)]),
    "a count": (f"COUNT(*) / 2 / {BY_1} FROM {ONE_TO_THREE}", [(1.5,)]),
    "a negative number": (f"n / 3 / {BY_1} FROM {BIG.format(-7)}", [(-7 / 3,)]),
    "zero": (f"n / 3 / {BY_1} FROM {BIG.format(0)}", [(0,)]),
    "a product": (f"a * b / c / {BY_1} FROM (SELECT 3 AS a, 5 AS b, 2 AS c) AS t", [(7.5,)]),
    "by one": (f"n / 1 / CAST(2 AS DECIMAL(10, 2)) FROM {BIG.format(7)}", [(3.5,)]),
    "a zero that a case keeps away": (
        f"CASE WHEN b <> 0 THEN a / b / {BY_1} END "
        "FROM (SELECT 7 AS a, 0 AS b UNION ALL SELECT 7, 2) AS t",
        [(None,), (3.5,)],
    ),
}


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", WHOLE)
def test_a_chain_of_whole_numbers_gives_the_same_on_each_engine(name: str, engine: str) -> None:
    selected, rows = WHOLE[name]
    assert compare.same_rows(_run(engine, f"SELECT {selected}"), rows)


@pytest.mark.parametrize("engine", ENGINES)
def test_a_chain_can_fall_on_the_other_side_of_a_limit(engine: str) -> None:
    """The exact value is 200.499999999999995. As a decimal the chain is 200.5 and as a DOUBLE less;
    SQLite and DuckDB have the DOUBLE."""
    chain = "n / 100000000000001 / CAST(0.01 AS DECIMAL(10, 2))"
    rows = _run(engine, f"SELECT CAST({chain} AS BIGINT) FROM {BIG.format(200500000000002)}")
    assert rows == [(201 if engine == "postgres" else 200,)]


@pytest.mark.parametrize(
    ("engine", "type_of", "kind"),
    [
        pytest.param("postgres", "CAST(pg_typeof({}) AS TEXT)", "numeric", marks=NEEDS_PG),
        ("sqlite", "typeof({})", "real"),
    ],
)
@pytest.mark.parametrize(
    ("first", "by", "source"),
    [
        ("a / 2", D, ROWS),
        ("n / 3", BY_1, BIG.format(3000000000000001)),
        ("n / 100", "CAST(10 AS DECIMAL(10, 2))", BIG.format(1700000000000000450)),
        ("4 / 2", BY_1, ONE_TO_THREE),
    ],
)
def test_the_first_quotient_has_a_type_with_a_fraction(
    first: str, by: str, source: str, engine: str, type_of: str, kind: str
) -> None:
    """The value of a quotient without a remainder does not tell whether a fraction was dropped."""
    text = compare.render(compare.bind(f"SELECT {first} / {by} FROM {source}", {}), engine)
    chain, _, rest = text.removeprefix("SELECT ").partition(" FROM ")
    quotient = chain[: chain.index(" / CAST(")]
    query = f"SELECT DISTINCT {type_of.format(quotient)} FROM {rest}"
    if engine == "sqlite":
        assert sqlite3.connect(":memory:").execute(query).fetchall() == [(kind,)]
    else:
        assert harness._fetch(os.environ["FACT_PG_DSN"], query) == [(kind,)]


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


@NEEDS_PG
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


@pytest.mark.parametrize("engine", [e for e in ENGINES if e != "sqlite"])
@pytest.mark.parametrize("divisor", [BY_1, "CAST(1 AS DOUBLE)", "CAST(1 AS REAL)"])
def test_a_quotient_of_reals_is_rounded_to_a_real(divisor: str, engine: str) -> None:
    """As DuckDB has it: 1000 / 3 is 333.33334, a number that a REAL holds."""
    ((value,),) = _run("duckdb", f"SELECT CAST(r / x AS DOUBLE) FROM {REALS}")
    assert value > 333.33334
    chain = f"r / x / {divisor}"
    rows = _run(engine, f"SELECT CAST({chain} AS DOUBLE) FROM {REALS}")
    assert compare.same_rows(rows, [(value,)])
    over = f"{chain} > CAST(333.33334 AS DOUBLE)"
    assert _run(engine, f"SELECT COUNT(*) FROM {REALS} WHERE {over}") == [(1,)]


@pytest.mark.parametrize("engine", [e for e in ENGINES if e != "sqlite"])
def test_a_divisor_can_return_rows(engine: str) -> None:
    rows = _run(engine, f"SELECT 3 / UNNEST(ARRAY[1, 2]) / {BY_1}")
    assert compare.same_rows(rows, [(3,), (1.5,)])
    reals = f"CAST(1000 AS REAL) / UNNEST(ARRAY[CAST(3 AS REAL)]) / {BY_1}"
    assert compare.same_rows(_run(engine, f"SELECT {reals} AS x"), [(REAL_1000_3,)])
    # a function that sqlglot has no class for
    rows = _run(engine, f"SELECT 3 / GENERATE_SUBSCRIPTS(ARRAY[7, 8], 1) / {BY_1}")
    assert compare.same_rows(rows, [(3,), (1.5,)])


@NEEDS_PG
def test_a_real_divided_by_null_stays_a_real() -> None:
    """In double precision the REAL nearest to 0.1 is another number, 0.10000000149011612."""
    reals = "(SELECT CAST(0.1 AS REAL) AS r) AS t"
    sql = f"SELECT CAST(COALESCE(r / NULL / CAST(1 AS REAL), r) AS VARCHAR) FROM {reals}"
    assert _run("postgres", sql) == [("0.1",)]


@pytest.mark.parametrize("engine", ["duckdb", "sqlite"])
def test_a_chain_by_a_type_that_sqlite_does_not_know(engine: str) -> None:
    rows = _run(engine, f"SELECT SUM(a / 2 / CAST(b AS BIGDECIMAL)) FROM {ROWS}")
    assert compare.same_rows(rows, [(77 / 60,)])


REAL_1000_3 = 333.3333435058594  # 1000 / 3 rounded to a REAL
A_B = "(SELECT 4 AS a, 2 AS b) AS t"
# the query, its row on PostgreSQL, SQLite and DuckDB: right or not, that is what it was before
KEPT: dict[str, tuple[str, tuple[Any, ...], tuple[Any, ...], tuple[Any, ...]]] = {
    "remainder": ("(12 / 2 / CAST(2 AS DECIMAL(10, 2))) % 2", (1,), (1,), (1,)),
    "reals": (f"r / x / {BY_1} FROM {REALS}", (REAL_1000_3,), (1000 / 3,), (REAL_1000_3,)),
    "reals in a condition": (
        f"COUNT(*) FROM {REALS} WHERE r / x / {BY_1} > CAST(333.33334 AS DOUBLE)",
        (1,),
        (0,),
        (1,),
    ),
    "in nullif": (f"CAST(NULLIF(2.5, 4 / 2 / {BY_1}) AS INTEGER)", (3,), (2,), (3,)),
    "in nullif, columns": (
        f"CAST(NULLIF(2.5, a / b / {BY_1}) AS INTEGER) FROM {A_B}",
        (3,),
        (2,),
        (3,),
    ),
    "doubles": (
        f"d / x / {BY_1} FROM (SELECT CAST(1000 AS DOUBLE) AS d, CAST(3 AS DOUBLE) AS x) AS t",
        *[(1000 / 3,)] * 3,
    ),
    "a decimal": (
        f"CAST(NULLIF(1.25, n / 2 / {BY_1}) AS INTEGER), n / 2 / {BY_1} "
        "FROM (SELECT CAST(5 AS DECIMAL(10, 2)) AS n) AS t",
        *[(1, 2.5)] * 3,
    ),
    "a whole number by a real": (
        f"a / x / {BY_1} FROM (SELECT 1000 AS a, CAST(3 AS REAL) AS x) AS t",
        (1000 / 3,),
        (1000 / 3,),
        (REAL_1000_3,),
    ),
    "a large decimal": (
        "CAST(n / 100 / CAST(10 AS DECIMAL(10, 2)) AS BIGINT) "
        "FROM (SELECT CAST(3606464975706633498 AS DECIMAL(20, 0)) AS n) AS t",
        (3606464975706634,),
        (3606464975706633,),
        (3606464975706634,),
    ),
    "a whole number of 16 digits": (
        f"CAST(n / 100 / CAST(10 AS DECIMAL(10, 2)) AS BIGINT) FROM {BIG.format(1234567890123450)}",
        *[(1234567890123,)] * 3,
    ),
    "a mean": (
        "SUM(i) / AVG(i) / CAST(MAX(i) AS DECIMAL(10, 2)) = 0.25 "
        "FROM (SELECT 1 AS i UNION ALL SELECT 3 UNION ALL SELECT 12) AS t",
        *[(True,)] * 3,
    ),
    "a real by a number in quotes": (
        f"r / '3' / {BY_1} FROM {REALS}",
        (REAL_1000_3,),
        (1000 / 3,),
        (REAL_1000_3,),
    ),
}


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", KEPT)
def test_a_control_keeps_the_value_it_had(name: str, engine: str) -> None:
    selected, *rows = KEPT[name]
    row = rows[["postgres", "sqlite", "duckdb"].index(engine)]
    assert compare.same_rows(_run(engine, f"SELECT {selected}"), [row])


FOUR = "(SELECT 1 AS n UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4) AS four_t"


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(
    "chain",
    [
        f"7 / 3 / {BY_1}",
        f"5 / 2 / {BY_1}",
        f"5 / 2 / {BY_1} + 0",
        f"CASE WHEN 1 = 1 THEN 5 / 2 / {BY_1} ELSE 1 END",
        f"CAST(7 / 3 / {BY_1} AS DOUBLE)",
    ],
)
def test_a_chain_can_be_a_number_of_rows(chain: str, engine: str) -> None:
    """2.33 and 2.5 are two rows on DuckDB. SQLite stops at a number with a fraction there."""
    frame = f"ORDER BY n ROWS BETWEEN ({chain}) PRECEDING AND CURRENT ROW"
    rows = _run(engine, f"SELECT SUM(n) OVER ({frame}) AS x FROM {FOUR} ORDER BY x")
    assert compare.same_rows(rows, [(1,), (3,), (6,), (9,)])
    limit = f"SELECT n FROM {FOUR} ORDER BY n LIMIT ({chain})"
    assert compare.same_rows(_run(engine, limit), [(1,), (2,)])
    assert compare.same_rows(_run(engine, f"{limit} OFFSET ({chain})"), [(3,), (4,)])
    fetch = f"SELECT n FROM {FOUR} ORDER BY n FETCH FIRST ({chain}) ROWS ONLY"
    assert compare.same_rows(_run(engine, fetch), [(1,), (2,)])


@pytest.mark.parametrize("engine", ENGINES)
def test_a_chain_compared_in_a_number_of_rows_keeps_its_fraction(engine: str) -> None:
    """1 / 2 is 0.5, so all four rows count."""
    count = f"SELECT COUNT(*) FROM {FOUR} WHERE n / 2 / {BY_1} > 0.4"
    rows = _run(engine, f"SELECT n FROM {FOUR} ORDER BY n LIMIT ({count})")
    assert compare.same_rows(rows, [(1,), (2,), (3,), (4,)])


@pytest.mark.parametrize("engine", ENGINES)
def test_a_distance_in_a_frame_keeps_its_fraction(engine: str) -> None:
    """3.4 is 2.4 after 1, within 2.5 and not within 2."""
    values = "(SELECT CAST(1 AS DECIMAL(10, 2)) AS n UNION ALL SELECT 3.4) AS t"
    frame = f"ORDER BY n RANGE BETWEEN 5 / 2 / {BY_1} PRECEDING AND CURRENT ROW"
    rows = _run(engine, f"SELECT COUNT(*) OVER ({frame}) AS x FROM {values} ORDER BY x")
    assert compare.same_rows(rows, [(1,), (2,)])


@pytest.mark.parametrize("engine", ENGINES)
def test_a_chain_in_a_query_with_a_limit_keeps_its_fraction(engine: str) -> None:
    total = f"SELECT SUM(a / 2 / {D}) AS x FROM {ROWS} LIMIT 1"
    assert compare.same_rows(_run(engine, total), [(77 / 60,)])


def test_no_cast_is_written_around_a_chain() -> None:
    """A half that becomes a whole number may be rounded as after one division by a decimal."""
    tree = compare.bind(f"SELECT CAST(5 / 2 / {BY_1} AS INTEGER) AS x", {})
    by_1 = "CAST(1 AS DECIMAL(10, 2))"
    assert compare.render(tree, "postgres") == (
        f'SELECT CAST(5 / GREATEST(2, NULLIF(1.0, 1.0)) / {by_1} AS INT) AS "x"'
    )
    assert compare.render(tree, "sqlite") == (
        'SELECT CAST(5 * 1.0 / 2 / CAST(1 AS REAL(10, 2)) AS INTEGER) AS "x"'
    )


@NEEDS_PG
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
    two = "GREATEST(2, NULLIF(1.0, 1.0))"
    assert text(f"a / 2 / {D}", "postgres") == f'SELECT "a" / {two} / {by_b} AS "x"'
    assert text(f"SUM(a / 2 / {D})", "postgres") == f'SELECT SUM("a" / {two} / {by_b}) AS "x"'
    assert text("a / 2 / CAST(b AS DOUBLE)", "sqlite") == (
        'SELECT "a" * 1.0 / 2 / CAST("b" AS REAL) AS "x"'
    )
    assert text(f"a / {D} / {D}", "postgres") == f'SELECT "a" / {by_b} / {by_b} AS "x"'
    for other in ("duckdb", "trino"):
        assert text(f"a / 2 / {D}", other) == f'SELECT "a" / 2 / {by_b} AS "x"'


def test_a_division_read_in_the_dialect_of_the_engine_stays_as_it_is() -> None:
    """There ``a / 2`` of whole numbers has no fraction, and a chain that starts with it neither."""
    tree = sqlglot.parse_one(f"SELECT 3 / 2 / {D.replace('b', '1')} AS x", dialect="postgres")
    assert compare.render(tree, "postgres") == 'SELECT 3 / 2 / CAST(1 AS DECIMAL(10, 2)) AS "x"'


def test_the_query_that_is_rendered_does_not_change() -> None:
    tree = compare.bind(f"SELECT a / 2 / {D}", {})
    before = tree.copy()
    compare.render(tree, "postgres")
    assert tree == before
