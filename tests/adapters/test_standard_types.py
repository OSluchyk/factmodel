"""Where the ``sql`` adapter reads the standard INFORMATION_SCHEMA views, an object has the type
the ``export`` adapter gives the same row of ``TABLES``, and a ``table_type`` that ``export``
refuses stops the read. The rule is held on a stand-in for the engine, which can list any kind,
and on PostgreSQL, which lists a foreign table."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from factmodel.adapters.base import AdapterError
from factmodel.adapters.export import KEYS_NOT_READ, OBJECT_TYPES, build
from factmodel.adapters.sql import SqlAdapter, _standard_objects, engine_of
from factmodel.model.types import Snapshot
from tests.adapters.helpers import PG_DSN, needs_pg, source
from tests.adapters.test_unheld_columns import _column, _Engine, _key, _refers, _usage

DAY = "2026-01-01"
Rows = dict[str, list[dict[str, Any]]]


def _table(name: str, table_type: Any, schema: str = "s") -> dict[str, Any]:
    return {"table_schema": schema, "table_name": name, "table_type": table_type}


def _rows(*tables: dict[str, Any], **views: list[dict[str, Any]]) -> Rows:
    """The rows of every view: each table has one column ``id``."""
    keys: Rows = {"TABLE_CONSTRAINTS": [], "KEY_COLUMN_USAGE": [], "REFERENTIAL_CONSTRAINTS": []}
    columns = [_column(t["table_name"], "id", 1) for t in tables]
    return {"TABLES": list(tables), "COLUMNS": columns, **keys, **views}


def _objects(snap: Snapshot) -> list[dict[str, Any]]:
    return [o.model_dump(mode="json", exclude_none=True) for o in snap.objects]


def _types(objects: list[dict[str, Any]]) -> dict[str, str]:
    return {o["name"]: o["object_type"] for o in objects}


class _Disposed(_Engine):
    """The stand-in, which counts how often it is disposed."""

    disposed = 0

    def dispose(self) -> None:
        self.disposed += 1


def _reflect(engine: _Engine, monkeypatch: pytest.MonkeyPatch) -> Snapshot:
    pytest.importorskip("sqlalchemy")
    import sqlalchemy

    monkeypatch.setattr(sqlalchemy, "create_engine", lambda url: engine)
    sql = source(adapter="sql", engine="postgres", dsn_env="X")
    return SqlAdapter().reflect(sql, "stand-in://", taken_on=DAY)


# --- the types ---------------------------------------------------------------------------------


def test_every_kind_export_knows_has_the_same_type_on_both_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written = [w for kind in OBJECT_TYPES for w in (kind.upper(), kind.lower(), kind.title())]
    rows = _rows(*(_table(f"o{at}", kind) for at, kind in enumerate(written)))
    export = source(adapter="export", engine="postgres", location="s")
    expected = _types(_objects(build(rows, source=export, taken_on=DAY)))
    assert len(expected) == 3 * len(OBJECT_TYPES)
    assert set(expected.values()) == {"table", "view", "materialized_view", "external"}
    assert _types(_objects(_reflect(_Engine(rows), monkeypatch))) == expected


# --- what stops the read -----------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["SYSTEM VIEW", None, "", "VIEW ", "LOCAL TEMPORARY"], ids=repr)
def test_a_kind_export_refuses_stops_the_read_with_the_same_words(
    monkeypatch: pytest.MonkeyPatch, kind: str | None
) -> None:
    rows = _rows(_table("a", "BASE TABLE"), _table("o1", kind))
    engine = _Disposed(rows)
    with pytest.raises(AdapterError) as raised:
        _reflect(engine, monkeypatch)
    assert str(raised.value) == f"unknown table_type {kind!r} for o1"
    assert engine.disposed == 1
    export = source(adapter="export", engine="postgres", location="s")
    with pytest.raises(AdapterError) as refused:
        build(rows, source=export, taken_on=DAY)
    assert str(refused.value) == str(raised.value)


@pytest.mark.parametrize("schema", ["information_schema", "pg_catalog"])
def test_a_kind_of_a_system_schema_is_not_judged(
    monkeypatch: pytest.MonkeyPatch, schema: str
) -> None:
    rows = _rows(_table("t", "BASE TABLE"), _table("tables", "SYSTEM VIEW", schema))
    assert _types(_objects(_reflect(_Engine(rows), monkeypatch))) == {"t": "table"}


def test_the_name_of_a_system_schema_is_compared_as_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _rows(_table("t", "BASE TABLE"), _table("o1", "SYSTEM VIEW", "INFORMATION_SCHEMA"))
    with pytest.raises(AdapterError, match=r"^unknown table_type 'SYSTEM VIEW' for o1$"):
        _reflect(_Engine(rows), monkeypatch)


def test_one_name_in_two_schemas_is_said_before_an_unknown_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _rows(_table("t", "no such kind"), _table("t", "BASE TABLE", "s2"))
    with pytest.raises(AdapterError, match=r"^'t' is in two schemas"):
        _reflect(_Engine(rows), monkeypatch)


# --- the keys ----------------------------------------------------------------------------------


def test_an_object_that_is_no_view_keeps_the_keys_the_views_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = ["f", "m", "v"]
    rows = _rows(
        _table("f", "FOREIGN"),
        _table("m", "MATERIALIZED VIEW"),
        _table("v", "VIEW"),
        TABLE_CONSTRAINTS=[
            *(_key(n, f"{n}_pkey", "PRIMARY KEY") for n in names),
            *(_key(n, f"{n}_gone_fkey", "FOREIGN KEY") for n in names),
            _key("f", "f_m_fkey", "FOREIGN KEY"),
            _key("m", "m_id_key", "UNIQUE"),
        ],
        KEY_COLUMN_USAGE=[
            *(_usage(n, f"{n}_pkey", "id", None) for n in names),
            *(_usage(n, f"{n}_gone_fkey", "id", 1) for n in names),
            _usage("f", "f_m_fkey", "id", 1),
            _usage("m", "m_id_key", "id", None),
        ],
        REFERENTIAL_CONSTRAINTS=[
            *(_refers(f"{n}_gone_fkey", "gone_pkey") for n in names),
            _refers("f_m_fkey", "m_pkey"),
        ],
    )
    snap = _reflect(_Engine(rows), monkeypatch)
    objects = {o["name"]: o for o in _objects(snap)}
    assert _types(list(objects.values())) == {
        "f": "external",
        "m": "materialized_view",
        "v": "view",
    }
    keys = {
        name: [(k["constraint_type"], k["fields"], k.get("references")) for k in o["constraints"]]
        for name, o in objects.items()
        if "constraints" in o
    }
    assert keys == {
        "f": [
            ("foreign_key", ["id"], {"object": "m", "fields": ["id"]}),
            ("primary_key", ["id"], None),
        ],
        "m": [("primary_key", ["id"], None), ("unique", ["id"], None)],
    }
    # a key whose target the views do not hold is said for each of them, and not for a view
    assert snap.extensions == {KEYS_NOT_READ: ["f.f_gone_fkey", "m.m_gone_fkey"]}


# --- PostgreSQL --------------------------------------------------------------------------------

SETUP = [
    "CREATE SCHEMA shop",
    "CREATE TABLE shop.t (id int PRIMARY KEY, n text)",
    "CREATE VIEW shop.v AS SELECT id FROM shop.t",
    "CREATE TABLE shop.p (id int, d date) PARTITION BY RANGE (d)",
    "CREATE EXTENSION file_fdw",
    "CREATE SERVER {name} FOREIGN DATA WRAPPER file_fdw",
    "CREATE FOREIGN TABLE shop.f (id int NOT NULL, n text) SERVER {name} "
    "OPTIONS (filename '/dev/null')",
    "CREATE MATERIALIZED VIEW shop.m AS SELECT id FROM shop.t",
]


def _field(name: str, type_: str, type_class: str, nullable: bool = True) -> dict[str, Any]:
    return {"name": name, "type": type_, "type_class": type_class, "nullable": nullable}


# no row for m: PostgreSQL lists no materialized view in information_schema.tables
HELD = [
    {
        "name": "f",
        "object_type": "external",
        "fields": [_field("id", "integer", "integer", False), _field("n", "text", "text")],
    },
    {
        "name": "p",
        "object_type": "table",
        "fields": [_field("id", "integer", "integer"), _field("d", "date", "date")],
    },
    {
        "name": "t",
        "object_type": "table",
        "fields": [_field("id", "integer", "integer", False), _field("n", "text", "text")],
        "constraints": [
            {
                "constraint_type": "primary_key",
                "name": "t_pkey",
                "fields": ["id"],
                "enforced": True,
            }
        ],
    },
    {"name": "v", "object_type": "view", "fields": [_field("id", "integer", "integer")]},
]


@contextmanager
def _own_database(name: str) -> Iterator[str]:
    """The address of a new database with the objects of ``SETUP``. Once made it is dropped at the
    end, also after an error; when it could not be made, nothing is dropped, since a database of
    that name is not the test's."""
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import DBAPIError

    url = make_url(str(PG_DSN)).set(database=name)
    url = url.difference_update_query(["dbname"])  # it would win over the name in the path
    server = create_engine(str(PG_DSN), isolation_level="AUTOCOMMIT")
    own = create_engine(url)
    created = False
    try:
        try:
            with server.connect() as conn:
                conn.exec_driver_sql(f"CREATE DATABASE {name} TEMPLATE template0")
            created = True
            with own.begin() as conn:
                for statement in SETUP:
                    conn.exec_driver_sql(statement.format(name=name))
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) != "42501":  # insufficient_privilege
                raise
            pytest.skip("the user of FACT_PG_DSN may not create a database with file_fdw")
        yield url.render_as_string(hide_password=False)
    finally:
        own.dispose()
        if created:
            with server.connect() as conn:
                conn.exec_driver_sql(f"DROP DATABASE {name} WITH (FORCE)")
        server.dispose()


def _new_name() -> str:
    return f"standard_types_{uuid.uuid4().hex}"


@pytest.fixture
def database() -> Iterator[str]:
    """A database of the test's own: this path reads every schema of a database, and stops on a
    name another test has made in a second one."""
    with _own_database(_new_name()) as url:
        yield url


def _databases(name: str) -> int:
    """How many databases of the server have this name."""
    from sqlalchemy import create_engine, text

    engine = create_engine(str(PG_DSN))
    try:
        with engine.connect() as conn:
            found = conn.execute(
                text("SELECT count(*) FROM pg_database WHERE datname = :name"), {"name": name}
            )
            return int(found.scalar_one())
    finally:
        engine.dispose()


@needs_pg
def test_a_database_that_was_there_before_is_not_dropped() -> None:
    from sqlalchemy.exc import DBAPIError

    name = _new_name()
    with _own_database(name):
        with pytest.raises(DBAPIError) as raised, _own_database(name):
            pass
        assert getattr(raised.value.orig, "sqlstate", None) == "42P04"  # duplicate_database
        assert _databases(name) == 1
    assert _databases(name) == 0


@needs_pg
@pytest.mark.parametrize("where", ["setup", "test"])
def test_the_database_is_dropped_after_an_error(
    monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    from sqlalchemy.exc import DBAPIError

    name = _new_name()
    if where == "setup":
        monkeypatch.setattr(f"{__name__}.SETUP", [*SETUP, "SELECT no_such_column"])
        with pytest.raises(DBAPIError, match="no_such_column"), _own_database(name):
            pass
    else:
        with pytest.raises(ZeroDivisionError), _own_database(name):
            raise ZeroDivisionError
    assert _databases(name) == 0


@needs_pg
def test_a_foreign_table_of_postgresql_is_external(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlalchemy

    engine = engine_of(database)
    try:
        objects, lost = _standard_objects(engine, True)
    finally:
        engine.dispose()
    assert sorted(objects, key=lambda o: str(o["name"])) == HELD
    assert lost == []

    def cannot_reflect(engine: Any) -> Any:
        raise NotImplementedError

    monkeypatch.setattr(sqlalchemy, "inspect", cannot_reflect)
    sql = source(adapter="sql", engine="postgres", dsn_env="X")
    snap = SqlAdapter().reflect(sql, database, taken_on=DAY)
    assert _objects(snap) == HELD
    assert snap.extensions is None
