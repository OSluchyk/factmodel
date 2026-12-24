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


OTHER = (
    "it reads {0}, which is not genre; if {0} is a column that holds fields, add it to the "
    "fields of genre"
)


def _genre(rule: str, table: str = "dim_genre") -> Entity:
    fields = [("sk", False), ("gid", False), ("vf", False), ("vt", True)]
    keys = {"primary": ["sk"], "unique": [["gid"]], "current_row_rule": rule}
    return Entity.model_validate(_entity("genre", table, fields, source=None, keys=keys))


def _ties(entity: Entity, dialect: str) -> tuple[str | None, list[Skipped]]:
    """The SQL of the probe, and what is not written."""
    track = Entity.model_validate(_entity("track", "raw.Tr", [("tid", False)], source=None))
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
        "vf = (SELECT genre.vf FROM (SELECT MAX(z.vf) AS vf FROM dim_genre z WHERE z.gid = "
        "genre.gid) genre)",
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
        "in a subquery that gets its name",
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


def test_the_name_of_the_table_is_read_in_any_letters(
    engine: tuple[str, Callable[[str], Any]],
) -> None:
    assert _counted(engine, "genres.vt IS NULL OR genres.vt = 0", table="Genres") == NEWEST


@pytest.mark.parametrize(
    ("before", "name"),
    [("", "genre"), ('"Genre".vf > 0 AND ', "genre"), ("", "Genre")],
    ids=["", "and in two spellings", "and in other letters"],
)
def test_a_quoted_name_is_another_name_where_the_engine_says_so(
    engine: tuple[str, Callable[[str], Any]], before: str, name: str
) -> None:
    """PostgreSQL tells the table ``"Genre"`` from ``genre``; the other two do not."""
    rule = before + f'vf = (SELECT MAX(vf) FROM "Genre" WHERE gid = {name}.gid)'
    expected = NEWEST if engine[0] == "postgres" else ALL
    assert _counted(engine, rule, table="Genre") == expected


BESIDE = (
    "SELECT q.vf FROM dim_genre {0}, (SELECT MAX(z.vf) AS vf FROM dim_genre z WHERE "
    "z.gid = {0}.gid) q"
)


@pytest.mark.parametrize(
    ("rule", "counted", "why"),
    [
        (
            f"dim_genre.vf IN ({BESIDE.format('genre')} WHERE genre.sk = 2)",
            (0, 1),
            "it gives its table two names, dim_genre and genre",
        ),
        (f"vf IN ({BESIDE.format('track')})", NEWEST, OTHER.format("track")),
    ],
    ids=["the name of the entity", "the name of another entity"],
)
def test_a_query_in_from_sees_the_table_before_it_where_the_engine_says_so(
    engine: tuple[str, Callable[[str], Any]], rule: str, counted: tuple[int, int], why: str
) -> None:
    """DuckDB needs no LATERAL for that; for the other two the name is the row of the rule."""
    if engine[0] == "duckdb":
        assert _counted(engine, rule) == counted
        return
    sql, skipped = _ties(_genre(rule), engine[0])
    assert sql is None and [s.reason.partition(": ")[2] for s in skipped] == [why]


GENRE = "dim_genre genre"
QUERY = "(SELECT MAX(z.vf) AS vf FROM dim_genre z WHERE z.gid = genre.gid) q"


@pytest.mark.parametrize("word", ["", "LATERAL "], ids=["no word", "LATERAL"])
@pytest.mark.parametrize(
    "tables",
    [
        f"{GENRE}, |{QUERY}",
        f"{GENRE} JOIN |{QUERY} ON TRUE",
        f"|{QUERY}, {GENRE}",
        f"{GENRE}, |(SELECT w.vf FROM {QUERY[:-1]}w) q",
        f"({GENRE} JOIN |{QUERY} ON TRUE)",
        f"((SELECT * FROM dim_genre) genre JOIN |{QUERY} ON TRUE)",
        f"(({GENRE} CROSS JOIN dim_genre x) JOIN |{QUERY} ON TRUE)",
        f"({GENRE} CROSS JOIN dim_genre x) CROSS JOIN |{QUERY}",
        f"{GENRE} CROSS JOIN (dim_genre x JOIN |{QUERY} ON TRUE)",
        f"(dim_genre x JOIN ({GENRE} JOIN |{QUERY} ON TRUE) ON TRUE)",
        f"(dim_genre x JOIN |{QUERY} ON TRUE) CROSS JOIN {GENRE}",
    ],
)
def test_a_query_in_from_sees_the_tables_the_engine_shows_it(
    engine: tuple[str, Callable[[str], Any]], tables: str, word: str
) -> None:
    """The row of the rule is ``dim_genre``, so the engine takes the rule only where ``genre``
    is the table in the same FROM."""
    dialect, run = engine
    rule = f"dim_genre.vf IN (SELECT q.vf FROM {tables.replace('|', word)})"
    run("CREATE TABLE dim_genre (sk INTEGER, gid INTEGER, vf INTEGER, vt INTEGER)")
    run(f"INSERT INTO dim_genre VALUES {ROWS}")
    try:
        run(f"SELECT 1 FROM dim_genre WHERE {rule}")
    except Exception as error:
        assert "genre" in str(error) or "SELECT" in str(error)
        sql, _ = _ties(_genre(rule), dialect)
        assert sql is None or (dialect, word) == ("sqlite", "LATERAL ")
        return
    sql, skipped = _ties(_genre(rule), dialect)
    assert skipped == [] and sql is not None
    assert tuple(run(sql).fetchone()) == NEWEST


LATERAL = (
    "vf = (SELECT q.vf FROM dim_genre genre CROSS JOIN LATERAL (SELECT MAX(vf) AS vf FROM "
    "dim_genre z WHERE z.gid = genre.gid) q WHERE genre.sk = 2)"
)
IN_AN_ON = (
    "vf = (SELECT MAX(z.vf) FROM dim_genre z JOIN dim_genre genre ON genre.sk = z.sk AND EXISTS "
    "(SELECT 1 FROM dim_genre y WHERE y.sk = genre.sk))"
)
IN_AN_ON_BEFORE_THE_TABLE = (
    "vf IN (SELECT z.vf FROM dim_genre z JOIN dim_genre y ON EXISTS (SELECT 1 FROM dim_genre x "
    "WHERE x.sk = track.sk) JOIN dim_genre track)"
)
IN_AN_ON_OF_A_GROUP = (
    "vf = (SELECT MAX(z.vf) FROM dim_genre z CROSS JOIN (dim_genre x JOIN dim_genre genre ON "
    "EXISTS (SELECT 1 FROM dim_genre y WHERE y.sk = genre.sk)))"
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
        ("sqlite", IN_AN_ON_BEFORE_THE_TABLE),
        ("postgres", LATERAL),
        ("postgres", IN_AN_ON),
        ("postgres", IN_AN_ON_OF_A_GROUP),
        ("postgres", "EXISTS (SELECT 1 FROM dim_genre genre, UNNEST(genre.tags) AS u(tag))"),
        ("duckdb", f"vf IN ({BESIDE.format('genre')})"),
        ("duckdb", f"vf IN ({BESIDE.format('track')})"),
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


def _with(entity: Entity, path: str) -> Entity:
    """The entity with one more field."""
    field = {"name": path.rpartition(".")[2], "path": path if "." in path else None}
    fields = [*entity.fields, entity.fields[3].model_copy(update=field)]
    return entity.model_copy(update={"fields": fields})


@pytest.mark.parametrize(
    ("path", "column", "alias"),
    [
        ("track", "track.closed", "t"),
        ("Track", "track.closed", "t"),
        ("track.vt", "track.closed", "t"),
        ("genre", "genre.closed", "t"),
        ("genre.closed", "genre.closed", "t"),
        ("dim_genre", "dim_genre.closed", "t"),
        ("genre.vt", "genre.vt", "t"),
        ("genre", "genre.vt", "genre"),
        ("genre", "genre.VT", "genre"),
        ("genre", "genre.genre.closed", "genre"),
    ],
)
def test_a_field_that_holds_fields_may_have_the_name_of_an_entity(
    path: str, column: str, alias: str
) -> None:
    """The rule reads the field, unless what follows is a column of the table. Its ``vt`` has
    other values than the column."""
    import duckdb

    name = column.split(".")[-2]
    con = duckdb.connect()
    con.execute(
        f"CREATE TABLE dim_genre AS SELECT *, {{'closed': vt, 'vt': 0}} AS {name} "
        f"FROM (VALUES {ROWS}) AS v(sk, gid, vf, vt)"
    )
    sql, skipped = _ties(_with(_genre(f"{column} IS NULL"), path), "duckdb")
    assert skipped == [] and sql is not None
    written = ".".join(f'"{part}"' for part in column.split("."))
    assert sql.count(f'"dim_genre" AS "{alias}" WHERE {written} IS NULL') == 2
    assert con.execute(sql).fetchone() == ((0, 0) if (path, alias) == ("genre.vt", "t") else (0, 3))


@pytest.mark.parametrize(
    "rule",
    [
        "vf IN (SELECT 1 FROM dim_genre track WHERE TRACK.vt = 0)",
        "EXISTS (SELECT 1 FROM dim_genre Track WHERE EXISTS (SELECT 1 FROM dim_genre track "
        "WHERE TRACK.vt = 0))",
    ],
)
def test_the_nearest_table_comes_before_another_and_before_a_field(rule: str) -> None:
    sql, skipped = _ties(_with(_genre(rule), "track.vt"), "postgres")
    assert skipped == [] and sql is not None
    assert sql.count('FROM "dim_genre" AS "track" WHERE "track"."vt" = 0') == 2


def test_a_schema_may_have_the_name_of_a_field() -> None:
    entity = _genre("raw.dim_genre.vt IS NULL", "raw.dim_genre")
    sql, skipped = _ties(_with(entity, "raw"), "duckdb")
    assert skipped == [] and sql is not None
    assert sql.count('AS "dim_genre" WHERE "dim_genre"."vt" IS NULL') == 2


def test_the_other_entities_are_those_of_the_whole_model() -> None:
    genre = _genre("track.vt IS NULL")
    track = Entity.model_validate(_entity("track", "Tr", [("tid", False)], source=None))
    model = {"genre": genre, "track": track}
    _, skipped = generate({"genre": genre}, {}, {}, "duckdb", known=model)
    reason = f"the current-row rule has no probe: {OTHER.format('track')}"
    assert Skipped("genre current_row_rule", reason) in skipped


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
            "genre.vt IS NULL AND Genre.meta.flag.deleted IS NULL",
            "genre",
            "genre.vt IS NULL AND genre.meta.flag.deleted IS NULL",
        ),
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
        "a longer path in two spellings",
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
        ("sqlite", "track.vt IS NULL", OTHER.format("track")),
        ("duckdb", "track.vt IS NULL", OTHER.format("track")),
        ("duckdb", "tr.vt IS NULL", OTHER.format("tr")),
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
        (
            "postgres",
            'vf = (SELECT MAX(Genre.vf) FROM dim_genre Genre WHERE Genre.gid = "Genre".gid)',
            "a subquery reads another table as Genre",
        ),
    ],
)
def test_a_rule_that_no_query_can_apply_has_no_probe(dialect: str, rule: str, why: str) -> None:
    sql, skipped = _ties(_genre(rule), dialect)
    assert sql is None
    reason = f"the current-row rule has no probe: {why}"
    assert skipped == [Skipped("genre current_row_rule", reason)]
