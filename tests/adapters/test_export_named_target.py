"""The target of a foreign key in an export: MySQL names every primary key ``PRIMARY``, so a row
that names its target table is read by it, and a null target name is no name. The rows are those
MySQL 8.4 gives for the printed queries."""

import csv
import io
import json
import random
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters.export import KEYS_NOT_READ, ExportAdapter
from factmodel.model.types import Source
from tests.adapters.helpers import source

PK, UQ, FK = "PRIMARY KEY", "UNIQUE", "FOREIGN KEY"
Tables = dict[str, list[tuple[str, str, list[str]]]]
# foreign key, its own table, schema, name and table of the target; "" leaves the table empty
Reference = tuple[str, str, str | None, str | None, str | None]
OPQ: Tables = {
    "o": [("PRIMARY", PK, ["id"]), ("fk", FK, ["p_id"])],
    "p": [("PRIMARY", PK, ["id"])],
    "q": [("PRIMARY", PK, ["z"])],
}
COLUMN = "REFERENCED_TABLE_NAME"


def _source(engine: str = "mysql", location: str | None = "shop") -> Source:
    return source(adapter="export", engine=engine, location=location)


def _rows(tables: Tables, references: list[Reference], named: bool = True) -> dict[str, Any]:
    catalog = {"CONSTRAINT_CATALOG": "def"}
    rows: dict[str, list[dict[str, Any]]] = {
        "TABLES": [],
        "COLUMNS": [],
        "TABLE_CONSTRAINTS": [],
        "KEY_COLUMN_USAGE": [],
        "REFERENTIAL_CONSTRAINTS": [],
    }
    for table, keys in tables.items():
        own = {"TABLE_SCHEMA": "shop", "TABLE_NAME": table}
        rows["TABLES"].append({"TABLE_CATALOG": "def", **own, "TABLE_TYPE": "BASE TABLE"})
        for i, column in enumerate(dict.fromkeys(c for _, _, cols in keys for c in cols), 1):
            item = {"COLUMN_NAME": column, "ORDINAL_POSITION": i, "DATA_TYPE": "int"}
            rows["COLUMNS"].append({"TABLE_CATALOG": "def", **own, **item, "IS_NULLABLE": "YES"})
        for name, kind, columns in keys:
            key = {**catalog, **own, "CONSTRAINT_NAME": name}
            rows["TABLE_CONSTRAINTS"].append({**key, "CONSTRAINT_TYPE": kind})
            for i, column in enumerate(columns, 1):
                at = {"ORDINAL_POSITION": i, "POSITION_IN_UNIQUE_CONSTRAINT": i}
                if kind != FK:
                    at["POSITION_IN_UNIQUE_CONSTRAINT"] = None  # type: ignore[assignment]
                rows["KEY_COLUMN_USAGE"].append({**key, "COLUMN_NAME": column, **at})
    for name, _, schema, unique, target in references:
        row = {
            **catalog,
            "CONSTRAINT_SCHEMA": "shop",
            "CONSTRAINT_NAME": name,
            "UNIQUE_CONSTRAINT_SCHEMA": schema,
            "UNIQUE_CONSTRAINT_NAME": unique,
        }
        rows["REFERENTIAL_CONSTRAINTS"].append({**row, COLUMN: target} if named else row)
    return rows


def _write(folder: Path, rows: dict[str, Any], suffix: str = "json") -> Path:
    for view, items in rows.items():
        text = io.StringIO(newline="")
        if suffix == "json":
            json.dump(items, text)
        else:
            writer = csv.DictWriter(text, fieldnames=list(items[0]))
            writer.writeheader()
            writer.writerows(items)
        (folder / f"{view}.{suffix}").write_text(text.getvalue(), encoding="utf-8")
    return folder


def _read(folder: Path, engine: str = "mysql") -> tuple[list[str], list[str]]:
    """The foreign keys held, each in one line, and those listed as not read."""
    snap = ExportAdapter().read(folder, _source(engine), "2026-12-31")
    held = [
        f"{o.name}.{k.name} {k.fields} -> {k.references.object} {k.references.fields}"
        for o in snap.objects
        for k in o.constraints or []
        if k.references is not None
    ]
    return sorted(held), (snap.extensions or {}).get(KEYS_NOT_READ, [])


TO_P = (["o.fk ['p_id'] -> p ['id']"], [])
LOST = ([], ["o.fk"])


@pytest.mark.parametrize("engine", ["mysql", "generic", "postgres"])
@pytest.mark.parametrize("suffix", ["json", "csv"])
def test_a_named_target_table_is_read_in_any_order(
    tmp_path: Path, engine: str, suffix: str
) -> None:
    rows = _rows(OPQ, [("fk", "o", "shop", "PRIMARY", "p")])
    for seed in range(8):
        random.Random(seed).shuffle(rows["KEY_COLUMN_USAGE"])
        random.Random(seed).shuffle(rows["TABLE_CONSTRAINTS"])
        assert _read(_write(tmp_path, rows, suffix), engine) == TO_P


def test_a_named_target_of_two_columns_is_paired_by_position(tmp_path: Path) -> None:
    tables: Tables = {
        "a": [("PRIMARY", PK, ["x"])],
        "c": [("PRIMARY", PK, ["id"]), ("fkc", FK, ["f1", "f2"])],
        "t": [("PRIMARY", PK, ["k1", "k2"])],
    }
    rows = _rows(tables, [("fkc", "c", "shop", "PRIMARY", "t")])
    assert _read(_write(tmp_path, rows)) == (["c.fkc ['f1', 'f2'] -> t ['k1', 'k2']"], [])
    # f1 refers to the second column of the key
    for row in rows["KEY_COLUMN_USAGE"]:
        if row["CONSTRAINT_NAME"] == "fkc":
            row["POSITION_IN_UNIQUE_CONSTRAINT"] = 3 - row["ORDINAL_POSITION"]
    assert _read(_write(tmp_path, rows)) == (["c.fkc ['f1', 'f2'] -> t ['k2', 'k1']"], [])


def test_a_named_target_with_a_unique_key(tmp_path: Path) -> None:
    tables: Tables = {
        "u1": [("uq", UQ, ["n"])],
        "u2": [("uq", UQ, ["m"])],
        "r": [("fkr", FK, ["m"])],
    }
    rows = _rows(tables, [("fkr", "r", "shop", "uq", "u2")])
    assert _read(_write(tmp_path, rows)) == (["r.fkr ['m'] -> u2 ['m']"], [])


@pytest.mark.parametrize(("schema", "table"), [("other", "p"), ("shop", "gone"), ("shop", "P")])
def test_a_named_table_without_the_target_key_is_listed(
    tmp_path: Path, schema: str, table: str
) -> None:
    rows = _rows(OPQ, [("fk", "o", schema, "PRIMARY", table)])
    assert _read(_write(tmp_path, rows)) == LOST


TWO: Tables = {
    "p": [("PRIMARY", PK, ["id"])],
    "q": [("PRIMARY", PK, ["z"])],
    "a": [("fk", FK, ["p_id"])],
    "b": [("fk", FK, ["q_id"])],
}


def test_one_name_with_two_named_tables_is_held_by_neither(tmp_path: Path) -> None:
    references: list[Reference] = [
        ("fk", "a", "shop", "PRIMARY", "p"),
        ("fk", "b", "shop", "PRIMARY", "q"),
    ]
    assert _read(_write(tmp_path, _rows(TWO, references))) == ([], ["a.fk", "b.fk"])


def test_a_row_without_the_table_beside_one_that_names_it(tmp_path: Path) -> None:
    references: list[Reference] = [
        ("fk", "a", "shop", "PRIMARY", "p"),
        ("fk", "b", "shop", "PRIMARY", ""),
    ]
    # two tables have a key of that name: the second row can mean either
    assert _read(_write(tmp_path, _rows(TWO, references))) == ([], ["a.fk", "b.fk"])
    one = {name: keys for name, keys in TWO.items() if name != "q"}
    held = ["a.fk ['p_id'] -> p ['id']", "b.fk ['q_id'] -> p ['id']"]
    assert _read(_write(tmp_path, _rows(one, references))) == (held, [])


@pytest.mark.parametrize("table", [None, "n"])
def test_a_null_target_name_is_no_name(tmp_path: Path, table: str | None) -> None:
    tables: Tables = {"n": [("None", UQ, ["v"])], "o": [("fk", FK, ["p_id"])]}
    rows = _rows(tables, [("fk", "o", "shop", None, table)])
    assert _read(_write(tmp_path, rows), "postgres") == LOST
    # the text None is a name
    rows["REFERENTIAL_CONSTRAINTS"][0]["UNIQUE_CONSTRAINT_NAME"] = "None"
    assert _read(_write(tmp_path, rows), "postgres") == (["o.fk ['p_id'] -> n ['v']"], [])


@pytest.mark.parametrize("named", [True, False])
def test_a_row_that_names_no_table_reads_by_the_name_of_the_key(
    tmp_path: Path, named: bool
) -> None:
    tables = {name: keys for name, keys in OPQ.items() if name != "q"}
    tables["o"] = tables["o"][1:]
    rows = _rows(tables, [("fk", "o", "shop", "PRIMARY", "")], named)
    assert _read(_write(tmp_path, rows)) == TO_P


@pytest.mark.parametrize("location", ["shop", "def.shop", None])
def test_the_mysql_query_asks_for_the_target_table(location: str | None) -> None:
    def queries(engine: str) -> dict[str, str]:
        lines = ExportAdapter().export_sql(_source(engine, location)).splitlines()
        return {a: b for a, b in pairwise(lines) if b.startswith("SELECT ")}

    mysql, generic = queries("mysql"), queries("generic")
    view = "-- REFERENTIAL_CONSTRAINTS"
    asked = "unique_constraint_schema, unique_constraint_name"
    assert mysql.pop(view) == generic.pop(view).replace(asked, f"{asked}, referenced_table_name")
    assert mysql == generic
    assert len(mysql) == 4
