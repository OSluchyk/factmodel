"""A formula in the dbt export reads the metrics of its own entity, or is not exported (#218).

A formula is computed over the rows of its grain. A derived metric is computed from other metrics,
and each of those reads the rows of its own table under its own filters. The export therefore
writes a formula only when every aggregate in it is a measure of the same entity with the same
filters. The numbers in the comments are the answers of MetricFlow 0.214 on a small table.
"""

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from factmodel.export import Export, dbt
from factmodel.model.loader import load_model
from tests.export.test_dbt_joins import _copy, _notes, _parse
from tests.export.test_export import LAYERS, ROOT

KEYS = {"invoice_line": "InvoiceLineId", "invoice": "InvoiceId", "track": "TrackId"}
Row = tuple[str, str, str, str, str]  # measure ID, entity, aggregation, expression, suppressed
LINE = ("line_price", "invoice_line", "sum", "invoice_line.UnitPrice", "not_applicable")
TRACK = ("track_price", "track", "sum", "track.UnitPrice", "not_applicable")


def _formula(text: str, entity: str = "invoice_line", suppressed: str = "not_applicable") -> Row:
    return ("ratio", entity, "none", text, suppressed)


def _export(tmp_path: Path, *rows: Row, required: bool = False) -> Export:
    """The export of Chinook with more measures; ``required`` adds a filter to invoice_line."""

    def layer(data: dict[str, Any]) -> None:
        revenue = next(m for m in data["measures"] if m["id"] == "revenue")
        for name, entity, aggregation, expression, suppressed in rows:
            measure = copy.deepcopy(revenue)
            measure |= {"id": name, "meaning": name, "aggregation": aggregation}
            measure |= {"expression": expression, "suppressed": suppressed}
            measure["grain"] = {"entity": entity, "fields": [KEYS[entity]]}
            data["measures"].append(measure)
        if required:
            dear = {"id": "dear", "meaning": "x", "predicate": "invoice_line.UnitPrice > 1"}
            data["concepts"].append(dear | {"required": True})
            (line,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
            line["default_filters"] = ["dear"]

    return dbt.export(_copy(tmp_path, "chinook", layer=layer), LAYERS["chinook"])


def _metric(result: Export) -> tuple[str, list[str]] | None:
    """The expression of the derived metric ``ratio`` and the metrics it reads."""
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    for metric in doc["metrics"]:
        if metric["name"] == "ratio":
            assert _notes(result, "measure ratio:") == []
            params = metric["type_params"]
            return params["expr"], [m["name"] for m in params["metrics"]]
    return None


def _why(result: Export) -> str:
    """The reason why ``ratio`` is not exported, from its one note."""
    assert _metric(result) is None
    (note,) = _notes(result, "measure ratio:")
    start = "measure ratio: a formula, not exported: "
    assert note.startswith(start)
    return note.removeprefix(start)


@pytest.mark.parametrize("measures", [(LINE, TRACK), (TRACK, LINE)])
def test_a_formula_reads_the_metric_of_its_own_entity(
    tmp_path: Path, measures: tuple[Row, Row]
) -> None:
    # both tables have a UnitPrice; the metric of the last one was read, 140 for 20
    lines = _export(tmp_path / "lines", *measures, _formula("SUM(invoice_line.UnitPrice) * 2"))
    assert _metric(lines) == ("line_price * 2", ["line_price"])
    _parse(lines, "chinook", tmp_path)
    tracks = _export(tmp_path / "tracks", *measures, _formula("SUM(track.UnitPrice) * 2", "track"))
    assert _metric(tracks) == ("track_price * 2", ["track_price"])


@pytest.mark.parametrize(("entity", "read"), [("invoice_line", "track"), ("track", "invoice_line")])
def test_a_measure_that_reads_another_entity_does_not_hide_the_metric(
    tmp_path: Path, entity: str, read: str
) -> None:
    # it is not exported, and has the text of the metric or the grain of the formula
    across = ("across", entity, "sum", f"{read}.UnitPrice", "not_applicable")
    result = _export(tmp_path, LINE, across, _formula("SUM(invoice_line.UnitPrice) * 2"))
    assert _metric(result) == ("line_price * 2", ["line_price"])


def test_of_two_equal_measures_the_last_is_read(tmp_path: Path) -> None:
    again = ("again", *LINE[1:])
    result = _export(tmp_path, LINE, again, _formula("SUM(invoice_line.UnitPrice) * 2"))
    assert _metric(result) == ("again * 2", ["again"])


def test_a_comment_changes_no_match(tmp_path: Path) -> None:
    line = (*LINE[:3], "invoice_line.UnitPrice -- in dollars", LINE[4])
    text = "SUM(/* the price */ invoice_line.UnitPrice) * 2"
    assert _metric(_export(tmp_path, line, _formula(text))) == ("line_price * 2", ["line_price"])


def test_the_metric_of_another_entity_does_not_stand_in(tmp_path: Path) -> None:
    result = _export(tmp_path, TRACK, _formula("SUM(invoice_line.UnitPrice) * 2"))
    assert _why(result) == (
        "no measure of invoice_line gives SUM(invoice_line.UnitPrice); add one, if its call is "
        "one of the layer's aggregations"
    )


def test_a_formula_over_two_entities_is_not_exported(tmp_path: Path) -> None:
    # an invoice with no line counts in the metric and not in the formula, 11.67 for 17.5
    customers = ("customers", "invoice", "count_distinct", "invoice.CustomerId", "not_applicable")
    revenue = "SUM(invoice_line.UnitPrice * invoice_line.Quantity)"
    text = f"{revenue} / COUNT(DISTINCT invoice.CustomerId)"
    result = _export(tmp_path, customers, _formula(text))
    assert _why(result) == (
        "it reads invoice at the grain of invoice_line, where a metric of invoice reads each row "
        "of invoice once, also a row that meets no row of invoice_line or several; bring the "
        "field into the table of invoice_line and write the formula over invoice_line alone, or, "
        "where the data gives the same number both ways, write the derived metric by hand"
    )


def test_a_formula_wholly_over_another_entity_than_its_grain_is_not_exported(
    tmp_path: Path,
) -> None:
    result = _export(tmp_path, LINE, TRACK, _formula("SUM(track.UnitPrice) * 2"))
    assert _why(result).startswith("it reads track at the grain of invoice_line, ")


@pytest.mark.parametrize(
    ("aggregation", "expression", "text"),
    [
        # read as the count of the values, 3 for 10
        ("count_distinct", "Quantity", "SUM(DISTINCT invoice_line.Quantity)"),
        ("sum", "Quantity", "SUM(DISTINCT invoice_line.Quantity)"),
        # read by their first column
        (
            "count_distinct",
            "Quantity",
            "COUNT(DISTINCT invoice_line.Quantity, invoice_line.InvoiceLineId)",
        ),
        ("min", "Quantity", "MIN(invoice_line.Quantity, invoice_line.UnitPrice)"),
        ("count", "Quantity", "COUNT(DISTINCT invoice_line.Quantity)"),
    ],
)
def test_an_aggregate_is_matched_whole(
    tmp_path: Path, aggregation: str, expression: str, text: str
) -> None:
    near = ("near", "invoice_line", aggregation, f"invoice_line.{expression}", "not_applicable")
    result = _export(tmp_path, near, _formula(f"{text} * 1"))
    assert _why(result).startswith(f"no measure of invoice_line gives {text}; add one")


@pytest.mark.parametrize(
    ("aggregation", "text"),
    [
        ("sum", "SUM(invoice_line.Quantity)"),
        ("count", "COUNT(invoice_line.Quantity)"),
        ("count_distinct", "count(distinct invoice_line.Quantity)"),
        ("avg", "AVG(invoice_line.Quantity)"),
        ("min", "MIN(invoice_line.Quantity)"),
        ("max", "MAX(invoice_line.Quantity)"),
    ],
)
def test_every_aggregation_of_a_measure_is_found(
    tmp_path: Path, aggregation: str, text: str
) -> None:
    near = ("near", "invoice_line", aggregation, "invoice_line.Quantity", "not_applicable")
    formula = _formula(f"{text} / NULLIF({text}, 0)")
    assert _metric(_export(tmp_path, near, formula)) == ("near / NULLIF(near, 0)", ["near"])


def test_a_required_filter_is_applied_to_the_measures_of_its_entity(tmp_path: Path) -> None:
    result = _export(tmp_path, LINE, TRACK, required=True)
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    filtered = {m["name"] for m in doc["metrics"] if "filter" in m}
    assert "line_price" in filtered
    assert "track_price" not in filtered


def test_a_formula_reads_the_metric_with_its_own_filters(tmp_path: Path) -> None:
    # a required filter holds for each measure that does not include the rows it takes out
    every = ("every_line", *LINE[1:4], "include")
    text = "SUM(invoice_line.UnitPrice) * 2"
    for rows in ((LINE, every), (every, LINE)):
        path = tmp_path / rows[0][0]
        kept = _export(path / "kept", *rows, _formula(text), required=True)
        assert _metric(kept) == ("line_price * 2", ["line_price"])
        whole = _formula(text, suppressed="include")
        result = _export(path / "whole", *rows, whole, required=True)
        assert _metric(result) == ("every_line * 2", ["every_line"])
    why = (
        "the measure of SUM(invoice_line.UnitPrice) keeps other rows, because its suppressed is "
        "another; add one with the suppressed of the formula"
    )
    # 13 for 11: the metric has no filter, the formula has one
    assert _why(_export(tmp_path / "a", every, _formula(text), required=True)) == why
    whole = _formula(text, suppressed="include")
    assert _why(_export(tmp_path / "b", LINE, whole, required=True)) == why
    # with no filter to apply, both read the same rows
    assert _metric(_export(tmp_path / "c", every, _formula(text))) == (
        "every_line * 2",
        ["every_line"],
    )


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (
            "SUM(invoice_line.UnitPrice) FILTER (WHERE invoice_line.Quantity > 2) * 1",
            "a derived metric cannot hold SUM(invoice_line.UnitPrice) FILTER(WHERE "
            "invoice_line.Quantity > 2); put a condition inside the aggregate, as in "
            "SUM(CASE WHEN ... THEN ... END), and add a measure for that aggregate",
        ),
        (
            "SUM(invoice_line.UnitPrice) OVER () * 1",
            "a derived metric cannot hold SUM(invoice_line.UnitPrice) OVER (); put a condition",
        ),
        (
            "SUM(invoice_line.UnitPrice) * invoice_line.Quantity",
            "invoice_line.Quantity stands outside the aggregates that a measure can give",
        ),
        (
            "SUM(invoice_line.UnitPrice) / ANY_VALUE(invoice_line.Quantity)",
            "no measure of invoice_line gives ANY_VALUE(invoice_line.Quantity); add one",
        ),
    ],
)
def test_nothing_but_metrics_stays_in_a_derived_metric(tmp_path: Path, text: str, why: str) -> None:
    assert _why(_export(tmp_path, LINE, _formula(text))).startswith(why)


def test_a_measure_that_is_not_exported_is_named(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        for measure in data["measures"]:
            measure.pop("time", None)  # with no time dimension no measure is exported
        formula = copy.deepcopy(next(m for m in data["measures"] if m["id"] == "revenue"))
        text = f"SUM({formula['expression']}) * 2"
        data["measures"].append(formula | {"id": "ratio", "aggregation": "none"})
        data["measures"][-1]["expression"] = text

    result = dbt.export(_copy(tmp_path, "chinook", layer=layer), LAYERS["chinook"])
    assert _why(result) == (
        "measure revenue, which gives SUM(invoice_line.UnitPrice * invoice_line.Quantity), is not "
        "exported"
    )


def test_a_value_read_at_its_grain_keeps_its_note() -> None:
    result = dbt.export(load_model(ROOT / "examples" / "qcew"), LAYERS["qcew"])
    assert _notes(result, "measure ") == [
        "measure annual_employment: aggregation none has no MetricFlow measure (a formula or a "
        "value read at its grain); not exported"
    ]
