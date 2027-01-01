"""D-068: each table of an entity whose rows a join picks needs that join for itself. One with no
condition on a field by which the join picks reads every version, whatever stands beside it."""

import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml

from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.model.loader import load_model
from tests.equivalence.test_reference_that_reads_a_role import (
    BOTH_STATES,
    DEEPER,
    DIRECTLY,
    LAST_DAY,
    _ordered,
)
from tests.equivalence.test_reference_without_its_picking_join import (
    BY_STATE,
    DECLARED,
    NO_DATES,
    OTHERWISE,
    STAGING,
    _asks,
    _cli,
    _layers,
    _reviewed,
    _rows,
    _traced,
    url,
)
from tests.gate.test_roles_of_an_entity import ON_AT, _with_roles
from tests.gate.test_rows_picked_by_a_join import (
    AS_OF,
    BY_KEY,
    CLINIC,
    COPIED,
    LAYER,
    OF_THE_DAY,
    PERSON,
    RANGE,
    ROWS,
    VISIT,
    _change,
    _joins,
    _model,
    _run,
    _write,
)

__all__ = ["url"]
AGAIN = NO_DATES.replace("person is read,", "person is read a second time,")
JOINED = f"visit JOIN person ON {RANGE}"
BY_ID = "visit.person_id = person.person_id"
EVERY = f"SELECT person.sk FROM {JOINED}"

# --- a table with no condition on a date ----------------------------------------------------------

NO_CONDITION = {
    "the identifier alone": BY_STATE.format(f"visit JOIN person ON {BY_ID}"),
    "the identifier alone, by USING": BY_STATE.format("visit JOIN person USING (person_id)"),
    "the identifier alone, by NATURAL": BY_STATE.format("visit NATURAL JOIN person"),
    "no condition": BY_STATE.format("visit, person"),
    "another field": BY_STATE.format(f"visit JOIN person ON {BY_ID} AND person.state <> 'NY'"),
    "a date of the visit alone": BY_STATE.format(f"visit JOIN person ON {BY_ID} AND visit.day > 0"),
    "two queries": (
        "SELECT person.state, COUNT(*) FROM person GROUP BY person.state "
        "UNION ALL SELECT 'visits', COUNT(*) FROM visit"
    ),
    "in EXISTS": (
        f"SELECT COUNT(*) FROM visit WHERE EXISTS (SELECT 1 FROM person WHERE {BY_ID} "
        "AND person.state = 'MA')"
    ),
    "the newest of all versions": (
        f"SELECT visit.id, MAX(person.valid_from) FROM visit JOIN person ON {BY_ID} "
        "GROUP BY visit.id"
    ),
    "the date given out": (
        f"SELECT visit.id, person.valid_from FROM visit JOIN person ON {BY_ID} "
        "ORDER BY person.valid_from"
    ),
    "the date given out by a derived table": (
        "SELECT p.state, SUM(visit.amount) FROM visit JOIN (SELECT person_id, state, valid_from "
        "FROM person) AS p ON visit.person_id = p.person_id GROUP BY p.state"
    ),
    "a table that is no entity beside it": "SELECT COUNT(*) FROM person, generate_series(1, 3)",
}
A_SECOND_TIME = {
    "a branch of a UNION": f"{DECLARED['in ON']} UNION ALL SELECT 'all', COUNT(*) FROM person",
    "another alias": (
        f"SELECT person.state, COUNT(other.sk) FROM {JOINED}, person AS other GROUP BY person.state"
    ),
    "a scalar subquery": f"SELECT 1.0 * COUNT(*) / (SELECT COUNT(*) FROM person) FROM {JOINED}",
    "a CTE": (
        f"WITH every AS (SELECT person_id FROM person) SELECT COUNT(*) FROM {JOINED} "
        "JOIN every ON every.person_id = visit.person_id"
    ),
    "EXCEPT": (f"SELECT person.person_id FROM person EXCEPT SELECT person.person_id FROM {JOINED}"),
    "a list": (
        f"{EVERY} WHERE person.person_id IN (SELECT person_id FROM person WHERE state = 'MA')"
    ),
    "by the identifier": (
        f"SELECT other.state, COUNT(*) FROM {JOINED} JOIN person AS other "
        "ON other.person_id = person.person_id GROUP BY other.state"
    ),
}


@pytest.mark.parametrize("name", NO_CONDITION)
def test_a_table_with_no_condition_on_a_date_misses_the_join(tmp_path: Path, name: str) -> None:
    assert _traced(_model(tmp_path), NO_CONDITION[name]) == ((NO_DATES,), ())


@pytest.mark.parametrize("name", A_SECOND_TIME)
def test_the_join_of_one_table_does_not_vouch_for_another(tmp_path: Path, name: str) -> None:
    assert _traced(_model(tmp_path), A_SECOND_TIME[name]) == ((AGAIN,), ())


NO_DATE_READ = [n for n in NO_CONDITION if not any(w in n for w in ("newest", "given", "entity"))]


@pytest.mark.parametrize("name", NO_DATE_READ)
def test_the_rows_of_such_a_table_do_not_depend_on_the_dates(name: str) -> None:
    """Every version moved to other days, and the answer is the same."""
    answers = []
    for moved in ("", "UPDATE person SET valid_from = 500 + sk, valid_to = 900 - sk;"):
        with sqlite3.connect(":memory:") as conn:
            conn.executescript(ROWS + moved)
            answers.append(sorted(conn.execute(NO_CONDITION[name]).fetchall()))
    assert answers[0] == answers[1] != OF_THE_DAY


# --- another form of the join ---------------------------------------------------------------------

LAST = "p.person_id = visit.person_id AND p.valid_from <= visit.day"
RIGHT = {
    "a stored key": BY_STATE.format("visit JOIN person ON visit.person_sk = person.sk"),
    "the sides swapped": BY_STATE.format(
        "visit JOIN person ON person.person_id = visit.person_id AND person.valid_from <= "
        "visit.day AND (person.valid_to IS NULL OR person.valid_to > visit.day)"
    ),
    "COALESCE for the open end": BY_STATE.format(
        f"visit JOIN person ON {BY_ID} AND visit.day >= person.valid_from "
        "AND visit.day < COALESCE(person.valid_to, 99999)"
    ),
    "BETWEEN": BY_STATE.format(
        f"visit JOIN person ON {BY_ID} AND visit.day BETWEEN person.valid_from "
        "AND COALESCE(person.valid_to - 1, 99999)"
    ),
    "the last version by ROW_NUMBER": (
        "SELECT t.state, SUM(t.amount) FROM (SELECT person.state, visit.amount, ROW_NUMBER() OVER "
        "(PARTITION BY visit.id ORDER BY person.valid_from DESC) AS n FROM visit JOIN person "
        f"ON {BY_ID} AND person.valid_from <= visit.day) AS t WHERE t.n = 1 GROUP BY t.state"
    ),
    "the last version by a subquery": BY_STATE.format(
        f"visit JOIN person ON {BY_ID} AND person.valid_from = "
        f"(SELECT MAX(p.valid_from) FROM person AS p WHERE {LAST})"
    ),
    "the last version by LIMIT": (
        "SELECT t.state, SUM(t.amount) FROM (SELECT visit.amount, (SELECT p.state FROM person AS "
        f"p WHERE {LAST} ORDER BY p.valid_from DESC LIMIT 1) AS state FROM visit) AS t "
        "GROUP BY t.state"
    ),
    "no later version": BY_STATE.format(
        f"visit JOIN person ON {BY_ID} AND person.valid_from <= visit.day AND NOT EXISTS (SELECT 1 "
        f"FROM person AS p WHERE {LAST} AND p.valid_from > person.valid_from)"
    ),
    "the dates outside a derived table": (
        "SELECT p.state, SUM(visit.amount) FROM visit JOIN (SELECT * FROM person) AS p ON "
        "visit.person_id = p.person_id AND visit.day >= p.valid_from AND "
        "(p.valid_to IS NULL OR visit.day < p.valid_to) GROUP BY p.state"
    ),
    "the dates outside a CTE": (
        "WITH p AS (SELECT state, person_id, valid_from AS f, valid_to AS t FROM person) "
        "SELECT p.state, SUM(visit.amount) FROM visit JOIN p ON visit.person_id = p.person_id "
        "AND visit.day >= p.f AND visit.day < COALESCE(p.t, 99999) GROUP BY p.state"
    ),
    "the dates in CASE": (
        "SELECT person.state, SUM(CASE WHEN visit.day >= person.valid_from AND visit.day < "
        "COALESCE(person.valid_to, 99999) THEN visit.amount END) AS amount FROM visit JOIN person "
        f"ON {BY_ID} GROUP BY person.state"
    ),
    "the declared join and another form beside it": (
        f"SELECT person.state, SUM(visit.amount) FROM {JOINED} WHERE person.sk IN (SELECT p.sk "
        "FROM person AS p WHERE p.valid_from >= 0) GROUP BY person.state"
    ),
}


@pytest.mark.parametrize("name", RIGHT)
def test_a_right_reference_in_another_form_is_no_error(tmp_path: Path, url: str, name: str) -> None:
    assert _rows(url, RIGHT[name]) == OF_THE_DAY
    assert _traced(_model(tmp_path), RIGHT[name]) == ((), (OTHERWISE,))


@pytest.mark.parametrize(
    "query",
    [
        "SELECT person.sk FROM person NATURAL JOIN visit NATURAL JOIN staging",
        f"SELECT person.sk FROM {JOINED} WHERE person.sk NOT IN (SELECT p.sk FROM person AS p)",
        f"SELECT person.sk FROM visit JOIN person ON {BY_ID} QUALIFY "
        "RANK() OVER (PARTITION BY visit.id ORDER BY person.valid_from) = 1",
        "SELECT l.state FROM visit CROSS JOIN LATERAL (SELECT p.state FROM person AS p WHERE "
        f"{LAST} ORDER BY p.valid_from DESC LIMIT 1) AS l",
        f"SELECT person.sk FROM visit ASOF JOIN person ON {BY_ID} "
        "AND visit.day >= person.valid_from",
        f"SELECT person.sk FROM person EXCEPT {EVERY}",
        "SELECT COUNT(*) FROM visit JOIN (SELECT person_id, valid_from AS day FROM person "
        "UNION ALL SELECT person_id, day FROM visit) AS u ON u.person_id = visit.person_id "
        "AND u.day <= visit.day",
        "SELECT person.sk FROM person INTERSECT SELECT visit.person_sk FROM visit",
        f"SELECT person.sk, person.valid_from AS since FROM visit JOIN person ON {BY_ID} "
        "ORDER BY since DESC LIMIT 1",
        f"SELECT visit.id, ARG_MAX(person.sk, person.valid_from) FROM visit JOIN person ON {BY_ID} "
        "GROUP BY visit.id",
        # a column the entity does not declare may say which version is meant
        f"SELECT person.sk FROM visit JOIN person ON {BY_ID} AND person.is_current = 1",
        f"SELECT person.sk FROM visit JOIN person ON {BY_ID} WHERE person.rowid = 1",
        "SELECT p.k FROM visit JOIN person AS p(k, i, f, t, s) ON p.i = visit.person_id "
        "AND p.f <= visit.day",
    ],
)
def test_a_form_that_may_pick_by_a_date_or_a_key_is_no_error(tmp_path: Path, query: str) -> None:
    assert _traced(_model(tmp_path), query) == ((), (OTHERWISE,))


def test_the_known_limit_a_condition_on_a_date_that_picks_nothing(tmp_path: Path, url: str) -> None:
    """The trace does not weigh a condition: this one holds for every version."""
    every = NO_CONDITION["the identifier alone"]
    query = every.replace(BY_ID, f"{BY_ID} AND person.valid_from >= 0")
    assert _rows(url, query) == _rows(url, every) != OF_THE_DAY
    assert _traced(_model(tmp_path), query) == ((), (OTHERWISE,))


# --- another field that tells the versions apart --------------------------------------------------

NUMBERED = """
ALTER TABLE person ADD COLUMN start_day INTEGER; ALTER TABLE person ADD COLUMN end_day INTEGER;
ALTER TABLE person ADD COLUMN number INTEGER; ALTER TABLE visit ADD COLUMN number INTEGER;
UPDATE person SET start_day = valid_from, end_day = valid_to, number = 1 + (sk = 2);
UPDATE visit SET number = 1 + (person_sk = 2);
"""
LATER = "p.person_id = visit.person_id AND p.start_day <= visit.day"
SHORTEST = "IIF(visit.day < p.start_day, 999, visit.day - p.start_day)"
SINCE = (
    "SELECT t.state, SUM(t.amount) FROM (SELECT person.state, visit.amount, {} FROM visit "
    f"JOIN person ON {BY_ID}) AS t WHERE {{}} GROUP BY t.state"
)
BY_ANOTHER_FIELD = {
    "other dates": BY_STATE.format(
        f"visit JOIN person ON {BY_ID} AND visit.day >= person.start_day "
        "AND (person.end_day IS NULL OR visit.day < person.end_day)"
    ),
    "the number": BY_STATE.format(f"visit JOIN person ON {BY_ID} AND visit.number = person.number"),
    "the number, by USING": BY_STATE.format("visit JOIN person USING (person_id, number)"),
    "the number, in a row of values": BY_STATE.format(
        "visit JOIN person ON (visit.person_id, visit.number) = (person.person_id, person.number)"
    ),
    "the number, in a list": BY_STATE.format(
        f"visit JOIN person ON {BY_ID} WHERE person.number IN (visit.number, -1)"
    ),
    "the number, one for each time": BY_STATE.format(
        f"visit JOIN person ON {BY_ID} WHERE (visit.day < 30 AND person.number = 1) OR "
        "(visit.day >= 30 AND person.number = CASE visit.person_id WHEN 1 THEN 2 ELSE 1 END)"
    ),
    "the number, in CASE": (
        "SELECT person.state, SUM(CASE person.number WHEN visit.number THEN visit.amount END) "
        f"FROM visit JOIN person ON {BY_ID} GROUP BY person.state"
    ),
    "the number of dates before": BY_STATE.format(
        f"visit JOIN person ON {BY_ID} AND person.number = "
        f"(SELECT COUNT(*) FROM person AS p WHERE {LATER})"
    ),
    "the number by a window": SINCE.format(
        "visit.number, RANK() OVER (PARTITION BY visit.id ORDER BY person.start_day) AS n",
        "t.n = t.number",
    ),
    "the last date by a subquery": BY_STATE.format(
        f"visit JOIN person ON {BY_ID} AND person.start_day = "
        f"(SELECT MAX(p.start_day) FROM person AS p WHERE {LATER})"
    ),
    "the last date by LIMIT": (
        "SELECT t.state, SUM(t.amount) FROM (SELECT visit.amount, (SELECT p.state FROM person AS "
        f"p WHERE {LATER} ORDER BY p.start_day DESC LIMIT 1) AS state FROM visit) AS t "
        "GROUP BY t.state"
    ),
    "the shortest time since": (
        "SELECT t.state, SUM(t.amount) FROM (SELECT visit.amount, (SELECT n.state FROM (SELECT "
        f"p.state, {SHORTEST} AS since FROM person AS p WHERE p.person_id = visit.person_id) AS n "
        "ORDER BY n.since LIMIT 1) AS state FROM visit) AS t GROUP BY t.state"
    ),
    "a time worked out before": SINCE.format(
        "visit.day - person.start_day AS since, visit.day - person.end_day AS over",
        "t.since >= 0 AND COALESCE(t.over, -1) < 0",
    ),
    "arithmetic": (
        "SELECT person.state, SUM(visit.amount * MAX(0, SIGN(visit.day - person.start_day + 1)) "
        "* MAX(0, SIGN(COALESCE(person.end_day, 999) - visit.day))) FROM visit JOIN person "
        f"ON {BY_ID} GROUP BY person.state"
    ),
    "arithmetic with the dates of the join": (
        "SELECT person.state, SUM(visit.amount * (visit.day / MAX(visit.day, person.valid_from)) "
        "* (visit.day < COALESCE(person.valid_to, 999))) FROM visit JOIN person "
        f"ON {BY_ID} GROUP BY person.state"
    ),
}


def _numbered(tmp_path: Path) -> Path:
    root = _model(tmp_path)

    def more(*names: str) -> Any:
        return lambda d: d["fields"].extend({**d["fields"][-1], "name": n} for n in names)

    _change(root, PERSON, more("start_day", "end_day", "number"))
    _change(root, VISIT, more("number"))
    return root


@pytest.mark.parametrize("name", BY_ANOTHER_FIELD)
def test_a_right_reference_by_another_field_is_no_error(tmp_path: Path, name: str) -> None:
    query = BY_ANOTHER_FIELD[name]
    with sqlite3.connect(":memory:") as conn:
        conn.executescript(ROWS + NUMBERED)
        assert sorted(conn.execute(query).fetchall()) == OF_THE_DAY
    assert _traced(_numbered(tmp_path), query) == ((), (OTHERWISE,))


BESIDE = f"SELECT {{}} FROM visit JOIN person ON {BY_ID}"
PICKS_NOTHING = {
    "a value of its own": BESIDE.format("visit.id") + " AND person.number = 1",
    "no end": BESIDE.format("visit.id") + " AND person.end_day IS NULL",
    "beside a condition on the visit": BESIDE.format("visit.id")
    + " WHERE (visit.number = 1 AND person.number = 1)",
    "beside a subquery on the visit": BESIDE.format("visit.id")
    + " WHERE person.number = 1 AND EXISTS (SELECT 1 FROM visit AS v WHERE v.id = visit.id)",
    "given out by EXISTS": "SELECT COUNT(*) FROM visit WHERE EXISTS "
    f"(SELECT person.number + visit.number FROM person WHERE {BY_ID})",
    "the identifier worked out": "SELECT visit.id FROM visit JOIN person "
    "ON ABS(visit.person_id - person.person_id) = 0",
    "two fields of one row": BESIDE.format("visit.id") + " AND person.number < person.end_day",
    "a factor": BESIDE.format("SUM(visit.amount * (1 + person.number) / 2)"),
    "a time between": BESIDE.format("AVG(DATE_DIFF('day', person.start_day, visit.day))"),
    "a value or none": BESIDE.format("ROUND(SUM(COALESCE(visit.amount * person.number, 0)), 2)"),
    "a value of a type": BESIDE.format("CAST(visit.amount * person.number AS REAL)"),
    "a label": BESIDE.format("COUNT(DISTINCT visit.id || '-' || CAST(person.number AS TEXT))"),
    "a pair": BESIDE.format("COUNT(DISTINCT (visit.id, person.number))"),
    "a sum of some rows": BESIDE.format("SUM(CASE WHEN person.number = 1 THEN visit.amount END)"),
    "a sum with FILTER": BESIDE.format("SUM(visit.amount) FILTER (WHERE person.number = 1)"),
    "a sum of one with FILTER": BESIDE.format("SUM(person.number) FILTER (WHERE visit.id > 1)"),
    "a sum over a window": BESIDE.format("SUM(visit.amount) OVER (PARTITION BY person.number)"),
    "grouped by both": BESIDE.format("COUNT(*)") + " GROUP BY visit.id, person.number",
    "grouped by a value of both": BESIDE.format("COUNT(*)") + " GROUP BY visit.id + person.number",
    "ROLLUP": BESIDE.format("COUNT(*)") + " GROUP BY ROLLUP (visit.id, person.number)",
    "the order of the answer": BESIDE.format("visit.id - person.number AS n") + " ORDER BY n",
    "the first rows by one, then by the other": BESIDE.format("visit.id")
    + " ORDER BY visit.id, person.number LIMIT 1",
    "the first rows by a value of one": BESIDE.format("person.start_day AS s")
    + " ORDER BY s LIMIT 1",
    "the order of the answer by its own name": BESIDE.format("person.number") + " ORDER BY number",
    "the largest value": BESIDE.format("MAX(visit.amount * person.number)"),
    "the order of the answer by both": BESIDE.format("visit.id")
    + " ORDER BY visit.id - person.number",
    "a value of a derived table": "SELECT SUM(t.n) FROM ("
    + BESIDE.format("visit.amount * person.number AS n")
    + ") AS t",
    "a value of a CTE": "WITH t AS ("
    + BESIDE.format("visit.amount * person.number AS n")
    + ") SELECT SUM(t.n) FROM t",
    "beside another query": BESIDE.format("person.number")
    + " UNION ALL SELECT visit.id FROM visit",
}


@pytest.mark.parametrize("name", PICKS_NOTHING)
def test_a_field_that_meets_no_other_table_in_a_condition_picks_nothing(
    tmp_path: Path, name: str
) -> None:
    assert _traced(_numbered(tmp_path), PICKS_NOTHING[name]) == ((NO_DATES,), ())


@pytest.mark.parametrize(
    "query",
    [
        BESIDE.format("ARG_MAX(person.state, visit.day)"),
        BESIDE.format("SUM(visit.amount * (person.number % visit.number))"),
        BESIDE.format("MAX(visit.number, person.number)"),
        BESIDE.format("SUM(visit.amount * SIGN(person.number - version))"),
        BESIDE.format("DISTINCT ON (start_day <= day) start_day"),
        BESIDE.format("visit.id, visit.day - person.start_day AS n") + " ORDER BY n LIMIT 1",
        BESIDE.format("visit.id") + " ORDER BY visit.day - person.start_day LIMIT 1",
        BESIDE.format("RANK() OVER (PARTITION BY visit.id ORDER BY visit.day - person.start_day)"),
        BESIDE.format("visit.id") + " WHERE visit.day - person.start_day",
        BESIDE.format("visit.id") + " GROUP BY visit.id, visit.day "
        "HAVING MAX(person.start_day) <= visit.day",
        "SELECT person_id, number FROM person INTERSECT SELECT person_id, number FROM visit",
        "SELECT COUNT(*) FROM visit JOIN person USING (person_id, number) JOIN clinic USING (none)",
        f"{EVERY} WHERE person.state IN (SELECT state FROM person WHERE person_id = 1)",
        "SELECT visit.id FROM visit, person, LATERAL GENERATE_SERIES(person.start_day, 9) AS g(d)",
        "SELECT l.state FROM visit CROSS JOIN LATERAL (SELECT p.state FROM person AS p WHERE "
        f"{LATER} ORDER BY p.start_day DESC LIMIT 1) AS l",
        BESIDE.format("SUM(visit.day - person.valid_from)"),
        # SQLite 3.50 and older refuse a column of the outer query in this ORDER BY: trace only
        "SELECT visit.amount, (SELECT p.state FROM person AS p WHERE p.person_id = "
        f"visit.person_id ORDER BY {SHORTEST} LIMIT 1) AS state FROM visit",
    ],
)
def test_a_form_that_may_pick_by_another_field_is_no_error(tmp_path: Path, query: str) -> None:
    missed, (unverified,) = _traced(_numbered(tmp_path), query)
    assert missed == () and unverified in (OTHERWISE, STAGING)


APART = "(visit.number - person.number)"
RIGHT_AND_AN_ERROR = {
    "whole numbers divided": (
        f"SELECT person.state, SUM(visit.amount * (1 / (1 + {APART} * {APART}))) FROM visit "
        f"JOIN person ON {BY_ID} GROUP BY person.state"
    ),
    "a constant for each time": " UNION ALL ".join(
        BY_STATE.format(f"visit JOIN person ON {BY_ID} AND {part}")
        for part in (
            "visit.day < 30 AND person.number = 1",
            "visit.day >= 30 AND person.number = 2",
            "visit.day >= 30 AND person.person_id = 2",
        )
    ),
}


@pytest.mark.parametrize("name", RIGHT_AND_AN_ERROR)
def test_the_known_limit_a_right_choice_that_is_an_error(tmp_path: Path, name: str) -> None:
    query = RIGHT_AND_AN_ERROR[name]
    with sqlite3.connect(":memory:") as conn:
        conn.executescript(ROWS + NUMBERED)
        assert sorted(conn.execute(query).fetchall()) == OF_THE_DAY
    assert _traced(_numbered(tmp_path), query) == ((NO_DATES,), ())


# --- the current-row rule of another entity -------------------------------------------------------


@pytest.mark.parametrize(
    "rule",
    [
        "name IN (SELECT p.state FROM person AS p)",
        "clinic.valid_from >= (SELECT MIN(p.valid_from) FROM person AS p)",
        "clinic_id > (SELECT COUNT(*) FROM person AS p)",
    ],
)
def test_a_table_in_the_rule_of_another_entity_needs_no_join(tmp_path: Path, rule: str) -> None:
    """The layer has no role, and the rule of ``clinic`` reads ``person``."""
    root = _model(tmp_path)
    _change(
        root, "physical/entities/clinic.yaml", lambda d: d["keys"].update(current_row_rule=rule)
    )
    ruled = {"entity": "clinic", "current_row_rule": rule}
    _change(
        root,
        LAYER,
        lambda d: d.update(
            entities=[ruled if e["entity"] == "clinic" else e for e in d["entities"]]
        ),
    )
    inner = rule[rule.index("(") :]
    written = f"{JOINED} JOIN clinic ON visit.clinic_id = clinic.clinic_id"
    asked = f"SELECT SUM(visit.amount) FROM {written} WHERE {rule}"
    assert _traced(root, asked) == ((), ())
    assert _traced(root, f"SELECT clinic.name FROM clinic WHERE {rule}") == ((), ())
    # the same subquery beside another field, or as a value, reads the entity
    assert _traced(root, asked.replace(rule, f"visit.id < {inner}")) != ((), ())
    assert _traced(root, f"SELECT {inner} FROM {written}") != ((), ())


# --- the fields a join picks by -------------------------------------------------------------------


def test_a_table_in_a_rule_is_counted_as_read_where_no_entity_is_picked(tmp_path: Path) -> None:
    """Without a role and a picked entity in the layer the table is read like any other, and the
    coverage counts its entity and its fields."""
    rule = "day = (SELECT MAX(p.valid_from) FROM person AS p WHERE p.state <> '')"
    root = _model(tmp_path, COPIED, BY_KEY)
    _change(root, LAYER, lambda d: d["entities"][0].update(current_row_rule=rule))
    model = load_model(root)
    query = f"SELECT COUNT(*) FROM visit WHERE visit.{rule}"
    found = tracing.trace(query, model.layers["visits"], model)
    assert found.entities == ("person", "visit")
    assert {"person.state", "person.valid_from"} <= set(found.fields)
    assert (found.unpicked, found.unverified) == ((), ())


def _missed(ref: str, *fields: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    why = f"no condition there is on a field by which the join picks its rows ({', '.join(fields)})"
    return (f"{ref}: person is read, and {why}",), ()


def test_a_join_by_a_stored_key(tmp_path: Path) -> None:
    """The dates pick the same rows. That the identifier alone does not is known where the entity
    names its thing (``version_of``)."""
    root = _model(tmp_path)
    _joins(BY_KEY, CLINIC)(root)
    otherwise = ((), (OTHERWISE.replace(AS_OF, BY_KEY),))
    by_id, by_date = NO_CONDITION["the identifier alone"], BY_STATE.format(JOINED)
    assert _traced(root, RIGHT["a stored key"]) == ((), ())
    assert _traced(root, NO_CONDITION["no condition"]) == _missed(BY_KEY, "sk")
    assert _traced(root, by_id) == _missed(BY_KEY, "sk")
    assert _traced(root, by_date) == otherwise
    _change(root, PERSON, lambda d: d["keys"].pop("version_of"))
    assert _traced(root, by_date) == _traced(root, by_id) == otherwise


@pytest.mark.parametrize(
    ("part", "fields"),
    [
        ("person.valid_to = 999", ["valid_to"]),
        ("visit.day = person.valid_from + 1", ["valid_from"]),
        ("person.valid_from = person.valid_to", ["valid_from", "valid_to"]),
    ],
)
def test_an_equality_picks_when_it_does_more_than_compare_the_two_ends(
    tmp_path: Path, part: str, fields: list[str]
) -> None:
    root = _model(tmp_path)
    _change(root, VISIT, lambda d: d["relationships"][0].update(join=f"{BY_ID} AND {part}"))
    assert _traced(root, NO_CONDITION["the identifier alone"]) == _missed(AS_OF, *fields)


def test_a_declared_key_picks_a_row_too(tmp_path: Path) -> None:
    """A condition on a field of a key that is not the identifier may pick one row. A key the
    file says repeats picks none."""
    root = _model(tmp_path)
    of_sk = BY_STATE.format(f"visit JOIN person ON {BY_ID} AND person.sk = 1")
    of_state = BY_STATE.format(f"visit JOIN person ON {BY_ID} AND person.state = 'TX'")
    assert _traced(root, of_sk) == ((), (OTHERWISE,))
    assert _traced(root, of_state) == ((NO_DATES,), ())
    _change(root, PERSON, lambda d: d["keys"].update(unique=[["person_id", "valid_from"]]))
    assert _traced(root, NO_CONDITION["the identifier alone"]) == ((NO_DATES,), ())
    _change(root, PERSON, lambda d: d["keys"].update(unique=[["person_id", "state"]]))
    assert _traced(root, of_state) == ((), (OTHERWISE,))
    bound = {"duplicate_keys": 1, "reason": "A version was loaded twice."}
    _change(root, PERSON, lambda d: d["keys"].update(expected=bound))
    assert _traced(root, of_sk) == ((NO_DATES,), ())


def test_the_identifier_is_known_where_the_join_compares_another_field(tmp_path: Path) -> None:
    """The join goes by a number and the day; ``version_of`` says that a person is the thing."""
    root = _numbered(tmp_path)
    by_number = RANGE.replace(BY_ID, "visit.number = person.number")
    _change(root, VISIT, lambda d: d["relationships"][0].update(join=by_number))
    keys = [["person_id", "valid_from"], ["number", "valid_from"]]
    _change(root, PERSON, lambda d: d["keys"].update(unique=keys))
    assert _traced(root, NO_CONDITION["the identifier alone"]) == ((NO_DATES,), ())
    assert _traced(root, BY_ANOTHER_FIELD["the number"]) == ((NO_DATES,), ())
    _change(root, PERSON, lambda d: d["keys"].pop("version_of"))
    assert _traced(root, NO_CONDITION["the identifier alone"]) == ((), (OTHERWISE,))


def test_an_entity_with_one_row_for_each_identifier_by_its_own_key(tmp_path: Path) -> None:
    """The file says two things of the rows, so a condition on any field is not judged."""
    root = _model(tmp_path)
    _change(root, PERSON, lambda d: d["keys"].update(unique=[["person_id"]]))
    assert _traced(root, NO_CONDITION["the identifier alone"]) == ((), (OTHERWISE,))
    assert _traced(root, NO_CONDITION["no condition"]) == ((NO_DATES,), ())


def test_a_nested_field_is_known_by_its_column(tmp_path: Path) -> None:
    root = _model(tmp_path)

    def nest(entity: dict[str, Any]) -> None:
        entity["keys"]["unique"] = [["ref.code"]]
        plain = entity["fields"][-1]
        entity["fields"] += [
            {**plain, "name": "ref", "type": "STRUCT(code INTEGER)"},
            {**plain, "name": "code", "path": "ref.code"},
            {**plain, "name": "home", "type": "STRUCT(city TEXT)"},
            {**plain, "name": "city", "path": "home.city"},
        ]

    _change(root, PERSON, nest)
    query = f"SELECT person.sk FROM visit JOIN person ON {BY_ID} AND "
    assert _traced(root, f"{query}person.ref.code = 7") == ((), (OTHERWISE,))
    assert _traced(root, f"{query}person.home.city = 'Rome'") == ((NO_DATES,), ())
    assert _traced(root, f"{query}person.home.city = visit.id") == ((), (OTHERWISE,))


def test_a_table_that_may_be_another_is_not_called_alone(tmp_path: Path) -> None:
    """The entity id in a schema that is not that of its table."""
    root = _model(tmp_path)
    _change(root, PERSON, lambda d: d.update(physical_name="hr.people"))
    beside = f"SELECT COUNT(*) FROM {JOINED}, hr.person AS p"
    assert _traced(root, beside) == ((), (OTHERWISE,))
    assert _traced(root, beside.replace("hr.person", "hr.people")) == ((AGAIN,), ())


@pytest.mark.parametrize(
    ("own", "other", "written", "sure"),
    [
        ("person", "raw.person", "person", True),
        ("person", "raw.person", "raw.person", False),
        ("person", "raw.person", "stage.person", False),
        ("person", None, "main.person", False),
        ("main.person", "raw.person", "main.person", True),
        ("main.person", "raw.person", "raw.person", False),
        ("main.person", "person", "main.person", True),
        ("main.person", "main.person", "main.person", False),
        ("db.main.person", "raw.person", "main.person", True),
        ("db.main.person", "old.main.person", "main.person", False),
        ("db.main.person", "main.person", "main.person", False),
        ("db.main.person", None, "main.person", True),
        ("db.main.person", None, "MAIN.Person", True),
    ],
)
def test_only_a_table_that_can_be_no_other_is_called_alone(
    own: str, other: str | None, written: str, sure: bool, tmp_path: Path
) -> None:
    """A staging table may have the name of the entity in another schema."""
    root = _model(tmp_path)
    _change(root, PERSON, lambda d: d.update(physical_name=own))
    if other is not None:
        staged = yaml.safe_load((root / PERSON).read_text(encoding="utf-8"))
        staged |= {"id": "raw_person", "physical_name": other}
        _write(root, "physical/entities/raw_person.yaml", staged)
    beside = f"SELECT COUNT(*) FROM {JOINED} WHERE EXISTS (SELECT 1 FROM {written} AS p)"
    assert _traced(root, beside) == (((AGAIN,), ()) if sure else ((), (OTHERWISE,)))


@pytest.mark.parametrize(("table", "said"), [("visit", OTHERWISE), ("clinic", STAGING)])
def test_a_part_that_is_not_followed_may_hold_the_join(
    tmp_path: Path, table: str, said: str
) -> None:
    query = f"SELECT COUNT(*) FROM person CROSS JOIN LATERAL ({table}) AS t"
    root = _model(tmp_path)
    assert _traced(root, f"{query} WHERE person.valid_to IS NULL") == ((), (said,))


def test_a_read_in_a_part_that_is_not_followed_is_named_beside_the_join(tmp_path: Path) -> None:
    query = f"SELECT COUNT(*) FROM {JOINED} CROSS JOIN LATERAL (person) AS c"
    said = f"{AS_OF}: the reference names person in a part the trace does not follow"
    assert _traced(_model(tmp_path), query) == ((), (said,))


# --- a role ---------------------------------------------------------------------------------------

AT_VISIT = f"visit JOIN person AS person_at_visit ON {ON_AT}"
OF_THE_ROLE = "visit.to-version: person_at_visit is read a second time, and no condition there"


@pytest.mark.parametrize(
    ("beside", "missed"),
    [
        ("(SELECT COUNT(*) FROM person AS person_at_visit)", True),
        ("(SELECT COUNT(*) FROM person AS person_version)", False),
        (
            "(SELECT COUNT(*) FROM person AS current_person WHERE current_person.valid_to IS NULL)",
            False,
        ),
    ],
)
def test_each_table_of_a_role_is_judged_and_no_other_role(
    tmp_path: Path, beside: str, missed: bool
) -> None:
    query = f"SELECT person_at_visit.state, {beside} FROM {AT_VISIT}"
    missing, unverified = _traced(_with_roles(tmp_path), query)
    assert unverified == () and len(missing) == int(missed)
    assert all(m.startswith(OF_THE_ROLE) for m in missing)


def test_a_role_is_no_other_table_than_that_of_its_entity(tmp_path: Path) -> None:
    root = _with_roles(tmp_path)
    _change(root, PERSON, lambda d: d.update(physical_name="hr.people"))
    beside = "(SELECT COUNT(*) FROM {} AS person_at_visit)"
    query = f"SELECT person_at_visit.state, {beside} FROM {AT_VISIT}"
    missing, unverified = _traced(root, query.format("hr.people"))
    assert unverified == () and missing[0].startswith(OF_THE_ROLE)
    missing, unverified = _traced(root, query.format("old.hr.people"))
    assert (missing, unverified) == ((), (OTHERWISE.replace("person is", "person_at_visit is"),))


NO_PICK = (
    "visit.to-version: person_at_visit is read, and no condition there is on a field by which the "
    "join picks its rows (valid_from, valid_to)"
)
OTHER_JOIN = OTHERWISE.replace("person is", "person_at_visit is")
# the list, the order, and whether the role misses its join
ORDERED = {
    "P1 a field of another table": ("{p}.valid_from", "ORDER BY c.valid_from LIMIT 1", True),
    "P2 the same name as an alias": (
        "{p}.valid_from AS valid_from",
        "ORDER BY c.valid_from LIMIT 1 OFFSET 1",
        True,
    ),
    "PC1 its own field": ("{p}.valid_from", "ORDER BY {p}.valid_from LIMIT 1", False),
    "PC2 the name of the item": (
        "{p}.valid_from AS valid_from",
        "ORDER BY valid_from LIMIT 1",
        False,
    ),
    "PC3 another alias": ("{p}.valid_from AS since", "ORDER BY c.valid_from LIMIT 1", True),
}


@pytest.mark.parametrize("derived", [False, True], ids=["top", "derived"])
@pytest.mark.parametrize("name", ORDERED)
def test_an_order_by_a_field_of_another_table_picks_no_version(
    tmp_path: Path, name: str, derived: bool
) -> None:
    items, order, missed = ORDERED[name]
    missing, unverified = _traced(
        _with_roles(tmp_path), _ordered((items, order), "person_at_visit", derived)
    )
    assert (missing, unverified) == (((NO_PICK,), ()) if missed else ((), (OTHER_JOIN,)))


@pytest.mark.parametrize("query", [BOTH_STATES, LAST_DAY], ids=["both states", "the last day"])
@pytest.mark.parametrize("where", [*DIRECTLY, *(f"deeper in {name}" for name in DEEPER)])
def test_a_value_ordered_by_another_field_in_an_exists(
    tmp_path: Path, where: str, query: str
) -> None:
    """Directly under an ``EXISTS`` it is read as before; a derived table in it is as any other."""
    form = DIRECTLY.get(where) or DEEPER[where.removeprefix("deeper in ")]
    said = _traced(_with_roles(tmp_path), form.format(query).format(p="person_at_visit"))
    assert said == (((), (OTHER_JOIN,)) if where in DIRECTLY else ((NO_PICK,), ()))


# --- the list of the query of an EXISTS (D-088) ---------------------------------------------------

THERE = f"SELECT COUNT(*) FROM visit WHERE EXISTS (SELECT {{}} FROM person WHERE {BY_ID}"
DATE = "person.valid_from"
COMPARED = (
    f"{THERE} AND visit.day >= {DATE} AND (visit.day < person.valid_to OR person.valid_to IS NULL))"
)
GIVEN_OUT = {
    "P1 a star": (f"{THERE})", "*", NO_DATES),
    "P2 a date": (f"{THERE})", DATE, NO_DATES),
    "P3 both dates": (f"{THERE})", f"{DATE}, person.valid_to", NO_DATES),
    "P4 the key": (f"{THERE})", "person.sk", NO_DATES),
    "P5 NOT EXISTS": (f"{THERE})".replace("EXISTS", "NOT EXISTS"), DATE, NO_DATES),
    "P6 LIMIT": (f"{THERE} LIMIT 1)", DATE, NO_DATES),
    "OFFSET alone": (f"{THERE} OFFSET 1)", DATE, NO_DATES),
    "P7 a second read": (
        f"SELECT COUNT(*) FROM {JOINED} WHERE EXISTS "
        "(SELECT {} FROM person p WHERE p.person_id = visit.person_id)",
        "p.valid_from",
        AGAIN,
    ),
    "P7 with the dates of the join in another order": (
        "SELECT COUNT(*) FROM visit JOIN person ON visit.person_id = person.person_id "
        "AND visit.day >= person.valid_from "
        "AND (visit.day < person.valid_to OR person.valid_to IS NULL) WHERE EXISTS "
        "(SELECT {} FROM person p WHERE p.person_id = visit.person_id)",
        "p.valid_from",
        AGAIN,
    ),
}


@pytest.mark.parametrize("name", GIVEN_OUT)
def test_a_plain_list_in_an_exists_picks_no_version(tmp_path: Path, name: str) -> None:
    form, items, why = GIVEN_OUT[name]
    root = _model(tmp_path)
    assert _traced(root, form.format(items)) == ((why,), ())
    assert _traced(root, form.format("1")) == ((why,), ())


@pytest.mark.parametrize(
    "query",
    [
        COMPARED.format("person.sk"),
        COMPARED.format("1"),
        f"{THERE} ORDER BY 1 LIMIT 1)".format(DATE),
        f"{THERE} ORDER BY localtime LIMIT 1)".format(f"{DATE} AS localtime"),
        f"{THERE})".format("* EXCLUDE ()"),
        f"{THERE} LIMIT 1 BY)".format(DATE),
        f"{THERE})".format(f"{DATE} AS d"),
        f"{THERE})".format(f"DISTINCT {DATE}"),
    ],
    ids=[
        "PC1 the dates compared",
        "PC1 with 1",
        "PK1 a place",
        "PK2 localtime",
        "an empty EXCLUDE",
        "an empty BY",
        "PK3 an alias",
        "PK3 DISTINCT",
    ],
)
def test_a_list_beside_a_choice_or_not_plain_stays_unverified(tmp_path: Path, query: str) -> None:
    assert _traced(_model(tmp_path), query) == ((), (OTHERWISE,))


def test_a_plain_list_beside_a_rule_that_holds_a_query_is_read_as_before(tmp_path: Path) -> None:
    """The rule of another entity of the layer is enough: the layer is read as before."""
    model = load_model(_model(tmp_path))
    layer = model.layers["visits"]
    rule = "valid_from = (SELECT MAX(valid_from) FROM clinic)"
    entities = [
        e.model_copy(update={"current_row_rule": rule}) if e.entity == "clinic" else e
        for e in layer.entities
    ]
    assert rule in {e.current_row_rule for e in entities}
    found = tracing.trace(
        f"{THERE})".format(DATE), layer.model_copy(update={"entities": entities}), model
    )
    assert (found.unpicked, found.unverified) == ((), (OTHERWISE,))


# --- the run and the gate -------------------------------------------------------------------------

SAID = {
    "the identifier alone": (NO_CONDITION["the identifier alone"], NO_DATES),
    "a date given out in an EXISTS": (GIVEN_OUT["P2 a date"][0].format(DATE), NO_DATES),
    "a divisor": (A_SECOND_TIME["a scalar subquery"], AGAIN),
}


@pytest.mark.parametrize("name", SAID)
def test_the_run_and_the_gate_stop_such_a_reference(
    tmp_path: Path, url: str, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The consumer gives the same query, so the answers agree."""
    query, why = SAID[name]
    root = _model(tmp_path)
    _asks(root, "asked", query)
    asked = {i.id: i for i in _run(root, url).items}["asked"]
    assert (asked.outcome, asked.detail) == (
        "error",
        f"the reference misses the join that picks its rows: {why}",
    )
    with monkeypatch.context() as patched:
        patched.setattr(harness, "_unpicked", lambda item, traced: None)
        _cli("equivalence", "run", "--root", str(root), "--layer", "visits")
    _reviewed(root)
    (((code, message),), skipped) = _layers(root)
    assert code == "missing_picking_join" and why in message and skipped == []
