"""A reviewed layer says that it is meant when a measure reads another entity and no field of the
one of its grain (D-064).

``COUNT(version.person_id)`` with the grain ``visit`` counts a person once for each visit. Seen
from the grain no join repeats a row, so neither D-029 nor D-060 asks, and the consumer and the
reference make the same mistake. The gate reads the form in the files
(``fan_out.at_another_grain``) and fails the stage ``layers`` with ``unanswered_grain`` until the
measure names a hazard that applies to the entity or to a join that repeats its rows.

The toy model is a chain, ``payment -> visit -> version``; the Chinook copy is the one of
``test_repeated_reference`` with the grain of ``invoice_total`` written as ``invoice_line``.
"""

import itertools
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel import migrate
from factmodel.cli import app
from factmodel.core import fan_out
from factmodel.equivalence import harness
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model
from factmodel.status import other_grain
from tests.equivalence import test_rows_that_meet_more_than_one as chain
from tests.equivalence.test_repeated_reference import LAYER, ROOT, _codes, _run, chinook
from tests.gate.test_unanswered_repeat import OF_VISIT, TO_VERSION, VISITS, _change, _on, _visits

CODE = "unanswered_grain"
KEYS = {"payment": "pay_id", "visit": "id", "version": "sk"}
runner = CliRunner()


def _measure(expression: str, aggregation: str = "sum", grain: str = "visit") -> dict[str, Any]:
    return {
        "id": "one",
        "meaning": "A measure.",
        "expression": expression,
        "aggregation": aggregation,
        "grain": {"entity": grain, "fields": [KEYS[grain]]},
        "suppressed": "not_applicable",
    }


def _layer(tmp_path: Path, measure: dict[str, Any], **layer: Any) -> Path:
    """A reviewed layer over the chain with one measure; ``visit.to-version`` finds one row."""
    return _visits(tmp_path, "many_to_one", measures=[measure], **layer)


def _found(root: Path, code: str = CODE) -> list[str]:
    (stage,) = run_gate(root, only="layers").stages
    assert stage.verdict != "SKIP"  # no earlier stage blocks this one
    return [str(i.message) for i in stage.issues if i.code == code]


# --- the case --------------------------------------------------------------------------------

# Anna has two versions and ten visits, Ben one of each: two persons
ROWS = [
    "CREATE TABLE version (sk, person_id, valid_from, valid_to, state)",
    "INSERT INTO version VALUES (11, 1, 0, 50, 5), (12, 1, 50, 999, 7), (21, 2, 0, 999, 5)",
    "CREATE TABLE visit (id, person_id, day, amount)",
    *[f"INSERT INTO visit VALUES ({i}, 1, {i * 8}, 10)" for i in range(1, 11)],
    "INSERT INTO visit VALUES (11, 2, 3, 10)",
]


@pytest.mark.parametrize(
    ("aggregation", "sql", "gives", "grain", "codes"),
    [
        ("count", "COUNT(version.person_id)", 11, "visit", [CODE]),
        ("sum", "SUM(version.state)", 63, "visit", [CODE]),
        ("count", "COUNT(version.person_id)", 11, "version", ["unanswered_repeat"]),
        ("count_distinct", "COUNT(DISTINCT version.person_id)", 2, "version", []),
        ("count_distinct", "COUNT(DISTINCT version.person_id)", 2, "visit", []),
    ],
)
def test_two_persons_and_eleven_visits(
    tmp_path: Path, aggregation: str, sql: str, gives: int, grain: str, codes: list[str]
) -> None:
    """The table of the issue: which grain is written decides which rule asks."""
    with sqlite3.connect(":memory:") as conn:
        for text in ROWS:
            conn.execute(text)
        (row,) = conn.execute(f"SELECT {sql} FROM visit JOIN version ON {chain.RANGE}").fetchall()
    assert row == (gives,)
    column = sql.rpartition(" ")[2] if "DISTINCT" in sql else sql.partition("(")[2]
    root = _layer(tmp_path, _measure(column.rstrip(")"), aggregation, grain), joins=[TO_VERSION])
    (stage,) = run_gate(root, only="layers").stages
    asked = [i.code for i in stage.issues if i.code in (CODE, "unanswered_repeat")]
    assert asked == codes


def test_the_message_names_the_measure_both_entities_and_the_join(tmp_path: Path) -> None:
    root = _layer(tmp_path, _measure("version.person_id", "count"))
    (stage,) = run_gate(root, only="layers").stages
    (issue,) = [i for i in stage.issues if i.code == CODE]
    lines = (root / VISITS).read_text(encoding="utf-8").splitlines()
    assert (issue.file, lines[issue.line - 1]) == (VISITS, "- id: one")
    assert issue.message == (
        "one reads version and no field of visit, the entity of its grain: visit.to-version "
        "repeats the rows of version, so one row may count many times, and no hazard the measure "
        "names says that this is meant"
    )


# --- which measures --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("aggregation", "expression", "stopped"),
    [
        ("sum", "version.state", True),
        ("count", "version.person_id", True),
        ("avg", "version.state", True),
        ("sum", "COALESCE(version.state, 0) * 2", True),
        ("count", "CASE WHEN version.state = 1 THEN version.person_id END", True),
        ("none", "SUM(version.state) / COUNT(*)", True),
        ("none", "SUM(version.state) FILTER (WHERE version.valid_to IS NULL)", True),
        ("none", "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY version.state)", True),
        ("none", "TOTAL(version.state)", True),
        # no repeated row changes it
        ("min", "version.state", False),
        ("max", "version.state", False),
        ("count_distinct", "version.person_id", False),
        ("none", "COUNT(DISTINCT version.person_id)", False),
        ("none", "MAX(version.state) - MIN(version.state)", False),
        ("none", "COUNT(*) + MAX(version.state)", False),
        ("none", "COUNT(*) / COUNT(DISTINCT version.person_id)", False),
        ("none", "COUNT(*) / MAX(version.state) FILTER (WHERE version.valid_to = 1)", False),
        (
            "none",
            "ARRAY_AGG(DISTINCT version.state) WITHIN GROUP (ORDER BY version.sk) || COUNT(*)",
            False,
        ),
        # with two arguments MAX is no aggregate in SQLite: it gives the larger one
        ("none", "SUM(MAX(version.state, 0))", True),
        ("sum", "MAX(version.state, 0)", True),
        # it reads its grain
        ("sum", "visit.amount", False),
        ("sum", "visit.amount * version.state", False),
        ("none", "SUM(version.state) / COUNT(DISTINCT visit.id)", False),
        ("count", "CASE WHEN version.state = 1 THEN visit.id END", False),
        ("none", "COUNT(visit.id) FILTER (WHERE version.state = 1)", False),
        # it reads the other entity in a condition only
        ("none", "COUNT(*) FILTER (WHERE version.state = 1)", True),
        ("none", "COUNT_IF(version.state = 1)", True),
        ("none", "COUNT_IF(version.state)", True),
        ("none", "CASE WHEN version.state = 1 THEN COUNT(*) END", True),
        ("sum", "CASE WHEN version.state = 1 THEN 1 ELSE 0 END", True),
        ("sum", "CASE version.state WHEN 1 THEN 1 ELSE 0 END", True),
        ("sum", "CAST(version.state = 1 AS INT)", True),
        ("avg", "CASE WHEN version.state IS NULL THEN 1.0 ELSE 0.0 END", True),
        # it reads no column, so nothing says which rows it is to count
        ("none", "COUNT(*)", False),
        # an expression that does not read has a code of its own
        ("sum", "version.state +", False),
        ("sum", "state", False),
        ("sum", "main.version.state", False),
        ("sum", "(SELECT MAX(version.state) FROM version)", False),
    ],
)
def test_a_measure_that_reads_another_entity_and_not_its_grain(
    tmp_path: Path, aggregation: str, expression: str, stopped: bool
) -> None:
    root = _layer(tmp_path, _measure(expression, aggregation))
    assert len(_found(root)) == int(stopped)


@pytest.mark.parametrize(
    ("sql", "gives", "once", "right"),
    [
        # it reads its grain beside the value of the other entity
        ("SUM(version.state) / COUNT(DISTINCT visit.id)", 5, "SUM(state) / 11", 1),
        ("SUM(CASE WHEN visit.amount > 0 THEN version.state END)", 63, "SUM(state)", 17),
        # it reads no column, and the reader means versions
        ("COUNT(*)", 11, "COUNT(*)", 3),
        # the count of rows meets the other entity in an aggregate that takes it once
        ("COUNT(*) * MAX(version.state)", 77, "COUNT(*) * MAX(state)", 21),
        # two versions with the state 5 are added up once
        ("SUM(DISTINCT version.state)", 12, "SUM(state)", 17),
    ],
    ids=["a formula", "a condition on the grain", "rows", "rows times one value", "distinct"],
)
def test_a_wrong_count_the_rule_does_not_see(
    tmp_path: Path, sql: str, gives: int, once: str, right: int
) -> None:
    """``once`` reads each version that a visit meets one time."""
    met = f"FROM visit JOIN version ON {chain.RANGE}"
    with sqlite3.connect(":memory:") as conn:
        for text in ROWS:
            conn.execute(text)
        assert conn.execute(f"SELECT {sql} {met}").fetchall() == [(gives,)]
        versions = f"FROM version WHERE sk IN (SELECT version.sk {met})"
        assert conn.execute(f"SELECT {once} {versions}").fetchall() == [(right,)]
    assert _found(_layer(tmp_path, _measure(sql, "none"))) == []


@pytest.mark.parametrize("command", ["check", "status", "lookup", "migrate"])
@pytest.mark.parametrize(
    ("aggregation", "expression"),
    [
        ("none", "SUM(version.state = version.sk"),
        ("sum", "(version.state = version.sk"),
        ("count", "version.state = version.sk)"),
        ("sum", "version.'a = version.sk"),
        ("none", "COUNT_IF(visit.id = version.sk"),
    ],
)
def test_an_expression_that_does_not_parse_is_a_finding_of_the_gate(
    tmp_path: Path, command: str, aggregation: str, expression: str
) -> None:
    """Text of the form ``a.x = b.y`` passes ``joins.parse`` without being parsed."""
    root = _layer(tmp_path, _measure(expression, aggregation))
    options = ["--layer", "visits"] if command == "lookup" else []
    result = runner.invoke(app, [command, *options, "--root", str(root)])
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert (result.exit_code != 0) is (command == "check"), result.output
    if command == "check":  # the side with the parenthesis can read as the name of an entity
        assert "[bad_expression]" in result.output or "[outside_layer]" in result.output
    assert _found(root) == []


def test_a_field_of_the_grain_is_seen_inside_a_function(tmp_path: Path) -> None:
    """``joins.parse`` takes ``SUM(version`` for the entity of the first side."""
    text = "SUM(version.state)/COUNT_IF(visit.day = version.sk)"
    assert _found(_layer(tmp_path / "a", _measure(text, "none"))) == []
    text = "SUM(version.state)/COUNT_IF(version.state = version.sk)"
    assert len(_found(_layer(tmp_path / "b", _measure(text, "none")))) == 1


@pytest.mark.parametrize(
    ("expression", "gives", "once", "named", "stopped"),
    [
        # one text for two readings: 7 visits in the state 5, or 2 versions
        ("SUM(CASE WHEN version.state = 5 THEN 1 ELSE 0 END)", 7, 2, False, True),
        # the condition picks the number that is added up
        ("SUM(CASE WHEN version.state = 5 THEN 5 ELSE 10 END)", 75, 20, False, True),
        # the ways out: it counts the key of its grain, or names a hazard
        ("COUNT(CASE WHEN version.state = 5 THEN visit.id END)", 7, None, False, False),
        ("SUM(CASE WHEN version.state = 5 THEN 1 ELSE 0 END)", 7, 2, True, False),
    ],
    ids=["ones", "numbers", "the key of the grain", "a hazard"],
)
def test_another_entity_in_a_condition_only(
    tmp_path: Path, expression: str, gives: int, once: int | None, named: bool, stopped: bool
) -> None:
    """The gate asks whichever reading is right; a count of the grain's key says it itself."""
    with sqlite3.connect(":memory:") as conn:
        for text in ROWS:
            conn.execute(text)
        met = f"SELECT {expression} FROM visit JOIN version ON {chain.RANGE}"
        assert conn.execute(met).fetchall() == [(gives,)]
        if once is not None:
            assert conn.execute(f"SELECT {expression} FROM version").fetchall() == [(once,)]
    measure = _measure(expression, "none") | ({"hazards": ["H-0001"]} if named else {})
    root = _layer(tmp_path, measure, hazards=["H-0001"])
    _on(root, "H-0001", [TO_VERSION])
    assert len(_found(root)) == int(stopped)


def test_each_entity_it_reads_is_asked_for(tmp_path: Path) -> None:
    """The product of a visit and its version, once for each payment: both are repeated."""
    root = _layer(tmp_path, _measure("visit.amount * version.state", grain="payment"))
    assert [m.partition(", so")[0].partition(": ")[2] for m in _found(root)] == [
        "visit.to-version, payment.of-visit repeat the rows of version",
        "payment.of-visit repeats the rows of visit",
    ]
    # one hazard on the join both cross answers both
    doc = _measure("visit.amount * version.state", grain="payment") | {"hazards": ["H-0001"]}
    _change(root, VISITS, measures=[doc], hazards=["H-0001"])
    _on(root, "H-0001", [OF_VISIT])
    assert _found(root) == []


# --- which joins -----------------------------------------------------------------------------

PAIRS = {  # rows of the source and of the target that meet, at the most each cardinality lets
    "one_to_one": [(0, 0), (1, 1)],
    "many_to_one": [(0, 0), (1, 0)],
    "one_to_many": [(0, 0), (0, 1)],
    "many_to_many": [(0, 0), (0, 1), (1, 0), (1, 1)],
}
ENTITIES = ("payment", "visit", "version")


@pytest.mark.parametrize("to_visit", PAIRS)
@pytest.mark.parametrize("to_version", PAIRS)
def test_the_joins_that_repeat_are_those_that_repeat_on_rows(
    tmp_path: Path, to_visit: str, to_version: str
) -> None:
    """Every pair of cardinalities and every pair of entities: the entry stands exactly when
    SQLite finds a row of the entity more than once on the way to the grain."""
    chain._model(tmp_path, None, to_version)
    root = tmp_path / "model"
    payment = yaml.safe_load((root / "physical/entities/payment.yaml").read_text(encoding="utf-8"))
    payment["relationships"][0]["cardinality"] = to_visit
    _change(root, "physical/entities/payment.yaml", **payment)
    with sqlite3.connect(":memory:") as conn:
        for name, pairs in (("a", PAIRS[to_visit]), ("b", PAIRS[to_version])):
            conn.execute(f"CREATE TABLE {name} (source, target)")
            conn.executemany(f"INSERT INTO {name} VALUES (?, ?)", pairs)
        whole = "a JOIN b ON a.target = b.source"
        sides = {"payment": "a.source", "visit": "a.target", "version": "b.target"}
        for entity, grain in itertools.permutations(ENTITIES, 2):
            way = {"payment", "visit"} >= {entity, grain} and "a"
            way = way or ({"visit", "version"} >= {entity, grain} and "b") or whole
            side = "b.source" if way == "b" and entity == "visit" else sides[entity]
            sql = f"SELECT MAX(n) FROM (SELECT COUNT(*) AS n FROM {way} GROUP BY {side})"
            ((most,),) = conn.execute(sql).fetchall()
            _change(root, VISITS, measures=[_measure(f"{entity}.{KEYS[entity]}", "count", grain)])
            model = load_model(root)
            found = fan_out.at_another_grain(model, model.layers["visits"])
            assert [(f.entity, f.grain) for f in found] == [(entity, grain)] * (most > 1)


def test_rows_known_to_meet_more_than_one_repeat_the_source(tmp_path: Path) -> None:
    """Two visits lie in two versions each (D-056), so a visit counts twice at that grain."""
    measure = _measure("visit.amount", grain="version")
    assert _found(_visits(tmp_path / "a", "one_to_one", measures=[measure])) == []
    stated = _visits(tmp_path / "b", "one_to_one", chain.STATED, measures=[measure])
    assert len(_found(stated)) == 1


def test_a_join_of_unknown_cardinality_repeats(tmp_path: Path) -> None:
    root = _visits(tmp_path, "unknown", measures=[_measure("version.state")])
    assert len(_found(root)) == 1


def test_no_join_between_the_two_is_asked_for_too(tmp_path: Path) -> None:
    """Nothing says that a row counts once. Only a hazard on the entity can answer it."""
    root = _layer(tmp_path, _measure("version.state") | {"hazards": ["H-0001"]}, joins=[OF_VISIT])
    _change(root, VISITS, hazards=["H-0001"])
    _on(root, "H-0001", [TO_VERSION])
    (message,) = _found(root)
    assert "no join of the layer leads from version to visit, so one row may" in message
    _on(root, "H-0001", ["version"])
    assert _found(root) == []


@pytest.mark.parametrize("cardinality", ["many_to_one", "one_to_one"])
def test_a_set_of_targets_is_read_by_its_cardinality(tmp_path: Path, cardinality: str) -> None:
    root = _layer(tmp_path, _measure("version.state"), joins=[TO_VERSION])
    visit = yaml.safe_load((root / "physical/entities/visit.yaml").read_text(encoding="utf-8"))
    visit["relationships"][0] |= {
        "to": ["version", "payment"],
        "cardinality": cardinality,
        "discriminator": "day",
        "join": {
            "version": "visit.person_id = version.person_id",
            "payment": "visit.person_id = payment.visit_id",
        },
    }
    _change(root, "physical/entities/visit.yaml", **visit)
    assert len(_found(root)) == (cardinality == "many_to_one")


@pytest.mark.parametrize("left_out", ["visit", "version"])
def test_an_entity_the_layer_does_not_list_has_its_own_code(tmp_path: Path, left_out: str) -> None:
    listed = [{"entity": e, "current_row_rule": None} for e in ENTITIES if e != left_out]
    root = _layer(tmp_path, _measure("version.state"), entities=listed, joins=[])
    assert _found(root) == []
    assert len(_found(root, "outside_layer")) == 1


# --- what is an answer -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("applies_to", "status", "named", "stopped"),
    [
        ([TO_VERSION], "active", True, False),
        (["version"], "active", True, False),
        ([TO_VERSION], "active", False, True),
        ([TO_VERSION], "retired", True, True),
        (["visit"], "active", True, True),
        ([OF_VISIT], "active", True, True),
    ],
    ids=["join", "entity", "layer only", "retired", "the grain", "another join"],
)
def test_an_active_hazard_the_measure_names_is_the_answer(
    tmp_path: Path, applies_to: list[str], status: str, named: bool, stopped: bool
) -> None:
    measure = _measure("version.state", "avg") | ({"hazards": ["H-0001"]} if named else {})
    root = _layer(tmp_path, measure, hazards=["H-0001"])
    _on(root, "H-0001", applies_to, status)
    assert len(_found(root)) == int(stopped)
    model = load_model(root)
    (entry,) = fan_out.at_another_grain(model, model.layers["visits"])
    assert entry.answer == ("no answer" if stopped else "hazard H-0001")


def test_a_hazard_about_something_else_passes(tmp_path: Path) -> None:
    """The gate reads that the measure names a hazard on the entity, not what it says."""
    root = _layer(tmp_path, _measure("version.state") | {"hazards": ["H-0001"]})
    _change(root, VISITS, hazards=["H-0001"])
    _on(root, "H-0001", ["version"])
    _change(root, "registers/hazards/H-0001.yaml", title="A state may be empty")
    assert _found(root) == []


@pytest.mark.parametrize("column", ["version.sk", "visit.person_id"])
def test_a_distinct_concept_is_no_answer(tmp_path: Path, column: str) -> None:
    """It says which rows to keep, not that a row is meant to count many times."""
    concept = {"id": "one_row", "meaning": "One row.", "distinct": [column], "required": True}
    assert len(_found(_layer(tmp_path, _measure("version.state"), concepts=[concept]))) == 1


def test_one_hazard_answers_this_rule_and_the_rule_of_the_join(tmp_path: Path) -> None:
    """A ``many_to_many`` repeats both ends: the grain (D-060) and the entity (D-064)."""
    root = _visits(
        tmp_path, "many_to_many", joins=[TO_VERSION], measures=[_measure("version.state")]
    )
    assert len(_found(root)) == len(_found(root, "unanswered_repeat")) == 1
    named = _measure("version.state") | {"hazards": ["H-0001"]}
    _change(root, VISITS, measures=[named], hazards=["H-0001"])
    _on(root, "H-0001", [TO_VERSION])
    assert _found(root) == _found(root, "unanswered_repeat") == []


# --- which layers, and where it is said ------------------------------------------------------


def test_a_draft_is_not_stopped_and_fact_status_lists_it(tmp_path: Path) -> None:
    root = _layer(tmp_path, _measure("version.state", "avg"))
    _change(root, VISITS, status="draft")
    assert _found(root) == []
    (row,) = other_grain(load_model(root))
    assert (row.layer, row.status, len(row.open)) == ("visits", "draft", 1)
    text = runner.invoke(app, ["status", "--root", str(root)]).output
    assert (
        "measures that read another entity and no field of their grain: 1\n"
        "  visits (draft): 1; no answer 1\n"
        "    one reads version and no field of visit (visit.to-version repeats the rows of "
        "version): no answer\n"
    ) in text
    assert "settle the 1 measures of layer visits that read another entity" in text


def test_a_model_without_such_a_measure_prints_no_block(tmp_path: Path) -> None:
    root = _layer(tmp_path, _measure("visit.amount"))
    text = runner.invoke(app, ["status", "--root", str(root)]).output
    assert "read another entity" not in text


def test_fact_lookup_tells_a_consumer(tmp_path: Path) -> None:
    root = _layer(tmp_path, _measure("version.state", "avg") | {"hazards": ["H-0001"]})
    _change(root, VISITS, hazards=["H-0001"])
    _on(root, "H-0001", [TO_VERSION])
    text = runner.invoke(app, ["lookup", "--layer", "visits", "--root", str(root)]).output
    assert (
        "    reads version and no field of its grain visit: visit.to-version repeats the rows of "
        "version, so one row may count many times: hazard H-0001\n"
    ) in text


def test_no_measure_of_the_examples_has_the_form() -> None:
    for example in ("chinook", "qcew", "tpch"):
        assert other_grain(load_model(ROOT / "examples" / example)) == []


# --- a layer that is proven ------------------------------------------------------------------


def _at_the_line(tmp_path: Path) -> tuple[Path, str]:
    """``invoice_total`` with its grain written as ``invoice_line``: the reference and the
    consumer add up an invoice once for each of its lines, and no other check sees it."""
    root, url = chinook(tmp_path)
    layer = root / "semantic" / LAYER / "layer.yaml"
    text = layer.read_text(encoding="utf-8")
    grain = "grain: {entity: invoice_line, fields: [InvoiceLineId]}"
    head, _, tail = text.rpartition("grain: {entity: invoice, fields: [InvoiceId]}")
    layer.write_text(head + grain + tail, encoding="utf-8")
    return root, url


def _accept(root: Path, url: str) -> None:
    result = _run(root, url)
    assert result.proven() and result.counts()["all"]["pass"] == 33
    harness.write(root, result)
    assert harness.accept(root, LAYER)


def test_the_wrong_total_is_proven_and_only_this_code_stops_it(tmp_path: Path) -> None:
    root, url = _at_the_line(tmp_path)
    _accept(root, url)
    item = root / "semantic" / LAYER / "corpus" / "33-invoice-total-2024.yaml"
    reference = json.loads(item.read_text(encoding="utf-8"))["reference"]
    with sqlite3.connect(tmp_path / "chinook.db") as conn:
        ((over_lines,),) = conn.execute(reference.replace("invoice_line", "InvoiceLine"))
        ((once,),) = conn.execute(
            "SELECT SUM(Total) FROM invoice WHERE InvoiceDate >= '2024-01-01' "
            "AND InvoiceDate < '2025-01-01'"
        )
    assert (round(over_lines, 2), round(once, 2)) == (7952.21, 2156.07)
    assert _codes(root) == [("layers", CODE)]
    report = migrate.report(root)
    assert report.another_grain == (LAYER,) and report.unanswered == ()
    (line,) = [i for i in report.lines() if "D-064" in i]
    assert line.startswith(f"say what the measure counts (D-064): layer {LAYER} is reviewed")


def test_the_layer_passes_when_the_measure_says_it_is_meant(tmp_path: Path) -> None:
    root, url = _at_the_line(tmp_path)
    hazard = {
        "kind": "hazard",
        "id": "H-0001",
        "title": "An invoice counts once for each of its lines",
        "status": "active",
        "description": "The total is added up once for each line. For money billed, use revenue.",
        "applies_to": ["invoice_line.to-invoice"],
        "evidence": [sorted(load_model(root).evidence)[0]],
    }
    path = root / "registers" / "hazards" / "H-0001.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(hazard, sort_keys=False), encoding="utf-8")
    layer = root / "semantic" / LAYER / "layer.yaml"
    doc = yaml.safe_load(layer.read_text(encoding="utf-8"))
    doc["measures"][-1]["hazards"] = doc["hazards"] = ["H-0001"]
    layer.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    _accept(root, url)
    assert _codes(root) == []
    assert migrate.report(root).another_grain == ()
