"""A REGEXP_LIKE beside a text join keeps its reading on PostgreSQL, in the forms named here.

In the neutral dialect each argument of ``REGEXP_LIKE`` is one operand, and so is the call. sqlglot
writes it for PostgreSQL as ``x ~ p``, and PostgreSQL reads ``~`` and ``||`` from the left with one
rank, so ``compare.render`` has to write parentheses. Beside an array or a number they can take away
a value, so only the forms named here get them; every other form keeps its text.
"""

import os
from typing import Any

import duckdb
import psycopg
import pytest

from factmodel.equivalence import compare

PG_DSN = os.environ.get("FACT_PG_DSN")
needs_postgres = pytest.mark.skipif(not PG_DSN, reason="needs FACT_PG_DSN")
ENGINES = [pytest.param("postgres", marks=needs_postgres), "duckdb"]

ROWS = (
    "(SELECT 'abc' AS s, 'b' AS a, 'c$' AS b, CAST(NULL AS TEXT) AS n, 2 AS i"
    " UNION ALL SELECT 'xyz', 'b', 'c$', NULL, 3) AS item"
)


def _select(expression: str) -> str:
    return f"SELECT {expression} AS v FROM {ROWS} WHERE item.i = 2"


def _count(condition: str) -> str:
    return f"SELECT COUNT(*) AS v FROM {ROWS} WHERE {condition}"


# the query and its value, worked out by hand
JOINED: dict[str, tuple[str, Any]] = {
    "pattern": (_select("REGEXP_LIKE(item.s, item.a || item.b)"), True),
    "pattern, no match": (_select("REGEXP_LIKE(item.s, 'z' || item.b)"), False),
    "pattern, concat": (_select("REGEXP_LIKE(item.s, CONCAT(item.a, item.b))"), True),
    "pattern, chain": (_select("REGEXP_LIKE(item.s, item.a || item.b || '')"), True),
    "pattern, lower": (_select("REGEXP_LIKE(item.s, LOWER(item.a) || item.b)"), True),
    "pattern, concat of a null": (_select("REGEXP_LIKE(item.s, CONCAT(item.a, item.n))"), None),
    "pattern, concat of a null first": (
        _select("REGEXP_LIKE(item.s, CONCAT(item.n, item.b))"),
        None,
    ),
    "rlike": (_select("item.s RLIKE item.a || item.b"), True),
    "not": (_select("NOT REGEXP_LIKE(item.s, item.a || item.b)"), False),
    "not rlike": (_select("item.s NOT RLIKE item.a || item.b"), False),
    "and": (_select("REGEXP_LIKE(item.s, item.a || item.b) AND item.i = 2"), True),
    "equals true": (_select("REGEXP_LIKE(item.s, item.a || item.b) = TRUE"), True),
    "case": (_select("CASE WHEN REGEXP_LIKE(item.s, item.a || item.b) THEN 1 ELSE 0 END"), 1),
    "filter": (_select("COUNT(*) FILTER (WHERE REGEXP_LIKE(item.s, item.a || item.b))"), 1),
    "where": (_count("REGEXP_LIKE(item.s, item.a || item.b)"), 1),
    "where, concat": (_count("item.i = 2 AND REGEXP_LIKE(item.s, CONCAT(item.a, item.b))"), 1),
    "where, concat of a null": (
        _count("item.i = 2 AND REGEXP_LIKE(item.s, CONCAT(item.a, item.n))"),
        0,
    ),
    "where, concat of a null first": (
        _count("item.i = 2 AND REGEXP_LIKE(item.s, CONCAT(item.n, item.b))"),
        0,
    ),
    "call on the right": (_select("'x' || REGEXP_LIKE(item.s, item.a)"), "xtrue"),
    "call in a chain": (_select("'x' || REGEXP_LIKE(item.s, item.a) || 'y'"), "xtruey"),
    "call in the subject": (
        _select("REGEXP_LIKE('x' || REGEXP_LIKE(item.s, item.a), '^xt')"),
        True,
    ),
    "call in the pattern": (
        _select("REGEXP_LIKE(item.s, REGEXP_LIKE(item.s, item.a) || '|c')"),
        True,
    ),
    "pattern, a match without case between": (
        "SELECT REGEXP_LIKE('true', '^x' || REGEXP_I_LIKE('abc', 'B') || '$') AS v",
        False,
    ),
    "pattern, a match without case between, a match": (
        "SELECT REGEXP_LIKE('xtrue', '^x' || REGEXP_I_LIKE('abc', 'B') || '$') AS v",
        True,
    ),
}
MIXED = "REGEXP_LIKE('xtrue', 'x' || REGEXP_I_LIKE('abc', 'B'))"
# these were right before
CONTROLS: dict[str, tuple[str, Any]] = {
    "plain": ("SELECT REGEXP_LIKE('Abc', 'a') AS v", False),
    "subject": (_select("REGEXP_LIKE(item.s || 'x', item.a)"), True),
    "call on the left": (_select("REGEXP_LIKE(item.s, item.a) || 'x'"), "truex"),
    "parentheses": (_select("REGEXP_LIKE(item.s, (item.a || item.b))"), True),
    "parentheses around the call": (_select("'x' || (REGEXP_LIKE(item.s, item.a))"), "xtrue"),
    "null in the pattern": (_select("REGEXP_LIKE(item.s, item.a || item.n)"), None),
    "like": (_select("item.s LIKE '%' || item.a || '%'"), True),
    "where, plain": (_count("REGEXP_LIKE(item.s, item.a)"), 1),
    "a match without case last": (f"SELECT {MIXED} AS v", True),
    "a match without case last, is true": (f"SELECT {MIXED} IS TRUE AS v", True),
    "a match without case last, or": (f"SELECT {MIXED} OR FALSE AS v", True),
    "a match without case last, columns": (
        "SELECT REGEXP_LIKE('xtrue', 'x' || REGEXP_I_LIKE(item.s, item.a)) AS v"
        " FROM (SELECT 'abc' AS s, 'B' AS a) AS item",
        True,
    ),
    "a call in the pattern of a match without case": (
        "SELECT REGEXP_I_LIKE('xtrue', 'X' || REGEXP_LIKE('abc', 'b')) AS v",
        True,
    ),
}
MATCH = "REGEXP_LIKE('abc', 'b')"
# these were right before on PostgreSQL; DuckDB refuses an array beside a truth value
ON_POSTGRES: dict[str, tuple[str, Any]] = {
    "count of a concat with a number": (
        f"SELECT COUNT(CONCAT(1, {MATCH} || ARRAY_TO_STRING(ARRAY['p', 'r'], '-'))) AS v",
        1,
    ),
    "an array": (f"SELECT {MATCH} || (ARRAY[FALSE]) AS v", [True, False]),
    "a column with an array": (
        f"SELECT {MATCH} || t.flags AS v FROM (SELECT ARRAY[FALSE] AS flags) AS t",
        [True, False],
    ),
    "a column with a text": (
        f"SELECT {MATCH} || t.flags AS v FROM (SELECT CAST('x' AS TEXT) AS flags) AS t",
        "truex",
    ),
}
ITEM = "'x' || REGEXP_LIKE(item.s, item.a)"
JOINED_ITEM = "REGEXP_LIKE(item.s, item.a || item.b)"
FOLDED = "'x' || REGEXP_I_LIKE(item.s, item.a)"
# queries of two rows that PostgreSQL also ran before: an item has to match another part of them
MATCHED = {
    "group by": f"SELECT {ITEM} AS v FROM {ROWS} GROUP BY {ITEM}",
    "group by, joined pattern": f"SELECT {JOINED_ITEM} AS v FROM {ROWS} GROUP BY {JOINED_ITEM}",
    "group by, columns without the table": (
        f"SELECT {ITEM} AS v FROM {ROWS} GROUP BY 'x' || REGEXP_LIKE(s, a)"
    ),
    "group by, joined pattern, columns without the table": (
        f"SELECT {JOINED_ITEM} AS v FROM {ROWS} GROUP BY REGEXP_LIKE(s, a || b)"
    ),
    "group by, a longer item": f"SELECT {ITEM} || 'y' AS v FROM {ROWS} GROUP BY {ITEM}, item.i",
    "group by a position, having": (
        f"SELECT {ITEM} AS v FROM {ROWS} GROUP BY 1 HAVING {ITEM} IS NOT NULL"
    ),
    "distinct, order by": f"SELECT DISTINCT {ITEM} AS v FROM {ROWS} ORDER BY {ITEM}",
    "distinct in parentheses, order by": (
        f"(SELECT DISTINCT {ITEM} AS v FROM {ROWS}) ORDER BY {ITEM}"
    ),
    "distinct, order by, columns without the table": (
        f"SELECT DISTINCT {JOINED_ITEM} AS v FROM {ROWS} ORDER BY REGEXP_LIKE(s, a || b)"
    ),
    "union": (
        f"SELECT {ITEM} AS v FROM {ROWS} WHERE i = 2"
        f" UNION ALL SELECT {FOLDED} FROM {ROWS} WHERE i = 2"
    ),
    "union of a subquery": (
        f"SELECT q.v FROM (SELECT {ITEM} AS v FROM {ROWS} WHERE i = 2) AS q"
        f" UNION ALL SELECT {FOLDED} FROM {ROWS} WHERE i = 2"
    ),
    "union of a cte": (
        f"WITH q AS (SELECT {JOINED_ITEM} AS v FROM {ROWS} WHERE i = 2)"
        f" SELECT q.v FROM q UNION ALL SELECT (REGEXP_LIKE(s, a) || b) FROM {ROWS} WHERE i = 2"
    ),
    "a join": (
        f"SELECT q.v FROM (SELECT {ITEM} AS v FROM {ROWS}) AS q"
        f" JOIN (SELECT {ITEM} AS v FROM {ROWS} GROUP BY 1) AS r ON q.v = r.v"
    ),
    "in": f"SELECT item.i FROM {ROWS} WHERE {ITEM} IN (SELECT {ITEM} FROM {ROWS})",
    "a scalar subquery": (f"SELECT COALESCE((SELECT {ITEM}), {FOLDED}) AS v FROM {ROWS}"),
    "union, parentheses": (
        f"(SELECT {ITEM} AS v FROM {ROWS} WHERE i = 2)"
        f" UNION ALL (SELECT {FOLDED} FROM {ROWS} WHERE i = 2)"
    ),
}
# an expression over `t` that is none of the forms: its text stays as sqlglot writes it
STAYS = {
    "plain": "REGEXP_LIKE(s, a)",
    "a third argument": "REGEXP_LIKE(s, a || b, 'i')",
    "a pattern of four": "REGEXP_LIKE(s, a || b || a || b)",
    "a pattern in concat of three": "REGEXP_LIKE(s, CONCAT(a, b, a))",
    "a pattern in concat_ws": "REGEXP_LIKE(s, CONCAT_WS('-', a, b))",
    "a pattern with a number": "REGEXP_LIKE(s, a || 1)",
    "a pattern with another function": "REGEXP_LIKE(s, UPPER(a) || b)",
    "a pattern with a call and a column": "REGEXP_LIKE(s, REGEXP_LIKE(s, a) || b)",
    "a pattern with a call last": "REGEXP_LIKE(s, 'x' || REGEXP_LIKE(s, a))",
    "a pattern with a match without case last": "REGEXP_LIKE(s, 'x' || REGEXP_I_LIKE(s, a))",
    "a pattern with a match without case before a column": (
        "REGEXP_LIKE(s, 'x' || REGEXP_I_LIKE(s, a) || b)"
    ),
    "a subject that is a function": "REGEXP_LIKE(LOWER(s), a || b)",
    "a match without case": "REGEXP_I_LIKE(s, a || b)",
    "a joined pattern in a count": "COUNT(REGEXP_LIKE(s, a || b))",
    "a joined pattern in a join": "'x' || REGEXP_LIKE(s, a || b)",
    "a joined pattern beside false": "REGEXP_LIKE(s, a || b) = FALSE",
    "a joined pattern in a simple case": "CASE s WHEN REGEXP_LIKE(s, a || b) THEN 1 END",
    "a joined pattern as a result": "CASE WHEN a = b THEN REGEXP_LIKE(s, a || b) END",
    "a joined pattern beside a column": "REGEXP_LIKE(s, a || b) = a",
    "a pattern with a call, a subject that is a function": (
        "REGEXP_LIKE(LOWER(s), REGEXP_LIKE(s, a) || 'x')"
    ),
    "a pattern with a match without case, a subject that is a function": (
        "REGEXP_LIKE(LOWER(s), 'x' || REGEXP_I_LIKE(s, a) || 'y')"
    ),
    "a pattern in concat with lower": "REGEXP_LIKE(s, CONCAT(LOWER(a), b))",
    "a pattern in concat_ws of one": "REGEXP_LIKE(s, CONCAT_WS('-', a))",
    "a pattern with a call and two literals": "REGEXP_LIKE(s, REGEXP_LIKE(s, a) || 'x' || 'y')",
    "a pattern with a call in not": "NOT REGEXP_LIKE(s, REGEXP_LIKE(s, a) || 'x')",
    "a call in the subject in not": "NOT REGEXP_LIKE('x' || REGEXP_LIKE(s, a), 'x')",
    "a call in the subject and a joined pattern": (
        "REGEXP_LIKE('x' || REGEXP_LIKE(s, a), '^' || 'x')"
    ),
    "a call with a third argument after a literal": "'x' || REGEXP_LIKE(s, a, 'i')",
    "a call of a function after a literal": "'x' || REGEXP_LIKE(LOWER(s), a)",
    "a call after a column": "a || REGEXP_LIKE(s, a)",
    "a call after a number": "1 || REGEXP_LIKE(s, a)",
    "a call before a column": "'x' || REGEXP_LIKE(s, a) || b",
    "a call in concat": "CONCAT('x', REGEXP_LIKE(s, a))",
    "a call in concat in the subject": "REGEXP_LIKE(CONCAT('x', REGEXP_LIKE(s, a)), 'x')",
    "a call after a literal in a count": "COUNT('x' || REGEXP_LIKE(s, a))",
    "a match without case after a literal": "'x' || REGEXP_I_LIKE(s, a)",
}


def _run(engine: str, tree: Any) -> list[tuple[Any, ...]]:
    text = compare.render(tree, engine)
    if engine == "duckdb":
        with duckdb.connect() as duck:
            return duck.execute(text).fetchall()
    assert PG_DSN
    with psycopg.connect(PG_DSN) as connection:
        return connection.execute(text).fetchall()


def _check(engine: str, sql: str, value: Any) -> None:
    ((got,),) = _run(engine, compare.bind(sql, {}))
    assert (type(got), got) == (type(value), value)


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", JOINED)
def test_a_match_beside_a_text_join_is_one_operand(name: str, engine: str) -> None:
    _check(engine, *JOINED[name])


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("name", CONTROLS)
def test_the_rest_keeps_its_value(name: str, engine: str) -> None:
    _check(engine, *CONTROLS[name])


@needs_postgres
@pytest.mark.parametrize("name", ON_POSTGRES)
def test_a_value_that_only_postgres_gives_stays(name: str) -> None:
    _check("postgres", *ON_POSTGRES[name])


@pytest.mark.parametrize("engine", ENGINES)
def test_the_counts_of_a_consumer_with_a_joined_pattern(engine: str) -> None:
    rows = "(SELECT 'abc' AS s, 'b' AS a UNION ALL SELECT 'xbc', 'b' UNION ALL SELECT 'ac', 'b')"
    mine = f"SELECT t.s FROM {rows} AS t WHERE REGEXP_LIKE(t.s, t.a || 'c$')"
    theirs = f"SELECT t.s FROM {rows} AS t WHERE REGEXP_LIKE(t.s, 'c$')"
    query = compare.count_query(compare.bind(mine, {}), compare.bind(theirs, {}))
    assert _run(engine, query) == [(2, 3, 0, 1)]


@pytest.mark.parametrize("name", STAYS)
def test_another_form_keeps_its_text(name: str) -> None:
    tree = compare.bind(f"SELECT {STAYS[name]} AS v FROM t", {})
    assert compare.render(tree, "postgres") == tree.sql(dialect="postgres", identify=True)


def test_a_joined_pattern_in_if_keeps_its_text() -> None:
    tree = compare.bind("SELECT IF(REGEXP_LIKE(s, a || b), 1, 0) FROM t", {})
    assert compare.render(tree, "postgres") == tree.sql(dialect="postgres", identify=True)


@pytest.mark.parametrize("engine", ENGINES)
def test_an_item_of_a_side_is_also_right_in_the_queries_about_it(engine: str) -> None:
    for item, value in ((ITEM, "'xtrue'"), (JOINED_ITEM, "TRUE")):
        mine = compare.bind(f"SELECT {item} AS v FROM {ROWS} WHERE item.i = 2", {})
        theirs = compare.bind(f"SELECT {value} AS v", {})
        assert _run(engine, compare.count_query(mine, theirs)) == [(1, 1, 0, 0)]
        in_parentheses = compare.bind(f"(({mine.sql()}))", {})
        assert _run(engine, compare.count_query(mine, in_parentheses)) == [(1, 1, 0, 0)]
        assert _run(engine, in_parentheses) == _run(engine, mine)
    # false for both rows; the text without parentheses gives two values
    theirs = compare.bind(f"SELECT REGEXP_LIKE(item.s, item.a || item.a) AS v FROM {ROWS}", {})
    assert _run(engine, compare.value_query(theirs)) == [(1,)]


@needs_postgres
@pytest.mark.parametrize("name", MATCHED)
def test_a_query_that_has_to_match_an_item_still_runs(name: str) -> None:
    assert len(_run("postgres", compare.bind(MATCHED[name], {}))) == 2


@pytest.mark.parametrize("name", MATCHED)
def test_a_query_that_has_to_match_an_item_keeps_its_text(name: str) -> None:
    tree = compare.bind(MATCHED[name], {})
    assert compare.render(tree, "postgres") == tree.sql(dialect="postgres", identify=True)


@needs_postgres
@pytest.mark.parametrize("clause", ["DISTINCT", "ORDER BY"])
def test_distinct_or_order_by_alone_takes_the_item(clause: str) -> None:
    distinct, order = ("DISTINCT ", "") if clause == "DISTINCT" else ("", f" ORDER BY {ITEM}")
    tree = compare.bind(f"SELECT {distinct}{ITEM} AS v FROM {ROWS}{order}", {})
    assert set(_run("postgres", tree)) == {("xtrue",), ("xfalse",)}


def test_the_text_for_postgres() -> None:
    tree = compare.bind(
        "SELECT REGEXP_LIKE(s, a || b) AS x, 'x' || REGEXP_LIKE(s, a) AS y,"
        " REGEXP_LIKE(s, '^' || REGEXP_I_LIKE(s, a) || '$') AS z FROM t",
        {},
    )
    before = tree.copy()
    assert compare.render(tree, "postgres") == (
        'SELECT "s" ~ ("a" || "b") AS "x", \'x\' || ("s" ~ "a") AS "y",'
        ' "s" ~ (\'^\' || ("s" ~* "a") || \'$\') AS "z" FROM "t"'
    )
    assert compare.render(tree, "duckdb") == tree.sql(dialect="duckdb", identify=True)
    assert tree == before
