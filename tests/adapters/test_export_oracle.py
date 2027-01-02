"""The ``oracle`` flavour of the ``export`` adapter: queries on the data dictionary of Oracle, and
the state of a key. CI has no Oracle: the folder ``tests/fixtures/exports/oracle`` holds what the
queries gave on one."""

import csv
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters.base import AdapterError
from factmodel.adapters.export import STANDARD_VIEWS, ExportAdapter
from factmodel.core.drafts import to_facts
from factmodel.model.types import Snapshot
from tests.adapters.helpers import EXPORTS, source

SESSION = "SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')"
# the columns the read needs of each file, and the state of a key
COLUMNS = {
    "TABLES": ["table_schema", "table_name", "table_type"],
    "COLUMNS": [
        "table_schema",
        "table_name",
        "column_name",
        "ordinal_position",
        "is_nullable",
        "data_type",
    ],
    "TABLE_CONSTRAINTS": [
        "table_schema",
        "table_name",
        "constraint_name",
        "constraint_type",
        "status",
        "validated",
    ],
    "KEY_COLUMN_USAGE": [
        "table_schema",
        "table_name",
        "constraint_name",
        "column_name",
        "ordinal_position",
        "position_in_unique_constraint",
    ],
    "REFERENTIAL_CONSTRAINTS": [
        "constraint_schema",
        "constraint_name",
        "unique_constraint_schema",
        "unique_constraint_name",
    ],
}


def _text(location: str | None = "S") -> str:
    return ExportAdapter().export_sql(source(adapter="export", engine="oracle", location=location))


def _parts(text: str) -> tuple[list[str], dict[str, str]]:
    """The lines before the first ``-- <VIEW>``, and the one query under each such line."""
    header, *blocks = re.split(r"^-- ([A-Z_]+)\n", text, flags=re.MULTILINE)
    queries = {}
    for view, block in zip(blocks[::2], blocks[1::2], strict=True):
        (query,) = [line for line in block.splitlines() if line]
        queries[view] = query
    return header.splitlines(), queries


def _header(location: str | None) -> str:
    return " ".join(line.removeprefix("--").strip() for line in _parts(_text(location))[0])


# --- the printed text --------------------------------------------------------------------


@pytest.mark.parametrize("location", ["S", "db.S", "a.db.S", "low", None])
def test_the_queries_read_the_dictionary(location: str | None) -> None:
    header, queries = _parts(_text(location))
    assert tuple(queries) == STANDARD_VIEWS
    assert header[:4] == [
        "-- Export for source shop (engine oracle).",
        "-- Run each query and save its result in one folder as <VIEW>.csv (with a header",
        "-- row) or <VIEW>.json (an array of objects). Then:",
        "--   fact snapshot --source shop --from-export <folder>",
    ]
    assert all(line.startswith("-- ") for line in header if line)
    for query in queries.values():
        assert query.startswith("SELECT ") and query.endswith(";") and query.count(";") == 1
        assert "--" not in query and "/*" not in query
        assert "INFORMATION_SCHEMA" not in query.upper()
        assert set(re.findall(r"(?:FROM|JOIN) (\w+)", query)) <= {
            "all_tables",
            "all_external_tables",
            "all_views",
            "all_mviews",
            "all_tab_columns",
            "all_constraints",
            "all_cons_columns",
        }


@pytest.mark.parametrize(
    ("location", "owner"),
    [("S", "'S'"), ("zzdb.S", "'S'"), ("zzcat.zzdb.S", "'S'"), ("s", "'s'"), (None, SESSION)],
)
def test_every_branch_asks_for_the_schema(location: str | None, owner: str) -> None:
    queries = _parts(_text(location))[1]
    for view, query in queries.items():
        branches = query.split(" UNION ALL ")
        assert len(branches) == (3 if view == "TABLES" else 1)
        for branch in branches:
            assert len(re.findall(rf"WHERE (?:\w\.)?owner = {re.escape(owner)}", branch)) == 1
        assert "zz" not in query


@pytest.mark.parametrize("location", ["S", "db.S", None])
def test_the_header_says_what_the_queries_read(location: str | None) -> None:
    header = _header(location)
    assert "data dictionary of Oracle (the ALL_ views), as Oracle has no INFORMATION_SCHEMA" in (
        header
    )
    assert "a name written without quotes in upper case, and location must name" in header
    assert "has the columns status and validated: a key that is not both enabled and" in header
    assert "is enforced: false in the snapshot" in header
    session = "the queries read the schema of the session, and location names another one."
    assert (session in header) is ("schema of the session" in header) is (location is None)
    assert "catalog" not in header


# --- the printed queries, run on a dictionary made by hand ---------------------------------

# the views of the dictionary with the columns the queries name, and rows of the schema S
DICTIONARY: dict[str, tuple[str, list[tuple[Any, ...]]]] = {
    "all_tables": (
        "owner, table_name, dropped, nested, secondary, iot_type",
        [
            ("S", "P", "NO", "NO", "N", None),
            ("S", "C", "NO", "NO", "N", "IOT"),
            ("S", "PARTITIONED", None, "NO", "N", None),
            ("S", "EXT", "NO", "NO", "N", None),
            ("S", "MV", "NO", "NO", "N", None),
            ("S", "GONE", "YES", "NO", "N", None),
            ("S", "STORAGE", "NO", "YES", "N", None),
            ("S", "OF_AN_INDEX", "NO", "NO", "Y", None),
            ("S", "OVERFLOW", "NO", "NO", "N", "IOT_OVERFLOW"),
            ("S2", "P", "NO", "NO", "N", None),
        ],
    ),
    "all_external_tables": ("owner, table_name", [("S", "EXT"), ("S2", "P")]),
    "all_views": ("owner, view_name", [("S", "V"), ("S2", "V2")]),
    "all_mviews": ("owner, mview_name", [("S", "MV"), ("S2", "C")]),
    "all_tab_columns": (
        "owner, table_name, column_name, column_id, nullable, data_type",
        [
            ("S", "P", "B", 2, "Y", "VARCHAR2"),
            ("S", "P", "A", 1, "N", "NUMBER"),
            ("S", "C", "X", 1, "Y", "NUMBER"),
            ("S", "C", "Y", 2, "Y", "VARCHAR2"),
            ("S2", "P", "OTHER", 1, "Y", "NUMBER"),
        ],
    ),
    "all_constraints": (
        "owner, table_name, constraint_name, constraint_type, status, validated, r_owner, "
        "r_constraint_name",
        [
            ("S", "P", "PK_P", "P", "ENABLED", "VALIDATED", None, None),
            ("S", "P", "UQ_P", "U", "DISABLED", "VALIDATED", None, None),
            ("S", "P", "CK_P", "C", "ENABLED", "VALIDATED", None, None),
            ("S", "C", "FK_C", "R", "ENABLED", "NOT VALIDATED", "S", "PK_P"),
            ("S", "C", "FK_S2", "R", "ENABLED", "VALIDATED", "S2", "PK_P"),
            ("S2", "P", "PK_P", "P", "ENABLED", "VALIDATED", None, None),
        ],
    ),
    "all_cons_columns": (
        "owner, constraint_name, table_name, column_name, position",
        [
            ("S", "PK_P", "P", "B", 2),
            ("S", "PK_P", "P", "A", 1),
            ("S", "UQ_P", "P", "B", 1),
            ("S", "CK_P", "P", "A", None),
            ("S", "FK_C", "C", "X", 1),
            ("S", "FK_C", "C", "Y", 2),
            ("S", "FK_S2", "C", "X", 1),
            ("S2", "PK_P", "P", "OTHER", 1),
        ],
    ),
}


@pytest.mark.parametrize("location", ["S", None])
def test_the_queries_give_the_standard_columns(tmp_path: Path, location: str | None) -> None:
    conn = sqlite3.connect(":memory:")
    conn.create_function("SYS_CONTEXT", 2, lambda *_: "S")
    for name, (columns, values) in DICTIONARY.items():
        conn.execute(f"CREATE TABLE {name} ({columns})")
        marks = ", ".join("?" * len(values[0]))
        conn.executemany(f"INSERT INTO {name} VALUES ({marks})", values)
    found: dict[str, list[tuple[Any, ...]]] = {}
    for view, query in _parts(_text(location))[1].items():
        cursor = conn.execute(query)
        assert [d[0] for d in cursor.description] == COLUMNS[view]
        found[view] = cursor.fetchall()
        _csv(tmp_path, view, COLUMNS[view], [list(row) for row in found[view]])
    conn.close()
    assert sorted(found["TABLES"]) == [
        ("S", "C", "BASE TABLE"),
        ("S", "EXT", "EXTERNAL"),
        ("S", "MV", "MATERIALIZED VIEW"),
        ("S", "P", "BASE TABLE"),
        ("S", "PARTITIONED", "BASE TABLE"),
        ("S", "V", "VIEW"),
    ]
    assert sorted(found["TABLE_CONSTRAINTS"]) == [
        ("S", "C", "FK_C", "FOREIGN KEY", "ENABLED", "NOT VALIDATED"),
        ("S", "C", "FK_S2", "FOREIGN KEY", "ENABLED", "VALIDATED"),
        ("S", "P", "PK_P", "PRIMARY KEY", "ENABLED", "VALIDATED"),
        ("S", "P", "UQ_P", "UNIQUE", "DISABLED", "VALIDATED"),
    ]
    assert sorted(found["KEY_COLUMN_USAGE"]) == [
        ("S", "C", "FK_C", "X", 1, 1),
        ("S", "C", "FK_C", "Y", 2, 2),
        ("S", "C", "FK_S2", "X", 1, 1),
        ("S", "P", "PK_P", "A", 1, None),
        ("S", "P", "PK_P", "B", 2, None),
        ("S", "P", "UQ_P", "B", 1, None),
    ]
    assert sorted(found["REFERENTIAL_CONSTRAINTS"]) == [
        ("S", "FK_C", "S", "PK_P"),
        ("S", "FK_S2", "S2", "PK_P"),
    ]
    snap = _read(tmp_path)
    (child,) = [o for o in snap.objects if o.name == "C"]
    (key,) = child.constraints or []
    assert key.references and (key.references.object, key.references.fields) == ("P", ["A", "B"])
    assert snap.extensions == {"keys_not_read": ["C.FK_S2"]}
    assert _enforced(snap) == {"PK_P": True, "UQ_P": False, "FK_C": False}
    (parent,) = [o for o in snap.objects if o.name == "P"]
    assert [(f.name, f.nullable) for f in parent.fields] == [("A", False), ("B", True)]


# --- the files the queries gave ----------------------------------------------------------


@pytest.mark.parametrize("location", ["S", "db.S", None])
def test_the_files_of_oracle_are_read(location: str | None) -> None:
    for view, columns in COLUMNS.items():
        with (EXPORTS / "oracle" / f"{view}.csv").open(encoding="utf-8") as file:
            assert [c.lower() for c in next(csv.reader(file))] == columns
    src = source(adapter="export", engine="oracle", location=location)
    snap = ExportAdapter().read(EXPORTS / "oracle", src, "2027-01-02")
    kinds = {o.name: o.object_type for o in snap.objects}
    assert kinds == {
        **dict.fromkeys(["C1", "G", "K1", "Mixed", "O", "OO", "P", "PP", "Q", "R", "X"], "table"),
        "MV": "materialized_view",
        "V": "view",
    }
    keys = {
        (o.name, "SYS" if k.name.startswith("SYS_") else k.name): (
            k.constraint_type,
            k.fields,
            (k.references.object, k.references.fields) if k.references else None,
            k.enforced,
        )
        for o in snap.objects
        for k in o.constraints or []
        if k.name
    }
    assert keys == {
        ("C1", "FK_C1"): ("foreign_key", ["Y", "X"], ("K1", ["A", "B"]), True),
        ("K1", "PK_K1"): ("primary_key", ["A", "B"], None, True),
        ("MV", "SYS"): ("primary_key", ["ID"], None, True),
        ("O", "FK_O"): ("foreign_key", ["P_ID"], ("P", ["ID"]), True),
        ("O", "PK_O"): ("primary_key", ["ID"], None, True),
        ("OO", "FK_OO"): ("foreign_key", ["X", "Y"], ("PP", ["A", "B"]), True),
        ("OO", "UQ_OO"): ("unique", ["U"], None, True),
        ("P", "PK_P"): ("primary_key", ["ID"], None, True),
        ("PP", "PK_PP"): ("primary_key", ["A", "B"], None, True),
        ("PP", "UQ_PP"): ("unique", ["B", "A"], None, True),
        ("Q", "FK_Q_NV"): ("foreign_key", ["D2"], ("P", ["ID"]), False),
        ("Q", "SYS"): ("primary_key", ["ID"], None, True),
        ("Q", "UQ_Q_OFF"): ("unique", ["D1"], None, False),
        ("R", "PK_R_OFF"): ("primary_key", ["ID"], None, False),
        ("V", "PK_V"): ("primary_key", ["ID"], None, False),
    }
    assert snap.extensions == {
        "keys_not_read": ["X.FK_X"],
        "read_in_part": ["Mixed", "Mixed.bad col"],
    }
    fields = {o.name: {f.name: (f.type, f.nullable) for f in o.fields} for o in snap.objects}
    assert fields["Q"] == {
        "ID": ("NUMBER", False),
        "D1": ("NUMBER", True),
        "D2": ("NUMBER", True),
        "E": ("NUMBER", True),
    }
    assert fields["R"] == {"ID": ("NUMBER", True)}
    assert fields["P"]["TS"] == ("TIMESTAMP(6)", True)


def test_a_draft_confirms_only_a_key_that_oracle_checks() -> None:
    src = source(adapter="export", engine="oracle", location="S")
    snap = ExportAdapter().read(EXPORTS / "oracle", src, "2027-01-02")
    status = {
        record["quote"]: record["status"]
        for draft in to_facts(snap)
        for record in draft.document.get("records", [])
        if "foreign key" in record.get("quote", "")
    }
    assert status == {
        "foreign key Y, X to K1 (enforced)": "confirmed",
        "foreign key P_ID to P (enforced)": "confirmed",
        "foreign key X, Y to PP (enforced)": "confirmed",
        "foreign key D2 to P (not enforced)": "inferred",
    }


# --- the state of a key ------------------------------------------------------------------

# the key, what its row says, and whether it is enforced when the file has both columns
STATES: list[tuple[str, str, list[str], bool]] = [
    ("PK_T", "PRIMARY KEY", ["ENABLED", "VALIDATED"], True),
    ("U_CASE", "UNIQUE", ["enabled", " validated "], True),
    ("U_OFF", "UNIQUE", ["DISABLED", "NOT VALIDATED"], False),
    ("U_NV", "UNIQUE", ["ENABLED", "NOT VALIDATED"], False),
    ("U_OFF_V", "UNIQUE", ["DISABLED", "VALIDATED"], False),
    ("U_EMPTY", "UNIQUE", ["", ""], False),
    ("U_HALF", "UNIQUE", ["ENABLED", ""], False),
    ("U_OTHER", "UNIQUE", ["ENABLED", "MAYBE"], False),
    ("U_DOTLESS", "UNIQUE", ["ENABLED", "val\u0131dated"], False),
    ("U_SHORT", "UNIQUE", ["ENABLED"], False),
    ("FK_T", "FOREIGN KEY", ["ENABLED", "NOT VALIDATED"], False),
]
NAMES = [name for name, *_ in STATES]


def _csv(folder: Path, view: str, columns: list[str], rows: list[list[Any]]) -> None:
    with (folder / f"{view}.csv").open("w", newline="", encoding="utf-8") as file:
        csv.writer(file).writerows([columns, *rows])


def _folder(folder: Path, names: list[str]) -> None:
    """One table ``S.T`` with a column and a key of each name; ``FK_T`` names ``PK_T``."""
    columns = [["S", "T", n, i, "YES", "NUMBER"] for i, n in enumerate(names, 1)]
    _csv(folder, "TABLES", COLUMNS["TABLES"], [["S", "T", "BASE TABLE"]])
    _csv(folder, "COLUMNS", COLUMNS["COLUMNS"], columns)
    usage = [["S", "T", n, n, 1, 1 if n == "FK_T" else ""] for n in names]
    _csv(folder, "KEY_COLUMN_USAGE", COLUMNS["KEY_COLUMN_USAGE"], usage)
    target = [["S", "FK_T", "S", "PK_T"]]
    _csv(folder, "REFERENTIAL_CONSTRAINTS", COLUMNS["REFERENTIAL_CONSTRAINTS"], target)


def _read(folder: Path, engine: str = "oracle", location: str = "S") -> Snapshot:
    src = source(adapter="export", engine=engine, location=location)
    return ExportAdapter().read(folder, src, "2027-01-02")


def _enforced(snap: Snapshot) -> dict[str | None, bool]:
    return {k.name: k.enforced for o in snap.objects for k in o.constraints or []}


def _states(folder: Path, columns: list[str], engine: str = "oracle") -> dict[str | None, bool]:
    _folder(folder, NAMES)
    rows = []
    for name, kind, state, _ in STATES:
        said = dict(zip(("status", "validated"), state, strict=False))
        cells = ["NO" if c == "enforced" else said.get(c.lower()) for c in columns]
        rows.append(["S", "T", name, kind, *[c for c in cells if c is not None]])
    _csv(folder, "TABLE_CONSTRAINTS", [*COLUMNS["TABLE_CONSTRAINTS"][:4], *columns], rows)
    return _enforced(_read(folder, engine))


@pytest.mark.parametrize("columns", [["status", "validated"], ["Status", "VALIDATED"]])
def test_a_key_is_enforced_when_it_is_enabled_and_validated(
    tmp_path: Path, columns: list[str]
) -> None:
    assert _states(tmp_path, columns) == {name: want for name, _, _, want in STATES}


@pytest.mark.parametrize("column", ["status", "validated"])
def test_one_of_the_two_columns_enforces_no_key(tmp_path: Path, column: str) -> None:
    assert _states(tmp_path, [column]) == dict.fromkeys(NAMES, False)


@pytest.mark.parametrize("columns", [[], ["enforced"]])
def test_a_file_without_the_state_gives_the_engine_s_value(
    tmp_path: Path, columns: list[str]
) -> None:
    assert _states(tmp_path, columns) == dict.fromkeys(NAMES, True)


@pytest.mark.parametrize(("engine", "value"), [("postgres", True), ("mssql", True), ("x", False)])
def test_another_engine_does_not_read_the_state(tmp_path: Path, engine: str, value: bool) -> None:
    assert _states(tmp_path, ["status", "validated"], engine) == dict.fromkeys(NAMES, value)


@pytest.mark.parametrize(
    ("states", "want"),
    [
        (
            [
                {"status": "ENABLED", "validated": "VALIDATED"},
                {"status": None, "validated": None},
                {},
                {"status": True, "validated": 1},
            ],
            [True, False, False, False],
        ),
        ([{"status": "ENABLED"}, {}], [False, False]),
        ([{}, {"VALIDATED": "VALIDATED"}], [False, False]),
        ([{}, {}], [True, True]),
    ],
)
def test_a_json_file_has_a_column_when_a_row_has_the_key(
    tmp_path: Path, states: list[dict[str, Any]], want: list[bool]
) -> None:
    names = [f"U{i}" for i in range(len(states))]
    _folder(tmp_path, names)
    rows = [
        {
            "table_schema": "S",
            "table_name": "T",
            "constraint_name": name,
            "constraint_type": "UNIQUE",
            **state,
        }
        for name, state in zip(names, states, strict=True)
    ]
    path = tmp_path / "TABLE_CONSTRAINTS.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    assert _enforced(_read(tmp_path)) == dict(zip(names, want, strict=True))
    # the file has the column also when only a row of another schema names it
    rows = [{k: v for k, v in row.items() if k not in ("status", "validated")} for row in rows]
    rows = [{k: v for k, v in row.items() if k != "VALIDATED"} for row in rows]
    path.write_text(json.dumps([*rows, {**rows[0], "table_schema": "S2", "status": "ENABLED"}]))
    assert _enforced(_read(tmp_path)) == dict.fromkeys(names, False)


def test_a_folder_made_by_hand_still_names_its_catalog(tmp_path: Path) -> None:
    _folder(tmp_path, ["A"])
    _csv(tmp_path, "TABLES", ["table_catalog", *COLUMNS["TABLES"]], [["DB", "S", "T", "TABLE"]])
    assert [o.name for o in _read(tmp_path, location="DB.S").objects] == ["T"]
    with pytest.raises(AdapterError, match="names the catalog 'OTHER'"):
        _read(tmp_path, location="OTHER.S")
