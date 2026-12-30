"""A join that states source rows known to meet more than one target row repeats them (D-056).

``expected.repeated_rows`` on a ``many_to_one`` or ``one_to_one`` relationship is the bound of
its ``fan_out`` probe. A layer reads the same key: the join repeats the rows of its source, so a
sum over them needs an answer, and a reference that adds them up twice is an error. The tables:
visits 1 and 3 lie in two versions of person 1, visit 2 in one; every text is judged by SQLite.
"""

import json
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.core import fan_out
from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.export import ossie
from factmodel.gate.runner import run_gate
from factmodel.model.loader import Model, load_model
from factmodel.status import repeated
from tests import test_status_measurement as toy
from tests.equivalence.test_repeated_reference import chinook
from tests.gate.test_layers import _edit

CASE = Path(__file__).resolve().parents[1] / "fixtures" / "hard-cases" / "layer-minimal"
JOIN = "visit.to-version"
RANGE = (
    "visit.person_id = version.person_id AND visit.day >= version.valid_from "
    "AND visit.day < version.valid_to"
)
STATED = {"repeated_rows": 2, "reason": "Two versions of a person overlap by some days."}
runner = CliRunner()


def _entity(entity_id: str, fields: list[str], *relationships: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "entity",
        "id": entity_id,
        "physical_name": entity_id,
        "source": "stats-db",
        "grain": f"one row per {entity_id}",
        "class": "data",
        "status": "draft",
        "keys": {"primary": [fields[0]], "current_row_rule": None},
        "evidence": ["ev-confirmed"],
        "fields": [
            {"name": f, "type": "INTEGER", "nullable": True, "meaning": f"The {f}."} for f in fields
        ],
        "relationships": list(relationships),
    }


def _link(key: str, to: str, join: str, cardinality: str, expected: Any = None) -> dict[str, Any]:
    link = {
        "key": key,
        "to": to,
        "join": join,
        "meaning": "The row it belongs to.",
        "mechanism": "inferred_join",
        "cardinality": cardinality,
        "evidence": ["ev-confirmed"],
    }
    return link | ({"expected": expected} if expected else {})


def _measure(measure_id: str, expression: str, aggregation: str, key: str) -> dict[str, Any]:
    return {
        "id": measure_id,
        "meaning": "A measure.",
        "expression": expression,
        "aggregation": aggregation,
        "grain": {"entity": expression.split(".")[0], "fields": [key]},
        "suppressed": "not_applicable",
    }


def _model(
    tmp_path: Path,
    expected: dict[str, Any] | None = STATED,
    cardinality: str = "many_to_one",
    concepts: list[dict[str, Any]] | None = None,
) -> Model:
    root = tmp_path / "model"
    shutil.copytree(CASE, root, ignore=shutil.ignore_patterns("expected", "generated"))
    shutil.rmtree(root / "physical" / "entities")
    shutil.rmtree(root / "semantic" / "employment")
    shutil.rmtree(root / "registers")
    layer = {
        "kind": "layer",
        "id": "visits",
        "purpose": "Visits by the version of the person on the day.",
        "consumer": "visits-sql",
        "status": "draft",
        "entities": [
            {"entity": e, "current_row_rule": None} for e in ("payment", "visit", "version")
        ],
        "joins": ["payment.of-visit", JOIN],
        "concepts": concepts or [],
        "measures": [
            _measure("visit_amount", "visit.amount", "sum", "id"),
            _measure("visit_max", "visit.amount", "max", "id"),
            _measure("versions", "version.sk", "count", "sk"),
            _measure("paid", "payment.paid", "sum", "pay_id"),
        ],
    }
    docs = {
        "physical/entities/payment.yaml": _entity(
            "payment",
            ["pay_id", "visit_id", "paid"],
            _link("of-visit", "visit", "payment.visit_id = visit.id", "many_to_one"),
        ),
        "physical/entities/visit.yaml": _entity(
            "visit",
            ["id", "person_id", "day", "amount"],
            _link("to-version", "version", RANGE, cardinality, expected),
        ),
        "physical/entities/version.yaml": _entity(
            "version", ["sk", "person_id", "valid_from", "valid_to", "state"]
        ),
        "semantic/visits/layer.yaml": layer,
        "semantic/visits/consumer.yaml": {
            "kind": "consumer",
            "id": "visits-sql",
            "meaning": "Turns a request into SQL.",
            "layers": ["visits"],
        },
    }
    for name, doc in docs.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    model = load_model(root)
    assert set(model.entities) == {"payment", "visit", "version"}
    return model


def _change(root: Path, entity: str, edit: Callable[[dict[str, Any]], Any]) -> None:
    path = root / "physical" / "entities" / f"{entity}.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    edit(doc)
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def _repeats(model: Model) -> dict[str, list[str]]:
    return fan_out.measures(model, model.layers["visits"])


# --- the rule of the layer --------------------------------------------------------------------


@pytest.mark.parametrize("cardinality", ["many_to_one", "one_to_one"])
def test_the_stated_rows_repeat_the_measures_of_the_source(
    tmp_path: Path, cardinality: str
) -> None:
    """The measure of visit, and the one of payment, which reaches the join through visit. The
    maximum is not changed by a repeated row."""
    model = _model(tmp_path, cardinality=cardinality)
    assert {m: r for m, r in _repeats(model).items() if m != "versions"} == {
        "visit_amount": ["payment.of-visit", JOIN],
        "paid": [JOIN],
    }
    answers = fan_out.answers(model, model.layers["visits"])
    assert fan_out.Answer("visit_amount", JOIN, "version") in answers
    assert fan_out.Answer("paid", JOIN, "version") in answers


@pytest.mark.parametrize("expected", [None, {"orphans_left": 2, "reason": "Known."}])
def test_a_join_that_states_no_such_rows_repeats_no_measure_of_its_source(
    tmp_path: Path, expected: dict[str, Any] | None
) -> None:
    assert _repeats(_model(tmp_path, expected)) == {
        "visit_amount": ["payment.of-visit"],
        "versions": ["payment.of-visit", JOIN],
    }


@pytest.mark.parametrize("cardinality", ["one_to_many", "many_to_many", "unknown"])
def test_the_key_changes_nothing_where_the_cardinality_promises_no_single_row(
    tmp_path: Path, cardinality: str
) -> None:
    stated = _model(tmp_path / "stated", cardinality=cardinality)
    plain = _model(tmp_path / "plain", None, cardinality)
    assert _repeats(stated) == _repeats(plain)
    pair = stated.relationships[JOIN]
    assert pair[1].rows_with_more_than_one is None and pair[1].cardinality_text == cardinality


@pytest.mark.parametrize("required", [True, False])
def test_a_required_distinct_concept_on_the_target_answers(tmp_path: Path, required: bool) -> None:
    concept = {
        "id": "one_version",
        "meaning": "One version of a person.",
        "distinct": ["version.person_id"],
        "required": required,
    }
    model = _model(tmp_path, concepts=[concept])
    answers = {(a.measure, a.join): a for a in fan_out.answers(model, model.layers["visits"])}
    assert answers["visit_amount", JOIN].answered is required
    assert answers["paid", JOIN].answered is required


# --- a reference that adds the stated rows up twice -------------------------------------------

ON = f"visit JOIN version ON {RANGE}"
ONE_PAYMENT = "payment.pay_id IN (SELECT MIN(pay_id) FROM payment GROUP BY visit_id)"
ONE_VISIT = "visit.id IN (SELECT MIN(id) FROM visit GROUP BY person_id)"
SK = "version.sk IN (SELECT MIN(sk) FROM version GROUP BY {})"
AS_OF = (
    "version.sk = (SELECT MAX(y.sk) FROM version AS y WHERE y.person_id = visit.person_id "
    "AND visit.day >= y.valid_from AND visit.day < y.valid_to)"
)
EACH = "SELECT SUM(z.amount) FROM visit AS z WHERE z.id IN (SELECT visit.id FROM {})"
BY_STATE = (
    "SELECT q.state, SUM(z.amount) FROM visit AS z JOIN (SELECT DISTINCT visit.id, version.state "
    "FROM {}) AS q ON q.id = z.id GROUP BY q.state"
)
# name -> measure, the text, the same aggregate over each row of the grain once, whether the
# text repeats rows with the key, and whether it was already flagged without it
FORMS: dict[str, tuple[str, str, str, bool, bool]] = {
    "the join": (
        "visit_amount",
        f"SELECT SUM(visit.amount) FROM {ON}",
        EACH.format(ON),
        True,
        False,
    ),
    "a LEFT JOIN": (
        "visit_amount",
        f"SELECT SUM(visit.amount) FROM visit LEFT JOIN version ON {RANGE}",
        "SELECT SUM(z.amount) FROM visit AS z",
        True,
        False,
    ),
    "by a field of the version": (
        "visit_amount",
        f"SELECT version.state, SUM(visit.amount) FROM {ON} GROUP BY version.state",
        BY_STATE.format(ON),
        True,
        False,
    ),
    "a payment, through the visit": (
        "paid",
        f"SELECT SUM(payment.paid) FROM payment JOIN visit ON payment.visit_id = visit.id "
        f"JOIN version ON {RANGE}",
        f"SELECT SUM(z.paid) FROM payment AS z WHERE z.visit_id IN (SELECT visit.id FROM {ON})",
        True,
        False,
    ),
    "one payment of each visit, through the visit": (
        "paid",
        f"SELECT SUM(payment.paid) FROM payment JOIN visit ON payment.visit_id = visit.id "
        f"JOIN version ON {RANGE} WHERE {ONE_PAYMENT}",
        f"SELECT SUM(z.paid) FROM payment AS z WHERE z.pay_id IN (SELECT payment.pay_id FROM "
        f"payment JOIN visit ON payment.visit_id = visit.id JOIN version ON {RANGE} "
        f"WHERE {ONE_PAYMENT})",
        True,
        False,
    ),
    "one version of each person": (
        "visit_amount",
        f"SELECT SUM(visit.amount) FROM {ON} WHERE {SK.format('person_id')}",
        EACH.format(f"{ON} WHERE {SK.format('person_id')}"),
        False,
        False,
    ),
    "the last version on the day, correlated": (
        "visit_amount",
        f"SELECT SUM(visit.amount) FROM {ON} WHERE {AS_OF}",
        EACH.format(ON),
        False,
        False,
    ),
    "one version of each person and start, which the join does not hold equal": (
        "visit_amount",
        f"SELECT SUM(visit.amount) FROM {ON} WHERE {SK.format('person_id, valid_from')}",
        EACH.format(ON),
        True,
        False,
    ),
    "visits made distinct after the join": (
        "visit_amount",
        f"SELECT SUM(d.amount) FROM (SELECT DISTINCT visit.id, visit.amount FROM {ON}) AS d",
        EACH.format(ON),
        False,
        False,
    ),
    "grouped by the version": (
        "visit_amount",
        f"SELECT version.sk, SUM(visit.amount) FROM {ON} GROUP BY version.sk",
        f"SELECT q.sk, SUM(z.amount) FROM visit AS z JOIN (SELECT visit.id, version.sk FROM {ON}) "
        "AS q ON q.id = z.id GROUP BY q.sk",
        False,
        False,
    ),
    "grouped by the version, summed again": (
        "visit_amount",
        f"SELECT SUM(g.v) FROM (SELECT version.sk, SUM(visit.amount) AS v FROM {ON} "
        "GROUP BY version.sk) AS g",
        EACH.format(ON),
        True,
        False,
    ),
    "one visit of each person, which may lie in two versions": (
        "visit_amount",
        f"SELECT SUM(visit.amount) FROM {ON} WHERE {ONE_VISIT}",
        EACH.format(f"{ON} WHERE {ONE_VISIT}"),
        True,
        False,
    ),
    "versions over the visits": (
        "versions",
        f"SELECT COUNT(version.sk) FROM {ON}",
        f"SELECT COUNT(z.sk) FROM version AS z WHERE z.sk IN (SELECT version.sk FROM {ON})",
        True,
        True,
    ),
    "versions over one visit of each person": (
        "versions",
        f"SELECT COUNT(version.sk) FROM {ON} WHERE {ONE_VISIT}",
        f"SELECT COUNT(z.sk) FROM version AS z WHERE z.sk IN (SELECT version.sk FROM {ON} "
        f"WHERE {ONE_VISIT})",
        False,
        False,
    ),
    "a maximum": (
        "visit_max",
        f"SELECT MAX(visit.amount) FROM {ON}",
        f"SELECT MAX(z.amount) FROM visit AS z WHERE z.id IN (SELECT visit.id FROM {ON})",
        False,
        False,
    ),
}


@pytest.fixture(scope="module")
def rows() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        "CREATE TABLE payment (pay_id INTEGER, visit_id INTEGER, paid INTEGER);"
        "CREATE TABLE visit (id INTEGER, person_id INTEGER, day INTEGER, amount INTEGER);"
        "CREATE TABLE version (sk INTEGER, person_id INTEGER, valid_from INTEGER,"
        " valid_to INTEGER, state INTEGER);"
        "INSERT INTO version VALUES (1, 1, 0, 30, 7), (2, 1, 20, 90, 7), (3, 2, 0, 90, 8);"
        "INSERT INTO visit VALUES (1, 1, 25, 100), (2, 1, 40, 10), (3, 1, 22, 1000),"
        " (4, 2, 5, 1), (5, 3, 5, 7);"
        "INSERT INTO payment VALUES (1, 1, 3), (2, 1, 4), (3, 4, 5);"
    )
    return conn


@pytest.mark.parametrize("name", FORMS)
def test_each_form_is_flagged_when_the_engine_says_it_repeats_rows(
    tmp_path: Path, rows: sqlite3.Connection, name: str
) -> None:
    measure, text, truth, repeats, before = FORMS[name]
    wrong = sorted(rows.execute(text)) != sorted(rows.execute(truth))
    assert wrong is repeats
    for expected, flagged in ((STATED, repeats), (None, before)):
        model = _model(tmp_path / ("stated" if expected else "plain"), expected)
        found = tracing.trace(text, model.layers["visits"], model).repeated
        assert [f.split(" over ")[0] for f in found] == ([measure] if flagged else [])


# --- a key the model says repeats -------------------------------------------------------------

PERSON = "visit.person_id = version.person_id"
STATE_7 = f"{PERSON} AND version.state = 7"
BY_KEY = "SELECT version.{0}, SUM(visit.amount) FROM visit JOIN version ON {1} GROUP BY version.{0}"
MIN_KEY = (
    "SELECT SUM(visit.amount) FROM visit JOIN version ON {1} "
    "WHERE version.{0} IN (SELECT MIN({0}) FROM version GROUP BY {2})"
)
BOTH = BY_KEY.format("person_id", STATE_7).replace(
    "BY version.person_id", "BY version.person_id, version.state"
)
ONE = {"primary": ["sk"]}
DUPLICATES = {"duplicate_keys": 1, "reason": "A row is loaded twice."}
# name -> the join, the keys of version, the text, whether it repeats rows, whether it is flagged
KEYS: dict[str, tuple[str, dict[str, Any], str, bool, bool]] = {
    "by the primary key the join holds": (
        PERSON,
        {"primary": ["person_id"]},
        BY_KEY.format("person_id", PERSON),
        True,
        True,
    ),
    "by a unique key the join holds": (
        PERSON,
        ONE | {"unique": [["person_id"]]},
        BY_KEY.format("person_id", PERSON),
        True,
        True,
    ),
    "one row by the MIN of the key the join holds": (
        PERSON,
        {"primary": ["person_id"]},
        MIN_KEY.format("person_id", PERSON, "person_id"),
        True,
        True,
    ),
    "by a key of two fields, one held by the source and one by a constant": (
        STATE_7,
        {"primary": ["person_id", "state"]},
        BOTH,
        True,
        True,
    ),
    "by a key the join does not hold": (PERSON, ONE, BY_KEY.format("sk", PERSON), False, False),
    "by a key of two fields, one of which the join does not hold": (
        PERSON,
        {"primary": ["person_id", "valid_from"]},
        BY_KEY.format("person_id", PERSON).replace(
            "BY version.person_id", "BY version.person_id, version.valid_from"
        ),
        False,
        False,
    ),
    "one row by the MIN of a key the join does not hold": (
        PERSON,
        ONE,
        MIN_KEY.format("sk", PERSON, "person_id"),
        False,
        False,
    ),
    "one row for each value the join holds, a constant among them": (
        STATE_7,
        ONE,
        MIN_KEY.format("sk", STATE_7, "person_id, state"),
        False,
        False,
    ),
    # the rows of the test hold no such duplicate: the model says that the table does
    "by a primary key with stated duplicates": (
        PERSON,
        ONE | {"expected": DUPLICATES},
        BY_KEY.format("sk", PERSON),
        False,
        True,
    ),
}


@pytest.mark.parametrize("name", KEYS)
def test_a_key_the_model_says_repeats_keeps_nothing_to_one_row(
    tmp_path: Path, rows: sqlite3.Connection, name: str
) -> None:
    join, keys, text, repeats, flagged = KEYS[name]
    met = rows.execute(f"SELECT DISTINCT visit.id, visit.amount FROM visit JOIN version ON {join}")
    once = sum(amount for _, amount in met)
    grouped = " GROUP BY version.sk" in text or "valid_from" in text
    if not grouped:  # by a version, a visit counts once in each group it lies in
        assert (sum(row[-1] for row in rows.execute(text)) != once) is repeats
    _model(tmp_path)
    root = tmp_path / "model"
    _change(root, "version", lambda doc: doc["keys"].update(keys))
    for expected, wanted in ((STATED, flagged), (None, False)):
        link = _link("to-version", "version", join, "many_to_one", expected)
        _change(root, "visit", lambda doc, link=link: doc.update(relationships=[link]))
        model = load_model(root)
        found = tracing.trace(text, model.layers["visits"], model).repeated
        assert found == ((f"visit_amount over {JOIN}",) if wanted else ())


# --- the commands and the gate ----------------------------------------------------------------


CARD = "  cardinality: many_to_one\n"
WITH_ROWS = CARD + "  expected:\n    repeated_rows: 90\n    reason: Two titles for some areas.\n"
PAIR = "employment over employment.in-area"


def test_status_and_lookup_name_the_pair_until_the_layer_answers(tmp_path: Path) -> None:
    root = toy._model(tmp_path)
    assert repeated(load_model(root)) == []
    _edit(root, CARD, WITH_ROWS, toy.ENTITY)
    (item,) = repeated(load_model(root))
    assert (item.pairs, item.open) == (1, (PAIR,))
    out = runner.invoke(app, ["status", "--root", str(root)]).output
    assert f"    no answer: {PAIR}\n" in out and "  - answer the 1 pairs " in out
    out = runner.invoke(app, ["lookup", "--root", str(root), "--layer", "employment"]).output
    words = "many_to_one, 90 source rows known to meet more than one target row"
    assert f"employment.area_code = areas.area_code ({words}, inferred_join)\n" in out
    assert "      employment.in-area (rows multiplied by areas): no answer\n" in out
    out = runner.invoke(app, ["lookup", "--root", str(root), "--entity", "employment"]).output
    assert f"employment.in-area -> areas: employment.area_code = areas.area_code ({words})" in out
    # the measure names H-0001: applied to the join, it is an answer
    hazard = root / "registers" / "hazards" / "H-0001.yaml"
    doc = yaml.safe_load(hazard.read_text(encoding="utf-8"))
    doc["applies_to"] = ["employment.in-area"]
    hazard.write_text(yaml.safe_dump(doc), encoding="utf-8")
    (item,) = repeated(load_model(root))
    assert (item.pairs, item.open) == (1, ())


def test_a_reference_over_the_join_is_an_error_and_stops_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, url = toy.toy._model(tmp_path)
    _edit(root, "status: draft", "status: reviewed", toy.LAYER)
    _edit(root, CARD, WITH_ROWS, toy.ENTITY)
    run = {"url": url, "source": "stats-db", "dialect": "sqlite", "ran_on": "2026-12-24"}
    result = harness.run(root, load_model(root), "employment", **run)
    detail = f"the reference repeats rows: {PAIR}"
    assert {i.id: i.detail for i in result.items if i.outcome == "error"} == dict.fromkeys(
        ("total-2024", "total-2025", "count-2025"), detail
    )
    # a run accepted by a version that does not read the key
    with monkeypatch.context() as patch:
        patch.setattr(harness, "_repeats", lambda item, traced: None)
        kept = harness.run(root, load_model(root), "employment", **run).summary()
    path = root / "equivalence" / "accepted.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"layers": {"employment": kept}}), encoding="utf-8")
    codes = [i.code for s in run_gate(root).stages for i in s.issues]
    assert codes.count("repeated_reference") == 3


def test_the_ossie_export_keeps_the_join_as_text(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    layer = "customer-purchases"
    held = "invoice_line__to-invoice"

    def exported() -> tuple[list[str], str]:
        out = ossie.export(load_model(root), layer)
        (doc,) = yaml.safe_load(next(iter(out.files.values())))["semantic_model"]
        return [r["name"] for r in doc["relationships"]], doc["ai_context"]["instructions"]

    assert held in exported()[0]
    path = root / "physical" / "entities" / "invoice_line.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    (link,) = [r for r in doc["relationships"] if r["key"] == "to-invoice"]
    link["expected"] = STATED
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    names, text = exported()
    assert held not in names
    assert (
        "- invoice_line.to-invoice: invoice_line.InvoiceId = invoice.InvoiceId "
        "(many_to_one, 2 source rows known to meet more than one target row)\n"
    ) in text


@pytest.mark.parametrize("comment", [" /* open */", " -- why", "; /* open */", "; -- why"])
def test_a_comment_on_the_join_changes_no_answer(tmp_path: Path, comment: str) -> None:
    """What the join holds equal is read of it too, and shows which references keep one version
    of a person: a comment on the join makes none of them an error."""
    model = _model(tmp_path)
    layer = model.layers["visits"]
    expected = {name: asdict(tracing.trace(FORMS[name][1], layer, model)) for name in FORMS}
    assert expected["one version of each person"]["repeated"] == ()
    assert expected["the join"]["repeated"]
    _change(model.root, "visit", lambda d: d["relationships"][0].update(join=RANGE + comment))
    model = load_model(model.root)
    layer = model.layers["visits"]
    found = {name: asdict(tracing.trace(FORMS[name][1], layer, model)) for name in FORMS}
    assert found == expected


@pytest.mark.parametrize(
    "end", ["", ";", "; /* open */", "; -- why", " /* open */", "; /* open */;", ";; -- why"]
)
def test_the_join_is_as_declared_with_any_end(tmp_path: Path, end: str) -> None:
    model = _model(tmp_path)
    _change(model.root, "visit", lambda d: d["relationships"][0].update(join=RANGE + end))
    model = load_model(model.root)
    query = FORMS["one version of each person"][1]
    found = tracing.trace(query, model.layers["visits"], model)
    assert found.repeated == ()
    assert (found.joins_as_declared, found.joins_otherwise) == (("visit.to-version",), ())
