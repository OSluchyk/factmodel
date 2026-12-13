"""A dialect sqlglot does not know is one line from every command that reads the dialect of a
source, and never a traceback or a dialect passed over."""

import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.adapters.base import AdapterError, UnknownDialect, dialect_for
from factmodel.cli import app

CHINOOK = Path(__file__).resolve().parents[2] / "examples" / "chinook"
SAID = "dialect 'nope' is not one sqlglot knows; set dialect on the source to one it does"
LAYER = ["--layer", "customer-purchases"]
MEASURED = ["--source", "chinook-sqlite", "--environment", "dev", "--data-quality", "unknown"]
COMMANDS = {
    "snapshot": ["snapshot", "--source", "chinook-ddl"],
    "probe generate": ["probe", "generate"],
    "probe run": ["probe", "run", "--source", "chinook-sqlite"],
    "equivalence run": ["equivalence", "run", *LAYER, "--source", "chinook-sqlite"],
    "propose keys": ["propose", "keys", *MEASURED],
    "propose joins": ["propose", "joins", *MEASURED],
    "export ossie": ["export", *LAYER, "--target", "ossie", "--out", "out"],
}


@pytest.mark.parametrize("command", COMMANDS)
def test_every_command_that_reads_the_dialect_of_a_source_says_so_in_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    root = tmp_path / "examples" / "chinook"
    shutil.copytree(CHINOOK, root)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.chdir(tmp_path)
    for path in (root / "sources").glob("*.yaml"):
        path.write_text(path.read_text(encoding="utf-8") + "dialect: nope\n", encoding="utf-8")
    monkeypatch.setenv("FACT_DSN_CHINOOK_SQLITE", "sqlite://")
    result = CliRunner().invoke(app, [*COMMANDS[command], "--root", str(root)])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert result.output.splitlines() == [SAID]


def test_a_dialect_is_known_or_refused_where_it_is_looked_up() -> None:
    assert dialect_for("postgres") == "postgres"
    assert dialect_for("postgres", "tsql") == "tsql"
    with pytest.raises(UnknownDialect) as raised:
        dialect_for("postgres", "nope")
    assert str(raised.value) == SAID
    # an engine with no default is another matter: some commands pass such a source over
    with pytest.raises(AdapterError) as other:
        dialect_for("teradata")
    assert not isinstance(other.value, UnknownDialect)
