"""A join that compares the ends by an equality and a range is counted from the source (D-051).

Visits find the version of a person that holds on their day. Days are whole numbers, so the
same rows load on every engine. Counts are known by construction.
"""

import importlib.util
import sqlite3
import uuid
from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters.sql import measure
from factmodel.model.types import Entity, Probe
from factmodel.probes import generate, render
from tests.adapters.helpers import PG_DSN, needs_pg

DDL = """
CREATE TABLE version (sk INTEGER NOT NULL PRIMARY KEY, person_id INTEGER NOT NULL,
  valid_from INTEGER NOT NULL, valid_to INTEGER, kind INTEGER NOT NULL);
CREATE TABLE visit (id INTEGER NOT NULL PRIMARY KEY, person_id INTEGER, day INTEGER,
  kind INTEGER NOT NULL);
"""
# person 1 has two versions that overlap on days 20 to 29; person 2 has one, open ended
VERSIONS = "INSERT INTO version VALUES (1, 1, 0, 30, 0), (2, 1, 20, NULL, 0), (3, 2, 0, NULL, 0)"
# visit 2 lies in both versions of person 1; visit 4 has no person; visit 5 finds no version
VISITS = (
    "INSERT INTO visit VALUES (1, 1, 10, 0), (2, 1, 25, 0), (3, 2, 50, 0), (4, NULL, 5, 0),"
    " (5, 9, 5, 0)"
)
RANGE = (
    "visit.person_id = version.person_id AND visit.day >= version.valid_from"
    " AND (version.valid_to IS NULL OR visit.day < version.valid_to)"
)


def _entity(eid: str, fields: list[str], join: str | None = None, **rel: Any) -> Entity:
    doc: dict[str, Any] = {
        "kind": "entity",
        "id": eid,
        "physical_name": eid,
        "source": "db",
        "grain": f"one row per {eid}",
        "class": "data",
        "status": "draft",
        "keys": {"primary": [fields[0]]},
        "evidence": ["ev-catalog"],
        "fields": [
            {"name": n, "type": "INTEGER", "nullable": True, "meaning": f"The {n}."} for n in fields
        ],
    }
    if join is not None:
        doc["relationships"] = [
            {
                "key": "to-version",
                "to": rel.pop("to", "version"),
                "join": join,
                "meaning": "The version that holds on the day of the visit.",
                "mechanism": "inferred_join",
                "cardinality": rel.pop("cardinality", "many_to_one"),
                "evidence": ["ev-catalog"],
                **rel,
            }
        ]
    return Entity.model_validate(doc)


def _generate(join: str, dialect: str = "sqlite", **rel: Any) -> tuple[dict[str, Probe], list]:
    entities = {
        "version": _entity("version", ["sk", "person_id", "valid_from", "valid_to", "kind"]),
        "visit": _entity("visit", ["id", "person_id", "day", "kind"], join, **rel),
    }
    docs, skipped = generate(entities, {}, {"db": dialect})
    return {d["id"]: Probe.model_validate(d) for d in docs}, skipped


def _sqlite(path: Path, *rows: str) -> str:
    with sqlite3.connect(path) as conn:
        conn.executescript(DDL)
        for statement in rows:
            conn.execute(statement)
    return f"sqlite:///{path}"


def _fan_out(url: str, join: str, dialect: str = "sqlite", **rel: Any) -> dict[str, Any]:
    probes, _ = _generate(join, dialect, **rel)
    probe = probes["fan-out-visit-to-version"]
    (result,) = measure(url, [(probe.id, render(probe, dialect) or "")])
    return dict(result["measurement"])


def test_a_range_join_that_promises_one_row_gets_a_fan_out_probe() -> None:
    probes, skipped = _generate(RANGE)
    assert skipped == []
    probe = probes["fan-out-visit-to-version"]
    assert probe.fact == "visit.to-version"
    assert probe.expected is not None
    assert probe.expected["max_fan_out"].max == 1
    assert "join-match-visit-to-version" in probes


def test_a_visit_that_lies_in_two_versions_is_counted_on_sqlite(tmp_path: Path) -> None:
    url = _sqlite(tmp_path / "db.sqlite", VERSIONS, VISITS)
    # three sets of values meet a version: (1, 10), (1, 25) and (2, 50); (1, 25) meets two
    assert _fan_out(url, RANGE) == {"max_fan_out": 2, "rows_read": 3, "repeated_rows": 1}


def test_a_visit_that_lies_in_two_versions_is_counted_on_duckdb(tmp_path: Path) -> None:
    if importlib.util.find_spec("duckdb_engine") is None:
        pytest.skip("extra [duckdb] not installed")
    import duckdb

    conn = duckdb.connect(str(tmp_path / "db.duckdb"))
    try:
        for statement in (*filter(str.strip, DDL.split(";")), VERSIONS, VISITS):
            conn.execute(statement)
    finally:
        conn.close()
    url = f"duckdb:///{tmp_path / 'db.duckdb'}"
    assert _fan_out(url, RANGE, "duckdb") == {"max_fan_out": 2, "rows_read": 3, "repeated_rows": 1}


@needs_pg
def test_a_visit_that_lies_in_two_versions_is_counted_on_postgres() -> None:
    from sqlalchemy import create_engine, text

    assert PG_DSN is not None
    schema = f"r_{uuid.uuid4().hex[:8]}"
    engine = create_engine(PG_DSN)
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        conn.execute(text(f'SET search_path TO "{schema}"'))
        for statement in (*filter(str.strip, DDL.split(";")), VERSIONS, VISITS):
            conn.execute(text(statement))
    try:
        url = f"{PG_DSN}?options=-csearch_path%3D{schema}"
        assert _fan_out(url, RANGE, "postgres") == {
            "max_fan_out": 2,
            "rows_read": 3,
            "repeated_rows": 1,
        }
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


def test_versions_that_do_not_overlap_give_one_row(tmp_path: Path) -> None:
    versions = (
        "INSERT INTO version VALUES (1, 1, 0, 20, 0), (2, 1, 20, NULL, 0), (3, 2, 0, NULL, 0)"
    )
    url = _sqlite(tmp_path / "db.sqlite", versions, VISITS)
    assert _fan_out(url, RANGE) == {"max_fan_out": 1, "rows_read": 3, "repeated_rows": 0}


def test_two_visits_of_one_day_are_not_two_rows_of_the_target(tmp_path: Path) -> None:
    # the count is of target rows per set of source values, not of joined rows
    visits = "INSERT INTO visit VALUES (1, 2, 50, 0), (2, 2, 50, 0), (3, 2, 50, 0)"
    url = _sqlite(tmp_path / "db.sqlite", VERSIONS, visits)
    assert _fan_out(url, RANGE) == {"max_fan_out": 1, "rows_read": 1, "repeated_rows": 0}


def test_no_visit_that_meets_a_version_reads_no_row(tmp_path: Path) -> None:
    # nothing could have met two rows: the result confirms nothing (D-032)
    empty_target = _sqlite(tmp_path / "a.sqlite", VISITS)
    assert _fan_out(empty_target, RANGE) == {"max_fan_out": 0, "rows_read": 0, "repeated_rows": 0}
    empty_source = _sqlite(tmp_path / "b.sqlite", VERSIONS)
    assert _fan_out(empty_source, RANGE) == {"max_fan_out": 0, "rows_read": 0, "repeated_rows": 0}
    only_orphans = _sqlite(tmp_path / "c.sqlite", VERSIONS, "INSERT INTO visit VALUES (1, 9, 5, 0)")
    assert _fan_out(only_orphans, RANGE) == {"max_fan_out": 0, "rows_read": 0, "repeated_rows": 0}


def test_a_filter_on_one_end_keeps_its_rows_out_of_the_count(tmp_path: Path) -> None:
    # the second version of person 1 is of another kind, so visit 2 meets one row
    versions = (
        "INSERT INTO version VALUES (1, 1, 0, 30, 0), (2, 1, 20, NULL, 7), (3, 2, 0, NULL, 0)"
    )
    url = _sqlite(tmp_path / "db.sqlite", versions, VISITS)
    assert _fan_out(url, RANGE) == {"max_fan_out": 2, "rows_read": 3, "repeated_rows": 1}
    assert _fan_out(url, RANGE + " AND version.kind = 0") == {
        "max_fan_out": 1,
        "rows_read": 3,
        "repeated_rows": 0,
    }
    # visits of another kind are not read at all
    visits = "INSERT INTO visit VALUES (1, 1, 10, 0), (2, 1, 25, 7), (3, 2, 50, 0)"
    url = _sqlite(tmp_path / "other.sqlite", VERSIONS, visits)
    assert _fan_out(url, RANGE) == {"max_fan_out": 2, "rows_read": 3, "repeated_rows": 1}
    assert _fan_out(url, RANGE + " AND visit.kind = 0") == {
        "max_fan_out": 1,
        "rows_read": 2,
        "repeated_rows": 0,
    }


def test_a_self_reference_by_a_range_is_counted_too(tmp_path: Path) -> None:
    # a version to the versions of the same person that begin before it: the left operand of
    # each comparison is the source row, the right one the target row (D-017)
    entities = {
        "version": _entity(
            "version",
            ["sk", "person_id", "valid_from", "valid_to", "kind"],
            "version.person_id = version.person_id AND version.valid_from > version.valid_from",
            to="version",
        )
    }
    docs, skipped = generate(entities, {}, {"db": "sqlite"})
    assert skipped == []
    probe = next(Probe.model_validate(d) for d in docs if d["probe_kind"] == "fan_out")
    versions = (
        "INSERT INTO version VALUES (1, 1, 0, 10, 0), (2, 1, 10, 20, 0), (3, 1, 20, NULL, 0),"
        " (4, 2, 0, NULL, 0)"
    )
    url = _sqlite(tmp_path / "db.sqlite", versions)
    (result,) = measure(url, [(probe.id, render(probe, "sqlite") or "")])
    # the third version of person 1 has two before it; the second has one; the firsts none
    assert result["measurement"] == {"max_fan_out": 2, "rows_read": 2, "repeated_rows": 1}


BANDS = (
    "visit.day >= version.valid_from AND (version.valid_to IS NULL OR visit.day < version.valid_to)"
)
# the forms that hold no equality with the source on one side and the target on the other
NO_EQUALITY = {
    "bands": BANDS,
    "an equality inside OR": (
        "(visit.person_id = version.person_id OR visit.kind = version.kind)"
        " AND visit.day >= version.valid_from"
    ),
    "an equality with both ends on one side": "visit.person_id = version.person_id + visit.kind",
    "a null-safe equality and a range": (
        "visit.person_id IS NOT DISTINCT FROM version.person_id AND visit.day >= version.valid_from"
    ),
}


def _most_per_row(url: str, join: str) -> int:
    """The most versions one visit meets under the join text, counted row by row."""
    with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
        (most,) = conn.execute(
            "SELECT MAX(n) FROM (SELECT COUNT(version.sk) AS n FROM visit"
            f" LEFT JOIN version ON {join} GROUP BY visit.id)"
        ).fetchone()
    return int(most)


def test_a_table_of_bands_is_counted_from_the_source(tmp_path: Path) -> None:
    _, skipped = _generate(BANDS)
    assert skipped == []
    url = _sqlite(tmp_path / "db.sqlite", VERSIONS, VISITS)
    # the days 5, 10, 25 and 50 each lie in a version; day 25 lies in all three
    # each of the five visits lies in more than one
    assert _fan_out(url, BANDS) == {"max_fan_out": 3, "rows_read": 4, "repeated_rows": 5}
    assert _most_per_row(url, BANDS) == 3


@pytest.mark.parametrize("form", sorted(NO_EQUALITY))
def test_a_join_with_no_equality_gets_the_probe_and_the_count_of_its_rows(
    form: str, tmp_path: Path
) -> None:
    join = NO_EQUALITY[form]
    probes, skipped = _generate(join)
    assert skipped == []
    assert "join-match-visit-to-version" in probes
    url = _sqlite(tmp_path / "db.sqlite", VERSIONS, VISITS)
    assert _fan_out(url, join)["max_fan_out"] == _most_per_row(url, join) > 1


@pytest.mark.parametrize("cardinality", ["many_to_many", "one_to_many", "unknown"])
def test_a_join_that_promises_no_single_row_gets_no_probe_and_no_line(cardinality: str) -> None:
    for join in (RANGE, BANDS):
        probes, skipped = _generate(join, cardinality=cardinality)
        assert skipped == []
        assert "fan-out-visit-to-version" not in probes


def test_an_expression_of_equalities_alone_is_counted_on_the_target_as_before() -> None:
    probes, skipped = _generate("visit.person_id = version.person_id AND version.kind = 0")
    assert skipped == []
    sql = render(probes["fan-out-visit-to-version"], "sqlite") or ""
    assert '"visit"' not in sql
    assert 'GROUP BY "t"."person_id"' in sql


@pytest.mark.parametrize(
    "rest", [" AND employment.industry_code >= areas.area_title", None], ids=["range", "bands"]
)
def test_fact_status_does_not_read_the_join_measured_on_its_join_match_alone(
    tmp_path: Path, rest: str | None
) -> None:
    from tests import test_status_measurement as layer_model
    from tests.gate.test_layers import _edit

    root = layer_model._model(tmp_path)
    equality = "join: employment.area_code = areas.area_code\n"
    by_range = (
        equality.rstrip() + rest + "\n"
        if rest is not None
        else "join: employment.industry_code >= areas.area_title\n"
    )
    _edit(root, equality, by_range, layer_model.ENTITY)
    layer_model._generate(root)
    join = ("join", "employment.in-area")
    match = {"source_rows": 5, "orphans_left": 0, "orphans_right": 0, "target_rows": 2}
    layer_model._intake(
        root, {"join-match-employment-in-area": match}, "representative", "2026-12-01"
    )
    assert layer_model._classes(root)[join] == "not run"
    two = {"fan-out-employment-in-area": {"max_fan_out": 2, "rows_read": 5}}
    layer_model._intake(root, two, "representative", "2026-12-02")
    assert layer_model._classes(root)[join] == "out of range"
    one = {"fan-out-employment-in-area": {"max_fan_out": 1, "rows_read": 5}}
    layer_model._intake(root, one, "representative", "2026-12-03")
    assert layer_model._classes(root)[join] == "measured"


UNTIL = (
    "visit.person_id = version.person_id AND visit.day >= version.valid_from"
    " AND (visit.until IS NULL OR visit.until > version.valid_from)"
)


def _open_ended(tmp_path: Path, join: str) -> dict[str, Any]:
    """Visits with an end day that may be empty, held against the versions of person 1."""
    entities = {
        "version": _entity("version", ["sk", "person_id", "valid_from", "valid_to", "kind"]),
        "visit": _entity("visit", ["id", "person_id", "day", "until"], join),
    }
    docs, skipped = generate(entities, {}, {"db": "sqlite"})
    assert skipped == []
    probe = next(Probe.model_validate(d) for d in docs if d["probe_kind"] == "fan_out")
    path = tmp_path / f"{uuid.uuid4().hex}.sqlite"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            "CREATE TABLE version (sk INTEGER, person_id INTEGER, valid_from INTEGER,"
            " valid_to INTEGER, kind INTEGER);"
            "CREATE TABLE visit (id INTEGER, person_id INTEGER, day INTEGER, until INTEGER);"
            "INSERT INTO version VALUES (1, 1, 0, 30, 0), (2, 1, 20, NULL, 0);"
            # visit 1 ends before the second version begins; visit 2 has no end day
            "INSERT INTO visit VALUES (1, 1, 25, 15), (2, 1, 25, NULL);"
        )
    (result,) = measure(f"sqlite:///{path}", [(probe.id, render(probe, "sqlite") or "")])
    return dict(result["measurement"])


def test_an_empty_source_field_the_join_gives_a_partner_is_counted(tmp_path: Path) -> None:
    # the join text itself says what an empty end day meets: visit 2 meets both versions
    assert _open_ended(tmp_path, UNTIL) == {"max_fan_out": 2, "rows_read": 2, "repeated_rows": 1}
    by_coalesce = (
        "visit.person_id = version.person_id AND visit.day >= version.valid_from"
        " AND COALESCE(visit.until, visit.day) > version.valid_from"
    )
    assert _open_ended(tmp_path, by_coalesce) == {
        "max_fan_out": 2,
        "rows_read": 2,
        "repeated_rows": 1,
    }
    # in a plain comparison an empty end day meets nothing, and its set reads no row
    plain = "visit.person_id = version.person_id AND visit.until > version.valid_from"
    assert _open_ended(tmp_path, plain) == {"max_fan_out": 1, "rows_read": 1, "repeated_rows": 0}


def test_a_self_reference_does_not_ask_the_source_row_for_the_target_field(
    tmp_path: Path,
) -> None:
    # NOT a <= b: only valid_from is read on the source row, so its empty valid_to is no bar
    entities = {
        "version": _entity(
            "version",
            ["sk", "person_id", "valid_from", "valid_to", "kind"],
            "version.person_id = version.person_id AND NOT version.valid_from <= version.valid_to",
            to="version",
        )
    }
    docs, skipped = generate(entities, {}, {"db": "sqlite"})
    assert skipped == []
    probe = next(Probe.model_validate(d) for d in docs if d["probe_kind"] == "fan_out")
    versions = "INSERT INTO version VALUES (1, 1, 0, 10, 0), (2, 1, 5, 8, 0), (3, 1, 20, NULL, 0)"
    url = _sqlite(tmp_path / "db.sqlite", versions)
    (result,) = measure(url, [(probe.id, render(probe, "sqlite") or "")])
    # version 3 begins after the end of both others; version 1 begins after no end
    assert result["measurement"] == {"max_fan_out": 2, "rows_read": 1, "repeated_rows": 1}
