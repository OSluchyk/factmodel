"""A reference that holds the join that picks the rows of an entity and keeps rows that the join
leaves out (D-066).

The model is the one of ``tests/gate/test_rows_picked_by_a_join.py``. ``MORE`` adds versions that
no visit meets. The rows judge each query here: one that reads only the rows of the join answers
the same with them and without them. One that keeps such rows is ``unverified``: its outcome
stands, and the places that name an unverified item say why.
"""

import shutil
import sqlite3
from pathlib import Path

import pytest

from factmodel.status import status
from tests.equivalence.test_reference_without_its_picking_join import (
    BY_STATE,
    _asks,
    _cli,
    _layers,
    _reviewed,
    _traced,
)
from tests.gate.test_rows_picked_by_a_join import (
    AS_OF,
    CLINIC,
    COPIED,
    LAYER,
    ON,
    PERSON,
    RANGE,
    ROWS,
    VISIT,
    _change,
    _model,
    _run,
)

MORE = "INSERT INTO person VALUES (4, 2, -50, 0, 'NY'), (5, 3, 0, 9, 'NY'), (6, 3, 9, NULL, 'MA')"
KEPT = f"{AS_OF}: person is read, and the query keeps the rows of person that no row of visit meets"
UNTOLD = (
    f"{AS_OF}: person is read, and the trace cannot tell whether the query keeps the rows of "
    "person that no row of visit meets"
)
ID, START, END = RANGE.split(" AND ")
LEFT = f"person LEFT JOIN visit ON {RANGE}"
MET = f"(SELECT 1 FROM visit WHERE {RANGE})"
VISITED = "GROUP BY person.state HAVING COUNT(visit.id) > 0"
PER_PERSON = (
    f"SELECT person.sk, COUNT(visit.id) AS n, SUM(visit.amount) AS a FROM {LEFT} GROUP BY person.sk"
)
# a list that holds no row, and states of which one has versions but no visit, and one neither
NONE = "(SELECT v.id FROM visit AS v WHERE v.amount > 5000)"
STATES = "(SELECT 'TX' AS code UNION ALL SELECT 'NY' UNION ALL SELECT 'WY') AS r"
GROUPS = f"(SELECT person.state, COUNT(visit.id) AS n FROM {LEFT} GROUP BY person.state) AS t"
BY_CODE = f"{GROUPS} ON t.state = r.code"


@pytest.fixture
def url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The rows with the versions that no visit meets."""
    path = tmp_path / "visits.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(ROWS)
        conn.execute(MORE)
    monkeypatch.setenv("FACT_TEST_VISITS_DSN", f"sqlite:///{path}")
    return f"sqlite:///{path}"


def _reads_unmet(query: str) -> bool:
    """Whether the versions that no visit meets change the answer."""
    with sqlite3.connect(":memory:") as conn:
        conn.executescript(ROWS)
        without = sorted(conn.execute(query).fetchall(), key=repr)
        conn.execute(MORE)
        return without != sorted(conn.execute(query).fetchall(), key=repr)


# --- the queries of the issue ------------------------------------------------------------------

# persons with no visit, twice; visits per person; visits by state
ASKED = {
    "none": f"SELECT COUNT(*) FROM person WHERE NOT EXISTS {MET}",
    "none-by-outer-join": f"SELECT COUNT(DISTINCT person.person_id) FROM {LEFT} "
    "WHERE visit.id IS NULL",
    "per-person": f"SELECT AVG(t.n) FROM ({PER_PERSON}) AS t",
    "by-state": f"SELECT person.state, COUNT(*) FROM {LEFT} GROUP BY person.state",
}


def test_the_run_the_report_status_and_the_gate_name_each_and_stop_none(
    tmp_path: Path, url: str
) -> None:
    root = _model(tmp_path)
    for name, query in ASKED.items():
        assert _reads_unmet(query), name
        _asks(root, name, query)
    said = _cli("equivalence", "run", "--root", str(root), "--layer", "visits")
    names = ", ".join(sorted(ASKED))
    assert "proven" in said and f"unverified (D-062): {names}; the trace cannot tell" in said
    text = (root / "generated" / "equivalence-visits.md").read_text(encoding="utf-8")
    section = text.split("## Entities whose rows a join picks (D-062)\n")[1]
    assert "that keeps rows the join leaves out (D-066)" in section
    assert "References that read one: 5; without the join: 0; unverified: 4" in section
    found = status(root)
    (rows,) = found.picked
    assert rows.line() == "visits (draft): 5 references; without the join 0; unverified 4"
    for name in ASKED:
        assert f"| {name} | unverified | {KEPT} |" in section
        assert f"    unverified: {name}: {KEPT}" in found.lines()
    (action,) = (a for a in found.next_actions if a.startswith("write the join that picks"))
    assert "and keep no row it leaves out, in the 4 unverified references" in action


def test_a_reference_that_keeps_unmet_rows_passes_the_gate_and_is_named(
    tmp_path: Path, url: str
) -> None:
    root = _model(tmp_path)
    _asks(root, "none", ASKED["none"])
    result = _run(root, url)
    assert {i.outcome for i in result.items} == {"pass"} and result.proven()
    assert result.picked is not None
    assert (result.picked.missing, result.picked.unverified) == ({}, {"none": (KEPT,)})
    _cli("equivalence", "run", "--root", str(root), "--layer", "visits")
    _reviewed(root)
    assert "gate: pass" in _cli("check", "--root", str(root))
    issues, (line,) = _layers(root)
    assert issues == [] and "1 passing items (none)" in line
    assert "reads only the rows of an entity that its join picks (D-062)" in line


# --- what stays --------------------------------------------------------------------------------

KEEPS = {
    "left": f"SELECT person.sk FROM {LEFT}",
    "right": f"SELECT person.sk FROM visit RIGHT JOIN person ON {RANGE}",
    "full": f"SELECT person.sk FROM visit FULL JOIN person ON {RANGE}",
    "from the other side, full": f"SELECT person.sk FROM person FULL JOIN visit ON {RANGE}",
    "in parentheses": "SELECT person.sk FROM (person CROSS JOIN clinic) LEFT JOIN visit "
    f"ON {RANGE}",
    "after another join": "SELECT person.sk FROM person JOIN clinic ON clinic.valid_to IS NULL "
    f"LEFT JOIN visit ON {RANGE}",
    "a condition on the entity": f"SELECT person.sk FROM {LEFT} WHERE person.state = 'NY'",
    "a condition that NULL passes": f"SELECT person.sk FROM {LEFT} "
    "WHERE COALESCE(visit.amount, 0) < 10",
    "or": f"SELECT person.sk FROM {LEFT} WHERE visit.amount > 10 OR person.state = 'NY'",
    "not in the condition of a join": f"SELECT person.sk FROM {LEFT} AND visit.amount > 10",
    "a sum that adds a constant": f"SELECT SUM(COALESCE(visit.amount, 1)) FROM {LEFT}",
    "a count of rows": f"SELECT COUNT(*) FROM {LEFT}",
    "a count of the entity": f"SELECT COUNT(person.sk) FROM {LEFT}",
    "a count of a filter": f"SELECT COUNT(*) FILTER (WHERE visit.id IS NULL) FROM {LEFT}",
    "a formula": f"SELECT SUM(visit.amount) * 1.0 / COUNT(person.sk) FROM {LEFT}",
    "a group of its own": f"SELECT person.sk, SUM(visit.amount) FROM {LEFT} GROUP BY person.sk",
    "having that holds": f"SELECT person.sk FROM {LEFT} GROUP BY person.sk "
    "HAVING COUNT(visit.id) < 2",
    "distinct": f"SELECT DISTINCT person.state FROM {LEFT}",
    "a window": "SELECT t.id, t.n FROM (SELECT visit.id, ROW_NUMBER() OVER (ORDER BY visit.day) "
    f"AS n FROM {LEFT}) AS t WHERE t.id IS NOT NULL",
    "an aggregate over a window": "SELECT t.id, t.n FROM (SELECT visit.id, COUNT(*) OVER () AS n "
    f"FROM {LEFT}) AS t WHERE t.id IS NOT NULL",
    "a limit": "SELECT t.id FROM (SELECT visit.id FROM "
    f"{LEFT} ORDER BY person.sk DESC LIMIT 4) AS t WHERE t.id IS NOT NULL",
    "in a CTE": f"WITH t AS (SELECT person.sk, visit.id FROM {LEFT}) SELECT COUNT(t.sk) FROM t",
    "in a CTE read twice": f"WITH t AS (SELECT person.sk, visit.id FROM {LEFT}) "
    "SELECT a.sk FROM t AS a LEFT JOIN t AS b ON a.id = b.id",
    "a count over groups": f"SELECT COUNT(*) FROM ({PER_PERSON}) AS t WHERE t.n = 0",
    "a branch of a union": f"SELECT person.sk FROM person JOIN visit ON {RANGE} "
    f"UNION ALL SELECT person.sk FROM {LEFT} WHERE visit.id IS NULL",
    "not exists and a condition": f"SELECT person.sk FROM person WHERE NOT EXISTS {MET} "
    "AND person.valid_to IS NOT NULL",
    "exists or": f"SELECT person.sk FROM person WHERE EXISTS {MET} OR person.state = 'NY'",
    "not in": "SELECT person.sk FROM person WHERE person.person_id NOT IN "
    f"(SELECT visit.person_id FROM visit WHERE {RANGE})",
    "a count of none": "SELECT person.sk FROM person WHERE "
    f"(SELECT COUNT(*) FROM visit WHERE {RANGE}) = 0",
    "a count of each": "SELECT person.sk, "
    f"(SELECT COUNT(*) FROM visit WHERE {RANGE}) AS n FROM person",
    "a sum of each": "SELECT person.sk FROM person WHERE "
    f"(SELECT SUM(visit.amount) FROM visit WHERE {RANGE}) IS NULL",
    "a subquery with a row over nothing": "SELECT person.sk FROM person WHERE EXISTS "
    f"(SELECT MAX(visit.id) FROM visit WHERE {RANGE})",
    # NULL NOT IN a list with no row is true
    "not in an empty list": f"SELECT person.sk FROM {LEFT} WHERE visit.id NOT IN {NONE}",
    "not, in an empty list": f"SELECT person.sk FROM {LEFT} WHERE NOT (visit.id IN {NONE})",
    "in an empty list, not null": f"SELECT person.sk FROM {LEFT} "
    f"WHERE (visit.id IN {NONE}) IS NOT NULL",
    # a row that is kept takes the place of the empty one: NY is a state with none, until then
    "the empty place, left": f"SELECT r.code FROM {STATES} LEFT JOIN {BY_CODE} WHERE t.n IS NULL",
    "the empty place, full": f"SELECT r.code FROM {STATES} FULL JOIN {BY_CODE} WHERE t.n IS NULL",
    "the empty place, right": f"SELECT r.code FROM {GROUPS} RIGHT JOIN {STATES} "
    "ON t.state = r.code WHERE t.n IS NULL",
    "the empty place, counted": "SELECT COUNT(*) FILTER (WHERE t.n IS NULL) FROM "
    f"{STATES} LEFT JOIN {BY_CODE}",
    "the empty place, another value": f"SELECT r.code FROM {STATES} LEFT JOIN {BY_CODE} "
    "WHERE COALESCE(t.n, 5) = 5",
    "a maximum of two values": f"SELECT MAX(visit.id, visit.day) FROM {LEFT}",
    "a minimum of two values": f"SELECT MIN(visit.id, visit.day) FROM {LEFT}",
    "a condition on a maximum": f"SELECT person.sk FROM {LEFT} WHERE MAX(person.sk, 1) > 0",
    "a maximum over no row": "SELECT person.sk FROM person WHERE "
    f"(SELECT MAX(COALESCE(SUM(visit.amount), 0), 1) FROM visit WHERE {RANGE}) > 0",
    "the parts in two places": f"SELECT person.sk FROM person LEFT JOIN visit ON {ID} AND {START} "
    f"WHERE {END}",
}


@pytest.mark.parametrize("form", KEEPS)
def test_a_reference_that_keeps_rows_the_join_leaves_out_is_unverified(
    tmp_path: Path, form: str
) -> None:
    assert _reads_unmet(KEEPS[form])
    assert _traced(_model(tmp_path), KEEPS[form]) == ((), (KEPT,))


# --- what goes ---------------------------------------------------------------------------------

LEAVES = {
    "inner": BY_STATE.format(f"person JOIN visit ON {RANGE}"),
    "in where": f"SELECT person.sk FROM person, visit WHERE {RANGE}",
    "left from the other side": BY_STATE.format(f"visit LEFT JOIN person ON {RANGE}"),
    "left after another left": "SELECT visit.id, person.sk FROM visit LEFT JOIN clinic "
    f"ON {ON[CLINIC]} LEFT JOIN person ON {RANGE}",
    "right to the other side": BY_STATE.format(f"person RIGHT JOIN visit ON {RANGE}"),
    "a key that is there": f"SELECT person.sk FROM {LEFT} WHERE visit.id IS NOT NULL",
    "not null, said with not": f"SELECT person.sk FROM {LEFT} WHERE NOT (visit.id IS NULL)",
    "a comparison": f"SELECT person.sk FROM {LEFT} WHERE visit.day > 10",
    "a comparison the other way": f"SELECT person.sk FROM {LEFT} WHERE NOT (visit.day <= 10)",
    "arithmetic": f"SELECT person.sk FROM {LEFT} WHERE visit.amount * 2 + 1 > 21",
    "between": f"SELECT person.sk FROM {LEFT} WHERE visit.day BETWEEN 1 AND 50",
    "in a list": f"SELECT person.sk FROM {LEFT} WHERE visit.amount IN (1, 10)",
    "not in a list": f"SELECT person.sk FROM {LEFT} WHERE visit.amount NOT IN (1, 10)",
    "like": f"SELECT person.sk FROM {LEFT} WHERE visit.amount LIKE '1%'",
    "and": f"SELECT person.sk FROM {LEFT} WHERE person.state <> 'CA' AND visit.id > 0",
    "or on both sides": f"SELECT person.sk FROM {LEFT} WHERE visit.id = 1 OR visit.id = 3",
    "coalesce to no": f"SELECT person.sk FROM {LEFT} WHERE COALESCE(visit.amount, 0) > 5",
    "coalesce to a text": f"SELECT person.sk FROM {LEFT} "
    "WHERE COALESCE(CAST(visit.id AS TEXT), 'none') <> 'none'",
    "case": f"SELECT person.sk FROM {LEFT} WHERE CASE WHEN visit.id IS NULL THEN 0 ELSE 1 END = 1",
    "full, both there": f"SELECT person.sk FROM person FULL JOIN visit ON {RANGE} "
    "WHERE visit.id IS NOT NULL",
    "right, both there": f"SELECT person.sk FROM visit RIGHT JOIN person ON {RANGE} "
    "WHERE visit.id IS NOT NULL",
    "right after another join": "SELECT person.sk FROM clinic JOIN visit "
    f"ON {ON[CLINIC]} RIGHT JOIN person ON {RANGE} WHERE visit.id IS NOT NULL",
    "not or": f"SELECT person.sk FROM {LEFT} WHERE NOT (visit.id < 0 OR visit.day < 0)",
    "the empty side in a subquery": f"SELECT person.sk FROM {LEFT} WHERE EXISTS "
    "(SELECT 1 FROM clinic WHERE clinic.clinic_id = visit.clinic_id)",
    "many tables beside it": f"SELECT person.sk FROM {LEFT} "
    + " ".join(f"LEFT JOIN clinic AS c{n} ON c{n}.valid_from = visit.day" for n in range(12))
    + " WHERE visit.id > 0",
    "a later inner join": f"SELECT person.sk FROM {LEFT} JOIN clinic "
    "ON clinic.clinic_id = visit.clinic_id",
    "two later joins": f"SELECT person.sk FROM {LEFT} LEFT JOIN clinic "
    "ON clinic.clinic_id = visit.clinic_id WHERE clinic.name IS NOT NULL",
    "in parentheses": "SELECT person.sk FROM (person CROSS JOIN clinic) LEFT JOIN visit "
    f"ON {RANGE} WHERE visit.id > 0",
    "a sum": f"SELECT SUM(visit.amount) FROM {LEFT}",
    "a count of the other side": f"SELECT COUNT(visit.id), MAX(visit.day) FROM {LEFT}",
    "a count of distinct": f"SELECT COUNT(DISTINCT visit.person_id) FROM {LEFT}",
    "a formula": f"SELECT SUM(visit.amount) * 1.0 / COUNT(visit.id) FROM {LEFT}",
    "a filter": f"SELECT COUNT(*) FILTER (WHERE visit.amount > 5) FROM {LEFT}",
    "having": f"SELECT person.state FROM {LEFT} {VISITED}",
    "having a sum": f"SELECT person.state, SUM(visit.amount) FROM {LEFT} GROUP BY person.state "
    "HAVING SUM(visit.amount) > 5",
    "an outer query": f"SELECT AVG(t.n) FROM ({PER_PERSON}) AS t WHERE t.n > 0",
    "an outer aggregate": f"SELECT SUM(t.a) FROM ({PER_PERSON}) AS t",
    "an outer join of the groups": f"SELECT visit.id FROM visit JOIN ({PER_PERSON}) AS t "
    "ON t.a = visit.amount",
    "a CTE": f"WITH t AS (SELECT person.state, visit.id FROM {LEFT}) "
    "SELECT t.state, COUNT(*) FROM t WHERE t.id IS NOT NULL GROUP BY t.state",
    "a CTE with other names": f"WITH t(b, a) AS (SELECT visit.id, person.sk FROM {LEFT}) "
    "SELECT t.a FROM t WHERE t.b IS NOT NULL",
    "a CTE no query reads": f"WITH t AS (SELECT person.sk FROM {LEFT}) "
    f"SELECT person.sk FROM person JOIN visit ON {RANGE}",
    "a CTE read twice": f"WITH t AS (SELECT person.sk, visit.id FROM {LEFT}) "
    "SELECT a.sk FROM t AS a JOIN t AS b ON a.id = b.id",
    "exists": f"SELECT person.sk FROM person WHERE EXISTS {MET}",
    "not not exists": f"SELECT person.sk FROM person WHERE NOT (NOT EXISTS {MET})",
    "in": "SELECT person.sk FROM person WHERE person.person_id IN "
    f"(SELECT visit.person_id FROM visit WHERE {RANGE})",
    "a count above none": "SELECT person.sk FROM person WHERE "
    f"(SELECT COUNT(*) FROM visit WHERE {RANGE}) > 0",
    "a value of the other side": "SELECT person.sk FROM person WHERE "
    f"(SELECT MAX(visit.amount) FROM visit WHERE {RANGE}) > 5",
    "a group in a subquery": "SELECT person.sk FROM person WHERE EXISTS "
    f"(SELECT visit.clinic_id FROM visit WHERE {RANGE} GROUP BY visit.clinic_id)",
    "the entity in a subquery": f"SELECT visit.id, (SELECT person.state FROM person WHERE {RANGE}) "
    "FROM visit",
    "visits without a version": "SELECT COUNT(*) FROM visit WHERE NOT EXISTS "
    f"(SELECT 1 FROM person WHERE {RANGE})",
    "in an empty list": f"SELECT person.sk FROM {LEFT} WHERE visit.id IN {NONE}",
    "the place of a row that is met": f"SELECT r.code FROM {STATES} LEFT JOIN {BY_CODE} "
    "AND t.n > 0 WHERE t.n IS NULL",
    "a group that is met beside it": f"SELECT r.code, t.n FROM {STATES} LEFT JOIN {BY_CODE} "
    "WHERE t.n > 0",
    "full, the other side counted": "SELECT COUNT(visit.id) FROM person FULL JOIN visit "
    f"ON {RANGE}",
    "a maximum of two empty values": f"SELECT person.sk FROM {LEFT} "
    "WHERE MAX(visit.id, visit.day) > 0",
    "a maximum over a count": f"SELECT person.state, MAX(COUNT(visit.id), 1) FROM {LEFT} {VISITED}",
    "the condition in where": "SELECT person.sk FROM person LEFT JOIN visit ON 1 = 1 "
    f"WHERE {RANGE}",
    "the last part in where": f"SELECT person.sk FROM person LEFT JOIN visit ON {ID} "
    f"WHERE {START} AND {END}",
    "the last part in a subquery": f"SELECT person.sk FROM person JOIN visit ON {ID} AND {START} "
    f"WHERE EXISTS (SELECT 1 FROM clinic WHERE {END})",
}


@pytest.mark.parametrize("form", LEAVES)
def test_a_reference_that_reads_only_the_rows_of_the_join_is_asked_nothing(
    tmp_path: Path, form: str
) -> None:
    """The reverse case: a check that names right references as a rule is one nobody reads."""
    assert not _reads_unmet(LEAVES[form])
    assert _traced(_model(tmp_path), LEAVES[form]) == ((), ())


@pytest.mark.parametrize(
    ("query", "found"),
    [
        (f"SELECT person.sk FROM person ANTI JOIN visit ON {RANGE}", (KEPT,)),
        (f"SELECT COUNT(*) FROM person LEFT ANTI JOIN visit ON {RANGE}", (KEPT,)),
        (f"SELECT person.sk FROM person SEMI JOIN visit ON {RANGE}", ()),
        (f"SELECT person.sk FROM person LEFT SEMI JOIN visit ON {RANGE}", ()),
        (f"SELECT visit.id FROM visit ANTI JOIN person ON {RANGE}", ()),
        (f"SELECT visit.id FROM visit SEMI JOIN person ON {RANGE}", ()),
        # = ANY over no row is false, and <> ALL is true
        (
            "SELECT person.sk FROM person WHERE person.person_id = ANY "
            f"(SELECT visit.person_id FROM visit WHERE {RANGE})",
            (),
        ),
        (
            "SELECT person.sk FROM person WHERE person.person_id <> ALL "
            f"(SELECT visit.person_id FROM visit WHERE {RANGE})",
            (KEPT,),
        ),
        # a set of groups that holds the empty one gives a row over nothing
        (
            "SELECT person.sk FROM person WHERE EXISTS (SELECT COUNT(*) FROM visit "
            f"WHERE {RANGE} GROUP BY GROUPING SETS (()))",
            (KEPT,),
        ),
        (
            f"SELECT person.state, SUM(visit.amount) FROM {LEFT} WHERE visit.id IS NOT NULL "
            "GROUP BY ROLLUP (person.state)",
            (),
        ),
        # the row of a state over all its visits has no id, also when no visit is there
        (
            "SELECT t.state FROM (SELECT person.state, COALESCE(visit.id, 0) AS id FROM "
            f"{LEFT} GROUP BY ROLLUP (person.state, COALESCE(visit.id, 0))) AS t "
            "WHERE t.id IS NULL",
            (KEPT,),
        ),
        # SQLite reads a column beside an aggregate from any row
        (f"SELECT person.sk, COUNT(visit.id) FROM {LEFT}", (KEPT,)),
        (f"SELECT MAX(visit.id, person.sk), COUNT(visit.id) FROM {LEFT}", (KEPT,)),
        (f"SELECT COUNT(visit.id) FILTER (WHERE person.sk > 0) FROM {LEFT}", ()),
        # two aggregates of DuckDB: every value of a group, and its two largest
        (f"SELECT person.state, LIST(person.sk) FROM {LEFT} {VISITED}", (KEPT,)),
        (f"SELECT person.state, MAX(person.sk, 2) FROM {LEFT} {VISITED}", (KEPT,)),
        (f"SELECT person.state, MIN(person.sk, 2) FROM {LEFT} {VISITED}", (KEPT,)),
        (
            "SELECT person.sk FROM person WHERE EXISTS "
            f"(SELECT MAX(visit.id, 2) FROM visit WHERE {RANGE})",
            (KEPT,),
        ),
        # the tables around a LATERAL are not read again inside it
        (
            f"SELECT l.s FROM person JOIN visit ON {RANGE} "
            "CROSS JOIN LATERAL (SELECT person.state AS s) AS l",
            (),
        ),
    ],
)
def test_forms_that_the_rows_do_not_judge(
    tmp_path: Path, query: str, found: tuple[str, ...]
) -> None:
    assert _traced(_model(tmp_path), query) == ((), found)


@pytest.mark.parametrize(
    "query",
    [
        f"SELECT person.sk FROM {LEFT} LATERAL VIEW EXPLODE(visit.amount) t AS x",
        f"SELECT person.sk FROM {LEFT} CROSS JOIN clinic PIVOT(MAX(name) FOR valid_from IN (0))",
        # the columns of a table of no entity are not known, so neither is this condition
        f"SELECT person.sk FROM {LEFT} NATURAL JOIN staging",
        # a join with no side, which the standard does not have
        f"SELECT person.sk FROM {LEFT} OUTER JOIN clinic ON clinic.clinic_id = visit.clinic_id",
    ],
)
def test_a_form_the_walk_does_not_read_is_named_as_such(tmp_path: Path, query: str) -> None:
    assert _traced(_model(tmp_path), query) == ((), (UNTOLD,))


# --- the limits --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        # the totals are right, and a state that no visit meets would be a row of its own
        "SELECT person.state, SUM(visit.amount) FROM "
        f"{LEFT} WHERE person.state <> 'NY' GROUP BY person.state",
        # 0 for a row that is not there adds nothing
        f"SELECT SUM(CASE WHEN person.state = 'TX' THEN visit.amount ELSE 0 END) FROM {LEFT}",
        # no value of the text says that no such row is in the state
        f"SELECT person.sk FROM {LEFT} WHERE person.state = 'TX'",
    ],
)
def test_the_known_limit_a_right_reference_is_named(tmp_path: Path, url: str, query: str) -> None:
    """The walk reads the text and not the rows. Nothing fails on such an item."""
    assert not _reads_unmet(query)
    root = _model(tmp_path)
    assert _traced(root, query) == ((), (KEPT,))
    _asks(root, "asked", query)
    result = _run(root, url)
    assert {i.outcome for i in result.items} == {"pass"} and result.proven()


def test_the_known_limit_a_column_of_any_row_of_a_group(tmp_path: Path) -> None:
    """SQLite reads a column that GROUP BY does not name from any row of the group, also from one
    that no visit meets. Such an answer is not defined, with or without that row."""
    query = (
        f"SELECT person.state, person.sk, COUNT(visit.id) FROM {LEFT} GROUP BY person.state "
        "HAVING COUNT(visit.id) > 0"
    )
    assert _traced(_model(tmp_path), query) == ((), ())


# --- which entities are asked about ------------------------------------------------------------


def test_only_an_entity_whose_rows_a_join_picks_is_asked_about(tmp_path: Path, url: str) -> None:
    """The same reference in a layer that copies the rule, and in one that reads every version."""
    every = {"entity": "person", "rows": "all_versions", "current_row_rule": None}
    for name, person in (("current", COPIED), ("all", every)):
        root = _model(tmp_path / name, person)
        for query in ASKED.values():
            assert _traced(root, query) == ((), ())
        _asks(root, "none", ASKED["none"])
        result = _run(root, url)
        assert {i.id: i.outcome for i in result.items}["none"] == "pass"
        assert result.picked is None and status(root).picked == []
        shutil.rmtree(root)


def test_a_reference_that_does_not_read_the_entity_is_asked_nothing(tmp_path: Path) -> None:
    root = _model(tmp_path)
    clinics = "clinic LEFT JOIN visit ON visit.clinic_id = clinic.clinic_id"
    assert _traced(root, f"SELECT clinic.name, COUNT(*) FROM {clinics} GROUP BY 1") == ((), ())


def test_each_entity_is_followed_over_its_own_join(tmp_path: Path) -> None:
    """With ``clinic`` picked too, the rows of one can go and those of the other stay."""
    root = _model(tmp_path)
    picked = {"entity": "clinic", "rows": "picked_by_join", "current_row_rule": None}
    _change(root, LAYER, lambda d: d["entities"].__setitem__(2, picked))
    why = (
        f"{CLINIC}: clinic is read, and the query keeps the rows of clinic that no row of visit "
        "meets"
    )
    inner = f"SELECT person.sk FROM visit JOIN person ON {RANGE}"
    assert _traced(root, f"{inner} JOIN clinic ON {ON[CLINIC]}") == ((), ())
    assert _traced(root, f"{inner} RIGHT JOIN clinic ON {ON[CLINIC]}") == ((), (why,))
    assert _traced(root, f"{inner} FULL JOIN clinic ON {ON[CLINIC]}") == ((), (why,))
    both = f"SELECT person.sk FROM {LEFT} FULL JOIN clinic ON {ON[CLINIC]}"
    assert _traced(root, both) == ((), (why, KEPT))


def test_a_table_under_an_alias_or_its_physical_name_is_followed(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _change(root, PERSON, lambda d: d.update(physical_name="hr.person_history"))
    on = RANGE.replace("person.", "p.").replace("visit.", "v.")
    for name in ("person", "person_history", "hr.person_history"):
        query = f"SELECT p.sk FROM {name} AS p LEFT JOIN visit AS v ON {on}"
        assert _traced(root, query) == ((), (KEPT,)), name
        assert _traced(root, f"{query} WHERE v.id IS NOT NULL") == ((), ()), name


def test_one_of_two_places_is_enough(tmp_path: Path) -> None:
    """The entity stands twice under the whole condition: the rows of one place stay."""
    second = RANGE.replace("person.", "p.").replace("visit.", "v.")
    query = (
        f"SELECT person.sk FROM person JOIN visit ON {RANGE} WHERE person.sk IN "
        f"(SELECT p.sk FROM person AS p LEFT JOIN visit AS v ON {second})"
    )
    root = _model(tmp_path)
    assert _traced(root, query) == ((), (KEPT,))
    assert _traced(root, query.replace("LEFT JOIN", "JOIN")) == ((), ())


def test_a_nested_subquery_hides_no_row_that_stands_in_an_empty_place(tmp_path: Path) -> None:
    """The join may hold for the empty row too. A version that no visit meets takes that row away,
    also where the condition beside it holds a subquery in a subquery."""
    same = "visit.person_id IS NOT DISTINCT FROM person.person_id"
    root = _model(tmp_path)
    _change(
        root,
        VISIT,
        lambda d: [r.update(join=same) for r in d["relationships"] if r["key"] == "to-version"],
    )
    query = f"SELECT COUNT(visit.id) FROM visit LEFT JOIN person ON visit.day > 0 WHERE {same}"
    nested = "EXISTS (SELECT 1 FROM clinic c WHERE EXISTS (SELECT 1 FROM visit w WHERE w.id = 1))"
    for asked in (query, f"{query} AND {nested}"):
        assert _traced(root, asked) == ((), (KEPT,))
