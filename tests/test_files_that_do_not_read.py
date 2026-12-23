"""Files that do not read, named by every command: text that is not UTF-8, a whole number too
long for Python, a snapshot with many errors, and a snapshot file of the day that
``fact snapshot`` cannot compare.

Python refuses to turn a whole number of more than 4,300 decimal digits into text, or such text
into a number. The YAML loader says both as a YAML error that carries the file, so the gate
prints a finding of the ``yaml`` stage and a snapshot command prints its one line.
"""

import shutil
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from factmodel import repo
from factmodel.cli import app
from factmodel.io.yaml_strict import YamlLoadError, load, loads
from factmodel.model.types import Snapshot

CHINOOK = Path(__file__).parents[1] / "examples" / "chinook"
SOURCE = "chinook-sqlite"
GOOD = f"{SOURCE}@2026-10-23.yaml"
LATER = f"{SOURCE}@2026-12-23.yaml"
ENTITY = "physical/entities/invoice.yaml"
# the command and the exit code it has for a snapshot that does not read
SNAPSHOT_READERS = {
    "sync": (["sync", "--source", SOURCE], 1),
    "draft": (["draft", "--source", SOURCE], 1),
    "propose keys": (["propose", "keys", "--source", SOURCE], 1),
    "propose joins": (["propose", "joins", "--source", SOURCE], 1),
    "sync --against": (["sync", "--source", SOURCE, "--against", "chinook-ddl"], 2),
}
EVERY_READER = pytest.mark.parametrize("command", list(SNAPSHOT_READERS))
# commands that load the model, beside the gate
MODEL_READERS = (
    ["status"],
    ["sync", "--source", SOURCE],
    ["draft", "--source", SOURCE],
    ["lookup", "--entity", "customer"],
    ["lookup", "--entity", "invoice"],
    ["lookup", "--layer", "customer-purchases"],
)
LONG = "a whole number of more than 4,300 digits cannot be read"
# a decimal number is refused by the parser, a key by the conversion of the key to text
TOO_LONG = {
    "decimal value": "extensions: {a: " + "9" * 5_000 + "}\n",
    "negative decimal value": "extensions: {a: -" + "9" * 5_000 + "}\n",
    "decimal key": "? " + "9" * 5_000 + "\n: x\n",
    "hexadecimal key": "? 0x" + "f" * 5_000 + "\n: x\n",
    "octal key": "? 0o" + "7" * 6_000 + "\n: x\n",
}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    shutil.copytree(CHINOOK, tmp_path / "model")
    return tmp_path / "model"


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _run(root: Path, *command: str) -> Result:
    return CliRunner().invoke(app, [*command, "--root", str(root)])


def _no_traceback(result: Result) -> None:
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    for word in ("Traceback", "codec can't decode", "set_int_max_str_digits"):
        assert word not in result.output


def _append(root: Path, name: str, more: bytes) -> None:
    path = root / name
    path.write_bytes(path.read_bytes() + more)


def _snapshot(root: Path, more: str = "", without: str = "") -> Path:
    """A second snapshot file of the source: the first, less one line, with text added."""
    folder = root / "sources" / "snapshots"
    lines = (folder / GOOD).read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if not (without and line.startswith(without))]
    path = folder / LATER
    path.write_text("".join(kept) + more, encoding="utf-8")
    return path


def _stopped(root: Path, command: str) -> list[str]:
    """The lines of a snapshot command that stopped on the later file: its exit code, no
    traceback, nothing on stdout, nothing written, and every line names the file."""
    arguments, code = SNAPSHOT_READERS[command]
    before = _tree(root)
    result = _run(root, *arguments)
    _no_traceback(result)
    assert result.exit_code == code, result.output
    assert result.stdout == ""
    assert _tree(root) == before
    lines = result.stderr.splitlines()
    assert lines and all(line.startswith(f"the snapshot {LATER} does not read: ") for line in lines)
    return lines


# a model file that is not UTF-8 text


def test_the_gate_names_a_model_file_that_is_not_utf8(root: Path) -> None:
    _append(root, ENTITY, b"\xff\xfe")
    result = _run(root, "check")
    _no_traceback(result)
    assert result.exit_code == 1
    line = (
        f"      {ENTITY}:1:1: the file is not UTF-8 text [yaml] (fix: save the file as UTF-8 text)"
    )
    out = result.stdout.splitlines()
    assert out[out.index("FAIL  yaml (1)") + 1] == line
    assert out[-1] == "gate: fail"
    # the yaml stage says it, so registers has no line for the same file
    assert not [line for line in out if line.lstrip().startswith("not checked:")]


@pytest.mark.parametrize("name", ["notes/a.yaml", "docs/m.yml"])
def test_the_gate_names_any_yaml_file_it_reads_that_is_not_utf8(root: Path, name: str) -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_bytes(b"a: \xff\n")
    result = _run(root, "check")
    _no_traceback(result)
    assert result.exit_code == 1
    assert f"      {name}:1:1: the file is not UTF-8 text [yaml]" in result.stdout


def test_the_gate_names_a_corpus_file_of_a_reviewed_layer_that_is_not_utf8(root: Path) -> None:
    corpus = sorted((root / "semantic" / "customer-purchases" / "corpus").glob("*.yaml"))[0]
    name = corpus.relative_to(root).as_posix()
    _append(root, name, b"\xff")
    result = _run(root, "check")
    _no_traceback(result)
    assert result.exit_code == 1
    out = result.stdout.splitlines()
    finding = out[out.index("FAIL  layers (1)") + 1]
    assert corpus.name in finding and "the file is not UTF-8 text" in finding
    # the registers stage says the same of the file in the same words
    assert (
        f"      not checked: {name}: that every register ID named in the file is an entry "
        "(the file is not UTF-8 text)"
    ) in out


def _stops_on_the_model_file(root: Path, command: list[str], what: str) -> None:
    """The command stops on the entity file: one line that names it, exit 1, nothing written."""
    before = _tree(root)
    result = _run(root, *command)
    _no_traceback(result)
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    (line,) = result.stderr.splitlines()
    assert line.startswith(f"the model file {ENTITY} does not read: line ")
    assert f": {what} (fix: " in line and line.endswith("run fact check after the fix")
    assert len(line) < 300
    assert _tree(root) == before


@pytest.mark.parametrize("command", MODEL_READERS, ids=" ".join)
def test_a_command_that_loads_the_model_stops_on_a_file_that_is_not_utf8(
    root: Path, command: list[str]
) -> None:
    _append(root, ENTITY, b"\xff\xfe")
    _stops_on_the_model_file(root, command, "the file is not UTF-8 text")


@pytest.mark.parametrize(
    "command",
    [["status"], ["sync", "--source", SOURCE], ["draft", "--source", SOURCE]],
    ids=" ".join,
)
def test_a_file_with_a_yaml_error_is_treated_as_before(root: Path, command: list[str]) -> None:
    # what these commands do with a model file that has a YAML error is not decided here
    _append(root, ENTITY, b": : [\n")
    result = _run(root, *command)
    assert result.exit_code == 0 and "does not read" not in result.output


def test_every_file_that_does_not_read_has_its_line(root: Path) -> None:
    _append(root, ENTITY, b"\xff")
    _append(root, "physical/entities/customer.yaml", TOO_LONG["decimal value"].encode())
    result = _run(root, "status")
    assert result.exit_code == 1
    first, second = result.stderr.splitlines()
    assert first.startswith("the model file physical/entities/customer.yaml does not read: ")
    assert second.startswith(f"the model file {ENTITY} does not read: ")


def test_the_loader_says_a_file_that_is_not_utf8_as_a_yaml_error(tmp_path: Path) -> None:
    path = tmp_path / "a.yaml"
    path.write_bytes(b"a: 1\nb: \xff\n")
    with pytest.raises(YamlLoadError) as caught:
        load(path)
    error = caught.value
    assert (error.file, error.line, error.column) == (str(path), 1, 1)
    assert error.message == "the file is not UTF-8 text"


# a whole number too long for Python


@pytest.mark.parametrize("form", list(TOO_LONG))
def test_the_loader_says_a_number_too_long_as_a_yaml_error(form: str) -> None:
    with pytest.raises(YamlLoadError) as caught:
        loads("a: 1\nb: 2\n" + TOO_LONG[form], "m.yaml")
    error = caught.value
    assert (error.file, error.line, error.message) == ("m.yaml", 3, LONG)
    assert len(str(error)) < 300


def test_the_loader_reads_numbers_python_can_write() -> None:
    doc = loads(f"a: {'9' * 4_300}\nb: 0x{'f' * 5_000}\n? 0x{'f' * 64}\n: x\n")
    assert doc.data["a"] == int("9" * 4_300)
    assert doc.data["b"] == int("f" * 5_000, 16)
    assert doc.data[str(int("f" * 64, 16))] == "x"


def test_a_long_run_of_digits_in_text_is_not_a_number() -> None:
    assert loads(f"a: '{'9' * 5_000}'\n").data == {"a": "9" * 5_000}


@pytest.mark.parametrize("form", list(TOO_LONG))
def test_the_gate_names_a_model_file_with_a_number_too_long(root: Path, form: str) -> None:
    at = len((root / ENTITY).read_text(encoding="utf-8").splitlines()) + 1
    _append(root, ENTITY, TOO_LONG[form].encode())
    result = _run(root, "check")
    _no_traceback(result)
    assert result.exit_code == 1
    out = result.stdout.splitlines()
    found = out[out.index("FAIL  yaml (1)") + 1]
    assert found.startswith(f"      {ENTITY}:{at}:") and f": {LONG} [yaml] (fix: " in found
    assert len(found) < 300


@pytest.mark.parametrize("command", MODEL_READERS, ids=" ".join)
@pytest.mark.parametrize("form", ["decimal value", "hexadecimal key"])
def test_a_command_that_loads_the_model_stops_on_a_number_too_long(
    root: Path, command: list[str], form: str
) -> None:
    _append(root, ENTITY, TOO_LONG[form].encode())
    _stops_on_the_model_file(root, command, LONG)


@EVERY_READER
@pytest.mark.parametrize("form", ["decimal value", "decimal key", "hexadecimal key"])
def test_a_snapshot_with_a_number_too_long_is_named(root: Path, command: str, form: str) -> None:
    more = TOO_LONG[form].replace("extensions: {a: ", "pin: ").replace("}", "")
    path = _snapshot(root, more, without="pin:")
    at = len(path.read_text(encoding="utf-8").splitlines()) - more.count("\n") + 1
    (line,) = _stopped(root, command)
    assert line.startswith(f"the snapshot {LATER} does not read: line {at}, column ")
    assert f": {LONG} (fix: " in line and len(line) < 300


# a snapshot with many errors


def _objects(root: Path, count: int) -> None:
    folder = root / "sources" / "snapshots"
    head = (folder / GOOD).read_text(encoding="utf-8").partition("objects:")[0]
    (folder / LATER).write_text(head + "objects:\n" + "- {nam: x}\n" * count, encoding="utf-8")


@EVERY_READER
def test_a_snapshot_with_many_errors_prints_a_stated_number_of_lines(
    root: Path, command: str
) -> None:
    _objects(root, 500)  # four errors for each object
    lines = _stopped(root, command)
    assert len(lines) == repo.LINES + 1
    assert lines[0].endswith("objects.0.name: Field required")
    assert lines[-1] == (
        f"the snapshot {LATER} does not read: 1,980 more errors in this file, not shown "
        f"(the first {repo.LINES} are above)"
    )


def test_a_snapshot_with_as_many_errors_as_the_limit_prints_them_all(root: Path) -> None:
    _objects(root, repo.LINES // 4)
    lines = _stopped(root, "sync")
    assert len(lines) == repo.LINES and "more error" not in lines[-1]


def test_one_error_past_the_limit_is_counted_as_one(root: Path) -> None:
    _objects(root, repo.LINES // 4)
    path = root / "sources" / "snapshots" / LATER
    path.write_text(path.read_text(encoding="utf-8") + "made_up: 1\n", "utf-8")
    lines = _stopped(root, "sync")
    assert len(lines) == repo.LINES + 1
    assert lines[-1].endswith(": 1 more error in this file, not shown (the first 20 are above)")


# the file of the day that fact snapshot cannot compare


def _read(root: Path) -> Snapshot:
    snap = repo.read_snapshot(root / "sources" / "snapshots" / GOOD)
    return snap.model_copy(update={"taken_on": "2026-12-23", "pin": "sqlite:chinook@2026-12-23"})


def _a_folder(path: Path) -> None:
    path.mkdir()


def _not_text(path: Path) -> None:
    path.write_bytes(b"\xff\xfe")


def _a_link_to_nothing(path: Path) -> None:
    path.symlink_to(path.parent / "nothing-here")


IN_THE_WAY = {
    "it is a folder, not a file": _a_folder,
    "the file is not UTF-8 text": _not_text,
    "the file cannot be opened (No such file or directory)": _a_link_to_nothing,
}


def _entries(root: Path) -> dict[str, bytes | None]:
    """Every entry of the tree with its bytes; a folder and a link have none."""
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        if p.is_file() and not p.is_symlink()
        else None
        for p in root.rglob("*")
    }


@pytest.mark.parametrize("why", list(IN_THE_WAY))
@pytest.mark.parametrize("name", [LATER, LATER.replace(".yaml", "_2.yaml")])
def test_a_file_of_the_day_that_cannot_be_compared_stops_the_write(
    root: Path, why: str, name: str
) -> None:
    folder = root / "sources" / "snapshots"
    if name != LATER:
        # the first file of the day holds another read, so the second is the one compared
        (folder / LATER).write_text("another read\n", encoding="utf-8")
    IN_THE_WAY[why](folder / name)
    before = _entries(root)
    with pytest.raises(repo.RepoError) as caught:
        repo.write_snapshot(root, _read(root))
    assert str(caught.value) == (
        f"the snapshot {name} of this day cannot be compared with the new read: {why}; "
        "nothing is written; move or mend it, then run fact snapshot again"
    )
    assert _entries(root) == before


@pytest.mark.parametrize("why", list(IN_THE_WAY))
def test_fact_snapshot_says_it_in_one_line_and_keeps_the_pin(
    root: Path, why: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    export = tmp_path / "export"
    shutil.copytree(CHINOOK, tmp_path / "second")
    monkeypatch.setattr(
        "factmodel.cli.ExportAdapter.read", lambda self, folder, source: _read(root), raising=True
    )
    IN_THE_WAY[why](root / "sources" / "snapshots" / LATER)
    before = _entries(root)
    result = _run(
        root, "snapshot", "--source", SOURCE, "--from-export", str(export), "--date", "2026-12-23"
    )
    _no_traceback(result)
    assert result.exit_code == 1 and result.stdout == ""
    assert result.stderr.splitlines() == [
        f"the snapshot {LATER} of this day cannot be compared with the new read: {why}; "
        "nothing is written; move or mend it, then run fact snapshot again"
    ]
    assert _entries(root) == before


def test_a_file_of_the_day_with_the_same_read_is_kept_and_another_read_gets_the_next(
    root: Path,
) -> None:
    snap = _read(root)
    path, changed, _ = repo.write_snapshot(root, snap)
    assert (path.name, changed) == (LATER, True)
    assert repo.write_snapshot(root, snap)[:2] == (path, False)
    other = snap.model_copy(update={"objects": snap.objects[:-1]})
    second, changed, written = repo.write_snapshot(root, other)
    assert (second.name, changed) == (LATER.replace(".yaml", "_2.yaml"), True)
    assert written.pin == "sqlite:chinook@2026-12-23_2"
