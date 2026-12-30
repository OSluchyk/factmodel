"""The three engines of the tests (D-011), and one written form for what a query returns there.

``run`` opens an engine, runs one query and closes it. ``write`` gives a result as text, so a
test can hold the result of a query in a file, and ``check`` compares that text with a result:

- one line for each row, the columns separated by a comma and a space; ``no rows`` for none;
- ``NULL``; a whole number without a point; a decimal with every digit the engine returns and
  no exponent; a double as the shortest text that reads back to it; ``true`` and ``false``,
  which SQLite returns as ``1`` and ``0``;
- a text in single quotes, a quote inside it doubled, so ``'1'`` is no number;
- a query that fails: ``error <SQLSTATE>`` on PostgreSQL, ``error <class of the driver>`` on
  SQLite and DuckDB.

A value of another type (a date, an interval, a list, a blob, JSON) has no written form yet: ``run``
stops on it, and on a ``REAL`` of 4 bytes, which the drivers of PostgreSQL and DuckDB write with
different digits.
"""

import os
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import duckdb
import psycopg

SQLITE, POSTGRES, DUCKDB = "sqlite", "postgres", "duckdb"
ENGINES = (SQLITE, POSTGRES, DUCKDB)
PG_DSN = os.environ.get("FACT_PG_DSN")

NO_ROWS = "no rows"
Row = tuple[Any, ...]


class NotWritten(Exception):
    """A value of a type that has no written form."""


class NotOneStatement(Exception):
    """No statement, more than one, a comment, or a commit."""


class SetupFailed(Exception):
    """A statement that prepares the query failed."""


@dataclass(frozen=True)
class Failed:
    """The query failed: the SQLSTATE of PostgreSQL, or the class of the driver."""

    code: str


Result = list[Row] | Failed


# --- the engines -------------------------------------------------------------------------------


def _without_quotes(sql: str) -> str:
    return re.sub(r"'(?:[^']|'')*'|\"[^\"]*\"", "''", sql)


def one_statement(sql: str) -> None:
    """Fails unless the text is one statement that commits nothing. The drivers do not agree on
    the result of two, and a comment could hide where one ends."""
    bare = _without_quotes(sql).strip()
    if not bare or re.search(r";|--|/\*", bare) or re.match(r"(?i)(commit|end)\b", bare):
        raise NotOneStatement(f"not one statement, or a comment, or a commit: {sql}")


def run(engine: str, sql: str, setup: Sequence[str] = ()) -> Result:
    """What the engine returns for one query, on a new connection with default settings. Nothing
    is committed on PostgreSQL, and SQLite and DuckDB are in memory. The statements of ``setup``
    run first on that connection; one that fails is an error of the test and not a result. A
    statement that returns no result, such as an ``INSERT``, gives no rows; DuckDB counts the rows
    it changed."""
    for statement in (*setup, sql):
        one_statement(statement)
    connection: Any
    if engine == SQLITE:
        connection = sqlite3.connect(":memory:", isolation_level=None)
    elif engine == DUCKDB:  # a table that is missing is not looked for among the Python variables
        connection = duckdb.connect(config={"python_enable_replacements": "false"})
    else:
        assert engine == POSTGRES and PG_DSN, f"{engine}: no engine, or FACT_PG_DSN is not set"
        connection = psycopg.connect(PG_DSN)
        # a constraint that waits for the commit is checked at once, as in a statement run alone
        connection.execute("SET CONSTRAINTS ALL IMMEDIATE")
    try:
        for statement in setup:
            cursor = connection.execute(statement)
            if engine != POSTGRES:  # SQLite and DuckDB can fail on a later row, when it is read
                cursor.fetchall()
    except (sqlite3.Error, duckdb.Error, psycopg.Error) as error:
        connection.close()
        raise SetupFailed(f"{engine}: {statement}: {error}") from error
    try:
        cursor = connection.execute(sql)
        if cursor.description is None:
            return []
        rows = [tuple(row) for row in cursor.fetchall()]
        if engine == DUCKDB and _counts_changes(sql, cursor):
            return []
        types = [column[1] for column in cursor.description]
    except psycopg.Error as error:
        if error.sqlstate is None:  # the driver failed, not the query
            raise
        return Failed(error.sqlstate)
    except (sqlite3.Error, duckdb.Error) as error:
        return Failed(type(error).__name__)
    finally:
        connection.close()
    if not types:
        raise NotWritten(f"{engine} returns a result with no column")
    for row in rows:
        for value, column_type in zip(row, types, strict=True):
            _check_type(engine, value, column_type)
    return rows


# The types of PostgreSQL with a written form: bool; int8, int2, int4, oid; float8;
# numeric; text, name, bpchar, varchar. The Python type does not tell: the driver gives money or a
# bit string as a text, and a number inside json as a number.
PG_TYPES = {16, 20, 21, 23, 26, 701, 1700, 25, 19, 1042, 1043}
PG_JSON = {114, 3802}  # its null is not the NULL of SQL, and the driver gives None for both
DUCKDB_TYPES = re.compile(
    r"BOOLEAN|U?(TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT)|DOUBLE|DECIMAL\(.*\)|VARCHAR"
)


def _counts_changes(sql: str, cursor: Any) -> bool:
    """Whether DuckDB returns the number of rows a statement changed, and not rows of its own."""
    (statement,) = duckdb.extract_statements(sql)
    changes = duckdb.ExpectedResultType.CHANGED_ROWS in statement.expected_result_type
    if re.search(r"\breturning\b", _without_quotes(sql), re.IGNORECASE):
        return False
    return changes and [column[0] for column in cursor.description] == ["Count"]


def _check_type(engine: str, value: object, column_type: object) -> None:
    if value is None and not (engine == POSTGRES and column_type in PG_JSON):
        return
    known = type(value) in (bool, int, float, Decimal, str)
    if engine == POSTGRES:
        known = known and column_type in PG_TYPES
    elif engine == DUCKDB:
        known = known and DUCKDB_TYPES.fullmatch(str(column_type)) is not None
    if not known:
        what = f"{type(value).__name__}, column type {column_type}"
        raise NotWritten(f"{engine} returns a value that has no written form: {what}")


# --- the written form --------------------------------------------------------------------------


def _write_value(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    if isinstance(value, Decimal):
        return format(value, "f")  # str() writes a small one with an exponent
    return repr(value) if isinstance(value, float) else str(value)


def write(result: Result) -> str:
    if isinstance(result, Failed):
        return f"error {result.code}"
    return "\n".join(", ".join(map(_write_value, row)) for row in result) or NO_ROWS


def check(text: str, result: Result, where: str) -> None:
    """Fails unless ``text`` is the written form of ``result``, character for character. A text
    that a cell of a Markdown table cannot hold is refused, so that no example uses one."""
    for value in [] if isinstance(result, Failed) else [value for row in result for value in row]:
        if isinstance(value, str) and re.search(r"[|\r\n]|<br>", value):
            raise NotWritten(f"{where}: {value!r} does not fit in a cell of a table")
    returned = write(result)
    assert returned == text, f"{where}: the engine returns {returned!r}, the page shows {text!r}"
