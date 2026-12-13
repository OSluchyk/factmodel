"""What `fact snapshot` says when a source holds what a snapshot cannot: a column whose name
the schemas refuse is left out and listed; a value they still refuse ends in one line per
error, with the value, and exit 1, never a traceback; foreign keys the snapshot does not hold
give one notice line."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.adapters.export import ExportAdapter
from factmodel.cli import app
from factmodel.model.types import Snapshot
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


def test_a_column_the_model_cannot_hold_is_left_out_and_listed(tmp_path: Path) -> None:
    root = _model(tmp_path)
    folder = _export(
        tmp_path / "x",
        {
            "TABLES": [{"table_schema": "s", "table_name": "t", "table_type": "BASE TABLE"}],
            "COLUMNS": [_column("t", "id", 1), _column("t", "a b", 2), _column("t", "x.y", 3)],
        },
    )
    result = _snapshot(root, folder)
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[1:] == [
        "3 tables and columns read in part (extensions.read_in_part)"
    ]
    text = (root / "sources" / "snapshots" / "shop@2026-01-01.yaml").read_text()
    assert "read_in_part:\n  - t\n  - t.a b\n  - t.x.y\n" in text
    assert "name: id" in text and "a b" not in text.split("extensions:")[0]


def test_a_value_the_schema_still_refuses_is_printed_in_its_error_line(tmp_path: Path) -> None:
    root = _model(tmp_path)
    empty = {**_column("t", "id", 1), "data_type": ""}
    folder = _export(
        tmp_path / "x",
        {
            "TABLES": [{"table_schema": "s", "table_name": "t", "table_type": "BASE TABLE"}],
            "COLUMNS": [empty, _column("t", "Note Id", 2)],
        },
    )
    result = _snapshot(root, folder)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert result.output.splitlines() == [
        "snapshot objects.0.fields.0.type: '': String should have at least 1 character"
    ]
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


def test_the_error_line_of_a_missing_key_prints_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the input of a missing key is the object that lacks it: the line names the place only
    root = _model(tmp_path)
    folder = _export(
        tmp_path / "x",
        {
            "TABLES": [{"table_schema": "s", "table_name": "t", "table_type": "BASE TABLE"}],
            "COLUMNS": [_column("t", "id", 1)],
        },
    )
    real = ExportAdapter.read

    def read(self: ExportAdapter, path: Path, source: Any) -> Snapshot:
        doc = real(self, path, source).model_dump(mode="json", by_alias=True, exclude_none=True)
        del doc["objects"][0]["fields"][0]["type"]
        return Snapshot.model_validate(doc)

    monkeypatch.setattr(ExportAdapter, "read", read)
    result = _snapshot(root, folder)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert result.output.splitlines() == ["snapshot objects.0.fields.0.type: Field required"]


def _draft(root: Path) -> Any:
    return runner.invoke(app, ["draft", "--root", str(root), "--source", "shop"])


def test_draft_names_the_drafts_that_hold_no_field(tmp_path: Path) -> None:
    root = _model(tmp_path)
    tables = [{"table_schema": "s", "table_name": n, "table_type": "BASE TABLE"} for n in "tuw"]
    columns = [_column("t", "a b", 1), _column("u", "id", 1), _column("w", "x.y", 1)]
    folder = _export(tmp_path / "x", {"TABLES": tables, "COLUMNS": columns})
    assert _snapshot(root, folder).exit_code == 0
    snapshot = root / "sources" / "snapshots" / "shop@2026-01-01.yaml"
    before = snapshot.read_bytes()
    result = _draft(root)
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "3 drafts, 3 written",
        "2 drafts hold no field (extensions.read_in_part): "
        "drafts/shop/entities/t.yaml, drafts/shop/entities/w.yaml",
    ]
    # the drafts are still written, and the snapshot does not change
    assert "fields: []" in (root / "drafts" / "shop" / "entities" / "t.yaml").read_text()
    assert snapshot.read_bytes() == before


def test_draft_says_nothing_more_when_every_draft_holds_a_field(tmp_path: Path) -> None:
    root = _model(tmp_path)
    tables = [{"table_schema": "s", "table_name": n, "table_type": "BASE TABLE"} for n in "tu"]
    columns = [_column("t", "a b", 1), _column("t", "id", 2), _column("u", "id", 1)]
    folder = _export(tmp_path / "x", {"TABLES": tables, "COLUMNS": columns})
    assert _snapshot(root, folder).exit_code == 0
    assert _draft(root).output.splitlines() == ["2 drafts, 2 written"]
    one = _export(tmp_path / "y", {"TABLES": tables[:1], "COLUMNS": columns[:1]})
    args = ["snapshot", "--root", str(root), "--source", "shop", "--date", "2026-01-02"]
    assert runner.invoke(app, [*args, "--from-export", str(one)]).exit_code == 0
    assert _draft(root).output.splitlines()[1] == (
        "1 draft holds no field (extensions.read_in_part): drafts/shop/entities/t.yaml"
    )


def test_draft_names_the_list_only_for_the_objects_on_it(tmp_path: Path) -> None:
    root = _model(tmp_path)
    repo = tmp_path / "ddl"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    text = "CREATE TABLE bare ();\nCREATE VIEW star AS SELECT * FROM t;\nCREATE TABLE t (id int);\n"
    (repo / "shop.sql").write_text(text, encoding="utf-8")
    source = {
        "kind": "source",
        "id": "shop",
        "title": "Shop",
        "source_kind": "git",
        "access_mode": "agent_read",
        "adapter": "git",
        "engine": "postgres",
        "location": str(repo),
        "revision": "worktree",
    }
    (root / "sources" / "shop.yaml").write_text(dump(source), encoding="utf-8")
    taken = runner.invoke(app, ["snapshot", "--root", str(root), "--source", "shop"])
    assert taken.exit_code == 0, taken.output
    assert _draft(root).output.splitlines() == [
        "3 drafts, 3 written",
        "1 draft holds no field (extensions.read_in_part): drafts/shop/entities/star.yaml",
        "1 draft holds no field: drafts/shop/entities/bare.yaml",
    ]
