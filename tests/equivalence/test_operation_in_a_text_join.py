"""An operation joined to a text keeps its reading on SQLite.

The neutral dialect reads ``a || b + 1`` as ``a || (b + 1)``, and an argument of ``CONCAT`` is one
operand. SQLite binds ``||`` tighter than the arithmetic and bitwise operators of two operands, so
``compare.render`` has to write parentheses there.
"""

import sqlite3
from typing import Any

import duckdb
import pytest

from factmodel.equivalence import compare

ROWS = "(SELECT 'abc' AS s, '7' AS t, 2 AS i, 5 AS j, 3 AS k) AS item"


def _select(expression: str) -> str:
    return f"SELECT {expression} AS v FROM {ROWS}"


# the query, the value on SQLite; the value is worked out by hand
JOINED: dict[str, tuple[str, Any]] = {
    "plus on the right": (_select("item.s || item.i + 1"), "abc3"),
    "minus on the right": (_select("item.s || item.i - 1"), "abc1"),
    "times on the right": (_select("item.s || item.i * 2"), "abc4"),
    "remainder on the right": (_select("item.s || item.i % 2"), "abc0"),
    "division on the right": (_select("item.s || item.i / 2"), "abc1.0"),
    "plus on the left": (_select("item.i + 1 || item.s"), "3abc"),
    "minus on the left": (_select("item.j - item.i || item.t"), "37"),
    "times on the left": (_select("item.j * item.i || item.t"), "107"),
    "in the middle of a chain": (_select("item.t || item.i + item.j || item.t"), "777"),
    "concat, last": (_select("CONCAT(item.s, item.i + 1)"), "abc3"),
    "concat, first": (_select("CONCAT(item.i + 1, item.s)"), "3abc"),
    "concat, middle": (_select("CONCAT(item.s, item.i - 2, 'x')"), "abc0x"),
    "concat, two": (_select("CONCAT(item.s, item.i + 1, item.j * 2)"), "abc310"),
    "and on the left": (_select("item.i & 3 || item.t"), "27"),
    "or on the left": (_select("item.i | 1 || item.t"), "37"),
    "shift left on the left": (_select("item.i << 1 || item.t"), "47"),
    "shift right on the left": (_select("item.i >> 1 || item.t"), "17"),
    "concat, bitwise": (_select("CONCAT(item.s, item.i & 3)"), "abc2"),
    "division by a cast": (_select("item.s || item.i / CAST(item.j AS BIGDECIMAL)"), "abc0.4"),
    "in a function": (_select("LENGTH(item.s || item.i + 1)"), 4),
    "in a case": (_select("CASE WHEN item.i = 2 THEN item.s || item.i + 1 END"), "abc3"),
    "in coalesce": (_select("COALESCE(item.s || item.i + 1, 'x')"), "abc3"),
    "in an aggregate": (_select("SUM(LENGTH(item.s || item.i + 1))"), 4),
    "in a condition": (f"SELECT COUNT(*) FROM {ROWS} WHERE item.s || item.i + 1 = 'abc3'", 1),
    "in a cte": (
        f"WITH c AS (SELECT item.s || item.i + 1 AS v FROM {ROWS}) SELECT c.v FROM c",
        "abc3",
    ),
    "in a subquery": (
        f"SELECT q.v FROM (SELECT CONCAT(item.s, item.i + 1) AS v FROM {ROWS}) AS q",
        "abc3",
    ),
    # sqlglot writes these functions of one argument for SQLite as the argument
    "concat of one in a join": (_select("item.s || CONCAT(item.i + 1)"), "abc3"),
    "concat of one in concat": (_select("CONCAT(CONCAT(item.i + 1), item.s)"), "3abc"),
    "concat of one, twice": (_select("item.s || CONCAT(CONCAT(item.i + 1))"), "abc3"),
    "greatest of one": (_select("item.s || GREATEST(item.i + 1)"), "abc3"),
    "greatest of one, a comment": (_select("item.s || GREATEST(item.i + 1) /* c */"), "abc3"),
    "least of one in concat": (_select("CONCAT(LEAST(item.i * 2), item.s)"), "4abc"),
    "a join in an operand": (_select("item.s || LENGTH(item.s || item.i + 1) * 2"), "abc8"),
}
# these were right before, and their text stays as it is
CONTROLS: dict[str, tuple[str, Any]] = {
    "parentheses": (_select("item.s || (item.i + 1)"), "abc3"),
    "cast": (_select("item.s || CAST(item.i + 1 AS TEXT)"), "abc3"),
    "column": (_select("item.s || item.i"), "abc2"),
    "chain": (_select("item.s || item.i || item.t"), "abc27"),
    "unary minus": (_select("item.s || -item.i"), "abc-2"),
    "function": (_select("item.s || ABS(item.i - 5)"), "abc3"),
    "case": (_select("item.s || CASE WHEN item.i > 1 THEN item.i + 1 END"), "abc3"),
    "comparison": (_select("item.s || item.i = 'abc2'"), 1),
    "like": (_select("item.s || item.i LIKE 'abc%'"), 1),
    "no join": (_select("item.i + item.j * item.k"), 17),
    "and after the join": (_select("item.s || item.i & 3"), 0),
    "shift after the join": (_select("item.s || item.i >> 1"), 0),
    "concat_ws": (_select("CONCAT_WS('-', item.s, item.i + 1)"), "abc-3"),
    "concat_ws in a join": (_select("item.s || CONCAT_WS('-', item.i + 1, item.t)"), "abc3-7"),
    "concat of one": (_select("CONCAT(item.s)"), "abc"),
    "concat of one operation": (_select("CONCAT(item.i + 1)"), 3),
    "function without an argument": (_select("LENGTH(item.s || CURRENT_DATE)"), 13),
    "greatest of two": (_select("item.s || GREATEST(item.i + 1, item.i)"), "abc3"),
}


def _value(sql: str) -> Any:
    text = compare.render(compare.bind(sql, {}), "sqlite")
    return sqlite3.connect(":memory:").execute(text).fetchall()[0][0]


@pytest.mark.parametrize("name", JOINED)
def test_an_operation_in_a_text_join_is_one_operand(name: str) -> None:
    sql, value = JOINED[name]
    got = _value(sql)
    assert (type(got), got) == (type(value), value)
    text = compare.render(compare.bind(sql, {}), "duckdb")
    assert duckdb.connect().execute(text).fetchall() == [(value,)]


@pytest.mark.parametrize("name", CONTROLS)
def test_the_rest_keeps_its_value_and_its_text(name: str) -> None:
    sql, value = CONTROLS[name]
    got = _value(sql)
    assert (type(got), got) == (type(value), value)
    tree = compare.bind(sql, {})
    assert compare.render(tree, "sqlite") == tree.sql(dialect="sqlite", identify=True)


def test_only_the_text_for_sqlite_changes_and_not_the_tree() -> None:
    tree = compare.bind("SELECT CONCAT(s, i + 1) AS x, s || i * 2 AS y", {})
    before = tree.copy()
    assert compare.render(tree, "sqlite") == (
        'SELECT "s" || ("i" + 1) AS "x", "s" || ("i" * 2) AS "y"'
    )
    for dialect in ("duckdb", "postgres"):
        assert compare.render(tree, dialect) == tree.sql(dialect=dialect, identify=True)
    assert tree == before
