"""A probe by hand with ``||`` before a bitwise operator keeps the reading of its own engine.

DuckDB reads ``a || n & 3`` as ``a || (n & 3)``; PostgreSQL and SQLite read ``(a || n) & 3``.
Each case is one text with no parentheses, written in one dialect and run on another engine.
DuckDB and SQLite count in process, PostgreSQL when ``FACT_PG_DSN`` is set. Counts are known by
construction.
"""

import sqlite3
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from factmodel.model.types import Probe
from factmodel.probes import fingerprint, render
from tests.adapters.helpers import PG_DSN

DDL = (
    "CREATE TABLE item (id INTEGER PRIMARY KEY, a TEXT, n INTEGER, m INTEGER)",
    "CREATE TABLE target (id INTEGER PRIMARY KEY, c TEXT)",
    "INSERT INTO item VALUES (1, 'A', 2, 5), (2, 'B', 4, 1)",
    "INSERT INTO target VALUES (1, 'A2'), (2, 'A3'), (3, 'A16'), (4, 'A1'), (5, 'A2x'), (6, 'A'),"
    " (7, 'xA7'), (8, 'AA2'), (9, 'A2A'), (10, '2A'), (11, 'A-3'), (12, 'A4'), (13, '3A2')",
)
WHERE = "SELECT COUNT(*) AS row_count FROM item AS s CROSS JOIN target AS t WHERE {}"
LIST = (
    "SELECT COUNT(*) AS row_count FROM (SELECT {} AS k FROM item AS s) AS q"
    " JOIN target AS t ON q.k = t.c"
)
ON = "SELECT COUNT(*) AS row_count FROM item AS s JOIN target AS t ON {}"

# the statement, the text, DuckDB's reading and PostgreSQL's reading of it
CASES = {
    "P1 and": (WHERE, "s.a || s.n & 3 = t.c", "s.a || (s.n & 3) = t.c", "(s.a || s.n) & 3 = t.c"),
    "P2 or": (WHERE, "s.a || s.n | 1 = t.c", "s.a || (s.n | 1) = t.c", "(s.a || s.n) | 1 = t.c"),
    "P3 shift left": (
        WHERE,
        "s.a || s.n << 3 = t.c",
        "s.a || (s.n << 3) = t.c",
        "(s.a || s.n) << 3 = t.c",
    ),
    "P4 shift right": (
        WHERE,
        "s.a || s.m >> 1 = t.c",
        "s.a || (s.m >> 1) = t.c",
        "(s.a || s.m) >> 1 = t.c",
    ),
    "P5 in a chain": (
        WHERE,
        "s.a || s.n & 3 || 'x' = t.c",
        "s.a || (s.n & 3) || 'x' = t.c",
        "((s.a || s.n) & 3) || 'x' = t.c",
    ),
    "P7 with arithmetic": (
        WHERE,
        "s.a || s.n + 1 & 3 = t.c",
        "s.a || ((s.n + 1) & 3) = t.c",
        "(s.a || (s.n + 1)) & 3 = t.c",
    ),
    "P8 two bitwise operators": (
        WHERE,
        "s.a || s.n & 3 | 1 = t.c",
        "s.a || ((s.n & 3) | 1) = t.c",
        "((s.a || s.n) & 3) | 1 = t.c",
    ),
    "P10 in a function": (
        WHERE,
        "LENGTH(s.a || s.n << 3) = 3 AND t.id = 1",
        "LENGTH(s.a || (s.n << 3)) = 3 AND t.id = 1",
        "LENGTH((s.a || s.n) << 3) = 3 AND t.id = 1",
    ),
    "P12 in a join": (
        ON,
        "s.a || s.n | 1 = t.c",
        "s.a || (s.n | 1) = t.c",
        "(s.a || s.n) | 1 = t.c",
    ),
    "P13 in a subquery": (LIST, "s.a || s.m >> 1", "s.a || (s.m >> 1)", "(s.a || s.m) >> 1"),
    "bitwise operators on both sides": (
        WHERE,
        "s.n | 1 || s.a || s.n & 3 = t.c",
        "(s.n | 1) || s.a || (s.n & 3) = t.c",
        "((s.n | 1) || s.a || s.n) & 3 = t.c",
    ),
    "arithmetic before the text join": (
        WHERE,
        "s.n + 1 || s.a || s.n & 3 = t.c",
        "(s.n + 1) || s.a || (s.n & 3) = t.c",
        "((s.n + 1) || s.a || s.n) & 3 = t.c",
    ),
}
# forms outside the change: the text and the count on every engine, None when it is refused
CONTROLS: dict[str, tuple[str, int | None]] = {
    "C2 bitwise before the text join": ("s.n & 3 || s.a = t.c", 1),
    "C5 concat": ("CONCAT(s.a, s.n & 3) = t.c", 1),
    "C9 parentheses around the bitwise operation": ("s.a || (s.n & 3) = t.c", 1),
    "C10 parentheses around the text join": ("(s.a || s.n) & 3 = t.c", None),
}
FAILED = "failed: "

Run = Callable[[str], int | str]


def _run(execute: Callable[[str], Any], error: type[Exception]) -> Run:
    """The count of a query, or the first line of the engine's message."""

    def run(sql: str) -> int | str:
        try:
            return int(execute(sql).fetchone()[0])
        except error as refused:
            return FAILED + str(refused).splitlines()[0]

    return run


@pytest.fixture(scope="module")
def duckdb_run() -> Iterator[Run]:
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    for statement in DDL:
        con.execute(statement)
    yield _run(con.execute, duckdb.Error)
    con.close()


@pytest.fixture(scope="module")
def sqlite_run() -> Iterator[Run]:
    con = sqlite3.connect(":memory:")
    for statement in DDL:
        con.execute(statement)
    yield _run(con.execute, sqlite3.Error)
    con.close()


@pytest.fixture(scope="module")
def postgres_run() -> Iterator[Run]:
    if not PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    import psycopg

    schema = f"b_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(PG_DSN, autocommit=True) as pg:
        pg.execute(f"CREATE SCHEMA {schema}")
        try:
            pg.execute(f"SET search_path TO {schema}")
            for statement in DDL:
                pg.execute(statement)
            yield _run(pg.execute, psycopg.Error)
        finally:
            pg.execute(f"DROP SCHEMA {schema} CASCADE")


@pytest.fixture
def run(request: pytest.FixtureRequest, engine: str) -> Run:
    found: Run = request.getfixturevalue(f"{engine}_run")
    return found


def _probe(dialect: str, statement: str, text: str) -> Probe:
    return Probe.model_validate(
        {
            "kind": "probe",
            "id": "row-count-item",
            "probe_kind": "row_count",
            "entity": "item",
            "fact": "item",
            "dialect": dialect,
            "sql": statement.format(text),
        }
    )


def _counted(run: Run, engine: str, probe: Probe) -> int | str:
    sql = render(probe, engine)
    assert sql is not None
    return run(sql)


@pytest.mark.parametrize("engine", ["duckdb", "postgres", "sqlite"])
@pytest.mark.parametrize("case", CASES)
def test_a_duckdb_probe_counts_the_same_on_every_engine(run: Run, engine: str, case: str) -> None:
    statement, text, reading, _ = CASES[case]
    count = 2 if case == "P10 in a function" else 1  # A16 and B32 have three characters
    assert _counted(run, engine, _probe("duckdb", statement, text)) == count
    assert run(statement.format(reading)) == count


@pytest.mark.parametrize("engine", ["duckdb", "postgres"])
@pytest.mark.parametrize("case", CASES)
def test_a_postgres_probe_is_refused_as_with_its_parentheses(
    run: Run, engine: str, case: str
) -> None:
    statement, text, _, reading = CASES[case]
    refused = _counted(run, engine, _probe("postgres", statement, text))
    assert str(refused).startswith(FAILED)
    assert refused == run(statement.format(reading))


@pytest.mark.parametrize("engine", ["duckdb"])
@pytest.mark.parametrize("case", ["P1 and", "P3 shift left", "P4 shift right", "P13 in a subquery"])
def test_a_sqlite_probe_is_refused_as_with_its_parentheses(
    run: Run, engine: str, case: str
) -> None:
    statement, text, _, reading = CASES[case]
    refused = _counted(run, engine, _probe("sqlite", statement, text))
    assert str(refused).startswith(FAILED)
    assert refused == run(statement.format(reading))


@pytest.mark.parametrize(
    ("engine", "count"),
    [("duckdb", 1), ("postgres", None), ("sqlite", 0)],
    ids=["duckdb", "postgres", "sqlite"],
)
def test_p1_keeps_its_outcome_on_its_own_engine(run: Run, engine: str, count: int | None) -> None:
    got = _counted(run, engine, _probe(engine, WHERE, CASES["P1 and"][1]))
    assert str(got).startswith(FAILED) if count is None else got == count


@pytest.mark.parametrize("stored", ["postgres", "sqlite"])
@pytest.mark.parametrize("engine", ["sqlite"])
@pytest.mark.parametrize(
    ("text", "postgres", "sqlite"),
    [
        # item 1 is (n, m) = (2, 5): 25 & 3 = 1, 25 << 1 = 50, 3 || 2 and 5 = 32 & 5 = 0
        ("s.n || s.m & 3", 1, 1),
        ("s.n || s.m << 1", 50, 50),
        ("s.n + 1 || s.n & 7", 0, 2 + (12 & 7)),
        ("s.n || s.m & 3 || s.n", 12, 25 & 32),
        ("s.m / 2 || s.n & 7", 22 & 7, 5 // 22 & 7),
    ],
    ids=["and", "shift left", "arithmetic first", "in a chain", "division first"],
)
def test_sqlite_computes_the_reading_of_the_dialect(
    run: Run, engine: str, stored: str, text: str, postgres: int, sqlite: int
) -> None:
    """SQLite takes a text of digits as a number, so the order shows in the value."""
    probe = _probe(stored, "SELECT {} AS row_count FROM item AS s WHERE s.id = 1", text)
    assert _counted(run, engine, probe) == (postgres if stored == "postgres" else sqlite)


@pytest.mark.parametrize("engine", ["duckdb", "postgres"])
@pytest.mark.parametrize(
    ("case", "stored"),
    [(case, stored) for case in CONTROLS for stored in ("duckdb", "postgres")]
    # SQLite reads the other two in another order or has another CONCAT
    + [(case, "sqlite") for case in CONTROLS if "parentheses" in case],
)
def test_every_other_form_keeps_its_outcome(run: Run, engine: str, case: str, stored: str) -> None:
    text, count = CONTROLS[case]
    got = _counted(run, engine, _probe(stored, WHERE, text))
    assert str(got).startswith(FAILED) if count is None else got == count


@pytest.mark.parametrize(
    ("stored", "written", "source", "text"),
    [
        ("duckdb", "duckdb", "a || n & 3", '"a" || ("n" & 3)'),
        ("duckdb", "postgres", "a || n & 3", '"a" || ("n" & 3)'),
        ("duckdb", "sqlite", "a || n & 3", '"a" || ("n" & 3)'),
        ("postgres", "duckdb", "a || n & 3", '("a" || "n") & 3'),
        ("sqlite", "duckdb", "a || n & 3", '("a" || "n") & 3'),
        # the own engine reads its own text; the order of redshift is not in the vocabulary
        ("postgres", "postgres", "a || n & 3", '"a" || "n" & 3'),
        ("sqlite", "sqlite", "a || n << 3", '"a" || "n" << 3'),
        ("redshift", "duckdb", "a || n & 3", '"a" || "n" & 3'),
        # a chain of one operator and arithmetic in arithmetic need none
        ("duckdb", "sqlite", "a || a || n & 3 & 1", '"a" || "a" || ("n" & 3 & 1)'),
        ("duckdb", "sqlite", "n * 2 - 1 || n & 3", '("n" * 2 - 1) || ("n" & 3)'),
        ("duckdb", "sqlite", "n % 2 || n & 3", '("n" % 2) || ("n" & 3)'),
        ("duckdb", "sqlite", "a || n & 3 || a & 1", '"a" || ("n" & 3) || ("a" & 1)'),
        ("duckdb", "sqlite", "n * 3 || n & 3", '("n" * 3) || ("n" & 3)'),
        ("duckdb", "postgres", "a || ~n & 3", '"a" || (~"n" & 3)'),
        # sqlglot has the reach of these wrong, so they get no parentheses
        ("duckdb", "duckdb", "a || ~m + 1 - k & 7", '"a" || ~"m" + 1 - "k" & 7'),
        ("duckdb", "duckdb", "a || n & 3 <-> k", '"a" || "n" & 3 <-> "k"'),
        ("duckdb", "sqlite", "a || n + 1 & ~8", '"a" || (("n" + 1) & ~8)'),
        ("duckdb", "sqlite", "a || n & ~k || m + 1", '"a" || ("n" & ~"k") || ("m" + 1)'),
        ("duckdb", "duckdb", "n - ~m & 1 || m & 3", '"n" - ~"m" & 1 || "m" & 3'),
        # a function that PostgreSQL gets as an operator
        ("duckdb", "postgres", "xor(n, a || m & 3)", '"n" # ("a" || ("m" & 3))'),
        # SQLite: || is a part of the operand of a shift
        ("sqlite", "duckdb", "n << 1 || m << 1", '"n" << (1 || "m") << 1'),
        ("sqlite", "postgres", "1 || n + 1 << m || a", '((1 || "n") + 1) << ("m" || "a")'),
        ("sqlite", "postgres", "n >> 1 || m & 1", '("n" >> (1 || "m")) & 1'),
        ("sqlite", "postgres", "a || n & 1 << a || n", '(("a" || "n") & 1) << ("a" || "n")'),
    ],
)
def test_the_text_holds_the_parentheses(stored: str, written: str, source: str, text: str) -> None:
    probe = _probe(stored, "SELECT {} AS row_count FROM item", source)
    assert render(probe, written) == f'SELECT {text} AS "row_count" FROM "item"'


def test_duckdb_counts_a_shift_before_another_bitwise_operator(duckdb_run: Run) -> None:
    probe = _probe("duckdb", WHERE, "s.a || s.n << 0 | 1 = t.c")
    assert _counted(duckdb_run, "duckdb", probe) == 1


def test_a_shift_before_the_text_join_of_a_sqlite_probe_is_refused_on_duckdb(
    duckdb_run: Run,
) -> None:
    """SQLite reads ``(n << (1 || m)) << 1``; DuckDB counted ``(n << 1) || (m << 1)``."""
    probe = _probe("sqlite", WHERE, "s.n << 1 || s.m << 1 = '410'")
    assert str(_counted(duckdb_run, "duckdb", probe)).startswith(FAILED)


@pytest.mark.parametrize("stored", ["duckdb", "postgres"])
def test_the_fingerprint_does_not_change(stored: str) -> None:
    """D-033: a record of such a probe stays a record of it."""
    probe = _probe(stored, WHERE, CASES["P1 and"][1])
    assert fingerprint(probe) == (
        "sha256:dd7b086e0c4261c9d9d0889f83a5b7a4cab42701bfcaa7f4dfbb6561339346a9"
    )
