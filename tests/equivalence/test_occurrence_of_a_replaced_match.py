"""A REGEXP_REPLACE with an occurrence has the value of that occurrence on DuckDB, or none.

The fifth argument of ``REGEXP_REPLACE`` in the neutral dialect is the number of the match to
replace, 0 for all. DuckDB has no such argument. sqlglot writes 0 and 1 there with and without the
flag ``g`` and leaves out any other, so ``compare.render`` has to write the call as it is, which
DuckDB refuses.
"""

import os
from typing import Any

import duckdb
import psycopg
import pytest
import sqlglot

from factmodel.equivalence import compare

PG_DSN = os.environ.get("FACT_PG_DSN")
needs_postgres = pytest.mark.skipif(not PG_DSN, reason="needs FACT_PG_DSN")

FAILS = "fails"
ROWS = "(SELECT 'abab' AS s, 2 AS n, 1 AS one, 0 AS zero) AS t"

# the expression and what PostgreSQL gives for it, worked out by hand; DuckDB refuses each
REFUSED: dict[str, tuple[str, Any]] = {
    "d01": ("REGEXP_REPLACE('abab', 'a', 'x', 1, 2)", "abxb"),
    "d02": ("REGEXP_REPLACE('abab', 'a', 'x', 1, 3)", "abab"),
    "d03": ("REGEXP_REPLACE('abab', 'a', 'x', 2, 2)", "abab"),
    "d04": ("REGEXP_REPLACE(t.s, 'a', 'x', 1, 2)", "abxb"),
    "d05": ("REGEXP_REPLACE('abab', 'a', 'x', 1, t.n)", "abxb"),
    "d06": ("REGEXP_REPLACE('abab', 'a', 'x', 1, 1 + 1)", "abxb"),
    "d07": ("REGEXP_REPLACE('abab', 'a', 'x', 1, CAST(2 AS INT))", "abxb"),
    "d08": ("REGEXP_REPLACE('abab', 'a', 'x', 1, (2))", "abxb"),
    "d09": ("REGEXP_REPLACE('abab', 'a', 'x', 1, '2')", "abxb"),
    "d10": ("REGEXP_REPLACE('abab', 'a', 'x', 1, NULL)", None),
    "d11": ("REGEXP_REPLACE('abab', 'a', 'x', NULL, 2)", None),
    "d12": ("REGEXP_REPLACE('abab', 'a', 'x', 1, -1)", FAILS),
    "d13": ("REGEXP_REPLACE('abab', 'a', 'x', 1, 2.0)", FAILS),
    "d14": ("REGEXP_REPLACE('abab', 'a', 'x', 1, 1.0)", FAILS),
    "d15": ("REGEXP_REPLACE('aBAb', 'a', 'x', 1, 2, 'i')", "aBxb"),
    "d16": ("UPPER(REGEXP_REPLACE('abab', 'a', 'x', 1, 2))", "ABXB"),
    "d17": (
        "REGEXP_REPLACE('ab', 'b', 'x') || REGEXP_REPLACE('abab', 'a', 'x', 1, 2)",
        "axabxb",
    ),
    "d18": ("CASE WHEN REGEXP_REPLACE('abab', 'a', 'x', 1, 2) = 'abxb' THEN 1 ELSE 0 END", 1),
    # an occurrence of 0 or 1 that is not a plain number: sqlglot leaves it out too
    "g1": ("REGEXP_REPLACE('abab', 'a', 'x', 1, (1))", "xbab"),
    "g2": ("REGEXP_REPLACE('abab', 'a', 'x', 1, (0))", "xbxb"),
    "g3": ("REGEXP_REPLACE('abab', 'a', 'x', 1, 1 - 1)", "xbxb"),
    "g4": ("REGEXP_REPLACE('abab', 'a', 'x', 1, 0 + 1)", "xbab"),
    "g5": ("REGEXP_REPLACE('abab', 'a', 'x', 1, '1')", "xbab"),
    "g6": ("REGEXP_REPLACE('abab', 'a', 'x', 1, '0')", "xbxb"),
    "g7": ("REGEXP_REPLACE('abab', 'a', 'x', 1, t.one)", "xbab"),
    "g8": ("REGEXP_REPLACE('abab', 'a', 'x', 1, t.zero)", "xbxb"),
    "inside another": (
        "REGEXP_REPLACE(REGEXP_REPLACE('abab', 'a', 'x', 1, 2), 'b', 'y')",
        "ayxy",
    ),
    "around another": (
        "REGEXP_REPLACE(REGEXP_REPLACE('abab', 'a', 'x'), 'b', 'y', 1, 2)",
        "xbxy",
    ),
}
# these were right before, and stay so: the expression, its text for DuckDB and for PostgreSQL,
# and the value on both
KEPT: dict[str, tuple[str, str, str, str]] = {
    "c1": (
        "REGEXP_REPLACE('abab', 'a', 'x')",
        "REGEXP_REPLACE('abab', 'a', 'x', 'g')",
        "REGEXP_REPLACE('abab', 'a', 'x', 'g')",
        "xbxb",
    ),
    "c2": (
        "REGEXP_REPLACE('abab', 'a', 'x', 1, 0)",
        "REGEXP_REPLACE('abab', 'a', 'x', 'g')",
        "REGEXP_REPLACE('abab', 'a', 'x', 1, 0, 'g')",
        "xbxb",
    ),
    "c3": (
        "REGEXP_REPLACE('abab', 'a', 'x', 1, 1)",
        "REGEXP_REPLACE('abab', 'a', 'x')",
        "REGEXP_REPLACE('abab', 'a', 'x', 1, 1)",
        "xbab",
    ),
    "c4": (
        "REGEXP_REPLACE('abab', 'a', 'x', 2, 1)",
        "SUBSTRING('abab', 1, 1) || REGEXP_REPLACE(SUBSTRING('abab', 2), 'a', 'x')",
        "REGEXP_REPLACE('abab', 'a', 'x', 2, 1)",
        "abxb",
    ),
    "c5": (
        "REGEXP_REPLACE('abab', 'a', 'x', 2, 0)",
        "SUBSTRING('abab', 1, 1) || REGEXP_REPLACE(SUBSTRING('abab', 2), 'a', 'x', 'g')",
        "REGEXP_REPLACE('abab', 'a', 'x', 2, 0, 'g')",
        "abxb",
    ),
    "c6": (
        "REGEXP_REPLACE('aBAb', 'a', 'x', 1, 0, 'i')",
        "REGEXP_REPLACE('aBAb', 'a', 'x', 'ig')",
        "REGEXP_REPLACE('aBAb', 'a', 'x', 1, 0, 'ig')",
        "xBxb",
    ),
    "c7": (
        "REGEXP_REPLACE('aBAb', 'a', 'x', 1, 1, 'i')",
        "REGEXP_REPLACE('aBAb', 'a', 'x', 'i')",
        "REGEXP_REPLACE('aBAb', 'a', 'x', 1, 1, 'i')",
        "xBAb",
    ),
    "c8": (
        "REGEXP_REPLACE(t.s, 'a', 'x', 1, 1)",
        "REGEXP_REPLACE(\"t\".\"s\", 'a', 'x')",
        "REGEXP_REPLACE(\"t\".\"s\", 'a', 'x', 1, 1)",
        "xbab",
    ),
}
# a sign before 0 or 1: sqlglot reads the number, so the text and the value were right before too
SIGNED = {"-0": "xbxb", "+0": "xbxb", "- -1": "xbab", "+1": "xbab"}


def _text(expression: str, engine: str) -> str:
    return compare.render(compare.bind(f"SELECT {expression} FROM {ROWS}", {}), engine)


def _on_duckdb(sql: str) -> tuple[Any, ...]:
    try:
        row = duckdb.connect().execute(sql).fetchone()
    except duckdb.BinderException:
        return (FAILS,)
    assert row is not None
    return row


def _on_postgres(sql: str) -> tuple[Any, ...]:
    assert PG_DSN is not None
    with psycopg.connect(PG_DSN) as connection:
        try:
            row = connection.execute(sql).fetchone()
        except psycopg.Error:
            return (FAILS,)
    assert row is not None
    return tuple(row)


@pytest.mark.parametrize("name", REFUSED)
def test_duckdb_refuses_an_occurrence_its_text_cannot_hold(name: str) -> None:
    assert _on_duckdb(_text(REFUSED[name][0], "duckdb")) == (FAILS,)


@needs_postgres
@pytest.mark.parametrize("name", REFUSED)
def test_postgres_keeps_the_occurrence(name: str) -> None:
    expression, value = REFUSED[name]
    assert _on_postgres(_text(expression, "postgres")) == (value,)


@pytest.mark.parametrize("name", KEPT)
def test_no_occurrence_or_0_or_1_keeps_its_text_and_its_value(name: str) -> None:
    expression, for_duckdb, for_postgres, value = KEPT[name]
    text = _text(expression, "duckdb")
    assert text.startswith(f"SELECT {for_duckdb} FROM (")
    assert _text(expression, "postgres").startswith(f"SELECT {for_postgres} FROM (")
    assert _on_duckdb(text) == (value,)


@needs_postgres
@pytest.mark.parametrize("name", KEPT)
def test_postgres_gives_the_same_value(name: str) -> None:
    expression, _, _, value = KEPT[name]
    assert _on_postgres(_text(expression, "postgres")) == (value,)


@pytest.mark.parametrize("occurrence", SIGNED)
def test_a_sign_before_0_or_1_keeps_the_value(occurrence: str) -> None:
    text = _text(f"REGEXP_REPLACE('abab', 'a', 'x', 1, {occurrence})", "duckdb")
    assert _on_duckdb(text) == (SIGNED[occurrence],)


def _counts(engine: str) -> str:
    mine, theirs = (
        compare.bind(f"SELECT REGEXP_REPLACE(t.s, 'a', 'x', 1, {n}) AS v FROM {ROWS}", {})
        for n in (2, 1)
    )
    return compare.render(compare.count_query(mine, theirs), engine)


def test_the_counts_of_two_occurrences_fail_on_duckdb() -> None:
    assert _on_duckdb(_counts("duckdb")) == (FAILS,)


@needs_postgres
def test_the_counts_of_two_occurrences_differ_on_postgres() -> None:
    assert _on_postgres(_counts("postgres")) == (1, 1, 1, 1)


def test_only_the_text_for_duckdb_changes_and_not_the_tree() -> None:
    tree = compare.bind("SELECT REGEXP_REPLACE(s, 'a', 'x', 1, 2) AS v, UPPER(s) AS u FROM t", {})
    before = tree.copy()
    call = "REGEXP_REPLACE(\"s\", 'a', 'x', 1, 2)"
    for engine in ("duckdb", "postgres", "sqlite"):
        assert compare.render(tree, engine) == (f'SELECT {call} AS "v", UPPER("s") AS "u" FROM "t"')
    assert tree == before
    # the call can be the whole tree
    alone = sqlglot.parse_one("REGEXP_REPLACE(s, 'a', 'x', 1, 2)")
    assert compare.render(alone, "duckdb") == call


@pytest.mark.parametrize(
    "call",
    [
        "REGEXP_REPLACE('aBAb', 'a', 'x', 1, 2, 'i')",
        "REGEXP_REPLACE(REGEXP_REPLACE('abab', 'a', 'x', 1, 2), 'b', 'y', 1, 2)",
    ],
)
def test_the_text_for_duckdb_keeps_each_argument(call: str) -> None:
    assert _text(call, "duckdb").startswith(f"SELECT {call} FROM (")
