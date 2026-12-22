"""A list of values is read the same way by every adapter: the class of its element, with
``repeated: true`` (D-013, the neutral parts of a snapshot are the same whoever read them)."""

import uuid
from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters.export import standard_fields
from factmodel.adapters.git import read_ddl
from factmodel.adapters.sql import SqlAdapter
from factmodel.adapters.types import element
from factmodel.model.types import SnapshotField
from factmodel.sync.drift import same_class
from tests.adapters.helpers import PG_DSN, needs_pg, source
from tests.adapters.test_duckdb import _duckdb, needs_duckdb

# one PostgreSQL table: every column twice, as one value and as a list of it
ELEMENTS = {
    "t": "TEXT",
    "vc": "VARCHAR(10)",
    "ch": "CHAR(3)",
    "i": "INTEGER",
    "si": "SMALLINT",
    "bi": "BIGINT",
    "n": "NUMERIC(10,2)",
    "r": "REAL",
    "dp": "DOUBLE PRECISION",
    "b": "BOOLEAN",
    "d": "DATE",
    "tm": "TIME",
    "ts": "TIMESTAMP",
    "tz": "TIMESTAMPTZ",
    "iv": "INTERVAL",
    "by": "BYTEA",
    "j": "JSONB",
    "u": "UUID",
}
COLUMNS = [f"{name} {text}, {name}_list {text}[]" for name, text in ELEMENTS.items()]
PG_TABLE = (
    "CREATE TABLE lists (id INTEGER NOT NULL, "
    + ", ".join(COLUMNS)
    + ", sized INTEGER[3], required TEXT[] NOT NULL, grid INTEGER[][], word INTEGER ARRAY)"
)


def _neutral(field: dict[str, Any] | SnapshotField) -> tuple[str, str | None, bool, bool]:
    f = field if isinstance(field, SnapshotField) else SnapshotField.model_validate(field)
    return f.name, f.type_class, bool(f.repeated), f.nullable


@pytest.mark.parametrize(
    ("text", "inner"),
    [
        ("VARCHAR[]", "VARCHAR"),
        ("INTEGER[3]", "INTEGER"),
        ("DECIMAL(10,2)[]", "DECIMAL(10,2)"),
        ("STRUCT(x INTEGER)[]", "STRUCT(x INTEGER)"),
        ("INTEGER[][]", "INTEGER[]"),
        ("VARCHAR", None),
        ("ARRAY", None),
        ("ARRAY<STRING>", None),
        ("[]", None),
    ],
)
def test_the_element_of_a_list_a_catalog_writes_with_brackets(text: str, inner: str | None) -> None:
    assert element(text) == inner


def test_the_standard_views_give_a_list_as_its_element() -> None:
    rows = [
        {"column_name": "tags", "data_type": "VARCHAR[]", "ordinal_position": 1},
        {"column_name": "name", "data_type": "VARCHAR", "ordinal_position": 2},
    ]
    assert standard_fields(rows) == [
        {
            "name": "tags",
            "type": "VARCHAR",
            "type_class": "text",
            "nullable": True,
            "repeated": True,
        },
        {"name": "name", "type": "VARCHAR", "type_class": "text", "nullable": True},
    ]


@needs_pg
def test_postgres_ddl_and_catalog_give_one_reading_of_every_field() -> None:
    """#91: `tags TEXT[]` was `text` with `repeated` from DDL and `array` from the catalog."""
    from sqlalchemy import create_engine, text

    assert PG_DSN is not None
    schema = f"t_{uuid.uuid4().hex[:8]}"
    engine = create_engine(PG_DSN)
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        conn.execute(text(f'SET search_path TO "{schema}"'))
        conn.execute(text(PG_TABLE))
    try:
        url = f"{PG_DSN}?options=-csearch_path%3D{schema}"
        snap = SqlAdapter().reflect(source(engine="postgres", location="shop"), url, "2026-11-01")
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()
    objects, _ = read_ddl(PG_TABLE, "postgres", True)
    declared = {f["name"]: f for f in objects[0]["fields"]}
    deployed = {f.name: f for f in snap.objects[0].fields}
    assert list(declared) == list(deployed) and len(declared) == 2 * len(ELEMENTS) + 5
    # the catalog keeps no count of dimensions: a list of lists is a list there
    grid = declared.pop("grid"), deployed.pop("grid")
    assert _neutral(grid[0])[1:] == ("array", True, True)
    assert _neutral(grid[1])[1:] == ("integer", True, True)
    assert same_class(SnapshotField.model_validate(grid[0]), grid[1])
    assert [_neutral(f) for f in declared.values()] == [_neutral(f) for f in deployed.values()]
    lists = [f for f in deployed.values() if f.repeated]
    assert len(lists) == len(ELEMENTS) + 3 and not any(f.type_class == "array" for f in lists)
    for name, kind in ELEMENTS.items():
        one, many = deployed[name], deployed[f"{name}_list"]
        assert (many.type, many.type_class) == (one.type, one.type_class), kind
    assert _neutral(deployed["required"]) == ("required", "text", True, False)


@needs_duckdb
@pytest.mark.filterwarnings("ignore")
def test_duckdb_ddl_and_catalog_give_one_reading_of_every_field(tmp_path: Path) -> None:
    ddl = (
        "CREATE TABLE lists (id INTEGER NOT NULL, tags VARCHAR[], sized VARCHAR[3], "
        "amounts DECIMAL(10,2)[], grid INTEGER[][], pair STRUCT(x INTEGER), "
        "pairs STRUCT(x INTEGER)[], names MAP(VARCHAR, INTEGER), name VARCHAR)"
    )
    url = _duckdb(tmp_path / "lists.duckdb", ddl)
    snap = SqlAdapter().reflect(source(engine="duckdb", location="shop"), url, "2026-11-01")
    objects, _ = read_ddl(ddl, "duckdb", True)
    deployed = [_neutral(f) for f in snap.objects[0].fields]
    assert deployed == [_neutral(f) for f in objects[0]["fields"]]
    assert deployed == [
        ("id", "integer", False, False),
        ("tags", "text", True, True),
        ("sized", "text", True, True),
        ("amounts", "decimal", True, True),
        ("grid", "array", True, True),
        ("pair", "struct", False, True),
        ("pairs", "struct", True, True),
        ("names", "other", False, True),
        ("name", "text", False, True),
    ]
