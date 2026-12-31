"""The three engines of the tests (D-011), and one written form for what a query returns there.

``run`` opens an engine, runs one query and closes it. ``write`` gives a result as text and
``read`` takes that text back, so a test can hold the result of a query in a file:

- one line for each row, the columns separated by a comma and a space; ``no rows`` for none;
- ``NULL``; a whole number without a point; a decimal with every digit the engine returns;
  a double as the shortest text that reads back to it; ``true`` and ``false``,
  which SQLite returns as ``1`` and ``0``;
- a text in single quotes, a quote inside it doubled, so ``'1'`` is no number;
- a query that fails: ``error <SQLSTATE>`` on PostgreSQL, ``error <class of the driver>`` on
  SQLite and DuckDB.

A value of another type (a date, an interval, a list, a blob, JSON) has no written form yet: ``run``
stops on it. ``same`` compares a written result with one of an engine by its values (D-030), so
``1`` and ``1.0000`` are the same, and a text is the same as that text only. ``check`` compares the
text itself, character for character, for a page that shows it. A page writes a small decimal
without an exponent (``exponent=False``) and holds no ``REAL`` of 4 bytes (``real=False``), which
the drivers of PostgreSQL and DuckDB write with different digits.
"""

import math
import os
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any

import duckdb
import psycopg
import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from factmodel.equivalence import compare

SQLITE, POSTGRES, DUCKDB = "sqlite", "postgres", "duckdb"
ENGINES = (SQLITE, POSTGRES, DUCKDB)
PG_DSN = os.environ.get("FACT_PG_DSN")

NO_ROWS = "no rows"
Row = tuple[Any, ...]


class NotWritten(Exception):
    """A value of a type that has no written form."""


class NotOneStatement(Exception):
    """A text that a page cannot run: no statement, more than one, a comment, one that opens or
    ends a transaction on PostgreSQL, or a last statement of a kind that is no example."""


class SetupFailed(Exception):
    """A statement that prepares the query failed."""


@dataclass(frozen=True)
class Failed:
    """The query failed: the SQLSTATE of PostgreSQL, or the class of the driver."""

    code: str


Result = list[Row] | Failed


# --- the engines -------------------------------------------------------------------------------


# The texts and the names in quotes, by the lexical rules in the documentation of each engine. In
# a text after an E a backslash takes the next sign with it.
_QUOTES = r"""'(?:[^']|'')*'|"(?:[^"]|"")*\""""
QUOTED = {
    SQLITE: re.compile(rf"{_QUOTES}|`(?:[^`]|``)*`|\[[^\]]*\]"),
    POSTGRES: re.compile(
        r"(?<![\w$])[eE]'(?:[^'\\]|\\.|'')*'"
        rf"|{_QUOTES}|(?<![\w$])\$(?P<tag>(?:[^\W\d]\w*)?)\$.*?\$(?P=tag)\$",
        re.DOTALL,
    ),
}
QUOTED[DUCKDB] = QUOTED[POSTGRES]
IN_QUOTES = "\0"


def _bare(engine: str, sql: str) -> str:
    """The text with another sign for each one in quotes, so each place stays the same."""
    return QUOTED[engine].sub(lambda found: IN_QUOTES * len(found[0]), sql)


def _words(bare: str) -> list[str]:
    return re.findall(rf"\w+|{IN_QUOTES}+|\S", bare.upper())


def _start(words: Sequence[str]) -> list[str]:
    """The words a statement starts with, without those that can stand before TABLE or VIEW."""
    found = [word for word in words[:9] if word not in BEFORE_TABLE]
    return [*found, "", ""]


BEFORE_TABLE = {"OR", "REPLACE", "TEMP", "TEMPORARY", "LOCAL", "GLOBAL", "UNLOGGED"}
BEFORE_TABLE |= {"RECURSIVE", "MATERIALIZED", "VIRTUAL", "FOREIGN"}
# On PostgreSQL every statement of a page runs in one transaction, which is taken back, so none
# may open or end it. The first word of a statement says that it does.
TRANSACTION = {"BEGIN", "START", "COMMIT", "END", "ROLLBACK", "ABORT", "SAVEPOINT", "RELEASE"}


def _ends_here(engine: str, words: Sequence[str]) -> bool:
    """Whether a ``;`` after these words ends the statement, and does not stand in its body. A
    trigger of SQLite goes on to an END after a ``;``, as ``sqlite3_complete`` says; on PostgreSQL
    a function can have a body from BEGIN ATOMIC to END, and a rule can have one in parentheses."""
    create, what, *_ = _start(words)
    if create != "CREATE":
        return True
    if (engine, what) == (SQLITE, "TRIGGER"):
        return [*words[-2:]] == [";", "END"]
    if engine == POSTGRES and what in ("FUNCTION", "PROCEDURE"):
        has_body = ("BEGIN", "ATOMIC") in pairwise(words)
        return not has_body or [*words[-2:]] in ([";", "END"], ["ATOMIC", "END"])
    if (engine, what) == (POSTGRES, "RULE"):
        return words.count("(") == words.count(")")
    return True


def _cut(engine: str, sql: str) -> list[tuple[int, int]]:
    """Where each statement of a text starts and ends, without the ``;``."""
    bare = _bare(engine, sql)
    found, start = [], 0
    for sign in re.finditer(";", bare):
        if _ends_here(engine, _words(bare[start : sign.start()])):
            found.append((start, sign.start()))
            start = sign.end()
    return [*found, (start, len(sql))]


def statements(engine: str, text: str) -> list[str]:
    """The statements of a text, each but the last ended by ``;`` at the end of a line."""
    found, start = [], 0
    for _, end in _cut(engine, text):
        if not text[end + 1 :].split("\n")[0].strip():
            found.append(text[start:end].strip())
            start = end + 1
    return [each for each in found if each]


def one_statement(engine: str, sql: str) -> None:
    """Fails unless the text is one statement that leaves the transaction of PostgreSQL alone, for
    a page to ask before it runs a text. The drivers do not agree on the result of two, and a
    comment could hide where one ends."""
    bare = _bare(engine, sql)
    words = _words(bare)
    if not words or re.search(r"--|/\*|['\"]", bare):
        raise NotOneStatement(f"no statement, a comment, or a quote that is not closed: {sql}")
    if len(_cut(engine, sql)) > 1:
        raise NotOneStatement(f"not one statement: {sql}")
    prepares = words[:2] == ["PREPARE", "TRANSACTION"] and words[2:3] not in (["AS"], ["("])
    if engine == POSTGRES and (words[0] in TRANSACTION or prepares):
        raise NotOneStatement(f"a page is one transaction on PostgreSQL: {sql}")


def is_known(engine: str, sql: str) -> bool:
    """Whether a statement is a query, one that changes rows, or one that creates, alters or drops
    a table or a view, for a page to ask before it runs one as an example. On DuckDB it also has to
    be known whether it returns rows of its own; the drivers of the other two engines say it."""
    if engine == DUCKDB:
        return _returns_rows(sql) is not None
    words = _words(_bare(engine, sql))
    first, second, *_ = _start(words)
    if first in ("CREATE", "ALTER", "DROP"):
        return second in ("TABLE", "VIEW")
    kinds = ("SELECT", "VALUES", "TABLE", "(", "INSERT", "UPDATE", "DELETE")
    if first == "WITH":  # the statement stands after the queries in parentheses
        depth = 0
        for before, word in pairwise(words):
            depth += {"(": 1, ")": -1}.get(word, 0)
            is_name = before in ("WITH", "RECURSIVE", ",")
            if depth == 0 and not is_name and word in (*kinds, "REPLACE", "MERGE"):
                return word != "MERGE"
        return True  # a query in parentheses
    return first in kinds or words[0] == "REPLACE"


def _returns_rows(sql: str) -> bool | None:
    """Whether the last statement of a text for DuckDB has rows of its own to return, by its
    grammar: a query has, and a statement that changes rows has with a ``RETURNING`` part. One
    that creates, alters or drops a table or a view has none. ``None`` for any other statement,
    and for a text that sqlglot cannot read."""
    try:
        parsed = [each for each in sqlglot.parse(sql, read=DUCKDB) if each is not None]
    except (SqlglotError, IndexError):  # the second for SHOW ALL
        return None
    statements = [each for each in parsed if not isinstance(each, exp.Semicolon)]
    if not statements:
        return None
    last = statements[-1]
    if isinstance(last, exp.Query | exp.Values):
        return True
    if isinstance(last, exp.Insert | exp.Update | exp.Delete):
        return last.args.get("returning") is not None
    if isinstance(last, exp.Create | exp.Alter | exp.Drop) and last.args.get("kind") in (
        "TABLE",
        "VIEW",
    ):
        return False
    return None


def _parse(connection: Any, sql: str) -> None:
    """Fails unless PostgreSQL reads the text as one statement, so none can hide a commit. It only
    parses the text, as a prepared statement; the text then runs as it does without this."""
    parsed = connection.pgconn.prepare(b"", sql.encode())
    if parsed.error_message:
        raise psycopg.errors.error_from_result(parsed)


def run(engine: str, sql: str, setup: Sequence[str] = (), *, real: bool = True) -> Result:
    """What the engine returns for one query, on a new connection with default settings. Nothing
    is committed on PostgreSQL, and SQLite and DuckDB are in memory. The statements of ``setup``
    run first on that connection; one that fails is an error of the test and not a result. A
    statement that has no rows to return, such as an ``INSERT``, gives none, also on DuckDB, whose
    driver returns the number of rows it changed. ``real`` says whether a ``REAL`` of 4 bytes
    has a written form."""
    connection: Any
    if engine == SQLITE:
        connection = sqlite3.connect(":memory:", isolation_level=None)
    elif engine == DUCKDB:  # a table that is missing is not looked for among the Python variables
        connection = duckdb.connect(config={"python_enable_replacements": "false"})
    else:
        assert engine == POSTGRES and PG_DSN, f"{engine}: no engine, or FACT_PG_DSN is not set"
        connection = psycopg.connect(PG_DSN)
    statement = ""
    try:
        for statement in setup:
            if engine == POSTGRES:
                _parse(connection, statement)
                connection.execute(statement)
                # a constraint does not wait for a commit that never comes
                connection.execute("SET CONSTRAINTS ALL IMMEDIATE")
            else:  # SQLite and DuckDB can fail on a later row, when it is read
                connection.execute(statement).fetchall()
        _end_transaction(engine, connection)
    except (sqlite3.Error, duckdb.Error, psycopg.Error) as error:
        connection.close()
        raise SetupFailed(f"{engine}: {statement}: {error}") from error
    try:
        if engine == POSTGRES:
            _parse(connection, sql)
        cursor = connection.execute(sql)
        if cursor.description is None:
            return []
        rows = [tuple(row) for row in cursor.fetchall()]
        if engine == DUCKDB and _returns_rows(sql) is False:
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
            if not real and value is not None and column_type in REAL_TYPES:
                raise NotWritten(f"{engine} returns a REAL, which has no written form here")
    return rows


def _end_transaction(engine: str, connection: Any) -> None:
    """Commits what a setup has begun on SQLite or DuckDB, which are in memory."""
    if engine == SQLITE and connection.in_transaction:
        connection.execute("COMMIT")
    if engine == DUCKDB:
        try:
            connection.execute("COMMIT")
        except duckdb.TransactionException as error:
            if "no transaction is active" not in str(error):  # the driver does not say it before
                raise


# The types of PostgreSQL with a written form: bool; int8, int2, int4, oid; float4, float8;
# numeric; text, name, bpchar, varchar. The Python type does not tell: the driver gives money or a
# bit string as a text, and a number inside json as a number.
PG_TYPES = {16, 20, 21, 23, 26, 700, 701, 1700, 25, 19, 1042, 1043}
REAL_TYPES = (700, duckdb.sqltypes.FLOAT)  # of PostgreSQL and of DuckDB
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


def empty_database(engine: str, folder: Path) -> tuple[str, dict[str, str]]:
    """A database with nothing in it: its address for SQLAlchemy, and the variables that the
    shell of the engine reads it from. On PostgreSQL it is the one of ``FACT_PG_DSN``, as it is.
    On the others it is a file of ``folder``, named without the folder: both are to be used from
    inside it, so no character of its path has a meaning in an address or in a shell."""
    if engine == POSTGRES:
        assert PG_DSN, "FACT_PG_DSN is not set"
        return re.sub(r"^postgres(ql)?://", "postgresql+psycopg://", PG_DSN), {}
    name = f"empty.{engine}"
    if engine == SQLITE:
        sqlite3.connect(folder / name).close()
        return f"sqlite:///{name}", {"SQLITE_DB": name}
    duckdb.connect(str(folder / name)).close()
    return f"duckdb:///{name}", {"DUCKDB_DB": name}


# --- the written form --------------------------------------------------------------------------


def _write_value(value: Any, exponent: bool) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    if isinstance(value, Decimal) and not exponent:
        return format(value, "f")
    return repr(value) if isinstance(value, float) else str(value)


def write(result: Result, *, exponent: bool = True) -> str:
    if isinstance(result, Failed):
        return f"error {result.code}"
    return (
        "\n".join(", ".join(_write_value(value, exponent) for value in row) for row in result)
        or NO_ROWS
    )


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
    if text.startswith("error "):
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


def check(text: str, result: Result, where: str) -> None:
    """Fails unless ``text`` is the written form of ``result``, character for character. A text
    that a cell of a Markdown table cannot hold is refused, so that no example uses one."""
    for value in [] if isinstance(result, Failed) else [value for row in result for value in row]:
        if isinstance(value, str) and (
            len(f"{value}.".splitlines()) > 1 or re.search(r"\||<br>", value)
        ):
            raise NotWritten(f"{where}: {value!r} does not fit in a cell of a table")
    returned = write(result, exponent=False)
    assert returned == text, f"{where}: the engine returns {returned!r}, the page shows {text!r}"
