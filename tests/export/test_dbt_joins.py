"""The entity type the dbt export writes at each end of a join (D-058, #203, #204).

MetricFlow joins to a ``primary`` or ``unique`` entity and refuses a ``foreign`` one; it does not
look whether the column repeats. The export therefore writes ``foreign`` on a column the model
says repeats, and leaves the true key of the same table as it is. The models are copies of the
two examples with a few edits, and each file the export writes goes through ``dbt parse``.
"""

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from factmodel.export import Export, dbt
from factmodel.model.loader import Model, load_model
from tests.export.test_export import LAYERS, ROOT, dbt_parse

QTRLY = "qtrly.to-area is many_to_many, see F-0001"
ANNUAL = "annual.to-area is many_to_many, see F-0001"
REFUSED = "MetricFlow refuses a query that reads another field of {} through {}; for that, model a "
ONE_ROW = "table with one row per {}, join to it and export again"


def _copy(tmp_path: Path, example: str, **edits: Callable[[dict[str, Any]], Any]) -> Model:
    """A copy of an example, each named entity file (or ``layer``) edited."""
    root = tmp_path / example
    shutil.copytree(ROOT / "examples" / example, root, ignore=shutil.ignore_patterns("out"))
    for name, edit in edits.items():
        path = root / "physical" / "entities" / f"{name}.yaml"
        if name == "layer":
            path = root / "semantic" / LAYERS[example] / "layer.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        edit(data)
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return load_model(root)


def _ends(result: Export, example: str) -> dict[str, dict[str, tuple[str, str]]]:
    """Semantic model -> entity name -> (type, expression)."""
    doc = yaml.safe_load(result.files[f"{LAYERS[example]}.yml"])
    return {
        sm["name"]: {e["name"]: (e["type"], e["expr"]) for e in sm["entities"]}
        for sm in doc["semantic_models"]
    }


def _link(data: dict[str, Any], key: str) -> dict[str, Any]:
    link: dict[str, Any] = next(r for r in data["relationships"] if r["key"] == key)
    return link


def _field(name: str) -> dict[str, Any]:
    return {"name": name, "type": "INTEGER", "nullable": False, "meaning": "The row number."}


def _notes(result: Export, start: str) -> list[str]:
    return [w for w in result.warnings if w.startswith(start)]


def test_the_repeated_code_of_qcew_is_foreign_and_the_note_says_why() -> None:
    model = load_model(ROOT / "examples" / "qcew")
    result = dbt.export(model, LAYERS["qcew"])
    ends = _ends(result, "qcew")
    assert ends["area_titles"] == {"area_titles": ("foreign", "area_fips")}
    assert ends["industry_titles"] == {"industry_titles": ("primary", "industry_code")}
    # the two tables that hold the measures keep the entity, so they group by the code
    assert ends["qtrly"]["area_titles"] == ends["annual"]["area_titles"] == ("foreign", "area_fips")
    because = f"the model knows that it repeats ({ANNUAL}; {QTRLY})"
    assert _notes(result, "entity ") == [
        "entity area_titles: area_fips has type foreign on purpose, not primary or unique: "
        f"{because}. {REFUSED.format('area_titles', 'annual or qtrly')}"
        f"{ONE_ROW.format('area_fips')}"
    ]
    doc = yaml.safe_load(result.files["employment-wages.yml"])
    models = {sm["name"]: sm for sm in doc["semantic_models"]}
    # a semantic model with no primary entity needs a name for its dimensions
    assert models["area_titles"]["primary_entity"] == "area_titles"
    assert models["area_titles"]["entities"][0]["description"] == f"Foreign on purpose: {because}."
    assert [n for n, sm in models.items() if "primary_entity" in sm] == ["area_titles"]


def _numbered(data: dict[str, Any]) -> None:
    data["fields"].append(_field("area_sk"))


def with_a_row_number(tmp_path: Path) -> Model:
    """``area_titles`` has the key ``area_sk``; ``annual`` joins by it, ``qtrly`` by the code."""

    def titles(data: dict[str, Any]) -> None:
        _numbered(data)
        data["keys"]["primary"] = ["area_sk"]

    def annual(data: dict[str, Any]) -> None:
        _numbered(data)
        _link(data, "to-area").update(
            join="annual.area_sk = area_titles.area_sk", cardinality="many_to_one"
        )

    return _copy(tmp_path, "qcew", area_titles=titles, annual=annual, layer=by_title)


def by_title(data: dict[str, Any]) -> None:
    """A concept that reads the title, so that the export writes its dimension."""
    concept = {"id": "area_title", "meaning": "The area name.", "field": "area_titles.area_title"}
    data["concepts"].append(concept)


def test_a_true_key_of_the_same_table_stays_primary_and_joined(tmp_path: Path) -> None:
    result = dbt.export(with_a_row_number(tmp_path), LAYERS["qcew"])
    ends = _ends(result, "qcew")
    assert ends["area_titles"] == {
        "area_titles": ("primary", "area_sk"),
        "area_titles_area_fips": ("foreign", "area_fips"),
    }
    assert ends["annual"]["area_titles"] == ("foreign", "area_sk")
    assert "area_titles" not in ends["qtrly"]
    assert ends["qtrly"]["area_titles_area_fips"] == ("foreign", "area_fips")
    (note,) = _notes(result, "entity ")
    assert f"it repeats ({QTRLY}). {REFUSED.format('area_titles', 'qtrly')}" in note
    assert "primary_entity" not in result.files["employment-wages.yml"]
    _parse(result, "qcew", tmp_path)


def test_stated_rows_make_the_column_foreign_and_are_named(tmp_path: Path) -> None:
    def industry(data: dict[str, Any]) -> None:
        _link(data, "to-industry")["expected"] = {"repeated_rows": 3, "reason": "Two titles."}

    result = dbt.export(_copy(tmp_path, "qcew", qtrly=industry), LAYERS["qcew"])
    assert _ends(result, "qcew")["industry_titles"] == {
        "industry_titles": ("foreign", "industry_code")
    }
    (note,) = _notes(result, "entity industry_titles")
    assert "it repeats (qtrly.to-industry states expected.repeated_rows: 3)" in note
    _parse(result, "qcew", tmp_path)


def test_stated_duplicates_of_the_key_make_it_foreign(tmp_path: Path) -> None:
    def genre(data: dict[str, Any]) -> None:
        data["keys"]["expected"] = {"duplicate_keys": 1, "reason": "A genre is listed twice."}

    result = dbt.export(_copy(tmp_path, "chinook", genre=genre), LAYERS["chinook"])
    assert _ends(result, "chinook")["genre"] == {"genre": ("foreign", "GenreId")}
    (note,) = result.warnings
    assert "it repeats (keys.expected.duplicate_keys: 1)" in note
    _parse(result, "chinook", tmp_path)


def other_key(data: dict[str, Any]) -> None:
    data["keys"]["primary"] = ["Name"]


def test_a_join_to_another_field_than_the_key_is_written_on_that_field(tmp_path: Path) -> None:
    """The key of ``genre`` is its name and ``track`` joins by the number (#204)."""
    result = dbt.export(_copy(tmp_path, "chinook", genre=other_key), LAYERS["chinook"])
    ends = _ends(result, "chinook")
    assert ends["genre"] == {"genre": ("primary", "Name"), "genre_genreid": ("unique", "GenreId")}
    assert ends["track"]["genre_genreid"] == ("foreign", "GenreId")
    assert "genre" not in ends["track"]
    assert result.warnings == []
    _parse(result, "chinook", tmp_path)


def test_a_key_of_two_fields_is_not_joined_by_one_of_them(tmp_path: Path) -> None:
    def genre(data: dict[str, Any]) -> None:
        data["keys"]["primary"] = ["GenreId", "Name"]

    result = dbt.export(_copy(tmp_path, "chinook", genre=genre), LAYERS["chinook"])
    ends = _ends(result, "chinook")
    assert ends["genre"]["genre"] == ("primary", "GenreId || '|' || Name")
    assert ends["genre"]["genre_genreid"] == ("unique", "GenreId")
    assert ends["track"]["genre_genreid"] == ("foreign", "GenreId")
    _parse(result, "chinook", tmp_path)


def test_a_one_to_many_join_is_written_from_its_target(tmp_path: Path) -> None:
    link: dict[str, Any] = {}

    def track(data: dict[str, Any]) -> None:
        link.update(_link(data, "to-genre"))
        data["relationships"].remove(link)

    def genre(data: dict[str, Any]) -> None:
        turned = {"key": "of-tracks", "to": "track", "cardinality": "one_to_many"}
        data.setdefault("relationships", []).append(link | turned)

    def layer(data: dict[str, Any]) -> None:
        data["joins"] = [j.replace("track.to-genre", "genre.of-tracks") for j in data["joins"]]

    model = _copy(tmp_path, "chinook", track=track, genre=genre, layer=layer)
    plain = dbt.export(load_model(ROOT / "examples" / "chinook"), LAYERS["chinook"])
    assert _ends(dbt.export(model, LAYERS["chinook"]), "chinook") == _ends(plain, "chinook")


def test_a_join_of_unknown_cardinality_takes_nothing_from_the_key(tmp_path: Path) -> None:
    def track(data: dict[str, Any]) -> None:
        _link(data, "to-genre")["cardinality"] = "unknown"

    result = dbt.export(_copy(tmp_path, "chinook", track=track), LAYERS["chinook"])
    ends = _ends(result, "chinook")
    assert ends["genre"] == {
        "genre": ("primary", "GenreId"),
        "genre_genreid_unknown": ("foreign", "GenreId"),
    }
    assert ends["track"]["genre_genreid_unknown"] == ("foreign", "GenreId")
    (note,) = result.warnings
    assert "the model does not say that it holds a value once (track.to-genre is unknown)" in note
    _parse(result, "chinook", tmp_path)


def test_the_name_of_a_join_is_not_the_name_of_a_field(tmp_path: Path) -> None:
    """MetricFlow refuses an entity and a dimension of one name in a semantic model."""

    def track(data: dict[str, Any]) -> None:
        data["fields"].append(_field("genre_genreid"))

    def layer(data: dict[str, Any]) -> None:
        field = {"id": "same_name", "meaning": "A field.", "field": "track.genre_genreid"}
        data["concepts"].append(field)

    model = _copy(tmp_path, "chinook", genre=other_key, track=track, layer=layer)
    result = dbt.export(model, LAYERS["chinook"])
    ends = _ends(result, "chinook")
    assert "genre_genreid_key" in ends["track"] and "genre_genreid_key" in ends["genre"]
    _parse(result, "chinook", tmp_path)


def test_a_join_that_is_left_out_is_named(tmp_path: Path) -> None:
    def track(data: dict[str, Any]) -> None:
        again = {"key": "to-genre-again", "join": "track.MediaTypeId = genre.GenreId"}
        data["relationships"].append(_link(data, "to-genre") | again)

    def layer(data: dict[str, Any]) -> None:
        data["entities"].append({"entity": "employee", "current_row_rule": "none"})
        data["joins"] += ["track.to-genre-again", "track.to-album", "employee.to-employee"]

    result = dbt.export(_copy(tmp_path, "chinook", track=track, layer=layer), LAYERS["chinook"])
    plain = dbt.export(load_model(ROOT / "examples" / "chinook"), LAYERS["chinook"])
    ends = _ends(result, "chinook")
    assert ends.pop("employee") == {"employee": ("primary", "EmployeeId")}
    assert ends == _ends(plain, "chinook")
    assert _notes(result, "join ") == [
        "join employee.to-employee: joins the entity to itself; not exported",
        "join track.to-album: album is not in the layer; not exported",
        "join track.to-genre-again: track already joins genre by another field; not exported",
    ]
    _parse(result, "chinook", tmp_path)


def _parse(result: Export, example: str, tmp_path: Path) -> None:
    names = list(_ends(result, example))
    assert len(dbt_parse(result, names, tmp_path)["semantic_models"]) == len(names)
