"""A column typed ``bit varying``, with or without a length. PostgreSQL and DuckDB take it;
sqlglot reads ``bit`` and stops at the next word. The reader gives the column the type text the
file writes, the class ``bit`` has, and what follows the type: a list, ``NOT NULL``. DuckDB
judges in process, PostgreSQL when ``FACT_PG_DSN`` is set."""

import uuid
from typing import Any

import duckdb
import pytest

from factmodel.adapters.git import read_ddl
from tests.adapters.helpers import PG_DSN, needs_pg

# The column list, and the type text, list flag and nullable of ``h``.
FORMS = [
    ("h bit varying(5) NOT NULL, n INT", "bit varying(5)", False, False),
    ("h bit varying NOT NULL, n INT", "bit varying", False, False),
    ("h bit varying(5)[] NOT NULL, n INT", "bit varying(5)", True, False),
    ("h bit varying(5) ARRAY NOT NULL, n INT", "bit varying(5)", True, False),
    ("h bit varying[], n INT", "bit varying", True, True),
    ("h bit varying ARRAY, n INT", "bit varying", True, True),
    ("n INT, h bit varying(5)", "bit varying(5)", False, True),
    ("n INT, h BIT VARYING (5) [] DEFAULT NULL", "BIT VARYING (5)", True, True),
    (
        "h bit\n  -- the length follows\n  varying(8) NOT NULL, n INT",
        "bit varying(8)",
        False,
        False,
    ),
    ("h Bit   Varying(8) ARRAY[4] NOT NULL, n INT", "Bit Varying(8)", True, False),
    # the same type in a cast of a default or a check
    (
        "h bit varying(3) DEFAULT CAST('101' AS bit varying(3)) NOT NULL, n INT",
        "bit varying(3)",
        False,
        False,
    ),
    ("h bit varying(3) CHECK (h <> '1'::bit varying(3)), n INT", "bit varying(3)", False, True),
]


def _read(columns: str, dialect: str) -> tuple[Any, ...]:
    in_part: list[str] = []
    not_known: list[str] = []
    objects, fallback = read_ddl(
        f"CREATE TABLE t ({columns});", dialect, True, in_part=in_part, not_known=not_known
    )
    return objects, fallback, in_part, not_known


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
@pytest.mark.parametrize(("columns", "text", "listed", "nullable"), FORMS)
def test_the_type_reads_whole(
    dialect: str, columns: str, text: str, listed: bool, nullable: bool
) -> None:
    (obj,), fallback, in_part, not_known = _read(columns, dialect)
    assert sorted(f["name"] for f in obj["fields"]) == ["h", "n"]
    h = next(f for f in obj["fields"] if f["name"] == "h")
    assert (h["type"], h.get("repeated", False), h["nullable"]) == (text, listed, nullable)
    # the class is the one ``bit(5)`` has: the type text begins with the same word
    assert h["type_class"] == _read("h bit(5)", dialect)[0][0]["fields"][0]["type_class"]
    assert (fallback, in_part, not_known) == ([], [], [])


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_the_word_and_the_brackets_give_one_list(dialect: str) -> None:
    word = _read("h bit varying(5) ARRAY NOT NULL, n INT", dialect)
    assert word == _read("h bit varying(5)[] NOT NULL, n INT", dialect)


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_a_column_named_bit_keeps_the_type_written_after_it(dialect: str) -> None:
    """At the head of an item ``bit`` is the name, and the word after it is the type."""
    for columns in ("n INT, bit varying", "bit varying, n INT", 'n INT, "bit" varying(5)'):
        (obj,), *_ = _read(columns, dialect)
        got = {f["name"]: f["type"] for f in obj["fields"]}
        assert got["bit"].startswith("varying"), columns


@pytest.mark.parametrize("dialect", ["redshift", "mysql", "tsql", "sqlite", "snowflake"])
def test_other_dialects_read_as_before(dialect: str) -> None:
    """No engine of these was asked whether it takes the type: the column is cut and listed."""
    (obj,), _, in_part, _ = _read("h bit varying(5) NOT NULL, n INT", dialect)
    h = obj["fields"][0]
    assert (h["name"], h["type"], h["nullable"]) == ("h", "bit", False)
    assert in_part == ["t", "t.h"]


def test_a_domain_over_the_type_has_its_class() -> None:
    text = "CREATE DOMAIN flags AS bit varying(8) NOT NULL;\nCREATE TABLE t (h flags, n INT);"
    not_known: list[str] = []
    (obj,), fallback = read_ddl(text, "postgres", True, not_known=not_known)
    plain = _read("h bit varying(8)", "postgres")[0][0]["fields"][0]["type_class"]
    assert (obj["fields"][0]["type"], obj["fields"][0]["type_class"]) == ("flags", plain)
    assert (fallback, not_known) == ([], [])


def _shape(obj: dict[str, Any]) -> list[tuple[str, bool, bool]]:
    return [(f["name"], f["nullable"], f.get("repeated", False)) for f in obj["fields"]]


@pytest.mark.parametrize("columns", [form[0] for form in FORMS])
def test_duckdb_creates_each_table_with_the_columns_the_reader_gives(columns: str) -> None:
    with duckdb.connect() as conn:
        conn.execute(f"CREATE TABLE t ({columns})")
        rows = conn.execute("DESCRIBE t").fetchall()
    (obj,), *_ = _read(columns, "duckdb")
    assert _shape(obj) == [(r[0], r[2] == "YES", r[1].endswith("]")) for r in rows]


@needs_pg
def test_postgresql_creates_each_table_with_the_columns_the_reader_gives() -> None:
    import psycopg

    assert PG_DSN is not None
    name = f"fact_bits_{uuid.uuid4().hex}"
    query = (
        "SELECT column_name, is_nullable = 'YES', data_type = 'ARRAY' "
        "FROM information_schema.columns WHERE table_name = 't' ORDER BY ordinal_position"
    )
    got, want = [], []
    with psycopg.connect(PG_DSN, autocommit=True) as server:
        server.execute(f"CREATE DATABASE {name}")  # type: ignore[call-overload]
        try:
            with psycopg.connect(PG_DSN, dbname=name, autocommit=True) as conn:
                for columns, *_ in FORMS:
                    conn.execute(f"CREATE TABLE t ({columns})")  # type: ignore[call-overload]
                    want.append(list(conn.execute(query).fetchall()))
                    conn.execute("DROP TABLE t")
                    (obj,), *_ = _read(columns, "postgres")
                    got.append(_shape(obj))
        finally:
            server.execute(f"DROP DATABASE {name}")  # type: ignore[call-overload]
    assert got == want
