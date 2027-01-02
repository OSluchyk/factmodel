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

import pytest
import yaml

from factmodel.export import Export, dbt
from factmodel.model.loader import Model, load_model
from tests.export.test_export import LAYERS, ROOT, dbt_parse

QTRLY = "qtrly.to-area is many_to_many, see F-0001"
ANNUAL = "annual.to-area is many_to_many, see F-0001"
REFUSED = "MetricFlow refuses a query that reads another field of {} through {}; for that, model a "
ONE_ROW = "table with one row per {}, join to it and export again"


def _copy(tmp_path: Path, example: str, **edits: Callable[[dict[str, Any]], Any]) -> Model:
    """A copy of an example with edits, each on an entity file (a new one starts empty), on the
    ``layer``, on the ``finding`` F-0001, on a ``probe`` or on a file of probe ``evidence``."""
    root = tmp_path / example
    shutil.copytree(ROOT / "examples" / example, root, ignore=shutil.ignore_patterns("out"))
    for name, edit in edits.items():
        path = root / "physical" / "entities" / f"{name}.yaml"
        if name == "layer":
            path = root / "semantic" / LAYERS[example] / "layer.yaml"
        elif name == "evidence":
            path = root / "evidence" / "probes" / "fan-out-track-to-genre@2026-10-23.yaml"
        elif name == "finding":
            path = root / "registers" / "findings" / "F-0001.yaml"
        elif name == "probe":
            path = root / "probes" / "fan-out-track-to-genre.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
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


def test_a_resolved_finding_is_not_named(tmp_path: Path) -> None:
    def finding(data: dict[str, Any]) -> None:
        data |= {"status": "resolved", "closed_on": "2026-12-24", "resolution": "One copy stays."}

    result = dbt.export(_copy(tmp_path, "qcew", finding=finding), LAYERS["qcew"])
    (note,) = _notes(result, "entity ")
    assert "it repeats (annual.to-area is many_to_many; qtrly.to-area is many_to_many)" in note


def test_both_ends_of_a_many_to_many_join_repeat(tmp_path: Path) -> None:
    """Another join to the source field, which a key declares against the cardinality."""

    def track(data: dict[str, Any]) -> None:
        _link(data, "to-genre")["cardinality"] = "many_to_many"
        data["keys"]["unique"] = [["GenreId"]]

    def invoice_line(data: dict[str, Any]) -> None:
        join = "invoice_line.Quantity = track.GenreId"
        data["relationships"].append(_link(data, "to-track") | {"key": "by-genre", "join": join})

    def layer(data: dict[str, Any]) -> None:
        data["joins"].append("invoice_line.by-genre")

    model = _copy(tmp_path, "chinook", track=track, invoice_line=invoice_line, layer=layer)
    result = dbt.export(model, LAYERS["chinook"])
    ends = _ends(result, "chinook")
    assert ends["track"]["track_genreid"] == ("foreign", "GenreId")
    assert ends["invoice_line"]["track_genreid"] == ("foreign", "Quantity")
    assert ends["genre"] == {"genre": ("foreign", "GenreId")}
    assert len(_notes(result, "entity track: GenreId has type foreign on purpose")) == 1
    _parse(result, "chinook", tmp_path)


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


def test_a_join_to_a_declared_key_that_is_not_the_primary_one_is_unique(tmp_path: Path) -> None:
    """The key of ``genre`` is its name and ``track`` joins by the number (#204)."""

    def genre(data: dict[str, Any]) -> None:
        data["keys"] |= {"primary": ["Name"], "unique": [["GenreId"]]}

    result = dbt.export(_copy(tmp_path, "chinook", genre=genre), LAYERS["chinook"])
    ends = _ends(result, "chinook")
    assert ends["genre"] == {"genre": ("primary", "Name"), "genre_genreid": ("unique", "GenreId")}
    assert ends["track"]["genre_genreid"] == ("foreign", "GenreId")
    assert "genre" not in ends["track"]
    assert result.warnings == []
    _parse(result, "chinook", tmp_path)


@pytest.mark.parametrize(
    ("keys", "expression"),
    [
        ({"primary": ["Name"]}, "Name"),
        ({"primary": ["GenreId", "Name"]}, "GenreId || '|' || Name"),
        ({"primary": ["Name"], "unique": [["GenreId", "Name"]]}, "Name"),
    ],
    ids=["another field", "two fields", "a second key of two fields"],
)
def test_a_field_that_no_key_declares_is_foreign(
    keys: dict[str, Any], expression: str, tmp_path: Path
) -> None:
    """A to-one join alone does not say that the column holds a value once: with two rows of one
    ``GenreId`` a ``unique`` entity doubled the sum by genre."""

    def genre(data: dict[str, Any]) -> None:
        data["keys"] |= keys

    result = dbt.export(_copy(tmp_path, "chinook", genre=genre), LAYERS["chinook"])
    ends = _ends(result, "chinook")
    assert ends["genre"] == {
        "genre": ("primary", expression),
        "genre_genreid": ("foreign", "GenreId"),
    }
    assert ends["track"]["genre_genreid"] == ("foreign", "GenreId")
    assert result.warnings == [
        "entity genre: GenreId has type foreign on purpose, not primary or unique: no key of "
        "genre says that it holds a value once. MetricFlow refuses a query that reads another "
        "field of genre through track; for that, add GenreId to keys.unique once that is "
        "measured and export again"
    ]
    _parse(result, "chinook", tmp_path)


RULE = "valid_to IS NULL"
SEVERAL_ROWS = {"primary": ["GenreId", "Name"], "unique": [["GenreId"]], "current_row_rule": RULE}


@pytest.mark.parametrize(
    ("stated", "why", "otherwise"),
    [
        ({"versions": "per_change", "version_of": ["GenreId"]}, "keys.versions: per_change", ""),
        (
            {"versions": "per_snapshot"},
            "keys.versions: per_snapshot",
            "; when GenreId is not the key of the thing, state keys.version_of",
        ),
        (
            {},
            "keys.current_row_rule picks one of its rows",
            "; when the table holds one row per GenreId, state keys.versions: none",
        ),
    ],
    ids=["version_of", "versions", "a rule and no versions"],
)
def test_the_key_of_a_thing_with_several_rows_is_foreign(
    stated: dict[str, Any], why: str, otherwise: str, tmp_path: Path
) -> None:
    """Such a key holds a value once only under the current-row rule, which a layer that lets a
    join pick the rows does not apply (D-053). The only unique key names the thing when
    ``version_of`` does not."""
    result = dbt.export(_versioned(tmp_path, stated, picked=True), LAYERS["chinook"])
    assert _ends(result, "chinook")["genre"]["genre_genreid"] == ("foreign", "GenreId")
    (note,) = result.warnings
    assert f"the model knows that it repeats ({why})" in note
    assert note.endswith(f"join to it and export again{otherwise}")


@pytest.mark.parametrize(
    ("stated", "name"),
    [
        ({"versions": "none"}, "genre_genreid"),
        ({"current_row_rule": None}, "genre_genreid"),
        ({"primary": ["GenreId"]}, "genre"),
        ({"versions": "per_change", "version_of": ["Name"]}, "genre_genreid"),
    ],
    ids=["one row per thing", "no rule", "the primary key", "another field names the thing"],
)
def test_a_key_of_the_whole_table_is_trusted(
    stated: dict[str, Any], name: str, tmp_path: Path
) -> None:
    result = dbt.export(_versioned(tmp_path, stated), LAYERS["chinook"])
    kind, column = _ends(result, "chinook")["genre"][name]
    assert (kind, column) == ("primary" if name == "genre" else "unique", "GenreId")
    assert not [w for w in result.warnings if "foreign" in w]


def _versioned(tmp_path: Path, stated: dict[str, Any], picked: bool = False) -> Model:
    def genre(data: dict[str, Any]) -> None:
        data["fields"].append(_field("valid_to"))
        data["keys"] = SEVERAL_ROWS | stated

    def layer(data: dict[str, Any]) -> None:
        item = next(e for e in data["entities"] if e["entity"] == "genre")
        item["current_row_rule"] = (SEVERAL_ROWS | stated)["current_row_rule"]
        if picked:
            item |= {"rows": "picked_by_join", "current_row_rule": None}

    return _copy(tmp_path, "chinook", genre=genre, layer=layer)


def two_rows(data: dict[str, Any]) -> None:
    data["records"][0]["measurement"]["max_fan_out"] = 2


def test_a_fan_out_measured_out_of_range_makes_the_column_foreign(tmp_path: Path) -> None:
    result = dbt.export(_copy(tmp_path, "chinook", evidence=two_rows), LAYERS["chinook"])
    assert _ends(result, "chinook")["genre"] == {"genre": ("foreign", "GenreId")}
    (note,) = result.warnings
    assert "it repeats (probe fan-out-track-to-genre measured max_fan_out 2)" in note
    _parse(result, "chinook", tmp_path)


def test_a_result_with_no_range_to_judge_it_says_nothing(tmp_path: Path) -> None:
    def probe(data: dict[str, Any]) -> None:
        del data["expected"]

    def evidence(data: dict[str, Any]) -> None:
        two_rows(data)
        del data["records"][0]["probe_fingerprint"]

    model = _copy(tmp_path, "chinook", probe=probe, evidence=evidence)
    result = dbt.export(model, LAYERS["chinook"])
    assert _ends(result, "chinook")["genre"] == {"genre": ("primary", "GenreId")}


def test_a_result_of_a_probe_that_has_changed_says_nothing(tmp_path: Path) -> None:
    """The record names the fingerprint of another query, so it does not stand (D-033)."""

    def evidence(data: dict[str, Any]) -> None:
        two_rows(data)
        data["records"][0]["probe_fingerprint"] = "sha256:" + "0" * 64

    result = dbt.export(_copy(tmp_path, "chinook", evidence=evidence), LAYERS["chinook"])
    assert _ends(result, "chinook")["genre"] == {"genre": ("primary", "GenreId")}
    assert result.warnings == []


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

    # an older probe of the join, out of range: it counts the tracks of a genre
    def probe(data: dict[str, Any]) -> None:
        data["fact"] = "genre.of-tracks"

    edits = {"track": track, "genre": genre, "layer": layer, "probe": probe, "evidence": two_rows}
    model = _copy(tmp_path, "chinook", **edits)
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


def test_two_columns_never_share_the_name_of_a_join(tmp_path: Path) -> None:
    """``genre.sub_code`` and ``genre_sub.code`` give one name, and so do ``unit-code`` and
    ``unit_code``. MetricFlow joins by the name, so it would join columns no relationship joins."""
    fields = [_field("sub_code"), _field("unit-code"), _field("unit_code")]

    def genre(data: dict[str, Any]) -> None:
        data["fields"] += fields
        data["keys"]["unique"] = [["sub_code"], ["unit-code"], ["unit_code"]]

    def genre_sub(data: dict[str, Any]) -> None:
        text = (ROOT / "examples/chinook/physical/entities/genre.yaml").read_text(encoding="utf-8")
        data.update(yaml.safe_load(text))
        data.update(id="genre_sub", physical_name="GenreSub", evidence=["ev-genre-catalog"])
        data["fields"] = [_field("GenreId"), _field("code")]
        del data["records"]
        data["keys"] = {"primary": ["GenreId"], "unique": [["code"]], "current_row_rule": None}

    def track(data: dict[str, Any]) -> None:
        link = _link(data, "to-genre")
        link["join"] = "track.GenreId = genre.sub_code"
        data["relationships"] += [
            link | {"key": "by-unit", "join": "track.MediaTypeId = genre.unit-code"},
            link | {"key": "by-unit-too", "join": "track.AlbumId = genre.unit_code"},
        ]

    def invoice_line(data: dict[str, Any]) -> None:
        link = _link(data, "to-track")
        join = "invoice_line.Quantity = genre_sub.code"
        data["relationships"].append(link | {"key": "to-sub", "to": "genre_sub", "join": join})

    def layer(data: dict[str, Any]) -> None:
        data["entities"].append({"entity": "genre_sub", "current_row_rule": None})
        data["joins"] += ["track.by-unit", "track.by-unit-too", "invoice_line.to-sub"]

    model = _copy(
        tmp_path,
        "chinook",
        genre=genre,
        genre_sub=genre_sub,
        track=track,
        invoice_line=invoice_line,
        layer=layer,
    )
    result = dbt.export(model, LAYERS["chinook"])
    joined: dict[str, set[tuple[str, str]]] = {}
    for table, ends in _ends(result, "chinook").items():
        for name, (kind, column) in ends.items():
            if kind == "unique":
                joined.setdefault(name, set()).add((table, column))
    assert sorted(joined.values(), key=str) == [
        {("genre", '"unit-code"')},
        {("genre", "sub_code")},
        {("genre", "unit_code")},
        {("genre_sub", "code")},
    ]
    ends = _ends(result, "chinook")
    pairs = {(t, c, *joined[n]) for t in ends for n, (k, c) in ends[t].items() if n in joined}
    assert {p for p in pairs if p[0] in ("track", "invoice_line")} == {
        ("track", "GenreId", ("genre", "sub_code")),
        ("track", "MediaTypeId", ("genre", '"unit-code"')),
        ("track", "AlbumId", ("genre", "unit_code")),
        ("invoice_line", "Quantity", ("genre_sub", "code")),
    }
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
