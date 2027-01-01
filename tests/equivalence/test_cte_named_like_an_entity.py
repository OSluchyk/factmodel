"""A query that names its own CTE like an entity runs as it is written: the name is the CTE where
the CTE is visible, and the table of the entity elsewhere. Where engines can read a name of the
query in two ways, where two CTEs have the name of one entity, and in a statement that writes, every
name of an entity is its table."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import duckdb
import psycopg
import pytest
import sqlglot
from sqlglot import exp

from factmodel.equivalence import compare, harness
from factmodel.model.loader import load_model
from tests.engines import DUCKDB, PG_DSN, POSTGRES, SQLITE
from tests.equivalence.test_harness import DAY, TOTAL, _model, _outcomes, _run

# The table of e holds x = 1, 2, 3, that of f y = 10, that of g "Id" = 1, 2, 3 and that of h
# x = 1, 2, 4. Where they have other names than the entities, an engine finds no table for a name
# that is left as it is written: it can only be a CTE. Each form: the query, and the rows its run
# returns.
FORMS: dict[str, tuple[str, list[tuple[int, ...]]]] = {
    "F1-final-read": ("WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM e", [(7,)]),
    "F2-own-body": ("WITH e AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM e", [(5,)]),
    "F3-own-body-alias": (
        "WITH e AS (SELECT * FROM e AS t WHERE t.x > 1) SELECT SUM(q.x) FROM e AS q",
        [(5,)],
    ),
    "F4-recursive": (
        "WITH RECURSIVE e AS (SELECT 1 AS x UNION ALL SELECT x + 1 FROM e WHERE x < 5) "
        "SELECT SUM(x) FROM e",
        [(15,)],
    ),
    "F5-later-body": (
        "WITH e AS (SELECT 7 AS x), a AS (SELECT * FROM e) SELECT SUM(x) FROM a",
        [(7,)],
    ),
    "F6-subquery": ("WITH e AS (SELECT 7 AS x) SELECT (SELECT SUM(x) FROM e)", [(7,)]),
    "F7-join-exists": (
        "WITH e AS (SELECT 7 AS x) SELECT SUM(f.y) FROM f JOIN e ON e.x < f.y "
        "WHERE EXISTS (SELECT 1 FROM e WHERE e.x = 7)",
        [(10,)],
    ),
    "F8-set-operation": (
        "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT x FROM e UNION ALL SELECT x FROM e",
        [(2,), (2,), (3,), (3,)],
    ),
    "F9-with-of-subquery": (
        "SELECT (SELECT SUM(x) FROM (WITH e AS (SELECT 7 AS x) SELECT x FROM e) AS s) "
        "+ (SELECT SUM(x) FROM e)",
        [(13,)],
    ),
    "F10-with-in-body": (
        "WITH a AS (WITH e AS (SELECT 7 AS x) SELECT x FROM e) "
        "SELECT (SELECT SUM(x) FROM a) + (SELECT SUM(x) FROM e)",
        [(13,)],
    ),
    "F11-other-entity": (
        "WITH f AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM f",
        [(5,)],
    ),
    "R1-recursive-plain-body": (
        "WITH RECURSIVE e AS (SELECT * FROM e) SELECT SUM(x) FROM e",
        [(6,)],
    ),
    "R2-recursive-filter": (
        "WITH RECURSIVE e AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM e",
        [(5,)],
    ),
    "R3-after-a-recursive-cte": (
        "WITH RECURSIVE n AS (SELECT 1 AS i UNION ALL SELECT i + 1 FROM n WHERE i < 3), "
        "e AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM e",
        [(5,)],
    ),
    "R4-before-a-recursive-cte": (
        "WITH RECURSIVE e AS (SELECT * FROM e WHERE x > 1), "
        "n AS (SELECT 1 AS i UNION ALL SELECT i + 1 FROM n WHERE i < 3) "
        "SELECT SUM(x) + (SELECT MAX(i) FROM n) FROM e",
        [(8,)],
    ),
    "R5-subquery-in-body": (
        "WITH RECURSIVE e AS (SELECT * FROM (SELECT x FROM e WHERE x > 1) AS s) "
        "SELECT SUM(x) FROM e",
        [(5,)],
    ),
    "P1-body-in-brackets": (
        "WITH RECURSIVE e AS ((SELECT 1 AS x UNION ALL SELECT x + 1 FROM e WHERE x < 5)) "
        "SELECT SUM(x) FROM e",
        [(15,)],
    ),
    "I1-intersect-right-part": (
        "WITH RECURSIVE e AS (SELECT x FROM (SELECT 1 AS x UNION ALL SELECT 2 "
        "UNION ALL SELECT 3 UNION ALL SELECT 9) AS f INTERSECT SELECT x FROM e) "
        "SELECT SUM(x) FROM e",
        [(6,)],
    ),
    "I2-except-right-part": (
        "WITH RECURSIVE e AS (SELECT x FROM (SELECT 1 AS x UNION ALL SELECT 2 "
        "UNION ALL SELECT 3 UNION ALL SELECT 9) AS f EXCEPT SELECT x FROM e) "
        "SELECT SUM(x) FROM e",
        [(9,)],
    ),
    "I3-except-left-part": (
        "WITH RECURSIVE e AS (SELECT x FROM e EXCEPT SELECT 1) SELECT SUM(x) FROM e",
        [(5,)],
    ),
    "I4-intersect-both-parts": (
        "WITH RECURSIVE e AS (SELECT x FROM e WHERE x > 1 INTERSECT SELECT x "
        "FROM e) SELECT SUM(x) FROM e",
        [(5,)],
    ),
    "I5-except-in-brackets": (
        "WITH RECURSIVE e AS ((SELECT x FROM (SELECT 1 AS x UNION ALL SELECT 2 "
        "UNION ALL SELECT 3 UNION ALL SELECT 9) AS f EXCEPT SELECT x FROM e)) "
        "SELECT SUM(x) FROM e",
        [(9,)],
    ),
    "I6-intersect-same-parts": (
        "WITH RECURSIVE e AS (SELECT x FROM e INTERSECT SELECT x FROM e) SELECT SUM(x) FROM e",
        [(6,)],
    ),
    "M2-intersect-then-union": (
        "WITH RECURSIVE e AS (SELECT 1 AS x INTERSECT SELECT 1 UNION ALL SELECT "
        "x + 1 FROM e WHERE x < 5) SELECT SUM(x) FROM e",
        [(15,)],
    ),
    "M3-union-then-except": (
        "WITH RECURSIVE e AS (SELECT 1 AS x UNION ALL SELECT x + 1 FROM e WHERE "
        "x < 5 EXCEPT SELECT 3) SELECT SUM(x) FROM e",
        [(7,)],
    ),
    "I7-two-intersects": (
        "WITH RECURSIVE e AS (SELECT x FROM e WHERE x > 1 INTERSECT SELECT x "
        "FROM e INTERSECT SELECT x FROM e) SELECT SUM(x) FROM e",
        [(5,)],
    ),
    "B1-union-by-name": (
        "WITH RECURSIVE e AS (SELECT 1 AS x UNION ALL BY NAME SELECT x + 1 AS x "
        "FROM e WHERE x < 5) SELECT SUM(x) FROM e",
        [(10,)],
    ),
    "W1-with-before-union": (
        "WITH RECURSIVE e AS (WITH a AS (SELECT 1 AS x) SELECT x FROM a UNION "
        "ALL SELECT x + 1 FROM e WHERE x < 5) SELECT SUM(x) FROM e",
        [(15,)],
    ),
    "K1-union-then-brackets": (
        "WITH RECURSIVE e AS (SELECT 1 AS x UNION ALL (SELECT x + 1 FROM e WHERE "
        "x < 5 INTERSECT SELECT 3)) SELECT SUM(x) FROM e",
        [(1,)],
    ),
    "K2-brackets-then-intersect": (
        "WITH RECURSIVE e AS ((SELECT 5 AS x UNION ALL SELECT x + 1 FROM e WHERE "
        "x < 8) INTERSECT SELECT 4) SELECT SUM(x) FROM e",
        [(4,)],
    ),
    "S5-read-by-a-later-body": (
        "WITH RECURSIVE e AS (SELECT x FROM e EXCEPT SELECT 1), b AS (SELECT x "
        "FROM e) SELECT SUM(x) FROM b",
        [(5,)],
    ),
    "S6-subquery-of-a-part": (
        "WITH RECURSIVE e AS (SELECT x FROM e WHERE x > 1 INTERSECT SELECT x "
        "FROM (SELECT x FROM e) AS s) SELECT SUM(x) FROM e",
        [(5,)],
    ),
    "D3-brackets-then-two-intersects": (
        "WITH RECURSIVE e AS ((SELECT 1 AS x UNION ALL SELECT x + 1 FROM e WHERE x < 5) "
        "INTERSECT SELECT 3 INTERSECT SELECT 3) SELECT SUM(x) FROM e",
        [(3,)],
    ),
    "C1-no-with": ("SELECT SUM(x) FROM e", [(6,)]),
    "C2-other-name": ("WITH a AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM a", [(5,)]),
    "C3-written-later": (
        "WITH a AS (SELECT * FROM e), e AS (SELECT 7 AS x) SELECT SUM(x) FROM a",
        [(6,)],
    ),
    "C4-written-later-recursive": (
        "WITH RECURSIVE a AS (SELECT * FROM e), e AS (SELECT 7 AS x) SELECT SUM(x) FROM a",
        [(6,)],
    ),
    "C5-other-case": ("WITH E AS (SELECT 7 AS x) SELECT SUM(x) FROM e", [(7,)]),
    "C6-schema-written": ("WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM {s}.t_e", [(6,)]),
}
# What a name of these means is not decided, so each e is the entity, as if it were no CTE.
UNDECIDED = {
    "N1-with-in-own-body": "WITH e AS (WITH e AS (SELECT * FROM e WHERE x > 1) SELECT x "
    "FROM e) SELECT SUM(x) FROM e",
    "D1-recursion-inside-a-cte": "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM (WITH RECURSIVE"
    " e AS (SELECT 1 AS x UNION ALL SELECT x + 1 FROM e WHERE x <"
    " 5) SELECT x FROM e) AS z",
    "D2-nearest-of-three": "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM (WITH e AS "
    "(WITH e AS (SELECT 1 AS x) SELECT x FROM e) SELECT x FROM e)"
    " AS z",
    "C7-inner-all-rows": "WITH e AS (SELECT * FROM e) SELECT SUM(x) FROM "
    "(WITH e AS (SELECT * FROM e) SELECT x FROM e) AS z",
    "C8-outer-filter": "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM "
    "(WITH e AS (SELECT * FROM e) SELECT x FROM e) AS z",
    "C9-outer-constant": "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM "
    "(WITH e AS (SELECT * FROM e) SELECT x FROM e) AS z",
    "C10-in-a-cte-body": "WITH e AS (SELECT 7 AS x), a AS (WITH e AS (SELECT * FROM e) "
    "SELECT x FROM e) SELECT SUM(x) FROM a",
    "C11-inner-recursive": "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM "
    "(WITH RECURSIVE e AS (SELECT * FROM e) SELECT x FROM e) AS z",
    "C12-inner-filter": "WITH e AS (SELECT * FROM e) SELECT SUM(x) FROM "
    "(WITH e AS (SELECT * FROM e WHERE x < 3) SELECT x FROM e) AS z",
    "C13-first-part-names-it": "WITH RECURSIVE e AS (SELECT x FROM e UNION "
    "SELECT x - 1 FROM e WHERE x > 1) SELECT SUM(x) FROM e",
    "C14-first-part-only": "WITH RECURSIVE e AS (SELECT x FROM e WHERE x > 1 UNION ALL "
    "SELECT 10) SELECT SUM(x) FROM e",
    "C15-except-inside-outer-cte": "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM (WITH "
    "RECURSIVE e AS (SELECT x FROM (SELECT 1 AS x UNION ALL SELECT 2 UNION ALL SELECT 3 "
    "UNION ALL SELECT 9) AS f EXCEPT SELECT x FROM e) SELECT x FROM e) AS z",
    "C16-union-then-intersect": "WITH RECURSIVE e AS (SELECT 1 AS x UNION ALL SELECT x + 1 FROM e "
    "WHERE x < 5 INTERSECT SELECT 3) SELECT SUM(x) FROM e",
    "C17-chain-ends-intersect": "WITH RECURSIVE e AS (SELECT 1 AS x UNION ALL SELECT x FROM e "
    "WHERE x > 5 INTERSECT SELECT x + 1 FROM e WHERE x < 5) SELECT SUM(x) FROM e",
    "C18-name-in-with-of-body": "WITH RECURSIVE e AS (WITH a AS (SELECT x FROM e WHERE x > 1) "
    "SELECT 5 AS x UNION ALL SELECT x + 1 FROM a WHERE x < 4) SELECT SUM(x) FROM e",
    "S4-except-then-union": "WITH RECURSIVE e AS (SELECT x FROM e EXCEPT SELECT 1 UNION SELECT 10) "
    "SELECT SUM(x) FROM e",
    "S9-except-between": "WITH RECURSIVE e AS (SELECT 1 AS x UNION ALL SELECT x FROM e EXCEPT "
    "SELECT 2 INTERSECT SELECT 3) SELECT SUM(x) FROM e",
    "D4-union-inside-a-cte": "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM "
    "(WITH e AS (SELECT 1 AS x UNION ALL SELECT x FROM e WHERE x > 5) SELECT x FROM e) AS z",
    "D7-by-name-then-intersect": "WITH RECURSIVE e AS (SELECT 1 AS x UNION ALL BY NAME "
    "SELECT x + 1 AS x FROM e WHERE x < 5 INTERSECT SELECT 3) SELECT SUM(x) FROM e",
    "D5-other-case-outside": "WITH E AS (SELECT x + 1 AS x FROM e) SELECT SUM(x) FROM "
    "(WITH e AS (SELECT x - 1 AS x FROM e) SELECT x FROM e) AS z",
    "D6-other-case-inside": "WITH e AS (WITH E AS (SELECT x - 1 AS x FROM e) "
    "SELECT x + 1 AS x FROM e) SELECT SUM(x) FROM e",
}
# a form that is no syntax of an engine
REFUSED = {
    SQLITE: {
        *("P1-body-in-brackets", "I5-except-in-brackets", "B1-union-by-name"),
        *("K1-union-then-brackets", "K2-brackets-then-intersect"),
        "D3-brackets-then-two-intersects",
        "D7-by-name-then-intersect",
    },
    DUCKDB: set[str](),
    POSTGRES: {"B1-union-by-name", "D7-by-name-then-intersect"},
}
FORMS |= {form: (sql, [(6,)]) for form, sql in UNDECIDED.items()}
TEXTS = {
    "F1-final-read": 'WITH "e" AS (SELECT 7 AS "x") SELECT SUM("x") FROM "e"',
    "F2-own-body": 'WITH "e" AS (SELECT * FROM "main"."e" AS "e" WHERE "x" > 1) '
    'SELECT SUM("x") FROM "e"',
    "F4-recursive": 'WITH RECURSIVE "e" AS (SELECT 1 AS "x" UNION ALL SELECT "x" + 1 FROM "e" '
    'WHERE "x" < 5) SELECT SUM("x") FROM "e"',
    "R2-recursive-filter": 'WITH RECURSIVE "e" AS (SELECT * FROM "main"."e" AS "e" WHERE "x" > 1) '
    'SELECT SUM("x") FROM "e"',
    "C9-outer-constant": 'WITH "e" AS (SELECT 7 AS "x") SELECT SUM("x") FROM (WITH "e" AS '
    '(SELECT * FROM "main"."e" AS "e") SELECT "x" FROM "main"."e" AS "e") AS "z"',
    "I3-except-left-part": 'WITH RECURSIVE "e" AS (SELECT "x" FROM "main"."e" AS "e" EXCEPT '
    'SELECT 1) SELECT SUM("x") FROM "e"',
    "M2-intersect-then-union": 'WITH RECURSIVE "e" AS (SELECT 1 AS "x" INTERSECT SELECT 1 '
    'UNION ALL SELECT "x" + 1 FROM "e" WHERE "x" < 5) SELECT SUM("x") FROM "e"',
}
SCHEMA = f"apart_{os.getpid()}"  # on PostgreSQL it is never committed
ON_POSTGRES = pytest.param(
    POSTGRES, marks=pytest.mark.skipif(not PG_DSN, reason="FACT_PG_DSN is not set")
)


def _rows(
    engine: str,
    sql: str,
    tables: dict[str, str],
    schema: str = SCHEMA,
    seed: tuple[str, str] | None = None,
) -> list[tuple[Any, ...]]:
    conn: Any
    if engine == SQLITE:
        conn = sqlite3.connect(":memory:")
    elif engine == DUCKDB:
        conn = duckdb.connect()
    else:
        conn = psycopg.connect(PG_DSN or "")
    try:
        if schema == SCHEMA:
            conn.execute(
                f"ATTACH ':memory:' AS {schema}" if engine == SQLITE else f"CREATE SCHEMA {schema}"
            )
        names = seed or (tables["e"].split(".")[-1], tables["f"].split(".")[-1])
        e, f = (f'{schema}."{name}"' for name in names)
        conn.execute(f"CREATE TABLE {e} (x INTEGER)")
        conn.execute(f"INSERT INTO {e} VALUES (1), (2), (3)")
        conn.execute(f"CREATE TABLE {f} (y INTEGER)")
        conn.execute(f"INSERT INTO {f} VALUES (10)")
        conn.execute(f'CREATE TABLE {schema}.t_g ("Id" INTEGER)')
        conn.execute(f"INSERT INTO {schema}.t_g VALUES (1), (2), (3)")
        conn.execute(f"CREATE TABLE {schema}.t_h (x INTEGER)")
        conn.execute(f"INSERT INTO {schema}.t_h VALUES (1), (2), (4)")
        text = compare.render(compare.bind(sql.replace("{s}", schema), tables), engine)
        return sorted(tuple(row) for row in conn.execute(text).fetchall())
    finally:
        conn.close()


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
@pytest.mark.parametrize("form", FORMS)
def test_a_query_reads_its_cte_where_it_is_visible(form: str, engine: str) -> None:
    sql, rows = FORMS[form]
    tables = {"e": f"{SCHEMA}.t_e", "f": f"{SCHEMA}.t_f"}
    if form in REFUSED[engine]:
        with pytest.raises((sqlite3.Error, psycopg.Error), match="syntax error"):
            _rows(engine, sql, tables)
        return
    assert _rows(engine, sql, tables) == rows


@pytest.mark.parametrize("form", TEXTS)
def test_the_name_of_a_cte_stays_as_it_is_written(form: str) -> None:
    tree = compare.bind(FORMS[form][0], {"e": "main.e", "f": "main.f"})
    assert compare.render(tree, "sqlite") == TEXTS[form]


@pytest.mark.parametrize("form", UNDECIDED)
def test_every_name_is_the_entity_where_engines_differ(form: str) -> None:
    sql = UNDECIDED[form]
    tree = compare.bind(sql, {"e": "main.e"})
    # every place that reads e, FROM e, and no place that defines it, e AS (
    assert compare.render(tree, "duckdb") == compare.render(
        sqlglot.parse_one(sql.replace("FROM e", "FROM main.e AS e")), "duckdb"
    )


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
@pytest.mark.parametrize("form", [form for form in FORMS if form.startswith("F")])
def test_a_physical_name_that_equals_the_entity_id(form: str, engine: str) -> None:
    sql, rows = FORMS[form]
    default = "pg_temp" if engine == POSTGRES else "main"
    assert _rows(engine, sql, {"e": "e", "f": "f"}, default) == rows


def test_one_undecided_name_decides_for_every_entity() -> None:
    sql = (
        "WITH RECURSIVE f AS (SELECT 7 AS y), e AS (SELECT x FROM e WHERE x > 1 UNION ALL "
        "SELECT 10) SELECT SUM(e.x) + MAX(f.y) FROM e CROSS JOIN f"
    )
    bound = compare.bind(sql, {"e": "s.e", "f": "s.f"})
    assert [table.sql() for table in bound.find_all(exp.Table) if not table.db] == []


BESIDE = "WITH ext AS (SELECT 7 AS x), e AS (SELECT x FROM e WHERE x > 1) SELECT SUM(x) FROM e"


def test_a_table_with_a_schema_is_never_taken_for_the_cte() -> None:
    assert compare.bind(BESIDE, {"e": "s.ext"}).sql() == (
        "WITH ext AS (SELECT 7 AS x), e AS (SELECT x FROM s.ext AS e WHERE x > 1) "
        "SELECT SUM(x) FROM e"
    )


FILTERED = "WITH e AS (SELECT * FROM e WHERE x > 1)"


# Each query reads the same two tables, even when the entity ids are crossed.
QUALIFIED = {"e": "{s}.e", "f": "{s}.f"}
OTHER_IDS = {"jobs": "e", "pay": "f"}
SAME = {"e": "e", "f": "f"}
SOURCES = {
    "K1-upper-definition": (QUALIFIED, *FORMS["C5-other-case"]),
    "K2-upper-read": (QUALIFIED, "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM E", [(7,)]),
    "K3-quoted": (QUALIFIED, 'WITH "E" AS (SELECT 7 AS x) SELECT SUM(x) FROM e', [(7,)]),
    "K4-table-in-body": (
        QUALIFIED,
        "WITH E AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM e",
        [(5,)],
    ),
    "K5-recursion": (
        QUALIFIED,
        "WITH RECURSIVE E AS (SELECT 1 AS x UNION ALL SELECT x + 1 FROM e WHERE x < 5) "
        "SELECT SUM(x) FROM e",
        [(15,)],
    ),
    "K6-column": (QUALIFIED, "WITH E AS (SELECT 7 AS x) SELECT SUM(e.x) FROM e", [(7,)]),
    "K7-without-entity": (
        QUALIFIED,
        "WITH Sel AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM sel",
        [(5,)],
    ),
    "K8-one-part": (SAME, *FORMS["C5-other-case"]),
    "K9-subquery": (
        QUALIFIED,
        "WITH E AS (SELECT 7 AS x) SELECT (SELECT SUM(x) FROM e) + (SELECT SUM(y) FROM f)",
        [(17,)],
    ),
    "P1-table": (OTHER_IDS, "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM jobs", [(6,)]),
    "P2-upper": (OTHER_IDS, "WITH E AS (SELECT 7 AS x) SELECT SUM(x) FROM jobs", [(6,)]),
    "P3-in-body": (
        OTHER_IDS,
        "WITH e AS (SELECT * FROM jobs WHERE x > 1) SELECT SUM(x) FROM e",
        [(5,)],
    ),
    "P4-both": (
        OTHER_IDS,
        "WITH e AS (SELECT * FROM jobs WHERE x > 1) SELECT (SELECT SUM(x) FROM e) + "
        "(SELECT SUM(x) FROM jobs)",
        [(11,)],
    ),
    "P5-later": (
        OTHER_IDS,
        "WITH a AS (SELECT * FROM jobs), e AS (SELECT 7 AS x) SELECT (SELECT SUM(x) FROM "
        "a) + (SELECT SUM(x) FROM e)",
        [(13,)],
    ),
    "P6-nested": (
        OTHER_IDS,
        "SELECT SUM(x) FROM (WITH e AS (SELECT 7 AS x) SELECT j.x FROM jobs AS j) AS s",
        [(6,)],
    ),
    "P7-join": (
        OTHER_IDS,
        "WITH f AS (SELECT 70 AS y) SELECT SUM(pay.y) + SUM(f.y) FROM pay JOIN f ON f.y > pay.y",
        [(80,)],
    ),
    "P8-qualifiers": (
        OTHER_IDS,
        "WITH e AS (SELECT 7 AS x) SELECT SUM(e.x) + SUM(jobs.x) FROM e CROSS JOIN jobs",
        [(27,)],
    ),
    "P9-recursion": (
        OTHER_IDS,
        "WITH RECURSIVE e AS (SELECT 1 AS x UNION ALL SELECT x + 1 FROM e WHERE x < 5) "
        "SELECT (SELECT SUM(x) FROM e) + (SELECT SUM(x) FROM jobs)",
        [(21,)],
    ),
    "P10-crossed": (
        {"e": "f", "f": "e"},
        "WITH e AS (SELECT x FROM f WHERE x > 1) SELECT SUM(x) FROM e",
        [(5,)],
    ),
    "P11-taken": (
        OTHER_IDS,
        "WITH e AS (SELECT 7 AS x), e_1 AS (SELECT 100 AS x) SELECT (SELECT SUM(x) FROM "
        "e) + (SELECT SUM(x) FROM e_1) + (SELECT SUM(x) FROM jobs)",
        [(113,)],
    ),
    "P12-later": (
        SAME,
        "WITH a AS (SELECT * FROM e), e AS (SELECT 7 AS x) SELECT (SELECT SUM(x) FROM a) "
        "+ (SELECT SUM(x) FROM e)",
        [(13,)],
    ),
    "A1-ordinary-union": (
        SAME,
        "WITH e AS (SELECT 4 AS x UNION SELECT x FROM e) SELECT SUM(x) FROM e",
        [(10,)],
    ),
    "A2-filter": (SAME, *FORMS["F2-own-body"]),
    "A3-alias": (SAME, *FORMS["F3-own-body-alias"]),
    "A4-duplicates": (SAME, *FORMS["F8-set-operation"]),
    "A5-no-recursion": (SAME, *FORMS["R2-recursive-filter"]),
    "A6-two-ctes": (
        QUALIFIED,
        f"{FILTERED}, F AS (SELECT 9 AS y) SELECT (SELECT SUM(x) FROM e) + (SELECT SUM(y) FROM f)",
        [(14,)],
    ),
    "A7-unused": ({"e": "ext"}, "WITH ext AS (SELECT 7 AS x) SELECT SUM(x) FROM e", [(6,)]),
    "A8-upper": ({"e": "ext"}, "WITH EXT AS (SELECT 7 AS x) SELECT SUM(x) FROM e", [(6,)]),
    "A9-beside": ({"e": "ext"}, BESIDE, [(5,)]),
    "A10-inner": (
        {"e": "p"},
        "WITH e AS (WITH p AS (SELECT x - 1 AS x FROM e) SELECT * FROM e) SELECT SUM(x) FROM e",
        [(6,)],
    ),
    "A11-unused": (
        {"e": "p"},
        "WITH e AS (SELECT 7 AS x), p AS (SELECT 1 AS x) SELECT SUM(x) FROM e",
        [(7,)],
    ),
    "A12-cross-join": (
        {"e": "p"},
        "WITH e AS (WITH P AS (SELECT 5 AS x) SELECT e.x FROM e CROSS JOIN P) SELECT x FROM e",
        [(1,), (2,), (3,)],
    ),
    "A13-physical-case": ({"e": "E"}, f"{FILTERED} SELECT x FROM e", [(2,), (3,)]),
    "A14-filter": (
        OTHER_IDS,
        "WITH E AS (SELECT * FROM jobs WHERE x > 1) SELECT SUM(e.x) FROM e",
        [(5,)],
    ),
    "A15-aliases": (
        OTHER_IDS,
        "WITH e AS (SELECT 7 AS x) SELECT SUM(a.x) + SUM(b.x) FROM e AS a CROSS JOIN jobs AS b",
        [(27,)],
    ),
    "hidden-inner-alias": (
        QUALIFIED,
        "WITH E AS (SELECT 7 AS x) SELECT SUM(z.x) FROM ((e AS a JOIN f AS b ON a.x < b.y) "
        "AS z JOIN f AS a ON z.x < a.y)",
        [(7,)],
    ),
    "hidden-inner-alias-physical": (
        OTHER_IDS,
        "WITH e AS (SELECT 7 AS x) SELECT SUM(z.x) FROM ((jobs AS a JOIN pay AS b ON a.x < b.y) "
        "AS z JOIN pay AS a ON z.x < a.y)",
        [(6,)],
    ),
    "nested-joins": (
        QUALIFIED,
        "WITH E AS (SELECT 7 AS x) SELECT a.x FROM (e AS a JOIN f AS b ON a.x<b.y "
        "JOIN f AS c ON a.x<c.y)",
        [(7,)],
    ),
    "derived-join": (
        QUALIFIED,
        "WITH E AS (SELECT 7 AS x) SELECT t.x FROM "
        "((SELECT x FROM e) AS c JOIN f AS b ON c.x < b.y) AS t",
        [(7,)],
    ),
    "outer-read": (
        OTHER_IDS,
        "WITH e AS (SELECT 7 AS x) SELECT (SELECT a.x) FROM jobs AS a",
        [(1,), (2,), (3,)],
    ),
    "nearer-read": (
        OTHER_IDS,
        "WITH e AS (SELECT 7 AS x) SELECT (SELECT a.y FROM pay AS a) FROM jobs AS a",
        [(10,), (10,), (10,)],
    ),
    "group-with-derived-operand": (
        QUALIFIED,
        "WITH E AS (SELECT 7 AS x) SELECT c.x FROM ((SELECT x FROM e) AS c JOIN f AS a ON c.x<a.y)",
        [(7,)],
    ),
    "comma-then-join": (
        QUALIFIED,
        "WITH E AS (SELECT 7 AS x) SELECT a.x FROM e AS a, f AS b JOIN f AS c ON c.y=b.y",
        [(7,)],
    ),
    "earlier-join": (
        QUALIFIED,
        "WITH E AS (SELECT 7 AS x) SELECT a.x FROM e AS a LEFT JOIN f AS b ON a.x < b.y "
        "LEFT JOIN (SELECT 7 AS z) AS c ON a.x=c.z",
        [(7,)],
    ),
    "joined-cte": (
        QUALIFIED,
        "WITH E AS (SELECT 7 AS x) SELECT t.x FROM (e AS a JOIN f AS b ON a.x < b.y) AS t",
        [(7,)],
    ),
    "joined-table": (
        OTHER_IDS,
        "WITH e AS (SELECT 7 AS x) SELECT t.x FROM (jobs JOIN pay ON jobs.x < pay.y) AS t",
        [(1,), (2,), (3,)],
    ),
    "joined-without-alias": (
        QUALIFIED,
        "WITH E AS (SELECT 7 AS x) SELECT e.x FROM (e JOIN f ON e.x < f.y)",
        [(7,)],
    ),
    "table-with-schema": (
        OTHER_IDS,
        "WITH e AS (SELECT 7 AS x) SELECT {s}.f.y FROM jobs CROSS JOIN {s}.f",
        [(10,), (10,), (10,)],
    ),
    "earlier-sibling": (
        QUALIFIED,
        'WITH E AS (SELECT 7 AS x), a AS (SELECT "e".* FROM "e") SELECT x FROM a',
        [(7,)],
    ),
    "correlated": (QUALIFIED, "WITH E AS (SELECT 7 AS x) SELECT (SELECT e.x) FROM e", [(7,)]),
    "taken-in-another-case": (
        OTHER_IDS,
        "WITH e AS (SELECT 7 AS x), _CTE_1 AS (SELECT 9 AS x) SELECT x FROM jobs",
        [(1,), (2,), (3,)],
    ),
    "two-case-changes": (
        QUALIFIED,
        "WITH E AS (SELECT 8 AS x), F AS (SELECT 9 AS y) SELECT (SELECT SUM(x) FROM e) + "
        "(SELECT SUM(y) FROM f)",
        [(17,)],
    ),
    "outer-column": (
        QUALIFIED,
        "WITH E AS (SELECT x AS X FROM e) SELECT (SELECT COUNT(*) FROM e WHERE x > 1) "
        "FROM (SELECT 20 AS x) AS t",
        [(2,)],
    ),
    "C1-no-cte": (OTHER_IDS, "SELECT SUM(x) FROM jobs", [(6,)]),
    "C2-distinct": (
        OTHER_IDS,
        "WITH a AS (SELECT * FROM jobs WHERE x > 1) SELECT SUM(x) FROM a",
        [(5,)],
    ),
    "C3-distinct": (
        QUALIFIED,
        "WITH a AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM a",
        [(5,)],
    ),
    "C4-qualified": (QUALIFIED, "WITH E AS (SELECT 7 AS x) SELECT SUM(x) FROM {s}.e", [(6,)]),
    "C5-same-spelling": (
        QUALIFIED,
        "WITH Sel AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM Sel",
        [(5,)],
    ),
    "C6-same-name": (SAME, *FORMS["F1-final-read"]),
    "C7-both": (
        QUALIFIED,
        "WITH a AS (SELECT 7 AS x) SELECT SUM(e.x) + SUM(a.x) FROM e CROSS JOIN a",
        [(27,)],
    ),
}


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
@pytest.mark.parametrize("form", SOURCES)
def test_visible_ctes_and_physical_tables(form: str, engine: str) -> None:
    names, sql, rows = SOURCES[form]
    schema = "pg_temp" if engine == POSTGRES else "main"
    tables = {key: value.format(s=schema) for key, value in names.items()}
    seed = (tables["e"] if len(tables) == 1 else "e", "f")
    assert _rows(engine, sql, tables, schema, seed) == rows


@pytest.mark.parametrize(
    ("sql", "tables", "read"),
    [
        # a CTE named like a table that has a schema, or like that of an entity that is not read
        (
            f"{FILTERED}, p AS (SELECT * FROM e) SELECT x FROM p",
            {"e": "s.p"},
            ["p", "s.p AS e", "e"],
        ),
        (
            f"{FILTERED}, p AS (SELECT * FROM e) SELECT x FROM p",
            {"e": "s.e", "other": "p"},
            ["p", "s.e AS e", "e"],
        ),
        (f'{FILTERED}, "s.e" AS (SELECT 1) SELECT x FROM e', {"e": "s.e"}, ["e", "s.e AS e"]),
        # a table, and no CTE, with such a name, or the entity id with a schema
        (f"{FILTERED} SELECT e.x FROM e JOIN p ON p.x = e.x", {"e": "p"}, ["e", "p", "p AS e"]),
        ("SELECT x FROM other.e", {"e": "s.e"}, ["other.e"]),
    ],
)
def test_other_names_do_not_hold_a_query_back(
    sql: str, tables: dict[str, str], read: list[str]
) -> None:
    assert [table.sql() for table in compare.bind(sql, tables).find_all(exp.Table)] == read


# A name in two cases, a NATURAL JOIN, a column list or a column with no name: every name of an
# entity is its table.
DEPENDS: dict[str, tuple[str, int]] = {
    "T1-alias-two-cases-outer-column": (
        "WITH e AS (SELECT x AS X FROM e) SELECT (SELECT COUNT(*) FROM e WHERE x > 1) "
        "FROM (SELECT 20 AS x) AS t",
        2,
    ),
    "T2-the-same-outer-zero": (
        "WITH e AS (SELECT x AS X FROM e) SELECT (SELECT COUNT(*) FROM e WHERE x > 1) "
        "FROM (SELECT 0 AS x) AS t",
        2,
    ),
    "T3-alias-two-cases": (
        "WITH e AS (SELECT x AS X FROM e) SELECT SUM(x) FROM e",
        6,
    ),
    "T4-alias-in-quotes": (
        'WITH e AS (SELECT x AS "X" FROM e) SELECT SUM(x) FROM e',
        6,
    ),
    "T5-capital-column-outer-column": (
        "WITH g AS (SELECT Id AS id FROM g) SELECT (SELECT COUNT(*) FROM g WHERE Id > 1) "
        "FROM (SELECT 20 AS Id) AS t",
        2,
    ),
    "T6-capital-column": (
        "WITH g AS (SELECT Id AS id FROM g) SELECT SUM(Id) FROM g",
        6,
    ),
    "T7-capital-column-filter": (
        "WITH g AS (SELECT Id AS id FROM g WHERE Id > 1) SELECT SUM(id) FROM g",
        6,
    ),
    "T8-table-alias-two-cases": (
        "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT SUM(T.x) FROM e AS t",
        6,
    ),
    "T9-other-entity-two-cases": (
        "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM e WHERE EXISTS "
        "(SELECT Id AS id FROM g)",
        6,
    ),
    "N1-natural-join-column-list": (
        "WITH e(X) AS (SELECT * FROM e) SELECT COUNT(*) FROM e NATURAL JOIN h",
        2,
    ),
    "L1-column-list": (
        "WITH e(y) AS (SELECT x FROM e WHERE x > 1) SELECT COUNT(*) FROM e",
        3,
    ),
    "N2-natural-join-filter": (
        "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT COUNT(*) FROM e NATURAL JOIN h",
        2,
    ),
    "P1-item-without-a-name": (
        "WITH e AS (SELECT CAST(x AS BIGINT) FROM e) SELECT SUM(x) FROM e",
        6,
    ),
    "P2-item-without-a-name-filter": (
        "WITH e AS (SELECT x + 0 FROM e WHERE x > 1) SELECT COUNT(*) FROM e",
        3,
    ),
    "P3-item-without-a-name-first": (
        "WITH e AS (SELECT x + 0 FROM e WHERE x > 2 UNION ALL SELECT x AS x FROM e WHERE "
        "x > 2) SELECT COUNT(*) FROM e",
        3,
    ),
}
# Forms beside those that hold none of these: the CTE is read.
SETTLED: dict[str, tuple[str, int]] = {
    "S1-one-case-outer-column": (
        "WITH e AS (SELECT x AS x FROM e) SELECT (SELECT COUNT(*) FROM e WHERE x > 1) "
        "FROM (SELECT 20 AS x) AS t",
        2,
    ),
    "S2-other-alias-outer-column": (
        "WITH e AS (SELECT x AS y FROM e) SELECT (SELECT COUNT(*) FROM e WHERE x > 1) "
        "FROM (SELECT 20 AS x) AS t",
        3,
    ),
    "S3-capital-column-one-case": (
        "WITH g AS (SELECT * FROM g WHERE Id > 1) SELECT SUM(Id) FROM g",
        5,
    ),
    "S4-function-two-cases": (
        "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT sum(x) + SUM(x) FROM e",
        10,
    ),
    "S5-text-two-cases": (
        "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM e WHERE 'X' <> 'x'",
        5,
    ),
    "S6-keyword-two-cases": (
        "with e as (SELECT * FROM e WHERE x > 1) select SUM(x) from e",
        5,
    ),
    "S7-alias-names-the-item": (
        "WITH e AS (SELECT x + 1 AS y FROM e WHERE x > 1) SELECT SUM(y) FROM e",
        7,
    ),
    "S8-column-with-its-table": (
        "WITH e AS (SELECT e.x FROM e WHERE x > 1) SELECT SUM(x) FROM e",
        5,
    ),
    "S9-item-without-a-name-later": (
        "WITH e AS (SELECT x AS x FROM e WHERE x > 2 UNION ALL SELECT x + 0 FROM e WHERE "
        "x > 2) SELECT COUNT(*) FROM e",
        2,
    ),
    "S10-letters-outside-a-to-z": (
        "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) AS \u00e9, "
        "COUNT(*) AS \u00c9 FROM e",
        5,
    ),
    "S11-quotes-alone": (
        'WITH e AS (SELECT * FROM e WHERE "x" > 1) SELECT SUM(x) FROM e',
        5,
    ),
    "Q1-one-cte": (
        "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM e",
        5,
    ),
    "Q2-two-entities": (
        "WITH e AS (SELECT * FROM e WHERE x > 1), h AS (SELECT * FROM h WHERE x > 1) SELECT"
        " SUM(e.x) + SUM(h.x) FROM e, h",
        22,
    ),
    "Q3-two-of-another-name": (
        "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM e WHERE x IN (WITH a AS"
        " (SELECT 1 AS x) SELECT x FROM a) OR x IN (WITH a AS (SELECT 3 AS x) SELECT x FROM"
        " a)",
        3,
    ),
    "Q4-cte-and-a-read-of-h": (
        "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT COUNT(*) FROM e JOIN h USING (x)",
        1,
    ),
    "Q5-word-in-a-text-value": (
        "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT COUNT(*) FROM e WHERE 'DELETE FROM "
        "e' <> 'x'",
        2,
    ),
}
# PostgreSQL reads the names of the run in quotes, so these end as an error there.
NOT_FOUND = {
    "T7-capital-column-filter": 'column "id" does not exist',
    "T8-table-alias-two-cases": 'missing FROM-clause entry for table "T"',
}
APART = {entity: f"{SCHEMA}.t_{entity}" for entity in "efgh"}


def _every_name_bound(sql: str, tables: dict[str, str]) -> str:
    """The query with each table of ``tables`` written out by hand."""

    def written(found: re.Match[str]) -> str:
        word, entity, alias = found.groups()
        return f"{word} {tables[entity]}{alias or f' AS {entity}'}"

    text = re.sub(r"\b(FROM|JOIN) ([efgh])\b(?!\.)( AS \w+)?", written, sql)
    return compare.render(sqlglot.parse_one(text), "duckdb")


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
@pytest.mark.parametrize("form", DEPENDS)
def test_a_query_whose_columns_depend_on_the_engine_reads_the_table(form: str, engine: str) -> None:
    sql, value = DEPENDS[form]
    assert compare.render(compare.bind(sql, APART), "duckdb") == _every_name_bound(sql, APART)
    if engine == POSTGRES and form in NOT_FOUND:
        with pytest.raises(psycopg.Error, match=NOT_FOUND[form]):
            _rows(engine, sql, APART)
        return
    assert _rows(engine, sql, APART) == [(value,)]


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
@pytest.mark.parametrize("form", SETTLED)
def test_a_query_beside_those_forms_reads_its_cte(form: str, engine: str) -> None:
    sql, value = SETTLED[form]
    assert _rows(engine, sql, APART)[0][0] == value


PARTS = (
    "WITH e AS (SELECT 7 AS x) SELECT x FROM {e} UNION ALL "
    "(WITH e AS (SELECT 9 AS x) SELECT x FROM {e})"
)
# Two CTEs with the name of one entity, or a statement that writes: the query, its text with every
# name of an entity as its table, and the number the run of a query returns.
WHOLE: dict[str, tuple[str, str, int | None]] = {
    "Y1-with-in-own-body": (
        "WITH e AS (WITH e AS (SELECT * FROM e WHERE x > 1) SELECT x FROM e) SELECT SUM(x) FROM e",
        "WITH e AS (WITH e AS (SELECT * FROM s.e AS e WHERE x > 1) SELECT x FROM s.e AS e) "
        "SELECT SUM(x) FROM s.e AS e",
        6,
    ),
    "Y2-inner-and-union": (
        "WITH e AS (WITH e AS (SELECT x FROM e) SELECT 1 AS x UNION SELECT x FROM e) SELECT"
        " SUM(x) FROM e",
        "WITH e AS (WITH e AS (SELECT x FROM s.e AS e) SELECT 1 AS x UNION SELECT x FROM "
        "s.e AS e) SELECT SUM(x) FROM s.e AS e",
        6,
    ),
    "Y3-the-same-recursive": (
        "WITH RECURSIVE e AS (WITH e AS (SELECT x FROM h) SELECT 1 AS x UNION SELECT x FROM"
        " e) SELECT SUM(x) FROM e",
        "WITH RECURSIVE e AS (WITH e AS (SELECT x FROM s.h AS h) SELECT 1 AS x UNION SELECT"
        " x FROM s.e AS e) SELECT SUM(x) FROM s.e AS e",
        6,
    ),
    "Y4-defined-later-between": (
        "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM (WITH a AS (SELECT x FROM e), e AS "
        "(SELECT 9 AS x) SELECT x FROM a) AS q",
        "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM (WITH a AS (SELECT x FROM s.e AS e), "
        "e AS (SELECT 9 AS x) SELECT x FROM a) AS q",
        6,
    ),
    "Y5-the-same-recursive": (
        "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM (WITH RECURSIVE a AS (SELECT x FROM "
        "e), e AS (SELECT 9 AS x) SELECT x FROM a) AS q",
        "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM (WITH RECURSIVE a AS (SELECT x FROM "
        "s.e AS e), e AS (SELECT 9 AS x) SELECT x FROM a) AS q",
        6,
    ),
    "Y6-two-subqueries": (
        "SELECT (WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM e) + (WITH e AS (SELECT 9 AS "
        "x) SELECT SUM(x) FROM e)",
        "SELECT (WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM s.e AS e) + (WITH e AS "
        "(SELECT 9 AS x) SELECT SUM(x) FROM s.e AS e)",
        12,
    ),
    "Y7-in-quotes": (
        'WITH "e" AS (SELECT 7 AS x) SELECT SUM(x) FROM (WITH e AS (SELECT 9 AS x) SELECT x'
        " FROM e) AS q",
        'WITH "e" AS (SELECT 7 AS x) SELECT SUM(x) FROM (WITH e AS (SELECT 9 AS x) SELECT x'
        " FROM s.e AS e) AS q",
        6,
    ),
    "Y8-pair-not-read": (
        "WITH e AS (SELECT 7 AS x), h AS (SELECT * FROM h WHERE x > 1) SELECT SUM(x) FROM h"
        " WHERE EXISTS (WITH e AS (SELECT 9 AS x) SELECT 1)",
        "WITH e AS (SELECT 7 AS x), h AS (SELECT * FROM s.h AS h WHERE x > 1) SELECT SUM(x)"
        " FROM s.h AS h WHERE EXISTS(WITH e AS (SELECT 9 AS x) SELECT 1)",
        7,
    ),
    "Y9-pair-of-another-entity": (
        "WITH e AS (SELECT * FROM e WHERE x > 1) SELECT SUM(x) FROM e WHERE x IN (WITH h AS"
        " (SELECT 1 AS x) SELECT x FROM h) OR x IN (WITH h AS (SELECT 2 AS x) SELECT x FROM"
        " h)",
        "WITH e AS (SELECT * FROM s.e AS e WHERE x > 1) SELECT SUM(x) FROM s.e AS e WHERE x"
        " IN (WITH h AS (SELECT 1 AS x) SELECT x FROM s.h AS h) OR x IN (WITH h AS (SELECT "
        "2 AS x) SELECT x FROM s.h AS h)",
        3,
    ),
    "X1-delete": (
        "WITH e AS (SELECT 2 AS x) DELETE FROM e WHERE x IN (SELECT x FROM e) RETURNING x",
        "WITH e AS (SELECT 2 AS x) DELETE FROM s.e AS e WHERE x IN (SELECT x FROM s.e AS e)"
        " RETURNING x",
        None,
    ),
    "X2-update": (
        "WITH e AS (SELECT 2 AS x) UPDATE e SET x = x WHERE x IN (SELECT x FROM e) RETURNING x",
        "WITH e AS (SELECT 2 AS x) UPDATE s.e AS e SET x = x WHERE x IN (SELECT x FROM s.e "
        "AS e) RETURNING x",
        None,
    ),
    "X3-insert": (
        "WITH e AS (SELECT 2 AS x) INSERT INTO e SELECT x FROM e WHERE x > 5 RETURNING x",
        "WITH e AS (SELECT 2 AS x) INSERT INTO s.e AS e SELECT x FROM s.e AS e WHERE x > 5 "
        "RETURNING x",
        None,
    ),
    "X4-delete-in-a-cte": (
        "WITH e AS (DELETE FROM e WHERE x > 5 RETURNING x) SELECT COUNT(*) FROM e",
        "WITH e AS (DELETE FROM s.e AS e WHERE x > 5 RETURNING x) SELECT COUNT(*) FROM s.e AS e",
        None,
    ),
    "X5-select-into": (
        "WITH e AS (SELECT 2 AS x) SELECT x INTO e FROM e",
        "CREATE TABLE s.e AS e AS WITH e AS (SELECT 2 AS x) SELECT x FROM s.e AS e",
        None,
    ),
    "three-ctes": (
        "WITH e AS (WITH e AS (WITH e AS (SELECT * FROM e WHERE x > 1) SELECT x FROM e) "
        "SELECT x FROM e) SELECT SUM(x) FROM e",
        "WITH e AS (WITH e AS (WITH e AS (SELECT * FROM s.e AS e WHERE x > 1) "
        "SELECT x FROM s.e AS e) SELECT x FROM s.e AS e) SELECT SUM(x) FROM s.e AS e",
        6,
    ),
    "one-in-each-part": (
        f"SELECT SUM(x) FROM ({PARTS.format(e='e')}) AS q",
        f"SELECT SUM(x) FROM ({PARTS.format(e='s.e AS e')}) AS q",
        12,
    ),
    "two-in-one-with": (
        "WITH e AS (SELECT 7 AS x), e AS (SELECT 9 AS x) SELECT SUM(x) FROM e",
        "WITH e AS (SELECT 7 AS x), e AS (SELECT 9 AS x) SELECT SUM(x) FROM s.e AS e",
        None,
    ),
    "merge": (
        "WITH e AS (SELECT 2 AS x) MERGE INTO e USING h ON e.x = h.x WHEN MATCHED THEN DELETE",
        "WITH e AS (SELECT 2 AS x) MERGE INTO s.e AS e USING s.h AS h ON e.x = h.x "
        "WHEN MATCHED THEN DELETE",
        None,
    ),
    "merge-update-insert": (
        "WITH e AS (SELECT 2 AS x) MERGE INTO e USING h ON e.x = h.x WHEN MATCHED THEN "
        "UPDATE SET x = h.x WHEN NOT MATCHED THEN INSERT (x) VALUES (h.x)",
        "WITH e AS (SELECT 2 AS x) MERGE INTO s.e AS e USING s.h AS h ON e.x = h.x WHEN MATCHED "
        "THEN UPDATE SET x = h.x WHEN NOT MATCHED THEN INSERT (x) VALUES (h.x)",
        None,
    ),
    "insert-around-a-query": (
        "INSERT INTO e WITH e AS (SELECT 2 AS x) SELECT x FROM e",
        "INSERT INTO s.e AS e WITH e AS (SELECT 2 AS x) SELECT x FROM s.e AS e",
        None,
    ),
    "update-around-a-query": (
        "UPDATE h SET x = (WITH e AS (SELECT * FROM e WHERE x > 1) SELECT MAX(x) FROM e)",
        "UPDATE s.h AS h SET x = (WITH e AS (SELECT * FROM s.e AS e WHERE x > 1) SELECT "
        "MAX(x) FROM s.e AS e)",
        None,
    ),
}


@pytest.mark.parametrize("form", WHOLE)
def test_the_text_with_two_ctes_of_one_entity_or_that_writes(form: str) -> None:
    sql, text, _ = WHOLE[form]
    assert compare.bind(sql, {"e": "s.e", "h": "s.h"}).sql() == text


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
@pytest.mark.parametrize("form", [form for form, (_, _, value) in WHOLE.items() if value])
def test_a_query_with_two_ctes_of_one_entity_reads_the_table(form: str, engine: str) -> None:
    sql, _, value = WHOLE[form]
    if engine == SQLITE and form == "one-in-each-part":
        with pytest.raises(sqlite3.OperationalError, match="syntax error"):
            _rows(engine, sql, APART)
        return
    assert _rows(engine, sql, APART) == [(value,)]


@pytest.mark.parametrize(
    "last",
    ["DELETE FROM e", "WITH e AS (SELECT 2 AS x) SELECT x FROM e"],
    ids=["writes", "second-cte"],
)
def test_each_statement_of_a_text_counts(last: str) -> None:
    bound = compare.bind(f"WITH e AS (SELECT 1 AS x) SELECT x FROM e; {last}", {"e": "s.e"})
    assert [table.sql() for table in bound.find_all(exp.Table)] == ["s.e AS e"] * 2


def test_a_query_that_locks_its_rows_does_not_write() -> None:
    bound = compare.bind(f"{FILTERED} SELECT x FROM e FOR UPDATE", {"e": "s.e"})
    assert sorted(table.sql() for table in bound.find_all(exp.Table)) == ["e", "s.e AS e"]


# "{c}" is the name of the CTE. What an engine does with it does not depend on that name.
ANY_NAME = {
    "A-no-name-in-an-earlier-cte": "WITH a AS (SELECT CAST(x AS BIGINT) FROM e), "
    "{c} AS (SELECT * FROM a) SELECT SUM(x) FROM {c}",
    "B-no-name-in-a-subquery": "WITH {c} AS (SELECT * FROM (SELECT CAST(x AS BIGINT) FROM e) AS q) "
    "SELECT COUNT(*) FROM {c} WHERE x > 1",
    "C-computed-column": "WITH {c} AS (SELECT COALESCE(x, 0) AS x FROM e) "
    "SELECT COUNT(*) FROM {c} WHERE x = '2'",
    "F-computed-column-filter": "WITH {c} AS (SELECT COALESCE(x, 0) AS x FROM e WHERE x > 2) "
    "SELECT COUNT(*) FROM {c} WHERE x = '2'",
    "D-full-join": "WITH {c} AS (SELECT x FROM e FULL JOIN h USING (x)) "
    "SELECT COUNT(*) FROM {c} WHERE x = '2'",
    "G-word-after-the-name": "WITH {c} AS (SELECT * FROM e) "
    "SELECT COUNT(*) FROM {c} ANTI JOIN h USING (x)",
    "H-division": "WITH {c} AS (SELECT x FROM e WHERE x / 4 = 0) SELECT COUNT(*) FROM {c}",
    "V-values": "WITH {c} AS (VALUES (1), (2), (3)) SELECT SUM(x) FROM {c}",
}


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
@pytest.mark.parametrize("form", ANY_NAME)
def test_a_cte_is_read_as_one_of_any_other_name(form: str, engine: str) -> None:
    def outcome(name: str) -> list[tuple[Any, ...]] | str:
        try:
            return _rows(engine, ANY_NAME[form].format(c=name), APART)
        except (sqlite3.Error, duckdb.Error, psycopg.Error) as error:
            return type(error).__name__

    assert outcome("e") == outcome("z")


@pytest.mark.parametrize(
    ("form", "text"),
    [
        (
            "T1-alias-two-cases-outer-column",
            'WITH "e" AS (SELECT "x" AS "X" FROM "s"."e" AS "e") SELECT (SELECT COUNT(*) FROM '
            '"s"."e" AS "e" WHERE "x" > 1) FROM (SELECT 20 AS "x") AS "t"',
        ),
        (
            "N1-natural-join-column-list",
            'WITH "e"("X") AS (SELECT * FROM "s"."e" AS "e") SELECT COUNT(*) FROM "s"."e" AS "e" '
            'NATURAL JOIN "s"."h" AS "h"',
        ),
        (
            "P1-item-without-a-name",
            'WITH "e" AS (SELECT CAST("x" AS INTEGER) FROM "s"."e" AS "e") SELECT SUM("x") FROM '
            '"s"."e" AS "e"',
        ),
    ],
)
def test_the_text_of_a_query_that_is_bound_whole(form: str, text: str) -> None:
    tree = compare.bind(DEPENDS[form][0], {"e": "s.e", "h": "s.h"})
    assert compare.render(tree, "sqlite") == text


@pytest.mark.parametrize(
    "sql",
    [
        # one name in two cases, whatever it names
        f"{FILTERED} SELECT SUM(x) OVER W FROM e WINDOW w AS (ORDER BY x)",
        f"{FILTERED} SELECT SUM(x) AS 'X' FROM e",
        f'{FILTERED} SELECT SUM(x) AS "X" FROM e',
        f"{FILTERED} SELECT SUM(e.x) FROM e JOIN h USING (X)",
        f"{FILTERED} SELECT /*+ BROADCAST(E) */ x FROM e",
        f"{FILTERED} SELECT x FROM e JOIN E AS o ON o.x = e.x",
        f"{FILTERED} SELECT x FROM e JOIN other.E AS o ON o.x = e.x",
        f"{FILTERED} SELECT x FROM e JOIN S.a AS o ON TRUE JOIN s.b AS p ON TRUE",
        f"{FILTERED}, a(b) AS (SELECT 1) SELECT x AS B FROM e",
        # a NATURAL JOIN at any place
        f"{FILTERED} SELECT x FROM e WHERE EXISTS (SELECT 1 FROM f NATURAL LEFT JOIN h)",
        # an item of the first select that has no name of its own
        "WITH e AS ((SELECT x + 1 FROM e)) SELECT COUNT(*) FROM e",
        "WITH e AS (SELECT (x) FROM e) SELECT COUNT(*) FROM e",
        "WITH e AS (SELECT x, 7 FROM e) SELECT COUNT(*) FROM e",
        "WITH e AS (SELECT (SELECT x) FROM e) SELECT COUNT(*) FROM e",
        "WITH e AS (SELECT COUNT(*) FROM e) SELECT COUNT(*) FROM e",
        "WITH e AS (SELECT SUM(x) OVER w FROM e WINDOW w AS (ORDER BY x)) SELECT 1 FROM e",
        "WITH e AS ((SELECT x + 1 FROM e INTERSECT SELECT x FROM e) UNION SELECT x FROM e) "
        "SELECT COUNT(*) FROM e",
        # the CTE of the entity stands in a subquery
        "SELECT x FROM (WITH e AS (SELECT x + 1 FROM e) SELECT 1 AS x FROM e) AS s",
    ],
)
def test_a_name_that_depends_on_the_engine_holds_the_query_back(sql: str) -> None:
    tables = {entity: f"s.{entity}" for entity in "efh"}
    assert compare.render(compare.bind(sql, tables), "duckdb") == _every_name_bound(sql, tables)


@pytest.mark.parametrize(
    ("sql", "value"),
    [
        (f"{FILTERED} SELECT COUNT(*) FROM e JOIN h USING (x)", 1),
        (
            "WITH a AS (SELECT x + 1 FROM e), e AS (SELECT x FROM e WHERE x > 1) "
            "SELECT COUNT(*) FROM e",
            2,
        ),
        ("WITH a(y) AS (SELECT 1), e AS (SELECT x FROM e WHERE x > 1) SELECT SUM(x) FROM e", 5),
        ("WITH e AS (SELECT DISTINCT x FROM e WHERE x > 1) SELECT SUM(x) FROM e", 5),
        ("WITH e AS (SELECT e.* FROM e WHERE x > 1) SELECT SUM(x) FROM e", 5),
    ],
)
def test_what_does_not_hold_a_query_back_on_duckdb(sql: str, value: int) -> None:
    assert _rows(DUCKDB, sql, APART) == [(value,)]


@pytest.mark.parametrize(
    "sql",
    [
        "WITH e AS (SELECT * FROM E WHERE x > 1) SELECT SUM(x) FROM e",
        "WITH E AS (SELECT 7 AS x) SELECT E.x FROM e",
        "WITH E AS (SELECT 7 AS x) SELECT e.x FROM e AS a",
        "WITH E AS (SELECT 7 AS x) SELECT x FROM e AS a JOIN f AS a ON TRUE",
        "WITH E AS (SELECT 7 AS x) SELECT a.x FROM e AS a LEFT JOIN f AS b ON c.z>0 "
        "LEFT JOIN (SELECT 7 AS z) AS c ON a.x=c.z",
        "WITH E AS (SELECT 7 AS x) SELECT a.x FROM e AS a JOIN (SELECT b.x) AS b ON TRUE",
        "WITH E AS (SELECT 7 AS x) SELECT a.x FROM (SELECT x FROM e AS a)",
        "WITH E AS (SELECT 7 AS x) SELECT a.x FROM e AS a, s.f AS b JOIN f AS c ON c.y>a.x",
        "WITH E AS (SELECT 7 AS x) SELECT missing.f.y FROM e CROSS JOIN f",
        "WITH E AS (SELECT 7 AS x) SELECT z.x FROM (s.f AS b JOIN e AS a ON q.x < b.y) AS z",
        "WITH E AS (SELECT 7 AS x) SELECT e.x FROM e AS b UNION ALL SELECT 1 ORDER BY e.x",
        "WITH E AS (SELECT 7 AS x) SELECT a.x FROM e AS a JOIN f AS a ON TRUE",
        "WITH E AS (SELECT 7 AS e) SELECT e FROM e",
        "WITH E AS (SELECT 7 AS x) SELECT x FROM e JOIN f AS e ON TRUE",
        "WITH E AS (SELECT 7 AS x) SELECT x FROM e NATURAL JOIN f",
        "WITH E AS (SELECT 7) SELECT COUNT(*) FROM e",
        "WITH E(x) AS (SELECT * FROM e) SELECT x FROM e",
        "WITH RECURSIVE E AS (SELECT x FROM e UNION SELECT 7) SELECT x FROM e",
        "WITH E AS (SELECT 7 AS x) DELETE FROM e",
        "WITH E AS (SELECT 7 AS x) SELECT x FROM e; SELECT 1",
    ],
)
def test_a_case_change_does_not_lift_another_guard(sql: str) -> None:
    tables = {"e": "s.e", "f": "s.f"}
    assert compare.render(compare.bind(sql, tables), "duckdb") == _every_name_bound(sql, tables)


@pytest.mark.parametrize(
    ("sql", "tables"),
    [
        ('WITH Sel AS (SELECT 7 AS x) SELECT "".x FROM sel AS ""', {}),
        (
            'WITH e AS (SELECT 7 AS x) SELECT "".x FROM e AS "" WHERE EXISTS (SELECT 1 FROM jobs)',
            OTHER_IDS,
        ),
    ],
)
def test_sqlite_keeps_an_explicit_empty_alias(sql: str, tables: dict[str, str]) -> None:
    assert _rows(SQLITE, sql, tables, "main", ("e", "f")) == [(7,)]


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB])
@pytest.mark.parametrize(
    ("right", "rows"),
    [("1", [(1,), (1,), (2,), (3,)]), ("e.x FROM e", [(1,), (1,), (2,), (2,), (3,), (3,)])],
)
def test_a_set_result_hides_the_sources_of_its_arms(
    engine: str, right: str, rows: list[tuple[int]]
) -> None:
    sql = f"WITH E AS (SELECT 7 AS x) SELECT e.x FROM e UNION ALL SELECT {right} ORDER BY e.x"
    assert _rows(engine, sql, APART) == rows


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB])
def test_repeated_reads_without_a_qualifier(engine: str) -> None:
    sql = "WITH E AS (SELECT 7 AS x) SELECT COUNT(*) FROM e CROSS JOIN e"
    assert _rows(engine, sql, APART) == [(1,)]


@pytest.mark.parametrize(
    ("body", "total"),
    [
        ("SELECT e.x", 6),
        ("SELECT e.x UNION ALL SELECT 1", 12),
        ("WITH t AS (SELECT e.x) SELECT * FROM t", 6),
    ],
)
def test_an_implicit_lateral_join_on_duckdb(body: str, total: int) -> None:
    sql = f"WITH E AS (SELECT 7 AS x) SELECT SUM(e.x) FROM e CROSS JOIN ({body}) AS b"
    assert _rows(DUCKDB, sql, APART) == [(total,)]


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB])
def test_matched_alias_after_parentheses(engine: str) -> None:
    sql = "WITH E AS (SELECT 7 AS x) SELECT SUM(e.x) FROM (e) AS e"
    assert _rows(engine, sql, APART) == [(7,)]


@pytest.mark.parametrize("join", ["JOIN", "LEFT JOIN"])
def test_a_later_join_is_still_later_inside_parentheses(join: str) -> None:
    sql = (
        f"WITH E AS (SELECT 7 AS x) SELECT a.x FROM (e AS a {join} f AS b ON c.y>0 "
        f"{join} f AS c ON a.x<c.y)"
    )
    bound = compare.bind(sql, {"e": "s.e", "f": "s.f"})
    original = sql.replace("(e AS a", "(s.e AS a").replace("JOIN f", "JOIN s.f")
    assert bound.sql() == sqlglot.parse_one(original).sql()


@pytest.mark.parametrize("qualifier", ["a", "missing"])
def test_a_derived_table_hides_the_sources_of_its_body(qualifier: str) -> None:
    sql = (
        "WITH E AS (SELECT 7 AS x) SELECT t.x FROM "
        f"((SELECT a.x FROM e AS a) AS c JOIN f AS b ON c.x < {qualifier}.y) AS t"
    )
    tables = {"e": "s.e", "f": "s.f"}
    assert compare.render(compare.bind(sql, tables), "duckdb") == _every_name_bound(sql, tables)


@pytest.mark.parametrize(
    "expression", ["TRANSLATE('x', 'x', 'y')", "OVERLAY('ab' PLACING 'x' FROM 2)"]
)
def test_from_in_a_function_is_no_table(expression: str) -> None:
    tree = compare.bind(f"WITH E AS (SELECT 7 AS x) SELECT {expression} FROM e", APART)
    assert [table.db for table in tree.find_all(exp.Table)] == [""]


def test_a_long_filter_does_not_need_another_scope_for_each_condition() -> None:
    sql = "WITH E AS (SELECT 7 AS x) SELECT x FROM e WHERE " + " AND ".join(["e.x > 1"] * 1600)
    tree = compare.bind(sql, APART)
    assert [table.db for table in tree.find_all(exp.Table)] == [""]


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB])
def test_an_unnamed_subquery_keeps_its_own_aliases(engine: str) -> None:
    sql = "WITH E AS (SELECT 7 AS x) SELECT a.y FROM (SELECT x FROM e AS a) CROSS JOIN f AS a"
    assert _rows(engine, sql, APART) == [(10,)]


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB])
@pytest.mark.parametrize(("name", "expected"), [("missing", 6), ("b", 7)])
def test_even_an_unused_join_needs_clear_names(engine: str, name: str, expected: int) -> None:
    sql = (
        "WITH E AS (SELECT 7 AS x), unused AS (SELECT t.x FROM "
        f"((SELECT 1 AS x) AS c JOIN f AS b ON c.x < {name}.y) AS t) SELECT SUM(x) FROM e"
    )
    assert _rows(engine, sql, APART) == [(expected,)]


def test_two_entity_ids_in_different_cases_leave_the_binding_alone() -> None:
    sql = FORMS["C5-other-case"][0]
    tables = {"e": "s.one", "E": "s.two"}
    assert compare.render(compare.bind(sql, tables), "duckdb") == _every_name_bound(sql, tables)


@pytest.mark.parametrize(
    "sql",
    [
        "WITH p(x) AS (SELECT 7) SELECT x FROM e",
        "WITH p AS (SELECT 7 AS x) SELECT E.x FROM e",
        "WITH p AS (SELECT 7 AS x) SELECT x FROM e NATURAL JOIN f",
        "WITH p AS (SELECT 7 AS x) SELECT x FROM e WHERE x IN (SELECT x FROM e AS E)",
    ],
)
def test_a_physical_name_does_not_lift_another_guard(sql: str) -> None:
    tables = {"e": "p", "f": "s.f"}
    assert compare.render(compare.bind(sql, tables), "duckdb") == _every_name_bound(sql, tables)


@pytest.mark.parametrize(
    "sql",
    [
        f'{FILTERED} SELECT x + @"X" FROM e',
        f'{FILTERED} SELECT "MyFn"(x) + "MYFN"(x) FROM e',
        "WITH e AS (SELECT x AS (a, b) FROM e) SELECT a FROM e",
        "WITH e AS ((VALUES (1), (2))) SELECT 1 FROM e",
    ],
)
def test_what_is_no_name_or_has_an_alias_does_not_hold_it_back(sql: str) -> None:
    assert "e" in [table.sql() for table in compare.bind(sql, {"e": "s.e"}).find_all(exp.Table)]


@pytest.mark.parametrize("word", ["LEFT", "INNER"])
def test_a_union_with_another_word_does_not_recurse(word: str) -> None:
    sql = f"WITH RECURSIVE e AS (SELECT 1 AS x {word} UNION ALL SELECT x FROM e) SELECT x FROM e"
    found = [table.sql() for table in compare.bind(sql, {"e": "s.e"}).find_all(exp.Table)]
    assert found == ["e", "s.e AS e"]


def test_a_name_in_a_place_that_is_not_read_is_the_entity() -> None:
    sql = (
        "WITH RECURSIVE e AS (SELECT 1 AS x UNION ALL SELECT x + 1 FROM e WHERE x < 5) "
        "CYCLE x SET z TO (SELECT x FROM e) DEFAULT 0 USING p SELECT * FROM e"
    )
    assert compare.bind(sql, {"e": "s.e"}).sql() == sql.replace("FROM e", "FROM s.e AS e")


@pytest.mark.skipif(not PG_DSN, reason="FACT_PG_DSN is not set")
@pytest.mark.parametrize("turned", [False, True], ids=["reference", "consumer"])
@pytest.mark.parametrize(("column", "alias"), [("x", "X"), ("Id", "id")], ids=["T1", "T5"])
def test_an_outer_column_does_not_change_the_outcome_on_postgres(
    tmp_path: Path, column: str, alias: str, turned: bool
) -> None:
    """The query with an outer column of the same name, on each side of the comparison. Its answer
    is 2; it would be 3 if the filter read the outer column."""
    query = (
        f"WITH employment AS (SELECT {column} AS {alias} FROM employment) "
        f"SELECT (SELECT COUNT(*) FROM employment WHERE {column} > 1) AS n "
        f"FROM (SELECT 20 AS {column}) AS t"
    )
    root, _ = _model(tmp_path)
    schema = f"case_{os.getpid()}"
    entity = root / "physical" / "entities" / "employment.yaml"
    text = entity.read_text(encoding="utf-8")
    assert "physical_name: employment\n" in text
    text = text.replace("physical_name: employment\n", f"physical_name: {schema}.job_counts\n")
    entity.write_text(text, encoding="utf-8")
    corpus = root / "semantic" / "employment" / "corpus"
    item = json.loads((corpus / "total-2024.yaml").read_text(encoding="utf-8"))
    for path in corpus.iterdir():
        path.unlink()
    outcomes = {}
    with psycopg.connect(PG_DSN or "", autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f'CREATE TABLE {schema}.job_counts ("{column}" INTEGER)')
            conn.execute(f"INSERT INTO {schema}.job_counts VALUES (1), (2), (3)")
            for number, condition in ((2, f" WHERE {column} > 1"), (3, "")):
                other = f"SELECT COUNT(*) AS n FROM employment{condition}"
                sides = (query, other) if turned else (other, query)
                item["reference"] = sides[1]
                (corpus / "total-2024.yaml").write_text(json.dumps(item), encoding="utf-8")
                (root / "consumers" / "right" / "compile.py").write_text(
                    f"def compile(request, layer):\n    return {sides[0]!r}\n", encoding="utf-8"
                )
                result = harness.run(
                    root,
                    load_model(root),
                    "employment",
                    url=PG_DSN or "",
                    source="stats-db",
                    dialect="postgres",
                    ran_on=DAY,
                )
                tables = {"employment": f"{schema}.job_counts"}
                asked = compare.count_query(*(compare.bind(side, tables) for side in sides))
                differ = conn.execute(compare.render(asked, "postgres")).fetchone()
                outcomes[number] = (_outcomes(result)["total-2024"], differ)
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")
    assert outcomes == {2: ("pass", (1, 1, 0, 0)), 3: ("fail", (1, 1, 1, 1))}


def _with_a_filter_in_the_cte(tmp_path: Path) -> tuple[Path, str]:
    """The toy model, its table named otherwise than the entity, and one reference that filters
    the entity in a CTE of the same name."""
    root, url = _model(tmp_path)
    entity = root / "physical" / "entities" / "employment.yaml"
    text = entity.read_text(encoding="utf-8")
    assert "physical_name: employment\n" in text
    text = text.replace("physical_name: employment\n", "physical_name: job_counts\n")
    entity.write_text(text, encoding="utf-8")
    with sqlite3.connect(tmp_path / "stats.db") as conn:
        conn.execute("ALTER TABLE employment RENAME TO job_counts")
    path = root / "semantic" / "employment" / "corpus" / "total-2024.yaml"
    item = json.loads(path.read_text(encoding="utf-8"))
    filtered = "WITH employment AS (SELECT * FROM employment WHERE industry_code = 'I1') "
    item["reference"] = filtered + TOTAL.format(year=2024)
    path.write_text(json.dumps(item), encoding="utf-8")
    return root, url


@pytest.mark.skipif(shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed")
def test_the_script_asks_the_same_query_as_the_local_run(tmp_path: Path) -> None:
    root, url = _with_a_filter_in_the_cte(tmp_path)
    asked = {
        "count-2025": "pass",
        "filter-a1": "pass",
        "total-2024": "fail",
        "total-2025": "pass",
    }
    assert _outcomes(_run(root, url)) == asked
    script = tmp_path / "eq.sh"
    script.write_text(
        harness.script(root, load_model(root), "employment", "sqlite"), encoding="utf-8"
    )
    env = {**os.environ, "SQLITE_DB": str(tmp_path / "stats.db")}
    done = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=True
    )
    results = tmp_path / "results.jsonl"
    results.write_text(done.stdout, encoding="utf-8")
    owner = harness.from_results(
        root,
        load_model(root),
        "employment",
        results,
        source="stats-db",
        dialect="sqlite",
        ran_on=DAY,
    )
    assert _outcomes(owner) == asked


@pytest.mark.skipif(shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed")
def test_other_case_filter_in_chinook_and_its_script(tmp_path: Path) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(Path(__file__).resolve().parents[2] / "examples/chinook", root)
    db = tmp_path / "chinook.db"
    subprocess.run([sys.executable, str(root / "seed/seed.py"), "sqlite", str(db)], check=True)
    layer = "customer-purchases"
    item = "tracks-by-country-2024q3"
    path = root / "semantic" / layer / "corpus" / f"25-{item}.yaml"
    prefix = "WITH Invoice_Line AS (SELECT * FROM invoice_line WHERE InvoiceLineId % 2 = 0) "
    text = path.read_text(encoding="utf-8").replace(
        "reference: SELECT", f"reference: {prefix}SELECT"
    )
    path.write_text(text, encoding="utf-8")
    model = load_model(root)
    run = {"source": "chinook-sqlite", "dialect": "sqlite", "ran_on": DAY}
    local = harness.run(root, model, layer, url=f"sqlite:///{db}", **run)
    script = harness.script(root, model, layer, "sqlite")
    done = subprocess.run(
        ["bash"],
        input=script,
        env={**os.environ, "SQLITE_DB": str(db)},
        capture_output=True,
        text=True,
        check=True,
    )
    results = tmp_path / "results.jsonl"
    results.write_text(done.stdout, encoding="utf-8")
    owner = harness.from_results(root, model, layer, results, **run)
    assert [_outcomes(result)[item] for result in (local, owner)] == ["fail", "fail"]


UPPER = "WITH E AS (SELECT 7 AS x) "
PHYSICAL = "WITH e AS (SELECT 7 AS x) "


def _read(engine: str, sql: str, tables: dict[str, str]) -> list[tuple[Any, ...]]:
    schema = "pg_temp" if engine == POSTGRES else "main"
    names = {k: v.format(s=schema) for k, v in tables.items()}
    return _rows(engine, sql, names, schema, ("e", "f"))


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
@pytest.mark.parametrize("alias", ["", " AS j"])
@pytest.mark.parametrize(
    ("prefix", "tables", "source", "total"),
    [(UPPER, QUALIFIED, "e", 7), (PHYSICAL, OTHER_IDS, "jobs", 6)],
)
def test_a_table_function_supplies_its_name_unless_aliased(
    engine: str, alias: str, prefix: str, tables: dict[str, str], source: str, total: int
) -> None:
    name = "j" if alias else "json_each"
    sql = prefix + (
        f"SELECT SUM({source}.x) FROM {source} CROSS JOIN "
        f"""json_each('{{"a":1}}'){alias} WHERE {name}.key = 'a'"""
    )
    assert _read(engine, sql, tables) == [(total,)]


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
@pytest.mark.parametrize("depth", [1, 2])
@pytest.mark.parametrize(
    ("prefix", "tables", "body", "order", "rows"),
    [
        (UPPER, QUALIFIED, "SELECT e.x FROM e", "e.x", [(7,)]),
        (PHYSICAL, OTHER_IDS, "SELECT a.x FROM jobs AS a", "a.x", [(1,), (2,), (3,)]),
    ],
)
def test_a_parenthesized_select_keeps_its_own_ordering(
    engine: str,
    depth: int,
    prefix: str,
    tables: dict[str, str],
    body: str,
    order: str,
    rows: list[tuple[int]],
) -> None:
    sql = prefix + "(" * depth + body + ")" * depth + " ORDER BY " + order
    if engine == SQLITE:
        with pytest.raises(sqlite3.OperationalError, match="syntax error"):
            _read(engine, sql, tables)
    else:
        assert _read(engine, sql, tables) == rows


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
@pytest.mark.parametrize(
    ("sql", "tables", "rows"),
    [
        (UPPER + 'SELECT "".x FROM e AS ""', QUALIFIED, [(7,)]),
        (PHYSICAL + 'SELECT (SELECT SUM("".x) FROM e AS "") FROM jobs AS a', OTHER_IDS, [(7,)] * 3),
        (PHYSICAL + 'SELECT "".x FROM jobs AS ""', OTHER_IDS, [(1,), (2,), (3,)]),
    ],
)
def test_empty_alias_hides_a_table_or_cte(
    engine: str, sql: str, tables: dict[str, str], rows: list[tuple[int]]
) -> None:
    if engine == SQLITE:
        assert _read(engine, sql, tables) == rows
    else:
        with pytest.raises((duckdb.Error, psycopg.Error), match="zero-length"):
            _read(engine, sql, tables)


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
def test_lateral_can_read_its_left_operand(engine: str) -> None:
    sql = PHYSICAL + "SELECT s.x FROM jobs AS a CROSS JOIN LATERAL (SELECT a.x) AS s"
    if engine == SQLITE:
        with pytest.raises(sqlite3.OperationalError, match="syntax error"):
            _read(engine, sql, OTHER_IDS)
    else:
        assert _read(engine, sql, OTHER_IDS) == [(1,), (2,), (3,)]


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
@pytest.mark.parametrize(
    ("sql", "tables", "old"),
    [
        (UPPER + 'SELECT e.x FROM e AS ""', QUALIFIED, UPPER + "SELECT e.x FROM {s}.e AS e"),
        (
            PHYSICAL + 'SELECT jobs.x FROM jobs AS ""',
            OTHER_IDS,
            PHYSICAL + "SELECT jobs.x FROM e AS jobs",
        ),
        (
            PHYSICAL + "SELECT s.x FROM jobs AS a CROSS JOIN (SELECT a.x) AS s",
            OTHER_IDS,
            PHYSICAL + "SELECT s.x FROM e AS a CROSS JOIN (SELECT a.x) AS s",
        ),
    ],
)
def test_a_hidden_qualifier_keeps_the_previous_text(
    engine: str, sql: str, tables: dict[str, str], old: str
) -> None:
    schema = "pg_temp" if engine == POSTGRES else "main"
    names = {k: v.format(s=schema) for k, v in tables.items()}
    assert compare.render(compare.bind(sql, names), engine) == compare.render(
        sqlglot.parse_one(old.format(s=schema)), engine
    )


HIDDEN_FUNCTION = """SELECT json_each.key FROM json_each('{"a":1}') AS j"""


@pytest.mark.parametrize("engine", [SQLITE, DUCKDB, ON_POSTGRES])
@pytest.mark.parametrize(
    "body",
    [
        "SELECT a.x FROM e AS a JOIN f AS b ON a.x < c.y",
        "SELECT a.x FROM e AS a JOIN f AS b ON a.x < c.y JOIN f AS c ON b.y = c.y",
        "SELECT a.x FROM (e AS a JOIN f AS b ON a.x < b.y) AS z",
        "SELECT a.x FROM e AS a CROSS JOIN e AS a",
        "SELECT e.x FROM (SELECT x FROM e) AS s",
        "(SELECT e.x FROM e UNION ALL SELECT e.x FROM e) ORDER BY e.x",
        HIDDEN_FUNCTION,
    ],
)
def test_qualifiers_inside_unused_ctes_also_count(engine: str, body: str) -> None:
    schema = "pg_temp" if engine == POSTGRES else "main"
    tables = {k: v.format(s=schema) for k, v in QUALIFIED.items()}
    sql = UPPER.rstrip() + f", u AS ({body}) SELECT SUM(x) FROM e"
    old = sql.replace("e AS a", f"{schema}.e AS a").replace("f AS b", f"{schema}.f AS b")
    old = old.replace("f AS c", f"{schema}.f AS c").replace("FROM e", f"FROM {schema}.e AS e")
    assert compare.render(compare.bind(sql, tables), engine) == compare.render(
        sqlglot.parse_one(old), engine
    )
    if body == HIDDEN_FUNCTION:
        sql = PHYSICAL.rstrip() + f", u AS ({body}) SELECT SUM(x) FROM jobs"
        old = sql.replace("FROM jobs", "FROM e AS jobs")
        assert compare.render(compare.bind(sql, OTHER_IDS), engine) == compare.render(
            sqlglot.parse_one(old), engine
        )


@pytest.mark.parametrize("count", [100, 1100])
@pytest.mark.parametrize("engine", [ON_POSTGRES])
def test_long_unions_keep_every_row(engine: str, count: int) -> None:
    upper = UPPER + " UNION ALL ".join(["SELECT e.x FROM e"] * count)
    physical = PHYSICAL + " UNION ALL ".join(["SELECT jobs.x FROM jobs"] * count)
    assert _read(engine, upper, QUALIFIED) == [(7,)] * count
    assert _read(engine, physical, OTHER_IDS) == [(1,)] * count + [(2,)] * count + [(3,)] * count


@pytest.mark.parametrize("engine", [DUCKDB, ON_POSTGRES])
def test_a_named_function_can_read_a_source_to_its_left(engine: str) -> None:
    sql = UPPER + (
        "SELECT SUM(e.x) FROM e CROSS JOIN generate_series(1, e.x) "
        "WHERE generate_series.generate_series = 1"
    )
    assert _read(engine, sql, QUALIFIED) == [(7,)]


@pytest.mark.parametrize("engine", [DUCKDB, ON_POSTGRES])
def test_an_inner_ordering_precedes_the_derived_table_alias(engine: str) -> None:
    sql = UPPER + "SELECT SUM(a.x) FROM ((SELECT e.x FROM e) ORDER BY e.x LIMIT 1) AS a"
    assert _read(engine, sql, QUALIFIED) == [(7,)]
