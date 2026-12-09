"""What `fact snapshot` says when a source holds what a snapshot cannot: a column name the
schemas refuse ends in one line per error and exit 1, never a traceback; foreign keys the
snapshot does not hold give one notice line."""

import json
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from factmodel.cli import app
from tests.model.helpers import dump

runner = CliRunner()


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
        "engine": "postgres",
        "location": "s",
    }
    (root / "sources" / "shop.yaml").write_text(dump(doc), encoding="utf-8")
    return root


def _column(table: str, name: str, at: int) -> dict[str, Any]:
    return {
        "table_schema": "s",
        "table_name": table,
        "column_name": name,
        "data_type": "integer",
        "is_nullable": "NO",
        "ordinal_position": at,
    }


def _export(folder: Path, views: dict[str, list[dict[str, Any]]]) -> Path:
    folder.mkdir()
    for view, rows in views.items():
        (folder / f"{view}.json").write_text(json.dumps(rows), encoding="utf-8")
    return folder


def _snapshot(root: Path, folder: Path) -> Any:
    args = ["snapshot", "--root", str(root), "--source", "shop", "--date", "2026-01-01"]
    return runner.invoke(app, [*args, "--from-export", str(folder)])


def test_a_column_name_the_schema_refuses_gives_one_line_per_error(tmp_path: Path) -> None:
    root = _model(tmp_path)
    folder = _export(
        tmp_path / "x",
        {
            "TABLES": [{"table_schema": "s", "table_name": "t", "table_type": "BASE TABLE"}],
            "COLUMNS": [_column("t", "id", 1), _column("t", "a b", 2), _column("t", "x.y", 3)],
        },
    )
    result = _snapshot(root, folder)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    lines = result.output.splitlines()
    assert len(lines) == 2
    assert all(line.startswith("snapshot objects.0.fields.") for line in lines)
    assert "Traceback" not in result.output
    assert not (root / "sources" / "snapshots" / "shop@2026-01-01.yaml").exists()


def _key(table: str, name: str, kind: str) -> dict[str, Any]:
    return {
        "constraint_schema": "s",
        "table_schema": "s",
        "table_name": table,
        "constraint_name": name,
        "constraint_type": kind,
    }


def _usage(table: str, name: str, ref: int | None) -> dict[str, Any]:
    return {
        "constraint_schema": "s",
        "table_schema": "s",
        "table_name": table,
        "constraint_name": name,
        "column_name": "id",
        "ordinal_position": 1,
        "position_in_unique_constraint": ref,
    }


def test_foreign_keys_the_snapshot_does_not_hold_give_one_notice(tmp_path: Path) -> None:
    root = _model(tmp_path)
    names = ("p", "q", "a", "b")
    folder = _export(
        tmp_path / "x",
        {
            "TABLES": [
                {"table_schema": "s", "table_name": n, "table_type": "BASE TABLE"} for n in names
            ],
            "COLUMNS": [_column(n, "id", 1) for n in names],
            "TABLE_CONSTRAINTS": [
                _key("p", "p_pkey", "PRIMARY KEY"),
                _key("q", "q_pkey", "PRIMARY KEY"),
                _key("a", "fk_x", "FOREIGN KEY"),
                _key("b", "fk_x", "FOREIGN KEY"),
            ],
            "KEY_COLUMN_USAGE": [
                _usage("p", "p_pkey", None),
                _usage("q", "q_pkey", None),
                _usage("a", "fk_x", 1),
                _usage("b", "fk_x", 1),
            ],
            "REFERENTIAL_CONSTRAINTS": [
                {
                    "constraint_schema": "s",
                    "constraint_name": "fk_x",
                    "unique_constraint_schema": "s",
                    "unique_constraint_name": target,
                }
                for target in ("p_pkey", "q_pkey")
            ],
        },
    )
    result = _snapshot(root, folder)
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[1:] == [
        "2 foreign keys the snapshot does not hold (extensions.keys_not_read)"
    ]
    text = (root / "sources" / "snapshots" / "shop@2026-01-01.yaml").read_text()
    assert "keys_not_read:\n  - a.fk_x\n  - b.fk_x\n" in text
