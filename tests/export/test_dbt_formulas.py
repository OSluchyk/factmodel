"""A formula in the dbt export reads the metrics of its own entity, or is not exported (#218).

A formula is computed over the rows of its grain. A derived metric is computed from other metrics,
and each of those reads the rows of its own table under its own filters. The export therefore
writes a formula only when every aggregate in it is a measure of the same entity with the same
filters. The numbers in the comments are the answers of MetricFlow 0.214 on a small table.
"""

import copy
from collections.abc import Callable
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


def _export(
    tmp_path: Path, *rows: Row, required: bool = False, **edits: Callable[[dict[str, Any]], Any]
) -> Export:
    """The export of Chinook with more measures; ``required`` adds a filter to invoice_line, and
    ``edits`` change entity files."""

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

    return dbt.export(_copy(tmp_path, "chinook", layer=layer, **edits), LAYERS["chinook"])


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


def test_quotes_on_the_entity_change_no_match(tmp_path: Path) -> None:
    result = _export(tmp_path, LINE, _formula('SUM("invoice_line".UnitPrice) * 2'))
    assert _metric(result) == ("line_price * 2", ["line_price"])


def test_a_comment_changes_no_match(tmp_path: Path) -> None:
    line = (*LINE[:3], "invoice_line.UnitPrice -- in dollars", LINE[4])
    text = "SUM(/* the price */ invoice_line.UnitPrice) * 2"
    assert _metric(_export(tmp_path, line, _formula(text))) == ("line_price * 2", ["line_price"])


def test_the_metric_of_another_entity_does_not_stand_in(tmp_path: Path) -> None:
    result = _export(tmp_path, TRACK, _formula("SUM(invoice_line.UnitPrice) * 2"))
    assert _why(result) == "no measure of invoice_line gives SUM(invoice_line.UnitPrice); add one"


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
    ("aggregation", "text"),
    [
        # read as the count of the values, 3 for 10
        ("count_distinct", "SUM(DISTINCT invoice_line.Quantity)"),
        ("sum", "SUM(DISTINCT invoice_line.Quantity)"),
        # read by their first column
        ("count_distinct", "COUNT(DISTINCT invoice_line.Quantity, invoice_line.InvoiceLineId)"),
        ("min", "MIN(invoice_line.Quantity, invoice_line.UnitPrice)"),
        # another aggregation, or a call that a measure has no place for
        ("sum", "STDDEV(invoice_line.Quantity)"),
        ("sum", "SUM(invoice_line.Quantity ORDER BY invoice_line.UnitPrice)"),
        ("count", "COUNT(DISTINCT invoice_line.Quantity ORDER BY invoice_line.UnitPrice)"),
        ("max", "MAX(invoice_line.Quantity HAVING MAX invoice_line.UnitPrice)"),
        ("sum", "SUM(invoice_line.Quantity LIMIT 3)"),
        ("sum", "SUM(invoice_line.Quantity) IGNORE NULLS"),
        ("sum", "SUM(invoice_line.Quantity) RESPECT NULLS"),
        ("sum", "SUM(SUM(invoice_line.Quantity))"),
        ("sum", "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY invoice_line.Quantity)"),
    ],
)
def test_an_aggregate_is_matched_whole(tmp_path: Path, aggregation: str, text: str) -> None:
    near = ("near", "invoice_line", aggregation, "invoice_line.Quantity", "not_applicable")
    assert _why(_export(tmp_path, near, _formula(f"{text} * 1"))) == (
        "a measure is the sum, count, count_distinct, avg, min, max of one expression, and "
        f"{text} is none of them; write the formula with those where they can say it, this export "
        "has no other form for it"
    )


def test_a_count_is_not_a_count_of_distinct_values(tmp_path: Path) -> None:
    count = ("near", "invoice_line", "count", "invoice_line.Quantity", "not_applicable")
    text = "COUNT(DISTINCT invoice_line.Quantity)"
    result = _export(tmp_path, count, _formula(f"{text} * 1"))
    assert _why(result) == f"no measure of invoice_line gives {text}; add one"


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
    assert _metric(_export(tmp_path, near, formula)) == (
        "near / (SIGN(1) * NULLIF(near, 0))",
        ["near"],
    )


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


FILTERED = "SUM(invoice_line.UnitPrice) FILTER (WHERE invoice_line.Quantity > 2)"
CASE = "CASE WHEN invoice_line.Quantity > 2 THEN invoice_line.UnitPrice END"
NO_FIELD = (
    "a measure has to name a field, and {} names none; to count the rows, write "
    "COUNT(invoice_line.InvoiceLineId) in the formula and add a measure for it"
)


@pytest.mark.parametrize(
    ("text", "why", "added", "instead"),
    [
        (
            FILTERED,
            f"a derived metric cannot hold {FILTERED.replace(' (', '(')}; write the condition "
            "inside the aggregate, as in SUM(CASE WHEN ... THEN ... END), and add a measure for "
            "that aggregate",
            ("sum", CASE),
            f"SUM({CASE})",
        ),
        (
            "invoice_line.Quantity",
            "invoice_line.Quantity stands outside the aggregates that a measure can give, and a "
            "metric gives one number for many rows; write it inside an aggregate, as in "
            "MAX(invoice_line.Quantity), and add a measure for that aggregate",
            ("max", "invoice_line.Quantity"),
            "MAX(invoice_line.Quantity)",
        ),
        (
            "COUNT(*)",
            NO_FIELD.format("COUNT(*)"),
            ("count", "invoice_line.InvoiceLineId"),
            "COUNT(invoice_line.InvoiceLineId)",
        ),
        (
            "COUNT(invoice_line.*)",
            NO_FIELD.format("COUNT(invoice_line.*)"),
            ("count", "invoice_line.InvoiceLineId"),
            "COUNT(invoice_line.InvoiceLineId)",
        ),
        (
            "COUNT_BIG(*)",  # not known as an aggregate
            NO_FIELD.format("COUNT_BIG(*)"),
            ("count", "invoice_line.InvoiceLineId"),
            "COUNT(invoice_line.InvoiceLineId)",
        ),
        (
            "SUM(1)",
            NO_FIELD.format("SUM(1)"),
            ("count", "invoice_line.InvoiceLineId"),
            "COUNT(invoice_line.InvoiceLineId)",
        ),
    ],
)
def test_the_note_says_what_to_write_instead(
    tmp_path: Path, text: str, why: str, added: tuple[str, str], instead: str
) -> None:
    formula = "SUM(invoice_line.UnitPrice) / {}"
    assert _why(_export(tmp_path / "a", LINE, _formula(formula.format(text)))) == why
    more = ("added", "invoice_line", *added, "not_applicable")
    followed = _export(tmp_path / "b", LINE, more, _formula(formula.format(instead)))
    assert _metric(followed) == ("line_price / (SIGN(1) * added)", ["line_price", "added"])


def test_a_field_with_the_name_of_a_metric_is_no_metric(tmp_path: Path) -> None:
    def line(data: dict[str, Any]) -> None:
        data["fields"].append(data["fields"][-1] | {"name": "line_price"})

    text = "SUM(invoice_line.UnitPrice) * invoice_line.line_price"
    why = _why(_export(tmp_path, LINE, _formula(text), invoice_line=line))
    assert why.startswith("invoice_line.line_price stands outside the aggregates ")


def test_the_note_names_no_nested_key_field(tmp_path: Path) -> None:
    # an expression of a layer cannot read a field by its path
    def line(data: dict[str, Any]) -> None:
        data["fields"].append(data["fields"][0] | {"name": "id", "path": "line.id"})
        data["keys"]["primary"] = ["line.id"]

    def layer(data: dict[str, Any]) -> None:
        formula = copy.deepcopy(next(m for m in data["measures"] if m["id"] == "revenue"))
        text = "SUM(invoice_line.Quantity) / COUNT(*)"
        data["measures"].append(formula | {"id": "ratio", "aggregation": "none"})
        data["measures"][-1]["expression"] = text

    model = _copy(tmp_path, "chinook", layer=layer, invoice_line=line)
    assert "COUNT(invoice_line.<field of the key>)" in _why(dbt.export(model, LAYERS["chinook"]))


def test_a_window_belongs_in_the_query(tmp_path: Path) -> None:
    share = "SUM(SUM(invoice_line.UnitPrice)) OVER ()"
    result = _export(tmp_path, LINE, _formula(f"SUM(invoice_line.UnitPrice) / {share}"))
    assert _why(result) == (
        f"a derived metric cannot hold {share}, because a window runs over the groups of a result "
        "and a metric gives one number for each; add a measure for the aggregate and write the "
        "window in the query that reads its metric"
    )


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
        "exported; the note on its semantic model says why"
    )
    assert any(w.startswith("semantic model invoice_line: ") for w in result.warnings)


def test_a_value_read_at_its_grain_keeps_its_note() -> None:
    result = dbt.export(load_model(ROOT / "examples" / "qcew"), LAYERS["qcew"])
    assert _notes(result, "measure ") == [
        "measure annual_employment: aggregation none has no MetricFlow measure (a formula or a "
        "value read at its grain); not exported"
    ]
