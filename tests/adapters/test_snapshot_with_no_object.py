"""A read that holds no object is no snapshot (D-072).

``fact snapshot`` wrote a snapshot of nothing, moved ``current_pin`` to it and returned 0 when
the connection string named a SQLite file that does not exist. Now a read with neither a table
nor a view writes no file, keeps the pin and exits 1, on every adapter.
"""

import json
import shutil
import sqlite3
import subprocess
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.adapters import registry
from factmodel.adapters.git import GitAdapter
from factmodel.cli import app
from factmodel.io.yaml_strict import load
from factmodel.model.types import Snapshot
from tests.adapters.helpers import PG_DSN, needs_pg
from tests.model.helpers import dump

runner = CliRunner()
CHINOOK = Path(__file__).resolve().parents[2] / "examples" / "chinook"
SQLITE = "FACT_DSN_CHINOOK_SQLITE"
DAY = "2026-12-28"
PIN = "sqlite:chinook@2026-10-23"
VIEWS = (
    "TABLES",
    "COLUMNS",
    "TABLE_CONSTRAINTS",
    "KEY_COLUMN_USAGE",
    "REFERENTIAL_CONSTRAINTS",
)
# as the version before D-072 wrote it
EMPTY_OF_THE_DAY = (
    "kind: snapshot\n"
    "source: chinook-sqlite\n"
    "engine: sqlite\n"
    "target: chinook\n"
    f"taken_on: '{DAY}'\n"
    f"pin: sqlite:chinook@{DAY}\n"
    "objects: []\n"
)


def _refusal(source: str) -> str:
    return (
        f"source '{source}': the read holds no object, neither a table nor a view; no snapshot "
        "was written and current_pin is kept. Usual causes: a wrong address or schema, or a "
        "user without rights"
    )


def _files(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _snapshot(root: Path, source: str, *more: str) -> Any:
    args = ["snapshot", "--root", str(root), "--source", source, "--date", DAY]
    return runner.invoke(app, [*args, *more])


def _refused(root: Path, source: str, *more: str) -> list[str]:
    """Run an empty read; return what it says after the first line."""
    before = _files(root)
    result = _snapshot(root, source, *more)
    assert isinstance(result.exception, SystemExit)  # not an error that escaped the command
    assert result.exit_code == 1
    assert result.stdout == ""
    first, *rest = result.stderr.splitlines()
    assert first == _refusal(source)
    assert _files(root) == before
    return rest


def _pin(root: Path, source: str = "chinook-sqlite") -> str | None:
    pin: str | None = load(root / "sources" / f"{source}.yaml").data.get("current_pin")
    return pin


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "chinook"
    shutil.copytree(CHINOOK, path)
    assert _pin(path) == PIN
    return path


@pytest.fixture
def empty_schema() -> Iterator[Callable[[str], str]]:
    """The connection string of a PostgreSQL schema with no table, and the way to fill it."""
    from sqlalchemy import create_engine, text

    schema = f"no_object_{uuid.uuid4().hex[:8]}"
    engine = create_engine(str(PG_DSN))
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))

    def run(statement: str = "") -> str:
        if statement:
            with engine.begin() as conn:
                conn.execute(text(f'SET search_path TO "{schema}"'))
                conn.execute(text(statement))
        return f"{PG_DSN}?options=-csearch_path%3D{schema}"

    yield run
    with engine.begin() as conn:
        conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    engine.dispose()


def test_a_sqlite_file_that_does_not_exist(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SQLITE, f"sqlite:///{tmp_path}/chinok.db")
    assert _refused(root, "chinook-sqlite") == []
    assert _refused(root, "chinook-sqlite") == []  # the second run finds the file SQLite made
    assert _pin(root) == PIN


def test_an_empty_duckdb_file(root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("duckdb")
    path = root / "sources" / "chinook-sqlite.yaml"
    path.write_text(path.read_text().replace("engine: sqlite", "engine: duckdb"))
    monkeypatch.setenv(SQLITE, f"duckdb:///{tmp_path}/empty.duckdb")
    assert _refused(root, "chinook-sqlite") == []


@needs_pg
def test_a_postgres_schema_with_no_table(
    root: Path, monkeypatch: pytest.MonkeyPatch, empty_schema: Callable[[str], str]
) -> None:
    monkeypatch.setenv("FACT_PG_DSN", empty_schema(""))
    assert _refused(root, "chinook-pg") == []

    monkeypatch.setenv("FACT_PG_DSN", empty_schema("CREATE TABLE only_here (id INT)"))
    result = _snapshot(root, "chinook-pg")
    assert result.exit_code == 0, result.output
    assert f"wrote sources/snapshots/chinook-pg@{DAY}.yaml (1 object)" in result.stdout


def test_an_export_whose_views_are_empty(root: Path, tmp_path: Path) -> None:
    folder = tmp_path / "views"
    folder.mkdir()
    for view in VIEWS:
        (folder / f"{view}.json").write_text(json.dumps([]), encoding="utf-8")
    assert _refused(root, "chinook-sqlite", "--from-export", str(folder)) == []


def _ddl(root: Path, tmp_path: Path, name: str, ddl: str) -> None:
    """Add the git source ``ddl``, a repository with one file."""
    files = tmp_path / "ddl"
    files.mkdir()
    (files / name).write_text(ddl, encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(files)], check=True)
    doc = {
        "kind": "source",
        "id": "ddl",
        "title": "Schema repository",
        "source_kind": "git",
        "access_mode": "agent_read",
        "adapter": "git",
        "engine": "sqlite",
        "location": "../ddl",
        "revision": "worktree",
        "include": ["*.sql"],
    }
    (root / "sources" / "ddl.yaml").write_text(dump(doc), encoding="utf-8")


@pytest.mark.parametrize(
    ("ddl", "said"),
    [
        ("-- the tables are elsewhere\n", []),
        ("CREATE TABLE c AS SELECT 1 AS a;\n", ["1 statement was not read: a.sql:1"]),
        (
            "CREATE TABLE c AS SELECT 1 AS a;\n" * 12,
            [
                "12 statements were not read: "
                + ", ".join(f"a.sql:{n}" for n in range(1, 11))
                + " and 2 more"
            ],
        ),
    ],
    ids=["no statement", "one not read", "more than are shown"],
)
def test_a_git_source_whose_files_create_nothing(
    root: Path, tmp_path: Path, ddl: str, said: list[str]
) -> None:
    _ddl(root, tmp_path, "a.sql", ddl)
    assert _refused(root, "ddl") == said


def test_a_file_name_that_moves_the_cursor_is_escaped(root: Path, tmp_path: Path) -> None:
    name = "a\x1b[2K\x1b[1Gwrote fake (1 object)\x08.sql"
    _ddl(root, tmp_path, name, "CREATE TABLE c AS SELECT 1 AS a;\n")
    said = r"1 statement was not read: 'a\x1b[2K\x1b[1Gwrote fake (1 object)\x08.sql:1'"
    assert _refused(root, "ddl") == [said]


def test_an_empty_snapshot_of_the_day_is_not_taken_up(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = root / "sources" / "snapshots" / f"chinook-sqlite@{DAY}.yaml"
    held.write_text(EMPTY_OF_THE_DAY, encoding="utf-8")
    monkeypatch.setenv(SQLITE, f"sqlite:///{tmp_path}/chinok.db")
    assert _refused(root, "chinook-sqlite") == []
    assert _pin(root) == PIN


@needs_pg
def test_no_part_of_the_connection_string_is_printed(
    root: Path, monkeypatch: pytest.MonkeyPatch, empty_schema: Callable[[str], str]
) -> None:
    from sqlalchemy.engine import make_url

    # the server trusts local connections, so it takes any password
    url = make_url(empty_schema("")).set(password="hunter2secret")
    monkeypatch.setenv("FACT_PG_DSN", url.render_as_string(hide_password=False))
    # the whole output is the refusal, which holds nothing of the value
    assert _refused(root, "chinook-pg") == []
    assert "hunter2secret" not in _refusal("chinook-pg")


def test_a_read_with_one_view_is_written(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = tmp_path / "chinok.db"
    monkeypatch.setenv(SQLITE, f"sqlite:///{database}")
    assert _refused(root, "chinook-sqlite") == []
    connection = sqlite3.connect(database)
    connection.execute("create view only_view as select 1 as id")
    connection.commit()
    connection.close()
    result = _snapshot(root, "chinook-sqlite")
    assert result.exit_code == 0, result.output
    assert result.stdout == f"wrote sources/snapshots/chinook-sqlite@{DAY}.yaml (1 object)\n"
    assert _pin(root) == f"sqlite:chinook@{DAY}"


def _plugin(
    root: Path, monkeypatch: pytest.MonkeyPatch, called: str = "other", **response: Any
) -> None:
    """Install an adapter of another package that gives this response, for chinook-sqlite."""

    class Plugin:
        name = called

        def engines(self) -> list[str]:
            return ["sqlite"]

        def snapshot(self, source: Any, model_root: Path) -> Snapshot:
            given = {
                "kind": "snapshot",
                "engine": "sqlite",
                "target": "chinook",
                "taken_on": DAY,
                "pin": f"sqlite:chinook@{DAY}",
                "objects": [],
            }
            return Snapshot.model_validate({**given, **response})

    class Point:
        name = called

        def load(self) -> type[Plugin]:
            return Plugin

    monkeypatch.setattr(registry, "_entry_points", lambda: [Point()])
    path = root / "sources" / "chinook-sqlite.yaml"
    path.write_text(path.read_text().replace("adapter: sql\n", f"adapter: {called}\n"))


def test_an_adapter_that_gives_no_source(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _plugin(root, monkeypatch)
    assert _refused(root, "chinook-sqlite") == []


@pytest.mark.parametrize(
    "value",
    [
        {"count": 1},
        3,
        True,
        "a.sql:1",
        [1, 2],
        ["a.sql:1", None],
        [{"path": "a.sql"}],
        [],
        None,
        # texts, as the git adapter writes, that would print a line of their own
        ["a:1\nwrote fake (1 object)"],
        ["a:1\rwrote fake (1 object)"],
        ["a:1\u2028unchanged fake (1 object)"],
        ["\x1b[2Ka:1"],
        ["a.sql:1"],
    ],
    ids=repr,
)
@pytest.mark.parametrize("called", ["other", "git"])
def test_an_adapter_with_a_value_for_the_statements_not_read(
    root: Path, monkeypatch: pytest.MonkeyPatch, called: str, value: Any
) -> None:
    """Only the line of the built-in git adapter is printed, not one of a package that takes
    its name."""
    extensions = {"statements_not_read": value}
    _plugin(root, monkeypatch, called, source="chinook-sqlite", extensions=extensions)
    assert _refused(root, "chinook-sqlite") == []


def test_an_adapter_with_such_a_value_and_one_object_is_written(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _plugin(
        root,
        monkeypatch,
        source="chinook-sqlite",
        extensions={"statements_not_read": {"count": 1}},
        objects=[{"name": "only_here", "object_type": "table", "fields": []}],
    )
    result = _snapshot(root, "chinook-sqlite")
    assert result.exit_code == 0, result.output
    assert f"wrote sources/snapshots/chinook-sqlite@{DAY}.yaml (1 object)" in result.stdout
    assert _pin(root) == f"sqlite:chinook@{DAY}"


@pytest.mark.parametrize("value", [{"count": 1}, 3, "a.sql:1", ["a.sql:1", None]], ids=repr)
def test_the_built_in_adapter_with_another_response(
    root: Path, monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    """A package may hand over the built-in adapter with a method of its own."""
    _plugin(root, monkeypatch, "git", extensions={"statements_not_read": value})
    monkeypatch.setattr(GitAdapter, "snapshot", registry.adapters()["git"].snapshot)
    monkeypatch.setattr(registry, "_instance", lambda loaded: GitAdapter())
    assert _refused(root, "chinook-sqlite") == []
