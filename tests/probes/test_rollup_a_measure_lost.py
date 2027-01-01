"""D-087: a hierarchy keeps no measurement of a rollup that no measure declares over it any more.

The gate compared a cited record with the probe file of the model. A rollup that is taken off its
measure gets no probe, so its old measurement stood while the old file was there, and for good
once it was removed.
"""

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import inspect_model
from factmodel.probes import GENERATED_HEADER, NO_EQUALITY, probe_id
from tests.gate.test_layers import _edit
from tests.model.helpers import dump
from tests.probes.test_join_that_compares_nothing import _cli
from tests.probes.test_join_without_an_equality import STATES as GENERATED
from tests.probes.test_join_without_an_equality import _issues, _named, _tree, each_state
from tests.probes.test_value_set_without_a_list import _qcew

TITLES = "physical/entities/area_titles.yaml"
ANNUAL = "physical/entities/annual.yaml"
LAYER = "semantic/employment-wages/layer.yaml"
HAZARD = "registers/hazards/H-0001.yaml"
DAYS = ("2026-10-27", "2026-11-28")
PROBE = "rollup-annual-employment-area-titles-in-state"
MONTH3 = "rollup-employment-month3-area-titles-in-state"
ITEM = "  - {hierarchy: area_titles.in-state, field: area_fips, suppressed: suppressed_annual}\n"
OFF = f"  rollups:\n{ITEM}"
OFF_MONTH3 = "  - {hierarchy: area_titles.in-state, field: area_fips, suppressed: suppressed}\n"
MEASURE = {
    "id": "annual_employment",
    "meaning": "Employment, a second time.",
    "expression": "annual.annual_avg_emplvl",
    "aggregation": "sum",
    "grain": {"entity": "annual", "fields": ["area_fips", "own_code", "year"]},
}
ROLLUP = {"hierarchy": "area_titles.in-state", "field": "area_fips"}


def _gone(probe: str, file: str = TITLES) -> list[tuple[str, str, str]]:
    return [("probe_gone", file, f"ev-{probe}-{day}") for day in DAYS]


def _cited(probe: str) -> list[str]:
    return [f"ev-{probe}-{day}" for day in DAYS]


def _change(root: Path, file: str, change: Callable[[dict[str, Any]], object]) -> None:
    doc = load(root / file).data
    change(doc)
    (root / file).write_text(dump(doc), encoding="utf-8")
    assert inspect_model(root).left_out() == []


def _relationship(doc: dict[str, Any], key: str) -> dict[str, Any]:
    return next(rel for rel in doc["relationships"] if rel["key"] == key)


def _cite(root: Path, key: str, *add: str, take: tuple[str, ...] = ()) -> None:
    """The ``evidence`` of a relationship of ``area_titles`` with records added and taken off."""

    def change(doc: dict[str, Any]) -> None:
        rel = _relationship(doc, key)
        rel["evidence"] = [ref for ref in rel["evidence"] if ref not in take] + list(add)

    _change(root, TITLES, change)


def _twin(root: Path, *cited: str) -> None:
    """``in_state`` after ``in-state``: a rollup over it has the same probe ID."""

    def change(doc: dict[str, Any]) -> None:
        twin = _relationship(doc, "in-state") | {"key": "in_state"}
        doc["relationships"].append(twin | {"evidence": ["ev-doc-area-codes", *cited]})

    _change(root, TITLES, change)


def _add_measure(root: Path, *rollups: dict[str, str], **more: str) -> None:
    measure = MEASURE | more | ({"rollups": list(rollups)} if rollups else {})
    _change(root, LAYER, lambda doc: doc["measures"].append(measure))


def _second_layer(root: Path, *rollups: dict[str, str]) -> None:
    """A layer of its own with a measure ``annual_employment``."""
    layer = {
        "kind": "layer",
        "id": "second",
        "purpose": "Employment by area.",
        "consumer": "measure-sql",
        "status": "draft",
        "entities": [{"entity": "annual", "current_row_rule": None}],
        "measures": [MEASURE | ({"rollups": list(rollups)} if rollups else {})],
    }
    (root / "semantic/second").mkdir()
    (root / "semantic/second/layer.yaml").write_text(dump(layer), encoding="utf-8")
    assert inspect_model(root).left_out() == []


def _stamp(root: Path) -> None:
    """The record of 2026-11-28 names the fingerprint of the probe as it is."""
    name = f"evidence/probes/{PROBE}@{DAYS[1]}.yaml"
    scratch = root.parent / "scratch"
    shutil.copytree(root, scratch)
    _cli("migrate", "--stamp-probe-fingerprints", "--root", str(scratch))
    shutil.copyfile(scratch / name, root / name)
    assert "probe_fingerprint" in (root / name).read_text(encoding="utf-8")


@each_state
@pytest.mark.parametrize("stamped", [False, True], ids=["no fingerprint", "a fingerprint"])
def test_a_hierarchy_does_not_keep_the_measurement(
    tmp_path: Path, state: str, stamped: bool
) -> None:
    root = _qcew(tmp_path)
    if stamped:
        _stamp(root)
    _edit(root, OFF, "", LAYER)
    GENERATED[state](root)
    assert (root / f"probes/{PROBE}.yaml").is_file() is (state == "none")
    before = _tree(root)
    assert _named(root) == _gone(PROBE)
    assert _tree(root) == before
    text = (root / TITLES).read_text(encoding="utf-8")
    line = text[: text.index("  evidence:", text.index("- key: in-state\n"))].count("\n") + 1
    for issue in _issues(root):
        assert (issue.line, issue.column) == (line, 3)
        assert "the measure annual_employment declares no rollup" in issue.message
        assert "area_titles.in-state" in issue.message
        assert issue.hint == "remove the citation; the record itself stays"


@each_state
def test_a_rollup_that_changed_before_has_no_other_issue(tmp_path: Path, state: str) -> None:
    """With no generation the file on disk is the one of the rollup between the two. The hazard
    that cites the records is judged by that file, as before."""
    root = _qcew(tmp_path)
    _stamp(root)
    changed = ITEM.replace(", suppressed: suppressed_annual", "")
    _edit(root, ITEM, changed, LAYER)
    GENERATED["full"](root)
    both = [("probe_changed", file, ref) for file in (TITLES, HAZARD) for ref in _cited(PROBE)]
    assert _named(root) == both
    _edit(root, f"  rollups:\n{changed}", "", LAYER)
    GENERATED[state](root)
    hazard = [item for item in both if item[1] == HAZARD] if state == "none" else []
    assert _named(root) == hazard + _gone(PROBE)


@each_state
def test_taking_the_citations_off_ends_the_failure(tmp_path: Path, state: str) -> None:
    """The hazard keeps its own."""
    root = _qcew(tmp_path)
    _edit(root, OFF, "", LAYER)
    _cite(root, "in-state", take=tuple(_cited(PROBE)))
    GENERATED[state](root)
    assert PROBE in (root / HAZARD).read_text(encoding="utf-8")
    assert _issues(root) == ()


@each_state
@pytest.mark.parametrize("file", [f"probes/{PROBE}.yaml", "mine/rollup.yaml"])
def test_a_probe_written_by_hand_speaks_for_its_id(tmp_path: Path, state: str, file: str) -> None:
    """It is known by its ID: its file may have another name and stand outside ``probes/``."""
    root = _qcew(tmp_path)
    _edit(root, OFF, "", LAYER)
    _edit(root, f"{GENERATED_HEADER}\n", "", f"probes/{PROBE}.yaml")
    (root / "mine").mkdir()
    (root / f"probes/{PROBE}.yaml").rename(root / file)
    GENERATED[state](root)
    assert _issues(root) == ()


@each_state
def test_each_rollup_is_judged_for_itself(tmp_path: Path, state: str) -> None:
    """``employment_month3`` keeps its rollup over another hierarchy, and its records there."""
    root = _qcew(tmp_path)
    _edit(root, OFF_MONTH3, "", LAYER)
    GENERATED[state](root)
    assert _named(root) == _gone(MONTH3)
    _edit(root, OFF, "", LAYER)
    GENERATED[state](root)
    assert _named(root) == _gone(PROBE) + _gone(MONTH3)
    for issue in _issues(root):
        measure = "annual_employment" if PROBE in issue.message else "employment_month3"
        assert f"the measure {measure} declares no rollup" in issue.message


@each_state
def test_an_id_that_is_cut_is_known(tmp_path: Path, state: str) -> None:
    root = _qcew(tmp_path)
    long = "m" * 48
    probe = probe_id("rollup", long, "area_titles", "in-state")
    assert len(probe) == 64
    for path in (root / "semantic").rglob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        path.write_text(text.replace("annual_employment", long), encoding="utf-8")
    for day in DAYS:
        _edit(root, f"probe: {PROBE}\n", f"probe: {probe}\n", f"evidence/probes/{PROBE}@{day}.yaml")
    GENERATED["full"](root)
    assert (root / f"probes/{probe}.yaml").is_file()
    assert _issues(root) == ()
    _edit(root, OFF, "", LAYER)
    GENERATED[state](root)
    assert _named(root) == _gone(PROBE)


@each_state
@pytest.mark.parametrize("cited", [False, True], ids=["not cited there", "cited there too"])
def test_a_relationship_with_the_same_probe_id_does_not_count(
    tmp_path: Path, state: str, cited: bool
) -> None:
    root = _qcew(tmp_path)
    _twin(root, *(_cited(PROBE) if cited else []))
    _edit(root, ITEM, ITEM.replace("in-state", "in_state"), LAYER)
    GENERATED[state](root)
    assert (root / f"probes/{PROBE}.yaml").is_file()
    assert _named(root) == _gone(PROBE)
    doc = load(root / TITLES)
    assert {i.line for i in _issues(root)} == {doc.position(["relationships", 0, "evidence"])[0]}
    _cite(root, "in-state", take=tuple(_cited(PROBE)))
    assert _issues(root) == ()


def test_a_hierarchy_the_model_lacks_declares_nothing(tmp_path: Path) -> None:
    """``area_titles.in_state`` is not ``area_titles.in-state``; the stage ``layers`` names it."""
    root = _qcew(tmp_path)
    _edit(root, ITEM, ITEM.replace("in-state", "in_state"), LAYER)
    assert _named(root) == _gone(PROBE)
    codes = {stage.name: {i.code for i in stage.issues} for stage in run_gate(root).stages}
    assert "bad_rollup" in codes["layers"]


@each_state
def test_one_measure_that_declares_it_is_enough(tmp_path: Path, state: str) -> None:
    """``annual-employment`` gives the probe the ID that ``annual_employment`` gives it."""
    root = _qcew(tmp_path)
    _edit(root, OFF, "", LAYER)
    _add_measure(root, ROLLUP, id="annual-employment")
    GENERATED[state](root)
    assert _issues(root) == ()
    _change(root, LAYER, lambda doc: doc["measures"][-1].pop("rollups"))
    GENERATED[state](root)
    assert _named(root) == _gone(PROBE)
    for issue in _issues(root):
        assert "none of the measures annual-employment, annual_employment " in issue.message


@each_state
def test_two_layers_with_a_measure_of_one_id(tmp_path: Path, state: str) -> None:
    root = _qcew(tmp_path)
    _edit(root, OFF, "", LAYER)
    _second_layer(root, ROLLUP)
    GENERATED[state](root)
    assert _issues(root) == ()
    (root / "semantic/second/layer.yaml").unlink()
    (root / "semantic/second").rmdir()
    _second_layer(root)
    GENERATED[state](root)
    assert _named(root) == _gone(PROBE)
    for issue in _issues(root):
        assert "the measure annual_employment declares no rollup" in issue.message


@pytest.mark.parametrize("first", [True, False], ids=["the first", "the second"])
def test_one_layer_with_a_measure_id_twice(tmp_path: Path, first: bool) -> None:
    """Whichever of the two declares the rollup keeps the citation."""
    root = _qcew(tmp_path)
    if first:
        _add_measure(root)
    else:
        _edit(root, OFF, "", LAYER)
        _add_measure(root, ROLLUP)
    assert _issues(root) == ()

    def off(doc: dict[str, Any]) -> None:
        for measure in doc["measures"]:
            if measure["id"] == "annual_employment":
                measure.pop("rollups", None)

    _change(root, LAYER, off)
    assert _named(root) == _gone(PROBE)


@pytest.mark.parametrize("change", ["unresolved", "a target set"])
def test_the_form_of_the_relationship_does_not_count(tmp_path: Path, change: str) -> None:
    """``status: unresolved`` does not end the failure while the citation stands."""
    root = _qcew(tmp_path)
    _edit(root, OFF, "", LAYER)
    more: dict[str, Any] = {"status": "unresolved"}
    if change == "a target set":
        more = {"to": ["area_titles", "industry_titles"]}

    def edit(doc: dict[str, Any]) -> None:
        rel = _relationship(doc, "in-state")
        rel.update(more)
        if change == "a target set":
            rel["join"] = {"area_titles": rel["join"], "industry_titles": rel["join"]}

    _change(root, TITLES, edit)
    assert _named(root) == _gone(PROBE)


def test_a_rename_that_keeps_the_probe_id_changes_nothing(tmp_path: Path) -> None:
    root = _qcew(tmp_path)

    def edit(doc: dict[str, Any]) -> None:
        (measure,) = (m for m in doc["measures"] if m["id"] == "annual_employment")
        measure["id"] = "annual-employment"

    _change(root, LAYER, edit)
    assert _issues(root) == ()
    _change(root, LAYER, lambda doc: [m.pop("rollups", None) for m in doc["measures"]])
    assert set(_gone(PROBE)) <= set(_named(root))


@each_state
def test_a_retracted_record_is_not_named(tmp_path: Path, state: str) -> None:
    root = _qcew(tmp_path)
    _edit(root, OFF, "", LAYER)
    _, new = _cited(PROBE)
    more = {"status": "retracted", "named_error": "Read on a copy.", "superseded_by": new}
    _change(
        root, f"evidence/probes/{PROBE}@{DAYS[0]}.yaml", lambda doc: doc["records"][0].update(more)
    )
    GENERATED[state](root)
    assert _named(root) == [("probe_gone", TITLES, new)]


@each_state
def test_the_source_of_the_grain_entity_does_not_count(tmp_path: Path, state: str) -> None:
    root = _qcew(tmp_path)
    _edit(root, OFF, "", LAYER)
    _edit(root, "source: qcew-duckdb-real\n", "", ANNUAL)
    skipped = "skipped annual: the entity names no source with a dialect"
    assert skipped in _cli("probe", "generate", "--root", str(root))
    GENERATED[state](root)
    assert [name for name in _named(root) if name[1] == TITLES] == _gone(PROBE)


@each_state
@pytest.mark.parametrize("change", ["renamed", "taken out"])
def test_a_measure_the_model_lacks_says_nothing(tmp_path: Path, state: str, change: str) -> None:
    """No measure gives the ID any more, so nothing says where the records come from."""
    root = _qcew(tmp_path)

    def edit(doc: dict[str, Any]) -> None:
        (measure,) = (m for m in doc["measures"] if m["id"] == "annual_employment")
        if change == "renamed":
            measure["id"] = "annual_jobs"
        else:
            doc["measures"].remove(measure)

    _change(root, LAYER, edit)
    GENERATED[state](root)
    assert _issues(root) == ()


@each_state
def test_a_citation_on_another_relationship_is_not_judged(tmp_path: Path, state: str) -> None:
    """Nor is the ``scope_admission`` of the hierarchy itself."""
    root = _qcew(tmp_path)
    _edit(root, OFF, "", LAYER)
    _cite(root, "in-state", take=tuple(_cited(PROBE)))
    _cite(root, "in-msa", *_cited(PROBE))
    admission = {"basis": "unique_target", "evidence": _cited(PROBE)}
    _change(
        root, TITLES, lambda doc: _relationship(doc, "in-state").update(scope_admission=admission)
    )
    GENERATED[state](root)
    assert _issues(root) == ()


@each_state
def test_a_declared_rollup_without_a_probe_is_judged_as_before(tmp_path: Path, state: str) -> None:
    root = _qcew(tmp_path)
    _change(root, TITLES, lambda doc: _relationship(doc, "in-state").update(status="unresolved"))
    GENERATED[state](root)
    assert (root / f"probes/{PROBE}.yaml").is_file() is (state == "none")
    assert _issues(root) == ()


def test_one_id_of_two_pairs_is_judged_where_it_is_cited(tmp_path: Path) -> None:
    """``annual`` over ``area-titles.x`` and ``annual-area`` over ``titles.x`` share an ID."""
    root = _qcew(tmp_path)
    shared = probe_id("rollup", "annual", "area_titles", "x")
    assert shared == probe_id("rollup", "annual-area", "titles", "x")
    titles = load(root / TITLES).data
    titles |= {"id": "titles", "physical_name": "titles"}
    del titles["records"]
    titles["relationships"] = [_relationship(titles, "in-state") | {"key": "x", "to": "titles"}]
    join = titles["relationships"][0]["join"].replace("area_titles.", "titles.")
    titles["relationships"][0] |= {"join": join, "evidence": _cited(PROBE)}
    (root / "physical/entities/titles.yaml").write_text(dump(titles), encoding="utf-8")

    def add(doc: dict[str, Any]) -> None:
        hierarchy = _relationship(doc, "in-state") | {"key": "x", "evidence": _cited(PROBE)}
        doc["relationships"].append(hierarchy)

    _change(root, TITLES, add)
    for day in DAYS:
        path = f"evidence/probes/{PROBE}@{day}.yaml"
        _edit(root, f"probe: {PROBE}\n", f"probe: {shared}\n", path)
    _add_measure(root, ROLLUP | {"hierarchy": "area_titles.x"}, id="annual")
    _add_measure(root, id="annual-area")
    assert _named(root) == _gone(PROBE, "physical/entities/titles.yaml")


def test_a_relationship_can_lose_its_join_probes_and_a_rollup(tmp_path: Path) -> None:
    """Each record is named with the reason of its own probe (D-076)."""
    root = _qcew(tmp_path)
    _edit(root, OFF, "", LAYER)
    join = (
        "area_titles.area_fips = industry_titles.industry_code "
        "AND area_titles.area_fips = area_titles.area_title"
    )

    def change(doc: dict[str, Any]) -> None:
        _relationship(doc, "in-state").update(to="industry_titles", join=join)

    _change(root, TITLES, change)
    joins = "join-match-area-titles-in-state"
    assert _named(root) == sorted(_gone(joins) + _gone(PROBE))
    for issue in _issues(root):
        assert (NO_EQUALITY in issue.message) is (joins in issue.message)


@pytest.mark.parametrize("change", ["a file that does not load", "a key twice"])
def test_nothing_is_judged_while_the_model_lacks_a_part(tmp_path: Path, change: str) -> None:
    """As for a join (D-076): the part may hold a measure that declares the rollup."""
    root = _qcew(tmp_path)
    _edit(root, OFF, "", LAYER)
    if change == "a key twice":
        _edit(root, "- key: in-msa\n", "- key: in-state\n", TITLES)
    else:
        _second_layer(root, ROLLUP)
        _edit(root, "id: second\n", "id: second\nnosuch: 1\n", "semantic/second/layer.yaml")
    assert inspect_model(root).left_out()
    assert "probe_gone" not in {issue.code for issue in _issues(root)}
