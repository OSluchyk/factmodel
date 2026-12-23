"""A column whose type is named by a word of the language, in PostgreSQL and DuckDB.

Both engines take any word they do not reserve as the name of a type: ``cube`` of the
PostgreSQL extension, a type a file creates as ``format`` or ``partition``. sqlglot reads such
a word as syntax, so the column was lost. Each engine judges the texts: it creates a type by
the word, then a table with a column of it.
"""

import uuid
from collections.abc import Callable
from typing import Any

import duckdb
import pytest
from sqlglot.dialects.dialect import Dialect

from factmodel.adapters import git
from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import read_ddl
from tests.adapters.helpers import PG_DSN, needs_pg

FORMS = [
    "CREATE TABLE t (id INT, c {w}, z INT);",
    "CREATE TABLE t (c {w});",
    "CREATE TABLE t (id INT, c {w} NOT NULL, z INT);",
    "CREATE TABLE t (id INT, c {w}[], z INT);",
    "CREATE TABLE t (id INT, c {w} DEFAULT NULL, z {w});",
    'CREATE TABLE t (id INT PRIMARY KEY, "c" {w} CHECK (id > 0), UNIQUE (id));',
]
# sqlglot reads no type of this name, written with quotes or without
NOT_READ = {"nullable"}


def _words(dialect: str) -> list[str]:
    """The words sqlglot reads as syntax and not as a type."""
    family = Dialect.get_or_raise(dialect)
    types = family.parser_class.TYPE_TOKENS
    keywords = family.tokenizer_class.KEYWORDS
    return sorted(
        word.lower()
        for word, kind in keywords.items()
        if word.replace("_", "").isalpha() and kind not in types
    )


def _columns(text: str, dialect: str) -> tuple[list[str] | None, list[str]]:
    """The columns of ``t`` as the reader gives them, and the tables it lists as read in part."""
    in_part: list[str] = []
    try:
        objects, _ = read_ddl(text, dialect, True, in_part=in_part)
    except AdapterError:
        return None, in_part
    return [f["name"] for f in objects[0]["fields"]], in_part


def _findings(
    dialect: str, engine: Callable[[str, str], list[str] | None]
) -> tuple[list[str], set[str]]:
    """Each text the engine takes that the reader reads otherwise or lists, and the words the
    engine took as the name of a type the reader would not know."""
    found, taken = [], set()
    for word in _words(dialect):
        if word in NOT_READ:
            continue
        for form in FORMS:
            text = form.format(w=word)
            want = engine(word, text)
            if want is None:
                continue
            taken.add(word)
            if _columns(text, dialect) != (want, []):
                found.append(f"{text!r}: {_columns(text, dialect)}, the engine holds {want}")
    return found, taken


def _duckdb(word: str, text: str) -> list[str] | None:
    with duckdb.connect() as conn:
        try:
            conn.execute(f"CREATE TYPE {word} AS STRUCT(a INT)")
            conn.execute(text)
        except duckdb.Error:
            return None
        return [row[0] for row in conn.execute("DESCRIBE t").fetchall()]


def _postgres(conn: Any, word: str, text: str) -> list[str] | None:
    import psycopg

    columns = (
        "SELECT attname FROM pg_attribute "
        "WHERE attrelid = 't'::regclass AND attnum > 0 ORDER BY attnum"
    )
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(f"CREATE TYPE {word} AS (a INT)")
            conn.execute(text)
            return [row[0] for row in conn.execute(columns).fetchall()]
    except psycopg.Error:
        return None


def test_duckdb_holds_each_column_whose_type_is_named_by_a_word() -> None:
    found, taken = _findings("duckdb", _duckdb)
    assert found == []
    assert {"cube", "rollup", "format", "partition", "index", "set", "view", "update"} <= taken


@needs_pg
def test_postgresql_holds_each_column_whose_type_is_named_by_a_word() -> None:
    import psycopg

    assert PG_DSN is not None
    name = f"fact_types_{uuid.uuid4().hex}"
    with psycopg.connect(PG_DSN, autocommit=True) as server:
        server.execute(f"CREATE DATABASE {name}")  # type: ignore[call-overload]
        try:
            with psycopg.connect(PG_DSN, dbname=name, autocommit=True) as conn:
                found, taken = _findings("postgres", lambda word, text: _postgres(conn, word, text))
        finally:
            server.execute(f"DROP DATABASE {name}")  # type: ignore[call-overload]
    assert found == []
    wanted = {"cube", "rollup", "format", "partition", "index", "set", "view", "update"}
    assert wanted | {"pivot", "qualify", "show", "semi"} <= taken


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_the_column_keeps_the_type_the_file_writes_and_its_key(dialect: str) -> None:
    not_known: list[str] = []
    in_part: list[str] = []
    text = (
        "CREATE TABLE t (id INT NOT NULL, c cube NOT NULL, d Cube[], e public.cube,"
        " f format(3) PRIMARY KEY);"
    )
    objects, _ = read_ddl(text, dialect, True, in_part=in_part, not_known=not_known)
    fields = {f["name"]: f for f in objects[0]["fields"]}
    assert [f["type"] for f in fields.values()] == [
        "INT",
        "cube",
        "Cube",
        "public.cube",
        "format(3)",
    ]
    assert {f["type_class"] for name, f in fields.items() if name != "id"} == {"other"}
    assert fields["c"]["nullable"] is False
    assert fields["d"].get("repeated") is True
    assert "repeated" not in fields["c"]
    assert [(k["constraint_type"], k["fields"]) for k in objects[0]["constraints"]] == [
        ("primary_key", ["f"])
    ]
    assert in_part == []
    assert not_known == ["t.c", "t.d", "t.e", "t.f"]


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_a_type_the_file_creates_by_a_word_gives_its_class(dialect: str) -> None:
    text = "CREATE TYPE format AS ENUM ('a', 'b');\nCREATE TABLE t (id INT, c format);"
    not_known: list[str] = []
    objects, _ = read_ddl(text, dialect, True, not_known=not_known)
    c = objects[0]["fields"][1]
    assert (c["name"], c["type"], c["type_class"]) == ("c", "format", "text")
    assert not_known == []


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
@pytest.mark.parametrize("word", ["for", "table", "select", "window", "using"])
def test_a_word_the_engine_reserves_names_no_type(dialect: str, word: str) -> None:
    """The engine refuses the text. The reader makes no column of the word."""
    columns, in_part = _columns(f"CREATE TABLE t (id INT, c {word}, z INT);", dialect)
    assert columns is None or "c" not in columns
    assert columns is None or in_part == ["t"]


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_a_word_before_a_word_that_follows_no_type_is_read_as_sqlglot_reads_it(
    dialect: str,
) -> None:
    """``x format KEY`` is an item sqlglot reads as it is written, so the word is no type
    there. Read as one, it would stop the statement beside an item that needs the word as a
    type."""
    text = "CREATE TABLE t (n INT, x format KEY, y format (n) REFERENCES o (n));"
    columns, _ = _columns(text, dialect)
    assert columns == ["n", "x", "y"]
    tokens = git._tokens(text, dialect)
    named = git._keywords_as_names(tokens, dialect)
    assert [tokens[k - 1].text for k in sorted(named)] == ["y"]


@pytest.mark.parametrize("dialect", ["mysql", "tsql", "snowflake", "redshift", "sqlite"])
def test_other_dialects_read_as_before(dialect: str) -> None:
    """No engine of these was asked which words it takes as the name of a type."""
    assert (
        git._keywords_as_names(git._tokens("CREATE TABLE t (id INT, c cube);", dialect), dialect)
        == set()
    )


def test_a_statement_sqlglot_reads_is_parsed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The word is looked for only after sqlglot refused the statement as it is written."""
    looked = [0]
    words = git._keywords_as_names

    def counted(*args: Any) -> Any:
        looked[0] += 1
        return words(*args)

    monkeypatch.setattr(git, "_keywords_as_names", counted)
    read_ddl("CREATE TABLE t (id INT, c ltree, d hstore NOT NULL);", "postgres", True)
    assert looked[0] == 0
