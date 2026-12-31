"""A probe on SQLite reads an operation joined to a text as one operand (D-017).

The neutral dialect reads ``a || n + 1`` as ``a || (n + 1)``, and an argument of ``CONCAT`` is one
operand. SQLite binds ``||`` tighter than the arithmetic and bitwise operators of two operands, so
the text for it needs parentheses. Counts are known by construction.
"""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest
import sqlglot
from sqlglot import exp
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import load
from factmodel.model.types import Entity, Layer, Probe
from factmodel.probes import fingerprint, generate, render
from tests.probes.helpers import build_model

DDL = (
    "CREATE TABLE item (id INTEGER PRIMARY KEY, a TEXT, n INTEGER, m INTEGER)",
    "CREATE TABLE target (id INTEGER PRIMARY KEY, c TEXT)",
    "INSERT INTO item VALUES (1, 'A', 2, 5), (2, 'B', 4, 1)",
    "INSERT INTO target VALUES (1, 'A3'), (2, 'A1'), (3, 'A4'), (4, 'A2'), (5, '3A'), (6, '4A'),"
    " (7, 'A7A'), (8, 'A3x'), (9, '2A'), (10, '16A'), (11, '1A'), (12, 'A-2')",
)
MATCH, FAN = "join-match-item-to-target", "fan-out-item-to-target"
STORED = ("sqlite", "duckdb", "postgres")

# item 1 meets one target and item 2 none
ONE = {"source_rows": 2, "orphans_left": 1, "orphans_right": 11, "target_rows": 12}
BOTH = {"source_rows": 2, "orphans_left": 0, "orphans_right": 10, "target_rows": 12}
KEYS = {"max_fan_out": 1, "rows_read": 12}
FROM_SOURCE = {"max_fan_out": 1, "rows_read": 1, "repeated_rows": 0}

JOINED = {
    "plus on the right": "item.a || item.n + 1 = target.c",
    "minus on the right": "item.a || item.n - 1 = target.c",
    "times on the right": "item.a || item.n * 2 = target.c",
    "remainder on the right": "item.a || item.n % 3 = target.c",
    "plus on the left": "item.n + 1 || item.a = target.c",
    "minus on the left": "item.m - item.n || item.a = target.c",
    "times on the left": "item.n * 2 || item.a = target.c",
    "in the middle of a chain": "item.a || item.n + item.m || item.a = target.c",
    "concat, last": "CONCAT(item.a, item.n + 1) = target.c",
    "concat, middle": "CONCAT(item.a, item.n + 1, 'x') = target.c",
    "concat in a chain": "CONCAT(item.a, CONCAT(item.n + item.m, item.a)) = target.c",
    "and on the left": "item.n & 3 || item.a = target.c",
    "or on the left": "item.n | 1 || item.a = target.c",
    "shift left on the left": "item.n << 3 || item.a = target.c",
    "shift right on the left": "item.n >> 1 || item.a = target.c",
    "right of the equality": "target.c = item.a || item.n + 1",
    "beside a range": "item.a || item.n + 1 = target.c AND item.m >= target.id",
    "on the target side": "SUBSTRING(target.c, 1, 1) || target.id - 2 = item.a || item.n",
    "in a function": "UPPER(item.a || item.n + 1) = target.c",
    "a text join in the operand": "item.a || item.n - 3 + LENGTH(item.a || item.n + 1) = target.c",
    # sqlglot writes these functions for SQLite as their first argument alone
    "concat of one": "item.a || CONCAT(item.n + 1) = target.c",
    "greatest of one": "item.a || GREATEST(item.n + 1) = target.c",
    "least in greatest": "item.a || GREATEST(LEAST(item.n + 1)) = target.c",
    "greatest of a collate": "item.a || GREATEST(item.n + 1 COLLATE NOCASE) = target.c",
    "collate on the right": "item.a || item.n + 1 COLLATE NOCASE = target.c",
    "collate on the left": "item.n + 1 COLLATE NOCASE || item.a = target.c",
}
# joins that SQLite read as meant: the text of the condition, and the counts
KEPT: dict[str, tuple[str, str, dict[str, int]]] = {
    "two columns": ("item.a || item.n = target.c", '"s"."a" || "s"."n" = "t"."c"', ONE),
    "cast": (
        "item.a || CAST(item.n + 1 AS TEXT) = target.c",
        '"s"."a" || CAST("s"."n" + 1 AS TEXT) = "t"."c"',
        ONE,
    ),
    "unary minus": ("item.a || -item.n = target.c", '"s"."a" || -"s"."n" = "t"."c"', ONE),
    "parentheses": (
        "item.a || (item.n + 1) = target.c",
        '"s"."a" || ("s"."n" + 1) = "t"."c"',
        ONE,
    ),
    "function": (
        "item.a || ABS(item.n + 1) = target.c",
        '"s"."a" || ABS("s"."n" + 1) = "t"."c"',
        ONE,
    ),
    "concat_ws": (
        "CONCAT_WS('', item.a, item.n + 1) = target.c",
        """CONCAT_WS('', "s"."a", "s"."n" + 1)""",
        ONE,
    ),
    "greatest in a function": (
        "item.a || ABS(GREATEST(item.n + 1)) = target.c",
        '"s"."a" || ABS("s"."n" + 1) = "t"."c"',
        ONE,
    ),
    "greatest in parentheses": (
        "item.a || (GREATEST(item.n + 1)) = target.c",
        '"s"."a" || ("s"."n" + 1) = "t"."c"',
        ONE,
    ),
    "greatest in a cast": (
        "item.a || CAST(GREATEST(item.n + 1) AS TEXT) = target.c",
        '"s"."a" || CAST("s"."n" + 1 AS TEXT) = "t"."c"',
        ONE,
    ),
    "greatest beside a looser operator": (
        "item.a || ABS(GREATEST(item.n * 1) + 1) = target.c",
        '"s"."a" || ABS("s"."n" * 1 + 1) = "t"."c"',
        ONE,
    ),
    "comparison in a case": (
        "item.a || CASE WHEN item.n + 1 = 3 THEN 3 END = target.c",
        '"s"."a" || CASE WHEN "s"."n" + 1 = 3 THEN 3 END = "t"."c"',
        ONE,
    ),
    "greatest and no text join": (
        "GREATEST(item.n + 1) = target.id",
        '"s"."n" + 1 = "t"."id"',
        BOTH,
    ),
    "no text join": (
        "item.n + item.m * 2 = target.id",
        '"s"."n" + "s"."m" * 2 = "t"."id"',
        BOTH,
    ),
    "bitwise after the join": (
        "item.a || item.n & 3 = target.id - 1",
        '"s"."a" || "s"."n" & 3 = "t"."id" - 1',
        # a text is 0 as a number, so both items meet target 1
        {"source_rows": 2, "orphans_left": 0, "orphans_right": 11, "target_rows": 12},
    ),
}
WRITTEN_BY_HAND = {
    "duckdb, on the right": ("duckdb", "s.a || s.n + 1 = t.c"),
    "postgres, on the right": ("postgres", "s.a || s.n + 1 = t.c"),
    "duckdb, on the left": ("duckdb", "s.n + 1 || s.a = t.c"),
}


@pytest.fixture(scope="module")
def sqlite() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(":memory:")
    for statement in DDL:
        conn.execute(statement)
    yield conn
    conn.close()


def _counted(conn: Any, sql: str | None) -> dict[str, Any]:
    assert sql is not None
    cursor = conn.execute(sql)
    (row,) = cursor.fetchall()
    return dict(zip([column[0] for column in cursor.description], row, strict=True))


def _entity(
    eid: str,
    fields: dict[str, str],
    join: str | None = None,
    to: str = "",
    rule: str | None = None,
) -> Entity:
    doc: dict[str, Any] = {
        "kind": "entity",
        "id": eid,
        "physical_name": eid,
        "source": "db",
        "grain": f"one row per {eid}",
        "class": "data",
        "status": "draft",
        "keys": {"primary": ["id"]} | ({"current_row_rule": rule} if rule else {}),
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


ITEM = {"id": "INTEGER", "a": "TEXT", "n": "INTEGER", "m": "INTEGER"}


def _probes(join: str, stored: str) -> dict[str, Probe]:
    entities = {
        "target": _entity("target", {"id": "INTEGER", "c": "TEXT"}),
        "item": _entity("item", ITEM, join, "target"),
    }
    docs, skipped = generate(entities, {}, {"db": stored})
    assert skipped == []
    return {d["id"]: Probe.model_validate(d) for d in docs}


def _by_hand(stored: str, where: str) -> Probe:
    return Probe.model_validate(
        {
            "kind": "probe",
            "id": "row-count-item",
            "probe_kind": "row_count",
            "entity": "item",
            "fact": "item",
            "dialect": stored,
            "sql": "SELECT COUNT(*) AS row_count FROM item AS s CROSS JOIN target AS t WHERE "
            + where,
        }
    )


@pytest.mark.parametrize("stored", STORED)
@pytest.mark.parametrize("case", JOINED)
def test_an_operation_in_a_text_join_is_one_operand(
    sqlite: sqlite3.Connection, case: str, stored: str
) -> None:
    probes = _probes(JOINED[case], stored)
    assert _counted(sqlite, render(probes[MATCH], "sqlite")) == ONE
    assert _counted(sqlite, render(probes[FAN], "sqlite")) == (
        FROM_SOURCE if case == "beside a range" else KEYS
    )


def test_a_bitwise_argument_of_concat_is_one_operand(sqlite: sqlite3.Connection) -> None:
    probes = _probes("CONCAT(item.a, item.n & 3) = target.c", "sqlite")
    assert _counted(sqlite, render(probes[MATCH], "sqlite")) == ONE
    assert _counted(sqlite, render(probes[FAN], "sqlite")) == KEYS


@pytest.mark.parametrize("case", WRITTEN_BY_HAND)
def test_a_probe_of_another_dialect_keeps_its_reading(
    sqlite: sqlite3.Connection, case: str
) -> None:
    probe = _by_hand(*WRITTEN_BY_HAND[case])
    assert _counted(sqlite, render(probe, "sqlite")) == {"row_count": 1}


@pytest.mark.parametrize("stored", STORED)
@pytest.mark.parametrize("case", KEPT)
def test_every_other_form_keeps_its_text(
    sqlite: sqlite3.Connection, case: str, stored: str
) -> None:
    join, text, counts = KEPT[case]
    probe = _probes(join, stored)[MATCH]
    sql = render(probe, "sqlite")
    assert text in (probe.sql if "greatest" not in case else sql or "")
    assert sql == sqlglot.parse_one(probe.sql, read=stored).sql(dialect="sqlite", identify=True)
    assert _counted(sqlite, sql) == counts


def test_a_probe_written_for_sqlite_is_read_as_sqlite_reads_it(sqlite: sqlite3.Connection) -> None:
    probe = _by_hand("sqlite", "s.a || s.n + 1 = t.c")
    assert _counted(sqlite, render(probe, "sqlite")) == {"row_count": 0}
    assert '("s"."a" || "s"."n") + 1' in (render(probe, "duckdb") or "")
    written = _by_hand("sqlite", "s.a || (s.n + 1) = t.c")
    assert _counted(sqlite, render(written, "sqlite")) == {"row_count": 1}


def test_a_comparison_beside_a_text_join_in_parentheses(sqlite: sqlite3.Connection) -> None:
    probe = _by_hand("duckdb", "(s.a || s.n) = t.c OR s.n + 1 = t.id")
    assert _counted(sqlite, render(probe, "sqlite")) == {"row_count": 3}


def test_a_concat_that_sqlite_gets_as_a_function_keeps_its_text() -> None:
    probe = _by_hand("duckdb", "CONCAT(s.a, s.n + 1) = t.c")
    assert 'CONCAT("s"."a", "s"."n" + 1) = "t"."c"' in (render(probe, "sqlite") or "")


@pytest.mark.parametrize("stored", ["duckdb", "postgres"])
def test_only_the_text_for_sqlite_changes(stored: str) -> None:
    probe = _probes(JOINED["plus on the right"], stored)[MATCH]
    text = '"s"."a" || "s"."n" + 1 = "t"."c"'
    assert text in probe.sql
    for dialect in ("duckdb", "postgres"):
        assert text in (render(probe, dialect) or "")
    with duckdb.connect() as conn:
        for statement in DDL:
            conn.execute(statement)
        assert _counted(conn, render(probe, "duckdb")) == ONE


def test_every_dialect_but_sqlite_gets_the_text_it_got() -> None:
    probe = _probes(JOINED["plus on the right"], "duckdb")[MATCH]
    tree = sqlglot.parse_one(probe.sql, read="duckdb")
    for dialect in sorted(sqlglot.Dialect.classes):
        same = render(probe, dialect) == tree.sql(dialect=dialect, identify=True)
        assert same == (dialect != "sqlite"), dialect


def test_the_probe_of_a_sqlite_source_holds_the_parentheses() -> None:
    probe = _probes(JOINED["plus on the right"], "sqlite")[MATCH]
    written = _probes("item.a || (item.n + 1) = target.c", "sqlite")[MATCH]
    assert '"s"."a" || ("s"."n" + 1) = "t"."c"' in probe.sql
    assert (probe.sql, fingerprint(probe)) == (written.sql, fingerprint(written))


def test_a_division_in_a_text_join_is_one_operand(sqlite: sqlite3.Connection) -> None:
    """SQLite writes the quotient 1.0, so the text is compared with that."""
    probe = _by_hand("duckdb", "s.a || s.n / 2 = 'A1.0' AND t.id = 1")
    assert _counted(sqlite, render(probe, "sqlite")) == {"row_count": 1}


def test_a_current_row_rule_of_another_dialect_keeps_its_reading(
    sqlite: sqlite3.Connection,
) -> None:
    item = _entity("item", ITEM, rule="a || n + 1 = 'A3'")
    for stored, rows_read in (("duckdb", 1), ("sqlite", 0)):  # SQLite reads (a || n) + 1
        docs, _ = generate({"item": item}, {}, {"db": stored})
        (doc,) = (d for d in docs if d["probe_kind"] == "current_row_ties")
        got = _counted(sqlite, render(Probe.model_validate(doc), "sqlite"))
        assert got == {"tied_keys": 0, "rows_read": rows_read}


LENGTH, PARENT = "LENGTH(item.a || item.m + 5)", "item.id + 1 = item.id"
# parents_compared, exact, suppressed_parents_disclosed_children
ROLLUPS = {
    # LENGTH is 2 for item 2 (B6) and 3 for its child (A10); as (a || m) + 5 it is 1 for both
    "measure": (LENGTH, PARENT, None, (1, 0, 0)),
    "hierarchy": ("item.n", "'x' || item.id + 1 = 'x' || item.id", None, (1, 0, 0)),
    "predicate": ("item.n", PARENT, "item.a || item.n + 1 = 'B5'", (0, 0, 1)),
}


@pytest.mark.parametrize("stored", STORED)
@pytest.mark.parametrize("case", ROLLUPS)
def test_a_rollup_reads_its_texts_the_same_way(
    sqlite: sqlite3.Connection, case: str, stored: str
) -> None:
    """Item 2 is the parent of item 1."""
    expression, join, predicate, counts = ROLLUPS[case]
    rollup = {"hierarchy": "item.to-item", "field": "id"}
    layer: dict[str, Any] = {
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
                "expression": expression,
                "aggregation": "sum",
                "grain": {"entity": "item", "fields": ["id"]},
                "rollups": [rollup],
            }
        ],
    }
    if predicate:
        rollup["suppressed"] = "hidden"
        layer["concepts"] = [{"id": "hidden", "meaning": "Not shown.", "predicate": predicate}]
    item = _entity("item", ITEM, join, "item")
    layers = {"texts": Layer.model_validate(layer)}
    docs, _ = generate({"item": item}, {}, {"db": stored}, layers=layers)
    (doc,) = (d for d in docs if d["probe_kind"] == "rollup")
    got = _counted(sqlite, render(Probe.model_validate(doc), "sqlite"))
    told = ("parents_compared", "exact", "suppressed_parents_disclosed_children")
    assert tuple(got[k] for k in told) == counts


JSON = """JSON_EXTRACT_SCALAR('{"x": 7}', '$.x')"""
# an operand that is written with parentheses now, beside a part that loses its grouping in another
# way: the key that the join names, and the keys that the text gives without that grouping
GROUPED: dict[str, tuple[str, str, list[str]]] = {
    "greatest, times": ("item.a || GREATEST(item.n + 1) * 2 = target.c", "A6", ["A4"]),
    "least, times": ("item.a || LEAST(item.n + 1) * 2 = target.c", "A6", ["A4"]),
    "greatest in concat": ("CONCAT(item.a, GREATEST(item.n + 1) * 2) = target.c", "A6", ["A4"]),
    "greatest on the left": ("2 * GREATEST(item.n + 1) || item.a = target.c", "6A", ["5A"]),
    "greatest, remainder": ("item.a || GREATEST(item.n + 1) % 2 = target.c", "A1", ["A3"]),
    "greatest, minus": ("item.a || item.m - GREATEST(item.n - 1) = target.c", "A4", ["A2"]),
    "greatest in greatest": (
        "item.a || GREATEST(GREATEST(item.n + 1) * 2) = target.c",
        "A6",
        ["A4"],
    ),
    "greatest under a sign": (
        "item.a || item.m * -GREATEST(item.n - 4) = target.c",
        "A10",
        ["A-14", "A-6"],
    ),
    "greatest in parentheses": (
        "item.a || item.n + 1 || (GREATEST(item.n + 1) * 2) = target.c",
        "A36",
        ["A34"],
    ),
    "greatest in a cast": (
        "item.a || item.n + 1 || CAST(GREATEST(item.n + 1) * 2 AS TEXT) = target.c",
        "A36",
        ["A34"],
    ),
    "greatest in another condition": (
        "item.a || item.n + 1 = SUBSTRING(target.c, 1, 2)"
        " AND GREATEST(item.n + 1) * 2 = LENGTH(target.c)",
        "A3xxxx",
        ["A3xx"],
    ),
    "a comparison beside in": (
        "item.a || item.n + 1 || (0 = item.n IN (0, 2)) = target.c",
        "A30",
        ["A31"],
    ),
    "a chain of divisions": (
        "item.a || item.m / 2 / CAST(item.n AS REAL) = target.c",
        "A1.25",
        ["A1.0"],
    ),
    "a longer chain of divisions": (
        "CONCAT(item.a, item.m / 2 / CAST(item.n AS REAL) / 5) = target.c",
        "A0.25",
        ["A0.2"],
    ),
    "a chain of divisions in another condition": (
        "item.a || item.n + 1 = SUBSTRING(target.c, 1, 2)"
        " AND item.m / 2 / CAST(item.n AS REAL) = LENGTH(target.c) / 4",
        "A3xxx",
        ["A3xx"],
    ),
    "a json value": (f"item.a || item.n + 1 || {JSON} = target.c", "A37", ["A3"]),
}
# the text that is stored for the other dialects has lost these groupings already; 5 is item.m
GROUPED_IN_SQLITE: dict[str, tuple[str, str, list[str]]] = {
    "concat of one": ("item.a || CONCAT(item.n + 1) * 2 = target.c", "A6", ["A4"]),
    "a comparison": ("CONCAT(item.a, item.n + 1, item.n = 2) = target.c", "A31", ["A32", "A3"]),
    "a function collate": (
        "item.a || 2 * COLLATE(item.n + 1, 'NOCASE') = target.c",
        "A6",
        ["A5"],
    ),
    "mod under a sign": ("item.a || item.n * -MOD(item.m, 3) = target.c", "A-4", ["A-1"]),
    "mod under a bitwise not": ("item.a || item.n * ~MOD(item.m, 3) = target.c", "A-6", ["A0"]),
    "first of two arguments": (
        "item.a || TIME_STR_TO_TIME(item.n + 1, 'UTC') * 2 = target.c",
        "A6",
        ["A4"],
    ),
    "not in a function that is written as an expression": (
        "CONCAT(item.a, item.n + 1, COALESCE(CONCAT_WS('-', NOT item.m, item.n), 'z')) = target.c",
        "A30-2",
        ["A3z"],
    ),
    "a comparison in mod": (
        "item.a || item.n + 1 || MOD(5, item.n BETWEEN 1 AND 3) = target.c",
        "A30",
        ["A31"],
    ),
    "a json value under a sign": (
        f"item.a || item.n + 1 = SUBSTRING(target.c, 1, 2)"
        f" AND COALESCE(-{JSON}, 0) + item.m = 8 - LENGTH(target.c)",
        "A3xxxxxxxx",
        ["A3x"],
    ),
    "a bitwise not before a concat": (
        "item.a || item.n + 1 || ~CONCAT(item.n - 1, item.m) = target.c",
        "A3-16",
        ["A3-25", "A3-2"],
    ),
    "a logical operation": (
        "CONCAT(item.a, item.n + 1, item.n = 5 OR item.m = 5) = target.c",
        "A31",
        ["A30"],
    ),
    "a scalar function as comparison": (
        "item.a || item.n * GLOB('A*', item.a) = target.c",
        "A2",
        ["A0"],
    ),
    "not": ("CONCAT(item.a, item.n + 1, NOT item.n = 5) = target.c", "A31", ["A30"]),
    "a sign before a concat": (
        "item.a || item.n + 1 = SUBSTRING(target.c, 1, 2)"
        " AND -CONCAT(item.n - 3, item.m) = LENGTH(target.c) + 11",
        "A3xx",
        ["A3", "A3xxxx"],
    ),
}
CASES = [
    (case, *GROUPED[case], stored)
    for case in GROUPED
    for stored in STORED
    # the text for PostgreSQL holds a chain of divisions without the cast that keeps the fraction
    if not ("divisions" in case and stored == "postgres")
]
CASES += [(case, *GROUPED_IN_SQLITE[case], "sqlite") for case in GROUPED_IN_SQLITE]


@pytest.mark.parametrize(
    ("join", "right", "wrong", "stored"),
    [case[1:] for case in CASES],
    ids=[f"{case[0]}-{case[-1]}" for case in CASES],
)
@pytest.mark.parametrize("beside", ["", " AND item.m >= target.id"], ids=["", "range"])
def test_a_join_meets_the_key_it_names_and_no_other(
    join: str, right: str, wrong: list[str], stored: str, beside: str
) -> None:
    probes = _probes(join + beside, stored)
    for key in (right, *wrong):
        orphans, partners = (0, 1) if key == right else (1, 0)
        with sqlite3.connect(":memory:") as conn:
            for statement in DDL[:2]:
                conn.execute(statement)
            conn.execute("INSERT INTO item VALUES (1, 'A', 2, 5)")
            conn.execute("INSERT INTO target VALUES (1, ?)", (key,))
            match = _counted(conn, render(probes[MATCH], "sqlite"))
            fan = _counted(conn, render(probes[FAN], "sqlite"))
        assert (match["orphans_left"], match["orphans_right"]) == (orphans, orphans), key
        if beside:
            assert fan == {"max_fan_out": partners, "rows_read": partners, "repeated_rows": 0}, key


@pytest.mark.parametrize(
    ("condition", "text"),
    [
        ("b LIKE 'x!%' ESCAPE '!'", "\"b\" LIKE 'x!%' ESCAPE '!'"),
        ("NOT b = c", 'NOT "b" = "c"'),
        ("0 = (b LIKE 'x!%' ESCAPE '!')", "0 = (\"b\" LIKE 'x!%' ESCAPE '!')"),
        ("n - 1 + n * 2 / 3 - n = 4", '"n" - 1 + (CAST("n" * 2 AS REAL) / 3) - "n" = 4'),
        ("n & 3 | 1 = 1", '"n" & 3 | 1 = 1'),
        ("CASE WHEN n = 1 THEN 2 END = 2", 'CASE WHEN "n" = 1 THEN 2 END = 2'),
        ("n + 1 > 2 OR a || b = c", '"n" + 1 > 2 OR "a" || "b" = "c"'),
        ("a || b || c = -n", '"a" || "b" || "c" = -"n"'),
        ("n = ANY (SELECT 1)", '"n" = ANY (SELECT 1)'),
    ],
)
def test_a_changed_query_gets_parentheses_only_where_they_are_needed(
    condition: str, text: str
) -> None:
    probe = _by_hand("duckdb", f"{condition} AND a || n + 1 = 'A3'")
    assert f"""WHERE {text} AND "a" || ("n" + 1) = 'A3'""" in (render(probe, "sqlite") or "")


def test_a_long_sum_beside_a_text_join_runs(sqlite: sqlite3.Connection) -> None:
    probe = _by_hand("duckdb", "s.a || " + " + ".join(["s.n"] * 200) + " = 'A400' AND t.id = 1")
    assert _counted(sqlite, render(probe, "sqlite")) == {"row_count": 1}


def test_a_chained_comparison_with_escape_keeps_its_grouping(sqlite: sqlite3.Connection) -> None:
    where = "s.a || s.n + 1 = t.c AND 1 = s.a LIKE 'A' ESCAPE '!'"
    probe = _by_hand("duckdb", where)
    tree = sqlglot.parse_one(probe.sql, read="duckdb")
    assert tree.find(exp.Escape)
    assert _counted(sqlite, render(probe, "sqlite")) == {"row_count": 1}


def test_a_long_condition_is_not_written_for_each_of_its_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = _by_hand("duckdb", " AND ".join(["s.a || s.n + 1 = t.c"] * 100))
    write, calls = exp.Expr.sql, []

    def counted(self: exp.Expr, *args: Any, **kwargs: Any) -> str:
        calls.append(self)
        return write(self, *args, **kwargs)

    monkeypatch.setattr(exp.Expr, "sql", counted)
    assert render(probe, "sqlite")
    assert len([c for c in calls if isinstance(c, exp.And)]) == 0


def test_a_text_without_such_an_operand_keeps_its_lost_grouping() -> None:
    """They are other defects: a text changes only with an operation as operand of a text join."""
    for join in (
        "GREATEST(item.n + 1) * 2 = target.id",
        "item.a || item.n = target.c AND GREATEST(item.n + 1) * 2 = target.id",
        "item.a || -GREATEST(item.n + 1) = target.c",
        "CONCAT(item.a, item.n = 2) = target.c",
    ):
        sql = _probes(join, "duckdb")[MATCH].sql
        plain = sqlglot.parse_one(sql, read="duckdb").sql(dialect="sqlite", identify=True)
        assert render(_probes(join, "duckdb")[MATCH], "sqlite") == plain


@pytest.mark.parametrize(("key", "confirmed"), [("A4", False), ("A6", True)])
def test_intake_confirms_only_the_key_the_join_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, confirmed: bool
) -> None:
    """The probes run at their default bounds: a join to A4 is out of range and cites nothing."""
    root = build_model(tmp_path)
    path = tmp_path / "shop.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            'CREATE TABLE "Customer" ("CustomerId" INTEGER PRIMARY KEY, "EmailHash" TEXT);'
            'CREATE TABLE "Order" ("OrderId" INTEGER PRIMARY KEY, "CustomerId" INTEGER);'
            'CREATE TABLE "CustomerVersion" ("VersionId" INTEGER, "CustomerId" INTEGER,'
            ' "IsCurrent" INTEGER);'
            'INSERT INTO "Order" VALUES (1, 2);'
        )
        conn.execute('INSERT INTO "Customer" VALUES (1, ?)', (key,))
    monkeypatch.setenv("FACT_TEST_SHOP_DSN", f"sqlite:///{path}")
    order = root / "physical" / "entities" / "order.yaml"
    before = order.read_text(encoding="utf-8")
    old = "order.CustomerId = customer.CustomerId"
    assert before.count(old) == 1
    join = "'A' || GREATEST(order.CustomerId + 1) * 2 = customer.EmailHash"
    order.write_text(before.replace(old, json.dumps(join)), encoding="utf-8")

    def cli(*args: str) -> None:
        result = CliRunner().invoke(app, ["probe", *args, "--root", str(root)])
        assert result.exit_code == 0, result.output

    cli("generate")
    cli("run", "--source", "shop", "--date", "2026-10-23")
    cli("intake", str(root / "probes" / "results" / "shop@2026-10-23.jsonl"))
    (relationship,) = load(order).data["relationships"]
    cited = any("join-match-order" in evidence for evidence in relationship["evidence"])
    assert cited == confirmed
