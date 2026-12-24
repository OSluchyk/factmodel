"""A type the files create gives its columns the class of that type (issue 24).

An alias or a domain has the class of its base type; an enum is ``text``, the class the live
engine's ``ENUM`` has in the ``sql`` adapter; a composite, an object type, a collection or a range
is ``other``; a type the files create wins over a name sqlglot knows; in
PostgreSQL a built-in type of that name wins, as the server decides. ``type`` stays the text
the file writes (D-013). DuckDB judges in process, PostgreSQL when ``FACT_PG_DSN`` is set."""

import subprocess
import uuid
from pathlib import Path
from typing import Any

import duckdb
import pytest

from factmodel.adapters.git import (
    NOT_KNOWN,
    POSTGRES_TYPE_WORDS,
    POSTGRES_TYPES,
    GitAdapter,
    read_ddl,
)
from factmodel.adapters.types import _CLASSES, OTHER, type_class
from tests.adapters.helpers import PG_DSN, needs_pg, source


def _read(text: str, dialect: str) -> tuple[dict[str, Any], list[str]]:
    not_known: list[str] = []
    objects, _ = read_ddl(text, dialect, True, not_known=not_known)
    return {o["name"]: o for o in objects}, not_known


def _classes(obj: dict[str, Any]) -> list[tuple[str, str]]:
    return [(f["type"], f["type_class"]) for f in obj["fields"]]


# (dialect, text, the (type, class) of each column of t)
CASES: dict[str, tuple[str, str, list[tuple[str, str]]]] = {
    "a DuckDB enum named after an integer type": (
        "duckdb",
        "CREATE TYPE uint AS ENUM ('a', 'b');\nCREATE TABLE t (a uint);",
        [("uint", "text")],
    ),
    "DuckDB enums named after other types sqlglot knows": (
        "duckdb",
        "CREATE TYPE number AS ENUM ('a');\nCREATE TYPE money AS ENUM ('a');\n"
        "CREATE TYPE name AS ENUM ('a');\nCREATE TABLE t (a number, b money, c name);",
        [("number", "text"), ("money", "text"), ("name", "text")],
    ),
    "DuckDB aliases": (
        "duckdb",
        "CREATE TYPE m AS DECIMAL(10,2);\nCREATE TYPE m2 AS m;\nCREATE TYPE st AS STRUCT(a int);\n"
        "CREATE TYPE l AS INT[];\nCREATE TYPE uint AS VARCHAR;\n"
        "CREATE TABLE t (a m, b m2, c st, d l, e uint);",
        [("m", "decimal"), ("m2", "decimal"), ("st", "struct"), ("l", "array"), ("uint", "text")],
    ),
    "a type created after the table that uses it": (
        "duckdb",
        "CREATE TABLE t (a uint, b m);\nCREATE TYPE uint AS ENUM ('a');\nCREATE TYPE m AS DATE;",
        [("uint", "text"), ("m", "date")],
    ),
    "a PostgreSQL domain over each class": (
        "postgres",
        "CREATE DOMAIN d1 AS numeric(10,2) NOT NULL;\nCREATE DOMAIN d2 integer CHECK (VALUE > 0);\n"
        "CREATE DOMAIN d3 AS double precision;\nCREATE DOMAIN d4 AS boolean DEFAULT false;\n"
        'CREATE DOMAIN d5 AS varchar(10) COLLATE "C";\nCREATE DOMAIN d6 AS date;\n'
        "CREATE DOMAIN d7 AS time;\nCREATE DOMAIN d8 AS timestamptz;\n"
        "CREATE DOMAIN d9 AS interval;\nCREATE DOMAIN d10 AS bytea;\nCREATE DOMAIN d11 AS jsonb;\n"
        "CREATE DOMAIN d12 AS int[];\nCREATE DOMAIN d13 AS d1;\n"
        "CREATE TABLE t (a d1, b d2, c d3, d d4, e d5, f d6, g d7, h d8, i d9, j d10, k d11, "
        "l d12, m d13);",
        [
            ("d1", "decimal"),
            ("d2", "integer"),
            ("d3", "float"),
            ("d4", "boolean"),
            ("d5", "text"),
            ("d6", "date"),
            ("d7", "time"),
            ("d8", "timestamp"),
            ("d9", "interval"),
            ("d10", "binary"),
            ("d11", "json"),
            ("d12", "array"),
            ("d13", "decimal"),
        ],
    ),
    "PostgreSQL types that are no alias": (
        "postgres",
        "CREATE TYPE uint AS ENUM ('a');\nCREATE TYPE number AS (x int);\n"
        "CREATE TYPE r AS RANGE (subtype = float8);\n"
        "CREATE TABLE t (a uint, b number, c r, d public.uint);",
        [("uint", "text"), ("number", "other"), ("r", "other"), ("public.uint", "text")],
    ),
    "PostgreSQL: a built-in type of that name wins unless the schema is written": (
        "postgres",
        "CREATE TYPE money AS ENUM ('a');\nCREATE TYPE name AS ENUM ('a');\n"
        "CREATE DOMAIN integer AS text;\n"
        "CREATE TABLE t (a money, b public.money, c name, d public.name, e integer);",
        [
            ("money", "decimal"),
            ("public.money", "text"),
            ("name", "text"),
            ("public.name", "text"),
            ("integer", "integer"),
        ],
    ),
    "a type in another schema": (
        "postgres",
        "CREATE TYPE s.uint AS ENUM ('a');\nCREATE DOMAIN s.d AS bigint;\n"
        "CREATE TABLE t (a uint, b s.d);",
        [("uint", "text"), ("s.d", "integer")],
    ),
    "T-SQL alias types": (
        "tsql",
        "CREATE TYPE [dbo].[Name] FROM [nvarchar](50) NULL\nGO\n"
        "CREATE TYPE [dbo].[Flag] FROM [bit] NOT NULL\nGO\n"
        "CREATE TYPE dbo.Total FROM money\nGO\n"
        "CREATE TYPE dbo.Rows AS TABLE (a int)\nGO\n"
        "CREATE TABLE t ([c] [Name], [a] [dbo].[Name], [f] [Flag], [m] Total)\nGO\n",
        [("Name", "text"), ("dbo.Name", "text"), ("Flag", "boolean"), ("Total", "decimal")],
    ),
    "a T-SQL batch with no separator after the type": (
        "tsql",
        "CREATE TYPE dbo.Code FROM char(3) NOT NULL\nCREATE TABLE t (a Code)\nGO\n",
        [("Code", "text")],
    ),
    "Oracle object types and collections": (
        "oracle",
        "CREATE OR REPLACE TYPE money AS OBJECT (n NUMBER);\n/\n"
        "CREATE TYPE nums AS VARRAY(3) OF NUMBER;\n/\n"
        "CREATE TYPE BODY money AS MEMBER FUNCTION f RETURN NUMBER IS\n"
        "BEGIN RETURN 1; END; END;\n/\n"
        "CREATE TABLE t (a money, b nums);",
        [("money", "other"), ("nums", "other")],
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_a_column_of_a_type_the_files_create_has_the_class_of_that_type(case: str) -> None:
    dialect, text, read = CASES[case]
    objects, not_known = _read(text, dialect)
    assert _classes(objects["t"]) == read
    assert not_known == []


def test_a_type_the_files_create_wins_over_a_name_sqlglot_knows() -> None:
    # without the CREATE TYPE, sqlglot's reading decides, and nothing is listed
    for dialect, text, alone, made in (
        ("duckdb", "CREATE TABLE t (a uint);", "integer", "CREATE TYPE uint AS ENUM ('a');"),
        ("postgres", "CREATE TABLE t (a number);", "decimal", "CREATE TYPE number AS ENUM ('a');"),
        ("oracle", "CREATE TABLE t (a money);", "decimal", "CREATE TYPE money AS OBJECT (n INT);"),
        ("tsql", "CREATE TABLE t (a [Name]);", "text", "CREATE TYPE [Name] FROM int;"),
    ):
        objects, not_known = _read(text, dialect)
        assert (objects["t"]["fields"][0]["type_class"], not_known) == (alone, []), dialect
        objects, _ = _read(f"{made}\n{text}", dialect)
        field = objects["t"]["fields"][0]
        want = {"tsql": "integer", "oracle": "other"}.get(dialect, "text")
        assert field["type_class"] == want, dialect
        assert field["type"] == text.split("(a ")[1].split(")")[0].strip("[]"), dialect


def test_an_array_of_a_created_type_has_the_class_of_its_element() -> None:
    objects, _ = _read(
        "CREATE TYPE uint AS ENUM ('a');\nCREATE DOMAIN d AS numeric;\n"
        "CREATE TABLE t (a uint[], b d[]);",
        "postgres",
    )
    got = [(f["type"], f["type_class"], f.get("repeated")) for f in objects["t"]["fields"]]
    assert got == [("uint", "text", True), ("d", "decimal", True)]


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
def test_a_type_named_after_a_word_of_syntax_has_its_class(dialect: str) -> None:
    """sqlglot reads ``a autoincrement`` as a column with no type."""
    objects, not_known = _read(
        "CREATE TYPE autoincrement AS ENUM ('a');\nCREATE TABLE t (a autoincrement);", dialect
    )
    assert (_classes(objects["t"]), not_known) == ([("autoincrement", "text")], [])


def test_a_type_no_file_creates_and_sqlglot_does_not_know_is_listed() -> None:
    objects, not_known = _read(
        "CREATE TABLE t (a ltree, b public.mytype, c int, d mood[], e uuid, f inet);\n"
        "CREATE VIEW v AS SELECT a FROM t;",
        "postgres",
    )
    assert _classes(objects["t"])[:2] == [("ltree", "other"), ("public.mytype", "other")]
    assert not_known == ["t.a", "t.b", "t.d"]
    objects, not_known = _read(
        "CREATE TABLE t ([a] [dbo].[Phone], [b] [sysname], [c] [Name])\nGO\n", "tsql"
    )
    # [Name] is a name sqlglot knows: it keeps the class sqlglot gives and is not listed
    assert (_classes(objects["t"])[2], not_known) == (("Name", "text"), ["t.a", "t.b"])


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def test_a_snapshot_takes_the_types_of_every_file_and_lists_the_unknown(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.sql").write_text(
        "CREATE TABLE t (a uint, b d, c ltree);\nCREATE TABLE u (a uint);\n", encoding="utf-8"
    )
    (repo / "b.sql").write_text(
        "CREATE TYPE uint AS ENUM ('a');\nCREATE DOMAIN d AS numeric(10,2);\n", encoding="utf-8"
    )
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "schema")
    src = source(id="s", source_kind="git", adapter="git", engine="postgres", location=str(repo))
    snap = GitAdapter().snapshot(src, tmp_path)
    fields = {(o.name, f.name): (f.type, f.type_class) for o in snap.objects for f in o.fields}
    assert fields == {
        ("t", "a"): ("uint", "text"),
        ("t", "b"): ("d", "decimal"),
        ("t", "c"): ("ltree", "other"),
        ("u", "a"): ("uint", "text"),
    }
    assert (snap.extensions or {})[NOT_KNOWN] == ["t.c"]
    (repo / "b.sql").unlink()
    _git(repo, "commit", "-q", "-am", "no types")
    snap = GitAdapter().snapshot(src, tmp_path)
    # the types are not created any more: sqlglot's reading decides, and d is listed
    fields = {(o.name, f.name): (f.type, f.type_class) for o in snap.objects for f in o.fields}
    assert fields[("t", "a")] == ("uint", "integer")
    assert (snap.extensions or {})[NOT_KNOWN] == ["t.b", "t.c"]


# --- judged by the engines --------------------------------------------------------------

DUCKDB_DDL = """
CREATE TYPE uint AS ENUM ('a', 'b');
CREATE TYPE number AS ENUM ('a');
CREATE TYPE money AS ENUM ('a');
CREATE TYPE name AS ENUM ('a');
CREATE TYPE m AS DECIMAL(10,2);
CREATE TYPE m2 AS m;
CREATE TYPE st AS STRUCT(a int);
CREATE TYPE l AS INT[];
CREATE TYPE u AS UNION(a int, b varchar);
CREATE TYPE v AS VARCHAR;
CREATE TABLE t (a uint, b number, c money, d name, e m, f m2, g st, h l, i u, j v, k uint[],
  n m[], o integer);
"""


def _engine_class(text: str) -> str:
    """The class of the engine's own type text: an enum is ``text``, as the sql adapter has it."""
    return type_class(text)


def test_duckdb_gives_the_columns_the_classes_the_reader_gives() -> None:
    con = duckdb.connect()
    con.execute(DUCKDB_DDL)
    engine = con.execute(
        "SELECT data_type FROM information_schema.columns WHERE table_name = 't' "
        "ORDER BY ordinal_position"
    ).fetchall()
    objects, not_known = _read(DUCKDB_DDL, "duckdb")
    got, want = [], []
    for field, (text,) in zip(objects["t"]["fields"], engine, strict=True):
        if field.get("repeated"):
            text = text.removesuffix("[]")
        got.append((field["name"], field["type_class"]))
        want.append((field["name"], _engine_class(text)))
    assert got == want
    assert not_known == []


PG_DDL = """
CREATE TYPE uint AS ENUM ('a');
CREATE TYPE number AS ENUM ('a');
CREATE TYPE money AS ENUM ('a');
CREATE TYPE name AS ENUM ('a');
CREATE TYPE comp AS (x int);
CREATE TYPE r AS RANGE (subtype = float8);
CREATE DOMAIN d1 AS numeric(10,2) NOT NULL;
CREATE DOMAIN d2 integer CHECK (VALUE > 0);
CREATE DOMAIN d3 AS double precision;
CREATE DOMAIN d4 AS boolean DEFAULT false;
CREATE DOMAIN d5 AS varchar(10);
CREATE DOMAIN d6 AS timestamptz;
CREATE DOMAIN d7 AS bytea;
CREATE DOMAIN d8 AS jsonb;
CREATE DOMAIN d9 AS d1;
CREATE DOMAIN d10 AS money;
CREATE DOMAIN d11 AS public.money;
CREATE TABLE t (a uint, b number, c money, d public.money, e name, f public.name, g comp, h r,
  i d1, j d2, k d3, l d4, m d5, n d6, o d7, p d8, q d9, s d10, u d11, v uint[], w d1[]);
"""

# the class a PostgreSQL column has, from the catalog: a domain by its base type, at any depth;
# an enum is `text`, a composite and a range are `other`; an array by its element, as the reader
# holds it
PG_CLASSES = """
WITH RECURSIVE col AS (
  SELECT a.attnum, a.attname, CASE WHEN ty.typcategory = 'A' THEN ty.typelem ELSE ty.oid END AS t
  FROM pg_attribute a JOIN pg_type ty ON ty.oid = a.atttypid
  WHERE a.attrelid = 'public.t'::regclass AND a.attnum > 0
), base AS (
  SELECT attnum, t, 0 AS depth FROM col
  UNION ALL
  SELECT b.attnum, ty.typbasetype, b.depth + 1 FROM base b JOIN pg_type ty ON ty.oid = b.t
  WHERE ty.typtype = 'd'
)
SELECT c.attname, ty.typtype, format_type(ty.oid, NULL)
FROM col c
JOIN LATERAL (SELECT t FROM base WHERE base.attnum = c.attnum ORDER BY depth DESC LIMIT 1) b
  ON true
JOIN pg_type ty ON ty.oid = b.t
ORDER BY c.attnum
"""


def _postgres(statements: str, *queries: str) -> list[list[tuple[Any, ...]]]:
    """The rows of each query in a database of its own, dropped afterwards; a query the server
    refuses gives no row."""
    import psycopg

    assert PG_DSN is not None
    name = f"fact_types_{uuid.uuid4().hex}"
    out: list[list[tuple[Any, ...]]] = []
    with psycopg.connect(PG_DSN, autocommit=True) as server:
        server.execute(f"CREATE DATABASE {name}")  # type: ignore[call-overload]
        try:
            with psycopg.connect(PG_DSN, dbname=name, autocommit=True) as conn:
                if statements:
                    conn.execute(statements)  # type: ignore[call-overload]
                for query in queries:
                    try:
                        out.append(list(conn.execute(query).fetchall()))  # type: ignore[call-overload]
                    except psycopg.Error:
                        out.append([])
        finally:
            server.execute(f"DROP DATABASE {name}")  # type: ignore[call-overload]
    return out


@needs_pg
def test_postgresql_gives_the_columns_the_classes_the_reader_gives() -> None:
    (rows,) = _postgres(PG_DDL, PG_CLASSES)
    objects, not_known = _read(PG_DDL, "postgres")
    got = [(f["name"], f["type_class"]) for f in objects["t"]["fields"]]
    # an enum (`e`) is text; a composite (`c`) and a range (`r`) are other
    by_kind = {"e": "text", "c": "other", "r": "other"}
    want = [(n, by_kind.get(kind) or type_class(text)) for n, kind, text in rows]
    assert got == want
    assert not_known == []


@needs_pg
def test_the_built_in_types_of_postgresql_are_the_server_s() -> None:
    # the words of the grammar that name a type of pg_catalog, among every word of a class
    names = {n.lower() for names in _CLASSES.values() for n in names} | {n.lower() for n in OTHER}
    words = [*sorted(names - POSTGRES_TYPES), "dec", "float"]
    catalog, *found = _postgres(
        "",
        "SELECT typname FROM pg_type WHERE typnamespace = 'pg_catalog'::regnamespace "
        "AND typtype IN ('b', 'r', 'm') AND typcategory <> 'A'",
        *(
            f"SELECT '{w}' FROM pg_type t WHERE t.oid = to_regtype('{w}') "
            "AND t.typnamespace = 'pg_catalog'::regnamespace AND t.typtype IN ('b', 'r', 'm')"
            for w in words
        ),
    )
    assert {name for (name,) in catalog} == POSTGRES_TYPES
    assert {w for rows in found for (w,) in rows} == POSTGRES_TYPE_WORDS
