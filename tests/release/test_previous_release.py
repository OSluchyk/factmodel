"""``fact check --release --previous``: a path that is no release is refused before any stage
runs, and a file of the previous release that gives no register ID is said as not checked."""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.gate.runner import NotChecked
from factmodel.release.build import build
from factmodel.release.check import check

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
    same = check(before, previous=before)
    assert same.passed and same.not_checked == []
    cli = runner.invoke(app, ["check", "--release", str(out)])
    assert cli.exit_code == 0 and cli.output.endswith("gate: pass\n")


def test_a_previous_release_that_has_only_its_version_is_compared(
    releases: tuple[Path, Path], tmp_path: Path
) -> None:
    # an older release without notes and without a register: nothing to lose, one line said
    before, out = releases
    bare = tmp_path / "bare"
    bare.mkdir()
    shutil.copy(before / "VERSION", bare / "VERSION")
    report = check(out, previous=bare)
    assert report.passed
    assert [(n.file, n.why) for n in report.not_checked] == [
        ("RELEASE_NOTES.md", "the previous release has no RELEASE_NOTES.md")
    ]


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


def test_no_example_release_prints_a_line_against_itself(tmp_path: Path) -> None:
    for example in ("chinook", "qcew"):
        root = tmp_path / example
        shutil.copytree(ROOT / "examples" / example, root, ignore=shutil.ignore_patterns("out"))
        first, second = tmp_path / f"{example}-1", tmp_path / f"{example}-2"
        build(root, first, "0.1.0", DAY)
        build(root, second, "0.2.0", "2026-11-01")
        report = check(second, previous=first)
        assert report.passed and report.not_checked == [], example
