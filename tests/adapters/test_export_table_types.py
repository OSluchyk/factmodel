"""The `table_type` of an exported `TABLES` row: which kinds give which object type, and that
every other kind stops the read."""

import csv
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.adapters.base import AdapterError
from factmodel.adapters.export import build
from factmodel.cli import app
from factmodel.model.types import Snapshot
from tests.adapters.helpers import source
from tests.model.helpers import dump

runner = CliRunner()

NEW_KINDS = {
    "MANAGED": "table",
    "MANAGED_SHALLOW_CLONE": "table",
    "STREAMING_TABLE": "table",
    "EVENT TABLE": "table",
    "MATERIALIZED_VIEW": "materialized_view",
    "EXTERNAL TABLE": "external",
    "EXTERNAL_SHALLOW_CLONE": "external",
    # compared without letter case
    "managed": "table",
    "Streaming_Table": "table",
    "external table": "external",
}
KINDS_READ_BEFORE = {
    "BASE TABLE": "table",
    "TABLE": "table",
    "SNAPSHOT": "table",
    "CLONE": "table",
    "VIEW": "view",
    "MATERIALIZED VIEW": "materialized_view",
    "EXTERNAL": "external",
    "FOREIGN": "external",
    "FOREIGN TABLE": "external",
}
OTHER_KINDS = [
    "TEMPORARY TABLE",
    "LOCAL TEMPORARY",
    "local temporary",
    "GLOBAL TEMPORARY",
    "SYSTEM VIEW",
    "DYNAMIC TABLE",
    "STREAMING TABLE",
    "EXTERNAL_TABLE",
    "VIEW ",
    " BASE TABLE",
    "",
    None,
]
ENGINES = ["generic", "snowflake", "databricks", "bigquery", "postgres"]


def _rows(*tables: tuple[str, str | None], schema: str = "s") -> dict[str, list[dict[str, Any]]]:
    """Each table has one column `id`, its primary key."""
    names = [{"table_schema": schema, "table_name": name} for name, _ in tables]
    keys = [{**n, "constraint_name": f"{n['table_name']}_pk"} for n in names]
    column = {"column_name": "id", "ordinal_position": 1}
    return {
        "TABLES": [{**n, "table_type": kind} for n, (_, kind) in zip(names, tables, strict=True)],
        "COLUMNS": [{**n, **column, "data_type": "INT"} for n in names],
        "TABLE_CONSTRAINTS": [{**k, "constraint_type": "PRIMARY KEY"} for k in keys],
        "KEY_COLUMN_USAGE": [{**k, **column} for k in keys],
    }


def _build(rows: dict[str, list[dict[str, Any]]], engine: str = "databricks") -> Snapshot:
    return build(rows, source=source(engine=engine, location="db.s"), taken_on="2026-01-01")


def _held(snap: Snapshot) -> list[Any]:
    return [
        (o.name, o.object_type, [f.name for f in o.fields], [c.constraint_type for c in keys])
        for o in snap.objects
        for keys in [o.constraints or []]
    ]


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(("kind", "object_type"), NEW_KINDS.items())
def test_a_documented_kind_gives_its_object_type(kind: str, object_type: str, engine: str) -> None:
    snap = _build(_rows(("o", kind)), engine)
    assert _held(snap) == [("o", object_type, ["id"], ["primary_key"])]


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(("kind", "object_type"), KINDS_READ_BEFORE.items())
def test_a_kind_read_before_keeps_its_object_type(kind: str, object_type: str, engine: str) -> None:
    snap = _build(_rows(("o", kind)), engine)
    assert _held(snap) == [("o", object_type, ["id"], ["primary_key"])]


@pytest.mark.parametrize("kind", OTHER_KINDS)
def test_any_other_kind_stops_the_read(kind: str | None) -> None:
    with pytest.raises(AdapterError) as stop:
        _build(_rows(("o", kind)))
    assert str(stop.value) == f"unknown table_type {kind!r} for o"


def test_a_temporary_table_beside_a_table_stops_the_read() -> None:
    with pytest.raises(AdapterError) as stop:
        _build(_rows(("o", "BASE TABLE"), ("tmp", "TEMPORARY TABLE")))
    assert str(stop.value) == "unknown table_type 'TEMPORARY TABLE' for tmp"


def test_a_row_of_another_schema_is_dropped_before_its_kind_is_read() -> None:
    here = _rows(("o", "BASE TABLE"))
    there = _rows(("x", "DYNAMIC TABLE"), schema="z")
    snap = _build({view: here[view] + there[view] for view in here})
    assert [o.name for o in snap.objects] == ["o"]


def _model(tmp_path: Path) -> Path:
    root = tmp_path / "model"
    assert runner.invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    doc = {
        "kind": "source",
        "id": "shop",
        "title": "Shop",
        "source_kind": "warehouse",
        "access_mode": "export_file",
        "adapter": "export",
        "engine": "databricks",
        "location": "db.s",
    }
    (root / "sources" / "shop.yaml").write_text(dump(doc), encoding="utf-8")
    return root


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _snapshot(root: Path, folder: Path) -> tuple[Any, Path]:
    args = ["snapshot", "--root", str(root), "--source", "shop", "--date", "2026-01-01"]
    result = runner.invoke(app, [*args, "--from-export", str(folder)])
    return result, root / "sources" / "snapshots" / "shop@2026-01-01.yaml"


def test_a_managed_table_is_read_from_csv_files(tmp_path: Path) -> None:
    root, folder = _model(tmp_path), tmp_path / "x"
    folder.mkdir()
    rows = _rows(("o", "MANAGED"))
    for view in ("TABLES", "COLUMNS"):
        _write_csv(folder / f"{view}.csv", rows[view])
    result, written = _snapshot(root, folder)
    assert result.exit_code == 0, result.output
    assert "object_type: table\n" in written.read_text(encoding="utf-8")


def test_an_external_table_is_read_from_json_with_upper_case_keys(tmp_path: Path) -> None:
    root, folder = _model(tmp_path), tmp_path / "x"
    folder.mkdir()
    rows = _rows(("o", "EXTERNAL TABLE"))
    for view in ("TABLES", "COLUMNS"):
        upper = [{key.upper(): value for key, value in row.items()} for row in rows[view]]
        (folder / f"{view}.json").write_text(json.dumps(upper), encoding="utf-8")
    result, written = _snapshot(root, folder)
    assert result.exit_code == 0, result.output
    assert "object_type: external\n" in written.read_text(encoding="utf-8")


def test_a_temporary_table_in_a_file_writes_no_snapshot(tmp_path: Path) -> None:
    root, folder = _model(tmp_path), tmp_path / "x"
    folder.mkdir()
    rows = _rows(("o", "BASE TABLE"), ("tmp", "TEMPORARY TABLE"))
    for view in ("TABLES", "COLUMNS"):
        _write_csv(folder / f"{view}.csv", rows[view])
    result, written = _snapshot(root, folder)
    assert result.exit_code == 1
    assert "unknown table_type 'TEMPORARY TABLE' for tmp" in result.output
    assert not written.exists()
