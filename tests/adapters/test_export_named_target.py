"""The target of a foreign key in an export: MySQL names every primary key ``PRIMARY``, so a row
that names its target table is read by it, and a null target name is no name. The rows are written
by hand with the columns MySQL 8.4 gives for the printed queries."""

import csv
import io
import json
import random
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters.export import KEYS_NOT_READ, ExportAdapter, standard_constraints
from factmodel.model.types import Source
from tests.adapters.helpers import source

PK, UQ, FK = "PRIMARY KEY", "UNIQUE", "FOREIGN KEY"
Tables = dict[str, list[tuple[str, str, list[str]]]]
# foreign key; schema, name and table of the target
Reference = tuple[str, str | None, str | None, str | None]
OPQ: Tables = {
    "o": [("PRIMARY", PK, ["id"]), ("fk", FK, ["p_id"])],
    "p": [("PRIMARY", PK, ["id"])],
    "q": [("PRIMARY", PK, ["z"])],
}
Q: Tables = {"q": [("PRIMARY", PK, ["z"])]}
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
    for name, schema, unique, target in references:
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
    rows = _rows(OPQ, [("fk", "shop", "PRIMARY", "p")])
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
    rows = _rows(tables, [("fkc", "shop", "PRIMARY", "t")])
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
    rows = _rows(tables, [("fkr", "shop", "uq", "u2")])
    assert _read(_write(tmp_path, rows)) == (["r.fkr ['m'] -> u2 ['m']"], [])


@pytest.mark.parametrize(("schema", "table"), [("other", "p"), ("shop", "gone"), ("shop", "P")])
def test_a_named_table_without_the_target_key_is_listed(
    tmp_path: Path, schema: str, table: str
) -> None:
    rows = _rows(OPQ, [("fk", schema, "PRIMARY", table)])
    assert _read(_write(tmp_path, rows)) == LOST


TWO: Tables = {
    "p": [("PRIMARY", PK, ["id"])],
    "q": [("PRIMARY", PK, ["z"])],
    "a": [("fk", FK, ["p_id"])],
    "b": [("fk", FK, ["q_id"])],
}


def test_one_name_with_two_named_tables_is_held_by_neither(tmp_path: Path) -> None:
    references: list[Reference] = [
        ("fk", "shop", "PRIMARY", "p"),
        ("fk", "shop", "PRIMARY", "q"),
    ]
    assert _read(_write(tmp_path, _rows(TWO, references))) == ([], ["a.fk", "b.fk"])


@pytest.mark.parametrize("empty", ["", None])
@pytest.mark.parametrize("first", ["p", "q"])
def test_a_row_without_the_table_is_no_second_target(
    tmp_path: Path, empty: str | None, first: str
) -> None:
    references: list[Reference] = [
        ("fk", "shop", "PRIMARY", "p"),
        ("fk", "shop", "PRIMARY", empty),
    ]
    # one foreign key with a row of an old export and one of a new export
    rows = _rows({k: OPQ[k] for k in (first, *(OPQ.keys() - {first}))}, references)
    assert _read(_write(tmp_path, rows)) == TO_P
    rows["REFERENTIAL_CONSTRAINTS"].reverse()
    assert _read(_write(tmp_path, rows)) == TO_P


def test_a_row_without_the_table_beside_the_key_of_another_table(tmp_path: Path) -> None:
    references: list[Reference] = [("fk", "shop", "PRIMARY", "p"), ("fk", "shop", "PRIMARY", "")]
    # by the order of the rows, the row without a table reads as p, then as q
    held = ["a.fk ['p_id'] -> p ['id']", "b.fk ['q_id'] -> p ['id']"]
    assert _read(_write(tmp_path, _rows(TWO, references))) == (held, [])
    q_first = {name: TWO[name] for name in ("q", "p", "a", "b")}
    assert _read(_write(tmp_path, _rows(q_first, references))) == ([], ["a.fk", "b.fk"])


def test_two_keys_of_one_name_to_one_table_are_both_held(tmp_path: Path) -> None:
    tables: Tables = {**TWO, "b": [("fk", FK, ["p_id"])]}
    rows = _rows(tables, [("fk", "shop", "PRIMARY", "p"), ("fk", "shop", "PRIMARY", "")])
    held = ["a.fk ['p_id'] -> p ['id']", "b.fk ['p_id'] -> p ['id']"]
    assert _read(_write(tmp_path, rows)) == (held, [])


def test_a_unique_key_with_the_name_of_a_foreign_key_is_no_second_foreign_key(
    tmp_path: Path,
) -> None:
    tables: Tables = {
        "q": [("PRIMARY", PK, ["z"])],
        "p": [("PRIMARY", PK, ["id"])],
        "o": [("fk", FK, ["p_id"])],
        "z": [("fk", UQ, ["n"])],
    }
    rows = _rows(tables, [("fk", "shop", "PRIMARY", "p"), ("fk", "shop", "PRIMARY", "")])
    assert _read(_write(tmp_path, rows)) == TO_P


def test_a_foreign_key_of_another_schema_is_no_second_foreign_key() -> None:
    def key(schema: str, table: str, name: str, kind: str, column: str) -> dict[str, Any]:
        where = {"table_schema": schema, "table_name": table, "constraint_name": name}
        return {**where, "constraint_type": kind, "column_name": column}

    keys = [
        key("shop", "q", "PRIMARY", PK, "z"),
        key("shop", "p", "PRIMARY", PK, "id"),
        key("shop", "o", "fk", FK, "p_id"),
        key("shop2", "o2", "fk", FK, "p_id"),
    ]
    row = {"constraint_schema": "shop", "constraint_name": "fk"}
    row |= {"unique_constraint_schema": "shop", "unique_constraint_name": "PRIMARY"}
    rows = {
        "TABLE_CONSTRAINTS": keys,
        "KEY_COLUMN_USAGE": keys,
        "REFERENTIAL_CONSTRAINTS": [{**row, "referenced_table_name": "p"}, row],
    }
    (held,) = standard_constraints("o", rows, True)
    assert held["references"] == {"object": "p", "fields": ["id"]}


@pytest.mark.parametrize("field", ["COLUMN_NAME", "TABLE_NAME"])
def test_a_number_in_the_row_of_a_named_target_does_not_stop_the_read(
    tmp_path: Path, field: str
) -> None:
    tables: Tables = {**Q, "7": [("PRIMARY", PK, ["id"])], "o": [("fk", FK, ["p_id"])]}
    rows = _rows(tables, [("fk", "shop", "PRIMARY", "7")])
    rows["TABLE_CONSTRAINTS"] = [r for r in rows["TABLE_CONSTRAINTS"] if r["CONSTRAINT_TYPE"] == FK]
    rows["KEY_COLUMN_USAGE"][1][field] = 7
    assert _read(_write(tmp_path, rows)) == LOST


@pytest.mark.parametrize("absent", [True, False])
@pytest.mark.parametrize("position", [1, None])
def test_a_target_row_without_its_column_does_not_stop_the_read(
    tmp_path: Path, absent: bool, position: int | None
) -> None:
    tables: Tables = {name: OPQ[name] for name in ("q", "p")}
    tables["o"] = [("fk", FK, ["p_id"])]
    rows = _rows(tables, [("fk", "shop", "PRIMARY", "p")])
    rows["TABLE_CONSTRAINTS"] = [r for r in rows["TABLE_CONSTRAINTS"] if r["CONSTRAINT_TYPE"] == FK]
    _, target, own = rows["KEY_COLUMN_USAGE"]
    own["POSITION_IN_UNIQUE_CONSTRAINT"] = position
    complete = dict(target)
    target["COLUMN_NAME"] = None
    if absent:
        del target["COLUMN_NAME"]
    assert _read(_write(tmp_path, rows)) == LOST
    # a row that the key does not use says nothing against it
    rows["KEY_COLUMN_USAGE"].insert(1, {**complete, "ORDINAL_POSITION": 1})
    target["ORDINAL_POSITION"] = 2
    assert _read(_write(tmp_path, rows)) == (TO_P if position else LOST)


def test_two_keys_of_one_name_take_the_columns_of_the_named_table_only(tmp_path: Path) -> None:
    tables: Tables = {
        "p": [("PRIMARY", PK, ["k1", "k2"])],
        "q": [("PRIMARY", PK, ["z"])],
        "a": [("fk", FK, ["f1", "f2"])],
        "b": [("fk", FK, ["g1", "g2"])],
    }
    rows = _rows(tables, [("fk", "shop", "PRIMARY", "p"), ("fk", "shop", "PRIMARY", "")])
    to_p = "-> p ['k1', 'k2']"
    held = [f"a.fk ['f1', 'f2'] {to_p}", f"b.fk ['g1', 'g2'] {to_p}"]
    assert _read(_write(tmp_path, rows)) == (held, [])


@pytest.mark.parametrize("schema", ["no column", None, ""])
def test_a_named_row_without_its_schema_counts(tmp_path: Path, schema: str | None) -> None:
    references: list[Reference] = [("fk", "shop", "PRIMARY", "p"), ("fk", "shop", "PRIMARY", "")]
    rows = _rows(OPQ, references)
    row = rows["REFERENTIAL_CONSTRAINTS"][0]
    row["CONSTRAINT_SCHEMA"] = schema
    if schema == "no column":
        del row["CONSTRAINT_SCHEMA"]
    assert _read(_write(tmp_path, rows)) == TO_P


def test_a_row_without_the_table_and_another_target_key_is_a_second_target(
    tmp_path: Path,
) -> None:
    references: list[Reference] = [("fk", "shop", "PRIMARY", "p"), ("fk", "shop", "uq", "")]
    tables: Tables = {**OPQ, "q": [("uq", UQ, ["z"])]}
    assert _read(_write(tmp_path, _rows(tables, references))) == LOST


@pytest.mark.parametrize("table", ["p", "None"])
@pytest.mark.parametrize("extra", [False, True])
@pytest.mark.parametrize("cut", ["no column", None, ""])
def test_a_key_row_without_its_table_does_not_stop_the_read(
    tmp_path: Path, table: str, extra: bool, cut: str | None
) -> None:
    tables: Tables = {**Q, table: [("PRIMARY", PK, ["id"])], "o": [("fk", FK, ["p_id"])]}
    references: list[Reference] = [("fk", "shop", "PRIMARY", table)]
    rows = _rows(tables, references + [("fk", "shop", "PRIMARY", "")] * extra)
    rows["TABLE_CONSTRAINTS"] = [r for r in rows["TABLE_CONSTRAINTS"] if r["CONSTRAINT_TYPE"] == FK]
    row = {**rows["KEY_COLUMN_USAGE"][1], "COLUMN_NAME": "z", "TABLE_NAME": cut}
    if cut == "no column":
        del row["TABLE_NAME"]
    rows["KEY_COLUMN_USAGE"].append(row)
    assert _read(_write(tmp_path, rows)) == ([f"o.fk ['p_id'] -> {table} ['id']"], [])
    rows["KEY_COLUMN_USAGE"].insert(0, rows["KEY_COLUMN_USAGE"].pop())
    assert _read(_write(tmp_path, rows)) == ([f"o.fk ['p_id'] -> {table} ['id']"], [])


@pytest.mark.parametrize("table", [None, "n"])
def test_a_null_target_name_is_no_name(tmp_path: Path, table: str | None) -> None:
    tables: Tables = {"n": [("None", UQ, ["v"])], "o": [("fk", FK, ["p_id"])]}
    rows = _rows(tables, [("fk", "shop", None, table)])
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
    rows = _rows(tables, [("fk", "shop", "PRIMARY", "")], named)
    assert _read(_write(tmp_path, rows)) == TO_P


@pytest.mark.parametrize("location", ["shop", "def.shop", None, "unique_constraint_name FROM"])
def test_the_mysql_query_asks_for_the_target_table(location: str | None) -> None:
    def queries(engine: str) -> dict[str, str]:
        lines = ExportAdapter().export_sql(_source(engine, location)).splitlines()
        return {a: b for a, b in pairwise(lines) if b.startswith("SELECT ")}

    mysql, generic = queries("mysql"), queries("generic")
    view = "-- REFERENTIAL_CONSTRAINTS"
    assert "unique_constraint_name, referenced_table_name FROM" in mysql[view]
    asked = "unique_constraint_schema, unique_constraint_name"
    assert mysql.pop(view) == generic.pop(view).replace(asked, f"{asked}, referenced_table_name", 1)
    assert mysql == generic
    assert len(mysql) == 4


def test_a_target_column_without_a_name_reads_as_before_where_no_row_names_the_table(
    tmp_path: Path,
) -> None:
    tables: Tables = {"p": [("PRIMARY", PK, ["a b", "c"])], "o": [("fk", FK, ["f", "g"])]}
    rows = _rows(tables, [("fk", "shop", "PRIMARY", "")])
    rows["TABLE_CONSTRAINTS"] = [r for r in rows["TABLE_CONSTRAINTS"] if r["CONSTRAINT_TYPE"] == FK]
    rows["KEY_COLUMN_USAGE"][1]["COLUMN_NAME"] = None
    snap = ExportAdapter().read(_write(tmp_path, rows), _source(), "2026-12-31")
    assert "o" in (snap.extensions or {})["read_in_part"]
    assert KEYS_NOT_READ not in (snap.extensions or {})


def test_many_keys_without_a_named_table_do_not_scan_the_target_for_each_row() -> None:
    class Counted(dict[str, Any]):
        reads = 0

        def __getitem__(self, key: str) -> Any:
            Counted.reads += key == "table_name"
            return super().__getitem__(key)

        def get(self, key: str, default: Any = None) -> Any:
            Counted.reads += key == "table_name"
            return super().get(key, default)

    size = 40
    usage = [
        Counted(table_name=f"t{i}", constraint_name=name, column_name="id", table_schema="s")
        for i in range(size)
        for name in ("PRIMARY", f"fk{i}")
    ]
    refers = [
        {"constraint_name": f"fk{i}", "constraint_schema": "s", "unique_constraint_schema": "s"}
        | {"unique_constraint_name": "PRIMARY"}
        for i in range(size)
    ]
    listed = {"table_schema": "s", "table_name": "t0", "constraint_name": "fk0"}
    rows = {
        "TABLE_CONSTRAINTS": [{**listed, "constraint_type": FK}],
        "KEY_COLUMN_USAGE": usage,
        "REFERENTIAL_CONSTRAINTS": refers,
    }
    assert len(standard_constraints("t0", rows, True)) == 1
    assert Counted.reads < 2 * size
