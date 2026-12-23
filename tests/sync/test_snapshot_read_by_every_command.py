"""Every command that reads a snapshot file says the same line for a file it cannot read.

``fact sync``, ``fact draft``, ``fact propose keys``, ``fact propose joins`` and
``fact sync --against`` read a snapshot with ``repo.read_snapshot``. Whatever is wrong with the
file, each line of the answer names it and stays one line of a bounded length.
"""

import shutil
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from factmodel import repo
from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import YamlLoadError, loads

CHINOOK = Path(__file__).parents[2] / "examples" / "chinook"
SOURCE = "chinook-sqlite"
GOOD = f"{SOURCE}@2026-10-23.yaml"
LATER = f"{SOURCE}@2026-12-23.yaml"
PIN = "pin: sqlite:chinook@2026-10-23"
# the command and the exit code it has for a snapshot that does not read
COMMANDS = {
    "sync": (["sync", "--source", SOURCE], 1),
    "draft": (["draft", "--source", SOURCE], 1),
    "propose keys": (["propose", "keys", "--source", SOURCE], 1),
    "propose joins": (["propose", "joins", "--source", SOURCE], 1),
    "sync --against": (["sync", "--source", SOURCE, "--against", "chinook-ddl"], 2),
}
EVERY = pytest.mark.parametrize("command", list(COMMANDS))
TAKES_A_FILE = pytest.mark.parametrize("command", ["draft", "propose keys", "propose joins"])
DEPTH = 3000


@pytest.fixture
def root(tmp_path: Path) -> Path:
    shutil.copytree(CHINOOK, tmp_path / "model")
    return tmp_path / "model"


def _later(root: Path, old: str, new: str) -> Path:
    """A second snapshot file of the source: the first with one passage replaced."""
    folder = root / "sources" / "snapshots"
    text = (folder / GOOD).read_text(encoding="utf-8")
    assert old in text
    path = folder / LATER
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return path


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _stopped(root: Path, command: str, name: str = LATER, *more: str) -> list[str]:
    """The lines of a run that stopped on the file ``name``: the command's exit code, no
    traceback, nothing on stdout, nothing written, every line names the file, and no line of
    the validation library or of Python."""
    arguments, code = COMMANDS[command]
    before = _tree(root)
    result: Result = CliRunner().invoke(app, [*arguments, *more, "--root", str(root)])
    assert isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == code, result.output
    assert result.stdout == ""
    assert _tree(root) == before
    lines = result.stderr.splitlines()
    assert lines and all(line.startswith(f"the snapshot {name} does not read: ") for line in lines)
    for word in ("pydantic", "https://", "validation error", "input_value", "Traceback", "codec"):
        assert word not in result.stderr
    return lines


@EVERY
def test_a_file_that_does_not_fit_the_schema(root: Path, command: str) -> None:
    _later(root, PIN, "pin: P-NEW")
    assert _stopped(root, command) == [
        f"the snapshot {LATER} does not read: pin: 'P-NEW': "
        r"String should match pattern '^\S.*@\S+$'"
    ]


@EVERY
def test_each_error_has_its_line(root: Path, command: str) -> None:
    path = _later(root, PIN, "pin: P-NEW")
    text = path.read_text(encoding="utf-8")
    assert "\nengine: sqlite\n" in text
    path.write_text(text.replace("\nengine: sqlite\n", "\n", 1), encoding="utf-8")
    lines = _stopped(root, command)
    assert len(lines) == 2
    assert any(": engine: Field required" in line for line in lines)


@EVERY
def test_a_file_that_is_not_text(root: Path, command: str) -> None:
    (root / "sources" / "snapshots" / LATER).write_bytes(b"\xff\xfekind: snapshot\n")
    assert _stopped(root, command) == [
        f"the snapshot {LATER} does not read: the file is not UTF-8 text"
    ]


@EVERY
def test_a_folder_in_the_place_of_the_file(root: Path, command: str) -> None:
    (root / "sources" / "snapshots" / LATER).mkdir()
    assert _stopped(root, command) == [
        f"the snapshot {LATER} does not read: it is a folder, not a file"
    ]


@TAKES_A_FILE
def test_a_file_that_is_not_there(root: Path, tmp_path: Path, command: str) -> None:
    given = tmp_path / "nowhere.yaml"
    assert _stopped(root, command, "nowhere.yaml", "--snapshot", str(given)) == [
        "the snapshot nowhere.yaml does not read: there is no such file"
    ]


def test_a_file_that_cannot_be_opened_for_another_reason(root: Path, monkeypatch: object) -> None:
    path = root / "sources" / "snapshots" / GOOD

    def refuse(self: Path, *args: object, **kwargs: object) -> str:
        raise PermissionError(13, "Permission denied", str(self))

    assert isinstance(monkeypatch, pytest.MonkeyPatch)
    monkeypatch.setattr(Path, "read_text", refuse)
    with pytest.raises(repo.RepoError) as raised:
        repo.read_snapshot(path)
    assert str(raised.value) == (
        f"the snapshot {GOOD} does not read: the file cannot be opened (Permission denied)"
    )


@EVERY
def test_a_yaml_message_of_two_lines_is_one_line(root: Path, command: str) -> None:
    """The YAML library breaks its message for a character it refuses in two."""
    (root / "sources" / "snapshots" / LATER).write_bytes(b"kind: snapshot\0\n")
    lines = _stopped(root, command)
    assert len(lines) == 1
    assert "unacceptable character #x0000" in lines[0] and "position 14" in lines[0]
    assert lines[0].endswith("(fix: check the file is valid YAML)")


@EVERY
def test_a_long_value_is_cut_to_a_stated_length(root: Path, command: str) -> None:
    _later(root, PIN, "pin: " + "x" * 20_000)
    (line,) = _stopped(root, command)
    assert line == (
        f"the snapshot {LATER} does not read: pin: '{'x' * (repo.SHOWN - 1)}... "
        f"(20,002 characters, the first {repo.SHOWN} shown): "
        r"String should match pattern '^\S.*@\S+$'"
    )


@EVERY
@pytest.mark.parametrize("written", ["0x" + "f" * 5_000, "0o" + "7" * 6_000, "-0x" + "f" * 5_000])
def test_a_whole_number_too_long_for_python_to_write(
    root: Path, command: str, written: str
) -> None:
    """Python refuses to write a whole number of more than 4,300 decimal digits; the YAML reader
    takes one written in hexadecimal or octal, and the schema refuses it as a pin."""
    _later(root, PIN, f"pin: {written}")
    (line,) = _stopped(root, command)
    sign = "-" if written.startswith("-") else ""
    assert line.startswith(f"the snapshot {LATER} does not read: pin: {sign}0x")
    assert f"characters, the first {repo.SHOWN} shown): Input should be a valid string" in line
    assert len(line) < 300


def test_a_whole_number_is_printed_as_written_up_to_the_limit() -> None:
    assert repo._shown(2**256 - 1) == str(2**256 - 1)
    assert repo._shown(True) == "True"
    assert repo._shown(2**256) == "0x1" + "0" * 64


@EVERY
def test_a_value_as_long_as_the_limit_is_printed_whole(root: Path, command: str) -> None:
    value = "x" * (repo.SHOWN - 2)
    _later(root, PIN, f"pin: {value}")
    (line,) = _stopped(root, command)
    assert f": pin: '{value}': " in line and "characters" not in line


@EVERY
def test_a_long_key_the_schema_does_not_know_is_cut(root: Path, command: str) -> None:
    # a key of more than 1,024 characters is written in the explicit form
    _later(root, PIN, f"{PIN}\n? {'k' * 5_000}\n: 1")
    (line,) = _stopped(root, command)
    assert f"(5,002 characters, the first {repo.SHOWN} shown)" in line
    assert len(line) < 400


@EVERY
def test_a_key_with_a_line_break_stays_on_its_line(root: Path, command: str) -> None:
    _later(root, PIN, f'{PIN}\n"a\\nthe snapshot other.yaml reads": 1')
    (line,) = _stopped(root, command)
    assert r"'a\nthe snapshot other.yaml reads'" in line


@EVERY
def test_a_message_that_quotes_a_long_value_is_cut(root: Path, command: str) -> None:
    """A message of the model's own checks quotes the value it refuses."""
    _later(root, "type_class: integer", "type_class: " + "y" * 20_000)
    lines = _stopped(root, command)
    assert lines and all(len(line) < 600 for line in lines)
    assert any(f"the first {repo.SAID} shown)" in line for line in lines)


@EVERY
def test_a_file_that_nests_too_deep(root: Path, command: str) -> None:
    deep = "[" * DEPTH + "]" * DEPTH
    (root / "sources" / "snapshots" / LATER).write_text(f"objects: {deep}\n", encoding="utf-8")
    assert _stopped(root, command) == [
        f"the snapshot {LATER} does not read: line 1, column 1: the file nests too deep to read "
        "(fix: write it with fewer levels of nesting)"
    ]


@pytest.mark.parametrize(
    "text",
    [
        "x: " + "[" * DEPTH + "]" * DEPTH,
        "x: " + "{a: " * DEPTH + "1" + "}" * DEPTH,
        "x:\n" + "".join(" " * level + "-\n" for level in range(DEPTH)),
    ],
    ids=["flow list", "flow map", "block list"],
)
def test_the_loader_says_a_deep_file_as_a_yaml_error(text: str) -> None:
    with pytest.raises(YamlLoadError) as raised:
        loads(text, "deep.yaml")
    assert raised.value.file == "deep.yaml"
    assert raised.value.message == "the file nests too deep to read"


def test_the_loader_reads_a_file_that_nests_as_models_do() -> None:
    assert loads("x: " + "[" * 40 + "]" * 40).data["x"][0][0] is not None


def test_the_gate_names_a_model_file_that_nests_too_deep(root: Path) -> None:
    path = root / "physical" / "entities" / "invoice.yaml"
    deep = "[" * DEPTH + "]" * DEPTH
    path.write_text(
        path.read_text(encoding="utf-8") + f"extensions: {{x: {deep}}}\n", encoding="utf-8"
    )
    result = CliRunner().invoke(app, ["check", "--root", str(root)])
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit), result.output
    assert "Traceback" not in result.output
    assert (
        "physical/entities/invoice.yaml:1:1: the file nests too deep to read [yaml] "
        "(fix: write it with fewer levels of nesting)"
    ) in result.output
    report = run_gate(root)
    assert report.failed[0] == "yaml"


@EVERY
def test_a_snapshot_that_reads_is_read_as_before(root: Path, command: str) -> None:
    arguments, _ = COMMANDS[command]
    if command.startswith("propose"):
        # the commands go on to the database; the snapshot itself was read
        assert repo.read_snapshot(root / "sources" / "snapshots" / GOOD).pin is not None
        return
    result = CliRunner().invoke(app, [*arguments, "--root", str(root)])
    assert "does not read" not in result.output
    if command == "sync --against":
        # both files were read: the comparison stops on the second, which names no pin
        assert result.exit_code == 2 and "chinook-ddl@2026-10-23.yaml has no pin" in result.stderr
        return
    assert result.exit_code == 0
