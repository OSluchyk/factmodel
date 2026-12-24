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
from factmodel.model.types import Snapshot, SnapshotField
from factmodel.sync.drift import drift, same_class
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
    + ", sized INTEGER[3], word INTEGER ARRAY, required TEXT[] NOT NULL, grid INTEGER[][])"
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
    # PostgreSQL keeps no count of dimensions: a list of lists is a list, from both (D-040)
    assert (
        _neutral(declared["grid"])
        == _neutral(deployed["grid"])
        == (
            "grid",
            "integer",
            True,
            True,
        )
    )
    assert [_neutral(f) for f in declared.values()] == [_neutral(f) for f in deployed.values()]
    lists = [f for f in deployed.values() if f.repeated]
    assert len(lists) == len(ELEMENTS) + 4 and not any(f.type_class == "array" for f in lists)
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


def _column(ddl: str, dialect: str) -> SnapshotField:
    objects, _ = read_ddl(f"CREATE TABLE lists ({ddl});", dialect, True)
    return SnapshotField.model_validate(objects[0]["fields"][0])


def test_a_duckdb_list_that_becomes_a_list_of_lists_is_a_change_of_class() -> None:
    """D-040, item 3: DuckDB keeps the dimensions, so the two reads differ."""
    one, two = _column("a INTEGER[]", "duckdb"), _column("a INTEGER[][]", "duckdb")
    assert (one.type_class, one.repeated) == ("integer", True)
    assert (two.type_class, two.repeated) == ("array", True)
    assert not same_class(one, two) and not same_class(two, one)
    doc: dict[str, Any] = {"kind": "snapshot", "source": "shop", "engine": "duckdb"}
    doc |= {"target": "shop", "taken_on": "2026-11-01"}
    snaps = [
        Snapshot.model_validate(
            {**doc, "objects": [{"name": "lists", "object_type": "table", "fields": [field]}]}
        )
        for field in (one, two)
    ]
    assert [(i.field, i.kind, i.detail) for i in drift(snaps[0], snaps[1], {})] == [
        ("a", "type_class_change", "array of integer -> array of array of integer")
    ]
    # a read that knows a list and not its element equals both
    unknown = SnapshotField.model_validate(
        {"name": "a", "type": "ARRAY", "type_class": "array", "nullable": True}
    )
    assert same_class(unknown, one) and same_class(unknown, two)


@pytest.mark.parametrize("ddl", ["a INT[][]", "a INT[3][3]", "a INT[][][]", "a INT ARRAY"])
def test_the_postgres_ddl_reader_writes_a_list_of_lists_as_a_list(ddl: str) -> None:
    field = _column(ddl, "postgres")
    assert (field.type, field.type_class, field.repeated) == ("INT", "integer", True)
