"""``x % y`` in a layer keeps its fraction on SQLite and PostgreSQL, as on DuckDB (D-080), and a
query with whole numbers that ran before still runs and gives the same."""

import sys
from decimal import Decimal
from typing import Any

import pytest

from factmodel.equivalence import compare
from tests.engines import DUCKDB, ENGINES, PG_DSN, POSTGRES, SQLITE, Failed, Result, run

BIG = 9007199254740993  # 2**53 + 1: no float holds it
ROWS = (
    "(SELECT CAST({} AS INTEGER) AS a, CAST({} AS INTEGER) AS b, CAST({} AS BIGINT) AS n, "
    "CAST({} AS DOUBLE PRECISION) AS x, CAST({} AS DOUBLE PRECISION) AS y, "
    "CAST({} AS DECIMAL(10, 2)) AS d, {} AS s)"
)
MOD_T = " UNION ALL ".join(
    ROWS.format(*row)[1:-1]
    for row in (
        (3, 2, BIG, 7.5, 2, "7.50", "'abcdef'"),
        (7, 2, BIG + 2, 2.5, -2, "2.50", "'ghijkl'"),
        (-7, 2, -BIG, -7.5, 2, "-7.50", "'mnopqr'"),
    )
)

# the cases and values of the three engines, worked out by hand
FRACTIONS: dict[str, tuple[str, list[tuple[Any, ...]]]] = {
    "F1": ("SELECT 3 / 2 % 5", [(1.5,)]),
    "F2": ("SELECT SUM(a / 2 % 5) FROM mod_t", [(1.5,)]),
    "F3": ("SELECT SUM(x % 2) FROM mod_t", [(0.5,)]),
    "F4": ("SELECT SUM(d % 2) FROM mod_t", [(0.5,)]),
    "F5": ("SELECT SUM(a % (b / 4)) FROM mod_t WHERE a > 0", [(0,)]),
    "F6": ("SELECT SUM(MOD(x, 2)) FROM mod_t", [(0.5,)]),
    "F7": ("SELECT COUNT(*) FROM mod_t WHERE x % 2 = 0", [(0,)]),
    "F8": ("SELECT a, x % y FROM mod_t ORDER BY a", [(-7, -1.5), (3, 1.5), (7, 0.5)]),
    "F9": ("SELECT a, a % 1.5 FROM mod_t ORDER BY a", [(-7, -1.0), (3, 0), (7, 1.0)]),
    "F10": ("SELECT a, a / 2 % b FROM mod_t ORDER BY a", [(-7, -1.5), (3, 1.5), (7, 1.5)]),
    "a chain": ("SELECT a, x % 4 % 1.25 FROM mod_t", [(-7, -1.0), (3, 1.0), (7, 0)]),
    "a large number in a chain": (
        "SELECT a, n % 1000 % 1.5 FROM mod_t",
        [(-7, 0), (3, 0), (7, 0.5)],
    ),
    "in a divisor": ("SELECT a, x % (y % 1.5) FROM mod_t", [(-7, 0), (3, 0), (7, 0)]),
    "of a sum": ("SELECT SUM(x) % 2 FROM mod_t", [(0.5,)]),
    "taken off": ("SELECT a, x - x % 2 FROM mod_t", [(-7, -6), (3, 6), (7, 2)]),
    "added in a sum": ("SELECT SUM(a + x % 2) FROM mod_t", [(3.5,)]),
    "added beside a division": (
        "SELECT a, b + a / 2 % 5 FROM mod_t",
        [(-7, -1.5), (3, 3.5), (7, 5.5)],
    ),
    "grouped": (
        "SELECT x % 2 AS r, COUNT(*) FROM mod_t GROUP BY x % 2",
        [(1.5, 1), (0.5, 1), (-1.5, 1)],
    ),
    "in a derived table": ("SELECT SUM(r) FROM (SELECT x % 2 AS r FROM mod_t) AS q", [(0.5,)]),
    "in a CTE": ("WITH q AS (SELECT x % 2 AS r FROM mod_t) SELECT MAX(r) FROM q", [(1.5,)]),
    "in a CASE": (
        "SELECT SUM(CASE WHEN a > 0 THEN x % 2 ELSE 0 END) FROM mod_t",
        [(2.0,)],
    ),
    "of nothing": ("SELECT x % NULL, NULL % x FROM mod_t WHERE a = 3", [(None, None)]),
}
WHOLE: dict[str, tuple[str, list[tuple[Any, ...]]]] = {
    "C1": ("SELECT SUM(a % 2) FROM mod_t", [(1,)]),
    "C2": ("SELECT a, a % b FROM mod_t ORDER BY a", [(-7, -1), (3, 1), (7, 1)]),
    "C3": ("SELECT SUM(a * b % 5) FROM mod_t", [(1,)]),
    "C4": (f"SELECT {BIG} % 2", [(1,)]),
    "C5": (
        "SELECT a, n % 2, n % 1000 FROM mod_t ORDER BY a",
        [(-7, -1, -993), (3, 1, 993), (7, 1, 995)],
    ),
    "C6": ("SELECT SUM(a / 2) FROM mod_t", [(1.5,)]),
    "C7": ("SELECT COUNT(*) FROM mod_t WHERE a % 2 = 1", [(2,)]),
    "a literal with a point": ("SELECT n % 2.0 FROM mod_t WHERE a = 3", [(1,)]),
    "a chain of large numbers": ("SELECT n % 9007199254740991 % 5 FROM mod_t WHERE a = 3", [(2,)]),
}
# PostgreSQL takes no decimal in these places
INTEGER_PLACES: dict[str, tuple[str, list[tuple[Any, ...]]]] = {
    "an argument": ("SELECT SUBSTRING(s, a % 4) FROM mod_t WHERE a > 0", [("cdef",), ("ijkl",)]),
    "added to a date": (
        "SELECT CAST(z.t + z.a % 4 AS TEXT) FROM "
        "(SELECT CAST('2026-01-01' AS DATE) AS t, a FROM mod_t WHERE a = 3) AS z",
        [("2026-01-04",)],
    ),
    "a column that is an argument": (
        "SELECT SUBSTRING(s, r) FROM (SELECT s, a % 4 AS r FROM mod_t WHERE a = 3) AS q",
        [("cdef",)],
    ),
    "a boolean": ("SELECT CAST(a % 2 AS BOOLEAN) FROM mod_t WHERE a = 3", [(True,)]),
    "in a GROUP BY too": (
        "SELECT SUBSTRING('abc', a % 4), a % 4 FROM mod_t WHERE a = 3 GROUP BY a % 4",
        [("c", 3)],
    ),
}


def _run(engine: str, sql: str) -> Result:
    if engine == POSTGRES and not PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    return run(engine, compare.render(compare.bind(sql, {}), engine).replace('"mod_t"', _table()))


def _table() -> str:
    return f"({MOD_T}) AS mod_t"


def _gives(engine: str, sql: str, rows: list[tuple[Any, ...]]) -> None:
    result = _run(engine, sql)
    assert not isinstance(result, Failed), result
    assert compare.same_rows(result, rows), result


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", FRACTIONS)
def test_a_remainder_keeps_its_fraction(name: str, engine: str) -> None:
    _gives(engine, *FRACTIONS[name])


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", WHOLE)
def test_whole_numbers_stay_exact(name: str, engine: str) -> None:
    _gives(engine, *WHOLE[name])


@pytest.mark.parametrize("engine", [POSTGRES, DUCKDB])
@pytest.mark.parametrize("name", INTEGER_PLACES)
def test_a_place_that_takes_only_an_integer_still_gets_one(name: str, engine: str) -> None:
    _gives(engine, *INTEGER_PLACES[name])


@pytest.mark.parametrize("engine", ENGINES)
def test_a_long_chain_renders_with_the_default_recursion_limit(engine: str) -> None:
    """C8."""
    assert sys.getrecursionlimit() == 1000
    _gives(engine, "SELECT 1000003" + " % 1009" * 180, [(84,)])


def test_the_text_of_a_chain_grows_with_its_length_and_not_by_doubling() -> None:
    lengths = [
        len(compare.render(compare.bind("SELECT a" + " % b" * n, {}), SQLITE)) for n in (10, 20)
    ]
    assert lengths[1] < 2.5 * lengths[0]


@pytest.mark.parametrize(
    ("engine", "value"),
    [(SQLITE, 0.09999999999999995), (DUCKDB, 0.09999999999999995), (POSTGRES, 0)],
)
def test_the_boundary_that_the_record_names(engine: str, value: float) -> None:
    """D-080: PostgreSQL has no 1 % 0.1 in floats, and in decimals nothing remains."""
    _gives(engine, "SELECT CAST(1 AS DOUBLE PRECISION) % CAST(0.1 AS DOUBLE PRECISION)", [(value,)])


@pytest.mark.parametrize(("engine", "value"), [(SQLITE, 0.5), (DUCKDB, 0), (POSTGRES, 0)])
def test_a_large_whole_number_beside_a_fraction(engine: str, value: float) -> None:
    """D-080: SQLite takes the whole number as a float there, which does not hold it."""
    _gives(engine, "SELECT n % 1.5 FROM mod_t WHERE a = 3", [(value,)])


def test_a_double_keeps_all_its_digits_on_postgres() -> None:
    """A cast from a double to a decimal keeps 15 digits, and the remainder would be 0."""
    _gives(POSTGRES, "SELECT CAST(9007199254740991 AS DOUBLE PRECISION) % 2", [(1,)])


@pytest.mark.parametrize(
    "sql", ["SELECT b + x % 2 FROM mod_t", "SELECT SUBSTRING(s, x % 2) FROM mod_t"]
)
def test_a_place_that_may_take_an_integer_is_left_as_it_is_on_postgres(sql: str) -> None:
    """D-080: the text cannot tell a sum of numbers from a date with a whole number."""
    assert _run(POSTGRES, sql) == Failed("42883")


def test_the_tree_and_the_text_of_another_engine_do_not_change() -> None:
    tree = compare.bind("SELECT a / 2 % 5, x % 2 FROM mod_t", {})
    before = tree.copy()
    for engine in (SQLITE, POSTGRES):
        compare.render(tree, engine)
    assert tree == before
    for engine in (DUCKDB, "snowflake"):
        assert compare.render(tree, engine) == tree.sql(dialect=engine, identify=True)


def test_a_whole_number_of_postgres_is_a_decimal_with_the_same_value() -> None:
    assert _run(POSTGRES, "SELECT n % 1000 FROM mod_t WHERE a = 3") == [(Decimal(993),)]
