"""The ``current_row_ties`` probe of a rule that names its entity or its table (#217).

A subquery that compares a row with the current one has to name it, and the probe reads the
table under that name. DuckDB and SQLite count in process, PostgreSQL when ``FACT_PG_DSN`` is
set.
"""

import sqlite3
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest
import sqlglot

from factmodel.model.types import Entity
from factmodel.probes import Skipped, generate
from tests.adapters.helpers import PG_DSN
from tests.probes.helpers import _entity

Count = Callable[[str], tuple[int, int]]

# gid 1 and 2 have a closed version and an open one, gid 3 has two open ones that began together
ROWS = "(1, 1, 1, 9), (2, 1, 5, NULL), (3, 2, 1, 9), (4, 2, 3, NULL), (5, 3, 2, NULL), (6, 3, 2, 0)"
NEWEST = (1, 4)  # tied keys, rows read
ALL = (0, 1)  # the newest row of the whole table, which is no version of the others


def _genre(rule: str, table: str = "dim_genre") -> Entity:
    fields = [("sk", False), ("gid", False), ("vf", False), ("vt", True)]
    keys = {"primary": ["sk"], "unique": [["gid"]], "current_row_rule": rule}
    return Entity.model_validate(_entity("genre", table, fields, source=None, keys=keys))


def _ties(entity: Entity, dialect: str) -> tuple[str | None, list[Skipped]]:
    """The SQL of the probe, and what is not written."""
    track = Entity.model_validate(_entity("track", "Tr", [("tid", False)], source=None))
    docs, skipped = generate({"genre": entity, "track": track}, {}, {}, dialect)
    sql = next((d["sql"] for d in docs if d["probe_kind"] == "current_row_ties"), None)
    return sql, skipped


@pytest.fixture(params=["sqlite", "duckdb", "postgres"])
def engine(request: pytest.FixtureRequest) -> Iterator[tuple[str, Callable[[str], Any]]]:
    if request.param == "sqlite":
        yield "sqlite", sqlite3.connect(":memory:").execute
    elif request.param == "duckdb":
        import duckdb

        yield "duckdb", duckdb.connect().execute
    else:
        if not PG_DSN:
            pytest.skip("needs FACT_PG_DSN")
        import psycopg

        schema = f"f_{uuid.uuid4().hex[:8]}"
        with psycopg.connect(PG_DSN, autocommit=True) as conn:
            conn.execute(f"CREATE SCHEMA {schema}".encode())
            conn.execute(f"SET search_path TO {schema}".encode())
            try:
                yield "postgres", lambda sql: conn.execute(sql.encode())
            finally:
                conn.execute(f"DROP SCHEMA {schema} CASCADE".encode())


def _counted(
    engine: tuple[str, Callable[[str], Any]], rule: str, table: str = "dim_genre"
) -> tuple[int, int]:
    dialect, run = engine
    run(f'CREATE TABLE "{table}" (sk INTEGER, gid INTEGER, vf INTEGER, vt INTEGER)')
    run(f'INSERT INTO "{table}" VALUES {ROWS}')
    sql, skipped = _ties(_genre(rule, table), dialect)
    assert sql is not None and skipped == []
    row = run(sql).fetchone()
    return int(row[0]), int(row[1])


@pytest.mark.parametrize(
    "rule",
    [
        "vt IS NULL OR vt = 0",
        "genre.vt IS NULL OR genre.vt = 0",
        "dim_genre.vt IS NULL OR dim_genre.vt = 0",
        "Genre.vt IS NULL OR vt = 0 AND genre.vf > 0",
        "vf = (SELECT MAX(g.vf) FROM dim_genre g WHERE g.gid = genre.gid)",
        "genre.vf = (SELECT MAX(t.vf) FROM dim_genre t WHERE t.gid = genre.gid)",
        "vf = (SELECT MAX(vf) FROM dim_genre WHERE gid = genre.gid)",
        "vf = (SELECT MAX(G.vf) FROM dim_genre G WHERE g.gid = genre.gid)",
        "vf = (SELECT m.last FROM (SELECT gid, MAX(vf) AS last FROM dim_genre GROUP BY gid) m "
        "WHERE m.gid = dim_genre.gid)",
        "NOT EXISTS (SELECT 1 FROM dim_genre n WHERE n.gid = dim_genre.gid AND n.vf > "
        "dim_genre.vf) AND sk IN (SELECT dim_genre.sk FROM dim_genre)",
        "vf = (SELECT q.vf FROM (SELECT MAX(z.vf) AS vf FROM dim_genre z WHERE z.gid = "
        "genre.gid) q CROSS JOIN (SELECT 1 AS one) genre)",
        "vf = (WITH q AS (SELECT MAX(z.vf) AS vf FROM dim_genre z WHERE z.gid = genre.gid) "
        "SELECT q.vf FROM q CROSS JOIN (SELECT 1 AS one) genre)",
        "sk IN (SELECT n.sk FROM dim_genre n JOIN (SELECT gid, MAX(vf) AS vf FROM dim_genre "
        "GROUP BY gid) genre ON n.gid = genre.gid AND n.vf = genre.vf)",
    ],
    ids=[
        "bare",
        "the entity",
        "the table",
        "the entity in two spellings",
        "a subquery",
        "a subquery that reads its table as t",
        "a subquery with no alias",
        "a subquery in two spellings",
        "a subquery in a subquery",
        "the table inside and outside",
        "beside a table of that name",
        "in a WITH beside a table of that name",
        "a table of the subquery has the name of the entity",
    ],
)
def test_the_probe_counts_the_rows_of_the_rule(
    engine: tuple[str, Callable[[str], Any]], rule: str
) -> None:
    assert _counted(engine, rule) == NEWEST


def test_a_table_of_a_subquery_comes_before_the_row_of_the_rule(
    engine: tuple[str, Callable[[str], Any]],
) -> None:
    """An unquoted name has one meaning in any letters, so both sides of ``Genre.gid =
    genre.gid`` are the table of the subquery."""
    rule = "Genre.vf = (SELECT MAX(vf) FROM genre WHERE Genre.gid = genre.gid)"
    assert _counted(engine, rule, table="genre") == ALL


@pytest.mark.parametrize("before", ["", '"Genre".vf > 0 AND '], ids=["", "and in two spellings"])
def test_a_quoted_name_is_another_name_where_the_engine_says_so(
    engine: tuple[str, Callable[[str], Any]], before: str
) -> None:
    """PostgreSQL tells the table ``"Genre"`` from ``genre``; the other two do not."""
    rule = before + 'vf = (SELECT MAX(vf) FROM "Genre" WHERE gid = genre.gid)'
    expected = NEWEST if engine[0] == "postgres" else ALL
    assert _counted(engine, rule, table="Genre") == expected


LATERAL = (
    "vf = (SELECT q.vf FROM dim_genre genre CROSS JOIN LATERAL (SELECT MAX(vf) AS vf FROM "
    "dim_genre z WHERE z.gid = genre.gid) q WHERE genre.sk = 2)"
)
IN_AN_ON = (
    "vf = (SELECT MAX(z.vf) FROM dim_genre z JOIN dim_genre genre ON genre.sk = z.sk AND EXISTS "
    "(SELECT 1 FROM dim_genre y WHERE y.sk = genre.sk))"
)


@pytest.mark.parametrize(
    ("dialect", "rule"),
    [
        ("sqlite", "vt IS NULL"),
        ("sqlite", "t.vt IS NULL"),
        ("sqlite", "T.vt IS NULL"),
        ("sqlite", "sk IN (SELECT dim_genre.sk FROM raw.dim_genre)"),
        ("sqlite", "vf = (SELECT MAX(g.vf) FROM dim_genre g)"),
        ("sqlite", "sk IN (SELECT genre.sk FROM dim_genre AS genre)"),
        ("sqlite", "sk IN (WITH genre AS (SELECT sk FROM dim_genre) SELECT genre.sk FROM genre)"),
        ("sqlite", "sk IN (SELECT raw.dim_genre.sk FROM raw.dim_genre)"),
        ("sqlite", "sk IN (SELECT G.sk FROM dim_genre g)"),
        ("postgres", LATERAL),
        ("postgres", IN_AN_ON),
        ("duckdb", "meta.deleted IS NULL"),
        ("duckdb", "sk IN (SELECT genre.a FROM (SELECT 1) AS q(genre))"),
    ],
)
def test_the_probe_of_a_rule_that_does_not_name_it_stays_the_same(dialect: str, rule: str) -> None:
    """Its fingerprint is the one its results name (D-033)."""
    rows = f"FROM dim_genre AS t WHERE {rule}"
    query = (
        f"SELECT COUNT(*) AS tied_keys, (SELECT COUNT(*) {rows}) AS rows_read FROM "
        f"(SELECT t.gid {rows} GROUP BY t.gid HAVING COUNT(*) > 1) AS d"
    )
    sql, skipped = _ties(_genre(rule), dialect)
    assert skipped == []
    assert sql == sqlglot.parse_one(query, dialect=dialect).sql(dialect=dialect, identify=True)


@pytest.mark.parametrize("path", ["track", "track.vt"])
def test_a_field_may_have_the_name_of_another_entity(path: str) -> None:
    entity = _genre("track.deleted IS NULL")
    field = {"name": path.rpartition(".")[2], "path": path if "." in path else None}
    fields = [*entity.fields, entity.fields[3].model_copy(update=field)]
    sql, skipped = _ties(entity.model_copy(update={"fields": fields}), "duckdb")
    assert skipped == [] and sql is not None
    assert sql.count('AS "t" WHERE "track"."deleted" IS NULL') == 2


@pytest.mark.parametrize(
    ("table", "rule", "alias", "condition"),
    [
        ("dim_genre", "genre.meta.deleted IS NULL", "genre", "genre.meta.deleted IS NULL"),
        ("shop.raw.dim_genre", "raw.dim_genre.vt IS NULL", "dim_genre", "dim_genre.vt IS NULL"),
        (
            "shop.raw.dim_genre",
            "shop.raw.dim_genre.meta.deleted IS NULL",
            "dim_genre",
            "dim_genre.meta.deleted IS NULL",
        ),
        ("genre.genre", "genre.genre.vt IS NULL", "genre", "genre.vt IS NULL"),
        (
            "dim_genre",
            "EXISTS (SELECT 1 FROM genre.vt WHERE genre.vt IS NULL)",
            "genre",
            "EXISTS (SELECT 1 FROM genre.vt WHERE genre.vt IS NULL)",
        ),
        ("dim_genre", "genre.deleted IS NULL", "t", "genre.deleted IS NULL"),
        (
            "raw.dim_genre",
            "sk IN (SELECT raw.dim_genre.sk FROM raw.dim_genre)",
            "t",
            "sk IN (SELECT raw.dim_genre.sk FROM raw.dim_genre)",
        ),
    ],
    ids=[
        "a nested field",
        "the schema",
        "the project",
        "a schema with the name of the table",
        "a table with the name of the column",
        "a field with the name of the entity",
        "the schema in a subquery",
    ],
)
def test_the_name_before_a_path_is_the_table(
    table: str, rule: str, alias: str, condition: str
) -> None:
    entity = _genre(rule, table)
    if alias == "t":
        path = entity.fields[3].model_copy(update={"name": "deleted", "path": "genre.deleted"})
        entity = entity.model_copy(update={"fields": [*entity.fields, path]})
    sql, skipped = _ties(entity, "bigquery")
    assert skipped == [] and sql is not None
    tree = sqlglot.parse_one(sql, dialect="bigquery")
    assert {t.alias for t in tree.find_all(sqlglot.exp.Table) if t.alias} == {alias}
    wanted = sqlglot.condition(condition, dialect="bigquery").sql("bigquery", identify=True)
    assert sql.count(f"WHERE {wanted}") == 2


@pytest.mark.parametrize(
    ("dialect", "rule", "why"),
    [
        ("sqlite", "track.vt IS NULL", "it reads track, which is not genre"),
        ("duckdb", "track.vt IS NULL", "it reads track, which is not genre"),
        ("duckdb", "tr.vt IS NULL", "it reads tr, which is not genre"),
        (
            "sqlite",
            "genre.vt IS NULL AND dim_genre.vf > 0",
            "it gives its table two names, dim_genre and genre",
        ),
        ("sqlite", "t.vt IS NULL AND genre.vf > 0", "it gives its table two names, genre and t"),
        (
            "postgres",
            'vf = (SELECT MAX(vf) FROM "Genre" WHERE gid = genre.gid) AND vf = '
            '(SELECT MAX(vf) FROM dim_genre genre WHERE gid = "Genre".gid)',
            "a subquery reads another table as genre",
        ),
    ],
)
def test_a_rule_that_no_query_can_apply_has_no_probe(dialect: str, rule: str, why: str) -> None:
    sql, skipped = _ties(_genre(rule), dialect)
    assert sql is None
    reason = f"the current-row rule has no probe: {why}"
    assert skipped == [Skipped("genre current_row_rule", reason)]
