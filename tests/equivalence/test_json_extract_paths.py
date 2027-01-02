"""A ``JSON_EXTRACT`` with several paths is compared on DuckDB by the whole list it gives.

The expected value of each form is that of ``json_extract(document, [path, ...])``, written by hand
and run on DuckDB itself. A call that cannot be written in full is an error of its item alone: the
script is still written and run, and the reference of the item is still read."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
import sqlglot
from typer.testing import CliRunner

from factmodel import bench
from factmodel.cli import app
from factmodel.equivalence import compare, harness
from factmodel.equivalence.corpus import CorpusItem
from factmodel.equivalence.json_paths import NotWhole
from factmodel.model.loader import load_model

CASE = Path(__file__).resolve().parents[2] / "tests/fixtures/hard-cases/layer-minimal"
DOC = """'{"a": 4, "b": 5, "c": 6, "v": [7,8]}'"""
MEMORY = "duckdb:///:memory:"
needs_duckdb_shell = pytest.mark.skipif(
    shutil.which("duckdb") is None, reason="duckdb CLI not installed"
)

Answer = tuple[list[str], list[tuple[Any, ...]]]


def call(paths: str, document: str = DOC) -> str:
    return f"SELECT JSON_EXTRACT({document}, {paths})"


def render(sql: str, dialect: str = "duckdb") -> str:
    return compare.render(compare.bind(sql, {}), dialect)


def ask(sql: str) -> Answer:
    with duckdb.connect() as con:
        result = con.execute(sql)
        return [str(column[1]) for column in result.description], result.fetchall()


# the paths of the neutral query, and the same paths as DuckDB reads them where they differ
PATHS = {
    "two": ("'$.a', '$.b'", None),
    "order and repetition": ("'$.c', '$.b', '$.b', '$.a'", None),
    "first is missing": ("'$.x', '$.b'", None),
    "all are missing": ("'$.x', '$.y'", None),
    "array items": ("'$.v[0]', '$.v[1]', '$.v[-1]'", None),
    "a path that is computed": ("'$.a', CONCAT('$.', 'c')", None),
    "the first is computed": ("CONCAT('$.', 'b'), '$.a'", None),
    "a cast": ("'$.a', CAST('$.b' AS VARCHAR)", None),
    "CONCAT with NULL is NULL": (
        "'$.a', COALESCE(CONCAT(NULL, '$.b'), '$.c')",
        "'$.a', '$.c'",
    ),
    "an operator in CONCAT": (
        "'$.a', CONCAT(CASE WHEN CONCAT('x', 1 = 1) = 'xtrue' THEN '$.' END, 'b')",
        "'$.a', '$.b'",
    ),
}


@pytest.mark.parametrize("name", PATHS)
def test_every_path_is_read(name: str) -> None:
    paths, native = PATHS[name]
    expected = ask(call(f"[{native or paths}]"))
    assert expected[0] == ["JSON[]"]
    assert ask(render(call(paths))) == expected


KEYS = {
    "a dot in a key": ('{"a.b": 1, "a": {"b": 2}}', "'a.b', 'a.b'", ["2", "1"]),
    "a star in a key": ('{"a*": 9, "a": 1}', "'$.\"a*\"', '$.a'", ["9", "1"]),
    "a backslash in a key": (
        r'{"a\\\\b": 1, "a\\b": 2}',
        r"'$.a\\b', '$.a\\b', '$.a\b'",
        ["1", "1", "2"],
    ),
    "a backslash in a quoted key": (
        r'{"a\\\\b": 1, "a\\b": 2, "a\\": 3}',
        r"""'$."a\\b"', '$."a\\b"', '$."a\\\\b"', '$."a\\"'""",
        ["2", "2", "1", "3"],
    ),
    "a backslash at the end of a quoted key": (
        r'{"a\\": 3, "c": 2}',
        r"""'$."a\\"', '$.c'""",
        ["3", "2"],
    ),
    "a star at the end of a bare key": ('{"a*": 5, "a": 1}', "'$.a*', '$.a'", ["5", "1"]),
    "a star at the end of a key without a root": ('{"a*": 5, "a": 1}', "'a*', 'a*'", ["5", "5"]),
    "a star at the end of a key after another": (
        '{"x": {"a*": 5}, "a": 1}',
        "'$[''x''].a*', '$.a'",
        ["5", "1"],
    ),
    "a backslash in a key without a root": (
        r'{"a\\\\b": 1, "a\\b": 2}',
        r"'a\\b', 'a\\b', '$.a\\b'",
        ["2", "2", "1"],
    ),
    "a backslash in a bare key after a quoted one": (
        r'{"d": {"a\\\\b": 1, "a\\b": 2}}',
        r"""'$["d"].a\\b', '$.d.a\\b', '$.d."a\\b"'""",
        ["1", "1", "2"],
    ),
    "a key in brackets with the other quote": (
        """{"a''b": 1, "c": 2}""",
        r"""'$[''a\''b'']', '$.c'""",
        ["1", "2"],
    ),
    "a doubled quote in a key": (
        '{"a\\"b": 1, "c": 2}',
        """'$."a""b"', '$.c'""",
        ["1", "2"],
    ),
    "a backslash at the end of a key without a root": (
        r'{"a\\": {".b": 1}, "c": 2}',
        r"""'a\[".b"]', '$.c'""",
        ["1", "2"],
    ),
    "white space around the parts": (
        '{"a": {"b": [1, 2]}}',
        """' $ ["a"] . "b" [ - 1 ]', '$.a.b[0]'""",
        ["2", "1"],
    ),
    "a number": ("[7, 8]", "1, '$[0]'", ["8", "7"]),
    "a space in a key": ('{" a b": 1, "a": 2}', "'$. a b', '$.a'", ["1", "2"]),
    "a colon between two keys": ('{"a": {"b": 1}, "a:b": 2}', "'$.a:b', '$.a:b'", ["1", "2"]),
    "a quote in a key": ('{"a\\"b": 1, "c": 2}', "'$[''a\"b'']', '$.c'", ["1", "2"]),
}


@pytest.mark.parametrize("name", KEYS)
def test_the_keys_of_a_path(name: str) -> None:
    document, paths, expected = KEYS[name]
    assert ask(render(call(paths, f"'{document}'"))) == (["JSON[]"], [(expected,)])


DOCUMENTS = {
    "ALL over VALUES": "CASE WHEN 1 = ALL (VALUES (1)) THEN '[7,8]' END",
    "SOME over VALUES": "CASE WHEN 1 = SOME (VALUES (1)) THEN '[7,8]' END",
    "ANY over VALUES": "CASE WHEN 1 = ANY (VALUES (1)) THEN '[7,8]' END",
    "ALL over SELECT": "CASE WHEN 1 = ALL (SELECT 1) THEN '[7,8]' END",
    "ALL that is false": "CASE WHEN 1 = ALL (VALUES (2)) THEN '[7,8]' END",
    "NULL": "NULL",
    "EXISTS": "CASE WHEN EXISTS (SELECT 1) THEN '[7,8]' END",
    "a struct": "TO_JSON({'a': 1})",
    "an array of a query": "TO_JSON(ARRAY(SELECT 7 UNION ALL SELECT 8))",
    "an array of VALUES": "TO_JSON(ARRAY(VALUES (7), (8)))",
    "an aggregate": "(SELECT TO_JSON(LIST(j ORDER BY j)) FROM (VALUES (8), (7)) AS t(j))",
    "a window": (
        "(SELECT TO_JSON(LIST(j) OVER ()) FROM (VALUES (7)) AS t(j) "
        "ORDER BY j FETCH FIRST 1 ROWS ONLY)"
    ),
    "a slice": "TO_JSON([6, 7, 8][1:2])",
    "a field": "CASE WHEN 1 BETWEEN STRUCT_PACK(a := 1).a AND 2 THEN '[7,8]' END",
    "a pivot": (
        "(SELECT TO_JSON(LIST(x)) FROM (SELECT 1 AS a, 'k' AS k) "
        "PIVOT (SUM(a) FOR k IN ('k', 'l')) AS x)"
    ),
    "a path in quotes": """JSON_EXTRACT('{"a\\\\b": [7,8]}', '$."a\\\\b"')""",
    "a name that is taken": (
        "(WITH other AS (SELECT '[7,8]' AS other) "
        "SELECT CASE WHEN TRUE THEN other || '' END FROM other)"
    ),
    "a function of a name that is taken": (
        "(SELECT TO_JSON(SUM(x) OVER (PARTITION BY other)) FROM (SELECT 1 AS x, 2 AS other) AS o)"
    ),
    "a long condition": f"TO_JSON({' OR '.join(['x = 2'] * 1500)})",
    "a pattern": "CASE WHEN NOT ('a%c' LIKE 'a!%c' ESCAPE '!') THEN '1' ELSE '[7,8]' END",
}


@pytest.mark.parametrize("name", DOCUMENTS)
def test_the_document_stays_as_it_is(name: str) -> None:
    document = DOCUMENTS[name]
    table = " FROM (SELECT 1 AS x) AS t"
    expected = ask(call("['$[0]', '$[1]']", document) + table)
    assert ask(render(call("'$[0]', '$[1]'", document) + table)) == expected


def test_a_translation_that_keeps_the_meaning_is_no_loss() -> None:
    sql = call("'$', '$'", "TO_JSON(CONCAT(SHA2('a', 256), REGEXP_REPLACE('aab', 'a', 'x', 'g')))")
    expected = ask(call("['$', '$']", "TO_JSON(SHA256('a') || 'xxb')"))
    assert ask(render(sql)) == expected


def test_the_side_of_a_semi_join_says_nothing() -> None:
    rows = "FROM (VALUES (1), (2)) AS a(x) {} SEMI JOIN (VALUES (2)) AS b(x) ON a.x = b.x"
    for side in ("", "LEFT"):
        document = f"(SELECT TO_JSON(LIST(a.x)) {rows.format(side)})"
        assert ask(render(call("'$', '$[0]'", document))) == (["JSON[]"], [(["[2]", "2"],)])


def test_a_hint_asks_for_no_value() -> None:
    assert ask(render(call("'$.a', '$.b'", f"(SELECT /*+ X(t) */ {DOC})"))) == (
        ["JSON[]"],
        [(["4", "5"],)],
    )


# sqlglot writes each of these functions as an operator, which DuckDB reads by its rank
OPERANDS = {
    "2 * STRPOS('hello', 'l', 2)": "6",
    "NOT XOR(TRUE, FALSE)": "false",
    "XOR(TRUE, FALSE OR TRUE)": "false",
    "XOR(TRUE, FALSE) AND TRUE": "true",
    "FALSE OR XOR(TRUE, TRUE)": "false",
    "CONCAT('a', 1 < 2)": '"atrue"',
    "MOD(7, 2) * 3": "3",
    "-MOD(7, 2 + 1)": "-1",
    "SAFE_DIVIDE(STRPOS('hello', 'o', 2), 2)": "2.5",
    "LIKE('a', 'b') IN (TRUE)": "false",
    "1 BETWEEN XOR(TRUE, TRUE) AND 2": "true",
    "CAST(TIMESTAMP '2024-01-01 00:00:00' AT TIME ZONE CONCAT('UT', 'C') AS DATE) IS NULL": "false",
}


@pytest.mark.parametrize("text", OPERANDS)
def test_an_operand_stays_one_operand(text: str) -> None:
    sql = render(call("'$', '$'", f"TO_JSON({text})"))
    assert ask(sql) == (["JSON[]"], [([OPERANDS[text]] * 2,)])


def test_columns_and_a_nested_call() -> None:
    sql = """SELECT JSON_EXTRACT(t.j, '$.s', '$.n', '$.z'), JSON_EXTRACT(t.j, '$.n', '$.s')
             FROM (SELECT '{"s": "ok", "n": null}' AS j) t"""
    assert ask(render(sql)) == (
        ["JSON[]", "JSON[]"],
        [(['"ok"', "null", None], ["null", '"ok"'])],
    )
    inner = """JSON_EXTRACT('{"a": 3, "b": {"c": 4}}', '$.a', '$.b')[1]"""
    sql = f"SELECT (SELECT JSON_EXTRACT({inner}, '$.c', '$.d'))"
    assert ask(render(sql)) == (["JSON[]"], [(["4", None],)])


def test_the_index_after_a_nested_path_counts_from_zero() -> None:
    inner = f"JSON_EXTRACT({DOC}, '$.v[*]')[1]"
    assert ask(render(call("'$', '$'", inner))) == (["JSON[]"], [(["8", "8"],)])


def test_a_long_document_is_written_in_time() -> None:
    """Each part is looked at, and not by writing the whole document again for each of them."""
    rows = ", ".join(f"({i})" for i in range(2000))
    document = f"(SELECT TO_JSON(LIST(x ORDER BY x)) FROM (VALUES {rows}) AS v(x))"
    start = time.perf_counter()
    sql = render(call("'$[0]', '$[1999]'", document))
    assert time.perf_counter() - start < 10  # a fraction of a second; a minute by that way
    assert ask(sql) == (["JSON[]"], [(["0", "1999"],)])
    with pytest.raises(NotWhole, match="CHR"):
        render(call("'$[0]', '$[1]'", f"CHR({', '.join(str(i) for i in range(65, 105))})"))


ROW = "(SELECT 1 AS i, 0 AS z, 'k' AS s) AS t"
VALUE = call("'$.a', '$.v'", """'{"a": 2, "v": [7, 8]}'""").removeprefix("SELECT ")
NATIVE = """json_extract('{"a": 2, "v": [7, 8]}', ['$.a', '$.v'])"""

# an expression around a call, V, and the same one written for DuckDB by hand around the list, N
AROUND = {
    "CONCAT('x', V[0] = '2')": "'x' || (N[1] = '2')",
    "CONCAT('x', (SELECT V[0]) = '2')": "'x' || ((SELECT N[1]) = '2')",
    "CONCAT('y', CONCAT('x', V[0] = '2')) = 'yxtrue'": "('y' || ('x' || (N[1] = '2'))) = 'yxtrue'",
    "V[0] = MOD(7, 5)": "N[1] = (7 % 5)",
    "MOD(CAST(V[0] AS INT), 3) * 2": "(N[1]::INT % 3) * 2",
    "SHA2(CAST(V[0] AS VARCHAR), 256)": "SHA256(N[1]::VARCHAR)",
    "V[i]": "N[2]",
    "(V)[i - 1]": "N[1]",
    "V[i + z]": "N[2]",
    "V[COALESCE(i, 0)]": "N[2]",
    "(SELECT V)[i]": "N[2]",
    "COALESCE(V, NULL)[i]": "N[2]",
    "CASE WHEN i = 1 THEN V END[i]": "N[2]",
    "V[1]": "N[2]",
    "V[i][z]": "N[2][0]",
    "V[1][0]": "N[2][0]",
    "CASE WHEN i = 1 THEN V END[1][i]": "N[2][1]",
    "[V, V][z][i]": "N[2]",
    "V[NULL]": "N[NULL]",
    "JSON_EXTRACT(V[i], '$[0]', '$[1]')": "json_extract(N[2], ['$[0]', '$[1]'])",
    "JSON_EXTRACT(TO_JSON([5, 6][i]), '$', '$')": "json_extract(to_json(6), ['$', '$'])",
    "JSON_EXTRACT(JSON_EXTRACT('[5, 6]', '$[*]')[i], '$', '$')": "json_extract('6', ['$', '$'])",
    "JSON_EXTRACT(JSON_EXTRACT('{\"k\": 5}', '$')[s], '$', '$')": "json_extract('5', ['$', '$'])",
}


@pytest.mark.parametrize("text", AROUND)
def test_the_expression_around_a_call(text: str) -> None:
    native = re.sub(r"\bN\b", lambda _: NATIVE, AROUND[text])
    neutral = re.sub(r"\bV\b", lambda _: VALUE, text)
    assert ask(render(f"SELECT {neutral} FROM {ROW}")) == ask(f"SELECT {native} FROM {ROW}")


# a query that reads the value of a call, V, by a name or through a function, and its one cell
READ = {
    # a column
    "SELECT x[i] FROM (SELECT V AS x, 1 AS i) AS q": "[7,8]",
    "SELECT x[1][i] FROM (SELECT V AS x, 1 AS i) AS q": "8",
    "SELECT CONCAT('x', x[0] = '2') FROM (SELECT V AS x) AS q": "xtrue",
    "SELECT x[i] FROM (SELECT V, 1) AS q(x, i)": "[7,8]",
    "SELECT MAX(x[i]) FROM (SELECT NULL AS x, 1 AS i UNION SELECT V, 1) AS q": "[7,8]",
    "SELECT x[i] FROM (SELECT y AS x, 1 AS i FROM (SELECT V AS y) AS p) AS q": "[7,8]",
    "SELECT x[i] FROM (SELECT * EXCLUDE (z) FROM (SELECT V AS x, 1 AS i, 3 AS z))": "[7,8]",
    "WITH q AS (SELECT V AS x) SELECT CONCAT('x', r.y[0] = '2') FROM q AS r(y)": "xtrue",
    "WITH q AS (SELECT V AS x), r(y) AS (SELECT * FROM q) "
    "SELECT y[i - 1] FROM r, (SELECT 1 AS i)": "2",
    "SELECT x[i] FROM (VALUES (V, 1)) AS q(x, i)": "[7,8]",
    "SELECT t.x.y[i] FROM (SELECT {'y': V} AS x, 1 AS i) AS t": "[7,8]",
    "SELECT MAX(u[i]) FROM UNNEST([V]) AS s(u), (SELECT 1 AS i) AS t": "[7,8]",
    "SELECT CONCAT('n', COUNT(*) = 1) FROM (SELECT V AS x) AS q WHERE x[0] = '2'": "ntrue",
    # what is taken from the list is JSON, where DuckDB counts from zero too
    "SELECT x[z] FROM (SELECT V[1] AS x, 0 AS z) AS q": "7",
    "SELECT x[0] FROM (SELECT V[1] AS x) AS q": "7",
    "SELECT (SELECT V[1])[0]": "7",
    "SELECT MAX(V)[1][0]": "7",
    "SELECT IF(TRUE, V, NULL)[1][0]": "7",
    "SELECT TO_JSON(V)[i] FROM (SELECT 0 AS i) AS t": "2",
    "SELECT JSON_EXTRACT(V[1], '$')[i] FROM (SELECT 0 AS i) AS t": "7",
    "SELECT LIST_LAST(V)[i] FROM (SELECT 0 AS i) AS t": "7",
    # another value beside it, also of the same name
    "SELECT b.v[b.k] FROM (SELECT V AS v) AS a, (SELECT MAP([1], [9]) AS v, 1 AS k) AS b": 9,
    "SELECT b.v[b.k] FROM (SELECT V AS v) AS a, (SELECT '[5,6]'::JSON AS v, 0 AS k) AS b": "5",
    "SELECT m[k] FROM (VALUES (V, MAP(['p'], [9]), 'p')) AS q(x, m, k)": 9,
    "SELECT (SELECT m FROM (SELECT MAP([1], [9]) AS m) WHERE V IS NOT NULL)[i] "
    "FROM (SELECT 1 AS i)": 9,
    "SELECT x[i] FROM (SELECT MAP(['k'], [V[0]]) AS x, 'k' AS i) AS q": "2",
    "SELECT MAX(w) FROM (SELECT JSON_EXTRACT(v, '$[0]', '$[1]') AS v, v[i] AS w "
    "FROM (SELECT '[5,6]'::JSON AS v, 1 AS i) AS t) AS q": "6",
}


@pytest.mark.parametrize("text", READ)
def test_what_reads_the_value_of_a_call(text: str) -> None:
    sql = re.sub(r"\bV\b", lambda _: VALUE, text)
    assert ask(render(f"SELECT CAST(({sql}) AS VARCHAR)"))[1] == [(str(READ[text]),)]


# the columns of a table are not known when the text is written, so one of them could be ``x``
TABLES = """
CREATE TABLE t AS SELECT 1 AS i, 0 AS z, 'k' AS k, 9 AS d;
CREATE TABLE has_x AS SELECT '[7, 8]'::JSON AS x, 1 AS i;
CREATE TYPE word AS ENUM ('ab', 'cd');
CREATE TABLE keyed AS SELECT 'k' AS k, DATE '2024-01-01' AS d, MAP(['k'], ['[5, 6]'::JSON]) AS by_k,
MAP([DATE '2024-01-01'], ['[5, 6]'::JSON]) AS by_d, 'cd'::word AS e, 1 AS i, [3, 4] AS l;
"""
X = "(SELECT *, V AS x FROM t) AS q"
OVER_TABLE = {
    f"SELECT x[i] FROM {X}": "[7,8]",
    f"SELECT q.x[i][z] FROM {X}": "7",
    f"SELECT x[1][1] FROM {X}": "8",
    f"SELECT CONCAT('x', x[0] = '2') FROM {X}": "xtrue",
    f"SELECT i FROM {X} WHERE x[z] = '2'": "1",
    f"SELECT MAX(x[i]) FROM {X} GROUP BY x[i]": "[7,8]",
    "WITH a AS (SELECT t.*, V AS x FROM t), b AS (SELECT * FROM a) SELECT x[i] FROM b": "[7,8]",
    "SELECT x[i] FROM (SELECT *, V AS x FROM range(1, 2) AS r(i)) AS q": "[7,8]",
    "SELECT y[i] FROM (SELECT i, t.*, V FROM t) AS q(i, a, b, c, e, y)": "[7,8]",
    "SELECT x[i] FROM (SELECT i, V AS x FROM t UNION SELECT * FROM (SELECT i, NULL FROM t))"
    " WHERE x[0] = '2'": "[7,8]",
    "SELECT w FROM (SELECT V AS x, x[i] AS w FROM t) AS q": "[7,8]",
    "SELECT w FROM (SELECT V AS x, CONCAT('x', x[0] = '2') AS w FROM t) AS q": "xtrue",
    "SELECT x[1] FROM (SELECT V AS x FROM t WHERE x[z] = '2') AS q": "[7,8]",
    "SELECT (SELECT MAX(x[i]) FROM t) FROM (SELECT V AS x) AS q": "[7,8]",
    "SELECT x[i] FROM (SELECT *, V AS y FROM has_x) AS q": "8",
    "SELECT m[k] FROM (SELECT *, MAP(['k'], [V[0]]) AS m FROM t) AS q": "2",
    "SELECT x[1][k] FROM (SELECT *, JSON_EXTRACT('{\"k\": 5}', '$.a', '$') AS x FROM t) AS q": "5",
    "SELECT CONCAT('n', n = 1) FROM (SELECT COUNT(*) AS n FROM t WHERE V[0] = '2') AS q": "ntrue",
    # the first of two columns of a name
    "WITH q AS (SELECT * FROM (SELECT V AS x, 1 AS i) AS a, (SELECT 'n' AS x) AS b) "
    "SELECT x[i] FROM q": "[7,8]",
    "WITH q AS (SELECT * FROM (SELECT MAP([1], [7]) AS x, 1 AS i) AS a, (SELECT V AS x) AS b) "
    "SELECT x[i] FROM q": "7",
    # sources in parentheses, and a WITH that reads the one around it
    "WITH a AS (SELECT V AS x), b AS (SELECT 1 AS i) SELECT x[i] FROM (a CROSS JOIN b)": "[7,8]",
    "SELECT q.x[t.i] FROM ((SELECT V AS x) AS q JOIN t ON TRUE)": "[7,8]",
    "WITH a AS (SELECT V AS x, 1 AS i) "
    "SELECT * FROM (WITH a AS (SELECT * FROM a) SELECT x[i] FROM a) AS q": "[7,8]",
    # only DuckDB knows what these give
    "SELECT CAST(V AS VARCHAR[])[i] FROM t": "[7,8]",
    "SELECT TRY_CAST(V AS VARCHAR[])[1] FROM t": "[7,8]",
    "SELECT (V || V)[i] FROM t": "[7,8]",
    "SELECT MAX_BY(V, i)[MAX(i)] FROM t": "[7,8]",
    "SELECT STRUCT_PACK(a := V).a[i] FROM t": "[7,8]",
    "SELECT MAX(V, 1)[0][1] FROM t": "[7,8]",
    "SELECT JSON_EXTRACT(V[1], '$[*]')[1]": "8",
    "SELECT (V[1] -> '$')[1]": "8",
    "SELECT (CASE WHEN i = 1 THEN V ELSE '[9]'::JSON END)[z] FROM t": "2",
    "SELECT COALESCE(V[1], TO_JSON(V))[i] FROM t": "8",
    "SELECT SPLIT(CONCAT(V[0]::VARCHAR, ',b'), ',')[i] FROM t": "b",
    "SELECT CAST(V[0] AS VARCHAR)[z] FROM t": "2",
    "SELECT ROW(V[0], 'b')[1]": "b",
    "SELECT (CASE WHEN V[0] = '2' THEN e END)[1] FROM keyed": "d",
    # a key keeps its type
    "SELECT JSON_EXTRACT(by_k[k], '$[1]', '$[0]')[0] FROM keyed": "6",
    "SELECT JSON_EXTRACT(by_d[d], '$[1]', '$[0]')[i] FROM keyed": "5",
    "SELECT JSON_EXTRACT(by_d[DATE '2024-01-01'], '$[1]', '$[0]')[0] FROM keyed": "6",
    "SELECT MAP_FROM_ENTRIES([(k, V[0])])[k] FROM keyed": "2",
    # a column that a join gives once, or not at all
    "WITH a AS (SELECT 1 AS k, 1 AS i), b AS (SELECT 1 AS k, V AS x), "
    "q(k, i, y) AS (SELECT * FROM a JOIN b USING (k)) SELECT y[i] FROM q": "[7,8]",
    "WITH a AS (SELECT 1 AS k, 1 AS i), b AS (SELECT 1 AS k, V AS x), "
    "q(k, i, y) AS (SELECT * FROM a NATURAL JOIN b) SELECT y[i] FROM q": "[7,8]",
    "SELECT x[i] FROM (SELECT 1 AS k) AS a SEMI JOIN (SELECT 1 AS k, 'n' AS x) AS b USING (k) "
    "JOIN (SELECT 1 AS k, V AS x, 1 AS i) AS c USING (k)": "[7,8]",
    "SELECT x[i] FROM (SELECT * FROM ((VALUES (1, V)) AS a(i, x) JOIN t AS b USING (i)))": "[7,8]",
    # a branch of a UNION that is not known
    "SELECT x[i] FROM (SELECT i, V AS x FROM t WHERE FALSE UNION ALL BY NAME "
    "SELECT * FROM has_x)": "8",
    # a name for a part of the columns, and one that is there twice
    "SELECT y[i] FROM (SELECT *, V AS y FROM t) AS q(i, k)": "[7,8]",
    "SELECT x[i] FROM (WITH p(i, x) AS (SELECT 1) SELECT *, V AS x FROM p)": "[7,8]",
    "SELECT w FROM (SELECT * RENAME (x AS y), y[i] AS w FROM (SELECT V AS x, 1 AS i))": "[7,8]",
    "SELECT [e[1] FOR e IN [V[1]]][0]": "8",
    "SELECT [e[i] FOR e IN [V]][0] FROM t": "[7,8]",
    "SELECT (SELECT MAX(l[1]) FROM keyed) FROM (SELECT MAP([1], [V]) AS l) AS q": "4",
}


@pytest.mark.parametrize("text", OVER_TABLE)
def test_what_reads_the_value_over_a_table(text: str) -> None:
    sql = re.sub(r"\bV\b", lambda _: VALUE, text)
    with duckdb.connect() as con:
        con.execute(TABLES)
        rows = con.execute(render(f"SELECT CAST(({sql}) AS VARCHAR)")).fetchall()
    assert rows == [(OVER_TABLE[text],)]


def test_a_column_of_a_table_beside_the_value_is_written_as_before() -> None:
    sql = f"SELECT l[i], l[1] FROM (SELECT *, {VALUE} AS x FROM t) AS q"
    assert render(sql).startswith('SELECT "l"["i"], "l"[2] FROM')


def test_indexes_one_in_another_end() -> None:
    sql = f"SELECT x{'[i]' * 12} FROM (SELECT *, {VALUE} AS x FROM t) AS q"
    with pytest.raises(NotWhole):
        render(sql)


def test_a_long_union_is_written() -> None:
    rest = " UNION ALL SELECT i, NULL FROM t" * 500
    sql = f"SELECT x[i] FROM (SELECT i, {VALUE} AS x FROM t{rest}) AS q"
    assert render(sql).count("UNION ALL") == 500


def test_a_function_of_another_column_of_the_name_stays() -> None:
    sql = f"SELECT SHA2(b.v, 512) AS h FROM (SELECT {VALUE} AS v) AS a, (SELECT 'k' AS v) AS b"
    assert 'SHA256("b"."v")' in render(sql)


def test_an_expression_beside_the_call_is_written_as_before() -> None:
    other = "CONCAT('x', 1 = 1), [7, 8][i]"
    alone = render(f"SELECT {other} FROM {ROW}").split(" FROM ")[0].removeprefix("SELECT ")
    assert alone in render(f"SELECT {VALUE}, {other} FROM {ROW}")


@pytest.mark.parametrize(
    "text",
    [
        "REGEXP_REPLACE(CAST(V[0] AS VARCHAR), 'a', 'b', 1, 2)",
        "LEFT(CAST(V[0] AS VARCHAR), 1, 9)",
    ],
)
def test_a_function_around_a_call_that_loses_a_part_is_refused(text: str) -> None:
    with pytest.raises(NotWhole, match="loses a part"):
        render(f"SELECT {text.replace('V[', VALUE + '[')}")


# DuckDB itself refuses each of these in the list that stands in the text in full
REFUSED_BY_DUCKDB = {
    "'$.a', p": ', "p"]',
    "'$..a', '$.b'": "..",
    "'$.\"a\"*', '$.b'": '"*',
    "'$.a', '$.v[*]'": "'$.v[*]'",
    "'$. *', '$.b'": "'$.*'",
    "'$.*a', '$.b'": "'$.*.\"a\"'",
    "'$.a', NULL": ", NULL]",
    "'$.a', '$.v['": "'$.v['",
    "'$.a', (SELECT '$.b')": "(SELECT '$.b')",
    "'$.a', CAST('$.b' AS VARCHAR FORMAT 'foo')": "FORMAT 'foo'",
    "'$.a', EXISTS(1)": "EXISTS(1)",
    "'$.a', EXISTS('$.b' ORDER BY 1)": "EXISTS('$.b' ORDER BY 1",
    "'$.a', '$.b' || ANY(SELECT 'b')": "ANY (SELECT 'b')",
    "'$.a', NOT ANY(SELECT 'b')": "NOT ANY (SELECT 'b')",
    "'$.a', ROW('$.b' ORDER BY 1)": "ROW('$.b' ORDER BY 1",
    "'$.a', FIRST_VALUE('$.b' IGNORE NULLS)": "IGNORE NULLS)",
    "'$.a', '$.b' LIMIT 1": "'$.b' LIMIT 1]",
}


@pytest.mark.parametrize("paths", REFUSED_BY_DUCKDB)
def test_duckdb_refuses_the_whole_list(paths: str) -> None:
    sql = render(call(paths) + " FROM (SELECT '$.b' AS p) AS t")
    assert REFUSED_BY_DUCKDB[paths] in sql
    with pytest.raises((duckdb.BinderException, duckdb.ParserException)):
        ask(sql)


# sqlglot drops a part of each of these, or writes it where it means something else
NOT_WHOLE = {
    "CONCAT('$.', 'b' ORDER BY 1)": "CONCAT",
    "CONCAT(SELECT '$.', 'b')": "CONCAT",
    "MOD(3, 2 ORDER BY 1)": "MOD",
    "CONCAT('$.', 'b') OVER ()": "CONCAT",
    "REGEXP_REPLACE('$.aa', 'a', 'b', 1, 2)": "REGEXP_REPLACE",
    "COALESCE('$.b' RESPECT NULLS, 'foo')": "COALESCE",
    "LEFT('$.b', 3, 9)": "LEFT",
    "CHR(36, 46)": "CHR",
    "SHA2('a', 511 + 1)": "SHA2",
    "LAST_DAY(DATE '2024-01-02', LOWER('YEAR'))": "LAST_DAY",
    "JSON_OBJECTAGG('a': 1 WITH UNIQUE KEYS)": "JSON_OBJECT_AGG",
    "(SELECT '$.b' FETCH FIRST 1 ROWS WITH TIES)": "SELECT",
    "(SELECT '$.b' FETCH FIRST 1 PERCENT ROWS ONLY)": "SELECT",
    "(SELECT '$.b' FROM t LATERAL VIEW OUTER EXPLODE(l) q AS x)": "SELECT",
    "(SELECT '$.b' FROM t RIGHT SEMI JOIN u USING (x))": "SELECT",
    "UPPER(FIRST(x RESPECT NULLS))": "FIRST",
    "UPPER(CONCAT('$.', LEFT('b', 1, 9)))": "LEFT",
}


@pytest.mark.parametrize("path", NOT_WHOLE)
def test_a_lost_part_is_refused(path: str) -> None:
    with pytest.raises(NotWhole) as refused:
        render(call(f"'$.a', {path}"))
    assert NOT_WHOLE[path] in str(refused.value)
    assert "$." not in str(refused.value)  # no value of the query
    with pytest.raises(NotWhole):
        render(call("'$.a', '$.b'", f"CASE WHEN {path} = '1' THEN {DOC} END"))


def test_what_stands_outside_the_call_is_written_as_before() -> None:
    other = "REGEXP_REPLACE('aa', 'a', 'b', 1, 2), MOD(7, 2), d.v -> '$.a.b'"
    sql = f"SELECT {other} FROM d"
    alone = render(sql).removeprefix("SELECT ").removesuffix(' FROM "d"')
    assert alone in render(f"SELECT JSON_EXTRACT(d.v, '$.a', '$.b'), {other} FROM d")


@pytest.mark.parametrize("space", ["", " ", "\n"])
def test_a_part_that_duckdb_has_not_is_refused(space: str) -> None:
    for path, kind in (
        ("$.v[0:1]", "slice"),
        ("$.v[0,1]", "union"),
        ("$.v[?(@.a)]", "filter"),
        ("$.v[(@.length-1)]", "script"),
        ("v[0:1]", "slice"),
    ):
        with pytest.raises(NotWhole, match=f"a path with a {kind}"):
            render(call(f"'{space}{path}', '$.b'"))


def test_a_recursion_in_a_nested_path() -> None:
    """DuckDB takes it in a path alone, and not in a list."""
    document = """'{"a": {"b": 1}, "c": {"a": {"b": 2}}}'"""
    for path, native in ((".a..b", "$.a..b"), (" $..b", "$..b"), ('$.."a".b', "$..a.b")):
        nested = f"JSON_EXTRACT({document}, '{path}')"
        expected = ask(f"SELECT json_extract(json_extract({document}, '{native}'), ['$', '$[0]'])")
        assert ask(render(call("'$', '$[0]'", nested))) == expected
        with pytest.raises(duckdb.BinderException):
            ask(render(call(f"'{path}', '$.b'")))


def test_a_path_of_another_tree() -> None:
    """Without the text of the query a backslash can be read in two ways."""
    assert "'$.\"a b\"[0]'" in compare.render(
        sqlglot.parse_one("SELECT JSON_EXTRACT(d, '$.a b[0]', '$.c')"), "duckdb"
    )
    with pytest.raises(NotWhole, match="for certain"):
        compare.render(sqlglot.parse_one(r"SELECT JSON_EXTRACT(d, '$.a\b', '$.c')"), "duckdb")


@pytest.mark.parametrize("path", ["$./*x*/*", "$.a--b[0]", "--]", "$../*x*/[0]"])
def test_a_path_with_a_comment_is_refused(path: str) -> None:
    """The parser skips what it takes for a comment in a path, and DuckDB reads it as a key."""
    with pytest.raises(NotWhole, match="a path that cannot be read for certain"):
        render(call(f"'{path}', '$.b'"))


def test_a_list_made_here_has_the_name_of_the_call() -> None:
    with pytest.raises(NotWhole, match="in full: JSON_EXTRACT"):
        render(call("'$', '$' IGNORE NULLS"))


@pytest.mark.parametrize("dialect", ["snowflake", "postgres", "bigquery"])
def test_another_engine_is_written_as_before(dialect: str) -> None:
    sql = call("'$.a', '$.b'", "MOD(7, 2)")
    tree = sqlglot.parse_one(sql)
    assert render(sql, dialect) == tree.sql(dialect=dialect, identify=True)


def test_controls() -> None:
    assert ask(render(call("'$.a'"))) == (["JSON"], [("4",)])
    assert ask(render(call("['$.a', '$.b']"))) == (["JSON[]"], [(["4", "5"],)])
    scalar = call("'$.a', '$.b'").replace("JSON_EXTRACT", "JSON_EXTRACT_SCALAR")
    assert ask(render(scalar)) == (["VARCHAR"], [("4",)])
    assert ask(render(f"SELECT {DOC} -> '$.a'")) == (["JSON"], [("4",)])
    qualified = "SELECT main.JSON_EXTRACT(d, '$.a', '$.b')"
    assert render(qualified) == """SELECT "main".JSON_EXTRACT("d", '$.a', '$.b')"""
    with sqlite3.connect(":memory:") as lite:
        for key, expected in (("b", "[4,5]"), ("c", "[4,6]")):
            sql = render(call(f"'$.a', '$.{key}'"), "sqlite")
            assert lite.execute(sql).fetchone() == (expected,)


@pytest.mark.parametrize("dialect", [" duckdb", "duckdb,version=2.0.0"])
def test_each_spelling_of_the_dialect(dialect: str) -> None:
    tree = compare.bind(call("'$.a', '$.b'"), {})
    before = tree.copy()
    assert ask(compare.render(tree, dialect)) == (["JSON[]"], [(["4", "5"],)])
    assert tree == before


# --- the two paths of the command line -----------------------------------------------------------

AB, AC = call("'$.a', '$.b'"), call("'$.a', '$.c'")
MISSING = call("'$.x', '$.b'")
QUANTIFIED = call("'$[0]', '$[1]'", DOCUMENTS["ALL over VALUES"])
LISTED = call("['$[0]', '$[1]']", DOCUMENTS["ALL over VALUES"])
BY_COLUMN = call("'$[0]', p", "'[7,8]'") + " FROM (SELECT '$[1]' AS p) t"
SLICE, UNION = call("'$.v[0:1]', '$.b'"), call("'$.v[0,1]', '$.a'")
LOST = call("'$.a', REGEXP_REPLACE('$.aa', 'a', 'b', 1, 2)")
NO_ROW = "SELECT 1 WHERE FALSE"
GROUPED = f"SELECT CONCAT('ok=', JSON_EXTRACT({DOC}, '$.a', '$.{{}}')[1] = '5')".replace(
    DOC, DOC.replace("{", "{{").replace("}", "}}")
)
GROUPED_NATIVE = "SELECT 'ok=true'"
AB_ALONE = AB.removeprefix("SELECT ")
FIVE_SIX = call("'$[0]', '$[1]'", "'[5, 6]'").removeprefix("SELECT ")
SAME_NAME = "SELECT x[i] AS w FROM (SELECT CAST('[5, 6, 7]' AS JSON) AS x, {} AS i) AS q"
INDEXED = f"{AB}[i] FROM (SELECT 1 AS i) AS t"
INDEXED_NATIVE = f"{call("['$.a', '$.b']")}[1]"
KEPT_BY_TEXT = f"SELECT 1 WHERE ({GROUPED.format('b')}) = 'ok=true'"
KEPT_BY_INDEX = f"SELECT 1 FROM (SELECT 1 AS i) AS t WHERE {AB.removeprefix('SELECT ')}[i] = '5'"


def one_if(condition: str, sql: str) -> str:
    return f"SELECT 1 WHERE ({sql.removeprefix('SELECT ')}) {condition}"


STARRED = f"FROM (SELECT *, {AB_ALONE} AS x FROM range(1, 2) AS r(i)) AS q"


# item: consumer, reference, mode, outcome, reference_read
ITEMS: dict[str, tuple[str, str, str, str, bool | None]] = {
    "grouped": (GROUPED.format("b"), GROUPED.format("c"), "same_rows", "fail", True),
    "grouped-native": (GROUPED.format("b"), GROUPED_NATIVE, "same_rows", "pass", True),
    "grouped-filter": ("SELECT 1", KEPT_BY_TEXT, "same_count", "pass", True),
    "index": (INDEXED, f"{AB}[0]", "same_rows", "fail", True),
    "index-native": (INDEXED, INDEXED_NATIVE, "same_rows", "pass", True),
    # the script puts both sides into one query, and a name of one side is none of the other
    "same-name": (
        SAME_NAME.format(0),
        f"SELECT x[1] AS w FROM (SELECT {FIVE_SIX} AS x) AS q",
        "same_rows",
        "fail",
        True,
    ),
    "same-output": (
        f"SELECT CAST({AB_ALONE}[1] AS INT) AS x",
        f"SELECT CAST(x[i] AS INT) AS x FROM (SELECT {AB_ALONE} AS x, 1 AS i) AS q",
        "same_rows",
        "pass",
        True,
    ),
    "star": (
        f"SELECT CONCAT('ok=', x[1] = '5') {STARRED}",
        f"SELECT CONCAT('ok=', x[1] = '5') {STARRED}".replace("$.b", "$.c"),
        "same_rows",
        "fail",
        True,
    ),
    "star-index": (f"SELECT x[i] AS w {STARRED}", f"{AB}[0] AS w", "same_rows", "fail", True),
    "star-native": (f"SELECT x[i] AS w {STARRED}", INDEXED_NATIVE, "same_rows", "pass", True),
    "index-filter": ("SELECT 1", KEPT_BY_INDEX, "same_count", "pass", True),
    "different": (AB, AC, "same_rows", "fail", True),
    "equal": (AB, AB, "same_rows", "pass", True),
    "order": (call("'$.b', '$.a'"), AB, "same_rows", "fail", True),
    "missing": (MISSING, MISSING, "same_rows", "pass", True),
    "native": (AB, call("['$.a', '$.b']"), "same_rows", "pass", True),
    "count": (AB, AC, "same_count", "pass", True),
    "filtered": ("SELECT 1", one_if("IS NULL", MISSING), "same_count", "fail", False),
    "kept": ("SELECT 1", one_if("IS NOT NULL", QUANTIFIED), "same_count", "pass", True),
    "nulls": (call("'$.a', '$.b'", "NULL"),) * 2 + ("same_rows", "empty", False),
    "quantified": (QUANTIFIED, LISTED, "same_rows", "pass", True),
    "predicate": (AB, AC, "same_predicate", "fail", True),
    "bad-consumer": (BY_COLUMN, QUANTIFIED, "same_rows", "error", True),
    "bad-consumer-empty": (BY_COLUMN, NO_ROW, "same_count", "error", False),
    "bad-reference": (AB, SLICE, "same_rows", "error", None),
    "union": (UNION, AB, "same_rows", "error", True),
    "lost-consumer": (LOST, AB, "same_rows", "error", True),
    "lost-reference": (AB, LOST, "same_rows", "error", None),
    "lost-predicate": (LOST, LOST, "same_predicate", "pass", None),
    "zz-control": ("SELECT 1", "SELECT 1", "same_rows", "pass", True),
}


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "model"
    shutil.copytree(CASE, root)
    source = root / "sources" / "stats-db.yaml"
    engine = "engine: duckdb\ndsn_env: TEST_PATHS_DB"
    source.write_text(source.read_text().replace("engine: postgres", engine))
    monkeypatch.setenv("TEST_PATHS_DB", MEMORY)
    (root / "consumers").mkdir()
    echo = 'def compile(request, layer):\n    return request["sql"]\n'
    (root / "consumers" / "echo.py").write_text(echo)
    layer = root / "semantic" / "employment"
    with (layer / "consumer.yaml").open("a") as file:
        file.write("\ninterface: consumers/echo.py:compile\ncorpus:\n  location: corpus\n")
    (layer / "corpus").mkdir()
    for name, (sql, reference, mode, _, _) in ITEMS.items():
        item = {"id": name, "request": {"sql": sql}, "reference": reference, "mode": mode}
        (layer / "corpus" / f"{name}.yaml").write_text(json.dumps(item))
    return root


def equivalence(root: Path, command: str, *more: str) -> int:
    args = ["equivalence", command, "--root", str(root), "--layer", "employment", *more]
    result = CliRunner().invoke(app, args)
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result.exit_code


def check_run(root: Path) -> None:
    run = json.loads((root / "equivalence" / "last-run.json").read_text())
    entry = run["layers"]["employment"]
    found = {k: (v["outcome"], v.get("reference_read")) for k, v in entry["items"].items()}
    assert found == {name: (outcome, read) for name, (*_, outcome, read) in ITEMS.items()}
    assert entry["proven"] is False


def test_the_local_run(root: Path) -> None:
    assert equivalence(root, "run") == 1
    check_run(root)
    report = (root / "generated" / "equivalence-employment.md").read_text()
    lost = "query failed: JSON_EXTRACT with several paths cannot be written for DuckDB in full"
    assert f"consumer {lost}: REGEXP_REPLACE" in report
    assert f"reference {lost}: REGEXP_REPLACE" in report
    assert "consumer query failed: BinderException" in report


def test_the_side_that_is_named() -> None:
    """The consumer, when both sides fail; no side, when one does not parse."""
    lost = "query failed: JSON_EXTRACT with several paths cannot be written for DuckDB in full"
    for sql, reference, detail in (
        (LOST, LOST, f"consumer {lost}: REGEXP_REPLACE"),
        ("SELECT x", LOST, "consumer query failed: BinderException"),
        (LOST, "SELECT x", f"consumer {lost}: REGEXP_REPLACE"),
        (LOST, "SELECT FROM WHERE (", "SQL does not parse"),
    ):
        item = CorpusItem(id="x", request={}, reference=reference, mode="same_rows")
        setup = SimpleNamespace(layer=None, tables={})
        found = harness._one(lambda _r, _l, sql=sql: sql, item, setup, MEMORY, "duckdb")
        assert found.detail.startswith(detail)


@needs_duckdb_shell
def test_the_script(root: Path, tmp_path: Path) -> None:
    assert equivalence(root, "script", "--dialect", "duckdb") == 0
    script = root / "equivalence" / "scripts" / "employment.duckdb.sh"
    env = {k: v for k, v in os.environ.items() if k != "RUN_SQL"} | {"DUCKDB_DB": ":memory:"}
    done = subprocess.run(
        ["bash", str(script)], cwd=tmp_path, env=env, capture_output=True, check=True
    )
    (tmp_path / "results.jsonl").write_bytes(done.stdout)
    assert equivalence(root, "run", "--results", str(tmp_path / "results.jsonl")) == 1
    check_run(root)
    lines = [json.loads(line) for line in done.stdout.decode().splitlines()[1:]]
    counts = {line["item"]: line.get("measurement") for line in lines if "item" in line}
    assert list(counts["different"].values()) == [1, 1, 1, 1]
    assert (counts["filtered"]["consumer_rows"], counts["filtered"]["reference_rows"]) == (1, 0)
    values = {
        line["reference"]: line["measurement"]["reference_values"]
        for line in lines
        if "reference" in line and "measurement" in line
    }
    assert values == {name: int(read) for name, (*_, read) in ITEMS.items() if read is not None}
    assert "# lost-consumer: the consumer's SQL is not asked: JSON_EXTRACT" in script.read_text()
    assert "# lost-reference: the reference is not asked: JSON_EXTRACT" in script.read_text()


def test_the_bench(root: Path) -> None:
    """The bench writes the answer of a consumer and runs it against the rows of the reference."""
    setup = harness.setup(root, load_model(root), "employment", None)
    answer = bench.consumer_source(root, setup, "duckdb")
    for item, verdict in (
        ("quantified", "pass"),
        ("different", "fail"),
        ("lost-consumer", "error"),
    ):
        reference = ask(render(ITEMS[item][1]))[1]
        sql = answer(bench.Ask("", "", item, 1, "")).sql
        assert bench.judge(sql, reference, MEMORY, "duckdb") == verdict
