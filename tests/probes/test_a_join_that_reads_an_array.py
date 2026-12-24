"""A join that asks with a function whether an array holds a value (D-057) is measured: its probes
run on the engines that keep arrays, and their counts are known by construction."""

import importlib.util
import uuid
from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters.sql import measure
from factmodel.model.types import Entity, Probe
from factmodel.probes import generate, render
from tests.adapters.helpers import PG_DSN, needs_pg

ROWS = [
    "CREATE TABLE event (id INTEGER NOT NULL PRIMARY KEY, tags INTEGER[])",
    "CREATE TABLE label (id INTEGER NOT NULL PRIMARY KEY)",
    "INSERT INTO label VALUES (1), (2), (3)",
    # events 1 and 3 hold the same two labels; 2 holds none that exists, 4 none, 5 no array
    "INSERT INTO event VALUES (1, ARRAY[1, 2]), (2, ARRAY[9]), (3, ARRAY[1, 2]),"
    " (4, CAST(ARRAY[] AS INTEGER[])), (5, NULL)",
]
JOIN = "ARRAY_CONTAINS(event.tags, label.id)"
JOIN_MATCH = {"source_rows": 4, "orphans_left": 2, "target_rows": 3, "orphans_right": 1}
FAN_OUT = {"max_fan_out": 2, "rows_read": 1, "repeated_rows": 2}


def _entity(eid: str, fields: list[dict[str, Any]], **more: Any) -> Entity:
    doc: dict[str, Any] = {
        "kind": "entity",
        "id": eid,
        "physical_name": eid,
        "source": "db",
        "grain": f"one row per {eid}",
        "class": "data",
        "status": "draft",
        "keys": {"primary": ["id"]},
        "evidence": ["ev-catalog"],
        "fields": [
            {"name": "id", "type": "INTEGER", "nullable": False, "meaning": "Identifier."},
            *fields,
        ],
    }
    return Entity.model_validate(doc | more)


TAGS = {
    "name": "tags",
    "type": "INTEGER",
    "nullable": True,
    "repeated": True,
    "meaning": "The labels of the event.",
}
WEARS = {
    "key": "wears",
    "to": "label",
    "join": JOIN,
    "meaning": "The labels the event wears.",
    "mechanism": "inferred_join",
    "cardinality": "many_to_one",
    "evidence": ["ev-catalog"],
}


def _measured(url: str, dialect: str) -> dict[str, dict[str, Any]]:
    entities = {
        "event": _entity("event", [TAGS], relationships=[WEARS]),
        "label": _entity("label", []),
    }
    docs, skipped = generate(entities, {}, {"db": dialect})
    assert skipped == []
    out = {}
    for doc in docs:
        if doc["fact"] == "event.wears":
            probe = Probe.model_validate(doc)
            (result,) = measure(url, [(probe.id, render(probe, dialect) or "")])
            out[doc["probe_kind"]] = dict(result["measurement"])
    return out


def test_the_probes_of_such_a_join_count_right_on_duckdb(tmp_path: Path) -> None:
    if importlib.util.find_spec("duckdb_engine") is None:
        pytest.skip("extra [duckdb] not installed")
    import duckdb

    conn = duckdb.connect(str(tmp_path / "db.duckdb"))
    try:
        for statement in ROWS:
            conn.execute(statement)
    finally:
        conn.close()
    found = _measured(f"duckdb:///{tmp_path / 'db.duckdb'}", "duckdb")
    assert found == {"join_match": JOIN_MATCH, "fan_out": FAN_OUT}


@needs_pg
def test_the_probes_of_such_a_join_count_right_on_postgres() -> None:
    from sqlalchemy import create_engine, text

    assert PG_DSN is not None
    schema = f"l_{uuid.uuid4().hex[:8]}"
    engine = create_engine(PG_DSN)
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        conn.execute(text(f'SET search_path TO "{schema}"'))
        for statement in ROWS:
            conn.execute(text(statement))
    try:
        found = _measured(f"{PG_DSN}?options=-csearch_path%3D{schema}", "postgres")
        assert found == {"join_match": JOIN_MATCH, "fan_out": FAN_OUT}
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()
