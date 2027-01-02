"""A two-argument ``REGEXP_LIKE`` beside a text join, in a probe that runs on PostgreSQL.

PostgreSQL gets the call as ``x ~ p`` and gives ``~`` and ``||`` one rank, read from the left. A
probe of a join keeps the neutral reading: a joined pattern is one pattern, and a call is one
operand. DuckDB counts in process, PostgreSQL when ``FACT_PG_DSN`` is set.
"""

import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters.sql import measure
from factmodel.model.types import Entity, Probe
from factmodel.probes import fingerprint, generate, render
from tests.adapters.helpers import PG_DSN
from tests.probes import test_rollup_of_a_row_with_itself as rollups

ROWS = [
    "CREATE TABLE {0}item (id INTEGER PRIMARY KEY, s TEXT, a TEXT, b TEXT)",
    "CREATE TABLE {0}target (id INTEGER PRIMARY KEY, c TEXT, p TEXT, q TEXT)",
    "INSERT INTO {0}item VALUES (1, 'abc', 'B', 'c$'), (2, 'xyd', 'B', 'c$'), "
    "(3, 'abc', 'b', 'd$'), (4, 'abc', 'B', 'c$'), (5, 'zzz', 'Z', 'z'), (6, 'abc', 'B', 'c$'), "
    "(7, 'qq', 'Q', 'q$')",
    "INSERT INTO {0}target VALUES (1, 'xtrue', 'b', 'c$'), (2, 'xfalse', 'b', 'c$'), "
    "(3, 'truex', '^a', 'b'), (4, 'xtruey', 'a', 'b'), (5, 'abc', 'a', 'bc'), (6, 'n', 'c', 'x$'), "
    "(7, 'n', 'q', 'q$')",
]
# one pair of rows each: the s of the item, and c, p and q of the target
ONE_PAIR = {
    "abc": ("abc", "n", "a", "b"),
    "digits": ("11", "n", "a", "b"),
    "split": ("abc", "n", "(a", ")"),
    "xtruey": ("abc", "xtruey", "a", "b"),
    "x1true": ("abc", "x1true", "a", "b"),
    "xtruetrue": ("abc", "xtruetrue", "a", "b"),
}
FAILED = "failed"
ID = "item.id = target.id AND "
CALL = "REGEXP_LIKE(item.s, target.p)"
LEFT = f"{ID}{CALL} || 'x' = target.c"
NO_VALUE = f"{ID}REGEXP_LIKE(item.s, target.p || 'x') = target.c"

Counts = tuple[int, int, int, int]  # source rows, orphans left, orphans right, target rows
# a joined pattern (F), a call that is a later operand of a text join (G)
CORRECTED: dict[str, tuple[str, Counts]] = {
    "F1": (f"{ID}REGEXP_LIKE(item.s, target.p || target.q)", (7, 3, 3, 7)),
    "F2": (f"{ID}REGEXP_LIKE(item.s, CONCAT(target.p, target.q))", (7, 3, 3, 7)),
    "F3": (f"{ID}REGEXP_LIKE(item.s, LOWER(item.a) || item.b)", (5, 0, 2, 7)),
    "F4": (f"{ID}REGEXP_LIKE(item.s, target.p || target.q || '')", (7, 3, 3, 7)),
    "F5": (f"{ID}item.s RLIKE target.p || target.q", (7, 3, 3, 7)),
    "F6": (f"{ID}NOT REGEXP_LIKE(item.s, target.p || target.q)", (7, 4, 4, 7)),
    "F7": (f"{ID}REGEXP_LIKE(target.c, target.p || target.q)", (7, 6, 0, 1)),
    "F8": ("REGEXP_LIKE(item.s, target.p || target.q)", (7, 2, 1, 7)),
    "F9": (f"{ID}REGEXP_LIKE(item.s || 'x', target.p || target.q)", (7, 4, 4, 7)),
    "F with COLLATE": (
        f'{ID}REGEXP_LIKE(item.s, CONCAT(target.p, target.q) COLLATE "C")',
        (7, 3, 3, 7),
    ),
    "F with two COLLATE": (
        f'{ID}REGEXP_LIKE(item.s, CONCAT(target.p, target.q) COLLATE "C" COLLATE "POSIX")',
        (7, 3, 3, 7),
    ),
    "F compared with a text": (
        f"{ID}REGEXP_LIKE(item.s, target.p || target.q) || '' = 'true'",
        (7, 3, 3, 7),
    ),
    "G1": (f"{ID}'x' || {CALL} = target.c", (7, 5, 5, 7)),
    "G2": (f"{ID}target.c = 'x' || {CALL}", (7, 5, 5, 7)),
    "G3": (f"{ID}'x' || {CALL} || 'y' = target.c", (7, 6, 6, 7)),
    "G4": (f"{ID}CONCAT('x', {CALL}) = target.c", (7, 5, 5, 7)),
    "G5": (f"{ID}REGEXP_LIKE(target.c, 'x' || {CALL})", (7, 4, 4, 7)),
    "G6": (f"{ID}CONCAT('x', {CALL}, 'y') = target.c", (7, 6, 6, 7)),
    "G7": (f"{ID}'x' || REGEXP_LIKE(item.s, target.p || target.q) = target.c", (7, 5, 5, 7)),
    "G first in a later CONCAT": (f"{ID}'x' || CONCAT({CALL}, 'y') = target.c", (7, 6, 6, 7)),
    "G with COLLATE": (
        f"{ID}'x' || CONCAT({CALL}, 'y') COLLATE \"C\" = target.c",
        (7, 6, 6, 7),
    ),
    "G in a function": (f"{ID}'x' || LOWER('' || {CALL}) = target.c", (7, 5, 5, 7)),
}
CONTROLS: dict[str, tuple[str, Counts]] = {
    "C1": (f"{ID}{CALL}", (7, 2, 2, 7)),
    "C4": (f"{ID}REGEXP_LIKE(item.s || 'x', target.p)", (7, 2, 2, 7)),
    "C5": (f"{ID}REGEXP_LIKE(item.s, (target.p || target.q))", (7, 3, 3, 7)),
    "L1": (LEFT, (7, 6, 6, 7)),
}
JOINS = {**CORRECTED, **CONTROLS}

Count = Callable[..., dict[str, Any] | str]


def _statements(schema: str, data: str) -> list[str]:
    if data == "seven":
        return [f"CREATE SCHEMA {schema}", *(row.format(f"{schema}.") for row in ROWS)]
    s, c, p, q = ONE_PAIR[data]
    return [
        f"CREATE SCHEMA {schema}",
        *(row.format(f"{schema}.") for row in ROWS[:2]),
        f"INSERT INTO {schema}.item VALUES (1, '{s}', 'b', 'c$')",
        f"INSERT INTO {schema}.target VALUES (1, '{c}', '{p}', '{q}')",
    ]


def _count(engine: str, url: str, prefix: str) -> Count:
    def count(probe: Probe, data: str = "seven") -> dict[str, Any] | str:
        # the probe names its tables without a schema, so its text is the same in each run
        sql = render(probe, engine)
        assert sql is not None
        for table in ("item", "target"):
            sql = sql.replace(f'"{table}" AS', f'"{prefix}{data}"."{table}" AS')
        (row,) = measure(url, [(probe.id, sql)])
        return dict(row["measurement"]) if "measurement" in row else FAILED

    return count


@pytest.fixture(scope="module")
def on_duckdb(tmp_path_factory: pytest.TempPathFactory) -> Count:
    import duckdb

    path = tmp_path_factory.mktemp("regexp") / "x.duckdb"
    with duckdb.connect(str(path)) as conn:
        for data in ("seven", *ONE_PAIR):
            for statement in _statements(f"f_{data}", data):
                conn.execute(statement)
    return _count("duckdb", f"duckdb:///{path}", "f_")


@pytest.fixture(scope="module")
def on_postgres() -> Iterator[Count]:
    if not PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    import psycopg

    prefix = f"f_{uuid.uuid4().hex[:8]}_"
    url = PG_DSN.replace("postgresql://", "postgresql+psycopg://", 1)
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        try:
            for data in ("seven", *ONE_PAIR):
                for statement in _statements(prefix + data, data):
                    conn.execute(statement.encode())
            yield _count("postgres", url, prefix)
        finally:
            for data in ("seven", *ONE_PAIR):
                conn.execute(f"DROP SCHEMA IF EXISTS {prefix}{data} CASCADE".encode())


def _entity(eid: str, columns: str, **more: Any) -> Entity:
    fields = [
        {"name": c, "type": "TEXT", "nullable": True, "meaning": f"The {c}."} for c in columns
    ]
    key = {"name": "id", "type": "INTEGER", "nullable": False, "meaning": "The key."}
    doc = {"kind": "entity", "id": eid, "physical_name": eid, "source": "db", "class": "data"}
    doc |= {"grain": f"one row per {eid}", "status": "draft", "evidence": ["ev-catalog"]}
    return Entity.model_validate(
        doc | {"keys": {"primary": ["id"]}, "fields": [key, *fields]} | more
    )


def _probe(join: str, dialect: str, kind: str = "join_match") -> Probe:
    link = {"key": "to-target", "to": "target", "join": join, "meaning": "Its target."}
    link |= {"mechanism": "inferred_join", "cardinality": "many_to_one"}
    item = _entity("item", "sab", relationships=[link | {"evidence": ["ev-catalog"]}])
    docs, skipped = generate(
        {"item": item, "target": _entity("target", "cpq")}, {}, {"db": dialect}
    )
    assert skipped == []
    return Probe.model_validate(next(d for d in docs if d["probe_kind"] == kind))


def _by_hand(where: str, dialect: str) -> Probe:
    sql = f"SELECT COUNT(*) AS n FROM item AS s JOIN target AS t ON s.id = t.id WHERE {where}"
    doc = {"kind": "probe", "id": "row-count-item", "probe_kind": "row_count", "entity": "item"}
    return Probe.model_validate(doc | {"fact": "item", "dialect": dialect, "sql": sql})


def _named(counts: Counts) -> dict[str, int]:
    names = ("source_rows", "orphans_left", "orphans_right", "target_rows")
    return dict(zip(names, counts, strict=True))


@pytest.mark.parametrize("stored", ["postgres", "duckdb"])
@pytest.mark.parametrize("case", JOINS)
def test_postgres_counts_the_neutral_reading(on_postgres: Count, case: str, stored: str) -> None:
    join, counts = JOINS[case]
    assert on_postgres(_probe(join, stored)) == _named(counts)


@pytest.mark.parametrize("stored", ["postgres", "duckdb"])
@pytest.mark.parametrize("case", CORRECTED)
def test_duckdb_counts_the_same(on_duckdb: Count, case: str, stored: str) -> None:
    join, counts = JOINS[case]
    assert on_duckdb(_probe(join, stored)) == _named(counts)


@pytest.mark.parametrize("stored", ["postgres", "duckdb"])
@pytest.mark.parametrize("kind", ["join_match", "fan_out"], ids=["R1-join_match", "R1-fan_out"])
def test_a_join_whose_neutral_reading_has_no_value_fails(
    on_postgres: Count, on_duckdb: Count, kind: str, stored: str
) -> None:
    """R1 compares a truth value with a text; PostgreSQL counted it as the join of L1."""
    probe = _probe(NO_VALUE, stored, kind)
    assert (on_postgres(probe), on_duckdb(probe)) == (FAILED, FAILED)


ALL = (7, 0, 0, 7)
PATTERN = "target.p || target.q"
OTHER = "REGEXP_LIKE(item.s, target.q)"
NESTED = "REGEXP_LIKE(item.s, CONCAT('^', target.id || item.id))"
FLAT = "REGEXP_LIKE(item.s, '^' || target.id || item.id)"
# the fingerprints of join_match and fan_out before the parentheses were written
FLAT_DIGESTS = [
    "sha256:ead19dcd37bb4246d521760a8bd5d7014751d8266048be4e017efb5977964404",
    "sha256:59bce96230dcbec488760c2f9b1cf3f1b9ec8a2033cb20d86513c3fa9b3ff701",
]
SQLITE_DIGESTS = [
    "sha256:72e59745f6e8cfd736406e711c624aba018ba0a36d8c75d2ad9892d745953ba7",
    "sha256:14328cdb8e59234da93b4ef1be59a43152e302afa43c6683588496d3e7bca03f",
]
WRITTEN_DIGESTS = [
    "sha256:865e9ad34b5ed68719c5471ddd8ea8a09992cac70f3539da493c235e5c49b873",
    "sha256:87c1a551e607a9a76647bbe9b9a5191498941cc96136059fb7760a2f51e5356c",
]
TWO_CALLS = f"{CALL} || CONCAT({OTHER}, 'y') = 'truetruey'"
NO_PAIR, PAIR = ((1, 1, 1, 1), (0, 0, 0)), ((1, 0, 0, 1), (1, 1, 0))
NONE_OF_SEVEN, ALL_OF_SEVEN = ((7, 7, 7, 7), (0, 0, 0)), ((7, 0, 0, 7), (1, 7, 0))
FOUR_OF_SEVEN = ((7, 3, 3, 7), (1, 4, 0))
JOINED_CALL = "REGEXP_LIKE(item.s, target.p || target.q)"
JOINED = f"{JOINED_CALL} IS NOT NULL"
# id, join, rows, the counts of join_match and fan_out, whether PostgreSQL refuses the join
GROUPED = [
    ("N1", NESTED, "seven", NONE_OF_SEVEN, True),
    ("N1", NESTED, "digits", PAIR, True),
    ("flat", FLAT, "seven", NONE_OF_SEVEN, False),
    ("flat", FLAT, "abc", NO_PAIR, False),
    ("flat", FLAT, "digits", PAIR, False),
    ("N2", f"CONCAT('x', target.id || {CALL}) = target.c", "seven", NONE_OF_SEVEN, True),
    ("N2", f"CONCAT('x', target.id || {CALL}) = target.c", "x1true", PAIR, True),
    ("N3", f"CONCAT('x', ({CALL}) || {OTHER}) = target.c", "xtruetrue", PAIR, True),
    ("N4", f"CONCAT('x', {CALL} || {OTHER}) = target.c", "xtruetrue", PAIR, True),
    ("N5", TWO_CALLS, "seven", FOUR_OF_SEVEN, False),
    ("N6", f"{CALL} || CONCAT(({OTHER}), 'y') = 'truetruey'", "seven", FOUR_OF_SEVEN, False),
    (
        "nested in the subject",
        "REGEXP_LIKE(CONCAT('^', target.id || item.id), '1' || '1')",
        "digits",
        PAIR,
        True,
    ),
    (
        "nested in a function",
        "REGEXP_LIKE(item.s, LOWER(CONCAT('^', target.id || item.id)) || '')",
        "digits",
        PAIR,
        True,
    ),
    (
        "nested beside a function",
        f"CONCAT(LOWER('' || {CALL}), target.id || item.id) = 'true11'",
        "abc",
        PAIR,
        True,
    ),
    (
        "nested around a CASE",
        f"CONCAT('x', target.id || item.id, CASE WHEN {JOINED_CALL} AND item.id > 0 THEN '' "
        "ELSE 'b' END) = 'x11'",
        "abc",
        PAIR,
        True,
    ),
    (
        "nested in a CONCAT of one",
        f"CONCAT('x', CONCAT(target.id || item.id), {CALL}) = 'x11true'",
        "abc",
        PAIR,
        True,
    ),
    (
        "call in a CONCAT of one",
        f"CONCAT('x', CONCAT({CALL}), 'y', {CALL}) = 'xtrueytrue'",
        "abc",
        PAIR,
        False,
    ),
    (
        "pattern in a CONCAT of one",
        f"CONCAT(REGEXP_LIKE(item.s, CONCAT({PATTERN})), 'y', {CALL}) = 'trueytrue'",
        "abc",
        PAIR,
        False,
    ),
    (
        "first call alone",
        f"'x' || ({CALL}) || LOWER({CALL} || 'y') = 'xtruetruey'",
        "abc",
        PAIR,
        False,
    ),
    ("null", JOINED, "seven", ALL_OF_SEVEN, False),
    ("null", JOINED, "abc", PAIR, False),
    ("null", JOINED, "split", PAIR, False),
    ("prefix", "REGEXP_LIKE(item.s, '^' || target.p) IS NOT NULL", "seven", ALL_OF_SEVEN, False),
    ("G3", f"'x' || {CALL} || 'y' = target.c", "abc", NO_PAIR, False),
    ("G3", f"'x' || {CALL} || 'y' = target.c", "xtruey", PAIR, False),
]


@pytest.mark.parametrize("stored", ["postgres", "duckdb"])
@pytest.mark.parametrize(
    ("join", "data", "counts", "refused"),
    [pytest.param(*case[1:], id=f"{case[0]}-{case[2]}") for case in GROUPED],
)
def test_each_operand_stays_one(
    on_postgres: Count,
    on_duckdb: Count,
    join: str,
    data: str,
    counts: tuple[tuple[int, ...], tuple[int, ...]],
    refused: bool,
    stored: str,
) -> None:
    """PostgreSQL has no value for ``||`` between two numbers or two truth values. It refuses such
    an operand, and does not join its parts to the text before it one by one."""
    match, fan = (_probe(ID + join, stored, kind) for kind in ("join_match", "fan_out"))
    names = ("max_fan_out", "rows_read", "repeated_rows")
    want = [_named(counts[0]), dict(zip(names, counts[1], strict=True))]
    assert [on_duckdb(match, data), on_duckdb(fan, data)] == want
    found = [on_postgres(match, data), on_postgres(fan, data)]
    assert found == ([FAILED, FAILED] if refused else want)


@pytest.mark.parametrize(
    ("join", "counts"),
    [
        (f"CONCAT('x', {CALL}) COLLATE \"C\" IS NOT NULL", ALL),
        (f"CONCAT('x', {CALL}) COLLATE \"C\" = target.c", (7, 5, 5, 7)),
        (f"CONCAT(CONCAT('x', {CALL})) COLLATE \"C\" IS NOT NULL", ALL),
        (f'REGEXP_LIKE(CONCAT(item.s, target.id) COLLATE "C", {PATTERN}) IS NOT NULL', ALL),
        (f'REGEXP_LIKE(CONCAT(item.s, target.id) COLLATE "C", ({PATTERN})) IS NOT NULL', ALL),
    ],
    ids=["null test", "compared", "in a CONCAT of one", "subject", "subject alone"],
)
def test_a_concat_under_collate_stays_one_operand(
    on_postgres: Count, on_duckdb: Count, join: str, counts: Counts
) -> None:
    """Only for a PostgreSQL source: the text stored for DuckDB stays as it was."""
    probe = _probe(ID + join, "postgres")
    assert on_postgres(probe) == _named(counts)
    assert on_duckdb(probe) == _named(counts)


@pytest.mark.parametrize("stored", ["postgres", "duckdb"])
def test_a_call_that_is_a_pattern_is_refused(on_postgres: Count, stored: str) -> None:
    """A truth value is no pattern; PostgreSQL has one for ``((c ~ s) || 'x') ~ (p || q)``."""
    join = f"REGEXP_LIKE(target.c, REGEXP_LIKE(item.s || 'x', {PATTERN}))"
    assert on_postgres(_probe(ID + join, stored), "abc") == FAILED


@pytest.mark.parametrize("stored", ["postgres", "duckdb"])
@pytest.mark.parametrize("kind", ["join_match", "fan_out"])
def test_a_nested_and_a_flat_join_are_two_probes(kind: str, stored: str) -> None:
    nested, flat = (_probe(ID + join, stored, kind) for join in (NESTED, FLAT))
    assert nested.sql != flat.sql
    assert fingerprint(nested) != fingerprint(flat)


def test_the_text_stored_for_duckdb_changes_only_at_a_lost_boundary() -> None:
    flat = [_probe(ID + FLAT, "duckdb", kind) for kind in ("join_match", "fan_out")]
    for probe in flat:
        assert """REGEXP_MATCHES("s"."s", '^' || "t"."id" || "s"."id")""" in probe.sql
    assert [fingerprint(probe) for probe in flat] == FLAT_DIGESTS
    beside = _probe(f"{ID}{CALL} AND CONCAT('^', target.id || item.id) <> target.c", "duckdb")
    assert """'^' || "t"."id" || "s"."id" <> "t"."c\"""" in beside.sql


@pytest.mark.parametrize(
    ("one", "other"),
    [
        (f"{ID}'x' || {CALL} = target.c", f"{ID}REGEXP_LIKE('x' || item.s, target.p) = target.c"),
        (NO_VALUE, LEFT),
    ],
    ids=["D1", "D2"],
)
def test_two_meanings_have_two_fingerprints(one: str, other: str) -> None:
    for kind in ("join_match", "fan_out"):
        found = {fingerprint(_probe(join, "postgres", kind)) for join in (one, other)}
        assert len(found) == 2


def test_a_join_with_its_parentheses_written_keeps_its_fingerprints() -> None:
    join = f"{ID}REGEXP_LIKE(item.s, ({PATTERN}))"
    probes = [_probe(join, "postgres", kind) for kind in ("join_match", "fan_out")]
    assert [fingerprint(probe) for probe in probes] == WRITTEN_DIGESTS


def test_a_call_that_is_the_argument_of_a_concat_of_one_keeps_its_text() -> None:
    """Such a join is none of the two forms by itself."""
    probe = _probe(f"{ID}'x' || CONCAT({CALL}) = target.c", "postgres")
    assert """'x' || "s"."s" ~ "t"."p" = "t"."c\"""" in probe.sql


def test_a_probe_stored_for_sqlite_keeps_its_order(on_postgres: Count) -> None:
    """The text stored for SQLite has no parentheses, and PostgreSQL reads it as the join of L1."""
    match, fan = (_probe(LEFT, "sqlite", kind) for kind in ("join_match", "fan_out"))
    assert on_postgres(match) == _named(CONTROLS["L1"][1])
    assert on_postgres(fan) == {"max_fan_out": 1, "rows_read": 1, "repeated_rows": 0}
    assert [fingerprint(match), fingerprint(fan)] == SQLITE_DIGESTS


def test_a_call_that_begins_a_text_join_keeps_its_text_and_fingerprint() -> None:
    probe = _probe(LEFT, "postgres")
    assert """ AND "s"."s" ~ "t"."p" || 'x' = "t"."c")""" in probe.sql
    digest = "72e59745f6e8cfd736406e711c624aba018ba0a36d8c75d2ad9892d745953ba7"
    assert fingerprint(probe) == f"sha256:{digest}"


@pytest.mark.parametrize(
    ("condition", "text"),
    [
        (
            "REGEXP_LIKE(item.s, CONCAT_WS('', target.p, target.q))",
            """"s"."s" ~ CASE WHEN '' IS NULL OR "t"."p" IS NULL OR "t"."q" IS NULL THEN NULL """
            """ELSE CONCAT_WS('', "t"."p", "t"."q") END""",
        ),
        (f"CONCAT_WS('-', 'x', {CALL}) = target.c", """CONCAT_WS('-', 'x', "s"."s" ~ "t"."p")"""),
    ],
    ids=["pattern", "argument"],
)
def test_concat_ws_is_a_function_and_keeps_its_text(condition: str, text: str) -> None:
    assert text in _probe(ID + condition, "postgres").sql


def test_a_text_with_the_operator_of_redshift_is_kept() -> None:
    """Redshift is made from PostgreSQL in sqlglot, so its ``~`` beside ``||`` is as unclear."""
    sql = render(_by_hand("s.s ~ t.p || t.q", "redshift"), "postgres")
    assert sql is not None and sql.endswith('"s"."s" ~ "t"."p" || "t"."q"')


@pytest.mark.parametrize(
    ("dialect", "where", "count"),
    [
        pytest.param("duckdb", "REGEXP_MATCHES(s.s, t.p || t.q)", 4, id="H1"),
        pytest.param("duckdb", "'x' || REGEXP_MATCHES(s.s, t.p) = t.c", 2, id="H2"),
        pytest.param("duckdb", "NOT REGEXP_MATCHES(s.s, LOWER(t.p) || t.q)", 3, id="H3"),
        # PostgreSQL reads its own text from the left: (s ~ p) || q
        pytest.param("postgres", "(s.s ~ t.p || t.q) = 'trueb'", 2, id="K2"),
        pytest.param("postgres", "s.s ~ t.p || t.q", FAILED, id="K3"),
        pytest.param("postgres", "'x' || s.s ~ t.p", 4, id="K4"),
        pytest.param("duckdb", "REGEXP_MATCHES(s.s, CONCAT(t.p, t.q))", 4, id="K8"),
    ],
)
def test_a_probe_written_by_hand_on_postgres(
    on_postgres: Count, dialect: str, where: str, count: int | str
) -> None:
    expected = count if count == FAILED else {"n": count}
    assert on_postgres(_by_hand(where, dialect)) == expected


def test_a_current_row_rule_of_postgres_keeps_its_text() -> None:
    """The rule is a text of the source's dialect, where ``s ~ a || b`` is ``(s ~ a) || b``."""
    keys = {"primary": ["id"], "current_row_rule": "(s ~ a || b) = 'trueb'"}
    docs, skipped = generate({"item": _entity("item", "sab", keys=keys)}, {}, {"db": "postgres"})
    assert skipped == []
    sql = next(d["sql"] for d in docs if d["probe_kind"] == "current_row_ties")
    assert """("s" ~ "a" || "b") = 'trueb'""" in sql.replace('"item".', "")


@pytest.mark.parametrize("dialect", ["snowflake", "bigquery"])
def test_a_probe_stored_in_another_dialect_keeps_its_text_for_postgres(dialect: str) -> None:
    sql = render(_probe(f"{ID}REGEXP_LIKE(item.s, target.p || target.q)", dialect), "postgres")
    assert sql is not None and """"s"."s" ~ "t"."p" || "t"."q\"""" in sql


def test_a_rollup_of_a_postgres_source_keeps_its_text(tmp_path: Path) -> None:
    join = f"REGEXP_LIKE({rollups.CHILD}, '^' || {rollups.PARENT}) AND {rollups.PREFIX}"
    root = rollups._with_rollup(tmp_path, rollups.IN_AREA, join)
    rollups._generate(root)
    text = rollups._probe_file(root, rollups.IN_AREA).read_text(encoding="utf-8")
    assert "~ '^' ||" in " ".join(text.split())
