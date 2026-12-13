"""T-SQL scripts as tools write them: a line that holds only ``GO`` ends a batch, in T-SQL and
the dialects sqlglot derives from it. A DDL file is read as UTF-8, with or without a byte order
mark, or as UTF-16 with one; another encoding stops the snapshot with one line."""

import random
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import NOT_READ, GitAdapter, read_ddl
from factmodel.cli import app
from tests.adapters.helpers import source
from tests.model.helpers import dump

SCRIPTS = [
    "CREATE TABLE dbo.a (x INT);\nGO\nCREATE TABLE dbo.b (y INT);\nGO\n",
    "CREATE TABLE dbo.a (x INT)\nGO\nCREATE TABLE dbo.b (y INT)\nGO\n",
    "CREATE TABLE dbo.a (x INT);\nGO\n-- next table\nCREATE TABLE dbo.b (y INT);\nGO\n",
    "CREATE TABLE dbo.a (x INT)\nGO\n"
    "/****** Object:  Table [dbo].[b]    Script Date: 12/3/2026 10:00:00 AM ******/\n"
    "CREATE TABLE dbo.b (y INT)\nGO\n",
    "CREATE TABLE dbo.a (x INT)\nGO 2\nCREATE TABLE dbo.b (y INT)\n",
    "CREATE TABLE dbo.a (x INT)\nGO\nSET ANSI_NULLS ON\nGO\nSET QUOTED_IDENTIFIER ON\nGO\n"
    "CREATE TABLE dbo.b (y INT)\nGO\n",
    "CREATE TABLE dbo.a (x INT);\nGO;\nCREATE TABLE dbo.b (y INT);\nGO;\n",
    "CREATE TABLE dbo.a (x INT)\n  go\nCREATE TABLE dbo.b (y INT)\n\tGo 10 -- done\n",
]


@pytest.mark.parametrize("dialect", ["tsql", "fabric"])
@pytest.mark.parametrize("script", SCRIPTS)
def test_go_ends_a_batch(dialect: str, script: str) -> None:
    lines: list[int] = []
    objects, fallback = read_ddl(script, dialect, False, lines)
    assert [(o["name"], o["fields"][0]["type"]) for o in objects] == [("a", "INT"), ("b", "INT")]
    assert (fallback, lines) == ([], [])


def test_a_view_after_go_and_blank_lines_is_an_object() -> None:
    ddl = "CREATE TABLE dbo.a (x INT)\nGO\n\n\nCREATE VIEW dbo.v AS SELECT x FROM dbo.a\nGO\n"
    objects, _ = read_ddl(ddl, "tsql", False)
    assert [(o["name"], o["object_type"]) for o in objects] == [("a", "table"), ("v", "view")]


def test_go_in_a_string_a_comment_or_a_name_stays_what_it_is() -> None:
    ddl = (
        "CREATE TABLE dbo.a (x NVARCHAR(10) DEFAULT 'a\nGO\nb', go INT, [GO] INT)\nGO\n"
        "/* outer /* inner */\nGO\n*/\n"
        "CREATE TABLE dbo.[GO] (y INT)\nGO\n"
    )
    objects, _ = read_ddl(ddl, "tsql", False)
    assert {o["name"]: [f["name"] for f in o["fields"]] for o in objects} == {
        "a": ["x", "go", "GO"],
        "GO": ["y"],
    }
    # a description holding a GO line is the file's text
    ddl = "CREATE TABLE a (x INT);\nCOMMENT ON TABLE a IS 'one\nGO\ntwo';\n"
    (obj,), _ = read_ddl(ddl, "tsql", False)
    assert obj["description"] == "one\nGO\ntwo"


# a column piece whose quote mark, inside a comment, a string or a quoted name, must not put the
# scan out of step: the GO line after the table ends its batch
IN_STEP = {
    "a line comment": "x INT -- customer's id",
    "a block comment": "x INT /* don't */",
    "a doubled quote": "x NVARCHAR(20) DEFAULT 'it''s\nfine'",
    "a double-quoted name": 'x INT, "it\'s" INT',
    "a bracketed name": "x INT, [a]]\nb] INT",
}


@pytest.mark.parametrize("piece", IN_STEP.values(), ids=IN_STEP.keys())
def test_a_quote_mark_in_a_comment_string_or_name_keeps_the_scan_in_step(piece: str) -> None:
    ddl = f"CREATE TABLE dbo.a (\n  id INT,\n  {piece}\n)\nGO\nCREATE TABLE dbo.b (y INT)\nGO\n"
    lines: list[int] = []
    objects, _ = read_ddl(ddl, "tsql", False, lines)
    assert [o["name"] for o in objects] == ["a", "b"]
    assert lines == []


# pieces of a script: separator lines, column pieces that hold a GO line inside a string, a
# comment or a quoted name, pieces with a lone quote mark, and what stands between two tables
SEPARATORS = ["GO", "go", "  GO", "\tGO", "GO 2", "GO;", "GO -- done", "GO\t-- it's done"]
PIECES = [
    "x NVARCHAR(50) DEFAULT 'a\nGO\nb'",
    "x NVARCHAR(50) DEFAULT N'it''s\nGO\n''q'''",
    "x INT /* a /* nested\nGO\n*/ still\nGO\n*/",
    "x INT /* don't\nGO\n*/",
    'x INT, "odd\nGO\nname" INT',
    "x INT, [a]]\nGO\nb] INT",
    "x NVARCHAR(9) DEFAULT '--\nGO\n'",
    *IN_STEP.values(),
    "x INT -- [open bracket",
    "x INT /* [ ' \" -- */",
    "x NVARCHAR(9) DEFAULT '/*'",
    'x INT, "a""b" INT',
]
BETWEEN = ["", "-- next table's turn\n", "SET ANSI_NULLS ON\nGO\n", "/* it's\nGO\n*/\n", "-- '\n"]


@pytest.mark.parametrize("seed", range(12))
def test_a_script_built_from_known_pieces_gives_every_table(seed: int) -> None:
    rng = random.Random(seed)
    parts, names = [], []
    for k in range(rng.randint(2, 5)):
        parts.append(rng.choice(BETWEEN))
        parts.append(f"CREATE TABLE dbo.t{k} (\n  id INT NOT NULL,\n  {rng.choice(PIECES)}\n)")
        parts.append(rng.choice(["", ";"]) + "\n" + rng.choice(SEPARATORS) + "\n")
        names.append(f"t{k}")
    text = "".join(parts)
    for script in (text, text.replace("\n", "\r\n")):
        lines: list[int] = []
        objects, _ = read_ddl(script, "tsql", True, lines)
        assert ([o["name"] for o in objects], lines) == (names, [])


def test_go_is_no_separator_in_another_dialect() -> None:
    # one part, which sqlglot does not read as a table: both tables are found in it, each at
    # the line of its own CREATE word
    lines: list[int] = []
    at: dict[str, int] = {}
    objects, _ = read_ddl(
        "CREATE TABLE a (x int)\nGO\nCREATE TABLE b (y int)\n", "postgres", False, lines, None, at
    )
    assert ([o["name"] for o in objects], lines, at) == (["a", "b"], [], {"a": 1, "b": 3})


def test_an_error_after_go_lines_keeps_its_place_in_the_file() -> None:
    ddl = (
        "CREATE TABLE dbo.a (x INT)\nGO 12\n\nCREATE TABLE dbo.b (\n"
        "  y INT, z INT PRIMARY KEY CLUSTERED\nGO\n"
    )
    # no closing parenthesis: the table gives nothing even by its items, and the snapshot stops
    with pytest.raises(AdapterError) as raised:
        read_ddl(ddl, "tsql", False)
    assert str(raised.value).startswith("5:28: sqlglot cannot read this statement (dialect tsql)")


def test_a_script_as_ssms_writes_it() -> None:
    ddl = (
        "USE [db]\nGO\n"
        "/****** Object:  Table [dbo].[t]    Script Date: 12/3/2026 10:00:00 AM ******/\n"
        "SET ANSI_NULLS ON\nGO\nSET QUOTED_IDENTIFIER ON\nGO\n"
        "CREATE TABLE [dbo].[t](\n\t[Id] [int] IDENTITY(1,1) NOT NULL,\n"
        " CONSTRAINT [PK_t] PRIMARY KEY CLUSTERED \n(\n\t[Id] ASC\n)WITH (PAD_INDEX = OFF, "
        "STATISTICS_NORECOMPUTE = OFF) ON [PRIMARY]\n) ON [PRIMARY] TEXTIMAGE_ON [PRIMARY]\nGO\n"
        "CREATE TABLE [dbo].[o](\n\t[Id] [int] NOT NULL,\n\t[Code] [varchar](10) NOT NULL,\n"
        " CONSTRAINT [PK_o] PRIMARY KEY CLUSTERED ([Id] ASC)\n) ON [PRIMARY]\nGO\n"
    )
    lines: list[int] = []
    in_part: list[str] = []
    at: dict[str, int] = {}
    objects, fallback = read_ddl(ddl, "tsql", True, lines, None, at, in_part)
    t, o = objects
    assert [(f["name"], f["type"]) for f in t["fields"]] == [("Id", "int")]
    assert [(f["name"], f["type"]) for f in o["fields"]] == [("Id", "int"), ("Code", "varchar(10)")]
    assert [c["name"] for c in t["constraints"]] == ["PK_t"]
    assert [c["fields"] for c in o["constraints"]] == [["Id"]]
    # TEXTIMAGE_ON after the column list is dropped: t reads whole, at its CREATE line
    assert (fallback, lines, in_part, at) == ([], [], [], {"t": 8, "o": 16})


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


SCRIPT = (
    "CREATE TABLE dbo.a (x NVARCHAR(10), y INT)\nGO\n"
    "COMMENT ON TABLE dbo.a IS 'first line\nsecond line'\nGO\n"
    "CREATE TABLE dbo.b (z DATETIME2(7))\nGO\n"
)


def _repo(path: Path, files: dict[str, bytes], commit: bool) -> Path:
    path.mkdir(parents=True)
    for name, data in files.items():
        (path / name).write_bytes(data)
    _git(path, "init", "-q")
    if commit:
        # no line-end conversion: the bytes are read as written
        _git(path, "config", "core.autocrlf", "false")
        _git(path, "add", ".")
        _git(path, "commit", "-q", "-m", "schema")
    return path


def _source(repo: Path, commit: bool) -> Any:
    more = {} if commit else {"revision": "worktree"}
    return source(
        id="ddl",
        source_kind="git",
        access_mode="agent_read",
        adapter="git",
        engine="sqlserver",
        dialect="tsql",
        location=str(repo),
        include=["*.sql"],
        **more,
    )


def _objects(repo: Path, commit: bool) -> list[dict[str, Any]]:
    snap = GitAdapter().snapshot(_source(repo, commit), repo)
    assert NOT_READ not in (snap.extensions or {})
    return [o.model_dump(mode="json", exclude_none=True, exclude={"pin"}) for o in snap.objects]


ENCODINGS = {
    "utf-8": SCRIPT.encode("utf-8"),
    "utf-8 with a mark": b"\xef\xbb\xbf" + SCRIPT.encode("utf-8"),
    "utf-16 little endian with a mark, crlf": SCRIPT.replace("\n", "\r\n").encode("utf-16"),
    "utf-16 big endian with a mark": b"\xfe\xff" + SCRIPT.encode("utf-16-be"),
    "utf-8, crlf": SCRIPT.replace("\n", "\r\n").encode("utf-8"),
    "utf-8, old mac line ends": SCRIPT.replace("\n", "\r").encode("utf-8"),
}


@pytest.mark.parametrize("commit", [False, True], ids=["worktree", "commit"])
@pytest.mark.parametrize("encoding", sorted(ENCODINGS))
def test_a_file_reads_the_same_in_every_encoding_it_may_have(
    tmp_path: Path, encoding: str, commit: bool
) -> None:
    plain = _objects(_repo(tmp_path / "plain", {"a.sql": ENCODINGS["utf-8"]}, commit), commit)
    assert [(o["name"], o["fields"][0]["type"]) for o in plain] == [
        ("a", "NVARCHAR(10)"),
        ("b", "DATETIME2(7)"),
    ]
    assert plain[0]["description"] == "first line\nsecond line"
    other = _objects(_repo(tmp_path / "other", {"a.sql": ENCODINGS[encoding]}, commit), commit)
    assert other == plain


@pytest.mark.parametrize("commit", [False, True], ids=["worktree", "commit"])
def test_another_encoding_stops_with_one_line(tmp_path: Path, commit: bool) -> None:
    data = "CREATE TABLE café (x INT)\n".encode("latin-1")
    repo = _repo(tmp_path / "schema", {"ok.sql": SCRIPT.encode(), "b.sql": data}, commit)
    with pytest.raises(AdapterError) as raised:
        GitAdapter().snapshot(_source(repo, commit), repo)
    assert str(raised.value).startswith("b.sql: the file is not UTF-8 text")


def test_a_revision_that_does_not_exist_stops_with_one_readable_line(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "schema", {"a.sql": SCRIPT.encode()}, True)
    src = _source(repo, True).model_copy(update={"revision": "no-such-tag"})
    with pytest.raises(AdapterError) as raised:
        GitAdapter().snapshot(src, repo)
    assert str(raised.value) == (
        "git rev-parse --verify no-such-tag^{commit} failed: fatal: Needed a single revision"
    )


def test_quote_reads_a_utf16_file(tmp_path: Path) -> None:
    data = "-- été schema\r\nCREATE TABLE a (x INT)\r\n".encode("utf-16")
    repo = _repo(tmp_path / "schema", {"a.sql": data}, True)
    quoted = GitAdapter().quote(_source(repo, True), repo, "a.sql", 1)
    assert "été schema" in str(quoted)


def test_fact_snapshot_stops_with_one_line_for_a_file_in_another_encoding(
    tmp_path: Path,
) -> None:
    _repo(tmp_path / "schema", {"a.sql": "CREATE TABLE café (x INT)\n".encode("latin-1")}, True)
    root = tmp_path / "model"
    runner = CliRunner()
    assert runner.invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    doc = {
        "kind": "source",
        "id": "ddl",
        "title": "Schema repository",
        "source_kind": "git",
        "access_mode": "agent_read",
        "adapter": "git",
        "engine": "sqlserver",
        "dialect": "tsql",
        "location": "../schema",
        "include": ["*.sql"],
    }
    (root / "sources" / "ddl.yaml").write_text(dump(doc), encoding="utf-8")
    result = runner.invoke(app, ["snapshot", "--root", str(root), "--source", "ddl"])
    assert result.exit_code == 1
    assert result.exception is None or isinstance(result.exception, SystemExit)
    (line,) = result.stderr.splitlines()
    assert line.startswith("a.sql: the file is not UTF-8 text")
    assert "Traceback" not in result.output


def test_a_property_on_another_kind_of_object_named_like_a_table_sets_no_description() -> None:
    def prop(said: str, *levels: str) -> str:
        names = ", ".join(f"N'{level}'" for level in levels)
        return f"EXEC sp_addextendedproperty N'MS_Description', N'{said}', {names}\nGO\n"

    ddl = (
        "CREATE TABLE t (id INT)\nGO\n"
        + prop("On a procedure", "SCHEMA", "dbo", "PROCEDURE", "t")
        + prop("On a function", "SCHEMA", "dbo", "FUNCTION", "t")
        + prop("On a trigger", "SCHEMA", "dbo", "TABLE", "t", "TRIGGER", "id")
        + prop("On an index", "SCHEMA", "dbo", "TABLE", "t", "INDEX", "id")
        + prop("On a constraint", "SCHEMA", "dbo", "TABLE", "t", "CONSTRAINT", "id")
    )
    (table,), _ = read_ddl(ddl, "tsql", True)
    assert "description" not in table
    assert "description" not in table["fields"][0]
