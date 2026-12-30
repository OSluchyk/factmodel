"""``x % y`` in a layer keeps its fraction on SQLite and PostgreSQL, as on DuckDB (D-080), and a
query with whole numbers that ran before still runs and gives the same."""

import sys
from decimal import Decimal
from typing import Any

import pytest
from sqlglot import exp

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
    "rounded, in a list, in a window and a filter": (
        "SELECT a, ROUND(x % 2, 1), CASE WHEN 1.5 IN (SELECT x % 2 FROM mod_t) THEN 1 ELSE 0 END, "
        "COUNT(*) OVER (PARTITION BY x % 2) FROM mod_t",
        [(-7, -1.5, 1, 1), (3, 1.5, 1, 1), (7, 0.5, 1, 1)],
    ),
    "of a product with a large REAL": ("SELECT 1000000000000 * 1e8 % 7", [(2,)]),
    "beside a sum of numbers": ("SELECT SUM(x % 2 + (a + 1) + a * 2) FROM mod_t", [(12.5,)]),
    "counted": (
        "SELECT COUNT(DISTINCT x % 2), COUNT(CASE WHEN x % 2 > 1 THEN x % 2 END) FROM mod_t",
        [(3, 1)],
    ),
    "in a CASE": (
        "SELECT SUM(CASE WHEN a > 0 THEN x % 2 ELSE 0 END) FROM mod_t",
        [(2.0,)],
    ),
    "in a number that has another": (
        "SELECT a, (x % 3 + 1) % 2, x % (y % 1.5 + 1) FROM mod_t",
        [(-7, -0.5, 0), (3, 0.5, 0), (7, 1.5, 0)],
    ),
    "in a function under another": (
        "SELECT a, ABS(x % 2) % 1, COALESCE(x % 3, 0) % 2 FROM mod_t",
        [(-7, 0.5, -1.5), (3, 0.5, 1.5), (7, 0.5, 0.5)],
    ),
    "of a sum of another": ("SELECT SUM(x % 2) % 3 FROM mod_t", [(0.5,)]),
    "of a subquery": (
        "SELECT (SELECT MAX(x) FROM mod_t) % 2, 7 % (SELECT MAX(x) FROM mod_t) FROM mod_t "
        "WHERE a = 3",
        [(1.5, 7)],
    ),
    "large numbers before a fraction": (
        f"SELECT {BIG} % 4611686018427387904 % 1000 % 1.5",
        [(0,)],
    ),
    "of nothing": ("SELECT x % NULL, NULL % x FROM mod_t WHERE a = 3", [(None, None)]),
}
# right on SQLite too; PostgreSQL keeps its error, as D-080 says
IN_A_TABLE: dict[str, tuple[str, list[tuple[Any, ...]]]] = {
    "a derived table": ("SELECT SUM(r) FROM (SELECT x % 2 AS r FROM mod_t) AS q", [(0.5,)]),
    "a CTE": ("WITH q AS (SELECT x % 2 AS r FROM mod_t) SELECT MAX(r) FROM q", [(1.5,)]),
    "a set operation": (
        "SELECT SUM(r) FROM (SELECT 1 AS r UNION ALL SELECT x % 2 AS k FROM mod_t) AS q",
        [(1.5,)],
    ),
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
    "the largest literals": (
        "SELECT 9223372036854775807 % 1000, -9223372036854775807 % 10",
        [(807, -7)],
    ),
    "a subquery on each side": (
        "SELECT (SELECT COUNT(*) FROM mod_t) % (SELECT MIN(b) FROM mod_t), "
        "(SELECT MAX(a) FROM mod_t) % 4, MOD((SELECT SUM(a) FROM mod_t), 2)",
        [(1, 3, 1)],
    ),
    "grouped by one inside another": (
        "SELECT (a % 4 + 1) % 2, COUNT(*) FROM mod_t GROUP BY a % 4",
        [(0, 2), (0, 1)],
    ),
    "a column with a count of nothing": (
        "SELECT COUNT(*) % 2, SUM(a) % 2 FROM mod_t WHERE a > 9",
        [(0, None)],
    ),
    "beside a QUALIFY": (
        "SELECT a % 4 FROM mod_t QUALIFY ROW_NUMBER() OVER (ORDER BY a) = 1",
        [(-3,)],
    ),
    "in a QUALIFY": (
        "SELECT a FROM mod_t QUALIFY a % 4 = 3 AND "
        "ROW_NUMBER() OVER (PARTITION BY b ORDER BY a DESC) = 1",
        [(7,)],
    ),
    "of a window in a QUALIFY": (
        "SELECT a FROM mod_t QUALIFY ROW_NUMBER() OVER (ORDER BY a) % 2 = 1",
        [(-7,), (7,)],
    ),
    "under a division inside another": (
        "SELECT SUM(((a % 4) / 1) % 2 + COALESCE(a % 4 / 1, 0) % 2 % 5) FROM mod_t",
        [(2,)],
    ),
    "a chain of large numbers": ("SELECT n % 9007199254740991 % 5 FROM mod_t WHERE a = 3", [(2,)]),
}
DATES = (
    "(SELECT CAST('2026-01-11' AS DATE) AS t, CAST('2026-01-21' AS DATE) AS u, 3 AS a "
    "UNION ALL SELECT CAST('2026-02-01' AS DATE), CAST('2026-02-21' AS DATE), 4) AS dates"
)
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
    "a column of a SELECT * in a set operation": (
        "SELECT SUBSTRING('abcdef', r) FROM (SELECT 4 AS r UNION ALL "
        "SELECT * FROM (SELECT a % 4 AS m FROM mod_t WHERE a = 3) AS z) AS q",
        [("def",), ("cdef",)],
    ),
    "a column read by a star": (
        "WITH q AS (SELECT MAX(a) % 4 AS r FROM mod_t) "
        "SELECT SUBSTRING('abcdef', (SELECT * FROM q))",
        [("cdef",)],
    ),
    "a column read as a field": (
        "SELECT SUBSTRING('abcdef', (q).r) FROM (SELECT a % 4 AS r FROM mod_t WHERE a = 3) AS q",
        [("cdef",)],
    ),
    "a column read in a QUALIFY": (
        "SELECT a % 4 AS w FROM mod_t WHERE a = 3 "
        "QUALIFY ROW_NUMBER() OVER (ORDER BY a) = 1 AND SUBSTRING(s, w) = 'cdef'",
        [(3,)],
    ),
    "a value that WITHIN GROUP gives out": (
        "SELECT SUBSTRING('abcdef', MODE() WITHIN GROUP (ORDER BY a % 4)) FROM mod_t",
        [("cdef",)],
    ),
    "in a difference of dates": (f"SELECT SUM(u - a % 4 - t) FROM {DATES}", [(27,)]),
    "in a date that is taken off": (f"SELECT AVG(u - (t + a % 4)) FROM {DATES}", [(13.5,)]),
    "in a column of dates": (
        f"SELECT SUM(v - t) FROM (SELECT u + a % 4 AS v, t FROM {DATES}) AS q",
        [(33,)],
    ),
    "beside a number with the name of the date": (
        "SELECT CAST(t + a % 4 AS TEXT) FROM (SELECT CAST('2026-01-01' AS DATE) AS t, 3 AS a) AS q "
        "WHERE EXISTS (SELECT 1 FROM (SELECT 5 AS t) AS w WHERE t * 2 = 10)",
        [("2026-01-04",)],
    ),
    "in a recursive CTE": (
        "WITH RECURSIVE q AS (SELECT 1 AS i, 1 AS k UNION ALL "
        "SELECT i * 3 % 7, k + 1 FROM q WHERE k < 5) SELECT SUM(i) FROM q",
        [(16,)],
    ),
    "a boolean": ("SELECT CAST(a % 2 AS BOOLEAN) FROM mod_t WHERE a = 3", [(True,)]),
    "in a GROUP BY too": (
        "SELECT SUBSTRING('abc', a % 4), a % 4 FROM mod_t WHERE a = 3 GROUP BY a % 4",
        [("c", 3)],
    ),
}


def _run(engine: str, sql: str) -> Result:
    return _run_tree(engine, compare.bind(sql, {}))


def _run_tree(engine: str, tree: exp.Expr) -> Result:
    if engine == POSTGRES and not PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    return run(engine, compare.render(tree, engine).replace('"mod_t"', _table()))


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


@pytest.mark.parametrize("name", IN_A_TABLE)
def test_a_remainder_that_is_a_column_of_a_table_of_the_query(name: str) -> None:
    for engine in (SQLITE, DUCKDB):
        _gives(engine, *IN_A_TABLE[name])
    assert _run(POSTGRES, IN_A_TABLE[name][0]) == Failed("42883")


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
    assert sys.getrecursionlimit() == 1000
    _gives(engine, "SELECT 1000003" + " % 1009" * 180, [(84,)])


@pytest.mark.parametrize("engine", ENGINES)
def test_a_long_chain_of_a_column_renders_too(engine: str) -> None:
    _gives(engine, "SELECT SUM(a" + " % 1009" * 180 + ") FROM mod_t", [(3,)])


@pytest.mark.parametrize("step", ["{} % b", "({} * 31 + b) % 1009", "b % ({} + 1009)"])
def test_the_text_does_not_double_with_each_step(step: str) -> None:
    def length(steps: int) -> int:
        number = "a"
        for _ in range(steps):
            number = step.format(number)
        return len(compare.render(compare.bind(f"SELECT {number}", {}), SQLITE))

    assert length(20) < 5 * length(10)


def test_the_text_has_an_end_with_a_function_between_the_remainders() -> None:
    number = "a"
    for _ in range(20):
        number = f"COALESCE({number}, 0) % 97"
    tree = compare.bind(f"SELECT SUM({number}) FROM mod_t", {})
    assert len(compare.render(tree, SQLITE)) < 1_000_000
    for engine in (SQLITE, DUCKDB):
        assert _run_tree(engine, tree) == [(3,)]


@pytest.mark.parametrize("engine", ENGINES)
def test_the_queries_around_a_reference_keep_its_text(engine: str) -> None:
    """``fact equivalence script`` compares with them, and a script that fails where the run does
    not is no comparison."""
    fraction = compare.bind("SELECT x % 2 AS r FROM mod_t UNION ALL SELECT a % 2 FROM mod_t", {})
    place = compare.bind(INTEGER_PLACES["an argument"][0], {})
    values = compare.value_query(fraction)
    assert _run_tree(engine, values) == [(5,)]
    assert _run_tree(engine, compare.count_query(fraction, fraction)) == [(6, 6, 0, 0)]
    if engine != SQLITE:
        assert _run_tree(engine, compare.count_query(fraction, place)) != []


@pytest.mark.parametrize(
    ("engine", "value"),
    [(SQLITE, 0.09999999999999995), (DUCKDB, 0.09999999999999995), (POSTGRES, 0)],
)
def test_the_boundary_that_the_record_names(engine: str, value: float) -> None:
    """D-080: PostgreSQL has no 1 % 0.1 in floats, and in decimals nothing remains."""
    sql = "SELECT CAST(1 AS DOUBLE PRECISION) % CAST(0.1 AS DOUBLE PRECISION)"
    assert _run(engine, sql) == [(value,)]  # same_rows would take 0.1 for it


@pytest.mark.parametrize(
    ("engine", "value", "rows"),
    [(SQLITE, 0.09999999999999995, 0), (DUCKDB, 0, 3), (POSTGRES, 0, 3)],
)
def test_the_boundary_of_decimals_that_the_record_names(
    engine: str, value: float, rows: int
) -> None:
    """D-080: SQLite holds a decimal as a float."""
    _gives(engine, "SELECT 1 % 0.1", [(value,)])
    prices = "(SELECT 1.10 AS p UNION ALL SELECT 2.20 UNION ALL SELECT 4.40) AS q"
    _gives(engine, f"SELECT COUNT(*) FROM {prices} WHERE p * 100 % 10 = 0", [(rows,)])


@pytest.mark.parametrize(("engine", "value"), [(SQLITE, 0.5), (DUCKDB, 0), (POSTGRES, 0)])
def test_a_large_whole_number_beside_a_fraction(engine: str, value: float) -> None:
    """D-080: SQLite takes the whole number as a float there, which does not hold it."""
    _gives(engine, "SELECT n % 1.5 FROM mod_t WHERE a = 3", [(value,)])


def test_a_double_keeps_all_its_digits_on_postgres() -> None:
    """A cast from a double to a decimal keeps 15 digits, and the remainder would be 0."""
    _gives(POSTGRES, "SELECT CAST(9007199254740991 AS DOUBLE PRECISION) % 2", [(1,)])


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT b + x % 2 FROM mod_t",
        "SELECT FLOOR(x % 2) FROM mod_t",
        "SELECT SUBSTRING(s, x % 2) FROM mod_t",
    ],
)
def test_a_place_that_may_take_an_integer_is_left_as_it_is_on_postgres(sql: str) -> None:
    """D-080: the text cannot tell a sum of numbers from a date with a whole number."""
    assert _run(POSTGRES, sql) == Failed("42883")


def test_a_double_that_the_text_shows_changes_the_whole_query_on_postgres() -> None:
    """D-080: PostgreSQL refuses the query as it is, so nothing that ran can stop."""
    _gives(POSTGRES, "SELECT b + x % 2, 3 / 2 % 5 FROM mod_t WHERE a = 3", [(3.5, 1.5)])
    for side in ("(a / 2 + 0.5)", "-(a / 2) * -1", "CAST(a AS DOUBLE PRECISION) / 2"):
        half = 2 if "0.5" in side else 1.5
        _gives(POSTGRES, f"SELECT FLOOR({side} % 5 * 2) FROM mod_t WHERE a = 3", [(half * 2,)])


@pytest.mark.parametrize(
    ("sql", "duckdb", "postgres"),
    [
        ("SELECT CAST(1152921504606846976 AS DOUBLE PRECISION) % 1000", 976, 0),
        ("SELECT CAST(CAST(2.5 AS DOUBLE PRECISION) % 2 AS INTEGER)", 0, 1),
        ("SELECT CAST(CAST(-2.5 AS DOUBLE PRECISION) % 2 AS INTEGER)", 0, -1),
        ("SELECT CASE WHEN CAST(0.7 AS REAL) % 1 = CAST(0.7 AS REAL) THEN 1 ELSE 0 END", 1, 0),
    ],
)
def test_the_other_numbers_that_the_record_names(sql: str, duckdb: int, postgres: int) -> None:
    """D-080: what a decimal made from the text of a double changes."""
    _gives(DUCKDB, sql, [(duckdb,)])
    _gives(POSTGRES, sql, [(postgres,)])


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
