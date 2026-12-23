"""Three spellings of a type that sqlglot reads only in part. ``national character`` and
``national char``, with or without ``varying``, and ``nchar varying``: PostgreSQL and DuckDB
take them and hold the type without the word. An interval whose last field, ``second``, has a
precision: PostgreSQL takes it. The reader gives the column the type text the file writes, the
class of the type the engine holds, and what follows the type: a list, ``NOT NULL``. DuckDB
judges in process, PostgreSQL when ``FACT_PG_DSN`` is set."""

import uuid
from typing import Any

import duckdb
import pytest

from factmodel.adapters.git import read_ddl
from tests.adapters.helpers import PG_DSN, needs_pg

NATIONAL = [
    *("national character varying(5)", "national character(5)", "national char varying(5)"),
    *("national char(5)", "national character", "national char varying", "nchar varying(4)"),
    *("nchar varying", "NATIONAL  Character\n Varying (5)", "nchar /* of 4 */ varying(4)"),
]
INTERVAL = [
    *("interval day to second(3)", "interval hour to second(2)", "interval minute to second(0)"),
    *("interval second(3)", "INTERVAL Second (6)", "interval day to -- the last field\n second(3)"),
]
TAILS = ["", "[]", " ARRAY", "[3]", " ARRAY[3]"]


def _read(columns: str, dialect: str) -> tuple[Any, ...]:
    in_part: list[str] = []
    not_known: list[str] = []
    objects, fallback = read_ddl(
        f"CREATE TABLE t ({columns});", dialect, True, in_part=in_part, not_known=not_known
    )
    return objects, fallback, in_part, not_known


def _text(written: str) -> str:
    """The type text a snapshot holds: no comment, one space where the file has whitespace."""
    for comment in ("/* of 4 */", "-- the last field\n"):
        written = written.replace(comment, " ")
    return " ".join(written.split())


def _cases(dialect: str) -> list[tuple[str, str]]:
    types = NATIONAL + (INTERVAL if dialect == "postgres" else [])
    cases = [(written, tail) for written in types for tail in TAILS]
    if dialect == "duckdb":
        # a list of ``char(n)`` keeps the text of sqlglot there, with or without ``national``
        cases = [(written, tail) for written, tail in cases if not ("char(" in written and tail)]
    return cases


def _held(written: str, tail: str, dialect: str) -> tuple[str, str, bool, bool]:
    (obj,), fallback, in_part, not_known = _read(f"h {written}{tail} NOT NULL, n INT", dialect)
    assert [f["name"] for f in obj["fields"]] == ["h", "n"], written + tail
    assert (fallback, in_part, not_known) == ([], [], []), written + tail
    h = obj["fields"][0]
    return h["type"], h["type_class"], h.get("repeated", False), h["nullable"]


def _class_of(held: str, dialect: str) -> str:
    """The class the reader gives the type as the engine writes it."""
    return str(_read(f"h {held.removesuffix('[]')}", dialect)[0][0]["fields"][0]["type_class"])


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_the_type_reads_whole_with_the_text_of_the_file(dialect: str) -> None:
    for written, tail in _cases(dialect):
        text, cls, listed, nullable = _held(written, tail, dialect)
        assert (text, listed, nullable) == (_text(written), bool(tail), False), written + tail
        assert cls == ("interval" if written in INTERVAL else "text"), written + tail


def test_duckdb_holds_each_column_as_the_reader_gives_it() -> None:
    for written, tail in _cases("duckdb"):
        with duckdb.connect() as conn:
            conn.execute(f"CREATE TABLE t (h {written}{tail} NOT NULL, n INT)")
            _, held, null, *_ = conn.execute("DESCRIBE t").fetchall()[0]
        _, cls, listed, nullable = _held(written, tail, "duckdb")
        assert (listed, nullable) == (held.endswith("]"), null == "YES"), written + tail
        assert cls == _class_of(held.split("[")[0], "duckdb"), written + tail


@needs_pg
def test_postgresql_holds_each_column_as_the_reader_gives_it() -> None:
    import psycopg

    assert PG_DSN is not None
    name = f"fact_types_{uuid.uuid4().hex}"
    query = (
        "SELECT format_type(atttypid, atttypmod), attnotnull FROM pg_attribute "
        "WHERE attrelid = 't'::regclass AND attname = 'h'"
    )
    with psycopg.connect(PG_DSN, autocommit=True) as server:
        server.execute(f"CREATE DATABASE {name}")  # type: ignore[call-overload]
        try:
            with psycopg.connect(PG_DSN, dbname=name, autocommit=True) as conn:
                for written, tail in _cases("postgres"):
                    columns = f"h {written}{tail} NOT NULL, n INT"
                    conn.execute(f"CREATE TABLE t ({columns})")  # type: ignore[call-overload]
                    held, not_null = conn.execute(query).fetchone() or ("", None)
                    conn.execute("DROP TABLE t")
                    _, cls, listed, nullable = _held(written, tail, "postgres")
                    assert (listed, nullable) == (held.endswith("[]"), not not_null), columns
                    assert cls == _class_of(held, "postgres"), columns
        finally:
            server.execute(f"DROP DATABASE {name}")  # type: ignore[call-overload]


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_the_word_at_the_head_of_an_item_is_the_name_of_a_column(dialect: str) -> None:
    """After a comma or the opening parenthesis the word is a name, and the next is its type."""
    columns = "national character(5), n INT, nchar varying, interval second"
    (obj,), *_ = _read(columns, dialect)
    got = [(f["name"], f["type"]) for f in obj["fields"]]
    assert got == [
        ("national", "character(5)"),
        ("n", "INT"),
        ("nchar", "varying"),
        ("interval", "second"),
    ]


def test_the_type_in_a_cast_of_a_default_or_a_check_lists_nothing() -> None:
    columns = (
        "x text DEFAULT CAST('a' AS national character varying(3)) NOT NULL, "
        "y interval DEFAULT '1'::interval second(2) CHECK (y < '9'::interval day to second(3)), "
        "z nchar varying(3) CHECK (z <> 'a'::nchar varying(3))"
    )
    (obj,), fallback, in_part, _ = _read(columns, "postgres")
    got = [(f["name"], f["type"], f["nullable"]) for f in obj["fields"]]
    assert got == [("x", "text", False), ("y", "interval", True), ("z", "nchar varying(3)", True)]
    assert (fallback, in_part) == ([], [])


def test_an_interval_without_a_precision_and_one_before_its_fields_read_as_before() -> None:
    for written in ("interval", "interval(3)", "interval year to month", "interval day to second"):
        assert _held(written, "", "postgres")[:2] == (written, "interval")


def test_duckdb_has_no_precision_on_a_field_and_the_column_is_cut_and_listed() -> None:
    """DuckDB refuses the spelling, so its reading stays what it was."""
    with duckdb.connect() as conn, pytest.raises(duckdb.Error):
        conn.execute("CREATE TABLE t (h interval second(3))")
    (obj,), _, in_part, _ = _read("h interval second(3) NOT NULL, n INT", "duckdb")
    h = obj["fields"][0]
    assert (h["name"], h["type"], h["nullable"]) == ("h", "interval second", False)
    assert in_part == ["t", "t.h"]


@pytest.mark.parametrize("dialect", ["redshift", "mysql", "tsql", "sqlite", "snowflake"])
def test_other_dialects_read_as_before(dialect: str) -> None:
    """No engine of these was asked whether it takes the type: the column is cut and listed."""
    (obj,), _, in_part, _ = _read("h national character varying(5) NOT NULL, n INT", dialect)
    h = obj["fields"][0]
    assert (h["name"], h["nullable"]) == ("h", False)
    assert h["type"] in ("national", "national character")
    assert in_part == ["t", "t.h"]


def test_a_domain_over_the_type_has_its_class() -> None:
    text = (
        "CREATE DOMAIN label AS national character varying(8) NOT NULL;\n"
        "CREATE DOMAIN span AS interval day to second(3);\n"
        "CREATE TABLE t (h label, s span, n INT);"
    )
    not_known: list[str] = []
    (obj,), fallback = read_ddl(text, "postgres", True, not_known=not_known)
    got = [(f["name"], f["type"], f["type_class"]) for f in obj["fields"][:2]]
    assert got == [("h", "label", "text"), ("s", "span", "interval")]
    assert (fallback, not_known) == ([], [])
