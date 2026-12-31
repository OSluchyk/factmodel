"""A query that names its own CTE like an entity runs as it is written: the name is the CTE where
the CTE is visible, and the table of the entity elsewhere."""

import json
import os
import shutil
import sqlite3
import subprocess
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

# The table of e holds x = 1, 2, 3 and that of f holds y = 10. In the first test they have other
# names than the entities, so an engine finds no table for a name that is left as it is written: it
# can only be a CTE. Each form: the query, and the rows its run returns.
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
    "N1-with-in-own-body": (
        "WITH e AS (WITH e AS (SELECT * FROM e WHERE x > 1) SELECT x FROM e) SELECT SUM(x) FROM e",
        [(5,)],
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
    "D1-recursion-inside-a-cte": (
        "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM (WITH RECURSIVE e AS "
        "(SELECT 1 AS x UNION ALL SELECT x + 1 FROM e WHERE x < 5) SELECT x FROM e) AS z",
        [(15,)],
    ),
    "D2-nearest-of-three": (
        "WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM (WITH e AS "
        "(WITH e AS (SELECT 1 AS x) SELECT x FROM e) SELECT x FROM e) AS z",
        [(1,)],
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
    "C5-other-case": ("WITH E AS (SELECT 7 AS x) SELECT SUM(x) FROM e", [(6,)]),
    "C6-schema-written": ("WITH e AS (SELECT 7 AS x) SELECT SUM(x) FROM {s}.t_e", [(6,)]),
}
# What a name of these means is not decided, so each e is the entity, as if it were no CTE.
UNDECIDED = {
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
    "N1-with-in-own-body": 'WITH "e" AS (WITH "e" AS (SELECT * FROM "main"."e" AS "e" '
    'WHERE "x" > 1) SELECT "x" FROM "e") SELECT SUM("x") FROM "e"',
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
# SQLite refuses a CTE that reads a table of its own name with no schema
CIRCULAR = {"F2-own-body", "F3-own-body-alias", "F8-set-operation"}


def _rows(
    engine: str, sql: str, tables: dict[str, str], schema: str = SCHEMA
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
        e, f = (f"{schema}.{tables[entity].split('.')[-1]}" for entity in ("e", "f"))
        conn.execute(f"CREATE TABLE {e} (x INTEGER)")
        conn.execute(f"INSERT INTO {e} VALUES (1), (2), (3)")
        conn.execute(f"CREATE TABLE {f} (y INTEGER)")
        conn.execute(f"INSERT INTO {f} VALUES (10)")
        text = compare.render(compare.bind(sql.format(s=schema), tables), engine)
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
    if engine == SQLITE and form in CIRCULAR:
        with pytest.raises(sqlite3.OperationalError, match="circular reference"):
            _rows(engine, sql, {"e": "e", "f": "f"}, default)
        return
    assert _rows(engine, sql, {"e": "e", "f": "f"}, default) == rows


def test_one_undecided_name_decides_for_every_entity() -> None:
    sql = (
        "WITH RECURSIVE f AS (SELECT 7 AS y), e AS (SELECT x FROM e WHERE x > 1 UNION ALL "
        "SELECT 10) SELECT SUM(e.x) + MAX(f.y) FROM e CROSS JOIN f"
    )
    bound = compare.bind(sql, {"e": "s.e", "f": "s.f"})
    assert [table.sql() for table in bound.find_all(exp.Table) if not table.db] == []


def test_a_cte_near_one_entity_holds_back_every_entity() -> None:
    sql = (
        "WITH e AS (SELECT * FROM e WHERE x > 1), F AS (SELECT 9 AS y) "
        "SELECT (SELECT SUM(x) FROM e) + (SELECT SUM(y) FROM f)"
    )
    bound = compare.bind(sql, {"e": "s.e", "f": "s.f"})
    assert [table.sql() for table in bound.find_all(exp.Table) if not table.db] == []


@pytest.mark.parametrize(
    "sql",
    [
        "WITH e AS (WITH p AS (SELECT x - 1 AS x FROM e) SELECT * FROM e) SELECT SUM(x) FROM e",
        "WITH e AS (SELECT 7 AS x), p AS (SELECT 1 AS x) SELECT SUM(x) FROM e",
        "WITH e AS (WITH P AS (SELECT 5 AS x) SELECT e.x FROM e CROSS JOIN P) SELECT x FROM e",
    ],
)
def test_a_query_with_a_cte_named_like_a_table_is_bound_whole(sql: str) -> None:
    bound = compare.bind(sql, {"e": "p"})
    assert "e" not in {table.name for table in bound.find_all(exp.Table)}


FILTERED = "WITH e AS (SELECT * FROM e WHERE x > 1)"


@pytest.mark.parametrize(
    ("sql", "tables", "read"),
    [
        # the physical name differs from the entity id only by case
        (f"{FILTERED} SELECT x FROM e", {"e": "E"}, ["e", "E AS e"]),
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
        (f"{FILTERED} SELECT e.x FROM e JOIN E AS o ON o.x = e.x", {"e": "s.e"}, None),
        (f"{FILTERED} SELECT e.x FROM e JOIN other.E AS o ON o.x = e.x", {"e": "s.e"}, None),
        ("SELECT x FROM other.e", {"e": "s.e"}, ["other.e"]),
    ],
)
def test_other_names_do_not_hold_a_query_back(
    sql: str, tables: dict[str, str], read: list[str] | None
) -> None:
    found = [table.sql() for table in compare.bind(sql, tables).find_all(exp.Table)]
    if read is None:
        assert "e" in found and "s.e AS e" in found
    else:
        assert found == read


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
