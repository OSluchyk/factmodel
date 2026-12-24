"""An entity of a layer of which every version is read on purpose: ``rows: all_versions`` (D-063).

The tables are those of ``test_rows_picked_by_a_join``: three versions of two persons, of which
person 1 has a closed one in MA. The layer ``visits`` reads the version of the day of a visit. The
layer ``history`` reads every version of the same entity file, and asks how many the table holds.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from factmodel import lookup, vocabulary
from factmodel.equivalence import harness
from factmodel.export import ossie
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model
from factmodel.model.types import LayerEntity
from factmodel.status import repeated, status
from tests.equivalence.test_rows_that_meet_more_than_one import _measure
from tests.gate.test_rows_picked_by_a_join import (
    CLINIC,
    LAYER,
    MANY_VISITS,
    PERSON,
    RULE,
    _change,
    _cli,
    _issues,
    _model,
    _relationship,
    _write,
    url,
)

__all__ = ["url"]  # a fixture

HISTORY = "semantic/history/layer.yaml"
EVERY = {"entity": "person", "rows": "all_versions", "current_row_rule": None}
VERSION = ["person_id", "valid_from"]
ASKS = {
    "versions-kept": "SELECT COUNT(person.sk) FROM person",
    "persons-ever": "SELECT COUNT(DISTINCT person.person_id) FROM person",
    "versions-by-state": (
        "SELECT person.state, COUNT(person.sk) FROM person GROUP BY person.state"
    ),
}
# filters the entity by the rule the layer lists, and by nothing else
CONSUMER = f"""
ASKS = {ASKS!r}

def compile(request, layer):
    (item,) = layer.entities
    where = f" WHERE {{item.current_row_rule}}" if item.current_row_rule else ""
    return ASKS[request["asks"]].replace(" FROM person", " FROM person" + where)
"""


def _at(fields: list[str], measure_id: str = "versions", **more: Any) -> dict[str, Any]:
    measure = _measure(measure_id, "person.sk", "count", "sk") | more
    return measure | {"grain": {"entity": "person", "fields": fields}}


def _history(tmp_path: Path, item: dict[str, Any] = EVERY) -> Path:
    """The model of the visits, with a second layer over ``person`` alone."""
    root = _model(tmp_path)
    _change(root, PERSON, lambda d: d["keys"].update(unique=[VERSION]))
    people = _at(VERSION, "people", expression="person.person_id", aggregation="count_distinct")
    _write(
        root,
        HISTORY,
        {
            "kind": "layer",
            "id": "history",
            "purpose": "Versions of persons.",
            "consumer": "history-sql",
            "status": "draft",
            "entities": [item],
            "concepts": [{"id": "state", "meaning": "The state.", "field": "person.state"}],
            "measures": [_at(VERSION), people],
        },
    )
    consumer = yaml.safe_load((root / "semantic/visits/consumer.yaml").read_text(encoding="utf-8"))
    consumer |= {"id": "history-sql", "layers": ["history"]}
    consumer["interface"] = "consumers/history/compile.py:compile"
    _write(root, "semantic/history/consumer.yaml", consumer)
    (root / "consumers" / "history").mkdir()
    (root / "consumers" / "history" / "compile.py").write_text(CONSUMER, encoding="utf-8")
    for name, query in ASKS.items():
        asked = {"id": name, "request": {"asks": name}, "reference": query, "mode": "same_rows"}
        _write(root, f"semantic/history/corpus/{name}.yaml", asked)
    return root


def _codes(root: Path) -> list[str]:
    return [code for code, _ in _issues(root)]


# --- what the value says -------------------------------------------------------------------------


def test_the_vocabulary_holds_the_three_values() -> None:
    assert vocabulary.load()["layer_rows"] == ("current", "picked_by_join", "all_versions")


def test_the_name_no_release_holds_is_gone() -> None:
    with pytest.raises(ValueError, match="layer_rows"):
        LayerEntity(entity="person", rows="current_row_rule", current_row_rule=RULE)


@pytest.mark.parametrize(
    ("rows", "by_rule"),
    [(None, True), ("current", True), ("picked_by_join", False), ("all_versions", False)],
)
def test_the_rule_picks_the_rows_of_the_first_value_only(rows: str | None, by_rule: bool) -> None:
    item = LayerEntity(entity="person", rows=rows, current_row_rule=None)
    assert item.read_by_rule is by_rule
    assert set(vocabulary.load()["layer_rows"]) == {"current", "picked_by_join", "all_versions"}


def test_two_layers_read_one_entity_file_in_two_ways(tmp_path: Path, url: str) -> None:
    """The version of the day in one layer and every version in the other, both ``reviewed``."""
    root = _history(tmp_path)
    for layer in ("visits", "history"):
        _cli("equivalence", "run", "--root", str(root), "--layer", layer)
        _cli("equivalence", "accept", "--root", str(root), "--layer", layer)
        _change(root, f"semantic/{layer}/layer.yaml", lambda d: d.update(status="reviewed"))
    _cli("project", "--root", str(root))
    assert "gate: pass" in _cli("check", "--root", str(root))
    text = (root / "generated" / "equivalence-history.md").read_text(encoding="utf-8")
    assert "D-062" not in text  # no join is due, so no reference misses one


def test_a_consumer_that_applies_a_rule_loses_the_closed_versions(tmp_path: Path, url: str) -> None:
    """The layer as the gate took it before, with the rule copied: the reference reads three
    versions and the consumer two. The persons are the same two either way."""
    root = _history(tmp_path, {"entity": "person", "current_row_rule": RULE})
    assert _codes(root) == []
    where = {"url": url, "source": "stats-db", "dialect": "sqlite", "ran_on": "2026-12-24"}
    result = harness.run(root, load_model(root), "history", **where)
    assert {i.id: i.outcome for i in result.items} == {
        "versions-kept": "fail",
        "persons-ever": "pass",
        "versions-by-state": "fail",
    }


def _accept(root: Path) -> None:
    _cli("equivalence", "run", "--root", str(root), "--layer", "history")
    _cli("equivalence", "accept", "--root", str(root), "--layer", "history")
    _change(root, HISTORY, lambda d: d.update(status="reviewed"))


def test_no_stage_sees_queries_that_apply_the_rule_all_the_same(tmp_path: Path, url: str) -> None:
    """A known limit. The consumer and every reference leave the closed version out, which the
    layer says they do not: they agree, and nothing compares them with the layer."""
    root = _history(tmp_path)
    ruled = {k: v.replace(" FROM person", f" FROM person WHERE {RULE}") for k, v in ASKS.items()}
    for name, query in ruled.items():
        path = f"semantic/history/corpus/{name}.yaml"
        _change(root, path, lambda d, query=query: d.update(reference=query))
    compiled = f"def compile(request, layer):\n    return {ruled!r}[request['asks']]\n"
    (root / "consumers" / "history" / "compile.py").write_text(compiled, encoding="utf-8")
    _accept(root)
    assert _codes(root) == []


def test_the_value_ends_the_check_of_a_reference_without_the_join(tmp_path: Path, url: str) -> None:
    """A known limit, and the reason ``fact status`` names the entity. The layer of the visits
    has a reference that reads the persons alone: an error with the join that picks (D-062), and
    none once the layer says that every version is read."""
    root = _model(tmp_path)
    _change(root, PERSON, lambda d: d["keys"].update(unique=[VERSION]))
    alone = {"reference": ASKS["versions-by-state"], "id": "alone", "request": {"by": "state"}}
    _write(root, "semantic/visits/corpus/alone.yaml", alone | {"mode": "same_predicate"})
    where = {"url": url, "source": "stats-db", "dialect": "sqlite", "ran_on": "2026-12-24"}

    def outcome() -> str:
        items = harness.run(root, load_model(root), "visits", **where).items
        return next(i.outcome for i in items if i.id == "alone")

    assert outcome() == "error"
    _change(root, LAYER, lambda d: d["entities"].__setitem__(1, EVERY))
    assert outcome() == "fail"  # the consumer writes another query; the reference is not judged
    assert any("every version is read: 1" in line for line in status(root).lines())


def test_a_change_of_the_value_ends_the_accepted_run(tmp_path: Path, url: str) -> None:
    root = _history(tmp_path)
    _accept(root)
    assert _codes(root) == []
    copied = {"entity": "person", "current_row_rule": RULE}
    _change(root, HISTORY, lambda d: d.update(entities=[copied]))
    assert _codes(root) == ["stale_accepted"]


# --- the entity it is for ------------------------------------------------------------------------


def _keys(**keys: Any) -> Callable[[Path], None]:
    def edit(doc: dict[str, Any]) -> None:
        doc["keys"].update(keys)
        absent = [k for k, v in keys.items() if v is None and k != "current_row_rule"]
        for name in absent:
            del doc["keys"][name]

    return lambda root: _change(root, PERSON, edit)


def _also(item: dict[str, Any]) -> Callable[[Path], None]:
    return lambda root: _change(root, HISTORY, lambda d: d["entities"].append(item))


NO_VERSIONS = "'person' has no current-row rule and states no versions"
TWICE = "'person' is listed more than once"


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        pytest.param(_keys(), None, id="a rule and versions"),
        pytest.param(_keys(versions=None, version_of=None), None, id="a rule alone"),
        pytest.param(_keys(versions="none", version_of=None), None, id="soft-deleted rows"),
        pytest.param(_keys(current_row_rule=None), None, id="versions and no rule"),
        pytest.param(
            _keys(current_row_rule=None, versions="per_snapshot"), None, id="a copy for each load"
        ),
        pytest.param(
            _keys(current_row_rule=None, versions=None, version_of=None), NO_VERSIONS, id="neither"
        ),
        pytest.param(
            _keys(current_row_rule=None, versions="none", version_of=None),
            NO_VERSIONS,
            id="one row per thing",
        ),
        pytest.param(_also({"entity": "person", "current_row_rule": RULE}), TWICE, id="twice"),
        pytest.param(
            _also({"entity": "person", "rows": "current", "current_row_rule": RULE}),
            TWICE,
            id="twice, the other said",
        ),
    ],
)
def test_the_entity_has_versions_and_is_listed_once(
    tmp_path: Path, edit: Callable[[Path], None], why: str | None
) -> None:
    root = _history(tmp_path)
    # the layer of the visits needs the rule: it is not asked here
    _change(root, LAYER, lambda d: d.update(entities=[d["entities"][0]], joins=[], concepts=[]))
    edit(root)
    found = _issues(root)
    assert [code for code, _ in found] == (["rows_not_versions"] if why else [])
    assert why is None or found[0][1].startswith(why)


def test_a_layer_that_lists_it_twice_with_the_value_fails_for_each(tmp_path: Path) -> None:
    root = _history(tmp_path)
    _also(EVERY)(root)
    assert _codes(root) == ["rows_not_versions"] * 2


@pytest.mark.parametrize("rule", [RULE, "valid_to IS NOT NULL"])
def test_a_rule_beside_the_value_fails(tmp_path: Path, rule: str) -> None:
    root = _history(tmp_path, EVERY | {"current_row_rule": rule})
    assert _issues(root) == [
        ("current_row_rule", "current_row_rule of 'person' is not null, and every row is read")
    ]


# --- the grain of a measure ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "names_a_version"),
    [
        (["sk"], True),
        (VERSION, True),
        (["valid_from", "person_id"], True),
        (["person_id", "valid_from", "state"], True),
        (["person_id"], False),
        (["valid_from"], False),
        (["state"], False),
        (["person_id", "state"], False),
    ],
)
def test_the_grain_names_a_version(
    tmp_path: Path, fields: list[str], names_a_version: bool
) -> None:
    root = _history(tmp_path)
    _change(root, HISTORY, lambda d: d.update(measures=[_at(fields)]))
    declared = "holds no declared key of 'person', which are: (sk) or (person_id, valid_from)"
    expected = [] if names_a_version else [("version_grain", f"the grain of 'versions' {declared}")]
    assert _issues(root) == expected
    # read by its rule, the same grain is not asked
    current = {"entity": "person", "rows": "current", "current_row_rule": RULE}
    _change(root, HISTORY, lambda d: d.update(entities=[current]))
    assert _issues(root) == []


@pytest.mark.parametrize(
    ("primary", "unique", "declared"),
    [(["sk"], None, "(sk)"), ([], None, "none"), ([], [["sk"]], "(sk)")],
)
def test_only_a_declared_key_names_a_version(
    tmp_path: Path, primary: list[str], unique: list[list[str]] | None, declared: str
) -> None:
    """An entity with no key writes ``primary: []``: no grain names a version of it."""
    root = _history(tmp_path)
    _keys(primary=primary, unique=unique)(root)
    found = _issues(root)
    assert [code for code, _ in found] == ["version_grain"] * 2
    assert all(message.endswith(f"which are: {declared}") for _, message in found)


NESTED = {"name": "from", "path": "ctx.from", "type": "INTEGER", "nullable": False}


@pytest.mark.parametrize(
    ("primary", "unique", "fields", "said"),
    [
        ([["ctx.from"]], None, ["sk"], "not checked"),
        ([["person_id", "ctx.from"]], None, ["person_id"], "not checked"),
        ([["ctx.from"]], [["person_id", "ctx.from"]], ["person_id"], "not checked"),
        ([["ctx.from"]], [["sk"]], ["sk"], "names a version"),
        ([["ctx.from"]], [["sk"]], ["person_id"], "which are: (sk)"),
    ],
)
def test_a_key_on_a_nested_field_cannot_be_named_by_a_grain(
    tmp_path: Path,
    primary: list[list[str]],
    unique: list[list[str]] | None,
    fields: list[str],
    said: str,
) -> None:
    """``grain.fields`` takes a name and no path (D-050). Where every key holds a path no grain
    could pass, so the gate does not ask, and says so."""
    root = _history(tmp_path)
    _change(root, PERSON, lambda d: d["fields"].append(NESTED | {"meaning": "The first day."}))
    _keys(primary=primary[0], unique=unique)(root)
    _change(root, HISTORY, lambda d: d.update(measures=[_at(fields)]))
    found = _issues(root)
    lines = [n for n in run_gate(root).not_checked if "names a version of 'person'" in n.what]
    assert len(lines) == (1 if said == "not checked" else 0)
    if said.startswith("which"):
        assert [code for code, _ in found] == ["version_grain"] and found[0][1].endswith(said)
    else:
        assert found == []


def test_a_key_with_stated_duplicates_is_taken_as_declared(tmp_path: Path) -> None:
    """A known limit: the key names a person, the model says that it repeats, and it passes."""
    root = _history(tmp_path)
    stated = {"duplicate_keys": 1, "reason": "A person has a row for each version."}
    _keys(primary=["person_id"], unique=None, expected=stated)(root)
    _change(root, HISTORY, lambda d: d.update(measures=[_at(["person_id"])]))
    assert _issues(root) == []


def test_every_item_of_the_layer_is_looked_at(tmp_path: Path) -> None:
    """The entity stands second, and the measure at its grain after one of the visits."""
    root = _history(tmp_path)
    _change(root, LAYER, lambda d: d["entities"].__setitem__(1, EVERY))
    _change(root, LAYER, lambda d: d["measures"].append(_at(["person_id"])))
    ((code, message),) = _issues(root)
    assert code == "version_grain" and message.startswith("the grain of 'versions'")


def test_a_measure_of_another_entity_is_not_asked(tmp_path: Path) -> None:
    """The visits joined to every version of their person: the grain is the visit. The join
    repeats it, which is another question (D-060), asked of a ``reviewed`` layer."""
    root = _history(tmp_path)
    _change(
        root,
        LAYER,
        lambda d: d.update(
            entities=[d["entities"][0], EVERY, d["entities"][2]],
            joins=["visit.to-every-version", CLINIC],
        ),
    )
    assert _issues(root) == []
    (found,) = repeated(load_model(root))
    assert (found.layer, found.open) == ("visits", ("amount over visit.to-every-version",))
    _write(root, "registers/hazards/H-0001.yaml", MANY_VISITS)

    def answer(doc: dict[str, Any]) -> None:
        doc["hazards"] = ["H-0001"]
        doc["measures"][0]["hazards"] = ["H-0001"]

    _change(root, LAYER, answer)
    (found,) = repeated(load_model(root))
    assert len(found.open) == 1  # the hazard is about the visit, not about what multiplies


def test_a_join_by_the_day_may_reach_it(tmp_path: Path) -> None:
    root = _history(tmp_path)
    _change(root, LAYER, lambda d: d["entities"].__setitem__(1, EVERY))
    assert _issues(root) == []
    _relationship(cardinality="many_to_many")(root)
    assert _issues(root) == []


# --- what the commands say -----------------------------------------------------------------------


def test_status_names_the_entity_and_asks_no_rule_of_it(tmp_path: Path) -> None:
    root = _history(tmp_path)
    found = status(root)
    lines = found.lines()
    at = lines.index("layer entities of which every version is read: 1")
    assert lines[at + 1] == "  history: person"
    layers = {layer.id: {e.name for e in layer.elements} for layer in found.layers}
    assert "current row rule of person" not in layers["history"]
    _change(root, HISTORY, lambda d: d.update(entities=[{"entity": "person"} | _BY_RULE]))
    found = status(root)
    assert not any("every version" in line for line in found.lines())
    layers = {layer.id: {e.name for e in layer.elements} for layer in found.layers}
    assert "current row rule of person" in layers["history"]


_BY_RULE = {"rows": "current", "current_row_rule": RULE}


def test_versions_with_no_rule_fit_a_layer_that_reads_them_all(tmp_path: Path) -> None:
    root = _history(tmp_path)
    _keys(current_row_rule=None)(root)
    without = [line for line in status(root).versions if line.startswith("history")]
    assert without == []
    _change(root, HISTORY, lambda d: d.update(entities=[EVERY | {"rows": "current"}]))
    (listed,) = [line for line in status(root).versions if line.startswith("history")]
    assert listed.startswith("history: person holds more than one row per thing")


def test_lookup_says_that_every_version_is_read(tmp_path: Path) -> None:
    lines = lookup.layer(load_model(_history(tmp_path)), "history")
    said = "  person = person; current row: none, every version is read; default filters: -"
    assert said in lines


def test_the_ossie_export_writes_the_value_and_no_rule(tmp_path: Path) -> None:
    model = load_model(_history(tmp_path))
    (text,) = ossie.export(model, "history", "0.2.0.dev0").files.values()
    (dataset,) = yaml.safe_load(text)["datasets"]
    said = json.loads(dataset["custom_extensions"][0]["data"])
    assert (said["rows"], said["current_row_rule"]) == ("all_versions", None)


def test_the_dbt_export_writes_the_table_with_no_filter(tmp_path: Path) -> None:
    root = _history(tmp_path)
    out = str(tmp_path / "dbt")
    _cli("export", "--target", "dbt", "--layer", "history", "--out", out, "--root", str(root))
    written = "".join(p.read_text(encoding="utf-8") for p in Path(out).rglob("*.*"))
    assert "person" in written and RULE not in written
