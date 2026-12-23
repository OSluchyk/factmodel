"""A column typed ``<type> ARRAY``, the standard spelling of ``<type>[]``. PostgreSQL and DuckDB
take it anywhere in a column list. The reader gives such a column the fields its ``<type>[]``
spelling has, whatever follows it. DuckDB judges in process, PostgreSQL when ``FACT_PG_DSN`` is
set."""

import re
import subprocess
import uuid
from pathlib import Path
from typing import Any

import duckdb
import pytest
from sqlglot.dialects.dialect import Dialect

import factmodel.adapters.git as git
from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import GitAdapter, read_ddl
from tests.adapters.helpers import PG_DSN, needs_pg, source

# The column list with the word, and the same list with brackets.
FORMS = [
    ("n INT, h INTEGER ARRAY", "n INT, h INTEGER[]"),
    ("h INTEGER ARRAY[4], n INT", "h INTEGER[4], n INT"),
    ("h INTEGER ARRAY, n INT", "h INTEGER[], n INT"),
    ("h TEXT ARRAY DEFAULT '{}', n INT", "h TEXT[] DEFAULT '{}', n INT"),
    ("h INTEGER ARRAY NOT NULL, n INT", "h INTEGER[] NOT NULL, n INT"),
    ("h INTEGER ARRAY NOT NULL", "h INTEGER[] NOT NULL"),
]
# The same defect with other types and other words after the type.
MORE = [
    ("h VARCHAR(10) ARRAY, n INT", "h VARCHAR(10)[], n INT"),
    ("h VARCHAR(10) ARRAY NOT NULL", "h VARCHAR(10)[] NOT NULL"),
    ("h character varying(10) ARRAY NOT NULL, n INT", "h character varying(10)[] NOT NULL, n INT"),
    ("h timestamp with time zone ARRAY, n INT", "h timestamp with time zone[], n INT"),
    ("h NUMERIC(10, 2) ARRAY NOT NULL, n INT", "h NUMERIC(10, 2)[] NOT NULL, n INT"),
    ("h INTEGER ARRAY[4] NOT NULL, n INT", "h INTEGER[4] NOT NULL, n INT"),
    ("h integer\n  array\n  not null, n INT", "h integer[]\n  not null, n INT"),
    ("h INTEGER ARRAY /* list */ NOT NULL, n INT", "h INTEGER[] NOT NULL, n INT"),
    ("h INTEGER ARRAY PRIMARY KEY, n INT", "h INTEGER[] PRIMARY KEY, n INT"),
    ("h INTEGER ARRAY UNIQUE, n INT NOT NULL", "h INTEGER[] UNIQUE, n INT NOT NULL"),
    ("h INTEGER ARRAY CHECK (h IS NOT NULL), n INT", "h INTEGER[] CHECK (h IS NOT NULL), n INT"),
    ("h INTEGER ARRAY, g TEXT ARRAY NOT NULL, n INT", "h INTEGER[], g TEXT[] NOT NULL, n INT"),
    ('"array" INTEGER ARRAY, n INT', '"array" INTEGER[], n INT'),
    # a column whose name sqlglot reads as a word of the language
    ("name TEXT ARRAY NOT NULL, n INT", "name TEXT[] NOT NULL, n INT"),
    ("type TEXT ARRAY, n INT", "type TEXT[], n INT"),
    ("n INT, name VARCHAR ARRAY NOT NULL", "n INT, name VARCHAR[] NOT NULL"),
    ("n INT, date DATE ARRAY NOT NULL", "n INT, date DATE[] NOT NULL"),
    # the word that ends the type of a cast in a default
    (
        "h INT ARRAY DEFAULT '{1}'::INT ARRAY NOT NULL, n INT",
        "h INT[] DEFAULT '{1}'::INT[] NOT NULL, n INT",
    ),
    (
        "h INT[] DEFAULT ARRAY[1]::INT ARRAY NOT NULL, n INT",
        "h INT[] DEFAULT ARRAY[1]::INT[] NOT NULL, n INT",
    ),
    # table-level items beside the column
    (
        "CONSTRAINT c CHECK (n > 0), n INT, UNIQUE (n), h INT ARRAY NOT NULL, PRIMARY KEY (n)",
        "CONSTRAINT c CHECK (n > 0), n INT, UNIQUE (n), h INT[] NOT NULL, PRIMARY KEY (n)",
    ),
]
# Names sqlglot gives a token of the language, and three it does not.
NAMES = [
    "date",
    "time",
    "timestamp",
    "text",
    "int",
    "interval",
    "name",
    "type",
    "comment",
    "index",
    "values",
    "json",
    "uuid",
    "row",
    "format",
    "set",
    "first",
    "range",
    "boolean",
    "char",
    "numeric",
    "temp",
    "value",
    "key",
    "year",
]


def _read(columns: str, dialect: str) -> tuple[Any, ...]:
    in_part: list[str] = []
    not_known: list[str] = []
    objects, fallback = read_ddl(
        f"CREATE TABLE t ({columns});", dialect, True, in_part=in_part, not_known=not_known
    )
    return objects, fallback, in_part, not_known


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
@pytest.mark.parametrize(("word", "brackets"), FORMS + MORE)
def test_the_word_reads_as_the_brackets_do(dialect: str, word: str, brackets: str) -> None:
    objects, fallback, in_part, not_known = _read(word, dialect)
    assert (objects, fallback, in_part, not_known) == _read(brackets, dialect)
    assert (in_part, not_known) == ([], [])
    # DuckDB has no length for a text, so sqlglot gives ``VARCHAR(10)`` back as ``TEXT`` and the
    # column is listed, in either spelling
    assert fallback == ([] if dialect == "postgres" else fallback)
    listed = [f for f in objects[0]["fields"] if f.get("repeated")]
    assert listed and all(f["type_class"] != "array" for f in listed)


def _outcome(columns: str, dialect: str) -> tuple[Any, ...]:
    try:
        return _read(columns, dialect)
    except AdapterError:
        return ("stops",)


def _names(dialect: str) -> list[str]:
    """The names tried: every word of the dialect's tokenizer too."""
    words = Dialect.get_or_raise(dialect).tokenizer_class.KEYWORDS
    return sorted({*NAMES, *(w.lower() for w in words if re.fullmatch("[A-Za-z_]+", w))})


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_a_column_named_by_a_word_of_the_language_reads_as_with_brackets(dialect: str) -> None:
    """Whatever the name of the column: the word gives what the brackets give, also when the
    name itself stops the read."""
    differ = []
    for name in _names(dialect):
        for word, brackets in (
            (f"{name} TEXT ARRAY NOT NULL, n INT", f"{name} TEXT[] NOT NULL, n INT"),
            (f"n INT, {name} VARCHAR ARRAY NOT NULL", f"n INT, {name} VARCHAR[] NOT NULL"),
            (
                f"n INT, {name} INT ARRAY DEFAULT '{{}}', m INT",
                f"n INT, {name} INT[] DEFAULT '{{}}', m INT",
            ),
        ):
            if _outcome(word, dialect) != _outcome(brackets, dialect):
                differ.append(word)
    assert differ == []


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
@pytest.mark.parametrize("name", NAMES)
def test_such_a_column_keeps_not_null(dialect: str, name: str) -> None:
    for columns in (f"{name} TEXT ARRAY NOT NULL, n INT", f"n INT, {name} TEXT ARRAY NOT NULL"):
        (obj,), fallback, in_part, _ = _read(columns, dialect)
        field = next(f for f in obj["fields"] if f["name"] == name)
        assert (field["type"], field["nullable"], field.get("repeated")) == ("TEXT", False, True)
        assert (fallback, in_part) == ([], [])


@pytest.mark.parametrize("dialect", ["redshift", "materialize", "risingwave"])
def test_a_dialect_derived_from_the_two_reads_as_before(dialect: str) -> None:
    """No engine of these was asked whether it takes the form, so the word is left as it is."""
    with pytest.raises(AdapterError, match="sqlglot cannot read this statement"):
        _read("h INT ARRAY NOT NULL, n INT", dialect)


@pytest.mark.parametrize("dialect", ["postgres", "duckdb"])
def test_the_six_forms_keep_type_text_and_not_null(dialect: str) -> None:
    got = []
    for word, _ in FORMS:
        (obj,), *_ = _read(word, dialect)
        h = next(f for f in obj["fields"] if f["name"] == "h")
        got.append((h["type"], h["type_class"], h["nullable"], h.get("repeated")))
    assert got == [
        ("INTEGER", "integer", True, True),
        ("INTEGER", "integer", True, True),
        ("INTEGER", "integer", True, True),
        ("TEXT", "text", True, True),
        ("INTEGER", "integer", False, True),
        ("INTEGER", "integer", False, True),
    ]


def test_a_type_the_file_creates_keeps_its_class() -> None:
    text = (
        "CREATE TYPE mood AS ENUM ('ok', 'sad');\n"
        "CREATE TABLE t (h mood ARRAY NOT NULL, g public.mood ARRAY, n INT);"
    )
    not_known: list[str] = []
    (obj,), fallback = read_ddl(text, "postgres", True, not_known=not_known)
    got = [(f["name"], f["type"], f["type_class"], f["nullable"]) for f in obj["fields"]]
    assert got == [
        ("h", "mood", "text", False),
        ("g", "public.mood", "text", True),
        ("n", "INT", "integer", True),
    ]
    assert [f.get("repeated", False) for f in obj["fields"]] == [True, True, False]
    assert (fallback, not_known) == ([], [])


def test_every_place_after_the_word_stays() -> None:
    """The word is read in place, so the line of what follows it is the file's."""
    text = "CREATE TABLE a (\n  h INTEGER ARRAY NOT NULL,\n  n INT\n);\n\nCREATE TABLE b (x INT);\n"
    lines: dict[str, int] = {}
    read_ddl(text, "postgres", True, lines=lines)
    assert lines == {"a": 1, "b": 6}
    with pytest.raises(AdapterError, match=r"^8:8: sqlglot cannot read this statement"):
        read_ddl(text + "GRANT SELECT ON a TO PUBLIC;\nCREATE TABLE;\n", "postgres", True)


@pytest.mark.parametrize(
    "columns",
    [
        "h INTEGER[] DEFAULT ARRAY[1, 2], n INT",
        "h INTEGER[] DEFAULT ARRAY[]::INTEGER[], n INT",
        "h JSONB CHECK (h IS JSON ARRAY), n INT",
        "h INTEGER[] DEFAULT ARRAY(SELECT 1), n INT",
    ],
)
def test_the_word_in_a_value_is_left_alone(columns: str) -> None:
    """``ARRAY[...]``, ``ARRAY(...)`` and the word after ``IS JSON`` are no end of a type."""
    (obj,), fallback, in_part, _ = _read(columns, "postgres")
    assert [(f["name"], f["nullable"]) for f in obj["fields"]] == [("h", True), ("n", True)]
    assert (obj["fields"][0].get("repeated", False), fallback) == (columns[2:9] == "INTEGER", [])
    assert in_part == []


# The word that ends the type of a cast inside parentheses, with something after it: the column
# list with the word, and the same list with brackets.
CASTS = {
    "postgres": [
        (
            "x INT[] CHECK (x <> '{1}'::INT ARRAY AND n > 0), n INT",
            "x INT[] CHECK (x <> '{1}'::INT[] AND n > 0), n INT",
        ),
        (
            "x INT[], n INT, CHECK (x <> '{1}'::INT ARRAY AND n > 0)",
            "x INT[], n INT, CHECK (x <> '{1}'::INT[] AND n > 0)",
        ),
        (
            "x INT[] DEFAULT ('{1}'::INT ARRAY || 2), n INT",
            "x INT[] DEFAULT ('{1}'::INT[] || 2), n INT",
        ),
        (
            "x INT[], n INT, CHECK (n > 0 AND x <> '{1}'::INT ARRAY)",
            "x INT[], n INT, CHECK (n > 0 AND x <> '{1}'::INT[])",
        ),
        (
            "x NUMERIC(4, 2)[] CHECK (x <> CAST('{1}' AS NUMERIC(4, 2) ARRAY) AND n > 0), n INT",
            "x NUMERIC(4, 2)[] CHECK (x <> CAST('{1}' AS NUMERIC(4, 2)[]) AND n > 0), n INT",
        ),
        (
            "x VARCHAR(5)[] CHECK (x <> '{}'::character varying(5) ARRAY AND n > 0), n INT",
            "x VARCHAR(5)[] CHECK (x <> '{}'::character varying(5)[] AND n > 0), n INT",
        ),
        (
            "x JSON[] CHECK ((x::TEXT <> '{}'::JSON ARRAY::TEXT) AND n > 0), n INT NOT NULL",
            "x JSON[] CHECK ((x::TEXT <> '{}'::JSON[]::TEXT) AND n > 0), n INT NOT NULL",
        ),
        (
            "x INT ARRAY DEFAULT ('{1}'::pg_catalog.int4 ARRAY || 2) NOT NULL, n INT",
            "x INT[] DEFAULT ('{1}'::pg_catalog.int4[] || 2) NOT NULL, n INT",
        ),
    ],
    "duckdb": [
        (
            "x INT[] CHECK (x <> [1]::INT ARRAY AND n > 0), n INT",
            "x INT[] CHECK (x <> [1]::INT[] AND n > 0), n INT",
        ),
        (
            "x INT[], n INT, CHECK (x <> [1]::INT ARRAY AND n > 0)",
            "x INT[], n INT, CHECK (x <> [1]::INT[] AND n > 0)",
        ),
        (
            "x INT[] DEFAULT (list_concat([1]::INT ARRAY, [2])) NOT NULL, n INT",
            "x INT[] DEFAULT (list_concat([1]::INT[], [2])) NOT NULL, n INT",
        ),
        (
            "x INT[] CHECK (x <> CAST([1] AS INT ARRAY) AND n > 0), n INT",
            "x INT[] CHECK (x <> CAST([1] AS INT[]) AND n > 0), n INT",
        ),
    ],
}
_CASTS = [(dialect, *pair) for dialect, pairs in CASTS.items() for pair in pairs]


@pytest.mark.parametrize(("dialect", "word", "brackets"), _CASTS)
def test_the_word_of_a_cast_in_parentheses_reads_as_the_brackets_do(
    dialect: str, word: str, brackets: str
) -> None:
    objects, fallback, in_part, not_known = _read(word, dialect)
    assert (objects, fallback, in_part, not_known) == _read(brackets, dialect)
    assert (fallback, in_part, not_known) == ([], [], [])


@pytest.mark.parametrize(
    "columns",
    [
        "j TEXT CHECK (j IS JSON ARRAY AND n > 0), n INT",
        "j JSON CHECK (j::TEXT IS JSON ARRAY AND n > 0), n INT",
        "j TEXT CHECK (j IS NOT JSON ARRAY OR n > 0), n INT",
        "j TEXT CHECK (CASE WHEN j IS JSON ARRAY THEN n > 0 END), n INT",
        "x INT[] DEFAULT (ARRAY[1] || 2), n INT",
    ],
)
def test_the_word_in_parentheses_that_ends_no_cast_is_left_alone(columns: str) -> None:
    """After ``IS JSON`` the word is no type, even after a cast: the text sqlglot reads is the
    file's, and nothing is listed."""
    text = f"CREATE TABLE t ({columns});"
    assert git._statements(text, "postgres").text == text
    (obj,), fallback, in_part, not_known = _read(columns, "postgres")
    assert [f["name"] for f in obj["fields"]] == [columns[0], "n"]
    assert (fallback, in_part, not_known) == ([], [], [])


def test_the_word_of_a_cast_is_read_in_place() -> None:
    text = "CREATE TABLE t (x INT[] CHECK (x <> '{1}'::INT ARRAY AND n > 0), n INT);"
    read = git._statements(text, "postgres").text
    assert read == text.replace("ARRAY", "[]   ")


@pytest.mark.parametrize(("word", "_brackets"), CASTS["duckdb"])
def test_duckdb_creates_each_table_with_a_cast_as_the_reader_gives_it(
    word: str, _brackets: str
) -> None:
    with duckdb.connect() as conn:
        conn.execute(f"CREATE TABLE t ({word})")
        rows = conn.execute("DESCRIBE t").fetchall()
    (obj,), *_ = _read(word, "duckdb")
    assert _nullable(obj) == [(r[0], r[2] == "YES", r[1].endswith("]")) for r in rows]


@pytest.mark.parametrize(
    ("dialect", "columns", "fields"),
    [
        # a type named ARRAY: the word is the type, not its end
        (
            "snowflake",
            "a ARRAY NOT NULL, n INT",
            [("a", "ARRAY", "array", False), ("n", "INT", "integer", True)],
        ),
        (
            "bigquery",
            "a ARRAY<STRING> NOT NULL, n INT64",
            [("a", "STRING", "text", False), ("n", "INT64", "integer", True)],
        ),
    ],
)
def test_other_dialects_read_as_before(
    dialect: str, columns: str, fields: list[tuple[Any, ...]]
) -> None:
    (obj,), fallback, in_part, _ = _read(columns, dialect)
    got = [(f["name"], f["type"], f["type_class"], f["nullable"]) for f in obj["fields"]]
    assert (got, fallback, in_part) == (fields, [], [])


def _snapshot(tmp_path: Path, name: str, text: str) -> list[dict[str, Any]]:
    repo = tmp_path / name
    repo.mkdir()
    (repo / "schema.sql").write_text(text, encoding="utf-8")
    for args in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "schema"]):
        subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.email=t@example.invalid",
                "-c",
                "user.name=t",
                *args,
            ],
            check=True,
            capture_output=True,
        )
    src = source(id="s", source_kind="git", adapter="git", engine="postgres", location=str(repo))
    snap = GitAdapter().snapshot(src, tmp_path)
    # no notice: nothing read in part, no type text that is not the file's
    assert set(snap.extensions or {}) == {"files", "revision"}
    # the pin holds the commit, which is not the same for two files
    return [o.model_dump(exclude_none=True, exclude={"pin"}) for o in snap.objects]


def test_a_snapshot_of_a_file_with_the_word_is_the_one_with_brackets(tmp_path: Path) -> None:
    text = (
        "CREATE TABLE public.orders (\n"
        "    order_id integer NOT NULL,\n"
        "    tags character varying(20) ARRAY NOT NULL,\n"
        "    sizes integer ARRAY DEFAULT '{}'::integer[],\n"
        "    note text\n"
        ");\n"
        "ALTER TABLE ONLY public.orders ADD CONSTRAINT orders_pkey PRIMARY KEY (order_id);\n"
        "CREATE TABLE public.last (n integer, words text ARRAY NOT NULL);\n"
    )
    brackets = text.replace(" ARRAY", "[]")
    objects = _snapshot(tmp_path, "word", text)
    assert objects == _snapshot(tmp_path, "brackets", brackets)
    got = {
        (o["name"], f["name"]): (f["type"], f["nullable"], f.get("repeated", False))
        for o in objects
        for f in o["fields"]
    }
    assert got == {
        ("orders", "order_id"): ("integer", False, False),
        ("orders", "tags"): ("character varying(20)", False, True),
        ("orders", "sizes"): ("integer", True, True),
        ("orders", "note"): ("text", True, False),
        ("last", "n"): ("integer", True, False),
        ("last", "words"): ("text", False, True),
    }


def _nullable(obj: dict[str, Any]) -> list[tuple[str, bool, bool]]:
    return [(f["name"], f["nullable"], f.get("repeated", False)) for f in obj["fields"]]


# DuckDB keeps no key on a list
_NO_KEY = [pair for pair in FORMS + MORE if "KEY" not in pair[0] and "UNIQUE" not in pair[0]]


@pytest.mark.parametrize(("word", "_brackets"), _NO_KEY)
def test_duckdb_creates_each_table_with_the_columns_the_reader_gives(
    word: str, _brackets: str
) -> None:
    with duckdb.connect() as conn:
        conn.execute(f"CREATE TABLE t ({word})")
        rows = conn.execute("DESCRIBE t").fetchall()
    (obj,), *_ = _read(word, "duckdb")
    assert _nullable(obj) == [(r[0], r[2] == "YES", r[1].endswith("]")) for r in rows]


@needs_pg
def test_postgresql_creates_each_table_with_the_columns_the_reader_gives() -> None:
    import psycopg

    assert PG_DSN is not None
    name = f"fact_array_{uuid.uuid4().hex}"
    query = (
        "SELECT column_name, is_nullable = 'YES', data_type = 'ARRAY' "
        "FROM information_schema.columns WHERE table_name = 't' ORDER BY ordinal_position"
    )
    got, want = [], []
    with psycopg.connect(PG_DSN, autocommit=True) as server:
        server.execute(f"CREATE DATABASE {name}")  # type: ignore[call-overload]
        try:
            with psycopg.connect(PG_DSN, dbname=name, autocommit=True) as conn:
                for word, _ in FORMS + MORE + CASTS["postgres"]:
                    conn.execute(f"CREATE TABLE t ({word})")  # type: ignore[call-overload]
                    want.append(list(conn.execute(query).fetchall()))
                    conn.execute("DROP TABLE t")
                    (obj,), *_ = _read(word, "postgres")
                    got.append(_nullable(obj))
        finally:
            server.execute(f"DROP DATABASE {name}")  # type: ignore[call-overload]
    assert got == want
