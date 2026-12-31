"""What a reference reads besides the tables of its model is named (``sources.py``)."""

import pytest

from tests.engines import DUCKDB, SQLITE
from tests.sql_forms.sources import outside

TABLES = {"person", "main.visit", "dwh.dim_person"}
BOTH = (SQLITE, DUCKDB)


@pytest.mark.parametrize("engine", BOTH)
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "SELECT * FROM PERSON AS p JOIN visit ON TRUE",
        "SELECT * FROM main.person, Main.Visit",
        "SELECT * FROM Dwh.DIM_person",
        "SELECT * FROM (person)",
        "SELECT * FROM (SELECT * FROM (VALUES (1)) AS v) AS d",
        "SELECT * FROM person WHERE EXISTS (SELECT 1 FROM visit) OR 1 IN (SELECT sk FROM person)",
        "WITH Open AS (SELECT * FROM person), b AS (SELECT * FROM open) SELECT * FROM B",
        'WITH "open visits" AS (SELECT 1) SELECT * FROM "open visits"',
        "WITH RECURSIVE n AS (SELECT 1 AS i UNION ALL SELECT i + 1 FROM n WHERE i < 3) "
        "SELECT * FROM n",
    ],
)
def test_the_tables_and_the_ctes_are_not_outside(sql: str, engine: str) -> None:
    assert outside(sql, engine, TABLES) == []


@pytest.mark.parametrize("engine", BOTH)
@pytest.mark.parametrize(
    ("sql", "names"),
    [
        ("SELECT * FROM nowhere", ["nowhere"]),
        ("SELECT * FROM sqlite_master", ["sqlite_master"]),
        ("SELECT * FROM main.sqlite_master", ["main.sqlite_master"]),
        ("SELECT * FROM (person JOIN pg_class ON TRUE)", ["pg_class"]),
        ('SELECT * FROM "/a folder/rows.csv"', ["/a folder/rows.csv"]),
        # the last name, the schema or the database of another table
        ("SELECT * FROM dim_person", ["dim_person"]),
        ("SELECT * FROM raw.dim_person", ["raw.dim_person"]),
        ("SELECT * FROM other.main.person", ["other.main.person"]),
        # a CTE that is not seen from there, or that a schema stands before
        ("WITH a AS (SELECT * FROM a) SELECT * FROM a", ["a"]),
        ("SELECT * FROM (WITH a AS (SELECT 1) SELECT * FROM a) AS d, a", ["a"]),
        ("WITH a AS (SELECT 1) SELECT * FROM main.a", ["main.a"]),
        # a system table or a file, whatever a CTE is called
        ("WITH pg_class AS (SELECT 1) SELECT * FROM pg_class", ["pg_class"]),
        ('WITH "a.csv" AS (SELECT 1) SELECT * FROM "a.csv"', ["a.csv"]),
        ("SELECT (SELECT MAX(x) FROM nowhere) FROM person ORDER BY 1", ["nowhere"]),
    ],
)
def test_another_source_is_outside(sql: str, names: list[str], engine: str) -> None:
    assert outside(sql, engine, TABLES) == names


@pytest.mark.parametrize(
    ("sql", "engine", "name"),
    [
        ("SELECT * FROM read_text('/a.txt')", DUCKDB, "READ_TEXT('/a.txt')"),
        ("SELECT * FROM person, LATERAL duckdb_tables()", DUCKDB, "LATERAL DUCKDB_TABLES()"),
        ("SELECT * FROM pragma_table_list()", SQLITE, "PRAGMA_TABLE_LIST()"),
        ("SELECT 1 IN pragma_table_list()", SQLITE, "PRAGMA_TABLE_LIST()"),
        ("SELECT 1 IN sqlite_master", SQLITE, "sqlite_master"),
    ],
)
def test_a_function_or_a_name_behind_in_is_a_source(sql: str, engine: str, name: str) -> None:
    (found,) = outside(sql, engine, TABLES)
    assert name in found


def test_what_stands_behind_in_is_a_table_on_sqlite_alone() -> None:
    assert outside("SELECT 1 IN person", SQLITE, TABLES) == []
    assert outside("WITH a AS (SELECT 1) SELECT 1 IN A", SQLITE, TABLES) == []
    assert outside("SELECT 1 IN l FROM (SELECT [1, 2] AS l) AS d", DUCKDB, TABLES) == []
    lateral = "SELECT * FROM person, LATERAL (SELECT person.sk) AS d, UNNEST([1, 2]) AS u(x)"
    assert outside(lateral, DUCKDB, TABLES) == []
