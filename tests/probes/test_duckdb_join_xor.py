"""A DuckDB join probe tests the entire XOR and still requires every key to match."""

from collections.abc import Iterator

import duckdb
import pytest

from factmodel.model.types import Probe
from factmodel.probes import fingerprint, render
from tests.probes.test_join_xor import KEY, MIXED, N, X, _probes

ONE = "(1,true,false,5)", "(2,true,false,5)"
MANY = (
    "(1,NULL,false,5),(2,true,NULL,0),(3,true,false,0),(4,false,true,5),(5,false,false,5),"
    "(6,true,true,5),(NULL,true,false,5)",
    "(1,false,NULL,0),(2,NULL,true,5),(3,false,true,5),(3,true,false,0),(6,true,true,0),"
    "(7,false,false,5),(NULL,false,true,5),(NULL,true,true,5)",
)
WHOLE = "(item.flag <> item.off)"
INNER = f"(item.flag <> ((({N}) >= item.flag) OR ({N})))"
COMPARED = [
    (left.format(x=X), left.format(x=WHOLE))
    for op in ("=", "<>", "!=", "<", "<=", ">", ">=")
    for left in (f"{{x}} {op} FALSE", f"TRUE {op} {{x}}", f"item.off {op} {{x}}")
]


@pytest.fixture
def db() -> Iterator[duckdb.DuckDBPyConnection]:
    with duckdb.connect(":memory:") as conn:
        for table in ("item", "target"):
            conn.execute(f"CREATE TABLE {table}(id INTEGER, flag BOOLEAN, off BOOLEAN, j INTEGER)")
        yield conn


def _load(db: duckdb.DuckDBPyConnection, item: str, target: str) -> None:
    db.execute(f"INSERT INTO item VALUES {item}")
    db.execute(f"INSERT INTO target VALUES {target}")


def _check(db: duckdb.DuckDBPyConnection, probe: Probe, expected: tuple[int, ...]) -> None:
    rendered = render(probe, "duckdb")
    assert rendered is not None
    assert [db.execute(sql).fetchone() for sql in (probe.sql, rendered)] == [expected] * 2


def _counts(db: duckdb.DuckDBPyConnection, side: str, test: str) -> tuple[int, ...]:
    """Filter each end on its own, then match the keys."""
    source, target = (test, "TRUE") if side == "item" else ("TRUE", test)
    row = db.execute(f"""
        WITH s AS (SELECT id FROM item WHERE id IS NOT NULL AND ({source})),
             t AS (SELECT id FROM target WHERE ({target})),
             g AS (SELECT count(*) AS n FROM t WHERE id IS NOT NULL GROUP BY id)
        SELECT (SELECT count(*) FROM s), (SELECT count(*) FROM s ANTI JOIN t USING (id)),
               (SELECT count(*) FROM t ANTI JOIN s USING (id)), (SELECT count(*) FROM t),
               (SELECT coalesce(max(n), 0) FROM g), (SELECT coalesce(sum(n), 0)::INT FROM g)
    """).fetchone()
    assert row is not None
    return row


@pytest.mark.parametrize("side", ["item", "target"])
@pytest.mark.parametrize("rows", [ONE, MANY], ids=["one", "many"])
@pytest.mark.parametrize(
    ("condition", "test"),
    [*COMPARED, (X, WHOLE), (MIXED, f"item.off = ({INNER} < item.flag)")],
)
def test_filter_on_one_end(
    db: duckdb.DuckDBPyConnection, side: str, rows: tuple[str, str], condition: str, test: str
) -> None:
    _load(db, *rows)
    condition, test = (text.replace("item.", f"{side}.") for text in (condition, test))
    expected = _counts(db, side, test)
    for join in (f"{KEY} AND {condition}", f"({condition}) AND {KEY}"):
        probes = _probes(join, "duckdb")
        _check(db, probes["join_match"], expected[:4])
        _check(db, probes["fan_out"], expected[4:])


@pytest.mark.parametrize(
    ("condition", "counts", "digest"),
    [
        (f"{X} = FALSE", (0, 0, 1, 1), None),
        (X, (1, 1, 1, 1), None),
        (MIXED, (0, 0, 1, 1), None),
        (f"({X}) = FALSE", (0, 0, 1, 1), "9ec87ebb497c"),
        (f"({X})", (1, 1, 1, 1), "7eeeeff03277"),
        ("item.flag <> item.off", (1, 1, 1, 1), "74a91ebdc46e"),
        (f"{N} < item.off", (0, 0, 1, 1), "93009b63d291"),
    ],
)
def test_different_keys(
    db: duckdb.DuckDBPyConnection, condition: str, counts: tuple[int, ...], digest: str | None
) -> None:
    _load(db, *ONE)
    probes = _probes(f"{KEY} AND {condition}", "duckdb")
    _check(db, probes["join_match"], counts)
    _check(db, probes["fan_out"], (1, 1))
    if digest:
        assert fingerprint(probes["join_match"]).startswith("sha256:" + digest)
    assert fingerprint(probes["fan_out"]).startswith("sha256:7081e97cc23f")


def test_repeated_and_missing_target_keys(db: duckdb.DuckDBPyConnection) -> None:
    _load(
        db,
        "(1,false,true,5),(2,true,false,5)",
        "(1,false,true,5),(1,true,false,5),(1,false,false,5),(NULL,false,true,5)",
    )
    probes = _probes(f"{KEY} AND {X.replace('item.', 'target.')} = TRUE", "duckdb")
    _check(db, probes["join_match"], (2, 1, 1, 3))
    _check(db, probes["fan_out"], (2, 2))


@pytest.mark.parametrize("condition", [f"TRUE = {X}", f"{X} = item.off"])
def test_a_source_row_without_a_key_does_not_count(
    db: duckdb.DuckDBPyConnection, condition: str
) -> None:
    _load(db, "(NULL,false,true,5)", "(1,false,false,5)")
    _check(db, _probes(f"{KEY} AND {condition}", "duckdb")["join_match"], (0, 0, 1, 1))


def test_every_key_of_a_composite_key_must_match(db: duckdb.DuckDBPyConnection) -> None:
    _load(db, "(1,false,true,5)", "(1,true,false,6)")
    probe = _probes(f"{X} AND {KEY} AND item.j = target.j", "duckdb")["join_match"]
    _check(db, probe, (1, 1, 1, 1))


@pytest.mark.parametrize(
    ("condition", "digest"),
    [
        ("XOR(item.flag,item.off,item.flag) = FALSE", "593cd78a7370"),
        ("XOR(item.flag,target.off) = FALSE", "389d3a2d0548"),
        (f"{X} = FALSE AND item.off", "ffb09eaf4c6d"),
    ],
)
def test_other_joins_keep_their_sql(condition: str, digest: str) -> None:
    probe = _probes(f"{KEY} AND {condition}", "duckdb")["join_match"]
    assert fingerprint(probe).startswith("sha256:" + digest)


def test_equality_shortcut_still_skips() -> None:
    join = f"{KEY} AND item.off = XOR(item.flag,item.off)"
    assert "join_match" not in _probes(join, "duckdb")
