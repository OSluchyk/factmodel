"""The ``export`` adapter reads one catalog. The printed queries ask for the catalog that the
location names, the read keeps its rows only, and an export of two catalogs with a location that
names none stops with one line: a snapshot names an object without its catalog."""

import csv
import json
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.adapters.base import AdapterError
from factmodel.adapters.export import ExportAdapter
from factmodel.cli import app
from factmodel.model.types import Source
from tests.adapters.helpers import PG_DDL, PG_DSN, needs_pg, neutral, source
from tests.model.helpers import dump

# snowflake and trino, which lack a view, are in test_export_missing_views.py
GENERIC = ["duckdb", "generic", "databricks", "mssql"]
STANDARD = [*GENERIC, "postgres"]
CATALOG_COLUMN = {
    "TABLES": "table_catalog",
    "COLUMNS": "table_catalog",
    "TABLE_CONSTRAINTS": "constraint_catalog",
    "KEY_COLUMN_USAGE": "constraint_catalog",
    "REFERENTIAL_CONSTRAINTS": "constraint_catalog",
}
# the catalog ``memory`` is the one DuckDB opens; ``o`` is in both, with other columns
ONE = (
    "CREATE SCHEMA s; CREATE TABLE s.p (id INT PRIMARY KEY);"
    "CREATE TABLE s.o (id INT PRIMARY KEY, p_id INT REFERENCES s.p (id));"
)
TWO = ONE + (
    "ATTACH ':memory:' AS other; CREATE SCHEMA other.s;"
    "CREATE TABLE other.s.x (id INT PRIMARY KEY); CREATE TABLE other.s.o (name VARCHAR);"
)
MEMORY = [("o", ["id", "p_id"], ["foreign_key", "primary_key"]), ("p", ["id"], ["primary_key"])]
OTHER: list[Any] = [("o", ["name"], []), ("x", ["id"], ["primary_key"])]
STOP_TWO = (
    "the export holds 2 catalogs ('memory', 'other'); a snapshot names an object without its "
    "catalog, so a source reads one catalog: set location to <catalog>.<schema>"
)
STOP_ABSENT = (
    "location 'nocat.s' names the catalog 'nocat', and the export holds the schema 's' of "
    "'memory', 'other' only: set location to <catalog>.<schema> as the export has them"
)

Rows = list[dict[str, Any]]


def _source(engine: str, location: str | None) -> Source:
    return source(adapter="export", engine=engine, location=location)


def _queries(src: Source) -> dict[str, str]:
    lines = ExportAdapter().export_sql(src).splitlines()
    return {
        line.removeprefix("-- "): query
        for line, query in pairwise(lines)
        if query.startswith("SELECT ")
    }


def _save(folder: Path, view: str, names: list[str], rows: list[Any]) -> None:
    with (folder / f"{view}.csv").open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerows([names, *rows])


def _export(folder: Path, ddl: str, src: Source) -> Path:
    """Run the printed queries of ``src`` on DuckDB and save each result as the owner does."""
    duckdb = pytest.importorskip("duckdb")
    with duckdb.connect() as conn:
        conn.execute(ddl)
        for view, query in _queries(src).items():
            result = conn.execute(query)
            _save(folder, view, [c[0] for c in result.description], result.fetchall())
    return folder


def _by_hand(folder: Path, views: dict[str, Rows]) -> Path:
    for view, rows in views.items():
        (folder / f"{view}.json").write_text(json.dumps(rows), encoding="utf-8")
    return folder


def _read(folder: Path, src: Source) -> list[Any]:
    snap = ExportAdapter().read(folder, src, "2026-12-30")
    return [
        (o.name, [f.name for f in o.fields], sorted(c.constraint_type for c in o.constraints or []))
        for o in snap.objects
    ]


def _refusal(folder: Path, src: Source) -> str:
    with pytest.raises(AdapterError) as raised:
        ExportAdapter().read(folder, src)
    return str(raised.value)


def _table(catalog: str | None, schema: str, name: str) -> dict[str, Any]:
    return {
        "table_catalog": catalog,
        "table_schema": schema,
        "table_name": name,
        "table_type": "BASE TABLE",
    }


def _column(catalog: str | None, schema: str, table: str, name: str) -> dict[str, Any]:
    return {
        "table_catalog": catalog,
        "table_schema": schema,
        "table_name": table,
        "column_name": name,
        "ordinal_position": 1,
        "is_nullable": "NO",
        "data_type": "INT",
    }


@pytest.mark.parametrize("engine", STANDARD)
@pytest.mark.parametrize(
    ("location", "catalog"),
    [
        ("db.s", "db"),
        ("a.db.s", "db"),
        ("s", None),
        (None, None),
        (".s", None),
        ("a..s", None),
        ("db.", None),
        ("a.db.", None),
        (".", None),
        ("..", None),
    ],
)
def test_the_text_asks_for_the_catalog_that_the_location_names(
    engine: str, location: str | None, catalog: str | None
) -> None:
    """The catalog column comes first in every query; the filter and the comment line stand only
    for a location that names a catalog."""
    src = _source(engine, location)
    queries = _queries(src)
    assert list(queries) == list(CATALOG_COLUMN)
    for view, query in queries.items():
        column = CATALOG_COLUMN[view]
        assert query.startswith(f"SELECT {column}, ")
        where = query.partition(" WHERE ")[2]
        assert where.startswith(f"{column} = '{catalog}' AND ") == (catalog is not None)
        assert ("catalog" in where) == (catalog is not None)
    header = ExportAdapter().export_sql(src).split("\n\n")[0].splitlines()
    told = [line for line in header if "catalog" in line]
    assert told == (
        [f"-- Run the queries in a session that reads the catalog {catalog!r}."] * bool(catalog)
    )
    assert all(line.startswith("-- ") for line in header)


@pytest.mark.parametrize("location", ["p.shop", "a.p.shop", "shop", None])
def test_the_text_of_bigquery_names_no_catalog(location: str | None) -> None:
    assert "catalog" not in ExportAdapter().export_sql(_source("bigquery", location))


@pytest.mark.parametrize("engine", GENERIC)
@pytest.mark.parametrize(
    ("ddl", "location", "objects"),
    [
        (TWO, "memory.s", MEMORY),
        (TWO, "a.memory.s", MEMORY),
        (TWO, "other.s", OTHER),
        (TWO, "nocat.s", []),
        (ONE, "memory.s", MEMORY),
        (ONE, "a.memory.s", MEMORY),
        (ONE, "s", MEMORY),
        (ONE, None, MEMORY),
    ],
)
def test_the_export_holds_one_catalog(
    tmp_path: Path, engine: str, ddl: str, location: str | None, objects: list[Any]
) -> None:
    src = _source(engine, location)
    assert _read(_export(tmp_path, ddl, src), src) == objects


@pytest.mark.parametrize("engine", GENERIC)
@pytest.mark.parametrize("location", ["s", ".s", None])
def test_two_catalogs_stop_when_the_location_names_none(
    tmp_path: Path, engine: str, location: str | None
) -> None:
    src = _source(engine, location)
    assert _refusal(_export(tmp_path, TWO, src), src) == STOP_TWO


@pytest.mark.parametrize(
    ("location", "objects"), [("memory.s", MEMORY), ("a.memory.s", MEMORY), ("other.s", OTHER)]
)
def test_files_of_two_catalogs_are_cut_to_the_one_named(
    tmp_path: Path, location: str, objects: list[Any]
) -> None:
    folder = _export(tmp_path, TWO, _source("duckdb", None))
    assert _read(folder, _source("duckdb", location)) == objects


@pytest.mark.parametrize(("location", "target"), [("memory.s", "p"), ("other.s", "q")])
@pytest.mark.parametrize("unnamed", [False, True])
def test_keys_of_one_name_in_two_catalogs_stay_apart(
    tmp_path: Path, location: str, target: str, unnamed: bool
) -> None:
    """Each key view is cut to the catalog. A key row that names no catalog is kept."""
    catalog = location.split(".")[0]
    views: dict[str, Rows] = {view: [] for view in CATALOG_COLUMN}
    for where, refers in (("memory", "p"), ("other", "q")):
        own = {"constraint_catalog": where, "constraint_schema": "s", "table_schema": "s"}
        if unnamed:
            if where != catalog:
                continue
            own["constraint_catalog"] = ""
        for table in ("p", "q", "o"):
            key = {**own, "table_name": table, "constraint_name": f"{table}_pk"}
            views["TABLE_CONSTRAINTS"].append({**key, "constraint_type": "PRIMARY KEY"})
            views["KEY_COLUMN_USAGE"].append({**key, "column_name": "id", "ordinal_position": 1})
        key = {**own, "table_name": "o", "constraint_name": "o_fk"}
        views["TABLE_CONSTRAINTS"].append({**key, "constraint_type": "FOREIGN KEY"})
        views["KEY_COLUMN_USAGE"].append({**key, "column_name": "id", "ordinal_position": 1})
        views["REFERENTIAL_CONSTRAINTS"].append(
            {
                "constraint_catalog": own["constraint_catalog"],
                "constraint_schema": "s",
                "constraint_name": "o_fk",
                "unique_constraint_schema": "s",
                "unique_constraint_name": f"{refers}_pk",
            }
        )
    for where in ("memory", "other"):
        views["TABLES"] += [_table(where, "s", name) for name in ("p", "q", "o")]
        views["COLUMNS"] += [_column(where, "s", name, "id") for name in ("p", "q", "o")]
    snap = ExportAdapter().read(_by_hand(tmp_path, views), _source("duckdb", location))
    assert snap.extensions is None
    keys = {
        o.name: [
            (c.constraint_type, c.fields, c.references.object if c.references else None)
            for c in o.constraints or []
        ]
        for o in snap.objects
    }
    primary = ("primary_key", ["id"], None)
    assert keys == {
        "o": [("foreign_key", ["id"], target), primary],
        "p": [primary],
        "q": [primary],
    }


def test_a_byte_order_mark_does_not_hide_the_catalog(tmp_path: Path) -> None:
    folder = _export(tmp_path, TWO, _source("duckdb", None))
    for path in folder.iterdir():
        path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8-sig")
    assert _refusal(folder, _source("duckdb", "s")) == STOP_TWO
    assert _read(folder, _source("duckdb", "memory.s")) == MEMORY


def _marked(folder: Path, view: str, rows: Rows, names: list[str], quote: Any) -> None:
    """Save ``rows`` as CSV with a byte order mark, under the header ``names``."""
    with (folder / f"{view}.csv").open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle, quoting=quote)
        writer.writerows([names, *(list(row.values()) for row in rows)])


@pytest.mark.parametrize("quote", [csv.QUOTE_MINIMAL, csv.QUOTE_ALL])
@pytest.mark.parametrize("upper", [False, True])
@pytest.mark.parametrize("schema_first", [False, True])
def test_a_byte_order_mark_hides_neither_catalog_nor_schema(
    tmp_path: Path, quote: Any, upper: bool, schema_first: bool
) -> None:
    """With the catalog or the schema first. The key ``pk`` is in every catalog."""
    views: dict[str, Rows] = {view: [] for view in list(CATALOG_COLUMN)[:4]}
    for catalog, schema in (("memory", "s"), ("other", "s"), ("third", "t")):
        key = {
            "constraint_catalog": catalog,
            "table_schema": schema,
            "table_name": "o",
            "constraint_name": "pk",
        }
        views["TABLES"].append(_table(catalog, schema, "o"))
        views["COLUMNS"].append(_column(catalog, schema, "o", f"of_{catalog}"))
        views["TABLE_CONSTRAINTS"].append({**key, "constraint_type": "PRIMARY KEY"})
        views["KEY_COLUMN_USAGE"].append(
            {**key, "column_name": f"of_{catalog}", "ordinal_position": 1}
        )
    for view, rows in views.items():
        if schema_first:
            rows = [{"table_schema": r["table_schema"], **r} for r in rows]
        names = [name.upper() if upper else name for name in rows[0]]
        _marked(tmp_path, view, rows, names, quote)
    (tmp_path / "REFERENTIAL_CONSTRAINTS.csv").write_bytes(b"")
    assert _refusal(tmp_path, _source("duckdb", "s")) == STOP_TWO
    snap = ExportAdapter().read(tmp_path, _source("duckdb", "other.s"))
    ((table, (key_read,)),) = [(o, o.constraints or []) for o in snap.objects]
    assert [f.name for f in table.fields] == key_read.fields == ["of_other"]
    assert _read(tmp_path, _source("duckdb", "t")) == [("o", ["of_third"], ["primary_key"])]
    # the catalog of the location is in the files, with another schema
    assert "of 'memory', 'other' only" in _refusal(tmp_path, _source("duckdb", "third.s"))


@pytest.mark.parametrize("engine", ["duckdb", "postgres", "bigquery"])
@pytest.mark.parametrize("location", ["project.shop", "project.Shop", "shop"])
def test_a_byte_order_mark_in_files_without_a_catalog_reads_as_before(
    tmp_path: Path, engine: str, location: str
) -> None:
    """An export of an earlier version: the mark hides the schema, so a location cuts nothing."""
    tables = [["shop", "t", "BASE TABLE"], ["other", "u", "BASE TABLE"]]
    columns = [["shop", "t", "id", 1, "NO", "INT64"], ["other", "u", "id", 1, "NO", "INT64"]]
    _save(tmp_path, "TABLES", ["table_schema", "table_name", "table_type"], tables)
    names = ["table_schema", "table_name", "column_name", "ordinal_position", "is_nullable"]
    _save(tmp_path, "COLUMNS", [*names, "data_type"], columns)
    for path in tmp_path.iterdir():
        path.write_text(path.read_text(encoding="utf-8"), encoding="utf-8-sig")
    assert _read(tmp_path, _source(engine, location)) == [("t", ["id"], []), ("u", ["id"], [])]


@pytest.mark.parametrize(
    ("engine", "column"), [("bigquery", "table_catalog"), ("duckdb", '"table_catalog"')]
)
def test_the_mark_stays_where_the_read_has_no_catalog(
    tmp_path: Path, engine: str, column: str
) -> None:
    """BigQuery does not look at the catalog, and a name that holds quotes is another column."""
    tables = [_table("a", at, name) for at, name in (("s", "t"), ("x", "u"))]
    columns = [_column("a", at, name, "id") for at, name in (("s", "t"), ("x", "u"))]
    for view, rows in (("TABLES", tables), ("COLUMNS", columns)):
        ordered = [{"table_schema": row["table_schema"], **row} for row in rows]
        names = [column if name == "table_catalog" else name for name in ordered[0]]
        _marked(tmp_path, view, ordered, names, csv.QUOTE_MINIMAL)
    assert [o[0] for o in _read(tmp_path, _source(engine, "a.s"))] == ["t", "u"]


def test_a_byte_order_mark_before_a_long_open_quote_reads_as_before(tmp_path: Path) -> None:
    """Without the mark the quote would open a field that holds the whole file."""
    rows = "".join(f"s,t{n:06},BASE TABLE\n" for n in range(8000))
    text = '\ufeff"table_schema,table_name,table_type\n' + rows
    (tmp_path / "TABLES.csv").write_text(text, encoding="utf-8")
    _save(tmp_path, "COLUMNS", ["table_schema", "table_name", "column_name", "data_type"], [])
    assert len(_read(tmp_path, _source("duckdb", "p.s"))) == 8000


def test_an_open_quote_before_the_catalog_reads_as_before(tmp_path: Path) -> None:
    """The first name is compared exactly: with one quote it is no catalog column."""
    text = '\ufeff"table_catalog,table_schema,table_name,table_type\na,s,t,BASE TABLE\n'
    (tmp_path / "TABLES.csv").write_text(text, encoding="utf-8")
    _save(tmp_path, "COLUMNS", ["table_schema", "table_name", "column_name", "data_type"], [])
    assert _read(tmp_path, _source("duckdb", "a.s")) == [("t", [], [])]


def test_a_temporary_table_of_duckdb_is_in_a_catalog_of_its_own(tmp_path: Path) -> None:
    ddl = "CREATE TABLE p (id INT PRIMARY KEY); CREATE TEMP TABLE t (id INT);"
    named, none = _source("duckdb", "memory.main"), _source("duckdb", "main")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert _read(_export(tmp_path / "a", ddl, named), named) == [("p", ["id"], ["primary_key"])]
    assert "('memory', 'temp')" in _refusal(_export(tmp_path / "b", ddl, none), none)


def test_the_catalog_is_compared_as_written_and_before_the_schema(tmp_path: Path) -> None:
    folder = _by_hand(
        tmp_path,
        {
            "TABLES": [_table("DB", "s", "a"), _table("other", "t", "a")],
            "COLUMNS": [_column("DB", "s", "a", "id"), _column("other", "t", "a", "id")],
        },
    )
    assert "of 'DB' only" in _refusal(folder, _source("duckdb", "db.s"))
    # ``a`` is in two schemas as well: the line names the catalogs
    assert "holds 2 catalogs ('DB', 'other')" in _refusal(folder, _source("duckdb", None))


def test_files_without_the_catalog_named_stop(tmp_path: Path) -> None:
    folder = _export(tmp_path, TWO, _source("duckdb", None))
    assert _refusal(folder, _source("duckdb", "nocat.s")) == STOP_ABSENT


def test_the_catalogs_are_counted_in_the_schema_that_is_read(tmp_path: Path) -> None:
    folder = _by_hand(
        tmp_path,
        {
            "TABLES": [_table("db", "t", "a"), _table("other", "s", "b")],
            "COLUMNS": [_column("db", "t", "a", "id"), _column("other", "s", "b", "id")],
        },
    )
    assert _read(folder, _source("duckdb", "s")) == [("b", ["id"], [])]
    assert _read(folder, _source("duckdb", "db.t")) == [("a", ["id"], [])]
    absent = _refusal(folder, _source("duckdb", "db.s"))
    assert "'db'" in absent and "holds the schema 's' of 'other' only:" in absent
    # no name repeats, and two catalogs still stop: keys are paired by schema and name
    assert "('db', 'other')" in _refusal(folder, _source("duckdb", None))


def test_a_second_catalog_in_columns_alone_stops(tmp_path: Path) -> None:
    folder = _by_hand(
        tmp_path,
        {
            "TABLES": [_table("memory", "s", "o")],
            "COLUMNS": [_column("memory", "s", "o", "id"), _column("other", "s", "o", "name")],
        },
    )
    assert _refusal(folder, _source("duckdb", "s")) == STOP_TWO
    assert _read(folder, _source("duckdb", "memory.s")) == [("o", ["id"], [])]


@pytest.mark.parametrize("none", [None, ""])
def test_a_row_that_names_no_catalog_is_kept(tmp_path: Path, none: str | None) -> None:
    folder = _by_hand(
        tmp_path,
        {
            "TABLES": [_table("db", "s", "a"), _table(none, "s", "b")],
            "COLUMNS": [_column("db", "s", "a", "id"), _column(none, "s", "b", "id")],
        },
    )
    for location in ("s", "db.s"):
        assert [o[0] for o in _read(folder, _source("duckdb", location))] == ["a", "b"]


@pytest.mark.parametrize("location", ["shop", "shop.shop", None])
def test_another_catalog_name_in_the_key_views_changes_nothing(
    tmp_path: Path, location: str | None
) -> None:
    """ClickHouse writes ``def`` in its key view and the database in ``TABLES``."""
    key = {
        "table_catalog": "def",
        "constraint_catalog": "def",
        "table_schema": "shop",
        "table_name": "p",
        "constraint_name": "PRIMARY",
    }
    folder = _by_hand(
        tmp_path,
        {
            "TABLES": [_table("shop", "shop", "p")],
            "COLUMNS": [_column("shop", "shop", "p", "id")],
            "TABLE_CONSTRAINTS": [{**key, "constraint_type": "PRIMARY KEY"}],
            "KEY_COLUMN_USAGE": [{**key, "column_name": "id", "ordinal_position": 1}],
        },
    )
    assert _read(folder, _source("clickhouse", location)) == [("p", ["id"], ["primary_key"])]


def test_the_bigquery_read_does_not_look_at_the_catalog(tmp_path: Path) -> None:
    """A project may hold a dot, so the part before the dataset is not the whole project."""
    folder = _by_hand(
        tmp_path,
        {
            "TABLES": [_table("example.com:proj", "shop", "t")],
            "COLUMNS": [_column("example.com:proj", "shop", "t", "id")],
        },
    )
    assert _read(folder, _source("bigquery", "example.com:proj.shop")) == [("t", ["id"], [])]
    refusal = _refusal(folder, _source("duckdb", "example.com:proj.shop"))
    assert "'com:proj'" in refusal and "'example.com:proj'" in refusal


@pytest.mark.parametrize("cut", ["\n", "\r", "\r\n", "\x0b", "\x0c", "\x85", "\u2028", "\u2029"])
def test_a_line_break_in_the_catalog_stays_in_the_comment(tmp_path: Path, cut: str) -> None:
    (tmp_path / "sources").mkdir()
    location = json.dumps(f"north{cut}region.s")
    (tmp_path / "sources" / "shop.yaml").write_text(
        "kind: source\nid: shop\ntitle: Shop\nsource_kind: warehouse\n"
        "access_mode: export_file\nadapter: export\nengine: duckdb\n"
        f"location: {location}\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(app, ["export-sql", "--root", str(tmp_path), "--source", "shop"])
    assert result.exit_code == 0, result.output
    header = result.stdout_bytes.decode("utf-8").partition("-- TABLES")[0].splitlines()
    assert all(line.startswith("-- ") for line in header if line)
    told = [line for line in header if "catalog" in line]
    assert len(told) == 1 and "north" in told[0] and "region" in told[0]


@pytest.mark.parametrize(("location", "line"), [("s", STOP_TWO), ("nocat.s", STOP_ABSENT)])
def test_the_command_stops_and_writes_nothing(tmp_path: Path, location: str, line: str) -> None:
    runner, root = CliRunner(), tmp_path / "model"
    assert runner.invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    doc = {
        "kind": "source",
        "id": "shop",
        "title": "Shop",
        "source_kind": "warehouse",
        "access_mode": "export_file",
        "adapter": "export",
        "engine": "duckdb",
        "location": location,
        "current_pin": f"duckdb:{location}@2026-01-01",
    }
    path = root / "sources" / "shop.yaml"
    path.write_text(dump(doc), encoding="utf-8")
    sources = root / "sources"
    before = {p: p.read_bytes() for p in sources.rglob("*") if p.is_file()}
    folder = tmp_path / "x"
    folder.mkdir()
    _export(folder, TWO, _source("duckdb", None))
    args = ["snapshot", "--root", str(root), "--source", "shop", "--from-export", str(folder)]
    result = runner.invoke(app, args)
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert result.output.splitlines() == [line]
    assert {p: p.read_bytes() for p in sources.rglob("*") if p.is_file()} == before


@needs_pg
def test_the_queries_run_on_postgres(tmp_path: Path) -> None:
    from sqlalchemy import create_engine, text

    assert PG_DSN is not None
    engine = create_engine(PG_DSN)
    snaps = {}
    try:
        # never committed, so no other test sees the schema
        with engine.connect() as conn:
            conn.execute(text("CREATE SCHEMA s"))
            conn.execute(text("SET LOCAL search_path TO s"))
            conn.execute(text(PG_DDL))
            db = conn.execute(text("SELECT current_database()")).scalar_one()
            for location in ("s", f"{db}.s", "nodb.s"):
                folder = tmp_path / location
                folder.mkdir()
                src = _source("postgres", location)
                for view, query in _queries(src).items():
                    result = conn.execute(text(query))
                    _save(folder, view, list(result.keys()), [tuple(r) for r in result])
                snaps[location] = ExportAdapter().read(folder, src, "2026-12-30")
            conn.rollback()
    finally:
        engine.dispose()
    named = snaps[f"{db}.s"]
    assert [o.name for o in named.objects] == ["customer_totals", "customers", "orders"]
    assert [c.constraint_type for o in named.objects for c in o.constraints or []] == [
        "primary_key",
        "unique",
        "foreign_key",
        "primary_key",
    ]
    assert neutral(named) == neutral(snaps["s"])
    assert snaps["nodb.s"].objects == []
    lines = {len(p.read_text().splitlines()) for p in (tmp_path / "nodb.s").iterdir()}
    assert lines == {1}  # headers only
