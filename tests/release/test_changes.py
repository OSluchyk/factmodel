"""The prototype list of what changed for a consumer between two releases: pairs of QCEW
releases whose difference is known by construction, one pair per class, give that class and
no other; two equal releases give an empty list that says what it means."""

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factmodel.io.yaml_strict import load
from factmodel.release import changes
from factmodel.release.build import build
from factmodel.repo import dump_yaml

ROOT = Path(__file__).resolve().parents[2]
LAYER = "semantic/employment-wages/layer.yaml"
QTRLY = "physical/entities/qtrly.yaml"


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
    assert "no change of the classes compared" in text
    assert "Not compared: the data and every probe result" in text


def test_another_expression_under_the_same_id_is_named_with_both(
    first: Path, tmp_path: Path
) -> None:
    old, new, found = changes.compare(_next(first, tmp_path, LAYER, _expression), first)
    text = changes.render(old, new, found)
    assert "was: qtrly.total_qtrly_wages" in text
    assert "now: qtrly.taxable_qtrly_wages" in text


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
    with pytest.raises(changes.ChangesError, match="the folder is no release"):
        changes.compare(first, tmp_path)
