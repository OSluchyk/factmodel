"""The queries of ``fact export-sql`` ask for the schema that the read of the export keeps: the
last part of ``location``. The printed text runs on DuckDB, which has every standard view."""

import csv
from itertools import pairwise
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.adapters.export import ExportAdapter
from factmodel.cli import app
from factmodel.model.types import Source
from tests.adapters.helpers import source

# mssql, snowflake and trino, which have queries of their own, are in test_export_missing_views.py
GENERIC = ["databricks", "generic", "duckdb"]
PREFIX = {**dict.fromkeys(GENERIC, "INFORMATION_SCHEMA."), "postgres": "information_schema."}
VIEWS = [
    "TABLES",
    "COLUMNS",
    "TABLE_CONSTRAINTS",
    "KEY_COLUMN_USAGE",
    "REFERENTIAL_CONSTRAINTS",
]
# the key of ``o`` and its target in ``main``, and one table in another schema
DDL = (
    "CREATE TABLE p (id INT PRIMARY KEY);"
    "CREATE TABLE o (id INT PRIMARY KEY, p_id INT REFERENCES p (id));"
    "CREATE SCHEMA z; CREATE TABLE z.other (id INT);"
)
MAIN = {"o": ["foreign_key", "primary_key"], "p": ["primary_key"]}
OTHER: dict[str, list[str]] = {"other": []}


def _source(engine: str, location: str | None) -> Source:
    return source(adapter="export", engine=engine, location=location)


def _queries(src: Source) -> dict[str, str]:
    """The printed queries by view: each stands on the line after ``-- <VIEW>``."""
    lines = ExportAdapter().export_sql(src).splitlines()
    return {
        line.removeprefix("-- "): query
        for line, query in pairwise(lines)
        if query.startswith("SELECT ")
    }


def _round_trip(src: Source, folder: Path) -> dict[str, list[str]]:
    """Run the printed queries, save each result as the owner does, and read the folder."""
    duckdb = pytest.importorskip("duckdb")
    with duckdb.connect() as conn:
        conn.execute(DDL)
        for view, query in _queries(src).items():
            result = conn.execute(query)
            with (folder / f"{view}.csv").open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow([column[0] for column in result.description])
                writer.writerows(result.fetchall())
    snap = ExportAdapter().read(folder, src, "2026-12-30")
    return {o.name: sorted(c.constraint_type for c in o.constraints or []) for o in snap.objects}


@pytest.mark.parametrize("engine", PREFIX)
@pytest.mark.parametrize(
    ("location", "catalog", "schema"),
    [
        ("s", None, "s"),
        ("db.s", "db", "s"),
        ("a.db.s", "db", "s"),
        ("db.Sales_1", "db", "Sales_1"),
    ],
)
def test_each_query_filters_on_the_last_part(
    engine: str, location: str, catalog: str | None, schema: str
) -> None:
    queries = _queries(_source(engine, location))
    assert list(queries) == VIEWS
    for view, query in queries.items():
        column = "constraint_schema" if view == "REFERENTIAL_CONSTRAINTS" else "table_schema"
        named = "table_catalog" if view in ("TABLES", "COLUMNS") else "constraint_catalog"
        where = f"{named} = '{catalog}' AND " if catalog else ""
        assert query.split(" FROM ")[1] == (
            f"{PREFIX[engine]}{view} WHERE {where}{column} = '{schema}';"
        )
    assert ("udt_name" in queries["COLUMNS"]) == (engine == "postgres")


@pytest.mark.parametrize("engine", PREFIX)
def test_without_a_location_the_filter_is_the_flavours_own(engine: str) -> None:
    for view, query in _queries(_source(engine, None)).items():
        column = "constraint_schema" if view == "REFERENTIAL_CONSTRAINTS" else "table_schema"
        where = f" WHERE {column} = 'public'" if engine == "postgres" else ""
        assert query.split(" FROM ")[1] == f"{PREFIX[engine]}{view}{where};"


@pytest.mark.parametrize("engine", PREFIX)
@pytest.mark.parametrize("location", ["db.", "a.db.", ".", ".."])
def test_an_empty_last_part_asks_for_no_schema(tmp_path: Path, engine: str, location: str) -> None:
    """An unfinished location is not a location left out: it never widens the export to every
    schema, nor to the default one."""
    src = _source(engine, location)
    for view, query in _queries(src).items():
        column = "constraint_schema" if view == "REFERENTIAL_CONSTRAINTS" else "table_schema"
        assert query.split(" FROM ")[1] == f"{PREFIX[engine]}{view} WHERE {column} = '';"
    assert _round_trip(src, tmp_path) == {}
    assert {len(p.read_text().splitlines()) for p in tmp_path.iterdir()} == {1}  # headers only


@pytest.mark.parametrize("location", ["shop", "p.shop", "a.p.shop"])
def test_bigquery_names_the_whole_location(location: str) -> None:
    for view, query in _queries(_source("bigquery", location)).items():
        assert query.split(" FROM ")[1] == f"`{location}`.INFORMATION_SCHEMA.{view};"


@pytest.mark.parametrize("engine", PREFIX)
@pytest.mark.parametrize(
    ("location", "objects"),
    [("main", MAIN), ("memory.main", MAIN), ("a.memory.main", MAIN), ("memory.z", OTHER)],
)
def test_the_export_holds_what_the_read_keeps(
    tmp_path: Path, engine: str, location: str, objects: dict[str, list[str]]
) -> None:
    assert _round_trip(_source(engine, location), tmp_path) == objects


def test_the_command_prints_the_schema_alone(tmp_path: Path) -> None:
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / "lake.yml").write_text(
        "kind: source\nid: lake\ntitle: Lake\nsource_kind: warehouse\n"
        "access_mode: export_file\nadapter: export\nengine: databricks\nlocation: db.s\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(app, ["export-sql", "--root", str(tmp_path), "--source", "lake"])
    assert result.exit_code == 0, result.output
    assert (
        "INFORMATION_SCHEMA.TABLES WHERE table_catalog = 'db' AND table_schema = 's';"
        in result.output
    )
    assert "'db.s'" not in result.output
