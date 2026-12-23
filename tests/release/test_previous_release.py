"""``fact check --release --previous``: a path that is no release is refused before any stage
runs, and a file of the previous release that gives no register ID is said as not checked.
So is an entry of its registers folder that is not read, and a previous release that gives no
register ID at all; the release itself as --previous, --previous without --release and --stage
with --release end the command."""

import os
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.gate.runner import NotChecked
from factmodel.release.build import build
from factmodel.release.check import LINES, check

ROOT = Path(__file__).resolve().parents[2]
DAY = "2026-10-27"
IDS = "that every register ID of the previous release is still held"
runner = CliRunner()


@pytest.fixture
def releases(tmp_path: Path) -> tuple[Path, Path]:
    """A QCEW release, and a copy of it that lost its last finding."""
    root = tmp_path / "qcew"
    shutil.copytree(ROOT / "examples" / "qcew", root, ignore=shutil.ignore_patterns("out"))
    before, out = tmp_path / "v1", tmp_path / "v2"
    build(root, before, "0.1.0", DAY)
    shutil.copytree(before, out)
    (out / "registers" / "findings" / "F-0013.yaml").unlink()
    return before, out


def _no_folder(tmp_path: Path) -> tuple[Path, str]:
    return tmp_path / "v1x", "there is no such folder"


def _a_file(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "a-file"
    path.write_text("release: 0.1.0\n", encoding="utf-8")
    return path, "it is a file, not a folder"


def _an_empty_folder(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "empty"
    path.mkdir()
    return path, "the folder is no release, it has no VERSION (give the folder fact release wrote)"


def _the_model(tmp_path: Path) -> tuple[Path, str]:
    # the model repository holds the same registers, and is not what fact release wrote
    return tmp_path / "qcew", _an_empty_folder(tmp_path)[1]


def _version_is_a_folder(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "folder-named-version"
    (path / "VERSION").mkdir(parents=True)
    return path, _an_empty_folder(tmp_path)[1]


@pytest.mark.parametrize(
    "make", [_no_folder, _a_file, _an_empty_folder, _the_model, _version_is_a_folder]
)
def test_a_previous_that_is_no_release_ends_the_command_before_any_stage(
    releases: tuple[Path, Path], tmp_path: Path, make
) -> None:
    before, out = releases
    previous, why = make(tmp_path)
    with pytest.raises(ValueError) as error:
        check(out, previous=previous)
    assert str(error.value) == f"--previous {previous}: {why}"
    cli = runner.invoke(app, ["check", "--release", str(out), "--previous", str(previous)])
    assert isinstance(cli.exception, SystemExit) and cli.exit_code == 2
    assert cli.stdout == ""  # no stage ran and no verdict was printed
    assert cli.stderr == f"--previous {previous}: {why}\n"
    # the release that is right for the comparison is not refused for it
    cli = runner.invoke(app, ["check", "--release", str(before), "--previous", str(previous)])
    assert cli.exit_code == 2 and "gate:" not in cli.output


def test_the_real_previous_release_and_no_previous_release_read_as_before(
    releases: tuple[Path, Path],
) -> None:
    before, out = releases
    failed = check(out, previous=before)
    assert failed.failed == ["release"] and failed.not_checked == []
    assert [i.code for i in failed.stages[-1].issues] == ["lost_register_id"]
    alone = check(out)
    assert alone.passed and [n.file for n in alone.not_checked] == ["RELEASE_NOTES.md", "registers"]
    whole = check(before, previous=out)  # the other way round: nothing of `out` is lost
    assert whole.passed and whole.not_checked == []
    cli = runner.invoke(app, ["check", "--release", str(out)])
    assert cli.exit_code == 0 and cli.output.endswith("gate: pass\n")


NO_ID = NotChecked("release", "registers", IDS, "the previous release gives no register ID")


def test_a_previous_release_that_has_only_its_version_says_what_was_not_compared(
    releases: tuple[Path, Path], tmp_path: Path
) -> None:
    # an older release without notes and without a register: nothing to lose, and both said
    before, out = releases
    bare = tmp_path / "bare"
    bare.mkdir()
    shutil.copy(before / "VERSION", bare / "VERSION")
    report = check(out, previous=bare)
    assert report.passed
    assert [(n.file, n.why) for n in report.not_checked] == [
        ("RELEASE_NOTES.md", "the previous release has no RELEASE_NOTES.md"),
        ("registers", "the previous release gives no register ID"),
    ]
    (bare / "VERSION").write_text("", encoding="utf-8")  # the text of VERSION is not read
    assert check(out, previous=bare).not_checked == report.not_checked


def test_a_previous_release_without_registers_says_so(releases: tuple[Path, Path]) -> None:
    before, out = releases
    shutil.rmtree(before / "registers")
    report = check(out, previous=before)
    assert report.passed and report.not_checked == [NO_ID]
    cli = runner.invoke(app, ["check", "--release", str(out), "--previous", str(before)])
    assert cli.exit_code == 0
    lines = cli.output.splitlines()
    assert lines[lines.index("PASS  release") + 1] == f"      {NO_ID}"


def _a_folder(entry: Path) -> str:
    entry.unlink()
    entry.mkdir()
    return entry.name


def _a_link_to_nothing(entry: Path) -> str:
    entry.unlink()
    entry.symlink_to(entry.parent / "no-such-file")
    return entry.name


def _renamed(suffix: str):
    def make(entry: Path) -> str:
        entry.rename(entry.with_name(f"F-0013{suffix}"))
        return f"F-0013{suffix}"

    return make


def _moved(folder: str):
    def make(entry: Path) -> str:
        (entry.parent / folder).mkdir()
        entry.rename(entry.parent / folder / entry.name)
        return f"{folder}/{entry.name}"

    return make


FOLDER = "this entry of the previous release is a folder, not a file"
LINK = "this entry of the previous release is a link to nothing"
SUFFIX = "this file of the previous release is not read: its name does not end in .yaml or .yml"
SKIPPED = "this file of the previous release is in a folder that is not read"
SAYS = (
    "this file of the previous release says it is a register entry "
    "and is in a folder that is not read"
)


@pytest.mark.parametrize(
    ("make", "why"),
    [
        (_a_folder, FOLDER),
        (_a_link_to_nothing, LINK),
        (_renamed(".YAML"), SUFFIX),
        (_renamed(".yaml.bak"), SUFFIX),
        (_renamed(".json"), SUFFIX),
        (_moved("generated"), SKIPPED),
        (_moved("drafts"), SKIPPED),
        (_moved(".kept"), SKIPPED),
    ],
)
def test_an_entry_of_the_registers_folder_that_is_not_read_is_said(
    releases: tuple[Path, Path], make, why: str
) -> None:
    before, out = releases
    name = make(before / "registers" / "findings" / "F-0013.yaml")
    report = check(out, previous=before)
    assert report.passed  # the entry `out` lost cannot be seen, and the line says where it is
    assert report.not_checked == [NotChecked("release", f"registers/findings/{name}", IDS, why)]
    cli = runner.invoke(app, ["check", "--release", str(out), "--previous", str(before)])
    assert cli.exit_code == 0
    assert f"      not checked: registers/findings/{name}: {IDS} ({why})\n" in cli.output


@pytest.mark.parametrize("folder", ["drafts", "corpus", ".kept", "semantic/generated"])
def test_an_entry_moved_to_a_folder_that_is_not_read_is_said(
    releases: tuple[Path, Path], folder: str
) -> None:
    before, out = releases
    (before / folder).mkdir(parents=True, exist_ok=True)
    (before / "registers" / "findings" / "F-0013.yaml").rename(before / folder / "F-0013.yaml")
    # a file of such a folder that is no register entry gets no line
    (before / folder / "other.yaml").write_text("kind: entity\nid: x\n", encoding="utf-8")
    (before / folder / "words.yaml").write_text("note: 'kind: finding'\n", encoding="utf-8")
    report = check(out, previous=before)
    assert report.passed
    assert report.not_checked == [NotChecked("release", f"{folder}/F-0013.yaml", IDS, SAYS)]


def test_a_register_folder_that_is_a_file_is_said(releases: tuple[Path, Path]) -> None:
    before, out = releases
    shutil.rmtree(before / "registers" / "findings")
    (before / "registers" / "findings").write_text("F-0013\n", encoding="utf-8")
    shutil.rmtree(out / "registers" / "findings")
    report = check(out, previous=before)
    assert report.passed
    assert report.not_checked == [NotChecked("release", "registers/findings", IDS, SUFFIX)]


def test_a_placeholder_in_a_register_folder_gets_no_line(releases: tuple[Path, Path]) -> None:
    before, out = releases
    (before / "registers" / "findings" / ".gitkeep").write_text("", encoding="utf-8")
    (before / "registers" / "escalations").mkdir(exist_ok=True)
    (before / "registers" / "escalations" / ".gitkeep").write_text("", encoding="utf-8")
    report = check(out, previous=before)
    assert [i.code for i in report.stages[-1].issues] == ["lost_register_id"]
    assert report.not_checked == []


def test_a_register_folder_that_is_a_link_to_a_folder_is_said(
    releases: tuple[Path, Path], tmp_path: Path
) -> None:
    before, out = releases
    kept = tmp_path / "kept-findings"
    (before / "registers" / "findings").rename(kept)
    (before / "registers" / "findings").symlink_to(kept, target_is_directory=True)
    report = check(out, previous=before)
    why = "this entry of the previous release is a link to a folder: its files are not read"
    read = bool(list((before / "registers").rglob("F-0013.yaml")))
    if read:  # a Python whose rglob follows the link reads the entries, and compares them
        assert [i.code for i in report.stages[-1].issues] == ["lost_register_id"]
        assert report.not_checked == []
    else:
        assert report.passed
        assert report.not_checked == [NotChecked("release", "registers/findings", IDS, why)]


@pytest.mark.parametrize(
    "name", [".DS_Store", ".gitignore", ".gitkeep", "Thumbs.db", "desktop.ini", ".F-0013.json"]
)
def test_a_file_the_system_or_a_tool_keeps_in_a_register_folder_gets_no_line(
    releases: tuple[Path, Path], name: str
) -> None:
    before, out = releases
    (before / "registers" / name).write_text("x", encoding="utf-8")
    (before / "registers" / "findings" / name).write_text("x", encoding="utf-8")
    report = check(out, previous=before)
    assert [i.code for i in report.stages[-1].issues] == ["lost_register_id"]
    assert report.not_checked == []


def test_a_file_name_with_a_line_break_stays_on_its_line(releases: tuple[Path, Path]) -> None:
    before, out = releases
    name = "a\ngate: fail\nb\r\tc\x1b.txt"
    (before / "registers" / "findings" / name).write_text("x", encoding="utf-8")
    (before / "registers" / "findings" / "F-0013.yaml").unlink()
    report = check(out, previous=before)
    assert report.passed
    assert [n.file for n in report.not_checked] == [f"registers/findings/{name}"]
    shown = "registers/findings/a\\ngate: fail\\nb\\r\\tc\\x1b.txt"
    assert str(report.not_checked[0]) == f"not checked: {shown}: {IDS} ({SUFFIX})"
    cli = runner.invoke(app, ["check", "--release", str(out), "--previous", str(before)])
    assert cli.exit_code == 0
    lines = cli.output.splitlines()
    assert [line for line in lines if line.startswith("gate:")] == ["gate: pass"]
    assert f"      not checked: {shown}: {IDS} ({SUFFIX})" in lines


def test_an_id_held_by_two_files_is_compared_and_gets_no_line(
    releases: tuple[Path, Path],
) -> None:
    before, out = releases
    findings = before / "registers" / "findings"
    shutil.copy(findings / "F-0013.yaml", findings / "F-0013-copy.yaml")
    report = check(out, previous=before)
    assert [i.code for i in report.stages[-1].issues] == ["lost_register_id"]
    assert report.not_checked == []


def test_the_lines_that_name_a_file_have_a_bound(releases: tuple[Path, Path]) -> None:
    before, out = releases
    findings = before / "registers" / "findings"
    for number in range(LINES + 40):
        (findings / f"broken-{number:03}.yaml").write_text("id: [unclosed\n", encoding="utf-8")
    report = check(out, previous=before)
    assert [i.code for i in report.stages[-1].issues] == ["lost_register_id"]
    assert len(report.not_checked) == LINES + 1
    assert [n.file for n in report.not_checked[:LINES]] == [
        f"registers/findings/broken-{number:03}.yaml" for number in range(LINES)
    ]
    assert report.not_checked[-1] == NotChecked(
        "release",
        "registers",
        IDS,
        "40 more file(s) of the previous release give no register ID or are not read",
    )
    # exactly LINES files: every one is named and no line counts
    for number in range(LINES, LINES + 40):
        (findings / f"broken-{number:03}.yaml").unlink()
    assert len(check(out, previous=before).not_checked) == LINES


def test_the_release_itself_as_the_previous_one_ends_the_command(
    releases: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, out = releases
    link = tmp_path / "a-link"
    link.symlink_to(out, target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    why = "it is the folder of the release under check; a release is not compared with itself"
    for previous in (out, Path("v2"), Path("v2") / "registers" / os.pardir, link):
        with pytest.raises(ValueError) as error:
            check(out, previous=previous)
        assert str(error.value) == f"--previous {previous}: {why}"
        cli = runner.invoke(app, ["check", "--release", str(out), "--previous", str(previous)])
        assert isinstance(cli.exception, SystemExit) and cli.exit_code == 2
        assert cli.stdout == "" and cli.stderr == f"--previous {previous}: {why}\n"
    # a copy of the release is another folder and is compared
    copy = tmp_path / "copy"
    shutil.copytree(out, copy)
    assert check(out, previous=copy).passed


def test_previous_without_release_ends_the_command(
    releases: tuple[Path, Path], tmp_path: Path
) -> None:
    before, _ = releases
    line = (
        "--previous is read only with --release: "
        "give the release to check with --release, or leave --previous out\n"
    )
    for previous in (before, tmp_path / "v1x"):
        cli = runner.invoke(
            app, ["check", "--root", str(tmp_path / "qcew"), "--previous", str(previous)]
        )
        assert isinstance(cli.exception, SystemExit) and cli.exit_code == 2
        assert cli.stdout == "" and cli.stderr == line  # no stage ran, no verdict


def test_stage_with_release_ends_the_command(releases: tuple[Path, Path]) -> None:
    before, out = releases
    line = (
        "--stage is not read with --release: "
        "the gate of a release runs all its stages, leave --stage out\n"
    )
    for more in ([], ["--previous", str(before)]):
        for stage in ("yaml", "release", "no-such-stage"):
            cli = runner.invoke(app, ["check", "--release", str(out), "--stage", stage, *more])
            assert isinstance(cli.exception, SystemExit) and cli.exit_code == 2
            assert cli.stdout == "" and cli.stderr == line


def test_a_file_of_the_previous_release_that_gives_no_register_id_is_said(
    releases: tuple[Path, Path],
) -> None:
    before, out = releases
    findings, hazards = before / "registers" / "findings", before / "registers" / "hazards"
    # the entry the release lost does not read in the previous release: nothing to compare
    (findings / "F-0013.yaml").write_text("id: [unclosed\n", encoding="utf-8")
    twelfth = (findings / "F-0012.yaml").read_text(encoding="utf-8")
    assert "id: F-0012\n" in twelfth
    (findings / "F-0012.yaml").write_text(twelfth.replace("id: F-0012\n", "id: F-12\n"), "utf-8")
    second = (hazards / "H-0002.yaml").read_text(encoding="utf-8")
    assert "kind: hazard\n" in second
    (hazards / "H-0002.yaml").write_text(
        second.replace("kind: hazard\n", "kind: source\n"), "utf-8"
    )
    (findings / "a-list.yaml").write_text("- F-0014\n", encoding="utf-8")
    report = check(out, previous=before)
    assert report.passed  # a line fails nothing; the release itself reads
    assert report.not_checked == [
        NotChecked(
            "release",
            "registers/findings/F-0012.yaml",
            IDS,
            "the id of this file of the previous release is no register ID",
        ),
        NotChecked(
            "release",
            "registers/findings/F-0013.yaml",
            IDS,
            "this file of the previous release is not YAML that reads",
        ),
        NotChecked(
            "release",
            "registers/findings/a-list.yaml",
            IDS,
            "this file of the previous release is no register entry",
        ),
        NotChecked(
            "release",
            "registers/hazards/H-0002.yaml",
            IDS,
            "this file of the previous release is no register entry",
        ),
    ]
    cli = runner.invoke(app, ["check", "--release", str(out), "--previous", str(before)])
    assert cli.exit_code == 0
    lines = cli.output.splitlines()
    at = lines.index("PASS  release")
    assert lines[at + 1 : at + 5] == [f"      {note}" for note in report.not_checked]
    # an entry that reads is still compared beside the lines
    (out / "registers" / "findings" / "F-0011.yaml").unlink()
    again = check(out, previous=before)
    assert [i.code for i in again.stages[-1].issues] == ["lost_register_id"]
    assert "F-0011" in again.stages[-1].issues[0].message
    assert len(again.not_checked) == 4


def test_a_file_that_does_not_validate_still_gives_its_id(releases: tuple[Path, Path]) -> None:
    before, out = releases
    last = before / "registers" / "findings" / "F-0013.yaml"
    last.write_text(last.read_text(encoding="utf-8") + "no_such_key: 1\n", encoding="utf-8")
    report = check(out, previous=before)
    assert [i.code for i in report.stages[-1].issues] == ["lost_register_id"]
    assert report.not_checked == []


def test_an_example_release_against_the_one_before(tmp_path: Path) -> None:
    # QCEW holds register entries: no line. Chinook holds none, which is valid: one line says
    # that there was no ID to compare, and the gate passes.
    for example, said in (("chinook", [NO_ID]), ("qcew", [])):
        root = tmp_path / example
        shutil.copytree(ROOT / "examples" / example, root, ignore=shutil.ignore_patterns("out"))
        first, second = tmp_path / f"{example}-1", tmp_path / f"{example}-2"
        build(root, first, "0.1.0", DAY)
        build(root, second, "0.2.0", "2026-11-01")
        report = check(second, previous=first)
        assert report.passed and report.not_checked == said, example
