"""The names of the measures and dimensions the dbt export writes (#209).

dbt refuses the whole file for one name that is an entity here and a measure or a dimension
there, for two dimensions of one name in a semantic model, and for a name it keeps for itself.
Each file goes through ``dbt parse``.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from factmodel.export import Export, dbt
from tests.export.test_dbt_joins import _copy, _field, _parse
from tests.export.test_export import LAYERS

Edit = Callable[[dict[str, Any]], None]


def _with(*names: str) -> Edit:
    def edit(data: dict[str, Any]) -> None:
        data["fields"] += [_field(name) for name in names]

    return edit


def _reads(data: dict[str, Any], *fields: str) -> None:
    """A concept on each field, so that the export writes a dimension for it."""
    for i, field in enumerate(fields):
        data["concepts"].append({"id": f"read_{i}", "meaning": "A field.", "field": field})


def _models(result: Export) -> dict[str, dict[str, Any]]:
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    return {sm["name"]: sm for sm in doc["semantic_models"]}


def _dimensions(result: Export, table: str) -> dict[tuple[str, str], str]:
    """(type, field) -> name."""
    return {(d["type"], d["expr"]): d["name"] for d in _models(result)[table]["dimensions"]}


def _metrics(result: Export) -> dict[str, dict[str, Any]]:
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    return {m["name"]: m for m in doc["metrics"]}


def test_a_dimension_takes_no_name_that_something_else_has(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        fields = ["track.genre", "track.track_genre", "track.tracks_bought", "invoice.genre"]
        fields += ["invoice.InvoiceDate_period", "invoice.day", "invoice.a__b", "invoice.x"]
        _reads(data, *fields, "genre.unit-code", "genre.unit_code")

    model = _copy(
        tmp_path,
        "chinook",
        track=_with("genre", "track_genre", "tracks_bought"),
        invoice=_with("genre", "InvoiceDate_period", "day", "a__b", "x"),
        genre=_with("unit-code", "unit_code"),
        layer=layer,
    )
    result = dbt.export(model, LAYERS["chinook"])
    assert _dimensions(result, "track") == {
        ("categorical", "genre"): "track_genre_2",
        ("categorical", "track_genre"): "track_genre",
        ("categorical", "tracks_bought"): "track_tracks_bought",
    }
    assert _dimensions(result, "invoice") == {
        ("time", "InvoiceDate"): "invoicedate_period",
        ("categorical", "InvoiceDate"): "invoicedate",
        ("categorical", "BillingCountry"): "billingcountry",
        ("categorical", "InvoiceDate_period"): "invoice_invoicedate_period",
        ("categorical", "genre"): "invoice_genre",
        ("categorical", "day"): "invoice_day",
        ("categorical", "a__b"): "invoice_a_b",
        ("categorical", "x"): "invoice_x",
    }
    assert _dimensions(result, "genre") == {
        ("categorical", "Name"): "name",
        ("categorical", "unit-code"): "unit_code",
        ("categorical", "unit_code"): "genre_unit_code",
    }
    assert result.warnings == [
        "a__b, a dimension of invoice: written as invoice_a_b, because dbt does not allow that "
        "name",
        "day, a dimension of invoice: written as invoice_day, because dbt does not allow that name",
        "genre, a dimension of invoice: written as invoice_genre, because an entity has that name",
        "genre, a dimension of track: written as track_genre_2, because an entity has that name",
        "invoicedate_period, a dimension of invoice: written as invoice_invoicedate_period, "
        "because a dimension of invoice has that name",
        "tracks_bought, a dimension of track: written as track_tracks_bought, because a measure "
        "has that name",
        "unit_code, a dimension of genre: written as genre_unit_code, because a dimension of "
        "genre has that name",
        "x, a dimension of invoice: written as invoice_x, because dbt does not allow that name",
    ]
    _parse(result, "chinook", tmp_path)


def test_a_filter_reads_the_dimension_under_its_new_name(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        predicate = "invoice_line.genre = 1 AND invoice_line.genre_2 = 2"
        data["concepts"].append({"id": "rock", "meaning": "Rock.", "predicate": predicate})
        (line,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
        line["default_filters"] = ["rock"]

    model = _copy(tmp_path, "chinook", invoice_line=_with("genre", "genre_2"), layer=layer)
    result = dbt.export(model, LAYERS["chinook"])
    assert _metrics(result)["revenue"]["filter"] == (
        "{{ Dimension('invoice_line__invoice_line_genre') }} = 1 AND "
        "{{ Dimension('invoice_line__genre_2') }} = 2"
    )
    _parse(result, "chinook", tmp_path)


def test_a_measure_takes_no_name_of_an_entity_and_the_metric_keeps_it(tmp_path: Path) -> None:
    """``invoicedate_period`` is also the name of the time dimension, which gives way."""

    def layer(data: dict[str, Any]) -> None:
        names = {"revenue": "invoice_line", "tracks_bought": "invoicedate_period"}
        for measure in data["measures"]:
            measure["id"] = names.get(measure["id"], measure["id"])

    result = dbt.export(_copy(tmp_path, "chinook", layer=layer), LAYERS["chinook"])
    line = _models(result)["invoice_line"]
    assert [m["name"] for m in line["measures"]] == ["measure_invoice_line", "invoicedate_period"]
    period = _dimensions(result, "invoice_line")["time", "InvoiceDate"]
    assert period == "invoice_line_invoicedate_period"
    assert line["defaults"] == {"agg_time_dimension": period}
    metrics = _metrics(result)
    assert metrics["invoice_line"]["type_params"] == {"measure": "measure_invoice_line"}
    assert metrics["invoicedate_period"]["type_params"] == {"measure": "invoicedate_period"}
    assert (
        "invoice_line, a measure: written as measure_invoice_line, because an entity has that name"
        in result.warnings
    )
    _parse(result, "chinook", tmp_path)
