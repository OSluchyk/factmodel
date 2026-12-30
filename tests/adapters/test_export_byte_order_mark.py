"""A view file of the ``export`` adapter is UTF-8, with or without a byte order mark: the mark
that "CSV UTF-8" of Excel and other tools write is no part of the first column name, nor of the
JSON text. ``fact snapshot`` does the same with it as without it."""

import csv
import io
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.adapters.export import ExportAdapter
from factmodel.cli import app
from tests.adapters.helpers import source
from tests.adapters.test_snapshot_notices import _model

MARK = b"\xef\xbb\xbf"
Rows = list[dict[str, Any]]

TABLES: Rows = [
    {"TABLE_SCHEMA": schema, "TABLE_NAME": table, "TABLE_TYPE": "BASE TABLE"}
    for schema, table in (("s", "orders"), ("s", "customers"), ("other", "audit"))
]
COLUMNS: Rows = [
    {
        "TABLE_SCHEMA": schema,
        "TABLE_NAME": table,
        "COLUMN_NAME": column,
        "DATA_TYPE": "integer",
        "IS_NULLABLE": "NO",
        "ORDINAL_POSITION": 1,
    }
    for schema, table, column in (
        ("s", "orders", "customer_id"),
        ("s", "customers", "id"),
        ("other", "audit", "id"),
    )
]
KEYS = (("orders_fk", "orders", "customer_id"), ("customers_pk", "customers", "id"))
CONSTRAINTS: Rows = [
    {
        "CONSTRAINT_NAME": name,
        "CONSTRAINT_SCHEMA": "s",
        "TABLE_SCHEMA": "s",
        "TABLE_NAME": table,
        "CONSTRAINT_TYPE": "FOREIGN KEY" if name == "orders_fk" else "PRIMARY KEY",
    }
    for name, table, _ in KEYS
]
USAGE: Rows = [
    {
        "CONSTRAINT_NAME": name,
        "CONSTRAINT_SCHEMA": "s",
        "TABLE_SCHEMA": "s",
        "TABLE_NAME": table,
        "COLUMN_NAME": column,
        "ORDINAL_POSITION": 1,
    }
    for name, table, column in KEYS
]
REFERENTIAL: Rows = [
    {
        "CONSTRAINT_NAME": "orders_fk",
        "CONSTRAINT_SCHEMA": "s",
        "UNIQUE_CONSTRAINT_SCHEMA": "s",
        "UNIQUE_CONSTRAINT_NAME": "customers_pk",
    }
]
VIEWS = {
    "TABLES": TABLES,
    "COLUMNS": COLUMNS,
    "TABLE_CONSTRAINTS": CONSTRAINTS,
    "KEY_COLUMN_USAGE": USAGE,
    "REFERENTIAL_CONSTRAINTS": REFERENTIAL,
}


def _bytes(rows: Rows, form: str) -> bytes:
    if form == "json":
        return json.dumps(rows, ensure_ascii=False).encode()
    text = io.StringIO()
    writer = csv.DictWriter(text, list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return text.getvalue().encode()


def _save(folder: Path, views: dict[str, Rows], form: str, marked: tuple[str, ...]) -> None:
    folder.mkdir(parents=True)
    for view, rows in views.items():
        mark = MARK if view in marked else b""
        (folder / f"{view}.{form}").write_bytes(mark + _bytes(rows, form))


def _run(at: Path, views: dict[str, Rows], form: str, marked: tuple[str, ...], flag: bool) -> Any:
    """What ``fact snapshot`` says, and every file under ``sources`` but the export after it."""
    at.mkdir()
    root = _model(at)
    folder = at / "x" if flag else root / "sources" / "exports" / "shop"
    _save(folder, views, form, marked)
    args = ["snapshot", "--root", str(root), "--source", "shop", "--date", "2026-01-02"]
    result = CliRunner().invoke(app, [*args, "--from-export", str(folder)] if flag else args)
    assert result.exception is None or isinstance(result.exception, SystemExit)
    files = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted((root / "sources").rglob("*"))
        if path.is_file() and "exports" not in path.parts
    }
    return result.exit_code, result.stdout, result.stderr, files


@pytest.mark.parametrize("flag", [True, False], ids=["from-export", "default-folder"])
@pytest.mark.parametrize("form", ["json", "csv"])
@pytest.mark.parametrize("marked", [tuple(VIEWS), *((view,) for view in VIEWS)], ids="+".join)
def test_a_view_file_with_the_mark_reads_as_without_it(
    tmp_path: Path, form: str, marked: tuple[str, ...], flag: bool
) -> None:
    plain = _run(tmp_path / "plain", VIEWS, form, (), flag)
    code, _, stderr, files = plain
    assert (code, stderr) == (0, "")
    text = files["sources/snapshots/shop@2026-01-02.yaml"].decode()
    names = [line for line in text.splitlines() if line.startswith("- name: ")]
    # the schema of the location only: ``audit`` is in another one
    assert names == ["- name: customers", "- name: orders"]
    assert "object: customers" in text
    assert _run(tmp_path / "marked", VIEWS, form, marked, flag) == plain


def test_empty_json_views_with_the_mark_hold_no_object(tmp_path: Path) -> None:
    empty: dict[str, Rows] = {"TABLES": [], "COLUMNS": []}
    code, stdout, stderr, files = _run(tmp_path / "m", empty, "json", tuple(empty), True)
    assert (code, stdout) == (1, "")
    (line,) = stderr.splitlines()
    assert line.startswith(
        "source 'shop': the read holds no object, neither a table nor a view; no snapshot was "
        "written and current_pin is kept."
    )
    assert not [name for name in files if name.endswith(".yaml") and "/snapshots/" in name]
    assert b"current_pin" not in files["sources/shop.yaml"]


@pytest.mark.parametrize("form", ["json", "csv"])
def test_the_extra_views_of_a_flavour_may_have_the_mark(tmp_path: Path, form: str) -> None:
    views: dict[str, Rows] = {
        "TABLES": TABLES,
        "COLUMNS": COLUMNS,
        "TABLE_CONSTRAINTS": CONSTRAINTS,
        "KEY_COLUMN_USAGE": USAGE,
        "COLUMN_FIELD_PATHS": [
            {
                "TABLE_NAME": "orders",
                "COLUMN_NAME": "customer_id",
                "FIELD_PATH": "customer_id",
                "DATA_TYPE": "INT64",
                "DESCRIPTION": "Who ordered",
            }
        ],
        "TABLE_OPTIONS": [
            {"TABLE_NAME": "orders", "OPTION_NAME": "description", "OPTION_VALUE": '"All orders"'}
        ],
        "CONSTRAINT_COLUMN_USAGE": [
            {"TABLE_NAME": "customers", "COLUMN_NAME": "id", "CONSTRAINT_NAME": "orders_fk"}
        ],
    }
    src = source(adapter="export", engine="bigquery", location="project.s")
    _save(tmp_path / "marked", views, form, tuple(views))
    _save(tmp_path / "plain", views, form, ())
    snap = ExportAdapter().read(tmp_path / "marked", src, "2026-01-02")
    assert snap == ExportAdapter().read(tmp_path / "plain", src, "2026-01-02")
    orders = next(o for o in snap.objects if o.name == "orders")
    assert (orders.description, orders.fields[0].description) == ("All orders", "Who ordered")
    assert [k.name for k in orders.constraints or []] == ["orders_fk"]


@pytest.mark.parametrize("form", ["json", "csv"])
def test_the_character_elsewhere_is_part_of_the_value(tmp_path: Path, form: str) -> None:
    """Only the mark that starts the file is dropped, not one in a later value."""
    views: dict[str, Rows] = {
        "TABLES": TABLES[:1],
        "COLUMNS": [{**COLUMNS[0], "COLUMN_NAME": "\ufeffid"}],
    }
    src = source(adapter="export", engine="postgres", location="s")
    for marked in ((), ("COLUMNS",)):
        folder = tmp_path / f"x{len(marked)}"
        _save(folder, views, form, marked)
        snap = ExportAdapter().read(folder, src, "2026-01-02")
        assert [f.name for o in snap.objects for f in o.fields] == ["\ufeffid"]


@pytest.mark.parametrize("form", ["json", "csv"])
@pytest.mark.parametrize("size", [1, 2])
def test_a_part_of_the_mark_is_not_an_empty_file(tmp_path: Path, form: str, size: int) -> None:
    _save(tmp_path / "x", {"TABLES": TABLES, "COLUMNS": COLUMNS}, form, ())
    (tmp_path / "x" / f"COLUMNS.{form}").write_bytes(MARK[:size])
    src = source(adapter="export", engine="postgres", location="s")
    with pytest.raises(UnicodeDecodeError):
        ExportAdapter().read(tmp_path / "x", src, "2026-01-02")
