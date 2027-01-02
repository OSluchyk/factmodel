"""A command stops when the name of a snapshot file and its content disagree.

The name decides which snapshot of a source is the latest, so ``source``, ``taken_on`` and a pin
that ends in a date have to say the same as the name. A pin that names a commit, a missing pin,
a file no command uses and a file given from outside ``sources/snapshots/`` are held to nothing.
"""

import io
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel import repo
from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.model.types import Snapshot

EXAMPLES = Path(__file__).parents[2] / "examples"
SOURCE = "chinook-sqlite"
GOOD = f"{SOURCE}@2026-10-23.yaml"
LATER = f"{SOURCE}@2026-12-23.yaml"
SECOND = f"{SOURCE}@2026-12-23_2.yaml"
SNAPSHOTS = Path("sources", "snapshots")
TITLE = "  - name: Title\n"
PIN = "pin: sqlite:chinook@2026-12-23\n"
COMMANDS = {
    "sync": (["sync", "--source", SOURCE], 1),
    "draft": (["draft", "--source", SOURCE], 1),
    "propose keys": (["propose", "keys", "--source", SOURCE], 1),
    "propose joins": (["propose", "joins", "--source", SOURCE], 1),
    "sync --against": (["sync", "--source", SOURCE, "--against", "chinook-ddl"], 2),
    "sync --against, the other side": (
        ["sync", "--source", "chinook-ddl", "--against", SOURCE],
        2,
    ),
}
EVERY = pytest.mark.parametrize("command", list(COMMANDS))
# the name of the file, what is changed in it, the key the line names and what it says of it
WRONG = {
    "source": (LATER, f"source: {SOURCE}\n", "source: chinook-ddl\n", "source is 'chinook-ddl'"),
    "no source": (LATER, f"source: {SOURCE}\n", "", "source is missing"),
    "taken_on": (
        LATER,
        "taken_on: '2026-12-23'\n",
        "taken_on: '2025-01-01'\n",
        "taken_on is '2025-01-01'",
    ),
    "date of the pin": (
        LATER,
        PIN,
        "pin: sqlite:chinook@2026-10-23\n",
        "pin is 'sqlite:chinook@2026-10-23'",
    ),
    "second file, first pin": (SECOND, PIN, PIN, "pin is 'sqlite:chinook@2026-12-23'"),
    "first file, second pin": (
        LATER,
        PIN,
        "pin: sqlite:chinook@2026-12-23_2\n",
        "pin is 'sqlite:chinook@2026-12-23_2'",
    ),
    "second file, third pin": (
        SECOND,
        PIN,
        "pin: sqlite:chinook@2026-12-23_3\n",
        "pin is 'sqlite:chinook@2026-12-23_3'",
    ),
}


def _copy(tmp_path: Path, example: str) -> Path:
    # the database a user may have built beside the example is not part of the model
    shutil.copytree(
        EXAMPLES / example, tmp_path / example, ignore=shutil.ignore_patterns("*.db", "*.duckdb")
    )
    return tmp_path / example


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("FACT_DSN_CHINOOK_SQLITE", raising=False)
    return _copy(tmp_path, "chinook")


def _add(root: Path, name: str = LATER, old: str = "", new: str = "") -> Path:
    """The stored snapshot as a read of the day in ``name`` that no longer has ``Album.Title``,
    with one line of it replaced."""
    text = (root / SNAPSHOTS / GOOD).read_text(encoding="utf-8")
    text = text.replace("2026-10-23", name.split("@")[1][:10])
    start = text.index(TITLE)
    text = text[:start] + text[text.index("  - name: ", start + len(TITLE)) :]
    assert old in text
    path = root / SNAPSHOTS / name
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    return path


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _run(root: Path, *arguments: str) -> tuple[int, str]:
    result = CliRunner().invoke(app, [*arguments, "--root", str(root)])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    return result.exit_code, result.output


def _stopped(root: Path, arguments: list[str], code: int, name: str) -> str:
    """The one line of a run that stopped on the file ``name`` and wrote nothing."""
    before = _tree(root)
    result = CliRunner().invoke(app, [*arguments, "--root", str(root)])
    assert isinstance(result.exception, SystemExit), result.output
    assert (result.exit_code, result.stdout) == (code, ""), result.output
    assert _tree(root) == before
    (line,) = result.stderr.splitlines()
    assert line.startswith(f"the snapshot {name} does not agree with its name: ")
    return line


@EVERY
@pytest.mark.parametrize("wrong", list(WRONG))
def test_every_command_stops_on_the_latest(root: Path, command: str, wrong: str) -> None:
    name, old, new, said = WRONG[wrong]
    _add(root, name, old, new)
    line = _stopped(root, *COMMANDS[command], name)
    assert line.startswith(f"the snapshot {name} does not agree with its name: {said}, the name ")
    assert ";" not in line  # the keys that agree are not named


def test_a_renamed_file_names_each_key_in_one_line(root: Path) -> None:
    shutil.copy(root / SNAPSHOTS / GOOD, root / SNAPSHOTS / LATER)
    line = _stopped(root, *COMMANDS["sync"], LATER)
    assert line == (
        f"the snapshot {LATER} does not agree with its name: "
        "taken_on is '2026-10-23', the name says '2026-12-23'; "
        "pin is 'sqlite:chinook@2026-10-23', the name says it ends in '@2026-12-23' "
        "(fix: correct what is wrong, the name or the content, or remove the file and take "
        "the snapshot again)"
    )


@pytest.mark.parametrize("wrong", list(WRONG))
def test_the_gate_reads_no_snapshot(root: Path, wrong: str) -> None:
    name, old, new, _ = WRONG[wrong]
    _add(root, name, old, new)
    assert not run_gate(root).failed


def test_sync_stops_on_the_previous_one(root: Path) -> None:
    earlier = f"{SOURCE}@2026-11-01.yaml"
    _add(root)
    _add(root, earlier, f"source: {SOURCE}\n", "source: chinook-ddl\n")
    assert "source is 'chinook-ddl'" in _stopped(root, *COMMANDS["sync"], earlier)
    # fact draft uses the latest one only
    assert _run(root, "draft", "--source", SOURCE)[0] == 0


@pytest.mark.parametrize(
    "name", ["qcew-sqlite@2026-10-27.yaml", "qcew-duckdb-real@2026-11-28.yaml"]
)
def test_against_stops_on_either_source(tmp_path: Path, name: str) -> None:
    root = _copy(tmp_path, "qcew")
    path = root / SNAPSHOTS / name
    day = name.split("@")[1][:10]
    text = path.read_text(encoding="utf-8")
    assert f"taken_on: '{day}'" in text
    path.write_text(text.replace(f"taken_on: '{day}'", "taken_on: '2025-01-01'"), encoding="utf-8")
    arguments = ["sync", "--source", "qcew-sqlite", "--against", "qcew-duckdb-real"]
    assert "taken_on is '2025-01-01'" in _stopped(root, arguments, 2, name)


@pytest.mark.parametrize("command", ["draft", "propose keys", "propose joins"])
@pytest.mark.parametrize("folder", [".", "archive"])
def test_a_given_file_of_the_model_is_held_to_its_name(
    root: Path, monkeypatch: pytest.MonkeyPatch, command: str, folder: str
) -> None:
    path = _add(root, LATER, f"source: {SOURCE}\n", "source: chinook-ddl\n")
    moved = root / SNAPSHOTS / folder / LATER
    moved.parent.mkdir(exist_ok=True)
    path.rename(moved)
    arguments, code = COMMANDS[command]
    given = [*arguments, "--snapshot"]
    _stopped(root, [*given, str(moved)], code, LATER)
    monkeypatch.chdir(root)
    _stopped(root, [*given, str(moved.relative_to(root))], code, LATER)


@pytest.fixture
def any_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A volume that takes one letter case for the other, as macOS and Windows have by default.
    Where the volume of the test does not, the calls that open, list or look up a path below
    ``tmp_path`` find the entry whose name differs only in the case."""
    (tmp_path / "probe").touch()
    if (tmp_path / "PROBE").exists():
        return
    listdir, base = os.listdir, str(tmp_path)

    def stored(path: Any) -> Any:
        if not isinstance(path, str | os.PathLike):
            return path  # an open file, by its number
        text = os.path.abspath(path)
        if not text.startswith(base + os.sep):
            return path
        found = base
        for part in text[len(base) + 1 :].split(os.sep):
            try:
                names = listdir(found)
            except OSError:
                names = []
            same = [n for n in names if n.casefold() == part.casefold()]
            found = os.path.join(found, part if part in names or not same else same[0])
        return found

    for module, name in (
        (os, "stat"),
        (os, "lstat"),
        (os, "access"),
        (os, "listdir"),
        (io, "open"),
    ):
        real = getattr(module, name)

        def folded(path: Any = ".", *args: Any, _real: Any = real, **kwargs: Any) -> Any:
            return _real(stored(path), *args, **kwargs)

        monkeypatch.setattr(module, name, folded)


OTHER_CASE = {
    "folder": f"Sources/Snapshots/{LATER}",
    "file": f"sources/snapshots/Chinook-SQLite{LATER[len(SOURCE) :]}",
    "ending": f"sources/snapshots/{LATER.removesuffix('.yaml')}.YAML",
    "all": f"SOURCES/SNAPSHOTS/{LATER.upper()}",
}


@pytest.mark.usefixtures("any_case")
@pytest.mark.parametrize("command", ["draft", "propose keys", "propose joins"])
@pytest.mark.parametrize("written", list(OTHER_CASE))
@pytest.mark.parametrize("relative", [True, False])
def test_a_given_file_is_held_to_its_name_in_any_letter_case(
    root: Path, monkeypatch: pytest.MonkeyPatch, command: str, written: str, relative: bool
) -> None:
    """The line names the file as the folder holds it, and only the key that disagrees."""
    stored = _add(root, LATER, f"source: {SOURCE}\n", "source: chinook-ddl\n")
    monkeypatch.chdir(root)
    given = Path(OTHER_CASE[written]) if relative else root / OTHER_CASE[written]
    assert given.samefile(stored)
    arguments, code = COMMANDS[command]
    line = _stopped(root, [*arguments, "--snapshot", str(given)], code, LATER)
    assert f"name: source is 'chinook-ddl', the name says '{SOURCE}' (fix" in line


@pytest.mark.usefixtures("any_case")
@pytest.mark.parametrize("written", list(OTHER_CASE))
def test_a_given_file_that_agrees_is_used_in_any_letter_case(root: Path, written: str) -> None:
    _add(root)
    given = root / OTHER_CASE[written]
    code, output = _run(root, "draft", "--source", SOURCE, "--snapshot", str(given))
    assert (code, output) == (0, "11 drafts, 11 written\n")


@pytest.mark.usefixtures("any_case")
def test_a_link_is_held_to_its_own_name_in_any_letter_case(root: Path) -> None:
    (root / SNAPSHOTS / LATER).symlink_to(root / SNAPSHOTS / GOOD)
    given = root / OTHER_CASE["all"]
    line = _stopped(root, ["draft", "--source", SOURCE, "--snapshot", str(given)], 1, LATER)
    assert "taken_on is '2026-10-23'" in line


def test_a_link_from_elsewhere_is_not_held_to_a_name(root: Path, tmp_path: Path) -> None:
    given = tmp_path / LATER
    given.symlink_to(root / SNAPSHOTS / GOOD)
    code, output = _run(root, "draft", "--source", SOURCE, "--snapshot", str(given))
    assert (code, output) == (0, "11 drafts, 0 written\n")


@pytest.mark.parametrize("written", ["own", "linked", "back", "short", "here"])
def test_a_folder_linked_into_the_snapshots_is_elsewhere(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written: str
) -> None:
    """One folder has one answer, whatever way leads to it."""
    older, linked = tmp_path / "older", root / SNAPSHOTS / "linked"
    (older / "sub").mkdir(parents=True)
    _add(root, LATER, f"source: {SOURCE}\n", "source: chinook-ddl\n").rename(older / LATER)
    linked.symlink_to(older, target_is_directory=True)
    (tmp_path / "short").symlink_to(linked, target_is_directory=True)
    monkeypatch.chdir(linked)
    ways = {
        "own": older,
        "linked": linked,
        "back": linked / "sub" / "..",
        "short": tmp_path / "short",
        "here": Path(),
    }
    given = str(ways[written] / LATER)
    assert _run(root, "draft", "--source", SOURCE, "--snapshot", given)[0] == 0


@pytest.mark.parametrize("written", ["own", "linked", "back", "short", "here"])
def test_snapshots_that_are_a_linked_folder_are_held(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written: str
) -> None:
    _add(root, LATER, f"source: {SOURCE}\n", "source: chinook-ddl\n")
    kept, folder = tmp_path / "kept", root / SNAPSHOTS
    folder.rename(kept)
    (kept / "sub").mkdir()
    folder.symlink_to(kept, target_is_directory=True)
    (tmp_path / "short").symlink_to(folder, target_is_directory=True)
    monkeypatch.chdir(folder)
    ways = {
        "own": kept,
        "linked": folder,
        "back": folder / "sub" / "..",
        "short": tmp_path / "short",
        "here": Path(),
    }
    given = str(ways[written] / LATER)
    _stopped(root, ["draft", "--source", SOURCE, "--snapshot", given], 1, LATER)


def test_a_way_through_the_snapshots_to_a_file_from_elsewhere(root: Path, tmp_path: Path) -> None:
    shutil.copy(root / SNAPSHOTS / GOOD, tmp_path / LATER)
    given = root / SNAPSHOTS / ".." / ".." / ".." / LATER
    code, output = _run(root, "draft", "--source", SOURCE, "--snapshot", str(given))
    assert (code, output) == (0, "11 drafts, 0 written\n")


@pytest.mark.usefixtures("any_case")
@pytest.mark.parametrize(
    ("written", "source", "code"),
    [
        (LATER, "chinook-ddl", 1),
        (LATER, SOURCE, 0),
        (f"C{LATER[1:]}", "chinook-ddl", 1),
        (f"C{LATER[1:]}", SOURCE, 0),
        # this name has another form, and whether it is the stored one is not known
        (LATER.replace(".yaml", ".YAML"), "chinook-ddl", 0),
    ],
)
def test_a_folder_that_cannot_be_listed(
    root: Path, monkeypatch: pytest.MonkeyPatch, written: str, source: str, code: int
) -> None:
    """The letter case alone refuses no file there."""
    folder = root / SNAPSHOTS / "closed"
    folder.mkdir()
    _add(root, LATER, f"source: {SOURCE}\n", f"source: {source}\n").rename(folder / LATER)
    listdir = os.listdir

    def refuse(path: Any = ".") -> list[str]:
        if Path(path).name == "closed":
            raise PermissionError(13, "Permission denied", str(path))
        return listdir(path)

    monkeypatch.setattr(os, "listdir", refuse)
    result, output = _run(root, "draft", "--source", SOURCE, "--snapshot", str(folder / written))
    assert result == code, output
    assert ("does not agree with its name: source is" in output) is (code == 1)


def test_a_given_file_when_the_model_has_no_snapshots(root: Path, tmp_path: Path) -> None:
    given = tmp_path / LATER
    shutil.copy(root / SNAPSHOTS / GOOD, given)
    shutil.rmtree(root / SNAPSHOTS)
    code, output = _run(root, "draft", "--source", SOURCE, "--snapshot", str(given))
    assert (code, output) == (0, "11 drafts, 0 written\n")


def test_a_given_file_from_elsewhere_may_have_any_name(root: Path, tmp_path: Path) -> None:
    for name in ("anything.yaml", LATER):
        given = tmp_path / name
        shutil.copy(root / SNAPSHOTS / GOOD, given)
        code, output = _run(root, "draft", "--source", SOURCE, "--snapshot", str(given))
        assert (code, output) == (0, "11 drafts, 0 written\n")


def test_a_given_file_of_the_model_with_another_form_of_name(root: Path) -> None:
    given = root / SNAPSHOTS / "anything.yaml"
    shutil.copy(root / SNAPSHOTS / GOOD, given)
    code, output = _run(root, "draft", "--source", SOURCE, "--snapshot", str(given))
    assert (code, output) == (0, "11 drafts, 0 written\n")


def test_a_snapshot_that_agrees_gives_its_drift(root: Path) -> None:
    _add(root)
    code, output = _run(root, "sync", "--source", SOURCE)
    assert code == 0 and output.startswith("lost_fact 1; 2 files written\n")


def test_a_file_no_command_uses_stops_nothing(root: Path) -> None:
    """Three files: the latest, the one before it, and an older one that disagrees."""
    text = (root / SNAPSHOTS / GOOD).read_text(encoding="utf-8")
    for day, source in (("2026-09-01", "chinook-ddl"), ("2026-10-01", SOURCE)):
        moved = text.replace("2026-10-23", day)
        moved = moved.replace(f"source: {SOURCE}\n", f"source: {source}\n")
        (root / SNAPSHOTS / f"{SOURCE}@{day}.yaml").write_text(moved, encoding="utf-8")
    code, output = _run(root, "sync", "--source", SOURCE)
    assert (code, output) == (
        0,
        "no drift; 1 file written\n  generated/drift-chinook-sqlite.md\n",
    )
    assert _run(root, "draft", "--source", SOURCE) == (0, "11 drafts, 0 written\n")
    assert not run_gate(root).failed


@pytest.mark.parametrize("pin", ["pin: shop@4f0c2d1e9b7a\n", "pin: shop@release-2026-01-01\n"])
@pytest.mark.parametrize("command", ["sync", "draft"])
def test_a_pin_without_a_date_is_not_compared(root: Path, pin: str, command: str) -> None:
    _add(root, SECOND, PIN, pin)
    code, output = _run(root, *COMMANDS[command][0])
    assert code == 0, output


@pytest.mark.parametrize("command", ["sync", "draft"])
def test_a_missing_pin_is_not_compared(root: Path, command: str) -> None:
    """The DDL snapshot has a pin on each object and none of its own."""
    first = root / SNAPSHOTS / "chinook-ddl@2026-10-23.yaml"
    assert "\npin:" not in first.read_text(encoding="utf-8")
    shutil.copy(first, first.with_name("chinook-ddl@2026-10-23_2.yaml"))
    code, output = _run(root, command, "--source", "chinook-ddl")
    assert code == 0, output


@pytest.mark.parametrize(
    ("example", "arguments", "output"),
    [
        ("tpch", ["sync", "--source", "tpch-duckdb"], "changed_fact 8; 0 files written\n"),
        ("tpch", ["draft", "--source", "tpch-duckdb"], "8 drafts, 0 written\n"),
        ("chinook", ["sync", "--source", "chinook-ddl"], "new_fact 11; 12 files written\n"),
        ("qcew", ["sync", "--source", "qcew-ddl"], "new_fact 7; 8 files written\n"),
        (
            "qcew",
            ["sync", "--source", "qcew-sqlite", "--against", "qcew-duckdb-real"],
            "snapshots of 2026-10-27 and 2026-11-28; ",
        ),
    ],
)
def test_the_examples_give_what_they_gave(
    tmp_path: Path, example: str, arguments: list[str], output: str
) -> None:
    code, said = _run(_copy(tmp_path, example), *arguments)
    assert code == 0 and said.startswith(output), said


@EVERY
def test_a_file_that_does_not_read_and_disagrees_is_said_not_to_read(
    root: Path, command: str
) -> None:
    path = _add(root, LATER, f"source: {SOURCE}\n", "source: chinook-ddl\n")
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("taken_on: '2026-12-23'\n", ""), encoding="utf-8")
    arguments, code = COMMANDS[command]
    assert _run(root, *arguments) == (
        code,
        f"the snapshot {LATER} does not read: taken_on: Field required\n",
    )


def test_a_file_that_does_not_read_is_said_before_one_that_disagrees(root: Path) -> None:
    """The line of ``fact sync`` for a file that does not read stays, whichever of the two."""
    earlier = f"{SOURCE}@2026-11-01.yaml"
    _add(root, LATER, f"source: {SOURCE}\n", "source: chinook-ddl\n")
    (root / SNAPSHOTS / earlier).write_text("kind: [snapshot\n", encoding="utf-8")
    code, output = _run(root, "sync", "--source", SOURCE)
    assert code == 1 and output.startswith(f"the snapshot {earlier} does not read: ")


def _snap(pin: str) -> Callable[[str], None]:
    snap = Snapshot(
        kind="snapshot",
        source="shop",
        engine="duckdb",
        target="shop",
        taken_on="2026-11-02",
        pin=pin,
        objects=[],
    )
    return lambda name: repo.check_snapshot_name(Path(name), snap)


def test_a_name_with_a_control_character_stays_on_its_line() -> None:
    with pytest.raises(repo.RepoError) as raised:
        _snap("duckdb:shop@2026-11-02")("a\rshop@2026-11-02.yaml")
    assert len(str(raised.value).splitlines()) == 1
    # a name that ends in a line break has another form
    _snap("duckdb:shop@2026-11-01")("shop@2026-11-02.yaml\n")


def test_the_number_of_a_pin() -> None:
    _snap("duckdb:shop@2026-11-02_10")("shop@2026-11-02_10.yaml")
    _snap("duckdb:shop@2026-11-02_1")("shop@2026-11-02.yaml")
    with pytest.raises(repo.RepoError, match="ends in '@2026-11-02_10'"):
        _snap("duckdb:shop@2026-11-02_2")("shop@2026-11-02_10.yaml")
    with pytest.raises(repo.RepoError, match="5,022 characters"):
        _snap(f"duckdb:shop@2026-11-02_{'9' * 5_000}"[:5_020])("shop@2026-11-02.yaml")
