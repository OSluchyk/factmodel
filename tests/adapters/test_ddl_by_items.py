"""A table sqlglot does not read whole is read as far as it reads, the rows of a PostgreSQL
``COPY`` block are passed over, and an object's kind is read: forms SSMS and pg_dump write."""

import random
import subprocess
from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import IN_PART, NOT_READ, GitAdapter, read_ddl
from tests.adapters.helpers import source


def _read(ddl: str, dialect: str = "tsql") -> tuple[dict[str, Any], list[int], list[str]]:
    lines: list[int] = []
    in_part: list[str] = []
    at: dict[str, int] = {}
    objects, _ = read_ddl(ddl, dialect, True, lines, None, at, in_part)
    return {o["name"]: o | {"line": at[o["name"]]} for o in objects}, lines, in_part


def _fields(obj: dict[str, Any]) -> list[tuple[str, str, bool]]:
    return [(f["name"], f["type"], f["nullable"]) for f in obj["fields"]]


def _ssms(columns: str, tail: str = ") ON [PRIMARY]") -> str:
    return (
        "SET ANSI_NULLS ON\nGO\nSET QUOTED_IDENTIFIER ON\nGO\n"
        f"CREATE TABLE [dbo].[T](\n\t[Id] [int] NOT NULL,\n{columns}\n"
        " CONSTRAINT [PK_T] PRIMARY KEY CLUSTERED \n(\n\t[Id] ASC\n)WITH (PAD_INDEX = OFF) "
        f"ON [PRIMARY]\n{tail}\nGO\n"
    )


def test_a_table_with_textimage_on_is_read_whole_with_its_foreign_keys() -> None:
    ddl = _ssms("\t[Note] [nvarchar](max) NULL,", ") ON [PRIMARY] TEXTIMAGE_ON [PRIMARY]") + (
        "CREATE TABLE [dbo].[U](\n\t[Id] [int] NOT NULL,\n\t[T] [int] NULL\n) ON [PRIMARY]\nGO\n"
        "ALTER TABLE [dbo].[U]  WITH CHECK ADD  CONSTRAINT [FK_U_T] FOREIGN KEY([T])\n"
        "REFERENCES [dbo].[T] ([Id])\nGO\n"
        "ALTER TABLE [dbo].[T]  WITH CHECK ADD  CONSTRAINT [FK_T_U] FOREIGN KEY([Id])\n"
        "REFERENCES [dbo].[U] ([Id])\nGO\n"
    )
    objects, lines, in_part = _read(ddl)
    assert _fields(objects["T"]) == [("Id", "int", False), ("Note", "nvarchar(max)", True)]
    assert sorted(c["name"] for c in objects["T"]["constraints"]) == ["FK_T_U", "PK_T"]
    assert [c["name"] for c in objects["U"]["constraints"]] == ["FK_U_T"]
    # the tail is dropped and nothing a snapshot holds is lost: nothing is listed or named
    assert (lines, in_part, objects["T"]["line"]) == ([], [], 5)


def test_a_temporal_table_reads_whole_once_its_tail_is_dropped() -> None:
    # TEXTIMAGE_ON (a max column) makes sqlglot read the statement as a command; PERIOD FOR
    # reads only beside its columns, so item by item it would be dropped
    ddl = (
        "CREATE TABLE [dbo].[T](\n\t[Id] [int] NOT NULL,\n\t[Note] [nvarchar](max) NULL,\n"
        "\t[ValidFrom] [datetime2](7) GENERATED ALWAYS AS ROW START NOT NULL,\n"
        "\t[ValidTo] [datetime2](7) GENERATED ALWAYS AS ROW END NOT NULL,\n"
        " CONSTRAINT [PK_T] PRIMARY KEY CLUSTERED \n(\n\t[Id] ASC\n),\n"
        "\tPERIOD FOR SYSTEM_TIME ([ValidFrom], [ValidTo])\n) ON [PRIMARY] TEXTIMAGE_ON [PRIMARY]\n"
        "WITH\n(\nSYSTEM_VERSIONING = ON (HISTORY_TABLE = [dbo].[T_History])\n)\nGO\n"
    )
    objects, lines, in_part = _read(ddl)
    assert [f[0] for f in _fields(objects["T"])] == ["Id", "Note", "ValidFrom", "ValidTo"]
    assert [c["name"] for c in objects["T"]["constraints"]] == ["PK_T"]
    assert (lines, in_part) == ([], [])


@pytest.mark.parametrize(
    ("column", "field"),
    [
        ("\t[G] [uniqueidentifier] ROWGUIDCOL  NOT NULL,", ("G", "uniqueidentifier", False)),
        ("\t[Rare] [int] SPARSE  NULL,", ("Rare", "int", True)),
        (
            "\t[Email] [varchar](100) MASKED WITH (FUNCTION = 'email()') NULL,",
            ("Email", "varchar(100)", True),
        ),
        ("\t[Doc] [xml](CONTENT [dbo].[Schema]) NOT NULL,", ("Doc", "xml", False)),
    ],
    ids=["rowguidcol", "sparse", "masked", "typed xml"],
)
def test_a_column_sqlglot_does_not_know_keeps_its_name_type_and_not_null(
    column: str, field: tuple[str, str, bool]
) -> None:
    objects, lines, in_part = _read(_ssms(column))
    assert _fields(objects["T"]) == [("Id", "int", False), field]
    assert [c["name"] for c in objects["T"]["constraints"]] == ["PK_T"]
    # the part did not parse: the table is listed, and so is the column that was cut
    assert (lines, in_part) == ([], ["T", f"T.{field[0]}"])


def test_a_table_level_item_that_does_not_read_is_dropped_never_cut_to_a_column() -> None:
    ddl = (
        "CREATE TABLE [dbo].[T]\n(\n\t[Id] [int] NOT NULL,\n\t[Name] [nvarchar](50) NULL,\n"
        "\tINDEX [CCI_T] CLUSTERED COLUMNSTORE\n)\nGO\n"
    )
    objects, lines, in_part = _read(ddl)
    assert _fields(objects["T"]) == [("Id", "int", False), ("Name", "nvarchar(50)", True)]
    assert (lines, in_part) == ([], ["T"])


def test_a_memory_optimized_table_loses_its_hash_key_and_is_listed() -> None:
    ddl = (
        "CREATE TABLE [dbo].[T]\n(\n\t[Id] [int] NOT NULL,\n"
        "\tCONSTRAINT [PK_T] PRIMARY KEY NONCLUSTERED HASH ([Id]) WITH (BUCKET_COUNT = 64)\n"
        ")WITH ( MEMORY_OPTIMIZED = ON , DURABILITY = SCHEMA_AND_DATA )\nGO\n"
    )
    objects, lines, in_part = _read(ddl)
    assert _fields(objects["T"]) == [("Id", "int", False)]
    assert "constraints" not in objects["T"]
    assert (lines, in_part) == ([], ["T"])


def test_a_table_in_an_if_block_is_found_at_its_create_line() -> None:
    ddl = (
        "SET ANSI_NULLS ON\nGO\n"
        "IF NOT EXISTS (SELECT * FROM sys.objects WHERE object_id = OBJECT_ID(N'[dbo].[T]') "
        "AND type in (N'U'))\nBEGIN\nCREATE TABLE [dbo].[T](\n\t[Id] [int] NOT NULL\n"
        ") ON [PRIMARY]\nEND\nGO\n"
    )
    objects, lines, in_part = _read(ddl)
    assert list(objects) == ["T"]
    assert (objects["T"]["line"], lines, in_part) == (5, [], [])


def test_two_tables_of_one_batch_are_both_found() -> None:
    ddl = "CREATE TABLE dbo.T (Id INT NOT NULL)\n\nCREATE TABLE dbo.U (\n  Id INT NOT NULL)\nGO\n"
    objects, lines, _ = _read(ddl)
    assert {n: o["line"] for n, o in objects.items()} == {"T": 1, "U": 3}
    assert lines == []


def test_a_table_of_a_part_that_did_not_parse_is_listed() -> None:
    # sqlglot cannot parse the part of b at all: b is listed, beside its cut column
    ddl = (
        "CREATE TABLE a (x INT)\nGO\nCREATE TABLE b (y [int] SPARSE NULL, CONSTRAINT [PK] "
        "PRIMARY KEY CLUSTERED (y ASC) WITH (PAD_INDEX = OFF) ON [PRIMARY]) ON [PRIMARY]\nGO\n"
    )
    objects, _, in_part = _read(ddl)
    assert sorted(objects) == ["a", "b"]
    assert in_part == ["b", "b.y"]
    # sqlglot parses this part as something else: only the cut column is listed
    ddl = "CREATE TABLE a (x int)\nCREATE TABLE b (z interval day to second(3))\n"
    objects, _, in_part = _read(ddl, "postgres")
    assert sorted(objects) == ["a", "b"]
    assert in_part == ["b.z"]


def test_the_body_of_another_object_and_a_string_are_not_searched() -> None:
    ddl = (
        "CREATE PROCEDURE dbo.p AS\nBEGIN\nCREATE TABLE #t (id INT)\nINSERT INTO #t VALUES (1)\n"
        "END\nGO\nEXEC('CREATE TABLE dbo.dyn (id INT)')\nGO\nCREATE TABLE dbo.real_one (id INT)\n"
        "GO\n"
    )
    objects, lines, in_part = _read(ddl)
    # the string is data, so its table is no object; that it creates one is said
    assert (list(objects), lines, in_part) == (["real_one"], [7], [])


def test_a_procedure_sqlglot_cannot_parse_is_passed_over_and_its_temp_table_is_not_read() -> None:
    ddl = (
        "CREATE PROCEDURE dbo.p AS\nBEGIN\nCREATE TABLE #t (id INT)\nSELECT 1 FROM ((\nEND\nGO\n"
        "CREATE TABLE dbo.after (id INT)\nGO\n"
    )
    objects, lines, in_part = _read(ddl)
    assert (list(objects), lines, in_part) == (["after"], [], [])
    # a table that begins in a part and gives nothing still stops with its place
    with pytest.raises(AdapterError) as raised:
        read_ddl("CREATE PROCEDURE dbo.p AS SELECT 1\nGO\nCREATE TABLE b (\nGO\n", "tsql", True)
    assert str(raised.value).startswith("3:")


def test_a_type_pg_dump_writes_is_cut_to_what_sqlglot_reads() -> None:
    ddl = (
        "CREATE TABLE public.t (\n    id integer NOT NULL,\n"
        "    f interval day to second(3) NOT NULL\n);\n"
    )
    objects, lines, in_part = _read(ddl, "postgres")
    assert _fields(objects["t"]) == [
        ("id", "integer", False),
        ("f", "interval day to second", False),
    ]
    assert (lines, in_part) == ([], ["t", "t.f"])


ROWS = [
    "1\tit's\t\\N",
    "2\ta; b\tDROP TABLE x;",
    "3\t-- not a comment\t/* nor this",
    "4\t*/ CREATE TABLE ghost (a int);\t\\\\.",
    "5\t'\t\"",
]


def _dump(rng: random.Random) -> tuple[str, dict[str, int]]:
    """A dump built from known pieces: tables, each followed or not by a COPY block of rows."""
    out, lines = ["SET client_encoding = 'UTF8';\n\n"], {}
    for k in range(rng.randint(2, 4)):
        lines[f"t{k}"] = "".join(out).count("\n") + 1
        out.append(f"CREATE TABLE public.t{k} (\n    id integer NOT NULL,\n    v text\n);\n\n")
        if rng.random() < 0.7:
            rows = [rng.choice(ROWS) for _ in range(rng.randint(0, 4))]
            block = "".join(f"{row}\n" for row in rows)
            out.append(f"COPY public.t{k} (id, v) FROM stdin;\n{block}\\.\n\n")
    return "".join(out), lines


@pytest.mark.parametrize("seed", range(10))
def test_copy_rows_are_passed_over_and_every_place_stays(seed: int) -> None:
    text, lines = _dump(random.Random(seed))
    for dump in (text, text.replace("\n", "\r\n")):
        objects, named, in_part = _read(dump, "postgres")
        assert {n: o["line"] for n, o in objects.items()} == lines
        assert (named, in_part) == ([], [])


def test_a_place_after_a_copy_block_stays_where_it_was() -> None:
    ddl = (
        "CREATE TABLE a (x int);\nCOPY public.a (x) FROM stdin;\n1\n2\n\\.\n\n"
        "CREATE TABLE b (y int DEFAULT 'open\n);\n"
    )
    with pytest.raises(AdapterError) as raised:
        read_ddl(ddl, "postgres", False)
    assert str(raised.value).startswith("7:31: sqlglot cannot read this statement")


def test_a_copy_block_with_no_end_line_stops_with_one_line() -> None:
    ddl = "CREATE TABLE a (x int);\n\nCOPY public.a (x) FROM stdin;\n1\n2\n"
    with pytest.raises(AdapterError) as raised:
        read_ddl(ddl, "postgres", False)
    assert str(raised.value) == (
        "3:1: COPY ... FROM stdin has no line that holds \\. alone to end its rows"
    )


@pytest.mark.parametrize(
    ("dialect", "statement", "kind"),
    [
        (
            "postgres",
            "CREATE MATERIALIZED VIEW public.mv AS\n SELECT 1 AS id\n  WITH NO DATA",
            "materialized_view",
        ),
        (
            "postgres",
            "CREATE MATERIALIZED VIEW mv AS SELECT 1 AS id WITH DATA",
            "materialized_view",
        ),
        ("bigquery", "CREATE MATERIALIZED VIEW mv AS SELECT 1 AS id", "materialized_view"),
        ("snowflake", "CREATE MATERIALIZED VIEW mv AS SELECT 1 AS id", "materialized_view"),
        ("postgres", "CREATE FOREIGN TABLE public.mv (id integer) SERVER s", "external"),
        (
            "hive",
            "CREATE EXTERNAL TABLE mv (id INT) STORED AS PARQUET LOCATION '/x'",
            "external",
        ),
        ("snowflake", "CREATE EXTERNAL TABLE mv (id INT) LOCATION = @s", "external"),
        ("postgres", "CREATE VIEW mv AS SELECT 1 AS id", "view"),
        ("postgres", "CREATE UNLOGGED TABLE mv (id INT)", "table"),
        ("oracle", "CREATE GLOBAL TEMPORARY TABLE mv (id INT) ON COMMIT DELETE ROWS", "table"),
    ],
)
def test_the_kind_of_an_object_is_read(dialect: str, statement: str, kind: str) -> None:
    objects, lines, _ = _read(f"{statement};\n", dialect)
    assert [(n, o["object_type"]) for n, o in objects.items()] == [("mv", kind)]
    assert lines == []


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def test_a_snapshot_of_an_ssms_script_holds_every_table_and_key(tmp_path: Path) -> None:
    repo = tmp_path / "schema"
    repo.mkdir()
    text = _ssms("\t[G] [uniqueidentifier] ROWGUIDCOL  NOT NULL,") + (
        "CREATE TABLE [dbo].[U](\n\t[Id] [int] NOT NULL,\n\t[T] [int] NULL\n) ON [PRIMARY]\nGO\n"
        "ALTER TABLE [dbo].[U]  WITH CHECK ADD  CONSTRAINT [FK_U_T] FOREIGN KEY([T])\n"
        "REFERENCES [dbo].[T] ([Id])\nGO\n"
    )
    (repo / "shop.sql").write_text(text, encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "schema")
    src = source(
        id="ddl",
        source_kind="git",
        access_mode="agent_read",
        adapter="git",
        engine="sqlserver",
        dialect="tsql",
        location=str(repo),
        include=["*.sql"],
    )
    snap = GitAdapter().snapshot(src, repo)
    assert [o.name for o in snap.objects] == ["T", "U"]
    assert [c.name for c in snap.objects[1].constraints or []] == ["FK_U_T"]
    extensions = snap.extensions or {}
    assert extensions[IN_PART] == ["T", "T.G"]
    assert NOT_READ not in extensions


TEMPORARY = [
    # read whole once its tail is dropped
    ("postgres", "CREATE TEMPORARY TABLE t (id int) ON COMMIT DROP;\nCREATE TABLE b (id int);\n"),
    ("tsql", "CREATE TABLE #t (id INT) TEXTIMAGE_ON [PRIMARY]\nGO\nCREATE TABLE b (id INT)\nGO\n"),
    # read item by item
    ("tsql", "CREATE TABLE #t (id INT ROWGUIDCOL, x INT)\nGO\nCREATE TABLE b (id INT)\nGO\n"),
]


@pytest.mark.parametrize(("dialect", "ddl"), TEMPORARY)
def test_a_temporary_table_read_without_its_tail_or_by_its_items_is_not_held(
    dialect: str, ddl: str
) -> None:
    objects, not_read, in_part = _read(ddl, dialect)
    assert list(objects) == ["b"]
    assert (not_read, in_part) == ([], [])
