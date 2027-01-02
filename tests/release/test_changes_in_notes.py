"""``fact release --previous``: the new section of RELEASE_NOTES.md lists what changed for a
consumer since the previous release, as ``fact check --release --previous`` prints it. Without
``--previous`` the notes are as before. A list that cannot be made is said in the notes and
does not stop the release; a ``--previous`` that is no release does."""

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel import __version__
from factmodel.cli import app
from factmodel.io.yaml_strict import load
from factmodel.release import changes
from factmodel.release.build import NOTES, ReleaseError, build
from factmodel.release.check import check
from factmodel.repo import dump_yaml
from factmodel.schemas.build import SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[2]
LAYER = "semantic/customer-purchases/layer.yaml"
SINCE = f"release 0.1.0 (framework {__version__}, schemas {SCHEMA_VERSION})"
runner = CliRunner()


@pytest.fixture
def model(tmp_path: Path) -> Path:
    """A copy of the Chinook example with a release 0.1.0 in ``v1``."""
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out"))
    build(root, tmp_path / "v1", "0.1.0", "2026-10-27")
    return root


def _release(model: Path, out: Path, previous: Path) -> Any:
    args = ["release", "--root", str(model), "--out", str(out), "--version", "0.2.0"]
    return runner.invoke(app, [*args, "--previous", str(previous)])


def _reword(root: Path, edit: Callable[[dict[str, Any]], None]) -> None:
    data = load(root / LAYER).data
    edit(data)
    (root / LAYER).write_text(dump_yaml(data), encoding="utf-8")


def _meaning(text: str) -> Callable[[dict[str, Any]], None]:
    def edit(data: dict[str, Any]) -> None:
        # a draft layer needs no accepted run, so the model still passes its gate
        data["status"] = "draft"
        data["concepts"][0]["meaning"] = text

    return edit


def _section(notes: str, version: str) -> str:
    return notes[notes.index(f"## {version} - ") :]


@pytest.mark.parametrize("right", ["'$'", "LOWER('$')", "(LOWER('$'))"])
def test_a_field_left_of_an_arrow_in_a_predicate_is_named(
    right: str, model: Path, tmp_path: Path
) -> None:
    """No other element names the field, so a change of it counts for the consumer only when the
    predicate is read with it, also beside a call (D-017)."""

    def edit(data: dict[str, Any]) -> None:
        data["status"] = "draft"
        predicate = f"invoice.BillingCity ->> {right} IS NOT NULL"
        data["concepts"].append({"id": "odd", "meaning": "A filter.", "predicate": predicate})

    _reword(model, edit)
    build(model, tmp_path / "v2", "0.2.0", "2026-10-28")
    path = model / "physical" / "entities" / "invoice.yaml"
    entity = load(path).data
    (field,) = [f for f in entity["fields"] if f["name"] == "BillingCity"]
    field["type"] = "BIGINT"
    path.write_text(dump_yaml(entity), encoding="utf-8")
    build(model, tmp_path / "v3", "0.3.0", "2026-10-29", previous=tmp_path / "v2")
    notes = _section((tmp_path / "v3" / NOTES).read_text(encoding="utf-8"), "0.3.0")
    assert "field invoice.BillingCity (named by concept odd): type" in notes


@pytest.mark.parametrize("key", ["join", "expression"])
@pytest.mark.parametrize("arrow", ["->", " -> "])
def test_a_join_and_a_measure_expression_name_the_fields_of_before(key: str, arrow: str) -> None:
    text = f"track.GenreId = genre.GenreId{arrow}ABS(0)"
    assert changes._refs({key: text}) == {("track", "GenreId")}


def test_the_new_section_lists_the_changes_as_the_command_prints_them(
    model: Path, tmp_path: Path
) -> None:
    _reword(model, _meaning("The genre of a track, in other words."))
    result = build(model, tmp_path / "v2", "0.2.0", "2026-10-28", previous=tmp_path / "v1")
    assert result.changes_written
    notes = (tmp_path / "v2" / NOTES).read_text(encoding="utf-8")
    assert notes == (model / "release" / NOTES).read_text(encoding="utf-8")
    listed = changes.lines(tmp_path / "v2", tmp_path / "v1")
    assert _section(notes, "0.2.0").endswith(
        f"\nChanges for a consumer since {SINCE}, as `fact check --release --previous` "
        "lists them:\n\n" + "".join(f"{line[2:]}\n" for line in listed[1:])
    )
    assert "    status fell from reviewed (1)\n      customer-purchases: layer: status\n" in notes
    assert "    text only (1)\n      customer-purchases: concept genre: meaning\n" in notes
    assert "    not compared: the data and every probe result; " in notes
    # the release with its longer section passes its own check against the previous release
    assert check(tmp_path / "v2", tmp_path / "v1").passed


def test_two_releases_without_a_change_say_so_and_say_what_is_not_compared(
    model: Path, tmp_path: Path
) -> None:
    build(model, tmp_path / "v2", "0.2.0", "2026-10-28", previous=tmp_path / "v1")
    section = _section((tmp_path / "v2" / NOTES).read_text(encoding="utf-8"), "0.2.0")
    assert "\n    no change of the classes compared\n    not compared: the data" in section


def test_without_a_previous_release_the_notes_are_as_before(model: Path, tmp_path: Path) -> None:
    result = build(model, tmp_path / "v2", "0.2.0", "2026-10-28")
    section = _section((tmp_path / "v2" / NOTES).read_text(encoding="utf-8"), "0.2.0")
    assert "Changes for a consumer" not in section
    assert section.splitlines()[-1] == "- Layer customer-purchases: reviewed."
    assert (result.changes_written, result.changes_skipped) == (False, None)


def test_earlier_sections_stay_byte_for_byte(model: Path, tmp_path: Path) -> None:
    before = (model / "release" / NOTES).read_text(encoding="utf-8")
    build(model, tmp_path / "v2", "0.2.0", "2026-10-28", previous=tmp_path / "v1")
    assert (model / "release" / NOTES).read_text(encoding="utf-8").startswith(before.rstrip("\n"))


def test_a_section_that_exists_is_not_written_again(model: Path, tmp_path: Path) -> None:
    build(model, tmp_path / "v2", "0.2.0", "2026-10-28")
    before = (model / "release" / NOTES).read_text(encoding="utf-8")
    cli = _release(model, tmp_path / "v2", tmp_path / "v1")
    assert cli.exit_code == 0
    assert (model / "release" / NOTES).read_text(encoding="utf-8") == before
    assert cli.stdout.splitlines()[-1] == (
        f"the changes since {tmp_path / 'v1'} are not written: "
        "the notes already hold the section of 0.2.0"
    )


def test_a_list_that_cannot_be_made_is_said_in_the_notes_and_the_release_is_built(
    model: Path, tmp_path: Path
) -> None:
    previous = tmp_path / "v1"
    layer = load(previous / LAYER).data
    layer["measures"].append(layer["measures"][0])
    (previous / LAYER).write_text(dump_yaml(layer), encoding="utf-8")
    result = build(model, tmp_path / "v2", "0.2.0", "2026-10-28", previous=previous)
    section = _section((tmp_path / "v2" / NOTES).read_text(encoding="utf-8"), "0.2.0")
    assert section.splitlines()[-1] == (
        f"Changes for a consumer since {SINCE}: not compared "
        "(customer-purchases measures (previous): id revenue repeats)."
    )
    assert not result.changes_written
    assert (
        result.changes_not_compared == "customer-purchases measures (previous): id revenue repeats"
    )
    assert (tmp_path / "v2" / "VERSION").is_file()


def test_an_error_of_the_list_does_not_stop_the_release(
    model: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*_: Any) -> None:
        raise RecursionError("too deep")

    monkeypatch.setattr(changes, "compare", fails)
    build(model, tmp_path / "v2", "0.2.0", "2026-10-28", previous=tmp_path / "v1")
    section = _section((tmp_path / "v2" / NOTES).read_text(encoding="utf-8"), "0.2.0")
    assert section.splitlines()[-1].endswith(
        "not compared (a file of one of the two releases has a form the comparison does not "
        "read (RecursionError))."
    )


def test_a_value_of_the_model_is_not_read_as_a_heading_of_the_notes(
    model: Path, tmp_path: Path
) -> None:
    """A text of the model that looks like the heading of a section stays inside the list:
    the next release still gets its own section."""
    _reword(model, _meaning("x\n## 0.3.0 - 2026-10-29\n- Layer customer-purchases: reviewed."))
    build(model, tmp_path / "v2", "0.2.0", "2026-10-28", previous=tmp_path / "v1")
    notes = (tmp_path / "v2" / NOTES).read_text(encoding="utf-8")
    assert not [line for line in _section(notes, "0.2.0").splitlines()[1:] if line[:1] == "#"]
    build(model, tmp_path / "v3", "0.3.0", "2026-10-30", previous=tmp_path / "v2")
    notes = (tmp_path / "v3" / NOTES).read_text(encoding="utf-8")
    assert "\n## 0.3.0 - 2026-10-30\n" in notes
    assert check(tmp_path / "v3", tmp_path / "v2").passed


def _no_folder(tmp_path: Path) -> tuple[Path, str]:
    return tmp_path / "v0", "there is no such folder"


def _no_release(tmp_path: Path) -> tuple[Path, str]:
    (tmp_path / "empty").mkdir()
    return tmp_path / "empty", "the folder is no release, it has no VERSION"


def _the_out_folder(tmp_path: Path) -> tuple[Path, str]:
    shutil.copytree(tmp_path / "v1", tmp_path / "v2")
    return tmp_path / "v2", "it is the folder the release is built in, or inside it"


@pytest.mark.parametrize("make", [_no_folder, _no_release, _the_out_folder])
def test_a_previous_that_is_no_release_refuses_the_release(
    model: Path, tmp_path: Path, make: Callable[[Path], tuple[Path, str]]
) -> None:
    previous, why = make(tmp_path)
    before = (model / "release" / NOTES).read_text(encoding="utf-8")
    kept = sorted(p.name for p in tmp_path.iterdir())
    with pytest.raises(ReleaseError, match=why):
        build(model, tmp_path / "v2", "0.2.0", "2026-10-28", previous=previous)
    # nothing was built and the notes of the model are as they were
    assert (model / "release" / NOTES).read_text(encoding="utf-8") == before
    assert sorted(p.name for p in tmp_path.iterdir()) == kept
    cli = _release(model, tmp_path / "v2", previous)
    assert cli.exit_code == 1
    assert cli.stderr.startswith(f"release refused: --previous {previous}: ")


def test_the_command_says_that_the_notes_list_the_changes(model: Path, tmp_path: Path) -> None:
    cli = _release(model, tmp_path / "v2", tmp_path / "v1")
    assert cli.exit_code == 0
    assert cli.stdout.splitlines()[-1] == (
        f"the notes of 0.2.0 list the changes since {tmp_path / 'v1'}"
    )


def test_a_release_is_not_built_inside_the_previous_release(model: Path, tmp_path: Path) -> None:
    """The folder of a release is not changed after its release."""
    previous = tmp_path / "v1"
    before = sorted(p.relative_to(previous).as_posix() for p in previous.rglob("*"))
    notes = (model / "release" / NOTES).read_text(encoding="utf-8")
    for out in (previous / "next", previous / "a" / "b"):
        with pytest.raises(ReleaseError, match="the release would be built inside it"):
            build(model, out, "0.2.0", "2026-10-28", previous=previous)
        cli = _release(model, out, previous)
        assert cli.exit_code == 1
    assert sorted(p.relative_to(previous).as_posix() for p in previous.rglob("*")) == before
    assert (model / "release" / NOTES).read_text(encoding="utf-8") == notes
    assert check(previous).passed


def _not_yaml(previous: Path) -> None:
    (previous / LAYER).write_text("kind: [layer\n", encoding="utf-8")


def _version_not_utf8(previous: Path) -> None:
    (previous / "VERSION").write_bytes(b"\xff\xfe")


def _two_files_one_id(previous: Path) -> None:
    shutil.copy(previous / LAYER, previous / "semantic" / "customer-purchases" / "again.yaml")


def _schema_major(previous: Path) -> None:
    text = (previous / "VERSION").read_text(encoding="utf-8")
    text = text.replace(f"schema_version: {SCHEMA_VERSION}", "schema_version: 9.0.0")
    (previous / "VERSION").write_text(text, encoding="utf-8")


@pytest.mark.parametrize("spoil", [_not_yaml, _version_not_utf8, _two_files_one_id, _schema_major])
@pytest.mark.parametrize("typed", ["absolute", "relative"])
def test_no_path_of_a_folder_goes_into_the_notes(
    model: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    spoil: Callable[[Path], None],
    typed: str,
) -> None:
    """The notes are committed and copied into every later release: the sentence for a list
    that was not made names no folder of the machine it was built on, and the command says
    that the list was not made."""
    spoil(tmp_path / "v1")
    monkeypatch.chdir(tmp_path)
    previous = tmp_path / "v1" if typed == "absolute" else Path("v1")
    cli = _release(model, tmp_path / "v2", previous)
    assert cli.exit_code == 0
    section = _section((tmp_path / "v2" / NOTES).read_text(encoding="utf-8"), "0.2.0")
    last = section.splitlines()[-1]
    assert last.startswith("Changes for a consumer since ") and ": not compared (" in last
    assert str(tmp_path) not in section and "v1" not in last and "v2" not in last
    said = cli.stdout.splitlines()[-1]
    assert said.startswith(
        f"the notes of 0.2.0 say that the changes since {previous} were not compared: "
    )
    assert "list the changes" not in cli.stdout


def test_a_heading_that_only_looks_like_the_version_is_no_section_of_it(
    model: Path, tmp_path: Path
) -> None:
    """The dots of a version are dots: a section `0x2y0` is not the section of `0.2.0`."""
    path = model / "release" / NOTES
    text = path.read_text(encoding="utf-8")
    path.write_text(text + "\n## 0x2y0 - 2026-10-27\n\n- A note.\n", encoding="utf-8")
    build(model, tmp_path / "v2", "0.2.0", "2026-10-28")
    assert "\n## 0.2.0 - 2026-10-28\n" in path.read_text(encoding="utf-8")
