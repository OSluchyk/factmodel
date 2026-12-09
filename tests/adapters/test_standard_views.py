"""The readers of the standard INFORMATION_SCHEMA views pair columns and keys with a table by
schema and name: one name in two schemas stops with one line, and tables of two schemas never
share columns or keys. Run on DuckDB, which has every view."""

import importlib.util
from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters.base import AdapterError
from factmodel.adapters.export import build, standard_queries
from factmodel.adapters.sql import _standard_objects
from tests.adapters.helpers import source

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("duckdb_engine") is None, reason="extra [duckdb] not installed"
)

# the same constraint names in both schemas: DuckDB names a key after its table and columns
TWO_TABLES = (
    "CREATE SCHEMA s1; CREATE SCHEMA s2;"
    "CREATE TABLE s1.t (id INT PRIMARY KEY, a INT);"
    "CREATE TABLE s2.t (id INT PRIMARY KEY, b INT, c INT);"
)
# two tables of different names whose keys DuckDB names alike (t_x_id_pkey), and a foreign
# key to one of them
TWO_NAMES = (
    "CREATE SCHEMA s1; CREATE SCHEMA s2;"
    "CREATE TABLE s1.t_x (id INT PRIMARY KEY, a INT);"
    "CREATE TABLE s2.t (x_id INT PRIMARY KEY, b INT);"
    "CREATE TABLE s2.u (id INT, ref INT REFERENCES s2.t (x_id), PRIMARY KEY (id, ref));"
)


def _url(path: Path, ddl: str) -> str:
    import duckdb

    conn = duckdb.connect(str(path))
    try:
        conn.execute(ddl)
    finally:
        conn.close()
    return f"duckdb:///{path}"


def _rows(url: str) -> dict[str, list[dict[str, Any]]]:
    """What the export adapter's queries give, as the export files would hold it."""
    from sqlalchemy import create_engine, text

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            return {
                view: [dict(r) for r in conn.execute(text(sql)).mappings()]
                for view, sql in standard_queries("information_schema.", None).items()
            }
    finally:
        engine.dispose()


def _export(url: str) -> list[dict[str, Any]]:
    rows = _rows(url)
    rows = {
        v: [r for r in items if r.get("table_schema", "s") != "main"] for v, items in rows.items()
    }
    snap = build(rows, source=source(engine="duckdb"), taken_on="2026-12-05")
    return [o.model_dump(mode="json", exclude_none=True) for o in snap.objects]


def _fallback(url: str) -> list[dict[str, Any]]:
    from sqlalchemy import create_engine

    engine = create_engine(url)
    try:
        return _standard_objects(engine, True)[0]
    finally:
        engine.dispose()


READERS = {"export": _export, "sql fallback": _fallback}


@pytest.mark.parametrize("reader", READERS.values(), ids=READERS.keys())
def test_one_name_in_two_schemas_stops_with_one_line(tmp_path: Path, reader: Any) -> None:
    url = _url(tmp_path / "db.duckdb", TWO_TABLES)
    with pytest.raises(AdapterError) as raised:
        reader(url)
    hint = {
        _export: "set location to the schema to read",
        _fallback: "connect as a user that sees one of them",
    }[reader]
    assert str(raised.value) == (
        "'t' is in two schemas (s1, s2); a snapshot names an object without its schema, so a "
        f"source reads one schema: {hint}"
    )


@pytest.mark.parametrize("reader", READERS.values(), ids=READERS.keys())
def test_tables_of_two_schemas_keep_their_own_columns_and_keys(tmp_path: Path, reader: Any) -> None:
    url = _url(tmp_path / "db.duckdb", TWO_NAMES)
    objects = {o["name"]: o for o in reader(url)}
    assert {n: [f["name"] for f in o["fields"]] for n, o in objects.items()} == {
        "t_x": ["id", "a"],
        "t": ["x_id", "b"],
        "u": ["id", "ref"],
    }
    keys = {
        n: sorted(
            (c["constraint_type"], tuple(c["fields"]), str(c.get("references")))
            for c in o.get("constraints") or []
        )
        for n, o in objects.items()
    }
    assert keys == {
        "t_x": [("primary_key", ("id",), "None")],
        "t": [("primary_key", ("x_id",), "None")],
        "u": [
            ("foreign_key", ("ref",), str({"object": "t", "fields": ["x_id"]})),
            ("primary_key", ("id", "ref"), "None"),
        ],
    }


def test_an_export_without_schema_columns_pairs_by_name() -> None:
    rows: dict[str, list[dict[str, Any]]] = {
        "TABLES": [{"table_name": "o", "table_type": "BASE TABLE"}],
        "COLUMNS": [
            {"table_name": "o", "column_name": "id", "ordinal_position": 1, "data_type": "INT"}
        ],
        "TABLE_CONSTRAINTS": [
            {"table_name": "o", "constraint_name": "o_pk", "constraint_type": "PRIMARY KEY"}
        ],
        "KEY_COLUMN_USAGE": [
            {
                "table_name": "o",
                "constraint_name": "o_pk",
                "column_name": "id",
                "ordinal_position": 1,
            }
        ],
        "REFERENTIAL_CONSTRAINTS": [],
    }
    snap = build(rows, source=source(engine="duckdb"), taken_on="2026-12-05")
    assert [(c.constraint_type, c.fields) for c in snap.objects[0].constraints or []] == [
        ("primary_key", ["id"])
    ]
