"""The ``snowflake`` flavour of the ``export`` adapter: the three ``SHOW`` commands that give the
columns of the keys, and the read of their results. Nobody ran them on Snowflake: the folder
``tests/fixtures/exports/snowflake`` is made by hand, so the tests prove the reader."""

import csv
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel.adapters.base import IN_PART, AdapterError
from factmodel.adapters.export import (
    DECLARED_KEYS_NOT_READ,
    KEYS_NOT_READ,
    STANDARD_VIEWS,
    ExportAdapter,
)
from factmodel.cli import app
from factmodel.model.types import Snapshot
from tests.adapters.helpers import EXPORTS, source
from tests.model.helpers import dump

Rows = list[dict[str, Any]]
Views = dict[str, Rows]
SHOW = ("PRIMARY_KEYS", "UNIQUE_KEYS", "IMPORTED_KEYS")
VIEWS = ("TABLES", "COLUMNS", "TABLE_CONSTRAINTS", "REFERENTIAL_CONSTRAINTS")
# the columns the read needs of each file
NEEDED = {
    "PRIMARY_KEYS": ["table_name", "constraint_name", "column_name", "key_sequence"],
    "UNIQUE_KEYS": ["table_name", "constraint_name", "column_name", "key_sequence"],
    "IMPORTED_KEYS": [
        "fk_table_name",
        "fk_name",
        "fk_column_name",
        "pk_table_name",
        "pk_column_name",
        "key_sequence",
    ],
}
PLACE = [f"{side}{name}_name" for side in ("", "pk_", "fk_") for name in ("schema", "database")]

PRIMARY = {
    "O.PK_O": ("primary_key", ["ID"], None),
    "P.PK_P": ("primary_key", ["ID"], None),
    "PP.PK_PP": ("primary_key", ["A", "B"], None),
}
UNIQUE = {"OO.UQ_OO": ("unique", ["U"], None)}
FOREIGN = {
    "O.FK_O": ("foreign_key", ["P_ID"], ("P", ["ID"])),
    "OO.FK_OO": ("foreign_key", ["X", "Y"], ("PP", ["A", "B"])),
}
ALL = {**PRIMARY, **UNIQUE, **FOREIGN}
NOT_HELD = ["O.FK_GONE", "OO.FK_OUT"]


def _views(*names: str) -> Views:
    """The fixture, or the files of it that are named."""
    out = {}
    for name in names or (*VIEWS, *SHOW):
        with (EXPORTS / "snowflake" / f"{name}.csv").open(newline="", encoding="utf-8") as file:
            out[name] = list(csv.DictReader(file))
    return out


def _folder(folder: Path, views: Views, *, upper: bool = False) -> Path:
    folder.mkdir()
    for name, rows in views.items():
        named = [{k.upper() if upper else k: v for k, v in row.items()} for row in rows]
        (folder / f"{name}.json").write_text(json.dumps(named), encoding="utf-8")
    return folder


def _read(
    tmp_path: Path, views: Views, location: str | None = "S", engine: str = "snowflake"
) -> Snapshot:
    folder = _folder(tmp_path / f"export-{len(list(tmp_path.iterdir()))}", views)
    src = source(adapter="export", engine=engine, location=location)
    return ExportAdapter().read(folder, src, "2026-01-01")


def _stop(tmp_path: Path, views: Views, location: str | None = "S") -> str:
    with pytest.raises(AdapterError) as raised:
        _read(tmp_path, views, location)
    assert "\n" not in str(raised.value)
    return str(raised.value)


def _keys(snap: Snapshot) -> dict[str, tuple[str, list[str], tuple[str, list[str]] | None]]:
    keys = [(o.name, k) for o in snap.objects for k in o.constraints or []]
    assert all(k.enforced is False for _, k in keys)
    assert len({(name, k.constraint_type, k.name) for name, k in keys}) == len(keys)
    return {
        f"{name}.{k.name}": (
            k.constraint_type,
            k.fields,
            (k.references.object, k.references.fields) if k.references else None,
        )
        for name, k in keys
    }


def _imported(name: str, **over: str) -> dict[str, Any]:
    """A foreign key of the table PP to the table P, in the schema S of the database DB."""
    (row,) = [r for r in _views("IMPORTED_KEYS")["IMPORTED_KEYS"] if r["fk_name"] == "FK_O"]
    return {**row, "fk_table_name": "PP", "fk_column_name": "A", "fk_name": name, **over}


# --- the printed text --------------------------------------------------------------------


def _text(location: str | None, engine: str = "snowflake") -> str:
    return ExportAdapter().export_sql(source(adapter="export", engine=engine, location=location))


@pytest.mark.parametrize(
    ("location", "place"),
    [
        ("S", 'SCHEMA "S"'),
        ("DB.S", 'SCHEMA "DB"."S"'),
        ("a.DB.S", 'SCHEMA "DB"."S"'),
        ("my_db.s", 'SCHEMA "my_db"."s"'),
        # a double quote in a name is written twice; no other character needs that
        ('Sales"East', 'SCHEMA "Sales""East"'),
        ('DB.Sales"East"', 'SCHEMA "DB"."Sales""East"""'),
        ('a.D"B.S', 'SCHEMA "D""B"."S"'),
        ('a"b.D"B.S""T', 'SCHEMA "D""B"."S""""T"'),
        ("my db.it's", 'SCHEMA "my db"."it\'s"'),
        (None, "DATABASE"),
    ],
)
def test_the_text_ends_with_the_three_commands(location: str | None, place: str) -> None:
    blocks = _text(location).split("\n\n")
    assert [block.split("\n")[0] for block in blocks[1:]] == [f"-- {v}" for v in (*VIEWS, *SHOW)]
    assert [block.strip() for block in blocks[-3:]] == [
        f"-- PRIMARY_KEYS\nSHOW PRIMARY KEYS IN {place};",
        f"-- UNIQUE_KEYS\nSHOW UNIQUE KEYS IN {place};",
        f"-- IMPORTED_KEYS\nSHOW IMPORTED KEYS IN {place};",
    ]
    assert not any("KEY_COLUMN_USAGE" in block for block in blocks[1:])


def test_the_header_says_where_the_keys_come_from() -> None:
    header = _text("S").split("\n\n")[0].splitlines()
    assert all(line.startswith("-- ") for line in header)
    told = " ".join(line[3:] for line in header)
    for words in (
        "Snowflake has no view KEY_COLUMN_USAGE.",
        "The columns of the keys come from the three SHOW commands at the end.",
        "with the column names it has, as PRIMARY_KEYS, UNIQUE_KEYS and IMPORTED_KEYS.",
        "A SHOW command returns at most 10,000 rows",
        "A key whose columns the folder does not give is listed under extensions.keys_not_read "
        "(foreign keys) or extensions.declared_keys_not_read (primary and unique keys).",
        "are read from documents of Snowflake and from its public dialect of SQLAlchemy, and were "
        "not run.",
    ):
        assert words in told
    assert "snapshot holds no" not in told


@pytest.mark.parametrize(
    "engine", ["generic", "databricks", "mssql", "trino", "postgres", "bigquery", "oracle"]
)
def test_another_engine_gets_no_such_command(engine: str) -> None:
    text = _text("S", engine)
    assert "SHOW" not in text and not any(view in text for view in SHOW)


# --- the keys ----------------------------------------------------------------------------


def test_the_fixture_gives_every_key_of_the_schema() -> None:
    src = source(adapter="export", engine="snowflake", location="S")
    snap = ExportAdapter().read(EXPORTS / "snowflake", src, "2026-01-01")
    assert _keys(snap) == ALL
    assert snap.extensions == {KEYS_NOT_READ: NOT_HELD}
    order = [[(k.constraint_type, k.name) for k in o.constraints or []] for o in snap.objects]
    assert all(keys == sorted(keys) for keys in order) and [len(k) for k in order] == [2, 2, 1, 1]


def test_the_files_read_the_same_in_any_letter_case_and_without_the_other_columns(
    tmp_path: Path,
) -> None:
    views = _views()
    src = source(adapter="export", engine="snowflake", location="DB.S")
    upper = ExportAdapter().read(_folder(tmp_path / "upper", views, upper=True), src, "2026-01-01")
    place = {v: [{c: r[c] for c in r if c in (*NEEDED[v], *PLACE)} for r in views[v]] for v in SHOW}
    bare = {v: [{c: r[c] for c in NEEDED[v]} for r in views[v]] for v in SHOW}
    for snap in (
        upper,
        _read(tmp_path, {**views, **place}, "DB.S"),
        _read(tmp_path, {**views, **bare}, "DB.S"),
        _read(tmp_path, views, "a.DB.S"),
    ):
        # without its schema, the target of FK_OUT is a table the export does not list
        assert _keys(snap) == ALL
        assert snap.extensions == {KEYS_NOT_READ: NOT_HELD}


def test_an_empty_place_says_nothing(tmp_path: Path) -> None:
    views = _views()
    for view in SHOW:
        views[view] = [{**row, **dict.fromkeys(PLACE, "")} for row in views[view]]
    assert _keys(_read(tmp_path, views, "DB.S")) == ALL


def test_the_three_files_alone_give_the_keys(tmp_path: Path) -> None:
    snap = _read(tmp_path, _views("TABLES", "COLUMNS", *SHOW))
    assert _keys(snap) == ALL
    assert snap.extensions == {KEYS_NOT_READ: NOT_HELD}


def test_a_folder_with_some_of_the_files_lists_the_other_keys(tmp_path: Path) -> None:
    views = _views(*VIEWS)
    none = {
        DECLARED_KEYS_NOT_READ: sorted([*PRIMARY, *UNIQUE]),
        KEYS_NOT_READ: sorted([*FOREIGN, *NOT_HELD]),
    }
    for snap in (
        _read(tmp_path, views),
        _read(tmp_path, {**views, **{view: [] for view in SHOW}}),
    ):
        assert _keys(snap) == {}
        assert snap.extensions == none
    primary = _read(tmp_path, {**views, **_views("PRIMARY_KEYS")})
    assert _keys(primary) == PRIMARY
    assert primary.extensions == {**none, DECLARED_KEYS_NOT_READ: sorted(UNIQUE)}
    others = _read(tmp_path, {**views, **_views("UNIQUE_KEYS", "IMPORTED_KEYS")})
    assert _keys(others) == {**UNIQUE, **FOREIGN}
    assert others.extensions == {DECLARED_KEYS_NOT_READ: sorted(PRIMARY), KEYS_NOT_READ: NOT_HELD}


@pytest.mark.parametrize("names", [(*VIEWS, *SHOW), ("TABLES", "COLUMNS", *SHOW)])
@pytest.mark.parametrize(
    "rows",
    [
        [_imported("FK_NEW", pk_schema_name="S2")],
        [_imported("FK_NEW", pk_database_name="OTHER")],
        [_imported("FK_NEW", pk_table_name="GONE")],
        [
            _imported("FK_NEW"),
            _imported("FK_NEW", fk_column_name="B", pk_table_name="O", key_sequence="2"),
        ],
        [
            _imported("FK_NEW"),
            _imported("FK_NEW", fk_column_name="B", pk_schema_name="S2", key_sequence="2"),
        ],
    ],
)
def test_a_foreign_key_without_a_clear_target_is_listed(
    tmp_path: Path, names: tuple[str, ...], rows: Rows
) -> None:
    views = _views(*names)
    views["IMPORTED_KEYS"] += rows
    snap = _read(tmp_path, views)
    assert _keys(snap) == ALL
    assert snap.extensions == {KEYS_NOT_READ: [*NOT_HELD, "PP.FK_NEW"]}


def test_a_foreign_key_to_a_table_beside_it_is_held(tmp_path: Path) -> None:
    """The control of the test above. The place of the target counts without a location too."""
    views = _views("TABLES", "COLUMNS", "PRIMARY_KEYS")
    views["IMPORTED_KEYS"] = [
        _imported("FK_NEW"),
        _imported("FK_SELF", pk_table_name="PP", pk_column_name="B"),
        _imported("FK_NO_PLACE", pk_schema_name="", pk_database_name=""),
        _imported("FK_HALF", fk_schema_name="", fk_database_name="", pk_schema_name="S2"),
        _imported("FK_OUT", pk_schema_name="S2"),
    ]
    snap = _read(tmp_path, views, None)
    assert {name: key[2] for name, key in _keys(snap).items() if key[2]} == {
        "PP.FK_NEW": ("P", ["ID"]),
        "PP.FK_SELF": ("PP", ["B"]),
        "PP.FK_NO_PLACE": ("P", ["ID"]),
        "PP.FK_HALF": ("P", ["ID"]),
    }
    assert snap.extensions == {KEYS_NOT_READ: ["PP.FK_OUT"]}


def test_one_name_on_two_tables_is_two_keys(tmp_path: Path) -> None:
    """The standard views alone do not say which target belongs to which table."""
    views = _views(*VIEWS)
    views["TABLE_CONSTRAINTS"] += [
        {**views["TABLE_CONSTRAINTS"][0], "table_name": table, "constraint_type": "FOREIGN KEY"}
        | {"constraint_name": "FK"}
        for table in ("O", "PP")
    ]
    views["REFERENTIAL_CONSTRAINTS"] += [
        {**views["REFERENTIAL_CONSTRAINTS"][0], "constraint_name": "FK"}
        | {"unique_constraint_name": target}
        for target in ("PK_P", "PK_O")
    ]
    listed = (_read(tmp_path, views).extensions or {})[KEYS_NOT_READ]
    assert {"O.FK", "PP.FK"} <= set(listed)
    views["IMPORTED_KEYS"] = [_imported("FK"), _imported("FK", fk_table_name="O")]
    views["IMPORTED_KEYS"][0]["pk_table_name"] = "O"
    snap = _read(tmp_path, views)
    assert {name: key[2] for name, key in _keys(snap).items()} == {
        "PP.FK": ("O", ["ID"]),
        "O.FK": ("P", ["ID"]),
    }


def test_one_name_of_two_types_is_two_keys(tmp_path: Path) -> None:
    views = _views("TABLES", "COLUMNS", "PRIMARY_KEYS")
    row = {"table_schema": "S", "table_name": "P", "constraint_name": "PK_P"}
    views["TABLE_CONSTRAINTS"] = [{**row, "constraint_type": "UNIQUE"}]
    views["KEY_COLUMN_USAGE"] = [{**row, "column_name": "ID", "ordinal_position": "1"}]
    (table,) = [o for o in _read(tmp_path, views).objects if o.name == "P"]
    assert [k.constraint_type for k in table.constraints or []] == ["primary_key", "unique"]


def test_an_empty_place_in_the_key_counts_as_the_first(tmp_path: Path) -> None:
    views = _views("TABLES", "COLUMNS", "PRIMARY_KEYS")
    for row in views["PRIMARY_KEYS"]:
        row["key_sequence"] = {"A": "", "B": "1"}.get(row["column_name"], "1")
    assert _keys(_read(tmp_path, views)) == PRIMARY


def test_a_key_of_a_view_is_held_and_never_listed(tmp_path: Path) -> None:
    views = _views("TABLES", "COLUMNS")
    for row in views["TABLES"]:
        row["table_type"] = "VIEW" if row["table_name"] == "PP" else row["table_type"]
    views["IMPORTED_KEYS"] = [_imported("FK_V"), _imported("FK_OUT", pk_schema_name="S2")]
    snap = _read(tmp_path, views)
    assert set(_keys(snap)) == {"PP.FK_V"}
    assert snap.extensions is None


def test_a_key_of_the_standard_views_comes_first(tmp_path: Path) -> None:
    views = _views()
    usage = [("PP", "PK_PP", "B"), ("O", "PK_O", "ID"), ("O", "FK_O", "ID")]
    views["KEY_COLUMN_USAGE"] = [
        {
            "table_schema": "S",
            "table_name": table,
            "constraint_name": name,
            "column_name": column,
            "ordinal_position": "1",
        }
        for table, name, column in usage
    ]
    for row in views["REFERENTIAL_CONSTRAINTS"]:
        row["unique_constraint_name"] = "PK_PP"
    snap = _read(tmp_path, views)
    assert _keys(snap) == {
        **ALL,
        "PP.PK_PP": ("primary_key", ["B"], None),
        "O.FK_O": ("foreign_key", ["ID"], ("PP", ["B"])),
    }
    assert snap.extensions == {KEYS_NOT_READ: NOT_HELD}


def test_a_key_on_a_column_the_model_cannot_hold_is_told_by_read_in_part(tmp_path: Path) -> None:
    views = _views("TABLES", "COLUMNS")
    column = views["COLUMNS"][0]
    views["COLUMNS"].append({**column, "column_name": "my col", "ordinal_position": "2"})
    key = _views("PRIMARY_KEYS")["PRIMARY_KEYS"][0]
    views["PRIMARY_KEYS"] = [{**key, "column_name": "my col"}]
    views["IMPORTED_KEYS"] = [_imported("FK_DOT", pk_column_name="a.b"), _imported("FK_NEW")]
    snap = _read(tmp_path, views)
    assert set(_keys(snap)) == {"PP.FK_NEW"}
    assert snap.extensions == {IN_PART: ["P", "P.my col", "PP"]}


# --- another database --------------------------------------------------------------------


def test_rows_of_another_database(tmp_path: Path) -> None:
    views = _views()
    (key,) = [r for r in views["PRIMARY_KEYS"] if r["constraint_name"] == "PK_P"]
    wrong = {**key, "database_name": "OTHER", "column_name": "WRONG", "key_sequence": "2"}
    views["PRIMARY_KEYS"].append(wrong)
    other = {"fk_database_name": "OTHER", "pk_database_name": "OTHER"}
    views["IMPORTED_KEYS"].append(_imported("FK_ELSEWHERE", **other))
    snap = _read(tmp_path, views, "DB.S")
    assert _keys(snap) == ALL
    assert snap.extensions == {KEYS_NOT_READ: NOT_HELD}
    for location in ("S", None):
        assert "2 catalogs ('DB', 'OTHER')" in _stop(tmp_path, views, location)


def test_the_databases_of_all_files_are_one_set(tmp_path: Path) -> None:
    views = _views()
    views["TABLES"] = [{**row, "table_catalog": "MAIN"} for row in views["TABLES"]]
    assert "2 catalogs ('DB', 'MAIN')" in _stop(tmp_path, views)
    views["TABLES"] = [{**row, "table_catalog": "DB"} for row in views["TABLES"]]
    assert _keys(_read(tmp_path, views)) == ALL
    # a database that only rows of another schema name does not count
    views["PRIMARY_KEYS"].append(
        {**views["PRIMARY_KEYS"][0], "schema_name": "S2", "database_name": "OTHER"}
    )
    assert _keys(_read(tmp_path, views)) == ALL
    # the location names the database: rows of another one are not read, whatever TABLES says
    views["UNIQUE_KEYS"] = [{**row, "database_name": "OTHER"} for row in views["UNIQUE_KEYS"]]
    snap = _read(tmp_path, views, "DB.S")
    assert _keys(snap) == {**PRIMARY, **FOREIGN}
    assert (snap.extensions or {})[DECLARED_KEYS_NOT_READ] == ["OO.UQ_OO"]
    # also when TABLES names no database
    views["TABLES"] = _views("TABLES")["TABLES"]
    assert _keys(_read(tmp_path, views, "DB.S")) == {**PRIMARY, **FOREIGN}
    only = {view: views[view] for view in ("TABLES", "COLUMNS", "UNIQUE_KEYS")}
    assert _keys(_read(tmp_path, only, "DB.S")) == {}


# --- what stops the read -----------------------------------------------------------------


@pytest.mark.parametrize(("view", "column"), [(v, c) for v, names in NEEDED.items() for c in names])
def test_a_file_without_a_column_it_needs_stops_the_read(
    tmp_path: Path, view: str, column: str
) -> None:
    views = _views()
    del views[view][-1][column]
    message = _stop(tmp_path, views)
    assert message.startswith(f"{view}: ") and repr(column) in message
    for engine in ("generic", "databricks", "postgres"):
        snap = _read(tmp_path, views, engine=engine)
        assert _keys_of_any_engine(snap) == 0
        assert snap.extensions == _read(tmp_path, _views(*VIEWS), engine=engine).extensions


def _keys_of_any_engine(snap: Snapshot) -> int:
    return sum(len(o.constraints or []) for o in snap.objects)


@pytest.mark.parametrize(("view", "column"), [(v, c) for v, names in NEEDED.items() for c in names])
def test_a_csv_row_cut_before_a_column_stops_the_read(
    tmp_path: Path, view: str, column: str
) -> None:
    folder = _folder(tmp_path / "export", _views("TABLES", "COLUMNS"))
    names = [*(c for c in NEEDED[view] if c != column), column]
    rows = [[row[c] for c in names] for row in _views(view)[view]]
    src = source(adapter="export", engine="snowflake", location="S")
    for cut in (False, True):
        lines = [names, *rows[:-1], rows[-1][:-1] if cut else rows[-1]]
        text = "".join(",".join(line) + "\n" for line in lines)
        (folder / f"{view}.csv").write_text(text, encoding="utf-8")
        if not cut:
            ExportAdapter().read(folder, src, "2026-01-01")
            continue
        with pytest.raises(AdapterError, match=f"^{view}: a row has no column '{column}'"):
            ExportAdapter().read(folder, src, "2026-01-01")


def test_a_header_with_no_row_stops_nothing(tmp_path: Path) -> None:
    folder = _folder(tmp_path / "export", _views("TABLES", "COLUMNS"))
    for view in SHOW:
        (folder / f"{view}.csv").write_text("created_on\n", encoding="utf-8")
    src = source(adapter="export", engine="snowflake", location="S")
    assert _keys(ExportAdapter().read(folder, src, "2026-01-01")) == {}


@pytest.mark.parametrize("view", SHOW)
def test_a_file_as_long_as_a_show_result_can_be_stops_the_read(tmp_path: Path, view: str) -> None:
    views = _views()
    # rows of another schema count too: the limit is that of the result
    place = "fk_schema_name" if view == "IMPORTED_KEYS" else "schema_name"
    row = {**views[view][0], place: "S2"}
    views[view] += [row] * (10_000 - len(views[view]))
    message = _stop(tmp_path, views)
    assert message.startswith(f"{view} has 10,000 rows")
    views[view].append(row)
    assert _stop(tmp_path, views).startswith(f"{view} has 10,001 rows")
    del views[view][-2:]
    assert _keys(_read(tmp_path, views)) == ALL


# --- the command -------------------------------------------------------------------------


def test_fact_snapshot_writes_the_keys_or_stops_with_one_line(tmp_path: Path) -> None:
    runner = CliRunner()
    root = tmp_path / "model"
    assert runner.invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    doc = {
        "kind": "source",
        "id": "shop",
        "title": "Shop",
        "source_kind": "warehouse",
        "access_mode": "export_file",
        "adapter": "export",
        "engine": "snowflake",
        "location": "S",
    }
    (root / "sources" / "shop.yaml").write_text(dump(doc), encoding="utf-8")

    def snapshot(folder: Path, date: str) -> Any:
        args = ["snapshot", "--root", str(root), "--source", "shop", "--date", date]
        return runner.invoke(app, [*args, "--from-export", str(folder)])

    result = snapshot(EXPORTS / "snowflake", "2026-01-01")
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[1:] == [
        f"2 foreign keys the snapshot does not hold (extensions.{KEYS_NOT_READ})"
    ]
    written = (root / "sources" / "snapshots" / "shop@2026-01-01.yaml").read_text(encoding="utf-8")
    assert _keys(Snapshot.model_validate(yaml.safe_load(written))) == ALL

    views = _views()
    for row in views["IMPORTED_KEYS"]:
        del row["fk_name"]
    result = snapshot(_folder(tmp_path / "export", views), "2026-01-02")
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    (line,) = result.output.splitlines()
    assert "IMPORTED_KEYS" in line and "'fk_name'" in line
    assert not (root / "sources" / "snapshots" / "shop@2026-01-02.yaml").exists()


@pytest.mark.parametrize("adapter", ["export", "sql", None])
def test_the_engine_decides_and_not_the_adapter(tmp_path: Path, adapter: str | None) -> None:
    """``fact export-sql`` and ``fact snapshot --from-export`` serve any source, also one whose
    metadata another adapter reads. The changelog entry says so."""
    runner = CliRunner()
    root = tmp_path / "model"
    assert runner.invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    doc = {
        "kind": "source",
        "id": "shop",
        "title": "Shop",
        "source_kind": "warehouse",
        "access_mode": "export_file",
        "engine": "snowflake",
        "location": "S",
        **({"adapter": adapter} if adapter else {}),
    }
    (root / "sources" / "shop.yaml").write_text(dump(doc), encoding="utf-8")
    printed = runner.invoke(app, ["export-sql", "--root", str(root), "--source", "shop"])
    assert printed.exit_code == 0
    assert printed.output.rstrip("\n") == _text("S").rstrip("\n")
    args = ["snapshot", "--root", str(root), "--source", "shop", "--date", "2026-01-01"]
    result = runner.invoke(app, [*args, "--from-export", str(EXPORTS / "snowflake")])
    assert result.exit_code == 0, result.output
    written = (root / "sources" / "snapshots" / "shop@2026-01-01.yaml").read_text(encoding="utf-8")
    assert _keys(Snapshot.model_validate(yaml.safe_load(written))) == ALL


def test_the_fixture_has_the_files_the_text_names() -> None:
    files = {path.stem for path in (EXPORTS / "snowflake").glob("*.csv")}
    assert files == {*STANDARD_VIEWS, *SHOW} - {"KEY_COLUMN_USAGE"}
    readme = (EXPORTS / "snowflake" / "README.md").read_text(encoding="utf-8")
    assert "Made by hand from the columns" in readme
    assert "never exported from Snowflake" in readme
