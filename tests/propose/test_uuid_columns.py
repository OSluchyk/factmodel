"""``fact propose`` and UUID columns: a UUID is tried as a key and as a join column like text,
on every engine, and the columns left out for their type are listed under ``skipped_by_type``."""

import importlib.util
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from factmodel import propose, vocabulary
from factmodel.adapters.sql import SqlAdapter, measure
from factmodel.io.yaml_strict import load
from factmodel.model.types import EvidenceRecord, Snapshot, SnapshotField, SnapshotObject, Source
from tests.propose.test_low_in_target import Asked, _run
from tests.propose.test_propose import _candidates, _model, _propose

PG_DSN = os.environ.get("FACT_PG_DSN")
DAY = "2026-12-24"
META = {"environment": "local", "data_quality": "synthetic"}
PERSONS = 200

# visit.person_id uses the first twelve persons in the order of their identifiers: a column of
# numbers that did so would be low in its target (D-055). visit.person_code holds the same
# identifiers as text. person.guardian_id holds the first 100 persons and nulls, merged.old_id
# the first 199 persons, the last of them twice.
DDL = """
CREATE TABLE person (
  person_id {uuid} NOT NULL, guardian_id {uuid}, photo {bytes}, active BOOLEAN NOT NULL
);
CREATE TABLE visit (
  visit_id {uuid} NOT NULL, person_id {uuid} NOT NULL, person_code VARCHAR(36) NOT NULL,
  weight REAL
);
CREATE TABLE visit_line (visit_id {uuid} NOT NULL, line INTEGER NOT NULL);
CREATE TABLE merged (old_id {uuid} NOT NULL, rank INTEGER NOT NULL);
"""


def _id(kind: int, i: int) -> str:
    return str(uuid.UUID(int=(kind << 96) + i))


def _statements(engine: str) -> list[str]:
    types = {"uuid": "UUID", "bytes": "BYTEA" if engine == "postgres" else "BLOB"}
    persons = [
        f"('{_id(1, i)}', {'NULL' if i % 2 else repr(_id(1, i // 2))}, NULL, "
        f"{'true' if i % 3 else 'false'})"
        for i in range(1, PERSONS + 1)
    ]
    visits = [
        f"('{_id(2, i)}', '{_id(1, i % 12 + 1)}', '{_id(1, i % 12 + 1)}', 1.5)" for i in range(60)
    ]
    lines = [f"('{_id(2, i)}', {1000 + n})" for i in range(60) for n in range(2)]
    merged = [f"('{_id(1, min(i, 199))}', {5000 + i})" for i in range(1, PERSONS + 1)]
    return [
        *(part for part in DDL.format(**types).split(";") if part.strip()),
        f"INSERT INTO person VALUES {', '.join(persons)}",
        f"INSERT INTO visit VALUES {', '.join(visits)}",
        f"INSERT INTO visit_line VALUES {', '.join(lines)}",
        f"INSERT INTO merged VALUES {', '.join(merged)}",
    ]


@pytest.fixture(params=["sqlite", "duckdb", "postgres"])
def database(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[tuple[str, str]]:
    """An empty database of one engine: (engine, URL)."""
    name: str = request.param
    if name == "sqlite":
        yield name, f"sqlite:///{tmp_path / 'clinic.db'}"
    elif name == "duckdb":
        if importlib.util.find_spec("duckdb_engine") is None:
            pytest.skip("extra [duckdb] not installed")
        yield name, f"duckdb:///{tmp_path / 'clinic.duckdb'}"
    else:
        if PG_DSN is None:
            pytest.skip("needs FACT_PG_DSN")
        schema = f"uuid_{uuid.uuid4().hex[:8]}"
        url = f"{PG_DSN}?options=-csearch_path%3D{schema}"
        _run(url, [f'CREATE SCHEMA "{schema}"'])
        try:
            yield name, url
        finally:
            _run(url, [f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'])


def _snapshot(engine: str, url: str) -> Snapshot:
    source = Source.model_validate(
        {
            "kind": "source",
            "id": "clinic",
            "title": "Clinic",
            "source_kind": "warehouse",
            "access_mode": "agent_read",
            "adapter": "sql",
            "engine": engine,
            "location": url.rpartition("%3D")[2] if engine == "postgres" else "main",
            "dsn_env": "FACT_DSN_CLINIC",
        }
    )
    return SqlAdapter().reflect(source, url, DAY)


def _keys(snap: Snapshot, run: Any, engine: str) -> dict[str, Any]:
    session = propose.Session(run=run, dialect=engine)
    candidates, skipped = propose.propose_keys(snap, session)
    return propose.keys_document(snap, candidates, skipped, session, str(snap.pin), DAY, META, 2)


def _joins(snap: Snapshot, run: Any, engine: str, keys: dict[str, Any]) -> dict[str, Any]:
    session = propose.Session(run=run, dialect=engine)
    found = propose.keys_from_document(keys)
    candidates, skipped = propose.propose_joins(snap, session, keys=found)
    return propose.joins_document(
        snap, candidates, skipped, session, str(snap.pin), DAY, META, 0.999
    )


def _classes(snap: Snapshot) -> dict[str, tuple[str, str | None, bool]]:
    return {
        f"{o.name}.{f.name}": (f.type.upper(), f.type_class, bool(f.repeated))
        for o in snap.objects
        for f in o.fields
    }


def test_a_uuid_is_a_key_and_a_join_on_every_engine(database: tuple[str, str]) -> None:
    engine, url = database
    _run(url, _statements(engine))
    snap = _snapshot(engine, url)
    classes = _classes(snap)
    for name in ("person.person_id", "visit.visit_id", "visit.person_id", "merged.old_id"):
        assert classes[name] == ("UUID", "uuid", False), name
    asked = Asked(url)
    keys = _keys(snap, asked, engine)
    assert keys["skipped"] == []
    assert _candidates(keys) == {
        "merged": [["rank"]],
        "person": [["person_id"]],  # guardian_id holds nulls
        "visit": [["visit_id"]],
        "visit_line": [["visit_id", "line"]],
    }
    joins = _joins(snap, asked, engine, keys)
    assert joins["skipped"] == []  # no comparison failed
    assert [(c["join"], c["cardinality"], c["coverage"]) for c in joins["candidates"]] == [
        ("merged.old_id = person.person_id", "many_to_one", 0.995),
        ("visit.person_id = person.guardian_id", "many_to_one", 0.12),
        ("visit.person_id = person.person_id", "many_to_one", 0.06),
        ("visit_line.visit_id = visit.visit_id", "many_to_one", 1.0),
    ]
    repeats = [(r["from"], r["fields"], r["to"], r["reason"]) for r in joins["targets_that_repeat"]]
    assert repeats == [
        ("person", ["guardian_id"], "merged", "nearly_unique"),
        ("visit", ["person_id"], "merged", "nearly_unique"),
    ]
    for record in [*keys["records"], *joins["records"]]:
        EvidenceRecord.model_validate(record)
    # visit.person_id uses only the first persons, and is not judged by it: no query asks for
    # the smallest or the largest UUID (PostgreSQL 16 has neither)
    assert "low_in_target" not in joins
    assert not [q for q in asked.ids if q.startswith("range-")]
    # and a UUID is not compared with the same value kept as text
    assert not [q for q in asked.ids if q.startswith("inc-") and "person_code" in q]
    photo = "BYTEA" if engine == "postgres" else "BLOB"
    boolean = {"type_class": "boolean", "type": "BOOLEAN", "columns": ["person.active"]}
    binary = {"type_class": "binary", "type": photo, "columns": ["person.photo"]}
    real = {"type_class": "float", "type": classes["visit.weight"][0], "columns": ["visit.weight"]}
    assert keys["skipped_by_type"] == joins["skipped_by_type"] == [binary, boolean, real]


@pytest.mark.parametrize("database", ["duckdb", "postgres"], indirect=True)
def test_a_list_of_uuids_is_named_and_not_compared(database: tuple[str, str]) -> None:
    engine, url = database
    ids = ", ".join(f"('{_id(1, i)}')" for i in range(1, 6))
    lists = ", ".join(f"({i}, ARRAY['{_id(1, i)}'::UUID])" for i in range(1, 6))
    _run(
        url,
        [
            "CREATE TABLE person (person_id UUID NOT NULL)",
            "CREATE TABLE team (team INTEGER NOT NULL, members UUID[] NOT NULL)",
            f"INSERT INTO person VALUES {ids}",
            f"INSERT INTO team VALUES {lists}",
        ],
    )
    snap = _snapshot(engine, url)
    assert _classes(snap)["team.members"] == ("UUID", "uuid", True)
    asked = Asked(url)
    keys = _keys(snap, asked, engine)
    assert _candidates(keys) == {"person": [["person_id"]], "team": [["team"]]}
    joins = _joins(snap, asked, engine, keys)
    assert joins["skipped"] == [] and joins["candidates"] == []
    left_out = {"type_class": "uuid", "type": "UUID", "repeated": True, "columns": ["team.members"]}
    assert keys["skipped_by_type"] == joins["skipped_by_type"] == [left_out]


# --- SQLite, which has no such type ------------------------------------------------------------


def test_sqlite_compares_a_uuid_in_every_form_it_is_stored(tmp_path: Path) -> None:
    """A column declared ``UUID`` holds what was stored: text, or bytes. Every form is
    compared; two forms of one UUID are two values. A ``TEXT`` column is text, a ``BLOB``
    column is binary, and binary is never a key."""
    url = f"sqlite:///{tmp_path / 'clinic.db'}"
    tables = {"as_text": "UUID", "as_bytes": "UUID", "plain": "TEXT", "raw": "BLOB"}
    statements = [f"CREATE TABLE {t} (id {kind} NOT NULL)" for t, kind in tables.items()]
    statements += [f"CREATE TABLE {t}_ref (ref {kind})" for t, kind in tables.items()]
    for i in range(1, 6):
        text, data = f"'{_id(1, i)}'", f"X'{uuid.UUID(_id(1, i)).hex}'"
        for table in tables:
            value = text if table in ("as_text", "plain") else data
            statements += [f"INSERT INTO {t} VALUES ({value})" for t in (table, f"{table}_ref")]
    _run(url, statements)
    snap = _snapshot("sqlite", url)
    keys = _keys(snap, lambda q: measure(url, q), "sqlite")
    assert set(_candidates(keys)) == {f"{t}{r}" for t in list(tables)[:3] for r in ("", "_ref")}
    joins = _joins(snap, lambda q: measure(url, q), "sqlite", keys)
    assert [c["join"] for c in joins["candidates"]] == [
        "as_bytes.id = as_bytes_ref.ref",
        "as_bytes_ref.ref = as_bytes.id",
        "as_text.id = as_text_ref.ref",
        "as_text_ref.ref = as_text.id",
        "plain.id = plain_ref.ref",
        "plain_ref.ref = plain.id",
    ]
    assert joins["skipped"] == [
        "raw: no column of a key type class, or the query failed",
        "raw_ref: no column of a key type class, or the query failed",
    ]
    assert joins["skipped_by_type"] == [
        {"type_class": "binary", "type": "BLOB", "columns": ["raw.id", "raw_ref.ref"]}
    ]


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ("uuid", ("UUID", "uuid")),
        ("UUID(36)", ("UUID", "uuid")),
        ("uniqueidentifier", ("UNIQUEIDENTIFIER", "uuid")),
        ("NUMERIC(10, 2)", ("NUMERIC(10, 2)", "decimal")),
        ("INTEGER", ("INTEGER", "integer")),
        ("CHAR(36)", ("CHAR(36)", "text")),
    ],
)
def test_the_type_a_sqlite_file_declares(
    declared: str, expected: tuple[str, str], tmp_path: Path
) -> None:
    url = f"sqlite:///{tmp_path / 'one.db'}"
    _run(url, [f"CREATE TABLE t (c {declared})"])
    assert _classes(_snapshot("sqlite", url))["t.c"] == (*expected, False)


# --- the list, the line and the command --------------------------------------------------------


def _table(name: str, *fields: tuple[str, str, str], **every: Any) -> SnapshotObject:
    items = [
        {"name": n, "type": t, "type_class": c, "nullable": False, **every} for n, t, c in fields
    ]
    return SnapshotObject.model_validate({"name": name, "object_type": "table", "fields": items})


def test_every_type_class_is_measured_or_listed() -> None:
    """The safeguard for a class added later: no column is left out in silence."""
    for cls in vocabulary.load()["type_class"]:
        for repeated in (False, True):
            table = _table("t", ("c", "SOME TYPE", cls), repeated=repeated)
            measured = [name for name, _ in propose._candidate_fields(table)]
            listed = [c for t in propose.skipped_by_type([table]) for c in t.columns]
            assert (measured, listed) in ((["c"], []), ([], ["t.c"])), (cls, repeated)


def test_the_line_names_the_types_and_a_type_no_class_holds_by_its_name() -> None:
    tables = [
        _table("a", ("x", "INET", "other"), ("y", "MAP(VARCHAR, INTEGER)", "other")),
        _table("b", ("x", "DOUBLE", "float"), ("y", "FLOAT", "float"), ("z", "INT", "integer")),
        _table("c", ("x", "(unknown)", "other"), ("y", "INET", "other")),
        _table("d", ("x", "UUID", "uuid"), repeated=True),
    ]
    session = propose.Session(run=lambda _: [], dialect="duckdb")
    session.by_type = propose.skipped_by_type(tables)
    assert [(t.type_class, t.type, t.columns) for t in session.by_type] == [
        ("float", "DOUBLE", ("b.x",)),
        ("float", "FLOAT", ("b.y",)),
        ("other", "(unknown)", ("c.x",)),
        ("other", "INET", ("a.x", "c.y")),
        ("other", "MAP(VARCHAR, INTEGER)", ("a.y",)),
        ("uuid", "UUID", ("d.x",)),
    ]
    assert propose.type_line(session) == (
        "7 columns not measured because of the type, listed under skipped_by_type: "
        "INET 2, MAP 1, array of uuid 1, float 2, other 1"
    )
    session.by_type = session.by_type[:1]
    assert propose.type_line(session).startswith("1 column not measured because of the type,")


def test_a_field_inside_a_record_is_not_listed() -> None:
    table = _table("t", ("ok", "BOOLEAN", "boolean"), ("r", "STRUCT(a BOOLEAN)", "struct"))
    inner = {"name": "a", "path": "r.a", "type": "BOOLEAN", "type_class": "boolean"}
    nested = SnapshotField.model_validate({**inner, "nullable": True})
    table = table.model_copy(update={"fields": [*table.fields, nested]})
    found = [c for t in propose.skipped_by_type([table]) for c in t.columns]
    assert found == ["t.ok", "t.r"]


def test_the_commands_name_the_columns_they_left_out(tmp_path: Path, monkeypatch: Any) -> None:
    extra = "CREATE TABLE paid (paid_id INTEGER PRIMARY KEY, share REAL);"
    # a view is not searched, so no column of it is listed
    extra += "CREATE VIEW weights AS SELECT i_weight FROM item;"
    root = _model(tmp_path, monkeypatch, extra)
    (snapshot,) = (root / "sources" / "snapshots").glob("*.yaml")
    assert "weights" in [o["name"] for o in load(snapshot).data["objects"]]
    line = "  {} not measured because of the type, listed under skipped_by_type: float {}"
    keys, joins = _propose(root, "keys"), _propose(root, "joins")
    assert keys.exit_code == joins.exit_code == 0, keys.output + joins.output
    # `keys` searches no table that declares its key, so it lists no column of one
    assert line.format("1 column", 1) in keys.output.splitlines()
    assert line.format("2 columns", 2) in joins.output.splitlines()
    drafts = root / "drafts" / "shop"
    items = [{"type_class": "float", "type": "REAL", "columns": ["item.i_weight"]}]
    assert load(drafts / "keys.yaml").data["skipped_by_type"] == items
    items[0]["columns"] = ["item.i_weight", "paid.share"]
    assert load(drafts / "joins.yaml").data["skipped_by_type"] == items


def test_no_list_and_no_line_when_every_column_was_measured(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch, "DROP TABLE item")
    for command in ("keys", "joins"):
        done = _propose(root, command)
        assert done.exit_code == 0, done.output
        assert "skipped_by_type" not in done.output
        assert "skipped_by_type" not in load(root / "drafts" / "shop" / f"{command}.yaml").data
