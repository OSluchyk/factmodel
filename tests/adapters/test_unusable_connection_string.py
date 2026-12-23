"""A connection string no engine can be made from is named in one line.

``fact probe run``, ``fact snapshot``, ``fact propose`` and ``fact equivalence run`` ended
with a Python traceback when the environment variable of a source held a connection string
whose driver is not installed, or text that is no URL. Now each ends with one line that names
the variable and the cause, returns 1 and writes nothing. No part of the value is printed: it
may hold a password.
"""

import importlib.util
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel import repo
from factmodel.adapters.base import AdapterError
from factmodel.adapters.sql import connection
from factmodel.cli import app

runner = CliRunner()
CHINOOK = Path(__file__).resolve().parents[2] / "examples" / "chinook"
VARIABLE = "FACT_DSN_CHINOOK_SQLITE"
SECRET = "hunter2secret"

NO_DRIVER = (
    f"environment variable {VARIABLE} names a driver that is not installed "
    "(Python module MySQLdb): install it, or name a driver that is installed"
)
NO_URL = (
    f"environment variable {VARIABLE} does not hold a connection string: expected a URL "
    "such as postgresql://user@host/database"
)
NO_ENGINE = (
    f"environment variable {VARIABLE} names an engine that no installed driver serves: "
    "install the driver of the engine, or correct the part before ://"
)
NO_PORT = f"environment variable {VARIABLE} holds a connection string no engine can be made from"

VALUES = {
    "driver not installed": (f"mysql://reader:{SECRET}@localhost/shop", NO_DRIVER),
    "no url": (f"not a url {SECRET}", NO_URL),
    "blank": (" ", NO_URL),
    "unknown engine": (f"nosuchengine://reader:{SECRET}@localhost/shop", NO_ENGINE),
    "port that is no number": (f"postgresql://reader:{SECRET}@localhost:port/shop", NO_PORT),
}
COMMANDS = {
    "probe run": ["probe", "run", "--date", "2026-10-23"],
    "snapshot": ["snapshot"],
    "propose keys": ["propose", "keys"],
    "propose joins": ["propose", "joins"],
    "equivalence run": ["equivalence", "run", "--layer", "customer-purchases"],
}


def _files(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.fixture
def chinook(tmp_path: Path) -> Path:
    root = tmp_path / "chinook"
    shutil.copytree(CHINOOK, root)
    return root


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("value", VALUES)
def test_the_command_names_the_variable_and_the_cause(
    chinook: Path, monkeypatch: pytest.MonkeyPatch, command: str, value: str
) -> None:
    text, line = VALUES[value]
    if value == "driver not installed" and importlib.util.find_spec("MySQLdb"):
        pytest.skip("the MySQLdb driver is installed")
    monkeypatch.setenv(VARIABLE, text)
    before = _files(chinook)
    result = runner.invoke(
        app, [*COMMANDS[command], "--root", str(chinook), "--source", "chinook-sqlite"]
    )
    assert isinstance(result.exception, SystemExit)  # not an error that escaped the command
    assert result.exit_code == 1
    assert result.output.splitlines() == [line]
    assert _files(chinook) == before


@pytest.mark.parametrize("value", VALUES)
def test_no_part_of_the_value_is_kept_in_the_error(value: str) -> None:
    text, _ = VALUES[value]
    if value == "driver not installed" and importlib.util.find_spec("MySQLdb"):
        pytest.skip("the MySQLdb driver is installed")
    source = repo.source_of(CHINOOK, "chinook-sqlite")
    with pytest.raises(AdapterError) as raised:
        connection(source, {VARIABLE: text})
    error: BaseException | None = raised.value
    while error is not None:  # the error a message is made from may quote the value
        assert SECRET not in str(error)
        assert "reader" not in str(error) and "localhost" not in str(error)
        error = error.__cause__ or error.__context__


def test_a_connection_string_that_can_be_used_is_returned_as_it_is(tmp_path: Path) -> None:
    source = repo.source_of(CHINOOK, "chinook-sqlite")
    url = f"sqlite:///{tmp_path}/shop.db"
    assert connection(source, {VARIABLE: url}) == url
    assert not (tmp_path / "shop.db").exists()  # the check opens no connection


def test_a_variable_that_is_not_set_is_said_as_before() -> None:
    source = repo.source_of(CHINOOK, "chinook-sqlite")
    with pytest.raises(AdapterError, match=f"^environment variable {VARIABLE} is not set$"):
        connection(source, {})
