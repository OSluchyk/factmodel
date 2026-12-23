"""The list of what changed for a consumer between two releases, printed by ``fact check
--release --previous``: pairs of QCEW releases whose difference is known by construction, one
pair per class, give that class and no other; two equal releases give an empty list that says
what it means."""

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
from factmodel.release.build import build
from factmodel.release.check import check
from factmodel.repo import dump_yaml
from factmodel.schemas.build import SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[2]
LAYER = "semantic/employment-wages/layer.yaml"
QTRLY = "physical/entities/qtrly.yaml"
runner = CliRunner()


@pytest.fixture(scope="module")
def first(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp = tmp_path_factory.mktemp("releases")
    root = tmp / "qcew"
    shutil.copytree(ROOT / "examples" / "qcew", root, ignore=shutil.ignore_patterns("out"))
    build(root, tmp / "v1", "0.1.0", "2026-10-27")
    return tmp / "v1"


def _next(first: Path, tmp_path: Path, file: str, edit: Callable[[dict[str, Any]], None]) -> Path:
    out = tmp_path / "v2"
    shutil.copytree(first, out)
    data = load(out / file).data
    edit(data)
    (out / file).write_text(dump_yaml(data), encoding="utf-8")
    return out


def _measure(data: dict[str, Any], name: str) -> dict[str, Any]:
    return next(m for m in data["measures"] if m["id"] == name)


def _remove(data: dict[str, Any]) -> None:
    data["measures"] = [m for m in data["measures"] if m["id"] != "establishments"]


def _expression(data: dict[str, Any]) -> None:
    _measure(data, "total_wages")["expression"] = "qtrly.taxable_qtrly_wages"


def _required(data: dict[str, Any]) -> None:
    next(c for c in data["concepts"] if c["id"] == "disclosed_oty")["required"] = True


def _cardinality(data: dict[str, Any]) -> None:
    next(r for r in data["relationships"] if r["key"] == "to-industry")["cardinality"] = (
        "many_to_many"
    )


def _hazard(data: dict[str, Any]) -> None:
    _measure(data, "total_wages")["hazards"] = ["H-0001"]


def _status(data: dict[str, Any]) -> None:
    data["status"] = "draft"


def _add(data: dict[str, Any]) -> None:
    data["measures"].append({**_measure(data, "total_wages"), "id": "total_wages_again"})


def _reword(data: dict[str, Any]) -> None:
    _measure(data, "total_wages")["meaning"] = "Wages paid in the quarter, in total."


def _respace(data: dict[str, Any]) -> None:
    _measure(data, "employment_avg")["expression"] = (
        "(qtrly.month1_emplvl+qtrly.month2_emplvl+qtrly.month3_emplvl)/3.0"
    )


CASES = [
    (LAYER, _remove, changes.REMOVED, "measure establishments"),
    (LAYER, _expression, changes.MEANING, "measure total_wages"),
    (LAYER, _required, changes.MEANING, "concept disclosed_oty"),
    (QTRLY, _cardinality, changes.MEANING, "join qtrly.to-industry"),
    (LAYER, _hazard, changes.HAZARD, "measure total_wages"),
    (LAYER, _status, changes.STATUS, "layer"),
    (LAYER, _add, changes.ADDED, "measure total_wages_again"),
    (LAYER, _reword, changes.TEXT, "measure total_wages"),
    (LAYER, _respace, changes.TEXT, "measure employment_avg"),
]


@pytest.mark.parametrize(("file", "edit", "kind", "element"), CASES)
def test_a_pair_built_for_one_class_gives_that_class_and_no_other(
    first: Path, tmp_path: Path, file: str, edit: Any, kind: str, element: str
) -> None:
    _, _, found = changes.compare(_next(first, tmp_path, file, edit), first)
    assert [(c.kind, c.element) for c in found] == [(kind, element)]


def test_two_equal_releases_give_an_empty_list_that_says_what_it_means(
    first: Path, tmp_path: Path
) -> None:
    old, new, found = changes.compare(_next(first, tmp_path, LAYER, lambda data: None), first)
    assert found == []
    text = changes.render(old, new, found)
    assert text[1] == "      no change of the classes compared"
    assert text[2].startswith("      not compared: the data and every probe result; ")
    assert len(text) == 3


def test_another_expression_under_the_same_id_is_named_with_both(
    first: Path, tmp_path: Path
) -> None:
    old, new, found = changes.compare(_next(first, tmp_path, LAYER, _expression), first)
    text = changes.render(old, new, found)
    assert "            was: qtrly.total_qtrly_wages" in text
    assert "            now: qtrly.taxable_qtrly_wages" in text


def test_another_order_of_a_list_is_no_change(first: Path, tmp_path: Path) -> None:
    def reorder(data: dict[str, Any]) -> None:
        data["measures"].reverse()
        data["concepts"].reverse()
        data["entities"].reverse()

    assert changes.compare(_next(first, tmp_path, LAYER, reorder), first)[2] == []


def test_a_table_of_the_older_form_does_not_change_the_list(first: Path, tmp_path: Path) -> None:
    out = tmp_path / "v2"
    shutil.copytree(first, out)
    table = out / "semantic" / "employment-wages" / "generated" / "joins.tsv"
    lines = table.read_text(encoding="utf-8").splitlines()
    table.write_text("\n".join("\t".join(x.split("\t")[:6]) for x in lines), encoding="utf-8")
    assert changes.compare(out, first)[2] == []


def test_a_folder_that_is_no_release_is_not_compared(first: Path, tmp_path: Path) -> None:
    with pytest.raises(changes.ChangesError, match="VERSION does not read"):
        changes.compare(first, tmp_path)


def _untested(data: dict[str, Any]) -> None:
    reason = "No corpus item reads it."
    data["untested"].append({"kind": "measure", "id": "total_wages", "reason": reason})


def _field_type(data: dict[str, Any]) -> None:
    next(f for f in data["fields"] if f["name"] == "oty_month3_emplvl_chg")["type"] = "VARCHAR"


def _key_stated(data: dict[str, Any]) -> None:
    assert "expected" not in data["keys"]
    data["keys"]["expected"] = {"max": 1, "reason": "One key is known to repeat."}


def _key_changed(data: dict[str, Any]) -> None:
    data["keys"]["primary"] = data["keys"]["primary"][:-1]


def _hazard_applies(data: dict[str, Any]) -> None:
    assert "annual" not in data["applies_to"]
    data["applies_to"].append("annual")


MORE = [
    (LAYER, _untested, changes.OTHER, "measure total_wages"),
    (QTRLY, _field_type, changes.MEANING, "measure oty_employment_change"),
    (QTRLY, _key_stated, changes.OTHER, "entity qtrly"),
    (QTRLY, _key_changed, changes.MEANING, "entity qtrly"),
    ("registers/hazards/H-0002.yaml", _hazard_applies, changes.HAZARD, "entity annual"),
]


@pytest.mark.parametrize(("file", "edit", "kind", "element"), MORE)
def test_what_a_layer_reads_from_other_files_is_compared(
    first: Path, tmp_path: Path, file: str, edit: Any, kind: str, element: str
) -> None:
    _, _, found = changes.compare(_next(first, tmp_path, file, edit), first)
    assert [(c.kind, c.element) for c in found] == [(kind, element)]


def test_a_layer_that_left_and_a_layer_that_came_are_named(first: Path, tmp_path: Path) -> None:
    def rename(data: dict[str, Any]) -> None:
        data["id"] = "wages"

    _, _, found = changes.compare(_next(first, tmp_path, LAYER, rename), first)
    assert [(c.kind, c.layer, c.element) for c in found] == [
        (changes.REMOVED, "employment-wages", "layer"),
        (changes.ADDED, "wages", "layer"),
    ]


def test_an_id_that_repeats_stops_the_comparison(first: Path, tmp_path: Path) -> None:
    def twice(data: dict[str, Any]) -> None:
        data["measures"].append(_measure(data, "total_wages"))

    out = _next(first, tmp_path, LAYER, twice)
    with pytest.raises(changes.ChangesError, match="id total_wages repeats"):
        changes.compare(out, first)
    assert changes.lines(out, first) == [
        "CHANGES  not compared: employment-wages measures: id total_wages repeats"
    ]


def test_releases_of_two_schema_major_versions_are_not_compared(
    first: Path, tmp_path: Path
) -> None:
    out = _next(first, tmp_path, LAYER, lambda data: None)
    version = (out / "VERSION").read_text(encoding="utf-8")
    (out / "VERSION").write_text(
        version.replace(f"schema_version: {SCHEMA_VERSION}", "schema_version: 9.0.0"),
        encoding="utf-8",
    )
    major = SCHEMA_VERSION.split(".")[0]
    assert changes.lines(out, first) == [
        f"CHANGES  not compared: schema major versions differ ({major} and 9): "
        "releases are not compared across them"
    ]


def test_what_the_list_does_not_compare_gives_an_empty_list(first: Path, tmp_path: Path) -> None:
    """A changed evidence record, a field no measure, concept or join of the layer names, a
    removed corpus item and a derived file of another form are not in the list."""
    out = tmp_path / "v2"
    shutil.copytree(first, out)
    entity = load(out / QTRLY).data
    named = {name for e, name in _named(load(out / LAYER).data) if e == "qtrly"}
    spare = next(f for f in entity["fields"] if f["name"] not in named)
    spare["type"] = "VARCHAR"
    (out / QTRLY).write_text(dump_yaml(entity), encoding="utf-8")
    record = sorted((out / "evidence").rglob("*.yaml"))[0]
    record.write_text(record.read_text(encoding="utf-8") + "# read again\n", encoding="utf-8")
    sorted((out / "semantic" / "employment-wages" / "corpus").iterdir())[0].unlink()
    (out / "semantic" / "employment-wages" / "generated" / "joins.tsv").unlink()
    old, new, found = changes.compare(out, first)
    assert found == []
    assert changes.render(old, new, found)[1] == "      no change of the classes compared"


def _named(layer: dict[str, Any]) -> set[tuple[str, str]]:
    named: set[tuple[str, str]] = set()
    for item in [*layer["concepts"], *layer["measures"]]:
        named |= changes._refs(item)
    return named


def _lines(out: Path, previous: Path) -> tuple[int, list[str]]:
    result = runner.invoke(app, ["check", "--release", str(out), "--previous", str(previous)])
    return result.exit_code, result.stdout.splitlines()


def test_the_command_prints_the_list_before_the_verdict_and_keeps_the_verdict(
    first: Path, tmp_path: Path
) -> None:
    code, printed = _lines(_next(first, tmp_path, LAYER, _expression), first)
    at = printed.index(
        f"CHANGES  for a consumer since release 0.1.0 (framework {__version__}, "
        f"schemas {SCHEMA_VERSION}); they do not change the verdict"
    )
    assert printed[at + 1 : at + 5] == [
        "      same ID, other meaning (1)",
        "        employment-wages: measure total_wages: expression",
        "            was: qtrly.total_qtrly_wages",
        "            now: qtrly.taxable_qtrly_wages",
    ]
    assert printed[-2].startswith("      not compared: ")
    assert (code, printed[-1]) == (0, "gate: pass")


def test_the_command_prints_the_list_when_the_release_stage_fails(
    first: Path, tmp_path: Path
) -> None:
    out = _next(first, tmp_path, LAYER, _status)
    (out / "registers" / "findings" / "F-0013.yaml").unlink()
    code, printed = _lines(out, first)
    assert "FAIL  release (1)" in printed
    assert "        employment-wages: layer: status" in printed
    assert (code, printed[-1]) == (1, "gate: fail")


def test_without_a_previous_release_no_list_is_printed(first: Path) -> None:
    result = runner.invoke(app, ["check", "--release", str(first)])
    assert "CHANGES" not in result.stdout
    assert check(first).listed == ()


def test_a_release_an_older_framework_wrote_is_compared(first: Path, tmp_path: Path) -> None:
    """VERSION names another framework; the join table has the form it wrote (D-046)."""
    out = _next(first, tmp_path, LAYER, _add)
    older = tmp_path / "v0"
    shutil.copytree(first, older)
    version = (older / "VERSION").read_text(encoding="utf-8")
    (older / "VERSION").write_text(
        version.replace(f"framework_version: {__version__}", "framework_version: 0.3.1"),
        encoding="utf-8",
    )
    table = older / "semantic" / "employment-wages" / "generated" / "joins.tsv"
    rows = table.read_text(encoding="utf-8").splitlines()
    table.write_text("\n".join("\t".join(r.split("\t")[:6]) for r in rows) + "\n", encoding="utf-8")
    listed = check(out, older).listed
    assert listed[1] == (
        f"      this is release 0.1.0 (framework {__version__}, schemas {SCHEMA_VERSION}); "
        "only authored files are compared"
    )
    assert listed[2:4] == (
        "      added (1)",
        "        employment-wages: measure total_wages_again: new in the layer",
    )
