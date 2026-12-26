"""The fields a current-row rule reads, by the scopes of SQL: of its entity and of the others a
subquery reads."""

from typing import Any

import pytest

from factmodel.release import rule_fields

LISTED = {
    "genre": (
        "shop.dim_genre",
        "id valid_from valid_to Closed_At deleted day genre meta meta.valid_to a.b.c.d.e Size size",
    ),
    "track": ("Track", "track_id genre_id composer deleted tags tags.kind"),
    "calendar": ("shop.dim_date", "day open"),
}


def _document(table: str, addresses: str) -> dict[str, Any]:
    fields = [
        {"name": address.split(".")[-1]} | ({"path": address} if "." in address else {})
        for address in addresses.split()
    ]
    return {"physical_name": table, "fields": fields}


MODEL = {entity: _document(*listed) for entity, listed in LISTED.items()}


def _read(rule: str, dialect: str | None = "duckdb") -> str:
    """The fields, those of ``genre``, whose rule it is, without the name of the entity."""
    found = rule_fields.fields(rule, "genre", dialect, MODEL)
    return " ".join(sorted(a if e == "genre" else f"{e}.{a}" for e, a in found))


@pytest.mark.parametrize(
    ("rule", "fields"),
    [
        ("valid_to IS NULL", "valid_to"),
        ("genre.valid_to IS NULL", "valid_to"),
        ("dim_genre.valid_to IS NULL", "valid_to"),
        ("shop.dim_genre.valid_to IS NULL", "valid_to"),
        ("t.VALID_TO IS NULL", "valid_to"),
        ("Shop.Dim_Genre.valid_to IS NULL", "valid_to"),
        ("closed_at IS NULL", "Closed_At"),
        ("size = 1", "size"),
        ("Size = 1", "Size"),
        ("meta.valid_to IS NULL", "meta.valid_to"),
        ("genre.meta.valid_to IS NULL", "meta.valid_to"),
        ("(meta).valid_to IS NULL", "meta.valid_to"),
        ("genre.a.b.c.d.e IS NULL", "a.b.c.d.e"),
        ("a['b'] IS NULL", "a.b.c.d.e"),
        ("meta.other IS NULL", "meta"),
        ("genre.other IS NULL", "genre"),
        ("left_long_ago IS NULL", ""),
        ("1 = 1", ""),
    ],
)
def test_a_column_of_the_row_is_read_under_each_name_of_its_table(rule: str, fields: str) -> None:
    assert _read(rule) == fields


@pytest.mark.parametrize(
    ("rule", "fields"),
    [
        # the entity again
        (
            "valid_from = (SELECT MAX(g.valid_from) FROM shop.dim_genre g WHERE g.id = genre.id)",
            "id valid_from",
        ),
        ("id IN (SELECT g.id FROM genre g WHERE g.valid_to IS NULL)", "id valid_to"),
        ("id IN (SELECT G.id FROM Genre G WHERE g.valid_to IS NULL)", "id valid_to"),
        # another entity: with its name, with an alias, bare, with a schema the model leaves out
        (
            "id IN (SELECT track.genre_id FROM Track AS track WHERE track.composer IS NULL)",
            "id track.composer track.genre_id",
        ),
        (
            "id IN (SELECT x.genre_id FROM Track x WHERE x.composer IS NULL)",
            "id track.composer track.genre_id",
        ),
        (
            "id IN (SELECT genre_id FROM main.Track WHERE composer IS NULL)",
            "id track.composer track.genre_id",
        ),
        ("day = (SELECT MAX(day) FROM shop.dim_date WHERE open)", "calendar.day calendar.open day"),
        ("EXISTS (SELECT 1 FROM Track WHERE tags.kind = valid_to)", "track.tags.kind valid_to"),
        # a table of the same name in another schema, and one the model does not hold
        ("day = (SELECT MAX(d.day) FROM stats.dim_date d)", "day"),
        ("id IN (SELECT l.id FROM loads l WHERE l.day = 1)", "id"),
        # the alias a probe writes for the entity, given to another table
        ("EXISTS (SELECT 1 FROM Track T WHERE t.deleted = 0)", "track.deleted"),
        ("EXISTS (SELECT 1 FROM loads t WHERE t.valid_to = 0)", ""),
        # a name that the nearer table does not list, with a table further out and without one
        ("EXISTS (SELECT 1 FROM Track x WHERE x.valid_to = 0)", ""),
        ("EXISTS (SELECT 1 FROM Track genre WHERE genre.valid_to = 0)", "valid_to"),
    ],
)
def test_a_column_of_a_subquery_belongs_to_the_nearest_table(rule: str, fields: str) -> None:
    assert _read(rule) == fields


@pytest.mark.parametrize(
    ("rule", "fields"),
    [
        (
            "id IN (SELECT 1 FROM shop.dim_genre a JOIN Track b USING (deleted))",
            "deleted id track.deleted",
        ),
        ("id IN (SELECT p.id FROM (SELECT * FROM genre) p WHERE p.deleted = 0)", "deleted id"),
        (
            "id IN (WITH p AS (SELECT * FROM genre), q AS (SELECT * FROM p) "
            "SELECT q.id FROM q WHERE q.deleted = 0)",
            "deleted id",
        ),
        (
            "id IN (WITH RECURSIVE p AS (SELECT * FROM genre UNION ALL SELECT * FROM p) "
            "SELECT id FROM p WHERE deleted = 0)",
            "deleted id",
        ),
        (
            "EXISTS (SELECT 1 FROM (SELECT COLUMNS('c.*') FROM Track) p WHERE p.composer = 1)",
            "track.composer",
        ),
        ("EXISTS (SELECT 1 FROM (SELECT x FROM Track x) WHERE x.composer = 1)", "track.composer"),
        # what a subquery gives on under a name of its own is no field
        ("id IN (SELECT p.day FROM (SELECT valid_to AS day FROM genre) p)", "id valid_to"),
        ("id IN (SELECT day FROM (SELECT valid_to AS day FROM genre) p)", "id valid_to"),
        ("id IN (SELECT day FROM (VALUES (1)) AS v(day))", "id"),
        ("EXISTS (WITH p AS (SELECT valid_to AS day FROM genre) SELECT p.day FROM p)", "valid_to"),
        (
            "EXISTS (SELECT 1 FROM (SELECT composer AS day FROM Track) genre WHERE genre.day = 1)",
            "track.composer",
        ),
        # a WITH and a subquery in a FROM do not see their own name
        (
            "id IN (WITH genre AS (SELECT composer AS day FROM Track WHERE genre.day = 1) "
            "SELECT genre.day FROM genre)",
            "day id track.composer",
        ),
        (
            "id IN (SELECT 1 FROM (SELECT composer AS day FROM Track WHERE genre.day = 1) genre)",
            "day id track.composer",
        ),
        (
            "id IN (SELECT x.k FROM Track JOIN LATERAL (SELECT Track.composer AS k) x ON x.k = 1)",
            "id track.composer",
        ),
        (
            "EXISTS (SELECT 1 FROM shop.dim_date, LATERAL (SELECT * FROM Track) x WHERE x.deleted)",
            "track.deleted",
        ),
        # a join in parentheses
        (
            "EXISTS (SELECT 1 FROM (Track genre JOIN shop.dim_date d ON genre.deleted = d.day))",
            "calendar.day track.deleted",
        ),
        (
            "EXISTS (SELECT 1 FROM (Track genre JOIN shop.dim_date d "
            "ON d.day = (SELECT MAX(genre.deleted))))",
            "calendar.day track.deleted",
        ),
        (
            "EXISTS (SELECT 1 FROM ((SELECT composer FROM Track) genre JOIN shop.dim_date d "
            "ON d.day = genre.composer))",
            "calendar.day track.composer",
        ),
        (
            "EXISTS (SELECT 1 FROM (Track x CROSS JOIN loads) genre WHERE genre.deleted)",
            "track.deleted",
        ),
        # an unknown name before a column is no reason to pass it over
        ("rows_of.valid_to IS NULL", "valid_to"),
        ("id IN (SELECT genre.* FROM Track AS genre)", "id"),
    ],
)
def test_what_a_subquery_gives_on_is_followed(rule: str, fields: str) -> None:
    assert _read(rule) == fields


@pytest.mark.parametrize(
    ("dialect", "seen"), [("duckdb", "track.deleted"), ("postgres", "deleted")]
)
def test_a_subquery_in_a_from_sees_the_table_before_it_where_the_engine_says_so(
    dialect: str, seen: str
) -> None:
    beside = "EXISTS (SELECT 1 FROM Track genre, {}(SELECT 1 AS one WHERE genre.deleted = 0) x)"
    assert _read(beside.format(""), dialect) == seen
    assert _read(beside.format("LATERAL "), dialect) == "track.deleted"
    within = "EXISTS (SELECT 1 FROM (Track genre JOIN loads l ON l.x = (SELECT genre.deleted)))"
    assert _read(within, dialect) == "track.deleted"
    after = (
        "EXISTS (SELECT 1 FROM LATERAL (SELECT 1 AS one WHERE genre.deleted = 0) x, Track genre)"
    )
    assert _read(after, dialect) == "deleted"


@pytest.mark.parametrize(
    ("dialect", "rule"),
    [
        ("mysql", "`valid_to` IS NULL"),
        ("tsql", "[genre].[valid_to] IS NULL"),
        ("bigquery", "`shop.dim_genre.valid_to` IS NULL"),
        ("snowflake", "genre.valid_to::DATE IS NULL"),
        ("mysql", '"id" = 1 OR genre.valid_to IS NULL'),
        (None, "valid_to IS NULL"),
    ],
)
def test_a_rule_is_read_in_its_dialect(dialect: str | None, rule: str) -> None:
    assert _read(rule, dialect) == "valid_to"


@pytest.mark.parametrize(
    ("rule", "fields"),
    [
        ("valid_to IS NULL AND (deleted = 0", "deleted valid_to"),
        ("valid_to IS NULL)", "valid_to"),
        ("genre.meta.valid_to IS NULL AND (", "meta.valid_to"),
        (
            "id IN (SELECT genre_id FROM Track WHERE (composer IS NULL)",
            "id track.composer track.genre_id",
        ),
        ("id IN (SELECT 1 FROM Track WHERE (deleted = 0)", "deleted id track.deleted"),
        ("valid_toIS->1e9 AND deleted", "deleted"),
        ("(" * 3000 + "valid_to" + ")" * 3000, "valid_to"),
        ("", ""),
        ("'", ""),
        ("-- none", ""),
    ],
)
def test_the_words_of_a_rule_that_does_not_parse_are_read(rule: str, fields: str) -> None:
    assert _read(rule) == fields


@pytest.mark.parametrize("newer_first", [True, False])
def test_a_field_is_read_that_only_one_of_the_models_lists(newer_first: bool) -> None:
    newer = {"genre": _document("shop.dim_genre", "id")}
    rule = "valid_to IS NULL AND id IN (SELECT composer FROM Track)"
    models = (newer, MODEL) if newer_first else (MODEL, newer)
    assert rule_fields.fields(rule, "genre", "duckdb", *models) == {
        ("genre", "valid_to"),
        ("genre", "id"),
        ("track", "composer"),
    }
