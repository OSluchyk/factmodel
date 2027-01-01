"""A negated part, such as ``x NOT IN (1)``, is one operand of the comparison beside it.

In the neutral dialect ``x NOT IN (1) < y`` is ``(x NOT IN (1)) < y``. sqlglot writes the NOT in
front, and each engine reads ``NOT x IN (1) < y`` as ``NOT (x IN (1) < y)``, so ``compare.render``
writes the parentheses, in a closed list of expressions. The values of the first two sets are of one
row, worked out by hand.
"""

import os
import re
import sqlite3
from collections.abc import Iterator
from typing import Any

import duckdb
import pytest

from factmodel.equivalence import compare

PG_DSN = os.environ.get("FACT_PG_DSN")
ROW = (
    "(SELECT 'abc' AS s, '7' AS t, 2 AS i, 5 AS j, 1 AS k, TRUE AS flag, FALSE AS off, "
    "CAST(NULL AS INTEGER) AS n) AS item"
)
TWO = "(SELECT 5 AS j, FALSE AS off, 1 AS k UNION ALL SELECT 0 AS j, TRUE AS off, 2 AS k) AS item"
NOT_IN = "item.j NOT IN (0, 1)"
REFUSED = "refused"


def _select(expression: str) -> str:
    return f"SELECT {expression} AS v FROM {ROW}"


def _again(rest: str) -> str:
    """A query whose item is in the list, and ``rest``, which says the item a second time."""
    return f"{_select(f'{NOT_IN} < item.off')} {rest}"


# the query, and its value on SQLite, DuckDB and PostgreSQL; on at least one of them it was another
NEGATED: dict[str, tuple[str, Any, Any, Any]] = {
    "F1 not in <": (_select(f"{NOT_IN} < item.off"), 0, False, False),
    "F2 not in <=": (_select(f"{NOT_IN} <= item.flag"), 1, True, True),
    "F3 not in >": (_select(f"{NOT_IN} > item.flag"), 0, False, False),
    "F4 not in >=": (_select(f"{NOT_IN} >= item.off"), 1, True, True),
    "F5 not in =": (_select(f"{NOT_IN} = item.j"), 0, False, REFUSED),
    "F6 not in <>": (_select(f"{NOT_IN} <> item.j"), 1, True, REFUSED),
    "F7 not in a subquery": (_select("item.j NOT IN (SELECT 0) < item.off"), 0, False, False),
    "F8 not between": (_select("item.j NOT BETWEEN 0 AND 1 < item.off"), 0, False, False),
    "F9 not between >=": (_select("item.j NOT BETWEEN 0 AND 1 >= item.off"), 1, True, True),
    "F10 not glob": (_select("item.t NOT GLOB '8' < item.off"), 0, False, REFUSED),
    "F11 not similar to": (
        _select("item.t NOT SIMILAR TO '8' < item.off"),
        REFUSED,
        False,
        False,
    ),
    "F12 not rlike": (_select("item.t NOT RLIKE '8' < item.off"), 0, False, False),
    "F13 on both sides": (_select(f"{NOT_IN} < item.j NOT IN (5)"), 0, False, False),
    "F14 under not": (_select(f"NOT {NOT_IN} < item.off"), 1, True, True),
    "F15 beside or": (_select(f"{NOT_IN} < item.off OR item.k = 2"), 0, False, False),
    "F16 in a case": (
        _select(f"CASE WHEN {NOT_IN} < item.off THEN 'y' ELSE 'n' END"),
        "n",
        "n",
        "n",
    ),
    "F17 in a function": (_select(f"COALESCE({NOT_IN} < item.off, TRUE)"), 0, False, False),
    "F18 in an aggregate": (
        _select(f"SUM(CASE WHEN {NOT_IN} < item.off THEN 1 ELSE 0 END)"),
        0,
        0,
        0,
    ),
    "F19 in a condition": (f"SELECT COUNT(*) FROM {ROW} WHERE {NOT_IN} < item.off", 0, 0, 0),
    "F20 in a cte": (
        f"WITH c AS ({_select(f'{NOT_IN} < item.off')}) SELECT c.v FROM c",
        0,
        False,
        False,
    ),
    "F21 in a subquery": (
        f"SELECT q.v FROM ({_select('item.j NOT BETWEEN 0 AND 1 < item.off')}) AS q",
        0,
        False,
        False,
    ),
    "F22 comparison in parentheses": (
        _select(f"item.flag = ({NOT_IN} < item.off)"),
        0,
        False,
        False,
    ),
    "F23 between = and <": (_select(f"item.flag = {NOT_IN} < item.off"), 0, False, False),
    "F24 between <= and =": (_select(f"item.off <= {NOT_IN} = item.off"), 0, False, False),
    "F25 between <> and >=": (
        _select("item.flag <> item.j NOT BETWEEN 0 AND 1 >= item.off"),
        0,
        False,
        False,
    ),
    "F26 before two comparisons": (
        _select(f"{NOT_IN} >= item.flag < item.off"),
        0,
        False,
        False,
    ),
    "with constants and null": (
        "SELECT 5 NOT IN (0, 1, 7) < FALSE AS v, COALESCE(5 NOT IN (1) < NULL, NULL)",
        0,
        False,
        False,
    ),
    "in an outer label": (
        f"SELECT CONCAT('result=', q.v) FROM ({_select(f'{NOT_IN} < item.off')}) AS q",
        "result=0",
        "result=false",
        "result=false",
    ),
    "in a where and beside the part alone": (
        f"SELECT {NOT_IN} AS v, item.flag = ({NOT_IN}) FROM {ROW} "
        f"WHERE item.off = ({NOT_IN} < item.off) GROUP BY item.j, item.flag",
        1,
        True,
        True,
    ),
    "beside another column": (
        f"SELECT {NOT_IN} < item.off AS v, CONCAT('a', item.i NOT IN (0) = item.flag) "
        f"FROM {ROW} ORDER BY item.i IN (2) = item.flag",
        0,
        REFUSED,
        False,
    ),
    "in a group by with parentheses": (_again(f"GROUP BY ({NOT_IN}) < item.off"), 0, False, False),
    "in the name in an order": (_again("GROUP BY v ORDER BY v"), 0, False, False),
    "beside another group": (
        _again("GROUP BY item.j, item.off"),
        0,
        False,
        False,
    ),
}
# these were right before, and stay so
CONTROLS: dict[str, tuple[str, Any, Any, Any]] = {
    "C1 negated part in parentheses": (_select(f"({NOT_IN}) < item.off"), 0, False, False),
    "C2 not in front": (_select("NOT item.j IN (0, 1) < item.off"), 1, True, True),
    "C3 not before parentheses": (_select("NOT (item.j IN (0, 1) < item.off)"), 1, True, True),
    "C4 on the right": (_select(f"item.flag = {NOT_IN}"), 1, True, True),
    "C6 beside a truth value": (_select(f"{NOT_IN} = item.flag"), 1, True, True),
    "C7 not like": (_select("item.t NOT LIKE '8' >= item.flag"), 1, True, True),
    "C8 is null": (_select(f"{NOT_IN} IS NULL"), 0, False, False),
    "C9 is not null": (_select("item.j IS NOT NULL < item.off"), 0, False, False),
    "C16 between two =": (_select(f"item.flag = {NOT_IN} = item.off"), 0, False, False),
    "C17 between two >": (_select(f"item.flag > {NOT_IN} > item.off"), 0, False, False),
    "C10 beside and": (_select(f"{NOT_IN} AND item.off"), 0, False, False),
    "C12 not exists": (_select("NOT EXISTS (SELECT 1) < item.flag"), 1, True, True),
    "C13 in": (_select(f"{NOT_IN} IN (TRUE)"), 1, True, True),
    "C14 is not true": (_select("item.flag IS NOT TRUE < item.flag"), 1, True, True),
    "C15 not before =": (_select("NOT item.flag = item.off"), 1, True, True),
    "null": (_select("item.n NOT IN (0, 1) < item.off"), None, None, None),
}
# These are not in the list, or the query also has the part at a place that is not in it. They keep
# the value of before, which is not always right.
UNLISTED: dict[str, tuple[str, Any, Any, Any]] = {
    "label of a not": (_select("CONCAT('ok=', item.flag = NOT item.off)"), 0, REFUSED, REFUSED),
    "label of not exists": (
        _select("CONCAT('a', TRUE = NOT EXISTS (SELECT 1))"),
        0,
        REFUSED,
        REFUSED,
    ),
    "label of not and": (_select("CONCAT('a', TRUE = NOT (TRUE AND FALSE))"), 0, REFUSED, REFUSED),
    "not exists on the right": (_select("TRUE = NOT EXISTS (SELECT 1)"), 0, False, False),
    "not like before not exists": (
        _select("'7' NOT LIKE '8' < NOT EXISTS (SELECT 1)"),
        1,
        False,
        False,
    ),
    "in xor": (
        _select(f"item.off = XOR(item.flag, {NOT_IN} >= item.flag OR {NOT_IN}) < item.flag"),
        REFUSED,
        True,
        False,
    ),
    "before a like in parentheses": (
        _select(f"item.flag >= {NOT_IN} = (item.flag <> item.off > item.flag LIKE 'a%')"),
        1,
        REFUSED,
        REFUSED,
    ),
    "before a label of a like": (
        _select(f"{NOT_IN} = CONCAT(item.flag <> item.off LIKE 'a%') > item.off"),
        1,
        REFUSED,
        REFUSED,
    ),
    "before a quantifier in parentheses": (
        _select(f"{NOT_IN} <= (item.flag = ANY(SELECT TRUE) < item.flag) <= item.flag"),
        REFUSED,
        REFUSED,
        REFUSED,
    ),
    "in a label beside nvl2": (
        _select(f"CONCAT('z', {NOT_IN} = item.flag, NVL2({NOT_IN}, 1, 2))"),
        "z1",
        REFUSED,
        REFUSED,
    ),
    "in a label beside not like": (
        _select(f"CONCAT('z', {NOT_IN} = item.flag, item.s NOT LIKE 'b')"),
        "z0",
        REFUSED,
        "ztrue",
    ),
    "after a null-safe comparison": (
        _select("CONCAT('a', item.s IS NULL) <=> item.s NOT GLOB 'a*' < item.off"),
        0,
        False,
        REFUSED,
    ),
    "after a quantifier": (_select("5 = ANY(SELECT 5) < 5 NOT IN (1)"), REFUSED, False, False),
    "170 in a chain": (_select(" = ".join(["5 NOT IN (1)"] * 170)), 1, True, True),
    "in a group by": (_again("GROUP BY item.j NOT IN (0, 1) < item.off"), 1, True, True),
    "in a group by with a quote": (_again('GROUP BY item."j" NOT IN (0, 1) < off'), 1, True, True),
    "in a group by with the not first": (
        _again("GROUP BY NOT (item.j IN (0, 1) < item.off)"),
        1,
        True,
        True,
    ),
    "in a group by with no not": (_again("GROUP BY item.j IN (0, 1) < item.off"), 1, True, True),
    "in the order of a group": (_again(f"GROUP BY 1 ORDER BY {NOT_IN} < item.off"), 1, True, True),
    "in the having of a group": (_again(f"GROUP BY v HAVING {NOT_IN} < item.off"), 1, True, True),
    "in another item of a group": (
        f"SELECT {NOT_IN} < item.off AS v, {NOT_IN} < item.off AND TRUE FROM {ROW} GROUP BY 1",
        1,
        True,
        True,
    ),
    "in the window of a group": (
        f"SELECT {NOT_IN} < item.off AS v, ROW_NUMBER() OVER (ORDER BY {NOT_IN} < item.off) "
        f"FROM {ROW} GROUP BY 1",
        1,
        True,
        True,
    ),
    "in the order of a distinct": (
        f"SELECT DISTINCT {NOT_IN} < item.off FROM {ROW} ORDER BY {NOT_IN} < item.off",
        1,
        True,
        True,
    ),
    "in the order of a union": (
        f"{_again('UNION ALL SELECT TRUE')} ORDER BY {NOT_IN} < item.off",
        1,
        True,
        REFUSED,
    ),
    "in the order before a limit": (
        f"SELECT {NOT_IN} < item.off AS v FROM {TWO} ORDER BY {NOT_IN} < item.off DESC, item.k "
        "LIMIT 1",
        1,
        True,
        True,
    ),
    "in the window of a first row": (
        f"SELECT q.v FROM (SELECT {NOT_IN} < item.off AS v, ROW_NUMBER() OVER "
        f"(ORDER BY {NOT_IN} < item.off DESC, item.k) AS n FROM {TWO}) AS q WHERE q.n = 1",
        1,
        True,
        True,
    ),
    "in the order of a query around it": (
        f"SELECT q.v FROM (SELECT {NOT_IN} < item.off AS v, item.* FROM {TWO}) AS q "
        "ORDER BY q.j NOT IN (0, 1) < q.off DESC, q.k LIMIT 1",
        1,
        True,
        True,
    ),
    "in a distinct on": (
        f"SELECT DISTINCT ON ({NOT_IN} < item.off) {NOT_IN} < item.off AS v FROM {ROW} GROUP BY 1",
        1,
        True,
        True,
    ),
    "in a group by in other words": (
        f"SELECT item.j NOT BETWEEN 0 AND 1 < item.off AS v FROM {ROW} "
        "GROUP BY NOT ((item.j >= 0 AND item.j <= 1) < item.off)",
        1,
        REFUSED,
        True,
    ),
    "in a where beside a group by": (
        f"SELECT COUNT(*) FROM {ROW} WHERE {NOT_IN} < item.off GROUP BY {NOT_IN} < item.off",
        1,
        1,
        1,
    ),
}
ALL = NEGATED | CONTROLS | UNLISTED


def _regexp(pattern: str, value: str) -> int:
    return int(re.search(str(pattern), value) is not None)


def _value(connection: Any, engine: str, query: str, refusal: type[Exception]) -> Any:
    text = compare.render(compare.bind(query, {}), engine)
    try:
        return connection.execute(text).fetchall()[0][0]
    except refusal:
        return REFUSED


def _same(got: Any, want: Any) -> bool:
    return type(got) is type(want) and got == want


@pytest.fixture(scope="module")
def postgres() -> Iterator[Any]:
    import psycopg

    with psycopg.connect(PG_DSN, autocommit=True) as connection:
        yield connection


@pytest.mark.parametrize("name", ALL)
def test_the_value_on_sqlite(name: str) -> None:
    query, value, _, _ = ALL[name]
    connection = sqlite3.connect(":memory:")
    connection.create_function("regexp", 2, _regexp)
    assert _same(_value(connection, "sqlite", query, sqlite3.Error), value)


@pytest.mark.parametrize("name", ALL)
def test_the_value_on_duckdb(name: str) -> None:
    query, _, value, _ = ALL[name]
    with duckdb.connect() as connection:
        assert _same(_value(connection, "duckdb", query, duckdb.Error), value)


@pytest.mark.skipif(PG_DSN is None, reason="needs FACT_PG_DSN")
@pytest.mark.parametrize("name", ALL)
def test_the_value_on_postgres(name: str, postgres: Any) -> None:
    import psycopg

    query, _, _, value = ALL[name]
    assert _same(_value(postgres, "postgres", query, psycopg.Error), value)


@pytest.mark.parametrize("engine", ["sqlite", "duckdb", "postgres"])
@pytest.mark.parametrize("name", ALL)
def test_the_tree_stays(name: str, engine: str) -> None:
    tree = compare.bind(ALL[name][0], {})
    before = tree.copy()
    compare.render(tree, engine)
    assert tree == before


@pytest.mark.parametrize("engine", ["sqlite", "duckdb", "postgres"])
@pytest.mark.parametrize(
    "expression",
    [
        "item.i = item.j = item.off",
        "item.j NOT BETWEEN 0 AND 1 = item.off",
        "item.j NOT IN (SELECT 0) = item.off",
        "item.j NOT IN (-1, 0) < item.off",
        "item.j + 1 NOT IN (0, 1) < item.off",
        "item.j NOT IN (0, 1) < LOWER(item.s)",
        "item.t NOT SIMILAR TO '8' ESCAPE '!' < item.off",
        "item.j NOT IN (0, 1) < item.off < item.flag",
        "item.j NOT IN (0, 1) < item.off AND item.flag",
        "(item.j NOT IN (0, 1) < item.off)",
        "item.j NOT IN (0, 1) < item.off IS NULL",
        "CAST(item.j NOT IN (0, 1) < item.off AS INTEGER)",
        "COALESCE(item.j NOT IN (0, 1) < item.off, TRUE, FALSE)",
        "NOT NOT item.j NOT IN (0, 1) < item.off",
        "[x NOT IN (0, 1) < item.off FOR x IN [1, 5]]",
    ],
)
def test_another_expression_keeps_its_text(
    expression: str, engine: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = compare.bind(f"{_select(expression)} WHERE {expression}", {})
    text = compare.render(tree, engine)
    monkeypatch.setattr(compare, "_NEGATED_OPERANDS", (), raising=False)
    assert compare.render(tree, engine) == text


@pytest.mark.parametrize("clause", ["HAVING", "ORDER BY", "GROUP BY"])
def test_another_clause_keeps_its_text(clause: str) -> None:
    tree = compare.bind(f"SELECT COUNT(*) FROM {ROW} {clause} {NOT_IN} < item.off", {})
    assert compare.render(tree, "duckdb") == tree.sql(dialect="duckdb", identify=True)
