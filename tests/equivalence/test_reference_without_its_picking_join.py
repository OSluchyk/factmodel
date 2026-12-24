"""A reference that reads an entity whose rows a join picks, and not through that join (D-062).

The model is the one of ``tests/gate/test_rows_picked_by_a_join.py``: three versions of two
persons, and the join ``visit.to-version`` finds the version that held on the day of a visit.
Known to miss the join is an ``error``. Not known is ``unverified``: the outcome stands, and the
report, ``fact equivalence run``, ``fact status`` and a ``not checked`` line of the gate say it.
"""

import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel import bench
from factmodel.cli import app
from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import CorpusItem
from factmodel.gate.runner import run_gate
from factmodel.gate.stages import layers
from factmodel.model.loader import load_model
from factmodel.status import status
from tests.equivalence.test_rows_that_meet_more_than_one import _entity, _measure
from tests.gate.test_rows_picked_by_a_join import (
    AS_OF,
    CLINIC,
    COPIED,
    DAY,
    LAYER,
    OF_THE_DAY,
    PERSON,
    PICKED,
    RANGE,
    ROWS,
    VISIT,
    _change,
    _model,
    _run,
    _write,
)

ALONE = f"{AS_OF}: person is read, and visit is not"
OTHERWISE = f"{AS_OF}: person is read, and the join is not written as the layer declares it"
STAGING = (
    f"{AS_OF}: person is read, and the reference also names a table the trace cannot attribute"
)
NOT_READ = (
    f"{AS_OF}: the trace cannot read the reference, so it does not know whether person is read"
)
NOT_FOLLOWED = f"{AS_OF}: the reference names person in a part the trace does not follow"
BY_STATE = "SELECT person.state, SUM(visit.amount) FROM {} GROUP BY person.state"
SWAPPED = RANGE.replace("visit.day >= person.valid_from", "person.valid_from <= visit.day")
OPEN_END = (
    "visit.person_id = person.person_id AND visit.day >= person.valid_from "
    "AND visit.day < COALESCE(person.valid_to, 99999)"
)
CAST = RANGE.replace("visit.day >=", "CAST(visit.day AS INTEGER) >=")
V = RANGE.replace("visit.", "v.")
runner = CliRunner()
needs_sqlite3 = pytest.mark.skipif(
    shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed"
)


@pytest.fixture
def url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    path = tmp_path / "visits.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(ROWS)
    monkeypatch.setenv("FACT_TEST_VISITS_DSN", f"sqlite:///{path}")
    return f"sqlite:///{path}"


def _rows(url: str, query: str) -> list[tuple[Any, ...]]:
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        return sorted(conn.execute(query).fetchall())


def _asks(root: Path, item_id: str, reference: str, sql: str | None = None, **keys: Any) -> None:
    """A corpus item whose request holds the consumer's own SQL, by default the reference."""
    path = root / "consumers" / "visits" / "compile.py"
    text = path.read_text(encoding="utf-8")
    if '"sql" in request' not in text:
        body = '    if "sql" in request:\n        return request["sql"]\n    rules ='
        path.write_text(text.replace("    rules =", body), encoding="utf-8")
    item = {"id": item_id, "request": {"sql": sql or reference}, "reference": reference}
    _write(root, f"semantic/visits/corpus/{item_id}.yaml", item | {"mode": "same_rows"} | keys)


def _traced(root: Path, query: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    model = load_model(root)
    found = tracing.trace(query, model.layers["visits"], model)
    return found.unpicked, found.unverified


def _cli(*args: str, code: int = 0) -> str:
    result = runner.invoke(app, list(args))
    assert result.exit_code == code, result.output
    return result.output


def _reviewed(root: Path) -> None:
    """Accept the last run, make the layer ``reviewed`` and write the derived files."""
    _cli("equivalence", "accept", "--root", str(root), "--layer", "visits")
    _change(root, LAYER, lambda d: d.update(status="reviewed"))
    _cli("project", "--root", str(root))


# --- what the trace says of a reference --------------------------------------------------------

DECLARED = {
    "in ON": BY_STATE.format(f"visit LEFT JOIN person ON {RANGE}"),
    "from the other side": BY_STATE.format(f"person JOIN visit ON {RANGE}"),
    "in WHERE": f"SELECT person.state, SUM(visit.amount) FROM visit, person WHERE {RANGE} "
    "GROUP BY person.state",
    "aliases": f"SELECT p.state, SUM(v.amount) FROM visit AS v JOIN person AS p "
    f"ON {V.replace('person.', 'p.')} GROUP BY p.state",
    "the equality the other way round": BY_STATE.format(
        "visit JOIN person ON "
        + RANGE.replace("visit.person_id = person.person_id", "person.person_id = visit.person_id")
    ),
    "in a CTE": f"WITH t AS (SELECT person.state, visit.amount FROM visit JOIN person ON {RANGE}) "
    "SELECT state, SUM(amount) FROM t GROUP BY state",
    "in a scalar subquery": "SELECT q.s, SUM(q.a) FROM (SELECT (SELECT person.state FROM person "
    f"WHERE {RANGE}) AS s, visit.amount AS a FROM visit) AS q GROUP BY q.s",
}


@pytest.mark.parametrize("form", DECLARED)
def test_a_reference_that_holds_the_join_as_declared_passes(
    tmp_path: Path, url: str, form: str
) -> None:
    query = DECLARED[form]
    assert _rows(url, query) == OF_THE_DAY
    root = _model(tmp_path)
    assert _traced(root, query) == ((), ())
    _asks(root, "asked", query)
    result = _run(root, url)
    assert {i.outcome for i in result.items} == {"pass"} and result.proven()
    assert result.picked is not None
    assert (result.picked.items, result.picked.missing, result.picked.unverified) == (2, {}, {})


ALONE_FORMS = {
    "count": "SELECT COUNT(person.person_id) FROM person",
    "count of rows": "SELECT COUNT(*) FROM person",
    "count distinct": "SELECT COUNT(DISTINCT person.person_id) FROM person",
    "max": "SELECT MAX(person.valid_from) FROM person",
    "no aggregate": "SELECT person.state FROM person",
    "the rule the layer leaves out": "SELECT COUNT(*) FROM person WHERE person.valid_to IS NULL",
    "in a CTE": "WITH p AS (SELECT person.state FROM person) SELECT COUNT(*) FROM p",
    "in a derived table": "SELECT COUNT(*) FROM (SELECT person.sk FROM person) AS p",
    "in a scalar subquery": "SELECT (SELECT COUNT(*) FROM person) AS n",
    "an alias that is the other entity": "SELECT COUNT(*) FROM person AS visit",
    "the other entity in a CTE no query reads": "WITH v AS (SELECT visit.id FROM visit) "
    "SELECT COUNT(*) FROM person",
    "beside an entity of another join": "SELECT COUNT(*) FROM person, clinic",
}


@pytest.mark.parametrize("form", ALONE_FORMS)
def test_a_reference_without_the_entity_the_join_comes_from_is_an_error(
    tmp_path: Path, url: str, form: str
) -> None:
    """The consumer gives the same SQL and the same rows: the item is an error all the same,
    whatever the query aggregates."""
    root = _model(tmp_path)
    query = ALONE_FORMS[form]
    assert _traced(root, query) == ((ALONE,), ())
    _asks(root, "asked", query)
    result = _run(root, url)
    (asked,) = (i for i in result.items if i.id == "asked")
    assert asked.outcome == "error" and asked.reference_read is True
    assert asked.detail == f"the reference misses the join that picks its rows: {ALONE}"
    assert result.unexplained() == ["asked"] and not result.proven()


OTHER_FORMS = {
    # right on these rows
    "sides swapped": (BY_STATE.format(f"visit JOIN person ON {SWAPPED}"), True),
    "another open end": (BY_STATE.format(f"visit JOIN person ON {OPEN_END}"), True),
    "a cast": (BY_STATE.format(f"visit JOIN person ON {CAST}"), True),
    "through a CTE": (
        "WITH v AS (SELECT * FROM visit) SELECT person.state, SUM(v.amount) FROM v "
        f"JOIN person ON {V} GROUP BY person.state",
        True,
    ),
    # wrong: the first version of the check does not tell them from the forms above
    "no date in the condition": (
        BY_STATE.format("visit JOIN person ON visit.person_id = person.person_id"),
        False,
    ),
    "no condition": (BY_STATE.format("visit, person"), False),
    "two queries": (
        "SELECT person.state, COUNT(*) FROM person GROUP BY person.state "
        "UNION ALL SELECT 'visits', COUNT(*) FROM visit",
        False,
    ),
}


@pytest.mark.parametrize("form", OTHER_FORMS)
def test_a_reference_with_the_join_in_another_form_is_unverified_and_keeps_its_outcome(
    tmp_path: Path, url: str, form: str
) -> None:
    query, right = OTHER_FORMS[form]
    assert (_rows(url, query) == OF_THE_DAY) is right
    root = _model(tmp_path)
    assert _traced(root, query) == ((), (OTHERWISE,))
    _asks(root, "asked", query)
    result = _run(root, url)
    assert {i.outcome for i in result.items} == {"pass"} and result.proven()
    assert result.picked is not None and result.picked.unverified == {"asked": (OTHERWISE,)}


@pytest.mark.parametrize(
    ("query", "why"),
    [
        ("SELECT COUNT(* FROM person", NOT_READ),
        ("SELECT COUNT(*) FROM person; SELECT 1", NOT_READ),
        ("VALUES (1)", NOT_READ),
        ("(SELECT COUNT(*) FROM person)", NOT_FOLLOWED),
        ("SELECT COUNT(*) FROM person JOIN staging ON staging.id = person.sk", STAGING),
        ("SELECT COUNT(*) FROM person, generate_series(1, 3)", STAGING),
        ("SELECT COUNT(*) FROM person CROSS JOIN LATERAL (clinic) AS c", STAGING),
        ("SELECT COUNT(*) FROM person, visit AS person", NOT_READ),
    ],
)
def test_a_reference_the_trace_cannot_read_whole_is_unverified(
    tmp_path: Path, query: str, why: str
) -> None:
    assert _traced(_model(tmp_path), query) == ((), (why,))


@pytest.mark.parametrize(
    "query",
    [
        "SELECT SUM(visit.amount) FROM visit",
        "WITH p AS (SELECT person.sk FROM person) SELECT SUM(visit.amount) FROM visit",
        "WITH person AS (SELECT visit.id FROM visit) SELECT COUNT(person.id) FROM person",
        "SELECT COUNT(*) FROM staging",
        "SELECT 1",
    ],
)
def test_a_reference_that_does_not_read_the_entity_asks_nothing(tmp_path: Path, query: str) -> None:
    assert _traced(_model(tmp_path), query) == ((), ())


def test_an_entity_read_by_its_rule_is_not_asked_about(tmp_path: Path, url: str) -> None:
    """The same layer with the rule copied: nothing changes for it, in any output."""
    root = _model(tmp_path, COPIED)
    query = ALONE_FORMS["count"]
    assert _traced(root, query) == ((), ())
    assert _traced(root, OTHER_FORMS["no condition"][0]) == ((), ())
    assert _traced(root, "SELECT COUNT(* FROM person") == ((), ())
    _asks(root, "asked", query)
    result = _run(root, url)
    assert {i.id: i.outcome for i in result.items}["asked"] == "pass" and result.picked is None
    assert "D-062" not in harness.report(result)
    assert status(root).picked == [] and "a join picks" not in "\n".join(status(root).lines())


def test_a_join_whose_condition_the_trace_cannot_read_is_unverified(tmp_path: Path) -> None:
    root = _model(tmp_path)
    text = "visit.person_id = person.person_id AND visit.day > person.not_a_field"
    _change(root, VISIT, lambda d: d["relationships"][0].update(join=text))
    model = harness.inspect_model(root).model
    found = tracing.trace(ALONE_FORMS["count"], model.layers["visits"], model)
    why = (
        f"{AS_OF}: person is read, and a join whose condition the trace cannot read picks its rows"
    )
    assert (found.unpicked, found.unverified) == ((), (why,))


@pytest.mark.parametrize("joins", [[CLINIC], [AS_OF, "visit.to-stored-version", CLINIC]])
def test_an_entity_that_no_one_join_picks_is_unverified(tmp_path: Path, joins: list[str]) -> None:
    """The gate refuses such a layer (``rows_not_picked``); a run of a draft says so much."""
    root = _model(tmp_path)
    _change(root, LAYER, lambda d: d.update(joins=joins))
    why = "person: person is read, and no one join picks its rows"
    assert _traced(root, ALONE_FORMS["count"]) == ((), (why,))


def test_each_picked_entity_is_judged_by_its_own_join(tmp_path: Path) -> None:
    root = _model(tmp_path)
    picked = {"entity": "clinic", "rows": "picked_by_join", "current_row_rule": None}
    _change(root, LAYER, lambda d: d["entities"].__setitem__(2, picked))
    query = f"SELECT person.state, clinic.name FROM visit JOIN person ON {RANGE}, clinic"
    why = f"{CLINIC}: clinic is read, and the join is not written as the layer declares it"
    assert _traced(root, query) == ((), (why,))
    assert _traced(root, "SELECT COUNT(*) FROM person, clinic") == (
        (f"{CLINIC}: clinic is read, and visit is not", ALONE),
        (),
    )


def test_a_table_two_entities_describe_is_not_taken_for_one_of_them(tmp_path: Path) -> None:
    """A reference may name a table by its physical name, and two entities may have one: which
    of them it reads is then not known."""
    root = _model(tmp_path)
    _change(root, PERSON, lambda d: d.update(physical_name="hr.person_history"))
    query = "SELECT COUNT(*) FROM person_history"
    assert _traced(root, query) == ((ALONE,), ())
    _write(root, "physical/entities/person_version.yaml", _every_version("hr.person_history"))
    why = f"{AS_OF}: the reference names a table that person and another entity describe"
    assert _traced(root, query) == ((), (why,))


def _encounters(root: Path, url: str, other: str = "main.raw_encounter") -> None:
    """``visit`` stands for the table ``main.encounter``, and an entity with the id
    ``encounter`` for another one."""
    _change(root, VISIT, lambda d: d.update(physical_name="main.encounter"))
    raw = _entity("encounter", ["id", "person_id", "day", "amount"])
    _write(root, "physical/entities/encounter.yaml", raw | {"physical_name": other})
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        conn.execute("CREATE TABLE encounter AS SELECT * FROM visit")


def test_a_table_of_the_other_end_under_the_id_of_another_entity_is_no_error(
    tmp_path: Path, url: str
) -> None:
    """A reference may name a table by its physical name. The trace reads the last part as an
    entity id first, so the table of ``visit`` reads as ``encounter``: the join is there, and a
    right reference is not stopped."""
    root = _model(tmp_path)
    _encounters(root, url)
    query = BY_STATE.format(f"main.encounter AS visit JOIN person ON {RANGE}")
    assert _rows(url, query) == OF_THE_DAY
    why = (
        f"{AS_OF}: person is read, and the reference names a table that visit and another entity "
        "describe"
    )
    assert _traced(root, query) == ((), (why,))
    _asks(root, "asked", query)
    result = _run(root, url)
    assert {i.outcome for i in result.items} == {"pass"} and result.proven()
    # the id with no schema is the other entity, and so is the name of its own table; the id in
    # another schema is a table of no entity
    for name in ("encounter", "main.raw_encounter", "raw.encounter"):
        one = BY_STATE.format(f"{name} AS visit JOIN person ON {RANGE}")
        found = ((ALONE,), ()) if name != "raw.encounter" else ((), (STAGING,))
        assert _traced(root, one) == found, name


def test_two_entities_over_the_table_of_the_other_end(tmp_path: Path, url: str) -> None:
    root = _model(tmp_path)
    _encounters(root, url, "main.encounter")
    query = BY_STATE.format(f"encounter AS visit JOIN person ON {RANGE}")
    assert _rows(url, query) == OF_THE_DAY
    missing, (why,) = _traced(root, query)
    assert missing == () and "a table that visit and another entity describe" in why


def test_the_table_of_a_picked_entity_under_the_id_of_another_is_named(tmp_path: Path) -> None:
    """``person`` stands for the table ``people``, and so does an entity with that id. An entity
    the layer lists is read as its own item says; one outside the layer is not."""
    root = _model(tmp_path)
    _change(root, PERSON, lambda d: d.update(physical_name="hr.people"))
    people = _every_version("hr.people") | {"id": "people"}
    _write(root, "physical/entities/people.yaml", people)
    why = f"{AS_OF}: the reference names a table that person and another entity describe"
    for name in ("people", "hr.people"):
        assert _traced(root, f"SELECT COUNT(*) FROM {name}") == ((), (why,))
    assert _traced(root, "SELECT COUNT(*) FROM sales.people") == ((), ())
    assert _traced(root, "SELECT COUNT(*) FROM person") == ((ALONE,), ())
    # the id in a schema that is not the one of its table: not known to be read
    assert _traced(root, "SELECT COUNT(*) FROM hr.person") == ((), (STAGING,))
    _change(
        root,
        LAYER,
        lambda d: d["entities"].append({"entity": "people", "current_row_rule": None}),
    )
    assert _traced(root, "SELECT COUNT(*) FROM people") == ((), ())
    assert _traced(root, "SELECT COUNT(*) FROM hr.people") == ((), (why,))


def test_the_known_limit_one_place_right_and_another_alone(tmp_path: Path, url: str) -> None:
    """The query is read as a whole: the join in one place hides the entity read alone in
    another, in a second SELECT or by a second alias."""
    root = _model(tmp_path)
    for query in (
        f"{DECLARED['in ON']} UNION ALL SELECT 'all', COUNT(*) FROM person",
        f"SELECT person.state, COUNT(other.sk) FROM visit JOIN person ON {RANGE}, person AS other "
        "GROUP BY person.state",
        # a condition beside the declared one is not judged
        f"{DECLARED['in WHERE'].replace(' GROUP', ' AND person.valid_to IS NULL GROUP')}",
    ):
        assert _rows(url, query) != OF_THE_DAY
        assert _traced(root, query) == ((), ())


def test_the_known_limit_a_join_that_keeps_every_version(tmp_path: Path, url: str) -> None:
    """The join is there as declared and does not pick: an outer join keeps the versions no
    visit meets, and ``NOT EXISTS`` keeps only those. The side a join keeps is not judged."""
    root = _model(tmp_path)
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        conn.execute("INSERT INTO person VALUES (4, 2, -50, 0, 'NY')")
    states = {
        f"SELECT person.state FROM person LEFT JOIN visit ON {RANGE}": "NY",
        f"SELECT person.state FROM visit RIGHT JOIN person ON {RANGE}": "NY",
        f"SELECT person.state FROM visit FULL JOIN person ON {RANGE}": "NY",
        "SELECT person.state FROM person WHERE NOT EXISTS "
        f"(SELECT 1 FROM visit WHERE {RANGE})": "NY",
    }
    for query, state in states.items():
        assert (state,) in _rows(url, query)
        assert _traced(root, query) == ((), ())
    # the same join where the versions no visit meets go away
    for query in (
        f"SELECT person.state FROM person JOIN visit ON {RANGE}",
        f"SELECT person.state FROM person LEFT JOIN visit ON {RANGE} WHERE visit.id IS NOT NULL",
        f"SELECT person.state FROM person WHERE EXISTS (SELECT 1 FROM visit WHERE {RANGE})",
    ):
        assert {state for (state,) in _rows(url, query)} == {"CA", "MA", "TX"}
        assert _traced(root, query) == ((), ())


# --- the run -----------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["same_rows", "same_count", "same_predicate"])
@pytest.mark.parametrize(
    "sql", [None, "SELECT 2", "not sql ("], ids=["the same", "right", "no query"]
)
def test_the_item_is_an_error_in_every_mode_whatever_the_consumer_gives(
    tmp_path: Path, url: str, mode: str, sql: str | None
) -> None:
    root = _model(tmp_path)
    _asks(root, "asked", ALONE_FORMS["count"], sql, mode=mode)
    outcomes = {i.id: (i.outcome, ALONE in i.detail) for i in _run(root, url).items}
    assert outcomes["asked"] == ("error", True)


@needs_sqlite3
def test_results_of_a_script_give_the_same_answer(tmp_path: Path, url: str) -> None:
    root = _model(tmp_path)
    _asks(root, "alone", ALONE_FORMS["count"])
    _asks(root, "swapped", OTHER_FORMS["sides swapped"][0])
    model = load_model(root)
    text = harness.script(root, model, "visits", "sqlite")
    file = tmp_path / "items.sh"
    file.write_text(text, encoding="utf-8")
    env = os.environ | {"RUN_SQL": f"sqlite3 -batch {url.removeprefix('sqlite:///')}"}
    out = subprocess.run(["bash", str(file)], capture_output=True, text=True, env=env, check=True)
    results = tmp_path / "results.jsonl"
    results.write_text(out.stdout, encoding="utf-8")
    where = {"source": "stats-db", "dialect": "sqlite", "ran_on": DAY}
    found = harness.from_results(root, model, "visits", results, **where)
    local = _run(root, url)
    assert [(i.id, i.outcome) for i in found.items] == [(i.id, i.outcome) for i in local.items]
    assert {i.id: i.outcome for i in found.items}["alone"] == "error"
    assert found.picked == local.picked


def test_the_report_and_the_run_say_what_is_missing_and_what_is_not_verified(
    tmp_path: Path, url: str
) -> None:
    root = _model(tmp_path)
    _asks(root, "alone", ALONE_FORMS["count"])
    _asks(root, "swapped", OTHER_FORMS["sides swapped"][0])
    said = _cli("equivalence", "run", "--root", str(root), "--layer", "visits", code=1)
    assert "unexplained failures: alone" in said
    assert "unverified (D-062): swapped; the trace cannot tell" in said
    text = (root / "generated" / "equivalence-visits.md").read_text(encoding="utf-8")
    section = text.split("## Entities whose rows a join picks (D-062)\n")[1]
    assert f"Picked: person by {AS_OF}." in section
    assert "References that read one: 3; without the join: 1; unverified: 1" in section
    assert f"| alone | without the join | {ALONE} |" in section
    assert f"| swapped | unverified | {OTHERWISE} |" in section


def test_a_finding_on_the_item_explains_it(tmp_path: Path, url: str) -> None:
    root = _model(tmp_path)
    _change(
        root,
        "semantic/visits/consumer.yaml",
        lambda d: d.update(threshold=0.6),
    )
    _asks(root, "asked", ALONE_FORMS["count"], finding="F-0001")
    result = _run(root, url)
    assert {i.id: i.outcome for i in result.items}["asked"] == "error"
    assert result.unexplained() == [] and result.proven()


def test_the_bench_does_not_score_such_an_item(tmp_path: Path, url: str) -> None:
    root = _model(tmp_path)
    _asks(root, "asked", ALONE_FORMS["count"])
    model = load_model(root)
    setup = harness.setup(root, model, "visits")
    (item,) = (i for i in setup.items if i.id == "asked")
    why = f"the reference misses the join that picks its rows: {ALONE}"
    assert bench._reference(item, setup, model, url, "sqlite") == why


def test_the_missing_join_is_named_before_the_other_errors_of_a_reference() -> None:
    item = CorpusItem(id="asked", request={}, reference="SELECT 1", mode="same_rows")
    found = tracing.Trace(parsed=True, unpicked=(ALONE,), repeated=("a",), dropped=("b",))
    said = harness._unsound(item, found)
    assert said is not None and said.outcome == "error" and ALONE in said.detail


# --- the gate ----------------------------------------------------------------------------------


def _layers(root: Path) -> tuple[list[tuple[str, str]], list[str]]:
    report = run_gate(root)
    assert report.failed in ([], ["layers"]), list(report.lines())
    (stage,) = (s for s in report.stages if s.name == "layers")
    return [(i.code, i.message) for i in stage.issues], [n.what for n in stage.not_checked]


def test_a_run_accepted_without_the_check_fails_the_gate(
    tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _model(tmp_path)
    _asks(root, "asked", ALONE_FORMS["count distinct"])
    with monkeypatch.context() as patched:
        patched.setattr(harness, "_unpicked", lambda item, traced: None)
        _cli("equivalence", "run", "--root", str(root), "--layer", "visits")
    _reviewed(root)
    (((code, message),), skipped) = _layers(root)
    assert code == "missing_picking_join" and skipped == []
    assert "'asked' as passed" in message and ALONE in message
    # the reference read through the join, run and accepted again: the gate passes
    _asks(root, "asked", DECLARED["in ON"])
    _cli("equivalence", "run", "--root", str(root), "--layer", "visits")
    _cli("equivalence", "accept", "--root", str(root), "--layer", "visits")
    assert "gate: pass" in _cli("check", "--root", str(root))


def test_an_unverified_reference_passes_the_gate_and_is_named(tmp_path: Path, url: str) -> None:
    root = _model(tmp_path)
    _asks(root, "swapped", OTHER_FORMS["sides swapped"][0])
    _cli("equivalence", "run", "--root", str(root), "--layer", "visits")
    _reviewed(root)
    said = _cli("check", "--root", str(root))
    assert "gate: pass" in said
    issues, (line,) = _layers(root)
    assert issues == [] and "1 passing items (swapped)" in line and line.endswith("(D-062)")


def test_a_corpus_named_by_a_pin_is_said_to_be_not_checked(tmp_path: Path, url: str) -> None:
    root = _model(tmp_path)
    corpus = {"location": "corpus", "pin": f"questions@{DAY}"}
    _change(root, "semantic/visits/consumer.yaml", lambda d: d.update(corpus=corpus))
    _cli("equivalence", "run", "--root", str(root), "--layer", "visits")
    _reviewed(root)
    assert _layers(root) == ([], [*layers.PINNED, layers.PINNED_PICKED])
    (rows,) = status(root).picked
    assert rows.line() == (
        "visits (reviewed): not checked: the corpus is named by a pin and is not opened"
    )


# --- fact status -------------------------------------------------------------------------------


def test_status_names_both_kinds_for_a_draft_layer_with_no_run(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _asks(root, "alone", ALONE_FORMS["max"])
    _asks(root, "by-id", OTHER_FORMS["no date in the condition"][0])
    lines = status(root).lines()
    at = lines.index("layers with an entity whose rows a join picks: 1")
    assert lines[at + 1 : at + 4] == [
        "  visits (draft): 3 references; without the join 1; unverified 1",
        f"    without the join: alone: {ALONE}",
        f"    unverified: by-id: {OTHERWISE}",
    ]
    actions = status(root).next_actions
    assert any(a.startswith("correct the 1 references of layer visits that read") for a in actions)
    assert any(a.startswith("write the join that picks the rows as layer visits") for a in actions)


def test_status_has_no_action_when_every_reference_is_right(tmp_path: Path) -> None:
    found = status(_model(tmp_path))
    assert [rows.line() for rows in found.picked] == [
        "visits (draft): 1 references; without the join 0; unverified 0"
    ]
    assert not any("picks" in action for action in found.next_actions)


@pytest.mark.parametrize(
    ("broken", "why"), [(True, "the corpus does not read"), (False, "the layer has no corpus")]
)
def test_status_says_why_it_read_no_reference(tmp_path: Path, broken: bool, why: str) -> None:
    root = _model(tmp_path)
    folder = root / "semantic" / "visits" / "corpus"
    if broken:
        (folder / "broken.yaml").write_text("id: [", encoding="utf-8")
    else:
        shutil.rmtree(folder)
    (rows,) = status(root).picked
    assert rows.line() == f"visits (draft): not checked: {why}"


# --- every version on purpose ------------------------------------------------------------------


def _every_version(physical_name: str = "person") -> dict[str, Any]:
    """An entity of its own over the table of the persons: a thing of it is a version, so it
    has no current-row rule."""
    entity = _entity("person_version", ["sk", "person_id", "valid_from", "valid_to", "state"])
    return entity | {"physical_name": physical_name, "grain": "one row per version of a person"}


def test_a_layer_of_its_own_reads_every_version(tmp_path: Path, url: str) -> None:
    """The way out for a question about every version: a layer on an entity with one row per
    version, over the same table. Both layers are reviewed and the gate passes."""
    root = _model(tmp_path)
    _write(root, "physical/entities/person_version.yaml", _every_version())
    history = {
        "kind": "layer",
        "id": "history",
        "purpose": "Versions of persons.",
        "consumer": "history-sql",
        "status": "draft",
        "entities": [{"entity": "person_version", "current_row_rule": None}],
        "concepts": [{"id": "state", "meaning": "The state.", "field": "person_version.state"}],
        "measures": [
            _measure("versions", "person_version.sk", "count", "sk")
            | {"grain": {"entity": "person_version", "fields": ["sk"]}}
        ],
    }
    _write(root, "semantic/history/layer.yaml", history)
    query = (
        "SELECT person_version.state, COUNT(person_version.sk) FROM person_version "
        "GROUP BY person_version.state"
    )
    consumer = yaml.safe_load((root / "semantic/visits/consumer.yaml").read_text(encoding="utf-8"))
    consumer |= {"id": "history-sql", "layers": ["history"]}
    consumer["interface"] = "consumers/history/compile.py:compile"
    _write(root, "semantic/history/consumer.yaml", consumer)
    (root / "consumers" / "history").mkdir()
    (root / "consumers" / "history" / "compile.py").write_text(
        f"def compile(request, layer):\n    return {json.dumps(query)}\n", encoding="utf-8"
    )
    item = {"id": "versions", "request": {}, "reference": query, "mode": "same_rows"}
    _write(root, "semantic/history/corpus/versions.yaml", item)
    for layer in ("visits", "history"):
        _cli("equivalence", "run", "--root", str(root), "--layer", layer)
        _cli("equivalence", "accept", "--root", str(root), "--layer", layer)
        _change(root, f"semantic/{layer}/layer.yaml", lambda d: d.update(status="reviewed"))
    _cli("project", "--root", str(root))
    assert "gate: pass" in _cli("check", "--root", str(root))
    text = (root / "generated" / "equivalence-history.md").read_text(encoding="utf-8")
    assert "D-062" not in text


@pytest.mark.parametrize(
    ("item", "code"),
    [
        ({"entity": "person", "current_row_rule": None}, "current_row_rule"),
        (PICKED, "rows_not_picked"),
    ],
)
def test_the_entity_itself_cannot_be_read_whole(
    tmp_path: Path, item: dict[str, Any], code: str
) -> None:
    """A layer that reads every version of the entity says so with ``rows: all_versions``
    (D-063). The two ways to write it without the value fail."""
    root = _model(tmp_path)
    _change(
        root,
        LAYER,
        lambda d: d.update(
            entities=[d["entities"][0], item, d["entities"][2]], joins=[CLINIC], concepts=None
        ),
    )
    _change(root, LAYER, lambda d: d.pop("concepts"))
    assert [found for found, _ in _layers_draft(root)] == [code]


def _layers_draft(root: Path) -> list[tuple[str, str]]:
    (stage,) = (s for s in run_gate(root, only="layers").stages if s.name == "layers")
    assert stage.verdict != "SKIP"
    return [(i.code, i.message) for i in stage.issues]
