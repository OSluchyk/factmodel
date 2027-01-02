"""A default filter that is no concept of the layer leaves out the metrics that need it in the dbt
export, with a note, and changes nothing else. The gate names the fault, an export does not ask it.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.export import Export, dbt
from factmodel.model.loader import load_model
from tests.export.test_dbt_joins import _copy, _parse
from tests.export.test_export import LAYERS, ROOT

NOTE = "concept nope: not exported as a filter: it is no concept of the layer"
LOST = "not exported: it applies nope, which is not exported as a filter"
KEPT = {
    "establishments",
    "suppressed_cells",
    "suppressed_oty_cells",
    "no_record_cells",
    "suppressed_cells_annual",
}
QCEW_LOST = [
    NOTE,
    f"measure avg_weekly_wage: a formula, {LOST}",
    f"metric employment_avg: {LOST}",
    f"metric employment_month3: {LOST}",
    f"metric oty_employment_change: {LOST}",
    "metric oty_employment_change: the predicate of disclosed_oty is not applied, because the "
    "metric is not exported",
    f"metric total_wages: {LOST}",
]


def _with(entity: str, filters: list[str], **measures: dict[str, Any]) -> Any:
    """An edit of a layer: the default filters of the entity, and keys of measures."""

    def layer(data: dict[str, Any]) -> None:
        for item in data["entities"]:
            if item["entity"] == entity:
                item["default_filters"] = filters
        for measure in data["measures"]:
            measure |= measures.get(measure["id"], {})

    return layer


def _clean(example: str) -> Export:
    return dbt.export(load_model(ROOT / "examples" / example), LAYERS[example])


def _file(result: Export, example: str) -> str:
    return result.files[f"{LAYERS[example]}.yml"]


def _metrics(result: Export, example: str) -> set[str]:
    return {m["label"] for m in yaml.safe_load(_file(result, example))["metrics"]}


def _new(result: Export, example: str) -> list[str]:
    return sorted(set(result.warnings) - set(_clean(example).warnings))


@pytest.mark.parametrize("filters", [["nope"], ["disclosed", "level", "nope"]])
def test_a_metric_that_needs_the_missing_filter_is_left_out(
    tmp_path: Path, filters: list[str]
) -> None:
    result = dbt.export(_copy(tmp_path, "qcew", layer=_with("qtrly", filters)), LAYERS["qcew"])
    assert _metrics(result, "qcew") == KEPT
    assert "nope" not in _file(result, "qcew")
    assert _new(result, "qcew") == QCEW_LOST
    _parse(result, "qcew", tmp_path)


def test_a_layer_with_no_other_filter_keeps_the_metric_of_another_entity(tmp_path: Path) -> None:
    model = _copy(tmp_path, "chinook", layer=_with("invoice_line", ["nope"]))
    result = dbt.export(model, LAYERS["chinook"])
    assert _metrics(result, "chinook") == {"customers_active"}
    assert _new(result, "chinook") == [
        NOTE,
        f"metric revenue: {LOST}",
        f"metric tracks_bought: {LOST}",
    ]
    _parse(result, "chinook", tmp_path)


@pytest.mark.parametrize(
    ("entity", "filters"),
    [
        ("annual", ["nope", "disclosed_annual", "level_annual"]),  # its one metric keeps every row
        ("area_titles", ["distinct_areas", "nope"]),  # the grain of no measure
    ],
)
def test_where_no_metric_needs_it_the_file_stays_and_one_note_names_it(
    tmp_path: Path, entity: str, filters: list[str]
) -> None:
    result = dbt.export(_copy(tmp_path, "qcew", layer=_with(entity, filters)), LAYERS["qcew"])
    clean = _clean("qcew")
    assert result.files == clean.files
    assert result.warnings == sorted([*clean.warnings, NOTE])


def test_each_missing_filter_has_one_note_also_when_two_entities_name_it(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        _with("qtrly", ["nope", "nada"])(data)
        _with("annual", ["nope"])(data)

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYERS["qcew"])
    assert [w for w in result.warnings if "no concept of the layer" in w] == [
        NOTE.replace("nope", "nada"),
        NOTE,
    ]
    lost = "it applies nope and nada, which are not exported as a filter"
    assert f"metric total_wages: not exported: {lost}" in result.warnings


def test_a_measure_that_names_the_missing_filter_under_applies_too_is_left_out(
    tmp_path: Path,
) -> None:
    edit = _with("qtrly", ["nope"], total_wages={"applies": "nope"})
    result = dbt.export(_copy(tmp_path, "qcew", layer=edit), LAYERS["qcew"])
    assert _metrics(result, "qcew") == KEPT
    assert [w for w in result.warnings if "total_wages" in w] == [
        f"metric total_wages: {LOST}",
        "metric total_wages: the predicate of nope is not applied, because the metric is not "
        "exported",
    ]


@pytest.mark.parametrize("beside", [True, False])
def test_a_formula_that_keeps_every_row_reads_no_metric_that_needs_the_filter(
    tmp_path: Path, beside: bool
) -> None:
    """The formula needs no filter: it is exported over measures that need none, also where a
    later measure of the same call needs the missing one."""
    whole = {"suppressed": "include"}
    lone = _with("qtrly", ["nope"], avg_weekly_wage=whole)

    def layer(data: dict[str, Any]) -> None:
        lone(data)
        if beside:
            twins = [
                m | whole | {"id": f"all_{m['id']}"}
                for m in data["measures"]
                if m["id"] in ("employment_avg", "total_wages")
            ]
            for twin in twins:
                twin.pop("companion", None)
            data["measures"] = twins + data["measures"]

    result = dbt.export(_copy(tmp_path, "qcew", layer=layer), LAYERS["qcew"])
    metrics = {m["label"]: m for m in yaml.safe_load(_file(result, "qcew"))["metrics"]}
    notes = [w for w in result.warnings if "avg_weekly_wage" in w]
    if beside:
        used = metrics["avg_weekly_wage"]["type_params"]["metrics"]
        assert used == [{"name": "all_total_wages"}, {"name": "all_employment_avg"}]
        assert notes == []
    else:
        assert "avg_weekly_wage" not in metrics
        (note,) = notes
        assert note == (
            "measure avg_weekly_wage: a formula, not exported: measure total_wages, which gives "
            f"SUM(qtrly.total_qtrly_wages), is {LOST}"
        )


def test_the_command_writes_the_file_and_the_notes(tmp_path: Path) -> None:
    _copy(tmp_path, "qcew", layer=_with("qtrly", ["nope"]))
    out = tmp_path / "out"
    args = ["export", "--root", str(tmp_path / "qcew"), "--target", "dbt"]
    result = CliRunner().invoke(app, [*args, "--layer", LAYERS["qcew"], "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert f"{LAYERS['qcew']} -> dbt: 1 file(s), " in result.stdout
    assert {p.name for p in out.iterdir()} == {f"{LAYERS['qcew']}.yml", "EXPORT_NOTES.md"}
    notes = (out / "EXPORT_NOTES.md").read_text(encoding="utf-8").splitlines()
    assert len([n for n in notes if "concept nope" in n and "no concept of the layer" in n]) == 1
