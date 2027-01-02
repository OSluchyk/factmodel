"""A model that picks rows and the measurement of its key use the same join."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from factmodel.export import dbt
from factmodel.model import joins
from factmodel.model.loader import Model
from factmodel.model.sql_text import sql_of
from factmodel.model.types import Probe
from factmodel.probes import fingerprint, generate
from tests.adapters.helpers import PG_DSN
from tests.export.test_dbt_joins import SEVERAL_ROWS, _copy, _ends, _field, _link
from tests.export.test_export import LAYERS

XOR = "XOR(genre.flag, genre.off)"
NOT_IN = "genre.GenreId NOT IN (0, 1)"
MIXED = f"genre.off = XOR(genre.flag, {NOT_IN} >= genre.flag OR {NOT_IN}) < genre.flag"
# The earlier probe applied the equality with FALSE to the second arm only.
OLD_FILTER = (
    'NOT "t"."GenreId" IS NULL AND ("t"."flag" AND (NOT "t"."off")) '
    'OR ((NOT "t"."flag") AND "t"."off") = FALSE'
)
OLD_QUERY = (
    'SELECT COALESCE(MAX("f"."n"), 0) AS "max_fan_out", '
    f'(SELECT COUNT(*) FROM "Genre" AS "t" WHERE {OLD_FILTER}) AS "rows_read" '
    f'FROM (SELECT COUNT(*) AS "n" FROM "Genre" AS "t" WHERE {OLD_FILTER} '
    'GROUP BY "t"."GenreId") AS "f"'
)


@pytest.fixture
def db() -> Iterator[psycopg.Connection]:
    if not PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    with psycopg.connect(PG_DSN) as conn:
        conn.execute('CREATE TEMP TABLE "Track"("TrackId" int, "GenreId" int, flag bool, off bool)')
        conn.execute('CREATE TEMP TABLE "Genre"("GenreId" int, flag bool, off bool)')
        conn.execute('INSERT INTO "Track" VALUES (11,1,false,false),(22,2,true,false)')
        conn.execute('INSERT INTO "Genre" VALUES (1,false,true),(2,false,false),(3,true,true)')
        yield conn


def _model(tmp_path: Path, condition: str) -> tuple[Model, Probe]:
    def flags(doc: dict[str, Any]) -> None:
        doc["fields"].extend(_field(name) | {"type": "BOOLEAN"} for name in ("flag", "off"))

    def track(doc: dict[str, Any]) -> None:
        flags(doc)
        _link(doc, "to-genre")["join"] = f"track.GenreId = genre.GenreId AND {condition}; -- Keep"

    def genre(doc: dict[str, Any]) -> None:
        flags(doc)
        doc["fields"].append(_field("valid_to"))
        doc["keys"] = SEVERAL_ROWS

    def layer(doc: dict[str, Any]) -> None:
        target = next(item for item in doc["entities"] if item["entity"] == "genre")
        target.update(rows="picked_by_join", current_row_rule=None)

    model = _copy(tmp_path, "chinook", track=track, genre=genre, layer=layer)
    source = model.entities["track"].source
    assert source
    model.sources[source] = model.sources[source].model_copy(update={"engine": "postgres"})
    docs, _ = generate(model.entities, model.sources, {source: "postgres"})
    fan = next(doc for doc in docs if doc["id"] == "fan-out-track-to-genre")
    return model, Probe.model_validate(fan)


def _measure(db: psycopg.Connection, model: Model, held: Probe, measured: Probe) -> None:
    model.probes[held.id] = held
    record = next(r for r in model.evidence.values() if r.probe == held.id)
    counts = db.execute(measured.sql).fetchone()
    assert counts == (1, 2)
    model.evidence[record.id] = record.model_copy(
        update={
            "probe_fingerprint": fingerprint(measured),
            "measurement": {"max_fan_out": counts[0], "rows_read": counts[1]},
        }
    )


def _rows(db: psycopg.Connection, model: Model, primary: bool) -> list[tuple[int, int]]:
    out = dbt.export(model, LAYERS["chinook"])
    key = _ends(out, "chinook")["genre"]["genre"]
    assert key == ("primary" if primary else "foreign", "key_of_track")
    if not primary:
        assert any("fan_out" in note and "not measured" in note for note in out.warnings)
    sql = out.files["genre_at_track.sql"].replace("{{ ref('track') }}", '"Track"')
    sql = sql.replace("{{ ref('genre') }}", '"Genre"')
    return db.execute(f'SELECT key_of_track, "GenreId" FROM ({sql}) q ORDER BY 1, 2').fetchall()


@pytest.mark.parametrize(
    "held,measured", [("old", "old"), ("current", "old"), ("current", "current")]
)
def test_only_the_current_measurement_establishes_the_key(
    tmp_path: Path, db: psycopg.Connection, held: str, measured: str
) -> None:
    model, current = _model(tmp_path, f"{XOR} = FALSE")
    probes = {"old": current.model_copy(update={"sql": OLD_QUERY}), "current": current}
    _measure(db, model, probes[held], probes[measured])
    assert _rows(db, model, primary=measured == "current") == [(22, 2)]


@pytest.mark.parametrize(
    "condition",
    [XOR, f"({XOR}) = TRUE", "genre.flag <> genre.off", f"TRUE = {XOR}"],
)
def test_filter_does_not_bypass_the_key(
    tmp_path: Path, db: psycopg.Connection, condition: str
) -> None:
    model, probe = _model(tmp_path, condition)
    db.execute('UPDATE "Genre" SET flag = ("GenreId" <> 1), off = FALSE')
    _measure(db, model, probe, probe)
    assert _rows(db, model, primary=True) == [(22, 2)]


def test_source_filter_stays_on_the_join(tmp_path: Path, db: psycopg.Connection) -> None:
    model, probe = _model(tmp_path, "XOR(track.flag, track.off) = FALSE")
    db.execute('DELETE FROM "Genre" WHERE "GenreId" = 1')
    assert db.execute(probe.sql).fetchone() == (1, 2)
    # Only the source is filtered. The original target measurement still applies.
    assert _rows(db, model, primary=True) == []


def test_nested_comparisons(tmp_path: Path, db: psycopg.Connection) -> None:
    model, probe = _model(tmp_path, MIXED)
    _measure(db, model, probe, probe)
    assert _rows(db, model, primary=True) == [(22, 2)]


@pytest.mark.parametrize(
    "change", [{"first_period": "meta.period"}, {"status": "unresolved", "missing": "later"}]
)
def test_a_skipped_relationship_keeps_the_original_join(
    tmp_path: Path, change: dict[str, str]
) -> None:
    model, probe = _model(tmp_path, f"{XOR} = FALSE")
    track, link = model.relationships["track.to-genre"]
    assert track.source and isinstance(link.join, str)
    links = [
        rel.model_copy(update=change) if rel.key == link.key else rel for rel in track.relationships
    ]
    model.entities[track.id] = track.model_copy(update={"relationships": links})
    docs, skipped = generate(model.entities, model.sources, {track.source: "postgres"})
    assert any(skip.fact == probe.fact for skip in skipped)
    assert not any(doc["fact"] == probe.fact for doc in docs)
    sql = dbt.export(model, LAYERS["chinook"]).files["genre_at_track.sql"]
    original = joins.condition(link.join, "track", "genre", "track", "genre")
    assert sql.endswith(f"  on {sql_of(original, 'postgres', identify=True)}\n")
