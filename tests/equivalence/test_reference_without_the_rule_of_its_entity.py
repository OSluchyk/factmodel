"""How a reference reads an entity that its layer lists once, with no role, by its current-row rule
(D-075).

Such an entity is asked what a role is asked (D-063, item 10). The forms of a query are those of
``test_reference_that_reads_a_role``, with the entity in place of the role: under the alias they
have, with no alias, and by the physical name of the table.
"""

import re
from pathlib import Path
from typing import Any

import pytest
import sqlglot

from factmodel.equivalence import four_parts, harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import CorpusItem
from factmodel.model.loader import Model, load_model
from factmodel.model.types import Layer
from tests.equivalence.test_reference_that_reads_a_role import (
    APPLIED,
    KEEPS,
    KEPT,
    LEFT_TO_IT,
    MISSING,
    NESTED_BESIDE,
    OTHER,
    OTHERWISE,
    OVER_A_CTE,
    OVER_THE_TABLE,
    RULES,
    WITHOUT,
)
from tests.gate.test_roles_of_an_entity import AT, EVERY, NOW, TO_AT, _with_roles
from tests.gate.test_rows_picked_by_a_join import LAYER, PERSON, RULE, _change

BY_RULE = {"entity": "person", "current_row_rule": RULE}
# these also read ``person AS person_version``: here a second read of the entity, with no rule
TWO_READS = (
    "in WHERE after the LEFT JOIN to it, in brackets beside another",
    "in a subquery of the WHERE after the LEFT JOIN to it",
)
SAID = {
    **{("applied", name): ((), ()) for name in APPLIED},
    **{("missing", name): ((WITHOUT,), ()) for name in MISSING},
    **{("other", name): ((), (OTHERWISE,)) for name in OTHER},
    **{("keeps", name): ((), (KEPT,)) for name in KEEPS},
    **{("keeps", name): ((WITHOUT,), ()) for name in TWO_READS},
}
FORMS = {"applied": APPLIED, "missing": MISSING, "other": OTHER, "keeps": KEEPS}


def _of(name: str) -> str:
    return name.replace("current_person", "person")


def _asked(query: str, layer: Layer, model: Model) -> tuple[tuple[str, ...], tuple[str, ...]]:
    found = tracing.trace(query, layer, model)
    assert (found.no_role, found.no_rule, found.rule_unverified) == ((), (), ())
    return found.entity_no_rule, found.entity_rule_unverified


def _load(root: Path) -> tuple[Layer, Model]:
    model = load_model(root)
    return model.layers["visits"], model


@pytest.fixture(scope="module")
def read(tmp_path_factory: pytest.TempPathFactory) -> tuple[Layer, Model]:
    return _load(_with_roles(tmp_path_factory.mktemp("by-rule"), BY_RULE, joins=[]))


@pytest.fixture(scope="module")
def by_physical_name(tmp_path_factory: pytest.TempPathFactory) -> tuple[Layer, Model]:
    root = _with_roles(tmp_path_factory.mktemp("physical"), BY_RULE, joins=[])
    _change(root, PERSON, lambda d: d.update(physical_name="dwh.dim_person"))
    return _load(root)


@pytest.mark.parametrize(("table", "name"), SAID)
def test_each_form_is_classed_as_for_a_role(
    read: tuple[Layer, Model], by_physical_name: tuple[Layer, Model], table: str, name: str
) -> None:
    query = FORMS[table][name]
    missing, unverified = SAID[table, name]
    expected = (tuple(map(_of, missing)), tuple(map(_of, unverified)))
    assert _asked(query, *read) == expected
    assert _asked(query.replace("current_person", "p"), *read) == expected
    for written in ("dwh.dim_person AS", "dim_person AS"):
        assert _asked(query.replace("person AS", written), *by_physical_name) == expected
    if "current_person(" not in query:  # it names the columns by its alias
        no_alias = query.replace("person AS current_person", "person")
        assert _asked(_of(no_alias), *read) == expected


@pytest.mark.parametrize(
    "query",
    [
        f"SELECT COUNT(*) FROM person WHERE {RULE} UNION ALL SELECT COUNT(*) FROM person",
        "SELECT COUNT(*) FROM person a CROSS JOIN person b WHERE a.valid_to IS NULL",
        f"SELECT COUNT(*), (SELECT COUNT(*) FROM person) FROM person WHERE {RULE}",
    ],
)
def test_a_read_with_the_rule_vouches_for_no_other(read: tuple[Layer, Model], query: str) -> None:
    assert _asked(query, *read) == ((_of(WITHOUT),), ())


def test_a_cte_with_the_name_of_the_entity_is_not_its_table(read: tuple[Layer, Model]) -> None:
    query = "WITH person AS (SELECT * FROM person{}) SELECT COUNT(person.sk) FROM person"
    assert _asked(query.format(f" WHERE {RULE}"), *read) == ((), ())
    assert _asked(query.format(""), *read) == ((_of(WITHOUT),), ())


@pytest.mark.parametrize("name", RULES)
def test_a_subquery_of_the_rule_is_part_of_it(tmp_path: Path, name: str) -> None:
    """``valid_from = (SELECT MAX(valid_from) FROM person)`` reads the entity whole, and the use of
    the layer that the trace gives does not change by it."""
    rule, written, other = RULES[name]
    root = _with_roles(tmp_path, BY_RULE | {"current_row_rule": rule}, joins=[])
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    layer, model = _load(root)
    query = "SELECT COUNT(person.sk) FROM person"
    assert _asked(f"{query} WHERE {_of(written)}", layer, model) == ((), ())
    assert _asked(f"{query} WHERE {_of(other)}", layer, model) == ((), (_of(OTHERWISE),))
    assert _asked(query, layer, model) == ((_of(WITHOUT),), ())


@pytest.mark.parametrize("name", NESTED_BESIDE)
def test_a_nested_subquery_beside_the_rule_hides_no_row_it_keeps(
    read: tuple[Layer, Model], name: str
) -> None:
    query = _of(f"{LEFT_TO_IT} AND {NESTED_BESIDE[name]}".replace("person AS ", ""))
    assert _asked(query, *read) == ((), (_of(KEPT),))


OVER: dict[str, tuple[str, str, tuple[str, ...]]] = {
    **{name: (*case, (_of(OTHERWISE),)) for name, case in OVER_A_CTE.items()},
    **{f"right, {name}": (*case, ()) for name, case in OVER_THE_TABLE.items()},
}
# another question: the CTE has the name the entity is read by, or a schema the rule does not name
OVER = {n: case for n, case in OVER.items() if not re.search("WITH person|raw[.]", case[1])}


@pytest.mark.parametrize("name", OVER)
def test_a_rule_over_a_cte_named_as_its_table_is_not_the_rule(tmp_path: Path, name: str) -> None:
    rule, query, expected = OVER[name]
    root = _with_roles(tmp_path, BY_RULE | {"current_row_rule": rule}, joins=[])
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    assert _asked(_of(query.replace("person AS ", "")), *_load(root)) == ((), expected)


def test_a_table_that_may_be_another_one_is_not_known_to_miss_the_rule(
    by_physical_name: tuple[Layer, Model],
) -> None:
    ((said,), wrong) = reversed(_asked("SELECT COUNT(*) FROM raw.person", *by_physical_name))
    assert wrong == () and said.startswith("person: a table that may be another one is read")
    ruled = f"SELECT COUNT(*) FROM raw.person WHERE {RULE}"
    assert _asked(ruled, *by_physical_name) == ((), ())


def test_a_table_two_entities_describe_is_unverified(tmp_path: Path) -> None:
    root = _with_roles(tmp_path, BY_RULE, {"entity": "clinic", "current_row_rule": None}, joins=[])
    for path in (PERSON, "physical/entities/clinic.yaml"):
        _change(root, path, lambda d: d.update(physical_name="dwh.shared"))
    layer, model = _load(root)
    why = "person: the reference names a table that it and another entity describe"
    assert _asked("SELECT COUNT(*) FROM dwh.shared", layer, model) == ((), (why,))
    # the id of a listed entity says which of the two is read
    assert _asked("SELECT COUNT(*) FROM clinic", layer, model) == ((), ())


def _tables(root: Path, person: str, clinic: str) -> tuple[Layer, Model]:
    _change(root, PERSON, lambda d: d.update(physical_name=person))
    _change(root, "physical/entities/clinic.yaml", lambda d: d.update(physical_name=clinic))
    return _load(root)


CLINICS: dict[str, list[dict[str, object]]] = {
    "not listed": [],
    "listed": [{"entity": "clinic", "current_row_rule": None}],
    "by its own rule": [{"entity": "clinic", "current_row_rule": RULE}],
    "in a role": [{"entity": "clinic", "role": "other", "current_row_rule": None}],
}


@pytest.mark.parametrize("clinic", CLINICS)
@pytest.mark.parametrize(
    ("person", "other"),
    [
        ("dwh.dim_person", "raw.dim_person"),  # the last part is that of both physical names
        ("dwh.clinic", "raw.clinic"),  # and here the id of the other entity
        ("dwh.person", "raw.person"),
        ("lake.dwh.clinic", "lake.raw.clinic"),
    ],
)
def test_a_table_is_told_from_another_by_its_whole_name(
    tmp_path: Path, person: str, other: str, clinic: str
) -> None:
    """Two tables that share the last part of their names are two tables."""
    root = _with_roles(tmp_path, BY_RULE, *CLINICS[clinic], joins=[])
    layer, model = _tables(root, person, other)
    for written in (person, person.upper(), f"{person} AS other", f"{person} AS clinic"):
        query = f"SELECT COUNT(*) FROM {written}"
        assert _asked(query, layer, model) == ((_of(WITHOUT),), ())
        assert _asked(f"{query} WHERE {RULE}", layer, model) == ((), ())
    # the table of the other entity is not that of the person
    missing = (WITHOUT.replace("current_person", "clinic"),) if "own" in clinic else ()
    assert _asked(f"SELECT COUNT(*) FROM {other}", layer, model) == (missing, ())


QUALIFIED = {
    "in WHERE": "SELECT COUNT(*) FROM {t} WHERE {t}.valid_to IS NULL",
    "beside another field": "SELECT COUNT(*) FROM {t} WHERE {t}.valid_to IS NULL AND {t}.sk > 1",
    "in ON": "SELECT COUNT(*) FROM visit JOIN {t} ON {t}.person_id = visit.person_id "
    "AND {t}.valid_to IS NULL",
    "in a derived table": "SELECT COUNT(*) FROM (SELECT {t}.sk FROM {t} "
    "WHERE {t}.valid_to IS NULL) d",
    "in a CTE": "WITH now AS (SELECT {t}.* FROM {t} WHERE {t}.valid_to IS NULL) "
    "SELECT COUNT(*) FROM now",
    "in a join in brackets": "SELECT COUNT(*) FROM (visit JOIN {t} ON {t}.person_id = "
    "visit.person_id) WHERE {t}.valid_to IS NULL",
    "in ON in brackets": "SELECT COUNT(*) FROM visit JOIN (clinic JOIN {t} "
    "ON {t}.valid_to IS NULL) ON {t}.person_id = visit.person_id",
    "a table in brackets": "SELECT COUNT(*) FROM ({t}) WHERE {t}.valid_to IS NULL",
    "in EXISTS": "SELECT COUNT(*) FROM visit WHERE EXISTS (SELECT 1 FROM {t} "
    "WHERE {t}.valid_to IS NULL AND {t}.person_id = visit.person_id)",
    "in capitals, quoted": 'SELECT COUNT(*) FROM {t} WHERE {T}."VALID_TO" IS NULL',
}


@pytest.mark.parametrize(
    "name", ["main.person", "dwh.dim_person", "lake.dwh.dim_person", "srv.lake.dwh.dim_person"]
)
@pytest.mark.parametrize("prefix", ["", "person.", "{t}."])
def test_a_field_with_the_schema_of_its_table_is_a_field_of_it(
    tmp_path: Path, name: str, prefix: str
) -> None:
    """The rule and the reference may each name the table in full."""
    rule = prefix.format(t=name) + RULE
    root = _with_roles(tmp_path, BY_RULE | {"current_row_rule": rule}, joins=[])
    _change(
        root,
        PERSON,
        lambda d: (d.update(physical_name=name), d["keys"].update(current_row_rule=rule)),
    )
    layer, model = _load(root)
    for form in QUALIFIED.values():
        query = form.format(t=name, T=name.upper())
        assert _asked(query, layer, model) == ((), ()), query
    unruled = f"SELECT COUNT({name}.sk) FROM {name}"
    assert _asked(unruled, layer, model) == ((_of(WITHOUT),), ())
    other = f"{unruled} WHERE {name}.valid_to IS NOT NULL"
    assert _asked(other, layer, model) == ((), (_of(OTHERWISE),))


FOUR = "srv.lake.dwh.dim_person"
THREE = "lake.dwh.dim_person"
IN_FOUR_PARTS = {
    **QUALIFIED,
    "no rule": "SELECT COUNT({t}.sk) FROM {t}",
    "another condition": "SELECT COUNT({t}.sk) FROM {t} WHERE {t}.valid_to IS NOT NULL",
    "every field": "SELECT {t}.* FROM {t} WHERE {t}.valid_to IS NULL",
    "in a subquery": "SELECT COUNT(*) FROM {t} WHERE {t}.valid_to IS NULL AND {t}.sk IN "
    "(SELECT visit.person_id FROM visit WHERE visit.person_id = {t}.person_id)",
    "beside a path of six parts": "SELECT COUNT(*) FROM {t} WHERE {t}.valid_to IS NULL "
    "AND srv.lake.dwh.dim_person.sk.x > 1",
    "beside another table of four parts": "SELECT COUNT(*) FROM {t} JOIN s.l.d.other "
    "ON {t}.sk = s.l.d.other.sk WHERE {t}.valid_to IS NULL",
    "beside a CTE that nothing reads": "WITH srv AS (SELECT 1 AS k) SELECT COUNT(*) FROM {t} "
    "WHERE {t}.valid_to IS NULL",
    "beside a CTE under another name": "WITH srv AS (SELECT 1 AS k) SELECT COUNT(*) FROM {t}, "
    "srv AS q WHERE {t}.valid_to IS NULL",
    "beside a literal": "WITH c AS (SELECT 'srv') SELECT COUNT(*) FROM {t}, c "
    "WHERE {t}.valid_to IS NULL",
    "beside a literal in a cast": "WITH c AS (SELECT CAST('srv' AS VARCHAR), ('srv')) "
    "SELECT COUNT(*) FROM {t}, c WHERE {t}.valid_to IS NULL",
    "beside a CTE that deletes": "WITH c AS (DELETE FROM x RETURNING y) SELECT COUNT(*) "
    "FROM {t}, c WHERE {t}.valid_to IS NULL",
    "beside a function in a CTE": "WITH c AS (SELECT dbo.srv(1)) SELECT COUNT(*) FROM {t}, c "
    "WHERE {t}.valid_to IS NULL",
    "beside a CTE that names its columns": "WITH c(k) AS (SELECT visit.lake FROM visit) "
    "SELECT COUNT(*) FROM {t}, c WHERE {t}.valid_to IS NULL",
    "beside a function after APPLY": "SELECT COUNT(*) FROM {t} CROSS APPLY dwh(1) "
    "WHERE {t}.valid_to IS NULL",
    "beside a table after APPLY": "SELECT COUNT(*) FROM {t} CROSS APPLY dwh AS a "
    "WHERE {t}.valid_to IS NULL",
    "into a table": "INSERT INTO srv SELECT {t}.sk FROM {t} WHERE {t}.valid_to IS NULL",
    "beside a UNION of VALUES": "WITH e AS ((VALUES (1)) UNION SELECT 1) SELECT COUNT(*) "
    "FROM {t}, e WHERE {t}.valid_to IS NULL",
}
ROLE_P = NOW | {"role": "p"}


def _four_parts(
    folder: Path,
    item: dict[str, object],
    rule: str = RULE,
    name: str = FOUR,
    other: tuple[str, str] = ("clinic", "clinic"),
) -> tuple[Layer, Model]:
    """The layer with the item, and ``person`` with a table of four parts and the rule."""
    folder.mkdir()
    root = _with_roles(folder, item | {"current_row_rule": rule}, joins=[])

    def change(d: dict[str, Any]) -> None:
        d.update(physical_name=name)
        d["keys"].update(current_row_rule=rule)

    _change(root, PERSON, change)
    entity, table = other
    _change(root, PERSON.replace("person", entity), lambda d: d.update(physical_name=table))
    return _load(root)


def _fields_as(query: str, prefix: str) -> str:
    """``query`` with each field of the table under another name of it, the table as it is."""
    fields = re.compile(rf'{re.escape(FOUR)}\.(?=\w+(?!\.)\b|\*|")', re.IGNORECASE)
    return fields.sub(f"{prefix}.", query)


@pytest.mark.parametrize("item", [BY_RULE, ROLE_P], ids=["no role", "role"])
def test_a_field_with_all_four_parts_of_its_table_is_read_as_with_three(
    tmp_path: Path, item: dict[str, object]
) -> None:
    layer, model = _four_parts(tmp_path / "m", item)
    for label, form in IN_FOUR_PARTS.items():
        query = form.format(t=FOUR, T=FOUR.upper())
        three = _fields_as(query, THREE)
        assert three != query
        assert tracing.trace(query, layer, model) == tracing.trace(three, layer, model), label
        quoted = query.replace(FOUR, '"SRV"."lake"."Dwh"."dim_person"')
        assert tracing.trace(quoted, layer, model) == tracing.trace(three, layer, model), label


def test_the_rule_on_a_field_with_four_parts_is_applied(tmp_path: Path) -> None:
    layer, model = _four_parts(tmp_path / "m", BY_RULE)
    for form in QUALIFIED.values():
        assert _asked(form.format(t=FOUR, T=FOUR.upper()), layer, model) == ((), ())
    unruled = f"SELECT COUNT({FOUR}.sk) FROM {FOUR}"
    assert _asked(unruled, layer, model) == ((_of(WITHOUT),), ())
    found = tracing.trace(f"{unruled} WHERE {FOUR}.valid_to IS NULL", layer, model)
    assert (found.fields, found.unresolved) == (("person.sk", "person.valid_to"), 0)


def test_a_role_keeps_its_line_for_a_field_with_four_parts(tmp_path: Path) -> None:
    query = f"SELECT COUNT(*) FROM {FOUR} WHERE {FOUR}.valid_to IS NULL"
    found = tracing.trace(query, *_four_parts(tmp_path / "m", ROLE_P))
    assert (found.fields, found.unresolved) == (("p.valid_to",), 0)
    assert found.rule_unverified == (OTHERWISE.replace("current_person", "p"),)


MAY_BE_ANOTHER = {
    "an alias": "{t} AS x WHERE {t}.valid_to IS NULL",
    "an alias that is its last part": "{t} AS dim_person WHERE {t}.valid_to IS NULL",
    "named twice": "{t} WHERE {t}.valid_to IS NULL AND {t}.sk IN (SELECT {t}.sk FROM {t})",
    "the table by the id": "person WHERE {t}.valid_to IS NULL",
    "another first part": "{t} WHERE oth.lake.dwh.dim_person.valid_to IS NULL",
    "six parts": "{t} WHERE {t}.valid_to.sub IS NULL",
    "a table under a part of the name": "{t} JOIN visit AS dwh ON dwh.person_id = {t}.person_id "
    "WHERE {t}.valid_to IS NULL",
    "a table with a part as its name": "{t} JOIN dwh ON dwh.k = {t}.sk WHERE {t}.valid_to IS NULL",
    "a table after APPLY": "{t} CROSS APPLY dwh WHERE {t}.valid_to IS NULL",
    "a table in brackets after APPLY": "{t} CROSS APPLY (dwh) WHERE {t}.valid_to IS NULL",
    "a table after APPLY with a part as its name": "{t} CROSS APPLY x.dwh "
    "WHERE {t}.valid_to IS NULL",
    "a table after APPLY with the same last part": "{t} CROSS APPLY x.dim_person AS a "
    "WHERE {t}.valid_to IS NULL",
    "a column under a part of the name": "{t} JOIN (SELECT visit.person_id AS srv FROM visit) v "
    "ON v.srv = {t}.person_id WHERE {t}.valid_to IS NULL",
    "a table with the same last part": "{t} JOIN oth.lake.dwh.dim_person AS o "
    "ON o.person_id = {t}.person_id WHERE {t}.valid_to IS NULL",
}
UNREAD = ((), (_of(OTHERWISE),))
# of the forms above that do not give (no field, UNREAD, 1): the fields, the lines and the number
# of the columns that are not resolved
GIVEN = {
    "named twice": ((), UNREAD, 4),
    "a table with a part as its name": ((), ((_of(WITHOUT),), ()), 3),
    "a table under a part of the name": (("visit.person_id",), ((_of(WITHOUT),), ()), 2),
    "a column under a part of the name": (("visit.person_id",), ((_of(WITHOUT),), ()), 0),
    "a table with the same last part": (("person.person_id",), UNREAD, 2),
}


def test_a_table_that_a_query_only_writes_into_owns_no_field(tmp_path: Path) -> None:
    layer, model = _four_parts(tmp_path / "m", BY_RULE)
    query = f"INSERT INTO {FOUR} SELECT person.sk FROM person WHERE {FOUR}.valid_to IS NULL"
    found = tracing.trace(query, layer, model)
    assert (found.fields, found.unresolved) == (("person.sk",), 1)
    assert _of(OTHERWISE) in found.entity_rule_unverified


@pytest.mark.parametrize("label", MAY_BE_ANOTHER)
def test_a_field_with_four_parts_that_may_be_another_stays_unread(
    tmp_path: Path, label: str
) -> None:
    layer, model = _four_parts(tmp_path / "m", BY_RULE)
    query = f"SELECT COUNT(*) FROM {MAY_BE_ANOTHER[label].format(t=FOUR)}"
    fields, said, unresolved = GIVEN.get(label, ((), UNREAD, 1))
    found = tracing.trace(query, layer, model)
    assert (found.fields, found.unresolved) == (fields, unresolved)
    assert _asked(query, layer, model) == said


def test_a_cte_with_a_column_named_like_a_part_leaves_the_field_unread(tmp_path: Path) -> None:
    layer, model = _four_parts(tmp_path / "m", BY_RULE)
    rest = f"SELECT COUNT(*) FROM {FOUR} CROSS JOIN c WHERE {FOUR}.valid_to IS NULL"
    assert _asked(f"WITH c(k) AS (SELECT 1) {rest}", layer, model) == ((), ())
    selected = ("visit.lake", "(visit.lake)", "visit.a.b.c.lake")
    named = [f"c AS (SELECT {field} FROM visit)" for field in selected]
    for cte in ("c(lake) AS (SELECT 1)", *named):
        assert "person.valid_to" not in tracing.trace(f"WITH {cte} {rest}", layer, model).fields


def test_a_model_that_gives_a_part_another_meaning_leaves_the_field_unread(tmp_path: Path) -> None:
    query = "SELECT COUNT(*) FROM {t} WHERE {t}.valid_to IS NULL"
    # ``state`` is a field of person, and the text may be a path in it
    name = "state.lake.dwh.dim_person"
    layer, model = _four_parts(tmp_path / "field", BY_RULE, name=name)
    assert tracing.trace(query.format(t=name), layer, model).fields == ("person.state",)
    layer, model = _four_parts(tmp_path / "rule", BY_RULE, f"{name}.{RULE}", name)
    assert _asked("SELECT COUNT(*) FROM person WHERE valid_to IS NULL", layer, model) == UNREAD
    # another entity has a table with the last part, or the only table with it is another one
    for entity in ("clinic", "visit"):
        two = (entity, "raw.dim_person")
        layer, model = _four_parts(tmp_path / entity, BY_RULE, other=two)
        assert _asked(query.format(t=FOUR), layer, model)[1]
        assert tracing.trace(query.format(t=FOUR), layer, model).unresolved == 1
    layer, model = _four_parts(tmp_path / "raw", BY_RULE, name="raw.dim_person")
    assert _asked(query.format(t=FOUR), layer, model) == ((), (_of(OTHERWISE),))


@pytest.mark.parametrize(
    "rule",
    [
        RULE,
        f"{RULE} AND valid_from IS NOT NULL",
        f"({RULE} OR {{t}}.valid_to > CURRENT_DATE)",
        "{t}.valid_to",
    ],
)
def test_a_rule_may_name_its_table_by_all_four_parts(tmp_path: Path, rule: str) -> None:
    bare = rule.replace("{t}.", "")
    expected = _four_parts(tmp_path / "bare", BY_RULE, bare)
    first = re.compile(r"(?<![.\w])valid_to")
    upper = '"SRV"."LAKE"."DWH"."DIM_PERSON"."VALID_TO"'
    for i, field in enumerate([f"{FOUR}.valid_to", upper]):
        full = _four_parts(tmp_path / str(i), BY_RULE, first.sub(field, bare))
        reads = [("person", "person."), (FOUR, ""), (FOUR, f"{THREE}."), (FOUR, f"{FOUR}.")]
        for table, before in reads:
            for condition in (bare, "valid_to IS NOT NULL", "sk > 1"):
                where = re.sub(r"\b(valid_\w+|sk)\b", rf"{before}\1", condition)
                query = f"SELECT COUNT(*) FROM {table} WHERE {where}"
                assert tracing.trace(query, *full) == tracing.trace(query, *expected), query
    applied = f"SELECT COUNT(*) FROM person WHERE {bare}"
    assert _asked(applied, *expected) == ((), ())


@pytest.mark.parametrize(
    "rule",
    [
        "oth.lake.dwh.dim_person.valid_to IS NULL",
        f"{FOUR}.valid_to.x IS NULL",
        f"{FOUR}.valid_to IS NULL AND {THREE}.valid_from IS NOT NULL",
        f"{FOUR}.valid_to IS NULL AND person.valid_from IS NOT NULL",
        f"{FOUR}.valid_from = (SELECT MAX(valid_from) FROM person)",
        f"{FOUR}.valid_to IS NULL AND {FOUR}.sk IN (SELECT person_id FROM visit)",
    ],
)
def test_a_rule_with_another_name_beside_the_four_parts_stays_unverified(
    tmp_path: Path, rule: str
) -> None:
    layer, model = _four_parts(tmp_path / "m", BY_RULE, rule)
    where = rule.replace(f"{FOUR}.", "").replace("oth.lake.dwh.dim_person.", "")
    query = f"SELECT COUNT(*) FROM person WHERE {where.replace(f'{THREE}.', '')}"
    assert _asked(query, layer, model) == ((), (_of(OTHERWISE),))


def test_every_field_of_the_table_is_no_field_of_a_rule() -> None:
    rule = sqlglot.parse_one(f"{FOUR}.* IS NULL")
    assert four_parts.bare(rule.copy(), FOUR.split(".")) == rule


def test_the_rule_of_a_role_with_four_parts_stays_unverified(tmp_path: Path) -> None:
    layer, model = _four_parts(tmp_path / "m", ROLE_P, f"{FOUR}.{RULE}")
    found = tracing.trace(
        f"SELECT COUNT(*) FROM {FOUR} AS p WHERE p.valid_to IS NULL", layer, model
    )
    assert found.rule_unverified == (OTHERWISE.replace("current_person", "p"),)


def test_a_subquery_of_the_rule_may_name_its_table_in_full(tmp_path: Path) -> None:
    rule = "valid_from = (SELECT MAX(valid_from) FROM person)"
    root = _with_roles(tmp_path, BY_RULE | {"current_row_rule": rule}, joins=[])
    layer, model = _tables(root, "main.person", "main.clinic")
    p = "main.person"
    query = f"SELECT COUNT(*) FROM {p} WHERE {p}.valid_from = (SELECT MAX({p}.valid_from) FROM {p})"
    assert _asked(query, layer, model) == ((), ())


BESIDE = {
    "a condition on no field of the rule": (
        "SELECT COUNT(*) FROM main.person WHERE EXISTS (SELECT 1 FROM raw.person "
        "WHERE raw.person.person_id = main.person.person_id)",
        "missing",
    ),
    "the rule on the other table": (
        "SELECT COUNT(*) FROM main.person WHERE EXISTS (SELECT 1 FROM raw.person "
        "WHERE raw.person.valid_to IS NULL AND raw.person.person_id = main.person.person_id)",
        "missing",
    ),
    "the rule on the outer table, in the inner query": (
        "SELECT COUNT(*) FROM main.person WHERE EXISTS (SELECT 1 FROM raw.person "
        "WHERE main.person.valid_to IS NULL)",
        "applied",
    ),
    "the rule in the inner query": (
        "SELECT COUNT(*) FROM raw.person WHERE EXISTS (SELECT 1 FROM main.person "
        "WHERE main.person.valid_to IS NULL AND raw.person.person_id = main.person.person_id)",
        "applied",
    ),
    "the outer field in the inner query": (
        "SELECT COUNT(*) FROM raw.person WHERE EXISTS (SELECT 1 FROM main.person "
        "WHERE raw.person.valid_to IS NULL)",
        "missing",
    ),
    "the rule on the other table, beside an alias with the last name": (
        "SELECT COUNT(*) FROM raw.person WHERE EXISTS (SELECT 1 FROM main.person AS person "
        "WHERE person.sk = raw.person.sk AND raw.person.valid_to IS NULL)",
        "missing",
    ),
    "the rule beside an alias with the last name": (
        "SELECT COUNT(*) FROM main.person WHERE EXISTS (SELECT 1 FROM raw.person AS person "
        "WHERE person.sk = main.person.sk AND main.person.valid_to IS NULL)",
        "applied",
    ),
    "the rule beside another table under the last name": (
        "SELECT COUNT(*) FROM main.person WHERE EXISTS (SELECT 1 FROM visit person "
        "WHERE person.person_id = main.person.person_id AND main.person.valid_to IS NULL)",
        "applied",
    ),
    "the rule beside a CTE with the last name": (
        "WITH person AS (SELECT 1 AS k) SELECT COUNT(*) FROM main.person WHERE EXISTS "
        "(SELECT 1 FROM person WHERE person.k = 1 AND main.person.valid_to IS NULL)",
        "applied",
    ),
    "a table read twice, each by its own name": (
        "SELECT COUNT(*) FROM main.person WHERE main.person.valid_to IS NULL AND person.sk IN "
        "(SELECT person.sk FROM main.person)",
        "missing",
    ),
    "an unread CTE with the rule": (
        "WITH person AS (SELECT * FROM main.person WHERE main.person.valid_to IS NULL) "
        "SELECT COUNT(main.person.sk) FROM main.person",
        "missing",
    ),
    "an unread CTE with another field under the name of the rule": (
        "WITH person AS (SELECT visit.id AS valid_to FROM visit) "
        "SELECT COUNT(*) FROM main.person WHERE main.person.valid_to IS NULL",
        "applied",
    ),
    "an alias that is the name of the schema": (
        "SELECT COUNT(main.visit.id) FROM main.visit WHERE main.visit.person_id IN (SELECT "
        "main.person_id FROM main.person main WHERE main.person_id = main.visit.person_id)",
        "missing",
    ),
    "the alias is the last name": (
        "SELECT COUNT(*) FROM main.person AS person WHERE main.person.valid_to IS NULL",
        "applied",
    ),
    "the schema before the alias": (
        "SELECT COUNT(p.sk) FROM main.person AS p WHERE main.p.valid_to IS NULL",
        "applied",
    ),
    "both in one FROM, with no field": (
        "SELECT COUNT(*) FROM main.person CROSS JOIN raw.person",
        "missing",
    ),
    "both in one FROM, with the rule": (
        "SELECT COUNT(*) FROM main.person JOIN raw.person ON raw.person.sk = main.person.sk "
        "WHERE main.person.valid_to IS NULL",
        "applied",
    ),
    "both in one FROM, with no rule": (
        "SELECT COUNT(*) FROM main.person JOIN raw.person ON raw.person.sk = main.person.sk "
        "WHERE raw.person.valid_to IS NULL",
        "missing",
    ),
}


@pytest.mark.parametrize("name", BESIDE)
def test_a_field_is_of_the_table_whose_schema_it_names(tmp_path: Path, name: str) -> None:
    """``raw.person`` is another table with the same last name."""
    query, answer = BESIDE[name]
    layer, model = _tables(_with_roles(tmp_path, BY_RULE, joins=[]), "main.person", "raw.person")
    expected = (_of(WITHOUT),) if answer == "missing" else ()
    assert _asked(query, layer, model) == (expected, ())


@pytest.mark.parametrize(
    "query",
    [
        # ``person`` and ``p`` are tables here, and what follows is a field of them
        "SELECT COUNT(*) FROM person WHERE person.person.valid_to IS NULL",
        "SELECT COUNT(*) FROM person JOIN visit AS main ON main.id = 1 "
        "WHERE main.person.valid_to IS NULL",
        "SELECT COUNT(*) FROM person JOIN visit p ON p.id = 1 WHERE p.person.valid_to IS NULL",
        # the schema of the near table is not known to be this one
        "SELECT COUNT(*) FROM person WHERE raw.person.valid_to IS NULL",
    ],
)
def test_a_name_that_is_no_schema_of_the_table_does_not_apply_the_rule(
    read: tuple[Layer, Model], query: str
) -> None:
    assert _asked(query, *read) != ((), ())


def test_a_field_that_engines_read_apart_is_unverified(tmp_path: Path) -> None:
    """SQLite takes ``main.person`` for the alias of the inner table, DuckDB for the outer one."""
    layer, model = _tables(_with_roles(tmp_path, BY_RULE, joins=[]), "main.person", "main.clinic")
    query = (
        "SELECT COUNT(*) FROM main.person WHERE EXISTS (SELECT 1 FROM main.person_status AS person "
        "WHERE main.person.valid_to IS NULL)"
    )
    assert _asked(query, layer, model) == ((), (_of(OTHERWISE),))


def test_a_table_whose_schema_is_not_known_may_be_the_one_a_field_names(
    read: tuple[Layer, Model],
) -> None:
    query = "SELECT COUNT(*) FROM main.person WHERE {0} AND EXISTS (SELECT 1 FROM person WHERE {0})"
    assert _asked(query.format("main.person.valid_to IS NULL"), *read) == ((), (_of(OTHERWISE),))


def test_the_whole_name_may_be_longer_than_the_query_writes_it(tmp_path: Path) -> None:
    root = _with_roles(tmp_path, BY_RULE, joins=[])
    layer, model = _tables(root, "lake.dwh.person", "main.clinic")
    for table in ("person", "dwh.person", "lake.dwh.person"):
        for name in ("person", "dwh.person", "lake.dwh.person"):
            query = f"SELECT COUNT(*) FROM {table} WHERE {name}.valid_to IS NULL"
            assert _asked(query, layer, model) == ((), ()), query


def test_a_subquery_over_another_table_is_not_that_of_the_rule(tmp_path: Path) -> None:
    rule = "valid_from = (SELECT MAX(valid_from) FROM {})"
    for named in ("person", "main.person"):
        item = BY_RULE | {"current_row_rule": rule.format(named)}
        root = _with_roles(tmp_path / named, item, joins=[])
        layer, model = _tables(root, "main.person", "main.clinic")
        query = "SELECT COUNT(*) FROM main.person WHERE " + rule
        assert _asked(query.format("main.person"), layer, model) == ((), ())
        assert _asked(query.format("raw.person"), layer, model)[1] != ()


def test_a_table_no_entity_describes_is_known_by_its_whole_name(tmp_path: Path) -> None:
    rule = "valid_from = (SELECT MAX(day) FROM {})"
    root = _with_roles(tmp_path, BY_RULE | {"current_row_rule": rule.format("etl.load")}, joins=[])
    query = "SELECT COUNT(*) FROM person WHERE " + rule
    assert _asked(query.format("etl.load"), *_load(root)) == ((), ())
    assert _asked(query.format("raw.load"), *_load(root)) == ((), (_of(OTHERWISE),))


def test_the_roles_of_another_entity_hide_no_missing_rule(tmp_path: Path) -> None:
    clinics = [{"entity": "clinic", "role": r, "current_row_rule": None} for r in ("site", "home")]
    layer, model = _tables(
        _with_roles(tmp_path, BY_RULE, *clinics, joins=[]), "main.person", "main.site"
    )
    query = (
        "SELECT COUNT(*) FROM main.person JOIN main.site ON main.site.clinic_id = 1 WHERE EXISTS "
        "(SELECT 1 FROM raw.site WHERE raw.site.clinic_id = main.site.clinic_id)"
    )
    assert _asked(query, layer, model) == ((_of(WITHOUT),), ())


def test_a_nested_field_with_the_schema_of_its_table(tmp_path: Path) -> None:
    rule = "main.person.meta.valid_to IS NULL"
    root = _with_roles(tmp_path, BY_RULE | {"current_row_rule": rule}, joins=[])
    _change(root, PERSON, lambda d: d["fields"].append({**d["fields"][-1], "name": "meta"}))
    layer, model = _tables(root, "main.person", "main.clinic")
    for written in ("main.person.meta", "person.meta", "meta"):
        query = f"SELECT COUNT(*) FROM main.person WHERE {written}.valid_to"
        assert _asked(f"{query} IS NULL", layer, model) == ((), ()), written
        assert _asked(f"{query} IS NOT NULL", layer, model) == ((), (_of(OTHERWISE),)), written


def test_a_role_beside_a_table_with_the_same_last_name_is_judged_as_before(
    tmp_path: Path,
) -> None:
    layer, model = _tables(_with_roles(tmp_path, NOW, joins=[]), "main.person", "raw.person")
    query, _ = BESIDE["a condition on no field of the rule"]
    assert tracing.trace(query, layer, model).no_rule == (WITHOUT,)


@pytest.mark.parametrize("clinic", CLINICS)
def test_a_table_two_entities_may_have_is_never_passed_over(tmp_path: Path, clinic: str) -> None:
    """Where the last part of the shared name is the id of the other entity, too."""
    root = _with_roles(tmp_path, BY_RULE, *CLINICS[clinic], joins=[])
    layer, model = _tables(root, "dwh.clinic", "dwh.clinic")
    missing, unverified = _asked("SELECT COUNT(*) FROM dwh.clinic", layer, model)
    assert missing == ()
    assert "person: the reference names a table that it and another entity describe" in unverified


@pytest.mark.parametrize("query", ["SELECT COUNT( FROM person", "DELETE FROM person"])
def test_a_reference_the_trace_cannot_read_is_unverified(
    read: tuple[Layer, Model], query: str
) -> None:
    why = "the trace cannot read the reference, so it does not know whether it is read"
    assert _asked(query, *read) == ((), (f"person: {why}",))


def test_a_part_the_trace_does_not_follow_is_unverified(read: tuple[Layer, Model]) -> None:
    why = "it is named in a part of the reference the trace does not follow"
    assert _asked("(SELECT COUNT(*) FROM person)", *read) == ((), (f"person: {why}",))


def test_a_reference_that_does_not_read_the_entity_is_asked_nothing(
    read: tuple[Layer, Model],
) -> None:
    assert _asked("SELECT SUM(visit.amount) FROM visit", *read) == ((), ())


@pytest.mark.parametrize(
    "item",
    [
        {"entity": "person", "current_row_rule": None},
        {"entity": "person", "rows": "all_versions", "current_row_rule": None},
        {"entity": "person", "rows": "picked_by_join", "current_row_rule": None},
    ],
)
def test_an_entity_that_is_not_read_by_a_rule_is_asked_nothing(
    tmp_path: Path, item: dict[str, object]
) -> None:
    layer, model = _load(_with_roles(tmp_path, item, joins=["visit.to-version"]))
    assert tracing.ruled_entities(layer) == []
    assert _asked("SELECT COUNT(*) FROM person", layer, model) == ((), ())
    assert harness.rule_reads(layer, {}) is None


def test_an_entity_beside_the_roles_of_another_is_asked(tmp_path: Path) -> None:
    """A role and an entity without one are named apart, each with its own rule."""
    root = _with_roles(tmp_path, AT, NOW, EVERY, joins=[TO_AT])
    clinic = {"entity": "clinic", "current_row_rule": RULE}
    _change(root, LAYER, lambda d: d["entities"].append(clinic))
    layer, model = _load(root)
    assert [e.entity for e in tracing.ruled_entities(layer)] == ["clinic"]
    found = tracing.trace("SELECT COUNT(*) FROM clinic, person AS current_person", layer, model)
    assert found.no_rule == (WITHOUT,)
    assert found.entity_no_rule == (WITHOUT.replace("current_person", "clinic"),)
    assert found.entities == ("clinic", "current_person")


def test_an_entity_listed_twice_is_not_asked(tmp_path: Path) -> None:
    """The names of the layer do not say which rows they mean (``role_conflict``)."""
    layer, model = _load(_with_roles(tmp_path, BY_RULE, BY_RULE, joins=[]))
    assert _asked("SELECT COUNT(*) FROM person", layer, model) == ((), ())


def test_the_picking_join_is_named_before_the_rule_of_an_entity() -> None:
    item = CorpusItem(id="asked", request={}, reference="SELECT 1", mode="same_rows")
    both = tracing.Trace(parsed=True, unpicked=("join",), entity_no_rule=("rule",))
    first, second = (
        harness._unsound(item, found)
        for found in (both, tracing.Trace(parsed=True, entity_no_rule=("rule",), dropped=("d",)))
    )
    assert first is not None and first.detail.endswith(": join")
    assert second is not None and second.detail.endswith(": rule")
