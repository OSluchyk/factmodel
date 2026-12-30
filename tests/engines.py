"""The three engines of the tests (D-011), and one written form for what a query returns there.

``run`` opens an engine, runs one query and closes it; ``database`` makes a file that it can
read. ``write`` gives a result as text and ``read`` takes that text back, so a test can hold the
result of a query in a file:

- one line for each row, the columns separated by a comma and a space; ``no rows`` for none;
- ``NULL``; a whole number without a point; a decimal with every digit the engine returns; a
  double as the shortest text that reads back to it; ``true`` and ``false``, which SQLite
  returns as ``1`` and ``0``;
- a text in single quotes, a quote inside it doubled, so ``'1'`` is no number;
- a query that fails: ``error <SQLSTATE>`` on PostgreSQL, ``error <class of the driver>`` on
  SQLite and DuckDB.

A value of another type (a date, an interval, a list, a blob, JSON) has no written form yet: ``run``
stops on it. ``same`` compares a written result with one of an engine by its values (D-030), so
``1`` and ``1.0000`` are the same, and a text is the same as that text only.
"""

import math
import os
import re
import sqlite3
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import psycopg

from factmodel.equivalence import compare

SQLITE, POSTGRES, DUCKDB = "sqlite", "postgres", "duckdb"
ENGINES = (SQLITE, POSTGRES, DUCKDB)
PG_DSN = os.environ.get("FACT_PG_DSN")

NO_ROWS = "no rows"
Row = tuple[Any, ...]


class NotWritten(Exception):
    """A value of a type that has no written form."""


@dataclass(frozen=True)
class Failed:
    """The query failed: the SQLSTATE of PostgreSQL, or the class of the driver."""

    code: str


Result = list[Row] | Failed


# --- the engines -------------------------------------------------------------------------------


def run(engine: str, sql: str, folder: Path | None = None) -> Result:
    """What the engine returns for one query, on a new connection with default settings. Nothing
    is committed. SQLite and DuckDB are in memory, or read the file that ``database`` made in
    ``folder``."""
    connection: Any
    if folder is not None:
        connection = _read_only(engine, folder)
    elif engine == SQLITE:
        connection = sqlite3.connect(":memory:")
    elif engine == DUCKDB:
        connection = duckdb.connect()
    else:
        assert engine == POSTGRES and PG_DSN, f"{engine}: no engine, or FACT_PG_DSN is not set"
        connection = psycopg.connect(PG_DSN)
    try:
        cursor = connection.execute(sql)
        rows = [tuple(row) for row in cursor.fetchall()]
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


# The types of PostgreSQL with a written form: bool; int8, int2, int4, oid; float4, float8;
# numeric; text, name, bpchar, varchar. The Python type does not tell: the driver gives money or a
# bit string as a text, and a number inside json as a number.
PG_TYPES = {16, 20, 21, 23, 26, 700, 701, 1700, 25, 19, 1042, 1043}
PG_JSON = {114, 3802}  # its null is not the NULL of SQL, and the driver gives None for both
DUCKDB_TYPES = re.compile(
    r"BOOLEAN|U?(TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT)|FLOAT|DOUBLE|DECIMAL\(.*\)|VARCHAR"
)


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


def _file(engine: str) -> str:
    return f"rows.{engine}"


def _read_only(engine: str, folder: Path) -> Any:
    if engine == SQLITE:
        address = f"{(folder / _file(engine)).absolute().as_uri()}?mode=ro"
        return sqlite3.connect(address, uri=True)
    assert engine == DUCKDB, f"{engine} has no file"
    return duckdb.connect(str(folder / _file(engine)), read_only=True)


def _new_file(engine: str, folder: Path, name: str, rows: str) -> tuple[str, dict[str, str]]:
    if engine == SQLITE:
        lite = sqlite3.connect(folder / name)
        lite.executescript(rows)
        lite.close()
        return f"sqlite:///{name}", {"SQLITE_DB": name}
    assert engine == DUCKDB, f"{engine} has no file"
    duck = duckdb.connect(str(folder / name))
    if rows:
        duck.execute(rows)
    duck.close()
    return f"duckdb:///{name}", {"DUCKDB_DB": name}


def database(engine: str, folder: Path, rows: str) -> tuple[str, dict[str, str]]:
    """A new file of SQLite or DuckDB in ``folder`` with the tables that the statements ``rows``
    make: its address and its variables, as ``empty_database`` gives them. DuckDB writes no table
    into a file whose path holds a ``?``."""
    return _new_file(engine, folder, _file(engine), rows)


def empty_database(engine: str, folder: Path) -> tuple[str, dict[str, str]]:
    """A database with nothing in it: its address for SQLAlchemy, and the variables that the
    shell of the engine reads it from. On PostgreSQL it is the one of ``FACT_PG_DSN``, as it is.
    On the others it is a file of ``folder``, named without the folder: both are to be used from
    inside it, so no character of its path has a meaning in an address or in a shell."""
    if engine == POSTGRES:
        assert PG_DSN, "FACT_PG_DSN is not set"
        return re.sub(r"^postgres(ql)?://", "postgresql+psycopg://", PG_DSN), {}
    return _new_file(engine, folder, f"empty.{engine}", "")


# --- the written form --------------------------------------------------------------------------


def _write_value(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return repr(value) if isinstance(value, float) else str(value)


def write(result: Result) -> str:
    if isinstance(result, Failed):
        return f"error {result.code}"
    return "\n".join(", ".join(map(_write_value, row)) for row in result) or NO_ROWS


_VALUE = re.compile(
    r"(?P<word>NULL|true|false)"
    r"|(?P<text>'(?:[^']|'')*')"
    # a decimal or a double: with a point, an exponent or a name
    r"|(?P<number>-?(?:0|[1-9][0-9]*)(?:\.[0-9]+(?:[eE][+-]?[0-9]+)?|[eE][+-]?[0-9]+)"
    r"|-?inf|nan|-?Infinity|NaN)"
    r"|(?P<whole>0|-?[1-9][0-9]*)"
)
MOST_DIGITS = 131072  # before the point of a numeric of PostgreSQL, the longest number
_WORDS = {"NULL": None, "true": True, "false": False}
_END = re.compile(r", |\n|\Z")


def _read_value(found: re.Match[str]) -> Any:
    if found["word"]:
        return _WORDS[found["word"]]
    if found["text"]:
        return found["text"][1:-1].replace("''", "'")
    if found["whole"]:
        return int(Decimal(found["whole"]))  # ``int`` of a text stops at 4300 digits
    if "e" in found["number"]:  # Python writes a double so, and a decimal with an E
        double = float(found["number"])
        if math.isinf(double):
            raise ValueError(f"{found['number']} is no double")
        return double
    try:
        number = Decimal(found["number"])
    except ArithmeticError as error:
        raise ValueError(f"{found['number']} is no number") from error
    if number.is_finite() and abs(number.adjusted()) >= MOST_DIGITS:
        raise ValueError(f"{found['number']} is beyond the numbers that an engine returns")
    return number


def failed(text: str) -> bool:
    """Whether the text writes down a query that fails."""
    return text.startswith("error ")


def _is_error_of(engine: str, code: str) -> bool:
    if engine == POSTGRES:
        return re.fullmatch(r"[0-9A-Z]{5}", code) is not None
    driver, base = (sqlite3, sqlite3.Error) if engine == SQLITE else (duckdb, duckdb.Error)
    kind = getattr(driver, code, None)
    return isinstance(kind, type) and issubclass(kind, base)


def read(engine: str, text: str) -> Result:
    """The result a text writes down; a number with a point becomes a ``Decimal``, one with an
    ``e`` a float. Raises ``ValueError`` when the text is not written as this module says."""
    if text == NO_ROWS:
        return []
    if failed(text):
        code = text.removeprefix("error ")
        if not _is_error_of(engine, code):
            raise ValueError(f"{code!r} is no error of {engine}")
        return Failed(code)
    rows: list[list[Any]] = [[]]
    at = 0
    while True:
        value = _VALUE.match(text, at)
        end = value and _END.match(text, value.end())
        if value is None or end is None:
            raise ValueError(f"no written result from {text[at : at + 30]!r} on")
        if engine == SQLITE and value["word"] in ("true", "false"):
            raise ValueError("SQLite returns a boolean as 1 or 0")
        rows[-1].append(_read_value(value))
        if not end[0]:
            break
        if end[0] == "\n":
            rows.append([])
        at = end.end()
    if len({len(row) for row in rows}) != 1:
        raise ValueError("the rows have different numbers of columns")
    return [tuple(row) for row in rows]


def _as_returned(rows: list[Row], returned: list[Row]) -> list[Row]:
    """The rows with each number made what Python has for its text in each column where the
    engine returned a float. The text does not say which of the two a number was, and a column of
    SQLite holds both. A whole number becomes an ``int`` and keeps each digit; another one becomes
    a float when it is the text of one."""
    floats = {i for row in returned for i, value in enumerate(row) if isinstance(value, float)}

    def cell(i: int, value: Any) -> Any:
        if i not in floats or not isinstance(value, float | Decimal):
            return value
        if not math.isfinite(float(value)):  # also a decimal beyond the range of a double
            return value
        if value == int(value):
            return int(value)
        return float(value) if Decimal(repr(float(value))) == value else value

    return [tuple(cell(i, value) for i, value in enumerate(row)) for row in rows]


def same(engine: str, text: str, result: Result) -> bool:
    """Whether the engine returned the result that the text writes down."""
    held = read(engine, text)
    if isinstance(held, Failed) or isinstance(result, Failed):
        return held == result
    return compare.same_rows(_as_returned(held, result), result)
