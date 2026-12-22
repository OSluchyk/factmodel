"""Gate stage `layers` (D-019): each rule fails on its own, starting from a valid layer."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from factmodel.equivalence import fingerprint as prints
from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import read_corpus
from factmodel.equivalence.fingerprint import fingerprint
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model

CASE = Path(__file__).resolve().parents[1] / "fixtures" / "hard-cases" / "layer-minimal"
LAYER = "semantic/employment/layer.yaml"


def _model(tmp_path: Path) -> Path:
    root = tmp_path / "model"
    shutil.copytree(CASE, root, ignore=shutil.ignore_patterns("expected"))
    return root


def _codes(root: Path) -> list[str]:
    report = run_gate(root)
    stage = next(s for s in report.stages if s.name == "layers")
    assert report.failed in ([], ["layers"]), report.failed
    return [i.code for i in stage.issues]


def _edit(root: Path, old: str, new: str, rel: str = LAYER) -> None:
    path = root / rel
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


ITEM_REFERENCE = "SELECT SUM(employment.employment) FROM employment"
ITEM = f"id: total\nrequest:\n  kind: total\nreference: {ITEM_REFERENCE}\nmode: same_rows\n"
# a reference that uses every element of the layer
BY_AREA = (
    "SELECT areas.area_code, SUM(employment.employment) FROM employment "
    "JOIN areas ON employment.area_code = areas.area_code GROUP BY areas.area_code"
)


def with_corpus(root: Path) -> None:
    """The consumer names a corpus of one item, as every consumer with an accepted run does."""
    consumer = root / Path(LAYER).parent / "consumer.yaml"
    text = consumer.read_text(encoding="utf-8")
    if "corpus:" not in text:
        consumer.write_text(text + "corpus:\n  location: corpus\n", encoding="utf-8")
        (consumer.parent / "corpus").mkdir()
        (consumer.parent / "corpus" / "total.yaml").write_text(ITEM, encoding="utf-8")


def passing_run(root: Path, layer: str = "employment") -> dict[str, Any]:
    """What the harness records of a run in which every item of the corpus passes: the items,
    their counts, the share, the threshold and the verdict (D-021)."""
    model = load_model(root)
    found = model.layers[layer]
    consumer = model.consumers[found.consumer]
    result = harness.RunResult(layer, consumer.id, "", "", "")
    result.threshold = harness.threshold_of(consumer)
    folder = prints.corpus_folder(root, model, found)
    for item in read_corpus(folder) if folder is not None and folder.is_dir() else []:
        gap, finding = item.known_gap is not None, item.finding
        result.items.append(
            harness.ItemResult(item.id, item.mode, "pass", known_gap=gap, finding=finding)
        )
    keys = ("counts", "threshold", "share", "proven", "unexplained", "items")
    return {k: v for k, v in result.summary().items() if k in keys}


def coverage_of(root: Path, layer: str = "employment") -> dict[str, Any]:
    """The coverage the harness records of a run in which every item of the corpus passes
    (D-023)."""
    model = load_model(root)
    found = model.layers[layer]
    folder = prints.corpus_folder(root, model, found)
    items = read_corpus(folder) if folder is not None and folder.is_dir() else []
    traced = [("pass", tracing.trace(item.reference, found, model)) for item in items]
    return tracing.coverage(found, model, traced).summary()


def _stamp(root: Path, run: dict[str, object], layer: str = "employment") -> None:
    """Write an accepted run that says what its items give (D-021), with the fingerprint of
    the files as they are now (D-027)."""
    with_corpus(root)
    run = {**passing_run(root, layer), **run}
    run["fingerprint"] = fingerprint(root, load_model(root), layer)
    path = root / "equivalence" / "accepted.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"layers": {layer: run}}), encoding="utf-8")


def _restamp(root: Path) -> None:
    """Refresh the fingerprint of an accepted run after an edit the test makes on purpose."""
    path = root / "equivalence" / "accepted.json"
    run = json.loads(path.read_text(encoding="utf-8"))["layers"]["employment"]
    _stamp(root, run)


def test_the_minimal_layer_passes(tmp_path: Path) -> None:
    assert _codes(_model(tmp_path)) == []


@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        ("consumer: employment-sql", "consumer: other-sql", "missing_consumer"),
        ("- entity: areas\n  current_row_rule: null\n", "", "join_outside_layer outside_layer"),
        ("field: areas.area_code", "field: industries.industry_code", "outside_layer"),
        ("expression: employment.employment", "expression: employment.nothing", "bad_expression"),
        ("expression: employment.employment", "expression: SUM(employment", "bad_expression"),
        (
            "  current_row_rule: null\n- entity: areas",
            "  current_row_rule: year > 0\n- entity: areas",
            "current_row_rule",
        ),
        ("  suppressed: not_applicable", "  suppressed: exclude", "missing_companion"),
        (
            "  hazards: [H-0001]\nhazards",
            "  hazards: [H-0001]\n  formula_source: ev-none\nhazards",
            "missing_evidence",
        ),
        (
            "- entity: employment\n  current_row_rule: null\n",
            "- entity: employment\n  current_row_rule: null\n  default_filters: [nothing]\n",
            "unknown_concept",
        ),
        ("status: draft", "status: reviewed", "not_accepted"),
    ],
)
def test_each_rule_fails_alone(tmp_path: Path, old: str, new: str, code: str) -> None:
    root = _model(tmp_path)
    _edit(root, old, new)
    assert _codes(root) == code.split()


INDUSTRIES = "physical/entities/industries.yaml"
EMPLOYMENT = "physical/entities/employment.yaml"


def _hazard_h2(root: Path) -> None:
    """An active hazard H-0002 that applies to a relationship outside the layer."""
    hazard = {
        **{"kind": "hazard", "id": "H-0002", "title": "Codes", "status": "active"},
        **{"description": "A code is reused.", "evidence": ["ev-confirmed"]},
        "applies_to": ["industries.parent"],
    }
    (root / "registers" / "hazards" / "H-0002.yaml").write_text(json.dumps(hazard))


def _with_industries(root: Path) -> None:
    """The layer joins industries too: one path to each entity, so second_path accepts it."""
    _edit(
        root,
        "- entity: areas\n",
        "- entity: industries\n  current_row_rule: null\n- entity: areas\n",
    )
    _edit(root, "- employment.in-area\n", "- employment.in-area\n- employment.in-industry\n")


def _field_hazard(root: Path, rel: str, meaning: str) -> None:
    _edit(root, f"  meaning: {meaning}\n", f"  meaning: {meaning}\n  hazards: [H-0002]\n", rel)


def _inherited(root: Path) -> dict[str, str]:
    from factmodel.gate.stages.layers import inherited_hazards

    model = load_model(root)
    return inherited_hazards(model, model.layers["employment"])


def test_a_hazard_of_a_field_only_a_join_reads_is_not_inherited(tmp_path: Path) -> None:
    """The hazards of the fields a concept or a measure reads pass to the layer; those of a
    field read only by a join condition do not. The join is no self-reference and no second
    path (round 62 used the self-reference, which second_path now stops)."""
    from tests.gate.test_gate import _project

    root = _model(tmp_path)
    _hazard_h2(root)
    (root / INDUSTRIES).write_text(
        (root / INDUSTRIES)
        .read_text()
        .replace(
            "- name: industry_code\n  type: TEXT\n  nullable: false\n",
            "- name: industry_code\n  type: TEXT\n  nullable: false\n  hazards: [H-0002]\n",
        )
    )
    _with_industries(root)
    _project(root)
    assert "H-0002" not in _inherited(root)
    assert _codes(root) == []
    _field_hazard(root, EMPLOYMENT, "Year.")
    assert _inherited(root)["H-0002"] == "employment.year"
    assert _codes(root) == ["missing_hazard"]


def test_a_hazard_of_a_field_only_a_rollup_reads_is_not_inherited(tmp_path: Path) -> None:
    """A rollup's field is a grain field (bad_rollup otherwise), so the grain passes its hazard
    on; read by the rollup alone, it does not."""
    root = _model(tmp_path)
    _hazard_h2(root)
    _field_hazard(root, EMPLOYMENT, "The year before, for the change over the year.")
    _edit(
        root,
        "  suppressed: not_applicable\n",
        "  suppressed: not_applicable\n  rollups:\n  - {hierarchy: industries.parent, "
        "field: prior_year}\n",
    )
    assert "H-0002" not in _inherited(root)
    _edit(
        root,
        "fields: [area_code, industry_code, year]",
        "fields: [area_code, industry_code, year, prior_year]",
    )
    assert _inherited(root)["H-0002"] == "employment.prior_year"


def test_a_hazard_of_a_values_table_column_is_not_inherited(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _hazard_h2(root)
    _field_hazard(root, "physical/entities/areas.yaml", "Area title.")
    table = "  values_table: {entity: areas, columns: [area_code, area_title]}\n"
    _edit(root, "  field: areas.area_code\n", table)
    assert "H-0002" not in _inherited(root)
    _edit(root, table, "  distinct: [areas.area_title]\n")
    assert _inherited(root)["H-0002"] == "areas.area_title"


def test_a_hazard_of_a_current_row_rule_field_is_not_inherited(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _hazard_h2(root)
    _field_hazard(root, EMPLOYMENT, "The year before, for the change over the year.")
    rule = "current_row_rule: prior_year IS NULL"
    _edit(root, "- entity: employment\n  current_row_rule: null", f"- entity: employment\n  {rule}")
    _edit(root, "  current_row_rule: null\nevidence:", f"  {rule}\nevidence:", EMPLOYMENT)
    assert "H-0002" not in _inherited(root)
    assert "missing_hazard" not in _codes(root)


def test_a_measure_hazard_must_be_listed_by_the_layer(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _edit(root, "hazards: [H-0001]\n", "", rel=LAYER)  # the layer-level list (last line)
    assert sorted(_codes(root)) == ["measure_hazard", "missing_hazard"]


def test_reviewed_with_an_accepted_run_passes(tmp_path: Path) -> None:
    root = _model(tmp_path)
    _edit(root, "status: draft", "status: reviewed")
    (root / "equivalence").mkdir()
    (root / "equivalence" / "accepted.json").write_text(
        json.dumps({"layers": {"employment": {"proven": True}}}), encoding="utf-8"
    )
    # D-027: an accepted run without a fingerprint no longer proves a reviewed layer
    assert _codes(root) == ["no_fingerprint"]
    _stamp(root, {"proven": True})
    # D-023: an accepted run without coverage no longer proves a reviewed layer
    assert _codes(root) == ["no_coverage"]
    # the one item reads employment alone: the coverage it gives leaves three elements
    _stamp(root, {"proven": True, "coverage": coverage_of(root)})
    assert _codes(root) == ["missing_reason"] * 3
    # a list of tested elements written by hand is not what the item gives
    tested = ["entity employment", "entity areas", "join employment.in-area", "concept area"]
    forged = coverage_of(root) | {"tested": [*tested, "measure (weak) employment"]}
    _stamp(root, {"proven": True, "coverage": forged})
    assert set(_codes(root)) == {"inconsistent_accepted"}
    _edit(root, ITEM_REFERENCE, BY_AREA, "semantic/employment/corpus/total.yaml")
    _stamp(root, {"proven": True, "coverage": coverage_of(root)})
    assert _codes(root) == []
    (root / "equivalence" / "accepted.json").write_text(
        json.dumps({"layers": {"employment": {"proven": False}}}), encoding="utf-8"
    )
    assert _codes(root) == ["not_accepted"]


D023 = {
    "layer-untested": [],
    "layer-untested-unknown": ["unknown_untested", "unknown_untested"],
    "layer-untested-no-coverage": ["no_coverage"],
    "layer-untested-missing-reason": ["missing_reason"],
    "layer-untested-stale": ["stale_untested"],
    "layer-accepted-no-fingerprint": ["no_fingerprint"],
    "layer-accepted-stale": ["stale_accepted"],
}


@pytest.mark.parametrize("case", sorted(D023))
def test_each_d023_and_d027_code_fails_on_its_hard_case(case: str) -> None:
    root = CASE.parent / case
    assert _codes(root) == D023[case]


def test_a_predicate_concept_needs_no_reason_and_its_entry_is_never_stale(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(CASE.parent / "layer-untested", root)
    _edit(
        root,
        "concepts:\n",
        "concepts:\n- id: recent\n  meaning: After 2000.\n  predicate: employment.year > 2000\n",
    )
    _stamp(root, {"coverage": coverage_of(root)})
    assert _codes(root) == []  # not tested, not enforced
    _edit(
        root,
        "untested:\n",
        "untested:\n- kind: concept\n  id: recent\n  reason: Written with another form.\n",
    )
    # a passing item writes the predicate as the layer does: the concept is tested
    reference = f"{ITEM_REFERENCE} WHERE employment.year > 2000"
    _edit(root, ITEM_REFERENCE, reference, "semantic/employment/corpus/total.yaml")
    coverage = coverage_of(root)
    assert "concept recent (as written)" in coverage["tested"]
    _stamp(root, {"coverage": coverage})
    assert _codes(root) == []


@pytest.mark.parametrize(
    "rollup",
    [
        "{hierarchy: employment.in-area, field: nothing}",
        "{hierarchy: employment.in-area, field: area_code, suppressed: area}",
    ],
)
def test_a_bad_rollup_fails(tmp_path: Path, rollup: str) -> None:
    root = _model(tmp_path)
    _edit(
        root, "  hazards: [H-0001]\nhazards", f"  hazards: [H-0001]\n  rollups: [{rollup}]\nhazards"
    )
    assert _codes(root) == ["bad_rollup"]


def test_a_hand_edited_join_table_fails_derived_not_authored(tmp_path: Path) -> None:
    root = _model(tmp_path)
    table = root / "semantic" / "employment" / "generated" / "joins.tsv"
    table.write_text(table.read_text(encoding="utf-8") + "extra\trow\n", encoding="utf-8")
    report = run_gate(root)
    assert report.failed == ["derived-not-authored"]
    issue = next(s for s in report.stages if s.name == "derived-not-authored").issues[0]
    assert issue.code == "derived_file"


@pytest.mark.parametrize(
    ("table", "code"),
    [
        ("{columns: [kind, code], rows: [[county, '7']]}", None),
        ("{columns: [kind, code], rows: [[county]]}", "bad_values_table"),
        ("{columns: [area_code, area_title], entity: areas}", None),
        ("{columns: [nothing], entity: areas}", "bad_values_table"),
        ("{columns: [industry_code], entity: industries}", "outside_layer"),
    ],
)
def test_values_tables(tmp_path: Path, table: str, code: str | None) -> None:
    root = _model(tmp_path)
    concept = f"- id: kinds\n  meaning: A lookup table.\n  values_table: {table}\nmeasures:"
    _edit(root, "measures:", concept)
    assert _codes(root) == ([code] if code else [])


def test_a_draft_layer_is_exempt_from_the_reviewed_checks(tmp_path: Path) -> None:
    # D-023 rule 4 binds reviewed layers only; rule 5 binds every layer
    root = tmp_path / "model"
    shutil.copytree(CASE.parent / "layer-untested-missing-reason", root)
    assert _codes(root) == ["missing_reason"]
    _edit(root, "status: reviewed", "status: draft")
    assert _codes(root) == []  # accepted and proven, concept area untested, no entry
    accepted = root / "equivalence" / "accepted.json"
    data = json.loads(accepted.read_text(encoding="utf-8"))
    del data["layers"]["employment"]["coverage"]
    accepted.write_text(json.dumps(data), encoding="utf-8")
    assert _codes(root) == []  # no coverage: still nothing for a draft
    _edit(
        root,
        "untested:\n",
        "untested:\n- kind: measure\n  id: employment\n  reason: A passing item uses it.\n"
        "- kind: entity\n  id: industries\n  reason: Not in the layer.\n",
    )
    assert _codes(root) == ["unknown_untested"]  # never stale_untested for a draft


# --- D-038: fields a measure is not aggregated over, and rules of no value ------------------

RULES_CASE = CASE.parent / "layer-measure-rules"
WITHHELD_ROWS = (
    "  expression: CASE WHEN employment.status_code = 'N' THEN 1 ELSE 0 END\n"
    "  aggregation: sum\n"
    "  grain: {entity: employment, fields: [area_code, industry_code, year]}\n"
)


def _rules_model(tmp_path: Path) -> Path:
    root = tmp_path / "model"
    shutil.copytree(RULES_CASE, root, ignore=shutil.ignore_patterns("expected"))
    return root


def test_a_measure_with_the_d038_keys_passes(tmp_path: Path) -> None:
    assert _codes(_rules_model(tmp_path)) == []


def test_the_old_keys_beside_the_rules_pass_when_they_name_a_rule_companion(
    tmp_path: Path,
) -> None:
    root = _rules_model(tmp_path)
    _edit(
        root,
        "  non_additive_over: [year]\n",
        "  suppressed: exclude\n  companion: withheld_rows\n  non_additive_over: [year]\n",
    )
    assert _codes(root) == []


@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        ("non_additive_over: [year]", "non_additive_over: [quarter]", "bad_non_additive"),
        ("non_additive_over: [year]", "non_additive_over: [year, employment]", "bad_non_additive"),
        ("{concept: withheld,", "{concept: nothing,", "bad_no_value_rule"),
        ("{concept: withheld,", "{concept: area,", "bad_no_value_rule"),
        ("{concept: no_record,", "{concept: withheld,", "bad_no_value_rule"),
        ("companion: withheld_rows}", "companion: nothing}", "bad_no_value_rule"),
        ("companion: withheld_rows}", "companion: employment}", "bad_no_value_rule"),
        ("companion: withheld_rows}", "companion: rows_without_record}", "bad_no_value_rule"),
        (
            "predicate: employment.status_code = 'N'",
            "predicate: areas.area_title = 'N'",
            "bad_no_value_rule",
        ),
        (
            WITHHELD_ROWS,
            WITHHELD_ROWS.replace(
                "{entity: employment, fields: [area_code, industry_code, year]}",
                "{entity: areas, fields: [area_code]}",
            ),
            "bad_no_value_rule",
        ),
    ],
    ids=[
        "a field outside the grain",
        "a field of the entity that is not a grain field",
        "a concept the layer does not have",
        "a field concept",
        "one concept in two rules",
        "a companion the layer does not have",
        "the measure as its own companion",
        "one companion in two rules",
        "a predicate over another entity",
        "a companion at another entity",
    ],
)
def test_each_d038_rule_fails_alone(tmp_path: Path, old: str, new: str, code: str) -> None:
    root = _rules_model(tmp_path)
    _edit(root, old, new)
    assert _codes(root) == [code]


def test_fact_lookup_prints_the_d038_keys() -> None:
    from typer.testing import CliRunner

    from factmodel.cli import app

    args = ["lookup", "--root", str(RULES_CASE), "--layer", "employment"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert "    not aggregated over year\n" in result.output
    assert "    no value when withheld: counted by withheld_rows\n" in result.output
    assert "    no value when no_record: counted by rows_without_record\n" in result.output


def test_a_rule_of_no_value_is_a_reference_to_its_concept_and_its_companion() -> None:
    layer = load_model(RULES_CASE).layers["employment"]
    assert tracing.references(layer, "concept", "withheld") == (
        "no_value_when of measure employment",
    )
    assert tracing.references(layer, "measure", "rows_without_record") == (
        "companion of measure employment",
    )
