"""What a reference reads besides the tables of its model is named (``sources.py``)."""

import pytest

from tests.engines import DUCKDB, SQLITE, run
from tests.sql_forms.sources import CATALOGUE, outside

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
        # each engine takes the CTE, not its system table or the file
        "WITH pg_class AS (SELECT 1), sqlite_master AS (SELECT * FROM pg_class) "
        "SELECT * FROM sqlite_master",
        'WITH "a.csv" AS (SELECT 1) SELECT * FROM "a.csv"',
        "WITH RECURSIVE n AS (WITH z AS (SELECT 1 AS i) SELECT i FROM z UNION ALL "
        "SELECT i + 1 FROM n WHERE i < 3) SELECT * FROM n",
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
        ("SELECT * FROM main.dwh.dim_person", ["main.dwh.dim_person"]),
        # the engines fold the case of ASCII letters alone; the first letter k is the Kelvin sign
        ('WITH "\u212a" AS (SELECT 1) SELECT * FROM k', ["k"]),
        ('WITH k AS (SELECT 1) SELECT * FROM "\u212a"', ["\u212a"]),
        ('WITH "\u00c9.csv" AS (SELECT 1) SELECT * FROM "\u00e9.csv"', ["\u00e9.csv"]),
        # a CTE that is not seen from there, or that a schema stands before
        ("WITH a AS (SELECT * FROM a) SELECT * FROM a", ["a"]),
        ("SELECT * FROM (WITH a AS (SELECT 1) SELECT * FROM a) AS d, a", ["a"]),
        ("WITH a AS (SELECT 1) SELECT * FROM main.a", ["main.a"]),
        ('WITH "a.b" AS (SELECT 1) SELECT * FROM a.b', ["a.b"]),
        ('SELECT * FROM "main.person"', ["main.person"]),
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
        ("SELECT * FROM (DESCRIBE dwh.dim_person)", DUCKDB, "DESCRIBE dwh.dim_person"),
        ("SELECT * FROM (DESCRIBE (SELECT 1))", DUCKDB, "DESCRIBE (SELECT 1)"),
        ("SELECT * FROM (SUMMARIZE '/a.csv')", DUCKDB, "SUMMARIZE '/a.csv'"),
        ("SELECT Format_Type(23, NULL)", DUCKDB, "FORMAT_TYPE()"),
        ("SELECT * FROM person WHERE get_block_size('x') > 0", DUCKDB, "GET_BLOCK_SIZE()"),
        ("SELECT * FROM pragma_table_list()", SQLITE, "PRAGMA_TABLE_LIST()"),
        ("SELECT 1 IN pragma_table_list()", SQLITE, "PRAGMA_TABLE_LIST()"),
        ("SELECT 1 IN sqlite_master", SQLITE, "sqlite_master"),
    ],
)
def test_a_function_or_a_name_behind_in_is_a_source(sql: str, engine: str, name: str) -> None:
    (found,) = outside(sql, engine, TABLES)
    assert name in (found, found.upper())


def test_the_functions_that_read_the_catalogue_are_those_of_duckdb() -> None:
    sql = (
        "SELECT function_name FROM duckdb_functions() "
        "WHERE function_type = 'macro' AND macro_definition ILIKE '%from %'"
    )
    assert {name for (name,) in run(DUCKDB, sql)} == CATALOGUE
    for name in CATALOGUE:
        for call in (f'"{name}"(1)', f"main.{name}(1)", f"(1).{name}()"):
            assert outside(f"SELECT {call} FROM person", DUCKDB, TABLES) == [f"{name}()"], call
    other = "SELECT NULLIF(1, 2), split_part('a,b', ',', 1), list_sum([1, 2])"
    assert outside(other, DUCKDB, TABLES) == []
    named = (
        "WITH format_type(x) AS (SELECT 1) SELECT x FROM format_type, person AS get_block_size(b)"
    )
    assert outside(named, DUCKDB, TABLES) == []


def test_a_statement_that_does_not_parse_again_is_named() -> None:
    (found,) = outside("SELECT * FROM (DESCRIBE AS", DUCKDB, TABLES)
    assert found == "what does not parse when it is written for duckdb"


def test_what_stands_behind_in_is_a_table_on_sqlite_alone() -> None:
    assert outside("SELECT 1 IN person", SQLITE, TABLES) == []
    assert outside("WITH a AS (SELECT 1) SELECT 1 IN A", SQLITE, TABLES) == []
    assert outside("SELECT 1 IN l FROM (SELECT [1, 2] AS l) AS d", DUCKDB, TABLES) == []
    lateral = (
        "SELECT * FROM person, LATERAL (SELECT person.sk) AS d, LATERAL UNNEST([1, 2]) AS u(x)"
    )
    assert outside(lateral, DUCKDB, TABLES) == []
