"""On SQLite a ``REGEXP_LIKE`` and each of its arguments stay one operand.

sqlglot writes the call as ``x REGEXP p``, and SQLite binds ``||``, arithmetic and ``<`` tighter and
reads ``=`` from the left. A bare connection of the Python driver has no ``REGEXP``, so the tests
register one; ``fact equivalence run`` registers its own (tests/adapters/test_sqlite_regexp.py).
"""

import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from factmodel.equivalence import compare, harness

ROW = (
    "(SELECT 'abc' AS s, 'b' AS a, 'c$' AS b, '1' AS o, '0' AS z, 2 AS i, TRUE AS flag, "
    "CAST(NULL AS TEXT) AS n) AS item"
)
CALL = "REGEXP_LIKE(item.s, item.a)"
# the expression, the same one with the parentheses written, the value worked out by hand
CASES: dict[str, tuple[str, str, Any]] = {
    "F1 after a join": (f"'x' || {CALL}", f"'x' || ({CALL})", "x1"),
    "F2 before a join": (f"{CALL} || 'x'", f"({CALL}) || 'x'", "1x"),
    "F4 in concat": (f"CONCAT('x', {CALL})", f"CONCAT('x', ({CALL}))", "x1"),
    "in the middle of concat": (
        "CONCAT('q', item.s RLIKE item.a, 'z')",
        "CONCAT('q', (item.s RLIKE item.a), 'z')",
        "q1z",
    ),
    "no match in the middle of concat": (
        "CONCAT('q', item.s RLIKE 'z', 'z')",
        "CONCAT('q', (item.s RLIKE 'z'), 'z')",
        "q0z",
    ),
    "F8 before a plus": (f"{CALL} + 1", f"({CALL}) + 1", 2),
    "F11 negative": (f"-{CALL}", f"-({CALL})", -1),
    "F12 bitwise": (f"{CALL} & 1", f"({CALL}) & 1", 1),
    "F14 right of an equality": (f"item.flag = {CALL}", f"item.flag = ({CALL})", 1),
    "F17 left of less than": (
        "REGEXP_LIKE(item.s, 'z') < item.flag",
        "(REGEXP_LIKE(item.s, 'z')) < item.flag",
        1,
    ),
    "F21 bounds of between": (
        f"item.flag BETWEEN REGEXP_LIKE(item.s, 'z') AND {CALL}",
        f"item.flag BETWEEN (REGEXP_LIKE(item.s, 'z')) AND ({CALL})",
        1,
    ),
    "F22 pattern of like": (f"item.o LIKE {CALL}", f"item.o LIKE ({CALL})", 1),
    "F23 a comparison as the pattern": (
        "REGEXP_LIKE(item.o, item.i = 2)",
        "REGEXP_LIKE(item.o, (item.i = 2))",
        1,
    ),
    "F27 a call as the pattern": (
        f"REGEXP_LIKE(item.o, {CALL})",
        f"REGEXP_LIKE(item.o, ({CALL}))",
        1,
    ),
    "F30 a condition as the text": (
        "REGEXP_LIKE(item.flag OR item.i = 3, '^0$')",
        "REGEXP_LIKE((item.flag OR item.i = 3), '^0$')",
        0,
    ),
    "rlike": ("item.flag = item.s RLIKE item.a", "item.flag = (item.s RLIKE item.a)", 1),
    "not rlike before less than": (
        "item.s NOT RLIKE item.a < FALSE",
        "(item.s NOT RLIKE item.a) < FALSE",
        0,
    ),
    "not rlike beside a number": (
        "item.s NOT RLIKE item.a = 2",
        "(item.s NOT RLIKE item.a) = 2",
        0,
    ),
    "a function written as its argument": (f"GREATEST({CALL}) || 'x'", f"({CALL}) || 'x'", "1x"),
    "such a function as the pattern": (
        "REGEXP_LIKE(item.o, GREATEST(item.i = 2))",
        "REGEXP_LIKE(item.o, (item.i = 2))",
        1,
    ),
}
# these were right before, and stay so
CONTROLS: dict[str, tuple[str, Any]] = {
    "C2 not before the call": ("NOT REGEXP_LIKE('Abc', 'a')", 1),
    "C4 a join as the pattern": ("REGEXP_LIKE(item.s, item.a || item.b)", 1),
    "C6 a join as the text": ("REGEXP_LIKE(item.s || 'x', 'cx$')", 1),
    "a chain": ("item.s RLIKE item.a RLIKE '^1$'", 1),
    "C10 parentheses written": (f"'x' || ({CALL})", "x1"),
    "C12 left of an equality": (f"{CALL} = item.flag", 1),
    "C14 is null": (f"{CALL} IS NULL", 0),
    "C15 beside and": (f"{CALL} AND REGEXP_LIKE(item.s, item.b)", 1),
    "C18 in a cast": (f"CAST({CALL} AS TEXT) || 'x'", "1x"),
    "C21 a null pattern": ("REGEXP_LIKE(item.s, item.n)", None),
    "C23 like beside a join": ("'x' || (item.s LIKE 'a%')", "x1"),
}


def _regexp(pattern: Any, value: Any) -> int | None:
    if pattern is None or value is None:
        return None
    return int(re.search(str(pattern), str(value)) is not None)


@pytest.fixture
def sqlite() -> Iterator[sqlite3.Connection]:
    con = sqlite3.connect(":memory:")
    con.create_function("regexp", 2, _regexp, deterministic=True)
    yield con
    con.close()


def _value(con: sqlite3.Connection, query: str) -> Any:
    return con.execute(compare.render(compare.bind(query, {}), "sqlite")).fetchall()[0][0]


def _same(got: Any, want: Any) -> bool:
    return type(got) is type(want) and got == want


@pytest.mark.parametrize("name", CASES)
def test_the_call_and_its_arguments_are_one_operand(name: str, sqlite: sqlite3.Connection) -> None:
    expression, written, value = CASES[name]
    assert _same(_value(sqlite, f"SELECT {written} AS v FROM {ROW}"), value)
    assert _same(_value(sqlite, f"SELECT {expression} AS v FROM {ROW}"), value)


@pytest.mark.parametrize("name", CONTROLS)
def test_the_rest_keeps_its_value(name: str, sqlite: sqlite3.Connection) -> None:
    expression, value = CONTROLS[name]
    assert _same(_value(sqlite, f"SELECT {expression} AS v FROM {ROW}"), value)


@pytest.mark.parametrize(
    ("query", "value"),
    [
        pytest.param(
            f"SELECT COUNT(*) AS v FROM {ROW} WHERE item.flag = {CALL}", 1, id="F35 where"
        ),
        pytest.param(
            f"WITH c AS (SELECT 'x' || {CALL} AS v FROM {ROW}) SELECT c.v FROM c",
            "x1",
            id="F36 cte",
        ),
        pytest.param(
            f"SELECT COUNT(*) FILTER (WHERE item.flag = {CALL}) AS v FROM {ROW}", 1, id="F33 filter"
        ),
    ],
)
def test_in_a_whole_query(query: str, value: Any, sqlite: sqlite3.Connection) -> None:
    assert _same(_value(sqlite, query), value)


def test_the_counts_of_a_consumer_beside_a_reference(sqlite: sqlite3.Connection) -> None:
    sqlite.execute("CREATE TEMP TABLE t (s TEXT, a TEXT, flag BOOLEAN)")
    sqlite.execute(
        "INSERT INTO t VALUES ('abc', 'b', TRUE), ('xbc', 'b', TRUE), "
        "('ac', 'b', FALSE), ('ad', 'b', TRUE)"
    )
    mine = compare.bind("SELECT t.s FROM t WHERE t.flag = REGEXP_LIKE(t.s, t.a)", {})
    theirs = compare.bind("SELECT t.s FROM t WHERE REGEXP_LIKE(t.s, 'b')", {})
    text = compare.render(compare.count_query(mine, theirs), "sqlite")
    assert sqlite.execute(text).fetchall() == [(3, 2, 1, 0)]


def test_the_connection_of_an_equivalence_run_has_the_value(tmp_path: Path) -> None:
    query = compare.bind(f"SELECT 'x' || {CALL} AS v, item.flag = {CALL} AS w FROM {ROW}", {})
    url = f"sqlite:///{tmp_path / 'empty.db'}"
    assert harness._fetch(url, compare.render(query, "sqlite")) == [("x1", 1)]


@pytest.mark.parametrize(
    ("arguments", "rows"),
    [
        pytest.param("NULL, 1 = 1", [(None,)], id="no text and a condition"),
        pytest.param("CAST('abc' AS BLOB), CAST('b' AS BLOB)", [("x1",)], id="two blobs"),
        pytest.param("'1', 1 = 1", [("x1",)], id="a condition as the pattern"),
        pytest.param("2, '2'", [("x1",)], id="a number as the text"),
        pytest.param("1.5, '1'", None, id="a real beside a text"),
    ],
)
def test_what_the_function_of_a_local_connection_takes(
    arguments: str, rows: list[tuple[Any, ...]] | None
) -> None:
    """A whole number, also the result of a condition, is read as a text. None is a query error:
    a real beside a text causes one."""
    query = compare.bind(f"SELECT 'x' || REGEXP_LIKE({arguments}) AS v", {})
    assert harness._fetch("sqlite://", compare.render(query, "sqlite")) == rows


def test_an_escape_stays_with_its_call(sqlite: sqlite3.Connection) -> None:
    sqlite.create_function("regexp", 3, lambda pattern, value, _: _regexp(pattern, value))
    query = f"SELECT item.flag = item.s RLIKE item.a ESCAPE '!' AS v FROM {ROW}"
    assert _same(_value(sqlite, query), 1)
    query = f"SELECT item.s NOT RLIKE item.a ESCAPE '!' < FALSE AS v FROM {ROW}"
    assert _same(_value(sqlite, query), 0)


def test_a_long_chain_is_still_written() -> None:
    chain = "SELECT s" + " RLIKE a" * 900 + " AS v FROM t"
    assert compare.render(compare.bind(chain, {}), "sqlite").count("REGEXP") == 900


def test_only_sqlite_changes_and_the_tree_stays() -> None:
    tree = compare.bind("SELECT 'x' || REGEXP_LIKE(s, a || b) AS v FROM t", {})
    before = tree.copy()
    assert compare.render(tree, "sqlite") == (
        'SELECT \'x\' || ("s" REGEXP ("a" || "b")) AS "v" FROM "t"'
    )
    for dialect in ("duckdb", "postgres"):
        assert compare.render(tree, dialect) == tree.sql(dialect=dialect, identify=True)
    assert tree == before
