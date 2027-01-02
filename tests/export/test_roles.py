"""An entity that a layer reads in several roles, in the dbt and the Ossie export (D-063, #17).

The tables are those of ``test_roles_of_an_entity``: person 1 moved from MA to TX, and a visit
stores the key of the version of its day. In dbt each role is a semantic model over a dbt model of
its own, so the tests also run the exported text: ``_ask`` joins two semantic models as MetricFlow
does, over an entity of one name that is primary or unique in the other.
"""

import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel import probes
from factmodel.cli import app
from factmodel.export import Export, ExportError, dbt, ossie
from factmodel.model.loader import Model, load_model
from tests.equivalence.test_rows_that_meet_more_than_one import _entity, _link
from tests.export.test_export import _vendor, dbt_parse, pinned
from tests.gate.test_roles_of_an_entity import AT, EVERY, NOW, TO_AT, TO_NOW, VISITS, _with_roles
from tests.gate.test_rows_picked_by_a_join import (
    BY_KEY,
    CLINIC,
    LAYER,
    OF_THE_DAY,
    PERSON,
    RULE,
    VISIT,
    _change,
    _write,
    url,
)

__all__ = ["url"]  # a fixture

STORED = {"join": BY_KEY, "to": "person_at_visit"}
AMOUNTS_NOW = [("CA", 1), ("TX", 1110)]
READ = (
    "entity {0}: read through the dbt model {0}, which keeps {1}; add {0}.sql to the project"
).format
BY_RULE = "the rows of the current-row rule"


def visits(
    tmp_path: Path, *items: dict[str, Any], joins: Any = None, ties: int | None = 0, **edits: Any
) -> Model:
    """The layer of the visits with ``person`` in the roles of ``items``, the version of the day by
    its stored key. ``ties`` is the result of the ``current_row_ties`` probe of ``person``."""
    joins = [STORED, TO_NOW] if joins is None else joins
    root = _with_roles(tmp_path, *items, joins=joins)
    days = {"amount": "visit.day", "persons": "current_person.valid_from"}
    days["versions"] = "person_version.valid_from"

    def times(layer: dict[str, Any]) -> None:
        for measure in layer["measures"]:
            measure["time"] = {"field": days[measure["id"]], "granularity": "day"}

    def dates(entity: dict[str, Any]) -> None:
        for field in entity["fields"]:
            if field["name"] in ("day", "valid_from", "valid_to"):
                field["type"] = "DATE"

    _change(root, LAYER, times)
    _change(root, VISIT, dates)
    _change(root, PERSON, dates)
    for name, edit in edits.items():
        _change(root, {"visit": VISIT, "person": PERSON, "layer": LAYER}[name], edit)
    if ties is not None:
        record(root, "current-row-ties-person", {"tied_keys": ties, "rows_read": 3})
    return load_model(root)


def _to_current(data: dict[str, Any]) -> dict[str, Any]:
    (link,) = [r for r in data["relationships"] if r["key"] == "to-current"]
    return link  # type: ignore[no-any-return]


def record(root: Path, probe_id: str, measurement: dict[str, int]) -> None:
    """Write a probe of the model as it is now, and one result of it."""
    model = load_model(root)
    docs, _ = probes.generate(model.entities, model.sources, {"stats-db": "sqlite"})
    (probe,) = [doc for doc in docs if doc["id"] == probe_id]
    _write(root, f"probes/{probe_id}.yaml", probe)
    result = {
        "id": f"ev-{probe_id}-2026-12-24",
        "source": "stats-db",
        "pin": "sqlite:visits@2026-12-24",
        "measurement": measurement,
        "status": "confirmed",
        "read_on": "2026-12-24",
        "probe": probe_id,
        "environment": "local",
        "data_quality": "representative",
    }
    _write(
        root,
        f"evidence/probes/{probe_id}@2026-12-24.yaml",
        {"kind": "evidence", "records": [result]},
    )


def _models(result: Export) -> dict[str, dict[str, Any]]:
    doc = yaml.safe_load(result.files["visits.yml"])
    return {sm["name"]: sm for sm in doc["semantic_models"]}


def _ends(result: Export) -> dict[str, dict[str, tuple[str, str]]]:
    return {
        name: {e["name"]: (e["type"], e["expr"]) for e in sm["entities"]}
        for name, sm in _models(result).items()
    }


def _rows_of(result: Export, sm: dict[str, Any]) -> str:
    """The rows a semantic model reads, as a subquery. A dbt model may read another one."""

    def rows(name: str) -> str:
        if (text := result.files.get(f"{name}.sql")) is None:
            return name
        return "(" + re.sub(r"\{\{ ref\('(\w+)'\) \}\}", lambda ref: rows(ref[1]), text) + ")"

    return rows(sm["model"].removeprefix("ref('").removesuffix("')"))


def _ask(result: Export, url: str, measure: str, by: str | None = None) -> list[tuple[Any, ...]]:
    """The answer to a metric, by a dimension ``<semantic model>.<dimension>`` when given."""
    models = _models(result)
    (source,) = [m for m in models.values() if measure in {x["name"] for x in m["measures"]}]
    (found,) = [m for m in source["measures"] if m["name"] == measure]
    distinct = found["agg"] == "count_distinct"
    call = {"count_distinct": "count", "sum_boolean": "sum"}.get(found["agg"], found["agg"])
    value = f"{call}({'distinct ' if distinct else ''}a.{found['expr']})"
    rows = _rows_of(result, source)
    if by is None:
        text = f"select {value} from {rows} a"
    else:
        name, dimension = by.split(".")
        target = models[name]
        ones = {e["name"]: e["expr"] for e in target["entities"] if e["type"] != "foreign"}
        ((left, right),) = [
            (e["expr"], ones[e["name"]]) for e in source["entities"] if e["name"] in ones
        ]
        (expr,) = [d["expr"] for d in target["dimensions"] if d["name"] == dimension]
        text = (
            f"select b.{expr}, {value} from (select *, {left} as join_key from {rows}) a "
            f"left join {_rows_of(result, target)} b on a.join_key = b.{right} group by b.{expr}"
        )
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        return sorted(conn.execute(text).fetchall(), key=repr)


def _parses(result: Export, tmp_path: Path, *names: str) -> None:
    """``dbt parse`` takes the file, over a stub model for each entity it reads."""
    manifest = dbt_parse(result, ["visit", "person", *names], tmp_path / "dbt")
    assert len(manifest["semantic_models"]) == len(_models(result))


# --- dbt ----------------------------------------------------------------------------------------


def test_each_role_is_a_semantic_model_that_reads_its_own_rows(tmp_path: Path, url: str) -> None:
    result = dbt.export(visits(tmp_path), "visits")
    assert result.left_out == []
    assert sorted(result.warnings) == [
        READ("current_person", BY_RULE),
        READ("person_at_visit", "every row"),
        READ("person_version", "every row"),
    ]
    of_person = "select *\nfrom {{ ref('person') }}\n"
    assert {name: text for name, text in result.files.items() if name.endswith(".sql")} == {
        "current_person.sql": f"{of_person}where {RULE}\n",
        "person_at_visit.sql": of_person,
        "person_version.sql": of_person,
    }
    assert _ends(result) == {
        "visit": {
            "visit": ("primary", "id"),
            "person_at_visit": ("foreign", "person_sk"),
            "current_person_person_id": ("foreign", "person_id"),
        },
        "person_at_visit": {"person_at_visit": ("primary", "sk")},
        "current_person": {
            "current_person": ("primary", "sk"),
            "current_person_person_id": ("unique", "person_id"),
        },
        "person_version": {"person_version": ("primary", "sk")},
    }
    for name, sm in _models(result).items():
        meta = sm["config"]["meta"]
        assert sm["model"] == f"ref('{name}')"
        assert meta.get("factmodel_role_of") == (None if name == "visit" else "person")
        assert meta.get("factmodel_current_row_rule") == (RULE if name == NOW["role"] else None)
        assert meta["factmodel_physical_name"] == ("visit" if name == "visit" else "person")
    assert _ask(result, url, "amount", "person_at_visit.state") == OF_THE_DAY
    assert _ask(result, url, "amount", "current_person.state") == AMOUNTS_NOW
    assert _ask(result, url, "persons") == [(2,)]
    assert _ask(result, url, "versions") == [(3,)]
    _parses(result, tmp_path)


def test_one_role_alone_reads_its_own_rows_too(tmp_path: Path, url: str) -> None:
    result = dbt.export(visits(tmp_path, NOW, joins=[TO_NOW]), "visits")
    assert set(result.files) == {"visits.yml", "current_person.sql"}
    assert _ask(result, url, "amount", "current_person.state") == AMOUNTS_NOW


def test_a_role_that_is_left_out_takes_all_that_reads_it(tmp_path: Path) -> None:
    """A join that may find several persons picks none. Nothing else of the layer is lost."""

    def visit(data: dict[str, Any]) -> None:
        data["relationships"][0]["cardinality"] = "many_to_many"

    def layer(data: dict[str, Any]) -> None:
        said = {"meaning": "C.", "id": "from-tx", "predicate": "person_at_visit.state = 'TX'"}
        pairs = {"meaning": "C.", "id": "pairs", "distinct": ["visit.id", "person_at_visit.sk"]}
        data["concepts"] += [said, pairs]
        grain = {"entity": "person_at_visit", "fields": ["sk"]}
        data["measures"].append(data["measures"][-1] | {"id": "then", "grain": grain})
        data["measures"][-1]["expression"] = "person_at_visit.sk"
        data["measures"][-1]["time"] = {"field": "person_at_visit.valid_from", "granularity": "day"}

    model = visits(tmp_path, joins=[TO_AT, TO_NOW], visit=visit, layer=layer)
    result = dbt.export(model, "visits")
    (why,) = result.left_out
    assert why == (
        "entity person_at_visit: not exported, with join visit.to-version, measure then, concept "
        "state-at-visit, concept from-tx, concept pairs: visit.to-version is many_to_many, and a "
        "join that picks rows finds one at most"
    )
    assert [w for w in result.warnings if "visit.to-version" in w] == [why]
    assert set(result.files) == {"visits.yml", "current_person.sql", "person_version.sql"}
    assert set(_models(result)) == {"visit", "current_person", "person_version"}
    assert "person_at_visit" not in result.files["visits.yml"]
    _parses(result, tmp_path)


@pytest.mark.parametrize("joins", [[TO_NOW], [STORED, TO_AT, TO_NOW]], ids=["none", "two"])
def test_a_picked_role_with_no_join_or_two_is_left_out(joins: Any, tmp_path: Path) -> None:
    """The gate stops both layers; the export of a draft does not guess."""
    result = dbt.export(visits(tmp_path, joins=joins), "visits")
    (why,) = result.left_out
    two = "visit.to-stored-version and visit.to-version pick its rows; leave one of them"
    none = "no join of the layer picks its rows; add the one that does"
    assert f": {two if len(joins) > 1 else none}" in why
    assert "person_at_visit" not in _models(result)


def test_a_picked_entity_with_no_role_is_held_to_the_same(tmp_path: Path, url: str) -> None:
    picked = {k: v for k, v in AT.items() if k != "role"}

    def layer(data: dict[str, Any]) -> None:
        data["concepts"] = [{"id": "state", "meaning": "S.", "field": "person.state"}]

    result = dbt.export(visits(tmp_path / "key", picked, joins=[BY_KEY], layer=layer), "visits")
    assert (result.left_out, set(result.files)) == ([], {"visits.yml"})
    assert _ask(result, url, "amount", "person.state") == OF_THE_DAY


@pytest.mark.parametrize(
    ("joins", "by"),
    [([], "no join of the layer picks"), (["visit.to-version", BY_KEY], " pick its rows")],
    ids=["none", "two"],
)
def test_a_picked_entity_with_no_role_and_no_one_join_is_left_out(
    joins: list[str], by: str, tmp_path: Path
) -> None:
    picked = {k: v for k, v in AT.items() if k != "role"}
    result = dbt.export(visits(tmp_path, picked, joins=joins), "visits")
    (why,) = result.left_out
    assert why.startswith("entity person: not exported") and by in why
    assert set(_models(result)) == {"visit"}


def test_a_measure_over_a_picked_entity_with_no_role_is_not_exported(tmp_path: Path) -> None:
    picked = {k: v for k, v in AT.items() if k != "role"}

    def layer(data: dict[str, Any]) -> None:
        then = {"id": "then", "expression": "person.sk", "aggregation": "count"}
        then["grain"] = {"entity": "person", "fields": ["sk"]}
        then["time"] = {"field": "person.valid_from", "granularity": "day"}
        data["measures"].append(data["measures"][0] | then)

    result = dbt.export(visits(tmp_path, picked, joins=[BY_KEY], layer=layer), "visits")
    metrics = yaml.safe_load(result.files["visits.yml"])["metrics"]
    assert [metric["name"] for metric in metrics] == ["amount"]
    assert [w for w in result.warnings if w.startswith("measure ")] == [
        "measure then: its grain is person, whose rows a join picks, and a metric reads every row "
        "of the table; not exported"
    ]


def test_a_measure_or_a_formula_over_picked_rows_is_not_exported(tmp_path: Path) -> None:
    """A metric reads every row of its table, also the versions that no visit meets."""

    def layer(data: dict[str, Any]) -> None:
        (count,) = [m for m in data["measures"] if m["id"] == "versions"]
        at = {
            "grain": {"entity": "person_at_visit", "fields": ["sk"]},
            "time": {"field": "person_at_visit.valid_from", "granularity": "day"},
        }
        data["measures"] += [
            count | at | {"id": "then", "expression": "person_at_visit.sk"},
            count
            | at
            | {
                "id": "twice",
                "expression": "COUNT(person_at_visit.sk) * 2",
                "aggregation": "none",
            },
        ]

    result = dbt.export(visits(tmp_path, layer=layer), "visits")
    assert {m["name"] for m in yaml.safe_load(result.files["visits.yml"])["metrics"]} == {
        "amount",
        "persons",
        "versions",
    }
    assert [w for w in result.warnings if w.startswith("measure ")] == [
        f"measure {name}: its grain is person_at_visit, whose rows a join picks, and a metric "
        "reads every row of the table; not exported"
        for name in ("then", "twice")
    ]


ID = "visit.person_id = person.person_id"


@pytest.mark.parametrize(
    ("rule", "join", "held"),
    [
        (RULE, ID, True),
        (RULE, f"{ID} AND person.valid_to IS NULL", True),
        (RULE, f"person.valid_to IS NULL AND {ID}", True),
        (RULE, f"{ID} AND person.valid_to IS NULL; -- now", True),
        ("person.valid_to IS NULL", f"{ID} AND person.valid_to IS NULL", True),
        (f"{RULE} /* open */", f"{ID} AND person.valid_to IS NULL /* now */", True),
        (f"{RULE} AND state <> 'XX'", f"{ID} AND person.valid_to IS NULL", True),
        (
            f"{RULE} AND state <> 'XX'",
            f"{ID} AND person.state <> 'XX' AND person.valid_to IS NULL",
            True,
        ),
        (
            f"{RULE} OR state = 'XX'",
            f"{ID} AND (person.valid_to IS NULL OR person.state = 'XX')",
            True,
        ),
        # a negated part before a comparison keeps its text under the name of the role
        (
            f"{RULE} AND state NOT IN ('XX') >= (1 = 1)",
            f"{ID} AND person.valid_to IS NULL AND person.state NOT IN ('XX') >= (1 = 1)",
            True,
        ),
        # a condition that the rows of the dbt model do not hold already
        (RULE, f"{ID} AND person.valid_to IS NULL AND visit.day >= person.valid_from", False),
        (RULE, f"{ID} AND person.state IS NULL", False),
        (RULE, f"{ID} AND person.valid_to IS NOT NULL", False),
        (RULE, f"{ID} AND visit.day IS NULL", False),
        (f"{RULE} OR state = 'MA'", f"{ID} AND person.valid_to IS NULL", False),
    ],
)
def test_a_join_may_repeat_the_conditions_of_the_rule(
    rule: str, join: str, held: bool, tmp_path: Path, url: str
) -> None:
    def person(data: dict[str, Any]) -> None:
        data["keys"]["current_row_rule"] = rule

    def visit(data: dict[str, Any]) -> None:
        _to_current(data)["join"] = join

    now = NOW | {"current_row_rule": rule}
    model = visits(tmp_path, now, joins=[TO_NOW], person=person, visit=visit)
    result = dbt.export(model, "visits")
    note = "join visit.to-current: not a single-field equality; not exported"
    assert (note in result.warnings) is not held
    if held:
        assert _ask(result, url, "amount", "current_person.state") == AMOUNTS_NOW
    else:
        assert _ends(result)["visit"] == {"visit": ("primary", "id")}


@pytest.mark.parametrize("before", ["AND", "AND person.state = 'TX' OR", "AND CASE WHEN"])
def test_a_quoted_entity_right_after_a_word_exports(before: str, tmp_path: Path) -> None:
    """The join of a negated part keeps its own text, and the name of the role has no quotes."""
    end = " THEN TRUE END" if before.endswith("WHEN") else ""

    def visit(data: dict[str, Any]) -> None:
        _to_current(data)["join"] = f"{ID} {before}\"person\".state NOT IN ('XX') = (1 = 1){end}"

    model = visits(tmp_path, NOW, joins=[TO_NOW], visit=visit)
    assert dbt.export(model, "visits").files
    assert ossie.export(model, "visits").files


@pytest.mark.parametrize(
    ("rule", "condition", "held"),
    [
        ("people.valid_to IS NULL", "person.valid_to IS NULL", True),
        ("person.valid_to IS NULL", "person.valid_to IS NULL", True),
        # a field inside another one is not the field of the same name
        ("home.city IS NULL", "person.city IS NULL", False),
        ("people.home.city IS NULL", "person.city IS NULL", False),
        ("city IS NULL", "person.city IS NULL", True),
    ],
)
def test_a_rule_is_known_by_the_names_it_may_give_its_table(
    rule: str, condition: str, held: bool, tmp_path: Path
) -> None:
    def person(data: dict[str, Any]) -> None:
        data["physical_name"] = "hr.people"
        data["keys"]["current_row_rule"] = rule
        plain = data["fields"][-1]
        data["fields"] += [
            plain | {"name": "city"},
            plain | {"name": "home", "type": "STRUCT(city TEXT)"},
            plain | {"name": "city", "path": "home.city"},
        ]

    def visit(data: dict[str, Any]) -> None:
        _to_current(data)["join"] = f"{ID} AND {condition}"

    now = NOW | {"current_row_rule": rule}
    model = visits(tmp_path, now, joins=[TO_NOW], ties=None, person=person, visit=visit)
    result = dbt.export(model, "visits")
    assert result.left_out == []
    note = "join visit.to-current: not a single-field equality; not exported"
    assert (note in result.warnings) is not held


def test_only_the_rule_of_its_own_end_may_be_repeated(tmp_path: Path) -> None:
    """``person_version`` keeps every row, so the condition says something there."""
    model = visits(tmp_path, joins=[STORED, {"join": "visit.to-current", "to": "person_version"}])
    result = dbt.export(model, "visits")
    assert "join visit.to-current: not a single-field equality; not exported" in result.warnings


def test_a_layer_with_no_role_writes_its_joins_as_before(tmp_path: Path) -> None:
    clinic = {"entity": "clinic", "current_row_rule": RULE}

    def layer(data: dict[str, Any]) -> None:
        data.update(entities=[VISITS, clinic], joins=[CLINIC])
        data["concepts"] = [{"id": "clinic", "meaning": "C.", "field": "clinic.name"}]
        data["measures"] = [m for m in data["measures"] if m["id"] == "amount"]

    result = dbt.export(visits(tmp_path, layer=layer), "visits")
    assert f"join {CLINIC}: not a single-field equality; not exported" in result.warnings
    assert set(result.files) == {"visits.yml", "clinic_current.sql"}
    assert "factmodel_role_of" not in result.files["visits.yml"]


@pytest.mark.parametrize(
    ("ties", "kind", "said"), [(None, "foreign", "not run"), (0, "unique", ""), (1, "foreign", "1")]
)
def test_the_key_of_a_role_is_unique_where_the_rule_of_its_entity_is_measured(
    ties: int | None, kind: str, said: str, tmp_path: Path
) -> None:
    """The probe reads the entity, whose rule each role with that rule applies."""
    also = NOW | {"role": "person_today"}

    def visit(data: dict[str, Any]) -> None:
        data["relationships"].append(_link("to-today", "person", ID, "many_to_one"))

    joins = [TO_NOW, {"join": "visit.to-today", "to": "person_today"}]
    result = dbt.export(visits(tmp_path, NOW, also, joins=joins, ties=ties, visit=visit), "visits")
    for name in ("current_person", "person_today"):
        assert _ends(result)[name][f"{name}_person_id"] == (kind, "person_id")
        notes = [w for w in result.warnings if w.startswith(f"entity {name}: person_id has type")]
        assert len(notes) == (kind == "foreign")
        for note in notes:
            assert f"another field of {name} through visit" in note
            if ties is None:
                assert "result of the current_row_ties probe of person, which tests" in note
                assert note.endswith(f"leaves one row per person_id (now: {said})")
            else:
                assert "probe current-row-ties-person measured tied_keys 1" in note


def test_the_key_of_a_role_with_every_version_repeats(tmp_path: Path) -> None:
    """A measured rule says nothing of a role that does not apply it."""

    def visit(data: dict[str, Any]) -> None:
        _to_current(data)["join"] = ID

    joins = [{"join": "visit.to-current", "to": "person_version"}]
    result = dbt.export(visits(tmp_path, NOW, EVERY, joins=joins, visit=visit), "visits")
    assert _ends(result)["person_version"]["person_version_person_id"] == ("foreign", "person_id")
    (note,) = [w for w in result.warnings if "person_id has type foreign" in w]
    assert "entity person_version: person_id" in note and "keys.versions: per_change" in note


HOME = {"join": "person.to-home", "from": "current_person"}


def at_home(tmp_path: Path, join: str, **clinic: Any) -> Path:
    """The clinic of a person now: a join whose source is a role."""

    def person(data: dict[str, Any]) -> None:
        data["relationships"] = [_link("to-home", "clinic", join, "many_to_one")]

    def layer(data: dict[str, Any]) -> None:
        data["concepts"] = [{"id": "clinic", "meaning": "C.", "field": "clinic.name"}]

    items = [NOW, {"entity": "clinic", "current_row_rule": RULE}]
    model = visits(tmp_path, *items, joins=[TO_NOW, HOME], ties=None, person=person, layer=layer)
    _change(model.root, "physical/entities/clinic.yaml", lambda d: d.update(clinic))
    return model.root


@pytest.mark.parametrize(
    ("stated", "said"),
    [
        ({"cardinality": "many_to_many"}, "person.to-home is many_to_many, see F-0001"),
        (
            {"expected": {"repeated_rows": 4, "reason": "Measured."}},
            "person.to-home states expected.repeated_rows: 4",
        ),
    ],
    ids=["many_to_many", "repeated_rows"],
)
def test_a_note_names_the_relationship_the_probe_and_the_finding_of_the_model(
    stated: dict[str, Any], said: str, tmp_path: Path
) -> None:
    """They stand on the entity, whatever name the layer gives to it."""
    root = at_home(tmp_path, "person.sk = clinic.clinic_id")
    record(root, "fan-out-person-to-home", {"max_fan_out": 2, "rows_read": 3})
    _change(root, PERSON, lambda d: d["relationships"][0].update(stated))
    finding = {
        "kind": "finding",
        "id": "F-0001",
        "title": "A clinic has several versions",
        "status": "open",
        "description": "Two of them are open.",
        "opened_on": "2026-12-24",
        "about": ["person.to-home"],
        "evidence": ["ev-confirmed"],
    }
    _write(root, "registers/findings/F-0001.yaml", finding)
    result = dbt.export(load_model(root), "visits")
    (note,) = [w for w in result.warnings if "clinic_id has type foreign" in w]
    assert note.startswith("entity clinic: clinic_id ") and said in note
    assert "probe fan-out-person-to-home measured max_fan_out 2" in note
    assert "another field of clinic through current_person" in note
    assert "current_person.to-home" not in note


def test_a_join_from_a_role_that_is_left_out_has_its_name_in_the_layer(tmp_path: Path) -> None:
    root = at_home(tmp_path, "person.sk = clinic.clinic_id")
    also = _link("to-other", "clinic", "person.person_id = clinic.clinic_id", "many_to_one")
    _change(root, PERSON, lambda d: d["relationships"].append(also))
    _change(root, LAYER, lambda d: d["joins"].append(HOME | {"join": "person.to-other"}))
    result = dbt.export(load_model(root), "visits")
    assert (
        "join current_person.to-other: current_person already joins clinic by another field; not "
        "exported"
    ) in result.warnings


def test_a_note_on_an_end_names_the_relationship_or_the_entity(tmp_path: Path) -> None:
    """What the reader changes stands in the file of the entity, not in the layer."""
    once = {"primary": ["clinic_id"], "current_row_rule": None}
    root = at_home(tmp_path, "person.sk = clinic.clinic_id", keys=once)
    _change(root, PERSON, lambda d: d["relationships"][0].update(cardinality="unknown"))
    _change(root, VISIT, lambda d: _to_current(d).update(join="visit.id = person.state"))
    notes = dbt.export(load_model(root), "visits").warnings
    (note,) = [w for w in notes if w.startswith("entity clinic: clinic_id has type foreign")]
    assert "that it holds a value once (person.to-home is unknown)" in note
    assert "state the cardinality of person.to-home and export again" in note
    (note,) = [w for w in notes if w.startswith("entity current_person: state has type foreign")]
    assert "no key of person says that it holds a value once" in note


def test_a_measured_fan_out_of_a_join_from_a_role_makes_another_key_unique(tmp_path: Path) -> None:
    fields = ("clinic_id", "code", "valid_from", "valid_to", "name")
    clinic = _entity("clinic", list(fields))
    clinic["keys"] |= {"primary": ["clinic_id", "valid_from"], "current_row_rule": RULE}
    clinic["keys"] |= {"versions": "per_change", "version_of": ["clinic_id"], "unique": [["code"]]}
    root = at_home(tmp_path, "person.sk = clinic.clinic_id", **clinic)
    _change(root, PERSON, lambda d: d["relationships"][0].update(join="person.sk = clinic.code"))
    before = dbt.export(load_model(root), "visits")
    assert _ends(before)["clinic"]["clinic_code"] == ("foreign", "code")
    (note,) = [w for w in before.warnings if "code has type foreign" in w]
    assert "a result of the fan_out probe of person.to-home, which tests" in note
    record(root, "fan-out-person-to-home", {"max_fan_out": 1, "rows_read": 3})
    after = dbt.export(load_model(root), "visits")
    assert _ends(after)["clinic"]["clinic_code"] == ("unique", "code")
    assert _ends(after)["current_person"]["clinic_code"] == ("foreign", "sk")


def test_a_rule_with_no_sure_form_leaves_out_the_roles_that_apply_it(
    tmp_path: Path, url: str
) -> None:
    rule = "ROW_NUMBER() OVER (PARTITION BY person_id ORDER BY valid_from DESC) = 1"

    def person(data: dict[str, Any]) -> None:
        data["keys"]["current_row_rule"] = rule

    items = [AT, NOW | {"current_row_rule": rule}, EVERY]
    both = visits(tmp_path / "both", *items, joins=[TO_AT, TO_NOW], ties=None, person=person)
    left_out = dbt.export(both, "visits").left_out
    assert [why.partition(", concept")[0] for why in left_out] == [
        "entity current_person: not exported, with join visit.to-current, measure persons",
    ]
    result = dbt.export(visits(tmp_path, *items, ties=None, person=person), "visits")
    (why,) = result.left_out
    assert why.startswith(
        "entity current_person: not exported, with join visit.to-current, measure persons, concept "
        "state-now: its current-row rule has no sure form in dbt, because "
    )
    assert why.endswith(
        "write the rule as an SQL condition on one row of person, or model a view that holds its "
        "current rows"
    )
    assert set(_models(result)) == {"visit", "person_at_visit", "person_version"}
    assert _ask(result, url, "amount", "person_at_visit.state") == OF_THE_DAY


def test_a_rule_that_reads_a_table_reads_the_model_of_its_entity(tmp_path: Path, url: str) -> None:
    """Not the dbt model of a role, which is written over the same table."""
    newest = "SELECT MAX(p.valid_from) FROM person AS p WHERE p.person_id = person.person_id"
    rule = f"valid_from = ({newest}) AND EXISTS (SELECT 1 FROM clinic AS c)"

    def person(data: dict[str, Any]) -> None:
        data["keys"]["current_row_rule"] = rule

    def visit(data: dict[str, Any]) -> None:
        _to_current(data)["join"] = ID

    now = NOW | {"current_row_rule": rule}
    clinics = EVERY | {"entity": "clinic", "role": "clinic_version"}
    edits = {"person": person, "visit": visit}
    result = dbt.export(visits(tmp_path, now, EVERY, clinics, joins=[TO_NOW], **edits), "visits")
    text = rule.replace("FROM person", "FROM {{ ref('person') }}")
    text = text.replace("FROM clinic", "FROM {{ ref('clinic') }}")
    assert result.files["current_person.sql"] == (
        f"select *\nfrom {{{{ ref('person') }}}} person\nwhere {text}\n"
    )
    assert _ask(result, url, "amount", "current_person.state") == AMOUNTS_NOW


@pytest.mark.parametrize("last", [True, False], ids=["role last", "role first"])
def test_two_dbt_models_never_share_a_name(last: bool, tmp_path: Path, url: str) -> None:
    """A role may have the name that the dbt model of another entity would take."""
    clinic = {"entity": "clinic", "current_row_rule": RULE}
    taken = NOW | {"role": "clinic_current"}
    joins = [CLINIC, {"join": "visit.to-current", "to": "clinic_current"}]

    def layer(data: dict[str, Any]) -> None:
        data["concepts"] = [{"id": "state", "meaning": "S.", "field": "clinic_current.state"}]
        data["concepts"] += [{"id": "clinic", "meaning": "C.", "field": "clinic.name"}]

    items = [clinic, taken] if last else [taken, clinic]
    result = dbt.export(visits(tmp_path, *items, joins=joins, layer=layer), "visits")
    models = _models(result)
    names = {name: sm["model"][5:-2] for name, sm in models.items()}
    assert sorted(names) == ["clinic", "clinic_current", "visit"]
    assert len({*names.values()}) == 3 and "clinic" not in names.values()
    assert set(result.files) == {"visits.yml"} | {f"{names[n]}.sql" for n in names if n != "visit"}
    assert "ref('clinic')" in result.files[f"{names['clinic']}.sql"]
    assert "ref('person')" in result.files[f"{names['clinic_current']}.sql"]
    assert _ask(result, url, "amount", "clinic_current.state") == AMOUNTS_NOW
    _parses(result, tmp_path, "clinic")


def test_a_role_may_have_the_id_of_its_own_entity(tmp_path: Path, url: str) -> None:
    """The dbt model of that name is the table, and one that reads itself does not run."""

    def layer(data: dict[str, Any]) -> None:
        data["concepts"] = [{"id": "state", "meaning": "S.", "field": "person.state"}]

    items = [NOW | {"role": "person"}, EVERY]
    joins = [{"join": "visit.to-current", "to": "person"}]
    result = dbt.export(visits(tmp_path, *items, joins=joins, layer=layer), "visits")
    assert _models(result)["person"]["model"] == "ref('person_rows')"
    assert result.files["person_rows.sql"].endswith("{{ ref('person') }}\nwhere valid_to IS NULL\n")
    assert _ask(result, url, "amount", "person.state") == AMOUNTS_NOW
    _parses(result, tmp_path)


@pytest.mark.parametrize("export", [ossie.export, dbt.export])
@pytest.mark.parametrize(
    ("items", "joins", "message"),
    [
        ([NOW, NOW], [TO_NOW], "the role 'current_person' is given twice [role_conflict]"),
        (
            [NOW, {k: v for k, v in EVERY.items() if k != "role"}],
            [TO_NOW],
            "'person' is listed 2 times, here with no role [role_conflict]",
        ),
        ([EVERY], [TO_NOW], "'visit.to-current' names the role 'current_person', which no entity"),
    ],
    ids=["twice", "not named", "unknown"],
)
def test_a_layer_whose_names_mean_two_things_is_refused(
    export: Any, items: Any, joins: Any, message: str, tmp_path: Path
) -> None:
    """The gate stops it too, but the export runs on a layer that no gate has read."""
    model = load_model(_with_roles(tmp_path, *items, joins=joins))
    with pytest.raises(ExportError, match=re.escape(f"layer 'visits': {message}")):
        export(model, "visits")


def test_the_command_writes_the_files_and_names_what_it_leaves_out(tmp_path: Path) -> None:
    root = visits(tmp_path, joins=[TO_NOW]).root
    out = tmp_path / "out"
    args = ["export", "--root", str(root), "--layer", "visits", "--out", str(out)]
    done = CliRunner().invoke(app, [*args, "--target", "dbt"])
    assert done.exit_code == 0, done.output
    assert done.stderr.startswith("entity person_at_visit: not exported, with concept state-at")
    names = {"visits.yml", "current_person.sql", "person_version.sql", "EXPORT_NOTES.md"}
    assert {path.name for path in out.iterdir()} == names
    done = CliRunner().invoke(app, [*args, "--target", "ossie"])
    assert done.exit_code == 0, done.output


# --- Ossie --------------------------------------------------------------------------------------


@pytest.mark.parametrize("version", sorted(ossie.SPECS))
def test_each_role_is_a_dataset_over_the_table_of_its_entity(version: str, tmp_path: Path) -> None:
    def visit(data: dict[str, Any]) -> None:
        _to_current(data)["join"] = ID

    model = visits(tmp_path, visit=visit)
    doc, notes = pinned(model, "visits", version)
    assert {d["name"]: d["source"] for d in doc["datasets"]} == {
        "visit": "visit",
        "person_at_visit": "person",
        "current_person": "person",
        "person_version": "person",
    }
    assert {
        (r["from"], *r["from_columns"], r["to"], *r["to_columns"]) for r in doc["relationships"]
    } == {
        ("visit", "person_sk", "person_at_visit", "sk"),
        ("visit", "person_id", "current_person", "person_id"),
    }
    reads = {d["name"]: _vendor(d, version) for d in doc["datasets"]}
    assert {name: (r.get("role_of"), r.get("rows")) for name, r in reads.items()} == {
        "visit": (None, None),
        "person_at_visit": ("person", "picked_by_join"),
        "current_person": ("person", None),
        "person_version": ("person", "all_versions"),
    }
    assert reads["current_person"]["current_row_rule"] == RULE
    told = doc["ai_context"]["instructions"]
    assert "Datasets that read one entity in a role, and the rows each stands for:\n" in told
    found = "the row that the join visit.to-stored-version finds, never the table alone"
    assert f"- person_at_visit, a role of person: {found}\n" in told
    assert f"- current_person, a role of person: the rows where {RULE}\n" in told
    assert "- person_version, a role of person: every row\n" in told
    assert [n for n in notes if n.startswith("dataset ")] == [
        f"dataset {name}: a role of person, over its whole table; it stands for {rows}, which is "
        "text in ai_context and in custom_extensions, and a tool that does not read them reads "
        "every row"
        for name, rows in (("person_at_visit", found), ("current_person", f"the rows where {RULE}"))
    ]


def test_a_picked_role_that_no_join_reaches_names_no_join(tmp_path: Path) -> None:
    """The gate stops the layer; the export of a draft says what is known."""
    result = ossie.export(visits(tmp_path, joins=[TO_NOW]), "visits")
    found = "the row that a join finds, never the table alone"
    (doc,) = yaml.safe_load(result.files["visits.ossie.yaml"])["semantic_model"]
    told = doc["ai_context"]["instructions"]
    assert f"- person_at_visit, a role of person: {found}\n" in told
    (note,) = [w for w in result.warnings if w.startswith("dataset person_at_visit:")]
    assert f"it stands for {found}, which is text" in note


@pytest.mark.parametrize(
    ("listed", "rows"),
    [(None, f"the rows where {RULE}"), ("state = 'TX'", "the rows where state = 'TX'")],
)
def test_the_text_of_a_role_names_the_rule_its_dataset_carries(
    listed: str | None, rows: str, tmp_path: Path
) -> None:
    """The rule of the entity, or another that a draft lists; the gate holds them equal."""
    model = visits(tmp_path, NOW | {"current_row_rule": listed}, joins=[TO_NOW], ties=None)
    doc = ossie.export(model, "visits").files["visits.ossie.yaml"]
    (told,) = yaml.safe_load(doc)["semantic_model"]
    assert f"- current_person, a role of person: {rows}\n" in told["ai_context"]["instructions"]
    (now,) = [d for d in told["datasets"] if d["name"] == "current_person"]
    assert _vendor(now, "0.1.1")["current_row_rule"] == rows.removeprefix("the rows where ")
