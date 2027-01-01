"""A comparison beside IN, BETWEEN, LIKE, GLOB or ILIKE, in the forms of RANGES, is read on SQLite
as the layer has it.

In the neutral dialect ``a = b IN (1)`` is ``a = (b IN (1))``. SQLite gives ``=`` and ``IN`` one
rank, read from the left, and binds ``<`` tighter, so ``compare.render`` writes the parentheses.
The expressions of KEPT stay as they are.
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
    "on both sides, like first": (_select("item.t LIKE '7' >= item.i IN (2)"), 1),
    "sum of a case in parentheses": (
        _select("SUM((CASE WHEN item.flag = item.j IN (5) THEN 1 ELSE 0 END))"),
        1,
    ),
    "beside another comparison in group by": (
        f"{_select('item.flag = item.j IN (5)')} GROUP BY item.flag, item.j, item.i = 5 IN (2)",
        1,
    ),
    "group by has the parentheses": (
        f"{_select('item.flag = item.j IN (5)')} GROUP BY item.flag = (item.j IN (5))",
        1,
    ),
    "both sides, group by has the parentheses": (
        f"{_select('item.i IN (2) = item.j IN (5)')} GROUP BY item.i IN (2) = (item.j IN (5))",
        1,
    ),
    "a query inside has it in another form": (
        f"{_select('item.flag = item.j IN (5)')}"
        " WHERE EXISTS (SELECT 1 WHERE item.flag = item.j IN (5) OR TRUE)",
        1,
    ),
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
    "null in a list": (_select("2 = 5 IN (0, NULL)"), None),
    "negative number": (_select("item.i = item.j IN (-1, 0)"), 0),
    "comparison first beside and": (_select("item.k = 1 AND item.flag = item.j IN (5)"), 1),
    "in parentheses": (_select("NOT (item.flag = item.j IN (5))"), 0),
    "in a condition beside and": (
        f"SELECT COUNT(*) FROM {ROW} WHERE item.flag = item.j IN (5) AND item.k = 1",
        1,
    ),
    "in a side of a union": (
        f"{_select('item.flag = item.j IN (5)')} UNION {_select('item.flag = item.j IN (5)')}",
        1,
    ),
    "in a query of an operand": (_select("(SELECT item.flag = item.j IN (5))"), 1),
}
# these were right before, and stay so
CONTROLS: dict[str, tuple[str, Any]] = {
    "range part in parentheses": (_select("item.i = (item.j IN (0, 1))"), 0),
    "comparison in parentheses": (_select("(item.i = item.j) IN (0, 1)"), 1),
    "is null": (_select("item.i = item.j IS NULL"), 0),
    "= not in": (_select("item.flag = item.j NOT IN (0, 1)"), 1),
    "= not between": (_select("item.flag = item.j NOT BETWEEN 0 AND 1"), 1),
    "in = in, right in parentheses": (_select("item.i IN (2) = (item.j IN (5))"), 1),
    "in =": (_select("item.j IN (5) = item.flag"), 1),
    "in >=": (_select("item.j IN (5) >= item.flag"), 1),
    "like =": (_select("item.t LIKE '7' = item.flag"), 1),
    "sum in": (_select("item.i + item.k IN (3)"), 1),
    "text join like": (_select("item.s || item.t LIKE 'abc7'"), 1),
    "text and number join like": (_select("item.s || item.i LIKE 'abc%'"), 1),
    "range part alone": (_select("item.j BETWEEN 0 AND 9"), 1),
    "range parts beside and": (
        f"SELECT COUNT(*) FROM {ROW} WHERE item.i = 2 AND item.t LIKE '7' AND item.j IN (5)",
        1,
    ),
}
# each keeps its text and value on SQLite, right or not: SQLite reads another part of it in its own
# way too, or it is not in the list of forms that change
KEPT: dict[str, tuple[str, Any]] = {
    "not in beside and": (
        _select("item.flag = item.j IN (5) AND item.j NOT IN (0) = item.i"),
        0,
    ),
    "concat beside and": (
        _select("item.flag = item.j IN (5) AND 1 + CONCAT(TRUE AND FALSE) = 1"),
        0,
    ),
    "product with greatest": (_select("GREATEST(item.i - 2) * 2 = item.j IN (0)"), 1),
    "label with concat": (_select("'match=' || CONCAT('abc' LIKE 'a%')"), 0),
    "label with greatest": (_select("'match=' || GREATEST('abc' LIKE 'a%')"), 0),
    "label with least": (_select("'match=' || LEAST('abc' LIKE 'a%')"), 0),
    "sum with concat": (_select("1 + CONCAT(TRUE AND FALSE)"), 0),
    "= and in concat": (_select("FALSE = CONCAT(TRUE AND FALSE)"), 0),
    "= greatest": (_select("item.flag = GREATEST(item.j IN (5))"), 0),
    "sum with a comparison": (_select("1 + GREATEST(item.i = item.j IN (0, 1))"), 1),
    "not in <": (_select("item.j NOT IN (0, 1) < FALSE"), 1),
    "not in < in": (_select("item.j NOT IN (0) < item.i IN (2)"), 1),
    "not ilike": (_select("item.flag = item.s NOT ILIKE 'ABC'"), 1),
    "not like escape": (_select("item.flag = item.t NOT LIKE '7' ESCAPE '#'"), 1),
    "chain": (_select("item.flag = item.k = item.j IN (5)"), 0),
    "nested": (_select("item.i = item.k IN (item.flag = item.j IN (0))"), 0),
    "sum as an operand": (_select("item.i = item.j + 0 IN (0, 1)"), 1),
    "two comparisons": (
        _select("item.flag = item.j IN (5) AND item.flag = item.i IN (2)"),
        0,
    ),
    "three beside and": (
        _select("item.flag = item.j IN (5) AND item.k = 1 AND item.i = 2"),
        0,
    ),
    "or": (_select("item.flag = item.j IN (5) OR item.k = 0"), 0),
    "case without else": (_select("CASE WHEN item.flag = item.j IN (5) THEN 1 END"), None),
    "case with two": (
        _select("CASE WHEN item.flag = item.j IN (5) THEN 1 WHEN item.k = 0 THEN 2 ELSE 3 END"),
        3,
    ),
    "coalesce in coalesce": (
        _select("COALESCE(COALESCE(item.flag = item.j IN (5), FALSE), FALSE)"),
        0,
    ),
    "sum in a list": (_select("item.i = item.j IN (0 + 0, 1)"), 1),
    "negative column in a list": (_select("item.i = item.j IN (0, -item.i)"), 1),
    "empty list": (_select("item.i = item.j IN ()"), 0),
    "sum beside like escape": (_select("item.flag = item.i + 0 LIKE '2' ESCAPE '#'"), 0),
    "between symmetric": (_select("item.i = item.j BETWEEN SYMMETRIC 1 AND 0"), 0),
    "sum as a bound": (_select("item.i = item.j BETWEEN 0 AND 0 + 1"), 1),
    "text join as a pattern": (_select("item.flag = item.t LIKE '7' || ''"), 0),
    "sum beside like": (_select("item.t LIKE '7' >= item.k + 0"), 0),
    "typed literal": (_select("item.flag = '2020-01-02' IN (DATE '2020-01-02')"), 0),
    "case with a value": (
        _select("CASE item.flag WHEN item.flag = item.j IN (5) THEN 1 ELSE 0 END"),
        0,
    ),
    "case with a sum": (
        _select("CASE WHEN item.flag = item.j IN (5) THEN item.i * 2 ELSE 0 END"),
        0,
    ),
    "case with a sum in else": (
        _select("CASE WHEN item.flag = item.j IN (5) THEN 1 ELSE item.i * 2 END"),
        4,
    ),
    "coalesce with three": (_select("COALESCE(item.flag = item.j IN (5), FALSE, TRUE)"), 0),
    "coalesce with a sum": (_select("COALESCE(item.flag = item.j IN (5), item.i * 2)"), 0),
    "beside and a truth value": (_select("item.flag = item.j IN (5) AND item.flag"), 0),
    "in group by too": (
        f"{_select('item.flag = item.j IN (5)')} GROUP BY item.flag = item.j IN (5)",
        0,
    ),
    "in order by with columns of another table": (
        f"SELECT item.flag = item.j IN (5) AS v FROM {ROW} CROSS JOIN (SELECT 1 AS flag, 2 AS j)"
        " AS q ORDER BY q.flag = q.j IN (5)",
        0,
    ),
    "in order by of a union": (
        f"{_select('item.flag = item.j IN (5)')} UNION {_select('item.flag = item.j IN (5)')}"
        " ORDER BY item.flag = item.j IN (5)",
        0,
    ),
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


@pytest.mark.parametrize("name", KEPT)
def test_another_expression_keeps_its_value_and_its_text(name: str) -> None:
    sql, value = KEPT[name]
    got = _run("sqlite", sql)
    assert (got, type(got)) == (value, type(value))
    tree = compare.bind(sql, {})
    assert compare.render(tree, "sqlite") == tree.sql(dialect="sqlite", identify=True)


def test_like_ignores_case_on_sqlite_and_not_on_duckdb() -> None:
    sql = _select("item.flag = item.s LIKE 'ABC'")
    assert _run("sqlite", sql) == _run("sqlite", _select("item.flag = (item.s LIKE 'ABC')")) == 1
    assert _run("duckdb", sql) is False


def test_null_in_a_list_gives_null_as_with_parentheses() -> None:
    assert _run("sqlite", _select("2 = 5 IN (0, NULL)")) is None
    assert _run("sqlite", _select("2 = (5 IN (0, NULL))")) is None


RIGHT = [
    "{} IN (0, 5, NULL)",
    "{} IN (SELECT 5)",
    "{} BETWEEN 0 AND 5",
    "{} LIKE '5'",
    "{} NOT LIKE '5'",
    "{} LIKE '5' ESCAPE '#'",
    "{} GLOB '5'",
    "{} ILIKE '5'",
]


@pytest.mark.parametrize("operator", ["=", "<>", "<", "<=", ">", ">="])
@pytest.mark.parametrize("part", RIGHT)
def test_every_operator_has_the_value_of_the_text_with_parentheses(
    operator: str, part: str
) -> None:
    """The part on the right, on the left, and on the right with IN on the left."""
    one, other = part.format("r.b"), "r.a IN (0, 2)"
    values = "SELECT 0 AS a, 0 AS b UNION ALL SELECT 1, 5 UNION ALL SELECT 2, 7"
    rows = f"({values} UNION ALL SELECT 5, NULL)"
    pairs = [
        (f"r.a {operator} {one}", f"r.a {operator} ({one})"),
        (f"{one} {operator} r.a", f"({one}) {operator} r.a"),
        (f"{other} {operator} {one}", f"({other}) {operator} ({one})"),
    ]
    connection = sqlite3.connect(":memory:")
    for plain, grouped in pairs:
        texts = [
            compare.render(compare.bind(f"SELECT {e} AS v FROM {rows} AS r", {}), "sqlite")
            for e in (plain, grouped)
        ]
        got, want = (connection.execute(text).fetchall() for text in texts)
        assert got == want, plain


@pytest.mark.parametrize("name", CONTROLS)
def test_the_rest_keeps_its_value_and_its_text(name: str) -> None:
    sql, value = CONTROLS[name]
    got = _run("sqlite", sql)
    assert (got, type(got)) == (value, type(value))
    assert _run("duckdb", sql) == value
    tree = compare.bind(sql, {})
    assert compare.render(tree, "sqlite") == tree.sql(dialect="sqlite", identify=True)


@pytest.mark.parametrize("name", [*RANGES, *KEPT, *CONTROLS])
def test_only_the_text_for_sqlite_changes_and_not_the_tree(name: str) -> None:
    sql, _ = (RANGES | KEPT | CONTROLS)[name]
    tree = compare.bind(sql, {})
    before = tree.copy()
    compare.render(tree, "sqlite")
    assert tree == before
    for dialect in ("duckdb", "postgres"):
        assert compare.render(tree, dialect) == before.sql(dialect=dialect, identify=True)


def test_a_group_by_of_an_alias_groups_by_the_value_of_the_layer() -> None:
    rows = "(SELECT 1 AS a, 5 AS b UNION ALL SELECT 0, 5 UNION ALL SELECT 1, 4)"
    sql = f"SELECT r.a = r.b IN (5) AS v, COUNT(*) FROM {rows} AS r GROUP BY v"
    text = compare.render(compare.bind(sql, {}), "sqlite")
    assert sorted(sqlite3.connect(":memory:").execute(text)) == [(0, 2), (1, 1)]


A, B = "r.a = r.b IN (1)", "SELECT 2 AS a, 2 AS b UNION ALL SELECT 0, 5"
TWO = f"({B}) AS r"


@pytest.mark.parametrize(
    ("sql", "rows"),
    [
        (f"SELECT {A} AS v FROM {TWO} ORDER BY {A} LIMIT 1", [(0,)]),
        (f"SELECT {A} AS v FROM {TWO} ORDER BY b > 9, (A) = b IN (1) LIMIT 1", [(0,)]),
        (f"SELECT {A} AS v, COUNT(*) FROM {TWO} GROUP BY v HAVING {A}", [(1, 1)]),
        (f"SELECT {A} AS v, COUNT(*) FROM {TWO} WHERE {A} GROUP BY {A}", [(1, 1)]),
        (
            f"SELECT {A} AS v, ROW_NUMBER() OVER (ORDER BY {A}) AS n FROM {TWO} ORDER BY n",
            [(0, 1), (1, 2)],
        ),
        (f"SELECT COUNT(*) FILTER (WHERE {A}) FROM {TWO} WHERE {A}", [(1,)]),
        (f"SELECT COUNT(*) FROM (SELECT 1 AS o) AS o JOIN {TWO} ON {A} WHERE {A}", [(1,)]),
        (
            f"SELECT {A} AS v FROM {TWO} JOIN ({B}) AS q ON r.a = q.a AND r.b = q.b"
            " ORDER BY q.a = q.b IN (1) LIMIT 1",
            [(0,)],
        ),
        (
            f"SELECT COUNT(*) FROM {TWO} JOIN ({B}) AS q"
            f" ON r.a = q.a AND r.b = q.b AND q.a = q.b IN (1) WHERE {A}",
            [(1,)],
        ),
        (f"SELECT {A} AS v FROM {TWO} WHERE {A} OR FALSE", [(1,)]),
        (f"SELECT {A} OR FALSE AS v FROM {TWO} WHERE {A}", [(1,)]),
        (f"SELECT SUM(CASE WHEN {A} THEN r.b * 0 + 3 ELSE 0 END) FROM {TWO} WHERE {A}", [(3,)]),
    ],
)
def test_a_comparison_keeps_its_text_when_the_query_has_it_in_another_place(
    sql: str, rows: list[Any]
) -> None:
    """Each had this right result before, since SQLite read both places in one way."""
    tree = compare.bind(sql, {})
    text = compare.render(tree, "sqlite")
    assert text == tree.sql(dialect="sqlite", identify=True)
    assert sqlite3.connect(":memory:").execute(text).fetchall() == rows
    assert duckdb.connect().execute(compare.render(tree, "duckdb")).fetchall() == rows


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT {A} AS v, r.a FROM {TWO} WHERE {A}",
        f"SELECT q.v, q.a FROM (SELECT {A} AS v, r.a FROM {TWO}) AS q WHERE q.v OR FALSE",
    ],
)
def test_an_item_and_a_condition_with_one_comparison_change_together(sql: str) -> None:
    """Before, both gave the other row, where a and b are 2."""
    text = compare.render(compare.bind(sql, {}), "sqlite")
    assert sqlite3.connect(":memory:").execute(text).fetchall() == [(1, 0)]
