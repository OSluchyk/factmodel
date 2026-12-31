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

Count = Callable[[Probe], dict[str, Any] | str]


def _count(engine: str, url: str) -> Count:
    def count(probe: Probe) -> dict[str, Any] | str:
        sql = render(probe, engine)
        assert sql is not None
        (row,) = measure(url, [(probe.id, sql)])
        return dict(row["measurement"]) if "measurement" in row else FAILED

    return count


@pytest.fixture(scope="module")
def on_duckdb(tmp_path_factory: pytest.TempPathFactory) -> Count:
    import duckdb

    path = tmp_path_factory.mktemp("regexp") / "x.duckdb"
    with duckdb.connect(str(path)) as conn:
        for statement in ROWS:
            conn.execute(statement.format(""))
    return _count("duckdb", f"duckdb:///{path}")


@pytest.fixture(scope="module")
def on_postgres() -> Iterator[Count]:
    if not PG_DSN:
        pytest.skip("needs FACT_PG_DSN")
    import psycopg

    schema = f"f_{uuid.uuid4().hex[:8]}"
    url = PG_DSN.replace("postgresql://", "postgresql+psycopg://", 1)
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}".encode())
        try:
            for statement in ROWS:
                conn.execute(statement.format(f"{schema}.").encode())

            def count(probe: Probe) -> dict[str, Any] | str:
                # the probe names its tables without a schema, so its text is the same in each run
                sql = render(probe, "postgres")
                assert sql is not None
                for table in ("item", "target"):
                    sql = sql.replace(f'"{table}" AS', f'"{schema}"."{table}" AS')
                (row,) = measure(url, [(probe.id, sql)])
                return dict(row["measurement"]) if "measurement" in row else FAILED

            yield count
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE".encode())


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


def test_a_second_call_that_begins_a_text_join_of_its_own(
    on_postgres: Count, on_duckdb: Count
) -> None:
    """PostgreSQL joins no two truth values, so the inner join needs parentheses too. The text
    stored for DuckDB, which needs none and stays as it was, has lost the inner join: PostgreSQL
    refuses it, and does not count other rows than DuckDB."""
    join = f"{ID}{CALL} || CONCAT(REGEXP_LIKE(item.s, target.q), 'y') = 'truetruey'"
    right = _named((7, 3, 3, 7))
    assert on_postgres(_probe(join, "postgres")) == right
    assert on_duckdb(_probe(join, "duckdb")) == right
    assert on_postgres(_probe(join, "duckdb")) == FAILED


@pytest.mark.parametrize(
    ("one", "other"),
    [
        (f"{ID}'x' || {CALL} = target.c", f"{ID}REGEXP_LIKE('x' || item.s, target.p) = target.c"),
        (NO_VALUE, LEFT),
    ],
    ids=["D1", "D2"],
)
def test_two_meanings_have_two_fingerprints(one: str, other: str) -> None:
    assert fingerprint(_probe(one, "postgres")) != fingerprint(_probe(other, "postgres"))


@pytest.mark.parametrize(
    ("join", "explicit"),
    [
        (
            "REGEXP_LIKE(item.s, CONCAT('^', target.id || item.id))",
            "REGEXP_LIKE(item.s, (CONCAT('^', (target.id || item.id))))",
        ),
        (
            f"CONCAT('x', target.id || {CALL}) = target.c",
            f"CONCAT('x', (target.id || ({CALL}))) = target.c",
        ),
        (
            f"CONCAT('x', ({CALL}) || REGEXP_LIKE(item.s, target.q)) = target.c",
            f"CONCAT('x', (({CALL}) || (REGEXP_LIKE(item.s, target.q)))) = target.c",
        ),
        (
            "REGEXP_LIKE(CONCAT('^', target.id || item.id), target.p || target.q)",
            "REGEXP_LIKE(CONCAT('^', (target.id || item.id)), (target.p || target.q))",
        ),
    ],
    ids=["two numbers in a pattern", "a number and a call", "two calls", "in the subject"],
)
def test_an_inner_text_join_stays_one_operand(on_postgres: Count, join: str, explicit: str) -> None:
    """The inner join has no value on PostgreSQL, and has one when its operands are joined to the
    text before it one by one."""
    probe = _probe(ID + join, "postgres")
    assert probe.sql == _probe(ID + explicit, "postgres").sql
    assert on_postgres(probe) == FAILED


def test_a_probe_stored_for_sqlite_keeps_its_order(on_postgres: Count) -> None:
    """SQLite gets the call as an operator too, so the stored text has no reading to correct."""
    assert on_postgres(_probe(LEFT, "sqlite")) == _named(CONTROLS["L1"][1])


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


def _set_layer(root: Path, place: str, match: str) -> None:
    """Put the condition in the measure of the layer or in the concept that suppresses a row."""
    path = root / rollups.measured.LAYER
    text = path.read_text(encoding="utf-8")
    if place == "measure":
        value = f'"CASE WHEN {match} THEN employment END"'
        text = text.replace("expression: employment.employment", f"expression: {value}")
    elif place == "suppressed predicate":
        concept = f'- id: hidden\n  meaning: A hidden row.\n  predicate: "{match}"\nmeasures:\n'
        text = text.replace("measures:\n", concept)
        text = text.replace("field: area_code}", "field: area_code, suppressed: hidden}")
    path.write_text(text, encoding="utf-8")


@pytest.mark.parametrize("place", ["hierarchy", "measure", "suppressed predicate"])
def test_a_rollup_gets_the_same_parentheses(tmp_path: Path, place: str) -> None:
    """Its texts are neutral too: each is written as if the author gave the parentheses."""
    texts = []
    for name, pattern in (("plain", "'^' || {0}"), ("explicit", "('^' || {0})")):
        joined = pattern.format(rollups.PARENT)
        match = f"REGEXP_LIKE({rollups.CHILD}, {joined}) AND " if place == "hierarchy" else ""
        (tmp_path / name).mkdir()
        root = rollups._with_rollup(tmp_path / name, rollups.IN_AREA, match + rollups.PREFIX)
        _set_layer(root, place, f"REGEXP_LIKE(area_code, {pattern.format('area_code')})")
        rollups._generate(root)
        texts.append(rollups._probe_file(root, rollups.IN_AREA).read_text(encoding="utf-8"))
    assert "~ ('^' ||" in " ".join(texts[0].split())
    assert texts[0] == texts[1]
