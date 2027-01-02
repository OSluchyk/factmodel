"""``fact probe intake`` names a results file that cannot be opened, and writes nothing."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from tests.probes.helpers import build_model, deny

runner = CliRunner()


@pytest.fixture(scope="module")
def model(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A small model with its probes and no result."""
    root = build_model(tmp_path_factory.mktemp("not-opened"))
    assert runner.invoke(app, ["probe", "generate", "--root", str(root)]).exit_code == 0
    return root


def _files(root: Path) -> dict[Path, bytes]:
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _refused(model: Path, given: str, reason: str) -> None:
    before = _files(model)
    done = runner.invoke(app, ["probe", "intake", "--root", str(model), given])
    assert isinstance(done.exception, SystemExit), repr(done.exception)
    assert done.exit_code == 1
    assert done.stdout == ""
    assert done.stderr == f"{given}: the results file cannot be opened ({reason})\n"
    assert _files(model) == before


def test_no_file_of_that_name(model: Path, tmp_path: Path) -> None:
    _refused(model, str(tmp_path / "none.jsonl"), "No such file or directory")


def test_a_folder(model: Path, tmp_path: Path) -> None:
    _refused(model, str(tmp_path), "Is a directory")


def test_a_link_to_a_file_that_does_not_exist(model: Path, tmp_path: Path) -> None:
    link = tmp_path / "r.jsonl"
    link.symlink_to(tmp_path / "gone.jsonl")
    _refused(model, str(link), "No such file or directory")


def test_a_path_below_a_file(model: Path, tmp_path: Path) -> None:
    file = tmp_path / "r.jsonl"
    file.write_bytes(b"{}\n")
    _refused(model, str(file / "x.jsonl"), "Not a directory")


def test_a_path_below_a_folder_that_the_user_may_not_enter(
    model: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deny(monkeypatch, tmp_path / "closed")
    _refused(model, str(tmp_path / "closed" / "x.jsonl"), "Permission denied")


@pytest.mark.parametrize("kind", ["file", "folder"])
def test_a_path_without_read_permission_is_a_wrong_argument(
    model: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The command line refuses it before the command starts."""
    given = tmp_path / "r.jsonl"
    given.mkdir() if kind == "folder" else given.write_bytes(b"{}\n")
    deny(monkeypatch, given)
    before = _files(model)
    done = runner.invoke(app, ["probe", "intake", "--root", str(model), str(given)])
    assert (done.exit_code, done.stdout) == (2, "")
    assert "Usage: " in done.stderr
    assert "cannot be opened" not in done.stderr
    assert _files(model) == before


def test_the_file_is_named_by_the_path_as_given(
    model: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _refused(model, "none.jsonl", "No such file or directory")
    _refused(model, ".", "Is a directory")
    _refused(model, "Traceback\nx.jsonl", "No such file or directory")
