"""A comparison beside IN, BETWEEN, LIKE, GLOB or ILIKE has the reading of the layer on SQLite.

In the neutral dialect ``a = b IN (1)`` is ``a = (b IN (1))``. SQLite gives ``=`` and ``IN`` one
rank, read from the left, and binds ``<`` tighter, so ``compare.render`` writes the parentheses.
"""

import sqlite3
from typing import Any

import duckdb
import pytest

from factmodel.equivalence import compare

ROW = "(SELECT 'abc' AS s, '7' AS t, 2 AS i, 5 AS j, 1 AS k, TRUE AS flag) AS item"


def _select(expression: str) -> str:
    return f"SELECT {expression} AS v FROM {ROW}"


# what is selected and its value on SQLite, worked out by hand; each had another value there before
RANGES: dict[str, tuple[str, Any]] = {
    "= in": (_select("item.i = item.j IN (0, 1)"), 0),
    "<> in": (_select("item.i <> item.j IN (5)"), 1),
    "< in": (_select("item.i < item.j IN (1)"), 0),
    "<= in": (_select("item.i <= item.j IN (1)"), 0),
    "> in": (_select("item.k > item.j IN (1)"), 1),
    ">= in": (_select("item.k >= item.j IN (5)"), 1),
    "truth value = in": (_select("item.flag = item.j IN (5)"), 1),
    "truth value = in a subquery": (_select("item.flag = item.j IN (SELECT 5)"), 1),
    "= between": (_select("item.i = item.j BETWEEN 0 AND 1"), 0),
    "< between": (_select("item.i < item.j BETWEEN 0 AND 1"), 0),
    "= like": (_select("item.flag = item.t LIKE '7'"), 1),
    ">= like": (_select("item.flag >= item.t LIKE '7'"), 1),
    "= not like": (_select("item.flag = item.t NOT LIKE '7'"), 0),
    "= like escape": (_select("item.flag = item.t LIKE '7' ESCAPE '#'"), 1),
    "= glob": (_select("item.flag = item.t GLOB '7'"), 1),
    "= ilike": (_select("item.flag = item.s ILIKE 'ABC'"), 1),
    "like >=": (_select("item.t LIKE '7' >= item.flag"), 1),
    "like <": (_select("item.t LIKE '8' < item.flag"), 1),
    "not like >=": (_select("item.t NOT LIKE '7' >= item.flag"), 0),
    "like escape <": (_select("item.t LIKE '8' ESCAPE '#' < item.flag"), 1),
    "glob >=": (_select("item.t GLOB '7' >= item.flag"), 1),
    "ilike >=": (_select("item.s ILIKE 'ABC' >= item.flag"), 1),
    "between >=": (_select("item.j BETWEEN 0 AND 9 >= item.flag"), 1),
    "between <=": (_select("item.j BETWEEN 0 AND 1 <= item.flag"), 1),
    "between <": (_select("item.j BETWEEN 0 AND 9 < item.i"), 1),
    "on both sides": (_select("item.i IN (2) = item.j IN (5)"), 1),
    "under not": (_select("NOT item.flag = item.j IN (5)"), 0),
    "beside and": (_select("item.flag = item.j IN (5) AND item.k = 1"), 1),
    "in a case": (_select("CASE WHEN item.flag = item.j IN (5) THEN 'y' ELSE 'n' END"), "y"),
    "in a function": (_select("COALESCE(item.flag = item.j IN (5), FALSE)"), 1),
    "in an aggregate": (
        _select("SUM(CASE WHEN item.flag = item.t LIKE '7' THEN 1 ELSE 0 END)"),
        1,
    ),
    "in a condition": (f"SELECT COUNT(*) FROM {ROW} WHERE item.flag = item.j IN (5)", 1),
    "in a cte": (f"WITH c AS ({_select('item.flag = item.j IN (5)')}) SELECT c.v FROM c", 1),
    "in a subquery": (f"SELECT q.v FROM ({_select("item.t LIKE '7' >= item.flag")}) AS q", 1),
    # a comparison inside a range part inside a comparison
    "in a range part": (_select("item.k = item.k IN (item.flag = item.j IN (0))"), 0),
    # sqlglot writes the argument alone for SQLite
    "argument written alone": (_select("item.flag = GREATEST(item.j IN (5))"), 1),
    "argument written alone in a range part": (
        _select("item.k = GREATEST(NOT item.j IN (5)) IN (5)"),
        0,
    ),
}
# these were right before, and stay so
CONTROLS: dict[str, tuple[str, Any]] = {
    "range part in parentheses": (_select("item.i = (item.j IN (0, 1))"), 0),
    "comparison in parentheses": (_select("(item.i = item.j) IN (0, 1)"), 1),
    "is null": (_select("item.i = item.j IS NULL"), 0),
    "= not in": (_select("item.flag = item.j NOT IN (0, 1)"), 1),
    "= not between": (_select("item.flag = item.j NOT BETWEEN 0 AND 1"), 1),
    "in =": (_select("item.j IN (5) = item.flag"), 1),
    "in >=": (_select("item.j IN (5) >= item.flag"), 1),
    "like =": (_select("item.t LIKE '7' = item.flag"), 1),
    "sum in": (_select("item.i + item.k IN (3)"), 1),
    "text join like": (_select("item.s || item.t LIKE 'abc7'"), 1),
    "range part alone": (_select("item.j BETWEEN 0 AND 9"), 1),
    "range parts beside and": (
        f"SELECT COUNT(*) FROM {ROW} WHERE item.i = 2 AND item.t LIKE '7' AND item.j IN (5)",
        1,
    ),
}
# NOT IN, NOT BETWEEN and NOT GLOB on the left: the texts for PostgreSQL and DuckDB have no
# parentheses here, so only SQLite is asked. "not glob > not like" had this value before too, by
# luck: with parentheses on the right side only it has another.
NEGATED: dict[str, tuple[str, Any]] = {
    "not in <": (_select("item.j NOT IN (0, 1) < FALSE"), 0),
    "not between <": (_select("item.j NOT BETWEEN 0 AND 1 < FALSE"), 0),
    "not glob >=": (_select("item.t NOT GLOB '7' >= item.flag"), 0),
    "not glob > not like": (_select("5 NOT GLOB '7' > 0 NOT LIKE 1"), 0),
    "not in > like": (_select("item.j NOT IN (0, 5) > item.s LIKE '1'"), 0),
}


def _run(engine: str, sql: str) -> Any:
    text = compare.render(compare.bind(sql, {}), engine)
    connection: Any = duckdb.connect() if engine == "duckdb" else sqlite3.connect(":memory:")
    return connection.execute(text).fetchall()[0][0]


@pytest.mark.parametrize("name", RANGES)
def test_a_range_part_is_one_operand_of_a_comparison(name: str) -> None:
    sql, value = RANGES[name]
    got = _run("sqlite", sql)
    assert (got, type(got)) == (value, type(value))
    assert _run("duckdb", sql) == value


@pytest.mark.parametrize("name", NEGATED)
def test_a_negated_part_on_the_left_is_one_operand(name: str) -> None:
    sql, value = NEGATED[name]
    assert _run("sqlite", sql) == value


@pytest.mark.parametrize("name", CONTROLS)
def test_the_rest_keeps_its_value(name: str) -> None:
    sql, value = CONTROLS[name]
    got = _run("sqlite", sql)
    assert (got, type(got)) == (value, type(value))
    assert _run("duckdb", sql) == value


@pytest.mark.parametrize("name", [*RANGES, *NEGATED, *CONTROLS])
def test_only_the_text_for_sqlite_changes_and_not_the_tree(name: str) -> None:
    sql, _ = (RANGES | NEGATED | CONTROLS)[name]
    tree = compare.bind(sql, {})
    before = tree.copy()
    compare.render(tree, "sqlite")
    assert tree == before
    for dialect in ("duckdb", "postgres"):
        assert compare.render(tree, dialect) == before.sql(dialect=dialect, identify=True)


def test_a_long_chain_of_comparisons_keeps_its_text() -> None:
    sql = "SELECT 1" + " = 1" * 200 + " AS v"
    assert compare.render(compare.bind(sql, {}), "sqlite") == sql.replace("v", '"v"')
    assert _run("sqlite", sql) == 1
