"""A database that cannot be opened is said in one line, with no part of the connection string.

``fact snapshot`` ended with a traceback of about 800 lines when the connection string was a
URL whose driver loads and the database could not be reached or refused the login. The
traceback printed the user, the host or the database name, and the part of a password after
an ``@`` that was not encoded. Now the adapter opens one connection first and ends with one
line that names the environment variable. The error of the driver is dropped.
"""

import importlib.util
import os
import shutil
import traceback
import uuid
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel import repo
from factmodel.adapters.base import AdapterError
from factmodel.adapters.sql import SqlAdapter, connection, engine_of
from factmodel.cli import app
from tests.adapters.test_unheld_columns import _column, _Engine

runner = CliRunner()
CHINOOK = Path(__file__).resolve().parents[2] / "examples" / "chinook"
VARIABLE = "FACT_DSN_CHINOOK_SQLITE"
SECRET = "hunter2secret"
PG_DSN = os.environ.get("FACT_PG_DSN")
NOT_OPENED = (
    f"environment variable {VARIABLE} holds a connection string the database cannot be "
    "opened with: it could not be reached, or it refused the login or a parameter"
)
WARNED = (
    f"environment variable {VARIABLE} holds a connection string the driver warns about, for "
    "example a parameter it does not know; the warning is not printed, since it names a part "
    "of the value"
)
# no server listens on port 1 of the local host, so the connection is refused at once
CLOSED = "127.0.0.1:1/shop"
PASSWORDS = {
    "plain": SECRET,
    "with @": f"pa@{SECRET}",
    "with :": f"pa:{SECRET}",
    "with /": f"pa/{SECRET}",
    "with %": f"pa%{SECRET}",
}
SNAPSHOT = ["snapshot", "--source", "chinook-sqlite"]

needs_postgres_driver = pytest.mark.skipif(
    importlib.util.find_spec("psycopg") is None, reason="the psycopg driver is not installed"
)


def _files(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _model(tmp_path: Path, engine: str) -> Path:
    root = tmp_path / "chinook"
    shutil.copytree(CHINOOK, root)
    source = root / "sources" / "chinook-sqlite.yaml"
    source.write_text(source.read_text().replace("engine: sqlite", f"engine: {engine}"))
    return root


def _stops_in_one_line(root: Path, monkeypatch: pytest.MonkeyPatch, url: str) -> str:
    monkeypatch.setenv(VARIABLE, url)
    before = _files(root)
    result = runner.invoke(app, [*SNAPSHOT, "--root", str(root)])
    assert isinstance(result.exception, SystemExit)  # not an error that escaped the command
    assert result.exit_code == 1
    assert result.output.splitlines() == [NOT_OPENED]
    assert _files(root) == before
    return result.output


def _chain(error: BaseException | None) -> list[str]:
    texts = []
    while error is not None:  # the error a message is made from may quote the value
        texts.append(str(error))
        error = error.__cause__ or error.__context__
    return texts


@needs_postgres_driver
@pytest.mark.parametrize("password", PASSWORDS)
def test_a_host_that_does_not_answer_is_said_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, password: str
) -> None:
    url = f"postgresql://reader:{PASSWORDS[password]}@{CLOSED}"
    _stops_in_one_line(_model(tmp_path, "postgres"), monkeypatch, url)


@needs_postgres_driver
@pytest.mark.parametrize("password", PASSWORDS)
def test_no_part_of_the_value_is_kept_in_the_error(tmp_path: Path, password: str) -> None:
    source = repo.source_of(_model(tmp_path, "postgres"), "chinook-sqlite")
    url = f"postgresql://reader:{PASSWORDS[password]}@{CLOSED}"
    with pytest.raises(AdapterError) as raised:
        SqlAdapter().reflect(source, url)
    for text in _chain(raised.value):
        assert SECRET not in text and "reader" not in text
        assert "127.0.0.1" not in text and "shop" not in text


# the part of the URL, and the parameter of the query that the driver takes before it
IN_THE_QUERY = {"username": "user", "database": "dbname"}


def _refused(dsn: str, part: str) -> str:
    """The address ``dsn`` with a role, or a database, the server does not have: it answers and
    refuses. The other parameters of the query stay."""
    from sqlalchemy.engine import make_url

    given = make_url(dsn).difference_update_query([IN_THE_QUERY[part]])
    refused = given.set(password=SECRET, **{part: "nobody_of_this_name"})
    return refused.render_as_string(hide_password=False)


def _ask(url: str, sql: str) -> Any:
    engine = engine_of(url)
    with engine.connect() as conn:
        answer = conn.exec_driver_sql(sql).scalar()
    engine.dispose()
    return answer


@pytest.mark.skipif(PG_DSN is None, reason="FACT_PG_DSN is not set")
@pytest.mark.parametrize("part", ["username", "database"])
def test_a_refused_login_is_said_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, part: str
) -> None:
    url = _refused(str(PG_DSN), part)
    output = _stops_in_one_line(_model(tmp_path, "postgres"), monkeypatch, url)
    assert "nobody_of_this_name" not in output


@pytest.mark.skipif(PG_DSN is None, reason="FACT_PG_DSN is not set")
@pytest.mark.parametrize(
    ("part", "current"),
    [("username", "session_user"), ("database", "current_database()")],
    ids=["user", "dbname"],
)
def test_a_login_named_in_the_query_is_refused_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, part: str, current: str
) -> None:
    """The driver takes ``user`` and ``dbname`` of the query before the user and the database of
    the URL. So an address that keeps them opens the real database, on a server that asks for no
    password, as in CI."""
    from sqlalchemy.engine import make_url

    real = _ask(str(PG_DSN), f"SELECT {current}")
    query = {IN_THE_QUERY[part]: real, "application_name": "CI"}
    given = make_url(str(PG_DSN)).update_query_dict(query).render_as_string(hide_password=False)
    assert _ask(given, f"SELECT {current}") == real
    url = _refused(given, part)
    assert make_url(url).query["application_name"] == "CI"
    output = _stops_in_one_line(_model(tmp_path, "postgres"), monkeypatch, url)
    assert "nobody_of_this_name" not in output


def test_a_sqlite_path_that_cannot_be_opened_is_said_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"sqlite:///{tmp_path}/no-folder/{SECRET}/shop.db"
    output = _stops_in_one_line(_model(tmp_path, "sqlite"), monkeypatch, url)
    assert SECRET not in output


def test_a_source_without_a_variable_is_named_by_its_id(tmp_path: Path) -> None:
    source = repo.source_of(CHINOOK, "chinook-sqlite").model_copy(update={"dsn_env": None})
    with pytest.raises(AdapterError) as raised:
        SqlAdapter().reflect(source, f"sqlite:///{tmp_path}/no-folder/shop.db")
    assert str(raised.value).startswith("the connection string of source 'chinook-sqlite' ")


@pytest.mark.parametrize("unsupported", [False, True], ids=["driver", "not-implemented"])
@pytest.mark.parametrize("case", ["schemas", "catalogs", "missing-type", "one-table"])
def test_standard_views_do_not_keep_the_dialect_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, unsupported: bool
) -> None:
    import sqlalchemy

    url = f"postgresql://test_role:{SECRET}@host.invalid/shop"
    monkeypatch.setenv(VARIABLE, url)
    kind = NotImplementedError if unsupported else sqlalchemy.exc.SQLAlchemyError

    def cannot_reflect(engine: Any) -> None:
        raise kind(f"cannot inspect {url}")

    table = dict(table_catalog="a", table_schema="s", table_name="t", table_type="BASE TABLE")
    tables = [table]
    if case == "schemas":
        tables.append(dict(table, table_schema="other"))
        message = (
            "'t' is in two schemas (s, other); a snapshot names an object without its schema, "
            "so a source reads one schema: connect as a user that sees one of them"
        )
    elif case == "catalogs":
        tables.append(dict(table, table_catalog="b"))
        message = (
            "the standard views list 2 catalogs ('a', 'b'); a snapshot names an object without "
            "its catalog, so a source reads one catalog: connect with a session that lists "
            "one of them"
        )
    elif case == "missing-type":
        del table["table_type"]
        message = "'table_type'"

    rows = {
        "TABLES": tables,
        "COLUMNS": [_column("t", "id", 1)],
        "TABLE_CONSTRAINTS": [],
        "KEY_COLUMN_USAGE": [],
        "REFERENTIAL_CONSTRAINTS": [],
    }
    monkeypatch.setattr(sqlalchemy, "create_engine", lambda url: _Engine(rows))
    monkeypatch.setattr(sqlalchemy, "inspect", cannot_reflect)
    root = _model(tmp_path, "postgres")
    source = repo.source_of(root, "chinook-sqlite")
    if case == "one-table":
        snap = SqlAdapter().snapshot(source, root)
        assert [(obj.name, obj.object_type) for obj in snap.objects] == [("t", "table")]
        return

    with pytest.raises(KeyError if case == "missing-type" else AdapterError) as raised:
        SqlAdapter().snapshot(source, root)
    assert _chain(raised.value) == [message]
    shown = "".join(traceback.format_exception(raised.value))
    result = runner.invoke(app, [*SNAPSHOT, "--root", str(root)])
    assert result.exit_code == 1
    if case == "missing-type":
        assert isinstance(result.exception, KeyError)
        assert _chain(result.exception) == [message]
        shown += "".join(traceback.format_exception(result.exception))
    else:
        assert isinstance(result.exception, SystemExit)
        assert result.output.splitlines() == [message]
    for part in ("test_role", SECRET, "host.invalid"):
        assert part not in shown and part not in result.output


def test_a_catalog_neither_way_reads_is_said_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dialect cannot reflect and the engine has no standard views: SQLite has none."""
    import sqlalchemy

    def cannot_reflect(engine: Any) -> Any:
        raise NotImplementedError

    monkeypatch.setattr(sqlalchemy, "inspect", cannot_reflect)
    source = repo.source_of(CHINOOK, "chinook-sqlite")
    with pytest.raises(AdapterError) as raised:
        SqlAdapter().reflect(source, f"sqlite:///{tmp_path}/shop.db")
    assert str(raised.value) == (
        "the catalog of source 'chinook-sqlite' could not be read, neither by the dialect "
        "nor from the standard INFORMATION_SCHEMA views"
    )
    assert all("shop.db" not in text for text in _chain(raised.value))


@contextmanager
def _database_of_its_own(dsn: str) -> Iterator[str]:
    """The address of a new database on the server of ``dsn``. It is dropped at the end."""
    from sqlalchemy.engine import make_url

    name = f"fact_not_reached_{uuid.uuid4().hex}"
    # a dbname in the query wins over the database of the URL, so it is taken out
    given = make_url(dsn).difference_update_query(["dbname"])
    url = given.set(database=name).render_as_string(hide_password=False)
    server = engine_of(dsn).execution_options(isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.exec_driver_sql(f"CREATE DATABASE {name}")
    try:
        own = engine_of(url)
        with own.connect() as conn:  # before anything is written: it is not the one of dsn
            assert conn.exec_driver_sql("SELECT current_database()").scalar() == name
        own.dispose()
        yield url
    finally:
        with server.connect() as conn:  # FORCE: also when a connection to it was left open
            conn.exec_driver_sql(f"DROP DATABASE {name} WITH (FORCE)")
        server.dispose()


@pytest.mark.skipif(PG_DSN is None, reason="FACT_PG_DSN is not set")
def test_a_dialect_that_cannot_reflect_still_reads_the_standard_views(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a database of its own: the read takes every schema and stops when two of them hold a
    table of one name, as the schemas of other tests do."""
    import sqlalchemy

    def cannot_reflect(engine: Any) -> Any:
        raise NotImplementedError

    with _database_of_its_own(str(PG_DSN)) as url:
        own = engine_of(url)
        with own.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE public.only_here (id INT PRIMARY KEY)")
        own.dispose()
        monkeypatch.setattr(sqlalchemy, "inspect", cannot_reflect)
        source = repo.source_of(_model(tmp_path, "postgres"), "chinook-sqlite")
        snap = SqlAdapter().reflect(source, url)
        assert "only_here" in [o.name for o in snap.objects]


@pytest.mark.skipif(PG_DSN is None, reason="FACT_PG_DSN is not set")
@pytest.mark.parametrize("path", ["", "nobody_of_this_name"])
def test_a_database_named_in_the_query_is_not_the_one_a_test_makes(path: str) -> None:
    """The driver takes ``dbname`` of the query before the database of the URL. The other
    parameters of the query stay."""
    from sqlalchemy.engine import make_url

    shared = _ask(str(PG_DSN), "SELECT current_database()")
    query = {"dbname": shared, "application_name": "CI"}
    dsn = make_url(str(PG_DSN)).set(database=path).update_query_dict(query)
    given = dsn.render_as_string(hide_password=False)
    assert _ask(given, "SELECT current_database()") == shared
    with _database_of_its_own(given) as url:
        assert _ask(url, "SELECT current_database()") != shared
        assert _ask(url, "SHOW application_name") == "CI"


# -- a warning of the driver about the value -----------------------------------------------

COMMANDS = {
    "probe run": ["probe", "run", "--date", "2026-10-23"],
    "snapshot": ["snapshot"],
    "propose keys": ["propose", "keys"],
    "propose joins": ["propose", "joins"],
    "equivalence run": ["equivalence", "run", "--layer", "customer-purchases"],
}


@pytest.fixture
def seeded(tmp_path: Path) -> tuple[Path, str]:
    import importlib.util as util

    root = _model(tmp_path, "sqlite")
    spec = util.spec_from_file_location("chinook_seed", root / "seed" / "seed.py")
    assert spec is not None and spec.loader is not None
    seed = util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    database = tmp_path / "shop.db"
    seed.load_sqlite(database)
    return root, f"sqlite:///{database}?{SECRET}=1"


@pytest.mark.parametrize("command", COMMANDS)
def test_a_warning_of_the_driver_is_said_once_and_not_printed(
    seeded: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    root, url = seeded
    monkeypatch.setenv(VARIABLE, url)
    with warnings.catch_warnings(record=True) as printed:
        warnings.simplefilter("always")
        result = runner.invoke(
            app, [*COMMANDS[command], "--root", str(root), "--source", "chinook-sqlite"]
        )
    assert result.exit_code == 0, result.output
    assert [w for w in printed if SECRET in str(w.message)] == []  # it names the parameter
    assert result.stderr.splitlines() == [WARNED]  # once, and nothing else
    assert SECRET not in result.output


def test_a_warning_turned_into_an_error_does_not_stop_the_check(
    seeded: tuple[Path, str],
) -> None:
    _, url = seeded
    source = repo.source_of(CHINOOK, "chinook-sqlite")
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # as PYTHONWARNINGS=error does
        assert connection(source, {VARIABLE: url}) == url


def test_a_connection_string_without_a_warning_prints_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = repo.source_of(CHINOOK, "chinook-sqlite")
    connection(source, {VARIABLE: f"sqlite:///{tmp_path}/shop.db"})
    assert capsys.readouterr().err == ""
