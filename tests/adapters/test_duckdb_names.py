"""DuckDB: a column named by a word sqlglot reads as a value or a type wherever it stands
(``current_date``, ``localtime``, ``map``). The engine takes each as a name without quotes; the
reader holds the column, and reads the word as the value or the type where it is one. DuckDB
judges in process."""

import re
from typing import Any

import duckdb
import pytest
from sqlglot.dialects.dialect import Dialect

from factmodel.adapters.base import AdapterError
from factmodel.adapters.git import read_ddl

NAMES = [
    *("current_catalog", "current_date", "current_time", "current_timestamp", "current_user"),
    *("localtime", "localtimestamp", "session_user", "map"),
]


def _read(text: str, dialect: str = "duckdb") -> tuple[Any, ...]:
    in_part: list[str] = []
    not_read: list[int] = []
    objects, fallback = read_ddl(text, dialect, True, not_read, None, None, in_part)
    return objects, fallback, in_part, not_read


def _columns(obj: dict[str, Any]) -> list[tuple[str, bool]]:
    return [(f["name"], f["nullable"]) for f in obj["fields"]]


def _described(text: str) -> list[tuple[str, bool]]:
    with duckdb.connect() as conn:
        conn.execute(text)
        return [(r[0], r[2] == "YES") for r in conn.execute("DESCRIBE t").fetchall()]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("form", ["{} INT NOT NULL, n INT", "n INT, {} VARCHAR", "{} INT"])
def test_the_word_reads_as_a_column_as_a_plain_name_does(name: str, form: str) -> None:
    text = f"CREATE TABLE t ({form.format(name)});"
    (obj,), fallback, in_part, not_read = _read(text)
    (plain,), *_ = _read(f"CREATE TABLE t ({form.format('plain')});")
    assert _columns(obj) == [(name if n == "plain" else n, null) for n, null in _columns(plain)]
    assert _columns(obj) == _described(text)
    assert (fallback, in_part, not_read) == ([], [], [])


def test_the_case_the_file_writes_is_kept() -> None:
    text = "CREATE TABLE t (MAP INT, Current_Date INT NOT NULL, LOCALTIME TIME);"
    (obj,), _, in_part, _ = _read(text)
    assert _columns(obj) == [("MAP", True), ("Current_Date", False), ("LOCALTIME", True)]
    assert _columns(obj) == _described(text)
    assert in_part == []


def test_a_key_on_such_a_column_is_held() -> None:
    text = (
        "CREATE TABLE p (a INT, map INT, current_user VARCHAR, PRIMARY KEY (map, current_user),"
        " UNIQUE (map));\n"
        "CREATE TABLE t (current_time INT REFERENCES p (map), session_user INT, localtime VARCHAR,"
        " FOREIGN KEY (session_user, localtime) REFERENCES p (map, current_user),"
        " UNIQUE (current_time, session_user));"
    )
    (p, t), _, in_part, not_read = _read(text)
    keys = [(k["constraint_type"], k["fields"]) for k in p["constraints"]]
    assert keys == [("primary_key", ["map", "current_user"]), ("unique", ["map"])]
    assert _columns(p) == [("a", True), ("map", False), ("current_user", False)]
    held = [
        (k["constraint_type"], k["fields"], (k.get("references") or {}).get("fields"))
        for k in t["constraints"]
    ]
    assert held == [
        ("foreign_key", ["current_time"], ["map"]),
        ("foreign_key", ["session_user", "localtime"], ["map", "current_user"]),
        ("unique", ["current_time", "session_user"], None),
    ]
    assert (in_part, not_read) == ([], [])
    with duckdb.connect() as conn:
        conn.execute(text)


def test_the_word_as_a_value_or_a_type_stays_one() -> None:
    text = (
        "CREATE TABLE t (d DATE DEFAULT current_date, m MAP(INT, VARCHAR) NOT NULL,"
        " e DATE DEFAULT (current_date), s TIME DEFAULT localtime,"
        " u VARCHAR DEFAULT coalesce(current_user, session_user),"
        " CHECK (d >= e));"
    )
    (obj,), fallback, in_part, not_read = _read(text)
    got = [(f["name"], f["type"], f["nullable"]) for f in obj["fields"]]
    assert got == [
        ("d", "DATE", True),
        ("m", "MAP(INT, VARCHAR)", False),
        ("e", "DATE", True),
        ("s", "TIME", True),
        ("u", "VARCHAR", True),
    ]
    assert (fallback, in_part, not_read) == ([], [], [])
    assert _columns(obj) == _described(text)


def test_a_check_that_names_such_a_column_lists_nothing() -> None:
    text = (
        "CREATE TABLE t (map INT[] CHECK (map <> [1] AND n > 0) NOT NULL, n INT,"
        " current_date INT CHECK (current_date > 0), CHECK (map IS NOT NULL));"
    )
    (obj,), fallback, in_part, not_read = _read(text)
    assert _columns(obj) == [("map", False), ("n", True), ("current_date", True)]
    assert _columns(obj) == _described(text)
    assert (fallback, in_part, not_read) == ([], [], [])


def test_a_struct_with_a_field_of_such_a_name_keeps_the_text_of_the_file() -> None:
    text = "CREATE TABLE t (s STRUCT(map INT, v INT) NOT NULL, r STRUCT(localtime TIME), n INT);"
    (obj,), fallback, in_part, not_read = _read(text)
    got = [(f["name"], f["type"], f["type_class"]) for f in obj["fields"]]
    assert got == [
        ("s", "STRUCT(map INT, v INT)", "struct"),
        ("r", "STRUCT(localtime TIME)", "struct"),
        ("n", "INT", "integer"),
    ]
    assert _columns(obj) == _described(text)
    assert (fallback, in_part, not_read) == ([], [], [])


def test_a_table_made_by_a_query_reads_as_before() -> None:
    """The first parenthesis there is of the query: the word in it is a value."""
    text = "CREATE TABLE t AS SELECT coalesce(current_date, d) AS x, map([1], [2]) AS m FROM a;"
    for dialect in ("duckdb", "postgres"):
        assert _read(text, dialect)[1:] == ([], [], [1]), dialect


def test_such_a_column_cut_to_what_reads_is_named() -> None:
    (obj,), _, in_part, _ = _read("CREATE TABLE t (map INT NOT NULL FOO BAR, n INT);")
    assert _columns(obj) == [("map", False), ("n", True)]
    assert in_part == ["t", "t.map"]


def test_the_engines_whose_word_is_no_name_read_as_before() -> None:
    """SQLite and PostgreSQL refuse ``current_date`` as a name: the column is left out and its
    table is listed, as it was."""
    for dialect in ("sqlite", "postgres"):
        (obj,), _, in_part, _ = _read("CREATE TABLE t (current_date INT, n INT);", dialect)
        assert ([f["name"] for f in obj["fields"]], in_part) == (["n"], ["t"]), dialect


def test_no_word_of_the_tokenizer_that_duckdb_takes_as_a_name_is_lost() -> None:
    """Every word of the dialect's tokenizer as the name of a column: when DuckDB creates the
    table, the reader holds the columns DuckDB holds, or it stops."""
    words = Dialect.get_or_raise("duckdb").tokenizer_class.KEYWORDS
    lost, tried = [], 0
    with duckdb.connect() as conn:
        for name in sorted({w.lower() for w in words if re.fullmatch("[A-Za-z_]+", w)}):
            text = f"CREATE TABLE t ({name} INT NOT NULL, n INT);"
            try:
                conn.execute(text)
            except duckdb.Error:
                continue
            want = [(r[0], r[2] == "YES") for r in conn.execute("DESCRIBE t").fetchall()]
            conn.execute("DROP TABLE t")
            tried += 1
            try:
                (obj,), *_ = _read(text)
            except AdapterError:
                continue
            if _columns(obj) != want:
                lost.append(name)
    assert tried > 150
    assert lost == []
