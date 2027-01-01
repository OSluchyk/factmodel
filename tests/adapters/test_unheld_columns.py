"""A column the model cannot hold (its name holds a space or a dot, which the schemas'
``field_name`` refuses) is left out, with every key that uses it on either side, and listed
under ``extensions.read_in_part``: the same function for the ``git``, ``export`` and ``sql``
adapters. The keys a snapshot does not hold are found first, so a key lost with such a column
is listed only under ``read_in_part``."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from factmodel.adapters.base import IN_PART, unheld
from factmodel.adapters.export import DECLARED_KEYS_NOT_READ, KEYS_NOT_READ, build
from factmodel.adapters.git import read_ddl
from factmodel.adapters.sql import SqlAdapter
from tests.adapters import helpers


def _column(table: str, name: str, at: int) -> dict[str, Any]:
    return {
        "table_schema": "s",
        "table_name": table,
        "column_name": name,
        "data_type": "integer",
        "is_nullable": "NO",
        "ordinal_position": at,
    }


def _key(table: str, name: str, kind: str) -> dict[str, Any]:
    return {
        "constraint_schema": "s",
        "table_schema": "s",
        "table_name": table,
        "constraint_name": name,
        "constraint_type": kind,
    }


def _usage(table: str, name: str, column: str, ref: int | None) -> dict[str, Any]:
    return {
        "constraint_schema": "s",
        "table_schema": "s",
        "table_name": table,
        "constraint_name": name,
        "column_name": column,
        "ordinal_position": 1,
        "position_in_unique_constraint": ref,
    }


def _refers(name: str, target: str) -> dict[str, Any]:
    return {
        "constraint_schema": "s",
        "constraint_name": name,
        "unique_constraint_schema": "s",
        "unique_constraint_name": target,
    }


def _rows() -> dict[str, list[dict[str, Any]]]:
    """t: a primary key on a column named with a space. u: a foreign key to it. v: a foreign key
    from a column named with a dot to t's other key. w: a foreign key to p, which no view lists
    as a table. gone: a foreign key of a table the snapshot does not hold."""
    tables = ["t", "u", "v", "w"]
    return {
        "TABLES": [
            {"table_schema": "s", "table_name": n, "table_type": "BASE TABLE"} for n in tables
        ],
        "COLUMNS": [
            _column("t", "id", 1),
            _column("t", "Note Id", 2),
            _column("u", "id", 1),
            _column("u", "note", 2),
            _column("v", "id", 1),
            _column("v", "t.id", 2),
            _column("w", "id", 1),
        ],
        "TABLE_CONSTRAINTS": [
            _key("t", "t_pkey", "PRIMARY KEY"),
            _key("t", "t_id_key", "UNIQUE"),
            _key("u", "u_note_fkey", "FOREIGN KEY"),
            _key("v", "v_t_fkey", "FOREIGN KEY"),
            _key("w", "w_p_fkey", "FOREIGN KEY"),
            _key("gone", "gone_fkey", "FOREIGN KEY"),
        ],
        "KEY_COLUMN_USAGE": [
            _usage("t", "t_pkey", "Note Id", None),
            _usage("t", "t_id_key", "id", None),
            _usage("u", "u_note_fkey", "note", 1),
            _usage("v", "v_t_fkey", "t.id", 1),
            _usage("w", "w_p_fkey", "id", 1),
            _usage("gone", "gone_fkey", "id", 1),
        ],
        "REFERENTIAL_CONSTRAINTS": [
            _refers("u_note_fkey", "t_pkey"),
            _refers("v_t_fkey", "t_id_key"),
            _refers("w_p_fkey", "p_pkey"),
            _refers("gone_fkey", "t_id_key"),
        ],
    }


def _shown(objects: list[dict[str, Any]]) -> list[tuple[str, list[str], list[str]]]:
    return [
        (
            o["name"],
            [f["name"] for f in o["fields"]],
            [k["name"] for k in o.get("constraints") or []],
        )
        for o in objects
    ]


EXPECTED = [
    ("t", ["id"], ["t_id_key"]),
    ("u", ["id", "note"], []),
    ("v", ["id"], []),
    ("w", ["id"], []),
]
LISTED = ["t", "t.Note Id", "u", "v", "v.t.id"]


def test_the_export_adapter_leaves_the_column_out_with_its_keys_and_lists_them() -> None:
    source = helpers.source(adapter="export", engine="postgres", location="s")
    snap = build(_rows(), source=source, taken_on="2026-01-01")
    objects = [o.model_dump(mode="json", exclude_none=True) for o in snap.objects]
    assert _shown(objects) == EXPECTED
    extensions = snap.extensions or {}
    assert extensions[IN_PART] == LISTED
    # made first: only w's key, whose target the views do not hold, and not gone's, a key of
    # a table the snapshot does not hold; the keys lost with a column are not there
    assert extensions[KEYS_NOT_READ] == ["w.w_p_fkey"]


class _Engine:
    """A stand-in for a SQLAlchemy engine that cannot be inspected: the adapter reads the
    standard views through ``connect`` and gets these rows."""

    url = SimpleNamespace(database="shop")

    def __init__(self, views: dict[str, list[dict[str, Any]]]) -> None:
        self.views = views

    def connect(self) -> Any:
        views = self.views

        class Connection:
            def __enter__(self) -> Any:
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def execute(self, statement: Any) -> Any:
                view = str(statement).rsplit(".", 1)[-1].upper()
                return SimpleNamespace(mappings=lambda: views[view])

            def rollback(self) -> None:
                return None

        return Connection()

    def dispose(self) -> None:
        return None


def test_the_sql_adapter_reading_the_standard_views_writes_both_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("sqlalchemy")
    import sqlalchemy

    monkeypatch.setattr(sqlalchemy, "create_engine", lambda url: _Engine(_rows()))
    source = helpers.source(adapter="sql", engine="postgres", dsn_env="X")
    snap = SqlAdapter().reflect(source, "stand-in://", taken_on="2026-01-01")
    objects = [o.model_dump(mode="json", exclude_none=True) for o in snap.objects]
    assert _shown(objects) == EXPECTED
    assert (snap.extensions or {}) == {KEYS_NOT_READ: ["w.w_p_fkey"], IN_PART: LISTED}


def test_the_sql_adapter_reading_the_standard_views_lists_a_key_without_its_columns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("sqlalchemy")
    import sqlalchemy

    rows = _rows()
    rows["KEY_COLUMN_USAGE"] = [
        row for row in rows["KEY_COLUMN_USAGE"] if row["constraint_name"] != "t_id_key"
    ]
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda url: _Engine(rows))
    source = helpers.source(adapter="sql", engine="postgres", dsn_env="X")
    snap = SqlAdapter().reflect(source, "stand-in://", taken_on="2026-01-01")
    # v's key pointed at t_id_key, so its target columns are not found either
    assert (snap.extensions or {}) == {
        KEYS_NOT_READ: ["v.v_t_fkey", "w.w_p_fkey"],
        DECLARED_KEYS_NOT_READ: ["t.t_id_key"],
        IN_PART: ["t", "t.Note Id", "u", "v", "v.t.id"],
    }


def test_the_sql_adapter_reading_by_inspection_leaves_the_column_out(tmp_path: Path) -> None:
    pytest.importorskip("sqlalchemy")
    ddl = (
        'CREATE TABLE t (id INTEGER PRIMARY KEY, "Note Id" INTEGER UNIQUE);\n'
        'CREATE TABLE u (id INTEGER, note INTEGER REFERENCES t ("Note Id"));\n'
    )
    url = helpers.sqlite_db(tmp_path / "x.db", ddl)
    source = helpers.source(adapter="sql", engine="sqlite", dsn_env="X")
    snap = SqlAdapter().reflect(source, url, taken_on="2026-01-01")
    objects = [o.model_dump(mode="json", exclude_none=True) for o in snap.objects]
    assert [(o["name"], [f["name"] for f in o["fields"]]) for o in objects] == [
        ("t", ["id"]),
        ("u", ["id", "note"]),
    ]
    assert [k["constraint_type"] for k in objects[0]["constraints"]] == ["primary_key"]
    assert "constraints" not in objects[1]
    assert (snap.extensions or {}) == {IN_PART: ["t", "t.Note Id", "u"]}


def test_the_git_adapter_leaves_out_a_key_that_references_such_a_column() -> None:
    ddl = (
        'CREATE TABLE t (id int PRIMARY KEY, "Note Id" int UNIQUE);\n'
        'CREATE TABLE u (id int, note int REFERENCES t ("Note Id"));\n'
    )
    in_part: list[str] = []
    objects, _ = read_ddl(ddl, "postgres", True, [], [], {}, in_part)
    assert _shown(objects) == [("t", ["id"], ["primary_key_t_id"]), ("u", ["id", "note"], [])]
    assert sorted(set(in_part)) == ["t", "t.Note Id", "u"]


def test_a_nested_field_is_left_out_by_its_path() -> None:
    objects: list[dict[str, Any]] = [
        {
            "name": "t",
            "fields": [
                {"name": "id"},
                {"name": "s"},
                {"name": "a b", "path": "s.a b"},
                {"name": "c", "path": "s.c"},
                {"name": "x y"},
                {"name": "z", "path": "x y.z"},
            ],
        }
    ]
    # z has a name the schemas take, under a parent they refuse: its path is refused
    assert unheld(objects) == ["t", "t.s.a b", "t.x y", "t.x y.z"]
    assert [f["name"] for f in objects[0]["fields"]] == ["id", "s", "c"]


def test_the_same_function_serves_the_three_adapters() -> None:
    import factmodel.adapters.export as export
    import factmodel.adapters.git as git
    import factmodel.adapters.sql as sql

    assert git.unheld is export.unheld is sql.unheld is unheld
