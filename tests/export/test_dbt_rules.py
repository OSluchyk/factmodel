"""The current-row rule of a layer in the dbt export (D-061, #208).

A semantic model reads an entity with a rule through a dbt model that keeps the rows of the rule.
The key of a thing is unique there when it is measured that the rule leaves one row for a thing.
A rule that dbt cannot hold leaves the entity out.
"""

import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel import probes
from factmodel.cli import app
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
    rows: str | None = None,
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
        item["current_row_rule"] = None if rows else keys["current_row_rule"]
        if rows:
            item["rows"] = rows

    model = _copy(tmp_path, "chinook", **edits, genre=genre, track=track, layer=layer)
    if ties is not None:
        measure(model.root, ties, rows_read)
    return load_model(model.root)


def measure(root: Path, ties: int, rows_read: int = 8) -> None:
    """Write the ``current_row_ties`` probe of the model as it is now, and a result of it."""
    record(root, "current-row-ties-genre", {"tied_keys": ties, "rows_read": rows_read})


def record(root: Path, probe_id: str, measurement: dict[str, int]) -> None:
    """Write a probe of the model as it is now, and one result of it."""
    model = load_model(root)
    docs, _ = probes.generate(model.entities, model.sources, {"chinook-sqlite": "sqlite"})
    (probe,) = [d for d in docs if d["id"] == probe_id]
    result = {
        "id": f"ev-{probe_id}-2026-10-23",
        "source": "chinook-sqlite",
        "pin": "sqlite:chinook@2026-10-23",
        "measurement": measurement,
        "status": "confirmed",
        "read_on": "2026-10-23",
        "probe": probe_id,
        "environment": "local",
        "data_quality": "synthetic",
    }
    for path, data in (
        (root / "probes" / f"{probe_id}.yaml", probe),
        (
            root / "evidence" / "probes" / f"{probe_id}@2026-10-23.yaml",
            {"kind": "evidence", "records": [result]},
        ),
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


# another key beside the key of the thing, which the fact table joins by
SECOND_KEY = {
    "primary": ["GenreSk"],
    "versions": "per_change",
    "version_of": ["GenreId"],
    "unique": [["GenreId"], ["GenreCode"]],
    "current_row_rule": "valid_to IS NULL",
}
COUNT = (
    "; for that, take in a result of the fan_out probe of track.to-genre, which tests that it "
    "holds a value once, and export again"
)


def by_code(tmp_path: Path, ties: int | None, fan_out: int | None, **stated: Any) -> Export:
    """The export of a layer whose tracks meet their genre by ``GenreCode``."""
    keys = SECOND_KEY | stated
    keys = {k: v for k, v in keys.items() if v is not None or k == "current_row_rule"}

    def genre(data: dict[str, Any]) -> None:
        data["fields"] += [
            _field(name) for name in ("GenreSk", "GenreCode", "valid_from", "valid_to")
        ]
        data["keys"] = keys

    def track(data: dict[str, Any]) -> None:
        data["fields"].append(_field("GenreCode"))
        _link(data, "to-genre")["join"] = "track.GenreCode = genre.GenreCode"

    def layer(data: dict[str, Any]) -> None:
        (item,) = [e for e in data["entities"] if e["entity"] == "genre"]
        item["current_row_rule"] = keys["current_row_rule"]

    root = _copy(tmp_path, "chinook", genre=genre, track=track, layer=layer).root
    if ties is not None:
        measure(root, ties)
    if fan_out is not None:
        record(root, "fan-out-track-to-genre", {"max_fan_out": fan_out, "rows_read": 8})
    return dbt.export(load_model(root), LAYERS["chinook"])


@pytest.mark.parametrize(
    ("ties", "fan_out", "why", "end"),
    [
        (None, None, "may repeat (keys.versions: per_change)", COUNT + PROBE.format("not run")),
        (
            2,
            None,
            "may repeat (keys.versions: per_change; probe current-row-ties-genre measured "
            "tied_keys 2)",
            "join to it and export again",
        ),
        (
            2,
            1,
            "may repeat (keys.versions: per_change; probe current-row-ties-genre measured "
            "tied_keys 2)",
            "join to it and export again",
        ),
        (
            0,
            2,
            "repeats (probe fan-out-track-to-genre measured max_fan_out 2)",
            "join to it and export again",
        ),
    ],
    ids=["not run", "ties", "ties, and the count in range", "the count out of range"],
)
def test_another_key_of_the_thing_is_foreign_until_a_result_says_that_it_holds_once(
    ties: int | None, fan_out: int | None, why: str, end: str, tmp_path: Path
) -> None:
    """Two open versions of one genre hold one code twice, as they do its ID."""
    result = by_code(tmp_path, ties, fan_out)
    assert _ends(result, "chinook")["genre"]["genre_genrecode"] == ("foreign", "GenreCode")
    (note,) = [w for w in result.warnings if w != READ]
    assert f"{why}. MetricFlow refuses" in note
    assert note.endswith(end)
    _parse(result, "chinook", tmp_path)


@pytest.mark.parametrize(
    ("ties", "fan_out", "stated"),
    [
        (0, None, {}),
        (None, 1, {}),
        (None, 1, {"current_row_rule": None}),
        (None, None, {"versions": "none", "version_of": None, "unique": [["GenreCode"]]}),
    ],
    ids=["the rule", "the count", "the count, with no rule", "one row per thing"],
)
def test_another_key_of_the_thing_is_unique_where_that_is_measured(
    ties: int | None, fan_out: int | None, stated: dict[str, Any], tmp_path: Path
) -> None:
    result = by_code(tmp_path, ties, fan_out, **stated)
    assert _ends(result, "chinook")["genre"]["genre_genrecode"] == ("unique", "GenreCode")
    assert not [w for w in result.warnings if w != READ]


def test_a_count_of_another_join_ends_no_doubt(tmp_path: Path) -> None:
    """The probe is the one of the join by the code, its result the one of the join by the ID."""
    by_code(tmp_path, None, 1)
    record_file = Path("evidence", "probes", "fan-out-track-to-genre@2026-10-23.yaml")
    shutil.copy(ROOT / "examples" / "chinook" / record_file, tmp_path / "chinook" / record_file)
    result = dbt.export(load_model(tmp_path / "chinook"), LAYERS["chinook"])
    assert _ends(result, "chinook")["genre"]["genre_genrecode"] == ("foreign", "GenreCode")
    (note,) = [w for w in result.warnings if w != READ]
    assert note.endswith(COUNT + PROBE.format("not run"))


def test_the_primary_key_is_in_no_doubt(tmp_path: Path) -> None:
    """``key_duplicates`` tests it on the whole table, in ``keys.unique`` or not."""
    keys = {
        "primary": ["GenreId"],
        "unique": [["GenreId"], ["Name"]],
        "versions": "per_change",
        "current_row_rule": "valid_to IS NULL",
    }
    result = dbt.export(by_rule(tmp_path, keys=keys), LAYERS["chinook"])
    assert _ends(result, "chinook")["genre"]["genre"] == ("primary", "GenreId")
    assert result.warnings == [READ]


def test_another_key_may_repeat_in_a_table_read_whole(tmp_path: Path) -> None:
    result = by_code(tmp_path, None, None, current_row_rule=None)
    assert _ends(result, "chinook")["genre"]["genre_genrecode"] == ("foreign", "GenreCode")
    (note,) = result.warnings
    assert note.endswith(COUNT)


def test_a_count_ends_no_doubt_where_the_model_does_not_name_the_thing(tmp_path: Path) -> None:
    result = by_code(tmp_path, 0, 1, version_of=None)
    assert _ends(result, "chinook")["genre"]["genre_genrecode"] == ("foreign", "GenreCode")
    (note,) = [w for w in result.warnings if w != READ]
    assert note.endswith("so state the key of the thing, keys.version_of")


def test_a_join_that_picks_the_rows_trusts_a_key_of_the_row(tmp_path: Path) -> None:
    """The layer says that the join finds one row of the whole table (D-053)."""

    def track(data: dict[str, Any]) -> None:
        data["fields"].append(_field("GenreSk"))
        _link(data, "to-genre")["join"] = "track.GenreSk = genre.GenreSk"

    def genre(data: dict[str, Any]) -> None:
        data["fields"] += [_field(name) for name in ("GenreSk", "valid_to")]
        data["keys"] = VERSIONS | {"unique": [["GenreSk"]]}

    def layer(data: dict[str, Any]) -> None:
        (item,) = [e for e in data["entities"] if e["entity"] == "genre"]
        item |= {"rows": "picked_by_join", "current_row_rule": None}

    model = _copy(tmp_path, "chinook", genre=genre, track=track, layer=layer)
    result = dbt.export(model, LAYERS["chinook"])
    assert _ends(result, "chinook")["genre"]["genre_genresk"] == ("unique", "GenreSk")
    assert result.warnings == []


@pytest.mark.parametrize("rows", ["picked_by_join", "all_versions"])
@pytest.mark.parametrize("ties", [None, 0, 2], ids=["not run", "measured", "out of range"])
def test_a_layer_that_applies_no_rule_reads_the_whole_table(
    tmp_path: Path, rows: str, ties: int | None
) -> None:
    """A join picks the rows (D-053), or every version is read on purpose (D-063). What the probe
    says of the rows of the rule says nothing of the whole table, where the thing repeats."""
    result = dbt.export(by_rule(tmp_path, rows=rows, ties=ties), LAYERS["chinook"])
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
        (
            "GenreId IN (SELECT GenreId FROM Track AT (VERSION => 3) AS t)",
            OWN,
            "GenreId IN (SELECT GenreId FROM {{ ref('track') }} AT (VERSION => 3) AS t)",
        ),
        (
            "GenreId IN (SELECT q.a FROM (SELECT GenreId, valid_to FROM Genre) AS q(a, b) "
            "WHERE b.day = 1)",
            OWN,
            f"GenreId IN (SELECT q.a FROM (SELECT GenreId, valid_to FROM {OWN} Genre) AS q(a, b) "
            "WHERE b.day = 1)",
        ),
        (
            "GenreId IN (SELECT q.GenreId FROM Genre CROSS JOIN LATERAL (SELECT GenreId FROM "
            "Track t WHERE t.Name = Genre.Name) q)",
            OWN,
            f"GenreId IN (SELECT q.GenreId FROM {OWN} Genre CROSS JOIN LATERAL (SELECT GenreId "
            "FROM {{ ref('track') }} t WHERE t.Name = Genre.Name) q)",
        ),
        ("genre.valid_to IS NULL", f"{OWN} genre", "genre.valid_to IS NULL"),
        ('"genre"."valid_to" IS NULL', f'{OWN} "genre"', '"genre"."valid_to" IS NULL'),
        ("valid_to  IS NULL -- open", OWN, "valid_to  IS NULL -- open"),
        ("valid_to  IS NULL ;", OWN, "valid_to  IS NULL"),
        (
            "valid_from = (SELECT MAX(valid_from) FROM Genre)",
            OWN,
            f"valid_from = (SELECT MAX(valid_from) FROM {OWN} Genre)",
        ),
        (
            "valid_from = (SELECT MAX(g.valid_from) FROM Genre g WHERE g.GenreId = genre.GenreId)",
            f"{OWN} genre",
            f"valid_from = (SELECT MAX(g.valid_from) FROM {OWN} g WHERE g.GenreId = genre.GenreId)",
        ),
        (
            "Name IN (SELECT Name FROM Track)",
            OWN,
            "Name IN (SELECT Name FROM {{ ref('track') }} Track)",
        ),
        (
            "genre.valid_from = (SELECT MAX(valid_from) FROM Genre)",
            f"{OWN} genre",
            f"genre.valid_from = (SELECT MAX(valid_from) FROM {OWN} Genre)",
        ),
        ("valid_to.day IS NULL", OWN, "valid_to.day IS NULL"),
        (
            "GenreSk IN (SELECT r.GenreSk FROM (SELECT GenreSk, RANK() OVER (PARTITION BY GenreId "
            "ORDER BY valid_from DESC) AS k FROM Genre) AS r WHERE r.k = 1)",
            OWN,
            "GenreSk IN (SELECT r.GenreSk FROM (SELECT GenreSk, RANK() OVER (PARTITION BY GenreId "
            f"ORDER BY valid_from DESC) AS k FROM {OWN} Genre) AS r WHERE r.k = 1)",
        ),
        (
            "GenreSk IN (WITH r AS (SELECT MAX(GenreSk) AS k FROM Genre GROUP BY GenreId) "
            "SELECT k FROM r)",
            OWN,
            f"GenreSk IN (WITH r AS (SELECT MAX(GenreSk) AS k FROM {OWN} Genre GROUP BY GenreId) "
            "SELECT k FROM r)",
        ),
        (
            "GenreId IN (SELECT t.GenreId FROM (Track t JOIN InvoiceLine l ON l.TrackId = "
            "t.TrackId))",
            OWN,
            "GenreId IN (SELECT t.GenreId FROM ({{ ref('track') }} t JOIN {{ ref('invoice_line') "
            "}} l ON l.TrackId = t.TrackId))",
        ),
        (
            "GenreId IN (SELECT GenreId FROM Track TABLESAMPLE (10 PERCENT))",
            OWN,
            "GenreId IN (SELECT GenreId FROM {{ ref('track') }} Track TABLESAMPLE (10 PERCENT))",
        ),
    ],
    ids=[
        "a version",
        "a field of a named column",
        "a LATERAL",
        "with the entity",
        "quoted",
        "a comment",
        "a semicolon",
        "newest load",
        "newest of a thing",
        "another",
        "newest load with the entity",
        "a nested field",
        "a subquery with a name",
        "a result of a WITH",
        "a join in brackets",
        "a sample",
    ],
)
def test_the_rule_keeps_its_meaning(rule: str, source: str, condition: str, tmp_path: Path) -> None:
    keys = VERSIONS | {"current_row_rule": rule}
    result = dbt.export(by_rule(tmp_path, keys=keys, ties=0), LAYERS["chinook"])
    assert result.files["genre_current.sql"] == f"select *\nfrom {source}\nwhere {condition}\n"
    assert result.warnings == [READ]
    assert _models(result)["genre"]["config"]["meta"]["factmodel_current_row_rule"] == rule
    _parse(result, "chinook", tmp_path)


REMEDY = (
    "write the rule as an SQL condition on one row of {}, or model a view that holds its current "
    "rows"
)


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
        (
            "GenreId IN (SELECT GenreId FROM Track(1))",
            "it reads the table TRACK(1), which is no entity here",
        ),
        (
            "GenreId IN (WITH track AS (SELECT * FROM Track WHERE UnitPrice > 1) "
            "SELECT GenreId FROM track)",
            "its WITH gives the name of the table track to another result",
        ),
        ("valid_to IS NULL; valid_from IS NULL", "it holds several statements"),
        (
            "GenreId IN (SELECT q.GenreId FROM (SELECT GenreId FROM Track WHERE Name = genre.Name) "
            "q JOIN Genre ON q.GenreId = genre.GenreId)",
            "it reads genre in a subquery beside a table of that name",
        ),
        (
            "GenreId IN (SELECT q.GenreId FROM Genre JOIN (SELECT GenreId FROM Track WHERE Name = "
            "genre.Name) q ON q.GenreId = genre.GenreId)",
            "it reads genre in a subquery beside a table of that name",
        ),
        (
            "GenreId IN (WITH q AS (SELECT GenreId FROM Track WHERE Name = genre.Name) "
            "SELECT q.GenreId FROM Genre JOIN q ON q.GenreId = genre.GenreId)",
            "it reads genre in a subquery beside a table of that name",
        ),
        (
            "GenreId IN (SELECT GenreId FROM Track FOR SYSTEM_TIME AS OF '2026-01-01')",
            "a table in its subquery has no alias, and here dbt needs one",
        ),
        (
            "GenreId IN (SELECT GenreId FROM Track AT (VERSION => 3))",
            "a table in its subquery has no alias, and here dbt needs one",
        ),
    ],
    ids=[
        "prose",
        "no column",
        "window",
        "aggregate",
        "parameter",
        "jinja",
        "owner",
        "table",
        "a function",
        "a WITH named as a table",
        "two statements",
        "a table beside a subquery",
        "a table before a subquery",
        "a table beside a WITH",
        "a point in time",
        "a version",
    ],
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
        "entity genre: not exported, with join track.to-genre, concept genre: its current-row rule "
        f"has no sure form in dbt, because {why}; {REMEDY.format('genre')}"
    ]
    assert result.left_out == result.warnings
    _parse(result, "chinook", tmp_path)


def test_the_rule_may_name_its_table_by_the_physical_name(tmp_path: Path) -> None:
    def genre(rule: str) -> Any:
        def edit(data: dict[str, Any]) -> None:
            data["physical_name"] = "dim.Genres"
            data["fields"].append(_field("valid_to"))
            data["keys"] = ONE_KEY | {"current_row_rule": rule}

        return edit

    def exported(name: str, rule: str) -> Export:
        model = _copy(tmp_path / name, "chinook", genre=genre(rule), layer=lambda data: None)
        return dbt.export(model, LAYERS["chinook"])

    one = exported("one", "Genres.valid_to IS NULL")
    assert one.files["genre_current.sql"] == (
        f"select *\nfrom {OWN} Genres\nwhere Genres.valid_to IS NULL\n"
    )
    two = exported("two", "Genres.valid_to IS NULL AND genre.Name <> ''")
    (note,) = two.left_out
    assert "because it gives its table two names, genre and genres; " in note


@pytest.mark.parametrize(
    "rule",
    [
        "valid_from = (SELECT MAX(valid_from) FROM dim_genre WHERE GenreId = genre.GenreId)",
        "valid_from = (SELECT m.last FROM (SELECT GenreId, MAX(valid_from) AS last FROM dim_genre "
        "GROUP BY GenreId) m WHERE m.GenreId = dim_genre.GenreId)",
        "GenreSk IN (SELECT dim_genre.GenreSk FROM dim_genre) AND NOT EXISTS (SELECT 1 FROM "
        "dim_genre n WHERE n.GenreId = dim_genre.GenreId AND n.valid_from > dim_genre.valid_from)",
        "GenreSk IN (SELECT n.GenreSk FROM dim_genre n JOIN dim_genre ON EXISTS (SELECT 1 FROM "
        "dim_genre o WHERE o.GenreId = dim_genre.GenreId) GROUP BY n.GenreId "
        "HAVING n.valid_from = MAX(n.valid_from))",
    ],
    ids=["the entity outside", "the table outside", "both places", "in an ON"],
)
def test_the_dbt_model_keeps_the_rows_of_the_rule(rule: str, tmp_path: Path) -> None:
    """A dbt model goes by the ID of its entity, and the table of the source has another name."""

    def genre(data: dict[str, Any]) -> None:
        data["physical_name"] = "dim_genre"
        data["fields"] += [_field(name) for name in ("GenreSk", "valid_from")]
        data["keys"] = VERSIONS | {"current_row_rule": rule}

    def layer(data: dict[str, Any]) -> None:
        (item,) = [e for e in data["entities"] if e["entity"] == "genre"]
        item["current_row_rule"] = rule

    result = dbt.export(_copy(tmp_path, "chinook", genre=genre, layer=layer), LAYERS["chinook"])
    query = result.files["genre_current.sql"].replace(OWN, "main.genre")
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE dim_genre (GenreSk, GenreId, Name, valid_from)")
    rows = [(1, 1, "Rock", 1), (2, 1, "Rock", 5), (3, 2, "Jazz", 1), (4, 2, "Jazz", 3)]
    db.executemany("INSERT INTO dim_genre VALUES (?, ?, ?, ?)", [*rows, (5, 3, "Folk", 2)])
    db.execute("CREATE VIEW genre AS SELECT * FROM dim_genre")
    kept = db.execute(f"SELECT GenreSk FROM ({query}) ORDER BY GenreSk").fetchall()
    assert kept == [(2,), (4,), (5,)]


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
    assert "because it reads the table Album, which is no entity here; " in note

    keys |= {"current_row_rule": "valid_from = (SELECT MAX(valid_from) FROM Genre)"}
    result = dbt.export(
        by_rule(tmp_path / "b", keys=keys, media_type=same_table), LAYERS["chinook"]
    )
    assert result.files["genre_current.sql"].endswith(f"FROM {OWN} Genre)\n")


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
        "no sure form in dbt, because it does not read as a condition; "
        + REMEDY.format("invoice_line")
    ]
    _parse(result, "chinook", tmp_path)


def test_the_command_names_an_entity_it_leaves_out(tmp_path: Path) -> None:
    """A script that reads only the exit code and the error output sees it."""
    root = by_rule(tmp_path, keys=VERSIONS | {"current_row_rule": "the newest row per genre"}).root
    args = ["export", "--root", str(root), "--target", "dbt", "--layer", LAYERS["chinook"]]
    done = CliRunner().invoke(app, [*args, "--out", str(tmp_path / "out")])
    assert done.exit_code == 0
    assert done.stdout == f"{LAYERS['chinook']} -> dbt: 1 file(s), 1 note(s)\n"
    assert done.stderr.startswith("entity genre: not exported, with join track.to-genre, concept")
    assert done.stderr in (tmp_path / "out" / "EXPORT_NOTES.md").read_text(encoding="utf-8")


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
