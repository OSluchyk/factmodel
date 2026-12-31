"""A join with ``||`` or ``CONCAT`` beside a bitwise operation keeps its neutral reading (D-017).

The neutral dialect reads ``a || n & 3`` as ``(a || n) & 3`` and ``CONCAT(a, n & 3)`` as
``a || (n & 3)``. PostgreSQL and DuckDB each read one of the two texts another way, so a
generated probe writes the parentheses. DuckDB counts in process, PostgreSQL when
``FACT_PG_DSN`` is set. Counts are known by construction.
"""

import sqlite3
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from factmodel.model.types import Entity, Layer, Probe
from factmodel.probes import fingerprint, generate, render
from tests.adapters.helpers import PG_DSN

DDL = (
    "CREATE TABLE item (id INTEGER PRIMARY KEY, a TEXT, n INTEGER, m INTEGER)",
    "CREATE TABLE target (id INTEGER PRIMARY KEY, c TEXT)",
    "INSERT INTO item VALUES (1, 'A', 2, 5), (2, 'B', 4, 1)",
    "INSERT INTO target VALUES (1, 'A2'), (2, 'A3'), (3, 'A16'), (4, 'A1'), (5, 'A2x'), (6, 'A'),"
    " (7, 'xA7'), (8, 'AA2'), (9, 'A2A'), (10, '2A'), (11, 'A-3'), (12, 'A4')",
)
MATCH, FAN = "join-match-item-to-target", "fan-out-item-to-target"
STORED = ("postgres", "duckdb")

# item 1 meets one target and item 2 none
ONE = {"source_rows": 2, "orphans_left": 1, "orphans_right": 11, "target_rows": 12}
BOTH = {"source_rows": 2, "orphans_left": 0, "orphans_right": 10, "target_rows": 12}
KEYS = {"max_fan_out": 1, "rows_read": 12}
FROM_SOURCE = {"max_fan_out": 1, "rows_read": 1, "repeated_rows": 0}

# a bitwise operation is an operand of the text join: the join has a value
OPERAND = {
    "and": "CONCAT(item.a, item.n & 3) = target.c",
    "or": "CONCAT(item.a, item.n | 1) = target.c",
    "shift left": "CONCAT(item.a, item.n << 3) = target.c",
    "shift right": "CONCAT(item.a, item.m >> 1) = target.c",
    "xor": "CONCAT(item.a, item.n ^ 3) = target.c",
    "in the middle": "CONCAT(item.a, item.n & 3, 'x') = target.c",
    "third of three": "CONCAT('x', item.a, item.m | 2) = target.c",
    "two operators": "CONCAT(item.a, item.n & 3 | 1) = target.c",
    "with arithmetic": "CONCAT(item.a, item.n + 1 & 3) = target.c",
    "concat in concat": "CONCAT(item.a, CONCAT(item.a, item.n & 3)) = target.c",
    "first of a concat after ||": "item.a || CONCAT(item.n & 3, item.a) = target.c",
    "first of || in a concat": "CONCAT(item.a, item.n & 3 || item.a) = target.c",
    "right of the equality": "target.c = CONCAT(item.a, item.n & 3)",
    "beside a comparison": "CONCAT(item.a, item.n & 3, item.n = 2) = CONCAT(target.c, 'true')",
    "beside a concat of one argument": "CONCAT(item.a, item.n & 3, CONCAT(item.m & 0))"
    " = CONCAT(target.c, '0')",
    "beside a function written as an operator": "CONCAT(item.a, item.n & 3,"
    " REGEXP_LIKE(item.a, 'A')) = CONCAT(target.c, 'true')",
    "number before a concat": "item.n || CONCAT(item.n & 3, item.a) = CONCAT('2', target.c)",
    "in a regular expression": "REGEXP_LIKE(target.c, CONCAT('^', item.a, item.n & 3, '$'))",
    "arithmetic in a concat of one argument": "CONCAT(item.a, item.m - CONCAT(item.n + 1) & 7)"
    " = target.c",
    "beside a range": "CONCAT(item.a, item.n & 3) = target.c AND item.m >= target.id",
    "on the target side": "CONCAT(target.c, target.id & 3) = CONCAT(item.a, item.n)",
}
FROM_THE_SOURCE = {
    "beside a range",
    "in a regular expression",
}
# a bitwise operator stands after a text join: a text has no bitwise value, so the engine
# refuses the join, as it does the one with the parentheses written
AFTER = {
    "and": ("item.a || item.n & 3 = target.c", "(item.a || item.n) & 3 = target.c"),
    "or": ("item.a || item.n | 1 = target.c", "(item.a || item.n) | 1 = target.c"),
    "shift left": ("item.a || item.n << 3 = target.c", "(item.a || item.n) << 3 = target.c"),
    "shift right": ("item.a || item.m >> 1 = target.c", "(item.a || item.m) >> 1 = target.c"),
    "after concat": ("CONCAT(item.a, item.n) & 3 = target.c", "(item.a || item.n) & 3 = target.c"),
    "in a chain": (
        "item.a || item.n & 3 || item.a = target.c",
        "((item.a || item.n) & 3) || item.a = target.c",
    ),
    "after arithmetic": (
        "item.a || item.n + 1 & 3 = target.c",
        "(item.a || (item.n + 1)) & 3 = target.c",
    ),
    "right of the equality": (
        "target.c = item.a || item.n & 3",
        "target.c = (item.a || item.n) & 3",
    ),
    "beside a range": (
        "item.a || item.n & 3 = target.c AND item.m >= target.id",
        "(item.a || item.n) & 3 = target.c AND item.m >= target.id",
    ),
    "on the target side": (
        "target.c || target.id & 3 = CONCAT(item.a, item.n)",
        "(target.c || target.id) & 3 = (item.a || item.n)",
    ),
    "two numbers in a concat": (
        "CONCAT(item.a, item.n & 3, item.m & item.a || item.n) = target.c",
        "item.a || (item.n & 3) || ((item.m & item.a) || item.n) = target.c",
    ),
    "number of days": (
        "DATE_ADD(CAST('2024-01-01' AS DATE), CONCAT(item.n, item.n & 3), DAY) = 'x'"
        " AND item.a = target.c",
        "DATE_ADD(CAST('2024-01-01' AS DATE), (item.n || (item.n & 3)), DAY) = 'x'"
        " AND item.a = target.c",
    ),
    "under a bitwise not": (
        "~CONCAT(item.n & 3, item.n) = target.id",
        "~((item.n & 3) || item.n) = target.id",
    ),
    "in a date function": (
        "DATE_ADD(CONCAT(item.a, item.n & 3), INTERVAL 1 DAY) = target.c",
        "DATE_ADD((item.a || (item.n & 3)), INTERVAL 1 DAY) = target.c",
    ),
    "under a sign": (
        "-CONCAT(item.n & 3, item.n) = target.id",
        "-((item.n & 3) || item.n) = target.id",
    ),
    "after a bitwise operator": (
        "item.n & CONCAT(item.n & 3, item.a) = target.c",
        "item.n & ((item.n & 3) || item.a) = target.c",
    ),
    "after arithmetic with a concat": (
        "item.n + CONCAT(item.n & 3, item.a) = target.c",
        "item.n + ((item.n & 3) || item.a) = target.c",
    ),
    "a shift under an operator": (
        "item.m & CONCAT(item.n, item.n << 3) = target.c",
        "item.m & (item.n || (item.n << 3)) = target.c",
    ),
    "a shift under a sign": (
        "-CONCAT(item.n, item.a || CONCAT(item.m >> 1, item.a)) = target.c",
        "-(item.n || (item.a || ((item.m >> 1) || item.a))) = target.c",
    ),
    # the argument of the CONCAT and the CONCAT itself both need them
    "a concat with a bitwise argument": (
        "item.n | CONCAT(item.n, item.m & 3) = target.c",
        "item.n | (item.n || (item.m & 3)) = target.c",
    ),
}
FAN_OUT_FAILS = {"beside a range", "on the target side"}  # the others group target.c alone
# every other form keeps the text it had: the join, the stored condition, the counts
KEPT: dict[str, tuple[str, str, dict[str, int] | None]] = {
    "no bitwise operation": (
        "item.a || item.n = target.c",
        '"s"."a" || "s"."n" = "t"."c"',
        ONE,
    ),
    "before ||": (
        "item.n & 3 || item.a = target.c",
        '"s"."n" & 3 || "s"."a" = "t"."c"',
        ONE,
    ),
    "first argument": (
        "CONCAT(item.n & 3, item.a) = target.c",
        '"s"."n" & 3 || "s"."a" = "t"."c"',
        ONE,
    ),
    "first argument on the right of the equality": (
        "target.c = CONCAT(item.n & 3, item.a)",
        '"t"."c" = "s"."n" & 3 || "s"."a"',
        ONE,
    ),
    "operand in parentheses": (
        "item.a || (item.n & 3) = target.c",
        '"s"."a" || ("s"."n" & 3) = "t"."c"',
        ONE,
    ),
    "text join in parentheses": (
        "(item.a || item.n) & 3 = target.c",
        '("s"."a" || "s"."n") & 3 = "t"."c"',
        None,
    ),
    "in a function": (
        "item.a || ABS(item.n & 3) = target.c",
        '"s"."a" || ABS("s"."n" & 3) = "t"."c"',
        ONE,
    ),
    "concat on the right of a bitwise operator": (
        "item.n & CONCAT(item.n, item.a) = target.c",
        '"s"."n" & "s"."n" || "s"."a" = "t"."c"',
        ONE,
    ),
    "in concat_ws": (
        "CONCAT_WS('', item.a, item.n & 3) = target.c",
        """CONCAT_WS('', "s"."a", "s"."n" & 3)""",
        ONE,
    ),
    "no text join": (
        "item.m | item.n & 3 = target.id",
        '"s"."m" | "s"."n" & 3 = "t"."id"',
        BOTH,
    ),
}

Run = Callable[[str], "dict[str, Any] | str"]


def _run(execute: Callable[[str], Any], error: type[Exception]) -> Run:
    """The counts of a query, or the first line of the engine's message when it refuses it."""

    def run(sql: str) -> dict[str, Any] | str:
        try:
            cursor = execute(sql)
            (row,) = cursor.fetchall()
        except error as refused:
            return str(refused).splitlines()[0]
        return dict(zip([column[0] for column in cursor.description], row, strict=True))

    return run


@pytest.fixture(scope="module", params=["postgres", "duckdb"])
def engine(request: pytest.FixtureRequest) -> Iterator[tuple[str, Run]]:
    if request.param == "duckdb":
        duckdb = pytest.importorskip("duckdb")
        with duckdb.connect() as conn:
            for statement in DDL:
                conn.execute(statement)
            yield "duckdb", _run(conn.execute, duckdb.Error)
        return
    if not PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    import psycopg

    schema = f"b_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(PG_DSN, autocommit=True) as pg:
        pg.execute(f"CREATE SCHEMA {schema}".encode())
        try:
            pg.execute(f"SET search_path TO {schema}".encode())
            for statement in DDL:
                pg.execute(statement.encode())
            yield "postgres", _run(lambda sql: pg.execute(sql.encode()), psycopg.Error)
        finally:
            pg.execute(f"DROP SCHEMA {schema} CASCADE".encode())


def _entity(
    eid: str, fields: dict[str, str], join: str | None = None, to: str = "target"
) -> Entity:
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
            {"name": n, "type": t, "nullable": True, "meaning": f"The {n}."}
            for n, t in fields.items()
        ],
    }
    if join is not None:
        doc["relationships"] = [
            {
                "key": f"to-{to}",
                "to": to,
                "join": join,
                "meaning": "The target of the item.",
                "mechanism": "inferred_join",
                "cardinality": "many_to_one",
                "evidence": ["ev-catalog"],
            }
        ]
    return Entity.model_validate(doc)


def _probes(join: str, stored: str) -> dict[str, Probe]:
    entities = {
        "target": _entity("target", {"id": "INTEGER", "c": "TEXT"}),
        "item": _entity(
            "item", {"id": "INTEGER", "a": "TEXT", "n": "INTEGER", "m": "INTEGER"}, join
        ),
    }
    docs, skipped = generate(entities, {}, {"db": stored})
    assert skipped == []
    return {d["id"]: Probe.model_validate(d) for d in docs}


def _counted(engine: tuple[str, Run], probe: Probe) -> dict[str, Any] | str:
    dialect, run = engine
    return run(render(probe, dialect) or "")


@pytest.mark.parametrize("stored", STORED)
@pytest.mark.parametrize("case", OPERAND)
def test_a_bitwise_operand_of_a_text_join_is_one_operand(
    engine: tuple[str, Run], case: str, stored: str
) -> None:
    fan = FROM_SOURCE if case in FROM_THE_SOURCE else KEYS
    probes = _probes(OPERAND[case], stored)
    assert _counted(engine, probes[MATCH]) == ONE
    assert _counted(engine, probes[FAN]) == fan


@pytest.mark.parametrize("stored", STORED)
@pytest.mark.parametrize("case", AFTER)
def test_a_bitwise_operator_after_a_text_join_is_refused(
    engine: tuple[str, Run], case: str, stored: str
) -> None:
    probes, written = (_probes(join, stored) for join in AFTER[case])
    refused = _counted(engine, probes[MATCH])
    assert isinstance(refused, str)
    assert refused == _counted(engine, written[MATCH])
    fan = _counted(engine, probes[FAN])
    assert fan == (_counted(engine, written[FAN]) if case in FAN_OUT_FAILS else KEYS)
    assert isinstance(fan, str) == (case in FAN_OUT_FAILS)


@pytest.mark.parametrize("stored", STORED)
@pytest.mark.parametrize("case", KEPT)
def test_every_other_form_keeps_its_text(engine: tuple[str, Run], case: str, stored: str) -> None:
    join, text, counts = KEPT[case]
    probe = _probes(join, stored)[MATCH]
    assert text in probe.sql
    got = _counted(engine, probe)
    assert isinstance(got, str) if counts is None else got == counts


TWO_NUMBERS = {
    "another predicate": (
        " = target.c AND CONCAT(item.a, CONCAT(item.n, item.m)) <> target.c",
        '"s"."a" || "s"."n" || "s"."m" <> "t"."c"',
    ),
    "another predicate, after ||": (
        " = target.c AND item.a || CONCAT(item.n, item.m) <> target.c",
        '"s"."a" || "s"."n" || "s"."m" <> "t"."c"',
    ),
    "the other side": (
        " = SUBSTR(CONCAT(target.c, CONCAT(item.n, item.m)), 1, LENGTH(target.c))",
        '("t"."c" || "s"."n" || "s"."m"',
    ),
    "a function in the same text": (
        " || SUBSTR(CONCAT(item.a, CONCAT(item.n, item.m)), 1, 0) = target.c",
        '("s"."a" || "s"."n" || "s"."m"',
    ),
}


@pytest.mark.parametrize("stored", STORED)
@pytest.mark.parametrize("operand", ["item.n & 3", "item.n << 3", "item.m >> 1", "item.n ^ 3"])
@pytest.mark.parametrize("case", TWO_NUMBERS)
def test_a_text_join_of_its_own_beside_the_form_keeps_its_text(
    engine: tuple[str, Run], case: str, operand: str, stored: str
) -> None:
    """PostgreSQL joins ``a || n || m`` and refuses ``a || (n || m)`` for two numbers."""
    rest, text = TWO_NUMBERS[case]
    probes = _probes(f"CONCAT(item.a, {operand}){rest}", stored)
    assert text in probes[MATCH].sql
    assert _counted(engine, probes[MATCH]) == ONE
    fan = _counted(engine, probes[FAN])
    assert isinstance(fan, dict) and fan["max_fan_out"] == 1


@pytest.mark.parametrize("operand", ["item.n << 3", "item.m >> 1"])
@pytest.mark.parametrize(
    "join",
    [
        "CONCAT(item.a, {}, CONCAT(item.n, item.m)) = CONCAT(target.c, item.n, item.m)",
        "item.a || CONCAT({}, item.n) = CONCAT(target.c, item.n)",
        'CONCAT(item.a, {}, CONCAT(item.n, item.m), item.a) COLLATE "C"'
        " = CONCAT(target.c, item.n, item.m, item.a)",
        'item.a || CONCAT({}, item.m, item.a) COLLATE "C" = CONCAT(target.c, item.m, item.a)',
    ],
    ids=["two numbers after it", "first of two numbers", "collate", "first under collate"],
)
def test_a_shift_that_duckdb_writes_in_parentheses_keeps_the_counts(
    engine: tuple[str, Run], join: str, operand: str
) -> None:
    probe = _probes(join.format(operand), "duckdb")[MATCH]
    assert '"s"."a" || ("s".' in probe.sql and "((" not in probe.sql
    assert _counted(engine, probe) == ONE


@pytest.mark.parametrize("stored", STORED)
@pytest.mark.parametrize(
    ("join", "text"),
    [
        ("item.a || CONCAT(item.n & 3) = target.c", '"s"."a" || "s"."n" & 3 = "t"."c"'),
        ("item.a || CONCAT(CONCAT(item.n & 3)) = target.c", '"s"."a" || "s"."n" & 3 = "t"."c"'),
        ("CONCAT(item.a || item.n) & 3 = target.c", '"s"."a" || "s"."n" & 3 = "t"."c"'),
    ],
    ids=["operand", "twice", "before the operator"],
)
def test_a_concat_of_one_argument_is_a_function_and_keeps_its_text(
    stored: str, join: str, text: str
) -> None:
    assert text in _probes(join, stored)[MATCH].sql


@pytest.mark.parametrize("stored", STORED)
@pytest.mark.parametrize("operator", ["RLIKE", "~*"])
def test_an_operator_read_as_a_function_keeps_a_first_argument(stored: str, operator: str) -> None:
    probe = _probes(f"target.c {operator} CONCAT(item.n & 3, item.a)", stored)[MATCH]
    assert '"s"."n" & 3 || "s"."a"' in probe.sql


@pytest.mark.parametrize(
    ("stored", "text"),
    [
        ("postgres", '"s"."a" || "s"."n" # 3 = "t"."c"'),
        ("duckdb", 'XOR("s"."a" || "s"."n", 3) = "t"."c"'),
    ],
)
def test_xor_after_a_text_join_keeps_its_text(
    engine: tuple[str, Run], stored: str, text: str
) -> None:
    """Both engines refuse it already: DuckDB has no such operator and gets a function."""
    probe = _probes("item.a || item.n ^ 3 = target.c", stored)[MATCH]
    assert text in probe.sql
    assert isinstance(_counted(engine, probe), str)


@pytest.mark.parametrize(
    ("join", "text"),
    [
        (OPERAND["and"], '"s"."a" || ("s"."n" & 3) = "t"."c"'),
        (OPERAND["shift left"], '"s"."a" || ("s"."n" << 3) = "t"."c"'),
    ],
    ids=["and", "shift left"],
)
def test_a_sqlite_source_gets_the_same_parentheses(join: str, text: str) -> None:
    probe = _probes(join, "sqlite")[MATCH]
    assert text in probe.sql
    conn = sqlite3.connect(":memory:")
    try:
        for statement in DDL:
            conn.execute(statement)
        assert _counted(("sqlite", _run(conn.execute, sqlite3.Error)), probe) == ONE
    finally:
        conn.close()


@pytest.mark.parametrize("dialect", ["bigquery", "mysql", "snowflake"])
def test_a_dialect_that_writes_concat_as_a_function_keeps_its_text(dialect: str) -> None:
    sql = _probes(OPERAND["and"], dialect)[MATCH].sql
    assert "CONCAT(" in sql
    assert "(`s`.`n` & 3)" not in sql and '("s"."n" & 3)' not in sql


@pytest.mark.parametrize("stored", STORED)
def test_two_joins_with_two_meanings_have_two_fingerprints(stored: str) -> None:
    operand = _probes(OPERAND["and"], stored)[MATCH]
    after = _probes(AFTER["and"][0], stored)[MATCH]
    assert fingerprint(operand) != fingerprint(after)


def _by_hand(stored: str, where: str) -> Probe:
    return Probe.model_validate(
        {
            "kind": "probe",
            "id": "row-count-item",
            "probe_kind": "row_count",
            "entity": "item",
            "fact": "item",
            "dialect": stored,
            "sql": "SELECT COUNT(*) AS row_count FROM item AS s CROSS JOIN target AS t"
            f" WHERE {where}",
        }
    )


def test_a_probe_by_hand_keeps_the_order_of_its_own_engine(engine: tuple[str, Run]) -> None:
    """DuckDB reads ``s.a || (s.n & 3)`` in this text and PostgreSQL ``(s.a || s.n) & 3``."""
    got = _counted(engine, _by_hand(engine[0], "s.a || s.n & 3 = t.c"))
    assert got == {"row_count": 1} if engine[0] == "duckdb" else isinstance(got, str)


@pytest.mark.parametrize("stored", STORED)
def test_a_current_row_rule_keeps_the_text_of_its_dialect(stored: str) -> None:
    """A rule is SQL of the source's engine, so no parentheses of another reading go in it."""
    doc = _entity("item", {"id": "INTEGER", "a": "TEXT", "n": "INTEGER"}).model_dump(
        by_alias=True, exclude_none=True
    )
    doc["keys"]["current_row_rule"] = "a || n & 3 = 'A2'"
    docs, _ = generate({"item": Entity.model_validate(doc)}, {}, {"db": stored})
    (ties,) = (d["sql"] for d in docs if d["probe_kind"] == "current_row_ties")
    assert """"a" || "n" & 3 = 'A2'""" in ties


@pytest.mark.parametrize("stored", STORED)
def test_a_rollup_reads_its_measure_the_same_way(engine: tuple[str, Run], stored: str) -> None:
    """``LENGTH(CONCAT(a, n & 3))`` is 2 for item 1, which stands alone, so it equals its sum."""
    layer = Layer.model_validate(
        {
            "kind": "layer",
            "id": "texts",
            "purpose": "Lengths of texts.",
            "consumer": "report",
            "status": "draft",
            "entities": [{"entity": "item", "current_row_rule": "not_applicable"}],
            "measures": [
                {
                    "id": "length",
                    "meaning": "The length of the text.",
                    "expression": "LENGTH(CONCAT(item.a, item.n & 3))",
                    "aggregation": "sum",
                    "grain": {"entity": "item", "fields": ["id"]},
                    "rollups": [{"hierarchy": "item.to-item", "field": "id"}],
                }
            ],
        }
    )
    fields = {"id": "INTEGER", "a": "TEXT", "n": "INTEGER"}
    item = _entity("item", fields, "item.id + 1 = item.id", "item")
    docs, _ = generate({"item": item}, {}, {"db": stored}, layers={"texts": layer})
    (doc,) = (d for d in docs if d["probe_kind"] == "rollup")
    got = _counted(engine, Probe.model_validate(doc))
    assert isinstance(got, dict)
    assert (got["parents_compared"], got["exact"], got["beyond"]) == (1, 1, 0)


@pytest.mark.parametrize(
    ("stored", "join", "text"),
    [
        (
            "duckdb",
            "REGEXP_LIKE(target.c, CONCAT(item.n & 3, item.a))",
            '("t"."c", "s"."n" & 3 || "s"."a")',
        ),
        (
            "duckdb",
            "STR_SPLIT(target.c, '')[CONCAT(item.n & 3, item.m)] = item.a",
            '["s"."n" & 3 || "s"."m"]',
        ),
        (
            "sqlite",
            "DATETIME(CONCAT(item.n & 3, item.a)) = target.c",
            'DATETIME("s"."n" & 3 || "s"."a")',
        ),
    ],
)
def test_a_first_argument_in_a_function_keeps_its_text(stored: str, join: str, text: str) -> None:
    assert text in _probes(join, stored)[MATCH].sql


@pytest.mark.parametrize("operand", ["item.n & 3", "item.n << 3"])
def test_a_collated_text_join_has_a_value(engine: tuple[str, Run], operand: str) -> None:
    probe = _probes(f'CONCAT(item.a, {operand}) COLLATE "C" = target.c', "duckdb")[MATCH]
    assert _counted(engine, probe) == ONE


def test_a_concat_read_as_a_list_of_arguments_is_written() -> None:
    join = "MATCH_AGAINST(target.c, CONCAT(item.a, item.n & 3)) AND item.a = target.c"
    assert '"s"."n" & 3) @@ "t"."c"' in _probes(join, "postgres")[MATCH].sql


def test_a_long_chain_is_read() -> None:
    join = "item.n & 3 || " + " || ".join(["item.a"] * 1500) + " = target.c"
    assert '"s"."n" & 3 || "s"."a" || "s"."a"' in _probes(join, "postgres")[MATCH].sql


def test_a_text_join_with_a_time_zone_is_one_operand() -> None:
    join = "CONCAT(item.a, item.n & 3) AT TIME ZONE 'UTC' = target.c"
    text = """("s"."a" || ("s"."n" & 3)) AT TIME ZONE 'UTC'"""
    assert text in _probes(join, "postgres")[MATCH].sql


@pytest.mark.parametrize(
    "text_join",
    [
        'item.a || CONCAT(item.n & 3, item.a) COLLATE "C" = target.c',
        "item.a || CONCAT(item.n & 3, item.a)[2] = target.c",
        "item.a OPERATOR(pg_catalog.||) CONCAT(item.n & 3, item.a) = target.c",
        "item.a || CONCAT(item.n & 3, item.a) <-> 'x' = target.c",
        "NOW() AT TIME ZONE CONCAT(item.n & 3, item.a) = target.c",
    ],
    ids=["collate", "subscript", "named operator", "distance", "time zone"],
)
def test_an_operator_around_the_concat_does_not_hide_what_stands_before(text_join: str) -> None:
    sql = _probes(text_join, "postgres")[MATCH].sql
    assert '(("s"."n" & 3) || "s"."a")' in sql


@pytest.mark.parametrize("stored", STORED)
def test_a_subscript_reads_the_whole_text_join(engine: tuple[str, Run], stored: str) -> None:
    """DuckDB takes a character of the text; PostgreSQL has no subscript for one."""
    probe = _probes("CONCAT(item.a, item.n & 3)[1] = target.c", stored)[MATCH]
    assert '("s"."a" || ("s"."n" & 3))[1]' in probe.sql
    if engine[0] == "duckdb":
        assert _counted(engine, probe) == ONE
