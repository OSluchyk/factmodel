"""``fact sync`` over a snapshot of framework 0.4.5 and the next one, of the same DDL files: what
the reader holds otherwise is reported, and what drift does not compare is not (0.5.0)."""

import subprocess
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import load
from factmodel.model.types import Snapshot
from factmodel.sync.drift import drift
from tests.model.helpers import dump

runner = CliRunner()

DDL = """CREATE TABLE a (id int PRIMARY KEY, code text);
CREATE TABLE c ("Id" int, a_id int, b_id int);
CREATE UNIQUE INDEX a_code_ux ON a (code);
ALTER TABLE c ADD CONSTRAINT c_pk PRIMARY KEY (id);
ALTER TABLE c ADD CONSTRAINT c_a_fk FOREIGN KEY (a_id) REFERENCES a (id) NOT VALID;
CREATE VIEW v (p, q) AS SELECT id, code FROM a;
CREATE VIEW star AS SELECT * FROM a;
"""


def _field(name: str, type_: str = "UNKNOWN", nullable: bool = True) -> dict[str, Any]:
    type_class = {"int": "integer", "text": "text"}.get(type_, "other")
    return {"name": name, "type": type_, "type_class": type_class, "nullable": nullable}


def _key(kind: str, name: str, fields: list[str], **over: Any) -> dict[str, Any]:
    return {"constraint_type": kind, "name": name, "fields": fields, "enforced": True, **over}


# what 0.4.5 held of these files
OLD = {
    "kind": "snapshot",
    "source": "shop",
    "engine": "postgres",
    "target": "shop",
    "taken_on": "2026-12-01",
    "pin": "shop@0000000",
    "objects": [
        {
            "name": "a",
            "object_type": "table",
            "fields": [_field("id", "int", False), _field("code", "text")],
            "constraints": [_key("primary_key", "primary_key_a_id", ["id"])],
        },
        {
            "name": "c",
            "object_type": "table",
            "fields": [_field("Id", "int"), _field("a_id", "int"), _field("b_id", "int")],
            "constraints": [
                _key("primary_key", "c_pk", ["id"]),
                _key(
                    "foreign_key", "c_a_fk", ["a_id"], references={"object": "a", "fields": ["id"]}
                ),
            ],
        },
        {"name": "star", "object_type": "view", "fields": [_field("*")]},
        {"name": "v", "object_type": "view", "fields": [_field("id"), _field("code")]},
    ],
}


def _synced(tmp_path: Path, old: dict[str, Any]) -> tuple[str, list[tuple[str, ...]]]:
    repo = tmp_path / "ddl"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "shop.sql").write_text(DDL, encoding="utf-8")
    root = tmp_path / "model"
    made = runner.invoke(app, ["init", str(root), "--profile", "retail", "--anchor", "customers"])
    assert made.exit_code == 0, made.output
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
    snapshots = root / "sources" / "snapshots"
    snapshots.mkdir(exist_ok=True)
    (snapshots / "shop@2026-12-01.yaml").write_text(dump(old), encoding="utf-8")
    args = ["--root", str(root), "--source", "shop"]
    taken = runner.invoke(app, ["snapshot", *args, "--date", "2026-12-13"])
    assert taken.exit_code == 0, taken.output
    result = runner.invoke(app, ["sync", *args])
    assert result.exit_code == 0, result.output
    before, after = (
        Snapshot.model_validate(load(snapshots / f"shop@{day}.yaml").data)
        for day in ("2026-12-01", "2026-12-13")
    )
    items = [(i.object, i.field, i.kind, i.detail) for i in drift(before, after, {})]
    return result.output.splitlines()[0], items


def test_what_the_reader_holds_otherwise_is_reported(tmp_path: Path) -> None:
    first, items = _synced(tmp_path, OLD)
    assert first.startswith("no_effect 7;")  # no entity of the model rests on them
    assert [item[:3] for item in items] == [
        ("a", "", "constraint_change"),  # the unique index is a key
        ("c", "", "constraint_change"),  # a key on a column the table does not hold is none
        ("star", "*", "dropped_field"),
        ("v", "code", "dropped_field"),  # a view has the names of its own list
        ("v", "id", "dropped_field"),
        ("v", "p", "new_field"),
        ("v", "q", "new_field"),
    ]
    assert [item[3] for item in items[:2]] == ["added unique(code)", "removed primary_key(id)"]


def test_a_key_that_turns_not_enforced_and_a_new_name_are_not_reported(tmp_path: Path) -> None:
    _synced(tmp_path / "first", OLD)
    new = tmp_path / "first" / "model" / "sources" / "snapshots" / "shop@2026-12-13.yaml"
    old: Any = load(new).data
    (foreign,) = [
        k for o in old["objects"] for k in o.get("constraints") or [] if k["name"] == "c_a_fk"
    ]
    assert foreign["enforced"] is False
    foreign["enforced"] = True
    foreign["name"] = "foreign_key_c_a_id"
    old["taken_on"] = "2026-12-01"
    first, items = _synced(tmp_path / "second", old)
    assert first.startswith("no drift;")
    assert items == []
