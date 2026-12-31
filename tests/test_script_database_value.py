"""The scripts of ``fact probe render`` and ``fact equivalence script`` pass the value of the
database variable to the shell of the engine as one argument, whatever characters it holds."""

import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.equivalence import harness
from factmodel.model.loader import load_model
from tests.equivalence.test_harness import _model as equivalence_model
from tests.probes.helpers import build_model, create_sqlite

PG_DSN = os.environ.get("FACT_PG_DSN")
VARIABLES = {"sqlite": "SQLITE_DB", "duckdb": "DUCKDB_DB", "postgres": "FACT_PG_DSN"}
MESSAGES = {
    "sqlite": "set SQLITE_DB to the database file",
    "duckdb": "set DUCKDB_DB to the database file",
    "postgres": "set FACT_PG_DSN",
}
needs_sqlite3 = pytest.mark.skipif(
    shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed"
)
needs_duckdb = pytest.mark.skipif(shutil.which("duckdb") is None, reason="duckdb CLI not installed")
FILE_ENGINES = [
    pytest.param("sqlite", marks=needs_sqlite3),
    pytest.param("duckdb", marks=needs_duckdb),
]
FOLDERS = ["two words", "it's", "a;touch INJECTED;b", "star*", 'd"q$HOME', "$(touch INJECTED)&"]


def _equivalence(tmp_path: Path, engine: str) -> tuple[str, Path]:
    root, _ = equivalence_model(tmp_path)
    return harness.script(root, load_model(root), "employment", engine), tmp_path / "stats.db"


def _probe(tmp_path: Path, engine: str) -> tuple[str, Path]:
    root = build_model(tmp_path)
    for command in (["generate"], ["render", "--dialect", engine]):
        done = CliRunner().invoke(app, ["probe", *command, "--root", str(root)])
        assert done.exit_code == 0, done.output
    create_sqlite(tmp_path / "shop.db")
    script = root / "probes" / "scripts" / f"shop.{engine}.sh"
    return script.read_text(encoding="utf-8"), tmp_path / "shop.db"


both_scripts = pytest.mark.parametrize("make", [_equivalence, _probe])
Make = Callable[[Path, str], tuple[str, Path]]


def _tables(database: Path) -> Iterator[tuple[str, str, list[tuple[object, ...]]]]:
    conn = sqlite3.connect(database)
    try:
        found = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'").fetchall()
        for name, ddl in found:
            yield name, ddl, conn.execute(f'SELECT * FROM "{name}"').fetchall()
    finally:
        conn.close()


def _to_duckdb(database: Path, target: Path) -> None:
    duckdb = pytest.importorskip("duckdb")
    conn = duckdb.connect(str(target))
    try:
        for name, ddl, rows in _tables(database):
            conn.execute(ddl)
            for row in rows:
                conn.execute(f'INSERT INTO "{name}" VALUES ({", ".join("?" * len(row))})', row)
    finally:
        conn.close()


def _run(text: str, work: Path, **variables: str) -> subprocess.CompletedProcess[str]:
    script = work.parent / "script.sh"
    script.write_text(text, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in {"RUN_SQL", *VARIABLES.values()}}
    env |= {"PIN": "x:shop@2026-10-27", "RAN_ON": "2026-10-27", **variables}
    return subprocess.run(["bash", str(script)], env=env, cwd=work, capture_output=True, text=True)


def _measured(done: subprocess.CompletedProcess[str]) -> str:
    """What the script printed, when each query of it was measured."""
    assert done.returncode == 0, done.stderr
    lines = [json.loads(line) for line in done.stdout.splitlines()][1:]
    assert lines and all("measurement" in line for line in lines), done.stdout
    return done.stdout


@both_scripts
@pytest.mark.parametrize("engine", FILE_ENGINES)
def test_a_database_file_is_one_argument(tmp_path: Path, make: Make, engine: str) -> None:
    text, database = make(tmp_path, engine)
    if engine == "duckdb":
        _to_duckdb(database, tmp_path / "copy.duckdb")
        database = tmp_path / "copy.duckdb"
    work = tmp_path / "work"
    folders = ["plain", *FOLDERS, "starX"]
    for folder in folders:
        (work / folder).mkdir(parents=True)
        shutil.copy(database, work / folder / "data.db")
    said = {
        folder: _measured(_run(text, work, **{VARIABLES[engine]: f"{folder}/data.db"}))
        for folder in folders
    }
    assert said == dict.fromkeys(folders, said["plain"])
    assert {path.name for path in work.iterdir()} == set(folders)
    for folder in folders:
        assert [path.name for path in (work / folder).iterdir()] == ["data.db"]


@both_scripts
@pytest.mark.skipif(
    importlib.util.find_spec("psycopg") is None, reason="the psycopg driver is not installed"
)
@pytest.mark.skipif(shutil.which("psql") is None, reason="psql not installed")
@pytest.mark.skipif(PG_DSN is None, reason="FACT_PG_DSN is not set")
def test_an_address_of_postgresql_is_one_argument(tmp_path: Path, make: Make) -> None:
    assert PG_DSN is not None
    import psycopg
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    from sqlalchemy.engine import make_url

    text, database = make(tmp_path, "postgres")
    work = tmp_path / "work"
    work.mkdir()
    schema = f"value_{uuid.uuid4().hex}"  # the tables of this test alone, found by the address
    options = f"-csearch_path={schema}"
    url = make_url(PG_DSN).update_query_dict({"application_name": "a", "options": options})
    words = make_conninfo(**conninfo_to_dict(PG_DSN) | {"options": options})
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}")
            for name, ddl, rows in _tables(database):
                conn.execute(ddl)
                for row in rows:
                    marks = ", ".join(["%s"] * len(row))
                    conn.execute(f'INSERT INTO "{name}" VALUES ({marks})', row)
            address = url.render_as_string(hide_password=False)
            assert "&" in address and " " in words
            by_url = _measured(_run(text, work, FACT_PG_DSN=address))
            assert _measured(_run(text, work, FACT_PG_DSN=words)) == by_url
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")
    assert list(work.iterdir()) == []


@both_scripts
@pytest.mark.parametrize("engine", list(VARIABLES))
def test_a_missing_variable_stops_before_any_query(tmp_path: Path, make: Make, engine: str) -> None:
    text, _ = make(tmp_path, engine)
    work = tmp_path / "work"
    work.mkdir()
    for variables in ({}, {VARIABLES[engine]: ""}, {VARIABLES[engine]: "", "RUN_SQL": ""}):
        done = _run(text, work, **variables)
        assert done.returncode == 1
        assert MESSAGES[engine] in done.stderr
        assert "measurement" not in done.stdout and "error" not in done.stdout
    assert list(work.iterdir()) == []


@both_scripts
@needs_sqlite3
def test_run_sql_is_a_command_line_and_replaces_the_default(tmp_path: Path, make: Make) -> None:
    text, database = make(tmp_path, "sqlite")
    work = tmp_path / "work"
    (work / "plain").mkdir(parents=True)
    shutil.copy(database, work / "plain" / "data.db")
    default = _measured(_run(text, work, SQLITE_DB="plain/data.db"))
    for command in ("sqlite3 plain/data.db", "cd plain && sqlite3 data.db"):
        assert _measured(_run(text, work, RUN_SQL=command)) == default
        assert _measured(_run(text, work, RUN_SQL=command, SQLITE_DB="no/such.db")) == default
