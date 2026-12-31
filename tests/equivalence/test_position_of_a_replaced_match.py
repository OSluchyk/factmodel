"""A REGEXP_REPLACE with a position and no occurrence replaces every match from there on.

sqlglot writes the flag ``g`` for "every match". On PostgreSQL it then stands right after the
position, where the number of the match is read, so ``compare.render`` has to write the number 0.
"""

import os
from typing import Any

import duckdb
import psycopg
import pytest

from factmodel.equivalence import compare

PG_DSN = os.environ.get("FACT_PG_DSN")
needs_postgres = pytest.mark.skipif(not PG_DSN, reason="needs FACT_PG_DSN")

FAILS = "fails"
ROWS = "(SELECT 'ababab' AS s, 'a' AS p, 'x' AS r, 2 AS n, 'i' AS f) AS t"
A = "REGEXP_REPLACE('ababab', 'a', 'x', "

# {0} is where the occurrence would stand; the value is worked out by hand
VALUES: dict[str, tuple[str, Any]] = {
    "p01": (A + "2{0})", "abxbxb"),
    "p02": (A + "1{0})", "xbxbxb"),
    "p03": (A + "7{0})", "ababab"),
    "p04": ("REGEXP_REPLACE(t.s, 'a', 'x', 2{0})", "abxbxb"),
    "p05": (A + "t.n{0})", "abxbxb"),
    "p06": (A + "1 + 1{0})", "abxbxb"),
    "p07": (A + "(2){0})", "abxbxb"),
    "p08": (A + "CAST(2 AS INT){0})", "abxbxb"),
    "p09": (A + "'2'{0})", "abxbxb"),
    "p10": (A + "NULL{0})", None),
    "p11": ("UPPER(" + A + "2{0}))", "ABXBXB"),
    "p12": ("REGEXP_REPLACE('ab', 'b', 'x') || " + A + "2{0})", "axabxbxb"),
    "p13": ("CASE WHEN " + A + "2{0}) = 'abxbxb' THEN 1 ELSE 0 END", 1),
    "p14": ("REGEXP_REPLACE(t.s, t.p, t.r, t.n{0})", "abxbxb"),
    "a smallint": (A + "CAST(2 AS SMALLINT){0})", "abxbxb"),
    "one in another": ("REGEXP_REPLACE(" + A + "2{0}), 'b', 'y', 3{0})", "abxyxy"),
}
# PostgreSQL refuses these positions; a text there is a position too, never a flag
REFUSED: dict[str, str] = {
    "r1": A + "0{0})",
    "r2": A + "-1{0})",
    "r3": A + "2.0{0})",
    "r4": A + "'i'{0})",
    "r5": A + "'g'{0})",
    "r6": A + "t.f{0})",
    "a bigint": A + "CAST(2 AS BIGINT){0})",
}
# these were right before, and stay so: the expression, the engine, its text there, the value
B = "REGEXP_REPLACE('aBaBAb', 'a', 'x', "
EVERY = "REGEXP_REPLACE('ababab', 'a', 'x', 'g')"
KEPT: dict[str, tuple[str, str, str, Any]] = {
    "c01": ("REGEXP_REPLACE('ababab', 'a', 'x')", "postgres", EVERY, "xbxbxb"),
    "c02": (A + "2, 0)", "postgres", A + "2, 0, 'g')", "abxbxb"),
    "c03": (A + "2, 1)", "postgres", A + "2, 1)", "abxbab"),
    "c04": (A + "2, 2)", "postgres", A + "2, 2)", "ababxb"),
    "c05": (A + "t.n, 0)", "postgres", A + '"t"."n", 0, \'g\')', "abxbxb"),
    "c06": (B + "2, 0, 'i')", "postgres", B + "2, 0, 'ig')", "aBxBxb"),
    "c07": (B + "2, 1, 'i')", "postgres", B + "2, 1, 'i')", "aBxBAb"),
    "c08": ("REGEXP_REPLACE('ababab', 'a', 'x')", "duckdb", EVERY, "xbxbxb"),
    "c09": (A + "1)", "duckdb", EVERY, "xbxbxb"),
    "c10": (
        A + "2)",
        "duckdb",
        "SUBSTRING('ababab', 1, 1) || REGEXP_REPLACE(SUBSTRING('ababab', 2), 'a', 'x', 'g')",
        "abxbxb",
    ),
    "c11": (
        A + "7)",
        "duckdb",
        "SUBSTRING('ababab', 1, 6) || REGEXP_REPLACE(SUBSTRING('ababab', 7), 'a', 'x', 'g')",
        "ababab",
    ),
    "c12": (
        "REGEXP_REPLACE(t.s, 'a', 'x', 2)",
        "duckdb",
        'SUBSTRING("t"."s", 1, 1) || REGEXP_REPLACE(SUBSTRING("t"."s", 2), \'a\', \'x\', \'g\')',
        "abxbxb",
    ),
}


def _text(expression: str, engine: str) -> str:
    return compare.render(compare.bind(f"SELECT {expression} FROM {ROWS}", {}), engine)


def _run(engine: str, sql: str) -> tuple[Any, ...]:
    if engine == "duckdb":
        row = duckdb.connect().execute(sql).fetchone()
    else:
        assert PG_DSN is not None
        with psycopg.connect(PG_DSN) as connection:
            try:
                row = connection.execute(sql).fetchone()
            except (psycopg.DataError, psycopg.ProgrammingError):
                return (FAILS,)
    assert row is not None
    return tuple(row)


@needs_postgres
@pytest.mark.parametrize("occurrence", ["", ", 0"], ids=["none", "0"])
@pytest.mark.parametrize("name", VALUES)
def test_no_occurrence_is_every_match_from_the_position_on(name: str, occurrence: str) -> None:
    expression, value = VALUES[name]
    assert _run("postgres", _text(expression.format(occurrence), "postgres")) == (value,)


@needs_postgres
@pytest.mark.parametrize("occurrence", ["", ", 0"], ids=["none", "0"])
@pytest.mark.parametrize("name", REFUSED)
def test_a_position_postgres_refuses_has_no_value(name: str, occurrence: str) -> None:
    text = _text(REFUSED[name].format(occurrence), "postgres")
    assert _run("postgres", text) == (FAILS,)


@needs_postgres
@pytest.mark.parametrize(
    ("occurrence", "counts"), [(0, (1, 1, 0, 0)), (1, (1, 1, 1, 1))], ids=["e-all", "e-first"]
)
def test_the_counts_beside_a_reference(occurrence: int, counts: tuple[int, ...]) -> None:
    mine, theirs = (
        compare.bind(f"SELECT REGEXP_REPLACE(t.s, 'a', 'x', 2{n}) AS v FROM {ROWS}", {})
        for n in ("", f", {occurrence}")
    )
    query = compare.render(compare.count_query(mine, theirs), "postgres")
    assert _run("postgres", query) == counts


@pytest.mark.parametrize("name", KEPT)
def test_the_other_forms_keep_their_text(name: str) -> None:
    expression, engine, text, _ = KEPT[name]
    assert _text(expression, engine).startswith(f"SELECT {text} FROM (")


@pytest.mark.parametrize(
    "name", [pytest.param(n, marks=needs_postgres if n < "c08" else ()) for n in KEPT]
)
def test_the_other_forms_keep_their_value(name: str) -> None:
    expression, engine, _, value = KEPT[name]
    assert _run(engine, _text(expression, engine)) == (value,)


def test_only_the_text_for_postgres_changes_and_not_the_tree() -> None:
    tree = compare.bind("SELECT REGEXP_REPLACE(s, 'a', 'x', 2) AS v FROM t", {})
    before = tree.copy()
    assert compare.render(tree, "postgres") == (
        "SELECT REGEXP_REPLACE(\"s\", 'a', 'x', 2, 0, 'g') AS \"v\" FROM \"t\""
    )
    assert tree == before
    for call in ("REGEXP_REPLACE(\"s\", 'a', 'x', 2)", "REGEXP_REPLACE(\"s\", 'a', 'x', 2, 0)"):
        text = f'SELECT {call} FROM "t"'
        assert compare.render(compare.bind(text, {}), "sqlite") == text
