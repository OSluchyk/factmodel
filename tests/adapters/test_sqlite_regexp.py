"""``REGEXP`` on the SQLite connections of the ``sql`` adapter, by the kinds of its arguments.

SQLite has no such function of its own. The one SQLAlchemy registers fails on a number or a NULL
pattern beside a text, where the ``sqlite3`` shell has a value; ``engine_of`` puts another in its
place.
"""

import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from factmodel.adapters import sql as sql_adapter
from factmodel.equivalence import compare, harness

ROWS = (
    "(SELECT '1' AS o, 2 AS i, -2 AS neg, 9223372036854775807 AS big, 'abc' AS s, "
    "NULL AS n, 1.5 AS f, CAST('a' AS BLOB) AS b) AS t"
)
FAILED = "failed"
# these failed before: a whole number, a truth value or a NULL pattern
HAS_A_VALUE: dict[str, tuple[str, Any]] = {
    "F1 a number": ("REGEXP_LIKE(i, '2')", 1),
    "F2 a condition as the pattern": ("REGEXP_LIKE(o, (i = 2))", 1),
    "F3 a null pattern": ("REGEXP_LIKE(s, NULL)", None),
    "F4 a null field as the pattern": ("REGEXP_LIKE(s, n)", None),
    "F5 a number as the pattern": ("REGEXP_LIKE(s, i)", 0),
    "F6 two numbers": ("REGEXP_LIKE(i, 2)", 1),
    "F7 a number and null": ("REGEXP_LIKE(i, NULL)", None),
    "F8 the largest number": ("REGEXP_LIKE(big, '^9223372036854775807$')", 1),
    "F9 a negative number": ("REGEXP_LIKE(neg, '^-2$')", 1),
    "F10 a number that does not match": ("REGEXP_LIKE(i, '3')", 0),
    "F11 a false condition": ("REGEXP_LIKE(o, (s IS NULL))", 0),
    "F12 a flag in the pattern": ("REGEXP_LIKE(i, '(?i)2')", 1),
    "F13 a real and null": ("REGEXP_LIKE(f, NULL)", None),
    "F14 a blob and null": ("REGEXP_LIKE(b, n)", None),
    "F15 a number in a text": ("REGEXP_LIKE('02', i)", 1),
    "F16 a text longer than the number": ("REGEXP_LIKE(i, '02')", 0),
    "F17 an empty text": ("REGEXP_LIKE('', i)", 0),
    "F18 an empty pattern": ("REGEXP_LIKE(i, '')", 1),
    "the smallest number": ("REGEXP_LIKE(-9223372036854775807 - 1, '^-9223372036854775808$')", 1),
    "rlike": ("i RLIKE '2'", 1),
}
# these are as they were
AS_BEFORE: dict[str, tuple[str, Any]] = {
    "C1 a match": ("REGEXP_LIKE(s, 'b')", 1),
    "C2 no match": ("REGEXP_LIKE(s, 'z')", 0),
    "C3 a null text": ("REGEXP_LIKE(n, 'a')", None),
    "C4 two nulls": ("REGEXP_LIKE(n, n)", None),
    "C5 a number cast to a text": ("REGEXP_LIKE(CAST(i AS TEXT), '2')", 1),
    "C6 a pattern of Python": ("REGEXP_LIKE(s, '(?i)B')", 1),
    "C7 an anchor": ("REGEXP_LIKE(s, '^b')", 0),
    "C8 an invalid pattern": ("REGEXP_LIKE(s, '(')", FAILED),
    "C9 a real": ("REGEXP_LIKE(f, '5')", FAILED),
    "C10 a real as the pattern": ("REGEXP_LIKE(s, f)", FAILED),
    "C11 a blob": ("REGEXP_LIKE(b, 'a')", FAILED),
    "C12 a blob as the pattern": ("REGEXP_LIKE(s, b)", FAILED),
    "C13 a number and an invalid pattern": ("REGEXP_LIKE(i, '(')", FAILED),
    "C15 two blobs": ("REGEXP_LIKE(b, b)", 1),
    "C16 null and an invalid pattern": ("REGEXP_LIKE(n, '(')", None),
    "C17 null and a blob": ("REGEXP_LIKE(n, b)", None),
    "a number too large for a whole number": ("REGEXP_LIKE(9223372036854775808, '9')", FAILED),
    "a real and a number": ("REGEXP_LIKE(f, i)", FAILED),
    "a blob and a number": ("REGEXP_LIKE(b, i)", FAILED),
    "a number and a real": ("REGEXP_LIKE(i, f)", FAILED),
    "a number and a blob": ("REGEXP_LIKE(i, b)", FAILED),
    "two reals": ("REGEXP_LIKE(f, f)", FAILED),
    "a real and a blob": ("REGEXP_LIKE(f, b)", FAILED),
    "a blob and a real": ("REGEXP_LIKE(b, f)", FAILED),
}


def _value(url: str, query: str) -> Any:
    rows = harness._fetch(url, query)
    return FAILED if rows is None else rows[0][0]


def _holds(got: Any, want: Any) -> None:
    assert (type(got), got) == (type(want), want)


def _of(expression: str) -> Any:
    query = compare.bind(f"SELECT {expression} AS v FROM {ROWS}", {})
    return _value("sqlite://", compare.render(query, "sqlite"))


@pytest.mark.parametrize("name", HAS_A_VALUE)
def test_a_number_or_a_null_has_a_value(name: str) -> None:
    expression, want = HAS_A_VALUE[name]
    _holds(_of(expression), want)


@pytest.mark.parametrize("name", AS_BEFORE)
def test_the_rest_is_as_before(name: str) -> None:
    expression, want = AS_BEFORE[name]
    _holds(_of(expression), want)


@pytest.mark.parametrize(
    ("expression", "want"),
    [
        pytest.param("CAST(x'ff' AS TEXT) REGEXP NULL", FAILED, id="a text that is not UTF-8"),
        pytest.param("NULL REGEXP CAST(x'ff' AS TEXT)", FAILED, id="such a text as the pattern"),
        pytest.param("x'ff' REGEXP NULL", None, id="the same bytes as a blob"),
        pytest.param("NULL REGEXP x'ff'", None, id="such a blob as the pattern"),
    ],
)
def test_a_text_the_driver_cannot_decode_fails_also_beside_null(expression: str, want: Any) -> None:
    # the driver refuses it before it calls the function
    _holds(_value("sqlite://", f"SELECT {expression}"), want)


@pytest.mark.parametrize(
    ("where", "want"),
    [
        pytest.param("i REGEXP '2'", {"measurement": {"n": 1}}, id="M1 a number"),
        pytest.param("'12' REGEXP i", {"measurement": {"n": 1}}, id="M2 a number as the pattern"),
        pytest.param("CAST(i AS TEXT) REGEXP '2'", {"measurement": {"n": 1}}, id="M3 a text"),
        pytest.param("(i + 0.5) REGEXP '2'", {"error": "QUERY FAILED"}, id="M4 a real"),
    ],
)
def test_a_probe_reads_the_same_function(where: str, want: dict[str, Any]) -> None:
    rows = "(SELECT 2 AS i UNION ALL SELECT 3 UNION ALL SELECT NULL) AS t"
    query = f"SELECT COUNT(*) AS n FROM {rows} WHERE {where}"
    (got,) = sql_adapter.measure("sqlite://", [("p", query)])
    assert got == {"probe": "p", **want}
    for value in got.get("measurement", {}).values():
        assert type(value) is int


@pytest.fixture
def indexed(tmp_path: Path) -> Path:
    """A database file whose partial index names REGEXP: a connection with a
    function of this name reads it only when the function is deterministic, whatever the query is."""
    path = tmp_path / "indexed.db"
    con = sqlite3.connect(path)
    con.create_function("regexp", 2, lambda p, v: re.search(p, v) is not None, deterministic=True)
    con.executescript(
        "CREATE TABLE t (x TEXT, i INTEGER); INSERT INTO t VALUES ('abc', 2), ('z', 3);"
        "CREATE INDEX ix ON t (x) WHERE x REGEXP 'b';"
    )
    con.close()
    return path


@pytest.mark.parametrize("scheme", ["sqlite", "sqlite+pysqlite"])
@pytest.mark.parametrize(
    ("where", "want"),
    [
        pytest.param("", 2, id="K1 every row"),
        pytest.param(" WHERE x REGEXP 'b'", 1, id="K2 a text"),
        pytest.param(" WHERE i REGEXP '2'", 1, id="K3 a number"),
    ],
)
def test_a_file_whose_index_names_regexp_is_read(
    indexed: Path, scheme: str, where: str, want: int
) -> None:
    _holds(_value(f"{scheme}:///{indexed}", f"SELECT COUNT(*) FROM t{where}"), want)


@pytest.mark.parametrize(
    "engine",
    [
        SimpleNamespace(),
        SimpleNamespace(dialect=None),
        SimpleNamespace(dialect=SimpleNamespace(name="sqlite")),
        SimpleNamespace(dialect=SimpleNamespace(name="sqlite", driver="aiosqlite")),
        SimpleNamespace(dialect=SimpleNamespace(name="duckdb", driver="duckdb_engine")),
    ],
    ids=["no dialect", "an empty one", "no driver", "another driver", "another engine"],
)
def test_another_engine_gets_nothing(engine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    # an event listener on such a stand-in would raise
    monkeypatch.setattr("sqlalchemy.create_engine", lambda _url: engine)
    assert sql_adapter.engine_of("any://") is engine
