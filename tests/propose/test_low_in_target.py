"""``fact propose joins`` and a column that uses only the low end of a target key (D-055): the
inclusion is listed under ``low_in_target`` with its counts and is not a candidate."""

import importlib.util
import os
import re
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import sqlglot
from sqlalchemy import create_engine
from sqlglot import exp

from factmodel import propose
from factmodel.adapters.sql import SqlAdapter, measure
from factmodel.io.yaml_strict import load
from factmodel.model.types import Snapshot, Source
from tests.propose.test_propose import _model, _propose

PG_DSN = os.environ.get("FACT_PG_DSN")
DAY = "2026-12-24"
THINGS = 200

# thing: five columns that number its 200 rows, and t_opt, which numbers the first 150 only.
# happening: a month, a real reference to thing, a reference to its last rows, and the first
# twelve days, amounts, moments and codes. log: 1..200 with 200 twice, so it repeats a little.
# The tables s and t and their columns carry the aliases of the query and its result names.
DDL = """
CREATE TABLE thing (
  t_id INTEGER NOT NULL, t_opt INTEGER, t_day DATE NOT NULL, t_amount DECIMAL(10, 2) NOT NULL,
  t_at TIMESTAMP NOT NULL, t_code VARCHAR(10) NOT NULL
);
CREATE TABLE happening (
  h_month INTEGER, h_thing INTEGER NOT NULL, h_last INTEGER NOT NULL, h_day DATE NOT NULL,
  h_amount DECIMAL(10, 2) NOT NULL, h_at TIMESTAMP NOT NULL, h_code VARCHAR(10) NOT NULL
);
CREATE TABLE log (l_id INTEGER NOT NULL);
CREATE TABLE t (s BIGINT NOT NULL, above VARCHAR(10) NOT NULL);
CREATE TABLE s (t BIGINT NOT NULL, below BIGINT NOT NULL);
"""


def _day(i: int) -> str:
    return f"2025-{(i - 1) // 28 + 1:02d}-{(i - 1) % 28 + 1:02d}"


def _statements() -> list[str]:
    things = [
        f"({i}, {i if i <= 150 else 'NULL'}, '{_day(i)}', {i}.50, '{_day(i)} 08:00:00', 'k{i:03d}')"
        for i in range(1, THINGS + 1)
    ]
    happenings = []
    for i in range(1, 121):
        m = (i - 1) % 12 + 1
        month = "NULL" if i > 108 else str(m)
        happenings.append(
            f"({month}, {(i % 50) * 4 + 4}, {181 + i % 20}, '{_day(m)}', {m}.50, "
            f"'{_day(m)} 08:00:00', 'k{m:03d}')"
        )
    log = [f"({i})" for i in [*range(1, THINGS + 1), THINGS]]
    big = [f"({i}, 'b{i:03d}')" for i in range(1, 101)]
    small = [f"({i % 5 + 1}, 7)" for i in range(20)]
    return [
        *(part for part in DDL.split(";") if part.strip()),
        f"INSERT INTO thing VALUES {', '.join(things)}",
        f"INSERT INTO happening VALUES {', '.join(happenings)}",
        f"INSERT INTO log VALUES {', '.join(log)}",
        f"INSERT INTO t VALUES {', '.join(big)}",
        f"INSERT INTO s VALUES {', '.join(small)}",
    ]


def _run(url: str, statements: list[str]) -> None:
    engine = create_engine(url)
    with engine.begin() as conn:
        for statement in statements:
            conn.exec_driver_sql(statement)
    engine.dispose()


def _build(url: str, schema: str | None = None) -> None:
    _run(url, [f'CREATE SCHEMA "{schema}"'] * bool(schema) + _statements())


@pytest.fixture(params=["sqlite", "duckdb", "postgres"])
def database(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[tuple[str, str]]:
    """The tables above on one engine: (engine, URL)."""
    name: str = request.param
    schema = None
    if name == "sqlite":
        url = f"sqlite:///{tmp_path / 'things.db'}"
    elif name == "duckdb":
        if importlib.util.find_spec("duckdb_engine") is None:
            pytest.skip("extra [duckdb] not installed")
        url = f"duckdb:///{tmp_path / 'things.duckdb'}"
    else:
        if PG_DSN is None:
            pytest.skip("needs FACT_PG_DSN")
        schema = f"low_{uuid.uuid4().hex[:8]}"
        url = f"{PG_DSN}?options=-csearch_path%3D{schema}"
    try:
        _build(url, schema)
        yield name, url
    finally:
        if schema:
            _run(url, [f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'])


def _snapshot(engine: str, url: str) -> Snapshot:
    schema = url.rpartition("%3D")[2] if engine == "postgres" else "main"
    source = Source.model_validate(
        {
            "kind": "source",
            "id": "things",
            "title": "Things",
            "source_kind": "warehouse",
            "access_mode": "agent_read",
            "adapter": "sql",
            "engine": engine,
            "location": schema,
            "dsn_env": "FACT_DSN_THINGS",
        }
    )
    return SqlAdapter().reflect(source, url, DAY)


class Asked:
    """Runs the queries, remembers their ids and answers an error for the ids it refuses."""

    def __init__(self, url: str, refused: Callable[[str], bool] = lambda _: False) -> None:
        self.url, self.refused = url, refused
        self.ids: list[str] = []

    def __call__(self, queries: list[tuple[str, str]]) -> list[dict[str, Any]]:
        self.ids += [q for q, _ in queries]
        if any(self.refused(q) for q, _ in queries):
            return [{"probe": q, "error": "QUERY FAILED"} for q, _ in queries]
        return measure(self.url, queries)


def _joins(
    database: tuple[str, str], refused: Callable[[str], bool] = lambda _: False
) -> tuple[dict[str, Any], Asked, propose.Session]:
    engine, url = database
    snap = _snapshot(engine, url)
    asked = Asked(url, refused)
    session = propose.Session(run=asked, dialect=engine)
    keys = {"thing": [["t_id", "t_code"]]}
    candidates, skipped = propose.propose_joins(snap, session, keys=keys)
    meta = {"environment": "local", "data_quality": "synthetic"}
    doc = propose.joins_document(snap, candidates, skipped, session, snap.pin, DAY, meta, 0.999)
    return doc, asked, session


def _entry(join: str, *counts: int) -> dict[str, Any]:
    names = ("source_distinct", "included", "target_distinct", "target_below", "target_above")
    return {"join": join, **dict(zip(names, counts, strict=True))}


LOW = [
    _entry("happening.h_amount = thing.t_amount", 12, 12, 200, 0, 188),
    _entry("happening.h_at = thing.t_at", 12, 12, 200, 0, 188),
    _entry("happening.h_day = thing.t_day", 12, 12, 200, 0, 188),
    # the target that the column covers best comes first; a null of t_opt is not a value
    _entry("happening.h_month = t.s", 12, 12, 100, 0, 88),
    _entry("happening.h_month = thing.t_opt", 12, 12, 150, 0, 138),
    _entry("happening.h_month = thing.t_id", 12, 12, 200, 0, 188),
    _entry("s.t = t.s", 5, 5, 100, 0, 95),
    _entry("s.t = thing.t_opt", 5, 5, 150, 0, 145),
    _entry("s.t = thing.t_id", 5, 5, 200, 0, 195),
    _entry("t.s = thing.t_id", 100, 100, 200, 0, 100),  # exactly half of the target above
]


def test_the_three_engines_set_the_same_inclusions_apart(database: tuple[str, str]) -> None:
    doc, asked, _ = _joins(database)
    assert doc["skipped"] == []
    assert doc["low_in_target"] == LOW
    assert [c["join"] for c in doc["candidates"]] == [
        "happening.h_code = thing.t_code",  # the first twelve codes: text is not judged
        "happening.h_last = thing.t_id",  # the last twenty rows
        "happening.h_month = thing.t_id AND happening.h_code = thing.t_code",
        "happening.h_thing = thing.t_id",  # every fourth row, up to the last
        "log.l_id = thing.t_id",
        "s.below = t.s",  # one value, 7: six values of the key lie below it
        "s.below = thing.t_opt",
        "s.below = thing.t_id",
        "t.s = thing.t_opt",
    ]
    # a target that repeats is not judged, whatever part of it the column uses
    repeats = {r["fields"][0] for r in doc["targets_that_repeat"]}
    assert repeats == {"h_month", "h_thing", "h_last", "t", "below", "s", "t_id", "t_opt"}
    # one query for each inclusion the counts leave open, and none for the others
    judged = [
        *(e["join"] for e in LOW),
        "happening.h_thing = thing.t_id",
        "happening.h_last = thing.t_id",
        "s.below = t.s",
        "s.below = thing.t_opt",
        "s.below = thing.t_id",
    ]
    sent = sorted(q for q in asked.ids if q.startswith("range-"))
    assert sent == sorted("range-" + re.sub(r" = |\.", "-", join) for join in judged)


def test_an_inclusion_whose_range_was_not_measured_stays_a_candidate(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'things.db'}"
    _build(url)
    failed = "range-happening-h_month-thing-t_id"
    doc, _, session = _joins(("sqlite", url), lambda q: q == failed)
    assert doc["skipped"] == [f"query failed: {failed}"] and session.failed == [failed]
    assert "happening.h_month = thing.t_id" in {c["join"] for c in doc["candidates"]}
    assert doc["low_in_target"] == [e for e in LOW if e["join"] != "happening.h_month = thing.t_id"]


# --- the bounds, the type classes and the queries ----------------------------------------------


def _candidate(included: int, target_distinct: int, **other: Any) -> propose.JoinCandidate:
    values: dict[str, Any] = {
        "source": "a",
        "source_fields": ("x",),
        "target": "b",
        "target_fields": ("y",),
        "source_distinct": included,
        "included": included,
        "target_distinct": target_distinct,
        "source_unique": False,
    }
    return propose.JoinCandidate(**{**values, **other})


def _judge(
    included: int, total: int, below: int, above: int, type_class: str = "integer"
) -> tuple[bool, int]:
    """(low in its target, queries sent) for an inclusion with these counts."""
    answer = [{"probe": "q", "measurement": {"below": below, "above": above}}]
    session = propose.Session(run=lambda _: answer, dialect="duckdb")
    found = propose.low_in_target(session, _candidate(included, total), type_class)
    return found is not None, session.queries


@pytest.mark.parametrize(
    ("included", "total", "below", "above", "low"),
    [
        (12, 200, 2, 100, True),  # both bounds hold their own value
        (12, 200, 3, 100, False),
        (12, 200, 2, 99, False),
        (12, 201, 2, 101, True),  # 100.5 of 201: a share, not a rounded count
        (12, 201, 2, 100, False),
        (12, 201, 3, 189, False),
        (1, 99, 0, 98, True),  # 1% of 99 is less than one value: the source starts at the first
        (1, 99, 1, 97, False),
        (1, 2, 0, 1, True),
    ],
)
def test_the_bounds_are_exact(included: int, total: int, below: int, above: int, low: bool) -> None:
    assert _judge(included, total, below, above) == (low, 1)


def test_no_query_where_the_source_holds_more_than_half_of_the_target() -> None:
    assert _judge(100, 200, 0, 100) == (True, 1)
    assert _judge(101, 200, 0, 99) == (False, 0)
    assert _judge(2, 3, 0, 1) == (False, 0)
    assert _judge(1, 1, 0, 0) == (False, 0)


def test_only_the_listed_type_classes_are_judged() -> None:
    for judged in ("integer", "decimal", "date", "time", "timestamp"):
        assert _judge(12, 200, 0, 188, judged) == (True, 1), judged
    # a class the key vocabulary may get later costs no query and changes no list
    for other in ("text", "uuid", "float", "other"):
        assert _judge(12, 200, 0, 188, other) == (False, 0), other


DIALECTS = ("sqlite", "duckdb", "postgres", "bigquery", "snowflake", "databricks", "redshift")
DIALECTS += ("tsql", "mysql", "oracle", "trino")


@pytest.mark.parametrize("dialect", DIALECTS)
def test_the_range_query_returns_two_counts_in_every_dialect(dialect: str) -> None:
    query = propose.outside_range("a b", "x", "c", "y")
    sql = query.sql(dialect=dialect, identify=True)
    read = sqlglot.parse_one(sql, read=dialect)
    assert isinstance(read, exp.Select)
    assert [e.alias.lower() for e in read.selects] == ["below", "above"]
    counts = [e.unalias() for e in read.selects]
    assert all(isinstance(c, exp.Subquery) for c in counts)
    assert [type(c.this.selects[0]) for c in counts] == [exp.Count, exp.Count]
    # the smallest and the largest value are compared where they are, and never returned
    ends = [end.find_ancestor(exp.Where) for end in read.find_all(exp.Min, exp.Max)]
    assert len(ends) == 2 and None not in ends


# --- the file and the terminal -----------------------------------------------------------------


def test_candidates_are_read_by_source_column_then_by_coverage(tmp_path: Path) -> None:
    def at(source: str, x: str, target: str, total: int) -> propose.JoinCandidate:
        return _candidate(
            10, total, source=source, source_fields=(x,), target=target, target_fields=("id",)
        )

    found = [
        at("a", "x", "wide", 1000),
        at("b", "x", "exact", 10),
        at("a", "x", "same_as_near", 20),
        at("a", "y", "wide", 1000),
        at("a", "x", "near", 20),
        # equal in the six decimals of the coverage: the smaller target comes first
        at("a", "z", "a_larger", 100_000_010),
        at("a", "z", "z_smaller", 100_000_000),
    ]
    engine_url = f"sqlite:///{tmp_path / 'things.db'}"
    _build(engine_url)
    snap = _snapshot("sqlite", engine_url)
    session = propose.Session(run=lambda _: [], dialect="sqlite")
    meta = {"environment": "local", "data_quality": "synthetic"}
    doc = propose.joins_document(snap, found, [], session, "p", DAY, meta, 0.999)
    assert [c["join"] for c in doc["candidates"]] == [
        "a.x = near.id",
        "a.x = same_as_near.id",
        "a.x = wide.id",
        "a.y = wide.id",
        "a.z = z_smaller.id",
        "a.z = a_larger.id",
        "b.x = exact.id",
    ]
    assert [c["coverage"] for c in doc["candidates"][:3]] == [0.5, 0.5, 0.01]
    assert [r["evidence"] for r in doc["candidates"]] == [[r["id"]] for r in doc["records"]]
    assert "low_in_target" not in doc  # absent when nothing is low in its target


def test_the_command_lists_the_inclusion_apart_and_says_so(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch)
    done = _propose(root, "joins")
    assert done.exit_code == 0, done.output
    lines = done.output.splitlines()
    assert lines[0].startswith("5 tables, 8 join candidates, ")
    assert lines[1] == (
        "  1 inclusion uses only the low end of the target key, listed under low_in_target, "
        "not proposed"
    )
    path = root / "drafts" / "shop" / "joins.yaml"
    doc = load(path).data
    join = "item.i_seq = shipment.s_box"  # 1..4 among the boxes 1..4, 11..14, up to 41..44
    assert doc["low_in_target"] == [_entry(join, 4, 4, 20, 0, 16)]
    assert join not in {c["join"] for c in doc["candidates"]}
    assert not [r for r in doc["records"] if r["id"].endswith("item-i-seq-shipment-s-box")]
    before = path.read_text(encoding="utf-8")
    again = _propose(root, "joins")
    assert again.exit_code == 0 and "unchanged" in again.output
    assert path.read_text(encoding="utf-8") == before


def test_a_file_without_such_an_inclusion_has_no_list(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch, "UPDATE shipment SET s_box = s_box + 100")
    done = _propose(root, "joins")
    assert done.exit_code == 0, done.output
    assert "low_in_target" not in done.output
    assert "low_in_target" not in load(root / "drafts" / "shop" / "joins.yaml").data
