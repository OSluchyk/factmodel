"""A probe keeps the reading of a negated part before a comparison (D-017, D-033).

The neutral dialect reads ``x NOT IN (1) < y`` as ``(x NOT IN (1)) < y``. sqlglot writes that tree
as ``NOT x IN (1) < y``, which every engine reads as ``NOT (x IN (1) < y)``, so a probe counted
other rows. The cases F are such conditions; the cases C have a text that was right, and keep it.
"""

import os
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
import sqlglot
from sqlalchemy import create_engine, text
from sqlglot import exp

from factmodel.adapters.sql import measure
from factmodel.core import roles
from factmodel.model import joins
from factmodel.model.types import Entity, Probe
from factmodel.probes import fingerprint, generate, render
from tests.export.test_dbt_joins import _copy

PG_DSN = os.environ.get("FACT_PG_DSN")
DIALECTS = ("sqlite", "duckdb", "postgres")
ENGINES = (
    "sqlite",
    "duckdb",
    pytest.param("postgres", marks=pytest.mark.skipif(not PG_DSN, reason="needs FACT_PG_DSN")),
)
FIELDS = {"id": "INTEGER", "t": "TEXT", "j": "INTEGER", "k": "INTEGER"}
FIELDS |= {"flag": "BOOLEAN", "off": "BOOLEAN"}
N = "item.j NOT IN (0, 1)"
NB = "item.j NOT BETWEEN 0 AND 1"
A = f"{N} < item.off"
B = "NOT item.j IN (0, 1) < item.off"  # the text of A before, which negates the comparison


def _tables(url: str) -> str:
    """Ten rows: j is 0 for the first four and 5 for the others, k is 1."""
    engine = create_engine(url)
    with engine.begin() as con:
        columns = ", ".join(f"{name} {kind}" for name, kind in FIELDS.items())
        con.execute(text(f"CREATE TABLE item ({columns})"))
        con.execute(text("CREATE TABLE target (id INTEGER, lim BOOLEAN)"))
        for i in range(1, 11):
            t, j = ("8", 0) if i <= 4 else ("7", 5)
            flag, off = i in (3, 4, 7, 8, 9, 10), i in (2, 4, 6, 8)
            con.execute(text(f"INSERT INTO item VALUES ({i}, '{t}', {j}, 1, {flag}, {off})"))
            con.execute(text(f"INSERT INTO target VALUES ({i}, {off})"))
    engine.dispose()
    return url


@pytest.fixture(scope="module")
def urls(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, str]]:
    folder = tmp_path_factory.mktemp("negated")
    found = {
        "sqlite": _tables(f"sqlite:///{folder}/x.sqlite"),
        "duckdb": _tables(f"duckdb:///{folder}/x.duckdb"),
    }
    if not PG_DSN:
        yield found
        return
    dsn = PG_DSN.replace("postgresql://", "postgresql+psycopg://", 1)
    schema = f"negated_{uuid.uuid4().hex[:12]}"
    admin = create_engine(dsn)
    with admin.begin() as con:
        con.execute(text(f"CREATE SCHEMA {schema}"))
    try:
        option = "options=" + quote(f"-csearch_path={schema}")
        found["postgres"] = _tables(f"{dsn}{'&' if '?' in dsn else '?'}{option}")
        yield found
    finally:
        with admin.begin() as con:
            con.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


def _entity(name: str, fields: dict[str, str], join: str | None, rule: str | None) -> Entity:
    doc: dict[str, Any] = {
        "kind": "entity",
        "id": name,
        "physical_name": name,
        "source": "db",
        "grain": f"one row per {name}",
        "class": "data",
        "status": "draft",
        "keys": {"primary": ["id"], "current_row_rule": rule},
        "evidence": ["ev-catalog"],
        "fields": [
            {"name": n, "type": t, "nullable": True, "meaning": f"The {n}."}
            for n, t in fields.items()
        ],
    }
    if join:
        link = {"key": "to-target", "to": "target", "join": join, "meaning": "Its target."}
        link |= {"mechanism": "inferred_join", "cardinality": "many_to_one"}
        doc["relationships"] = [link | {"evidence": ["ev-catalog"]}]
    return Entity.model_validate(doc)


def _generated(stored: str, join: str | None = None, rule: str | None = None) -> dict[str, Probe]:
    entities = {
        "target": _entity("target", {"id": "INTEGER", "lim": "BOOLEAN"}, None, None),
        "item": _entity("item", FIELDS, join, rule),
    }
    docs, _ = generate(entities, {}, {"db": stored})
    return {doc["probe_kind"]: Probe.model_validate(doc) for doc in docs}


def _joined(stored: str, condition: str) -> Probe:
    return _generated(stored, join=f"item.id = target.id AND {condition}")["join_match"]


def _by_hand(stored: str, query: str) -> Probe:
    doc = {"kind": "probe", "id": "by-hand", "probe_kind": "row_count", "entity": "item"}
    return Probe.model_validate(doc | {"fact": "item", "dialect": stored, "sql": query})


def _where(stored: str, condition: str) -> Probe:
    return _by_hand(stored, f"SELECT COUNT(*) AS row_count FROM item WHERE {condition}")


def _measured(urls: dict[str, str], engine: str, probe: Probe) -> dict[str, Any]:
    sql = render(probe, engine)
    assert sql is not None
    (row,) = measure(urls[engine], [(probe.id, sql)])
    assert "measurement" in row, row
    found: dict[str, Any] = row["measurement"]
    return found


def _bare(tree: exp.Expr) -> exp.Expr:
    """A tree without its parentheses, its table names and its quotes."""
    tree = exp.Paren(this=tree.copy())
    for paren in list(tree.find_all(exp.Paren)):
        if paren is not tree:
            paren.replace(paren.this)
    for column in tree.find_all(exp.Column):
        column.set("table", None)
    for name in tree.find_all(exp.Identifier):
        name.set("quoted", False)
    inner: exp.Expr = tree.this
    return inner


def _reads(sql: str, dialect: str | None, condition: str) -> bool:
    """Whether a text, read in its dialect, holds the tree of a condition of the neutral dialect."""
    want = _bare(sqlglot.parse_one(condition))
    return any(node == want for node in _bare(sqlglot.parse_one(sql, read=dialect)).walk())


JOINS = [
    pytest.param(A, 2, id="F1"),
    pytest.param(f"{NB} < item.off", 2, id="F8"),
    pytest.param(f"{N} < item.j NOT IN (5)", 4, id="F13"),
    pytest.param(f"NOT {N} < item.off", 8, id="F14"),
    pytest.param(f"CASE WHEN {N} < item.off THEN 1 ELSE 0 END = 1", 2, id="F16"),
    pytest.param(f"COALESCE({N} < item.off, TRUE)", 2, id="F17"),
    pytest.param(f"item.flag = {N} < item.off", 4, id="F23"),
    pytest.param(f"{N} >= item.flag < item.off", 1, id="F26"),
    # with parentheses around the negated part alone, SQLite reads ((NOT ...) < item.t) LIKE '8'
    pytest.param(f"{N} < item.t LIKE '8'", 4, id="F-beside-like"),
    pytest.param(f"({N}) < item.off", 2, id="C1"),
    pytest.param(B, 8, id="C2"),
    pytest.param(f"item.flag = {N}", 6, id="C4"),
    pytest.param(f"{N} = item.flag", 6, id="C6"),
    pytest.param(f"item.flag = {N} = item.off", 4, id="C16"),
    pytest.param(f"item.flag > {N} > item.off", 1, id="C17"),
]


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(("condition", "rows"), JOINS)
def test_the_probe_of_a_join_counts_the_rows_of_the_condition(
    condition: str, rows: int, engine: str, urls: dict[str, str]
) -> None:
    probe = _joined(engine, condition)
    assert _measured(urls, engine, probe)["source_rows"] == rows
    assert render(probe, engine) == probe.sql


@pytest.mark.parametrize(
    ("condition", "rows"),
    [
        (f"{N} = ALL(ARRAY[item.flag])", 6),
        (f"{N} < SOME(ARRAY[item.off])", 2),
        (f"{N} < ANY(ARRAY[item.off])", 2),
        (f"{N} = ANY(ARRAY[TRUE]) >= item.off", 8),
        (f"{N} = ANY(ARRAY[TRUE]) IN (TRUE)", 6),
        (f"{N} = ANY(ARRAY[TRUE]) BETWEEN FALSE AND item.off", 6),
    ],
)
@pytest.mark.skipif(not PG_DSN, reason="needs FACT_PG_DSN")
def test_a_quantifier_beside_a_negated_part_runs(
    condition: str, rows: int, urls: dict[str, str]
) -> None:
    assert _measured(urls, "postgres", _joined("postgres", condition))["source_rows"] == rows


def test_a_condition_in_a_list_comprehension(urls: dict[str, str]) -> None:
    query = (
        "SELECT SUM(LEN([1 FOR v IN [1, 5] IF v NOT IN (1) < FALSE]))::INT AS row_count FROM item"
    )
    assert _measured(urls, "duckdb", _by_hand("duckdb", query))["row_count"] == 0
    query = "SELECT SUM([v NOT IN (1) < FALSE FOR v IN [1, 5]][1]::INT)::INT AS row_count FROM item"
    assert _measured(urls, "duckdb", _by_hand("duckdb", query))["row_count"] == 0


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("stored", DIALECTS)
def test_a_probe_stored_in_one_dialect_is_right_on_another(
    stored: str, engine: str, urls: dict[str, str]
) -> None:
    assert _measured(urls, engine, _joined(stored, A))["source_rows"] == 2
    assert _measured(urls, engine, _where(stored, A))["row_count"] == 2


ACROSS = {"source_rows": 10, "orphans_left": 8, "orphans_right": 8, "target_rows": 10}
TARGET = {"source_rows": 10, "orphans_left": 9, "orphans_right": 0, "target_rows": 1}


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(
    ("condition", "match", "read"),
    [
        pytest.param(f"{N} < target.lim", ACROSS, 2, id="F30"),
        pytest.param("target.id NOT IN (1, 2) < target.lim", TARGET, 1, id="F40"),
    ],
)
def test_a_condition_that_reads_the_target(
    condition: str, match: dict[str, int], read: int, engine: str, urls: dict[str, str]
) -> None:
    made = _generated(engine, join=f"item.id = target.id AND {condition}")
    assert _measured(urls, engine, made["join_match"]) == match
    assert _measured(urls, engine, made["fan_out"])["rows_read"] == read


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(
    ("rule", "rows"), [pytest.param(A, 2, id="F1"), pytest.param(B, 8, id="C2")]
)
def test_the_probe_of_a_current_row_rule(
    rule: str, rows: int, engine: str, urls: dict[str, str]
) -> None:
    probe = _generated(engine, rule=rule)["current_row_ties"]
    assert _measured(urls, engine, probe)["rows_read"] == rows


BY_HAND = [
    pytest.param(f"SELECT COUNT(*) AS row_count FROM item WHERE {A}", 2, id="F1"),
    pytest.param(f"SELECT COUNT(*) AS row_count FROM item WHERE {B}", 8, id="C2"),
    pytest.param(
        f"SELECT SUM(CASE WHEN {A} THEN 1 ELSE 0 END) AS row_count FROM item", 2, id="F1-in-case"
    ),
    pytest.param(
        f"SELECT COUNT(*) FILTER (WHERE {A}) AS row_count FROM item", 2, id="F1-in-filter"
    ),
    pytest.param(
        f"SELECT COUNT(*) AS row_count FROM item JOIN target ON item.id = target.id AND {A}",
        2,
        id="F1-in-on",
    ),
    pytest.param(
        f"WITH c AS (SELECT id FROM item GROUP BY id, j, off HAVING {A}) "
        "SELECT COUNT(*) AS row_count FROM c",
        2,
        id="F1-in-having-of-a-cte",
    ),
]


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(("query", "rows"), BY_HAND)
def test_a_probe_written_by_hand(query: str, rows: int, engine: str, urls: dict[str, str]) -> None:
    assert _measured(urls, engine, _by_hand(engine, query))["row_count"] == rows


@pytest.mark.parametrize("make", [_joined, _where], ids=["F1-generated", "F1-by-hand"])
def test_two_conditions_are_two_probes(make: Any) -> None:
    """D-033: one fingerprint for each condition, whatever dialect stores the probe."""
    one, other = ({fingerprint(make(stored, c)) for stored in DIALECTS} for c in (A, B))
    assert len(one) == len(other) == 1
    assert one != other


MATCH = (
    'SELECT (SELECT COUNT(*) FROM "item" AS "s" WHERE NOT "s"."id" IS NULL AND {0}) AS '
    '"source_rows", (SELECT COUNT(*) FROM "item" AS "s" WHERE (NOT "s"."id" IS NULL AND {0}) AND '
    'NOT EXISTS(SELECT 1 FROM "target" AS "t" WHERE "s"."id" = "t"."id" AND {0})) AS '
    '"orphans_left", (SELECT COUNT(*) FROM "target" AS "t" WHERE NOT EXISTS(SELECT 1 FROM "item" '
    'AS "s" WHERE "s"."id" = "t"."id" AND {0})) AS "orphans_right", (SELECT COUNT(*) FROM '
    '"target" AS "t") AS "target_rows"'
)


@pytest.mark.parametrize("stored", DIALECTS)
@pytest.mark.parametrize(
    ("condition", "written", "print_"),
    [
        pytest.param(
            f"({N}) < item.off",
            '(NOT "s"."j" IN (0, 1)) < "s"."off"',
            "93009b63d29170da7d95272e8db947ffbcb8fc8144969f8b1080026badba015e",
            id="C1",
        ),
        pytest.param(
            B,
            'NOT "s"."j" IN (0, 1) < "s"."off"',
            "3ec2a0f268b0f4a8c33353f1210494d43e0f1e641b0dca98eb7456215ab9791f",
            id="C2",
        ),
        pytest.param(
            f"item.flag = {N}",
            '"s"."flag" = NOT "s"."j" IN (0, 1)',
            "c1934c1737a94243d83d93b5ae20fff151c41af3c1a85089697b130969be412d",
            id="C4",
        ),
    ],
)
def test_a_text_that_was_right_stays(
    condition: str, written: str, print_: str, stored: str
) -> None:
    """The results that a model holds for such a probe go on to stand."""
    probe = _joined(stored, condition)
    assert probe.sql == MATCH.format(written)
    assert fingerprint(probe) == f"sha256:{print_}"


def _of_a_role(join: str) -> str | None:
    rel = _entity("item", FIELDS, join, None).relationships[0]
    return roles._between(rel, "item", "near", "far")


@pytest.mark.parametrize(
    ("join", "want"),
    [
        pytest.param(
            f"item.id = target.id AND {N} < target.lim",
            "near.id = far.id AND near.j NOT IN (0, 1) < far.lim",
            id="F41",
        ),
        pytest.param(
            "\"item\".id = target.id AND item.t = 'item.t' AND item.j NOT IN (0) < target.lim; --x",
            "near.id = far.id AND near.t = 'item.t' AND near.j NOT IN (0) < far.lim; --x",
            id="F41-quotes-and-an-ending",
        ),
        pytest.param(  # the line comment ends at the line break, before the ending
            "item.id = target.id AND item.j NOT IN (0) < target.lim -- a\r; /* b\r c */",
            "near.id = far.id AND near.j NOT IN (0) < far.lim -- a\r; /* b\r c */",
            id="F41-a-line-comment-before-the-ending",
        ),
        pytest.param(
            "item.id = target.id AND item.j NOT IN (0) < target.lim;",
            "near.id = far.id AND near.j NOT IN (0) < far.lim;",
            id="F41-a-semicolon-at-the-end",
        ),
        pytest.param(  # with no space in front it would be read as the equality form
            """item.id = target.id AND"item".j/**/NOT/**/IN('0.5') = target.lim""",
            " near.id = far.id AND near.j/**/NOT/**/IN('0.5') = far.lim",
            id="F41-like-the-equality-form",
        ),
        pytest.param(
            "item.j/**/NOT/**/IN('0.5') = target.lim ;",
            "near.j/**/NOT/**/IN('0.5') = far.lim ;",
            id="F41-like-the-equality-form-with-an-ending",
        ),
        pytest.param(  # the quotes alone part the entity from the word before it
            """item.id = target.id AND"item".j NOT IN (0) = CASE WHEN"target".lim THEN 1 END""",
            "near.id = far.id AND near.j NOT IN (0) = CASE WHEN far.lim THEN 1 END",
            id="F41-no-space-before-the-quotes",
        ),
        pytest.param(
            f"item.id = target.id AND item.true IS NULL AND {N} < target.lim",
            "near.id = far.id AND near.true IS NULL AND near.j NOT IN (0, 1) < far.lim",
            id="F41-field-named-true",
        ),
        pytest.param(  # the loader names the field without an entity
            "item.id = target.id AND k = 1",
            "near.id = far.id AND far.k = 1",
            id="C-field-without-an-entity",
        ),
        pytest.param(
            "item.id = target.id AND k NOT IN (1) < target.lim",
            "near.id = far.id AND (NOT far.k IN (1)) < far.lim",
            id="F41-field-without-an-entity",
        ),
        pytest.param(
            f"item.id = target.id AND ({N}) < target.lim",
            "near.id = far.id AND (NOT near.j IN (0, 1)) < far.lim",
            id="C42",
        ),
    ],
)
def test_the_join_of_a_layer_that_reads_by_role(join: str, want: str) -> None:
    assert _of_a_role(join) == want
    assert joins.parse(want).expression


@pytest.mark.parametrize("stored", DIALECTS)
def test_another_negated_part(stored: str) -> None:
    condition = "item.j NOT OVERLAPS item.k < item.off"
    assert _reads(_joined(stored, condition).sql, stored, condition), "F42"


PART = "qtrly.own_code NOT IN ('7') < qtrly.size_code"


@pytest.mark.parametrize("place", ["F36-measure", "F37-suppressed"])
def test_the_probe_of_a_rollup(place: str, tmp_path: Path) -> None:
    def layer(doc: dict[str, Any]) -> None:
        if place == "F36-measure":
            value = f"CASE WHEN {PART} THEN qtrly.month3_emplvl ELSE 0 END"
            doc["measures"][0]["expression"] = value
        else:
            (concept,) = [c for c in doc["concepts"] if c["id"] == "suppressed"]
            concept["predicate"] = PART

    model = _copy(tmp_path, "qcew", layer=layer)
    dialects = dict.fromkeys(model.sources, "duckdb")
    docs, _ = generate(model.entities, model.sources, dialects, layers=model.layers)
    (rollup,) = [d for d in docs if re.match(r"rollup-employment-month3-.*in-state", d["id"])]
    assert _reads(rollup["sql"], "duckdb", PART)


@pytest.mark.parametrize("stored", DIALECTS)
def test_semicolons_after_a_rule_are_layout(stored: str) -> None:
    probes = [_generated(stored, rule=A + end)["current_row_ties"] for end in ("", ";", ";;")]
    assert len({fingerprint(probe) for probe in probes}) == 1
