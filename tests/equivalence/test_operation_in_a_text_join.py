"""An operation joined to a text keeps its reading on SQLite.

The neutral dialect reads ``a || b + 1`` as ``a || (b + 1)``, and an argument of ``CONCAT`` is one
operand. SQLite binds ``||`` tighter than the arithmetic and bitwise operators of two operands, so
``compare.render`` has to write parentheses there.
"""

import json
import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import pytest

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
    "beside the join, in the select item": (
        _select("LENGTH(item.s || item.i + 1) * GREATEST(item.i + 1) * 2"),
        24,
    ),
    "beside the join, in the condition": (
        f"SELECT COUNT(*) FROM {ROWS} "
        "WHERE item.s || item.i + 1 = 'abc3' AND GREATEST(item.i + 1) * 2 = 6",
        1,
    ),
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


# DuckDB refuses these forms or reads them in another way
SQLITE_ONLY: dict[str, tuple[str, Any]] = {
    "concat of one, remainder": (_select("CONCAT(item.s, CONCAT(item.i + 1) % 2)"), "abc1"),
    "a second argument": (_select("item.s || TIME_STR_TO_TIME(item.i + 1, 'UTC') * 2"), "abc6"),
    "respect nulls": (_select("item.s || GREATEST(item.i + 1 RESPECT NULLS) * 2"), "abc6"),
    "a comparison in greatest of one": (_select("item.s || GREATEST(item.i = 2) + 10"), "abc11"),
    "minus before a join": (_select("-CONCAT(item.i + 1, item.t)"), -37),
}


@pytest.mark.parametrize("name", SQLITE_ONLY)
def test_a_form_of_sqlite_alone_is_read_as_the_layer_has_it(name: str) -> None:
    sql, value = SQLITE_ONLY[name]
    got = _value(sql)
    assert (type(got), got) == (type(value), value)


def test_only_the_text_for_sqlite_changes_and_not_the_tree() -> None:
    tree = compare.bind("SELECT CONCAT(s, i + 1) AS x, s || i * 2 AS y", {})
    before = tree.copy()
    assert compare.render(tree, "sqlite") == (
        'SELECT "s" || ("i" + 1) AS "x", "s" || ("i" * 2) AS "y"'
    )
    for dialect in ("duckdb", "postgres"):
        assert compare.render(tree, dialect) == tree.sql(dialect=dialect, identify=True)
    assert tree == before


@pytest.mark.parametrize(("code", "outcome"), [("A11", "fail"), ("A14", "pass")])
def test_a_consumer_with_a_wrong_filter_does_not_pass(
    tmp_path: Path, code: str, outcome: str
) -> None:
    """The title of area A1 has 3 letters, so the filter joins A1 to (3 - 1) * 2. Read as
    3 - 1 * 2 it is A11, and the consumer returned the row of the reference by mistake."""
    root, url = _model(tmp_path)
    corpus = root / "semantic" / "employment" / "corpus"
    for path in corpus.iterdir():
        path.unlink()
    item = {
        "id": "area",
        "request": {"kind": "area"},
        "reference": "SELECT areas.area_code FROM areas WHERE areas.area_code = 'A1'",
        "mode": "same_rows",
    }
    (corpus / "area.yaml").write_text(json.dumps(item), encoding="utf-8")
    query = (
        "SELECT areas.area_code FROM areas WHERE "
        f"areas.area_code || GREATEST(LENGTH(areas.area_title) - 1) * 2 = '{code}'"
    )
    (root / "consumers" / "right" / "compile.py").write_text(
        f"def compile(request, layer):\n    return {query!r}\n", encoding="utf-8"
    )
    assert _outcomes(_run(root, url)) == {"area": outcome}
