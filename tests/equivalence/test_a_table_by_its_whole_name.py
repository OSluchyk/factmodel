"""D-081: which entity a table of a reference is, is told by the whole name the query gives it. A
name with a schema that is the table of no entity gives none, and the item says so."""

import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import CorpusItem
from factmodel.model.loader import Model, load_model
from factmodel.model.types import Layer
from tests.equivalence.test_reference_without_its_picking_join import (
    OF_NONE,
    _asks,
    _cli,
    _reviewed,
    url,
)
from tests.gate.test_roles_of_an_entity import NOW, _with_roles
from tests.gate.test_rows_picked_by_a_join import (
    AS_OF,
    COPIED,
    PERSON,
    PICKED,
    RANGE,
    _change,
    _issues,
    _model,
)

__all__ = ["url"]
CLINICS = "physical/entities/clinic.yaml"
CLINIC_NOW = {"entity": "clinic", "current_row_rule": "valid_to IS NULL"}
MODES = ("plain", "role", "picked", "three roles")
NOT_KNOWN = "the reference names a table the trace cannot attribute: only its last part is that of"
WITHOUT = "p: it is read, and no condition is on a field of its current-row rule"


def _read(
    tmp_path: Path, mode: str, person: str, clinic: str = "raw.clinic"
) -> tuple[Layer, Model]:
    """The layer of the visits, with its persons and clinics in tables of these names."""
    if mode == "role":
        root = _with_roles(tmp_path, NOW | {"role": "p"}, CLINIC_NOW, joins=[])
    elif mode == "three roles":
        root = _with_roles(tmp_path)
    else:
        root = _model(tmp_path, PICKED if mode == "picked" else COPIED)
    _change(root, PERSON, lambda d: d.update(physical_name=person))
    _change(root, CLINICS, lambda d: d.update(physical_name=clinic))
    model = load_model(root)
    return model.layers["visits"], model


def _trace(query: str, read: tuple[Layer, Model]) -> tracing.Trace:
    return tracing.trace(query, *read)


def _unresolved(query: str, read: tuple[Layer, Model]) -> int:
    return tracing.coverage(*read, [("pass", _trace(query, read))]).unresolved_items


COUNT = "SELECT COUNT(*) FROM {t} AS p"
GROUP = "SELECT p.state, p.name, COUNT(*) FROM {t} AS p WHERE p.valid_to IS NULL GROUP BY 1, 2"
# {t} is the table, and {c} what a field calls it
FORMS = {
    "count": COUNT,
    "group": GROUP,
    "no alias": "SELECT {c}.state, COUNT(*) FROM {t} WHERE {c}.valid_to IS NULL GROUP BY 1",
    "fields with no table": "SELECT state FROM {t} WHERE valid_to IS NULL",
    "in a join": f"SELECT COUNT(p.sk) FROM visit JOIN {{t}} AS p ON {RANGE}".replace(
        "person.", "p."
    ),
    "in a CTE": "WITH c AS (SELECT * FROM {t} WHERE {c}.valid_to IS NULL) SELECT c.state FROM c",
    "in a subquery": "SELECT COUNT(*) FROM visit WHERE EXISTS "
    "(SELECT 1 FROM {t} WHERE {c}.sk = visit.person_sk)",
    "around a subquery": "SELECT COUNT(*) FROM {t} WHERE EXISTS "
    "(SELECT 1 FROM visit WHERE {c}.sk = visit.person_sk AND {c}.valid_to IS NULL)",
    "newest row": "SELECT COUNT(*) FROM {t} WHERE {c}.valid_from = "
    "(SELECT MAX(x.valid_from) FROM {t} AS x WHERE x.person_id = {c}.person_id)",
    "a part that is not followed": "SELECT COUNT(*) FROM visit CROSS JOIN LATERAL ({t}) AS t",
    "no query": "CREATE TABLE z AS SELECT * FROM {t}",
}
NAMES = [
    ("dwh.clinic", "raw.clinic", "dwh.clinic", "person"),
    ("dwh.clinic", "raw.clinic", "raw.clinic", "clinic"),
    ("dwh.dim_person", "raw.dim_person", "dwh.dim_person", "person"),
    ("dwh.dim_person", "raw.dim_person", "raw.dim_person", "clinic"),
    ("dwh.clinic", "raw.clinic", '"DWH"."Clinic"', "person"),
    # a shorter and a longer name of the table of one entity alone
    ("db.dwh.clinic", "raw.clinic", "dwh.clinic", "db.dwh.clinic"),
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("person", "clinic", "name", "same"), NAMES)
def test_the_name_of_the_table_of_one_entity_reads_as_its_id(
    tmp_path: Path, mode: str, person: str, clinic: str, name: str, same: str
) -> None:
    read = _read(tmp_path, mode, person, clinic)
    for form, query in FORMS.items():
        expected = _trace(query.format(t=same, c=same.split(".")[-1]), read)
        for called in {name, name.split(".")[-1]}:
            assert _trace(query.format(t=name, c=called), read) == expected, (form, called)


def test_the_entity_and_its_concept_are_those_of_the_table(tmp_path: Path) -> None:
    read = _read(tmp_path, "plain", "dwh.clinic")
    found = _trace(GROUP.format(t="dwh.clinic"), read)
    assert (found.entities, found.concepts) == (("person",), ("state",))
    found = _trace(COUNT.format(t="db.dwh.clinic"), read)
    assert (found.entities, found.unknown_tables) == (("person",), 0)


def test_the_checks_ask_the_entity_of_the_table(tmp_path: Path) -> None:
    query = COUNT.format(t="dwh.clinic")
    found = _trace(query, _read(tmp_path / "role", "role", "dwh.clinic"))
    assert (found.entities, found.no_rule) == (("p",), (WITHOUT,))
    found = _trace(query, _read(tmp_path / "picked", "picked", "dwh.clinic"))
    assert found.unpicked == (f"{AS_OF}: person is read, and visit is not",)
    assert found.unverified == ()


OF_NO_ENTITY = [
    ("dwh.person", "raw.clinic", "stage.person"),
    ("dwh.clinic", "raw.clinic", "stage.clinic"),
    ("dwh.dim_person", "raw.dim_person", "dwh.person"),
    ("dwh.dim_person", "raw.dim_person", "stage.dim_person"),
    ("db.main.person", "raw.clinic", "stage.person"),
    ("db.main.person", "raw.clinic", "db.stage.person"),
    ("dwh.person", "raw.clinic", "srv.db.stage.person"),
    ("db.dwh.clinic", "raw.clinic", "other.dwh.clinic"),
]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(("person", "clinic", "name"), OF_NO_ENTITY)
def test_a_name_that_is_the_table_of_no_entity_gives_nothing(
    tmp_path: Path, mode: str, person: str, clinic: str, name: str
) -> None:
    read = _read(tmp_path, mode, person, clinic)
    for query in (COUNT, GROUP, COUNT.replace("AS p", "AS current_person")):
        found = _trace(query.format(t=name), read)
        assert found.unknown_tables == 1
        for key in ("entities", "fields", "concepts", "outside_layer"):
            assert getattr(found, key) == (), key
        for key in ("no_rule", "entity_no_rule", "unpicked", "no_role"):
            assert getattr(found, key) == (), key


def test_an_item_that_names_such_a_table_is_counted(tmp_path: Path) -> None:
    read = _read(tmp_path / "one", "plain", "dwh.person")
    # a table that shares no part of its name with an entity is counted as before
    for name, counted in {"stage.person": 1, "person": 0, "sales.orders": 0, "orders": 0}.items():
        found = _trace(COUNT.format(t=name), read)
        assert found.unresolved == 0
        assert _unresolved(COUNT.format(t=name), read) == counted, name
    read = _read(tmp_path / "two", "plain", "dwh.dim_person", "raw.dim_person")
    assert _unresolved(COUNT.format(t="stage.dim_person"), read) == 0
    # in a part the trace does not follow
    query = "SELECT 1 FROM visit CROSS JOIN LATERAL (hr.person) AS t"
    assert (_trace(query, read).unattributed, _unresolved(query, read)) == (1, 1)
    read = _read(tmp_path / "three", "picked", "dwh.person")
    for text in (query, "INSERT INTO stage.person SELECT * FROM visit"):
        found = _trace(text, read)
        assert (found.unverified, found.unattributed) == ((OF_NONE,), 1)


BESIDE_THE_JOIN = {
    "alone": ((), "stage.person AS p"),
    "beside the join": (("person", "visit"), f"visit JOIN person ON {RANGE}, stage.person AS p"),
    "in place of the entity": (("visit",), f"visit JOIN stage.person AS person ON {RANGE}"),
    "beside the entity": (("person",), "person, stage.person AS p"),
}


@pytest.mark.parametrize("form", BESIDE_THE_JOIN)
def test_the_join_that_picks_rows_is_named_beside_such_a_table(tmp_path: Path, form: str) -> None:
    entities, tables = BESIDE_THE_JOIN[form]
    found = _trace(f"SELECT COUNT(*) FROM {tables}", _read(tmp_path, "picked", "dwh.person"))
    assert (found.entities, found.unknown_tables) == (entities, 1)
    assert found.unverified == (OF_NONE,)
    if form == "in place of the entity":
        assert found.fields == ("visit.day", "visit.person_id")


def test_a_role_is_named_beside_such_a_table(tmp_path: Path) -> None:
    query = "SELECT COUNT(*) FROM stage.person"
    found = _trace(query, _read(tmp_path / "one", "role", "dwh.person"))
    assert found.rule_unverified == (f"p: {NOT_KNOWN} person",)
    read = _read(tmp_path / "three", "three roles", "dwh.person")
    for tables in ("stage.person", "stage.person AS current_person", "person, stage.person AS p"):
        found = _trace(f"SELECT COUNT(*) FROM {tables}", read)
        assert found.rule_unverified == (f"current_person: {NOT_KNOWN} person",)
        assert found.unverified == (f"{AS_OF}: {NOT_KNOWN} person",)
        assert bool(found.no_role) == tables.startswith("person")


def test_such_a_table_in_a_rule_is_not_that_of_the_entity(tmp_path: Path) -> None:
    """The rule picks the newest load of its own table, the reference that of another one."""
    rule = {"current_row_rule": "valid_from = (SELECT MAX(valid_from) FROM dwh.person)"}
    root = _with_roles(tmp_path, NOW | {"role": "p"} | rule, joins=[])
    _change(root, PERSON, lambda d: d.update(physical_name="dwh.person"))
    model = load_model(root)
    read = (model.layers["visits"], model)
    query = "SELECT COUNT(*) FROM person WHERE valid_from = (SELECT MAX(valid_from) FROM {})"
    for name in ("person", "dwh.person"):
        found = _trace(query.format(name), read)
        assert (found.no_rule, found.rule_unverified) == ((), ())
    found = _trace(query.format("stage.person"), read)
    assert found.no_rule == () and len(found.rule_unverified) == 2


def test_a_rule_that_reads_such_a_table_itself_is_applied_and_named(tmp_path: Path) -> None:
    rule = {"current_row_rule": "valid_from = (SELECT MAX(valid_from) FROM stage.person)"}
    root = _with_roles(tmp_path, NOW | {"role": "p"} | rule, joins=[])
    _change(root, PERSON, lambda d: d.update(physical_name="dwh.person"))
    model = load_model(root)
    query = f"SELECT COUNT(*) FROM person WHERE {rule['current_row_rule']}"
    found = _trace(query, (model.layers["visits"], model))
    assert (found.no_rule, found.rule_unverified) == ((), (f"p: {NOT_KNOWN} person",))


# --- the fields of a table ----------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["plain", "role"])
@pytest.mark.parametrize("person", ["main.person", "dwh.dim_person", "dwh.clinic"])
def test_a_field_that_names_its_table_in_full_is_a_field_of_it(
    tmp_path: Path, mode: str, person: str
) -> None:
    read = _read(tmp_path, mode, person)
    expected = _trace("SELECT COUNT(*) FROM person WHERE person.valid_to IS NULL", read)
    assert (expected.no_rule, expected.rule_unverified) == ((), ())
    for of in (f"{person}.", f"{person.split('.')[-1]}.", ""):
        query = f"SELECT COUNT(*) FROM {person} WHERE {of}valid_to IS NULL"
        assert _trace(query, read) == expected, of


def test_two_tables_with_one_last_part_are_told_apart(tmp_path: Path) -> None:
    """Beside each other, and one around the other."""
    read = _read(tmp_path, "role", "dwh.clinic")
    ruled = "{0}.valid_to IS NULL AND {1}.valid_to IS NULL"
    for query in (
        f"SELECT COUNT(*) FROM {{0}} JOIN {{1}} ON {{1}}.clinic_id = {{0}}.sk WHERE {ruled}",
        f"SELECT COUNT(*) FROM {{0}} WHERE EXISTS (SELECT 1 FROM {{1}} WHERE {ruled})",
    ):
        found = _trace(query.format("dwh.clinic", "raw.clinic"), read)
        assert found == _trace(query.format("person", "clinic"), read)
        assert found.entities == ("clinic", "p") and found.rule_unverified == ()
    query = "SELECT COUNT(*) FROM dwh.clinic JOIN stage.clinic ON stage.clinic.sk = dwh.clinic.sk"
    found = _trace(query, read)
    assert (found.entities, found.fields, found.unknown_tables) == (("p",), ("p.sk",), 1)


AMBIGUOUS = {
    "beside a table of no entity": ("person", "dwh.person", "person, stage.person"),
    "beside the table of another entity": ("person", "dwh.clinic", "dwh.clinic, raw.clinic"),
    "beside an alias": ("person", "dwh.person", "stage.person JOIN clinic AS person ON 1 = 1"),
}


@pytest.mark.parametrize("form", AMBIGUOUS)
def test_a_field_that_may_be_of_two_tables_is_of_neither(tmp_path: Path, form: str) -> None:
    """It is not given to a table around them, nor taken from the one it may be of."""
    outer, person, tables = AMBIGUOUS[form]
    read = _read(tmp_path, "role", person)
    name = person.split(".")[-1]
    inner = f"SELECT 1 FROM {tables} WHERE {name}.valid_to IS NULL AND {name}.name = 'x'"
    found = _trace(inner, read)
    assert (found.fields, found.unresolved > 0, found.no_rule) == ((), True, ())
    query = f"SELECT COUNT(*) FROM {outer} WHERE {outer}.valid_to IS NULL AND EXISTS ({inner})"
    found = _trace(query, read)
    assert (found.fields, found.unresolved > 0, found.no_rule) == (("p.valid_to",), True, ())


NAMED_AS_ITS_TABLE = {
    "a column": "SELECT COUNT({0}) FROM {1}",
    "a condition": "SELECT 1 FROM {1} WHERE {0} = 1",
    "an output name": "SELECT 1 AS {0}, COUNT(*) FROM {1} GROUP BY {0} ORDER BY {0}",
    "a star": "SELECT {0}.* FROM {1}",
    "a record": "SELECT {0}.meta.since FROM {1}",
}


@pytest.mark.parametrize("form", NAMED_AS_ITS_TABLE)
def test_a_field_with_the_name_that_two_tables_share(tmp_path: Path, form: str) -> None:
    for mode in ("plain", "role", "picked"):
        read = _read(tmp_path / mode, mode, "dwh.clinic")
        found = _trace(NAMED_AS_ITS_TABLE[form].format("clinic", "dwh.clinic, raw.clinic"), read)
        assert found.entities == ("clinic", "p" if mode == "role" else "person")
        assert found.fields == () and bool(found.unresolved) == (form != "an output name")


def test_the_quotes_of_a_physical_name_are_no_part_of_it(tmp_path: Path) -> None:
    found = _trace(COUNT.format(t="dwh.people"), _read(tmp_path, "picked", '"dwh"."people"'))
    assert found.unpicked == (f"{AS_OF}: person is read, and visit is not",)


# a dot in quotes is part of a name in the model too: the physical name, and the same in a query
QUOTED = [
    ('"dwh.people"', '"dwh.people"', '"dwh.people"'),
    ('"db.dwh".people', '"db.dwh".people', "people"),
    ('"db.dwh".clinic', '"DB.dwh"."Clinic"', "clinic"),
    ('"p.d"."db.dwh"."x.people"', '"p.d"."db.dwh"."x.people"', '"x.people"'),
    ('"p.d"."db.dwh"."x.people"', '"x.people"', '"x.people"'),
    ('"a""b.c".people', '"a""b.c".people', "people"),
    ("`db.dwh`.`people`", '"db.dwh".people', "people"),
    ("[db.dwh].[people]", '"db.dwh".people', "people"),
    ("dwh.people [2024]", 'dwh."people [2024]"', '"people [2024]"'),
    ('dwh.peo"ple', 'dwh."peo""ple"', '"peo""ple"'),
]


@pytest.mark.parametrize("mode", ["role", "picked", "three roles"])
@pytest.mark.parametrize(("person", "name", "last"), QUOTED)
def test_a_physical_name_with_a_dot_in_quotes_reads_as_its_id(
    tmp_path: Path, mode: str, person: str, name: str, last: str
) -> None:
    read = _read(tmp_path, mode, person)
    for form, query in FORMS.items():
        by_id = _trace(query.format(t="person", c="person"), read)
        for field in (last, name):
            found = _trace(query.format(t=name, c=field), read)
            # the check of D-075 reads the names of the model as before
            found = replace(
                found,
                entity_no_rule=by_id.entity_no_rule,
                entity_rule_unverified=by_id.entity_rule_unverified,
            )
            assert found == by_id, (form, field)


@pytest.mark.parametrize(
    ("person", "name", "counted"),
    [
        ('"dwh.people"', "dwh.people", 0),
        ("`dwh.people`", "dwh.people", 0),
        ("dwh.people[old]", "dwh.peopleold", 0),
        ('dwh.peo"ple', "dwh.people", 0),
        ("dwh.person", "stage..person", 1),
        ('"dwh.people"', "people", 0),
        ("dwh.people", '"dwh.people"', 0),
        ('"db.dwh".people', "db.dwh.people", 1),
        ('"db.dwh".people', "dwh.people", 1),
        ("db.dwh.people", '"db.dwh".people', 1),
        ('db."dwh.people"', "db.dwh.people", 0),
        ('db."dwh.people"', 'x."dwh.people"', 1),
    ],
)
def test_a_dot_in_quotes_makes_another_table(
    tmp_path: Path, person: str, name: str, counted: int
) -> None:
    for mode in MODES:
        read = _read(tmp_path / mode, mode, person)
        for query in (COUNT, GROUP):
            found = _trace(query.format(t=name), read)
            assert (found.entities, found.fields, found.concepts) == ((), (), ())
            assert (found.unknown_tables, found.unattributed) == (1, counted)
            assert (found.no_rule, found.unpicked, found.no_role) == ((), (), ())
            assert any(NOT_KNOWN in line for line in found.rule_unverified) == (
                counted == 1 and "role" in mode
            )


@pytest.mark.parametrize(
    "name", ["db..people", "srv.db..people", "srv...people", 'db."".people', "a.b.c.d.people"]
)
def test_a_name_with_an_empty_part_or_of_many_parts(tmp_path: Path, name: str) -> None:
    for mode in MODES:
        read = _read(tmp_path / mode, mode, name.replace('""', ""))
        for query in (COUNT, GROUP):
            found = _trace(query.format(t=name), read)
            by_id = _trace(query.format(t="person"), read)
            assert found.entities == by_id.entities and found.concepts == by_id.concepts
            assert (found.no_rule, found.unpicked) == (by_id.no_rule, by_id.unpicked)
        assert _trace(COUNT.format(t="db.dbo.people"), read).entities == ()


def test_a_name_with_an_empty_part_that_two_entities_may_have(tmp_path: Path) -> None:
    found = _trace(COUNT.format(t="db..person"), _read(tmp_path, "picked", "db..person", "person"))
    assert found.unpicked == (f"{AS_OF}: person is read, and visit is not",)
    # and the check of D-075 takes it for the id, as before
    found = _trace(COUNT.format(t="db..clinic"), _read(tmp_path / "of", "role", "db..clinic"))
    assert [line.partition(":")[0] for line in found.entity_no_rule] == ["clinic"]


def test_a_table_with_a_dot_in_its_name_is_not_a_cte(tmp_path: Path) -> None:
    read = _read(tmp_path, "role", '"dwh.people"')
    cte = 'WITH "dwh.people" AS (SELECT day FROM visit) SELECT COUNT(*) FROM "dwh.people"'
    found = _trace(cte, read)
    assert (found.entities, found.unknown_tables, found.no_rule) == (("visit",), 0, ())
    cte = 'WITH person AS (SELECT day FROM visit) SELECT COUNT(*) FROM "dwh.people", person'
    assert _trace(cte, read).entities == ("p", "visit")


@pytest.mark.parametrize("name", ['"db.dwh".people', "a.b.person", 'a."b.c".people'])
def test_a_rule_and_a_field_name_the_table_in_full(tmp_path: Path, name: str) -> None:
    rule = f"{name}.valid_to IS NULL"
    root = _with_roles(tmp_path, NOW | {"role": "p", "current_row_rule": rule}, joins=[])
    _change(root, PERSON, lambda d: d.update(physical_name=name))
    model = load_model(root)
    read = (model.layers["visits"], model)
    assert [e.current_row_rule for e in read[0].entities if e.role] == [rule]
    last = name.rpartition(".")[2]
    for query in (
        f"SELECT COUNT(*) FROM {name} AS p WHERE p.valid_to IS NULL",
        f"SELECT COUNT(*) FROM {name} WHERE {rule}",
        f"SELECT COUNT(*) FROM {last} WHERE {rule}",
    ):
        found = _trace(query, read)
        assert (found.entities, found.no_rule, found.rule_unverified) == (("p",), (), ()), query


@pytest.mark.parametrize(
    ("clinic", "name"),
    [
        ('raw."people"', "people"),
        ('"people"', "dwh.people"),
        ('"dwh"."people"', "dwh.people"),
    ],
)
def test_a_name_of_two_entities_reads_as_before_with_quotes(
    tmp_path: Path, clinic: str, name: str
) -> None:
    found = _trace(COUNT.format(t=name), _read(tmp_path / "role", "role", "dwh.people", clinic))
    assert (found.entities, found.no_rule) == (("p",), (WITHOUT,))
    found = _trace(COUNT.format(t=name), _read(tmp_path / "two", "picked", "dwh.people", clinic))
    assert found.unpicked == (f"{AS_OF}: person is read, and visit is not",)


def test_such_a_name_is_compared_with_the_text_the_model_holds(tmp_path: Path) -> None:
    root = _model(tmp_path / "held", PICKED)
    names = {PERSON: '"m.n".people', CLINICS: '"people"'}
    for path, name in names.items():
        _change(root, path, lambda d, name=name: d.update(physical_name=name))
    model = load_model(root)
    found = _trace(COUNT.format(t='"m.n".people'), (model.layers["visits"], model))
    assert (found.unpicked, len(found.unverified)) == ((), 1)
    names = {PERSON: '"raw".v', CLINICS: "raw.w", "physical/entities/visit.yaml": "raw.v"}
    for path, name in names.items():
        _change(root, path, lambda d, name=name: d.update(physical_name=name))
    model = load_model(root)
    found = _trace(COUNT.format(t="raw.v"), (model.layers["visits"], model))
    assert (found.entities, found.unpicked, found.unverified) == ((), (), ())


def test_the_words_about_the_other_end_follow_that_text(tmp_path: Path) -> None:
    root = _model(tmp_path, PICKED)
    names = {PERSON: "dwh.person", CLINICS: "raw.v", "physical/entities/visit.yaml": '"raw".v'}
    for path, name in names.items():
        _change(root, path, lambda d, name=name: d.update(physical_name=name))
    model = load_model(root)
    query = "SELECT COUNT(*) FROM person AS p JOIN raw.v AS v ON p.sk = v.sk"
    found = _trace(query, (model.layers["visits"], model))
    assert any("also names a table the trace cannot attribute" in x for x in found.unverified)


def test_a_field_in_full_of_a_bare_name_of_two_entities_reads_as_before(tmp_path: Path) -> None:
    read = _read(tmp_path, "role", "dwh.people", 'raw."people"')
    found = _trace("SELECT COUNT(*) FROM people WHERE dwh.people.valid_to IS NULL", read)
    assert (found.entities, found.no_rule, len(found.rule_unverified)) == (("p",), (), 1)


def test_a_quoted_last_part_does_not_hide_the_fields_of_an_entity(tmp_path: Path) -> None:
    read = _read(tmp_path, "plain", '"dwh"."clinic"', "raw.hospital")
    for clinic in ("clinic", "raw.hospital"):
        query = f"SELECT state FROM person JOIN {clinic} AS c ON person.sk = c.clinic_id"
        found = _trace(query, read)
        assert ("person.state" in found.fields, found.unresolved) == (True, 0)
    assert _trace("SELECT * FROM clinic", read).unresolved == 0


def test_a_last_part_that_was_read_as_an_entity_is_named(tmp_path: Path) -> None:
    for mode in ("role", "picked"):
        read = _read(tmp_path / mode, mode, "dwh.people", 'raw."people"')
        found = _trace(COUNT.format(t="stage.people"), read)
        assert (found.entities, found.unattributed) == ((), 1)
        lines = found.rule_unverified if mode == "role" else found.unverified
        assert any(NOT_KNOWN in line for line in lines)


def test_a_name_of_four_parts(tmp_path: Path) -> None:
    read = _read(tmp_path, "role", "dwh.clinic")
    found = _trace(COUNT.format(t="srv.db.dwh.clinic"), read)
    assert (found.entities, found.no_rule) == (("p",), (WITHOUT,))


def test_the_rows_of_the_join_in_such_a_subquery_are_not_known(tmp_path: Path) -> None:
    held = RANGE.replace("visit.", "v.")
    query = f"SELECT COUNT(*) FROM visit JOIN person ON {RANGE} WHERE EXISTS "
    query += f"(SELECT 1 FROM visit AS v, person, stage.person WHERE {held})"
    found = _trace(query, _read(tmp_path, "picked", "dwh.person"))
    assert found.unpicked == () and OF_NONE in found.unverified


def test_a_name_given_to_a_table_is_new_in_the_query_and_the_layer(tmp_path: Path) -> None:
    query = "SELECT COUNT(*) FROM stage.person, person_1, person AS person_2"
    found = _trace(query, _read(tmp_path / "one", "plain", "dwh.person"))
    assert (found.entities, found.unknown_tables) == (("person",), 2)
    read = _read(tmp_path / "id", "plain", "dwh.person", "raw.person_1")
    found = _trace("SELECT COUNT(person.name) FROM stage.person", read)
    assert (found.entities, found.fields, found.unknown_tables) == ((), (), 1)
    root = _with_roles(tmp_path / "two", NOW | {"role": "person_1"}, joins=[])
    _change(root, PERSON, lambda d: d.update(physical_name="dwh.person"))
    model = load_model(root)
    found = _trace("SELECT COUNT(*) FROM stage.person", (model.layers["visits"], model))
    assert (found.entities, found.unknown_tables, found.no_rule) == ((), 1, ())


def test_a_cte_with_the_id_of_the_entity_is_not_its_table(tmp_path: Path) -> None:
    query = "WITH person AS (SELECT 1 AS k) SELECT clinic.state FROM dwh.clinic, person"
    found = _trace(query, _read(tmp_path, "plain", "dwh.clinic"))
    assert found.fields == ("person.state",)


def test_the_name_of_a_table_that_is_a_role_names_it(tmp_path: Path) -> None:
    """The alias of a table says its role, and is the last part of its name where it has none."""
    read = _read(tmp_path, "three roles", "dwh.current_person")
    query = "SELECT COUNT(*) FROM dwh.current_person WHERE {}.valid_to IS NULL AND EXISTS "
    query += "(SELECT 1 FROM visit AS current_person WHERE {}.sk = current_person.person_sk)"
    named = "dwh.current_person"
    found = _trace(query.format(named, named), read)
    assert (found.no_role, found.no_rule, found.rule_unverified) == ((), (), ())
    assert found.entities == ("current_person", "visit")


# --- what stays --------------------------------------------------------------------------------


def test_a_name_that_may_be_that_of_two_entities_reads_as_before(tmp_path: Path) -> None:
    read = _read(tmp_path / "one", "plain", "main.person", "db.main.person")
    for name in ("main.person", "db.main.person"):
        assert _trace(COUNT.format(t=name), read).entities == ("person",)
    read = _read(tmp_path / "two", "plain", "dwh.shared", "dwh.shared")
    for name in ("dwh.shared", "shared"):
        found = _trace(COUNT.format(t=name), read)
        assert (found.entities, found.unknown_tables, found.unattributed) == ((), 1, 0)


@pytest.mark.parametrize(
    ("person", "name"),
    [
        ("person", "raw.person"),
        ("db.main.person", "main.person"),
        ("db.main.person", "x.db.main.person"),
        ("dwh.person", "dwh.person"),
        ("dwh.dim_person", "dim_person"),
    ],
)
def test_a_name_that_may_be_the_table_of_the_entity_reads_as_before(
    tmp_path: Path, person: str, name: str
) -> None:
    found = _trace(COUNT.format(t=name), _read(tmp_path, "role", person))
    assert (found.entities, found.no_rule, found.rule_unverified) == (("p",), (WITHOUT,), ())


def test_a_dot_in_quotes_separates_nothing(tmp_path: Path) -> None:
    found = _trace(COUNT.format(t='"dwh.clinic"'), _read(tmp_path, "plain", "dwh.clinic"))
    assert (found.entities, found.unknown_tables, found.unattributed) == ((), 1, 0)


@pytest.mark.parametrize(
    ("person", "name"),
    [
        ("dwh.person", 'main."dwh.person"'),
        ("dwh.clinic", 'x."dwh.clinic"'),
        ("db.dwh.person", 'db."dwh.person"'),
        ("db.dwh.person", '"db.dwh".person'),
    ],
)
def test_a_dot_in_quotes_separates_nothing_beside_a_schema(
    tmp_path: Path, person: str, name: str
) -> None:
    for mode in ("role", "picked"):
        found = _trace(COUNT.format(t=name), _read(tmp_path / mode, mode, person))
        assert (found.entities, found.unknown_tables) == ((), 1)
        assert (found.no_rule, found.unpicked) == ((), ())


def test_a_table_function_is_no_table_of_an_entity(tmp_path: Path) -> None:
    found = _trace("SELECT COUNT(*) FROM dwh.person(1)", _read(tmp_path, "role", "dwh.person"))
    assert (found.entities, found.no_rule, found.unknown_tables) == ((), (), 1)


def test_a_field_of_a_table_that_may_be_of_two_entities_reads_as_before(tmp_path: Path) -> None:
    said = (
        "p: it is read, and its current-row rule is not applied to the table as the model has it",
    )
    read = _read(tmp_path, "role", "person", "raw.person")
    for name in ("raw.person", "RAW.person"):
        found = _trace(f"SELECT COUNT(*) FROM {name} WHERE {name}.valid_to IS NULL", read)
        assert (found.entities, found.no_rule, found.rule_unverified) == (("p",), (), said)
    # the name leads to the nearer table, as before
    inner = "SELECT 1 FROM visit AS person WHERE raw.person.valid_to IS NULL"
    found = _trace(f"SELECT COUNT(*) FROM raw.person WHERE EXISTS ({inner})", read)
    assert "p.valid_to" not in found.fields
    # no table is read otherwise than by its last part, so nothing is told apart
    both = "SELECT COUNT(*) FROM raw.person JOIN main.person ON raw.person.sk = main.person.sk"
    assert not _trace(both, read).parsed


# --- a run accepted before ----------------------------------------------------------------------


def test_a_coverage_made_from_the_last_part_is_refused(tmp_path: Path) -> None:
    read = _read(tmp_path, "plain", "dwh.person")

    def disagreements(name: str, coverage: tracing.Coverage) -> list[str]:
        items = {"one": {"outcome": "pass", "reference_read": True}}
        run = {"items": items, "coverage": coverage.summary()}
        item = CorpusItem(id="one", reference=COUNT.format(t=name), request={}, mode="same_rows")
        return harness.coverage_disagreements(run, *read, [item])

    def made(name: str) -> tracing.Coverage:
        return tracing.coverage(*read, [("pass", _trace(COUNT.format(t=name), read))])

    # what an older version wrote for ``stage.person`` is what the entity id gives
    older = made("person")
    assert "entity person" in older.summary()["tested"]
    assert any("tested" in line for line in disagreements("stage.person", older))
    assert disagreements("stage.person", made("stage.person")) == []
    assert disagreements("person", older) == []


def test_a_coverage_with_the_same_elements_and_another_count_is_refused(tmp_path: Path) -> None:
    """Another item uses the same elements, and the count of the items is compared too."""
    read = _read(tmp_path, "plain", "dwh.person")
    right = "SELECT COUNT(*) FROM person WHERE valid_to IS NULL"

    def summary(*queries: str) -> dict[str, object]:
        return tracing.coverage(*read, [("pass", _trace(q, read)) for q in queries]).summary()

    older = summary(right, COUNT.format(t="person"))
    newer = summary(right, COUNT.format(t="stage.person"))
    assert {k for k in newer if newer[k] != older[k]} == {"unresolved_items"}
    corpus = [
        CorpusItem(id=name, reference=query, request={}, mode="same_rows")
        for name, query in (("right", right), ("other", COUNT.format(t="stage.person")))
    ]
    items = {item.id: {"outcome": "pass", "reference_read": True} for item in corpus}
    found = harness.coverage_disagreements({"items": items, "coverage": older}, *read, corpus)
    assert found == ["coverage.unresolved_items is 0, and its items give 1"]
    assert harness.coverage_disagreements({"items": items, "coverage": newer}, *read, corpus) == []


def test_the_gate_asks_for_the_run_again(tmp_path: Path, url: str) -> None:
    """The run and the report count the item, and an accepted run that does not is refused."""
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        conn.execute("CREATE TABLE people AS SELECT * FROM person")
    root = _model(tmp_path)
    _change(root, PERSON, lambda d: d.update(physical_name="main.people"))
    _asks(root, "other-table", "SELECT COUNT(*) FROM main.person AS p")
    _cli("equivalence", "run", "--root", str(root), "--layer", "visits")
    _reviewed(root)
    line = "items whose reference the trace cannot fully attribute: 1."
    assert line in (root / "generated" / "equivalence-visits.md").read_text(encoding="utf-8")
    assert _issues(root) == []
    path = next(root.rglob("accepted.json"))
    accepted = path.read_text(encoding="utf-8")
    older = json.loads(accepted)
    older["layers"]["visits"]["coverage"]["unresolved_items"] = 0
    path.write_text(json.dumps(older), encoding="utf-8")
    assert [code for code, _ in _issues(root)] == ["inconsistent_accepted"]
    path.write_text(accepted, encoding="utf-8")
    assert _issues(root) == []
