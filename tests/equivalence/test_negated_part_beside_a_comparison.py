"""A negated part, such as ``x NOT IN (1)``, is one operand of the comparison beside it.

In the neutral dialect ``x NOT IN (1) < y`` is ``(x NOT IN (1)) < y``. sqlglot writes the NOT in
front, and each engine reads ``NOT x IN (1) < y`` as ``NOT (x IN (1) < y)``, so ``compare.render``
writes the parentheses. The values are of one row, worked out by hand.
"""

import os
import re
import sqlite3
from collections.abc import Iterator
from typing import Any

import duckdb
import pytest
from sqlglot import exp

from factmodel.equivalence import compare

PG_DSN = os.environ.get("FACT_PG_DSN")
ROW = (
    "(SELECT 'abc' AS s, '7' AS t, 2 AS i, 5 AS j, 1 AS k, TRUE AS flag, FALSE AS off, "
    "CAST(NULL AS INTEGER) AS n) AS item"
)
NOT_IN = "item.j NOT IN (0, 1)"
REFUSED = "refused"


def _select(expression: str) -> str:
    return f"SELECT {expression} AS v FROM {ROW}"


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
    "two in a chain": (
        _select(f"item.flag = {NOT_IN} = {NOT_IN} < item.off"),
        0,
        False,
        False,
    ),
    "inside a negated part": (
        _select(f"item.flag NOT IN ({NOT_IN} < item.off) < item.off"),
        0,
        False,
        False,
    ),
    "in a text join": (_select(f"CONCAT('x', {NOT_IN} = item.flag)"), "x1", "xtrue", "xtrue"),
    "beside another not": (_select(f"item.off = NOT {NOT_IN} < item.off"), 0, False, False),
    "in a text join beside <=>": (
        _select(f"CONCAT('a', {NOT_IN} = item.flag <=> item.off, 'b')"),
        "a0b",
        "afalseb",
        "afalseb",
    ),
    "beside another list comprehension": (
        _select(f"LEN([x = 1 FOR x IN [1, 5]]) = 2 AND {NOT_IN} < item.off"),
        REFUSED,
        False,
        REFUSED,
    ),
    "in a condition in nvl2": (
        _select(f"NVL2(({NOT_IN} = item.flag) NOT IN (TRUE), 1, 2)"),
        1,
        1,
        1,
    ),
    # the neutral dialect compares the quantifier with the negated part, which no engine can do
    "after a quantifier": (
        _select(f"item.j = ANY(SELECT 5) < {NOT_IN} < item.off"),
        REFUSED,
        REFUSED,
        REFUSED,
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
    # with parentheses around the negated part alone, an engine gives these another value
    "beside like": (_select(f"{NOT_IN} = item.s LIKE 'a%'"), 1, True, True),
    "beside a function written with operators": (
        _select(f"{NOT_IN} < XOR(item.flag, item.off)"),
        REFUSED,
        False,
        False,
    ),
    "in a function written as its argument": (
        _select("item.i = GREATEST(item.j NOT IN (5) = item.off)"),
        0,
        False,
        REFUSED,
    ),
    "before a comparison behind a not": (
        _select(f"{NOT_IN} <= NOT item.off < item.s LIKE 'a%'"),
        0,
        False,
        False,
    ),
    "in a struct": (
        _select(f"STRUCT_PACK(a := {NOT_IN} = item.flag)"),
        REFUSED,
        {"a": True},
        REFUSED,
    ),
    "as a pattern": (_select(f"REGEXP_LIKE('1', {NOT_IN} = item.flag)"), 1, REFUSED, REFUSED),
    "in a list comprehension": (
        _select("[x NOT IN (1) = item.flag FOR x IN [1, 5]]"),
        REFUSED,
        [False, True],
        REFUSED,
    ),
    "in a list comprehension beside and": (
        _select("[x NOT IN (1) = item.flag AND item.flag FOR x IN [1, 5]]"),
        REFUSED,
        [False, True],
        REFUSED,
    ),
    "between two in a list comprehension": (
        _select("[item.flag = x NOT IN (1) = item.off FOR x IN [1, 5]]"),
        REFUSED,
        [True, False],
        REFUSED,
    ),
    "beside and a quantifier": (
        _select(f"{NOT_IN} = item.flag AND item.i = ANY(SELECT 2) >= item.off"),
        REFUSED,
        True,
        True,
    ),
    "like with an escape": (
        _select(f"({NOT_IN} = item.flag) IS NULL OR item.s LIKE 'a%' ESCAPE '!'"),
        1,
        True,
        True,
    ),
    "in a named argument": (
        _select(f"MAKE_INTERVAL(days => CAST({NOT_IN} = item.flag AS INTEGER)) = INTERVAL '1 day'"),
        REFUSED,
        REFUSED,
        True,
    ),
    "behind a not in nvl2": (_select(f"NVL2(NOT {NOT_IN} < item.off, 1, 2)"), 1, 1, 1),
    "between two beside a text join": (
        _select(f"item.off = {NOT_IN} = CONCAT('a', item.j = 5)"),
        0,
        REFUSED,
        REFUSED,
    ),
    "beside a text join": (_select(f"{NOT_IN} < CONCAT('a', item.j = 5)"), 1, REFUSED, REFUSED),
    "beside a text join of a range part": (
        _select(f"item.off = {NOT_IN} = CONCAT('a', item.j IN (5))"),
        0,
        REFUSED,
        REFUSED,
    ),
    "beside a text join before is null": (
        _select(f"(item.off = {NOT_IN} = CONCAT('a', item.s IS NULL)) IS NULL"),
        0,
        REFUSED,
        REFUSED,
    ),
    "beside nvl2 of a null check": (
        _select("item.i NOT IN (3) = NVL2(item.t IS NOT NULL, 1, 2)"),
        1,
        True,
        REFUSED,
    ),
    "beside xor of an or": (
        _select(f"{NOT_IN} > XOR(item.flag OR item.off, {NOT_IN})"),
        REFUSED,
        True,
        True,
    ),
    "beside a text join in parentheses": (
        _select(f"{NOT_IN} = (CONCAT('a', item.flag = item.off) = 'a0')"),
        0,
        REFUSED,
        REFUSED,
    ),
    "across a null-safe comparison": (
        _select("CONCAT('a', item.s IS NULL) <=> item.s NOT GLOB 'a*' < item.off"),
        0,
        REFUSED,
        REFUSED,
    ),
    "beside nvl2 of another not": (
        _select(f"{NOT_IN} = (NVL2(NOT item.off, 1, 2) = 1)"),
        0,
        False,
        False,
    ),
    "beside a list comprehension": (
        _select(f"{NOT_IN} = (LEN([x = 1 FOR x IN [1, 5]]) = 2)"),
        REFUSED,
        True,
        REFUSED,
    ),
    "beside a not in a list comprehension": (
        _select(f"{NOT_IN} = (LEN([NOT x = 1 FOR x IN [1, 5]]) = 2)"),
        REFUSED,
        True,
        REFUSED,
    ),
    "beside nvl2 of a negated part": (
        _select("item.i NOT IN (3) = NVL2(item.i NOT IN (3), 1, 2)"),
        1,
        True,
        REFUSED,
    ),
    "null": (_select("item.n NOT IN (0, 1) < item.off"), None, None, None),
}
ALL = NEGATED | CONTROLS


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
def test_a_chain_without_a_negated_part_keeps_its_text(engine: str) -> None:
    tree = compare.bind(_select("item.i = item.j = item.off"), {})
    assert compare.render(tree, engine) == tree.sql(dialect=engine, identify=True)


@pytest.mark.parametrize("engine", ["sqlite", "duckdb", "postgres"])
@pytest.mark.parametrize(
    "expression",
    [
        "CONCAT('ok=', item.flag = NOT item.off)",
        "CONCAT('a', TRUE = NOT EXISTS (SELECT 1))",
        "CONCAT('a', item.flag = NOT (item.flag AND item.off))",
        "CONCAT('a', item.flag = NOT item.s LIKE 'a%')",
        "CONCAT('a', item.j IS NOT NULL = item.flag)",
        "item.j = ANY(SELECT 5) < item.j NOT IN (0, 1)",
        "CONCAT('a', item.flag = item.j NOT IN (0, 1), 'b')",
        "CONCAT('a', item.flag = NOT REGEXP_LIKE(item.t, '8'))",
        "'7' NOT LIKE '8' < NOT REGEXP_LIKE(item.t, '7')",
        "'7' NOT LIKE '8' < NOT EXISTS (SELECT 1)",
        "item.flag = NOT item.off = item.off",
        "(DATE '2020-01-01', DATE '2020-01-05') NOT OVERLAPS (DATE '2021-01-01', "
        "DATE '2021-01-05') < item.off",
        "NOT item.j IN (0, 1) < item.off",
        "item.s LIKE 'a%' = item.flag AND item.j NOT IN (0, 1)",
    ],
)
def test_a_not_with_no_comparison_after_it_keeps_its_text(expression: str, engine: str) -> None:
    tree = compare.bind(_select(expression), {})
    assert compare.render(tree, engine) == tree.sql(dialect=engine, identify=True)


def test_a_long_chain_after_a_negated_part_runs_on_sqlite() -> None:
    tree = compare.bind(_select(NOT_IN + " = item.flag" * 200), {})
    text = compare.render(tree, "sqlite")
    assert len(list(tree.find_all(exp.EQ))) == 200
    assert sqlite3.connect(":memory:").execute(text).fetchall() == [(1,)]
