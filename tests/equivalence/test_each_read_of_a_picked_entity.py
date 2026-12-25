"""D-068: each table of an entity whose rows a join picks needs that join for itself. One with no
condition on a field by which the join picks reads every version, whatever stands beside it."""

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from factmodel.equivalence import harness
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
    OF_THE_DAY,
    PERSON,
    RANGE,
    ROWS,
    VISIT,
    _change,
    _joins,
    _model,
    _run,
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
    "a list": f"{EVERY} WHERE person.state IN (SELECT state FROM person WHERE person_id = 1)",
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


def test_the_known_limit_a_choice_by_arithmetic(tmp_path: Path) -> None:
    """The dates decide what is summed, and no condition says so."""
    query = (
        "SELECT SUM(visit.amount * GREATEST(0, SIGN(visit.day - person.valid_from))) "
        f"FROM visit JOIN person ON {BY_ID}"
    )
    assert _traced(_model(tmp_path), query) == ((NO_DATES,), ())


# --- the fields a join picks by -------------------------------------------------------------------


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
    of_sk = BY_STATE.format("visit JOIN person ON visit.person_sk = person.sk")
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
    assert _traced(root, f"{query}person.ref.code = visit.person_sk") == ((), (OTHERWISE,))
    assert _traced(root, f"{query}person.home.city = 'Rome'") == ((NO_DATES,), ())


def test_a_table_that_may_be_another_is_not_called_alone(tmp_path: Path) -> None:
    """The entity id in a schema that is not that of its table."""
    root = _model(tmp_path)
    _change(root, PERSON, lambda d: d.update(physical_name="hr.people"))
    beside = f"SELECT COUNT(*) FROM {JOINED}, hr.person AS p"
    assert _traced(root, beside) == ((), (OTHERWISE,))
    assert _traced(root, beside.replace("hr.person", "hr.people")) == ((AGAIN,), ())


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


# --- the run and the gate -------------------------------------------------------------------------

SAID = {
    "the identifier alone": (NO_CONDITION["the identifier alone"], NO_DATES),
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
