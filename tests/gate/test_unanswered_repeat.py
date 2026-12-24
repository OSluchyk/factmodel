"""A reviewed layer answers every join that repeats one of its measures (D-060).

The gate reads the pairs of ``fact status`` (``fan_out.answers``): a measure a repeated row
changes, a join of the layer that repeats the rows of its grain, and the answer the layer states:
a required ``distinct`` concept on the entity whose rows multiply, or an active hazard the measure
names that applies to the join or to that entity. A pair with no answer fails the stage
``layers`` with ``unanswered_repeat``, whatever makes the join repeat.

The toy model is a chain, ``payment -> visit -> version``; the Chinook copy is the one of
``test_repeated_reference``, with ``invoice_total`` repeated by the join from ``invoice_line``.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel import migrate
from factmodel.cli import app
from factmodel.core import fan_out
from factmodel.equivalence import harness
from factmodel.gate.runner import SKIP, run_gate
from factmodel.model.loader import LoadIssue, load_model
from factmodel.status import repeated
from tests.equivalence import test_rows_that_meet_more_than_one as chain
from tests.equivalence.test_repeated_measure_answers import (
    JOIN,
    _concept,
    _edit,
    _hazard,
    answered,
    qcew_without_answers,
)
from tests.equivalence.test_repeated_reference import LAYER, ROOT, _run, chinook

CODE = "unanswered_repeat"
STATED = chain.STATED
TO_VERSION = chain.JOIN
OF_VISIT = "payment.of-visit"
VISITS = "semantic/visits/layer.yaml"
runner = CliRunner()


# --- the toy model ---------------------------------------------------------------------------


def _change(root: Path, rel: str, **keys: Any) -> None:
    path = root / rel
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    path.write_text(yaml.safe_dump(doc | keys, sort_keys=False), encoding="utf-8")


def _visits(tmp_path: Path, cardinality: str, expected: Any = None, **layer: Any) -> Path:
    """A reviewed layer over the chain, whose join ``visit.to-version`` is given."""
    chain._model(tmp_path, expected, cardinality)
    root = tmp_path / "model"
    _change(root, VISITS, status="reviewed", **layer)
    return root


def _on(root: Path, hazard_id: str, applies_to: list[str], status: str = "active") -> None:
    _hazard(root, hazard_id, applies_to, status)
    path = root / "registers" / "hazards" / f"{hazard_id}.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) | {"evidence": ["ev-confirmed"]}
    if status == "retired":
        doc["retirement_evidence"] = ["ev-confirmed"]
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")


def _issues(root: Path) -> list[LoadIssue]:
    (stage,) = run_gate(root, only="layers").stages
    assert stage.verdict != SKIP  # no earlier stage blocks this one
    return [i for i in stage.issues if i.code == CODE]


def _pairs(root: Path) -> list[tuple[str, str]]:
    """The measure and the join of each finding, read from its message."""
    words = [str(i.message).split(" ") for i in _issues(root)]
    assert all(w[1] == "over" for w in words)
    return [(w[0], w[2]) for w in words]


def _codes(root: Path) -> list[tuple[str, str]]:
    return [(s.name, i.code) for s in run_gate(root).stages for i in s.issues]


VERSIONS = ("versions", TO_VERSION)
THROUGH = ("versions", OF_VISIT)
VISIT = ("visit_amount", OF_VISIT)
# `versions` counts versions and `visit_amount` sums visits; `visit_max` never needs an answer
ONE_SIDE = [VISIT, THROUGH, VERSIONS]
BOTH_SIDES = [VISIT, ("visit_amount", TO_VERSION), THROUGH, VERSIONS, ("paid", TO_VERSION)]


@pytest.mark.parametrize(
    ("cardinality", "expected", "pairs"),
    [
        ("many_to_many", None, BOTH_SIDES),
        ("unknown", None, BOTH_SIDES),
        ("many_to_one", None, ONE_SIDE),
        ("many_to_one", STATED, BOTH_SIDES),
        ("one_to_many", None, [VISIT, ("visit_amount", TO_VERSION), THROUGH, ("paid", TO_VERSION)]),
        ("one_to_one", None, [VISIT, THROUGH]),
        (
            "one_to_one",
            STATED,
            [VISIT, ("visit_amount", TO_VERSION), THROUGH, ("paid", TO_VERSION)],
        ),
    ],
)
def test_every_join_that_repeats_needs_an_answer(
    tmp_path: Path, cardinality: str, expected: Any, pairs: list[tuple[str, str]]
) -> None:
    """One rule, whatever makes the join repeat. ``paid`` reaches ``visit.to-version`` through
    the visit, and ``versions`` reaches ``payment.of-visit`` the same way."""
    root = _visits(tmp_path, cardinality, expected)
    assert _pairs(root) == pairs


@pytest.mark.parametrize("rows", [1, 2, 5000])
def test_the_number_of_stated_rows_plays_no_part(tmp_path: Path, rows: int) -> None:
    root = _visits(tmp_path, "many_to_one", STATED | {"repeated_rows": rows})
    assert _pairs(root) == BOTH_SIDES


def test_the_message_names_the_measure_the_join_and_the_rows_that_multiply(tmp_path: Path) -> None:
    root = _visits(tmp_path, "many_to_many")
    first, second, third = _issues(root)[:3]
    lines = (root / VISITS).read_text(encoding="utf-8").splitlines()
    assert first.file == second.file == third.file == VISITS
    assert lines[first.line - 1] == lines[second.line - 1] == "- id: visit_amount"
    assert lines[third.line - 1] == "- id: versions"
    assert first.message == (
        "visit_amount over payment.of-visit has no answer: the join repeats the rows the "
        "measure aggregates, once for each matching row of payment"
    )
    assert second.message == (
        "visit_amount over visit.to-version has no answer: the join repeats the rows the "
        "measure aggregates, once for each matching row of version"
    )


@pytest.mark.parametrize(
    ("aggregation", "expression", "stopped"),
    [
        ("sum", "visit.amount", True),
        ("count", "visit.amount", True),
        ("avg", "visit.amount", True),
        ("none", "SUM(visit.amount) / COUNT(visit.day)", True),
        ("min", "visit.amount", False),
        ("max", "visit.amount", False),
        ("count_distinct", "visit.person_id", False),
        ("none", "MAX(visit.amount) - MIN(visit.amount)", False),
        ("none", "APPROX_COUNT_DISTINCT(visit.person_id)", False),
        ("none", "MAX(visit.amount) / SUM(visit.amount)", True),
        ("none", "TOTAL(visit.amount)", True),
    ],
)
def test_a_measure_no_repeated_row_changes_needs_none(
    tmp_path: Path, aggregation: str, expression: str, stopped: bool
) -> None:
    measure = chain._measure("one", "visit.amount", aggregation, "id") | {"expression": expression}
    root = _visits(tmp_path, "many_to_one", measures=[measure])
    assert _pairs(root) == ([("one", OF_VISIT)] if stopped else [])


def test_a_join_the_layer_does_not_list_needs_none(tmp_path: Path) -> None:
    root = _visits(tmp_path, "many_to_many", joins=[OF_VISIT])
    assert _pairs(root) == [VISIT]


# --- what is an answer -----------------------------------------------------------------------


def _distinct(*fields: str, **more: Any) -> dict[str, Any]:
    return {"id": "one_row", "meaning": "One row.", "distinct": list(fields), **more}


VISIT_SUM = [chain._measure("visit_amount", "visit.amount", "sum", "id")]


@pytest.mark.parametrize("expected", [None, STATED], ids=["many_to_many", "repeated_rows"])
@pytest.mark.parametrize(
    ("concept", "says"),
    [
        (_distinct("version.person_id", required=True), None),
        (_distinct("version.person_id", "version.state", required=True), None),
        (_distinct("version.person_id"), " (concept one_row present, not required)"),
        (
            _distinct("version.person_id", required=False),
            " (concept one_row present, not required)",
        ),
        (_distinct("visit.person_id", required=True), ""),
        (_distinct("version.person_id", "visit.person_id", required=True), ""),
        ({"id": "state", "meaning": "The state.", "field": "version.state", "required": True}, ""),
    ],
    ids=[
        "one field",
        "two fields",
        "no required",
        "not required",
        "near end",
        "two",
        "no distinct",
    ],
)
def test_a_required_distinct_concept_on_the_far_end_is_an_answer(
    tmp_path: Path, expected: Any, concept: dict[str, Any], says: str | None
) -> None:
    root = _visits(
        tmp_path,
        "many_to_one" if expected else "many_to_many",
        expected,
        joins=[TO_VERSION],
        concepts=[concept],
        measures=VISIT_SUM,
    )
    found = [str(i.message).partition(":")[0] for i in _issues(root)]
    want = [] if says is None else [f"visit_amount over {TO_VERSION} has no answer{says}"]
    assert found == want


@pytest.mark.parametrize("expected", [None, STATED], ids=["many_to_many", "repeated_rows"])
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
    ids=["join", "far end", "layer only", "retired", "near end", "another join"],
)
def test_an_active_hazard_the_measure_names_is_an_answer(
    tmp_path: Path,
    expected: Any,
    applies_to: list[str],
    status: str,
    named: bool,
    stopped: bool,
) -> None:
    measure = VISIT_SUM[0] | ({"hazards": ["H-0001"]} if named else {})
    root = _visits(
        tmp_path,
        "many_to_one" if expected else "many_to_many",
        expected,
        joins=[TO_VERSION],
        hazards=["H-0001"],
        measures=[measure],
    )
    _on(root, "H-0001", applies_to, status)
    assert _pairs(root) == ([("visit_amount", TO_VERSION)] if stopped else [])


def test_an_answer_for_one_join_does_not_answer_the_other(tmp_path: Path) -> None:
    root = _visits(tmp_path, "many_to_many", concepts=[_distinct("version.sk", required=True)])
    assert _pairs(root) == [VISIT, THROUGH, VERSIONS]


def test_one_hazard_answers_every_measure_that_names_it(tmp_path: Path) -> None:
    root = _visits(tmp_path, "many_to_many", hazards=["H-0001"])
    path = root / VISITS
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    for measure in doc["measures"]:
        measure["hazards"] = ["H-0001"]
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    _on(root, "H-0001", [OF_VISIT, TO_VERSION])
    assert _pairs(root) == []


@pytest.mark.parametrize(
    ("concepts", "hazard"),
    [
        ([_distinct("version.sk", required=True)], None),
        ([_distinct("version.state", required=True)], None),
        ([], ["version"]),
    ],
    ids=["the whole key", "not the join column", "a hazard about something else"],
)
def test_an_answer_is_not_tried_on_rows(
    tmp_path: Path, concepts: list[dict[str, Any]], hazard: list[str] | None
) -> None:
    """The three false answers D-060 names: each passes. A concept over the whole key removes
    no row; one that leaves out the column the join is held on joins the wrong rows; the
    hazard says only that a state may be empty."""
    measure = VISIT_SUM[0] | ({"hazards": ["H-0001"]} if hazard else {})
    root = _visits(
        tmp_path,
        "many_to_many",
        joins=[TO_VERSION],
        concepts=concepts,
        measures=[measure],
        **({"hazards": ["H-0001"]} if hazard else {}),
    )
    if hazard:
        _on(root, "H-0001", hazard)
        _change(root, "registers/hazards/H-0001.yaml", title="A state may be empty")
    assert _pairs(root) == []


# --- which layers and which joins ------------------------------------------------------------


def test_a_draft_is_not_stopped(tmp_path: Path) -> None:
    """The author writes the answers in a draft; ``fact status`` lists its pairs."""
    root = _visits(tmp_path, "many_to_many")
    assert len(_pairs(root)) == 5
    _change(root, VISITS, status="draft")
    assert _pairs(root) == []
    (row,) = repeated(load_model(root))
    assert (row.status, len(row.open)) == ("draft", 5)


@pytest.mark.parametrize("status", ["reviewed", "draft"])
@pytest.mark.parametrize(
    "link",
    [
        {
            "to": ["version", "payment"],
            "discriminator": "day",
            "join": {
                "version": "visit.person_id = version.person_id",
                "payment": "visit.person_id = payment.visit_id",
            },
        },
        {"to": "visit", "join": "visit.person_id = visit.id"},
    ],
    ids=["a set of targets", "itself"],
)
def test_a_join_that_is_not_evaluated_is_said_to_be_not_checked(
    tmp_path: Path, link: dict[str, Any], status: str
) -> None:
    root = _visits(tmp_path, "many_to_many", joins=[TO_VERSION], measures=VISIT_SUM)
    _change(root, VISITS, status=status)
    entity = root / "physical" / "entities" / "visit.yaml"
    doc = yaml.safe_load(entity.read_text(encoding="utf-8"))
    doc["relationships"][0] |= link
    entity.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    assert _pairs(root) == []
    report = run_gate(root, only="layers")
    lines = [str(n) for n in report.not_checked if "D-060" in str(n)]
    if status == "draft":
        assert lines == []
    else:
        (line,) = lines
        assert f"for each measure that the join {TO_VERSION!r}, or a join reached only" in line
        assert "it has a set of targets or joins an entity to itself" in line
    _change(root, VISITS, measures=[VISIT_SUM[0] | {"aggregation": "max"}])
    assert _pairs(root) == []
    assert not [n for n in run_gate(root, only="layers").not_checked if "D-060" in str(n)]


def test_a_join_reached_only_through_one_that_is_not_evaluated_gives_no_pair(
    tmp_path: Path,
) -> None:
    """``payment`` reaches ``version`` only by ``visit``, and its join there has two targets:
    the sum of payments gets no pair, and the line says so. The visits have theirs."""
    root = _visits(tmp_path, "many_to_many")
    assert ("paid", TO_VERSION) in _pairs(root)
    entity = root / "physical" / "entities" / "payment.yaml"
    doc = yaml.safe_load(entity.read_text(encoding="utf-8"))
    doc["relationships"][0] |= {
        "to": ["visit", "version"],
        "discriminator": "paid",
        "join": {
            "visit": "payment.visit_id = visit.id",
            "version": "payment.visit_id = version.sk",
        },
    }
    entity.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    assert _pairs(root) == [("visit_amount", TO_VERSION), VERSIONS]
    (line,) = [str(n) for n in run_gate(root, only="layers").not_checked if "D-060" in str(n)]
    assert f"the join {OF_VISIT!r}, or a join reached only through it, repeats" in line


CURRENT = "version.valid_to IS NULL"


@pytest.mark.parametrize("by", ["the current-row rule", "a required predicate"])
def test_a_rule_that_leaves_one_row_is_not_read(tmp_path: Path, by: str) -> None:
    """A visit joined to every version of its person: ``many_to_many``. The layer's own rule
    leaves one version, so no sum doubles, and the pair has no answer all the same. With the
    rule in the join text the join is ``many_to_one``, and nothing is asked."""
    root = _visits(tmp_path, "many_to_many", joins=[TO_VERSION], measures=VISIT_SUM)
    bare = "visit.person_id = version.person_id"

    def joined(text: str, cardinality: str) -> None:
        entity = root / "physical" / "entities" / "visit.yaml"
        doc = yaml.safe_load(entity.read_text(encoding="utf-8"))
        doc["relationships"][0] |= {"join": text, "cardinality": cardinality}
        entity.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")

    joined(bare, "many_to_many")
    if by == "the current-row rule":
        version = "physical/entities/version.yaml"
        _change(root, version, keys={"primary": ["sk"], "current_row_rule": CURRENT})
        rules = {"payment": None, "visit": None, "version": CURRENT}
        listed = [{"entity": e, "current_row_rule": r} for e, r in rules.items()]
        _change(root, VISITS, entities=listed)
    else:
        concept = {"id": "current", "meaning": "The current version.", "predicate": CURRENT}
        _change(root, VISITS, concepts=[concept | {"required": True}])
    assert _pairs(root) == [("visit_amount", TO_VERSION)]
    joined(f"{bare} AND {CURRENT}", "many_to_one")
    assert _pairs(root) == []
    # the join promises one row, so a probe now measures it
    assert runner.invoke(app, ["probe", "generate", "--root", str(root)]).exit_code == 0
    assert (root / "probes" / "fan-out-visit-to-version.yaml").is_file()


def test_the_gate_and_fact_status_name_the_same_pairs(tmp_path: Path) -> None:
    """QCEW with its answers taken out: 18 pairs in both. The example as it is: none."""
    root = qcew_without_answers(tmp_path)
    (row,) = repeated(load_model(root))
    assert (row.pairs, len(row.open)) == (18, 18)
    assert [f"{measure} over {join}" for measure, join in _pairs(root)] == list(row.open)
    example = ROOT / "examples" / "qcew"
    (row,) = repeated(load_model(example))
    assert (row.pairs, row.open, _pairs(example)) == (18, (), [])


# --- a layer that is proven ------------------------------------------------------------------


def _proven(root: Path, url: str) -> None:
    """Run the Chinook copy and accept the run. No corpus item uses ``invoice_total`` or its
    join: the measure stands under ``untested`` with a reason (D-023)."""
    corpus = root / "semantic" / LAYER / "corpus"
    for path in corpus.glob("3[23]-*.yaml"):
        path.unlink()
    layer = root / "semantic" / LAYER / "layer.yaml"
    doc = yaml.safe_load(layer.read_text(encoding="utf-8"))
    doc["untested"] = [{"kind": "measure", "id": "invoice_total", "reason": "No item yet."}]
    layer.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    result = _run(root, url)
    assert result.proven()
    harness.write(root, result)
    assert harness.accept(root, LAYER)


def test_the_copy_that_says_nothing_fails_with_this_code_alone(tmp_path: Path) -> None:
    """No reference sums over the join and the accepted run is right: only the rule stops the
    layer. ``fact check`` exits 1 and says what to do; ``fact migrate`` names the layer."""
    root, url = chinook(tmp_path)
    _proven(root, url)
    assert _codes(root) == [("layers", CODE)]
    result = runner.invoke(app, ["check", "--root", str(root)])
    assert result.exit_code == 1
    text = " ".join(result.output.split())
    assert f"invoice_total over {JOIN} has no answer" in text
    assert "a distinct concept on the entity whose rows multiply" in text
    report = migrate.report(root)
    assert report.unanswered == (LAYER,) and report.repeated == ()
    (line,) = [i for i in report.lines() if "D-060" in i]
    assert line.startswith(f"answer the joins (D-060): layer {LAYER} is reviewed")


@pytest.mark.parametrize("answer", ["concept", "hazard"])
def test_the_copy_passes_with_either_answer(tmp_path: Path, answer: str) -> None:
    root, url = chinook(tmp_path)
    if answer == "concept":
        _edit(root, [_concept("invoice_line", True)], [])
    else:
        answered(root)
    _proven(root, url)
    model = load_model(root)
    (pair,) = fan_out.answers(model, model.layers[LAYER])
    assert (bool(pair.concepts), bool(pair.hazards)) == (answer == "concept", answer == "hazard")
    assert _codes(root) == []
    assert migrate.report(root).unanswered == ()
