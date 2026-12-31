"""A REGEXP_LIKE beside a text join keeps its reading on PostgreSQL.

In the neutral dialect each argument of ``REGEXP_LIKE`` is one operand, and so is the call. sqlglot
writes it for PostgreSQL as ``x ~ p``, and PostgreSQL reads ``~`` and ``||`` from the left with one
rank, so ``compare.render`` has to write parentheses there.
"""

import os
import re
from typing import Any

import duckdb
import psycopg
import pytest
import sqlglot

from factmodel.equivalence import compare

PG_DSN = os.environ.get("FACT_PG_DSN")
needs_postgres = pytest.mark.skipif(not PG_DSN, reason="needs FACT_PG_DSN")

ROWS = (
    "(SELECT 'abc' AS s, 'b' AS a, 'c$' AS b, CAST(NULL AS TEXT) AS n, 2 AS i"
    " UNION ALL SELECT 'xyz', 'b', 'c$', NULL, 3) AS item"
)


def _select(expression: str) -> str:
    return f"SELECT {expression} AS v FROM {ROWS} WHERE item.i = 2"


def _count(condition: str) -> str:
    return f"SELECT COUNT(*) AS v FROM {ROWS} WHERE {condition}"


# the query and its value, worked out by hand
JOINED: dict[str, tuple[str, Any]] = {
    "pattern": (_select("REGEXP_LIKE(item.s, item.a || item.b)"), True),
    "pattern, no match": (_select("REGEXP_LIKE(item.s, 'z' || item.b)"), False),
    "pattern, concat": (_select("REGEXP_LIKE(item.s, CONCAT(item.a, item.b))"), True),
    "pattern, concat of three": (_select("REGEXP_LIKE(item.s, CONCAT('a', item.a, 'c'))"), True),
    "pattern, chain": (_select("REGEXP_LIKE(item.s, item.a || item.b || '')"), True),
    "pattern, function first": (_select("REGEXP_LIKE(item.s, LOWER(item.a) || item.b)"), True),
    "pattern, concat of one join": (
        _select("REGEXP_LIKE(item.s, CONCAT(item.a || item.b))"),
        True,
    ),
    "pattern, concat of one, twice": (
        _select("REGEXP_LIKE(item.s, CONCAT(CONCAT(item.a || item.b)))"),
        True,
    ),
    "pattern, concat with a collation": (
        _select('REGEXP_LIKE(item.s, CONCAT(item.a, item.b) COLLATE "C")'),
        True,
    ),
    "pattern, concat with two collations": (
        _select('REGEXP_LIKE(item.s, CONCAT(CONCAT(item.a, item.b) COLLATE "C") COLLATE "C")'),
        True,
    ),
    "where, concat with a collation": (
        _count('item.s RLIKE CONCAT(item.a, item.b) COLLATE "C"'),
        1,
    ),
    "rlike": (_select("item.s RLIKE item.a || item.b"), True),
    "not rlike": (_select("item.s NOT RLIKE item.a || item.b"), False),
    "not": (_select("NOT REGEXP_LIKE(item.s, item.a || item.b)"), False),
    "and": (_select("REGEXP_LIKE(item.s, item.a || item.b) AND item.i = 2"), True),
    "equals true": (_select("REGEXP_LIKE(item.s, item.a || item.b) = TRUE"), True),
    "case": (_select("CASE WHEN REGEXP_LIKE(item.s, item.a || item.b) THEN 1 ELSE 0 END"), 1),
    "filter": (_select("COUNT(*) FILTER (WHERE REGEXP_LIKE(item.s, item.a || item.b))"), 1),
    "where": (_count("REGEXP_LIKE(item.s, item.a || item.b)"), 1),
    "where, concat": (_count("item.i = 2 AND REGEXP_LIKE(item.s, CONCAT(item.a, item.b))"), 1),
    "call on the right": (_select("'x' || REGEXP_LIKE(item.s, item.a)"), "xtrue"),
    "call in a chain": (_select("'x' || REGEXP_LIKE(item.s, item.a) || 'y'"), "xtruey"),
    "call in concat": (_select("CONCAT('x', REGEXP_LIKE(item.s, item.a))"), "xtrue"),
    "call first in a concat on the right": (
        _select("'x' || CONCAT(REGEXP_LIKE(item.s, item.a), 'y')"),
        "xtruey",
    ),
    "call in a concat of one": (_select("'x' || CONCAT(REGEXP_LIKE(item.s, item.a))"), "xtrue"),
    "call in the subject": (
        _select("REGEXP_LIKE('x' || REGEXP_LIKE(item.s, item.a), '^xt')"),
        True,
    ),
    "call in the pattern": (
        _select("REGEXP_LIKE(item.s, REGEXP_LIKE(item.s, item.a) || '|c')"),
        True,
    ),
    "both": (_select("'x' || REGEXP_LIKE(item.s, item.a || item.b)"), "xtrue"),
    "two calls in concat": (
        _select("CONCAT(REGEXP_LIKE(item.s, item.a), REGEXP_LIKE(item.s, 'z'))"),
        "truefalse",
    ),
    "a number and a call in concat": (
        _select("CONCAT(item.i, REGEXP_LIKE(item.s, item.a))"),
        "2true",
    ),
    "a call before a concat that starts with one": (
        _select("REGEXP_LIKE(item.s, item.a) || CONCAT(REGEXP_LIKE(item.s, 'z'), 'y')"),
        "truefalsey",
    ),
    "a number and a join that starts with a call": (
        _select("CONCAT(1, REGEXP_LIKE(item.s, item.a) || 'y')"),
        "1truey",
    ),
    "a number and a concat of a join that starts with a call": (
        _select("1 || CONCAT(REGEXP_LIKE(item.s, item.a) || 'y', 'z')"),
        "1trueyz",
    ),
    "a call and a concat of a join that starts with one": (
        _select("REGEXP_LIKE(item.s, item.a) || CONCAT(REGEXP_LIKE(item.s, 'z') || 'y')"),
        "truefalsey",
    ),
    "a call and a concat that starts with a number": (
        _select("REGEXP_LIKE(item.s, item.a) || CONCAT(1, 'y')"),
        "true1y",
    ),
    "two calls": (
        _select("REGEXP_LIKE(item.s, item.a) || REGEXP_LIKE(item.s, 'z')"),
        "truefalse",
    ),
    "a number and a call": (_select("1 || REGEXP_LIKE(item.s, item.a)"), "1true"),
    "a number and a join that starts with a call in parentheses": (
        _select("CONCAT(1, (REGEXP_LIKE(item.s, item.a)) || 'y')"),
        "1truey",
    ),
    "a call in parentheses and a concat that starts with a number": (
        _select("(REGEXP_LIKE(item.s, item.a)) || CONCAT(1, 'y')"),
        "true1y",
    ),
    "a number and a concat of one call in parentheses": (
        _select("1 || (CONCAT(REGEXP_LIKE(item.s, item.a)))"),
        "1true",
    ),
    "two calls in a concat in the pattern": (
        _select(
            "REGEXP_LIKE('truefalse', CONCAT(REGEXP_LIKE(item.s, item.a),"
            " REGEXP_LIKE(item.s, 'z')))"
        ),
        True,
    ),
    "a count of a join that starts with a call": (
        _select("COUNT(CONCAT(1, REGEXP_LIKE(item.s, item.a) || 'y'))"),
        1,
    ),
    # an operand of the joined pattern that sqlglot writes as an operator too
    "pattern, a match without case last": (
        _select("REGEXP_LIKE('xtrue', 'x' || REGEXP_I_LIKE(item.s, 'B'))"),
        True,
    ),
    "pattern, a match without case between": (
        _select("REGEXP_LIKE('true', '^x' || REGEXP_I_LIKE(item.s, 'B') || '$')"),
        False,
    ),
    "pattern, a match without case in a nested concat": (
        _select("REGEXP_LIKE('xytrue', 'x' || CONCAT('y', REGEXP_I_LIKE(item.s, 'B')))"),
        True,
    ),
    "pattern of a match without case, a call": (
        _select("REGEXP_I_LIKE('xtrue', 'X' || REGEXP_LIKE(item.s, item.a))"),
        True,
    ),
    "pattern of a match without case, no match": (
        _select("REGEXP_I_LIKE('xfalse', 'X' || REGEXP_LIKE(item.s, item.a))"),
        False,
    ),
    "where, a match without case": (
        _count("REGEXP_LIKE('xtrue', 'x' || REGEXP_I_LIKE(item.s, 'B')) IS TRUE"),
        1,
    ),
    "pattern, a field of json in the middle": (
        _select(
            "REGEXP_LIKE('abcz', '^a' || JSON_EXTRACT_SCALAR(CAST('{\"b\": \"bc\"}' AS JSON),"
            " item.a) || 'z')"
        ),
        True,
    ),
    "pattern, a field of json": (
        _select(
            "REGEXP_LIKE(item.s, '^a' || JSON_EXTRACT_SCALAR(CAST('{\"b\": \"bc\"}' AS JSON),"
            " item.a))"
        ),
        True,
    ),
}
# these were right before
CONTROLS: dict[str, tuple[str, Any]] = {
    "plain": ("SELECT REGEXP_LIKE('Abc', 'a') AS v", False),
    "subject": (_select("REGEXP_LIKE(item.s || 'x', item.a)"), True),
    "call on the left": (_select("REGEXP_LIKE(item.s, item.a) || 'x'"), "truex"),
    "parentheses": (_select("REGEXP_LIKE(item.s, (item.a || item.b))"), True),
    "parentheses around the call": (_select("'x' || (REGEXP_LIKE(item.s, item.a))"), "xtrue"),
    "null in the pattern": (_select("REGEXP_LIKE(item.s, item.a || item.n)"), None),
    "concat_ws": (_select("REGEXP_LIKE(item.s, CONCAT_WS('', item.a, item.b))"), True),
    "like": (_select("item.s LIKE '%' || item.a || '%'"), True),
    "where, plain": (_count("REGEXP_LIKE(item.s, item.a)"), 1),
}
# the text for PostgreSQL
TEXTS = {
    "plain": ("SELECT REGEXP_LIKE('Abc', 'a') AS v", "SELECT 'Abc' ~ 'a' AS \"v\""),
    "not": ("SELECT NOT REGEXP_LIKE('Abc', 'a') AS v", "SELECT NOT 'Abc' ~ 'a' AS \"v\""),
    "rlike": ("SELECT 'Abc' RLIKE 'A' AS v", "SELECT 'Abc' ~ 'A' AS \"v\""),
    "concat of one": ("SELECT REGEXP_LIKE('b', CONCAT('b')) AS v", "SELECT 'b' ~ 'b' AS \"v\""),
    "a call in concat of one": (
        "SELECT CONCAT(REGEXP_LIKE('b', 'b')) AS v",
        "SELECT 'b' ~ 'b' AS \"v\"",
    ),
    "concat_ws": (
        "SELECT REGEXP_LIKE('b', CONCAT_WS('', 'b', 'c')) AS v",
        "SELECT 'b' ~ CASE WHEN '' IS NULL OR 'b' IS NULL OR 'c' IS NULL THEN NULL"
        " ELSE CONCAT_WS('', 'b', 'c') END AS \"v\"",
    ),
    "a collation of a column": (
        'SELECT REGEXP_LIKE(t.s, t.a COLLATE "C") AS v',
        'SELECT "t"."s" ~ "t"."a" COLLATE "C" AS "v"',
    ),
    "parentheses once": (
        "SELECT REGEXP_LIKE('b', ('b' || 'c')) AS v",
        "SELECT 'b' ~ ('b' || 'c') AS \"v\"",
    ),
}


def _run(engine: str, tree: Any) -> list[tuple[Any, ...]]:
    text = compare.render(tree, engine)
    if engine == "duckdb":
        with duckdb.connect() as duck:
            return duck.execute(text).fetchall()
    assert PG_DSN
    with psycopg.connect(PG_DSN) as connection:
        return connection.execute(text).fetchall()


@pytest.mark.parametrize("engine", [pytest.param("postgres", marks=needs_postgres), "duckdb"])
@pytest.mark.parametrize("name", JOINED)
def test_a_match_beside_a_text_join_is_one_operand(name: str, engine: str) -> None:
    sql, value = JOINED[name]
    ((got,),) = _run(engine, compare.bind(sql, {}))
    assert (type(got), got) == (type(value), value)


@pytest.mark.parametrize("engine", [pytest.param("postgres", marks=needs_postgres), "duckdb"])
@pytest.mark.parametrize("name", CONTROLS)
def test_the_rest_keeps_its_value(name: str, engine: str) -> None:
    sql, value = CONTROLS[name]
    ((got,),) = _run(engine, compare.bind(sql, {}))
    assert (type(got), got) == (type(value), value)


@pytest.mark.parametrize("engine", [pytest.param("postgres", marks=needs_postgres), "duckdb"])
def test_the_counts_of_a_consumer_with_a_joined_pattern(engine: str) -> None:
    rows = "(SELECT 'abc' AS s, 'b' AS a UNION ALL SELECT 'xbc', 'b' UNION ALL SELECT 'ac', 'b')"
    mine = f"SELECT t.s FROM {rows} AS t WHERE REGEXP_LIKE(t.s, t.a || 'c$')"
    theirs = f"SELECT t.s FROM {rows} AS t WHERE REGEXP_LIKE(t.s, 'c$')"
    query = compare.count_query(compare.bind(mine, {}), compare.bind(theirs, {}))
    assert _run(engine, query) == [(2, 3, 0, 1)]


@pytest.mark.parametrize("name", TEXTS)
def test_the_text_for_postgres(name: str) -> None:
    sql, text = TEXTS[name]
    assert compare.render(compare.bind(sql, {}), "postgres") == text


# DuckDB refuses the first three
COLLATED: dict[str, tuple[str, Any]] = {
    "concat that ends with a call": (
        _select("CONCAT(item.a, 'x' || REGEXP_LIKE(item.s, item.a)) COLLATE \"C\""),
        "bxtrue",
    ),
    "call in a concat with a collation of its own": (
        _select("CONCAT('x', REGEXP_LIKE(item.s, item.a) COLLATE \"C\")"),
        "xtrue",
    ),
    "concat in a joined pattern": (
        _select(
            "REGEXP_LIKE('xytrue', 'x' || CONCAT('y' || REGEXP_LIKE(item.s, item.a)) COLLATE \"C\")"
        ),
        True,
    ),
    "concat of a field of json in a joined pattern": (
        _select(
            "REGEXP_LIKE('xybc', 'x' || CONCAT('y', JSON_EXTRACT_SCALAR("
            'CAST(\'{"b": "bc"}\' AS JSON), item.a)) COLLATE "C")'
        ),
        True,
    ),
}


@needs_postgres
@pytest.mark.parametrize("name", COLLATED)
def test_a_join_with_a_collation(name: str) -> None:
    sql, value = COLLATED[name]
    ((got,),) = _run("postgres", compare.bind(sql, {}))
    assert (type(got), got) == (type(value), value)


def test_a_comment_in_a_tree_that_was_not_bound() -> None:
    tree = sqlglot.parse_one("SELECT REGEXP_LIKE(s, CONCAT(a || b) /* c */)")
    assert compare.render(tree, "postgres") == 'SELECT "s" ~ ("a" || "b" /* c */)'


def test_a_pattern_of_many_parts() -> None:
    parts = " || ".join(["'a'"] * 3000)
    tree = compare.bind(f"SELECT REGEXP_LIKE('a', {parts})", {})
    assert compare.render(tree, "postgres") == f"SELECT 'a' ~ ({parts})"


# a call `m` that is true
APPENDED = {
    "after": ("ARRAY[FALSE] || m", [False, True]),
    "before": ("m || ARRAY[FALSE]", [True, False]),
    "twice": ("ARRAY[FALSE] || m || m", [False, True, True]),
    "both sides": ("m || ARRAY[FALSE] || m", [True, False, True]),
    "in parentheses": ("m || (ARRAY[FALSE])", [True, False]),
    "nested": ("m || (m || ARRAY[FALSE])", [True, True, False]),
    "a cast": ("m || CAST('{f}' AS BOOLEAN[])", [True, False]),
    "an aggregate": ("m || (SELECT ARRAY_AGG(FALSE))", [True, False]),
}


@needs_postgres
@pytest.mark.parametrize("name", APPENDED)
def test_a_call_is_appended_to_an_array_on_postgres(name: str) -> None:
    """DuckDB has no such operator."""
    expression, value = APPENDED[name]
    sql = "SELECT " + re.sub(r"\bm\b", "REGEXP_LIKE('abc', 'b')", expression)
    assert _run("postgres", compare.bind(sql, {})) == [(value,)]


def test_only_the_text_for_postgres_changes_and_not_the_tree() -> None:
    tree = compare.bind("SELECT REGEXP_LIKE(s, a || b) AS x, 'x' || REGEXP_LIKE(s, a) AS y", {})
    before = tree.copy()
    assert compare.render(tree, "postgres") == (
        'SELECT "s" ~ ("a" || "b") AS "x", \'x\' || CAST("s" ~ "a" AS TEXT) AS "y"'
    )
    for dialect in ("duckdb", "sqlite"):
        assert compare.render(tree, dialect) == tree.sql(dialect=dialect, identify=True)
    assert tree == before
