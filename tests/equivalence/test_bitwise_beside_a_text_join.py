"""A text join beside a bitwise operation keeps its reading on PostgreSQL and DuckDB.

The neutral dialect gives ``||`` and the bitwise operators one rank, read from the left, and an
argument of ``CONCAT`` is one operand. PostgreSQL reads the operators the same way, but sqlglot
writes ``CONCAT`` as ``||``. DuckDB binds a bitwise operator tighter than ``||``. What each text has
to give is what the same tree gives on the same engine with parentheses around every operation.
"""

import os
import sqlite3
from typing import Any

import duckdb
import psycopg
import pytest
from sqlglot import exp

from factmodel.equivalence import compare

PG_DSN = os.environ.get("FACT_PG_DSN")
ENGINES = [
    "duckdb",
    pytest.param("postgres", marks=pytest.mark.skipif(not PG_DSN, reason="needs FACT_PG_DSN")),
]
ROWS = "(SELECT 'abc' AS s, '7' AS t, 2 AS i, 5 AS j, 3 AS k) AS item"
REFUSED = "refused"

# a bitwise operation is an argument of CONCAT: PostgreSQL refused these
ARGUMENTS: dict[str, tuple[str, Any]] = {
    "and": ("CONCAT(item.s, item.i & 3)", "abc2"),
    "or": ("CONCAT(item.s, item.i | 1)", "abc3"),
    "left shift": ("CONCAT(item.s, item.i << 3)", "abc16"),
    "right shift": ("CONCAT(item.s, item.j >> 1)", "abc2"),
    "exclusive or": ("CONCAT(item.s, item.i ^ 3)", "abc1"),
    "in the middle": ("CONCAT(item.s, item.i & 3, item.t)", "abc27"),
    "at the end of three": ("CONCAT(item.s, item.t, item.j | 2)", "abc77"),
    "two operators": ("CONCAT(item.s, item.i & 3 | 1)", "abc3"),
    "with arithmetic": ("CONCAT(item.s, item.i & 3 + 1)", "abc0"),
    "with a minus": ("CONCAT(item.s, -item.i & 3)", "abc2"),
    "in a nested call": ("CONCAT(item.s, CONCAT(item.t, item.i & 3))", "abc72"),
    "in a nested call of one": ("CONCAT(item.s, CONCAT(item.i & 3))", "abc2"),
    "call after a join": ("item.t || CONCAT(item.i & 3, item.s)", "72abc"),
    "call before a join": ("CONCAT(item.s, item.i & 3) || item.t", "abc27"),
    "null": ("CONCAT(item.s, NULL & 3)", None),
    "in a function": ("LENGTH(CONCAT(item.s, item.i & 3))", 4),
    "in a case": ("CASE WHEN item.i = 2 THEN CONCAT(item.s, item.i & 3) END", "abc2"),
    "in an aggregate": ("SUM(LENGTH(CONCAT(item.s, item.i & 3)))", 4),
    "before a collation": ('CONCAT(item.s, item.i & 3) COLLATE "C"', "abc2"),
    "bit strings": ("CONCAT(item.s, CAST('11' AS BIT(2)) & CAST('01' AS BIT(2)))", "abc01"),
}
# the same beside an operator that binds tighter, or with an inner call that joins two numbers on
# PostgreSQL: the value of each engine, refused where the text with every parenthesis is
ARGUMENTS_BESIDE: dict[str, tuple[str, Any, Any]] = {
    "last argument, added to": ("item.j + CONCAT('0', item.i & 3)", REFUSED, REFUSED),
    "first argument, added to": ("item.j + CONCAT(item.i & 3, '0')", REFUSED, REFUSED),
    "call in a call, multiplied": ("CONCAT(CONCAT('1', item.i & 3), item.i) * 2", REFUSED, REFUSED),
    "right side of a bitwise operator": ("item.j & CONCAT(item.i & 3, '0')", REFUSED, REFUSED),
    "call in a call of one, multiplied": (
        "CONCAT(CONCAT(item.t, item.i & 3)) * 2",
        REFUSED,
        REFUSED,
    ),
    "deep in the second argument": (
        "item.j + CONCAT('1', item.t || CONCAT(item.t, item.i & 3))",
        REFUSED,
        REFUSED,
    ),
    "minus": ("-CONCAT('1', item.i & 3)", REFUSED, REFUSED),
    "safe divide": ("SAFE_DIVIDE(CONCAT(item.t, item.i & 3), 2)", REFUSED, 36.0),
    "two numbers beside": (
        "CONCAT(item.s, CONCAT(item.j, 2), item.i & 3)",
        "abc522",
        REFUSED,
    ),
    "two numbers with an operator beside": (
        "CONCAT(item.s, item.i & 3, item.i || item.j)",
        "abc225",
        REFUSED,
    ),
    "two numbers between two operations": (
        "CONCAT(item.i & 3, '-', CONCAT(item.j, item.k), item.i | 1)",
        "2-533",
        REFUSED,
    ),
    "call on the right of the operation": (
        "CONCAT(item.s, item.i & CONCAT(item.j, item.t))",
        REFUSED,
        REFUSED,
    ),
    "call in arithmetic in the operation": (
        "CONCAT(item.s, item.i & 3 + CONCAT(item.j, item.t))",
        REFUSED,
        REFUSED,
    ),
    "call with null, added to": (
        "CONCAT(NULL, item.i) + CONCAT(item.i & 3, item.s)",
        REFUSED,
        REFUSED,
    ),
    "first operation after a join": (
        "item.s || CONCAT(item.i & 3, item.j || item.s)",
        "abc25abc",
        "abc25abc",
    ),
    "two numbers after a first operation": (
        "CONCAT(item.s, CONCAT(item.i & 3, '-', CONCAT(item.j, item.k)))",
        "abc2-53",
        REFUSED,
    ),
    "two numbers before the operation": (
        "CONCAT(item.s, item.t || CONCAT(item.j, item.k), item.i & 3)",
        "abc7532",
        REFUSED,
    ),
    "minus before a first operation": ("-CONCAT(item.i & 3, '5')", REFUSED, REFUSED),
    "complement before a first operation": ("~CONCAT(item.i & 3, '5')", REFUSED, REFUSED),
    "multiplied first operation": ("2 * CONCAT(item.i & 3, '5')", REFUSED, REFUSED),
    "first operation subtracted": ("9 - CONCAT(item.i & 3, '5')", REFUSED, REFUSED),
    "collation, multiplied": (
        'CONCAT(CONCAT(item.t, item.i & 3) COLLATE "C", item.j) * 2',
        REFUSED,
        REFUSED,
    ),
    "first operation and a collation": (
        'item.s || CONCAT(item.i & 3, item.t) COLLATE "C"',
        "abc27",
        "abc27",
    ),
    "in a match": ("REGEXP_LIKE('2a', CONCAT(item.i & 3, 'a'))", True, True),
    "beside exists": ("CONCAT(item.s, item.i & 3, EXISTS(SELECT 1))", "abc2true", "abc2true"),
    "beside a function that compares": (
        "CONCAT(item.s, item.i & 3, ARRAY_CONTAINS(ARRAY(1, 2), 2))",
        "abc2true",
        "abc2true",
    ),
    "beside a comparison in parentheses": (
        "CONCAT(item.s, item.i & 3, (item.t = '7'))",
        "abc2true",
        "abc2true",
    ),
    "beside a match": (
        "CONCAT(item.s, item.i & 3, REGEXP_LIKE(item.s, 'a'))",
        "abc2true",
        "abc2true",
    ),
    "beside another function that compares": (
        "CONCAT(item.s, item.i & 3, ARRAY_OVERLAPS(ARRAY(1), ARRAY(1)))",
        "abc2true",
        "abc2true",
    ),
    "first operation in a JSON key": (
        "CAST('{\"2a\": 1}' AS JSON) ->> CONCAT(item.i & 3, 'a')",
        "1",
        "1",
    ),
    "compared in a call of one": ("CONCAT(CONCAT(item.s, item.i & 3) = 'abc2')", True, True),
    "collation in a function, multiplied": (
        'CONCAT(item.t, item.j) * LENGTH(CONCAT(item.t, item.i & 3) COLLATE "C")',
        REFUSED,
        REFUSED,
    ),
    "subquery, multiplied": (
        "CONCAT(item.t, item.j) * (SELECT LENGTH(CONCAT(item.t, item.i & 3)))",
        REFUSED,
        REFUSED,
    ),
    "complement twice": ("CONCAT(item.s, item.i & 3, ~ ~item.i)", "abc22", "abc22"),
    "two numbers beside a function": (
        "CONCAT(item.s, CONCAT(item.j, item.k), LOWER(CONCAT(item.t, item.i & 3)))",
        "abc5372",
        REFUSED,
    ),
    "two numbers beside parentheses": (
        "CONCAT(item.s, CONCAT(item.j, item.k), (CONCAT(item.t, item.i & 3)))",
        "abc5372",
        REFUSED,
    ),
    "two numbers": ("CONCAT(item.s, CONCAT(item.i, item.i & 3))", "abc22", REFUSED),
}
# a bitwise operator stands after a text join: DuckDB gave these a value
AFTER_A_JOIN = {
    "and": "item.s || item.i & 3",
    "or": "item.s || item.i | 1",
    "left shift": "item.s || item.i << 3",
    "right shift": "item.s || item.i >> 1",
    "before another join": "item.t || item.i & 3 || item.t",
    "after another operation": "item.i & 3 || item.t || item.i & 3",
    "after arithmetic": "item.s || item.i + 1 & 3",
    "before another operator": "item.s || item.i & item.j << 1",
    "after a call": "CONCAT(item.s, item.i) & 3",
    "shift after a call": "CONCAT(item.s, item.i) >> 1",
    "after a call of one": "CONCAT(item.s || item.i) & 3",
    "both boundaries": "CONCAT(item.s, item.i & 3) & item.j",
    "beside a match": "REGEXP_LIKE(item.s, 'a') || item.s || item.i & 3",
    "beside a comparison": "item.s || item.i & 3 = 'abc2'",
    "beside like": "item.s || item.i & 3 LIKE 'abc%'",
    "in a function": "LENGTH(item.s || item.i & 3)",
}
# these had their reading before, and keep it
CONTROLS: dict[str, tuple[str, Any]] = {
    "operation before a join": ("item.i & 3 || item.t", "27"),
    "first argument": ("CONCAT(item.i & 3, item.s)", "2abc"),
    "operand in parentheses": ("item.s || (item.i & 3)", "abc2"),
    "join in parentheses": ("(item.s || item.i) & 3", REFUSED),
    "exclusive or after a join": ("item.s || item.i ^ 3", REFUSED),
    "with a separator": ("CONCAT_WS('-', item.s, item.i & 3)", "abc-2"),
    "arithmetic": ("item.s || item.i + 1", "abc3"),
    "one argument": ("CONCAT(item.i & 3)", 2),
    "no join": ("item.j | item.i & item.k", 3),
}
# a text with a CTE, a subquery or a condition of its own
ARGUMENT_QUERIES: dict[str, tuple[str, Any]] = {
    "in a condition": (
        f"SELECT COUNT(*) FROM {ROWS} WHERE CONCAT(item.s, item.i & 3) = 'abc2'",
        1,
    ),
    "in a cte": (
        f"WITH c AS (SELECT CONCAT(item.s, item.i & 3) AS v FROM {ROWS}) SELECT c.v FROM c",
        "abc2",
    ),
    "in a subquery": (
        f"SELECT q.v FROM (SELECT CONCAT(item.s, item.i << 3) AS v FROM {ROWS}) AS q",
        "abc16",
    ),
}
AFTER_A_JOIN_QUERIES = {
    "in a condition": f"SELECT COUNT(*) FROM {ROWS} WHERE item.s || item.i & 3 = 'abc2'",
    "in a cte": f"WITH c AS (SELECT item.s || item.i >> 1 AS v FROM {ROWS}) SELECT c.v FROM c",
}


def _select(expression: str) -> str:
    return f"SELECT {expression} AS v FROM {ROWS}"


ARGUMENTS_IN_QUERIES = {
    name: (_select(expression), value) for name, (expression, value) in ARGUMENTS.items()
} | {f"query {name}": case for name, case in ARGUMENT_QUERIES.items()}
JOINS_IN_QUERIES = {name: _select(expression) for name, expression in AFTER_A_JOIN.items()} | {
    f"query {name}": query for name, query in AFTER_A_JOIN_QUERIES.items()
}


def _grouped(tree: exp.Expr) -> exp.Expr:
    """The same tree with parentheses around every operation and every ``CONCAT``."""
    tree = tree.copy()
    kinds = (exp.Binary, exp.Unary, exp.Concat)
    for node in reversed([n for n in tree.find_all(*kinds) if not isinstance(n, exp.Dot)]):
        if not isinstance(node, exp.Paren) and not isinstance(node.parent, exp.Paren):
            node.replace(exp.Paren(this=node.copy()))
    return tree


def _outcome(engine: str, text: str) -> tuple[Any, str]:
    """The value and no message, or ``REFUSED`` and the first line of the message."""
    try:
        if engine == "duckdb":
            with duckdb.connect() as con:
                row = con.execute(text).fetchone()
        else:
            assert PG_DSN is not None
            with psycopg.connect(PG_DSN) as pg:
                row = pg.execute(text).fetchone()  # type: ignore[call-overload]
    except (duckdb.Error, psycopg.ProgrammingError) as error:
        return REFUSED, str(error).splitlines()[0]
    assert row is not None
    return row[0], ""


def _check(engine: str, query: str, value: Any) -> None:
    tree = compare.bind(query, {})
    before = tree.sql()
    got = _outcome(engine, compare.render(tree, engine))
    assert tree.sql() == before
    assert got == _outcome(engine, compare.render(_grouped(tree), engine))
    assert (type(got[0]), got[0]) == (type(value), value)


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", ARGUMENTS_IN_QUERIES)
def test_a_bitwise_argument_of_concat_is_one_operand(name: str, engine: str) -> None:
    _check(engine, *ARGUMENTS_IN_QUERIES[name])


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", ARGUMENTS_BESIDE)
def test_the_call_keeps_its_reading_beside_another_operator(name: str, engine: str) -> None:
    expression, on_duckdb, on_postgres = ARGUMENTS_BESIDE[name]
    _check(engine, _select(expression), on_duckdb if engine == "duckdb" else on_postgres)


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", JOINS_IN_QUERIES)
def test_a_text_join_is_the_left_side_of_a_bitwise_operator(name: str, engine: str) -> None:
    _check(engine, JOINS_IN_QUERIES[name], REFUSED)


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", CONTROLS)
def test_the_rest_keeps_its_outcome(name: str, engine: str) -> None:
    expression, value = CONTROLS[name]
    _check(engine, _select(expression), value)


# left as sqlglot writes them: the operation stands first and is read as one operand, the
# operator of the argument is not a bitwise one, or a comparison is joined
LEFT_ALONE = [
    "CONCAT(item.i & 3, '-', CONCAT(item.j, item.k))",
    "CONCAT(item.i & 3, '-', item.j || item.k)",
    "CONCAT(item.i & 3 || item.t, '-', item.i || item.j)",
    "CONCAT(CONCAT(item.i & 3, item.s), item.j || item.k)",
    "CONCAT(item.s, item.i & 3 || item.t)",
    "CONCAT(item.s, item.t || CONCAT(item.i & 3))",
    "CONCAT(item.i & 3 || item.t, item.j) * 2",
    "-CONCAT(item.i & 3 || item.t, item.j)",
    "CONCAT(item.i | 4) * 2",
    "CONCAT(item.t, 1) * 2",
    "item.i & CONCAT(item.s, item.t)",
    "CONCAT(item.s, item.i = 2)",
    "CONCAT(item.s, item.i & 3, item.t = '7')",
    "CONCAT(item.s, item.i & 3, CONCAT('-', item.j = 5))",
    "CONCAT(item.s, item.i & 3, CONCAT(item.j = 5 AND item.i = 2))",
    "CONCAT(item.s, CONCAT(item.t, item.i & 3) = 'x')",
    "CONCAT(item.s, NOT CONCAT(item.t, item.i & 3) = 'x')",
    "CONCAT(item.s, item.i & 3, item.s LIKE 'a' ESCAPE 'b')",
    'CONCAT(item.s, item.j = 5, CONCAT(item.t, item.i & 3) COLLATE "C")',
    "CONCAT(item.s, CONCAT(item.t, item.i & 3) COLLATE \"C\" = 'x')",
    "CONCAT(item.s, (CONCAT(item.t, item.i & 3)) = 'x')",
    "CONCAT(item.s, item.j = 5, LOWER(CONCAT(item.t, item.i & 3)))",
    "CONCAT(item.s, LOWER(CONCAT(item.t, item.i & 3)) = 'x')",
    'CONCAT(item.s, item.j = 5, LOWER(CONCAT(item.t, item.i & 3) COLLATE "C"))',
    "CONCAT(item.s, item.j = 5, (SELECT CONCAT(item.t, item.i & 3)))",
    "CONCAT(item.t, item.j) * ARRAY_POSITION(ARRAY('27'), CONCAT(item.i & 3, item.t))",
    "'2a' = CONCAT(item.i & 3, '-', CONCAT(item.j, item.k))",
    "CONCAT_WS('-', item.s, item.i & 3)",
]


@pytest.mark.parametrize("engine", ["duckdb", "postgres"])
@pytest.mark.parametrize("expression", LEFT_ALONE)
def test_another_form_keeps_its_text(expression: str, engine: str) -> None:
    tree = compare.bind(_select(expression), {})
    assert compare.render(tree, engine) == tree.sql(dialect=engine, identify=True)


def test_a_negative_number_in_a_function_gets_no_parentheses() -> None:
    """sqlglot writes it in the text of the interval, where DuckDB reads none."""
    text = compare.render(
        compare.bind(_select("CONCAT(item.s, item.i & 3, MAKE_INTERVAL(-1))"), {}), "duckdb"
    )
    assert _outcome("duckdb", text) == ("abc2-1 year", "")


@pytest.mark.parametrize(
    "expression",
    ["NULL || item.s & CONCAT(2, item.s)", "CONCAT(NULL, item.s) & CONCAT(2, item.s)"],
)
def test_a_call_on_the_right_stays_refused_on_duckdb(expression: str) -> None:
    _check("duckdb", _select(expression), REFUSED)


@pytest.mark.parametrize("expression", ["item.s || NULL & 3", "(item.s || NULL) & 3"])
def test_a_join_with_null_stays_null_on_duckdb(expression: str) -> None:
    _check("duckdb", _select(expression), None)


@pytest.mark.parametrize("engine", ENGINES)
def test_a_blob_keeps_the_outcome_of_each_engine(engine: str) -> None:
    value = "ab2" if engine == "duckdb" else REFUSED
    _check(engine, _select("CONCAT(CAST('ab' AS BLOB), item.i & 3)"), value)


@pytest.mark.parametrize("expression", ["CONCAT(item.s, item.i & 3)", "item.s || item.i & 3"])
def test_sqlite_gets_no_parentheses(expression: str) -> None:
    text = compare.render(compare.bind(_select(expression), {}), "sqlite")
    assert '"item"."s" || "item"."i" & 3' in text
    assert sqlite3.connect(":memory:").execute(text).fetchall()
