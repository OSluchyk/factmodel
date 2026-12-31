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
    "in with null": (_select("2 = 5 IN (0, NULL)"), None),
    "function written as its argument <": (_select("GREATEST(item.i < 0) < item.j IN (5)"), 1),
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
# The rest of an expression that compares a range part is read as the layer has it too. Only SQLite
# is asked: DuckDB gets no parentheses beside NOT and in CONCAT, and writes a truth value as "true".
# Seven had this value before too, by luck: with parentheses around the range part alone they have
# another, or fail.
AROUND: dict[str, tuple[str, Any]] = {
    "not glob > not like": (_select("5 NOT GLOB '7' > 0 NOT LIKE 1"), 0),
    "not in > like": (_select("item.j NOT IN (0, 5) > item.s LIKE '1'"), 0),
    "not in in a chain": (_select("item.j NOT IN (5) < item.i = item.j IN (5)"), 1),
    "= comparison in concat": (_select("item.flag = CONCAT(item.i = item.j IN (0, 1))"), 0),
    "sum with greatest": (_select("1 + GREATEST(item.i = item.j IN (0, 1))"), 1),
    "label with greatest": (_select("'match=' || GREATEST(item.flag = item.j IN (5))"), "match=1"),
    "label with not in concat": (
        _select("'match=' || CONCAT(NOT item.flag = item.j IN (5))"),
        "match=0",
    ),
    "concat of three": (_select("CONCAT('a', item.flag = item.j IN (5), 'b')"), "a1b"),
    "not in < function": (_select("item.j NOT IN (0) < ABS(item.i = item.j IN (0, 1))"), 0),
    "not in = and": (_select("item.j NOT IN (0) = item.i AND item.flag = item.j IN (5)"), 0),
    "or in concat": (_select("'x' || CONCAT(item.i = 9 OR item.flag = item.j IN (5))"), "x1"),
    "parentheses in concat": (
        _select("'x' || CONCAT((item.flag = item.j IN (5)) AND item.flag)"),
        "x1",
    ),
    "two in concat": (_select("CONCAT('a', item.flag = item.j IN (5), item.i = 2)"), "a11"),
    "comparison in greatest <=": (_select("GREATEST(item.i = 2) <= item.j IN (5)"), 1),
    "product with concat": (
        _select("CONCAT(item.i IS NOT NULL) * item.j = item.s NOT LIKE item.t"),
        0,
    ),
    "pattern with an escape": (
        _select("item.s LIKE GREATEST(item.i = item.t LIKE '7') ESCAPE '#'"),
        0,
    ),
}
# no range part is an operand of a comparison here, so the text for SQLite stays, right or not
UNTOUCHED = {
    "range part in a label": "'match=' || CONCAT('abc' LIKE 'a%')",
    "range part in greatest": "'match=' || GREATEST('abc' LIKE 'a%')",
    "and in a sum": "1 + CONCAT(TRUE AND FALSE)",
    "and in a comparison": "FALSE = CONCAT(TRUE AND FALSE)",
    "range part in a compared function": "item.flag = GREATEST(item.j IN (5))",
    "range part in an aggregate": "SUM(item.j IN (5))",
    "not in on the left": "item.j NOT IN (0, 1) < FALSE",
    "not glob on the left": "item.t NOT GLOB '7' >= item.flag",
    "not in on the right": "item.flag = item.j NOT IN (0, 1)",
    "regexp": "item.flag = REGEXP_LIKE(item.s, 'a')",
    "is null": "item.i = item.j IS NULL",
    "chain": "item.i = item.j < item.k",
    "range part beside a comparison": "item.i = 2 AND item.j IN (5)",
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


@pytest.mark.parametrize("name", AROUND)
def test_the_whole_expression_is_read_as_in_the_layer(name: str) -> None:
    sql, value = AROUND[name]
    got = _run("sqlite", sql)
    assert (got, type(got)) == (value, type(value))


@pytest.mark.parametrize("name", CONTROLS)
def test_the_rest_keeps_its_value(name: str) -> None:
    sql, value = CONTROLS[name]
    got = _run("sqlite", sql)
    assert (got, type(got)) == (value, type(value))
    assert _run("duckdb", sql) == value


@pytest.mark.parametrize("name", [*RANGES, *AROUND, *CONTROLS])
def test_only_the_text_for_sqlite_changes_and_not_the_tree(name: str) -> None:
    sql, _ = (RANGES | AROUND | CONTROLS)[name]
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


def _changed(sql: str) -> str:
    """The query with the parentheses of this change alone, whatever else the text for SQLite
    needs."""
    tree = compare.bind(sql, {})
    compare._parenthesise_compared_ranges(tree)
    return tree.sql()


@pytest.mark.parametrize("name", UNTOUCHED)
def test_an_expression_with_no_compared_range_part_stays(name: str) -> None:
    sql = _select(UNTOUCHED[name])
    assert _changed(sql) == compare.bind(sql, {}).sql()


COMPARED, NEW = "flag = j IN (5)", "flag = (j IN (5))"
LABEL = "'x' || CONCAT(i = 2)"  # it would get parentheses in the expression of COMPARED


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT {COMPARED}, {LABEL} FROM item",
        f"SELECT {COMPARED} AS v, {LABEL} AS w FROM item WHERE {LABEL} = 'x1'",
        f"SELECT {LABEL} FROM item JOIN other ON {COMPARED} WHERE {LABEL} = 'x1'",
        f"SELECT {LABEL} FROM item GROUP BY {COMPARED}, {LABEL} HAVING {LABEL} = 'x1'",
        f"SELECT {LABEL} FROM item ORDER BY {COMPARED}, {LABEL}",
        f"SELECT {COMPARED} AND 'x1' = (SELECT {LABEL}) FROM item",
        f"SELECT {LABEL} = (SELECT {COMPARED}) FROM item",
        f"SELECT CASE WHEN {COMPARED} THEN i = 2 ELSE i = 3 END FROM item",
    ],
)
def test_only_the_expression_of_the_comparison_changes(sql: str) -> None:
    assert _changed(sql) == compare.bind(sql.replace(COMPARED, NEW), {}).sql()


def test_a_filter_and_a_window_belong_to_their_expression() -> None:
    label = "'x' || CONCAT((i = 2))"
    for outer in ("COUNT(*) FILTER(WHERE {} = 'x1')", "ROW_NUMBER() OVER (ORDER BY {})"):
        sql = f"SELECT {outer} = 1 AND {COMPARED} FROM item"
        assert (
            _changed(sql.format(LABEL))
            == compare.bind(sql.format(label).replace(COMPARED, NEW), {}).sql()
        )


def test_a_statement_that_is_no_select() -> None:
    assert _changed("VALUES (1 = 1 IN (1))") == "VALUES (1 = (1 IN (1)))"


@pytest.mark.parametrize("end", ["", " IN (1)"])
def test_a_long_chain_of_comparisons_runs(end: str) -> None:
    sql = "SELECT 1" + " = 1" * 200 + end + " AS v"
    assert _run("sqlite", sql) == 1
