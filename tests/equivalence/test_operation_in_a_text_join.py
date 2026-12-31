"""An operation joined to a text keeps its reading on SQLite.

The neutral dialect reads ``a || b + 1`` as ``a || (b + 1)``, and an argument of ``CONCAT`` is one
operand. SQLite binds ``||`` tighter than the arithmetic and bitwise operators of two operands, so
``compare.render`` has to write parentheses there.
"""

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import duckdb
import pytest
import sqlglot

from factmodel.equivalence import compare
from tests.equivalence.test_harness import _model, _outcomes, _run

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
    # such a call in an operation: its argument stays one operand of the operation too
    "greatest of one, times": (_select("item.s || GREATEST(item.i + 1) * 2"), "abc6"),
    "least of one, subtracted": (_select("item.s || 9 - LEAST(item.i + 1)"), "abc6"),
    "greatest of one, divisor": (_select("item.s || 6 / GREATEST(item.i + 1)"), "abc2.0"),
    "least of one, times, on the left": (_select("3 * LEAST(item.i + 1) || item.s"), "9abc"),
    "greatest of one, times and plus": (
        _select("CONCAT(GREATEST(item.i + 1) * 2 + 1, item.s)"),
        "7abc",
    ),
    "greatest of one, twice, times": (_select("item.s || GREATEST(LEAST(item.i + 1)) * 2"), "abc6"),
    "minus before greatest of one": (_select("item.s || -GREATEST(item.i + 1)"), "abc-3"),
    "greatest of one, a wrong match": (
        f"SELECT COUNT(*) FROM {ROWS} WHERE item.s || GREATEST(item.i + 1) * 2 = 'abc4'",
        0,
    ),
    "minus before a remainder": (_select("item.s || -MOD(item.j, 3)"), "abc-2"),
    "complement of a remainder": (_select("item.s || ~MOD(item.j, 3)"), "abc-3"),
    "greatest of a minus before a remainder": (
        _select("item.s || 3 * GREATEST(-MOD(item.j, 3))"),
        "abc-6",
    ),
    "two signs before a remainder": (_select("item.s || - -MOD(item.j, 3)"), "abc2"),
    "greatest of one, in a subquery": (
        _select("item.s || (SELECT GREATEST(item.i + 1) * 2) + 1"),
        "abc7",
    ),
    "in a cte beside the join": (
        f"WITH c AS (SELECT item.s, GREATEST(item.i + 1) * 2 AS n FROM {ROWS}) "
        "SELECT COUNT(*) FROM c WHERE c.s || c.n + 1 = 'abc5'",
        0,
    ),
    "in a join condition": (
        f"SELECT COUNT(*) FROM {ROWS} JOIN (SELECT 1 AS o) AS z ON GREATEST(item.i + 1) * 2 = 4 "
        "WHERE item.s || item.i + 1 = 'abc3'",
        0,
    ),
    "beside the join, in the select item": (
        _select("LENGTH(item.s || item.i + 1) * GREATEST(item.i + 1) * 2"),
        24,
    ),
    "beside the join, in the condition": (
        f"SELECT COUNT(*) FROM {ROWS} "
        "WHERE item.s || item.i + 1 = 'abc3' AND GREATEST(item.i + 1) * 2 = 6",
        1,
    ),
    "concat of one operation": (_select("CONCAT(item.i + 1)"), 3),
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
    "greatest of one, a column": (_select("item.s || GREATEST(item.i)"), "abc2"),
    "function without an argument": (_select("LENGTH(item.s || CURRENT_DATE)"), 13),
    "minus before concat of one": (_select("-CONCAT(item.i)"), -2),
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


# DuckDB refuses most of these forms or reads them in another way, so only SQLite runs them
SQLITE_ONLY: dict[str, tuple[str, Any]] = {
    "concat of one, remainder": (_select("CONCAT(item.s, CONCAT(item.i + 1) % 2)"), "abc1"),
    "a second argument": (_select("item.s || TIME_STR_TO_TIME(item.i + 1, 'UTC') * 2"), "abc6"),
    "respect nulls": (_select("item.s || GREATEST(item.i + 1 RESPECT NULLS) * 2"), "abc6"),
    "greatest of one over in": (
        _select("item.s || LENGTH(GREATEST(item.i IN (2, 3)) + 10)"),
        "abc2",
    ),
    "greatest of one over between": (
        _select("item.s || GREATEST(item.i BETWEEN 1 AND 3) + 1"),
        "abc2",
    ),
    "times a minus before a remainder": (_select("item.s || 3 * -MOD(item.j, 3)"), "abc-6"),
    "minus before concat": (_select("-CONCAT(item.i, item.t)"), -27),
    "minus before concat of an operation": (_select("-CONCAT(item.i - 2, item.t)"), -7),
    "complement of concat in a join": (_select("item.s || ~CONCAT(item.i + 1, item.t)"), "abc-38"),
    "or in greatest of one": (_select("GREATEST(item.i = 9 OR item.j = 5) + 10"), 11),
    "ignore nulls": (_select("item.s || GREATEST(item.i + 1 IGNORE NULLS) * 2"), "abc6"),
    "not in greatest of one": (_select("item.s || GREATEST(NOT item.i) + 10"), "abc10"),
    "minus before a join in greatest": (_select("-GREATEST(CONCAT(item.i, item.t))"), -27),
    "a comparison in greatest of one": (_select("item.s || GREATEST(item.i = 2) + 10"), "abc11"),
}


@pytest.mark.parametrize("name", SQLITE_ONLY)
def test_a_form_of_sqlite_alone_is_read_as_the_layer_has_it(name: str) -> None:
    sql, value = SQLITE_ONLY[name]
    got = _value(sql)
    assert (type(got), got) == (type(value), value)


@pytest.mark.parametrize(
    ("outer", "inner", "text"),
    [
        (sqlglot.exp.Mul, sqlglot.exp.Add, "(a + b) * c"),
        (sqlglot.exp.Add, sqlglot.exp.BitwiseAnd, "(a & b) + c"),
        (sqlglot.exp.Add, sqlglot.exp.Mul, "a * b + c"),
        (sqlglot.exp.BitwiseAnd, sqlglot.exp.Add, "a + b & c"),
    ],
)
def test_an_operand_has_parentheses_only_where_its_operator_is_looser(
    outer: type[sqlglot.exp.Binary], inner: type[sqlglot.exp.Binary], text: str
) -> None:
    a, b, c = (sqlglot.exp.column(name) for name in "abc")
    tree = outer(this=inner(this=a, expression=b), expression=c)
    assert compare.render(tree, "sqlite").replace('"', "") == text


def test_only_the_text_for_sqlite_changes_and_not_the_tree() -> None:
    tree = compare.bind("SELECT CONCAT(s, i + 1) AS x, s || i * 2 AS y", {})
    before = tree.copy()
    assert compare.render(tree, "sqlite") == (
        'SELECT "s" || ("i" + 1) AS "x", "s" || ("i" * 2) AS "y"'
    )
    for dialect in ("duckdb", "postgres"):
        assert compare.render(tree, dialect) == tree.sql(dialect=dialect, identify=True)
    assert tree == before


AREA = "SELECT areas.area_code FROM areas WHERE "
TITLE = "LENGTH(areas.area_title)"  # 3 for area A1
WRONG_CONSUMERS = {
    # A1 joined to (3 - 1) * 2 is A14; read as 3 - 1 * 2 it was A11
    "one expression": f"{AREA} areas.area_code || GREATEST({TITLE} - 1) * 2 = 'A11'",
    "a subquery": f"{AREA} areas.area_code || (SELECT GREATEST({TITLE} - 1) * 2) + 1 = 'A12'",
    "two conditions": (
        f"{AREA} areas.area_code || {TITLE} + 1 = 'A14' AND GREATEST({TITLE} - 1) * 2 = 1"
    ),
    "a minus before a remainder": f"{AREA} areas.area_code || 3 * -MOD({TITLE}, 2) = 'A1-1'",
    "a minus before concat": f"{AREA} areas.area_code || -CONCAT({TITLE} - 3, '7') = 'A107'",
    "a cte": (
        f"WITH c AS (SELECT areas.area_code, areas.area_code || {TITLE} + 1 AS a, {TITLE} AS n "
        "FROM areas) SELECT c.area_code FROM c WHERE c.a = 'A14' AND GREATEST(c.n - 1) * 2 = 1"
    ),
}


def _outcome(tmp_path: Path, query: str) -> str:
    """The outcome of one item whose reference is the row of area A1."""
    root, url = _model(tmp_path)
    corpus = root / "semantic" / "employment" / "corpus"
    for path in corpus.iterdir():
        path.unlink()
    item = {
        "id": "area",
        "request": {"kind": "area"},
        "reference": f"{AREA} areas.area_code = 'A1'",
        "mode": "same_rows",
    }
    (corpus / "area.yaml").write_text(json.dumps(item), encoding="utf-8")
    (root / "consumers" / "right" / "compile.py").write_text(
        f"def compile(request, layer):\n    return {query!r}\n", encoding="utf-8"
    )
    return _outcomes(_run(root, url))["area"]


@pytest.mark.parametrize("name", WRONG_CONSUMERS)
def test_a_consumer_with_a_wrong_filter_does_not_pass(tmp_path: Path, name: str) -> None:
    assert _outcome(tmp_path, WRONG_CONSUMERS[name]) == "fail"


def test_a_consumer_with_the_right_filter_passes(tmp_path: Path) -> None:
    query = f"{AREA} areas.area_code || GREATEST({TITLE} - 1) * 2 = 'A14'"
    assert _outcome(tmp_path, query) == "pass"


def test_a_union_is_ordered_by_the_item_it_selects() -> None:
    """SQLite looks for the item that is the same expression, so both need the same grouping."""
    sql = (
        f"SELECT 1 + GREATEST(item.i + 1) AS a, item.s || item.t AS b FROM {ROWS} "
        "UNION ALL SELECT 9, 'z' ORDER BY 1 + GREATEST(item.i + 1), item.s || item.t"
    )
    text = compare.render(compare.bind(sql, {}), "sqlite")
    assert sqlite3.connect(":memory:").execute(text).fetchall() == [(4, "abc7"), (9, "z")]


def test_a_long_condition_is_written_once() -> None:
    """AND and OR are functions for sqlglot; writing each to look at it would take minutes."""
    condition = " OR ".join(f"(t.i = {n} AND t.s || t.i + 1 = 'a{n}')" for n in range(600))
    start = time.monotonic()
    compare.render(compare.bind(f"SELECT t.i FROM t WHERE {condition}", {}), "sqlite")
    assert time.monotonic() - start < 10


def test_a_comment_in_the_tree_does_not_hide_a_lost_argument() -> None:
    tree = sqlglot.parse_one("SELECT GREATEST(i + 1) /* c */ * 2 AS x")
    text = compare.render(tree, "sqlite")
    assert sqlglot.parse_one(text, dialect="sqlite").find(sqlglot.exp.Paren) is not None
