"""``fact check --release`` on a release another framework version wrote (D-046): its derived
files are not compared with what the installed version derives, and a ``not checked`` line
names both versions. A release the installed version wrote is compared as before."""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel import __version__
from factmodel.cli import app
from factmodel.gate.runner import NotChecked
from factmodel.release.build import build
from factmodel.release.check import check
from factmodel.schemas.build import SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[2]
DAY = "2026-10-27"
JOINS = "semantic/customer-purchases/generated/joins.tsv"
WHAT = "that the file is what fact project derives"
runner = CliRunner()


@pytest.fixture
def release(tmp_path: Path) -> Path:
    """A Chinook release whose join table has the six columns an older framework wrote."""
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out"))
    out = tmp_path / "v1"
    build(root, out, "0.1.0", DAY)
    table = out / JOINS
    lines = table.read_text(encoding="utf-8").splitlines()
    assert lines[1].split("\t")[6:] == [
        "source_rows_without_target",
        "target_rows_without_source",
        "measured_on",
    ]
    older = [lines[0], *("\t".join(line.split("\t")[:6]) for line in lines[1:])]
    table.write_text("\n".join(older) + "\n", encoding="utf-8")
    return out


def _version(out: Path, **values: str | None) -> None:
    """Rewrite keys of VERSION; None takes the key out."""
    kept = {}
    for line in (out / "VERSION").read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition(": ")
        kept[key] = value
    for key, value in values.items():
        if value is None:
            kept.pop(key)
        else:
            kept[key] = value
    text = "".join(f"{key}: {value}\n" for key, value in kept.items())
    (out / "VERSION").write_text(text, encoding="utf-8")


def _why(framework: str, schemas: str) -> str:
    return (
        f"the release was written by framework {framework} with schemas {schemas}, "
        f"the installed framework is {__version__} with schemas {SCHEMA_VERSION}; "
        "check the file with the version that wrote it"
    )


def _derived(report) -> list[NotChecked]:
    return [n for n in report.not_checked if n.what == WHAT]


def test_a_release_the_installed_version_wrote_is_compared(release: Path) -> None:
    report = check(release)
    assert report.failed == ["release"]
    assert [(i.code, i.file) for i in report.stages[-1].issues] == [("derived_leak", JOINS)]
    assert _derived(report) == []


@pytest.mark.parametrize(
    ("framework", "schemas"),
    [("0.7.3", SCHEMA_VERSION), (__version__, "2.4.0"), ("0.7.3", "2.4.0"), ("99.0.0", "9.0.0")],
)
def test_a_release_of_another_version_is_not_compared_and_says_so(
    release: Path, framework: str, schemas: str
) -> None:
    _version(release, framework_version=framework, schema_version=schemas)
    report = check(release)
    assert report.passed, "\n".join(report.lines())
    assert _derived(report) == [NotChecked("release", JOINS, WHAT, _why(framework, schemas))]
    cli = runner.invoke(app, ["check", "--release", str(release)])
    assert cli.exit_code == 0
    lines = cli.output.splitlines()
    assert f"      not checked: {JOINS}: {WHAT} ({_why(framework, schemas)})" in lines
    assert lines.index("PASS  release") < lines.index(f"      {_derived(report)[0]}")


def test_the_file_of_another_version_may_be_missing_and_the_line_is_the_same(
    release: Path,
) -> None:
    # the cost of the rule: damage to a derived file of an older release is not seen
    _version(release, framework_version="0.7.3")
    (release / JOINS).unlink()
    report = check(release)
    assert report.passed
    assert [n.file for n in _derived(report)] == [JOINS]


@pytest.mark.parametrize(
    "values",
    [
        {"framework_version": "banana"},
        {"framework_version": ""},
        {"framework_version": "0.7"},
        {"framework_version": "0.7.3rc1"},
        {"framework_version": "0.7.3", "schema_version": "two"},
        {"framework_version": None},
        {"schema_version": None},
    ],
)
def test_a_version_that_does_not_read_names_no_other_version(
    release: Path, values: dict[str, str | None]
) -> None:
    # a damaged VERSION must not switch the comparison off
    _version(release, **values)
    report = check(release)
    assert report.failed == ["release"]
    assert ("derived_leak", JOINS) in [(i.code, i.file) for i in report.stages[-1].issues]
    assert _derived(report) == []


def test_a_derived_key_in_a_release_of_another_version_still_fails(release: Path) -> None:
    _version(release, framework_version="0.7.3")
    entity = next((release / "physical" / "entities").glob("*.yaml"))
    text = entity.read_text(encoding="utf-8")
    entity.write_text(text + "extensions:\n  label: written by hand\n", encoding="utf-8")
    report = check(release)
    assert "release" in report.failed
    leaks = [i for i in report.stages[-1].issues if i.code == "derived_leak"]
    assert [i.file for i in leaks] == [entity.relative_to(release).as_posix()]
    assert [n.file for n in _derived(report)] == [JOINS]


def test_a_release_without_a_layer_gets_no_line(release: Path) -> None:
    _version(release, framework_version="0.7.3")
    shutil.rmtree(release / "semantic" / "customer-purchases")
    report = check(release)
    assert _derived(report) == []


def test_the_previous_release_of_another_version_changes_nothing(
    release: Path, tmp_path: Path
) -> None:
    # only the release under check is compared with what is derived
    before = tmp_path / "v0"
    shutil.copytree(release, before)
    _version(before, framework_version="0.7.3")
    report = check(release, previous=before)
    assert [(i.code, i.file) for i in report.stages[-1].issues] == [("derived_leak", JOINS)]
    assert _derived(report) == []
