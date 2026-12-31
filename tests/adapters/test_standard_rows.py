"""Keys from rows of the standard views written by hand: a constraint name may repeat on two
tables of one schema, and in two schemas, and a table keeps its own key columns."""

import json
from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters.export import KEYS_NOT_READ, ExportAdapter, build, standard_constraints
from tests.adapters import helpers


def _table(schema: str, table: str, name: str, kind: str) -> dict[str, Any]:
    return {
        "constraint_schema": schema,
        "table_schema": schema,
        "table_name": table,
        "constraint_name": name,
        "constraint_type": kind,
    }


def _usage(schema: str, table: str, name: str, column: str, ref: int | None) -> dict[str, Any]:
    return {
        "constraint_schema": schema,
        "table_schema": schema,
        "table_name": table,
        "constraint_name": name,
        "column_name": column,
        "ordinal_position": 1,
        "position_in_unique_constraint": ref,
    }


def _refers(schema: str, name: str, target: str) -> dict[str, Any]:
    return {
        "constraint_schema": schema,
        "constraint_name": name,
        "unique_constraint_schema": schema,
        "unique_constraint_name": target,
    }


def _keys(table: str, rows: dict[str, list[dict[str, Any]]]) -> list[tuple[Any, ...]]:
    return [
        (k["name"], k["fields"], k["references"]["object"], k["references"]["fields"])
        for k in standard_constraints(table, rows, True)
    ]


def test_a_foreign_key_name_on_two_tables_of_one_schema_keeps_each_table_its_columns() -> None:
    rows = {
        "TABLE_CONSTRAINTS": [
            _table("s", "p", "p_pkey", "PRIMARY KEY"),
            _table("s", "a", "fk_p", "FOREIGN KEY"),
            _table("s", "b", "fk_p", "FOREIGN KEY"),
        ],
        "KEY_COLUMN_USAGE": [
            _usage("s", "p", "p_pkey", "id", None),
            _usage("s", "a", "fk_p", "a_ref", 1),
            _usage("s", "b", "fk_p", "b_ref", 1),
        ],
        "REFERENTIAL_CONSTRAINTS": [_refers("s", "fk_p", "p_pkey")],
    }
    assert _keys("a", rows) == [("fk_p", ["a_ref"], "p", ["id"])]
    assert _keys("b", rows) == [("fk_p", ["b_ref"], "p", ["id"])]


def test_a_foreign_key_name_in_two_schemas_is_found_by_its_schema() -> None:
    rows = {
        "TABLE_CONSTRAINTS": [
            _table("s1", "p", "p_pkey", "PRIMARY KEY"),
            _table("s2", "q", "q_pkey", "PRIMARY KEY"),
            _table("s1", "a", "fk", "FOREIGN KEY"),
            _table("s2", "b", "fk", "FOREIGN KEY"),
        ],
        "KEY_COLUMN_USAGE": [
            _usage("s1", "p", "p_pkey", "id", None),
            _usage("s2", "q", "q_pkey", "code", None),
            _usage("s1", "a", "fk", "p_id", 1),
            _usage("s2", "b", "fk", "q_code", 1),
        ],
        "REFERENTIAL_CONSTRAINTS": [_refers("s1", "fk", "p_pkey"), _refers("s2", "fk", "q_pkey")],
    }
    assert _keys("a", rows) == [("fk", ["p_id"], "p", ["id"])]
    assert _keys("b", rows) == [("fk", ["q_code"], "q", ["code"])]


def _two_targets() -> dict[str, list[dict[str, Any]]]:
    # PostgreSQL lets two tables of one schema each hold a foreign key named fk_x, to two
    # different tables; REFERENTIAL_CONSTRAINTS gives one row for each, with no table name
    return {
        "TABLES": [
            {"table_schema": "s", "table_name": n, "table_type": "BASE TABLE"}
            for n in ("p", "q", "a", "b", "c")
        ],
        "COLUMNS": [
            {
                "table_schema": "s",
                "table_name": n,
                "column_name": "id",
                "data_type": "integer",
                "is_nullable": "NO",
                "ordinal_position": 1,
            }
            for n in ("p", "q", "a", "b", "c")
        ],
        "TABLE_CONSTRAINTS": [
            _table("s", "p", "p_pkey", "PRIMARY KEY"),
            _table("s", "q", "q_pkey", "PRIMARY KEY"),
            _table("s", "a", "fk_x", "FOREIGN KEY"),
            _table("s", "b", "fk_x", "FOREIGN KEY"),
            _table("s", "c", "fk_gone", "FOREIGN KEY"),
        ],
        "KEY_COLUMN_USAGE": [
            _usage("s", "p", "p_pkey", "id", None),
            _usage("s", "q", "q_pkey", "id", None),
            _usage("s", "a", "fk_x", "id", 1),
            _usage("s", "b", "fk_x", "id", 1),
            _usage("s", "c", "fk_gone", "id", 1),
        ],
        "REFERENTIAL_CONSTRAINTS": [
            _refers("s", "fk_x", "p_pkey"),
            _refers("s", "fk_x", "q_pkey"),
            _refers("s", "fk_gone", "other_pkey"),
        ],
    }


def test_a_foreign_key_name_with_two_targets_in_one_schema_is_held_by_neither_table() -> None:
    rows = _two_targets()
    assert _keys("a", rows) == []
    assert _keys("b", rows) == []


def test_a_foreign_key_the_snapshot_does_not_hold_is_listed() -> None:
    source = helpers.source(adapter="export", engine="postgres", location="s")
    snap = build(_two_targets(), source=source, taken_on="2026-01-01")
    assert (snap.extensions or {})[KEYS_NOT_READ] == ["a.fk_x", "b.fk_x", "c.fk_gone"]
    held = [k.name for o in snap.objects for k in o.constraints or []]
    assert sorted(held) == ["p_pkey", "q_pkey"]


@pytest.mark.parametrize("table", [None, "n"])
def test_a_null_target_name_is_not_the_name_none(tmp_path: Path, table: str | None) -> None:
    # a foreign key to a plain unique index, beside a constraint that is named None
    columns = {"column_name": "id", "data_type": "integer", "is_nullable": "NO"}
    null = {"unique_constraint_schema": None, "unique_constraint_name": None}
    rows = {
        "TABLES": [
            {"table_schema": "s", "table_name": n, "table_type": "BASE TABLE"} for n in ("n", "o")
        ],
        "COLUMNS": [
            {"table_schema": "s", "table_name": n, "ordinal_position": 1, **columns}
            for n in ("n", "o")
        ],
        "TABLE_CONSTRAINTS": [
            _table("s", "n", "None", "UNIQUE"),
            _table("s", "o", "fk", "FOREIGN KEY"),
        ],
        "KEY_COLUMN_USAGE": [
            _usage("s", "n", "None", "id", None),
            _usage("s", "o", "fk", "id", 1),
        ],
        "REFERENTIAL_CONSTRAINTS": [{**_refers("s", "fk", "None"), "referenced_table_name": table}],
    }
    source = helpers.source(adapter="export", engine="postgres", location="s")

    def read() -> tuple[list[str], list[str]]:
        for view, items in rows.items():
            (tmp_path / f"{view}.json").write_text(json.dumps(items), encoding="utf-8")
        snap = ExportAdapter().read(tmp_path, source, "2026-01-01")
        found = [
            k.references.object for o in snap.objects for k in o.constraints or [] if k.references
        ]
        return found, (snap.extensions or {}).get(KEYS_NOT_READ, [])

    # the text None is a name
    assert read() == (["n"], [])
    row = rows["REFERENTIAL_CONSTRAINTS"][0]
    for schema in ("s", None):
        row.update({**null, "unique_constraint_schema": schema})
        assert read() == ([], ["o.fk"])


def test_a_null_target_name_does_not_leave_the_key_to_another_row() -> None:
    rows = {
        "TABLE_CONSTRAINTS": [
            _table("s1", "a", "fk", "FOREIGN KEY"),
            _table("s2", "b", "fk", "FOREIGN KEY"),
            _table("s2", "p", "p_pkey", "PRIMARY KEY"),
        ],
        "KEY_COLUMN_USAGE": [
            _usage("s1", "a", "fk", "x", 1),
            _usage("s2", "b", "fk", "p_id", 1),
            _usage("s2", "p", "p_pkey", "id", None),
        ],
        "REFERENTIAL_CONSTRAINTS": [
            {**_refers("s1", "fk", ""), "unique_constraint_name": None},
            _refers("s2", "fk", "p_pkey"),
        ],
    }
    # each schema has its own fk
    assert _keys("a", rows) == []
    assert _keys("b", rows) == [("fk", ["p_id"], "p", ["id"])]
    # one name in one schema with a null and a target is a name with two targets
    rows["REFERENTIAL_CONSTRAINTS"][0]["constraint_schema"] = "s2"
    assert _keys("b", rows) == []
