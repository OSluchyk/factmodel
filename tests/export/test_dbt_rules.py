"""The current-row rule of a layer in the dbt export (D-061, #208).

A semantic model reads an entity with a rule through a dbt model that keeps the rows of the rule.
The key of a thing is unique there when it is measured that the rule leaves one row for a thing.
A rule that dbt cannot hold leaves the entity out.
"""

from pathlib import Path
from typing import Any

import pytest
import yaml

from factmodel import probes
from factmodel.export import Export, dbt
from factmodel.model.loader import Model, load_model
from tests.export.test_dbt_joins import _copy, _ends, _field, _link, _parse
from tests.export.test_export import LAYERS, ROOT

VERSIONS = {
    "primary": ["GenreId", "Name"],
    "versions": "per_change",
    "version_of": ["GenreId"],
    "current_row_rule": "valid_to IS NULL",
}


ONE_KEY = {
    "primary": ["GenreId", "Name"],
    "unique": [["GenreId"]],
    "current_row_rule": "valid_to IS NULL",
}


def by_rule(
    tmp_path: Path,
    *,
    keys: dict[str, Any] = VERSIONS,
    cardinality: str = "many_to_one",
    ties: int | None = None,
    rows_read: int = 8,
    picked: bool = False,
    **edits: Any,
) -> Model:
    """Chinook with several rows for one genre and a rule that picks one of them, read by the
    layer, and with a result of the ``current_row_ties`` probe when ``ties`` gives one."""

    def genre(data: dict[str, Any]) -> None:
        data["fields"] += [_field(name) for name in ("GenreSk", "valid_from", "valid_to")]
        data["keys"] = keys

    def track(data: dict[str, Any]) -> None:
        _link(data, "to-genre")["cardinality"] = cardinality

    def layer(data: dict[str, Any]) -> None:
        (item,) = [e for e in data["entities"] if e["entity"] == "genre"]
        item["current_row_rule"] = None if picked else keys["current_row_rule"]
        if picked:
            item["rows"] = "picked_by_join"

    model = _copy(tmp_path, "chinook", **edits, genre=genre, track=track, layer=layer)
    if ties is not None:
        measure(model.root, ties, rows_read)
    return load_model(model.root)


def measure(root: Path, ties: int, rows_read: int = 8) -> None:
    """Write the ``current_row_ties`` probe of the model as it is now, and a result of it."""
    model = load_model(root)
    docs, _ = probes.generate(model.entities, model.sources, {"chinook-sqlite": "sqlite"})
    (probe,) = [d for d in docs if d["id"] == "current-row-ties-genre"]
    record = {
        "id": "ev-current-row-ties-genre-2026-10-23",
        "source": "chinook-sqlite",
        "pin": "sqlite:chinook@2026-10-23",
        "measurement": {"tied_keys": ties, "rows_read": rows_read},
        "status": "confirmed",
        "read_on": "2026-10-23",
        "probe": "current-row-ties-genre",
        "environment": "local",
        "data_quality": "synthetic",
    }
    evidence = root / "evidence" / "probes" / "current-row-ties-genre@2026-10-23.yaml"
    for path, data in (
        (root / "probes" / "current-row-ties-genre.yaml", probe),
        (evidence, {"kind": "evidence", "records": [record]}),
    ):
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def change(root: Path, **keys: Any) -> Model:
    """The model after an edit of the keys of ``genre``, with the probe and its result as they
    were."""
    path = root / "physical" / "entities" / "genre.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["keys"] |= keys
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return load_model(root)


def _models(result: Export) -> dict[str, dict[str, Any]]:
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    return {sm["name"]: sm for sm in doc["semantic_models"]}


def test_a_measure_reads_the_rows_of_the_rule(tmp_path: Path) -> None:
    def line(data: dict[str, Any]) -> None:
        data["fields"].append(_field("deleted_at"))
        data["keys"]["current_row_rule"] = "deleted_at IS NULL"

    def layer(data: dict[str, Any]) -> None:
        (item,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
        item["current_row_rule"] = "deleted_at IS NULL"

    result = dbt.export(
        _copy(tmp_path, "chinook", invoice_line=line, layer=layer), LAYERS["chinook"]
    )
    models = _models(result)
    assert models["invoice_line"]["model"] == "ref('invoice_line_current')"
    assert models["track"]["model"] == "ref('track')"
    assert models["invoice_line"]["config"]["meta"]["factmodel_current_row_rule"] == (
        "deleted_at IS NULL"
    )
    assert set(result.files) == {f"{LAYERS['chinook']}.yml", "invoice_line_current.sql"}
    assert result.files["invoice_line_current.sql"] == (
        "select *\nfrom {{ ref('invoice_line') }}\nwhere deleted_at IS NULL\n"
    )
    assert result.warnings == [
        "entity invoice_line: read through the dbt model invoice_line_current, which keeps the "
        "rows of the current-row rule; add invoice_line_current.sql to the project"
    ]
    _parse(result, "chinook", tmp_path)


READ = (
    "entity genre: read through the dbt model genre_current, which keeps the rows of the "
    "current-row rule; add genre_current.sql to the project"
)
PROBE = (
    "; or take in a result of the current_row_ties probe of genre, which tests that the "
    "current-row rule leaves one row per GenreId (now: {})"
)


def _key(result: Export) -> str:
    """The type of the entity on the key of the thing."""
    kind, column = _ends(result, "chinook")["genre"]["genre_genreid"]
    assert column == "GenreId" and _models(result)["genre"]["model"] == "ref('genre_current')"
    return kind


@pytest.mark.parametrize("cardinality", ["many_to_one", "many_to_many"])
@pytest.mark.parametrize(
    "keys",
    [VERSIONS, ONE_KEY, ONE_KEY | {"versions": "per_snapshot"}],
    ids=["version_of", "a rule and no versions", "the only unique key"],
)
def test_the_key_of_a_thing_is_unique_where_that_is_measured(
    keys: dict[str, Any], cardinality: str, tmp_path: Path
) -> None:
    """``many_to_many`` and ``versions`` speak of the whole table, the probe of the rows read."""
    model = by_rule(tmp_path, keys=keys, cardinality=cardinality, ties=0)
    result = dbt.export(model, LAYERS["chinook"])
    assert _key(result) == "unique"
    assert result.warnings == [READ]
    _parse(result, "chinook", tmp_path)


@pytest.mark.parametrize(
    ("ties", "rows_read", "said"),
    [(None, 0, "not run"), (0, 0, "read no row")],
    ids=["not run", "read no row"],
)
def test_a_rule_that_is_not_measured_makes_no_key_unique(
    ties: int | None, rows_read: int, said: str, tmp_path: Path
) -> None:
    """Two versions of one thing may both pass the filter."""
    result = dbt.export(by_rule(tmp_path, ties=ties, rows_read=rows_read), LAYERS["chinook"])
    assert _key(result) == "foreign"
    (note,) = [w for w in result.warnings if w != READ]
    assert "it repeats (keys.versions: per_change)" in note
    assert note.endswith(PROBE.format(said))


@pytest.mark.parametrize("versions", ["per_change", "none"])
def test_a_rule_that_leaves_ties_makes_the_key_foreign(versions: str, tmp_path: Path) -> None:
    keys = ONE_KEY | {"versions": versions}
    result = dbt.export(by_rule(tmp_path, keys=keys, ties=2), LAYERS["chinook"])
    assert _key(result) == "foreign"
    (note,) = [w for w in result.warnings if w != READ]
    assert "probe current-row-ties-genre measured tied_keys 2)" in note
    assert note.endswith("join to it and export again")


@pytest.mark.parametrize("ties", [None, 0, 2], ids=["not run", "measured", "out of range"])
@pytest.mark.parametrize("primary", [["GenreId", "valid_from"], ["GenreSk"]], ids=" ".join)
def test_the_order_of_the_unique_keys_changes_nothing(
    primary: list[str], ties: int | None, tmp_path: Path
) -> None:
    """The probe reads the first of them, so its result says nothing of the thing."""
    both = [["GenreSk"], ["GenreId"]]
    found = []
    for i, unique in enumerate((both, both[::-1])):
        keys = {k: v for k, v in VERSIONS.items() if k != "version_of"}
        keys |= {"primary": primary, "unique": unique}
        model = by_rule(tmp_path / str(i), keys=keys, ties=ties)
        found.append(dbt.export(model, LAYERS["chinook"]))
    assert found[0] == found[1]
    assert _key(found[0]) == "foreign"
    (note,) = [w for w in found[0].warnings if w != READ]
    assert note.endswith(
        "export again; keys.unique has several keys, so state the key of the thing, keys.version_of"
    )


def test_ties_of_one_of_several_keys_count_for_each(tmp_path: Path) -> None:
    """The probe does not say which of them it read, with ``versions: none`` stated too."""
    found = []
    for i, unique in enumerate(([["GenreSk"], ["GenreId"]], [["GenreId"], ["GenreSk"]])):
        keys = ONE_KEY | {"unique": unique, "versions": "none"}
        model = by_rule(tmp_path / str(i), keys=keys, ties=2)
        found.append(dbt.export(model, LAYERS["chinook"]))
    assert found[0] == found[1]
    assert _key(found[0]) == "foreign"


@pytest.mark.parametrize("unique", [["GenreSk", "GenreId"], ["GenreId", "GenreSk"]], ids=" ".join)
def test_version_of_names_the_thing_in_either_order(unique: list[str], tmp_path: Path) -> None:
    keys = VERSIONS | {"unique": [[k] for k in unique]}
    result = dbt.export(by_rule(tmp_path, keys=keys, ties=0), LAYERS["chinook"])
    assert _key(result) == "unique"
    assert result.warnings == [READ]


def test_a_join_that_picks_the_rows_reads_the_whole_table(tmp_path: Path) -> None:
    result = dbt.export(by_rule(tmp_path, picked=True, ties=0), LAYERS["chinook"])
    genre = _models(result)["genre"]
    assert genre["model"] == "ref('genre')"
    assert "factmodel_current_row_rule" not in genre["config"]["meta"]
    assert _ends(result, "chinook")["genre"]["genre_genreid"] == ("foreign", "GenreId")
    assert list(result.files) == [f"{LAYERS['chinook']}.yml"]


def test_a_result_of_an_older_probe_makes_no_key_unique(tmp_path: Path) -> None:
    """The probe read the surrogate key, and then the model named the thing."""
    keys = {k: v for k, v in VERSIONS.items() if k != "version_of"}
    root = by_rule(tmp_path, keys=keys | {"unique": [["GenreSk"], ["GenreId"]]}, ties=0).root
    result = dbt.export(change(root, version_of=["GenreId"]), LAYERS["chinook"])
    assert _key(result) == "foreign"
    (note,) = [w for w in result.warnings if w != READ]
    assert note.endswith(PROBE.format("measured by an older probe, run fact probe generate"))
    measure(root, ties=0)
    assert _key(dbt.export(load_model(root), LAYERS["chinook"])) == "unique"


def test_a_rule_the_layer_does_not_copy_is_not_the_one_measured(tmp_path: Path) -> None:
    root = by_rule(tmp_path).root
    change(root, current_row_rule="valid_from IS NOT NULL")
    measure(root, ties=0)
    result = dbt.export(load_model(root), LAYERS["chinook"])
    assert result.files["genre_current.sql"].endswith("where valid_to IS NULL\n")
    assert _key(result) == "foreign"
    (note,) = [w for w in result.warnings if w != READ]
    assert note.endswith(PROBE.format("the layer states another rule than the entity"))


def test_a_layer_that_leaves_the_rule_out_reads_by_the_rule_of_the_entity(tmp_path: Path) -> None:
    """The gate refuses such a layer, and the export must not drop the rule in silence."""
    root = by_rule(tmp_path, ties=0).root
    path = root / "semantic" / LAYERS["chinook"] / "layer.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    (item,) = [e for e in data["entities"] if e["entity"] == "genre"]
    item["current_row_rule"] = None
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    result = dbt.export(load_model(root), LAYERS["chinook"])
    assert result.files["genre_current.sql"].endswith("where valid_to IS NULL\n")
    assert _key(result) == "unique"


OWN = "{{ ref('genre') }}"


@pytest.mark.parametrize(
    ("rule", "source", "condition"),
    [
        ("genre.valid_to IS NULL", f"{OWN} genre", "genre.valid_to IS NULL"),
        ('"genre"."valid_to" IS NULL', f'{OWN} "genre"', '"genre"."valid_to" IS NULL'),
        ("valid_to  IS NULL -- open", OWN, "valid_to  IS NULL -- open"),
        ("valid_to  IS NULL;", OWN, "valid_to IS NULL"),
        (
            "valid_from = (SELECT MAX(valid_from) FROM Genre)",
            OWN,
            f"valid_from = (SELECT MAX(valid_from) FROM {OWN} AS Genre)",
        ),
        (
            "valid_from = (SELECT MAX(g.valid_from) FROM Genre g WHERE g.GenreId = genre.GenreId)",
            f"{OWN} genre",
            f"valid_from = (SELECT MAX(g.valid_from) FROM {OWN} AS g "
            "WHERE g.GenreId = genre.GenreId)",
        ),
        (
            "Name IN (SELECT Name FROM Track)",
            OWN,
            "Name IN (SELECT Name FROM {{ ref('track') }} AS Track)",
        ),
        (
            "genre.valid_from = (SELECT MAX(valid_from) FROM Genre)",
            f"{OWN} genre",
            f"genre.valid_from = (SELECT MAX(valid_from) FROM {OWN} AS Genre)",
        ),
        ("valid_to.day IS NULL", OWN, "valid_to.day IS NULL"),
    ],
    ids=[
        "with the entity",
        "quoted",
        "a comment",
        "a semicolon",
        "newest load",
        "newest of a thing",
        "another",
        "newest load with the entity",
        "a nested field",
    ],
)
def test_the_rule_keeps_its_meaning(rule: str, source: str, condition: str, tmp_path: Path) -> None:
    keys = VERSIONS | {"current_row_rule": rule}
    result = dbt.export(by_rule(tmp_path, keys=keys, ties=0), LAYERS["chinook"])
    assert result.files["genre_current.sql"] == f"select *\nfrom {source}\nwhere {condition}\n"
    assert result.warnings == [READ]
    assert _models(result)["genre"]["config"]["meta"]["factmodel_current_row_rule"] == rule
    _parse(result, "chinook", tmp_path)


@pytest.mark.parametrize(
    ("rule", "why"),
    [
        ("the newest row per genre", "it does not read as a condition"),
        ("1 = 1", "it names no column"),
        (
            "ROW_NUMBER() OVER (PARTITION BY GenreId ORDER BY valid_from DESC) = 1",
            "it needs several rows, and a condition reads one",
        ),
        ("valid_from = MAX(valid_from)", "it needs several rows, and a condition reads one"),
        ("valid_to > :day", "it has a parameter"),
        ("Name <> '{#x#}' AND valid_to IS NULL", "dbt would read its braces as Jinja"),
        ("track.valid_to IS NULL", "it reads track, which is not genre"),
        (
            "GenreId IN (SELECT id FROM live)",
            "it reads the table live, which is no entity here",
        ),
    ],
    ids=["prose", "no column", "window", "aggregate", "parameter", "jinja", "owner", "table"],
)
def test_a_rule_with_no_sure_form_leaves_the_entity_out(
    rule: str, why: str, tmp_path: Path
) -> None:
    """The metrics of the other entities do not read it, and stay."""
    keys = VERSIONS | {"current_row_rule": rule}
    result = dbt.export(by_rule(tmp_path, keys=keys), LAYERS["chinook"])
    assert list(result.files) == [f"{LAYERS['chinook']}.yml"]
    assert set(_models(result)) == {"invoice_line", "invoice", "track"}
    assert _ends(result, "chinook")["track"] == {"track": ("primary", "TrackId")}
    assert result.warnings == [
        "entity genre: not exported, with join track.to-genre: its current-row rule has no sure "
        f"form in dbt, because {why}"
    ]
    _parse(result, "chinook", tmp_path)


def test_a_subquery_reads_the_entity_of_the_same_source(tmp_path: Path) -> None:
    """A table of that name in another source is another table, and the table of the rule itself
    is the entity of the rule, whatever other entity describes it."""

    def elsewhere(data: dict[str, Any]) -> None:
        data["source"] = "chinook-pg"

    def same_table(data: dict[str, Any]) -> None:
        data["physical_name"] = "Genre"

    keys = VERSIONS | {"current_row_rule": "Name IN (SELECT Title FROM Album)"}
    result = dbt.export(by_rule(tmp_path / "a", keys=keys, album=elsewhere), LAYERS["chinook"])
    (note,) = result.warnings
    assert note.endswith("it reads the table Album, which is no entity here")

    keys |= {"current_row_rule": "valid_from = (SELECT MAX(valid_from) FROM Genre)"}
    result = dbt.export(
        by_rule(tmp_path / "b", keys=keys, media_type=same_table), LAYERS["chinook"]
    )
    assert result.files["genre_current.sql"].endswith(f"FROM {OWN} AS Genre)\n")


def test_a_measure_whose_rule_has_no_sure_form_is_not_exported(tmp_path: Path) -> None:
    def line(data: dict[str, Any]) -> None:
        data["keys"]["current_row_rule"] = "only the live lines"

    def layer(data: dict[str, Any]) -> None:
        (item,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
        item["current_row_rule"] = "only the live lines"

    model = _copy(tmp_path, "chinook", invoice_line=line, layer=layer)
    result = dbt.export(model, LAYERS["chinook"])
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    assert [m["name"] for m in doc["metrics"]] == ["customers_active"]
    assert result.warnings == [
        "entity invoice_line: not exported, with join invoice_line.to-invoice, join "
        "invoice_line.to-track, measure revenue, measure tracks_bought: its current-row rule has "
        "no sure form in dbt, because it does not read as a condition"
    ]
    _parse(result, "chinook", tmp_path)


def test_a_formula_over_an_entity_left_out_is_not_exported(tmp_path: Path) -> None:
    """Another entity has a measure over a field of the same name, which is not its measure."""

    def line(data: dict[str, Any]) -> None:
        data["keys"]["current_row_rule"] = "only the live lines"

    def layer(data: dict[str, Any]) -> None:
        (item,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
        item["current_row_rule"] = "only the live lines"
        (revenue,) = [m for m in data["measures"] if m["id"] == "revenue"]
        grain = {"entity": "track", "fields": ["TrackId"]}
        price = {"id": "price", "expression": "track.UnitPrice", "grain": grain}
        formula = {"expression": "SUM(invoice_line.UnitPrice) * 2", "aggregation": "none"}
        data["measures"] += [revenue | price, revenue | formula | {"id": "twice"}]

    model = _copy(tmp_path, "chinook", invoice_line=line, layer=layer)
    result = dbt.export(model, LAYERS["chinook"])
    doc = yaml.safe_load(result.files[f"{LAYERS['chinook']}.yml"])
    assert sorted(m["name"] for m in doc["metrics"]) == ["customers_active", "price"]
    (note,) = result.warnings
    assert "measure twice: its current-row rule has no sure form" in note


def test_the_file_takes_no_name_of_an_entity_of_the_model(tmp_path: Path) -> None:
    def other(data: dict[str, Any]) -> None:
        text = (ROOT / "examples/chinook/physical/entities/genre.yaml").read_text(encoding="utf-8")
        data.update(yaml.safe_load(text))
        data.update(id="genre_current", physical_name="GenreCurrent")
        data["evidence"] = ["ev-genre-catalog"]
        del data["records"]

    model = by_rule(tmp_path, genre_current=other)
    result = dbt.export(model, LAYERS["chinook"])
    assert set(result.files) == {f"{LAYERS['chinook']}.yml", "genre_current_rows.sql"}
    assert _models(result)["genre"]["model"] == "ref('genre_current_rows')"
