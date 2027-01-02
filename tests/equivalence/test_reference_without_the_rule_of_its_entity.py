"""How a reference reads an entity that its layer lists once, with no role, by its current-row rule
(D-075).

Such an entity is asked what a role is asked (D-063, item 10). The forms of a query are those of
``test_reference_that_reads_a_role``, with the entity in place of the role: under the alias they
have, with no alias, and by the physical name of the table.
"""

import re
from pathlib import Path

import pytest

from factmodel.equivalence import by_role, harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import CorpusItem
from factmodel.model.loader import Model, load_model
from factmodel.model.types import Layer
from tests.equivalence.test_reference_that_reads_a_role import (
    APPLIED,
    BY_ANOTHER_TABLE,
    BY_ITS_OWN_DATE,
    DEEPER,
    DIRECTLY,
    IN_AN_EXISTS,
    KEEPS,
    KEPT,
    LAST_DAY,
    LEFT_TO_IT,
    LIST_BESIDE,
    MISSING,
    NESTED_BESIDE,
    NO_LIMIT,
    NO_LIST,
    NOT_PLAIN,
    OTHER,
    OTHERWISE,
    OVER_A_CTE,
    OVER_THE_TABLE,
    RULES,
    WITH_ONE,
    WITHOUT,
    _ordered,
    of_rules,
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


@pytest.mark.parametrize("name", ["main.person", "dwh.dim_person", "lake.dwh.dim_person"])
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
BOTH = "{t}valid_to IS NULL AND {t}valid_from IS NOT NULL"


def _four_parts(
    folder: Path,
    rule: str,
    item: dict[str, object] = BY_RULE,
    name: str = FOUR,
    clinic: str = "clinic",
) -> tuple[Layer, Model]:
    """The layer with the item, and ``person`` with a table of four parts and the rule."""
    folder.mkdir()
    root = _with_roles(folder, item | {"current_row_rule": rule}, joins=[])
    _change(
        root,
        PERSON,
        lambda d: (d.update(physical_name=name), d["keys"].update(current_row_rule=rule)),
    )
    _change(root, PERSON.replace("person", "clinic"), lambda d: d.update(physical_name=clinic))
    return _load(root)


# a rule with four parts, and the same rule with none
IN_FOUR_PARTS = {
    "one field": (f"{FOUR}.valid_to IS NULL", RULE),
    "quoted, in capitals": ('"SRV"."LAKE"."DWH"."DIM_PERSON"."VALID_TO" IS NULL', RULE),
    "with spaces and a comment": ("srv . lake./* x */dwh.dim_person. valid_to IS NULL", RULE),
    "both fields": (BOTH.format(t=f"{FOUR}."), BOTH.format(t="")),
    "beside a bare field": (
        f"{FOUR}.valid_to IS NULL AND valid_from IS NOT NULL",
        BOTH.format(t=""),
    ),
    "beside a product, lists and a call": (
        f"{FOUR}.valid_to IS NULL AND sk * 2 > 1 AND state IN ('MA', 'TX') AND sk IN ({FOUR}.sk)",
        "valid_to IS NULL AND sk * 2 > 1 AND state IN ('MA', 'TX') AND sk IN (sk)",
    ),
    "a list after IN in a function": (
        f"{FOUR}.valid_to IS NULL AND POSITION('a' IN ({FOUR}.state)) > 0",
        f"{RULE} AND POSITION('a' IN (state)) > 0",
    ),
    "after the type of a CONVERT": (
        f"{FOUR}.valid_to IS NULL AND CONVERT(INT, {FOUR}.sk) = 1",
        f"{RULE} AND CONVERT(INT, sk) = 1",
    ),
    "beside functions of a schema": (
        f"{FOUR}.valid_to IS NULL AND dwh.f(sk) = 1 AND lake.dwh.f({FOUR}.sk) = 1",
        f"{RULE} AND dwh.f(sk) = 1 AND lake.dwh.f(sk) = 1",
    ),
    "in a function": (
        f"dbo.f({FOUR}.valid_to, 'a.b') IS NULL OR CAST({FOUR}.valid_to AS DATE) > '2026-01-01'",
        "dbo.f(valid_to, 'a.b') IS NULL OR CAST(valid_to AS DATE) > '2026-01-01'",
    ),
    "the field alone": (f"{FOUR}.valid_to", "valid_to"),
    "named like a word of SQL": (f"{FOUR}.current_date IS NULL", '"current_date" IS NULL'),
}


@pytest.mark.parametrize("label", IN_FOUR_PARTS)
def test_a_rule_with_all_four_parts_of_its_table_is_read_as_with_none(
    tmp_path: Path, label: str
) -> None:
    """Each reference is read as it is written, and gives what it gives with the bare rule."""
    full, bare = IN_FOUR_PARTS[label]
    written, expected = _four_parts(tmp_path / "full", full), _four_parts(tmp_path / "bare", bare)
    if not {"current_date", "CONVERT(INT,"} & set(
        bare.replace('"', " ").split()
    ):  # no field of person
        assert _asked(f"SELECT COUNT(*) FROM person WHERE {bare}", *written) == ((), ())
    conditions = [
        *("valid_to IS NULL", "valid_to IS NOT NULL", "sk > 1", "srv > 1", "dim_person > 1"),
        *(f"{FOUR}.valid_to IS NULL", f"{FOUR}.sk > 1", f"{THREE}.valid_to IS NULL", bare),
        "person.valid_to IS NULL AND person.valid_from IS NOT NULL",
        "EXISTS (SELECT person.valid_to FROM person WHERE person.sk = 1)",
    ]
    for table in ("person", FOUR, f"{FOUR} AS x", "raw.dim_person"):
        assert tracing.trace(f"SELECT COUNT(*) FROM {table}", *written).entity_no_rule or (
            table == "raw.dim_person"
        )
        for condition in conditions:
            query = f"SELECT COUNT(*) FROM {table} WHERE {condition}"
            assert tracing.trace(query, *written) == tracing.trace(query, *expected), query


def test_a_reference_with_all_four_parts_is_read_as_before(tmp_path: Path) -> None:
    """Only the rule is read by all four parts: the field of the reference is of no table."""
    layer, model = _four_parts(tmp_path / "m", f"{FOUR}.{RULE}")
    for condition in (f"{FOUR}.valid_to IS NULL", f"{FOUR}.sk > 1"):
        query = f"SELECT COUNT(*) FROM {FOUR} WHERE {condition}"
        found = tracing.trace(query, layer, model)
        assert (found.fields, found.unresolved) == ((), 1)
        assert _asked(query, layer, model) == ((), (_of(OTHERWISE),))


def test_a_column_named_like_a_part_of_the_table_is_no_field_of_the_rule(tmp_path: Path) -> None:
    query = "SELECT COUNT(*) FROM person WHERE person.srv > 1"
    layer, model = _four_parts(tmp_path / "m", f"{FOUR}.{RULE}")
    assert tracing.trace(query, layer, model).unresolved == 1
    assert _asked(query, layer, model) == ((_of(WITHOUT),), ())


@pytest.mark.parametrize(
    ("rule", "query"),
    [
        ("oth.lake.dwh.dim_person.valid_to IS NULL", RULE),
        (f"{FOUR}.valid_to.x IS NULL", RULE),
        (f"{FOUR}.valid_to IS NULL AND {FOUR}.meta.x IS NULL", f"{RULE} AND meta.x IS NULL"),
        (f"({FOUR}.valid_to).x IS NULL", "(person.valid_to).x IS NULL"),
        (f"{FOUR}.valid_to IS NULL AND person.valid_from IS NOT NULL", BOTH.format(t="")),
        (f"{FOUR}.valid_to IS NULL AND {THREE}.valid_from IS NOT NULL", BOTH.format(t="")),
        (f"{FOUR}.valid_to IS NULL AND EXISTS (SELECT 1)", f"{RULE} AND EXISTS (SELECT 1)"),
    ],
)
def test_a_rule_with_four_parts_beside_another_form_stays_unverified(
    tmp_path: Path, rule: str, query: str
) -> None:
    layer, model = _four_parts(tmp_path / "m", rule)
    asked = _asked(f"SELECT COUNT(*) FROM person WHERE {query}", layer, model)
    assert asked == ((), (_of(OTHERWISE),))


@pytest.mark.parametrize(
    "condition",
    [
        *("CHECKSUM(*) <> 0", "HASH(*) <> 0", "COUNT(*) OVER (PARTITION BY person_id) = 1"),
        *("COUNT(* EXCLUDE (sk)) > 0", "COLUMNS(*) IS NULL", "COLUMNS('v.*') IS NULL"),
        *("state IN (VALUES ('MA'), ('TX'))", "state NOT IN (VALUES ('CA'))"),
        *("EXISTS (VALUES (1))", "EXISTS ((VALUES (1)))", "state = ANY (VALUES ('MA'))"),
        *("state.value('/x') = 1", "person.meta.value('/x') = 1", "visit.meta.exist('/x') = 1"),
        *("oth.lake.dwh.dim_person.meta.value('/x') = 1", f"{FOUR}.state.value('/x') = 1"),
        *(f"{FOUR}.meta.value('/x') = 1", f"@{FOUR}.sk = 1", f":{FOUR}.sk = 1", f"{FOUR}.$x = 1"),
        *("(state).value('/x') = 1", "state.x.value('/x') = 1"),
        *("state = (VALUES ('MA'))", "state IN (SELECT 'MA')", "EXISTS (FROM visit)"),
        *("person_id IN visit", "person_id IN main.visit", "person_id IN 'visit'"),
        *("sk IN pragma_user_version()", "state IN dbo.f(1)", "state = ANY (TABLE visit)"),
        *("person_id IN [visit]", "sk NOT IN @visit", "(DESCRIBE visit) = 1"),
        "POSITION('a' IN (state)) > 0 AND person_id IN 'visit'",
        f"dbo.f({FOUR}.state).value('/x') = 1",
    ],
)
def test_a_rule_with_four_parts_and_a_form_that_may_be_more_stays_unverified(
    tmp_path: Path, condition: str
) -> None:
    """Also where the reference leaves it out, and has a column named like a part of the table."""
    layer, model = _four_parts(tmp_path / "m", f"{FOUR}.{RULE} AND {condition}")
    for where in (f"{RULE} AND {condition}", "person.srv > 1"):
        query = f"SELECT COUNT(*) FROM person WHERE {where}"
        assert _asked(query, layer, model) == ((), (_of(OTHERWISE),)), query


def test_a_rule_with_four_parts_that_may_mean_something_else_stays_unverified(
    tmp_path: Path,
) -> None:
    query = "SELECT COUNT(*) FROM person WHERE person.valid_to IS NULL"
    # ``state`` is a field of person, and the rule may be on a path in it
    name = "state.lake.dwh.dim_person"
    layer, model = _four_parts(tmp_path / "field", f"{name}.{RULE}", name=name)
    assert _asked(query, layer, model) == ((), (_of(OTHERWISE),))
    layer, model = _four_parts(tmp_path / "table", f"{FOUR}.{RULE}", clinic="raw.dim_person")
    assert _asked(query, layer, model) == ((), (_of(OTHERWISE),))


def test_only_the_name_before_a_field_is_taken_out() -> None:
    rest = "IS NULL AND f(srv, lake, dwh, dim_person, sk) = 'srv.lake.dwh.dim_person.sk'"
    bare = by_role.without_table(f"{FOUR}.valid_to {rest}", FOUR.split("."), {"dim_person"})
    assert bare == f'"valid_to" {rest}'


@pytest.mark.parametrize(
    ("name", "path"),
    [("x", "srv.x"), ("x", "SRV[].x"), ("x", "srv[][].x"), ("x", "srv[0].x"), ("srv", "a.srv")],
)
def test_a_rule_with_four_parts_that_may_be_a_nested_field_stays_unverified(
    tmp_path: Path, name: str, path: str
) -> None:
    layer, model = _four_parts(tmp_path / "m", f"{FOUR}.{RULE}")
    query = "SELECT COUNT(*) FROM person WHERE person.valid_to IS NULL"
    assert _asked(query, layer, model) == ((), ())
    person = model.entities["person"]
    nested = person.fields[0].model_copy(update={"name": name, "path": path})
    person.fields.append(nested)
    assert _asked(query, layer, model) == ((), (_of(OTHERWISE),))


@pytest.mark.parametrize(
    ("name", "path"),
    [("lake[ft]", None), ("srv[]", None), ("x", "lake[ft].x"), ("x", "visits.lake[].x")],
)
def test_a_bracket_in_the_name_of_a_field_makes_no_other_column(
    tmp_path: Path, name: str, path: str | None
) -> None:
    layer, model = _four_parts(tmp_path / "m", f"{FOUR}.{RULE}")
    other = model.entities["clinic"]
    other.fields.append(other.fields[0].model_copy(update={"name": name, "path": path}))
    query = "SELECT COUNT(*) FROM person WHERE valid_to IS NULL"
    assert _asked(query, layer, model) == ((), ())


def test_a_rule_the_parser_fails_on_stays_as_it_is(tmp_path: Path) -> None:
    """The reference does not parse, and that is said before the rule is asked for."""
    name = "desc.lake.dwh.dim_person"  # the parser takes ``desc`` for DESCRIBE, without end
    layer, model = _four_parts(tmp_path / "m", f"{name}.{RULE}", name=name)
    found = tracing.trace("SELECT FROM WHERE (", layer, model)
    assert not found.parsed
    assert len(found.entity_rule_unverified) == 1


def test_every_field_of_the_table_or_a_function_is_no_field_of_the_rule() -> None:
    call = f"{FOUR}.{RULE} AND {FOUR}.f(sk) = 1"
    for rule in (f"{FOUR}.* IS NULL", f"{FOUR}.{RULE} AND COUNT({FOUR}.*) > 1", call):
        assert by_role.without_table(rule, FOUR.split("."), {"dim_person"}) == rule


def test_the_rule_of_a_role_with_four_parts_stays_unverified(tmp_path: Path) -> None:
    layer, model = _four_parts(tmp_path / "m", f"{FOUR}.{RULE}", NOW | {"role": "p"})
    query = f"SELECT COUNT(*) FROM {FOUR} AS p WHERE p.valid_to IS NULL"
    found = tracing.trace(query, layer, model)
    assert found.fields == ("p.valid_to",)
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


@pytest.mark.parametrize("derived", [False, True], ids=["top", "derived"])
@pytest.mark.parametrize("name", [*BY_ANOTHER_TABLE, "F8 and C8 no LIMIT"])
def test_an_order_by_a_field_of_another_table_is_no_condition(
    tmp_path: Path, name: str, derived: bool
) -> None:
    layer, model = _load(_with_roles(tmp_path, BY_RULE, joins=[]))
    query = _ordered(BY_ANOTHER_TABLE.get(name, NO_LIMIT), "p", derived)
    assert _asked(query, layer, model) == ((_of(WITHOUT),), ())


@pytest.mark.parametrize("derived", [False, True], ids=["top", "derived"])
@pytest.mark.parametrize("name", BY_ITS_OWN_DATE)
def test_an_order_by_the_date_of_the_entity_may_be_its_rule(
    tmp_path: Path, name: str, derived: bool
) -> None:
    layer, model = _load(_with_roles(tmp_path, BY_RULE, joins=[]))
    query = _ordered(BY_ITS_OWN_DATE[name], "p", derived)
    assert _asked(query, layer, model) == ((), (_of(OTHERWISE),))


def test_such_an_order_directly_in_an_exists_is_not_told_apart(tmp_path: Path) -> None:
    layer, model = _load(_with_roles(tmp_path, BY_RULE, joins=[]))
    assert _asked(IN_AN_EXISTS.format(p="p"), layer, model) == ((), (_of(OTHERWISE),))


@pytest.mark.parametrize("where", DIRECTLY)
def test_a_value_ordered_by_another_field_directly_in_an_exists_is_as_before(
    tmp_path: Path, where: str
) -> None:
    layer, model = _load(_with_roles(tmp_path, BY_RULE, joins=[]))
    query = DIRECTLY[where].format(LAST_DAY).format(p="p")
    assert _asked(query, layer, model) == ((), (_of(OTHERWISE),))


@pytest.mark.parametrize("where", DEEPER)
def test_a_value_ordered_by_another_field_deeper_in_an_exists_is_no_condition(
    tmp_path: Path, where: str
) -> None:
    layer, model = _load(_with_roles(tmp_path, BY_RULE, joins=[]))
    query = DEEPER[where].format(LAST_DAY).format(p="p")
    assert _asked(query, layer, model) == ((_of(WITHOUT),), ())


# --- the list of the query of an EXISTS (D-088) ---------------------------------------------------


def _with_no_role(query: str) -> str:
    return _of(query.replace("person AS current_person", "person"))


@pytest.mark.parametrize("name", WITH_ONE)
def test_a_plain_list_in_an_exists_is_no_condition(read: tuple[Layer, Model], name: str) -> None:
    query, with_one = map(_with_no_role, WITH_ONE[name])
    assert of_rules(query, *read) == {"entity_no_rule": (_of(WITHOUT),)}
    assert of_rules(with_one, *read) == {"entity_no_rule": (_of(WITHOUT),)}


@pytest.mark.parametrize("name", LIST_BESIDE)
def test_a_plain_list_changes_nothing_beside_a_condition(
    read: tuple[Layer, Model], name: str
) -> None:
    form, items, said = LIST_BESIDE[name]
    expected = {
        "applied": {},
        "missing": {"entity_no_rule": (_of(WITHOUT),)},
        "other": {"entity_rule_unverified": (_of(OTHERWISE),)},
    }[said]
    assert of_rules(_with_no_role(form.format(items)), *read) == expected
    assert of_rules(_with_no_role(form.format("1")), *read) == expected


@pytest.mark.parametrize("name", NOT_PLAIN)
def test_a_list_that_is_not_plain_stays_unverified(read: tuple[Layer, Model], name: str) -> None:
    query = _with_no_role(NOT_PLAIN[name])
    assert of_rules(query, *read) == {"entity_rule_unverified": (_of(OTHERWISE),)}


@pytest.mark.parametrize("name", NO_LIST)
def test_a_query_with_no_field_in_a_list_of_an_exists_is_as_before(
    read: tuple[Layer, Model], name: str
) -> None:
    assert of_rules(_with_no_role(NO_LIST[name]), *read) == {"entity_no_rule": (_of(WITHOUT),)}


NEWER = (
    "NOT EXISTS (SELECT {} FROM person p WHERE p.person_id = person.person_id "
    "AND p.valid_from > person.valid_from)"
)
VISITED = "EXISTS (SELECT {} FROM visit WHERE visit.person_id = person.person_id)"


@pytest.mark.parametrize(
    ("rule", "condition", "told"),
    [
        (NEWER.format("p.sk"), NEWER.format("p.sk"), True),
        (NEWER.format("1"), NEWER.format("*"), False),
        (f"{RULE} AND sk IN (SELECT 1)", VISITED.format("person.valid_to"), False),
    ],
)
def test_a_layer_whose_rule_holds_a_query_is_read_as_before(
    tmp_path: Path, rule: str, condition: str, told: bool
) -> None:
    """With 1 as the list of the reference each of these would get another answer."""
    root = _with_roles(tmp_path, BY_RULE | {"current_row_rule": rule}, joins=[])
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    expected = {} if told else {"entity_rule_unverified": (_of(OTHERWISE),)}
    assert of_rules(f"SELECT COUNT(*) FROM person WHERE {condition}", *_load(root)) == expected
