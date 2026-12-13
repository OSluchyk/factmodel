"""Nothing in a DDL file is lost in silence: a column without a type is a field, a table or view
statement that gives no object is named in the snapshot, a table sqlglot does not read whole is
read by its items and listed, and a statement that gives nothing even so stops the snapshot with
one line that says where."""

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import IN_PART, NOT_READ, PARSER_TYPES, GitAdapter, read_ddl
from factmodel.cli import app
from tests.adapters.helpers import source
from tests.model.helpers import dump


def test_a_column_without_a_type_is_a_field() -> None:
    objects, fallback = read_ddl(
        "CREATE TABLE t (a, b TEXT, c, d INTEGER PRIMARY KEY);\n"
        "CREATE TABLE sqlite_sequence(name,seq);",
        "sqlite",
        enforced=False,
    )
    tables = {o["name"]: o["fields"] for o in objects}
    assert [(f["name"], f["type"], f["type_class"]) for f in tables["t"]] == [
        ("a", "UNKNOWN", "other"),
        ("b", "TEXT", "text"),
        ("c", "UNKNOWN", "other"),
        ("d", "INTEGER", "integer"),
    ]
    assert [f["name"] for f in tables["sqlite_sequence"]] == ["name", "seq"]
    assert fallback == []


NAMED = [
    ("sqlite", "CREATE TABLE c AS SELECT x FROM a"),
    ("mysql", "CREATE TABLE t LIKE o"),
    ("postgres", "CREATE TABLE part PARTITION OF p FOR VALUES FROM (1) TO (10)"),
    ("snowflake", "CREATE TABLE t CLONE o"),
    ("sqlite", "CREATE VIRTUAL TABLE docs USING fts5(title, body)"),
    (
        "snowflake",
        "CREATE OR REPLACE DYNAMIC TABLE t TARGET_LAG = '1 minute' WAREHOUSE = w AS SELECT 1 AS a",
    ),
    # a view sqlglot reads as a command
    ("oracle", "CREATE OR REPLACE FORCE EDITIONABLE VIEW v AS SELECT a FROM t"),
    ("postgres", "CREATE RECURSIVE VIEW v (n) AS SELECT 1"),
]


NOT_NAMED = [
    ("postgres", "CREATE TABLE ok2 (id integer)"),
    ("sqlite", "CREATE VIEW v AS SELECT 1 AS a"),
    ("postgres", "CREATE MATERIALIZED VIEW mv AS SELECT 1 AS a"),
    ("sqlite", "CREATE INDEX ix ON a (x)"),
    ("sqlite", "CREATE TRIGGER trg AFTER INSERT ON a BEGIN SELECT 1; END"),
    ("postgres", "CREATE FUNCTION f() RETURNS TABLE (a int) AS 'select 1' LANGUAGE sql"),
    ("snowflake", "CREATE STREAM s ON TABLE t"),
    ("tsql", "CREATE TYPE dbo.tt AS TABLE (a INT)"),
    ("postgres", "COMMENT ON TABLE ok IS 'x'"),
    ("postgres", "ALTER TABLE ok OWNER TO app"),
    ("postgres", "DROP TABLE ok"),
    ("postgres", "INSERT INTO ok VALUES (1)"),
    ("postgres", "CREATE SCHEMA s"),
    ("postgres", "CREATE TYPE mood AS ENUM ('a', 'b')"),
    # a word after a parenthesis is a column, not what the statement creates
    ("postgres", "CREATE INDEX ON t (view)"),
]


@pytest.mark.parametrize(("dialect", "statement"), NAMED)
def test_a_table_statement_that_gives_no_object_is_named(dialect: str, statement: str) -> None:
    lines: list[int] = []
    objects, _ = read_ddl(f"CREATE TABLE ok (id INT);\n\n{statement};\n", dialect, False, lines)
    assert [o["name"] for o in objects] == ["ok"]
    assert lines == [3]


@pytest.mark.parametrize(("dialect", "statement"), NOT_NAMED)
def test_another_statement_is_not_named(dialect: str, statement: str) -> None:
    lines: list[int] = []
    read_ddl(f"CREATE TABLE ok (id INT);\n\n{statement};\n", dialect, False, lines)
    assert lines == []


@pytest.mark.parametrize(
    ("ddl", "place", "why"),
    [
        # no closing parenthesis: reading the table by its items gives nothing
        ("CREATE TABLE u (x INT);\n\nCREATE TABLE v (\n  y INT,\n  z INT;\n", "5:5", "Expecting )"),
        ("CREATE TABLE a (x int);\n  CREATE TABLE b (y text DEFAULT 'abc\n);\n", "2:34", "'"),
        # a table begins in it after a statement of another kind (T-SQL needs no separator)
        ("CREATE TABLE a (x INT);\nSELECT 1 CREATE TABLE b (y INT,;\n", "2:10", "Invalid"),
    ],
)
def test_a_statement_sqlglot_cannot_read_gives_its_place(ddl: str, place: str, why: str) -> None:
    dialect = "postgres"
    with pytest.raises(AdapterError) as raised:
        read_ddl(ddl, dialect, False)
    message = str(raised.value)
    assert message.startswith(f"{place}: sqlglot cannot read this statement (dialect {dialect}): ")
    assert why in message


@pytest.mark.parametrize(
    "statement",
    [
        "SELEC 1 FROM ((",
        "INSERT INTO a VALUES ('CREATE TABLE', ((",
        "GRANT CREATE TABLE TO some_role",
        "DO $$ BEGIN PERFORM ((; END $$",
    ],
)
def test_a_part_with_no_table_that_does_not_parse_is_passed_over(statement: str) -> None:
    lines: list[int] = []
    objects, _ = read_ddl(f"CREATE TABLE a (x INT);\n{statement};\n", "postgres", False, lines)
    assert ([o["name"] for o in objects], lines) == (["a"], [])


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def _repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True)
    for name, text in files.items():
        (path / name).write_text(text, encoding="utf-8")
    _git(path, "init", "-q")
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "schema")
    return path


FALLBACK_AND_UNREAD = {
    # the first file holds the fallback, so a later file never replaces it
    "a.sql": "CREATE TABLE IDENTIFIER('db.s.t') (a INT, b STRING);\n"
    "CREATE TABLE c AS SELECT a FROM t;\n",
    "b.sql": "CREATE TABLE u (x INT);\n\n\nCREATE TABLE d CLONE u;\n",
}


def test_the_snapshot_names_fallbacks_and_unread_statements_of_every_file(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path / "schema", FALLBACK_AND_UNREAD)
    src = source(
        id="ddl",
        source_kind="git",
        access_mode="agent_read",
        adapter="git",
        engine="snowflake",
        location=str(repo),
        include=["*.sql"],
    )
    snap = GitAdapter().snapshot(src, repo)
    extensions = snap.extensions or {}
    assert extensions[PARSER_TYPES] == ["db.s.t.a", "db.s.t.b"]
    assert extensions[NOT_READ] == ["a.sql:2", "b.sql:4"]
    plain = _repo(tmp_path / "plain", {"a.sql": "CREATE TABLE u (x INT);\n"})
    extensions = GitAdapter().snapshot(src.model_copy(update={"location": str(plain)}), plain)
    assert PARSER_TYPES not in (extensions.extensions or {})
    assert NOT_READ not in (extensions.extensions or {})


def _model(tmp_path: Path, files: dict[str, str]) -> Path:
    _repo(tmp_path / "schema", files)
    root = tmp_path / "model"
    assert CliRunner().invoke(app, ["init", str(root), "--profile", "retail"]).exit_code == 0
    doc = {
        "kind": "source",
        "id": "ddl",
        "title": "Schema repository",
        "source_kind": "git",
        "access_mode": "agent_read",
        "adapter": "git",
        "engine": "snowflake",
        "location": "../schema",
        "include": ["*.sql"],
    }
    (root / "sources" / "ddl.yaml").write_text(dump(doc), encoding="utf-8")
    return root


def _snapshot(root: Path) -> tuple[int, str, str]:
    result = CliRunner().invoke(
        app, ["snapshot", "--root", str(root), "--source", "ddl", "--date", "2026-12-03"]
    )
    assert result.exception is None or isinstance(result.exception, SystemExit)
    return result.exit_code, result.stdout, result.stderr


@pytest.mark.parametrize(
    ("text", "place"),
    [
        ("CREATE TABLE u (x INT);\n\nCREATE TABLE v (\n  y INT,\n  z INT;\n", "5:5"),
        ("CREATE TABLE u (x INT);\nCREATE TABLE v (y STRING DEFAULT 'open\n);\n", "2:34"),
    ],
)
def test_fact_snapshot_stops_with_one_line_for_a_file_it_cannot_read(
    tmp_path: Path, text: str, place: str
) -> None:
    root = _model(tmp_path, {"a.sql": "CREATE TABLE t (x INT);\n", "b.sql": text})
    code, out, err = _snapshot(root)
    assert code == 1
    assert out == ""
    assert "Traceback" not in err
    (line,) = err.splitlines()
    assert line.startswith(f"b.sql:{place}: sqlglot cannot read this statement (dialect snowflake)")
    assert list((root / "sources" / "snapshots").glob("ddl@*")) == []


def test_fact_snapshot_says_when_the_snapshot_names_columns_or_statements(tmp_path: Path) -> None:
    root = _model(tmp_path, FALLBACK_AND_UNREAD)
    code, out, _ = _snapshot(root)
    assert code == 0
    assert out.splitlines()[1:] == [
        "2 columns keep the parser's type text (extensions.types_from_parser)",
        "2 statements the snapshot does not hold (extensions.statements_not_read)",
    ]
    plain = _model(tmp_path / "plain", {"a.sql": "CREATE TABLE u (x INT);\n"})
    code, out, _ = _snapshot(plain)
    assert code == 0
    assert len(out.splitlines()) == 1


def test_fact_snapshot_says_one_column_and_one_statement_in_the_singular(tmp_path: Path) -> None:
    files = {"a.sql": "CREATE TABLE IDENTIFIER('t') (a INT);\nCREATE TABLE c AS SELECT a FROM t;\n"}
    code, out, _ = _snapshot(_model(tmp_path, files))
    assert code == 0
    assert out.splitlines()[1:] == [
        "1 column keeps the parser's type text (extensions.types_from_parser)",
        "1 statement the snapshot does not hold (extensions.statements_not_read)",
    ]


READ_IN_PART = [
    # what follows the column list is dropped, and the table reads whole: nothing is listed
    (
        "tsql",
        "CREATE TABLE [dbo].[t]([Id] [int] NOT NULL) ON [PRIMARY] TEXTIMAGE_ON [PRIMARY]\nGO",
        [],
    ),
    ("sqlite", "CREATE TABLE t (id INTEGER PRIMARY KEY) WITHOUT ROWID", []),
    # a column cut to what sqlglot reads keeps its name and its type
    ("postgres", "CREATE TABLE t (id int,\n  z bit varying(8))", ["t", "t.z"]),
    ("postgres", "CREATE TABLE t (id int,\n  z INT DEFAULT)", ["t", "t.z"]),
    # a key in a form sqlglot does not know is dropped, never cut down to a column
    ("tsql", "CREATE TABLE t (id INT,\n  PRIMARY KEY CLUSTERED (id ASC))", ["t"]),
]


@pytest.mark.parametrize(("dialect", "statement", "listed"), READ_IN_PART)
def test_a_table_sqlglot_does_not_read_whole_is_read_by_its_items(
    dialect: str, statement: str, listed: list[str]
) -> None:
    lines: list[int] = []
    in_part: list[str] = []
    ddl = f"CREATE TABLE ok (id INT);\n\n{statement};\n"
    objects, _ = read_ddl(ddl, dialect, False, lines, None, None, in_part)
    assert sorted(o["name"] for o in objects) == ["ok", "t"]
    assert lines == []
    assert in_part == listed


def test_a_foreign_table_is_an_external_object() -> None:
    objects, _ = read_ddl("CREATE FOREIGN TABLE ft (a int) SERVER s;\n", "postgres", False)
    assert [(o["name"], o["object_type"]) for o in objects] == [("ft", "external")]


def test_the_snapshot_lists_and_fact_snapshot_says_what_was_read_in_part(tmp_path: Path) -> None:
    text = "CREATE TABLE u (x INT);\n\nCREATE TABLE v (\n  y INT,\n  z INT DEFAULT);\n"
    root = _model(tmp_path, {"a.sql": text})
    code, out, _ = _snapshot(root)
    assert code == 0
    assert out.splitlines()[1:] == ["2 tables and columns read in part (extensions.read_in_part)"]
    src = source(
        id="ddl",
        source_kind="git",
        access_mode="agent_read",
        adapter="git",
        engine="snowflake",
        location=str(tmp_path / "schema"),
        include=["*.sql"],
    )
    snap = GitAdapter().snapshot(src, tmp_path / "schema")
    assert (snap.extensions or {})[IN_PART] == ["v", "v.z"]
    files = {"a.sql": "CREATE TABLE t (id INT,\n  PRIMARY KEY BAD (id));\n"}
    code, out, _ = _snapshot(_model(tmp_path / "one", files))
    assert code == 0
    assert out.splitlines()[1:] == ["1 table or column read in part (extensions.read_in_part)"]


def test_a_mysql_view_with_words_before_view_that_does_not_read_is_named() -> None:
    not_read: list[int] = []
    ddl = (
        "CREATE TABLE a (id INT);\n"
        "CREATE ALGORITHM=UNDEFINED DEFINER=`root`@`localhost` SQL SECURITY DEFINER\n"
        "VIEW v AS SELECT FROM WHERE;\n"
    )
    objects, _ = read_ddl(ddl, "mysql", True, not_read)
    assert [o["name"] for o in objects] == ["a"]
    assert not_read == [2]
