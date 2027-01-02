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
