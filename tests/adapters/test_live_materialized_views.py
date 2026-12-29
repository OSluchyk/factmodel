"""The ``sql`` adapter holds what an inspector lists apart from tables and views: a materialized
view as ``materialized_view`` and a foreign table as ``external``. PostgreSQL is the reference
engine that has both; the rule for any other dialect is held by a stand-in for its inspector."""

import importlib.util
import shutil
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

import factmodel.adapters.sql as sql
from factmodel.adapters.sql import SqlAdapter
from factmodel.cli import app
from tests.adapters.helpers import PG_DSN, needs_pg, source

runner = CliRunner()
CHINOOK = Path(__file__).resolve().parents[2] / "examples" / "chinook"
DAY = "2026-01-01"
# on one worker with the test that reads the standard views of the whole database: that read
# stops when two schemas hold a table of one name, as the schemas of these tests do
pytestmark = pytest.mark.xdist_group("tables_of_the_database")

PLAIN = [
    "CREATE TABLE t (id int PRIMARY KEY, n text)",
    "CREATE VIEW v AS SELECT id FROM t",
]
MATERIALIZED = [
    "CREATE MATERIALIZED VIEW m AS SELECT id, n, array[id] AS ids FROM t",
    "CREATE UNIQUE INDEX m_id ON m (id)",
    "COMMENT ON MATERIALIZED VIEW m IS 'totals'",
    "COMMENT ON COLUMN m.n IS 'a name'",
    "CREATE MATERIALIZED VIEW m_nodata AS SELECT id FROM t WITH NO DATA",
]
PARTITIONED = [
    "CREATE TABLE p (id int, d date) PARTITION BY RANGE (d)",
    "CREATE TABLE p1 PARTITION OF p FOR VALUES FROM ('2020-01-01') TO ('2021-01-01')",
]
# a server is not in a schema: {server} is a name of the test's own
FOREIGN = [
    "CREATE FOREIGN TABLE f (id int NOT NULL, n text) SERVER {server} "
    "OPTIONS (filename '/dev/null')",
    "COMMENT ON FOREIGN TABLE f IS 'a file'",
]


def _field(name: str, type_: str, type_class: str, **more: Any) -> dict[str, Any]:
    return {"name": name, "type": type_, "type_class": type_class, "nullable": True, **more}


ID = _field("id", "INTEGER", "integer")
T = {
    "name": "t",
    "object_type": "table",
    "fields": [{**ID, "nullable": False}, _field("n", "TEXT", "text")],
    "constraints": [
        {
            "constraint_type": "primary_key",
            "name": "t_pkey",
            "fields": ["id"],
            "enforced": True,
        }
    ],
}
V = {"name": "v", "object_type": "view", "fields": [ID]}
M = {
    "name": "m",
    "object_type": "materialized_view",
    "description": "totals",
    "fields": [
        ID,
        _field("n", "TEXT", "text", description="a name"),
        _field("ids", "INTEGER", "integer", repeated=True),
    ],
}
M_NODATA = {"name": "m_nodata", "object_type": "materialized_view", "fields": [ID]}
F = {
    "name": "f",
    "object_type": "external",
    "description": "a file",
    "fields": [{**ID, "nullable": False}, _field("n", "TEXT", "text")],
}
P = {"name": "p", "object_type": "table", "fields": [ID, _field("d", "DATE", "date")]}
P1 = {**P, "name": "p1"}


class Live:
    """A schema of its own on PostgreSQL, and a model whose source reads it."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from sqlalchemy import create_engine

        self.name = f"live_{uuid.uuid4().hex[:8]}"
        self.root = root
        self.engine = create_engine(str(PG_DSN))
        monkeypatch.setenv("LIVE_DSN", f"{PG_DSN}?options=-csearch_path%3D{self.name}")

    def run(self, *statements: str) -> None:
        with self.engine.begin() as conn:
            conn.exec_driver_sql(f"SET LOCAL search_path TO {self.name}")
            for statement in statements:
                conn.exec_driver_sql(statement.format(server=self.name))

    def foreign_server(self) -> None:
        """A server with the name of the schema, or a skip when the user may make none."""
        from sqlalchemy.exc import DBAPIError

        try:
            self.run(
                # one at a time: two tests that create the extension at once would collide. It
                # goes in public, since a schema of a test is dropped with all it holds,
                # and it stays there, since another test may use it
                "SELECT pg_advisory_xact_lock(301)",
                "CREATE EXTENSION IF NOT EXISTS file_fdw SCHEMA public",
                "CREATE SERVER {server} FOREIGN DATA WRAPPER file_fdw",
                "CREATE FOREIGN TABLE probe (id int) SERVER {server} "
                "OPTIONS (filename '/dev/null')",
                "DROP FOREIGN TABLE probe",
            )
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) != "42501":  # insufficient_privilege
                raise
            pytest.skip("the user of FACT_PG_DSN may not create file_fdw")

    def snapshot(self) -> tuple[list[str], dict[str, Any]]:
        """The lines ``fact snapshot`` prints and the file it writes."""
        args = ["snapshot", "--root", str(self.root), "--source", "live", "--date", DAY]
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        file = self.root / "sources" / "snapshots" / f"live@{DAY}.yaml"
        return result.output.splitlines(), yaml.safe_load(file.read_text(encoding="utf-8"))

    def close(self) -> None:
        with self.engine.begin() as conn:
            conn.exec_driver_sql(f"DROP SERVER IF EXISTS {self.name} CASCADE")
            conn.exec_driver_sql(f"DROP SCHEMA IF EXISTS {self.name} CASCADE")
        self.engine.dispose()


def _wrote(objects: str) -> str:
    return f"wrote sources/snapshots/live@{DAY}.yaml ({objects})"


@pytest.fixture
def live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Live]:
    root = tmp_path / "model"
    assert runner.invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    record = {
        "kind": "source",
        "id": "live",
        "title": "live",
        "source_kind": "warehouse",
        "access_mode": "agent_read",
        "adapter": "sql",
        "engine": "postgres",
        "location": "live",
        "dsn_env": "LIVE_DSN",
    }
    (root / "sources" / "live.yaml").write_text(yaml.safe_dump(record), encoding="utf-8")
    schema = Live(root, monkeypatch)
    try:
        with schema.engine.begin() as conn:
            conn.exec_driver_sql(f"CREATE SCHEMA {schema.name}")
        yield schema
    finally:
        schema.close()


# --- PostgreSQL --------------------------------------------------------------------------------


@needs_pg
def test_a_materialized_view_is_an_object_of_its_own_type(live: Live) -> None:
    live.run(*PLAIN, *MATERIALIZED, *PARTITIONED)
    lines, document = live.snapshot()
    assert lines == [_wrote("6 objects")]
    assert document["objects"] == [M, M_NODATA, P, P1, T, V]
    assert "extensions" not in document


@needs_pg
def test_a_foreign_table_is_external(live: Live) -> None:
    live.foreign_server()
    live.run(*PLAIN, *MATERIALIZED, *PARTITIONED, *FOREIGN)
    lines, document = live.snapshot()
    assert lines == [_wrote("7 objects")]
    assert document["objects"] == [F, M, M_NODATA, P, P1, T, V]
    assert "extensions" not in document


@needs_pg
def test_a_foreign_table_that_is_a_partition_is_external_and_its_parent_a_table(
    live: Live,
) -> None:
    live.foreign_server()
    live.run(
        PARTITIONED[0],
        "CREATE FOREIGN TABLE p2 PARTITION OF p FOR VALUES FROM ('2021-01-01') TO ('2022-01-01') "
        "SERVER {server} OPTIONS (filename '/dev/null')",
    )
    lines, document = live.snapshot()
    assert lines == [_wrote("2 objects")]
    assert document["objects"] == [P, {**P, "name": "p2", "object_type": "external"}]


@needs_pg
def test_a_schema_of_materialized_views_alone_is_read(live: Live) -> None:
    live.run("CREATE MATERIALIZED VIEW only_m AS SELECT 1 AS id")
    lines, document = live.snapshot()
    assert lines == [_wrote("1 object")]
    assert document["objects"] == [{**M_NODATA, "name": "only_m"}]


@needs_pg
def test_tables_and_views_alone_are_read_as_before(live: Live) -> None:
    live.run(*PLAIN)
    lines, document = live.snapshot()
    assert lines == [_wrote("2 objects")]
    assert document["objects"] == [T, V]
    assert "extensions" not in document


@needs_pg
def test_a_column_of_a_materialized_view_the_model_cannot_hold_is_listed(live: Live) -> None:
    live.run('CREATE MATERIALIZED VIEW sp AS SELECT 1 AS "a b", 2 AS c')
    lines, document = live.snapshot()
    assert lines == [
        _wrote("1 object"),
        "2 tables and columns read in part (extensions.read_in_part)",
    ]
    assert [f["name"] for f in document["objects"][0]["fields"]] == ["c"]
    assert document["extensions"] == {"read_in_part": ["sp", "sp.a b"]}


@needs_pg
def test_a_materialized_view_that_loses_every_column_is_held(live: Live) -> None:
    live.run('CREATE MATERIALIZED VIEW sp AS SELECT 1 AS "a.b"')
    _, document = live.snapshot()
    assert document["objects"] == [{"name": "sp", "object_type": "materialized_view", "fields": []}]
    assert document["extensions"] == {"read_in_part": ["sp", "sp.a.b"]}


@needs_pg
def test_a_column_of_a_foreign_table_the_model_cannot_hold_is_listed(live: Live) -> None:
    live.foreign_server()
    live.run(
        'CREATE FOREIGN TABLE sp ("a.b" int, c int) SERVER {server} '
        "OPTIONS (filename '/dev/null')"
    )
    lines, document = live.snapshot()
    assert lines[1:] == ["2 tables and columns read in part (extensions.read_in_part)"]
    assert [f["name"] for f in document["objects"][0]["fields"]] == ["c"]
    assert document["extensions"] == {"read_in_part": ["sp", "sp.a.b"]}


@needs_pg
def test_a_table_and_a_materialized_view_of_one_draft_id_stop_the_draft(live: Live) -> None:
    live.run(
        "CREATE TABLE order_items (id int)",
        'CREATE MATERIALIZED VIEW "OrderItems" AS SELECT id FROM order_items',
    )
    _, document = live.snapshot()
    assert [o["name"] for o in document["objects"]] == ["OrderItems", "order_items"]
    result = runner.invoke(app, ["draft", "--root", str(live.root), "--source", "live"])
    assert result.exit_code == 1
    assert "'OrderItems' and 'order_items' would get one draft ID" in result.output


# --- the other engines -------------------------------------------------------------------------


@pytest.fixture
def no_standard_views(monkeypatch: pytest.MonkeyPatch) -> None:
    def read(*args: Any) -> Any:
        raise AssertionError("the standard views were read")

    monkeypatch.setattr(sql, "_standard_objects", read)


@pytest.mark.usefixtures("no_standard_views")
def test_sqlite_is_read_through_its_dialect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(CHINOOK, root)
    spec = importlib.util.spec_from_file_location("chinook_seed", root / "seed" / "seed.py")
    assert spec is not None and spec.loader is not None
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    seed.load_sqlite(tmp_path / "shop.db")
    monkeypatch.setenv("FACT_DSN_CHINOOK_SQLITE", f"sqlite:///{tmp_path}/shop.db")
    args = ["snapshot", "--root", str(root), "--source", "chinook-sqlite", "--date", "2026-10-23"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0
    assert result.output.splitlines() == [
        "unchanged sources/snapshots/chinook-sqlite@2026-10-23.yaml (11 objects)"
    ]


@pytest.mark.skipif(
    importlib.util.find_spec("duckdb_engine") is None, reason="extra [duckdb] not installed"
)
@pytest.mark.filterwarnings("ignore")
def test_a_table_and_a_view_of_duckdb_are_read_as_before(tmp_path: Path) -> None:
    import duckdb

    with duckdb.connect(str(tmp_path / "x.db")) as conn:
        conn.execute("CREATE TABLE t (id INT); CREATE VIEW v AS SELECT id FROM t;")
    snap = SqlAdapter().reflect(source(engine="duckdb"), f"duckdb:///{tmp_path}/x.db", DAY)
    assert [(o.name, o.object_type) for o in snap.objects] == [("t", "table"), ("v", "view")]
    assert snap.extensions is None


# --- any dialect, by a stand-in for its inspector ----------------------------------------------


class Inspector:
    """What the adapter asks of an inspector. Every table has a primary key."""

    def __init__(self, tables: list[str], views: list[str]) -> None:
        self.get_table_names = lambda: tables
        self.get_view_names = lambda: views

    def get_columns(self, name: str) -> list[dict[str, Any]]:
        return [{"name": "id", "type": "INTEGER", "nullable": True, "comment": None}]

    def get_table_comment(self, name: str) -> dict[str, Any]:
        return {"text": f"about {name}"}

    def get_pk_constraint(self, name: str) -> dict[str, Any]:
        return {"name": f"{name}_pk", "constrained_columns": ["id"]}

    def get_unique_constraints(self, name: str) -> list[Any]:
        return []

    def get_foreign_keys(self, name: str) -> list[Any]:
        return []


def _raises(error: Exception) -> Callable[[], list[str]]:
    def call() -> list[str]:
        raise error

    return call


def _reflect(
    monkeypatch: pytest.MonkeyPatch, inspector: Inspector, **lists: Callable[[], list[str]]
) -> list[tuple[str, str, bool]]:
    """Name, type and whether it holds constraints, of each object of the snapshot."""
    import sqlalchemy

    for name, call in lists.items():
        setattr(inspector, name, call)
    monkeypatch.setattr(sqlalchemy, "inspect", lambda engine: inspector)
    snap = SqlAdapter().reflect(source(engine="oracle"), "sqlite://", DAY)
    assert all([f.name for f in o.fields] == ["id"] for o in snap.objects)
    assert all(o.description == f"about {o.name}" for o in snap.objects)
    return [(o.name, o.object_type, bool(o.constraints)) for o in snap.objects]


@pytest.mark.usefixtures("no_standard_views")
def test_a_dialect_that_does_not_list_them_has_none(monkeypatch: pytest.MonkeyPatch) -> None:
    expected = [("t", "table", True), ("v", "view", False)]
    assert _reflect(monkeypatch, Inspector(["t"], ["v"])) == expected
    refused = {
        "get_materialized_view_names": _raises(NotImplementedError()),
        "get_foreign_table_names": _raises(NotImplementedError()),
    }
    assert _reflect(monkeypatch, Inspector(["t"], ["v"]), **refused) == expected


@pytest.mark.usefixtures("no_standard_views")
def test_one_list_is_read_when_the_dialect_lacks_the_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _reflect(
        monkeypatch,
        Inspector(["t"], []),
        get_foreign_table_names=_raises(NotImplementedError()),
        get_materialized_view_names=lambda: ["m"],
    ) == [("m", "materialized_view", False), ("t", "table", True)]
    assert _reflect(monkeypatch, Inspector(["t"], []), get_foreign_table_names=lambda: ["f"]) == [
        ("f", "external", False),
        ("t", "table", True),
    ]


@pytest.mark.usefixtures("no_standard_views")
def test_a_name_in_two_lists_is_held_once(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _reflect(
        monkeypatch,
        Inspector(["f", "m1", "t"], ["m2", "v"]),
        get_materialized_view_names=lambda: ["m2", "m1"],
        get_foreign_table_names=lambda: ["f"],
    ) == [
        ("f", "external", False),
        ("m1", "materialized_view", False),
        ("m2", "materialized_view", False),
        ("t", "table", True),
        ("v", "view", False),
    ]


@pytest.mark.parametrize("call", ["get_materialized_view_names", "get_foreign_table_names"])
def test_a_list_the_engine_does_not_answer_turns_to_the_standard_views(
    monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    from sqlalchemy.exc import OperationalError

    standard = [
        {"name": "s", "object_type": "table", "description": "about s", "fields": [dict(ID)]}
    ]
    monkeypatch.setattr(sql, "_standard_objects", lambda engine, enforced: (standard, []))
    failed = _raises(OperationalError("select", {}, Exception("no such catalog")))
    assert _reflect(monkeypatch, Inspector(["t"], ["v"]), **{call: failed}) == [
        ("s", "table", False)
    ]
