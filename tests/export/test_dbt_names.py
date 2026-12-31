"""The names of the measures and dimensions the dbt export writes (#209).

dbt refuses the whole file for one name that is an entity here and a measure or a dimension
there, for two dimensions of one name in a semantic model, and for a name it keeps for itself.
Each file goes through ``dbt parse``.
"""

from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
import yaml

from factmodel.export import Export, dbt
from tests.export.test_dbt_joins import _copy, _ends, _field, _link, _parse
from tests.export.test_export import LAYERS, ROOT, dbt_parse

Edit = Callable[[dict[str, Any]], None]


def _with(*names: str) -> Edit:
    def edit(data: dict[str, Any]) -> None:
        data["fields"] += [_field(name) for name in names]

    return edit


def _reads(data: dict[str, Any], *fields: str) -> None:
    """A concept on each field, so that the export writes a dimension for it."""
    for i, field in enumerate(fields):
        data["concepts"].append({"id": f"read_{i}", "meaning": "A field.", "field": field})


def _calendar(entity: str) -> Edit:
    """A new entity with the fields of ``genre``."""

    def edit(data: dict[str, Any]) -> None:
        text = (ROOT / "examples/chinook/physical/entities/genre.yaml").read_text(encoding="utf-8")
        data.update(yaml.safe_load(text.replace("genre.", f"{entity}.")))
        data.update(id=entity, physical_name="Calendar")
        data["evidence"] = ["ev-genre-catalog"]
        del data["records"]

    return edit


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


def test_a_metric_takes_no_name_dbt_refuses_and_a_formula_reads_the_new_one(tmp_path: Path) -> None:
    def layer(data: dict[str, Any]) -> None:
        names = {"revenue": "metric_time", "tracks_bought": "a-b"}
        for measure in data["measures"]:
            measure["id"] = names.get(measure["id"], measure["id"])
        (line,) = [m for m in data["measures"] if m["id"] == "metric_time"]
        double = f"SUM({line['expression']}) * 2"
        data["measures"] += [
            line | {"id": "day", "expression": double, "aggregation": "none"},
            line | {"id": "a_b", "expression": "invoice_line.UnitPrice"},
        ]

    result = dbt.export(_copy(tmp_path, "chinook", layer=layer), LAYERS["chinook"])
    metrics = _metrics(result)
    assert {n: m["label"] for n, m in metrics.items()} == {
        "a_b": "a-b",
        "customers_active": "customers_active",
        "metric_a_b": "a_b",
        "metric_day": "day",
        "metric_metric_time": "metric_time",
    }
    assert metrics["metric_metric_time"]["type_params"] == {"measure": "measure_metric_time"}
    assert metrics["metric_day"]["type_params"] == {
        "expr": "metric_metric_time * 2",
        "metrics": [{"name": "metric_metric_time"}],
    }
    measures = {m["name"]: m["expr"] for m in _models(result)["invoice_line"]["measures"]}
    assert measures[metrics["a_b"]["type_params"]["measure"]] == "Quantity"
    assert measures[metrics["metric_a_b"]["type_params"]["measure"]] == "UnitPrice"
    assert (
        "day, a metric: written as metric_day, because dbt does not allow that name"
        in result.warnings
    )
    _parse(result, "chinook", tmp_path)


@pytest.mark.parametrize(("entity", "name"), [("day", "entity_day"), ("t", "entity_t")])
def test_an_entity_takes_no_name_dbt_refuses(entity: str, name: str, tmp_path: Path) -> None:
    """A calendar table is often called ``day``."""

    def calendar(data: dict[str, Any]) -> None:
        text = (ROOT / "examples/chinook/physical/entities/genre.yaml").read_text(encoding="utf-8")
        data.update(yaml.safe_load(text.replace("genre.", f"{entity}.")))
        data.update(id=entity, physical_name="Calendar")
        data["keys"] |= {"unique": [["Name"]]}
        data["evidence"] = ["ev-genre-catalog"]
        del data["records"]

    def track(data: dict[str, Any]) -> None:
        to = {"to": entity, "cardinality": "many_to_one"}
        link = _link(data, "to-genre")
        data["relationships"] += [
            link | to | {"key": "by-id", "join": f"track.GenreId = {entity}.GenreId"},
            link | to | {"key": "by-name", "join": f"track.Name = {entity}.Name"},
        ]

    def layer(data: dict[str, Any]) -> None:
        predicate = f"{entity}.Name = 'x'"
        data["concepts"].append({"id": "one", "meaning": "One.", "predicate": predicate})
        data["entities"].append(
            {"entity": entity, "current_row_rule": None, "default_filters": ["one"]}
        )
        data["joins"] += ["track.by-id", "track.by-name"]
        (line,) = [m for m in data["measures"] if m["id"] == "revenue"]
        grain = {"entity": entity, "fields": ["GenreId"]}
        data["measures"].append(
            line | {"id": "n", "expression": f"{entity}.GenreId", "grain": grain}
        )

    model = _copy(tmp_path, "chinook", **{entity: calendar}, track=track, layer=layer)
    result = dbt.export(model, LAYERS["chinook"])
    calendar_model = _models(result)[name]
    assert calendar_model["model"] == f"ref('{entity}')"
    assert _ends(result, "chinook")[name] == {
        name: ("primary", "GenreId"),
        f"{name}_name": ("unique", "Name"),
    }
    assert _ends(result, "chinook")["track"][name] == ("foreign", "GenreId")
    assert _metrics(result)["metric_n"]["filter"] == f"{{{{ Dimension('{name}__name') }}}} = 'x'"
    assert (
        f"{entity}, an entity: written as {name}, because dbt does not allow that name"
        in result.warnings
    )
    names = {"invoice_line", "invoice", "track", "genre", entity}
    dbt_parse(result, sorted(names), tmp_path)


def test_the_sql_words_are_those_of_dbt() -> None:
    package = "metricflow_semantic_interfaces.validations.reserved_keywords"
    assert {w.upper() for w in dbt.SQL_WORDS} == {*import_module(package).RESERVED_KEYWORDS}


def test_no_measure_dimension_or_entity_has_an_sql_word_as_its_name(tmp_path: Path) -> None:
    """dbt takes such a word as the name of a metric. A word is matched whole."""
    words = sorted(dbt.SQL_WORDS)
    near, measures = ["user", "left_side"], ["order", "nulls"]
    upper = {"select": "Select", "on": "ON"}
    fields = [upper.get(w, w) for w in words]

    def track(data: dict[str, Any]) -> None:
        to = {"to": "on", "cardinality": "many_to_one"}
        join = {"key": "by-id", "join": "track.GenreId = on.GenreId"}
        data["relationships"].append(_link(data, "to-genre") | to | join)

    def layer(data: dict[str, Any]) -> None:
        _reads(data, *(f"genre.{f}" for f in [*fields, *near]), "on.Name")
        data["concepts"].append({"id": "rock", "meaning": "Rock.", "predicate": 'genre."left" = 1'})
        (genre,) = [e for e in data["entities"] if e["entity"] == "genre"]
        genre["default_filters"] = ["rock"]
        data["entities"].append({"entity": "on", "current_row_rule": None})
        data["joins"].append("track.by-id")
        (line,) = [m for m in data["measures"] if m["id"] == "revenue"]
        data["measures"] += [line | {"id": i} for i in [*words, *measures]]
        grain = {"entity": "genre", "fields": ["GenreId"]}
        count = {"expression": "genre.GenreId", "aggregation": "count", "grain": grain}
        data["measures"].append(line | count | {"id": "genres"})

    model = _copy(
        tmp_path,
        "chinook",
        genre=_with(*fields, *near),
        on=_calendar("on"),
        track=track,
        layer=layer,
    )
    result = dbt.export(model, LAYERS["chinook"])
    dimensions = _dimensions(result, "genre")
    renamed = {("categorical", f): f"genre_{w}" for f, w in zip(fields, words, strict=True)}
    assert dimensions.items() >= (renamed | {("categorical", n): n for n in near}).items()
    metrics = _metrics(result)
    given = {n: metrics[n]["type_params"]["measure"] for n in [*words, *measures]}
    assert given == {w: f"measure_{w}" for w in words} | {n: n for n in measures}
    assert metrics["genres"]["filter"] == "{{ Dimension('genre__genre_left') }} = 1"
    assert _ends(result, "chinook")["entity_on"] == {"entity_on": ("primary", "GenreId")}
    assert _ends(result, "chinook")["track"]["entity_on"] == ("foreign", "GenreId")
    because = "because dbt does not allow that name"
    assert [w for w in result.warnings if because in w] == sorted(
        [f"{w}, a measure: written as measure_{w}, {because}" for w in words]
        + [f"{w}, a dimension of genre: written as genre_{w}, {because}" for w in words]
        + [f"on, an entity: written as entity_on, {because}"]
    )
    dbt_parse(result, ["genre", "invoice", "invoice_line", "on", "track"], tmp_path)


def test_an_entity_named_metric_has_no_dimension_with_an_sql_word_as_its_name(
    tmp_path: Path,
) -> None:
    """Only a metric may have such a name, not a dimension of an entity called ``metric``."""

    def entity(data: dict[str, Any]) -> None:
        _calendar("metric")(data)
        data["fields"].append(_field("select"))

    def layer(data: dict[str, Any]) -> None:
        _reads(data, "metric.select")
        data["entities"].append({"entity": "metric", "current_row_rule": None})

    result = dbt.export(_copy(tmp_path, "chinook", metric=entity, layer=layer), LAYERS["chinook"])
    assert _dimensions(result, "metric") == {("categorical", "select"): "metric_select"}


def test_a_join_takes_no_name_dbt_refuses(tmp_path: Path) -> None:
    """dbt keeps two underscores together for itself."""

    def genre(data: dict[str, Any]) -> None:
        data["fields"].append(_field("_code"))
        data["keys"]["unique"] = [["_code"]]

    def track(data: dict[str, Any]) -> None:
        data["fields"].append(_field("_code"))
        _link(data, "to-genre")["join"] = "track._code = genre._code"

    model = _copy(tmp_path, "chinook", genre=genre, track=track)
    result = dbt.export(model, LAYERS["chinook"])
    ends = _ends(result, "chinook")
    assert ends["genre"]["genre_code"] == ("unique", "_code")
    assert ends["track"]["genre_code"] == ("foreign", "_code")
    _parse(result, "chinook", tmp_path)


def test_a_measure_with_no_time_leaves_no_metric(tmp_path: Path) -> None:
    """MetricFlow needs a time dimension for each measure."""

    def layer(data: dict[str, Any]) -> None:
        for measure in data["measures"]:
            measure.pop("time", None)

    result = dbt.export(_copy(tmp_path, "chinook", layer=layer), LAYERS["chinook"])
    assert _metrics(result) == {}
    assert not any(sm.get("measures") for sm in _models(result).values())
    assert any("no time dimension; measures not exported" in w for w in result.warnings)
    _parse(result, "chinook", tmp_path)
