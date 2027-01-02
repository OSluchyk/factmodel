"""How a reference reads an entity that the layer reads in roles (D-063, items 9 and 10).

The model is the one of ``tests/gate/test_roles_of_an_entity.py``: ``person_at_visit`` picked by
the join from a visit, ``current_person`` read by the rule ``valid_to IS NULL``, and
``person_version``, every version. A role is the alias of its table. Each form of a query below
says what a reader of the SQL can tell: which role a table is, and whether the rule of
``current_person`` leaves the closed versions out.
"""

import re
import sqlite3
from collections.abc import Iterator
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import pytest
from sqlglot.tokens import Tokenizer

from factmodel import bench
from factmodel.equivalence import by_role, harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import CorpusItem
from factmodel.model.loader import Model, inspect_model, load_model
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
EVERY_AS = "person AS person_version"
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
    "the rule in a longer text": (
        f"{ONLY} WHERE COALESCE(current_person.valid_to, 1) = 1 AND {OPEN} IS TRUE"
    ),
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


# --- a comment is no part of a condition ----------------------------------------------------------


def _bare(query: str) -> str:
    """A query without its comments, none of which stands in a string here."""
    return re.sub(r"/\*.*?\*/ ?|--.*", "", query)


def _gaps(text: str) -> Iterator[str]:
    """A text with a comment of each form after each of its words and signs. ``GROUP BY`` is one
    token of the parser and two words."""
    ends = [token.end + 1 for token in Tokenizer().tokenize(text)]
    ends += [at.start() for at in re.finditer(r" (?=BY\b)", text)]
    for end in ends:
        for comment in (" /* why */ ", " -- why\n"):
            yield text[:end] + comment + text[end:]


COUNTED = f"SELECT COUNT(*) FROM {CUR}"
COMMENTED = {
    "after the rule": f"{COUNTED} WHERE {OPEN} -- the open version",
    "after the rule, in a block": f"{COUNTED} WHERE {OPEN} /* the open version */",
    "in the rule": f"{COUNTED} WHERE current_person.valid_to /* open */ IS NULL",
    "before AND": f"{COUNTED} WHERE {OPEN} /* open */ AND current_person.sk > 0",
    "in brackets": f"{COUNTED} WHERE ({OPEN} /* open */)",
    "in ON": f"SELECT COUNT(*) FROM visit JOIN {CUR} ON {SAME_PERSON} AND {OPEN} -- open",
}
BY_STATE = (
    f"SELECT current_person.state, SUM(visit.amount) FROM visit LEFT JOIN {CUR} "
    f"ON {SAME_PERSON} AND {OPEN} /* open */ GROUP BY current_person.state"
)
LOSES = f"SELECT COUNT(visit.id) FROM visit JOIN {CUR} ON {SAME_PERSON} AND {OPEN} /* open */"
MAY_DROP = "visit.to-current: rows of visit without a row of current_person are not measured"
FROM_THE_DAY = "visit.day >= /* c */ person_at_visit.valid_from"
OF_THE_DAY = ASKS["by-state-of-the-day"].replace(_bare(FROM_THE_DAY), FROM_THE_DAY)
AT_THE_END = ASKS["by-state-of-the-day"].replace(" GROUP BY", " /* c */ GROUP BY")


def _with_rule(tmp_path: Path, rule: str) -> tuple[Layer, Model]:
    root = _with_roles(tmp_path)
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    _change(root, LAYER, lambda d: d["entities"][2].update(current_row_rule=rule))
    model = load_model(root)
    return model.layers["visits"], model


@pytest.mark.parametrize("name", COMMENTED)
def test_a_rule_with_a_comment_is_applied(read: tuple[Layer, Model], name: str) -> None:
    found = tracing.trace(COMMENTED[name], *read)
    assert found.entities[0] == "current_person"
    assert (found.no_rule, found.rule_unverified) == ((), ())


@pytest.mark.parametrize("comment", ["/* the open version */", "-- the open version"])
def test_a_comment_in_the_rule_of_the_model_changes_nothing(tmp_path: Path, comment: str) -> None:
    read = _with_rule(tmp_path, f"{RULE} {comment}")
    found = tracing.trace(f"{ONLY} WHERE {OPEN}", *read)
    assert (found.no_rule, found.rule_unverified) == ((), ())
    assert tracing.trace(ONLY, *read).no_rule == (WITHOUT,)


def test_a_join_with_a_comment_in_the_reference_is_as_declared(read: tuple[Layer, Model]) -> None:
    found = tracing.trace(BY_STATE, *read)
    assert (found.joins_as_declared, found.joins_otherwise) == (("visit.to-current",), ())
    assert found.rule_unverified == ()


def test_a_comment_hides_no_join_that_may_drop_rows(read: tuple[Layer, Model]) -> None:
    for query in (LOSES, _bare(LOSES), f"{_bare(LOSES)}; -- open"):
        found = tracing.trace(query, *read)
        assert found.dropped == (MAY_DROP,)
        assert (found.joins_as_declared, found.rule_unverified) == (("visit.to-current",), ())


def test_a_picking_join_with_a_comment_is_as_declared(read: tuple[Layer, Model]) -> None:
    for query in (OF_THE_DAY, _bare(OF_THE_DAY)):
        found = tracing.trace(query, *read)
        assert (found.unverified, found.dropped) == ((), ())
        assert found.joins_as_declared == ("visit.to-version",)


def test_a_join_with_a_comment_in_the_model_is_as_declared(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)

    def comment(entity: dict[str, Any]) -> None:
        (link,) = (r for r in entity["relationships"] if r["key"] == "to-current")
        link["join"] += " /* the open version */"

    _change(root, VISIT, comment)
    model = load_model(root)
    found = tracing.trace(_bare(BY_STATE), model.layers["visits"], model)
    assert (found.joins_as_declared, found.joins_otherwise) == (("visit.to-current",), ())
    assert found.rule_unverified == ()


@pytest.mark.parametrize(
    "query",
    [
        *COMMENTED.values(),
        *(BY_STATE, LOSES, OF_THE_DAY, AT_THE_END, ASKS["of-persons-who-moved"]),
        *(f"{LOSES};", f"{COUNTED};", f"{ONLY} WHERE current_person.state = '-- a /* b */';"),
    ],
)
def test_no_place_of_a_comment_changes_the_trace(read: tuple[Layer, Model], query: str) -> None:
    bare = query if "'" in query else _bare(query)
    expected = asdict(tracing.trace(bare, *read))
    assert asdict(tracing.trace(query, *read)) == expected
    for written in _gaps(bare):
        assert asdict(tracing.trace(written, *read)) == expected, written


def test_no_place_of_a_comment_in_the_rule_of_the_model_changes_the_trace(
    read: tuple[Layer, Model],
) -> None:
    layer, model = read
    queries = [ONLY, *(_bare(q) for q in (*COMMENTED.values(), BY_STATE, LOSES))]
    expected = [asdict(tracing.trace(q, layer, model)) for q in queries]
    for written in (*_gaps(RULE), *_gaps(f"{RULE};")):
        items = [
            i.model_copy(update={"current_row_rule": written}) if i.role == "current_person" else i
            for i in layer.entities
        ]
        ruled = layer.model_copy(update={"entities": items})
        assert [asdict(tracing.trace(q, ruled, model)) for q in queries] == expected, written


def test_a_comment_in_a_subquery_of_the_rule_changes_nothing(tmp_path: Path) -> None:
    """Of a rule with two conditions, a query and words that the parser reads as one."""
    rule = (
        "state <> 'x' AND valid_from = (SELECT MAX(p.valid_from) FROM person p "
        "WHERE p.person_id = person.person_id GROUP BY p.person_id);"
    )
    layer, model = _with_rule(tmp_path, rule)
    written = rule.rstrip(";").replace("person.person_id", "current_person.person_id")
    query = f"{ONLY} WHERE current_person.{written.replace('AND ', 'AND current_person.')}"
    expected = asdict(tracing.trace(query, layer, model))
    assert not expected["no_role"] and not expected["rule_unverified"]
    for commented in _gaps(rule):
        items = [
            i.model_copy(update={"current_row_rule": commented})
            if i.role == "current_person"
            else i
            for i in layer.entities
        ]
        ruled = layer.model_copy(update={"entities": items})
        assert asdict(tracing.trace(query, ruled, model)) == expected, commented


@pytest.mark.parametrize("key", ["to-version", "to-current"])
def test_no_place_of_a_comment_in_a_join_of_the_model_changes_the_trace(
    read: tuple[Layer, Model], key: str
) -> None:
    layer, model = read
    queries = [_bare(q) for q in (LOSES, BY_STATE, OF_THE_DAY)]
    expected = [asdict(tracing.trace(q, layer, model)) for q in queries]
    visit = model.entities["visit"]
    join = next(r.join for r in visit.relationships if r.key == key)
    assert isinstance(join, str)
    for written in (*_gaps(join), *_gaps(f"{join};")):
        links = [
            r.model_copy(update={"join": written}) if r.key == key else r
            for r in visit.relationships
        ]
        other = visit.model_copy(update={"relationships": links})
        changed = replace(model, entities={**model.entities, "visit": other})
        assert [asdict(tracing.trace(q, layer, changed)) for q in queries] == expected, written


def test_a_comment_changes_nothing_for_an_entity_with_no_role(tmp_path: Path) -> None:
    """Its rule is asked too (D-075), in the reference and in the layer."""
    root = _with_roles(tmp_path, {k: v for k, v in NOW.items() if k != "role"}, joins=[])
    model = load_model(root)
    layer = model.layers["visits"]
    applied, missed = f"SELECT COUNT(*) FROM person WHERE {RULE}", "SELECT COUNT(*) FROM person"
    for query in (applied, missed):
        expected = asdict(tracing.trace(query, layer, model))
        assert bool(expected["entity_no_rule"]) is (query == missed)
        assert expected["entity_rule_unverified"] == ()
        for written in (*_gaps(query), *_gaps(f"{query};")):
            assert asdict(tracing.trace(written, layer, model)) == expected, written
        for rule in _gaps(f"{RULE};"):
            items = [
                i.model_copy(update={"current_row_rule": rule}) if i.entity == "person" else i
                for i in layer.entities
            ]
            ruled = layer.model_copy(update={"entities": items})
            assert asdict(tracing.trace(query, ruled, model)) == expected, rule


def test_a_concept_and_a_measure_with_a_comment_are_used(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    big = {"id": "big", "meaning": "A big visit.", "predicate": "visit.amount > 5"}
    _change(root, LAYER, lambda d: d["concepts"].append(big))
    model = load_model(root)
    layer = model.layers["visits"]
    query = "SELECT SUM(visit.amount) FROM visit WHERE visit.amount > 5"
    expected = asdict(tracing.trace(query, layer, model))
    assert "big" in expected["concepts"] and "amount" in expected["measures_weak"]
    for comment in (" -- why", "; -- why", " /* why */"):
        assert asdict(tracing.trace(query + comment, layer, model)) == expected
        concepts = [
            c.model_copy(update={"predicate": c.predicate + comment}) if c.predicate else c
            for c in layer.concepts or []
        ]
        measures = [
            m.model_copy(update={"expression": m.expression + comment})
            for m in layer.measures or []
        ]
        commented = layer.model_copy(update={"concepts": concepts, "measures": measures})
        assert asdict(tracing.trace(query, commented, model)) == expected


def test_a_comment_in_a_reference_that_does_not_read_is_no_error(
    read: tuple[Layer, Model],
) -> None:
    assert not tracing.trace("SELECT 'a -- b", *read).parsed


def test_a_measure_with_a_comment_in_its_window_is_used(tmp_path: Path) -> None:
    query = "SELECT SUM(visit.amount) OVER (PARTITION BY visit.day) FROM visit"
    model = load_model(_with_roles(tmp_path))
    layer = model.layers["visits"]
    for comment in ("", "/* why */", "-- why\n"):
        text = f"SUM(visit.amount) OVER (PARTITION {comment} BY visit.day)"
        measures = [m.model_copy(update={"expression": text}) for m in layer.measures or []]
        found = tracing.trace(query, layer.model_copy(update={"measures": measures}), model)
        assert "amount" in found.measures_weak, comment


@pytest.mark.parametrize("rule", ["-- valid_to IS NULL", "/* valid_to IS NULL */"])
def test_a_rule_that_is_a_comment_alone_is_not_read(tmp_path: Path, rule: str) -> None:
    found = tracing.trace(ONLY, *_with_rule(tmp_path, rule))
    assert found.rule_unverified == (f"current_person: {by_role.UNREAD_RULE}",)


@pytest.mark.parametrize(
    ("ours", "far"),
    [
        ("person_version.sk", "person.sk"),
        ("person_version.sk", '"person".sk'),
        ("person_version.sk", '"person"."sk"'),
        ("ABS(person_version.sk)", "ABS(person.sk)"),
        ("(person_version.sk)", "(person.sk)"),
        ("CAST(person_version.sk AS INT)", "CAST(person.sk AS INT)"),
    ],
)
@pytest.mark.parametrize(
    "join",
    [
        "visit.person_sk =  {}",
        "visit.person_sk = /* key */ {}",
        "visit.person_sk =/* key */ {}",
        "visit.person_sk = /* key */{}",
        "visit.person_sk /* key */ = {}",
        "/* key */ visit.person_sk = {}",
        "visit.person_sk = {} /* key */",
        "visit.person_sk = {} -- key",
        "visit.person_sk = {}; -- key",
    ],
)
def test_a_join_that_is_sql_stays_sql_without_its_comment(
    tmp_path: Path, join: str, ours: str, far: str
) -> None:
    """The equality form takes a name as it stands, quotes and all. A join with a quoted name or a
    call is no such form, and does not become one when its comment is gone."""
    to_stored = {"join": "visit.to-stored-version", "to": "person_version"}
    root = _with_roles(tmp_path, EVERY, joins=[to_stored])

    def edit(visit: dict[str, Any]) -> None:
        (link,) = (r for r in visit["relationships"] if r["key"] == "to-stored-version")
        link.update(join=join.format(far))

    _change(root, VISIT, edit)
    result = inspect_model(root)
    assert not [i for i in result.issues if i.file.endswith("visit.yaml")]
    model = result.model
    query = f"SELECT COUNT(visit.id) FROM visit JOIN {EVERY_AS} ON visit.person_sk = {ours}"
    found = tracing.trace(query, model.layers["visits"], model)
    assert (found.joins_as_declared, found.joins_otherwise) == (("visit.to-stored-version",), ())
    why = "rows of visit without a row of person_version are not measured"
    assert found.dropped == (f"visit.to-stored-version: {why}",)


def _stored_version(root: Path, join: str, *shared: str) -> tuple[Layer, Model]:
    """The model with ``join`` to the stored version and the fields ``shared`` at both its ends."""
    to_stored = {"join": "visit.to-stored-version", "to": "person_version"}
    root = _with_roles(root, EVERY, joins=[to_stored])

    def share(entity: dict[str, Any]) -> None:
        first = {**entity["fields"][0], "nullable": True}
        for name in shared:
            path = {"path": name} if "." in name else {}
            entity["fields"].append({**first, "name": name.rpartition(".")[2], **path})
        entity["fields"].append({**first, "name": "state", "path": "sk||person.state"})

    def edit(visit: dict[str, Any]) -> None:
        share(visit)
        (link,) = (r for r in visit["relationships"] if r["key"] == "to-stored-version")
        link.update(join=join)

    _change(root, PERSON, share)
    _change(root, VISIT, edit)
    result = inspect_model(root)
    assert not [i for i in result.issues if i.file.endswith("visit.yaml")]
    return result.model.layers["visits"], result.model


@pytest.mark.parametrize(
    "name", ["pct(90)", "and(90)", "pct(-1)", "stay.pct(90)", "stay(1).pct(90)", "stay[1].pct(90)"]
)
@pytest.mark.parametrize(
    "join",
    [
        "visit.{0} = person.{0} AND visit.person_sk = person.sk",
        "visit.{0} = /* key */ person.{0} AND visit.person_sk = person.sk",
        "visit.{0} = person.{0} /* key */ AND visit.person_sk = person.sk",
        "visit.{0} = person.{0} AND visit.person_sk = person.sk -- key",
        "/* key */ visit.{0} = person.{0} AND visit.person_sk = person.sk",
        "/* key */ visit.{0} = person.{0} AND visit.person_sk = person.sk;",
        "visit.{0} = person.{0} AND visit.person_sk = person.sk; -- key",
        "visit.{0} = person.{0} AND visit.person_sk = person.sk/* key */; -- key",
        "visit.{0} = person.{0} AND visit /* key */ . /* key */ person_sk = person.sk",
        "visit.{0}/* key */=/* key */person.{0}/* key */AND/* key */visit.person_sk = person.sk",
        "visit. /* key */ {0} = person.{0} AND visit.person_sk = person.sk",
        "visit.{0} = person /* key */ .{1} /* key */ ({2}) AND visit.person_sk = person.sk",
        "visit.{1}(/* key */{3}/* key */) = person.{0} AND visit.person_sk = person.sk",
    ],
)
def test_a_field_that_reads_like_a_call_stays_a_field(tmp_path: Path, join: str, name: str) -> None:
    """``pct(90)`` is a field of the model, and the equality form takes it as one. A join with a
    comment is SQL, where the name is a call. That limit is held here: the comment changes what
    such a join means."""
    call, _, number = name[:-1].rpartition("(")
    layer, model = _stored_version(
        tmp_path, join.format(name, call, number, number.replace("-", "- /* b */ ")), name
    )
    said = name if "." in name else f'"{name}"'
    on = f"visit.person_sk = person_version.sk AND visit.{said} = person_version.{said}"
    query = f"SELECT COUNT(visit.id) FROM visit JOIN {EVERY_AS} ON {on}"
    found = tracing.trace(query, layer, model)
    field, call_ = (("visit.to-stored-version",), (), 1), ((), ("visit.to-stored-version",), 0)
    read_as = (found.joins_as_declared, found.joins_otherwise, len(found.dropped))
    assert read_as == (call_ if "/*" in join or "--" in join else field)


SAME = "visit.pct(90) = person.pct(90)"
OWN = "visit.pct(90) = visit.id"
PCT = f"visit.person_sk = person.sk AND {SAME}"
TWO = "visit.person_sk = person.sk || person.state"
TURNED = "person.sk||person.state = visit.person_sk"


def test_an_operator_in_the_name_of_a_field_beside_such_a_name(tmp_path: Path) -> None:
    """``sk::int`` is a field here, which only the equality form can say next to ``pct(90)``."""
    found = []
    for name, comment in (("plain", ""), ("commented", " /* key */ ")):
        join = f"visit.pct(90) = person.pct(90) AND visit.sk{comment}::int = person.sk::int"
        layer, model = _stored_version(tmp_path / name, join, "sk", "pct(90)", "sk::int")
        on = " AND ".join(f'visit."{f}" = person_version."{f}"' for f in ("pct(90)", "sk::int"))
        query = f"SELECT COUNT(visit.id) FROM visit JOIN {EVERY_AS} ON {on}"
        found.append(asdict(tracing.trace(query, layer, model)))
    assert found[0] == found[1]


@pytest.mark.parametrize(
    ("plain", "commented"),
    [
        # with a space before its semicolon the text is no equality form
        (f"{PCT} ;", f"{PCT} ; -- key"),
        (f"{PCT} ;", f"/* key */ {PCT} ;"),
        (f"{PCT} ;", f"{PCT} /* key */;"),
        # two fields, though without its spaces the side is the path of a nested one
        (f"{TWO}", f"{TWO}".replace("||", "/* a */ || /* b */")),
        (f"{TWO} AND {OWN}", f"{TWO} AND {OWN}".replace("||", "/* a */ || /* b */")),
        (f"{TWO}".replace("|| ", "||"), f"{TWO}".replace(" || ", "/* a */ /* b */||")),
        (f"{TWO}".replace("|| ", "||"), f"{TWO}".replace("|| person.", "||person. /* a */ ")),
        (TURNED.replace("||", " || "), f"/* a */ {TURNED}"),
        (f"{TWO}", f"{TWO}".replace(" || ", "/* a */||")),
    ],
)
def test_a_comment_does_not_make_the_equality_form(
    tmp_path: Path, plain: str, commented: str
) -> None:
    same = 'AND visit."pct(90)" = person_version."pct(90)"'
    two = "sk || person_version.state"
    far = (f"sk {same}", two, f'{two} AND visit."pct(90)" = visit.id')
    found = []
    for name, join in (("plain", plain), ("commented", commented)):
        layer, model = _stored_version(tmp_path / name, join, "pct(90)")
        select = f"SELECT COUNT(visit.id) FROM visit JOIN {EVERY_AS} ON visit.person_sk ="
        queries = [f"{select} person_version.{field}" for field in far]
        found.append([asdict(tracing.trace(query, layer, model)) for query in queries])
    assert found[0] == found[1]


TO_STORED = "visit.person_sk = person.sk"
ON_KEY = "visit.person_sk = person_version.sk"
ON_CALL = f"{ON_KEY} AND visit.amount = person.pct(90)"
ON_FIELD = f'{ON_KEY} AND visit.amount = person_version."pct(90)"'
AS_DECLARED = (
    ("visit.to-stored-version",),
    (),
    ("visit.to-stored-version: rows of visit without a row of person_version are not measured",),
)
JOINED_OTHERWISE = ((), ("visit.to-stored-version",), ())
READ_AS_CALL = {ON_CALL: AS_DECLARED, ON_FIELD: JOINED_OTHERWISE}
READ_AS_FIELD = {ON_CALL: JOINED_OTHERWISE, ON_FIELD: AS_DECLARED}
MODEL_JOINS = {
    "no comment": (TO_STORED, {ON_KEY: AS_DECLARED}),
    "block at the end": (f"{TO_STORED} /* key */", {ON_KEY: AS_DECLARED}),
    "line at the end": (f"{TO_STORED} -- key", {ON_KEY: AS_DECLARED}),
    "after =": ("visit.person_sk = /* key */ person.sk", {ON_KEY: AS_DECLARED}),
    "before =": ("visit.person_sk /* key */ = person.sk", {ON_KEY: AS_DECLARED}),
    "at the start": (f"/* key */ {TO_STORED}", {ON_KEY: AS_DECLARED}),
    "block after ;": (f"{TO_STORED}; /* key */", {ON_KEY: AS_DECLARED}),
    "line after ;": (f"{TO_STORED}; -- key", {ON_KEY: AS_DECLARED}),
    "quoted, two spaces": ('visit.person_sk =  "person".sk', {ON_KEY: AS_DECLARED}),
    "quoted, comment": ('visit.person_sk = /* key */ "person".sk', {ON_KEY: AS_DECLARED}),
    "function, comment": (
        "visit.person_sk = /* key */ ABS(person.sk)",
        {"visit.person_sk = ABS(person_version.sk)": AS_DECLARED},
    ),
    "call, no space": (f"{TO_STORED} AND visit.amount =person.pct(90)", READ_AS_CALL),
    "call, tight comment": (
        f"{TO_STORED} AND visit.amount =/*threshold*/person.pct(90)",
        READ_AS_CALL,
    ),
    "call, two spaces": (f"{TO_STORED} AND visit.amount =  person.pct(90)", READ_AS_CALL),
    "call, comment": (
        f"{TO_STORED} AND visit.amount = /* threshold */ person.pct(90)",
        READ_AS_CALL,
    ),
    "call, comment at the end": (
        f"{TO_STORED} AND visit.amount = person.pct(90) /* c */",
        READ_AS_CALL,
    ),
    "field": (f"{TO_STORED} AND visit.amount = person.pct(90)", READ_AS_FIELD),
    "field in quotes, comment": (
        f'{TO_STORED} AND visit.amount = person."pct(90)" /* c */',
        READ_AS_FIELD,
    ),
    "name with two hyphens": (
        f"{TO_STORED} AND visit.amount = person.per--son",
        {ON_KEY: ((), (), ())},
    ),
}
REFUSED_JOINS = {
    "semicolon": (f"{TO_STORED};", "missing_field"),
    "function": ("visit.person_sk = ABS(person.sk)", "bad_join"),
    "field in quotes": (f'{TO_STORED} AND visit.amount = person."pct(90)"', "missing_field"),
    "two hyphens, comment": (
        f"{TO_STORED} AND visit.amount = person.per--son /* c */",
        "missing_field",
    ),
}


def _joined_by(root: Path, join: str) -> Path:
    to_stored = {"join": "visit.to-stored-version", "to": "person_version"}
    root = _with_roles(root, EVERY, joins=[to_stored])

    def add(person: dict[str, Any]) -> None:
        first = {**person["fields"][0], "nullable": True}
        person["fields"] += [{**first, "name": name} for name in ("pct(90)", "per--son")]

    def edit(visit: dict[str, Any]) -> None:
        (link,) = (r for r in visit["relationships"] if r["key"] == "to-stored-version")
        link.update(join=join)

    _change(root, PERSON, add)
    _change(root, VISIT, edit)
    return root


@pytest.mark.parametrize("name", MODEL_JOINS)
def test_a_join_of_the_model_is_read_with_its_comment_as_sql(tmp_path: Path, name: str) -> None:
    """``person.pct(90)`` is the field in the equality form and a call in SQL. A join with a comment
    is SQL, so there it is the call, with the comment in any place."""
    join, expected = MODEL_JOINS[name]
    model = load_model(_joined_by(tmp_path, join))
    for on, result in expected.items():
        query = f"SELECT COUNT(visit.id) FROM visit JOIN {EVERY_AS} ON {on}"
        found = tracing.trace(query, model.layers["visits"], model)
        assert (found.joins_as_declared, found.joins_otherwise, found.dropped) == result, on


NO_CLINIC = "visit.cl: rows of visit without a row of clinic are not measured"
BOTH_DECLARED = (("visit.cl", "visit.to-stored-version"), (), ())
CLINIC_DECLARED = (("visit.cl",), ("visit.to-stored-version",), (NO_CLINIC,))
BESIDE = {
    "call, block after ;": ("= person.pct(90); /* c */", BOTH_DECLARED),
    "call, block at the end": ("= person.pct(90) /* c */", BOTH_DECLARED),
    "call, two spaces": ("= person.pct(90)", BOTH_DECLARED),
    "field": ("= person.pct(90)", CLINIC_DECLARED),
    "usual name, block after ;": ("= person.valid_to; /* c */", BOTH_DECLARED),
    "usual name, block at the end": ("= person.valid_to /* c */", BOTH_DECLARED),
    "usual name": ("= person.valid_to", BOTH_DECLARED),
}


@pytest.mark.parametrize("name", BESIDE)
def test_a_join_with_a_comment_beside_another_join(tmp_path: Path, name: str) -> None:
    """A SELECT that writes one condition of a declared join in ``WHERE`` is not judged. So what
    the other join of it says depends on how this one is read."""
    text, expected = BESIDE[name]
    join = f"{TO_STORED} AND visit.amount {text}"
    if name == "call, two spaces":
        join = join.replace("= ", "=  ", 1)
    root = _joined_by(tmp_path, join)

    def beside(visit: dict[str, Any]) -> None:
        (link,) = (r for r in visit["relationships"] if r["key"] == "to-clinic")
        on = "visit.clinic_id = clinic.clinic_id"
        visit["relationships"].append({**link, "key": "cl", "join": on})

    def read_it(layer: dict[str, Any]) -> None:
        layer["entities"].append({"entity": "clinic", "current_row_rule": None})
        layer["joins"].append({"join": "visit.cl"})

    _change(root, VISIT, beside)
    _change(root, LAYER, read_it)
    model = load_model(root)
    far = "person_version.valid_to" if "valid_to" in text else "person.pct(90)"
    query = (
        "SELECT COUNT(visit.id) FROM visit JOIN clinic ON visit.clinic_id = clinic.clinic_id "
        f"LEFT JOIN {EVERY_AS} ON {ON_KEY} WHERE visit.amount = {far}"
    )
    found = tracing.trace(query, model.layers["visits"], model)
    assert (found.joins_as_declared, found.joins_otherwise, found.dropped) == expected


@pytest.mark.parametrize("name", REFUSED_JOINS)
def test_the_loader_refuses_such_a_join(tmp_path: Path, name: str) -> None:
    join, code = REFUSED_JOINS[name]
    issues = inspect_model(_joined_by(tmp_path, join)).issues
    assert code in {i.code for i in issues if i.file.endswith("visit.yaml")}


@pytest.mark.parametrize("name", ["per-son", "per--son"])
def test_a_hyphen_in_an_id_starts_no_comment(tmp_path: Path, name: str) -> None:
    """The equality form of a join takes an id as it stands: it is no SQL."""
    root = _with_roles(tmp_path, NOW | {"entity": name}, joins=[TO_NOW])

    def edit(visit: dict[str, Any]) -> None:
        (link,) = (r for r in visit["relationships"] if r["key"] == "to-current")
        link.update(to=name, join=f"visit.person_id = {name}.person_id")
        visit["relationships"] = [r for r in visit["relationships"] if r["to"] != "person"]

    _change(root, VISIT, edit)
    _change(root, PERSON, lambda d: d.update(id=name))
    (root / PERSON).rename((root / PERSON).with_name(f"{name}.yaml"))
    model = load_model(root)
    query = f"SELECT SUM(visit.amount) FROM visit JOIN {CUR} ON {SAME_PERSON}"
    found = tracing.trace(query, model.layers["visits"], model)
    assert found.joins_as_declared == ("visit.to-current",)
    assert found.dropped == (MAY_DROP,)


def test_a_join_in_a_comment_does_not_count(read: tuple[Layer, Model]) -> None:
    query = f"SELECT SUM(visit.amount) FROM visit /* LEFT JOIN {CUR} ON {SAME_PERSON} */"
    found = tracing.trace(query, *read)
    assert (found.entities, found.joins) == (("visit",), ())


@pytest.mark.parametrize(
    "query",
    [
        f"{COUNTED} WHERE current_person.sk > 0 /* {OPEN} */",
        f"{COUNTED} -- WHERE {OPEN}",
    ],
)
def test_a_rule_in_a_comment_is_not_applied(read: tuple[Layer, Model], query: str) -> None:
    found = tracing.trace(query, *read)
    assert (found.no_rule, found.rule_unverified) == ((WITHOUT,), ())


@pytest.mark.parametrize(
    ("value", "others"), [("/* a */", ("/* b */", "")), ("-- a", ("-- b", ""))]
)
def test_a_string_that_looks_like_a_comment_is_compared(
    tmp_path: Path, value: str, others: tuple[str, ...]
) -> None:
    read = _with_rule(tmp_path, f"state = '{value}'")
    query = f"{ONLY} WHERE current_person.state = "
    for same in (f"'{value}'", f"'{value}' /* a */"):
        assert tracing.trace(query + same, *read).rule_unverified == ()
    for other in others:
        assert tracing.trace(f"{query}'{other}'", *read).rule_unverified == (OTHERWISE,)


# --- a CTE that nothing reads, with a name the layer reads an entity by ---------------------------


ONE = "(SELECT 1 AS sk)"
NOW_ALONE = {"entities": ("current_person",), "fields": ("current_person.sk",)}
NOW_BARE = {**NOW_ALONE, "no_rule": (WITHOUT,)}
NOW_RULED = {
    "entities": ("current_person",),
    "fields": ("current_person.sk", "current_person.valid_to"),
}
# the reference, and all that the trace says of it
UNREAD_CTE: dict[str, tuple[str, dict[str, Any]]] = {
    "beside the table": (f"WITH current_person AS {ONE} {ONLY}", NOW_BARE),
    "with the rule in it": (
        f"WITH current_person AS (SELECT * FROM {CUR} WHERE {OPEN}) {ONLY}",
        NOW_BARE,
    ),
    "beside the rule": (f"WITH current_person AS {ONE} {ONLY} WHERE {OPEN}", NOW_RULED),
    "in another case": (f'WITH "Current_Person" AS {ONE} {ONLY}', NOW_BARE),
    "beside a table with a schema": (
        f"WITH current_person AS {ONE} SELECT COUNT(current_person.sk) "
        "FROM main.person AS current_person",
        NOW_BARE,
    ),
    "before the CTE that reads the table": (
        f"WITH current_person AS {ONE}, a AS (SELECT current_person.sk FROM {CUR}) "
        "SELECT COUNT(a.sk) FROM a",
        NOW_BARE,
    ),
    "in a derived table": (
        f"SELECT COUNT(x.sk) FROM (WITH current_person AS {ONE} SELECT current_person.sk "
        f"FROM {CUR}) AS x",
        NOW_BARE,
    ),
    "around a derived table": (
        f"WITH current_person AS {ONE} SELECT COUNT(x.sk) FROM (SELECT current_person.sk "
        f"FROM {CUR}) AS x",
        NOW_BARE,
    ),
    "around a UNION": (
        f"WITH current_person AS {ONE} SELECT current_person.sk FROM {CUR} WHERE {OPEN} "
        f"UNION ALL SELECT current_person.sk FROM {CUR}",
        {**NOW_RULED, "no_rule": (WITHOUT,)},
    ),
    "of a role with every version": (
        f"WITH person_version AS {ONE} SELECT COUNT(person_version.sk) FROM {EVERY_AS}",
        {
            "entities": ("person_version",),
            "fields": ("person_version.sk",),
            "measures_weak": ("versions",),
        },
    ),
    "of a role that a join picks": (
        f"WITH person_at_visit AS {ONE} SELECT SUM(visit.amount) FROM visit JOIN person AS "
        "person_at_visit ON visit.person_id = person_at_visit.person_id",
        {
            "entities": ("person_at_visit", "visit"),
            "fields": ("person_at_visit.person_id", "visit.amount", "visit.person_id"),
            "joins_otherwise": ("visit.to-version",),
            "measures_weak": ("amount",),
            "unpicked": (
                "visit.to-version: person_at_visit is read, and no condition there is on a field "
                "by which the join picks its rows (valid_from, valid_to)",
            ),
        },
    ),
    "after a table of its name": (
        f"WITH a AS (SELECT current_person.sk FROM current_person), current_person AS {ONE} "
        f"{ONLY} JOIN a ON a.sk = current_person.sk",
        {**NOW_BARE, "unknown_tables": 1, "unresolved": 1},
    ),
    "two of them": (
        f"WITH current_person AS {ONE}, person_version AS {ONE} SELECT COUNT(current_person.sk), "
        f"COUNT(person_version.sk) FROM {CUR} JOIN {EVERY_AS} ON 1 = 1",
        {
            "entities": ("current_person", "person_version"),
            "fields": ("current_person.sk", "person_version.sk"),
            "measures_weak": ("versions",),
            "no_rule": (WITHOUT,),
        },
    ),
    "with a table of its own name in it": (
        f"WITH current_person AS (SELECT current_person.sk FROM current_person) {ONLY}",
        NOW_BARE,
    ),
    "inside one of its name that is read": (
        f"WITH current_person AS {ONE} SELECT COUNT(x.sk) FROM (WITH current_person AS (SELECT 2 "
        f"AS sk) SELECT current_person.sk FROM {CUR}) AS x JOIN current_person AS c ON c.sk = x.sk",
        NOW_BARE,
    ),
    "around one of its name that is read": (
        f"WITH current_person AS {ONE} SELECT COUNT(current_person.sk) FROM {CUR} JOIN (WITH "
        "current_person AS (SELECT 2 AS sk) SELECT c.sk FROM current_person AS c) AS x "
        "ON x.sk = current_person.sk",
        NOW_BARE,
    ),
    "beside a CTE with a name made for none": (
        f'WITH current_person AS {ONE}, "unused cte 1" AS {ONE}, "factmodel unread_1" AS {ONE} '
        f'{ONLY} JOIN "factmodel unread_1" AS b ON b.sk = current_person.sk',
        NOW_BARE,
    ),
    "beside a CTE with the next free name": (
        f"WITH current_person AS {ONE}, current_person_1 AS {ONE} {ONLY} "
        "JOIN current_person_1 AS b ON b.sk = current_person.sk",
        NOW_BARE,
    ),
}
# the role beside such a CTE that a table reads, or one written after it: as before
READ_CTE: dict[str, tuple[str, dict[str, Any]]] = {
    "by the query": (
        f"WITH current_person AS {ONE} SELECT COUNT(current_person.sk) FROM current_person",
        {},
    ),
    "under an alias, beside the role": (
        f"WITH current_person AS {ONE} {ONLY} JOIN current_person AS c ON c.sk = current_person.sk",
        NOW_BARE,
    ),
    "by another CTE alone": (
        f"WITH current_person AS {ONE}, b AS (SELECT current_person.sk FROM current_person) {ONLY}",
        NOW_BARE,
    ),
    "by itself": (
        "WITH RECURSIVE current_person AS (SELECT 1 AS sk UNION ALL SELECT sk + 1 FROM "
        f"current_person WHERE sk < 3) {ONLY}",
        NOW_BARE,
    ),
    "by nothing, after the CTE that reads the role": (
        f"WITH a AS (SELECT current_person.sk FROM {CUR}), current_person AS {ONE} "
        "SELECT COUNT(a.sk) FROM a",
        NOW_BARE,
    ),
}


@pytest.mark.parametrize("name", UNREAD_CTE)
def test_a_cte_that_nothing_reads_hides_no_role(read: tuple[Layer, Model], name: str) -> None:
    query, said = UNREAD_CTE[name]
    assert tracing.trace(query, *read) == tracing.Trace(parsed=True, **said)


@pytest.mark.parametrize("name", READ_CTE)
def test_a_cte_named_as_a_role_beside_the_role(read: tuple[Layer, Model], name: str) -> None:
    query, said = READ_CTE[name]
    assert tracing.trace(query, *read) == tracing.Trace(parsed=True, **said)


@pytest.mark.parametrize("table", ["visit_rows", "visit_rows AS v", "main.visit_rows"])
def test_such_a_cte_hides_no_entity_read_by_its_id(tmp_path: Path, table: str) -> None:
    root = _with_roles(tmp_path)
    _change(root, VISIT, lambda d: d.update(physical_name="visit_rows"))
    model = load_model(root)
    of = "v" if table.endswith(" v") else "visit_rows"
    query = f"WITH visit AS (SELECT 1 AS amount) SELECT SUM({of}.amount) FROM {table}"
    said: dict[str, Any] = {"entities": ("visit",), "fields": ("visit.amount",)}
    found = tracing.trace(query, model.layers["visits"], model)
    assert found == tracing.Trace(parsed=True, **said, measures_weak=("amount",))


def test_such_a_cte_hides_no_entity_read_by_its_rule_beside_roles(tmp_path: Path) -> None:
    ruled = {"entity": "clinic", "current_row_rule": RULE}
    root = _with_roles(tmp_path, AT, NOW, EVERY, ruled)
    _change(root, "physical/entities/clinic.yaml", lambda d: d.update(physical_name="clinic_rows"))
    model = load_model(root)
    query = "WITH clinic AS (SELECT 1 AS clinic_id) SELECT COUNT(c.clinic_id) FROM clinic_rows AS c"
    fields: tuple[str, ...] = ("clinic.clinic_id",)
    bare = tracing.Trace(
        parsed=True,
        entities=("clinic",),
        fields=fields,
        entity_no_rule=(WITHOUT.replace("current_person", "clinic"),),
    )
    assert tracing.trace(query, model.layers["visits"], model) == bare
    applied = tracing.trace(f"{query} WHERE c.valid_to IS NULL", model.layers["visits"], model)
    fields += ("clinic.valid_to",)
    assert applied == tracing.Trace(parsed=True, entities=("clinic",), fields=fields)


@pytest.mark.parametrize("other", ["clinic_1", "clinic_1_1"])
def test_such_a_cte_gets_no_name_the_layer_has(tmp_path: Path, other: str) -> None:
    """The names that a CTE ``clinic`` could get are those of other entities."""
    ruled = [{"entity": name, "current_row_rule": RULE} for name in ("clinic", other)]
    root = _with_roles(tmp_path, AT, NOW, EVERY, *ruled)
    _copy_of_clinic(root, other, "archive_rows")
    model = load_model(root)
    query = "SELECT COUNT(a.clinic_id) FROM archive_rows AS a"
    found = [
        tracing.trace(f"WITH {name} AS {ONE} {query}", model.layers["visits"], model)
        for name in ("unused", "clinic")
    ]
    assert found[1] == found[0]
    assert found[1].entity_no_rule == (WITHOUT.replace("current_person", other),)


@pytest.mark.parametrize("beside", ["", f" JOIN {CUR} ON current_person.sk = c.clinic_id"])
def test_such_a_cte_gets_no_name_of_an_entity_outside_the_layer(
    tmp_path: Path, beside: str
) -> None:
    root = _with_roles(tmp_path)
    _copy_of_clinic(root, "current_person_1", "current_person")
    model = load_model(root)
    query = f"SELECT COUNT(c.clinic_id) FROM main.current_person AS c{beside}"
    found = [
        tracing.trace(f"WITH {name} AS {ONE} {query}", model.layers["visits"], model)
        for name in ("unused", "current_person")
    ]
    assert found[1] == found[0]
    assert found[1].outside_layer == ("current_person_1",)
    assert found[1].no_rule == ((WITHOUT,) if beside else ())


def test_such_a_cte_gets_no_name_of_an_entity_beside_one_read_by_its_rule(tmp_path: Path) -> None:
    """The rule is on the table of ``clinic_1``, which the layer does not list."""
    root = _with_roles(tmp_path, AT, NOW, EVERY, {"entity": "clinic", "current_row_rule": RULE})
    _change(root, "physical/entities/clinic.yaml", lambda d: d.update(physical_name="k_rows"))
    _copy_of_clinic(root, "clinic_1", "clinic")
    model = load_model(root)
    query = (
        "SELECT COUNT(k.clinic_id) FROM k_rows AS k JOIN main.clinic AS c "
        "ON k.clinic_id = c.clinic_id WHERE c.valid_to IS NULL"
    )
    found = [
        tracing.trace(f"WITH {name} AS {ONE} {query}", model.layers["visits"], model)
        for name in ("unused", "clinic")
    ]
    assert found[1] == found[0]
    assert found[1].entity_no_rule == (WITHOUT.replace("current_person", "clinic"),)


@pytest.mark.parametrize("number", [1, 2])
def test_such_a_cte_changes_no_name_that_another_table_gets(tmp_path: Path, number: int) -> None:
    """``raw.current_person`` is of no entity, and gets the next free name after the role."""
    root = _with_roles(tmp_path)
    _change(root, VISIT, lambda d: d.update(physical_name=f"dwh.current_person_{number}"))
    model = load_model(root)
    query = (
        f"SELECT SUM(x.amount) FROM raw.current_person AS x JOIN {CUR} "
        f"ON x.person_id = current_person.person_id AND {OPEN}"
    )
    found = [
        tracing.trace(f"WITH {name} AS {ONE} {query}", model.layers["visits"], model)
        for name in ("unused", "current_person")
    ]
    assert found[1] == found[0]


def _copy_of_clinic(root: Path, name: str, physical_name: str) -> None:
    clinic = root / "physical" / "entities" / "clinic.yaml"
    copy = clinic.with_name(f"{name}.yaml")
    copy.write_text(clinic.read_text(encoding="utf-8"), encoding="utf-8")
    _change(
        root,
        f"physical/entities/{name}.yaml",
        lambda d: d.update(id=name, physical_name=physical_name),
    )


def test_such_a_cte_is_no_table_of_a_field_in_the_rule(tmp_path: Path) -> None:
    """``meta.ended`` in the rule is a field of the record, though a CTE that nothing reads has
    the name ``meta``, which is the role too."""
    rule = "valid_from = (SELECT MAX(meta.ended) FROM person)"
    root = _with_roles(tmp_path, NOW | {"role": "meta", "current_row_rule": rule}, joins=[])

    def nest(entity: dict[str, Any]) -> None:
        plain = entity["fields"][-1]
        entity["fields"] += [{**plain, "name": "meta", "type": "STRUCT"}]
        entity["fields"] += [{**plain, "name": "ended", "path": "meta.ended"}]
        entity["keys"]["current_row_rule"] = rule

    _change(root, PERSON, nest)
    model = load_model(root)
    query = f"SELECT COUNT(p.sk) FROM person AS p WHERE p.{rule}"
    found = [
        tracing.trace(f"WITH {name} AS (SELECT 1 AS sk) {query}", model.layers["visits"], model)
        for name in ("other", "meta")
    ]
    assert found[1] == found[0]
    assert found[0].entities == ("meta",)
    assert (found[0].no_rule, found[0].rule_unverified) == ((), ())


# --- such a CTE inside the current-row rule -------------------------------------------------------


# the name of the CTE in the rule, and the rule: one reads the entity of the role, one another
WITH_A_CTE = {
    "current_person": (
        "valid_from = (WITH current_person AS (SELECT 1) SELECT MAX(valid_from) FROM person)"
    ),
    "visit": (
        "valid_from = (WITH visit AS (SELECT MAX(day) AS last_day FROM main.visit) "
        "SELECT MAX(day) FROM main.visit)"
    ),
}
IN_RULE: dict[str, dict[str, Any]] = {
    "current_person": {
        "entities": ("current_person",),
        "fields": ("current_person.sk", "current_person.valid_from", "person.valid_from"),
    },
    "visit": {
        "entities": ("current_person", "visit"),
        "fields": ("current_person.sk", "current_person.valid_from", "visit.day"),
    },
}
NO_ROLE_OF_TWO = (
    "person: it is read under a name that is none of its roles: current_person, person_version"
)
OUTER = f"WITH current_person AS {ONE} "
# what stands before the query: nothing, which must stay as it was, and a CTE that hides the role
BEFORE = pytest.mark.parametrize("before", ["", OUTER], ids=["alone", "beside one that hides"])


def _with_a_cte(tmp_path: Path, name: str, *more: dict[str, Any]) -> tuple[Path, str]:
    """A model whose rule holds a CTE, and the reference that applies it."""
    rule = WITH_A_CTE[name]
    root = _with_roles(tmp_path, NOW | {"current_row_rule": rule}, *more, joins=[])
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    return root, f"{ONLY} WHERE current_person.{rule}"


@BEFORE
@pytest.mark.parametrize("more", [(), (EVERY,)])
@pytest.mark.parametrize("name", WITH_A_CTE)
def test_a_cte_in_the_rule_keeps_its_name(
    tmp_path: Path, name: str, more: tuple[dict[str, Any], ...], before: str
) -> None:
    """The rule as the model has it, with its sides turned, and in another case."""
    root, query = _with_a_cte(tmp_path, name, *more)
    model = load_model(root)
    layer = model.layers["visits"]
    left, right = f"current_person.{WITH_A_CTE[name]}".split(" = ", 1)
    turned = f"{ONLY} WHERE {right} = {left}"
    said = tracing.Trace(parsed=True, **IN_RULE[name])
    for text in (query, turned, query.replace(f"WITH {name}", f'WITH "{name.upper()}"')):
        assert tracing.trace(before + text, layer, model) == said


@BEFORE
@pytest.mark.parametrize("name", WITH_A_CTE)
def test_a_cte_of_another_name_in_the_rule_is_another_condition(
    tmp_path: Path, name: str, before: str
) -> None:
    root, query = _with_a_cte(tmp_path, name)
    model = load_model(root)
    query = query.replace(f"WITH {name}", "WITH x")
    fields = [f for f in IN_RULE[name]["fields"] if f != "person.valid_from"]
    said = tracing.Trace(
        parsed=True,
        entities=IN_RULE[name]["entities"],
        fields=tuple(fields),
        rule_unverified=(OTHERWISE,),
    )
    assert tracing.trace(before + query, model.layers["visits"], model) == said


@BEFORE
def test_the_subquery_of_such_a_rule_reads_no_role_in_another_condition(
    tmp_path: Path, before: str
) -> None:
    """The condition is not the rule, and its subquery is still known as the one of the rule. As a
    value of its own it is a question of its own."""
    root, query = _with_a_cte(tmp_path, "current_person", EVERY)
    model = load_model(root)
    layer = model.layers["visits"]
    start, condition = query.split(" WHERE ")
    said = tracing.Trace(parsed=True, **IN_RULE["current_person"], rule_unverified=(OTHERWISE,))
    for text in (
        query.replace(" = (WITH", " >= (WITH"),
        f"{query} OR 1 = 1",
        f"{start} WHERE CASE WHEN {condition} THEN 1 ELSE 0 END = 1",
    ):
        assert tracing.trace(before + text, layer, model) == said
    alone = condition.split(" = ", 1)[1]
    for text in (
        query.replace("WITH current_person", "WITH x"),
        f"SELECT COUNT(current_person.sk), {alone} FROM {CUR}",
    ):
        assert tracing.trace(before + text, layer, model).no_role == (NO_ROLE_OF_TWO,)


def test_a_cte_in_part_of_a_rule_is_no_rule(tmp_path: Path) -> None:
    """Of two conditions of the rule the query has one, so the CTE in it is as any other: it hides
    no table. With both it keeps its name, and hides the table as it does for the rule alone."""
    part = (
        "valid_from = (WITH visit AS (SELECT 1 AS day) SELECT MAX(visit_rows.day) FROM visit_rows)"
    )
    rule = f"{part} AND {RULE}"
    root = _with_roles(tmp_path, NOW | {"current_row_rule": rule}, joins=[])
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    _change(root, VISIT, lambda d: d.update(physical_name="visit_rows"))
    model = load_model(root)
    query = f"{ONLY} WHERE current_person.{part}"
    found = tracing.trace(query, model.layers["visits"], model)
    assert found.entities == ("current_person", "visit") and "visit.day" in found.fields
    assert found.rule_unverified == (OTHERWISE,)
    both = tracing.trace(f"{query} AND {OPEN}", model.layers["visits"], model)
    assert both.entities == ("current_person",) and both.rule_unverified == ()


# rules with a CTE ``visit`` that hides the table ``visit_rows`` in them
NO_SHARED_FIELD = (
    "valid_from = (WITH visit AS (SELECT 1 AS day) SELECT MAX(visit_rows.day) - 30 "
    "FROM visit_rows JOIN clinic USING (clinic_id))"
)
FIELD_OF_BOTH = (
    "valid_from = (WITH visit AS (SELECT 30 AS day) SELECT MAX(day) - 30 FROM visit_rows "
    "WHERE person_id > 0)"
)


@BEFORE
@pytest.mark.parametrize(
    ("rule", "called", "entities", "said"),
    [
        # with no table to share ``clinic_id`` with, the USING stays as the rule has it
        (NO_SHARED_FIELD, "visit", ("current_person",), ()),
        (NO_SHARED_FIELD, "x", ("current_person", "visit"), (OTHERWISE,)),
        # ``person_id`` may be one of the query around it, so this is not known to be the rule
        (FIELD_OF_BOTH, "visit", ("current_person", "visit"), (OTHERWISE,)),
        (FIELD_OF_BOTH, "x", ("current_person", "visit"), (OTHERWISE,)),
    ],
)
def test_what_is_the_rule_is_asked_of_the_query_as_it_is_written(
    tmp_path: Path, rule: str, called: str, entities: tuple[str, ...], said: Any, before: str
) -> None:
    root = _with_roles(tmp_path, NOW | {"current_row_rule": rule}, joins=[])
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    _change(root, VISIT, lambda d: d.update(physical_name="visit_rows"))
    model = load_model(root)
    query = f"{before}{ONLY} WHERE current_person.{rule.replace('WITH visit', f'WITH {called}')}"
    found = tracing.trace(query, model.layers["visits"], model)
    assert (found.entities, found.rule_unverified) == (entities, said)


def test_a_cte_in_the_rule_of_an_entity_with_no_role_hides_no_role(tmp_path: Path) -> None:
    """Such a rule is not known by its text when it holds a CTE that nothing reads, whatever the
    name. So the CTE gets another one, and the rule that the role misses is named."""
    ruled = (
        "valid_from <= (WITH current_person AS (SELECT 1 AS valid_from), z AS (SELECT "
        f"current_person.valid_from FROM {CUR}) SELECT MAX(z.valid_from) FROM z)"
    )
    item = {"entity": "clinic", "current_row_rule": ruled}
    model = load_model(_with_roles(tmp_path, NOW, EVERY, item, joins=[]))
    query = f"SELECT COUNT(c.clinic_id) FROM clinic AS c WHERE c.{ruled}"
    for text in (query, query.replace("WITH current_person", "WITH x")):
        found = tracing.trace(text, model.layers["visits"], model)
        assert found.entities == ("clinic", "current_person") and found.no_rule == (WITHOUT,)
        assert found.entity_rule_unverified == (OTHERWISE.replace("current_person", "clinic"),)


@BEFORE
def test_the_rule_in_a_condition_beside_a_cte_that_hides_the_role(
    tmp_path: Path, before: str
) -> None:
    """The CTE in front of the query of the EXISTS is no part of the rule, and stands in a
    condition as the one of the rule does."""
    root, query = _with_a_cte(tmp_path, "visit")
    model = load_model(root)
    asked = f"SELECT COUNT(v.id) FROM visit AS v WHERE EXISTS ({OUTER}{query})"
    found = tracing.trace(before + asked, model.layers["visits"], model)
    assert found.entities == ("current_person", "visit") and "visit.day" in found.fields
    assert (found.no_rule, found.rule_unverified) == ((), ())


@pytest.mark.parametrize(
    "hiding",
    [
        f"EXISTS ({OUTER}SELECT 1 FROM visit_rows AS v WHERE {OPEN})",
        f"current_person.sk IN ({OUTER}SELECT v.id FROM visit_rows AS v JOIN clinic ON {OPEN})",
    ],
)
@BEFORE
def test_a_rule_in_two_queries_beside_a_cte_that_hides_the_role(
    tmp_path: Path, hiding: str, before: str
) -> None:
    """One condition of the rule stands in a subquery, with a CTE there that hides the role."""
    part = (
        "valid_from <= (WITH visit AS (SELECT 1 AS day) SELECT MAX(visit_rows.day) FROM visit_rows)"
    )
    rule = f"{RULE} AND {part}"
    root = _with_roles(tmp_path, NOW | {"current_row_rule": rule}, joins=[])
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    _change(root, VISIT, lambda d: d.update(physical_name="visit_rows"))
    model = load_model(root)
    query = f"{ONLY} WHERE current_person.{part} AND {hiding}"
    found = tracing.trace(before + query, model.layers["visits"], model)
    twin = query.replace("WITH current_person", 'WITH "unused cte 1"')
    assert found == tracing.trace(twin, model.layers["visits"], model)
    assert "visit.day" not in found.fields and found.rule_unverified == ()


@BEFORE
def test_a_cte_in_the_rule_in_an_on_keeps_its_name(tmp_path: Path, before: str) -> None:
    root, _ = _with_a_cte(tmp_path, "visit", EVERY)
    model = load_model(root)
    query = f"SELECT SUM(visit.amount) FROM visit JOIN {CUR} ON {SAME_PERSON} AND "
    rule = f"current_person.{WITH_A_CTE['visit']}"
    layer = model.layers["visits"]
    found = tracing.trace(f"{before}{query}{rule}", layer, model)
    assert found.entities == ("current_person", "visit")
    assert (found.no_rule, found.rule_unverified) == ((), ())
    other = rule.replace("WITH visit", "WITH x")
    assert tracing.trace(f"{before}{query}{other}", layer, model).rule_unverified == (OTHERWISE,)


@pytest.mark.parametrize(
    ("rule", "before"),
    [
        # the CTE has the fields that the rule names with no table
        (
            "valid_from = (WITH visit AS (SELECT 1 AS day) SELECT MAX(visit_rows.day) "
            "FROM visit_rows WHERE amount > 0)",
            "WITH current_person AS (SELECT 1 AS sk, 2 AS amount, 3 AS valid_from) ",
        ),
        # it hides the other table of the rule, and both tables have ``person_id``
        (
            "valid_from = (WITH current_person AS (SELECT 1 AS z) SELECT MAX(day) "
            "FROM visit_rows WHERE person_id > 0)",
            "WITH visit AS (SELECT 1 AS day) ",
        ),
        (
            "meta.ended = (WITH visit AS (SELECT 1 AS day) SELECT MAX(visit_rows.day) "
            "FROM visit_rows)",
            OUTER,
        ),
    ],
)
def test_a_cte_outside_the_rule_does_not_change_how_the_rule_is_read(
    tmp_path: Path, rule: str, before: str
) -> None:
    root = _with_roles(tmp_path, NOW | {"current_row_rule": rule}, joins=[])

    def nest(entity: dict[str, Any]) -> None:
        plain = entity["fields"][-1]
        entity["fields"] += [{**plain, "name": "meta", "type": "STRUCT"}]
        entity["fields"] += [{**plain, "name": "ended", "path": "meta.ended"}]
        entity["keys"]["current_row_rule"] = rule

    _change(root, PERSON, nest)
    _change(root, VISIT, lambda d: d.update(physical_name="visit_rows"))
    model = load_model(root)
    query = f"{ONLY} WHERE current_person.{rule}"
    found = tracing.trace(before + query, model.layers["visits"], model)
    twin = re.sub(r"^WITH \w+", 'WITH "unused cte 1"', before)
    assert found == tracing.trace(twin + query, model.layers["visits"], model)
    assert "current_person" in found.entities
    assert (found.no_rule, found.rule_unverified) == ((), ())


def test_a_name_of_an_entity_outside_the_layer_stays_with_its_cte(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    _copy_of_clinic(root, "archive", "current_person")
    model = load_model(root)
    query = (
        "WITH {} AS (SELECT 1 AS clinic_id) SELECT COUNT(c.clinic_id) FROM main.current_person c"
    )
    said = tracing.Trace(parsed=True, fields=("archive.clinic_id",), outside_layer=("archive",))
    for name, found in (("current_person", said), ("archive", tracing.Trace(parsed=True))):
        assert tracing.trace(query.format(name), model.layers["visits"], model) == found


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


def test_the_run_stops_a_reference_whose_unread_cte_has_the_name_of_the_role(
    tmp_path: Path, url: str
) -> None:
    """Both sides count every version of a person once, so the answers agree."""
    root = _with_roles(tmp_path)
    query = (
        f"WITH current_person AS {ONE} SELECT COUNT(DISTINCT current_person.person_id) FROM {CUR}"
    )
    _item(root, "persons-now", query)
    compile_ = root / "consumers" / "visits" / "compile.py"
    asks = {**ASKS, "persons-now": query}
    compile_.write_text(f"def compile(request, layer):\n    return {asks!r}[request['asks']]\n")
    found = {i.id: (i.outcome, i.detail) for i in _run(root, url).items}
    said = f"the reference misses the rule that picks its rows: {WITHOUT}"
    assert found["persons-now"] == ("error", said)
    assert {found[name][0] for name in ASKS if name != "persons-now"} == {"pass"}


@pytest.mark.parametrize("more", [(), (EVERY,)])
def test_the_run_passes_a_reference_with_a_cte_in_its_rule(
    tmp_path: Path, url: str, more: tuple[dict[str, Any], ...]
) -> None:
    root, query = _with_a_cte(tmp_path, "current_person", *more)
    _item(root, "persons-now", query)
    compile_ = root / "consumers" / "visits" / "compile.py"
    asks = {**ASKS, "persons-now": query}
    compile_.write_text(f"def compile(request, layer):\n    return {asks!r}[request['asks']]\n")
    (found,) = (i for i in _run(root, url).items if i.id == "persons-now")
    assert (found.outcome, found.detail) == ("pass", "1 vs 1 rows")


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


def test_the_run_says_the_same_with_and_without_a_comment(tmp_path: Path, url: str) -> None:
    root = _with_roles(tmp_path)
    more = {"commented": COMMENTED["after the rule"], "ruleless": COUNTED}
    more |= {"loses": LOSES, "loses-bare": _bare(LOSES), "loses-end": f"{_bare(LOSES)}; -- open"}
    for name, query in more.items():
        _item(root, name, query)
    asks = {**ASKS, **more}
    compile_ = root / "consumers" / "visits" / "compile.py"
    compile_.write_text(f"def compile(request, layer):\n    return {asks!r}[request['asks']]\n")
    found = {i.id: (i.outcome, i.detail) for i in _run(root, url).items}
    assert {name: found[name][0] for name in (*ASKS, "commented")} == dict.fromkeys(
        (*ASKS, "commented"), "pass"
    )
    assert found["ruleless"][0] == "error"
    lost = ("error", f"the reference may drop rows: {MAY_DROP}")
    assert [found[name] for name in ("loses", "loses-bare", "loses-end")] == [lost] * 3
    _cli("equivalence", "run", "--root", str(root), "--layer", "visits", code=1)
    text = (root / "generated" / "equivalence-visits.md").read_text(encoding="utf-8")
    section = text.split("## Roles the layer reads an entity in (D-063)\n")[1].split("\n## ")[0]
    assert "References that name no role: 0; without the rule: 1; unverified: 0" in section
    assert f"| ruleless | without the rule | {WITHOUT} |" in section
    assert "commented" not in section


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


# --- the order by a field of another table --------------------------------------------------------

BESIDE_A_CLINIC = (
    "visit JOIN person AS {p} ON {p}.person_id = visit.person_id "
    "JOIN clinic c ON c.clinic_id = visit.clinic_id"
)
# the list and the order of a query that takes its first rows by a field of another table
BY_ANOTHER_TABLE = {
    "F1 the same name": ("{p}.valid_to", "ORDER BY c.valid_to LIMIT 1"),
    "F2 the same name as an alias": ("{p}.valid_to AS valid_to", "ORDER BY c.valid_to LIMIT 1"),
    "F3 both dates given out": ("c.valid_to, {p}.valid_to", "ORDER BY c.valid_to LIMIT 1"),
    "F4 then by another field": ("{p}.valid_to", "ORDER BY c.valid_to, {p}.sk LIMIT 1"),
    "F5 in an expression": ("{p}.valid_to", "ORDER BY c.valid_to + 0 LIMIT 1"),
    "F6 with an OFFSET": ("{p}.valid_to", "ORDER BY c.valid_to LIMIT 1 OFFSET 1"),
    "F7 in quotes and capitals": ("{p}.valid_to", 'ORDER BY "C"."VALID_TO" LIMIT 1'),
    "C5 another alias": ("{p}.valid_to AS closing", "ORDER BY c.valid_to LIMIT 1"),
    "C6 another field": ("{p}.sk", "ORDER BY c.valid_to LIMIT 1"),
    "DISTINCT": ("DISTINCT {p}.valid_to", "ORDER BY c.valid_to"),
    "FETCH": ("{p}.valid_to", "ORDER BY c.valid_to FETCH FIRST 1 ROWS ONLY"),
    "a star": ("{p}.*", "ORDER BY c.valid_to LIMIT 1"),
    "a CAST": ("CAST({p}.valid_to AS TEXT)", "ORDER BY c.valid_to LIMIT 1"),
    "the table by its schema": ("{p}.valid_to", "ORDER BY main.c.valid_to LIMIT 1"),
    # inside an aggregate the name is the field of visit, not the item
    "a field with no table in an aggregate": (
        "{p}.valid_to AS day",
        "GROUP BY {p}.valid_to ORDER BY MAX(day) LIMIT 1",
    ),
}
# without LIMIT the order takes rows only inside a larger statement: F8 there, C8 alone
NO_LIMIT = ("{p}.valid_to", "ORDER BY c.valid_to")
BY_ITS_OWN_DATE = {
    "C1 its own date": ("{p}.valid_to", "ORDER BY {p}.valid_to LIMIT 1"),
    "C2 the name of the item": ("{p}.valid_to AS valid_to", "ORDER BY valid_to LIMIT 1"),
    "C3 then by the item": ("{p}.valid_to AS closing", "ORDER BY c.valid_to, closing LIMIT 1"),
    "C4 then by its own date": ("{p}.valid_to", "ORDER BY c.valid_to, {p}.valid_to LIMIT 1"),
    "C7 the place of the item": ("{p}.valid_to", "ORDER BY 1 LIMIT 1"),
    "C9 under the name of another": ("{p}.sk AS valid_to", "ORDER BY {p}.valid_to LIMIT 1"),
    "then by the name of the item": (
        "{p}.valid_to AS valid_to",
        "ORDER BY c.valid_to, valid_to LIMIT 1",
    ),
    "a table that is not there": ("{p}.valid_to", "ORDER BY zz.valid_to LIMIT 1"),
}
# what a query gives out under the name of the field of another table by which it is ordered
BOTH_STATES = (
    "SELECT COALESCE({p}.state, c.name) AS name FROM person AS {p} JOIN clinic c ON "
    "c.clinic_id = visit.clinic_id WHERE {p}.person_id = visit.person_id ORDER BY c.name LIMIT 1"
)
LAST_DAY = (
    "SELECT (SELECT MAX(v.day) FROM visit v WHERE v.person_id = {p}.person_id) AS day FROM visit "
    "JOIN person AS {p} ON {p}.person_id = visit.person_id ORDER BY visit.day LIMIT 1"
)
# directly under an EXISTS such a query is read as before, deeper in it as anywhere else
DIRECTLY = {
    "EXISTS": "SELECT COUNT(*) FROM visit WHERE EXISTS ({})",
    "NOT EXISTS": "SELECT COUNT(*) FROM visit WHERE NOT EXISTS ({})",
    "EXISTS with more brackets": "SELECT COUNT(*) FROM visit WHERE EXISTS (({}))",
    "EXISTS with a limit outside the brackets": (
        "SELECT COUNT(*) FROM visit WHERE EXISTS (({}) LIMIT 1)"
    ),
    "EXISTS with an order outside the brackets": (
        "SELECT COUNT(*) FROM visit WHERE EXISTS (({}) ORDER BY 1)"
    ),
    "EXISTS in the list": "SELECT EXISTS ({}) FROM visit",
}
DEEPER = {
    "EXISTS": "SELECT COUNT(*) FROM visit WHERE EXISTS (SELECT 1 FROM ({}) AS d)",
    "NOT EXISTS": "SELECT COUNT(*) FROM visit WHERE NOT EXISTS (SELECT 1 FROM ({}) AS d)",
    "a side of a UNION": "SELECT COUNT(*) FROM visit WHERE EXISTS (({}) UNION ALL SELECT NULL)",
    "an array": "SELECT EXISTS(({}), x -> x > 1) FROM visit",
}
# the SELECT stands directly under an EXISTS: not told apart, a known limit
IN_AN_EXISTS = (
    "SELECT COUNT(*) FROM visit WHERE EXISTS (SELECT {p}.valid_to FROM person AS {p} "
    "JOIN clinic c ON c.clinic_id = visit.clinic_id WHERE {p}.person_id = visit.person_id "
    "ORDER BY c.valid_to LIMIT 1)"
)


def _ordered(case: tuple[str, str], name: str, derived: bool) -> str:
    items, order = case
    query = f"SELECT {items} FROM {BESIDE_A_CLINIC} {order}".format(p=name)
    return f"SELECT COUNT(*) FROM ({query}) AS d" if derived else query


@pytest.mark.parametrize("derived", [False, True], ids=["top", "derived"])
@pytest.mark.parametrize("name", BY_ANOTHER_TABLE)
def test_an_order_by_a_field_of_another_table_is_no_condition(
    read: tuple[Layer, Model], name: str, derived: bool
) -> None:
    """The date of the role is only given out: the order reads a field of another table."""
    found = tracing.trace(_ordered(BY_ANOTHER_TABLE[name], "current_person", derived), *read)
    assert (found.no_rule, found.rule_unverified) == ((WITHOUT,), ())


@pytest.mark.parametrize("derived", [False, True], ids=["C8 top", "F8 derived"])
def test_an_order_with_no_limit_by_a_field_of_another_table(
    read: tuple[Layer, Model], derived: bool
) -> None:
    found = tracing.trace(_ordered(NO_LIMIT, "current_person", derived), *read)
    assert (found.no_rule, found.rule_unverified) == ((WITHOUT,), ())


@pytest.mark.parametrize("derived", [False, True], ids=["top", "derived"])
@pytest.mark.parametrize("name", BY_ITS_OWN_DATE)
def test_an_order_by_the_date_of_the_role_may_be_its_rule(
    read: tuple[Layer, Model], name: str, derived: bool
) -> None:
    found = tracing.trace(_ordered(BY_ITS_OWN_DATE[name], "current_person", derived), *read)
    assert (found.no_rule, found.rule_unverified) == ((), (OTHERWISE,))


def test_such_an_order_directly_in_an_exists_is_not_told_apart(
    read: tuple[Layer, Model],
) -> None:
    found = tracing.trace(IN_AN_EXISTS.format(p="current_person"), *read)
    assert (found.no_rule, found.rule_unverified) == ((), (OTHERWISE,))


@pytest.mark.parametrize("where", DIRECTLY)
def test_a_value_ordered_by_another_field_directly_in_an_exists_is_as_before(
    read: tuple[Layer, Model], where: str
) -> None:
    found = tracing.trace(DIRECTLY[where].format(LAST_DAY).format(p="current_person"), *read)
    assert (found.no_rule, found.rule_unverified) == ((), (OTHERWISE,))


@pytest.mark.parametrize("where", DEEPER)
def test_a_value_ordered_by_another_field_deeper_in_an_exists_is_no_condition(
    read: tuple[Layer, Model], where: str
) -> None:
    found = tracing.trace(DEEPER[where].format(LAST_DAY).format(p="current_person"), *read)
    assert (found.no_rule, found.rule_unverified) == ((WITHOUT,), ())


# --- the list of the query of an EXISTS (D-088) ---------------------------------------------------

H = "SELECT COUNT(*) FROM visit WHERE EXISTS ("
SAME_AS_VISIT = "current_person.person_id = visit.person_id"
TO = "current_person.valid_to"
THERE = f"SELECT {{}} FROM {CUR} WHERE {SAME_AS_VISIT}"
MOVED = f"{H}{THERE} AND current_person.state IN ('MA', 'CA')"
BESIDE_CLINIC = (
    f"{H}SELECT {{}} FROM {CUR} JOIN clinic c ON c.clinic_id = visit.clinic_id "
    f"WHERE {SAME_AS_VISIT}"
)
DERIVED = f"{H}SELECT {{}} FROM (SELECT * FROM {CUR}) x WHERE x.person_id = visit.person_id"
UNION = (
    f"{H}SELECT {{}} FROM (SELECT q.a AS b, q.b AS c FROM (SELECT current_person.sk AS a, "
    f"{TO} AS b FROM {CUR} UNION ALL SELECT 1, 2) q"
)
# a reference with {} in place of a plain list, and the list. With 1 there the query reads the
# same rows, and has no condition on a field of the rule
GIVEN_OUT = {
    "I1 a star": (f"{MOVED})", "*"),
    "I2 a star of the table": (f"{MOVED})", "current_person.*"),
    "I3 the field": (f"{MOVED})", TO),
    "I4 the field with no table": (f"{MOVED})", "valid_to"),
    "I5 two columns": (f"{MOVED})", f"current_person.sk, {TO}"),
    "I6 LIMIT": (f"{MOVED} LIMIT 1)", TO),
    "I7 LIMIT and OFFSET": (f"{MOVED} LIMIT 1 OFFSET 0)", TO),
    "LIMIT 0": (f"{MOVED} LIMIT 0)", TO),
    "LIMIT with two numbers": (f"{MOVED} LIMIT 0, 1)", TO),
    "LIMIT with two numbers, from the second": (f"{MOVED} LIMIT 1, 1)", TO),
    "two numbers and an unfinished BY, one tree": (f"{MOVED} LIMIT 0, 1 BY)", TO),
    "OFFSET alone": (f"{MOVED} OFFSET 1)", TO),
    "I9 quoted": (f"{MOVED})", '"current_person"."valid_to"'),
    "in full": (f"{MOVED})", "main.current_person.valid_to"),
    "with a comment": (f"{MOVED})", f"{TO} /* note */"),
    "after ALL": (f"{MOVED})".replace("EXISTS (SELECT", "EXISTS (SELECT ALL"), TO),
    "N1 NOT EXISTS": (f"{MOVED})".replace("EXISTS", "NOT EXISTS"), TO),
    "NOT of an EXISTS in brackets": (
        f"SELECT COUNT(*) FROM visit WHERE NOT (EXISTS ({THERE}))",
        TO,
    ),
    "in FILTER": (f"SELECT COUNT(*) FILTER (WHERE EXISTS ({THERE})) FROM visit", TO),
    "N2 as a value": (f"SELECT visit.id, EXISTS ({THERE}) FROM visit", TO),
    "N3 a second read": (
        f"SELECT COUNT(*) FROM {CUR} WHERE {OPEN} AND EXISTS (SELECT {{}} FROM {CUR})",
        TO,
    ),
    "N4 in another EXISTS": (f"{H}SELECT 1 FROM clinic c WHERE EXISTS ({THERE}))", TO),
    "N6 out of a CTE": (
        f"WITH x AS (SELECT * FROM {CUR}) SELECT COUNT(*) FROM visit WHERE EXISTS "
        "(SELECT {} FROM x WHERE x.person_id = visit.person_id)",
        "x.valid_to",
    ),
    "N7 of the table outside": (
        f"SELECT COUNT(*) FROM {CUR} WHERE EXISTS (SELECT {{}} FROM visit WHERE {SAME_AS_VISIT})",
        TO,
    ),
    "N8 in ON": (
        "SELECT COUNT(*) FROM visit JOIN clinic c ON c.clinic_id = visit.clinic_id "
        f"AND EXISTS ({THERE})",
        TO,
    ),
    "N9 in CASE": (f"SELECT SUM(CASE WHEN EXISTS ({THERE}) THEN 1 ELSE 0 END) FROM visit", "*"),
    "N10 in HAVING": (
        f"SELECT visit.person_id FROM visit GROUP BY visit.person_id HAVING EXISTS ({THERE})",
        TO,
    ),
    "N11 in a derived table": (
        f"SELECT COUNT(*) FROM (SELECT visit.id FROM visit WHERE EXISTS ({THERE})) v",
        TO,
    ),
    "N12 in a list that is not plain": (
        f"{H}SELECT DISTINCT c.name FROM clinic c WHERE EXISTS ({THERE}))",
        TO,
    ),
    "J1 with a date of another table": (f"{BESIDE_CLINIC})", f"{TO}, c.valid_to"),
    "J2 a star of two tables": (f"{BESIDE_CLINIC})", "*"),
    "a star and a column of another table": (f"{BESIDE_CLINIC})", "current_person.*, c.name"),
    "G1 a column that is not declared": (f"{DERIVED})", "x.is_current"),
    "G2 out of a derived table": (f"{DERIVED})", "x.valid_to"),
    "G2 a star of a derived table": (f"{DERIVED})", "x.*"),
    "G2 a star over a derived table": (f"{DERIVED})", "*"),
    "G3 over an order by another item": (f"{UNION} ORDER BY (1) LIMIT 1) z)", "z.c"),
    "G4 over a union": (f"{UNION}) z)", "z.c"),
}
WITH_ONE = {name: (form.format(x), form.format("1")) for name, (form, x) in GIVEN_OUT.items()}
WITH_ONE["N5 one in another"] = (
    f"{H}SELECT c.name FROM clinic c WHERE EXISTS ({THERE.format(TO)}))",
    f"{H}SELECT 1 FROM clinic c WHERE EXISTS ({THERE.format('1')}))",
)
WITH_ONE["with no SELECT"] = (
    f"{H}FROM {CUR} WHERE {SAME_AS_VISIT})",
    f"{H}{THERE.format('1')})",
)
# a plain list beside a condition that decides, or with no field of the rule
LIST_BESIDE = {
    "I8 a field of the table outside": (f"{MOVED})", "visit.person_id", "missing"),
    "J3 a date of another table": (f"{BESIDE_CLINIC})", "c.valid_to", "missing"),
    "G5 over an order by the field": (f"{UNION} ORDER BY 2 LIMIT 1) z)", "z.c", "other"),
    "G6 over an order by its name": (f"{UNION} ORDER BY c LIMIT 1) z)", "z.c", "other"),
    "over a date that an order picks": (
        f"{H}SELECT {{}} FROM (SELECT {TO} FROM {CUR} ORDER BY 1 LIMIT 1) x)",
        "x.valid_to",
        "other",
    ),
    "G7 the rule after a star": (f"{DERIVED} AND x.valid_to IS NULL)", "x.is_current", "other"),
    "C1 the rule": (f"{H}{THERE} AND {OPEN})", TO, "applied"),
    "C2 the rule and a star": (f"{H}{THERE} AND {OPEN})", "*", "applied"),
    "C3 another form": (f"{H}{THERE} AND COALESCE({TO}, 999) = 999)", TO, "other"),
    "C4 the rule reversed": (f"{H}{THERE} AND {TO} IS NOT NULL)", TO, "other"),
}
HOUR = f"{TO} + 3600 AS"
# lists that something can name, and queries of another form: read as before
NOT_PLAIN = {
    "K1 an alias": f"{MOVED})".format(f"{TO} AS closed"),
    "K1 an alias with no AS": f"{MOVED})".format(f"{TO} closed"),
    "K1 an alias that is its name": f"{MOVED})".format(f"{TO} AS valid_to"),
    "K1 an alias beside a star": f"{MOVED})".format(f"*, {TO} AS closed"),
    "K2 DISTINCT": f"{MOVED})".format(f"DISTINCT {TO}"),
    "K3 COALESCE": f"{MOVED})".format(f"COALESCE({TO}, 0)"),
    "K3 in brackets": f"{MOVED})".format(f"({TO})"),
    "K3 a comparison": f"{MOVED})".format(f"{TO} IS NULL"),
    "K4 an aggregate": f"{MOVED})".format(f"MAX({TO})"),
    "K5 GROUP BY": f"{MOVED} GROUP BY {TO})".format(TO),
    "K5 HAVING": f"{MOVED} HAVING COUNT(*) > 0)".format(TO),
    "K6 ORDER BY 1": f"{MOVED} ORDER BY 1 LIMIT 1)".format(TO),
    "K6 ORDER BY (1)": f"{MOVED} ORDER BY (1) LIMIT 1)".format(TO),
    "K6 ORDER BY 1 COLLATE": f"{MOVED} ORDER BY 1 COLLATE NOCASE LIMIT 1)".format(TO),
    "K6 ORDER BY -(-1)": f"{MOVED} ORDER BY -(-1) LIMIT 1)".format(TO),
    "K7 ORDER BY the field": f"{MOVED} ORDER BY {TO})".format(TO),
    "K9 an alias read as a function": f"{MOVED} AND localtime IS NULL)".format(f"{HOUR} localtime"),
    "K10 such an alias in HAVING": f"{MOVED} GROUP BY 1 HAVING localtime IS NULL)".format(
        f"{HOUR} localtime"
    ),
    "K11 such an alias in ORDER BY": f"{MOVED} ORDER BY localtime LIMIT 1)".format(
        f"{HOUR} localtime"
    ),
    "K12 such an alias in quotes": f'{MOVED} AND "localtime" IS NULL)'.format(
        f'{HOUR} "localtime"'
    ),
    "K12 another alias": f"{MOVED} AND closed IS NULL)".format(f"{HOUR} closed"),
    "K14 such an alias, unused": f"{MOVED})".format(f"{HOUR} localtime"),
    "K15 localtimestamp": f"{MOVED} AND localtimestamp IS NULL)".format(f"{HOUR} localtimestamp"),
    "K16 a union": f"{H}{THERE} UNION ALL SELECT 1 WHERE 1 = 0)".format(TO),
    "K17 in brackets of its own": f"{H}({THERE}))".format(TO),
    "K18 a WITH of its own": f"{H}WITH y AS (SELECT 1 AS n) {THERE})".format(TO),
    "K19 WINDOW": f"{H}{THERE} WINDOW w AS (ORDER BY {TO}))".format(TO),
    "K19 QUALIFY": f"{H}{THERE} QUALIFY ROW_NUMBER() OVER (ORDER BY {TO}) = 1)".format(TO),
    "K21 EXCLUDE": f"{H}{THERE})".format("* EXCLUDE (sk)"),
    "K21 EXCLUDE of a table": f"{H}{THERE})".format("current_person.* EXCLUDE (sk)"),
    **{
        f"K21 an empty {word} of {star}": f"{H}{THERE})".format(f"{star} {word} ()")
        for word in ("EXCLUDE", "EXCEPT", "REPLACE", "RENAME")
        for star in ("*", "current_person.*", f"{TO}, *")
    },
    **{
        f"K22 an empty BY after {bound}": f"{H}{THERE} {bound} BY)".format(TO)
        for bound in ("LIMIT 1", "OFFSET 1", "LIMIT 1 OFFSET 2")
    },
    **{
        f"a part before the last point: {item}": f"{H}{THERE})".format(f"current_person.{item}")
        for item in (
            "* EXCLUDE (valid_to).sk",
            "* REPLACE (valid_to AS valid_to).valid_to",
            f"(MAX({TO})).x",
            f"(SELECT {TO}).x",
        )
    },
    **{
        f"{clause} with no field of the rule": f"{H}{THERE} {clause})".format(TO)
        for clause in (
            *("GROUP BY 1", "QUALIFY 1 = 1", "WINDOW w AS (ORDER BY 1)"),
            *("SORT BY 1", "CLUSTER BY 1", "DISTRIBUTE BY 1"),
        )
    },
    "AS STRUCT": f"{H}{THERE})".format(f"AS STRUCT {TO}"),
    "INTO": f"{H}{THERE})".format(f"{TO} INTO kept"),
    "K22 BY after two numbers": f"{H}{THERE} LIMIT 0, 1 BY current_person.sk)".format(TO),
    "K22 a LIMIT that is worked out": f"{H}{THERE} LIMIT 1 + 0)".format(TO),
    "K22 a LIMIT in brackets": f"{H}{THERE} LIMIT (1))".format(TO),
    "K22 a LIMIT with a fraction": f"{H}{THERE} LIMIT 1.5)".format(TO),
    "K22 a LIMIT in quotes": f"{H}{THERE} LIMIT '1')".format(TO),
    "K22 LIMIT -1": f"{H}{THERE} LIMIT -1)".format(TO),
    "K22 LIMIT ALL": f"{H}{THERE} LIMIT ALL)".format(TO),
    "K22 PERCENT": f"{H}{THERE} LIMIT 1 PERCENT)".format(TO),
    "K22 an OFFSET that is worked out": f"{H}{THERE} OFFSET 1 + 0)".format(TO),
    "K22 FETCH": f"{H}{THERE} FETCH FIRST 1 ROWS ONLY)".format(TO),
    "FOR UPDATE": f"{H}{THERE} FOR UPDATE)".format(TO),
    "a hint": f"{H}{THERE})".format(f"/*+ x */ {TO}"),
    "V1 ORDER BY 1 of two dates": f"{BESIDE_CLINIC} ORDER BY 1 LIMIT 1)".format(
        f"{TO}, c.valid_to"
    ),
    "V2 ORDER BY a place in a star": f"{BESIDE_CLINIC} ORDER BY 4 LIMIT 1)".format("*"),
    "V3 ORDER BY another date": f"{BESIDE_CLINIC} ORDER BY c.valid_to LIMIT 1)".format(TO),
    "W1 IN": f"SELECT COUNT(*) FROM visit WHERE visit.day IN ({THERE})".format(TO),
    "W2 a value": f"SELECT COUNT(*) FROM visit WHERE ({THERE} LIMIT 1) IS NULL".format(TO),
    "W3 ANY": f"SELECT COUNT(*) FROM visit WHERE visit.day = ANY ({THERE})".format(TO),
}
NO_LIST = {
    "K24 no list": f"{H}{THERE})".format(""),
    "K24 a function": f"{H}{THERE})".format("localtime"),
    "W4 the whole answer": f"SELECT current_person.sk, {TO} FROM {CUR}",
}
OF_RULES = (
    *("unpicked", "unverified", "no_rule", "rule_unverified"),
    *("entity_no_rule", "entity_rule_unverified"),
)


def of_rules(query: str, layer: Layer, model: Model) -> dict[str, tuple[str, ...]]:
    """What the trace says of a rule or of a picking join, where it says anything."""
    found = tracing.trace(query, layer, model)
    assert found.parsed
    return {name: said for name in OF_RULES if (said := getattr(found, name))}


@pytest.mark.parametrize("name", WITH_ONE)
def test_a_plain_list_in_an_exists_is_no_condition(read: tuple[Layer, Model], name: str) -> None:
    query, with_one = WITH_ONE[name]
    assert of_rules(query, *read) == {"no_rule": (WITHOUT,)}
    assert of_rules(with_one, *read) == {"no_rule": (WITHOUT,)}


@pytest.mark.parametrize("name", LIST_BESIDE)
def test_a_plain_list_changes_nothing_beside_a_condition(
    read: tuple[Layer, Model], name: str
) -> None:
    form, items, said = LIST_BESIDE[name]
    expected = {
        "applied": {},
        "missing": {"no_rule": (WITHOUT,)},
        "other": {"rule_unverified": (OTHERWISE,)},
    }[said]
    assert of_rules(form.format(items), *read) == expected
    assert of_rules(form.format("1"), *read) == expected


@pytest.mark.parametrize("name", NOT_PLAIN)
def test_a_list_that_is_not_plain_stays_unverified(read: tuple[Layer, Model], name: str) -> None:
    assert of_rules(NOT_PLAIN[name], *read) == {"rule_unverified": (OTHERWISE,)}


@pytest.mark.parametrize("name", NO_LIST)
def test_a_query_with_no_field_in_a_list_of_an_exists_is_as_before(
    read: tuple[Layer, Model], name: str
) -> None:
    assert of_rules(NO_LIST[name], *read) == {"no_rule": (WITHOUT,)}


def test_a_plain_list_still_uses_its_fields(read: tuple[Layer, Model]) -> None:
    """Only what is said of a rule or a picking join leaves the list out."""
    query, with_one = WITH_ONE["I3 the field"]
    assert "current_person.valid_to" in tracing.trace(query, *read).fields
    assert "current_person.valid_to" not in tracing.trace(with_one, *read).fields
    may_drop = (
        f"SELECT COUNT(*) FROM clinic WHERE EXISTS (SELECT {{}} FROM visit JOIN {CUR} "
        f"ON {SAME_AS_VISIT} AND {OPEN} WHERE visit.clinic_id = clinic.clinic_id)"
    )
    listed, with_1 = (
        tracing.trace(may_drop.format(x), *read) for x in ("current_person.state", "1")
    )
    assert (listed.concepts, listed.dropped) == (("state-now",), ())
    assert (with_1.concepts, len(with_1.dropped)) == ((), 1)
    unknown = WITH_ONE["G1 a column that is not declared"]
    assert [tracing.trace(q, *read).unresolved for q in unknown] == [2, 0]


def _three_roles_ruled_by(tmp_path: Path, rule: str) -> tuple[Layer, Model]:
    root = _with_roles(tmp_path)
    _change(root, PERSON, lambda d: d["keys"].update(current_row_rule=rule))
    _change(root, LAYER, lambda d: d["entities"][2].update(current_row_rule=rule))
    model = load_model(root)
    return model.layers["visits"], model


NEWER = "p.person_id = person.person_id AND p.valid_from > person.valid_from"
NEWER_THAN = "n.person_id = current_person.person_id AND n.valid_from > current_person.valid_from"


@pytest.mark.parametrize(
    ("of_rule", "items", "told"),
    [("1", "*", True), ("1", "1", True), ("*", "*", False), ("*", "1", True), ("p.sk", "*", True)],
)
def test_a_rule_that_holds_a_query_is_compared_with_its_list(
    tmp_path: Path, of_rule: str, items: str, told: bool
) -> None:
    """A layer with such a rule is read as before, and not by the query with 1."""
    rule = f"NOT EXISTS (SELECT {of_rule} FROM person p WHERE {NEWER})"
    query = f"{ONLY} WHERE NOT EXISTS (SELECT {items} FROM person n WHERE {NEWER_THAN})"
    expected = {} if told else {"rule_unverified": (OTHERWISE,)}
    assert of_rules(query, *_three_roles_ruled_by(tmp_path, rule)) == expected


def test_what_is_said_of_such_a_layer_is_no_mix(tmp_path: Path) -> None:
    """With its list the query under the EXISTS has the text of the one in the rule, and names no
    role there. With 1 it is an error of another field. Half of each would say nothing."""
    inner = "FROM person p WHERE p.person_id = {}.person_id AND p.valid_to IS NULL"
    read = _three_roles_ruled_by(tmp_path, f"sk IN (SELECT p.sk {inner.format('person')})")
    query = (
        f"{ONLY} WHERE current_person.state = 'x' "
        f"AND EXISTS (SELECT {{}} {inner.format('current_person')})"
    )
    listed = tracing.trace(query.format("p.sk"), *read)
    assert (listed.no_role, listed.no_rule, listed.rule_unverified) == ((), (), (OTHERWISE,))
    with_one = tracing.trace(query.format("1"), *read)
    assert (with_one.no_role, with_one.rule_unverified) == ((NAMELESS,), ())


def test_the_word_in_a_text_of_the_rule_is_no_query(tmp_path: Path) -> None:
    read = _three_roles_ruled_by(tmp_path, f"{RULE} AND valid_from <> 'EXISTS (SELECT 1)'")
    assert of_rules(WITH_ONE["I3 the field"][0], *read) == {"no_rule": (WITHOUT,)}


def test_a_plain_list_where_a_rule_is_not_read(read: tuple[Layer, Model]) -> None:
    """A rule of any entity of the layer may hold a query, so the layer is read as before."""
    layer, model = read
    entities = [
        e.model_copy(update={"current_row_rule": "valid_to IS NULL OR ("})
        if e.entity == "visit"
        else e
        for e in layer.entities
    ]
    assert entities != layer.entities
    unread = layer.model_copy(update={"entities": entities})
    found = tracing.trace(WITH_ONE["I3 the field"][0], unread, model)
    assert (found.no_rule, found.rule_unverified) == ((), (OTHERWISE,))
