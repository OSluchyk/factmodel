"""DuckDB compares all requested paths in one cell, including missing members."""

import sqlite3
from collections.abc import Iterator

import duckdb
import pytest

from factmodel.equivalence import compare

DOC = """'{"a": 4, "b": 5, "c": 6, "v": [7,8]}'"""
AB = f"SELECT JSON_EXTRACT({DOC}, '$.a', '$.b')"
AC = f"SELECT JSON_EXTRACT({DOC}, '$.a', '$.c')"


@pytest.fixture
def db() -> Iterator[duckdb.DuckDBPyConnection]:
    with duckdb.connect() as con:
        yield con


def _render(query: str) -> str:
    return compare.render(compare.bind(query, {}), "duckdb")


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        ("'$.a', '$.b'", ["4", "5"]),
        ("'$.c', '$.b', '$.b', '$.a'", ["6", "5", "5", "4"]),
        ("'$.missing', '$.b'", [None, "5"]),
        ("'$.missing', '$.other'", [None, None]),
        ("'$.v[0]', '$.v[1]'", ["7", "8"]),
        ("'$.a', CONCAT('$.', 'c')", ["4", "6"]),
        ("CONCAT('$.', 'b'), '$.a'", ["5", "4"]),
        ("'$.v', '$.a'", ["[7,8]", "4"]),
    ],
)
def test_paths(db: duckdb.DuckDBPyConnection, paths: str, expected: list[str | None]) -> None:
    result = db.execute(_render(f"SELECT JSON_EXTRACT({DOC}, {paths})"))
    assert str(result.description[0][1]) == "JSON[]"
    assert result.fetchall() == [(expected,)]


def test_bound_path_and_literal(db: duckdb.DuckDBPyConnection) -> None:
    sql = """SELECT JSON_EXTRACT('{"a.b": 1, "a": {"b": 2}}', 'a.b', 'a.b'),
                    JSON_EXTRACT('{"a.b": 1}', '$."a.b"', '$')"""
    assert db.execute(_render(sql)).fetchone() == (["2", "1"], ["1", '{"a.b":1}'])


def test_nested_call_in_a_subquery(db: duckdb.DuckDBPyConnection) -> None:
    sql = """SELECT (SELECT JSON_EXTRACT(
                 JSON_EXTRACT('{"a": 3, "b": {"c": 4}}', '$.a', '$.b')[1], '$.c', '$.d'
             ))"""
    assert db.execute(_render(sql)).fetchone() == (["4", None],)


def test_columns_and_nulls(db: duckdb.DuckDBPyConnection) -> None:
    sql = """SELECT JSON_EXTRACT(t.j, '$.s', '$.n', '$.z'),
                    JSON_EXTRACT(t.j, '$.n', '$.s'), JSON_EXTRACT(NULL, '$.s', '$.n')
             FROM (SELECT '{"s": "ok", "n": null}' AS j) t"""
    result = db.execute(_render(sql))
    assert [str(d[1]) for d in result.description] == ["JSON[]"] * 3
    assert result.fetchone() == (['"ok"', "null", None], ["null", '"ok"'], None)


def test_counts_and_reference(db: duckdb.DuckDBPyConnection) -> None:
    a, b = compare.bind(AB, {}), compare.bind(AC, {})
    query = compare.count_query(a, b)
    assert db.execute(compare.render(query, "duckdb")).fetchone() == (1, 1, 1, 1)
    missing = AB.replace("$.a", "$.absent")
    values = compare.value_query(compare.bind(missing, {}))
    assert db.execute(compare.render(values, "duckdb")).fetchone() == (1,)
    where = f"SELECT 1 WHERE ({missing.removeprefix('SELECT ')}) IS NULL"
    assert db.execute(_render(where)).fetchall() == []


@pytest.mark.parametrize("path", ["'$.v[*]'", "'$.v['", "NULL", "p"])
def test_duckdb_rejects_the_full_list(db: duckdb.DuckDBPyConnection, path: str) -> None:
    sql = f"SELECT JSON_EXTRACT({DOC}, '$.a', {path}) FROM (SELECT '$.v' AS p) t"
    with pytest.raises(duckdb.BinderException):
        db.execute(_render(sql))


@pytest.mark.parametrize("path", ["$.v[0:1]", "$.v[0,1]", "$..a"])
def test_no_partial_path(db: duckdb.DuckDBPyConnection, path: str) -> None:
    with pytest.raises(compare.UnsupportedJSONPath, match="JSON path"):
        db.execute(_render(f"SELECT JSON_EXTRACT({DOC}, '{path}', '$.b')"))


def test_controls(db: duckdb.DuckDBPyConnection) -> None:
    sql = f"""SELECT JSON_EXTRACT({DOC}, '$.a'), JSON_EXTRACT({DOC}, ['$.a','$.b']),
                     JSON_EXTRACT_SCALAR({DOC}, '$.a'), {DOC} -> '$.a'"""
    result = db.execute(_render(sql))
    assert [str(d[1]) for d in result.description] == ["JSON", "JSON[]", "VARCHAR", "JSON"]
    assert result.fetchone() == ("4", ["4", "5"], "4", "4")
    with sqlite3.connect(":memory:") as lite:
        for query, expected in [(AB, "[4,5]"), (AC, "[4,6]")]:
            tree = compare.bind(query, {})
            before = tree.sql()
            compare.render(tree, "duckdb")
            assert tree.sql() == before
            assert lite.execute(compare.render(tree, "sqlite")).fetchone() == (expected,)


def test_wildcard_after_a_key(db: duckdb.DuckDBPyConnection) -> None:
    doc = """'{"a": 1, "a*": 9, "b": 2}'"""
    sql = f"""SELECT JSON_EXTRACT({doc}, '$."a*"', '$.b')"""
    assert db.execute(_render(sql)).fetchone() == (["9", "2"],)
    with pytest.raises(compare.UnsupportedJSONPath):
        _render(f"""SELECT JSON_EXTRACT({doc}, '$."a"*', '$.b')""")


def test_slice_inside_the_document() -> None:
    sql = f"SELECT JSON_EXTRACT(JSON_EXTRACT({DOC}, '$.v[0:1]'), '$[0]', '$[1]')"
    with pytest.raises(compare.UnsupportedJSONPath):
        _render(sql)


@pytest.mark.parametrize(
    "argument",
    [
        "'$.b' ORDER BY 1",
        "'$.b' LIMIT 1",
        "'$.b' FETCH FIRST 1 ROWS ONLY",
        "'$.b' HAVING MAX 1",
        "'$.b' IGNORE NULLS",
        "'$.b' RESPECT NULLS",
        "DISTINCT '$.b'",
        "p := '$.b'",
        "p => '$.b'",
        "SELECT '$.b'",
    ],
)
def test_not_a_list_element(argument: str) -> None:
    with pytest.raises(compare.UnsupportedJSONPath):
        _render(f"SELECT JSON_EXTRACT({DOC}, '$.a', {argument})")


def test_subquery_is_left_to_duckdb(db: duckdb.DuckDBPyConnection) -> None:
    sql = f"SELECT JSON_EXTRACT({DOC}, '$.a', (SELECT '$.b' LIMIT 1))"
    with pytest.raises(duckdb.BinderException, match="constant"):
        db.execute(_render(sql))


@pytest.mark.parametrize("dialect", [" duckdb", "duckdb,version=2.0.0"])
def test_duckdb_settings(db: duckdb.DuckDBPyConnection, dialect: str) -> None:
    sql = compare.render(compare.bind(AB, {}), dialect)
    assert db.execute(sql).fetchone() == (["4", "5"],)


def test_backslashes_in_a_bound_key(db: duckdb.DuckDBPyConnection) -> None:
    sql = r"""SELECT JSON_EXTRACT('{"a\\\\b": 1, "a\\b": 2}', '$.a\\b', '$.a\\b', '$.a\b')"""
    assert db.execute(_render(sql)).fetchone() == (["1", "1", "2"],)


@pytest.mark.parametrize(
    "argument",
    [
        "VALUES ('$.b')",
        "ARRAY('$.b' ORDER BY 1)",
        "STRUCT('$.b' ORDER BY 1)",
        "LIST('$.b' LIMIT 1)",
        "FIRST('$.b' HAVING MAX 1)",
        "LISTAGG('$.b' LIMIT 1)",
        "ARRAY(DISTINCT '$.b')",
        "JSON_OBJECT('a', 1 NULL ON NULL)",
        "('$.b' AS k)",
        "ANY (SELECT 'b')",
        "CONCAT('$.', 'b' ORDER BY 1)",
        "CONCAT('$.', 'b' LIMIT 1)",
        "CONCAT('$.', 'b' HAVING MAX 1)",
        "CONCAT('$.', 'b' IGNORE NULLS)",
        "COALESCE('$.b' RESPECT NULLS, 'foo')",
        "REGEXP_REPLACE('$.aa', 'a', 'b', 1, 2)",
    ],
)
def test_no_partial_expression(argument: str) -> None:
    with pytest.raises(compare.UnsupportedJSONPath):
        _render(f"SELECT JSON_EXTRACT({DOC}, '$.a', {argument})")


def test_nested_keys(db: duckdb.DuckDBPyConnection) -> None:
    sql = r"""SELECT JSON_EXTRACT(
        JSON_EXTRACT('{"a\\\\b": {"x": 1}, "a\\b": {"x": 2}}', '$.a\\b'), '$.x', '$.z'),
        JSON_EXTRACT('{"x": 1, "y": 2}', '$.z',
            JSON_EXTRACT_SCALAR('{"a\\\\b": "$.x", "a\\b": "$.y"}', '$.a\\b'))"""
    assert db.execute(_render(sql)).fetchone() == (["1", None], [None, "1"])


def test_strict_rendering_is_local_to_the_call(db: duckdb.DuckDBPyConnection) -> None:
    other = "REGEXP_REPLACE('aa', 'a', 'b', 1, 2)"
    query = f"{AB}, {other}"
    assert db.execute(_render(query)).fetchone() == (["4", "5"], "ba")


def test_struct_and_aggregate_arguments(db: duckdb.DuckDBPyConnection) -> None:
    sql = """SELECT JSON_EXTRACT(TO_JSON({'a': 1, 'b': 2}), '$.a', '$.b'),
                    JSON_EXTRACT(TO_JSON(LIST(j ORDER BY j)), '$[0]', '$[1]')
             FROM (VALUES (2), (1)) AS t(j)"""
    assert db.execute(_render(sql)).fetchone() == (["1", "2"], ["1", "2"])


@pytest.mark.parametrize(
    "document",
    [
        f"CASE WHEN EXISTS (SELECT 1) THEN {DOC} END",
        f"(SELECT {DOC} WHERE EXISTS (VALUES (1)))",
        f"IF(EXISTS (SELECT 1 UNION SELECT 2), {DOC}, NULL)",
    ],
)
def test_query_in_the_document(db: duckdb.DuckDBPyConnection, document: str) -> None:
    sql = f"SELECT JSON_EXTRACT({document}, '$.a', '$.b')"
    assert db.execute(_render(sql)).fetchone() == (["4", "5"],)


def test_query_in_a_path(db: duckdb.DuckDBPyConnection) -> None:
    path = "CASE WHEN EXISTS (SELECT 1) THEN '$.b' END"
    with pytest.raises(duckdb.BinderException, match="constant"):
        db.execute(_render(f"SELECT JSON_EXTRACT({DOC}, '$.a', {path})"))


@pytest.mark.parametrize("source", ["SELECT 1 UNION ALL SELECT 2", "VALUES (1), (2)"])
def test_array_of_query_results(db: duckdb.DuckDBPyConnection, source: str) -> None:
    sql = f"SELECT JSON_EXTRACT(TO_JSON(ARRAY({source})), '$[0]', '$[1]')"
    assert db.execute(_render(sql)).fetchone() == (["1", "2"],)
