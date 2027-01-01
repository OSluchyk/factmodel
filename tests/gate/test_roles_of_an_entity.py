"""An entity that a layer reads in several roles, each under a name of its own (D-053, D-063).

The tables are those of ``test_rows_picked_by_a_join``: three versions of two persons, and person 1
moved from MA to TX. One layer reads ``person`` three times: the version of the day of a visit, the
open version, and every version. Each check of a layer holds for each role apart.
"""

import re
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from factmodel import lookup, migrate, probes
from factmodel.cli import app
from factmodel.core import fan_out, roles
from factmodel.core.derived import Unmatched, layer_join_rows, unmatched
from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.export import dbt, ossie
from factmodel.gate.runner import run_gate
from factmodel.gate.stages.layers import PINNED_PICKED, PINNED_ROLES, inherited_hazards
from factmodel.model.loader import inspect_model, load_model
from factmodel.model.types import LayerEntity
from factmodel.status import measurement, status
from tests.equivalence.test_rows_that_meet_more_than_one import _entity, _link, _measure
from tests.gate.test_rows_picked_by_a_join import (
    CLINIC,
    LAYER,
    MANY_VISITS,
    OF_THE_DAY,
    PERSON,
    RANGE,
    RULE,
    VISIT,
    _change,
    _cli,
    _issues,
    _model,
    _run,
    _write,
    runner,
    url,
)

__all__ = ["url"]  # a fixture

ROOT = Path(__file__).resolve().parents[2]

AT = {
    "entity": "person",
    "role": "person_at_visit",
    "rows": "picked_by_join",
    "current_row_rule": None,
}
NOW = {"entity": "person", "role": "current_person", "rows": "current", "current_row_rule": RULE}
EVERY = {
    "entity": "person",
    "role": "person_version",
    "rows": "all_versions",
    "current_row_rule": None,
}
VISITS = {"entity": "visit", "current_row_rule": None}
TO_AT = {"join": "visit.to-version", "to": "person_at_visit"}
TO_NOW = {"join": "visit.to-current", "to": "current_person"}
BY_ID = "visit.person_id = person.person_id AND person.valid_to IS NULL"
ON_AT = RANGE.replace("person.", "person_at_visit.")
ON_NOW = BY_ID.replace("person.", "current_person.")
AT_VISIT = f"visit LEFT JOIN person AS person_at_visit ON {ON_AT}"
NOWADAYS = f"visit LEFT JOIN person AS current_person ON {ON_NOW}"
ASKS = {
    "by-state-of-the-day": (
        f"SELECT person_at_visit.state, SUM(visit.amount) FROM {AT_VISIT} "
        "GROUP BY person_at_visit.state"
    ),
    "by-state-now": (
        f"SELECT current_person.state, SUM(visit.amount) FROM {NOWADAYS} "
        "GROUP BY current_person.state"
    ),
    "of-persons-who-moved": (
        f"SELECT SUM(visit.amount) FROM visit JOIN person AS person_at_visit ON {ON_AT} "
        f"JOIN person AS current_person ON {ON_NOW} "
        "WHERE person_at_visit.state <> current_person.state"
    ),
    "persons-now": (
        "SELECT COUNT(DISTINCT current_person.person_id) FROM person AS current_person "
        "WHERE current_person.valid_to IS NULL"
    ),
    "versions-kept": "SELECT COUNT(person_version.sk) FROM person AS person_version",
}
ROWS_OF = {
    "by-state-of-the-day": OF_THE_DAY,
    "by-state-now": [("CA", 1), ("TX", 1110)],
    "of-persons-who-moved": [(110,)],
    "persons-now": [(2,)],
    "versions-kept": [(3,)],
}
CONSUMER = f"def compile(request, layer):\n    return {ASKS!r}[request['asks']]\n"


def _with_roles(tmp_path: Path, *items: dict[str, Any], joins: Any = None) -> Path:
    """The model of the visits, with a layer that reads ``person`` in the roles of ``items``."""
    root = _model(tmp_path)
    _change(root, PERSON, lambda d: d["keys"].update(unique=[["person_id", "valid_from"]]))
    link = _link("to-current", "person", BY_ID, "many_to_one")
    _change(root, VISIT, lambda d: d["relationships"].append(link))
    listed = list(items or (AT, NOW, EVERY))
    named = {item.get("role", item["entity"]) for item in listed}
    concepts = [
        {"id": "state-at-visit", "meaning": "S.", "field": "person_at_visit.state"},
        {"id": "state-now", "meaning": "S.", "field": "current_person.state"},
    ]
    measures = [
        _measure("amount", "visit.amount", "sum", "id"),
        _measure("persons", "current_person.person_id", "count_distinct", "sk"),
        _measure("versions", "person_version.sk", "count", "sk"),
    ]
    _change(
        root,
        LAYER,
        lambda d: d.update(
            entities=[VISITS, *listed],
            joins=[TO_AT, TO_NOW] if joins is None else joins,
            concepts=[c for c in concepts if c["field"].split(".")[0] in named]
            or [{"id": "day", "meaning": "The day.", "field": "visit.day"}],
            measures=[m for m in measures if m["grain"]["entity"] in named | {"visit"}],
        ),
    )
    (root / "consumers" / "visits" / "compile.py").write_text(CONSUMER, encoding="utf-8")
    for old in (root / "semantic/visits/corpus").iterdir():
        old.unlink()
    for name, query in ASKS.items():
        _item(root, name, query)
    return root


def _item(root: Path, name: str, query: str, mode: str = "same_rows") -> None:
    item = {"id": name, "request": {"asks": name}, "reference": query, "mode": mode}
    _write(root, f"semantic/visits/corpus/{name}.yaml", item)


def _accept(root: Path) -> None:
    _cli("equivalence", "run", "--root", str(root), "--layer", "visits")
    _cli("equivalence", "accept", "--root", str(root), "--layer", "visits")
    _change(root, LAYER, lambda d: d.update(status="reviewed"))


def _edit(edit: Callable[[dict[str, Any]], object]) -> Callable[[Path], None]:
    return lambda root: _change(root, LAYER, edit)


# --- a layer with roles -------------------------------------------------------------------------


def test_one_layer_reads_the_version_of_the_day_the_open_one_and_every_one(
    tmp_path: Path, url: str
) -> None:
    """Each question gives its own answer, and the ``reviewed`` layer passes every stage."""
    root = _with_roles(tmp_path)
    result = _run(root, url)
    assert {i.id: i.outcome for i in result.items} == dict.fromkeys(ASKS, "pass")
    adapter = {name: _rows(url, query) for name, query in ASKS.items()}
    assert adapter == ROWS_OF
    _accept(root)
    _cli("project", "--root", str(root))
    assert "gate: pass" in _cli("check", "--root", str(root))


def _rows(url: str, query: str) -> list[tuple[Any, ...]]:
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        return sorted(conn.execute(query).fetchall())


def test_a_role_is_an_element_of_the_coverage(tmp_path: Path, url: str) -> None:
    """D-023 asks for an item, or a reason, for each role and for each join of a role."""
    root = _with_roles(tmp_path)
    for name in ("by-state-of-the-day", "of-persons-who-moved"):
        (root / f"semantic/visits/corpus/{name}.yaml").unlink()
    _accept(root)
    named = [message for code, message in _issues(root) if code == "missing_reason"]
    lead = "no passing corpus item uses"
    tail = "and no untested entry says why"
    assert named == [
        f"{lead} concept 'state-at-visit' {tail}",
        f"{lead} entity 'person_at_visit' {tail}",
        f"{lead} join 'visit.to-version' {tail}",
    ]
    reason = "No question asks for it yet."
    kinds = [("concept", "state-at-visit"), ("entity", "person_at_visit")]
    entries = [{"kind": k, "id": i, "reason": reason} for k, i in kinds]
    entries.append({"kind": "join", "id": "visit.to-version", "reason": reason})
    _change(root, LAYER, lambda d: d.update(untested=entries, status="draft"))
    _accept(root)
    assert _issues(root) == []
    _change(root, LAYER, lambda d: d.update(untested=[{**entries[1], "id": "person"}]))
    assert ("unknown_untested", "entity 'person' is not in the layer") in _issues(root)


def test_a_layer_without_roles_is_its_own_view(tmp_path: Path) -> None:
    """Nothing of it is written again, so each reader sees the objects it saw before."""
    model = load_model(_model(tmp_path))
    layer = model.layers["visits"]
    seen_model, seen = roles.view(model, layer)
    assert seen_model is model and seen is layer
    assert model.origin("person") == "person"


def test_a_join_that_names_the_entity_ids_reads_as_its_text(tmp_path: Path) -> None:
    """``from`` and ``to`` may say the entity ids, and no role comes of it."""
    now = {"entity": "person", "current_row_rule": RULE}
    ends = {"join": "visit.to-current", "from": "visit", "to": "person"}
    said = []
    for name, join in (("text", "visit.to-current"), ("ends", ends)):
        root = _with_roles(tmp_path / name, now, joins=[join])
        assert _issues(root) == []
        model = load_model(root)
        layer = model.layers["visits"]
        assert not layer.reads_by_role
        shown = (layer_join_rows(model, layer), lookup.layer(model, "visits"))
        exported = [export(model, "visits") for export in (ossie.export, dbt.export)]
        said.append((*shown, status(root).lines(), *exported))
    assert said[0] == said[1]


def test_a_view_of_a_view_is_the_view(tmp_path: Path) -> None:
    model = load_model(_with_roles(tmp_path))
    once = roles.view(model, model.layers["visits"])
    assert roles.view(*once)[1] is once[1]
    assert once[0].origin("current_person") == "person"
    assert once[0].origin("visit.to-current") == "visit.to-current"
    # the model itself is as it was
    assert "current_person" not in model.entities


def test_the_view_joins_the_names(tmp_path: Path) -> None:
    model = load_model(_with_roles(tmp_path))
    seen, layer = roles.view(model, model.layers["visits"])
    assert [e.entity for e in layer.entities] == [
        "visit",
        "person_at_visit",
        "current_person",
        "person_version",
    ]
    source, rel = seen.relationships["visit.to-version"]
    assert (source.id, *rel.targets, rel.join) == ("visit", "person_at_visit", ON_AT)
    # a relationship no join of the layer names is as the file has it, and no role has it too
    assert list(seen.relationships["visit.to-every-version"][1].targets) == ["person"]
    assert set(seen.relationships) == set(model.relationships)


def test_a_join_that_does_not_read_is_as_the_file_has_it(tmp_path: Path) -> None:
    """The stage ``references`` names it, and the view of the layer does not fail on it."""
    root = _with_roles(tmp_path)

    def broken(doc: dict[str, Any]) -> None:
        doc["relationships"][-1]["join"] = "visit.person_id = ("

    _change(root, VISIT, broken)
    model = inspect_model(root).model
    seen, _ = roles.view(model, model.layers["visits"])
    assert seen.relationships["visit.to-current"][1].join == "visit.person_id = ("


# --- two roles joined to each other --------------------------------------------------------------


BOSS = "person.boss_sk = person.sk"


def test_a_join_that_is_not_resolved_has_no_condition(tmp_path: Path) -> None:
    """The loader keeps a relationship that says ``unresolved`` and has no join."""
    link = {
        "key": "to-other",
        "to": "person",
        "cardinality": "unknown",
        "status": "unresolved",
        "meaning": "Another person.",
        "mechanism": "inferred_join",
        "missing": "No key.",
        "evidence": ["ev-confirmed"],
    }
    other = {"join": "visit.to-other", "to": "person_version"}
    root = _with_roles(tmp_path, AT, NOW, EVERY, joins=[TO_AT, TO_NOW, other])
    _change(root, VISIT, lambda d: d["relationships"].append(link))
    model = inspect_model(root).model
    seen, _ = roles.view(model, model.layers["visits"])
    assert seen.relationships["visit.to-other"][1].join is None
    assert [code for code, *_ in _issues(root)] == ["unresolved_join"]
    assert status(root).roles
    assert "visit.to-other" in "\n".join(lookup.layer(model, "visits"))


def _with_a_manager(tmp_path: Path) -> Path:
    """The case of a self-reference: a person, and the person that manages them."""
    root = _with_roles(tmp_path)
    field = {"name": "boss_sk", "type": "INTEGER", "nullable": True, "meaning": "The manager."}
    _change(root, PERSON, lambda d: d["fields"].append(field))
    link = _link("to-manager", "person", BOSS, "many_to_one")
    _change(root, PERSON, lambda d: d.update(relationships=[link]))
    staff = {"entity": "person", "current_row_rule": RULE}
    joins = [
        {"join": "visit.to-current", "to": "patient"},
        {"join": "person.to-manager", "from": "patient", "to": "manager"},
    ]
    _change(
        root,
        LAYER,
        lambda d: d.update(
            entities=[VISITS, staff | {"role": "patient"}, staff | {"role": "manager"}],
            joins=joins,
            concepts=[{"id": "state", "meaning": "S.", "field": "manager.state"}],
            measures=d["measures"][:1],
        ),
    )
    return root


def test_a_reference_of_an_entity_to_itself_joins_two_roles(tmp_path: Path) -> None:
    root = _with_a_manager(tmp_path)
    assert _issues(root) == []
    model = load_model(root)
    layer = model.layers["visits"]
    assert layer.join_names == ["visit.to-current", "patient.to-manager"]
    seen, _ = roles.view(model, layer)
    assert seen.relationships["patient.to-manager"][1].join == "patient.boss_sk = manager.sk"
    assert ("join", "patient.to-manager", "condition") in tracing.forms(layer, model)
    text = "\n".join(lookup.layer(model, "visits"))
    assert "  patient.to-manager: patient.boss_sk = manager.sk (many_to_one, " in text
    # a role has the joins of the layer that start from it, and the entity id all of its own
    assert set(seen.relationships) == {*model.relationships, "patient.to-manager"}
    # the same relationship between the same two roles the other way round is another reading
    _change(
        root,
        LAYER,
        lambda d: d["joins"][1].update({"from": "manager", "to": "patient"}),
    )
    assert [code for code, _ in _issues(root)] == []


def test_a_relationship_joins_once_from_each_role(tmp_path: Path) -> None:
    """The manager of the manager: one relationship twice, so its hazard, its element of ``fact
    status`` and its probes stand once."""
    root = _with_a_manager(tmp_path)
    again = {"join": "person.to-manager", "from": "manager", "to": "director"}

    def add(doc: dict[str, Any]) -> None:
        doc["entities"].append(doc["entities"][-1] | {"role": "director"})
        doc["joins"].append(again)

    _change(root, LAYER, add)
    assert _issues(root) == []
    model = load_model(root)
    layer = model.layers["visits"]
    assert layer.join_names[1:] == ["patient.to-manager", "manager.to-manager"]
    assert layer.relationships == ["visit.to-current", "person.to-manager"]
    assert fan_out.second_paths(model, layer) == []
    (found,) = (i for i in status(root).layers if i.id == "visits")
    joins = [e.id for e in found.elements if e.kind == "join"]
    assert joins == ["visit.to-current", "person.to-manager"]


def test_a_hazard_on_the_relationship_answers_for_a_join_from_a_role(tmp_path: Path) -> None:
    root = _with_a_manager(tmp_path)
    link = {"applies_to": ["person.to-manager"]}
    _write(root, "registers/hazards/H-0001.yaml", MANY_VISITS | link)
    count = _measure("managers", "manager.sk", "sum", "sk") | {"hazards": ["H-0001"]}
    _change(root, LAYER, lambda d: d.update(measures=[count], hazards=["H-0001"]))
    model = load_model(root)
    (over, beyond) = fan_out.answers(model, model.layers["visits"])
    assert (over.join, over.answered) == ("patient.to-manager", True)
    assert (beyond.join, beyond.answered) == ("visit.to-current", False)


def test_the_join_table_names_the_roles_of_both_ends(tmp_path: Path) -> None:
    model = load_model(_with_a_manager(tmp_path))
    rows = layer_join_rows(model, model.layers["visits"])
    assert [row[:4] for row in rows] == [
        ["visit.to-current", "visit", "person as patient", BY_ID],
        ["person.to-manager", "person as patient", "person as manager", BOSS],
    ]


def _people_of_chinook(tmp_path: Path) -> Path:
    """The example, with a layer of the customers by the representative and by the manager of the
    representative: ``employee`` in two roles. Its probes are those of the example."""
    root = tmp_path / "chinook"
    shutil.copytree(
        ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out", "expected")
    )
    employee = {"entity": "employee", "current_row_rule": None}
    layer = {
        "kind": "layer",
        "id": "people",
        "purpose": "Customers by the title of the manager of their representative.",
        "consumer": "people-sql",
        "status": "draft",
        "entities": [
            {"entity": "customer", "current_row_rule": None},
            employee | {"role": "representative"},
            employee | {"role": "manager"},
        ],
        "joins": [
            {"join": "customer.to-employee", "to": "representative"},
            {"join": "employee.to-employee", "from": "representative", "to": "manager"},
        ],
        "concepts": [{"id": "title", "meaning": "The title.", "field": "manager.Title"}],
    }
    consumer = {
        "kind": "consumer",
        "id": "people-sql",
        "meaning": "SQL.",
        "layers": ["people"],
        "corpus": {"location": "corpus"},
        "interface": "consumers/people/compile.py:compile",
    }
    _write(root, "semantic/people/layer.yaml", layer)
    _write(root, "semantic/people/consumer.yaml", consumer)
    return root


def test_a_join_between_roles_has_the_counts_of_its_relationship(tmp_path: Path) -> None:
    """A role adds no probe: one employee has no manager, whatever the layer calls the two."""
    root = _people_of_chinook(tmp_path)
    model = load_model(root)
    layer = model.layers["people"]
    counts = Unmatched(1, 4, "sqlite:chinook@2026-10-23")
    assert unmatched(model, "employee.to-employee") == counts
    assert unmatched(roles.view(model, layer)[0], "representative.to-employee") == counts
    line = "rows with no partner (an inner join drops them): representative 1, manager 4"
    assert f"    {line}; on sqlite:chinook@2026-10-23" in lookup.layer(model, "people")
    query = (
        "SELECT COUNT(representative.EmployeeId) FROM employee AS representative "
        "JOIN employee AS manager ON representative.ReportsTo = manager.EmployeeId"
    )
    assert tracing.trace(query, layer, model).dropped == (
        "representative.to-employee: 1 rows of representative have no row of manager",
    )


def test_a_release_without_the_evidence_has_the_counts_too(tmp_path: Path) -> None:
    """The counts are in the shipped ``joins.tsv``, under the key of the relationship."""
    root = _people_of_chinook(tmp_path)
    _cli("project", "--root", str(root))
    whole = lookup.layer(load_model(root), "people")
    shutil.rmtree(root / "evidence")
    assert lookup.layer(inspect_model(root).model, "people") == whole


# --- a layer whose names do not say which rows they mean ------------------------------------------


CONFLICTS: dict[str, tuple[Callable[[Path], None], list[tuple[str, str]]]] = {
    "listed twice, none with a role": (
        _edit(
            lambda d: d.update(
                entities=[VISITS, *({k: v for k, v in i.items() if k != "role"} for i in (AT, NOW))]
            )
        ),
        [("role_conflict", "'person' is listed 2 times, here with no role")] * 2
        + [
            (
                "unknown_role",
                "'visit.to-version' names the role 'person_at_visit', which no entity of the "
                "layer has",
            ),
            (
                "unknown_role",
                "'visit.to-current' names the role 'current_person', which no entity of the "
                "layer has",
            ),
        ],
    ),
    "listed twice, one with no role": (
        _edit(lambda d: d["entities"][3].pop("role")),
        [("role_conflict", "'person' is listed 3 times, here with no role")],
    ),
    "a role given twice": (
        _edit(lambda d: d["entities"][3].update(role="current_person")),
        [("role_conflict", "the role 'current_person' is given twice")],
    ),
    "a role that is another entity": (
        _edit(lambda d: d["entities"][3].update(role="clinic")),
        [("role_conflict", "the role 'clinic' of 'person' is the id of another entity")],
    ),
    "a role that is another item": (
        _edit(lambda d: d["entities"][3].update(role="visit")),
        [("role_conflict", "the role 'visit' of 'person' is the id of another entity")],
    ),
    "a join to no role": (
        _edit(lambda d: d["joins"][1].update(to="person_now")),
        [
            (
                "unknown_role",
                "'visit.to-current' names the role 'person_now', which no entity of the layer has",
            )
        ],
    ),
    "a join to a role of another entity": (
        _edit(lambda d: d["joins"][1].update(to="visit")),
        [("unknown_role", "'visit.to-current' joins 'person', and 'visit' reads 'visit'")],
    ),
    "a join from a role of another entity": (
        _edit(lambda d: d["joins"][1].update({"from": "person_version"})),
        [("unknown_role", "'visit.to-current' joins 'visit', and 'person_version' reads 'person'")],
    ),
    "a relationship twice from one role": (
        _edit(lambda d: d["joins"].append({"join": "visit.to-current", "to": "person_version"})),
        [
            (
                "role_conflict",
                "'visit.to-current' is listed twice: a relationship joins once from each role",
            )
        ],
    ),
}


@pytest.mark.parametrize("name", CONFLICTS)
def test_a_name_that_does_not_say_which_rows_it_means_fails(tmp_path: Path, name: str) -> None:
    """Only the names are judged: what they stand for is not known, so nothing else is asked."""
    edit, expected = CONFLICTS[name]
    root = _with_roles(tmp_path)
    concepts = [{"id": "day", "meaning": "The day.", "field": "visit.day"}]
    _change(root, LAYER, lambda d: d.update(concepts=concepts, measures=d["measures"][:1]))
    edit(root)
    assert _issues(root) == expected


def test_migrate_names_a_layer_that_lists_an_entity_twice(tmp_path: Path) -> None:
    """Such a layer passed before there were roles, when both items applied the rule."""
    root = _with_roles(tmp_path, NOW, joins=[TO_NOW])
    assert migrate.report(root).role_conflict == ()
    plain = {k: v for k, v in NOW.items() if k not in ("role", "rows")}
    clear = {"entities": [VISITS, plain, plain], "joins": ["visit.to-current"], "concepts": []}
    _change(root, LAYER, lambda d: d.update(clear, measures=d["measures"][:1]))
    assert [code for code, _ in _issues(root)] == ["role_conflict"] * 2
    report = migrate.report(root)
    assert report.role_conflict == ("visits",)
    (line,) = [text for text in report.lines() if "D-053" in text]
    assert line == (
        "give each item a role (D-053): layer visits lists one entity or one role more than "
        "once; take the second item out, or give each a role of its own"
    )


def test_each_name_is_looked_at_where_it_stands(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    _change(root, LAYER, lambda d: d["entities"][3].update(role="current_person"))
    _change(root, LAYER, lambda d: d["joins"][1].update(to="nobody"))
    _change(root, LAYER, lambda d: d.update(concepts=[], measures=d["measures"][:1]))
    report = run_gate(root)
    lines = (root / LAYER).read_text(encoding="utf-8").splitlines()
    found = [i for s in report.stages if s.name == "layers" for i in s.issues]
    at = [(i.code, lines[(i.line or 0) - 1].strip().removeprefix("- ")) for i in found]
    assert at == [("role_conflict", "role: current_person"), ("unknown_role", "to: nobody")]


def test_a_role_that_is_the_id_of_its_own_entity_is_a_name_like_any_other(tmp_path: Path) -> None:
    """``person`` for the open version beside ``person_at_visit``: a table named by the entity id
    alone is then that role."""
    root = _with_roles(tmp_path, AT, NOW | {"role": "person"}, joins=[TO_AT])
    assert _issues(root) == []
    model = load_model(root)
    alone = "SELECT COUNT(person.sk) FROM person{}"
    traced = tracing.trace(alone.format(""), model.layers["visits"], model)
    assert traced.entities == ("person",) and traced.no_role == () and traced.no_rule
    ruled = tracing.trace(
        alone.format(" WHERE person.valid_to IS NULL"), model.layers["visits"], model
    )
    assert (ruled.entities, ruled.no_rule, ruled.rule_unverified) == (("person",), (), ())


# --- the checks of a layer, for each role ---------------------------------------------------------


def test_a_role_no_join_reaches_is_allowed(tmp_path: Path) -> None:
    """``person_version`` stands alone: a measure counts its rows (D-063, item 7)."""
    assert _issues(_with_roles(tmp_path)) == []
    assert _issues(_with_roles(tmp_path / "one", EVERY, joins=[])) == []


REFUSED: dict[str, tuple[Callable[[Path], None], list[tuple[str, str]]]] = {
    "no join reaches the role a join picks": (
        _edit(lambda d: d.update(joins=[TO_NOW])),
        [("rows_not_picked", "no join of the layer reaches 'person_at_visit' as its target")],
    ),
    "a rule beside a join that picks": (
        _edit(lambda d: d["entities"][1].update(current_row_rule=RULE)),
        [("current_row_rule", "current_row_rule of 'person_at_visit' is not null")],
    ),
    "a rule left out": (
        _edit(lambda d: d["entities"][2].update(current_row_rule=None)),
        [("current_row_rule", "current_row_rule of 'current_person' differs from the entity's")],
    ),
    "a rule beside every version": (
        _edit(lambda d: d["entities"][3].update(current_row_rule=RULE)),
        [("current_row_rule", "current_row_rule of 'person_version' is not null, and every")],
    ),
    "a grain that names a person among versions": (
        _edit(lambda d: d["measures"][2]["grain"].update(fields=["person_id"])),
        [("version_grain", "the grain of 'versions' holds no declared key of 'person_version'")],
    ),
    "two joins to one role": (
        _edit(lambda d: d["joins"][0].update(to="current_person")),
        [
            ("rows_not_picked", "no join of the layer reaches 'person_at_visit' as its target"),
            ("second_path", "'visit.to-current' reaches 'current_person' a second time"),
        ],
    ),
    "a join with the roles left out": (
        _edit(lambda d: d["joins"].__setitem__(1, "visit.to-current")),
        [
            (
                "join_outside_layer",
                "'visit.to-current' reaches person, which the layer reads as person_at_visit, "
                "current_person, person_version",
            )
        ],
    ),
    "a field named by the entity": (
        _edit(lambda d: d["concepts"][1].update(field="person.state")),
        [
            (
                "outside_layer",
                "'person' is not among the layer's entities: the layer reads it as "
                "person_at_visit, current_person, person_version",
            )
        ],
    ),
    "an expression by the entity": (
        _edit(lambda d: d["measures"][1].update(expression="person.person_id")),
        [("outside_layer", "'person' is not among the layer's entities: the layer reads it as")],
    ),
    "a grain by the entity": (
        _edit(lambda d: d["measures"][1]["grain"].update(entity="person")),
        [("outside_layer", "'person' is not among the layer's entities: the layer reads it as")],
    ),
    "a table of values by the entity": (
        _edit(
            lambda d: d["concepts"].append(
                {
                    "id": "states",
                    "meaning": "S.",
                    "values_table": {"entity": "person", "columns": ["state"]},
                }
            )
        ),
        [("outside_layer", "'person' is not among the layer's entities: the layer reads it as")],
    ),
}


@pytest.mark.parametrize("name", REFUSED)
def test_a_check_of_the_layer_holds_for_each_role(tmp_path: Path, name: str) -> None:
    edit, expected = REFUSED[name]
    root = _with_roles(tmp_path)
    edit(root)
    found = _issues(root)
    assert [code for code, _ in found] == [code for code, _ in expected]
    for (_, message), (_, text) in zip(found, expected, strict=True):
        assert text in message


def test_a_field_a_role_does_not_have_does_not_resolve(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    _change(root, LAYER, lambda d: d["concepts"][1].update(field="current_person.age"))
    report = run_gate(root)
    messages = [i.message for s in report.stages if s.name == "references" for i in s.issues]
    assert messages == ["entity 'person' has no field 'age'"]


@pytest.mark.parametrize("role", ["Person", "person-now", "1st", "a.b", "", "p" * 65, "_p"])
def test_a_role_is_a_plain_sql_name(tmp_path: Path, role: str) -> None:
    root = _with_roles(tmp_path)
    _change(root, LAYER, lambda d: d["entities"][3].update(role=role))
    assert "schema" in run_gate(root).failed
    with pytest.raises(ValueError, match="role"):
        LayerEntity(entity="person", role=role, current_row_rule=None)


def test_a_repeated_measure_is_judged_by_role(tmp_path: Path) -> None:
    """The persons of now over the join from their visits: D-060 asks about that role and that
    join, and not about the versions, which no join reaches. A hazard on the entity of the other
    end answers for each role of it."""
    root = _with_roles(tmp_path)
    count = _measure("rows-now", "current_person.sk", "sum", "sk")
    _change(root, LAYER, lambda d: d["measures"].append(count))
    model = load_model(root)
    layer = model.layers["visits"]
    assert fan_out.measures(model, layer) == {"rows-now": ["visit.to-current"]}
    assert fan_out.second_paths(model, layer) == []
    (answer,) = fan_out.answers(model, layer)
    assert (answer.join, answer.multiplier, answer.answered) == ("visit.to-current", "visit", False)
    _write(root, "registers/hazards/H-0001.yaml", MANY_VISITS)

    def named(doc: dict[str, Any]) -> None:
        doc["hazards"] = ["H-0001"]
        doc["measures"][-1]["hazards"] = ["H-0001"]

    _change(root, LAYER, named)
    model = load_model(root)
    (answer,) = fan_out.answers(model, model.layers["visits"])
    assert answer.answered


def test_a_measure_of_another_role_than_its_grain_is_asked_about(tmp_path: Path) -> None:
    """D-064 with two roles of one entity: the state of now, counted once for each visit."""
    root = _with_roles(tmp_path)
    odd = _measure("odd", "current_person.sk", "sum", "id")
    odd["grain"]["entity"] = "visit"
    _change(root, LAYER, lambda d: d["measures"].append(odd))
    model = load_model(root)
    (found,) = fan_out.at_another_grain(model, model.layers["visits"])
    assert (found.measure, found.entity, found.grain) == ("odd", "current_person", "visit")


def test_hazards_of_the_entity_are_inherited_once_whatever_the_roles(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    of_state = MANY_VISITS | {"id": "H-0002", "applies_to": ["visit.to-current"]}
    _write(root, "registers/hazards/H-0001.yaml", MANY_VISITS | {"applies_to": ["person"]})
    _write(root, "registers/hazards/H-0002.yaml", of_state)
    model = load_model(root)
    found = inherited_hazards(model, model.layers["visits"])
    assert found == {"H-0001": "person", "H-0002": "visit.to-current"}
    assert [code for code, _ in _issues(root)] == ["missing_hazard"] * 2


def test_the_hazard_of_a_relationship_is_inherited_by_a_join_from_a_role(tmp_path: Path) -> None:
    """One named by the relationship, and one that names it in the register."""
    root = _with_a_manager(tmp_path)
    clinic = {"applies_to": ["clinic"]}
    _write(root, "registers/hazards/H-0001.yaml", MANY_VISITS | clinic)
    link = {"id": "H-0002", "applies_to": ["person.to-manager"]}
    _write(root, "registers/hazards/H-0002.yaml", MANY_VISITS | link)
    _change(root, PERSON, lambda d: d["relationships"][0].update(hazards=["H-0001"]))
    model = load_model(root)
    found = inherited_hazards(model, model.layers["visits"])
    assert found == {"H-0001": "person.to-manager", "H-0002": "person.to-manager"}


def test_the_hazard_of_a_field_reaches_the_layer_through_a_role(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    _write(root, "registers/hazards/H-0001.yaml", MANY_VISITS | {"applies_to": ["clinic"]})

    def on_state(doc: dict[str, Any]) -> None:
        next(f for f in doc["fields"] if f["name"] == "state")["hazards"] = ["H-0001"]

    _change(root, PERSON, on_state)
    model = load_model(root)
    assert inherited_hazards(model, model.layers["visits"]) == {"H-0001": "person.state"}


# --- the accepted run ----------------------------------------------------------------------------


ALONE = "SELECT COUNT(DISTINCT person.person_id) FROM person"
NO_RULE = ASKS["persons-now"].partition(" WHERE")[0]


@pytest.mark.parametrize(
    ("query", "code", "text"),
    [
        (
            ALONE,
            "unknown_role",
            "does not say in which role it reads: person: it is read under a name that is none "
            "of its roles: person_at_visit, current_person, person_version",
        ),
        (
            NO_RULE,
            "missing_current_rule",
            "misses the rule that picks its rows: current_person: it is read, and no condition "
            "is on a field of its current-row rule",
        ),
    ],
)
def test_the_accepted_run_may_not_count_such_a_reference_as_passed(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch, query: str, code: str, text: str
) -> None:
    """The run was made without the check, as an older version makes it: the gate reads the
    reference again. Both queries give the two persons that ``persons-now`` asks for."""
    root = _with_roles(tmp_path)
    _change(root, "semantic/visits/corpus/persons-now.yaml", lambda d: d.update(reference=query))
    with monkeypatch.context() as patched:
        patched.setattr(harness, "_unnamed", lambda item, traced: None)
        patched.setattr(harness, "_unruled", lambda item, traced: None)
        _accept(root)
    message = f"the accepted run counts 'persons-now' as passed, and its reference {text}"
    found = _issues(root)
    assert (code, message) in found
    # without the role the item uses nothing that is counted, so no item speaks for the measure
    rest = [("missing_reason", "persons")] if code == "unknown_role" else []
    # what is said of a role does not speak of an entity with none (D-075)
    hints = [i.hint for s in run_gate(root).stages for i in s.issues if i.code == code]
    assert hints and all("D-063" in hint and "D-075" not in hint for hint in hints)
    assert migrate.report(root).without_rule == () and status(root).ruled == []
    assert [(c, m.split("'")[1]) for c, m in found if c != code] == rest


UNREAD = "WITH current_person AS (SELECT 1 AS sk) "
PICKED = "SELECT SUM(visit.amount) FROM visit JOIN person AS person_at_visit ON "


@pytest.mark.parametrize(
    ("query", "codes"),
    [
        (UNREAD.replace("sk", "person_id") + NO_RULE, {"missing_current_rule"}),
        # the CTE has no such field, so the run recorded a field that it could not find
        (UNREAD + NO_RULE, {"inconsistent_accepted"}),
        (
            f"WITH current_person AS ({ASKS['persons-now'].replace('COUNT(DISTINCT ', '(')}) "
            + NO_RULE,
            {"missing_current_rule"},
        ),
        (UNREAD + ASKS["persons-now"], {"inconsistent_accepted"}),
        (
            "WITH person_at_visit AS (SELECT 1 AS person_id) "
            + PICKED
            + "visit.person_id = person_at_visit.person_id",
            {"missing_picking_join"},
        ),
        # it has the rule and the join, and the join may drop visits
        (
            UNREAD.replace("sk", "person_id, 1 AS valid_to")
            + "SELECT SUM(visit.amount) FROM visit JOIN person AS current_person ON "
            + ON_NOW,
            {"dropped_reference"},
        ),
    ],
)
def test_the_accepted_run_that_took_the_table_of_a_role_for_an_unread_cte(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch, query: str, codes: set[str]
) -> None:
    """The run was made when such a CTE kept its name, so the gate reads the reference in another
    way. The check of the numbers comes first, so what is missing is named where they agree."""
    root = _with_roles(tmp_path)
    _item(root, "asked", query)
    consumer = root / "consumers" / "visits" / "compile.py"
    asks = {**ASKS, "asked": query}
    consumer.write_text(f"def compile(request, layer):\n    return {asks!r}[request['asks']]\n")
    with monkeypatch.context() as patched:
        patched.setattr(tracing, "_hiding_nothing", lambda tree, *_: tree, raising=False)
        _accept(root)
        assert _issues(root) == []
    assert {code for code, _ in _issues(root)} == codes


# 4 visits of persons who live, or lived, in MA or CA; with the rule 1
GIVEN_OUT = (
    "SELECT COUNT(*) FROM visit WHERE EXISTS (SELECT {} FROM person AS current_person "
    "WHERE current_person.person_id = visit.person_id AND current_person.state IN ('MA', 'CA'){})"
)
OF_THE_RULE = "current_person.valid_to"


def _asked(root: Path, query: str) -> None:
    """An item whose reference and consumer are ``query``."""
    _item(root, "asked", query)
    text = (
        f"def compile(request, layer):\n    return {ASKS | {'asked': query}!r}[request['asks']]\n"
    )
    (root / "consumers" / "visits" / "compile.py").write_text(text, encoding="utf-8")


@pytest.mark.parametrize("items", [OF_THE_RULE, "*"])
def test_a_field_an_exists_gives_out_is_no_rule_in_the_run_and_the_gate(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch, items: str
) -> None:
    """The list of the query of an EXISTS is no condition, so the reference is an error as with 1,
    and with the rule beside the list nothing is said (D-088)."""
    root = _with_roles(tmp_path)
    query = GIVEN_OUT.format(items, "")
    assert _rows(url, query) == [(4,)]
    _asked(root, query)
    why = (
        "the reference misses the rule that picks its rows: current_person: it is read, and no "
        "condition is on a field of its current-row rule"
    )
    (asked,) = [i for i in _run(root, url).items if i.id == "asked"]
    assert (asked.outcome, asked.detail) == ("error", why)
    run = runner.invoke(app, ["equivalence", "run", "--root", str(root), "--layer", "visits"])
    assert run.exit_code == 1 and "1 error of 6" in run.output
    with monkeypatch.context() as patched:
        patched.setattr(harness, "_unruled", lambda item, traced: None)
        _accept(root)
    counted = f"the accepted run counts 'asked' as passed, and its reference {why[14:]}"
    assert _issues(root) == [("missing_current_rule", counted)]
    ruled = GIVEN_OUT.format(items, f" AND {OF_THE_RULE} IS NULL")
    assert _rows(url, ruled) == [(1,)]
    _asked(root, ruled)
    _accept(root)
    assert _issues(root) == []
    assert [n.what for n in run_gate(root).not_checked if "D-063" in n.what] == []


def test_a_rule_in_another_form_is_a_line_and_no_finding(tmp_path: Path, url: str) -> None:
    root = _with_roles(tmp_path)
    other = NO_RULE + " WHERE COALESCE(current_person.valid_to, 999) = 999"
    _change(root, "semantic/visits/corpus/persons-now.yaml", lambda d: d.update(reference=other))
    _accept(root)
    assert _issues(root) == []
    lines = [n for n in run_gate(root).not_checked if "D-063" in n.what]
    assert [(n.what, n.why) for n in lines] == [
        (
            "that the reference of 1 passing items (persons-now) of layer 'visits' reads only "
            "the rows of a role that its current-row rule leaves (D-063)",
            "the trace cannot tell; fact status says why for each",
        )
    ]


def test_a_reference_without_the_rule_of_an_entity_with_no_role_is_an_error(
    tmp_path: Path, url: str
) -> None:
    """The reference and the consumer count three versions of two persons: an entity with no role
    is asked what a role is asked (D-075)."""
    root = _with_roles(tmp_path, {"entity": "person", "current_row_rule": RULE}, joins=[])
    count = "SELECT COUNT(person.sk) FROM person"
    _item(root, "persons-now", count)
    assert _rows(url, count) == [(3,)]
    (item,) = (i for i in _run(root, url).items if i.id == "persons-now")
    assert item.outcome == "error" and "person: it is read, and no condition" in item.detail


def test_a_corpus_named_by_a_pin_is_not_opened(tmp_path: Path, url: str) -> None:
    root = _with_roles(tmp_path)
    _accept(root)
    _change(root, LAYER, lambda d: d.update(status="draft"))
    pinned = {"location": "corpus", "pin": "questions@2026-12-24"}
    _change(root, "semantic/visits/consumer.yaml", lambda d: d.update(corpus=pinned))
    _accept(root)
    said = [n.what for n in run_gate(root).not_checked]
    assert [what for what in said if what in (PINNED_PICKED, PINNED_ROLES)] == [
        PINNED_PICKED,
        PINNED_ROLES,
    ]


# --- what the commands say -----------------------------------------------------------------------


def test_lookup_names_the_role_and_its_entity(tmp_path: Path) -> None:
    model = load_model(_with_roles(tmp_path))
    out = lookup.layer(model, "visits")
    head = "default filters: -"
    assert out[3:7] == [
        f"  visit = visit; current row: none; {head}",
        "  person_at_visit (role of person) = person; current row: none, rows picked by "
        f"visit.to-version; {head}",
        f"  current_person (role of person) = person; current row: {RULE}; {head}",
        "  person_version (role of person) = person; current row: none, every version is read; "
        f"{head}",
    ]
    assert f"  visit.to-current: {ON_NOW} (many_to_one, inferred_join)" in out


def test_status_names_the_roles_and_the_references_that_do_not_say_which_rows(
    tmp_path: Path,
) -> None:
    """For a ``draft`` layer with no run, from the files alone."""
    root = _with_roles(tmp_path)
    _item(root, "persons-ever", ALONE)
    _item(root, "persons-in-all", NO_RULE)
    _item(root, "persons-open", NO_RULE + " WHERE COALESCE(current_person.valid_to, 999) = 999")
    found = status(root)
    lines = found.lines()
    at = lines.index("layers that read an entity in a role: 1")
    assert lines[at + 1 : at + 8] == [
        "  visits (draft): references that name no role 1; without the rule 1; unverified 1",
        "    person_at_visit (role of person)",
        "    current_person (role of person)",
        "    person_version (role of person)",
        "    no role: persons-ever: person: it is read under a name that is none of its roles: "
        "person_at_visit, current_person, person_version",
        "    without the rule: persons-in-all: current_person: it is read, and no condition is on "
        "a field of its current-row rule",
        "    unverified: persons-open: current_person: it is read, and its current-row rule is "
        "not applied to the table as the model has it",
    ]
    actions = found.next_actions
    assert any(a.startswith("correct the 2 references of layer visits that do") for a in actions)
    assert any(a.startswith("write the current-row rule of a role as layer") for a in actions)
    assert "  visits: person_version (role of person)" in lines


def test_status_has_no_action_where_every_reference_is_right(tmp_path: Path) -> None:
    found = status(_with_roles(tmp_path))
    ((head, *_),) = [[r.line()] for r in found.roles]
    assert head == (
        "visits (draft): references that name no role 0; without the rule 0; unverified 0"
    )
    assert not any("rule of a role" in a or "which rows they" in a for a in found.next_actions)
    assert status(_model(tmp_path / "plain")).roles == []


@pytest.mark.parametrize(
    ("pinned", "why"),
    [(True, "the corpus is named by a pin and is not opened"), (False, "the layer has no corpus")],
)
def test_status_says_why_the_references_are_not_read(
    tmp_path: Path, pinned: bool, why: str
) -> None:
    root = _with_roles(tmp_path)
    corpus = {"location": "corpus", "pin": "questions@2026-12-24"} if pinned else None
    _change(
        root,
        "semantic/visits/consumer.yaml",
        lambda d: d.update(corpus=corpus or {"location": "nowhere"}),
    )
    (found,) = status(root).roles
    assert (found.reads, found.line()) == (None, f"visits (draft): references not checked: {why}")


def test_status_names_a_role_of_versions_with_no_rule(tmp_path: Path) -> None:
    root = _with_roles(tmp_path, NOW | {"current_row_rule": None}, joins=[TO_NOW])
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=None, versions="per_change"))
    assert status(root).versions == [
        "visits: current_person (role of person) holds more than one row per thing (versions: "
        "per_change) and has no current-row rule"
    ]


def test_a_rule_that_does_not_read_is_named_by_the_role(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    broken = "valid_to IS ("
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=broken))
    _change(root, LAYER, lambda d: d["entities"][2].update(current_row_rule=broken))
    (layer,) = measurement(load_model(root))
    assert "current row rule of current_person" in [u.part for u in layer.unread]
    assert not [e for e in layer.elements if e.kind == "current row rule"]


def _each_in_a_role(root: Path, path: str) -> None:
    """Read each entity of a layer in a role of its own, and nothing else in another way."""
    model = load_model(root)
    old = next(f.obj for f in model.files if f.path == path)
    names = {item.entity: "the_" + item.entity.replace("-", "_") for item in old.entities}

    def renamed(value: Any, key: str = "") -> Any:
        if isinstance(value, dict):
            return {k: renamed(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [renamed(v, key) for v in value]
        if key in ("field", "predicate", "expression", "distinct"):
            return re.sub(
                r"(?<![\w.-])([\w-]+)\.", lambda m: f"{names.get(m[1], m[1])}.", str(value)
            )
        return names.get(value, value) if key == "entity" else value

    def edit(doc: dict[str, Any]) -> None:
        for item in doc["entities"]:
            item["role"] = names[item["entity"]]
        doc["joins"] = [
            {
                "join": ref,
                "from": names[ref.partition(".")[0]],
                "to": names[model.relationships[ref][1].targets[0]],
            }
            for ref in doc["joins"]
        ]
        for part in ("concepts", "measures"):
            doc[part] = renamed(doc.get(part) or [])
        doc["status"] = "draft"
        doc.pop("untested", None)

    _change(root, path, edit)


@pytest.mark.parametrize("name", ["chinook", "qcew"])
def test_a_role_adds_no_probe_and_takes_none(tmp_path: Path, name: str) -> None:
    """Each entity of the layer read in a role: ``fact probe generate`` writes the same probes, a
    rollup of a measure among them, and ``fact status`` says the same of each element."""
    root = tmp_path / name
    shutil.copytree(ROOT / "examples" / name, root, ignore=shutil.ignore_patterns("out"))
    ((path, layer),) = [
        (f.path, f.obj) for f in load_model(root).files if getattr(f.obj, "kind", "") == "layer"
    ]
    before = load_model(root)
    _each_in_a_role(root, path)
    after = load_model(root)
    assert after.layers[layer.id].reads_by_role
    dialects = {"sources": before.sources, "dialect_of": dict.fromkeys(before.sources, "duckdb")}
    written = [
        probes.generate(m.entities, layers=m.layers, **dialects)[0]  # type: ignore[arg-type]
        for m in (before, after)
    ]
    assert written[0] == written[1]
    assert name != "qcew" or any(doc["probe_kind"] == "rollup" for doc in written[1])
    ((was,), (now,)) = measurement(before), measurement(after)
    assert now.elements == was.elements and now.elements
    assert [c for c, _ in _issues(root)] == []


def test_an_entity_with_one_role_may_be_read_under_any_alias(tmp_path: Path) -> None:
    root = _with_roles(tmp_path, NOW, joins=[TO_NOW])
    assert _issues(root) == []
    model = load_model(root)
    layer = model.layers["visits"]
    for alias in ("person", "p", "current_person"):
        query = NO_RULE.replace("current_person", alias) + f" WHERE {alias}.valid_to IS NULL"
        found = tracing.trace(query, layer, model)
        assert (found.entities, found.no_role, found.no_rule) == (("current_person",), (), ())


def test_a_clinic_keeps_its_own_rule_beside_the_roles(tmp_path: Path) -> None:
    """An entity of the same layer with no role is read, joined and checked as before."""
    root = _with_roles(tmp_path)

    def add(doc: dict[str, Any]) -> None:
        doc["entities"].append({"entity": "clinic", "current_row_rule": RULE})
        doc["joins"].append(CLINIC)
        doc["concepts"].append({"id": "clinic", "meaning": "C.", "field": "clinic.name"})

    _change(root, LAYER, add)
    assert _issues(root) == []
    model = load_model(root)
    seen, layer = roles.view(model, model.layers["visits"])
    assert layer.join_names[-1] == CLINIC
    assert seen.relationships[CLINIC][1].join == model.relationships[CLINIC][1].join


def test_a_set_of_targets_joins_from_a_role(tmp_path: Path) -> None:
    """Its targets keep their entity ids, so ``to`` can name no role of one."""
    root = _with_roles(tmp_path)
    both = {"visit": "person.sk = visit.person_sk", "clinic": "person.sk = clinic.clinic_id"}
    link = _link("to-any", "visit", "x", "unknown") | {
        "to": ["visit", "clinic"],
        "discriminator": "state",
        "join": both,
    }
    _change(root, PERSON, lambda d: d.update(relationships=[link]))

    def add(doc: dict[str, Any]) -> None:
        doc["entities"].append({"entity": "clinic", "current_row_rule": RULE})
        doc["joins"].append({"join": "person.to-any", "from": "person_version"})

    _change(root, LAYER, add)
    model = load_model(root)
    layer = model.layers["visits"]
    assert layer.join_names[-1] == "person_version.to-any"
    seen, _ = roles.view(model, layer)
    assert seen.relationships["person_version.to-any"][1].join == both
    assert _issues(root) == []
    _change(root, LAYER, lambda d: d.update(status="reviewed"))
    said = [n.what for n in run_gate(root).not_checked]
    assert any("the join 'person_version.to-any'," in what for what in said)
    _change(root, LAYER, lambda d: d.update(status="draft"))
    _change(root, LAYER, lambda d: d["joins"][-1].update(to="visit"))
    ((code, message),) = _issues(root)
    assert code == "unknown_role" and "has a set of targets" in message


def test_the_files_of_a_layer_without_roles_read_as_before(tmp_path: Path) -> None:
    """Neither key is written for it: the text of each generated file is the same."""
    root = _model(tmp_path)
    raw = yaml.safe_load((root / LAYER).read_text(encoding="utf-8"))
    assert not any("role" in item for item in raw["entities"])
    model = load_model(root)
    rows = layer_join_rows(model, model.layers["visits"])
    assert [row[:3] for row in rows] == [
        ["visit.to-version", "visit", "person"],
        ["visit.to-clinic", "visit", "clinic"],
    ]
    assert _entity("x", ["y"])["id"] == "x"
