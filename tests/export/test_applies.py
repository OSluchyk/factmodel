"""The exports and the predicate a measure names under ``applies`` (D-071): the dbt metric keeps
the rows of the default filters and of that predicate, or a note says that it does not; an Ossie
metric has no filter, so the key and the predicate travel as text."""

import copy
import json
import re
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.export import Export, dbt, ossie
from factmodel.model.loader import load_model
from tests.export.test_dbt_joins import _copy, _notes, _parse
from tests.export.test_export import LAYERS, ROOT, pinned

LAYER = LAYERS["qcew"]
OTY = "oty_employment_change"
DISCLOSED = "{{ Dimension('qtrly__disclosure_code') }} IS NULL"
CHANGE = "{{ Dimension('qtrly__oty_disclosure_code') }} IS NULL"
DEFAULT = ("employment_avg", "employment_month3", "total_wages")  # a default filter and no other


def _metrics(result: Export) -> dict[str, dict[str, Any]]:
    doc = yaml.safe_load(result.files[f"{LAYER}.yml"])
    return {m["name"]: m for m in doc["metrics"]}


def _find(data: dict[str, Any], part: str, name: str) -> dict[str, Any]:
    found: dict[str, Any] = next(x for x in data[part] if x["id"] == name)
    return found


def _check(root: Path) -> str:
    return CliRunner().invoke(app, ["check", "--root", str(root)]).output


def _not_applied(result: Export) -> list[str]:
    return [w for w in result.warnings if "is not applied" in w]


def _braces(concept: str, *metrics: str) -> list[str]:
    return [
        f"metric {name}: the predicate of {concept} is not applied, because dbt would read its "
        "braces as Jinja; the metric counts the rows it should leave out"
        for name in sorted(metrics)
    ]


def test_the_metric_leaves_out_a_withheld_change_and_no_other_metric_changes() -> None:
    result = dbt.export(load_model(ROOT / "examples" / "qcew"), LAYER)
    metrics = _metrics(result)
    assert {name: m["filter"] for name, m in metrics.items() if "filter" in m} == {
        "employment_month3": DISCLOSED,
        "employment_avg": DISCLOSED,
        "total_wages": DISCLOSED,
        OTY: f"({DISCLOSED}) AND ({CHANGE})",
    }
    assert _not_applied(result) == []
    # the four pairs of flags; a disclosed cell with a withheld change held 0 and was counted
    rows = "VALUES (NULL, NULL, 5), (NULL, 'N', 0), ('N', 'N', 0), ('-', '-', 0)"
    condition = re.sub(r"{{ Dimension\('qtrly__(\w+)'\) }}", r"\1", metrics[OTY]["filter"])
    sql = f"SELECT chg FROM ({rows}) t(disclosure_code, oty_disclosure_code, chg) WHERE {condition}"
    assert duckdb.execute(sql).fetchall() == [(5,)]


def test_a_concept_that_is_a_default_filter_too_is_applied_once(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "measures", OTY)["applies"] = "disclosed"

    assert _metrics(dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER))[OTY]["filter"] == (
        DISCLOSED
    )


@pytest.mark.parametrize(
    ("measure", "concept", "why"),
    [
        ({"applies": "nothing"}, {}, "it is no concept of the layer"),
        ({"applies": "level"}, {}, "it has no predicate"),
        ({"suppressed": "include"}, {}, "suppressed: include keeps every row"),
        (
            {},
            {"predicate": "annual.disclosure_code IS NULL"},
            "it reads annual, and the metric reads qtrly alone",
        ),
        (
            {},
            {"predicate": "qtrly.area_fips <> '{{ area }}'"},
            "dbt would read its braces as Jinja",
        ),
        (
            {},
            {"predicate": "qtrly.oty_disclosure_code IS NULL; qtrly.qtr = '1'"},
            "it is not one condition",
        ),
        (
            {},
            {"predicate": "qtrly.oty_disclosure_code IS NULL AS blank"},
            "it is not one condition",
        ),
    ],
)
def test_a_note_names_the_metric_whose_predicate_is_not_applied(
    tmp_path: Path, measure: dict[str, str], concept: dict[str, str], why: str
) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "measures", OTY).update(measure)
        _find(data, "concepts", "disclosed_oty").update(concept)

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    name = measure.get("applies", "disclosed_oty")
    assert _not_applied(result) == [
        f"metric {OTY}: the predicate of {name} is not applied, because {why}; the metric counts "
        "the rows it should leave out"
    ]
    kept = None if measure.get("suppressed") == "include" else DISCLOSED
    assert _metrics(result)[OTY].get("filter") == kept
    _parse(result, "qcew", tmp_path)


def test_a_predicate_with_or_is_one_condition_of_the_filter(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed_oty")["predicate"] = (
            "qtrly.oty_disclosure_code = 'N' OR qtrly.oty_disclosure_code IS NULL"
        )

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    rows = "VALUES (NULL, NULL, 7), (NULL, 'N', 0), ('N', NULL, 11), ('-', 'N', 0)"
    condition = re.sub(r"{{ Dimension\('qtrly__(\w+)'\) }}", r"\1", _metrics(result)[OTY]["filter"])
    sql = f"SELECT * FROM ({rows}) t(disclosure_code, oty_disclosure_code, chg) WHERE {condition}"
    assert sorted(duckdb.execute(sql).fetchall(), key=str) == [(None, "N", 0), (None, None, 7)]


@pytest.mark.parametrize(
    ("predicate", "condition"),
    [
        (
            "qtrly.area_fips <> 'qtrly.area_fips'",
            "{{ Dimension('qtrly__area_fips') }} <> 'qtrly.area_fips'",
        ),
        (
            "qtrly.area_fips <> 'it''s qtrly.qtr' AND qtrly.qtr = '1'",
            "{{ Dimension('qtrly__area_fips') }} <> 'it''s qtrly.qtr' "
            "AND {{ Dimension('qtrly__qtr') }} = '1'",
        ),
        (
            "qtrly.oty_disclosure_code /* qtrly.qtr */ IS NULL",
            "{{ Dimension('qtrly__oty_disclosure_code') }} /* qtrly.qtr */ IS NULL",
        ),
        (
            "qtrly.area_fips = 'qtrly.area_fips'",
            "{{ Dimension('qtrly__area_fips') }} = 'qtrly.area_fips'",
        ),
        (
            '"qtrly"."area_fips" = qtrly . own_code',
            "{{ Dimension('qtrly__area_fips') }} = {{ Dimension('qtrly__own_code') }}",
        ),
        (
            'qtrly.area_fips("qtrly"."oty_disclosure_code") IS NULL',
            "qtrly.area_fips({{ Dimension('qtrly__oty_disclosure_code') }}) IS NULL",
        ),
        (
            "qtrly.trim(qtrly . area_fips) IS NULL",
            "qtrly.trim({{ Dimension('qtrly__area_fips') }}) IS NULL",
        ),
        (
            "qtrly.oty_disclosure_code IS NULL; ; -- no flag",
            "{{ Dimension('qtrly__oty_disclosure_code') }} IS NULL",
        ),
    ],
)
def test_the_filter_names_a_dimension_for_a_column_and_for_nothing_else(
    tmp_path: Path, predicate: str, condition: str
) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed_oty")["predicate"] = predicate

    model = _copy(tmp_path, "qcew", layer=layer)
    assert "bad_" not in _check(tmp_path / "qcew")
    result = dbt.export(model, LAYER)
    assert _metrics(result)[OTY]["filter"] == f"({DISCLOSED}) AND ({condition})"
    assert _not_applied(result) == []
    _parse(result, "qcew", tmp_path)


def test_a_default_filter_the_note_calls_not_applied_is_not_in_the_filter(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "measures", OTY)["applies"] = "disclosed"
        _find(data, "concepts", "disclosed")["predicate"] = "qtrly.area_fips <> '{{ area }}'"

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    # the measure that names the concept has one note, as each other metric of the entity
    assert _not_applied(result) == _braces("disclosed", *DEFAULT, OTY)
    assert not any("filter" in m for m in _metrics(result).values())


def test_a_metric_with_no_note_keeps_its_default_filter(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed_oty")["predicate"] = "qtrly.area_fips <> '{{ area }}'"

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    assert _not_applied(result) == _braces("disclosed_oty", OTY)
    metrics = _metrics(result)
    assert {metrics[name]["filter"] for name in (*DEFAULT, OTY)} == {DISCLOSED}


@pytest.mark.parametrize(
    "predicate",
    [
        "qtrly.area_fips <> '{{ area }}'",
        "qtrly.area_fips <> '{% area %}'",
        "qtrly.area_fips <> '{# area #}'",
        "qtrly.disclosure_code IS NULL -- {{ area }}",
        "qtrly.disclosure_code IS NULL /* {# area #} */",
        "qtrly.area_fips <> {{ qtrly.own_code }}",
    ],
)
def test_a_default_filter_that_dbt_reads_as_jinja_is_in_no_filter_and_in_a_note(
    tmp_path: Path, predicate: str
) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed")["predicate"] = predicate

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    metrics = _metrics(result)
    assert {n: m["filter"] for n, m in metrics.items() if "filter" in m} == {OTY: CHANGE}
    assert _not_applied(result) == _braces("disclosed", *DEFAULT, OTY)
    # the formula has no filter of its own; its metrics have the notes
    plain = _metrics(dbt.export(load_model(ROOT / "examples" / "qcew"), LAYER))
    assert metrics["avg_weekly_wage"] == plain["avg_weekly_wage"]
    _parse(result, "qcew", tmp_path)


def test_another_default_filter_stays_beside_one_that_dbt_reads_as_jinja(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed")["predicate"] = "qtrly.area_fips <> '{{ area }}'"
        first = {"id": "first_quarter", "meaning": "x", "predicate": "qtrly.qtr = '1'"}
        data["concepts"].append(first)
        entity = next(e for e in data["entities"] if e["entity"] == "qtrly")
        entity["default_filters"].append("first_quarter")

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    first = "{{ Dimension('qtrly__qtr') }} = '1'"
    assert {n: m["filter"] for n, m in _metrics(result).items() if "filter" in m} == {
        **dict.fromkeys(DEFAULT, first),
        OTY: f"({first}) AND ({CHANGE})",
    }
    assert _not_applied(result) == _braces("disclosed", *DEFAULT, OTY)
    _parse(result, "qcew", tmp_path)


def test_each_of_two_default_filters_that_dbt_reads_as_jinja_has_its_notes(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed")["predicate"] = "qtrly.area_fips <> '{{ area }}'"
        second = {"id": "own", "meaning": "x", "predicate": "qtrly.own_code <> '{% own %}'"}
        data["concepts"].append(second)
        entity = next(e for e in data["entities"] if e["entity"] == "qtrly")
        entity["default_filters"].append("own")

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    assert {n: m["filter"] for n, m in _metrics(result).items() if "filter" in m} == {OTY: CHANGE}
    names = (*DEFAULT, OTY)
    assert _not_applied(result) == sorted(_braces("disclosed", *names) + _braces("own", *names))
    _parse(result, "qcew", tmp_path)


@pytest.mark.parametrize("mark", ["{{ area }}", "{% area %}", "{# area #}"])
@pytest.mark.parametrize(
    ("named", "formula"),
    [
        ((), True),
        (("avg_weekly_wage",), False),
        (("total_wages",), False),
        ((*DEFAULT, OTY), False),
        (("total_wages", "employment_avg", "avg_weekly_wage"), True),
    ],
)
def test_a_formula_is_exported_where_it_was_before_the_default_filter_was_left_out(
    tmp_path: Path, named: tuple[str, ...], formula: bool, mark: str
) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed")["predicate"] = f"qtrly.area_fips <> '{mark}'"
        for name in named:
            _find(data, "measures", name)["applies"] = "disclosed"

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    names = set(_metrics(dbt.export(load_model(ROOT / "examples" / "qcew"), LAYER)))
    assert set(_metrics(result)) == names - (set() if formula else {"avg_weekly_wage"})
    lines = [w for w in result.warnings if "its braces" in w]
    exported = {name for name in named if formula or name != "avg_weekly_wage"}
    assert lines == _braces("disclosed", *{*DEFAULT, OTY, *exported})
    # no filter holds the condition, so the measures do not differ in their rows
    refused = [w for w in result.warnings if "a formula, not exported" in w]
    assert len(refused) == (not formula)
    assert all("does not match the formula, because its applies is another" in w for w in refused)


def test_braces_beside_a_division_with_no_sure_form_are_named_only_under_applies(
    tmp_path: Path,
) -> None:
    predicate = "ROUND(qtrly.own_code / qtrly.qtr, 2) > 1 AND qtrly.area_fips <> '{{ area }}'"

    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed")["predicate"] = predicate
        for name in ("total_wages", "employment_avg", "avg_weekly_wage"):
            _find(data, "measures", name)["applies"] = "disclosed"

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    metrics = _metrics(result)
    assert not {"employment_month3", OTY} & set(metrics)
    # named under `applies`, the predicate is not applied, and the note says so
    named = ("total_wages", "employment_avg", "avg_weekly_wage")
    assert not any("filter" in metrics[name] for name in named)
    assert [w for w in result.warnings if "its braces" in w] == _braces("disclosed", *named)


@pytest.mark.parametrize(
    ("change", "key"),
    [({"applies": "disclosed"}, "applies"), ({"suppressed": "include"}, "suppressed")],
)
def test_the_reason_of_a_formula_speaks_of_the_measure_that_keeps_the_same_rows(
    tmp_path: Path, change: dict[str, str], key: str
) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed")["predicate"] = "qtrly.area_fips <> '{{ area }}'"
        wages = _find(data, "measures", "total_wages")
        data["measures"].append(wages | {"id": "first_wages", "applies": "disclosed_oty"})
        wages.update(change)

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    (why,) = [w for w in result.warnings if "a formula, not exported" in w]
    assert why.endswith(
        f"does not match the formula, because its {key} is another; add one with the applies and "
        "the suppressed of the formula"
    )


def test_a_measure_under_a_division_with_no_sure_form_keeps_other_rows(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed_oty")["predicate"] = (
            "ROUND(qtrly.own_code / qtrly.qtr, 2) > 1"
        )
        _find(data, "measures", "total_wages")["applies"] = "disclosed_oty"

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    (why,) = [w for w in result.warnings if "a formula, not exported" in w]
    assert "keeps other rows, because its applies is another" in why


def test_a_formula_with_a_note_still_reads_measures_that_keep_every_row(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed")["predicate"] = "qtrly.area_fips <> '{{ area }}'"
        _find(data, "measures", "avg_weekly_wage")["applies"] = "disclosed"
        for name in ("total_wages", "employment_avg"):
            _find(data, "measures", name)["suppressed"] = "include"

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    assert "avg_weekly_wage" in _metrics(result)
    assert _not_applied(result) == _braces("disclosed", "avg_weekly_wage", "employment_month3", OTY)


def test_a_measure_that_keeps_suppressed_rows_has_no_note_and_gives_no_formula_of_others(
    tmp_path: Path,
) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed")["predicate"] = "qtrly.area_fips <> '{{ area }}'"
        _find(data, "measures", "total_wages")["suppressed"] = "include"

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    assert _not_applied(result) == _braces("disclosed", "employment_avg", "employment_month3", OTY)
    # the layer gives the formula and its sum other rows, so the formula is left out as before
    assert "avg_weekly_wage" not in _metrics(result)
    assert any("avg_weekly_wage" in w and "suppressed is another" in w for w in result.warnings)


@pytest.mark.parametrize(
    ("predicate", "condition"),
    [
        ("qtrly.area_fips <> '{ area }'", "{{ Dimension('qtrly__area_fips') }} <> '{ area }'"),
        ("qtrly.disclosure_code IS NULL; -- {{ area }}", DISCLOSED),
    ],
)
def test_a_default_filter_with_no_mark_in_its_condition_is_applied(
    tmp_path: Path, predicate: str, condition: str
) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed")["predicate"] = predicate

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    assert {n: m["filter"] for n, m in _metrics(result).items() if "filter" in m} == {
        **dict.fromkeys(DEFAULT, condition),
        OTY: f"({condition}) AND ({CHANGE})",
    }
    assert _not_applied(result) == []
    _parse(result, "qcew", tmp_path)


def test_an_equality_of_two_names_sql_does_not_read_is_applied(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        _find(data, "concepts", "disclosed_oty")["predicate"] = "qtrly.emp# = qtrly.select"

    def qtrly(data: dict[str, Any]) -> None:
        for name in ("emp#", "select"):
            data["fields"].append(data["fields"][-1] | {"name": name, "nullable": True})

    model = _copy(tmp_path, "qcew", layer=layer, qtrly=qtrly)
    assert "bad_" not in _check(tmp_path / "qcew")
    result = dbt.export(model, LAYER)
    # dbt allows no name with an underscore at its end
    condition = "{{ Dimension('qtrly__qtrly_emp') }} = {{ Dimension('qtrly__select') }}"
    assert _metrics(result)[OTY]["filter"] == f"({DISCLOSED}) AND ({condition})"
    assert _not_applied(result) == []


def test_a_default_filter_with_a_function_is_exported_where_no_measure_has_the_key(
    tmp_path: Path,
) -> None:
    def layer(data: dict[str, Any]) -> None:
        del _find(data, "measures", OTY)["applies"]
        _find(data, "concepts", "disclosed")["predicate"] = (
            "qtrly.trim(qtrly.disclosure_code) IS NULL"
        )

    metrics = _metrics(dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER))
    condition = "qtrly.trim({{ Dimension('qtrly__disclosure_code') }}) IS NULL"
    assert {metrics[name]["filter"] for name in ("employment_month3", OTY)} == {condition}


@pytest.mark.parametrize(
    "change",
    [
        {},  # a value read at its grain
        {"aggregation": "none", "expression": "SUM(annual.annual_avg_emplvl)"},  # no such measure
        {"aggregation": "sum", "expression": "annual.annual_avg_emplvl + qtrly.month3_emplvl"},
    ],
)
def test_a_note_names_the_predicate_of_a_metric_that_is_not_exported(
    tmp_path: Path, change: dict[str, str]
) -> None:
    def layer(data: dict[str, Any]) -> None:
        measure = _find(data, "measures", "annual_employment")
        measure |= {"applies": "disclosed_annual"} | change

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    assert "annual_employment" not in _metrics(result)
    assert _not_applied(result) == [
        "metric annual_employment: the predicate of disclosed_annual is not applied, because the "
        "metric is not exported"
    ]


def test_a_formula_reads_the_metric_with_the_same_predicate(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        for name, applies in (("same", "disclosed_oty"), ("other", None)):
            ratio = copy.deepcopy(_find(data, "measures", OTY))
            ratio |= {"id": name, "aggregation": "none"}
            ratio["expression"] = "SUM(qtrly.oty_month3_emplvl_chg) * 2"
            if applies is None:
                del ratio["applies"]
            data["measures"].append(ratio)

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYER)
    metrics = _metrics(result)
    assert metrics["same"]["type_params"]["expr"] == f"{OTY} * 2"
    assert "other" not in metrics
    (note,) = _notes(result, "measure other:")
    assert "keeps other rows, because its applies is another" in note


@pytest.mark.parametrize("version", sorted(ossie.SPECS))
def test_ossie_holds_the_key_for_the_measure_alone(version: str) -> None:
    doc, notes = pinned(load_model(ROOT / "examples" / "qcew"), LAYER, version)
    held = {}
    for metric in doc["metrics"]:
        (extension,) = metric["custom_extensions"]
        data = json.loads(extension["data"])
        held[metric["name"]] = data.get(ossie.VENDOR, data).get("applies")
    assert {name: applies for name, applies in held.items() if applies} == {OTY: "disclosed_oty"}
    line = f"- {OTY}: disclosed_oty: qtrly.oty_disclosure_code IS NULL\n"
    assert line in doc["ai_context"]["instructions"]
    (note,) = [n for n in notes if "is not applied" in n]
    assert note.startswith(f"metric {OTY}: the predicate of disclosed_oty is not applied")


def test_ossie_says_nothing_of_the_key_where_no_measure_has_it() -> None:
    result = ossie.export(load_model(ROOT / "examples" / "chinook"), LAYERS["chinook"])
    assert "applies" not in result.files[f"{LAYERS['chinook']}.ossie.yaml"]
    assert not any("is not applied" in w for w in result.warnings)
