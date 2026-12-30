"""The ``sql`` adapter reads the standard INFORMATION_SCHEMA views of one catalog: a session
that lists two stops with one line, so an object is never written twice and the columns and
keys of two tables are never joined."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from factmodel.adapters.base import AdapterError
from factmodel.adapters.sql import SqlAdapter, _standard_objects
from tests.adapters.helpers import source

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("duckdb_engine") is None, reason="extra [duckdb] not installed"
)

FIRST = (
    "CREATE SCHEMA s; CREATE TABLE s.p (id INT PRIMARY KEY);"
    "CREATE TABLE s.o (id INT PRIMARY KEY, p_id INT REFERENCES s.p (id));"
)
Found = list[tuple[str, list[str], list[str]]]
FIRST_READ: Found = [
    ("o", ["id", "p_id"], ["foreign_key", "primary_key"]),
    ("p", ["id"], ["primary_key"]),
]


def _message(*catalogs: str) -> str:
    named = ", ".join(repr(c) for c in catalogs)
    return (
        f"the standard views list {len(catalogs)} catalogs ({named}); a snapshot names an object "
        "without its catalog, so a source reads one catalog: connect with a session that lists "
        "one of them"
    )


def _found(engine: Any) -> Found:
    return [
        (
            o["name"],
            [f["name"] for f in o["fields"]],
            sorted(c["constraint_type"] for c in o.get("constraints") or []),
        )
        for o in _standard_objects(engine, True)[0]
    ]


def _attached(folder: Path, other: str) -> Any:
    """A DuckDB file first_db, with a second file attached as other_db that holds ``other``."""
    import duckdb
    from sqlalchemy import create_engine, event

    first, second = folder / "first_db.duckdb", folder / "second.duckdb"
    for path, ddl in ((first, FIRST), (second, other)):
        with duckdb.connect(str(path)) as conn:
            conn.execute(ddl)
    engine = create_engine(f"duckdb:///{first}")

    @event.listens_for(engine, "connect")
    def attach(dbapi: Any, _: Any) -> None:
        dbapi.execute(f"ATTACH '{second}' AS other_db")

    return engine


class _Rows:
    """An engine whose views hold these rows."""

    url = SimpleNamespace(database="shop")
    dialect = SimpleNamespace(name="other")

    def __init__(self, **views: list[dict[str, Any]]) -> None:
        self.views = views

    def connect(self) -> "_Rows":
        return self

    def __enter__(self) -> "_Rows":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, statement: Any) -> Any:
        rows = self.views.get(str(statement).rsplit(".", 1)[-1].upper(), [])
        return SimpleNamespace(mappings=lambda: rows)

    def dispose(self) -> None:
        return None


def _table(name: str, schema: str = "s", **catalog: str | None) -> dict[str, Any]:
    return {**catalog, "table_schema": schema, "table_name": name, "table_type": "BASE TABLE"}


def _column(table: str, name: str, schema: str = "s", **catalog: str | None) -> dict[str, Any]:
    return {
        **catalog,
        "table_schema": schema,
        "table_name": table,
        "column_name": name,
        "ordinal_position": 1,
        "is_nullable": "YES",
        "data_type": "INT",
    }


def _key(**catalog: str | None) -> dict[str, Any]:
    return {
        **catalog,
        "constraint_schema": "s",
        "constraint_name": "pk",
        "table_schema": "s",
        "table_name": "p",
    }


@pytest.mark.parametrize(
    "other",
    [
        "CREATE SCHEMA s; CREATE TABLE s.x (id INT PRIMARY KEY); CREATE TABLE s.o (name VARCHAR);",
        "CREATE SCHEMA t; CREATE TABLE t.x (id INT PRIMARY KEY);",
    ],
    ids=["one schema name in both", "no name twice"],
)
def test_two_catalogs_stop_with_one_line(tmp_path: Path, other: str) -> None:
    engine = _attached(tmp_path, other)
    try:
        with pytest.raises(AdapterError) as raised:
            _standard_objects(engine, True)
    finally:
        engine.dispose()
    assert str(raised.value) == _message("first_db", "other_db")


def test_an_attached_catalog_without_a_table_changes_nothing(tmp_path: Path) -> None:
    engine = _attached(tmp_path, "SELECT 1")
    try:
        assert sorted(_found(engine)) == FIRST_READ
    finally:
        engine.dispose()


C1: dict[str, str | None] = {"table_catalog": "c1"}
KEY = {**_key(), "constraint_type": "PRIMARY KEY"}
USE = {**_key(), "column_name": "id", "ordinal_position": 1}


@pytest.mark.parametrize(
    "views",
    [
        {"TABLES": [_table("p", **C1), _table("q", table_catalog="c2")]},
        {"COLUMNS": [_column("p", "id", **C1), _column("p", "name", table_catalog="c2")]},
        {"COLUMNS": [_column("p", "id", **C1), _column("p", "name", table_catalog="C1")]},
        {"TABLE_CONSTRAINTS": [{**KEY, "constraint_catalog": "c2"}]},
        {"KEY_COLUMN_USAGE": [{**USE, "constraint_catalog": "c2"}]},
        {"KEY_COLUMN_USAGE": [{**USE, "table_catalog": "", "constraint_catalog": "c2"}]},
    ],
    ids=[
        "TABLES",
        "COLUMNS",
        "another letter case",
        "TABLE_CONSTRAINTS",
        "KEY_COLUMN_USAGE",
        "an empty table_catalog",
    ],
)
def test_a_second_catalog_in_any_view_stops(views: dict[str, list[dict[str, Any]]]) -> None:
    held = {"TABLES": [_table("p", **C1)], "COLUMNS": [_column("p", "id", **C1)]}
    with pytest.raises(AdapterError) as raised:
        _standard_objects(_Rows(**{**held, **views}), True)
    second = "C1" if "C1" in str(views) else "c2"
    assert str(raised.value) == _message(*sorted(("c1", second)))


def test_the_catalog_of_the_table_comes_before_that_of_the_constraint() -> None:
    both: dict[str, str | None] = {**C1, "constraint_catalog": "c2"}
    engine = _Rows(
        TABLES=[_table("p", **C1)],
        COLUMNS=[_column("p", "id", **C1)],
        TABLE_CONSTRAINTS=[{**KEY, **both}],
        KEY_COLUMN_USAGE=[{**USE, **both}],
    )
    assert _found(engine) == [("p", ["id"], ["primary_key"])]


def test_two_catalogs_are_named_before_one_name_in_two_schemas() -> None:
    tables = [_table("p", **C1), _table("p", "t", table_catalog="c2")]
    with pytest.raises(AdapterError, match="a source reads one catalog"):
        _standard_objects(_Rows(TABLES=tables, COLUMNS=[]), True)


@pytest.mark.parametrize("none", [{}, {"table_catalog": None}, {"table_catalog": ""}])
@pytest.mark.parametrize("named", [{}, C1])
def test_a_row_that_names_no_catalog_is_kept(
    named: dict[str, str | None], none: dict[str, str | None]
) -> None:
    engine = _Rows(
        TABLES=[_table("p", **named), _table("q", **none)],
        COLUMNS=[_column("p", "id", **named), _column("q", "id", **none)],
    )
    assert _found(engine) == [("p", ["id"], []), ("q", ["id"], [])]


def test_the_catalog_of_a_system_schema_is_not_counted() -> None:
    system = "information_schema"
    second: dict[str, str | None] = {"table_catalog": "c2"}
    engine = _Rows(
        TABLES=[_table("p", **C1), _table("tables", system, **second)],
        COLUMNS=[_column("p", "id", **C1), _column("tables", "x", system, **second)],
    )
    assert _found(engine) == [("p", ["id"], [])]


def test_the_adapter_stops_and_gives_no_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlalchemy

    second: dict[str, str | None] = {"table_catalog": "c2"}
    engine = _Rows(
        TABLES=[_table("p", **C1), _table("p", **second)],
        COLUMNS=[_column("p", "id", **C1), _column("p", "name", **second)],
    )

    def cannot_reflect(_: Any) -> Any:
        raise NotImplementedError

    monkeypatch.setattr(sqlalchemy, "inspect", cannot_reflect)
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda url: engine)
    with pytest.raises(AdapterError) as raised:
        SqlAdapter().reflect(source(adapter="sql", engine="duckdb"), "duckdb:///x", "2026-12-30")
    assert str(raised.value) == _message("c1", "c2")
