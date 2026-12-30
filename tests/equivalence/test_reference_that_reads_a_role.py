"""How a reference reads an entity that the layer reads in roles (D-063, items 9 and 10).

The model is the one of ``tests/gate/test_roles_of_an_entity.py``: ``person_at_visit`` picked by
the join from a visit, ``current_person`` read by the rule ``valid_to IS NULL``, and
``person_version``, every version. A role is the alias of its table. Each form of a query below
says what a reader of the SQL can tell: which role a table is, and whether the rule of
``current_person`` leaves the closed versions out.
"""

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from factmodel import bench
from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import CorpusItem
from factmodel.model.loader import Model, load_model
from factmodel.model.types import Layer
from tests.equivalence.test_reference_without_its_picking_join import _cli
from tests.equivalence.test_rows_that_meet_more_than_one import _link, _measure
from tests.gate.test_roles_of_an_entity import (
    ASKS,
    AT,
    EVERY,
    NOW,
    ON_AT,
    ON_NOW,
    TO_AT,
    TO_NOW,
    _item,
    _with_roles,
)
from tests.gate.test_rows_picked_by_a_join import (
    CLINIC,
    LAYER,
    PERSON,
    RULE,
    VISIT,
    _change,
    _run,
    url,
)

__all__ = ["url"]  # a fixture

NAMELESS = (
    "person: it is read under a name that is none of its roles: person_at_visit, current_person, "
    "person_version"
)
WITHOUT = "current_person: it is read, and no condition is on a field of its current-row rule"
OTHERWISE = (
    "current_person: it is read, and its current-row rule is not applied to the table as the model "
    "has it"
)
KEPT = "current_person: it is read, and the query keeps rows that its current-row rule leaves out"
CUR = "person AS current_person"
OPEN = "current_person.valid_to IS NULL"
ONLY = f"SELECT COUNT(current_person.sk) FROM {CUR}"
SAME_PERSON = "visit.person_id = current_person.person_id"


@pytest.fixture(scope="module")
def read(tmp_path_factory: pytest.TempPathFactory) -> tuple[Layer, Model]:
    model = load_model(_with_roles(tmp_path_factory.mktemp("roles")))
    return model.layers["visits"], model


# --- which role a table is ------------------------------------------------------------------------


ROLES: dict[str, tuple[str, tuple[str, ...]]] = {
    "the alias": (ASKS["versions-kept"], ("person_version",)),
    "two in one query": (
        ASKS["of-persons-who-moved"],
        ("current_person", "person_at_visit", "visit"),
    ),
    "in another case": (
        "SELECT COUNT(PERSON_VERSION.SK) FROM Person Person_Version",
        ("person_version",),
    ),
    "fields with no table": (
        f"SELECT COUNT(sk) FROM {CUR} WHERE valid_to IS NULL",
        ("current_person",),
    ),
    "fields with no table, of a table with a schema": (
        "SELECT COUNT(sk), SUM(amount) FROM raw.person AS current_person JOIN visit "
        "ON valid_to IS NULL",
        ("current_person", "visit"),
    ),
    "a table with a schema, and a CTE of its name": (
        "WITH person AS (SELECT visit.id AS sk FROM visit) SELECT COUNT(current_person.sk) "
        f"FROM raw.person AS current_person JOIN person ON person.sk = 1 AND {OPEN}",
        ("current_person", "visit"),
    ),
    "in a derived table": (
        "SELECT COUNT(x.sk) FROM (SELECT person_version.sk FROM person AS person_version) x",
        ("person_version",),
    ),
    "a CTE with the name of the role": (
        f"WITH current_person AS (SELECT * FROM {CUR} WHERE {OPEN}) "
        "SELECT COUNT(current_person.sk) FROM current_person",
        ("current_person",),
    ),
    "a CTE with the name of the role, read by the next CTE": (
        f"WITH current_person AS (SELECT * FROM {CUR} WHERE {OPEN}), x AS (SELECT "
        "current_person.sk FROM current_person) SELECT COUNT(x.sk) FROM x",
        ("current_person",),
    ),
    "a CTE with the name of another role": (
        f"WITH person_version AS (SELECT current_person.sk FROM {CUR} WHERE {OPEN}) "
        "SELECT COUNT(person_version.sk) FROM person_version",
        ("current_person",),
    ),
    "a CTE with the name of a role, and the role": (
        f"WITH current_person AS (SELECT 1 AS sk) SELECT COUNT(a.sk) FROM current_person a "
        f"JOIN {CUR} ON current_person.sk = a.sk AND {OPEN}",
        ("current_person",),
    ),
    "a CTE with the name of the entity": (
        f"WITH person AS (SELECT * FROM {CUR} WHERE {OPEN}) "
        "SELECT COUNT(DISTINCT p.person_id) FROM person p",
        ("current_person",),
    ),
    "a CTE that reads itself": (
        "WITH RECURSIVE current_person(n) AS (SELECT 1 UNION ALL SELECT current_person.n + 1 "
        "FROM current_person WHERE current_person.n < 3) "
        "SELECT COUNT(current_person.n) FROM current_person",
        (),
    ),
}


@pytest.mark.parametrize("name", ROLES)
def test_a_table_is_the_role_that_its_alias_names(read: tuple[Layer, Model], name: str) -> None:
    query, expected = ROLES[name]
    found = tracing.trace(query, *read)
    assert found.parsed and found.entities == expected
    assert (found.no_role, found.no_rule, found.rule_unverified) == ((), (), ())
    assert (found.outside_layer, found.unknown_tables) == ((), 0)


NO_NAME = {
    "no alias": "SELECT COUNT(person.sk) FROM person",
    "another alias": "SELECT COUNT(p.sk) FROM person p",
    "with a schema": "SELECT COUNT(person.sk) FROM raw.person",
    "a CTE named by the role, and not its table": (
        "WITH current_person AS (SELECT * FROM person WHERE valid_to IS NULL) "
        "SELECT COUNT(current_person.sk) FROM current_person"
    ),
    "a derived table named by the role, and not its table": (
        "SELECT COUNT(current_person.sk) FROM (SELECT * FROM person WHERE valid_to IS NULL) "
        "AS current_person"
    ),
    "beside a table with a role": (
        f"SELECT COUNT(current_person.sk) FROM {CUR} JOIN person p ON p.sk = current_person.sk "
        f"WHERE {OPEN}"
    ),
    "in EXISTS": (
        "SELECT COUNT(visit.id) FROM visit WHERE EXISTS "
        "(SELECT 1 FROM person WHERE person.person_id = visit.person_id)"
    ),
    "in one side of a UNION": (
        f"{ASKS['versions-kept']} UNION ALL SELECT COUNT(person.sk) FROM person"
    ),
}


@pytest.mark.parametrize("name", NO_NAME)
def test_a_name_that_is_no_role_says_nothing(read: tuple[Layer, Model], name: str) -> None:
    found = tracing.trace(NO_NAME[name], *read)
    assert found.no_role == (NAMELESS,)
    # which rows it reads is not known, so nothing else is said of them
    assert (found.unpicked, found.unverified, found.no_rule) == ((), (), ())
    assert found.outside_layer == ()


def test_the_words_of_the_reference_are_not_repeated(read: tuple[Layer, Model]) -> None:
    """The trace holds names of the model only: an alias is text of the platform."""
    found = tracing.trace("SELECT COUNT(secret.sk) FROM person secret", *read)
    assert "secret" not in str(found)


def test_the_difference_says_that_the_consumer_names_no_role(read: tuple[Layer, Model]) -> None:
    right, wrong = (tracing.trace(q, *read) for q in (ASKS["persons-now"], NO_NAME["no alias"]))
    said = f"the consumer names no role: {NAMELESS}"
    assert said in tracing.difference(wrong, right).split(" | ")
    assert said not in tracing.difference(right, wrong)


def test_an_alias_that_is_a_role_of_another_entity_names_no_role(
    read: tuple[Layer, Model],
) -> None:
    """``visit AS current_person`` reads the visits, whatever it calls them."""
    found = tracing.trace("SELECT SUM(current_person.amount) FROM visit AS current_person", *read)
    assert (found.entities, found.fields) == (("visit",), ("visit.amount",))
    assert found.no_rule == ()


def test_another_table_named_as_a_role_is_not_the_role(tmp_path: Path) -> None:
    """The warehouse has a table ``current_person`` of its own, which the model holds under
    another id or not at all."""
    root = _with_roles(tmp_path)
    model = load_model(root)
    query = "SELECT COUNT(current_person.name) FROM current_person"
    unknown = tracing.trace(query, model.layers["visits"], model)
    assert (unknown.entities, unknown.unknown_tables) == ((), 1)
    assert unknown.no_rule == ()
    clinic = "physical/entities/clinic.yaml"
    _change(root, clinic, lambda d: d.update(physical_name="current_person"))
    model = load_model(root)
    known = tracing.trace(query, model.layers["visits"], model)
    assert (known.entities, known.outside_layer) == ((), ("clinic",))
    assert known.fields == ("clinic.name",) and known.no_rule == ()


def test_the_table_of_an_entity_whose_id_is_a_role_is_not_the_role(tmp_path: Path) -> None:
    """The gate refuses such a layer (``role_conflict``); a draft may still hold it."""
    root = _with_roles(tmp_path, EVERY | {"role": "clinic"}, joins=[])
    model = load_model(root)
    found = tracing.trace("SELECT COUNT(clinic.name) FROM clinic", model.layers["visits"], model)
    assert found.entities == ()


def test_the_physical_name_reads_as_the_entity_id_does(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    _change(root, PERSON, lambda d: d.update(physical_name="dwh.dim_person"))
    model = load_model(root)
    layer = model.layers["visits"]
    for table in ("dwh.dim_person", "dim_person", "person", '"DWH"."DIM_PERSON"'):
        for name, query in ASKS.items():
            by_id = tracing.trace(query, layer, model)
            assert tracing.trace(query.replace("person AS", f"{table} AS"), layer, model) == by_id
            assert by_id.entities and not by_id.unpicked and not by_id.no_role, name
        alone = tracing.trace(f"SELECT COUNT(*) FROM {table}", layer, model)
        assert (alone.no_role, alone.unknown_tables) == ((NAMELESS,), 0)


# --- the rule of a role that is read by it --------------------------------------------------------


# name -> (the query, whether the rows of a closed version change its answer on ROWS)
APPLIED = {
    "in WHERE": f"{ONLY} WHERE {OPEN}",
    "in brackets, beside another": f"{ONLY} WHERE (({OPEN}) AND current_person.state = 'TX')",
    "with no table": f"SELECT COUNT(sk) FROM {CUR} WHERE valid_to IS NULL",
    "in ON of the inner join": (
        f"SELECT COUNT(visit.id) FROM visit JOIN {CUR} ON {SAME_PERSON} AND {OPEN}"
    ),
    "in WHERE after the inner join": (
        f"SELECT COUNT(visit.id) FROM visit JOIN {CUR} ON {SAME_PERSON} WHERE {OPEN}"
    ),
    "in ON of the LEFT JOIN to it": ASKS["by-state-now"],
    "in ON of a RIGHT JOIN from it": (
        f"SELECT COUNT(visit.id) FROM {CUR} RIGHT JOIN visit ON {SAME_PERSON} AND {OPEN}"
    ),
    "in a derived table": (
        f"SELECT COUNT(x.sk) FROM (SELECT * FROM {CUR} WHERE {OPEN}) x WHERE x.state = 'TX'"
    ),
    "in a CTE": f"WITH x AS (SELECT * FROM {CUR} WHERE {OPEN}) SELECT COUNT(x.sk) FROM x",
    "in EXISTS": (
        "SELECT COUNT(visit.id) FROM visit WHERE EXISTS "
        f"(SELECT 1 FROM {CUR} WHERE {SAME_PERSON} AND {OPEN})"
    ),
    "in NOT EXISTS": (
        "SELECT COUNT(visit.id) FROM visit WHERE NOT EXISTS "
        f"(SELECT 1 FROM {CUR} WHERE {SAME_PERSON} AND {OPEN})"
    ),
    "in a scalar subquery": (
        f"SELECT visit.id, (SELECT MAX(current_person.state) FROM {CUR} WHERE {SAME_PERSON} "
        f"AND {OPEN}) FROM visit"
    ),
    "in each side of a UNION": f"{ONLY} WHERE {OPEN} UNION ALL {ONLY} WHERE {OPEN}",
}
MISSING = {
    "alone": ONLY,
    "a condition on another field": f"{ONLY} WHERE current_person.state = 'TX'",
    "joined by the id alone": (f"SELECT COUNT(visit.id) FROM visit JOIN {CUR} ON {SAME_PERSON}"),
    "the field given out and not compared": (
        f"SELECT current_person.sk, current_person.valid_to FROM {CUR}"
    ),
    "the field given out by a derived table": (
        f"SELECT COUNT(x.sk) FROM visit JOIN (SELECT * FROM {CUR}) x "
        "ON x.person_id = visit.person_id"
    ),
    "the field given out by a CTE inside a condition": (
        "SELECT COUNT(visit.id) FROM visit WHERE visit.person_id IN (WITH x AS (SELECT "
        f"current_person.person_id, current_person.valid_to FROM {CUR}) SELECT x.person_id FROM x)"
    ),
    "the field in an order alone": (
        f"SELECT current_person.sk FROM {CUR} ORDER BY current_person.valid_to"
    ),
    "the field in an order alone, by another name of it": (
        f"SELECT current_person.sk, current_person.valid_to AS closed FROM {CUR} ORDER BY closed"
    ),
    "the field in the order of a UNION": (
        f"SELECT current_person.valid_to FROM {CUR} UNION ALL SELECT 0 ORDER BY valid_to"
    ),
    "the first rows of an order by another field": (
        f"SELECT current_person.sk AS k, current_person.valid_to AS closed FROM {CUR} "
        "ORDER BY k LIMIT 2"
    ),
    "in INTERSECT, by another field": (
        f"SELECT COUNT(x.sk) FROM (SELECT current_person.sk FROM {CUR} INTERSECT SELECT "
        "visit.person_sk FROM visit) x"
    ),
    "the rule on another role": (
        "SELECT COUNT(current_person.sk) FROM person AS person_version JOIN person AS "
        "current_person ON person_version.person_id = current_person.person_id "
        "WHERE person_version.valid_to IS NULL"
    ),
    "in one side of a UNION": f"{ONLY} WHERE {OPEN} UNION ALL {ONLY}",
    "in a second read beside a right one": (
        f"{ONLY} WHERE {OPEN} AND current_person.person_id IN "
        f"(SELECT current_person.person_id FROM {CUR})"
    ),
    "joined by the name of another field in brackets": (
        f"SELECT COUNT(*) FROM visit JOIN ({CUR} JOIN person AS person_version USING "
        "(person_id)) ON 1 = 1"
    ),
    "in a CTE no query reads": f"WITH x AS (SELECT 1 FROM {CUR} WHERE {OPEN}) {ONLY}",
}
OTHER = {
    "another text of the rule": f"{ONLY} WHERE COALESCE(current_person.valid_to, 999) = 999",
    "NOT": f"{ONLY} WHERE NOT current_person.valid_to IS NOT NULL",
    "in a subquery of a comparison": (
        "SELECT COUNT(visit.id) FROM visit WHERE visit.day < (SELECT MAX(current_person.valid_to) "
        f"FROM {CUR} HAVING COUNT(*) > 0)"
    ),
    "beside OR": f"{ONLY} WHERE ({OPEN} OR current_person.state = 'MA')",
    "its opposite": f"{ONLY} WHERE current_person.valid_to IS NOT NULL",
    "in CASE": f"SELECT SUM(CASE WHEN {OPEN} THEN 1 ELSE 0 END) FROM {CUR}",
    "in FILTER": f"SELECT COUNT(*) FILTER (WHERE {OPEN}) FROM {CUR}",
    "in HAVING": (
        f"SELECT current_person.person_id FROM {CUR} GROUP BY current_person.person_id "
        "HAVING MAX(current_person.valid_to) IS NULL"
    ),
    "outside the derived table": (
        f"SELECT COUNT(x.sk) FROM (SELECT * FROM {CUR}) x WHERE x.valid_to IS NULL"
    ),
    "outside, under another name": (
        "SELECT COUNT(x.sk) FROM (SELECT current_person.sk, current_person.valid_to AS closed "
        f"FROM {CUR}) x WHERE x.closed IS NULL"
    ),
    "outside, over a UNION": (
        f"SELECT COUNT(*) FROM (SELECT current_person.valid_to FROM {CUR} UNION ALL "
        f"SELECT current_person.valid_to FROM {CUR}) x WHERE x.valid_to IS NULL"
    ),
    "the last row of a window": (
        "SELECT COUNT(x.sk) FROM (SELECT current_person.sk, ROW_NUMBER() OVER (PARTITION BY "
        f"current_person.person_id ORDER BY current_person.valid_to DESC) AS n FROM {CUR}) x "
        "WHERE x.n = 1"
    ),
    "the first rows of an order": (
        f"SELECT current_person.sk FROM {CUR} ORDER BY current_person.valid_to LIMIT 1"
    ),
    "the first rows of an order by what the query gives out": (
        f"SELECT current_person.sk, current_person.valid_to FROM {CUR} ORDER BY valid_to LIMIT 1"
    ),
    "the rows after the first of an order": (
        f"SELECT current_person.sk FROM {CUR} ORDER BY current_person.valid_to NULLS FIRST OFFSET 1"
    ),
    "the first rows of the order of a UNION": (
        f"SELECT current_person.valid_to FROM {CUR} UNION ALL SELECT 0 ORDER BY valid_to LIMIT 1"
    ),
    "the first rows of an order by another name of it": (
        f"SELECT current_person.sk, current_person.valid_to AS closed FROM {CUR} "
        "ORDER BY closed NULLS FIRST LIMIT 1"
    ),
    "the first rows of an order by its place": (
        f"SELECT current_person.sk, current_person.valid_to AS closed FROM {CUR} "
        "ORDER BY 2 NULLS FIRST LIMIT 1"
    ),
    "the first row for each person": (
        "SELECT DISTINCT ON (current_person.person_id) current_person.sk, current_person.valid_to "
        f"AS closed FROM {CUR} ORDER BY current_person.person_id, closed DESC"
    ),
    "the first row for each value of a condition": (
        f"SELECT DISTINCT ON (valid_to IS NULL) valid_to FROM {CUR}"
    ),
    "an order inside and the first rows outside": (
        f"SELECT x.sk FROM (SELECT current_person.sk FROM {CUR} ORDER BY current_person.valid_to "
        "NULLS FIRST) x LIMIT 1"
    ),
    "an order by another name of it inside and the first rows outside": (
        f"SELECT x.sk FROM (SELECT current_person.sk, current_person.valid_to AS closed FROM {CUR} "
        "ORDER BY closed NULLS FIRST) x LIMIT 1"
    ),
    "the row with the greatest value": (
        f"SELECT ARG_MAX(current_person.sk, COALESCE(current_person.valid_to, 999)) FROM {CUR}"
    ),
    "the row with the least value": (
        f"SELECT ARG_MIN(current_person.sk, COALESCE(current_person.valid_to, -1)) FROM {CUR}"
    ),
    "in NULLIF": f"SELECT COUNT(NULLIF(1, COALESCE(current_person.valid_to, 1))) FROM {CUR}",
    "in INTERSECT": f"SELECT current_person.valid_to FROM {CUR} INTERSECT SELECT NULL",
    "in EXCEPT": (
        f"SELECT current_person.sk, current_person.valid_to FROM {CUR} EXCEPT SELECT "
        "person_version.sk, person_version.valid_to + 0 FROM person AS person_version"
    ),
    "under a name the query gives the column": (
        "SELECT COUNT(k) FROM person AS current_person(k, p, f, t, s) WHERE t IS NULL"
    ),
    "joined by its name": f"SELECT COUNT(*) FROM {CUR} NATURAL JOIN person AS person_version",
    "joined by each name of a table that is not known": (
        f"SELECT COUNT(*) FROM {CUR} NATURAL JOIN staging"
    ),
    "joined by its name in brackets": (
        f"SELECT COUNT(*) FROM visit JOIN ({CUR} JOIN person AS person_version USING (valid_to)) "
        "ON 1 = 1"
    ),
}
KEEPS = {
    "in ON of a LEFT JOIN from it": (
        f"SELECT COUNT(current_person.sk) FROM {CUR} LEFT JOIN visit ON {SAME_PERSON} AND {OPEN}"
    ),
    "in ON of a FULL JOIN": (
        f"SELECT COUNT(current_person.sk) FROM visit FULL JOIN {CUR} ON {SAME_PERSON} AND {OPEN}"
    ),
    # a visit of a person with a closed version alone loses the empty row it has with the rule
    "in WHERE after the LEFT JOIN to it": (
        f"SELECT COUNT(visit.id) FROM visit LEFT JOIN {CUR} ON {SAME_PERSON} WHERE {OPEN}"
    ),
    "in WHERE after the RIGHT JOIN from it": (
        f"SELECT COUNT(visit.id) FROM {CUR} RIGHT JOIN visit ON {SAME_PERSON} WHERE {OPEN}"
    ),
    "in WHERE after the LEFT JOIN to it, in brackets beside another": (
        "SELECT COUNT(visit.id) FROM person AS person_version JOIN (visit LEFT JOIN "
        f"{CUR} ON {SAME_PERSON}) ON person_version.sk = visit.person_sk WHERE {OPEN}"
    ),
    "in a subquery of the WHERE after the LEFT JOIN to it": (
        f"SELECT COUNT(visit.id) FROM visit LEFT JOIN {CUR} ON {SAME_PERSON} WHERE EXISTS "
        "(SELECT 1 FROM person AS person_version WHERE person_version.sk = visit.person_sk "
        f"AND {OPEN})"
    ),
}


@pytest.mark.parametrize("name", APPLIED)
def test_a_rule_written_as_the_model_has_it_is_applied(
    read: tuple[Layer, Model], name: str
) -> None:
    found = tracing.trace(APPLIED[name], *read)
    assert "current_person" in found.entities
    assert (found.no_role, found.no_rule, found.rule_unverified) == ((), (), ())


@pytest.mark.parametrize("name", MISSING)
def test_no_condition_on_a_field_of_the_rule_misses_it(
    read: tuple[Layer, Model], name: str
) -> None:
    found = tracing.trace(MISSING[name], *read)
    assert (found.no_rule, found.rule_unverified) == ((WITHOUT,), ())


@pytest.mark.parametrize("name", OTHER)
def test_a_condition_in_another_form_is_not_judged(read: tuple[Layer, Model], name: str) -> None:
    found = tracing.trace(OTHER[name], *read)
    assert (found.no_rule, found.rule_unverified) == ((), (OTHERWISE,))


@pytest.mark.parametrize(
    "query",
    [
        f"SELECT * FROM {CUR} PIVOT(COUNT(sk) FOR state IN ('TX')) WHERE {OPEN}",
        f"{ONLY} LATERAL VIEW EXPLODE(ARRAY(1)) t AS x WHERE {OPEN}",
    ],
)
def test_the_rule_in_a_query_of_a_form_that_is_not_read_is_named(
    read: tuple[Layer, Model], query: str
) -> None:
    found = tracing.trace(query, *read)
    assert found.no_rule == ()
    assert found.rule_unverified == (
        "current_person: it is read, and the trace cannot tell whether the query keeps rows its "
        "rule leaves out",
    )


@pytest.mark.parametrize("name", KEEPS)
def test_a_rule_that_keeps_the_rows_is_named(read: tuple[Layer, Model], name: str) -> None:
    found = tracing.trace(KEEPS[name], *read)
    assert (found.no_rule, found.rule_unverified) == ((), (KEPT,))


ROWS = """
CREATE TABLE person (sk INTEGER, person_id INTEGER, valid_from INTEGER, valid_to INTEGER,
 state TEXT);
CREATE TABLE visit (id INTEGER, person_id INTEGER, person_sk INTEGER, clinic_id INTEGER,
 day INTEGER, amount INTEGER);
INSERT INTO person VALUES (1, 1, 0, 30, 'TX'), (2, 1, 30, NULL, 'TX'), (3, 2, 0, NULL, 'CA'),
 (4, 3, 0, 9, 'ZZ');
INSERT INTO visit VALUES (1, 1, 1, 1, 5, 100), (2, 1, 2, 1, 40, 10), (3, 2, 3, 1, 60, 1),
 (4, 3, 4, 1, 5, 7), (5, 9, NULL, 1, 5, 3);
"""


@pytest.mark.parametrize("name", [*APPLIED, *MISSING, *KEEPS])
def test_the_rows_agree_with_what_the_trace_says(name: str) -> None:
    """The query on the table, and on the rows of it that the rule leaves: a reference that
    applies the rule gives one answer, and one that does not gives two."""
    query = ({**APPLIED, **MISSING, **KEEPS})[name]
    with sqlite3.connect(":memory:") as conn:
        conn.executescript(ROWS)
        conn.execute(f"CREATE TABLE only_open AS SELECT * FROM person WHERE {RULE}")
        only_open = query.replace(CUR, "only_open AS current_person")
        whole, ruled = (sorted(map(repr, conn.execute(q))) for q in (query, only_open))
    same = {"in a second read beside a right one"}  # its rows are those of the right one here
    assert (whole == ruled) is (name in APPLIED or name in same)


# a condition with a subquery in a subquery, beside the rule: it does not take the empty row out
NESTED_BESIDE = {
    "one level": "EXISTS (SELECT 1 FROM clinic c WHERE c.id = visit.clinic_id)",  # the control
    "to the outer query": (
        "EXISTS (SELECT 1 FROM clinic c WHERE EXISTS (SELECT 1 FROM visit w WHERE w.id = visit.id))"
    ),
    "to the query between": (
        "EXISTS (SELECT 1 FROM clinic c WHERE EXISTS (SELECT 1 FROM visit w WHERE w.clinic_id = "
        "c.id))"
    ),
    "in a list": (
        "visit.clinic_id IN (SELECT c.id FROM clinic c WHERE EXISTS (SELECT 1 FROM visit w "
        "WHERE w.id = visit.id))"
    ),
    "in a count": (
        "1 = (SELECT COUNT(*) FROM clinic c WHERE EXISTS (SELECT 1 FROM visit w WHERE w.id = "
        "visit.id))"
    ),
    "three deep": (
        "EXISTS (SELECT 1 FROM clinic c WHERE EXISTS (SELECT 1 FROM visit w WHERE EXISTS "
        "(SELECT 1 FROM clinic d WHERE d.id = visit.clinic_id)))"
    ),
    # the query between is a derived table, which starts from no row of its own
    "in a derived table, with the rule again": (
        "EXISTS (SELECT 1 FROM (SELECT c.id FROM clinic c WHERE current_person.valid_to IS NULL) x)"
    ),
}
LEFT_TO_IT = KEEPS["in WHERE after the LEFT JOIN to it"]
IN_BRACKETS = KEEPS["in WHERE after the LEFT JOIN to it, in brackets beside another"]
RIGHT_BESIDE = {
    "an inner join": (
        f"SELECT COUNT(visit.id) FROM visit JOIN {CUR} ON {SAME_PERSON} WHERE {OPEN} AND "
        + NESTED_BESIDE["to the outer query"]
    ),
    "the role alone": (
        f"{ONLY} WHERE {OPEN} AND EXISTS (SELECT 1 FROM clinic c WHERE EXISTS "
        "(SELECT 1 FROM clinic d WHERE d.id = c.id))"
    ),
}


def _whole_and_ruled(query: str) -> tuple[list[str], list[str]]:
    """The answer on the table, and on the rows of it that the rule leaves."""
    with sqlite3.connect(":memory:") as conn:
        conn.executescript(ROWS + "CREATE TABLE clinic (id INTEGER); INSERT INTO clinic VALUES (1)")
        conn.execute(f"CREATE TABLE only_open AS SELECT * FROM person WHERE {RULE}")
        only_open = query.replace(CUR, "only_open AS current_person")
        whole, ruled = (sorted(map(repr, conn.execute(q))) for q in (query, only_open))
    return whole, ruled


@pytest.mark.parametrize("name", NESTED_BESIDE)
@pytest.mark.parametrize("query", [LEFT_TO_IT, IN_BRACKETS], ids=["left", "in brackets"])
def test_a_nested_subquery_beside_the_rule_hides_no_row_it_keeps(
    read: tuple[Layer, Model], query: str, name: str
) -> None:
    asked = f"{query} AND {NESTED_BESIDE[name]}"
    whole, ruled = _whole_and_ruled(asked)
    assert whole != ruled
    found = tracing.trace(asked, *read)
    assert (found.no_rule, found.rule_unverified) == ((), (KEPT,))


@pytest.mark.parametrize("name", RIGHT_BESIDE)
def test_a_nested_subquery_beside_the_rule_that_keeps_no_row_is_silent(
    read: tuple[Layer, Model], name: str
) -> None:
    whole, ruled = _whole_and_ruled(RIGHT_BESIDE[name])
    assert whole == ruled
    found = tracing.trace(RIGHT_BESIDE[name], *read)
    assert (found.no_rule, found.rule_unverified) == ((), ())


def test_a_nested_subquery_is_no_condition_on_the_rule(read: tuple[Layer, Model]) -> None:
    query = LEFT_TO_IT.replace(OPEN, NESTED_BESIDE["to the outer query"])
    found = tracing.trace(query, *read)
    assert (found.no_rule, found.rule_unverified) == ((WITHOUT,), ())


def test_an_item_without_a_role_is_named_apart(tmp_path: Path) -> None:
    """It is asked the same, and is no role (D-075)."""
    root = _with_roles(tmp_path, {k: v for k, v in NOW.items() if k != "role"}, joins=[])
    model = load_model(root)
    for query, missing in (("SELECT COUNT(person.sk) FROM person", 1), ("SELECT COUNT( FROM x", 0)):
        found = tracing.trace(query, model.layers["visits"], model)
        assert (found.no_rule, found.rule_unverified) == ((), ())
        assert len(found.entity_no_rule) == missing
        assert len(found.entity_rule_unverified) == 1 - missing


RULES: dict[str, tuple[str, str, str]] = {
    # the rule of the entity -> as a reference writes it, and another form of it
    "in capitals and brackets": (
        "((VALID_TO IS NULL))",
        "current_person.valid_to IS NULL",
        "current_person.valid_to > 90",
    ),
    "a choice with no brackets": (
        "valid_to IS NULL OR valid_to > 90",
        "current_person.state = 'TX' AND (current_person.valid_to IS NULL OR "
        "current_person.valid_to > 90)",
        "current_person.valid_to > 90",
    ),
    "two conditions": (
        "valid_to IS NULL AND state = 'TX'",
        "current_person.state = 'TX' AND current_person.valid_to IS NULL",
        "current_person.valid_to IS NULL",
    ),
    "a choice": (
        "(valid_to IS NULL OR valid_to > 90)",
        "(current_person.valid_to IS NULL OR current_person.valid_to > 90)",
        "current_person.valid_to > 90",
    ),
    "the entity named": (
        "person.valid_to IS NULL",
        "current_person.valid_to IS NULL",
        "current_person.valid_to > 90",
    ),
    "a value, its sides swapped": (
        "state = 'TX'",
        "'TX' = current_person.state",
        "current_person.state LIKE 'TX'",
    ),
    "the last day of the table": (
        "valid_from = (SELECT MAX(valid_from) FROM person)",
        "current_person.valid_from = (SELECT MAX(valid_from) FROM person)",
        "current_person.valid_from >= (SELECT MAX(valid_from) FROM person)",
    ),
    "the last day of the person": (
        "valid_from = (SELECT MAX(p.valid_from) FROM person p WHERE p.person_id = "
        "person.person_id)",
        "current_person.valid_from = (SELECT MAX(p2.valid_from) AS last FROM person p2 "
        "WHERE p2.person_id = current_person.person_id)",
        "current_person.valid_from >= (SELECT MAX(p2.valid_from) FROM person p2 "
        "WHERE p2.person_id = current_person.person_id)",
    ),
    "the last day of the person, by a subquery in a subquery": (
        "valid_from = (SELECT MAX(p.valid_from) FROM person p WHERE EXISTS (SELECT 1 FROM person q "
        "WHERE q.sk = p.sk AND q.person_id = person.person_id))",
        "current_person.valid_from = (SELECT MAX(a.valid_from) FROM person a WHERE EXISTS "
        "(SELECT 1 FROM person b WHERE b.sk = a.sk AND b.person_id = current_person.person_id))",
        "current_person.valid_from >= (SELECT MAX(a.valid_from) FROM person a WHERE EXISTS "
        "(SELECT 1 FROM person b WHERE b.sk = a.sk AND b.person_id = current_person.person_id))",
    ),
    "the last day of the person, in a list": (
        "(person_id, valid_from) IN (SELECT person_id, MAX(valid_from) FROM person "
        "GROUP BY person_id)",
        "(current_person.person_id, current_person.valid_from) IN (SELECT p.person_id, "
        "MAX(p.valid_from) FROM person p GROUP BY p.person_id)",
        "(current_person.person_id, current_person.valid_from - 0) IN (SELECT p.person_id, "
        "MAX(p.valid_from) FROM person p GROUP BY p.person_id)",
    ),
    "the last day of the person, by none after it": (
        "NOT EXISTS (SELECT 1 FROM person p WHERE p.person_id = person.person_id "
        "AND p.valid_from > person.valid_from)",
        "NOT EXISTS (SELECT 1 FROM person n WHERE n.person_id = current_person.person_id "
        "AND n.valid_from > current_person.valid_from)",
        "NOT (current_person.state = 'x' OR EXISTS (SELECT 1 FROM person n WHERE n.person_id = "
        "current_person.person_id AND n.valid_from > current_person.valid_from))",
    ),
}
IN_RULE = [name for name in RULES if name.startswith("the last day")]


@pytest.mark.parametrize("name", RULES)
def test_a_rule_of_any_form_is_compared_as_text(tmp_path: Path, name: str) -> None:
    """A subquery of the rule reads the entity whole, and under any alias: it is part of the
    rule, and names no role."""
    rule, written, other = RULES[name]
    root = _with_roles(tmp_path)
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    _change(root, LAYER, lambda d: d["entities"][2].update(current_row_rule=rule))
    model = load_model(root)
    layer = model.layers["visits"]
    found = tracing.trace(f"{ONLY} WHERE {written}", layer, model)
    assert (found.no_role, found.no_rule, found.rule_unverified) == ((), (), ())
    assert found.entities == ("current_person",)
    assert (found.unpicked, found.unverified, found.outside_layer) == ((), (), ())
    found = tracing.trace(f"{ONLY} WHERE {other}", layer, model)
    assert (found.no_role, found.rule_unverified) == ((), (OTHERWISE,))
    missed = tracing.trace(ONLY, layer, model)
    assert missed.no_rule == (WITHOUT,)


OF_LOAD = "valid_from = (SELECT MAX(day) FROM load)"
IN_LOAD = "valid_from IN (SELECT day FROM load)"
OF_PERSON = "valid_from = (SELECT MAX(valid_from) FROM person)"
OF_VISIT = "valid_from = (SELECT MAX(day) FROM visit)"
LOAD = "WITH load AS (SELECT 0 AS day) "
# the rule, and a query with its text over a CTE that has the name of the table of the rule
OVER_A_CTE = {
    "a table no entity describes": (OF_LOAD, f"{LOAD}{ONLY} WHERE {OF_LOAD}"),
    "a CTE around a derived table": (
        OF_LOAD,
        f"{LOAD}SELECT x.n FROM (SELECT COUNT(*) AS n FROM {CUR} WHERE {OF_LOAD}) x",
    ),
    "a CTE inside the subquery": (
        OF_LOAD,
        f"{ONLY} WHERE valid_from = ({LOAD}SELECT MAX(day) FROM load)",
    ),
    "in a list": (IN_LOAD, f"{LOAD}{ONLY} WHERE {IN_LOAD}"),
    "the table of the entity": (
        OF_PERSON,
        "WITH person AS (SELECT 1 AS valid_from) SELECT COUNT(current_person.sk) FROM raw.person "
        f"AS current_person WHERE {OF_PERSON}",
    ),
    "the table of another entity": (
        OF_VISIT,
        f"WITH visit AS (SELECT 1 AS day) {ONLY} WHERE {OF_VISIT}",
    ),
}
OVER_THE_TABLE = {
    "as written": (OF_LOAD, f"{ONLY} WHERE {OF_LOAD}"),
    "beside a CTE of another name": (
        OF_LOAD,
        f"WITH other AS (SELECT 1 AS day) {ONLY} WHERE {OF_LOAD}",
    ),
    "in a list": (IN_LOAD, f"{ONLY} WHERE {IN_LOAD}"),
    "of the entity": (OF_PERSON, f"{ONLY} WHERE {OF_PERSON}"),
    "with its schema, beside a CTE of its name": (
        OF_LOAD,
        f"{LOAD}{ONLY} WHERE {OF_LOAD.replace('load', 'raw.load')}",
    ),
    "of the entity with its schema, beside a CTE of its name": (
        OF_PERSON,
        "WITH person AS (SELECT 1 AS valid_from) SELECT COUNT(current_person.sk) FROM raw.person "
        f"AS current_person WHERE {OF_PERSON.replace('FROM person', 'FROM raw.person')}",
    ),
    "a CTE that the rule holds": (
        "valid_from = (WITH load AS (SELECT 0 AS day) SELECT MAX(day) FROM load)",
        f"{ONLY} WHERE valid_from = ({LOAD}SELECT MAX(day) FROM load)",
    ),
}


def _ruled_by(tmp_path: Path, rule: str) -> Path:
    root = _with_roles(tmp_path, NOW | {"current_row_rule": rule})
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    return root


@pytest.mark.parametrize("name", OVER_A_CTE)
def test_the_rule_over_a_cte_named_as_its_table_is_not_the_rule(tmp_path: Path, name: str) -> None:
    rule, query = OVER_A_CTE[name]
    model = load_model(_ruled_by(tmp_path, rule))
    found = tracing.trace(query, model.layers["visits"], model)
    assert (found.no_rule, found.rule_unverified) == ((), (OTHERWISE,))


@pytest.mark.parametrize("name", OVER_THE_TABLE)
def test_the_rule_over_its_table_stays_the_rule(tmp_path: Path, name: str) -> None:
    rule, query = OVER_THE_TABLE[name]
    model = load_model(_ruled_by(tmp_path, rule))
    found = tracing.trace(query, model.layers["visits"], model)
    assert (found.no_rule, found.rule_unverified) == ((), ())


def test_the_known_limit_a_cte_written_after_the_query_that_names_it(tmp_path: Path) -> None:
    """Engines differ on which table that is, and the trace reads the table."""
    query = (
        f"WITH x AS (SELECT current_person.sk FROM {CUR} WHERE {OF_LOAD}), load AS (SELECT 0 AS "
        "day) SELECT COUNT(x.sk) FROM x"
    )
    model = load_model(_ruled_by(tmp_path, OF_LOAD))
    found = tracing.trace(query, model.layers["visits"], model)
    assert (found.no_rule, found.rule_unverified) == ((), ())


def test_a_cte_named_as_the_table_of_the_rule_does_not_apply_it(tmp_path: Path) -> None:
    model = load_model(_ruled_by(tmp_path, OF_LOAD))
    found = tracing.trace(f"{LOAD}{ONLY}", model.layers["visits"], model)
    assert (found.no_rule, found.rule_unverified) == ((WITHOUT,), ())


@pytest.mark.parametrize("name", IN_RULE)
@pytest.mark.parametrize("role", ["current_person", "person"])
def test_the_table_of_a_rule_is_no_role_where_one_role_would_fit_it(
    tmp_path: Path, name: str, role: str
) -> None:
    """The table inside the rule has the name of the entity. That is a name of the role too: when
    the layer lists the entity once, and when the role is the entity id."""
    rule, written, _ = RULES[name]
    root = _with_roles(tmp_path, NOW | {"role": role, "current_row_rule": rule}, joins=[])
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    model = load_model(root)
    layer = model.layers["visits"]
    query = f"{ONLY} WHERE {written}".replace("current_person", role)
    found = tracing.trace(query, layer, model)
    assert (found.entities, found.no_role) == ((role,), ())
    assert (found.no_rule, found.rule_unverified) == ((), ())


def test_the_table_of_a_rule_does_not_read_the_role_named_as_the_entity(tmp_path: Path) -> None:
    rule, written, _ = RULES["the last day of the table"]
    items = (NOW | {"current_row_rule": rule}, EVERY | {"role": "person"})
    root = _with_roles(tmp_path, *items, joins=[])
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    model = load_model(root)
    found = tracing.trace(f"{ONLY} WHERE {written}", model.layers["visits"], model)
    assert (found.entities, found.unknown_tables) == (("current_person",), 0)
    assert (found.no_role, found.no_rule, found.rule_unverified) == ((), (), ())


ENDED = "current_person.meta.ended"
SINCE = "current_person.meta.since"
NESTED: dict[str, tuple[str, dict[str, str]]] = {
    # the rule of the entity, on a nested field -> references, and what the trace says of each
    "by its path": (
        "meta.ended IS NULL",
        {
            f"{ONLY} WHERE {ENDED} IS NULL": "",
            f"{ONLY} WHERE Meta.Ended IS NULL": "",
            f"SELECT SUM(visit.amount) FROM visit JOIN {CUR} ON {SAME_PERSON} "
            f"AND {ENDED} IS NULL": "",
            f"{ONLY} WHERE NOT {ENDED} IS NOT NULL": OTHERWISE,
            f"SELECT COUNT(x.sk) FROM (SELECT * FROM {CUR}) x WHERE x.meta.ended IS NULL": (
                OTHERWISE
            ),
            f"{ONLY} LEFT JOIN visit ON {SAME_PERSON} AND {ENDED} IS NULL": KEPT,
            # another field of the same record: known by its column alone
            f"{ONLY} WHERE current_person.meta.since = 1": OTHERWISE,
            f"{ONLY} WHERE current_person.state = 'TX'": WITHOUT,
            f"SELECT {ENDED} FROM {CUR}": WITHOUT,
        },
    ),
    "with the entity id": ("person.meta.ended IS NULL", {f"{ONLY} WHERE {ENDED} IS NULL": ""}),
    "with the name of the table": (
        "dim_person.meta.ended IS NULL",
        {f"{ONLY} WHERE {ENDED} IS NULL": ""},
    ),
    "with the name of the table and its schema": (
        "dwh.dim_person.meta.ended IS NULL",
        {f"{ONLY} WHERE {ENDED} IS NULL": ""},
    ),
    "a truth value": (
        "meta.is_open",
        {f"{ONLY} WHERE current_person.meta.is_open": "", ONLY: WITHOUT},
    ),
    "four names deep": (
        "person.meta.a.b.ended IS NULL",
        {f"{ONLY} WHERE current_person.meta.a.b.ended IS NULL": ""},
    ),
    "in a subquery": (
        "meta.since = (SELECT MAX(meta.since) FROM person)",
        {
            f"{ONLY} WHERE {SINCE} = (SELECT MAX(p.meta.since) FROM person p)": "",
            f"{ONLY} WHERE {SINCE} = (SELECT MAX(person.meta.since) FROM person)": "",
            f"{ONLY} WHERE {SINCE} = (SELECT MAX(meta.since) FROM dwh.dim_person)": "",
        },
    ),
    "in a subquery of the same person": (
        "meta.since = (SELECT MAX(p.meta.since) FROM person p WHERE p.meta.id = person.meta.id)",
        {
            f"{ONLY} WHERE {SINCE} = (SELECT MAX(q.meta.since) FROM person q "
            "WHERE q.meta.id = current_person.meta.id)": "",
        },
    ),
}


@pytest.mark.parametrize("name", NESTED)
def test_a_rule_on_a_nested_field(tmp_path: Path, name: str) -> None:
    rule, queries = NESTED[name]
    root = _with_roles(tmp_path)

    def nest(entity: dict[str, Any]) -> None:
        plain = entity["fields"][-1]
        entity["fields"] += [{**plain, "name": "meta", "type": "STRUCT"}]
        entity["fields"] += [
            {**plain, "name": name, "path": f"meta.{name}"}
            for name in ("ended", "since", "is_open")
        ]
        entity["keys"]["current_row_rule"] = rule
        entity["physical_name"] = "dwh.dim_person"

    _change(root, PERSON, nest)
    _change(root, LAYER, lambda d: d["entities"][2].update(current_row_rule=rule))
    model = load_model(root)
    for query, said in queries.items():
        found = tracing.trace(query, model.layers["visits"], model)
        assert found.no_role == (), query
        assert (*found.no_rule, *found.rule_unverified) == ((said,) if said else ()), query


def test_a_role_with_the_name_of_the_record_that_holds_the_field(tmp_path: Path) -> None:
    """``meta.ended`` is a field of the record, and may be read as one of the table ``meta``."""
    rule = "meta.ended IS NULL"
    root = _with_roles(tmp_path, NOW | {"role": "meta", "current_row_rule": rule}, joins=[])

    def nest(entity: dict[str, Any]) -> None:
        plain = entity["fields"][-1]
        entity["fields"] += [{**plain, "name": "meta", "type": "STRUCT"}]
        entity["fields"] += [{**plain, "name": "ended", "path": "meta.ended"}]
        entity["keys"]["current_row_rule"] = rule

    _change(root, PERSON, nest)
    model = load_model(root)
    said = []
    for where in ("meta.meta.ended IS NULL", rule, "meta['ended'] IS NULL", "meta.state = 'TX'"):
        query = f"SELECT COUNT(*) FROM person AS meta WHERE {where}"
        found = tracing.trace(query, model.layers["visits"], model)
        said.append([w.replace("meta:", "current_person:") for w in found.no_rule])
        said[-1] += [w.replace("meta:", "current_person:") for w in found.rule_unverified]
    assert said == [[], [OTHERWISE], [OTHERWISE], [WITHOUT]]


def test_a_field_that_only_a_subquery_of_the_rule_reads_is_none_of_the_rule(
    tmp_path: Path,
) -> None:
    rule = "valid_from = (SELECT MAX(p.sk) FROM person p)"
    root = _with_roles(tmp_path)
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    _change(root, LAYER, lambda d: d["entities"][2].update(current_row_rule=rule))
    model = load_model(root)
    for field, said in (("sk", [WITHOUT]), ("valid_from", [])):
        found = tracing.trace(
            f"{ONLY} WHERE current_person.{field} = 1", model.layers["visits"], model
        )
        assert list(found.no_rule) == said


def test_a_rule_that_names_a_table_two_entities_describe(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    rule = "dim_person.valid_to IS NULL"
    _change(root, PERSON, lambda d: d.update(physical_name="dwh.dim_person"))
    _change(
        root, "physical/entities/clinic.yaml", lambda d: d.update(physical_name="dwh.dim_person")
    )
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    _change(root, LAYER, lambda d: d["entities"][2].update(current_row_rule=rule))
    model = load_model(root)
    found = tracing.trace(f"{ONLY} WHERE {OPEN}", model.layers["visits"], model)
    assert (found.no_role, found.no_rule, found.rule_unverified) == ((), (), ())


def test_the_rule_beside_a_table_in_brackets_that_has_no_alias(tmp_path: Path) -> None:
    """A role may be the id of its own entity, so its table needs no alias."""
    rule, *_ = RULES["the last day of the person"]
    root = _with_roles(tmp_path, NOW | {"role": "person", "current_row_rule": rule}, joins=[])
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    model = load_model(root)
    query = (
        f"SELECT COUNT(person.sk) FROM visit JOIN (clinic JOIN person ON 1 = 1) ON person.{rule}"
    )
    found = tracing.trace(query, model.layers["visits"], model)
    assert (found.entities, found.outside_layer) == (("person", "visit"), ("clinic",))
    assert (found.no_role, found.no_rule, found.rule_unverified) == ((), (), ())


def test_the_table_of_a_rule_goes_by_the_entity_id_and_by_its_own_name(tmp_path: Path) -> None:
    """A rule is text of the platform, so it may name the table as the warehouse does."""
    root = _with_roles(tmp_path)
    _change(root, PERSON, lambda d: d.update(physical_name="dwh.dim_person"))
    last = "valid_from = (SELECT MAX(valid_from) FROM {})"
    for in_rule, in_query in (("dwh.dim_person", "person"), ("person", "dwh.dim_person")):
        rule = last.format(in_rule)
        _change(root, PERSON, lambda d, rule=rule: d["keys"].update(current_row_rule=rule))
        _change(root, LAYER, lambda d, rule=rule: d["entities"][2].update(current_row_rule=rule))
        model = load_model(root)
        query = f"{ONLY} WHERE current_person.{last.format(in_query)}"
        found = tracing.trace(query, model.layers["visits"], model)
        assert (found.no_role, found.no_rule, found.rule_unverified) == ((), (), ())


def test_the_subquery_of_a_rule_at_another_place_is_a_question_of_its_own(tmp_path: Path) -> None:
    rule, written, _ = RULES["the last day of the table"]
    root = _with_roles(tmp_path)
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    _change(root, LAYER, lambda d: d["entities"][2].update(current_row_rule=rule))
    model = load_model(root)
    layer = model.layers["visits"]
    last = "(SELECT MAX(valid_from) FROM person)"
    assert last in written
    for query in (
        f"SELECT visit.id, {last} FROM visit",
        f"SELECT {last}, current_person.valid_from FROM person AS current_person WHERE {written}",
        f"SELECT COUNT(visit.id) FROM visit WHERE visit.day > {last}",
        f"{ONLY} WHERE {written} AND current_person.sk < {last}",
        f"{ONLY} WHERE {written} AND current_person.valid_from > {last.replace('MAX', 'MIN')}",
    ):
        found = tracing.trace(query, layer, model)
        assert found.no_role == (NAMELESS,), query
    named = last.replace("person)", "person AS current_person)")
    found = tracing.trace(f"SELECT visit.id, {named} FROM visit", layer, model)
    assert (found.no_role, found.no_rule) == ((), (WITHOUT,))


def test_the_table_of_a_rule_on_the_rows_of_a_derived_table(tmp_path: Path) -> None:
    rule, *_ = RULES["the last day of the person"]
    root = _with_roles(tmp_path)
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    _change(root, LAYER, lambda d: d["entities"][2].update(current_row_rule=rule))
    model = load_model(root)
    last = rule.replace("person.person_id", "d.person_id")
    rows = f"(SELECT * FROM {CUR}) AS d"
    for query in (
        f"SELECT COUNT(*) FROM {rows} WHERE d.{last}",
        f"SELECT COUNT(*) FROM visit JOIN (clinic JOIN {rows} ON 1 = 1) ON d.{last}",
    ):
        found = tracing.trace(query, model.layers["visits"], model)
        assert (found.no_role, found.no_rule) == ((), ()), query


def test_a_rule_that_reads_another_entity_reads_it_in_no_role(tmp_path: Path) -> None:
    rule = "valid_from >= (SELECT MIN(p.valid_from) FROM person p)"
    root = _with_roles(tmp_path)
    clinic = {"entity": "clinic", "current_row_rule": rule}
    path = "physical/entities/clinic.yaml"
    _change(root, path, lambda d: d["keys"].update(current_row_rule=rule))
    _change(root, LAYER, lambda d: d["entities"].append(clinic))
    model = load_model(root)
    query = f"SELECT COUNT(clinic.name) FROM clinic WHERE clinic.{rule}"
    for text, nameless in (
        (query, ()),
        (query.replace("valid_from >=", "valid_to >="), (NAMELESS,)),
    ):
        found = tracing.trace(text, model.layers["visits"], model)
        assert found.no_role == nameless, text


def test_a_role_in_a_part_that_is_not_followed_is_named(read: tuple[Layer, Model]) -> None:
    where = "it is named in a part of the reference the trace does not follow"
    found = tracing.trace(f"({ONLY})", *read)
    assert (found.no_rule, found.rule_unverified) == ((), (f"current_person: {where}",))
    assert found.unverified == ()  # the table is not read as the role a join picks
    picked = tracing.trace("(SELECT COUNT(*) FROM person AS person_at_visit)", *read)
    assert picked.rule_unverified == ()
    says = "the reference names person_at_visit in a part the trace does not follow"
    assert picked.unverified == (f"visit.to-version: {says}",)
    # a role that needs no rule is not asked about
    every = tracing.trace(f"({ASKS['versions-kept']})", *read)
    assert every.rule_unverified == ()


def test_a_rule_that_reads_no_field_or_does_not_parse_is_not_judged(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    for rule, why in (("1 = 1", OTHERWISE), ("valid_to IS (", "cannot read its current-row rule")):
        _change(root, PERSON, lambda d, rule=rule: d["keys"].update(current_row_rule=rule))
        _change(root, LAYER, lambda d, rule=rule: d["entities"][2].update(current_row_rule=rule))
        model = load_model(root)
        (said,) = tracing.trace(ONLY, model.layers["visits"], model).rule_unverified
        assert why in said


@pytest.mark.parametrize(
    "query", ["SELECT COUNT( FROM person", "DELETE FROM person", f"SELECT 1 FROM {CUR}, {CUR}"]
)
def test_a_reference_the_trace_cannot_read_is_not_judged(
    read: tuple[Layer, Model], query: str
) -> None:
    found = tracing.trace(query, *read)
    why = "the trace cannot read the reference, so it does not know whether it is read"
    if query.startswith("DELETE"):
        assert found.no_role == (NAMELESS,)
    else:
        assert found.rule_unverified == (f"current_person: {why}",)


# --- the other checks of a reference, by role -----------------------------------------------------


def test_the_join_that_picks_is_asked_of_its_role_alone(read: tuple[Layer, Model]) -> None:
    alone = "SELECT COUNT(person_at_visit.sk) FROM person AS person_at_visit"
    found = tracing.trace(alone, *read)
    assert found.unpicked == ("visit.to-version: person_at_visit is read, and visit is not",)
    # another role of the entity, over the same table, asks for no join
    for query in (ASKS["versions-kept"], ASKS["persons-now"], ASKS["by-state-now"]):
        other = tracing.trace(query, *read)
        assert (other.unpicked, other.unverified) == ((), ())
    beside = ASKS["by-state-now"].replace("GROUP BY", "AND 1 IN (" + alone + ") GROUP BY")
    beside = beside.replace("AND 1 IN", "WHERE 1 IN")
    assert tracing.trace(beside, *read).joins_as_declared == ("visit.to-current",)


def test_the_join_that_picks_comes_from_its_role_alone(tmp_path: Path) -> None:
    """Another role of the entity the join comes from is read here, and it picks nothing."""
    then = {"entity": "clinic", "role": "clinic_then", "rows": "picked_by_join"}
    then |= {"current_row_rule": None}
    join = {"join": "person.to-clinic", "from": "current_person", "to": "clinic_then"}
    root = _with_roles(tmp_path, NOW, EVERY, then, joins=[join])
    on = (
        "person.sk = clinic.clinic_id AND person.valid_from >= clinic.valid_from "
        "AND (clinic.valid_to IS NULL OR person.valid_from < clinic.valid_to)"
    )
    link = _link("to-clinic", "clinic", on, "many_to_one")
    _change(root, PERSON, lambda d: d.update(relationships=[link]))
    model = load_model(root)
    query = "SELECT COUNT(clinic_then.name) FROM clinic AS clinic_then, person AS person_version"
    found = tracing.trace(query, model.layers["visits"], model)
    missed = "current_person.to-clinic: clinic_then is read, and current_person is not"
    assert (found.unpicked, found.unverified) == ((missed,), ())


def test_a_join_counts_for_the_role_it_reaches(read: tuple[Layer, Model]) -> None:
    """The condition of one join on the table of the other role is neither join."""
    crossed = ON_AT.replace("person_at_visit.", "person_version.")
    query = f"SELECT SUM(visit.amount) FROM visit JOIN person AS person_version ON {crossed}"
    found = tracing.trace(query, *read)
    assert (found.joins_as_declared, found.joins_otherwise) == ((), ())
    both = tracing.trace(ASKS["of-persons-who-moved"], *read)
    assert both.joins_as_declared == ("visit.to-current", "visit.to-version")
    assert both.concepts == ("state-at-visit", "state-now")


def test_a_measure_a_join_repeats_is_named_by_role(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    count = _measure("rows-now", "current_person.sk", "sum", "sk")
    _change(root, LAYER, lambda d: d["measures"].append(count))
    model = load_model(root)
    query = f"SELECT SUM(current_person.sk) FROM {CUR} JOIN visit ON {ON_NOW}"
    (said,) = tracing.trace(query, model.layers["visits"], model).repeated
    assert said == "rows-now over visit.to-current"


def test_a_key_that_repeats_by_the_join_to_one_role_repeats_in_each(tmp_path: Path) -> None:
    """D-056: a visit meets more than one row of its person, so ``person_id`` keeps no query to
    one row of the entity, whatever role it reads."""
    clinics = {"entity": "clinic", "current_row_rule": None}
    joins = [
        {"join": "visit.to-any", "to": "person_version"},
        {"join": "person.to-clinic", "from": "current_person"},
    ]
    root = _with_roles(tmp_path, NOW, EVERY, clinics, joins=joins)
    stated = {"repeated_rows": 1, "reason": "A person has a row for each address."}
    link = _link("to-any", "person", "visit.person_id = person.person_id", "many_to_one", stated)
    _change(root, VISIT, lambda d: d["relationships"].append(link))
    link = _link("to-clinic", "clinic", "person.sk = clinic.clinic_id", "many_to_one")
    _change(root, PERSON, lambda d: d.update(relationships=[link]))
    _change(root, PERSON, lambda d: d["keys"].update(unique=[["person_id"]]))
    count = _measure("clinics", "clinic.clinic_id", "sum", "clinic_id")
    _change(root, LAYER, lambda d: d["measures"].append(count))
    query = (
        f"SELECT SUM(clinic.clinic_id) FROM {CUR} JOIN clinic ON current_person.sk = "
        f"clinic.clinic_id WHERE {OPEN} GROUP BY current_person.person_id"
    )
    model = load_model(root)
    found = tracing.trace(query, model.layers["visits"], model)
    assert found.repeated == ("clinics over current_person.to-clinic",)
    _change(root, VISIT, lambda d: d["relationships"][-1].pop("expected"))
    model = load_model(root)
    assert tracing.trace(query, model.layers["visits"], model).repeated == ()


def test_a_join_to_a_role_nothing_reads_may_drop_rows(read: tuple[Layer, Model]) -> None:
    query = f"SELECT SUM(visit.amount) FROM visit JOIN {CUR} ON {ON_NOW}"
    (said,) = tracing.trace(query, *read).dropped
    assert "current_person" in said


def test_a_reference_of_the_layer_to_a_name_is_not_one_to_part_of_it(tmp_path: Path) -> None:
    """A measure over ``person_at_visit`` names no field of ``visit``, though the text
    ``visit.`` stands in it."""
    root = _with_roles(tmp_path)
    model = load_model(root)
    layer = model.layers["visits"]
    assert not any("state-at-visit" in n for n in tracing.references(layer, "entity", "visit"))
    named = tracing.references(layer, "entity", "person_at_visit")
    assert any("state-at-visit" in n for n in named)


def test_a_rollup_is_a_reference_to_each_role_of_its_hierarchy(tmp_path: Path) -> None:
    """``rollups`` names a relationship by its key, and the layer reads its source in a role."""
    joins = [{"join": "person.to-clinic", "from": "current_person"}]
    clinics = {"entity": "clinic", "current_row_rule": None}
    root = _with_roles(tmp_path, NOW, EVERY, clinics, joins=joins)
    link = _link("to-clinic", "clinic", "person.sk = clinic.clinic_id", "many_to_one")
    _change(root, PERSON, lambda d: d.update(relationships=[link]))
    rollup = {"hierarchy": "person.to-clinic", "field": "sk"}
    _change(root, LAYER, lambda d: d["measures"][1].update(rollups=[rollup]))
    model = load_model(root)
    found = tracing.coverage(model.layers["visits"], model, [])
    named = {(e.kind, e.id): e.references for e in found.elements}
    of_the_source = "rollup of measure persons (person.to-clinic)"
    assert of_the_source in named["entity", "current_person"]
    assert of_the_source in named["entity", "person_version"]
    assert of_the_source not in named["entity", "clinic"]
    assert named["join", "current_person.to-clinic"] == ("rollup of measure persons",)


# --- the run and what it says ---------------------------------------------------------------------


def test_the_run_calls_such_items_errors_and_names_the_others(tmp_path: Path, url: str) -> None:
    root = _with_roles(tmp_path)
    _item(root, "nameless", NO_NAME["no alias"])
    _item(root, "ruleless", MISSING["alone"])
    _item(root, "other-form", OTHER["another text of the rule"])
    compile_ = root / "consumers" / "visits" / "compile.py"
    asks: dict[str, Any] = {
        **ASKS,
        "nameless": NO_NAME["no alias"],
        "ruleless": MISSING["alone"],
        "other-form": OTHER["another text of the rule"],
    }
    compile_.write_text(f"def compile(request, layer):\n    return {asks!r}[request['asks']]\n")
    result = _run(root, url)
    found = {i.id: (i.outcome, i.detail) for i in result.items if i.id not in ASKS}
    assert found["nameless"] == (
        "error",
        f"the reference does not say in which role it reads: {NAMELESS}",
    )
    assert found["ruleless"] == (
        "error",
        f"the reference misses the rule that picks its rows: {WITHOUT}",
    )
    assert found["other-form"][0] == "pass"
    # by-state-of-the-day and of-persons-who-moved read the role that a join picks
    picked = harness.PickedReads({"person_at_visit": "visit.to-version"}, 2, {}, {})
    assert result.picked == picked
    said = _cli("equivalence", "run", "--root", str(root), "--layer", "visits", code=1)
    assert "unverified (D-063): other-form; the trace cannot tell" in said
    text = (root / "generated" / "equivalence-visits.md").read_text(encoding="utf-8")
    section = text.split("## Roles the layer reads an entity in (D-063)\n")[1].split("\n## ")[0]
    assert f"current-row rule: current_person by {RULE}." in section
    assert "References that name no role: 1; without the rule: 1; unverified: 1" in section
    assert f"| nameless | no role | {NAMELESS} |" in section
    assert f"| ruleless | without the rule | {WITHOUT} |" in section
    assert f"| other-form | unverified | {OTHERWISE} |" in section


@pytest.mark.parametrize("form", ["nested", "cte"])
def test_the_run_passes_such_a_reference_and_names_it(tmp_path: Path, url: str, form: str) -> None:
    """A row that the rule leaves out, or a table that is not the one of the rule: the answers
    agree, and the item is named wherever an unverified one is."""
    if form == "nested":
        root, why = _with_roles(tmp_path), KEPT
        query = f"{LEFT_TO_IT} AND {NESTED_BESIDE['to the outer query']}"
    else:
        root, why = _ruled_by(tmp_path, OF_LOAD), OTHERWISE
        query = OVER_A_CTE["a table no entity describes"][1]
        with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
            conn.executescript("CREATE TABLE load (day INTEGER); INSERT INTO load VALUES (30);")
    for old in (root / "semantic/visits/corpus").iterdir():
        old.unlink()
    _item(root, "asked", query)
    compile_ = root / "consumers" / "visits" / "compile.py"
    compile_.write_text(f"def compile(request, layer):\n    return {query!r}\n")
    result = _run(root, url)
    assert [(i.id, i.outcome, i.detail) for i in result.items] == [("asked", "pass", "1 vs 1 rows")]
    assert result.roles is not None
    assert (result.roles.missing, result.roles.unverified) == ({}, {"asked": (why,)})
    said = _cli("equivalence", "run", "--root", str(root), "--layer", "visits")
    assert "unverified (D-063): asked; the trace cannot tell" in said
    text = (root / "generated" / "equivalence-visits.md").read_text(encoding="utf-8")
    assert f"| asked | unverified | {why} |" in text


def test_a_layer_without_roles_has_no_such_section(tmp_path: Path) -> None:
    root = _with_roles(tmp_path, {k: v for k, v in NOW.items() if k != "role"}, joins=[])
    model = load_model(root)
    layer = model.layers["visits"]
    traced = {"a": tracing.trace("SELECT COUNT(person.sk) FROM person", layer, model)}
    assert harness.role_reads(layer, traced) is None


def test_the_role_is_named_before_the_other_errors_of_a_reference() -> None:
    item = CorpusItem(id="asked", request={}, reference="SELECT 1", mode="same_rows")
    every: dict[str, Any] = {k: (k,) for k in ("no_role", "no_rule", "unpicked", "repeated")}
    for expected in ("no_role", "no_rule", "unpicked", "repeated"):
        said = harness._unsound(item, tracing.Trace(parsed=True, **every))
        assert said is not None and said.detail.endswith(f": {expected}")
        del every[expected]


def test_the_bench_does_not_score_such_an_item(tmp_path: Path, url: str) -> None:
    root = _with_roles(tmp_path)
    _item(root, "nameless", NO_NAME["no alias"])
    model = load_model(root)
    setup = harness.setup(root, model, "visits")
    (item,) = (i for i in setup.items if i.id == "nameless")
    assert NAMELESS in bench._reference(item, setup, model, url, "sqlite")


def test_two_roles_of_two_entities_are_told_apart(tmp_path: Path) -> None:
    """A clinic keeps versions too. Each entity has its roles, and its rule."""
    now = {"entity": "clinic", "role": "clinic_now", "current_row_rule": RULE}
    kept = {"entity": "clinic", "role": "clinic_version", "rows": "all_versions"}
    kept |= {"current_row_rule": None}
    joins = [TO_AT, TO_NOW, {"join": CLINIC, "to": "clinic_now"}]
    model = load_model(_with_roles(tmp_path, AT, NOW, EVERY, now, kept, joins=joins))
    layer = model.layers["visits"]
    query = (
        f"SELECT clinic_now.name, SUM(visit.amount) FROM visit LEFT JOIN {CUR} ON {ON_NOW} LEFT "
        "JOIN clinic AS clinic_now ON visit.clinic_id = clinic_now.clinic_id{} "
        "GROUP BY clinic_now.name"
    )
    right = tracing.trace(query.format(" AND clinic_now.valid_to IS NULL"), layer, model)
    assert (right.no_role, right.no_rule, right.rule_unverified) == ((), (), ())
    assert right.joins_as_declared == ("visit.to-clinic", "visit.to-current")
    wrong = tracing.trace(query.format(""), layer, model)
    assert [w.split(":")[0] for w in wrong.no_rule] == ["clinic_now"]
    neither = tracing.trace("SELECT COUNT(*) FROM clinic, person", layer, model)
    assert [w.split(":")[0] for w in neither.no_role] == ["clinic", "person"]
