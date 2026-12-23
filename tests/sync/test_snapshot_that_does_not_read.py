"""A snapshot file that does not read: ``fact sync`` and ``fact draft`` name the file."""

import shutil
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from factmodel import repo
from factmodel.cli import app

CHINOOK = Path(__file__).parents[2] / "examples" / "chinook"
SOURCE = "chinook-sqlite"
GOOD = f"{SOURCE}@2026-10-23.yaml"
LATER = f"{SOURCE}@2026-12-23.yaml"
COMMANDS = (["sync", "--source", SOURCE], ["draft", "--source", SOURCE])


@pytest.fixture
def root(tmp_path: Path) -> Path:
    shutil.copytree(CHINOOK, tmp_path / "model")
    return tmp_path / "model"


def _later(root: Path, old: str, new: str, name: str = LATER) -> Path:
    """A second snapshot file of the source: the first with one passage replaced."""
    folder = root / "sources" / "snapshots"
    text = (folder / GOOD).read_text(encoding="utf-8")
    assert old in text
    path = folder / name
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return path


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _run(root: Path, command: list[str]) -> Result:
    return CliRunner().invoke(app, [*command, "--root", str(root)])


def _stopped(result: Result, name: str) -> list[str]:
    """The lines of a run that stopped on the file ``name``: exit 1, no traceback, nothing on
    stdout, and no line of the validation library."""
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit), result.output
    assert result.stdout == ""
    lines = result.stderr.splitlines()
    assert lines and all(line.startswith(f"the snapshot {name} does not read: ") for line in lines)
    for word in ("pydantic", "https://", "validation error", "input_value", "Traceback"):
        assert word not in result.stderr
    return lines


@pytest.mark.parametrize("command", COMMANDS)
def test_the_file_is_named_and_nothing_is_written(root: Path, command: list[str]) -> None:
    _later(root, "pin: sqlite:chinook@2026-10-23", "pin: P-NEW")
    before = _tree(root)
    lines = _stopped(_run(root, command), LATER)
    assert lines == [
        f"the snapshot {LATER} does not read: pin: 'P-NEW': "
        r"String should match pattern '^\S.*@\S+$'"
    ]
    assert _tree(root) == before


def test_sync_names_the_previous_file_when_that_one_does_not_read(root: Path) -> None:
    earlier = f"{SOURCE}@2026-09-01.yaml"
    _later(root, "pin: sqlite:chinook@2026-10-23", "pin: P-OLD", earlier)
    before = _tree(root)
    lines = _stopped(_run(root, COMMANDS[0]), earlier)
    assert len(lines) == 1 and "'P-OLD'" in lines[0]
    assert _tree(root) == before
    # the latest file reads, and fact draft reads no other
    assert _run(root, COMMANDS[1]).exit_code == 0


@pytest.mark.parametrize("command", COMMANDS)
def test_each_error_has_its_line(root: Path, command: list[str]) -> None:
    path = _later(root, "pin: sqlite:chinook@2026-10-23", "pin: P-NEW")
    text = path.read_text(encoding="utf-8")
    assert "\nengine: sqlite\n" in text
    path.write_text(text.replace("\nengine: sqlite\n", "\n", 1), encoding="utf-8")
    lines = _stopped(_run(root, command), LATER)
    assert len(lines) == 2
    assert any(": engine: Field required" in line for line in lines)
    assert any(": pin: 'P-NEW': " in line for line in lines)


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("text", ["kind: [snapshot\n", "- kind: snapshot\n", "", "kind: entity\n"])
def test_a_file_that_is_no_snapshot_at_all(root: Path, command: list[str], text: str) -> None:
    (root / "sources" / "snapshots" / LATER).write_text(text, encoding="utf-8")
    before = _tree(root)
    _stopped(_run(root, command), LATER)
    assert _tree(root) == before


@pytest.mark.parametrize("command", COMMANDS)
def test_a_file_that_is_not_text(root: Path, command: list[str]) -> None:
    (root / "sources" / "snapshots" / LATER).write_bytes(b"\xff\xfekind: snapshot\n")
    before = _tree(root)
    lines = _stopped(_run(root, command), LATER)
    assert lines == [f"the snapshot {LATER} does not read: the file is not UTF-8 text"]
    assert _tree(root) == before


def test_broken_yaml_says_where(root: Path) -> None:
    path = root / "sources" / "snapshots" / LATER
    path.write_text("kind: snapshot\nobjects: [a\n", encoding="utf-8")
    with pytest.raises(repo.RepoError) as raised:
        repo.read_snapshot(path)
    said = str(raised.value)
    assert said.startswith(f"the snapshot {LATER} does not read: line ")
    assert "(fix: " in said and str(root) not in said


def test_draft_names_the_file_given_with_snapshot(root: Path, tmp_path: Path) -> None:
    given = tmp_path / "elsewhere.yaml"
    shutil.move(_later(root, "pin: sqlite:chinook@2026-10-23", "pin: P-NEW"), given)
    before = _tree(root)
    result = _run(root, [*COMMANDS[1], "--snapshot", str(given)])
    assert len(_stopped(result, "elsewhere.yaml")) == 1
    assert _tree(root) == before


@pytest.mark.parametrize("command", COMMANDS)
def test_a_snapshot_that_reads_runs_as_before(root: Path, command: list[str]) -> None:
    assert repo.read_snapshot(root / "sources" / "snapshots" / GOOD).pin is not None
    result = _run(root, command)
    assert result.exit_code == 0 and result.stderr == ""
