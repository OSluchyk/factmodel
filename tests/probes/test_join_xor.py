"""A PostgreSQL join probe tests the entire XOR and still requires a matching key."""

from collections.abc import Iterator

import psycopg
import pytest

from factmodel import vocabulary
from factmodel.model.types import Entity, Probe
from factmodel.probes import fingerprint, generate, render
from tests.adapters.helpers import PG_DSN
from tests.probes.test_negated_part_before_a_comparison import FIELDS, _entity

KEY = "item.id = target.id"
X = "XOR(item.flag, item.off)"
N = "item.j NOT IN (0, 1)"
MIXED = f"item.off = XOR(item.flag, {N} >= item.flag OR {N}) < item.flag"


def _probes(join: str, dialect: str = "postgres") -> dict[str, Probe]:
    entities = {
        "item": _entity("item", FIELDS, join, None),
        "target": _entity("target", FIELDS, None, None),
    }
    docs, _ = generate(entities, {}, {"db": dialect})
    return {d["probe_kind"]: Probe.model_validate(d) for d in docs}


@pytest.fixture
def db() -> Iterator[psycopg.Connection]:
    if not PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    with psycopg.connect(PG_DSN) as conn:
        for table in ("item", "target"):
            conn.execute(f"CREATE TEMP TABLE {table}(id int, flag bool, off bool, j int)")
        yield conn


def _check(db: psycopg.Connection, probe: Probe, expected: tuple[int, ...]) -> None:
    assert db.execute(probe.sql).fetchone() == expected
    rendered = render(probe, "postgres")
    assert rendered is not None
    assert db.execute(rendered).fetchone() == expected


@pytest.mark.parametrize("side", ["item", "target"])
@pytest.mark.parametrize("op", ["=", "!=", "<", "<=", ">", ">="])
@pytest.mark.parametrize("left", [True, False])
def test_comparison(db: psycopg.Connection, side: str, op: str, left: bool) -> None:
    db.execute("INSERT INTO item VALUES (1,true,false,5),(2,false,false,0),(3,NULL,true,5)")
    db.execute("INSERT INTO target VALUES (2,true,true,5),(4,false,true,0),(5,true,NULL,5)")
    f = f"{X} {op} FALSE" if left else f"item.off {op} {X}"
    f = f.replace("item.", side + ".")
    probes = _probes(f"({f}) AND {KEY}")
    # All keys are unique and only id 2 can match. NULL never passes either filter.
    test = f"(flag <> off) {op} FALSE" if left else f"off {op} (flag <> off)"
    n, matched = db.execute(
        f"SELECT count(*), count(*) FILTER (WHERE id = 2) FROM {side} WHERE {test}"
    ).fetchone()
    s, t = (n, 3) if side == "item" else (3, n)
    _check(db, probes["join_match"], (s, s - matched, t - matched, t))
    _check(db, probes["fan_out"], (int(t > 0), t))


@pytest.mark.parametrize(
    ("condition", "counts", "digest"),
    [
        (X, (1, 1, 1, 1), None),
        (f"{X} = FALSE", (0, 0, 1, 1), None),
        (MIXED, (0, 0, 1, 1), None),
        (MIXED.replace(N, f"({N})"), (0, 0, 1, 1), None),
        (f"({X})", (1, 1, 1, 1), "7eeeeff03277"),
        (f"({X}) = FALSE", (0, 0, 1, 1), "9ec87ebb497c"),
        (f"{N} < item.off", (0, 0, 1, 1), "93009b63d291"),
    ],
)
def test_different_keys(
    db: psycopg.Connection, condition: str, counts: tuple[int, ...], digest: str | None
) -> None:
    db.execute("INSERT INTO item VALUES (1,true,false,5)")
    db.execute("INSERT INTO target VALUES (2,true,false,5)")
    probes = _probes(f"{KEY} AND {condition}")
    _check(db, probes["join_match"], counts)
    _check(db, probes["fan_out"], (1, 1))
    if digest:
        assert fingerprint(probes["join_match"]).startswith("sha256:" + digest)
    assert fingerprint(probes["fan_out"]).startswith("sha256:7081e97cc23f")


@pytest.mark.parametrize(
    ("condition", "match", "fan"),
    [
        (X, (2, 1, 1, 3), (2, 2)),
        (f"{X} = TRUE", (2, 1, 1, 3), (2, 2)),
        (MIXED, (2, 1, 0, 1), (1, 1)),
    ],
)
def test_target(
    db: psycopg.Connection, condition: str, match: tuple[int, ...], fan: tuple[int, ...]
) -> None:
    db.execute("INSERT INTO item(id) VALUES (1),(2)")
    db.execute(
        "INSERT INTO target VALUES "
        "(1,false,true,5),(1,true,false,5),(1,false,false,5),(NULL,false,true,5)"
    )
    probes = _probes(f"{KEY} AND {condition.replace('item.', 'target.')}")
    _check(db, probes["join_match"], match)
    _check(db, probes["fan_out"], fan)


def test_equality_shortcut_still_skips() -> None:
    assert "join_match" not in _probes(f"{KEY} AND item.off = XOR(item.flag,item.off)")


@pytest.mark.parametrize(
    ("dialect", "condition", "digest"),
    [
        ("sqlite", f"{X} = FALSE", "4f691ebbc3fc"),
        ("duckdb", f"{X} = FALSE", "f95fbb4503f0"),
        ("postgres", "XOR(item.flag,item.off,item.flag) = FALSE", "f95fbb4503f0"),
        ("postgres", "XOR(item.flag,target.off) = FALSE", "389d3a2d0548"),
        ("postgres", f"{X} = FALSE AND item.off", "ffb09eaf4c6d"),
        ("postgres", "XOR(item.flag, NOT item.off) = FALSE", "b38f5321e967"),
        ("postgres", MIXED.replace("(0, 1)", "(0, 2)"), "0131b3bcdc48"),
    ],
)
def test_other_joins_keep_their_sql(dialect: str, condition: str, digest: str) -> None:
    probe = _probes(f"{KEY} AND {condition}", dialect)["join_match"]
    assert fingerprint(probe).startswith("sha256:" + digest)


def test_the_dialect_map_selects_the_grouping(monkeypatch: pytest.MonkeyPatch) -> None:
    join = f"{KEY} AND {X} = FALSE"
    before = _probes(join)["join_match"]
    monkeypatch.setitem(vocabulary.load_maps()["dialect_group_join_xor"], "postgres", False)
    neutral = _probes(join)["join_match"]
    assert neutral.sql != before.sql
    assert fingerprint(neutral) != fingerprint(before)


@pytest.mark.parametrize("cardinality", ["many_to_one", "one_to_many"])
def test_a_declared_repeat_bound_keeps_the_original_query(cardinality: str) -> None:
    item = _entity("item", FIELDS, f"{KEY} AND {X} = FALSE", None).model_dump(by_alias=True)
    item["relationships"][0].update(
        cardinality=cardinality, expected={"repeated_rows": 1, "reason": "known repeat"}
    )
    entities = {
        "item": Entity.model_validate(item),
        "target": _entity("target", FIELDS, None, None),
    }
    docs, skipped = generate(entities, {}, {"db": "postgres"})
    match = next(d for d in docs if d["probe_kind"] == "join_match")
    assert fingerprint(Probe.model_validate(match)).startswith("sha256:f95fbb4503f0")
    assert bool(skipped) == (cardinality == "one_to_many")


@pytest.mark.parametrize(
    ("join", "digest"),
    [
        (f"item.* = target.* AND {X} = FALSE", "4441b2291bba"),
        (f"{KEY} AND XOR(item.flag, item.*) = FALSE", "43e244f66eb3"),
        (f"{KEY} AND {X} = item.*", "e05f6279c66a"),
    ],
)
def test_a_whole_row_is_not_a_column(join: str, digest: str) -> None:
    assert fingerprint(_probes(join)["join_match"]).startswith("sha256:" + digest)


def test_a_quoted_star_is_a_column(db: psycopg.Connection) -> None:
    db.execute('ALTER TABLE item ADD COLUMN "*" boolean')
    db.execute('INSERT INTO item (id, flag, "*") VALUES (1, true, false)')
    db.execute("INSERT INTO target(id) VALUES (2)")
    probe = _probes(f'{KEY} AND XOR(item.flag, item."*") = FALSE')["join_match"]
    _check(db, probe, (0, 0, 1, 1))
