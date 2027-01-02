"""An engine that lacks a standard view, or a column of one: the printed text has only queries the
engine has and says which view is missing. A primary or unique key that an export lists without its
columns is listed under ``extensions.declared_keys_not_read``."""

import csv
import json
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.adapters.base import IN_PART, AdapterError
from factmodel.adapters.export import (
    DECLARED_KEYS_NOT_READ,
    KEYS_NOT_READ,
    STANDARD_VIEWS,
    ExportAdapter,
    build,
)
from factmodel.adapters.export.flavours.snowflake import EXTRA_VIEWS
from factmodel.cli import app
from tests.adapters.helpers import source
from tests.model.helpers import dump

runner = CliRunner()
Views = dict[str, list[dict[str, Any]]]

LOCATIONS = ["s", "db.s", "a.db.s", "db.Sales_1", None, ".s", "a..s", "db.", "a.db.", ".", ".."]
OTHERS = ["databricks", "mysql", "duckdb", "redshift", "sqlserver"]


def _text(engine: str, location: str | None = "s") -> str:
    return ExportAdapter().export_sql(source(adapter="export", engine=engine, location=location))


def _queries(text: str) -> dict[str, str]:
    """The query under each line ``-- <VIEW>``. Fails on a line that is neither empty, a comment
    of the header, such a line, nor the one query under it."""
    header, *blocks = re.split(r"^-- ([A-Z_]+)\n", text, flags=re.MULTILINE)
    assert all(not line or line.startswith("-- ") for line in header.splitlines()), header
    out: dict[str, str] = {}
    for view, block in zip(blocks[::2], blocks[1::2], strict=True):
        (query,) = [line for line in block.splitlines() if line]
        assert query.startswith("SHOW " if view in EXTRA_VIEWS else "SELECT ")
        assert query.endswith(";") and "--" not in query
        assert query.count(";") == 1 and view not in out
        out[view] = query
    return out


def _notes(engine: str, location: str | None = "s") -> str:
    """The comment lines the text of ``engine`` has and that of ``generic`` does not, as one."""
    generic = _text("generic", location).replace("engine generic", f"engine {engine}")
    header = _text(engine, location).split("\n\n")[0].splitlines()
    return " ".join(line[3:] for line in header if line not in generic.splitlines())


# --- the printed text --------------------------------------------------------------------


@pytest.mark.parametrize("location", LOCATIONS)
def test_sql_server_is_not_asked_for_the_column_it_does_not_have(location: str | None) -> None:
    generic, mssql = _queries(_text("generic", location)), _queries(_text("mssql", location))
    assert tuple(mssql) == STANDARD_VIEWS
    assert "position_in_unique_constraint" not in _text("mssql", location)
    usage = generic["KEY_COLUMN_USAGE"]
    expected = usage.replace("ordinal_position, position_in_unique_constraint", "ordinal_position")
    assert expected != usage
    assert mssql["KEY_COLUMN_USAGE"] == expected
    assert expected.count(" FROM ") == 1
    for view in ("TABLES", "COLUMNS", "TABLE_CONSTRAINTS"):
        assert mssql[view] == generic[view]


@pytest.mark.parametrize("location", LOCATIONS)
def test_sql_server_names_a_target_only_where_it_is_a_constraint(location: str | None) -> None:
    generic = _queries(_text("generic", location))["REFERENTIAL_CONSTRAINTS"]
    mssql = _queries(_text("mssql", location))["REFERENTIAL_CONSTRAINTS"]
    view = " FROM INFORMATION_SCHEMA.REFERENTIAL_CONSTRAINTS"
    columns, _, where = mssql.rpartition(view)
    names, _, expected = generic.rpartition(view)
    assert where == expected
    assert columns.startswith(names.removesuffix("unique_constraint_name") + "CASE WHEN EXISTS (")
    # the key by its schema and name, and a constraint of its target table: two databases that
    # differ only in one of these conditions need SQL Server to tell them apart
    assert "FROM sys.foreign_keys f JOIN sys.key_constraints k ON " in columns
    assert (
        "ON k.parent_object_id = f.referenced_object_id AND k.unique_index_id = f.key_index_id "
        "WHERE f.schema_id = SCHEMA_ID(constraint_schema) AND f.name = constraint_name) THEN"
    ) in columns
    assert columns.endswith(" THEN unique_constraint_name ELSE '' END AS unique_constraint_name")


@pytest.mark.parametrize("location", LOCATIONS)
def test_sql_server_says_which_foreign_key_is_not_read(location: str | None) -> None:
    own = _text("mssql", location).split("\n\n")[0].splitlines()
    assert sum("unique index" in line for line in own) == 1
    assert sum(KEYS_NOT_READ in line for line in own) == 1
    notes = _notes("mssql", location)
    assert "A foreign key that SQL Server binds to a unique index" in notes
    assert "is not read: the standard views do not hold the columns of an index. " in notes
    assert notes.endswith(f"The snapshot lists it under extensions.{KEYS_NOT_READ}.")
    assert "catalog" not in notes


@pytest.mark.parametrize("location", LOCATIONS)
def test_snowflake_gets_no_query_for_the_view_it_does_not_have(location: str | None) -> None:
    generic, snowflake = (
        _queries(_text("generic", location)),
        _queries(_text("snowflake", location)),
    )
    del generic["KEY_COLUMN_USAGE"]
    assert list(snowflake) == [*generic, *EXTRA_VIEWS]
    assert {view: snowflake[view] for view in generic} == generic
    assert not any("KEY_COLUMN_USAGE" in query for query in snowflake.values())
    notes = _notes("snowflake", location)
    assert "Snowflake has no view KEY_COLUMN_USAGE" in notes
    assert "snapshot holds no" not in notes
    assert f"extensions.{KEYS_NOT_READ} (foreign keys)" in notes
    assert f"extensions.{DECLARED_KEYS_NOT_READ} (primary and unique keys)" in notes


@pytest.mark.parametrize("location", LOCATIONS)
def test_trino_gets_the_two_queries_it_can_run(location: str | None) -> None:
    generic, trino = _queries(_text("generic", location)), _queries(_text("trino", location))
    assert trino == {view: generic[view] for view in ("TABLES", "COLUMNS")}
    notes = _notes("trino", location)
    assert "no views TABLE_CONSTRAINTS, KEY_COLUMN_USAGE and REFERENTIAL_CONSTRAINTS" in notes
    assert "the snapshot holds no key" in notes


@pytest.mark.parametrize("engine", OTHERS)
@pytest.mark.parametrize("location", LOCATIONS)
def test_another_engine_gets_the_text_of_generic(engine: str, location: str | None) -> None:
    generic = _text("generic", location)
    assert _text(engine, location) == generic.replace("engine generic", f"engine {engine}")
    assert tuple(_queries(generic)) == STANDARD_VIEWS


def test_a_location_with_the_words_of_the_column_stays_whole() -> None:
    location = "db, position_in_unique_constraint.s, position_in_unique_constraint"
    generic, mssql = _queries(_text("generic", location)), _queries(_text("mssql", location))
    usage = mssql["KEY_COLUMN_USAGE"]
    assert usage.split(" FROM ")[1] == generic["KEY_COLUMN_USAGE"].split(" FROM ")[1]
    assert "position_in_unique_constraint" not in usage.split(" FROM ")[0]
    location = "db, unique_constraint_name.s, unique_constraint_name"
    generic, mssql = _queries(_text("generic", location)), _queries(_text("mssql", location))
    where = generic["REFERENTIAL_CONSTRAINTS"].partition(" WHERE ")[2]
    assert mssql["REFERENTIAL_CONSTRAINTS"].endswith(f"CONSTRAINTS WHERE {where}")


@pytest.mark.parametrize("engine", ["postgres", "bigquery"])
def test_an_engine_with_its_own_queries_gets_no_other_comment(engine: str) -> None:
    assert _notes(engine) == ""


@pytest.mark.parametrize("engine", ["mssql", "snowflake", "trino"])
@pytest.mark.parametrize("location", LOCATIONS)
def test_the_catalog_line_is_that_of_generic(engine: str, location: str | None) -> None:
    def told(name: str) -> list[str]:
        header = _text(name, location).split("\n\n")[0].splitlines()
        return [line for line in header if "catalog" in line]

    assert told(engine) == told("generic")
    assert len(told(engine)) == (location in ("db.s", "a.db.s", "db.Sales_1"))


# --- the printed queries, run ------------------------------------------------------------

# the catalog ``memory`` is the one DuckDB opens; ``o`` is in both, with other columns
ONE = (
    "CREATE SCHEMA s; CREATE TABLE s.p (id INT PRIMARY KEY);"
    "CREATE TABLE s.o (id INT PRIMARY KEY, p_id INT REFERENCES s.p (id));"
)
TWO = ONE + (
    "ATTACH ':memory:' AS other; CREATE SCHEMA other.s;"
    "CREATE TABLE other.s.x (id INT PRIMARY KEY); CREATE TABLE other.s.o (name VARCHAR);"
)
THREE = ONE + "CREATE SCHEMA z; CREATE TABLE z.other (id INT);"
MEMORY = {"o": ["id", "p_id"], "p": ["id"]}
OTHER = {"o": ["name"], "x": ["id"]}
# the tables of the keys each case lists: of a primary key, of a foreign key
RUNS: list[tuple[str, str | None, dict[str, list[str]], list[str], list[str]]] = [
    (ONE, "s", MEMORY, ["o", "p"], ["o"]),
    (ONE, None, MEMORY, ["o", "p"], ["o"]),
    (ONE, "memory.s", MEMORY, ["o", "p"], ["o"]),
    (ONE, "a.memory.s", MEMORY, ["o", "p"], ["o"]),
    (TWO, "memory.s", MEMORY, ["o", "p"], ["o"]),
    (TWO, "other.s", OTHER, ["x"], []),
    (TWO, "nocat.s", {}, [], []),
    (THREE, "memory.z", {"other": ["id"]}, [], []),
    (ONE, "db.", {}, [], []),
    (ONE, "a.db.", {}, [], []),
    (ONE, ".", {}, [], []),
    (ONE, "..", {}, [], []),
]


def _export(folder: Path, ddl: str, engine: str, location: str | None) -> dict[str, list[Any]]:
    """Run the printed queries on DuckDB, which has every view, and save each result as the
    owner does. Returns the rows by view. The query of SQL Server that reads its ``sys`` views is
    the one of generic here, and the SHOW commands of Snowflake are not run."""
    duckdb = pytest.importorskip("duckdb")
    folder.mkdir()
    saved = {}
    with duckdb.connect() as conn:
        conn.execute(ddl)
        queries = _queries(_text(engine, location))
        if engine == "mssql":
            generic = _queries(_text("generic", location))
            queries["REFERENTIAL_CONSTRAINTS"] = generic["REFERENTIAL_CONSTRAINTS"]
        for view, query in queries.items():
            if view in EXTRA_VIEWS:
                continue
            result = conn.execute(query)
            names, rows = [c[0] for c in result.description], result.fetchall()
            with (folder / f"{view}.csv").open("w", newline="", encoding="utf-8") as handle:
                csv.writer(handle).writerows([names, *rows])
            saved[view] = [dict(zip(names, row, strict=True)) for row in rows]
    return saved


def _read_folder(folder: Path, engine: str, location: str | None) -> Any:
    src = source(adapter="export", engine=engine, location=location)
    return ExportAdapter().read(folder, src, "2026-01-01")


def _columns(snap: Any) -> dict[str, list[str]]:
    return {o.name: [f.name for f in o.fields] for o in snap.objects}


@pytest.mark.parametrize("engine", ["snowflake", "trino"])
@pytest.mark.parametrize(("ddl", "location", "objects", "primary", "foreign"), RUNS)
def test_the_export_gives_the_objects_of_generic_and_no_key(
    tmp_path: Path,
    engine: str,
    ddl: str,
    location: str | None,
    objects: dict[str, list[str]],
    primary: list[str],
    foreign: list[str],
) -> None:
    saved = _export(tmp_path / "own", ddl, engine, location)
    _export(tmp_path / "generic", ddl, "generic", location)
    snap = _read_folder(tmp_path / "own", engine, location)
    generic = _read_folder(tmp_path / "generic", "generic", location)
    assert len(saved) == (4 if engine == "snowflake" else 2)
    assert _columns(snap) == _columns(generic) == objects
    assert _keys(snap) == {}
    assert generic.extensions is None
    # the names of the constraints are those DuckDB made
    listed: dict[str, list[str]] = {}
    for row in saved.get("TABLE_CONSTRAINTS", []):
        entry = f"{row['table_name']}.{row['constraint_name']}"
        listed.setdefault(row["constraint_type"], []).append(entry)
    if engine == "trino":
        assert snap.extensions is None
        return
    extensions = snap.extensions or {}
    assert [entry.split(".")[0] for entry in extensions.get(DECLARED_KEYS_NOT_READ, [])] == primary
    assert [entry.split(".")[0] for entry in extensions.get(KEYS_NOT_READ, [])] == foreign
    expected = {
        KEYS_NOT_READ: sorted(listed.get("FOREIGN KEY", [])),
        DECLARED_KEYS_NOT_READ: sorted(listed.get("PRIMARY KEY", [])),
    }
    assert extensions == {key: entries for key, entries in expected.items() if entries}


@pytest.mark.parametrize(("ddl", "location"), [run[:2] for run in RUNS])
def test_the_other_queries_of_sql_server_give_what_generic_gives(
    tmp_path: Path, ddl: str, location: str | None
) -> None:
    snaps = []
    for engine in ("mssql", "generic"):
        assert len(_export(tmp_path / engine, ddl, engine, location)) == 5
        snaps.append(_read_folder(tmp_path / engine, engine, location))
    own, generic = snaps
    assert _columns(own) == _columns(generic)
    assert _keys(own) == _keys(generic)
    assert own.extensions is None and generic.extensions is None


@pytest.mark.parametrize("engine", ["mssql", "snowflake", "trino"])
@pytest.mark.parametrize("location", ["s", ".s", None])
def test_two_catalogs_stop_the_read_as_for_generic(
    tmp_path: Path, engine: str, location: str | None
) -> None:
    for name in (engine, "generic"):
        _export(tmp_path / name, TWO, name, location)
        with pytest.raises(AdapterError) as raised:
            _read_folder(tmp_path / name, name, location)
        assert str(raised.value) == (
            "the export holds 2 catalogs ('memory', 'other'); a snapshot names an object without "
            "its catalog, so a source reads one catalog: set location to <catalog>.<schema>"
        )


# --- the read ----------------------------------------------------------------------------


def _views() -> Views:
    """p and pp with a primary key, o with a primary and a foreign key, oo with a unique key and
    a foreign key ``(y, x)`` to the unique key ``(b, a)`` of pp."""
    columns = {"p": ["id"], "o": ["id", "p_id"], "pp": ["a", "b"], "oo": ["x", "y", "u"]}
    keys = [
        ("p", "pk_p", "PRIMARY KEY", ["id"]),
        ("o", "pk_o", "PRIMARY KEY", ["id"]),
        ("o", "fk_o", "FOREIGN KEY", ["p_id"]),
        ("pp", "pk_pp", "PRIMARY KEY", ["a", "b"]),
        ("pp", "uq_pp", "UNIQUE", ["b", "a"]),
        ("oo", "uq_oo", "unique", ["u"]),
        ("oo", "fk_oo", "FOREIGN KEY", ["y", "x"]),
    ]
    return {
        "TABLES": [
            {"table_schema": "s", "table_name": t, "table_type": "BASE TABLE"} for t in columns
        ],
        "COLUMNS": [
            {
                "table_schema": "s",
                "table_name": t,
                "column_name": name,
                "ordinal_position": at,
                "is_nullable": "NO",
                "data_type": "int",
            }
            for t, names in columns.items()
            for at, name in enumerate(names, 1)
        ],
        "TABLE_CONSTRAINTS": [
            {"table_schema": "s", "table_name": t, "constraint_name": k, "constraint_type": kind}
            for t, k, kind, _ in keys
        ],
        # as SQL Server gives it: no position_in_unique_constraint
        "KEY_COLUMN_USAGE": [
            {
                "table_schema": "s",
                "table_name": t,
                "constraint_name": k,
                "column_name": name,
                "ordinal_position": at,
            }
            for t, k, _, names in keys
            for at, name in enumerate(names, 1)
        ],
        "REFERENTIAL_CONSTRAINTS": [
            {
                "constraint_schema": "s",
                "constraint_name": k,
                "unique_constraint_schema": "s",
                "unique_constraint_name": target,
            }
            for k, target in (("fk_o", "pk_p"), ("fk_oo", "uq_pp"))
        ],
    }


FOREIGN = ["o.fk_o", "oo.fk_oo"]
DECLARED = ["o.pk_o", "oo.uq_oo", "p.pk_p", "pp.pk_pp", "pp.uq_pp"]


def _read(views: Views, engine: str = "mssql", location: str | None = "s") -> Any:
    src = source(adapter="export", engine=engine, location=location)
    return build(views, source=src, taken_on="2026-01-01")


def _keys(snap: Any) -> dict[str, tuple[list[str], tuple[str, list[str]] | None]]:
    return {
        f"{o.name}.{k.name}": (
            k.fields,
            (k.references.object, k.references.fields) if k.references else None,
        )
        for o in snap.objects
        for k in o.constraints or []
    }


def test_the_keys_of_sql_server_are_read_without_the_position() -> None:
    snap = _read(_views())
    assert _keys(snap) == {
        "p.pk_p": (["id"], None),
        "o.pk_o": (["id"], None),
        "o.fk_o": (["p_id"], ("p", ["id"])),
        "pp.pk_pp": (["a", "b"], None),
        "pp.uq_pp": (["b", "a"], None),
        "oo.uq_oo": (["u"], None),
        "oo.fk_oo": (["y", "x"], ("pp", ["b", "a"])),
    }
    assert snap.extensions is None


@pytest.mark.parametrize("name", ["", None])
@pytest.mark.parametrize("location", ["s", None])
def test_a_foreign_key_with_no_target_name_is_not_held(
    name: str | None, location: str | None
) -> None:
    """The printed query of SQL Server gives an empty name for a key to a unique index, and another
    export may give a null. Another schema has a key of the same name."""
    views = _views()
    views["REFERENTIAL_CONSTRAINTS"][0]["unique_constraint_name"] = name
    other = {"constraint_schema": "z", "unique_constraint_schema": "s"}
    views["REFERENTIAL_CONSTRAINTS"].append(
        {**other, "constraint_name": "fk_o", "unique_constraint_name": "pk_p"}
    )
    snap = _read(views, location=location)
    assert set(_keys(snap)) == {"oo.fk_oo", *DECLARED}
    assert snap.extensions == {KEYS_NOT_READ: ["o.fk_o"]}


@pytest.mark.parametrize(
    ("engine", "location"),
    [("mssql", "s"), ("snowflake", "s"), ("postgres", "s"), ("bigquery", "s"), ("generic", None)],
)
@pytest.mark.parametrize("usage", [None, []])
def test_a_primary_or_unique_key_without_its_columns_is_listed(
    engine: str, location: str | None, usage: list[Any] | None
) -> None:
    views = _views()
    del views["KEY_COLUMN_USAGE"]
    if usage is not None:
        views["KEY_COLUMN_USAGE"] = usage
    views["TABLE_CONSTRAINTS"].append(dict(views["TABLE_CONSTRAINTS"][0]))  # each entry once
    snap = _read(views, engine, location)
    assert _keys(snap) == {}
    assert snap.extensions == {KEYS_NOT_READ: FOREIGN, DECLARED_KEYS_NOT_READ: DECLARED}


def test_a_key_is_listed_alone_when_only_its_rows_are_missing() -> None:
    views = _views()
    views["KEY_COLUMN_USAGE"] = [
        row for row in views["KEY_COLUMN_USAGE"] if row["constraint_name"] != "pk_pp"
    ]
    snap = _read(views)
    assert set(_keys(snap)) == {*FOREIGN, *DECLARED} - {"pp.pk_pp"}
    assert snap.extensions == {DECLARED_KEYS_NOT_READ: ["pp.pk_pp"]}


def test_a_key_held_under_another_type_is_not_the_key() -> None:
    views = _views()
    views["TABLE_CONSTRAINTS"] = [
        {**views["TABLE_CONSTRAINTS"][0], "constraint_name": "k", "constraint_type": kind}
        for kind in ("PRIMARY KEY", "FOREIGN KEY")
    ]
    views["KEY_COLUMN_USAGE"] = [{**views["KEY_COLUMN_USAGE"][0], "constraint_name": "k"}]
    snap = _read(views)
    assert set(_keys(snap)) == {"p.k"}
    assert snap.extensions == {KEYS_NOT_READ: ["p.k"]}


@pytest.mark.parametrize(
    ("engine", "enforced"), [("mssql", True), ("snowflake", False), ("trino", False)]
)
def test_whether_a_key_is_enforced_is_the_engines_value(engine: str, enforced: bool) -> None:
    keys = [k for o in _read(_views(), engine).objects for k in o.constraints or []]
    assert len(keys) == 7
    assert {k.enforced for k in keys} == {enforced}


def test_a_row_of_a_table_that_is_not_held_needs_no_name() -> None:
    views = _views()
    views["TABLE_CONSTRAINTS"] += [
        {"table_schema": "s", "table_name": "gone", "constraint_type": kind}
        for kind in ("CHECK", "PRIMARY KEY")
    ]
    assert _read(views).extensions is None


def test_an_export_of_tables_and_columns_lists_nothing() -> None:
    views = {view: rows for view, rows in _views().items() if view in ("TABLES", "COLUMNS")}
    assert _read(views, "trino").extensions is None


@pytest.mark.parametrize("with_columns", [True, False])
def test_what_is_no_key_of_a_held_table_is_in_no_list(with_columns: bool) -> None:
    views = _views()
    views["TABLES"] = [
        {"table_schema": "s", "table_name": "t", "table_type": "BASE TABLE"},
        {"table_schema": "s", "table_name": "v", "table_type": "VIEW"},
    ]
    views["COLUMNS"] = [
        {**views["COLUMNS"][0], "table_name": t, "column_name": name}
        for t, name in (("t", "bad col"), ("t", "n"), ("v", "n"))
    ]
    keys = [
        ("t", "pk_t", "PRIMARY KEY", "bad col"),
        ("t", "ck_t", "CHECK", None),
        ("v", "pk_v", "PRIMARY KEY", "n"),
        ("gone", "pk_gone", "PRIMARY KEY", "id"),
    ]
    views["TABLE_CONSTRAINTS"] = [
        {"table_schema": "s", "table_name": t, "constraint_name": k, "constraint_type": kind}
        for t, k, kind, _ in keys
    ]
    views["KEY_COLUMN_USAGE"] = [
        {**views["KEY_COLUMN_USAGE"][0], "table_name": t, "constraint_name": k, "column_name": name}
        for t, k, _, name in keys
        if name and with_columns
    ]
    # with its columns, pk_t is lost with a column the model cannot hold: read_in_part tells it
    declared = {} if with_columns else {DECLARED_KEYS_NOT_READ: ["t.pk_t"]}
    assert _read(views).extensions == {**declared, IN_PART: ["t", "t.bad col"]}


# --- the command -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("names", "line"),
    [
        (
            ["pk_o"],
            "1 primary or unique key the snapshot does not hold "
            "(extensions.declared_keys_not_read)",
        ),
        (
            ["pk_o", "uq_oo"],
            "2 primary or unique keys the snapshot does not hold "
            "(extensions.declared_keys_not_read)",
        ),
    ],
)
def test_the_command_prints_one_line_for_the_list(
    tmp_path: Path, names: list[str], line: str
) -> None:
    root, folder = tmp_path / "model", tmp_path / "export"
    assert runner.invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    doc = {
        "kind": "source",
        "id": "shop",
        "title": "Shop",
        "source_kind": "warehouse",
        "access_mode": "export_file",
        "adapter": "export",
        "engine": "mssql",
        "location": "s",
    }
    (root / "sources" / "shop.yaml").write_text(dump(doc), encoding="utf-8")
    views = _views()
    views["COLUMNS"].append({**views["COLUMNS"][0], "column_name": "a b", "ordinal_position": 9})
    lost = {*names, "fk_o"}
    views["KEY_COLUMN_USAGE"] = [
        row for row in views["KEY_COLUMN_USAGE"] if row["constraint_name"] not in lost
    ]
    folder.mkdir()
    for view, rows in views.items():
        (folder / f"{view}.json").write_text(json.dumps(rows), encoding="utf-8")
    args = ["--root", str(root), "--source", "shop"]
    printed = runner.invoke(app, ["export-sql", *args])
    assert printed.exit_code == 0 and "position_in_unique_constraint" not in printed.output
    result = runner.invoke(
        app, ["snapshot", *args, "--date", "2026-01-01", "--from-export", str(folder)]
    )
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[1:] == [
        "1 foreign key the snapshot does not hold (extensions.keys_not_read)",
        line,
        "2 tables and columns read in part (extensions.read_in_part)",
    ]
    text = (root / "sources" / "snapshots" / "shop@2026-01-01.yaml").read_text(encoding="utf-8")
    entries = "".join(f"  - {'oo' if name == 'uq_oo' else 'o'}.{name}\n" for name in names)
    assert f"declared_keys_not_read:\n{entries}" in text
