"""The ``git`` adapter: DDL and text in a repository, any dialect sqlglot parses.

A git source names the repository (``location``, absolute or relative to the model root), the
files to parse (``include`` globs) and the dialect (``dialect``, or the default dialect of its
``engine``). ``revision`` is a commit, branch or tag (default ``HEAD``); ``worktree`` reads the
files as they are on disk.

A file is read as UTF-8, with or without a byte order mark, or as UTF-16 with one (what SSMS
saves as "Unicode"); the mark is dropped and line ends are made ``\\n``. A file in another
encoding, or one that holds a NUL character (UTF-16 without its mark), stops the snapshot with one
line that names it. In T-SQL and the dialects sqlglot
derives from it, a line that holds only ``GO`` (any case, with or without a count) ends a batch:
it is read as a semicolon of the same length, so every place in the file stays, and a ``GO``
line inside a string, a quoted name or a comment stays what it is. In the PostgreSQL dialects,
the rows pg_dump writes after ``COPY ... FROM stdin;``, up to the line that holds ``\\.`` alone,
and each psql command line (a line that begins with a backslash and a letter: ``\\restrict``,
``\\unrestrict``, ``\\connect``, ``\\set``) are passed over as blank lines, so every place
stays. Either counts only on a line that begins outside a string, a quoted name, a dollar-quoted
body and a comment. A ``COPY`` block with no end line stops the snapshot with one line. In
MySQL, a ``DELIMITER x`` line where a statement may begin is a command of the mysql client and
is passed over; up to the next such line a statement ends at ``x`` written at the end of a line,
and its semicolons end nothing. mysqldump writes each view first as ``/*!50001 CREATE VIEW v AS
SELECT 1 AS a, 1 AS b*/``: that comment is read as the view it holds, its name and columns; the
query written later in such comments stays a comment. The placeholder table an older mysqldump
(5.6 and before) wrote inside a comment is not read. In Oracle, a line that holds a slash alone
ends a statement, as in SQL*Plus, outside parentheses (where it divides), a string, a quoted
name and a comment.

Files are listed as git stores their names, whatever characters a name holds; ``include``
matches the name, a letter composed or decomposed alike (macOS may store either). Without
``include``, a name that ends in ``.sql`` in any case is read. ``location`` is the root of the
repository; at a commit, a folder inside it stops the snapshot with one line.

``CREATE TABLE`` and ``CREATE VIEW`` statements become snapshot objects: a ``table``, a ``view``, a
``materialized_view`` (PostgreSQL ``WITH [NO] DATA`` at its end is read) or an ``external`` object
(an external table, or a PostgreSQL foreign table). A temporary table or view (``TEMP``,
``TEMPORARY``, Oracle ``PRIVATE TEMPORARY``, T-SQL ``#name`` and ``##name``) is no object: it is not
held and not named; Oracle ``GLOBAL TEMPORARY`` is a catalog table and is held. A MySQL view is read
without ``ALGORITHM``, ``DEFINER`` and ``SQL SECURITY``, and an Oracle view without ``FORCE`` and
``EDITIONABLE``. A view has the names of the list after its name, by position, and those its query
gives to the columns after them; a star, and an expression with no name of its own, gives no
column, and the view is listed under ``extensions.read_in_part``, as is one with no list whose
query has more or fewer items than sqlglot reads. Each object is pinned
``<source-id>@<sha>:<path>:<line>``, where the sha is the commit, or the file's blob hash for a
working-tree read (the blob hash names the same content in any later commit), and the line is the
one of the statement's own ``CREATE`` word. In the path a percent sign, a space and a tab are
written ``%25``, ``%20`` and ``%09``, so the pin holds no space; ``read_pin`` decodes it, and
``extensions.files`` keeps the path as it is. A name that holds another space character, such as a
line end, stops the snapshot with one line. A column's ``type`` is the text the file writes, with
runs of whitespace between tokens made one space and the case kept (D-013: the engine's own text);
whitespace inside a string or a quoted name stays. Each column is paired with its tokens by position
(the n-th item of the statement's column list; a trailing comma makes no item), and its type is the
longest run of tokens after the name that sqlglot reads, as the whole definition of one column, to
the type the statement gave and no constraint; it ends before the word ``CONSTRAINT``. The parser
decides, never a list of words, and a type sqlglot knows only as a name is read like any other. The
text is put together from those tokens' source text, so a comment never reaches it and sqlglot's
writer never shapes it; square brackets around a type name are dropped. An array keeps its element's
text only when sqlglot reads that text to the element type the statement gave. A column typed
``<type> ARRAY`` (PostgreSQL, DuckDB) is read as ``<type>[]`` wherever it stands in the column
list, and so is the word where it ends the type of a cast in a default or a check, inside
parentheses or not. ``bit varying``, with or without a length (PostgreSQL, DuckDB), is read
whole, with the list written after it; its class is the one ``bit`` has. So are ``national
character`` and ``national char``, with or without ``varying``, and ``nchar varying``
(PostgreSQL, DuckDB; ``text``), and in PostgreSQL an interval whose last field has a precision,
``interval day to second(3)``. The ``type_class`` is
the class sqlglot's reading has in the dialect; the class of the text decides only when sqlglot's
type has none (T-SQL ``timestamp`` is a row version, so ``binary``). A column without a type is a
field of type ``UNKNOWN``, class ``other``. A column of a type the files create (``CREATE TYPE``,
``CREATE DOMAIN``, a T-SQL alias type), in any file and in any order, has the class of that type,
found by its name without its schema; its ``type`` stays the file's text. An alias or a domain has
the class of its base type, an enum ``text`` (as the live engine's ``ENUM`` is), any other created
type (a composite, an object type, a collection, a range) ``other``, and the created type wins
over a name sqlglot knows, but in PostgreSQL, where a type of ``pg_catalog`` written without its
schema wins, as the server decides. In PostgreSQL a built-in type written with the schema
``pg_catalog`` (``pg_catalog.int4``, ``pg_catalog.money``) is read as the name without it;
``pg_catalog.char`` is the one-byte ``"char"``. No other dialect reads a schema on a built-in type.
A column of class ``other`` whose type no file creates and sqlglot does not know is listed under
``extensions.types_not_known``. Two items sqlglot reads as a column are none and are not
held: in T-SQL an item that begins with the unquoted word ``INDEX`` (an inline index; a column of
that name is written ``[INDEX]``), and in Oracle an item that begins ``SUPPLEMENTAL LOG``. In
PostgreSQL and DuckDB, which take ``index`` and ``key`` as the name of a column, an item that
begins with ``INDEX``, ``KEY``, ``FULLTEXT`` or ``SPATIAL`` and lists columns of the table after
its second word is the index of another engine when that word is a type whose parentheses take
no word (``INDEX date (id)``): no column, and the table is listed. After a type that takes words
(``key MAP(date, text)``) it is the column the engine reads. After a name sqlglot does not know
(``INDEX ix (id)``, ``KEY k (c(10))``) it is held as a column and the table is listed, whatever
the list holds but numbers alone; so is an item whose second word is ``KEY`` before a list
(``SHARD KEY (id)``). A column
whose name holds a space or a dot does not fit the schemas' ``field_name``: it is left out, with
every key that uses it on either side, and listed under ``extensions.read_in_part`` as
``<table>.<column>`` and ``<table>``. In DuckDB a column named by a word sqlglot reads as a value
or a type wherever it stands (``current_date``, ``localtime``, ``map`` and six more, the names the
engine takes without quotes) is held as any column, and so is a key on it, from the table or
from ``ALTER TABLE``; a view whose query names such a column without its table is listed, and in
the list of names of a view the word is a name. In PostgreSQL
and DuckDB a column named by a word sqlglot reads as syntax (``alter``, ``between``, ``drop``)
is held with the keys and the checks that name it: when sqlglot does not read a table or an
``ALTER TABLE`` as it is written, a word that is a whole item of the list of a key is read as a
name, and so is the name of such a column where a value stands inside a check or in the key of
the partitions (``PARTITION BY RANGE (alter)``). When its check does not read either way, the
column is held without the check and listed, as a column with a plain name is. An item sqlglot
reads as no column, no key and nothing else a column list holds (SQLite ``true integer``) is not
held, and its table is listed.

Keys come from the table, from ``ALTER TABLE <t> ADD [CONSTRAINT <n>] PRIMARY KEY | UNIQUE |
FOREIGN KEY``, as pg_dump and SSMS write them, and from ``CREATE UNIQUE INDEX`` when every part is
a plain column and there is no ``WHERE``, in the table's file or another file of the snapshot, in
any order. A key written on its column after ``CONSTRAINT <n>`` keeps the name ``<n>``, a MySQL key
and a key of an index have the name of the index, and a key with no name is named
``<kind>_<table>_<columns>``. A key the table holds already is not added twice, and a primary key
column is not nullable. A MySQL key on the first characters of a column, ``n(10)``, is held on the
column, and the table is listed; a key on an expression is not held, and the table is listed. Once
every file is read, a key that names a column its table does not hold, or a column or a table its
target holds only otherwise written, is not held and is said. ``REFERENCES <t>`` with no column is
the primary key of ``<t>`` when the snapshot holds one with as many columns; otherwise the snapshot
stops with one line. A key is ``enforced`` when the engine enforces keys and the files do not say
that a row may have escaped the check (D-028): ``NOT ENFORCED``, ``NOT VALID``, ``WITH NOCHECK``,
``DISABLE`` and ``NOVALIDATE`` on the key, or an ``ALTER TABLE`` of any file that switches it off.
In MySQL ``REFERENCES`` on a column is held and not ``enforced``: before 9.0 the server ignores it.
Nothing switches it back on: a statement that validates such a key is named. A check constraint, a
default and an index that is no key are not read.

A table statement sqlglot does not read whole is read as far as it reads. First without what
follows its column list (a T-SQL ``TEXTIMAGE_ON``, SQLite ``WITHOUT ROWID``, a ``TABLESPACE``,
the ``END`` of an ``IF`` block). Then item by item: an item that does not read is cut from its
end until it does, so a column keeps its name and its type as far as sqlglot reads it
(PostgreSQL ``oid[]`` gives ``oid``) and loses the words sqlglot does
not know (``ROWGUIDCOL``, ``SPARSE``, ``MASKED WITH (...)``); ``NOT NULL`` among the words cut is
kept. An item that
begins with a table-level word and does not read (an ``INDEX``, the hash key of a
memory-optimized table) is dropped, never cut down to a column. Each table statement of a part
is read: outside parentheses, every ``CREATE ... TABLE`` and every ``ALTER TABLE`` begins a
statement of its own, up to the next one (T-SQL needs no separator, so an ``IF NOT EXISTS ...
BEGIN ... END`` block, or a table and its key in one batch, give each statement). An ``ALTER
TABLE`` found so is read whole, or up to a word that begins the next statement or ends a block
(``END``, ``INSERT``, ``PRINT``, ``EXEC``, ...). Not searched for tables: a statement that
begins ``GRANT``, ``DENY`` or ``REVOKE``; the body of a routine (in T-SQL a batch that begins
``CREATE``, ``ALTER`` or ``CREATE OR ALTER``, then ``PROCEDURE``, ``PROC``, ``FUNCTION`` or
``TRIGGER``, is one statement to the end of the batch, and its semicolons end nothing; in MySQL,
a statement inside a ``DELIMITER`` block; in every other case, a routine written ``BEGIN ...
END``, see below); and a string.

A statement that creates a routine, one with ``PROCEDURE``, ``FUNCTION``, ``TRIGGER``, ``EVENT``,
``TASK`` or ``PACKAGE`` among the eight words after ``CREATE`` (before a parenthesis, ``TABLE``
or ``VIEW``), goes on to the ``END`` that closes its first block, and the semicolons before it
end nothing; the routine with its body is not parsed. The count of blocks follows the statements
of the body. A statement begins after a semicolon, after ``BEGIN``, after a label (``name:``,
Oracle ``<<name>>``), after the conditions of ``DECLARE ... HANDLER FOR``, after the ``THEN`` of
``IF``, ``ELSEIF``, ``ELSIF``, ``CASE``, ``WHEN`` and ``EXCEPTION``, after the ``DO`` and the
``LOOP`` of ``WHILE`` and ``FOR``, and after ``ELSE``, ``LOOP``, ``REPEAT`` and ``ATOMIC`` that
begin a statement. ``BEGIN`` opens a block only where a statement begins; the routine's own first
``BEGIN`` opens wherever it stands, but not inside parentheses or next to an operator (a
parameter so named). ``CASE`` where a statement begins opens a CASE statement, and anywhere else a
CASE expression. ``END`` closes a block or a CASE statement only where a statement begins, and a
CASE expression anywhere; a semicolon closes every CASE expression still open. ``END IF``, ``END
LOOP``, ``END WHILE``, ``END FOR`` and ``END REPEAT`` close nothing; the ``CASE`` of ``END CASE``
opens nothing; ``BEGIN TRANSACTION``, ``BEGIN TRAN``, ``BEGIN WORK`` and ``BEGIN;`` open
nothing; after ``DECLARE`` in the head, the semicolons before ``BEGIN`` end nothing. A word
inside a string or a quoted name, or after a dot, does not count. So ``begin`` and ``end`` used
as values (MySQL lets a column be so named) count nowhere inside a statement, whatever stands
next to them. A tokenizer keeps what follows a command word that begins a statement (``CALL``,
``EXECUTE``, ``FETCH`` and a few more; in BigQuery also ``BEGIN``, ``WHILE``, ``LOOP``,
``REPEAT``, ``ELSEIF`` and ``EXCEPTION``) up to the semicolon as one string: inside a routine
its words are counted as words. Such a string is told from a string the file writes by its span,
which is never longer than its text. A statement that ends before a block begins reads as before,
and so does a block that is never closed, or in which a ``DELIMITER`` mark or another routine's
``CREATE`` comes first: the text is cut at its semicolons. Limits, each with what happens: a
body whose last statement has no semicolon before ``END`` is never closed and reads as before; a
body that creates a routine of its own (BigQuery ``CREATE TEMP FUNCTION``) reads as before, so a
table it creates is an object; in each, the statements after the routine are read, unless one
of them is ``END`` alone before the next routine (PostgreSQL's ``END`` that commits): that
``END`` closes the block. An Oracle routine that declares something between ``IS`` or ``AS`` and
``BEGIN`` ends at its first semicolon, and the rest is read as statements of the file (PL/SQL
holds no plain ``CREATE TABLE``, so a valid routine adds nothing).

In BigQuery and Snowflake, a script block that is no routine is read through: the statement after
``BEGIN``, ``THEN``, ``ELSE``, ``LOOP``, ``DO``, ``REPEAT`` and ``EXCEPTION WHEN ... THEN`` is a
statement of the file, as those after it are.

Descriptions come from ``COMMENT ON TABLE | VIEW | MATERIALIZED VIEW | FOREIGN TABLE | COLUMN``,
from inline column comments and, in SQL Server, from ``EXEC | EXECUTE
[sys.]sp_addextendedproperty`` with the name ``MS_Description`` on a ``TABLE`` or a ``VIEW`` or
on a ``COLUMN`` of one, its arguments by name or by place and its level names as strings or
bracketed identifiers. They join their table from any file, in the order of the file names; a
later one replaces an earlier one, and an empty one removes it. A property on an index, a
constraint or a trigger, another property, and an object no file creates are passed over.

What a file says about a table, a view, a column, a key or a description is held, named in a list
under ``extensions``, or stops the snapshot; what is passed over is listed in section 4 of
``docs/adapters/reading-ddl.md``. A column whose text is not found keeps sqlglot's spelling and is
listed under ``types_from_parser``. Under ``statements_not_read``, as ``<path>:<line>``, are
listed: a statement that creates a table or a view and gives no object (``AS SELECT``, ``LIKE``,
``CLONE``, ``SELECT ... INTO`` in T-SQL and PostgreSQL, a T-SQL ``EXEC`` of a string that begins
``CREATE TABLE`` or ``CREATE VIEW``, a view that does not read); an ``ALTER TABLE`` that adds,
drops, renames or retypes a column, sets or drops ``NOT NULL``, renames the table or sets a
description, since the snapshot holds a table as its ``CREATE TABLE`` wrote it; a statement that
drops or renames an object or a key the snapshot holds, unless it stands before the ``CREATE`` in
the same file, as dumps write it; a key in a form sqlglot does not read, for a table no file
creates, or that names what is not held; a description, a drop or a key that misses its object
only by the case of a letter (names are compared as the file writes them; for PostgreSQL a name
without quotes is first written in lower case, as the engine holds it, ``words.held``); a
statement that validates a key held as not enforced; and a
``COMMENT ON`` a table, column, view or foreign table that does not read. Under ``read_in_part``
are listed what was not read whole: ``<table>.<column>`` for a column that was cut, ``<table>``
for a table that lost a table-level item or a key, that takes columns from another table
(``LIKE``, ``INHERITS``), or that stood in a part sqlglot could not parse at all, and the columns
the model cannot hold; a table read whole once its tail was dropped is not listed. Under
``schemas_read_as_one`` are listed the schemas of the objects held, when there are two or more.
Another ``ALTER`` (an owner, a default, a check constraint, a partition, row level security,
``CHECK CONSTRAINT``, a sequence) holds nothing a snapshot keeps and is passed over without a
word; sqlglot's own warnings stay off the terminal. Each list is written only when it is not
empty.

Every other part is passed over without a word and is not parsed at all: ``INSERT``, ``SET``,
``GRANT``, ``DENY``, a trigger, a procedure, ``COMMENT ON TRIGGER``, a client command. Only a part
that begins ``CREATE``, ``ALTER``, ``COMMENT``, ``EXEC`` or ``EXECUTE``, or in which a table
statement begins, goes to sqlglot, but for a ``COMMENT ON`` read from its words; a part sqlglot
cannot parse in which no table begins is passed over too. What stops the snapshot with one line: a
table statement that gives nothing even by its items (no closing parenthesis), as
``<path>:<line>:<column>``, the dialect and sqlglot's reason; a text the tokenizer cannot split; a
``COPY`` block with no end line; and two objects of one name. A table is named without its schema,
so a source reads one schema: two statements that create an object of one name, in one file or in
two, stop the snapshot with one line that gives both places. The snapshot keeps the list of files
read with their blob hashes under ``extensions.files``; it never stores the repository. git runs
with English messages, so an error line reads the same everywhere.
"""

import bisect
import logging
import os
import re
import subprocess
import sys
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from itertools import chain, pairwise
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import Token, TokenType, exp
from sqlglot.dialects.bigquery import BigQuery
from sqlglot.dialects.dialect import Dialect
from sqlglot.dialects.duckdb import DuckDB
from sqlglot.dialects.mysql import MySQL
from sqlglot.dialects.oracle import Oracle
from sqlglot.dialects.postgres import Postgres
from sqlglot.dialects.snowflake import Snowflake
from sqlglot.dialects.sqlite import SQLite
from sqlglot.dialects.tsql import TSQL
from sqlglot.errors import ParseError, TokenError

from factmodel.adapters.base import (
    IN_PART,
    AdapterError,
    dialect_for,
    enforces_foreign_keys,
    today,
    unheld,
)
from factmodel.adapters.git.join import Joined
from factmodel.adapters.git.words import (
    CLOSE,
    KEY_KINDS,
    NEXT_STATEMENT,
    NOT_A_COLUMN,
    OPEN,
    Constraint,
    Said,
    alter_table,
    closing,
    constraints,
    folds,
    held,
    inline_unique,
    is_a,
    read_table,
    single,
    statements,
    table_word,
    view_words,
    word,
    words_at,
)
from factmodel.adapters.types import type_class
from factmodel.core.release import glob_match
from factmodel.model.types import Snapshot, Source

WORKTREE = "worktree"
# the snapshot key that lists the columns whose type text the file writes was not found
PARSER_TYPES = "types_from_parser"
# the snapshot key that lists the statements the snapshot does not hold
NOT_READ = "statements_not_read"
# the snapshot key that lists the schemas of the objects held, when there are two or more
SCHEMAS = "schemas_read_as_one"
# the snapshot key that lists the columns of a type that no file creates and sqlglot does not know
NOT_KNOWN = "types_not_known"


def _git_env() -> dict[str, str]:
    """The environment git runs in, built at each call so a variable set later is seen: git
    speaks English, so an error line reads the same on every machine."""
    return {**os.environ, "LC_ALL": "C", "LANGUAGE": "C"}


def _git_bytes(repo: Path, *args: str) -> bytes:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, check=True, env=_git_env()
        )
    except FileNotFoundError as error:
        raise AdapterError("git is not installed") from error
    except subprocess.CalledProcessError as error:
        raise AdapterError(
            f"git {' '.join(args)} failed: {error.stderr.decode(errors='replace').strip()}"
        ) from error
    return done.stdout


def _git(repo: Path, *args: str) -> str:
    return _git_bytes(repo, *args).decode("utf-8")


def _decode(path: str, data: bytes) -> str:
    """The text of a file: UTF-8, with or without a byte order mark, or UTF-16 with one (what
    SSMS saves as "Unicode"). The mark is dropped and line ends are made ``\\n``, as a text
    read made them before. Another encoding stops with one line, and so does a NUL character,
    which no SQL text holds: UTF-16 without a mark reads as UTF-8 full of them."""
    try:
        utf16 = data[:2] in (b"\xff\xfe", b"\xfe\xff")
        text = data.decode("utf-16" if utf16 else "utf-8-sig")
        if "\0" in text:
            raise UnicodeDecodeError("utf-8", data, 0, 1, "a NUL character")
    except UnicodeDecodeError as error:
        raise AdapterError(
            f"{path}: the file is not UTF-8 text (or UTF-16 with a byte order mark); "
            "save it as UTF-8"
        ) from error
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _names(repo: Path, *args: str) -> list[str]:
    """The file names git lists with ``-z``, split at the NUL byte: each name as it is, never
    quoted. A name that is not UTF-8 keeps its bytes as surrogates, and ``_pin_path`` refuses it."""
    listed = _git_bytes(repo, *args, "-z").decode("utf-8", errors="surrogateescape")
    return [name for name in listed.split("\0") if name]


# the characters of a path that a pin writes as percent escapes; ``%`` comes first
_PIN_ESCAPES = {"%": "%25", " ": "%20", "\t": "%09"}


def _pin_path(path: str) -> str:
    """The path as a pin writes it: a percent sign, a space and a tab are ``%25``, ``%20`` and
    ``%09``. A name that still holds a space character (a line end, for one) or is not UTF-8
    cannot be in a pin, and stops with one line that names the file."""
    encoded = "".join(_PIN_ESCAPES.get(c, c) for c in path)
    utf8 = not any("\udc80" <= c <= "\udcff" for c in path)
    if re.search(r"\s", encoded) or not utf8:
        raise AdapterError(
            f"{path!r}: the file name holds a line end or another space character than a space "
            "or a tab, or is not UTF-8, so it cannot be in a pin; rename the file"
        )
    return encoded


def read_pin(pin: str) -> tuple[str, str, str, int]:
    """The source ID, version, path and line of an object pin of a ``git`` source, with the path
    decoded. A pin written before paths were encoded holds no ``%``, and reads as it is."""
    source_id, rest = pin.split("@", 1)
    version, rest = rest.split(":", 1)
    path, line = rest.rsplit(":", 1)
    return source_id, version, _unpin(path), int(line)


def _unpin(path: str) -> str:
    """A path as a pin writes it, decoded: ``%25``, ``%20`` and ``%09`` in one pass."""
    return re.sub("%(25|20|09)", lambda m: chr(int(m[1], 16)), path)


def _matches(pattern: str, path: str) -> bool:
    """``include`` matches the name as composed Unicode, so a letter matches whether the name
    is stored composed or decomposed (macOS may write either)."""
    return glob_match(unicodedata.normalize("NFC", pattern), unicodedata.normalize("NFC", path))


def repository(source: Source, model_root: Path) -> Path:
    if not source.location:
        raise AdapterError(f"git source {source.id!r} names no location")
    path = Path(source.location)
    return (path if path.is_absolute() else model_root / path).resolve()


class _Files:
    """The files of one revision: paths, blob hashes and text."""

    def __init__(self, repo: Path, revision: str) -> None:
        self.repo = repo
        self.revision = revision
        if revision == WORKTREE:
            self.commit: str | None = None
            listed = _names(repo, "ls-files", "--cached", "--others", "--exclude-standard")
            self.paths = sorted({p for p in listed if (repo / p).is_file()})
        else:
            self.commit = _git(repo, "rev-parse", "--verify", f"{revision}^{{commit}}").strip()
            if _git(repo, "rev-parse", "--show-prefix").strip():
                # git lists the files of a commit from the folder and shows them from the root
                top = _git(repo, "rev-parse", "--show-toplevel").strip()
                raise AdapterError(
                    f"location is a folder inside the repository {top}; set location to {top} "
                    "and put the folder in include"
                )
            self.paths = sorted(_names(repo, "ls-tree", "-r", "--name-only", self.commit))

    def blob(self, path: str) -> str:
        if self.commit is None:
            return _git(self.repo, "hash-object", "--", path).strip()
        return _git(self.repo, "rev-parse", f"{self.commit}:{path}").strip()

    def text(self, path: str) -> str:
        if self.commit is None:
            return _decode(path, (self.repo / path).read_bytes())
        return _decode(path, _git_bytes(self.repo, "show", f"{self.commit}:{path}"))

    def version(self, path: str) -> str:
        return self.commit or self.blob(path)


class _NoName(Exception):
    """An item that should be a name and is none. ``_read_ddl`` gives it its line."""


def _name(node: exp.Expression | None) -> str:
    if isinstance(node, exp.Schema):
        node = node.this
    if isinstance(node, exp.Table):
        return node.name
    if isinstance(node, exp.Identifier):
        return str(node.this)
    raise _NoName(" ".join(node.sql().split()) if isinstance(node, exp.Expression) else "nothing")


def _columns(names: list[exp.Expression]) -> tuple[list[str] | None, bool]:
    """Column names of a key, and whether one is named by its first characters only (MySQL
    ``n(10)``). An ordered name (T-SQL ``id ASC``) gives its column; an expression names no
    column, and there is no list."""
    out, partly = [], False
    for n in names:
        if isinstance(n, exp.Ordered):
            n = n.this
        if isinstance(n, exp.ColumnPrefix):
            n, partly = n.this, True
        if not isinstance(n, exp.Column | exp.Identifier):
            return None, partly
        out.append(n.name)
    return out, partly


def _reference(ref: exp.Reference) -> dict[str, Any]:
    schema = ref.this
    fields = _columns(schema.expressions)[0] if isinstance(schema, exp.Schema) else []
    return {"object": _name(schema), "fields": fields or []}


def _place(text: str, offset: int) -> str:
    """``<line>:<column>`` of a character offset in ``text``, both counted from 1."""
    offset = max(0, min(offset, len(text)))
    line = text.count("\n", 0, offset) + 1
    line_start = text.rfind("\n", 0, offset) + 1
    return f"{line}:{offset - line_start + 1}"


@contextmanager
def _sqlglot_reads() -> Iterator[None]:
    """What sqlglot raises that is no error of its own kind (a ``TypeError`` from inside its
    parser) is a statement it cannot read, as a ``ParseError`` is, and is said on one line."""
    try:
        yield
    except (ParseError, TokenError):
        raise
    except Exception as error:
        raise ParseError(_failure(error)) from error


def _failure(error: Exception) -> str:
    return " ".join(f"sqlglot failed ({type(error).__name__}: {error})".split())


_MAY_BE_NAMES = re.compile(r"\b(?:describe|explain|any|lateral)\b", re.IGNORECASE)
# what stands before and after an item of a list that is one name
_BEFORE_AN_ITEM = (TokenType.COMMA, TokenType.L_PAREN, TokenType.SELECT, TokenType.DISTINCT)
_AFTER_AN_ITEM = (TokenType.COMMA, TokenType.R_PAREN, TokenType.FROM, TokenType.ALIAS)
# DuckDB: the words it takes as the name of a column and sqlglot reads as a value or a type
# wherever they stand. A test asks the engine for each.
_DUCKDB_NAMES = (
    *(TokenType.CURRENT_CATALOG, TokenType.CURRENT_DATE, TokenType.CURRENT_TIME),
    *(TokenType.CURRENT_TIMESTAMP, TokenType.CURRENT_USER, TokenType.LOCALTIME),
    *(TokenType.LOCALTIMESTAMP, TokenType.SESSION_USER, TokenType.MAP),
)
_MAY_BE_DUCKDB_NAMES = re.compile(
    r"\b(?:current_(?:catalog|date|time|timestamp|user)|localtime|localtimestamp|session_user"
    r"|map)\b",
    re.IGNORECASE,
)
# the words of a type sqlglot reads only in part: ``bit varying``, ``national character``,
# ``nchar varying``, and in PostgreSQL an interval whose seconds have a precision
_TYPE_WORDS = re.compile(r"\b(?:varying|national|second)\b", re.IGNORECASE)


def _words_as_names(tokens: list[Token], dialect: str = "") -> set[int]:
    """The places of the words sqlglot takes for syntax wherever they stand, where they are
    names: ``describe`` anywhere but as the first word, and ``any`` and ``lateral`` (names in
    SQLite, ``any`` in MySQL too) at the head of an item of a column list, or as a whole item of
    a list. After a name ``ANY`` is a type of SQLite, and after an operator it is one itself.
    In DuckDB the words of ``_DUCKDB_NAMES`` too, in a table written with its columns: at the
    head of an item of the column list, and as a whole item of the list of a key (after
    ``KEY`` or ``UNIQUE``, or after the table ``REFERENCES`` names). Anywhere else such a word
    is the value or the type sqlglot reads (``DEFAULT current_date``, ``m MAP(INT, INT)``), but
    ``map`` with no bracket after it, which is neither (``CHECK (map > 0)``). In a statement
    that begins ``ALTER`` such a word is a name as a whole item of the list of a key, and
    nowhere else. In a view it is a name as a whole item of the list of names after the name
    of the view: that list holds nothing else."""
    out = {k for k, t in enumerate(tokens) if k and t.token_type == TokenType.DESCRIBE}
    heads = set()
    if tokens and tokens[0].token_type == TokenType.CREATE and _made_of_columns(tokens):
        heads = {item[0].start for item in _items(tokens) if item}
    for k, tok in enumerate(tokens[:-1]):
        if tok.token_type not in (TokenType.ANY, TokenType.LATERAL):
            continue
        before, after = tokens[k - 1].token_type if k else None, tokens[k + 1].token_type
        item = before in _BEFORE_AN_ITEM and after in _AFTER_AN_ITEM
        if tok.start in heads or item:
            out.add(k)
    written = bool(heads) and _written_with_columns(tokens)
    altered = bool(tokens) and tokens[0].token_type == TokenType.ALTER
    names = _view_names(tokens)
    if (written or altered or names) and dialect and is_a(dialect, DuckDB):
        opened: list[int] = []  # the parentheses open at a token
        for k, tok in enumerate(tokens[:-1]):
            if tok.token_type == TokenType.L_PAREN:
                opened.append(k)
            elif tok.token_type == TokenType.R_PAREN and opened:
                opened.pop()
            elif tok.token_type in _DUCKDB_NAMES:
                around = (tokens[k - 1].token_type, tokens[k + 1].token_type)
                whole = around[0] in _ITEM_ENDS and around[1] in (*_ITEM_ENDS, TokenType.R_PAREN)
                listed = whole and opened and (opened == [names] or _key_list(tokens, opened[-1]))
                if tok.start in heads or listed:
                    out.add(k)
                elif written and tok.token_type == TokenType.MAP and around[1] not in _AFTER_MAP:
                    out.add(k)  # the type and the value open a bracket: ``MAP(INT, INT)``
    return out


_ITEM_ENDS = (TokenType.COMMA, TokenType.L_PAREN)
_AFTER_MAP = (TokenType.L_PAREN, TokenType.L_BRACKET, TokenType.L_BRACE, TokenType.LT)


def _key_list(tokens: list[Token], opening: int) -> bool:
    """Whether the parenthesis at ``opening`` begins the columns of a key: after ``KEY`` or
    ``UNIQUE``, or after ``REFERENCES`` and the name of a table."""
    k = opening - 1
    if k >= 0 and word(tokens[k]).split()[-1:] in (["KEY"], ["UNIQUE"]):
        return True
    while k >= 2 and tokens[k - 1].token_type == TokenType.DOT:
        k -= 2
    return k >= 1 and word(tokens[k - 1]) == "REFERENCES"


_BEFORE_VIEW = frozenset({"OR", "REPLACE", "TEMP", "TEMPORARY", "RECURSIVE", "MATERIALIZED"})


def _view_names(tokens: list[Token]) -> int | None:
    """The place of the parenthesis that opens the list of names of a view, after its name
    and before its query; None for another statement and for a view without the list."""
    if not tokens or tokens[0].token_type != TokenType.CREATE:
        return None
    view = False
    for k, tok in enumerate(tokens[1:], start=1):
        if tok.token_type == TokenType.L_PAREN:
            return k if view else None
        if view and word(tok) == "AS":
            return None
        if not view and word(tok) not in _BEFORE_VIEW:
            if word(tok) != "VIEW":
                return None
            view = True
    return None


def _made_of_columns(tokens: list[Token]) -> bool:
    """Whether the first list in parentheses of a CREATE statement is a list of columns."""
    for tok in tokens[1:]:
        if tok.token_type == TokenType.L_PAREN:
            return False
        if word(tok) == "TABLE":
            return True
    return False


def _written_with_columns(tokens: list[Token]) -> bool:
    """Whether the first list in parentheses of a CREATE TABLE stands before any query: the
    list after the name, not a list inside ``AS SELECT ...``."""
    for tok in tokens[1:]:
        if tok.token_type == TokenType.L_PAREN:
            return True
        if word(tok) in ("AS", "SELECT", "FROM", "WITH"):
            return False
    return False


def _bit_varying(tokens: list[Token], dialect: str) -> set[int]:
    """The places of the word ``VARYING`` of the type ``bit varying`` (PostgreSQL and DuckDB
    take it; sqlglot reads ``bit`` and stops at the next word). Without the word sqlglot reads
    the same type with what follows it: a length, a list, ``NOT NULL``. After a comma or an
    opening parenthesis ``bit`` is a name, and the word after it is its type. Only the two
    dialects themselves, as for the word ``ARRAY``."""
    if type(Dialect.get_or_raise(dialect)) not in (Postgres, DuckDB):
        return set()
    return {
        k
        for k, tok in enumerate(tokens)
        if k > 1
        and word(tok) == "VARYING"
        and tok.token_type == TokenType.VAR
        and tokens[k - 1].token_type == TokenType.BIT
        and tokens[k - 2].token_type not in _ITEM_ENDS
    }


_INTERVAL_FIELDS = frozenset({"YEAR", "MONTH", "DAY", "HOUR", "MINUTE", "SECOND"})


def _type_words(tokens: list[Token], dialect: str) -> set[int]:
    """The places of the words of three spellings of a type that sqlglot reads only up to them.
    ``national`` before ``character`` or ``char``, and ``varying`` after ``nchar`` (PostgreSQL
    and DuckDB take both, and hold the type without the word); and in PostgreSQL the precision
    after the last field of an interval, ``interval day to second(3)``, which only ``second``
    takes. Without them sqlglot reads a type of the same class with what follows it: a list,
    ``NOT NULL``. After a comma or an opening parenthesis ``national``, ``nchar`` and
    ``interval`` are names, and the word after is the type. Only the two dialects themselves,
    as for ``bit varying``: no other engine was asked."""
    family = type(Dialect.get_or_raise(dialect))
    if family not in (Postgres, DuckDB):
        return set()
    gone: set[int] = set()
    for k, tok in enumerate(tokens[:-1]):
        if not k or tokens[k - 1].token_type in _ITEM_ENDS:
            continue
        after = tokens[k + 1]
        if tok.token_type == TokenType.VAR and word(tok) == "NATIONAL":
            # the tokenizer makes one token of ``character varying``
            if word(after).split()[:1] in (["CHARACTER"], ["CHAR"]):
                gone.add(k)
        elif tok.token_type == TokenType.NCHAR:
            if after.token_type == TokenType.VAR and word(after) == "VARYING":
                gone.add(k + 1)
        elif tok.token_type == TokenType.INTERVAL and family is Postgres:
            end = k + 1
            if words_at(tokens, end + 1, "TO") and word(tokens[end]) in _INTERVAL_FIELDS:
                end += 2
            kinds = [t.token_type for t in tokens[end + 1 : end + 4]]
            precision = [TokenType.L_PAREN, TokenType.NUMBER, TokenType.R_PAREN]
            if end < len(tokens) and word(tokens[end]) == "SECOND" and kinds == precision:
                gone |= {end + 1, end + 2, end + 3}
    return gone


# what stands where a value ends, so that the word after it is no value
_ENDS_A_VALUE = frozenset(
    {TokenType.VAR, TokenType.IDENTIFIER, TokenType.NUMBER, TokenType.R_PAREN, TokenType.R_BRACKET}
    | {t for t in TokenType if t.name.endswith("STRING")}
)
# what stands where a value begins, so that the word before it is no value
_BEGINS_A_VALUE = _ENDS_A_VALUE - {TokenType.R_PAREN, TokenType.R_BRACKET} | {TokenType.L_PAREN}
_TABLE_LEVEL = frozenset({"CONSTRAINT", "PRIMARY", "FOREIGN", "UNIQUE", "CHECK", "LIKE", "EXCLUDE"})


# the words PostgreSQL and DuckDB both reserve: no type has one as its name without quotes
_RESERVED_BY_BOTH = frozenset(
    {
        *("ALL", "ANALYSE", "ANALYZE", "AND", "ANY", "ARRAY", "AS", "ASC", "ASYMMETRIC", "BOTH"),
        *("CASE", "CAST", "CHECK", "COLLATE", "COLUMN", "CONSTRAINT", "CREATE", "DEFAULT"),
        *("DEFERRABLE", "DESC", "DISTINCT", "DO", "ELSE", "END", "EXCEPT", "FALSE", "FETCH"),
        *("FOR", "FOREIGN", "FROM", "GROUP", "HAVING", "IN", "INITIALLY", "INTERSECT", "INTO"),
        *("LATERAL", "LEADING", "LIMIT", "NOT", "NULL", "OFFSET", "ON", "ONLY", "OR", "ORDER"),
        *("PLACING", "PRIMARY", "REFERENCES", "RETURNING", "SELECT", "SOME", "SYMMETRIC"),
        *("TABLE", "THEN", "TO", "TRAILING", "TRUE", "UNION", "UNIQUE", "USING", "VARIADIC"),
        *("WHEN", "WHERE", "WINDOW", "WITH"),
    }
)
_RESERVED_BY_POSTGRES = _RESERVED_BY_BOTH | {
    *("CURRENT_CATALOG", "CURRENT_DATE", "CURRENT_ROLE", "CURRENT_TIME", "CURRENT_TIMESTAMP"),
    *("CURRENT_USER", "GRANT", "LOCALTIME", "LOCALTIMESTAMP", "SESSION_USER", "SYSTEM_USER"),
    "USER",
}
_RESERVED_BY_DUCKDB = _RESERVED_BY_BOTH | {
    *("DESCRIBE", "LAMBDA", "PIVOT", "PIVOT_LONGER", "PIVOT_WIDER", "QUALIFY", "SHOW"),
    *("SUMMARIZE", "UNPIVOT"),
    "GENERATED",  # no type there either, and it follows the name of a column with no type
}


# what stands after the type of a column, in both engines
_AFTER_A_TYPE = frozenset(
    {
        *("NOT", "NULL", "DEFAULT", "PRIMARY", "UNIQUE", "REFERENCES", "CHECK", "CONSTRAINT"),
        *("COLLATE", "GENERATED"),
    }
)


def _names_a_type(item: list[Token], family: type[Dialect]) -> bool:
    """Whether the word after the name of a column is a word of the language that names its
    type in PostgreSQL or DuckDB: a word the engine does not reserve (``cube`` of the
    PostgreSQL extension, a type a file creates as ``format`` or ``partition``), after a name
    the engine takes for a column and before what follows a type. So ``x format KEY`` stays
    as sqlglot reads it, and a line of another engine is no column (``CLUSTERED INDEX ci
    (id)``, ``ON COMMIT DROP``)."""
    if not _word_where_a_type_stands(item, family):
        return False
    reserved = _RESERVED_BY_POSTGRES if family is Postgres else _RESERVED_BY_DUCKDB
    head = word(item[0]).split()[:1]
    if item[0].token_type != TokenType.IDENTIFIER and (
        not head or head[0] in reserved | NOT_A_COLUMN | _TABLE_LEVEL | {"COLUMN"}
    ):
        return False  # ``ON cube``, ``USING INDEX ix``: the engine names no column so
    written = word(item[1])
    if not written.replace("_", "a").isalnum() or not written[:1].isalpha() or written in reserved:
        return False
    if len(item) == 2 or item[2].token_type in (TokenType.L_BRACKET, TokenType.DOT):
        return True
    if item[2].token_type == TokenType.L_PAREN:
        # ``INVERTED INDEX (c)``, ``SHARD KEY (id)``: the index or the key of another engine
        return written not in _INDEX_WORDS
    return word(item[2]).split()[:1] in ([after] for after in _AFTER_A_TYPE)  # PRIMARY KEY


def _reads_as_written(sql: str, dialect: str) -> bool:
    """Whether sqlglot reads ``sql`` with no word of ``_keywords_as_names`` read as a name."""
    try:
        _parse_as_written(sql, dialect, again=False)
    except (ParseError, TokenError):
        return False
    return True


def _word_where_a_type_stands(item: list[Token], family: type[Dialect]) -> bool:
    """Whether the second token of an item is a word sqlglot reads as syntax and as no type
    (``cube``, ``index``; not ``ltree``, a name, nor ``int`` or ``hstore``, types it knows)."""
    if len(item) < 2:
        return False
    kind = item[1].token_type
    plain = (*_ENDS_A_VALUE, TokenType.STAR, TokenType.ANY)
    return kind not in plain and kind not in family.parser_class.TYPE_TOKENS and bool(word(item[1]))


def _types_named_by_words(tokens: list[Token], family: type[Dialect]) -> set[int]:
    """The places of the words that name the type of a column (``_names_a_type``), in a table
    written with its columns."""
    if tokens[0].token_type != TokenType.CREATE or not _made_of_columns(tokens):
        return set()
    if not _written_with_columns(tokens):
        return set()
    place = {id(tok): k for k, tok in enumerate(tokens)}
    return {place[id(item[1])] for item in _items(tokens) if _names_a_type(item, family)}


def _no_type(statements: list[exp.Expr | None]) -> bool:
    """Whether sqlglot read one table with a column to which it gave no type: ``c format
    UNIQUE``, where it reads ``FORMAT`` as a word of the column and not as its type."""
    if len(statements) != 1 or not isinstance(statements[0], exp.Create):
        return False
    schema = statements[0].this
    return isinstance(schema, exp.Schema) and any(
        isinstance(node, exp.ColumnDef) and node.args.get("kind") is None
        for node in schema.expressions
    )


def _keywords_as_names(tokens: list[Token], dialect: str) -> set[int]:
    """The places of the words of the language that can only be names where they stand, in a
    table written with its columns and in an ``ALTER`` statement of PostgreSQL and DuckDB.
    Both engines take ``alter``, ``between``, ``drop`` and more as the name of a column
    without quotes; sqlglot reads such a name at the head of a column and nowhere else. A word
    that is a whole item of the list of a key (``_key_list``) is a name: such a list holds
    nothing else. A word that names a column of the table, inside the parentheses of an item
    (a check) or of ``PARTITION BY RANGE | LIST | HASH`` after the column list, is a name
    where a value stands: not after one (``n between 1 and 2``), and not before one. A column
    written in quotes is named by the word too, as the engine reads the word: in lower case
    in PostgreSQL, in any case in DuckDB. The word after the name of a column is the name of
    its type when the engine does not reserve it (``_names_a_type``): ``c cube``. Used only
    for a statement sqlglot does not read as it is written (``_parse``), so a statement it
    reads is never read otherwise. Only the two dialects themselves."""
    family = type(Dialect.get_or_raise(dialect))
    if family not in (Postgres, DuckDB) or not tokens:
        return set()
    plain = (*_ENDS_A_VALUE, TokenType.STAR)
    columns: set[str] = set()
    out: set[int] = set()
    if tokens[0].token_type == TokenType.CREATE and _made_of_columns(tokens):
        if not _written_with_columns(tokens):
            return set()
        out = _types_named_by_words(tokens, family)
        for item in _items(tokens):
            if len(item) < 2:
                continue
            first, head = item[0], word(item[0]).split()[:1]
            if head and first.token_type not in plain and head[0] not in _TABLE_LEVEL:
                columns.add(head[0])
            elif first.token_type == TokenType.IDENTIFIER and (
                family is DuckDB or first.text == first.text.lower()
            ):
                columns.add(first.text.upper())
    elif tokens[0].token_type != TokenType.ALTER:
        return set()
    opened: list[int] = []  # the parentheses open at a token
    partition = -1  # where the list of PARTITION BY opens, after the column list
    for k, tok in enumerate(tokens[:-1]):
        if tok.token_type == TokenType.L_PAREN:
            if not opened and k > 1 and tokens[k - 2].token_type == TokenType.PARTITION_BY:
                partition = k if word(tokens[k - 1]) in ("RANGE", "LIST", "HASH") else -1
            opened.append(k)
        elif tok.token_type == TokenType.R_PAREN and opened:
            opened.pop()
        elif k and opened and tok.token_type not in plain and word(tok):
            before, after = tokens[k - 1].token_type, tokens[k + 1].token_type
            whole = before in _ITEM_ENDS and after in (TokenType.COMMA, TokenType.R_PAREN)
            if whole and _key_list(tokens, opened[-1]):
                out.add(k)
            elif (len(opened) > 1 or opened[0] == partition) and word(tok) in columns:
                valued = before in _ENDS_A_VALUE or k - 1 in out
                if not valued and after not in _BEGINS_A_VALUE:
                    out.add(k)
    return out


def _as_held(statement: exp.Expr | None, dialect: str) -> exp.Expr | None:
    """``statement`` with each name written without quotes as the engine holds it
    (``words.held``, D-048): for PostgreSQL in lower case. A quoted name stays as written."""
    if statement is not None and folds(dialect):
        for name in statement.find_all(exp.Identifier):
            if not name.args.get("quoted") and isinstance(name.this, str):
                name.set("this", held(name.this, dialect))
    return statement


def _parse(text: str, dialect: str) -> list[exp.Expr | None]:
    """``_parse_as_written``, with the names of each statement as the engine holds them."""
    return [_as_held(statement, dialect) for statement in _parse_as_written(text, dialect)]


def _parse_as_written(text: str, dialect: str, again: bool = True) -> list[exp.Expr | None]:
    """``sqlglot.parse``, with the words of ``_words_as_names`` read as names, and ``bit
    varying`` and the types of ``_type_words`` read as the types they are. A statement
    that does not read so is read once more with the words of ``_keywords_as_names`` as names;
    when that does not read either, the first reason stands. A table sqlglot reads with a
    column of no type is read once more with the words of ``_types_named_by_words`` as names,
    and stays as first read when that does not read. With ``again`` false nothing is read
    once more. Raises only a ``ParseError`` or a ``TokenError``, whatever fails inside
    sqlglot."""
    exact = again and type(Dialect.get_or_raise(dialect)) in (Postgres, DuckDB)
    with _sqlglot_reads():
        names = _MAY_BE_NAMES.search(text) is not None or (
            is_a(dialect, DuckDB) and _MAY_BE_DUCKDB_NAMES.search(text) is not None
        )
        tokens: list[Token] | None = None
        named: set[int] = set()
        gone: set[int] = set()
        try:
            if not names and _TYPE_WORDS.search(text) is None:
                read = list(sqlglot.parse(text, read=dialect))
            else:
                tokens = sqlglot.tokenize(text, read=dialect)
                named = _words_as_names(tokens, dialect) if names else set()
                gone = _bit_varying(tokens, dialect) | _type_words(tokens, dialect)
                if not named and not gone:
                    read = list(sqlglot.parse(text, read=dialect))
                else:
                    read = _parse_tokens(text, tokens, named, gone, dialect)
        except ParseError as error:
            if not exact:
                raise
            if tokens is None:
                tokens = sqlglot.tokenize(text, read=dialect)
            more = _keywords_as_names(tokens, dialect) - named - gone
            if not more:
                raise
            try:
                return _parse_tokens(text, tokens, named | more, gone, dialect)
            except ParseError:
                raise error from None
        if not exact or not _no_type(read):
            return read
        if tokens is None:
            tokens = sqlglot.tokenize(text, read=dialect)
        family = type(Dialect.get_or_raise(dialect))
        types = _types_named_by_words(tokens, family) - named - gone if tokens else set()
        if not types:
            return read
        try:
            return _parse_tokens(text, tokens, named | types, gone, dialect)
        except ParseError:
            return read


def _parse_tokens(
    text: str, tokens: list[Token], named: set[int], gone: set[int], dialect: str
) -> list[exp.Expr | None]:
    """The statements sqlglot's parser makes of ``tokens`` without those at ``gone`` and with
    those at ``named`` as names."""
    read = [
        # ``any``, ``lateral`` and the names of DuckDB as quoted names: sqlglot knows them
        # by their text too
        Token(
            TokenType.VAR if t.token_type == TokenType.DESCRIBE else TokenType.IDENTIFIER,
            # a word read as a name is written without quotes: the engine may fold it
            *(held(t.text, dialect), t.line, t.col, t.start, t.end, t.comments),
        )
        if k in named
        else t
        for k, t in enumerate(tokens)
        if k not in gone
    ]
    return list(Dialect.get_or_raise(dialect).parser().parse(read, text))


_SHOWN_TOKEN = re.compile(r"<Token token_type: \S+, text: (.*?), line: \d+, [^>]*>", re.DOTALL)


def _unreadable(text: str, offset: int, dialect: str, why: str) -> AdapterError:
    """The one line that stops a snapshot: where in the file, the dialect, and why, with a
    token sqlglot shows in its own form given by its text alone."""
    why = _SHOWN_TOKEN.sub(r"\1", why)
    return AdapterError(
        f"{_place(text, offset)}: sqlglot cannot read this statement (dialect {dialect}): {why}"
    )


def _tokens(text: str, dialect: str) -> list[Token]:
    """The tokens of ``text``. A text the tokenizer cannot split (an unterminated string,
    quoted name or comment) stops with the place where the token that fails begins."""
    dialect_class = Dialect.get_or_raise(dialect)
    tokenizer = dialect_class.tokenizer_class(dialect=dialect_class)
    try:
        return tokenizer.tokenize(text)
    except Exception as error:  # a TokenError, or an error from inside sqlglot
        core = getattr(tokenizer, "_core", None)
        offset = getattr(core, "_start", None)
        if not isinstance(offset, int):
            done = getattr(core, "tokens", None) or []
            offset = done[-1].end + 1 if done else 0
        cause = error.__cause__
        why = re.sub(r" from \d+:\d+$", "", str(cause)) if isinstance(cause, TokenError) else ""
        if not isinstance(error, TokenError):
            why = _failure(error)
        raise _unreadable(
            text, offset, dialect, why or "the text cannot be split into tokens"
        ) from error


# T-SQL: a line that holds only GO, with or without a count, a semicolon or a comment, ends a
# batch. Any case; spaces or tabs before it.
_GO = re.compile(r"(?im)^([ \t]*)GO([ \t]+\d+)?(?=[ \t]*;?[ \t]*(?:--[^\n]*)?\r?$)")
# what opens a string, a quoted name or a comment, and a line end
_OPENS = re.compile(r"['\"\[\n]|--|/\*")
_COMMENT_MARKS = re.compile(r"/\*|\*/")


def _closing(text: str, start: int, mark: str) -> int:
    """The offset after the ``mark`` that closes a string or quoted name begun before
    ``start``; a doubled mark is the mark itself. The end of ``text`` when none closes it."""
    while True:
        k = text.find(mark, start)
        if k == -1:
            return len(text)
        if text[k + 1 : k + 2] != mark:
            return k + 1
        start = k + 2


def _plain_lines(text: str) -> set[int]:
    """The offsets of the lines of ``text`` that begin outside a string, a quoted name and a
    comment (T-SQL block comments nest)."""
    plain = {0}
    at = 0
    while True:
        found = _OPENS.search(text, at)
        if found is None:
            return plain
        mark, at = found.group(), found.end()
        if mark == "\n":
            plain.add(at)
        elif mark in ("'", '"', "["):
            at = _closing(text, at, "]" if mark == "[" else mark)
        elif mark == "--":
            at = len(text) if (k := text.find("\n", at)) == -1 else k
        else:
            depth = 1
            while depth:
                inner = _COMMENT_MARKS.search(text, at)
                if inner is None:
                    return plain
                depth += 1 if inner.group() == "/*" else -1
                at = inner.end()


_DELIMITER_WORD = "DELIMITER"
_PLACEHOLDER_VIEW = re.compile(r"(?im)^/\*!\d{5}(?=\s+CREATE\s+VIEW\b)")


def _quoted_spans(tokens: list[Token]) -> list[tuple[int, int]]:
    """Where each string and quoted name of ``tokens`` begins and ends, quotes included."""
    return [(tok.start, tok.end) for tok in tokens if tok.token_type in _QUOTED]


def _inside(spans: list[tuple[int, int]], at: int) -> bool:
    """Whether offset ``at`` falls inside one of ``spans`` (sorted, not overlapping)."""
    k = bisect.bisect_right(spans, (at, sys.maxsize)) - 1
    return k >= 0 and spans[k][0] <= at <= spans[k][1]


def _delimited(text: str, dialect: str) -> tuple[str, set[int], list[tuple[int, int]]]:
    """MySQL: ``DELIMITER x`` is a command of the mysql client. Its line is made blank; up to
    the next such line a statement ends at ``x`` written at the end of a line, which is made a
    semicolon. Returns the text, the places of those semicolons, and the spans in which only
    they end a statement (the semicolons of a routine body do not). The command counts only
    where a statement may begin (a column named ``delimiter`` is no command), and an ``x``
    inside a string or a quoted name ends nothing."""
    if not isinstance(Dialect.get_or_raise(dialect), MySQL) or "delimiter" not in text.lower():
        return text, set(), []
    tokens = _tokens(text, dialect)
    marks = []
    current = ";"
    previous: Token | None = None
    for tok in tokens:
        before, previous = previous, tok
        if tok.text.upper() != _DELIMITER_WORD or tok.token_type != TokenType.VAR:
            continue
        begin = text.rfind("\n", 0, tok.start) + 1
        if text[begin : tok.start].strip():
            continue
        if before is not None and not text[: before.end + 1].endswith(current):
            # inside a statement (a column named delimiter): the client reads its commands
            # only where a statement begins
            continue
        stop = text.find("\n", tok.start)
        stop = len(text) if stop == -1 else stop
        given = text[tok.end + 1 : stop].strip()
        if given:
            marks.append((begin, stop, given))
            current = given
    if not marks:
        return text, set(), []
    spans = _quoted_spans(tokens)
    chars = list(text)
    ends: set[int] = set()
    bodies: list[tuple[int, int]] = []
    for k, (begin, stop, given) in enumerate(marks):
        for i in range(begin, stop):
            if chars[i] not in "\r\n":
                chars[i] = " "
        until = marks[k + 1][0] if k + 1 < len(marks) else len(text)
        if given == ";":
            continue
        bodies.append((stop, until))
        for hit in re.finditer(re.escape(given) + r"(?=[ \t]*\r?$)", text[stop:until], re.M):
            at = stop + hit.start()
            if _inside(spans, at):
                continue
            chars[at] = ";"
            for i in range(at + 1, at + len(given)):
                chars[i] = " "
            ends.add(at)
    return "".join(chars), ends, bodies


def _placeholder_views(text: str, dialect: str) -> str:
    """MySQL: mysqldump writes each view first as ``/*!50001 CREATE VIEW v AS SELECT 1 AS a,
    ...*/``, a comment MySQL runs. It holds the view's name and its columns, so its marks are
    made blank and the statement is read. The view's own query, written later in three such
    comments, stays a comment. A mark inside a string or a quoted name stays as it is."""
    if not isinstance(Dialect.get_or_raise(dialect), MySQL) or "/*!" not in text:
        return text
    spans: list[tuple[int, int]] | None = None
    out, at = [], 0
    for found in _PLACEHOLDER_VIEW.finditer(text):
        close = text.find("*/", found.end())
        if close == -1 or found.start() < at:
            continue
        if spans is None:
            spans = _quoted_spans(_tokens(text, dialect))
        if _inside(spans, found.start()):
            continue
        out += [
            text[at : found.start()],
            " " * len(found.group(0)),
            text[found.end() : close],
            "  ",
        ]
        at = close + 2
    return "".join(out) + text[at:]


_BODY_KINDS = ("PROCEDURE", "PROC", "FUNCTION", "TRIGGER")
# the words a statement begins with when it may hold what a snapshot keeps
_READ_WORDS = ("CREATE", "ALTER", "COMMENT", "EXEC", "EXECUTE")


_ROUTINE_KINDS = frozenset({"PROCEDURE", "FUNCTION", "TRIGGER", "EVENT", "TASK", "PACKAGE"})
# END IF, END LOOP ...: the end of a statement whose beginning is not counted as a block
_ENDS_NO_BLOCK = frozenset({"IF", "LOOP", "WHILE", "FOR", "REPEAT"})
# BEGIN TRANSACTION, BEGIN WORK: a transaction, not a block
_BEGINS_NO_BLOCK = frozenset({"TRANSACTION", "TRAN", "WORK"})
# a string or a quoted name: no word of it counts
_NO_WORD = frozenset({t for t in TokenType if t.name.endswith("STRING")} | {TokenType.IDENTIFIER})
# operators: in a routine's head, a word next to one is a value
_OPERATORS = frozenset(
    {
        TokenType.COMMA,
        TokenType.DOT,
        TokenType.EQ,
        TokenType.NEQ,
        TokenType.LT,
        TokenType.GT,
        TokenType.LTE,
        TokenType.GTE,
        TokenType.PLUS,
        TokenType.DASH,
        TokenType.STAR,
        TokenType.SLASH,
        TokenType.DPIPE,
    }
)
# In a routine's head BEGIN next to one of these is a value, a parameter so named: ``(begin INT``
_HEAD_BEFORE = _OPERATORS | {TokenType.L_PAREN}
# (not before ``<``: an Oracle label ``<<name>>`` may follow the routine's BEGIN)
_HEAD_AFTER = (_OPERATORS - {TokenType.LT}) | {TokenType.R_PAREN}
# the words after which a statement of a body begins (as after a semicolon and a label), each
# with the first words of the statements in which it does: THEN in IF ... THEN, not in a
# SELECT that holds a CASE; ELSE, LOOP and REPEAT that begin a statement themselves
_OPENS_STATEMENT = {
    "THEN": frozenset({"IF", "ELSEIF", "ELSIF", "CASE", "WHEN", "EXCEPTION"}),
    "DO": frozenset({"WHILE", "FOR"}),
    "LOOP": frozenset({"LOOP", "WHILE", "FOR"}),
    "ELSE": frozenset({"ELSE"}),
    "REPEAT": frozenset({"REPEAT"}),
    "ATOMIC": frozenset({"ATOMIC", "NOT"}),
}


def _routine(tokens: list[Token]) -> bool:
    """Whether a statement begins by creating a routine: one of ``_ROUTINE_KINDS`` among the
    eight words after CREATE, before any parenthesis. The kind of an object stands before its
    name, so the kind of another object ends the search: a table may be named ``event``."""
    if not tokens or tokens[0].token_type != TokenType.CREATE:
        return False
    for tok in tokens[1:9]:
        said = word(tok)
        if tok.token_type == TokenType.L_PAREN or said in ("TABLE", "VIEW", "INDEX", "SCHEMA"):
            return False
        if said in _ROUTINE_KINDS:
            return True
    return False


def _flat(
    tokens: list[Token], start: int, dialect: str, commands: frozenset[TokenType] | None = None
) -> Iterator[tuple[int, Token]]:
    """The tokens from ``start`` on, each with its index. A tokenizer keeps what follows a
    command word that begins a statement (the tokenizer's ``COMMANDS``: CALL, EXECUTE, FETCH
    and a few more; in BigQuery also BEGIN, WHILE, LOOP, REPEAT, ELSEIF and EXCEPTION) up to the
    semicolon as one string. That string is given as its own tokens, each with the string's
    index, so its words count. It is told from a string the file writes by its span, which is
    no longer than its text (the tokenizer gives it the span of its last word; a written string
    is longer by its quotes)."""
    if commands is None:
        commands = frozenset(Dialect.get_or_raise(dialect).tokenizer_class.COMMANDS)
    for k in range(start, len(tokens)):
        tok = tokens[k]
        if (
            tok.token_type == TokenType.STRING
            and k
            and tokens[k - 1].token_type in commands
            and tok.end - tok.start + 1 <= len(tok.text)
        ):
            try:
                inner = _tokens(tok.text, dialect)
            except AdapterError:
                yield k, tok
                continue
            for _, word in _flat(inner, 0, dialect, commands):
                yield k, word
            continue
        yield k, tok


def _expanded(text: str, tokens: list[Token], k: int, dialect: str) -> list[Token] | None:
    """The tokens of the string at ``k`` that a tokenizer keeps after a command word, each at its
    own place in ``text``; None when the string is one the file writes."""
    tok = tokens[k]
    before = tokens[k - 1] if k else None
    if (
        before is None
        or tok.token_type != TokenType.STRING
        or before.token_type not in Dialect.get_or_raise(dialect).tokenizer_class.COMMANDS
        or tok.end - tok.start + 1 > len(tok.text)
    ):
        return None
    base = text.find(tok.text, before.end + 1)
    if base == -1:
        return None
    try:
        inner = _tokens(tok.text, dialect)
    except AdapterError:
        return None
    return [
        Token(i.token_type, i.text, i.line, i.col, base + i.start, base + i.end, i.comments)
        for i in inner
    ]


# after one of these words BEGIN opens a transaction
_TRANSACTION = _BEGINS_NO_BLOCK | {"ISOLATION", "READ"}
_BLOCK_WORDS = frozenset(
    {"BEGIN", "IF", "ELSEIF", "ELSE", "WHILE", "LOOP", "FOR", "REPEAT", "CASE", "WHEN", "EXCEPTION"}
)


def _block_head(tokens: list[Token], k: int) -> int | None:
    """In a script that is no routine: the index of the statement that follows the words of a
    block at ``k`` (BEGIN, IF ... THEN, ELSE, LOOP, WHILE ... DO, EXCEPTION WHEN ERROR THEN, a
    label). None when no block begins there."""
    first = word(tokens[k])
    if k + 1 < len(tokens) and tokens[k + 1].token_type == TokenType.COLON:
        return k + 2
    if first not in _BLOCK_WORDS:
        return None
    if first in ("BEGIN", "ELSE", "LOOP", "REPEAT"):
        after = tokens[k + 1] if k + 1 < len(tokens) else None
        none = after is None or after.token_type == TokenType.SEMICOLON
        return None if none or (after and word(after) in _TRANSACTION) else k + 1
    cases = -1 if first == "CASE" else 0  # the CASE expressions open in the condition
    for j in range(k, len(tokens)):
        said = word(tokens[j])
        if tokens[j].token_type == TokenType.SEMICOLON:
            return None
        if said == "CASE":
            cases += 1
        elif said == "END" and cases:
            cases -= 1
        elif said in ("THEN", "DO") and not cases:
            return j + 1
    return None


def _body_end(tokens: list[Token], start: int, dialect: str, hard: set[int]) -> int | None:
    """The index of the token that holds the END closing the first block of the routine that
    begins at ``tokens[start]``; None when the statement ends before a block begins, or the
    block is never closed (the text then reads as if there were no block).

    The count follows the statements of the body. A statement begins after a semicolon, after
    BEGIN, after a label's colon or an Oracle label ``<<name>>``, after the conditions of a
    ``DECLARE ... HANDLER FOR`` statement, and after the words of ``_OPENS_STATEMENT`` in the
    statements they belong to (the THEN of IF, the DO of WHILE; never inside a CASE
    expression). BEGIN opens a block only where a statement begins; the routine's own first
    BEGIN opens wherever it stands in the head, but not inside parentheses or next to an
    operator (a parameter so named). CASE opens a CASE statement where a statement begins, and
    a CASE expression anywhere else. END closes a block or a CASE statement only where a
    statement begins, and a CASE expression anywhere; a semicolon closes every CASE expression
    still open, since no expression holds one. ``END IF``, ``END LOOP``, ``END WHILE``, ``END
    FOR`` and ``END REPEAT`` close nothing; the CASE of ``END CASE`` opens nothing. ``BEGIN
    TRANSACTION``, ``BEGIN TRAN``, ``BEGIN WORK`` and ``BEGIN;`` open nothing. After DECLARE in
    the head, the semicolons before BEGIN end nothing. A word inside a string or a quoted name,
    or after a dot, does not count.

    So ``begin`` or ``end`` used as a value (a column so named) counts nowhere inside a
    statement, whatever stands next to it. A count that meets a hard end (a ``DELIMITER``
    mark) or another routine's CREATE takes the block as never closed."""
    blocks: list[str] = []  # BEGIN, CASE (a CASE statement), case (a CASE expression)
    declaring = False
    after_end = False  # the CASE of END CASE
    opens = False  # whether the next token begins a statement
    first = ""  # the first word of the statement being read
    handler = ""  # in DECLARE ... HANDLER: "for", then "item" or "next" in its conditions
    angle = False  # inside an Oracle label <<name>>
    depth = 0  # parentheses in the head
    before: Token | None = None
    stream = chain(_flat(tokens, start, dialect), [None])
    for here, there in pairwise(stream):
        assert here is not None
        k, tok = here
        own = tok is tokens[k]  # not a word of a command string
        after = there[1] if there is not None else None
        word = tok.text.upper() if tok.token_type not in _NO_WORD else ""
        previous, before = before, tok
        begins, opens = opens, False
        if tok.token_type == TokenType.SEMICOLON:
            if own and tok.start in hard:
                return None
            if not blocks and not declaring:
                return None
            while blocks and blocks[-1] == "case":
                blocks.pop()
            opens, first, handler, angle = True, "", "", False
            continue
        if own and k > start and word == "CREATE" and _routine(tokens[k : k + 9]):
            return None
        if angle:
            if tok.token_type == TokenType.GT and previous is not None:
                angle = previous.token_type != TokenType.GT
                opens = not angle
            continue
        if handler == "for":
            handler = "item" if word == "FOR" else ""
            continue
        if handler == "item":
            # NOT FOUND, SQLSTATE [VALUE] 'x', SQLEXCEPTION, a number, a condition's name
            if word not in ("NOT", "SQLSTATE", "VALUE"):
                handler = "next"
            continue
        if handler == "next":
            handler = "item" if tok.token_type == TokenType.COMMA else ""
            if handler:
                continue
            begins = True  # the statement the handler runs begins here
        if begins:
            if (
                tok.token_type == TokenType.LT
                and after is not None
                and after.token_type == TokenType.LT
            ):
                angle = True  # an Oracle label: the statement begins after it
                continue
            if tok.token_type == TokenType.COLON or (
                after is not None and after.token_type == TokenType.COLON
            ):
                # a label: the statement begins after its colon
                opens = True
                continue
            first = word
        if not blocks:
            if tok.token_type == TokenType.L_PAREN:
                depth += 1
            elif tok.token_type == TokenType.R_PAREN:
                depth -= 1
        if not word or (previous is not None and previous.token_type == TokenType.DOT):
            after_end = False
            continue
        if after_end and word == "CASE":
            after_end = False
            continue
        after_end = False
        top = blocks[-1] if blocks else ""
        # in the head a parameter may be named declare or begin: ``(begin INT, declare INT)``
        named = (
            depth > 0
            or (previous is not None and previous.token_type in _HEAD_BEFORE)
            or (after is not None and after.token_type in _HEAD_AFTER)
        )
        if word == "DECLARE" and not blocks:
            declaring = declaring or not named
        elif word == "BEGIN":
            if (
                after is None
                or after.token_type == TokenType.SEMICOLON
                or after.text.upper() in _BEGINS_NO_BLOCK
            ):
                continue
            if named if not blocks else top == "case" or not begins:
                continue  # a value: a block begins where a statement does
            blocks.append("BEGIN")
            declaring = False
            opens = True
        elif word == "CASE" and blocks:
            blocks.append("CASE" if begins and top != "case" else "case")
        elif word == "END" and blocks:
            following = after.text.upper() if after is not None else ""
            if following in _ENDS_NO_BLOCK:
                continue
            if top != "case" and not begins:
                continue  # a value: a block ends where a statement begins
            blocks.pop()
            after_end = following == "CASE"
            if not blocks:
                return k
        elif word == "HANDLER" and first == "DECLARE" and blocks:
            handler = "for"
        elif blocks and top != "case" and first in _OPENS_STATEMENT.get(word, ()):
            opens = True
    return None


def _alone_on_its_line(text: str, tok: Token) -> bool:
    """Whether ``tok`` is the only thing on its line, but for blanks."""
    begin = text.rfind("\n", 0, tok.start) + 1
    stop = text.find("\n", tok.end)
    stop = len(text) if stop == -1 else stop
    return not text[begin : tok.start].strip() and not text[tok.end + 1 : stop].strip()


def _opens_body(part: list[Token]) -> bool:
    """T-SQL: a batch that begins by creating or altering a procedure, a function or a trigger
    is that object's body to its end."""
    words = [tok.text.upper() for tok in part[:4]]
    if not words or words[0] not in ("CREATE", "ALTER"):
        return False
    rest = words[3:] if words[1:3] == ["OR", "ALTER"] else words[1:]
    return bool(rest) and rest[0] in _BODY_KINDS


def _batches(text: str, dialect: str) -> tuple[str, set[int]]:
    """``text`` with every T-SQL batch separator made a semicolon of the same length, so each
    batch is a statement and every place in the file stays where it was. sqlglot knows no
    batch separator: it reads ``GO`` and all that follows as one command. A ``GO`` line inside
    a string, a quoted name or a comment stays as it is. Other dialects have no separator."""
    if not isinstance(Dialect.get_or_raise(dialect), TSQL):
        return text, set()
    found = [m for m in _GO.finditer(text)]
    if not found:
        return text, set()
    plain = _plain_lines(text)
    out, at = [], 0
    ends: set[int] = set()
    for m in found:
        if m.start() in plain:
            out += [text[at : m.start()], m.group(1), " ;", " " * len(m.group(2) or "")]
            ends.add(m.start() + len(m.group(1)) + 1)
            at = m.end()
    out.append(text[at:])
    return "".join(out), ends


@contextmanager
def _quiet() -> Iterator[None]:
    """sqlglot's warnings stay off the terminal while a file is read: a statement it reads as a
    command is named by the snapshot (``statements_not_read``) or has nothing to hold."""
    logger = logging.getLogger("sqlglot")
    level = logger.level
    logger.setLevel(logging.ERROR)
    try:
        yield
    finally:
        logger.setLevel(level)


_NOT_SQL = re.compile(
    r"(?im)^(?:(?P<copy>COPY\s[^;]*?\sFROM\s+stdin\b[^;\n]*;[ \t]*\r?\n)"
    r"|(?P<psql>\\[A-Za-z][^\n\r]*))"
)
_COPY_END = re.compile(r"(?m)^\\\.[ \t]*\r?$")


# A dollar quote opens only where no name goes on: ``a$b$`` is one name, and ``$1`` a parameter.
_PG_OPENS = re.compile(r"\n|'|\"|--|/\*|(?<![\w$])\$(?:[^\W\d]\w*)?\$")


def _next_plain_line(text: str, at: int) -> int:
    """PostgreSQL: where the next line begins that is outside a string, a quoted name, a
    dollar-quoted body and a comment (block comments nest); the end of the text if none."""
    size = len(text)
    while True:
        found = _PG_OPENS.search(text, at)
        if found is None:
            return size
        mark, at = found.group(), found.end()
        if mark == "\n":
            return at
        if mark == "'":
            # E'...' takes backslash escapes; the E must begin a word (``date'...'`` does not)
            k = found.start()
            escapes = (
                k >= 1
                and text[k - 1] in "eE"
                and (k == 1 or not (text[k - 2].isalnum() or text[k - 2] in "_$"))
            )
            while True:
                close = text.find("'", at)
                if close == -1:
                    return size
                at = close + 1
                slashes = 0
                while escapes and close - slashes - 1 >= 0 and text[close - slashes - 1] == "\\":
                    slashes += 1
                if slashes % 2:
                    continue
                if text[at : at + 1] == "'":
                    at += 1
                    continue
                break
        elif mark == '"':
            at = _closing(text, at, '"')
        elif mark == "--":
            at = size if (k := text.find("\n", at)) == -1 else k
        elif mark == "/*":
            depth = 1
            while depth:
                inner = _COMMENT_MARKS.search(text, at)
                if inner is None:
                    return size
                depth += 1 if inner.group() == "/*" else -1
                at = inner.end()
        else:
            close = text.find(mark, at)
            at = size if close == -1 else close + len(mark)


def _no_rows(text: str, dialect: str) -> str:
    """PostgreSQL: ``text`` with what a dump holds that is not SQL made blank, so every place
    in the file stays where it was: the data rows of each ``COPY ... FROM stdin;``, up to the
    line that holds ``\\.`` alone (pg_dump writes a table's rows there), and each psql command
    line (``\\restrict``, ``\\unrestrict``, ``\\connect``: a line that begins with a
    backslash and a letter). A block with no end line stops with its place. A line that only
    reads like one of these inside a string (a row written as INSERT, a description of several
    lines) is left as it is. One pass over the text."""
    if not isinstance(Dialect.get_or_raise(dialect), Postgres) or (
        "\n\\" not in text and not text.startswith("\\") and "stdin" not in text.lower()
    ):
        return text
    out, done, at, size = [], 0, 0, len(text)
    while at < size:
        found = _NOT_SQL.match(text, at)
        if found is None:
            at = _next_plain_line(text, at)
            continue
        if found.group("psql") is not None:
            out += [text[done : found.start()], " " * len(found.group(0))]
            done = at = found.end()
            continue
        end = _COPY_END.search(text, found.end())
        if end is None:
            raise AdapterError(
                f"{_place(text, found.start())}: COPY ... FROM stdin has no line that holds "
                "\\. alone to end its rows"
            )
        out += [text[done : found.end()], re.sub(r"[^\n\r]", " ", text[found.end() : end.end()])]
        done = at = end.end()
    return "".join(out) + text[done:]


@dataclass
class _Part:
    """A statement of a file: what sqlglot made of it, its tokens, the table statements in it
    (``_pieces``), and why sqlglot could not parse it when a table begins in it."""

    statement: exp.Expr | None
    tokens: list[Token]
    pieces: list[tuple[str, list[Token]]]
    failed: AdapterError | None = None


@dataclass
class _Parts:
    """A file cut into its statements."""

    text: str  # the text sqlglot reads: every place in it is the file's
    read: list[_Part]
    said: list[Said]  # what the statements say outside CREATE TABLE and ALTER TABLE


def _blank(text: str, spans: list[tuple[int, int]]) -> str:
    """``text`` with each span made blank, so every place stays."""
    out, at = [], 0
    for start, end in sorted(set(spans)):
        if start < at:
            continue
        out += [text[at:start], re.sub(r"[^\n]", " ", text[start : end + 1])]
        at = end + 1
    return "".join(out) + text[at:]


def _state_words(pieces: list[tuple[str, list[Token]]], dialect: str) -> list[tuple[int, int]]:
    """The words of the tables and keys of a part that say whether a key is checked: they are
    read from the tokens, and sqlglot need not know them."""
    gone: list[tuple[int, int]] = []
    for what, piece in pieces:
        if what == "table":
            for item in _items(piece):
                gone += constraints(item)[1]
        elif what == "alter":
            altered = alter_table(piece, dialect)
            gone += altered.gone if altered is not None else []
    return gone


def _array_words(text: str, pieces: list[tuple[str, list[Token]]], dialect: str) -> list[int]:
    """The places of the word ``ARRAY`` that ends a type in the items of the tables of a part
    (``h INTEGER ARRAY``, the standard spelling of ``h INTEGER[]``; PostgreSQL and DuckDB take
    it). sqlglot reads what follows the word as the values of the array, so a comma, a default
    or ``NOT NULL`` after it stops the statement or is lost. The word followed by a bracket
    (``ARRAY[4]``) reads as it is. In an item of a column list of these two engines the word
    alone, outside parentheses and after the first two words, is nothing but the end of a type:
    of the column, or of a cast in its default (``'{1}'::INT ARRAY``). The first word of an item
    is a name whatever token sqlglot makes of it (``name``, ``date``, ``type``). Inside
    parentheses (a check, a default) the word ends a type only in a cast (``_cast_to``): in
    ``j IS JSON ARRAY`` it is no type. Only the two dialects themselves: a dialect derived from
    one (Redshift) need not have the type."""
    if type(Dialect.get_or_raise(dialect)) not in (Postgres, DuckDB):
        return []
    found: list[int] = []
    opens = (TokenType.L_BRACKET, TokenType.L_PAREN, TokenType.LT)
    for what, piece in pieces:
        for item in _items(piece) if what == "table" else []:
            depth = 0
            for k, tok in enumerate(item):
                if tok.token_type in OPEN:
                    depth += 1
                elif tok.token_type in CLOSE:
                    depth -= 1
                elif k > 1 and word(tok) == "ARRAY":
                    after = item[k + 1].token_type if k + 1 < len(item) else None
                    if after not in opens and (depth == 0 or _cast_to(text, item, k, dialect)):
                        found.append(tok.start)
    return found


def _cast_to(text: str, item: list[Token], k: int, dialect: str) -> bool:
    """Whether the word at ``k`` ends the type of a cast: the words back to the nearest ``::``
    or ``AS`` of the same parentheses read, alone, as a type (``'{1}'::INT ARRAY``,
    ``CAST(x AS numeric(4, 2) ARRAY)``). The parser decides, never a list of words."""
    start = k
    while start > 0:
        kind = item[start - 1].token_type
        if kind in (TokenType.DCOLON, TokenType.ALIAS):
            break
        if kind == TokenType.R_PAREN:
            # the modifiers of a type: back to the parenthesis that opens them
            depth = 0
            while start > 0:
                start -= 1
                depth += (item[start].token_type == TokenType.R_PAREN) - (
                    item[start].token_type == TokenType.L_PAREN
                )
                if depth == 0:
                    break
            continue
        if kind in (*OPEN, *CLOSE, TokenType.COMMA):
            return False
        start -= 1
    if start in (0, k):
        return False
    written = text[item[start].start : item[k - 1].end + 1]
    try:
        made = _parse(f"SELECT CAST(NULL AS {written})", dialect)
    except (ParseError, TokenError):
        return False
    cast = made[0].expressions[0] if len(made) == 1 and isinstance(made[0], exp.Select) else None
    return isinstance(cast, exp.Cast) and isinstance(cast.to, exp.DataType)


def _statements(text: str, dialect: str) -> _Parts:
    """Each statement of ``text`` with its tokens. The file is cut into statements at the
    tokenizer's semicolons, and in Oracle at a line that holds a slash alone outside
    parentheses. In BigQuery and Snowflake the words of a script block that is no routine
    (``BEGIN``, ``IF ... THEN``, ``ELSE``) end a part too, so the statement after them is one of
    the file. A semicolon of a routine body ends nothing: in T-SQL to the end of the batch, in
    MySQL inside a ``DELIMITER`` block, elsewhere up to the END that closes the routine's first
    block (``_body_end``). Each part is parsed alone, so a statement and its tokens always belong
    together; a part that holds a routine body is not parsed. A part that does not begin with a
    word of ``_READ_WORDS`` and holds no table statement is not parsed. A part sqlglot cannot
    parse comes with no statement; when a table begins in it, it comes with the error too, which
    the reader raises when reading the table by its items gives nothing."""
    scan, hard = _batches(text, dialect)
    scan, ends, spans = _delimited(_no_rows(scan, dialect), dialect)
    hard |= ends
    scan = _placeholder_views(scan, dialect)
    bodies = is_a(dialect, TSQL)
    slashes = is_a(dialect, Oracle)
    blocks = is_a(dialect, BigQuery, Snowflake)
    tokens = _tokens(scan, dialect)
    parts: list[list[Token]] = [[]]
    whole: set[int] = set()  # the parts that hold a routine body
    body, span = False, 0
    until = -1  # the token that closes the block of a routine written BEGIN ... END
    level = 0  # parentheses
    number = -1
    while (number := number + 1) < len(tokens):
        tok = tokens[number]
        if bodies and not body and number > until and tok.token_type == TokenType.STRING:
            # T-SQL: the tokenizer keeps what follows END as one string
            inner = _expanded(scan, tokens, number, dialect)
            if inner is not None:
                tokens[number : number + 1] = inner
                number -= 1
                continue
        if blocks and not parts[-1] and number > until:
            if number + 1 < len(tokens) and word(tok) in _BLOCK_WORDS:
                inner = _expanded(scan, tokens, number + 1, dialect)
                if inner is not None:
                    tokens[number + 1 : number + 2] = inner
            head = _block_head(tokens, number)
            if head is not None:
                number = head - 1
                continue
        if tok.token_type == TokenType.L_PAREN:
            level += 1
        elif tok.token_type == TokenType.R_PAREN:
            level = max(0, level - 1)
        if tok.token_type == TokenType.SEMICOLON:
            while span < len(spans) and spans[span][1] <= tok.start:
                span += 1
            inside = span < len(spans) and spans[span][0] <= tok.start
            if ((body or inside) and tok.start not in hard) or number < until:
                # a semicolon of a routine body ends no statement of the file
                whole.add(len(parts) - 1)
                continue
            parts.append([])
            body = False
            level = 0
        elif (
            slashes
            and tok.token_type == TokenType.SLASH
            and level == 0
            and number > until
            and _alone_on_its_line(scan, tok)
        ):
            # Oracle: a line that holds a slash alone ends a statement (SQL*Plus)
            parts.append([])
        else:
            parts[-1].append(tok)
            if bodies and not body and len(parts[-1]) <= 4:
                body = _opens_body(parts[-1])
            if (
                not bodies
                and len(parts[-1]) == 1
                and number > until
                and not _inside(spans, tok.start)
                and _routine(tokens[number : number + 9])
            ):
                # a routine written BEGIN ... END, outside a DELIMITER block (T-SQL has its
                # batch rule): its semicolons up to the END of its first block end nothing
                end = _body_end(tokens, number, dialect, hard)
                until = -1 if end is None else end
    said: list[Said] = []
    gone: list[tuple[int, int]] = []
    pieces: dict[int, list[tuple[str, list[Token]]]] = {}  # of each part, looked for once
    described: set[int] = set()  # the parts read whole from their words: COMMENT ON
    arrays: list[int] = []  # the word ARRAY that ends a column's type
    for number, part in enumerate(parts):
        if not part:
            continue
        pieces[number] = _pieces(part)
        arrays += _array_words(scan, pieces[number], dialect)
        if number not in whole and not _opens_body(part) and not _routine(part):
            says = list(statements(part, dialect, lambda p: _command(scan, p, dialect)))
            said += says
            if word(part[0]) == "COMMENT" and says:
                described.add(number)
            gone += _state_words(pieces[number], dialect) + view_words(part, dialect)
    scan = _blank(scan, gone)
    for at in arrays:
        # the same type in the spelling sqlglot reads anywhere in a column list; as long as the
        # word, so every place stays
        scan = scan[:at] + "[]   " + scan[at + 5 :]
    out: list[_Part] = []
    for number, part in enumerate(parts):
        if not part or number in described:
            continue
        if number in whole:
            # a routine with its body: sqlglot would read the statements of the body one by
            # one, and they are not statements of the file
            out.append(_Part(None, part, pieces[number]))
            continue
        if part[0].text.upper() not in _READ_WORDS and not pieces[number]:
            # INSERT, SET, GRANT, a client command: nothing a snapshot keeps, so it is not
            # parsed at all (a file of rows written as INSERT is mostly this)
            continue
        chunk = scan[part[0].start : part[-1].end + 1]
        try:
            parsed = _parse(chunk, dialect)
        except ParseError as error:
            first = error.errors[0] if error.errors else {}
            # sqlglot counts within the statement: line, and the column where the token it
            # stopped at ends; the place given is where that token begins in the file
            line, col = int(first.get("line") or 1), int(first.get("col") or 1)
            at = 0
            for _ in range(line - 1):
                at = chunk.find("\n", at) + 1
            at = max(0, at + col - len(str(first.get("highlight") or "x")))
            why = str(first.get("description") or error)
            stop = _unreadable(text, part[0].start + at, dialect, why)
            if not any(what == "table" for what, _ in pieces[number]):
                # no table begins here (a trigger, DENY, DROP TRIGGER IF EXISTS, INSERT): the
                # part holds nothing a snapshot keeps, or it is named below as a view or a key
                out.append(_Part(None, part, pieces[number]))
                continue
            # a table sqlglot cannot parse: the reader takes it item by item, and stops with
            # this error when that gives no table
            out.append(_Part(None, part, pieces[number], stop))
            continue
        for statement in parsed:
            out.append(_Part(statement, part, pieces[number]))
    return _Parts(scan, out, said)


def _command(text: str, part: list[Token], dialect: str) -> list[Token]:
    """The tokens after the first word of a statement whose words the tokenizer keeps as one
    string (MySQL ``RENAME TABLE a TO b``)."""
    inner = _expanded(text, part, 1, dialect) if len(part) == 2 else None
    return part[1:] if inner is None else inner


def _view_with_data(text: str, tokens: list[Token], dialect: str) -> exp.Create | None:
    """A view statement that ends ``WITH [NO] DATA``, read without those words."""
    if not tokens or tokens[0].token_type != TokenType.CREATE:
        return None
    whole = text[tokens[0].start : tokens[-1].end + 1]
    options = _VIEW_OPTIONS.match(whole)
    if _WITH_DATA.search(whole) is None and (options is None or not options.group(2)):
        return None
    if options is not None:
        whole = options.group(1) + whole[options.end() :]
    try:
        parsed = _parse(_WITH_DATA.sub("", whole), dialect)
    except (ParseError, TokenError):
        return None
    node = parsed[0] if len(parsed) == 1 else None
    if isinstance(node, exp.Create) and str(node.args.get("kind") or "").upper() == "VIEW":
        return node
    return None


_NOT_SEARCHED = ("GRANT", "DENY", "REVOKE")


def _pieces(tokens: list[Token]) -> list[tuple[str, list[Token]]]:
    """The table statements of a part: ("table", tokens) from each CREATE ... TABLE word and
    ("alter", tokens) from each ALTER TABLE word, outside parentheses, each up to the next; a
    table with no column list (``AS SELECT``) that is not the part's first statement is
    ("query", tokens). Nothing for a routine (its body may create a temp table) and for a
    permission statement (GRANT CREATE TABLE TO ...)."""
    if not tokens or tokens[0].text.upper() in _NOT_SEARCHED:
        return []
    if _opens_body(tokens) or _routine(tokens):
        return []
    marks: list[tuple[int, str]] = []
    depth = 0
    for k, tok in enumerate(tokens):
        if tok.token_type in (TokenType.L_PAREN, TokenType.L_BRACKET):
            depth += 1
        elif tok.token_type in (TokenType.R_PAREN, TokenType.R_BRACKET):
            depth = max(0, depth - 1)
        elif depth == 0 and tok.token_type in (TokenType.CREATE, TokenType.ALTER):
            words = []
            for nxt in tokens[k + 1 : k + 6]:
                if nxt.token_type in (TokenType.L_PAREN, TokenType.CREATE):
                    break  # CREATE SCHEMA s CREATE TABLE t: the second word begins the table
                words.append(nxt.text.upper())
            what = None
            if tok.token_type == TokenType.ALTER and table_word(tokens[k : k + 4]) is not None:
                what = "alter"
            elif k and tok.token_type == TokenType.CREATE and _made_by_query(tokens, k):
                what = "query"
            elif (
                tok.token_type == TokenType.CREATE
                and "TABLE" in words
                # sqlglot reads no table named function: such a statement is named
                and not {"AS", "ON", "FOR", "FUNCTION"} & set(words)
                # before TABLE the kind of another object; after it, a name
                and not {"VIEW", "TYPE"} & set(words[: words.index("TABLE")])
            ):
                what = "table"
            if what is not None:
                marks.append((k, what))
    if not marks:
        return []
    ends = [k for k, _ in marks[1:]] + [len(tokens)]
    return [(what, tokens[k:end]) for (k, what), end in zip(marks, ends, strict=True)]


def _made_by_query(tokens: list[Token], k: int) -> bool:
    """Whether ``CREATE TABLE <name> AS`` begins at ``k``, and the name is not temporary."""
    if k + 2 >= len(tokens) or word(tokens[k + 1]) != "TABLE":
        return False
    j = k + 2
    if tokens[j].token_type == TokenType.HASH:
        return False
    while j + 1 < len(tokens) and tokens[j + 1].token_type == TokenType.DOT:
        j += 2
    return j + 1 < len(tokens) and word(tokens[j + 1]) in ("AS", "WITH")


def _alter_piece(text: str, piece: list[Token], dialect: str) -> exp.Expr | None:
    """An ALTER TABLE found inside a part, read on its own: whole, or up to a word that begins
    the next statement or ends a block (the END of an IF block, an INSERT after it in a batch
    with no separator). Its own last words are never cut: a key with words sqlglot does not
    read stays unread, and is named."""
    depth = 0
    ends = [len(piece)]
    for k, tok in enumerate(piece):
        if tok.token_type in (TokenType.L_PAREN, TokenType.L_BRACKET):
            depth += 1
        elif tok.token_type in (TokenType.R_PAREN, TokenType.R_BRACKET):
            depth -= 1
        elif depth == 0 and k > 2 and tok.text.upper() in NEXT_STATEMENT:
            ends.append(k)
    for end in sorted(ends, reverse=True):
        try:
            one = _parse(text[piece[0].start : piece[end - 1].end + 1], dialect)
        except (ParseError, TokenError):
            continue
        if len(one) == 1 and isinstance(one[0], exp.Alter):
            return one[0]
    return None


_NAME_TOKENS = (TokenType.VAR, TokenType.IDENTIFIER)
_BEGINS_COLUMN = (*_NAME_TOKENS, TokenType.ANY)  # ``any`` begins no other item


def _begins_column(tok: Token, dialect: str) -> bool:
    """Whether a token may be the name that begins a column: a name, ``any``, or in DuckDB a
    word of ``_DUCKDB_NAMES``."""
    return tok.token_type in _BEGINS_COLUMN or (
        tok.token_type in _DUCKDB_NAMES and is_a(dialect, DuckDB)
    )


def _a_column(tok: Token, node: exp.Expr, dialect: str) -> bool:
    """Whether an item that begins with ``tok``, and that sqlglot reads as the column ``node``
    when it is cut, is a column. In PostgreSQL and DuckDB themselves a word of the language
    names a column too (``alter``, ``between``), but a word that begins an item of the table
    (``_TABLE_LEVEL``) and ``column``, which both engines refuse as a name. A word that begins
    such an item in another engine (``INDEX ix HASH (id)``) names a column only before a type
    sqlglot knows; ``_index_item`` then tells ``INDEX time HASH (id)`` from a column."""
    if _begins_column(tok, dialect):
        return True
    if type(Dialect.get_or_raise(dialect)) not in (Postgres, DuckDB):
        return False
    first = word(tok).split()[:1]
    if not first or not first[0][:1].isalpha() or first[0] in _TABLE_LEVEL | {"COLUMN"}:
        return False
    if not isinstance(node.this, exp.Identifier):
        return False
    kind = node.args.get("kind")
    known = isinstance(kind, exp.DataType) and kind.this != exp.DataType.Type.USERDEFINED
    return known or first[0] not in NOT_A_COLUMN


_INDEX_WORDS = frozenset({"INDEX", "KEY", "FULLTEXT", "SPATIAL"})
# the types of both engines whose parentheses hold numbers and no word
_TAKES_NO_WORD = (
    exp.DataType.TEXT_TYPES
    | exp.DataType.NUMERIC_TYPES
    | exp.DataType.TEMPORAL_TYPES
    | {exp.DataType.Type.BOOLEAN, exp.DataType.Type.UUID}
)
# the words of a column after which a list in parentheses stands
_BEFORE_A_LIST = frozenset({"CHECK", "REFERENCES", "DEFAULT", "COLLATE", "GENERATED", "USING"})


def _index_item(item: list[Token], node: exp.Expr, schema: exp.Expr, dialect: str) -> bool | None:
    """Whether an item of a column list that sqlglot reads as the column ``node`` is the index
    of another engine, in PostgreSQL and DuckDB themselves: ``INDEX date (id)``, ``KEY text
    (id)``, ``INDEX time HASH (id)``. Both engines refuse it, and take ``index`` and ``key``
    as the name of a column, so the list tells: it stands after the second word, or after one
    plain word more, and every item of it is the name of a column of the table, alone or
    ordered. After the second word such a list makes an index only when that word is a type
    that takes no word in its parentheses: a text, a number, a time, a truth value. A type
    that takes words (``key MAP(date, text)``, ``key geometry(Point)``) makes a column, as the
    engine reads it.

    None when the text does not tell the two apart, and the caller keeps the column and lists
    the table. So it is under a name sqlglot does not know (``INDEX ix (id)``, ``KEY k
    (c(10))``, and the type of an extension), whatever its list holds but numbers alone
    (``key vector(3)``), and after a type that takes no word when the list holds more than
    numbers and is no list of columns. And so it is for any item whose second word is ``KEY``
    before a list (``SHARD KEY (id)``, ``SORT KEY (id)``): no type has that name."""
    if type(Dialect.get_or_raise(dialect)) not in (Postgres, DuckDB) or len(item) < 4:
        return False
    if item[0].token_type == TokenType.IDENTIFIER:
        return False
    listed = item[2].token_type == TokenType.L_PAREN
    if word(item[0]) not in _INDEX_WORDS:
        return None if listed and word(item[1]) == "KEY" else False
    at = 2 if listed else 3
    if at == 3 and (item[2].token_type != TokenType.VAR or word(item[2]) in _BEFORE_A_LIST):
        return False
    if at >= len(item) or item[at].token_type != TokenType.L_PAREN:
        return False
    columns = {
        other.name.lower()
        for other in schema.expressions
        if isinstance(other, exp.ColumnDef | exp.Identifier) and other is not node
    }
    named = all(
        part
        and word(part[0]).lower() in columns
        and [word(tok) for tok in part[1:]] in ([], ["ASC"], ["DESC"])
        for part in _listed(item[at + 1 :])
    )
    kind = node.args.get("kind")
    of = kind.this if isinstance(kind, exp.DataType) else None
    if at == 3:
        return named
    if named and of in _TAKES_NO_WORD:
        return True
    if of != exp.DataType.Type.USERDEFINED and of not in _TAKES_NO_WORD:
        return False
    numbers = all(
        tok.token_type in (TokenType.NUMBER, TokenType.COMMA)
        for tok in item[at + 1 : closing(item, at)]
    )
    return False if numbers else None


def _kind(statement: exp.Create, obj: dict[str, Any]) -> dict[str, Any]:
    """``materialized_view`` and ``external`` are object types of their own."""
    properties = statement.args.get("properties")
    held = properties.expressions if isinstance(properties, exp.Properties) else []
    if any(isinstance(p, exp.MaterializedProperty) for p in held):
        obj["object_type"] = "materialized_view"
    elif any(isinstance(p, exp.ExternalProperty) for p in held):
        obj["object_type"] = "external"
    return obj


def _temporary(statement: exp.Create) -> bool:
    """A table or view of the session, not of the catalog: ``TEMP``, ``TEMPORARY``, Oracle's
    ``PRIVATE TEMPORARY``, T-SQL ``#name`` and ``##name``. Oracle's ``GLOBAL TEMPORARY`` table
    is a catalog object."""
    properties = statement.args.get("properties")
    held = properties.expressions if isinstance(properties, exp.Properties) else []
    for held_property in held:
        if (
            isinstance(held_property, exp.TemporaryProperty)
            and str(held_property.args.get("this") or "").upper() != "GLOBAL"
        ):
            return True
    target = statement.this.this if isinstance(statement.this, exp.Schema) else statement.this
    name = target.this if isinstance(target, exp.Table) else None
    return isinstance(name, exp.Identifier) and bool(
        name.args.get("temporary") or name.args.get("global_")
    )


_USER = r"(?:'[^']*'|`[^`]*`|\"[^\"]*\"|\w+(?:\(\))?)"
_HOST = r"(?:'[^']*'|`[^`]*`|\"[^\"]*\"|[\w.%-]+)"
# MySQL: CREATE [OR REPLACE] [ALGORITHM = a] [DEFINER = user] [SQL SECURITY s] VIEW
_VIEW_OPTIONS = re.compile(
    r"^(\s*CREATE\s+(?:OR\s+REPLACE\s+)?)"
    rf"((?:ALGORITHM\s*=\s*\w+\s+)?(?:DEFINER\s*=\s*{_USER}(?:\s*@\s*{_HOST})?\s+)?"
    r"(?:SQL\s+SECURITY\s+\w+\s+)?)(?=VIEW\b)",
    re.IGNORECASE,
)
_COMMENT_HEAD = re.compile(
    r"^\s*COMMENT\s+ON\s+(?:FOREIGN\s+)?(?:TABLE|COLUMN|VIEW|MATERIALIZED\s+VIEW)\b",
    re.IGNORECASE,
)
_WITH_DATA = re.compile(r"\s+WITH\s+(NO\s+)?DATA\s*$", re.IGNORECASE)
_FOREIGN = re.compile(r"^(\s*CREATE\s+)FOREIGN(\s+TABLE\b)", re.IGNORECASE)


def _create_table(sql: str, dialect: str) -> exp.Create | None:
    try:
        parsed = _parse(sql, dialect)
    except (ParseError, TokenError):
        return None
    node = parsed[0] if len(parsed) == 1 else None
    if (
        isinstance(node, exp.Create)
        and str(node.args.get("kind") or "").upper() == "TABLE"
        and isinstance(node.this, exp.Schema)
    ):
        return node
    return None


def _type_end(item: list[Token], dialect: str) -> int | None:
    """The index after the type of a column the item writes: the word after its name, with the
    parts joined by a dot and the parentheses that follow. None when the item is no column."""
    if len(item) < 2 or not _begins_column(item[0], dialect):
        return None
    if item[1].token_type not in (*_NAME_TOKENS, TokenType.ANY):
        return None  # a word of the language (Oracle SCOPE FOR (a) IS t): no type
    quoted = item[0].token_type == TokenType.IDENTIFIER
    if not quoted and word(item[0]) in NOT_A_COLUMN | {"EXCLUDE", "LIKE"}:
        return None
    k = 2
    while k + 1 < len(item) and item[k].token_type == TokenType.DOT:
        k += 2
    if k < len(item) and item[k].token_type == TokenType.L_PAREN:
        k = closing(item, k) + 1
    return min(k, len(item))


def _unknown_type(
    text: str, item: list[Token], head: str, dialect: str
) -> tuple[str, str, bool] | None:
    """A column whose type sqlglot does not know (MySQL ``POINT``): the column with another type
    in its place, the type as the file writes it, and whether words after it were cut. A type is
    no reason to lose a column."""
    after = _type_end(item, dialect)
    if after is None:
        return None
    name = text[item[0].start : item[0].end + 1]
    for end in range(len(item), after - 1, -1):
        rest = text[item[after].start : item[end - 1].end + 1] if end > after else ""
        # NOT NULL of the column itself, not of a check in parentheses
        depth, words = 0, []
        for tok in item[end:]:
            if tok.token_type in (TokenType.L_PAREN, TokenType.R_PAREN):
                depth += 1 if tok.token_type == TokenType.L_PAREN else -1
            words.append("" if depth else word(tok))
        kept = " NOT NULL" if ("NOT", "NULL") in pairwise(words) else ""
        column = f"{name} INT {rest}{kept}"
        node = _create_table(f"{head}({column})", dialect)
        if node is not None and len(node.this.expressions) == 1:
            return column, _source(text, item[1:after]), end < len(item)
    return None


def _by_items(
    text: str, tokens: list[Token], dialect: str, enforced: bool, memo: dict[str, str | None]
) -> tuple[dict[str, Any], list[str], list[str], exp.Create] | None:
    """A table sqlglot does not read whole, read as far as it reads. ``tokens`` begin at the
    CREATE word. First the statement without what follows its column list (a T-SQL
    ``TEXTIMAGE_ON``, the END of an IF block). Then item by item: an item that does not read
    is cut from its end until it does, so a column keeps its name and type and loses the
    words sqlglot does not know (``ROWGUIDCOL``, ``SPARSE``, ``MASKED WITH (...)``); NOT NULL
    among the words cut is kept. A column whose type sqlglot does not know keeps the type the
    file writes. Returns the object, the columns whose type text is sqlglot's,
    what was cut (``<table>.<column>``, or ``<table>`` for a table-level item), and the
    statement as it was read.

    The first step (the statement without its tail) is a shortcut: reading item by item gives
    the same object for such a table, more slowly, so the step changes no result."""
    opening = next((k for k, t in enumerate(tokens) if t.token_type == TokenType.L_PAREN), None)
    if opening is None:
        return None
    depth, closing = 0, None
    for k in range(opening, len(tokens)):
        kind = tokens[k].token_type
        if kind in (TokenType.L_PAREN, TokenType.L_BRACKET):
            depth += 1
        elif kind in (TokenType.R_PAREN, TokenType.R_BRACKET):
            depth -= 1
            if depth == 0:
                closing = k
                break
    if closing is None:
        return None
    own = tokens[: closing + 1]
    fallback: list[str] = []
    whole = text[own[0].start : own[-1].end + 1]
    foreign = _FOREIGN.match(whole) is not None
    statement = _create_table(_FOREIGN.sub(r"\1       \2", whole), dialect)
    if statement is not None:
        declared = declared_types(text, statement, own, dialect, memo)
        obj = _table(statement, enforced, declared, fallback, dialect, _items(own))
        obj = _kind(statement, obj)
        if foreign:
            obj["object_type"] = "external"
        return obj, fallback, [], statement
    head = _FOREIGN.sub(r"\1       \2", text[own[0].start : own[opening].start])
    family = type(Dialect.get_or_raise(dialect))
    exact = family in (Postgres, DuckDB)
    kept: list[str] = []
    whole_items: list[list[Token]] = []  # the items kept, with every word the file gives them
    cut_at: list[int] = []
    unknown: dict[int, str] = {}  # the types sqlglot does not know, by the place of the column
    dropped = 0
    for item in _items(own):
        if not item:
            continue
        full = text[item[0].start : item[-1].end + 1]
        if _create_table(f"{head}({full})", dialect) is not None:
            kept.append(full)
            whole_items.append(item)
            continue
        level = [0]
        for tok in item:
            kind = tok.token_type
            if kind in (TokenType.L_PAREN, TokenType.L_BRACKET):
                level.append(level[-1] + 1)
            elif kind in (TokenType.R_PAREN, TokenType.R_BRACKET):
                level.append(level[-1] - 1)
            else:
                level.append(level[-1])
        found = None
        for end in range(len(item) - 1, 1, -1):
            if level[end] != 0:
                continue
            prefix = text[item[0].start : item[end - 1].end + 1]
            node = _create_table(f"{head}({prefix})", dialect)
            if node is None or len(node.this.expressions) != 1:
                continue
            column = isinstance(node.this.expressions[0], exp.ColumnDef)
            if column and not _a_column(item[0], node.this.expressions[0], dialect):
                # INDEX ix CLUSTERED COLUMNSTORE, PERIOD FOR ...: a table-level item, not a column
                continue
            doubtful = column and exact and _word_where_a_type_stands(item, family)
            if (
                doubtful
                and not _names_a_type(item, family)
                and not _reads_as_written(f"{head}({prefix})", dialect)
            ):
                # INVERTED INDEX ix (c): cut to two words it would read as a column of the
                # type ``index``, which the whole item is not
                continue
            if column:
                rest = [
                    t.text.upper() for k, t in enumerate(item[end:], start=end) if level[k] == 0
                ]
                if ("NOT", "NULL") in pairwise(rest):
                    prefix += " NOT NULL"
            found = prefix
            break
        other = _unknown_type(text, item, head, dialect) if found is None else None
        if other is not None:
            found, unknown[len(kept)], partly = other
            if not partly:
                kept.append(found)
                whole_items.append(item)
                continue
        if found is None:
            dropped += 1
        else:
            cut_at.append(len(kept))
            kept.append(found)
            whole_items.append(item)
    if not kept:
        return None
    built = f"{head}(\n" + ",\n".join(kept) + "\n)"
    statement = _create_table(built, dialect)
    if statement is None:
        return None
    declared = declared_types(built, statement, _tokens(built, dialect), dialect, memo)
    for position, kind_text in unknown.items():
        own_type = exp.DataType(this=exp.DataType.Type.USERDEFINED, kind=kind_text)
        statement.this.expressions[position].set("kind", own_type)
        declared[position] = kind_text
    obj = _kind(statement, _table(statement, enforced, declared, fallback, dialect, whole_items))
    if foreign:
        obj["object_type"] = "external"
    cut = []
    for position in cut_at:
        node = statement.this.expressions[position]
        named = isinstance(node, exp.ColumnDef)
        if named and (
            _no_column(node, dialect)
            or _index_item(whole_items[position], node, statement.this, dialect) is True
        ):
            # an inline index or supplemental logging cut to read: no column is listed, the
            # table is, as for any table-level item cut
            named = False
        cut.append(f"{obj['name']}.{_name(node.this)}" if named else obj["name"])
    cut += [obj["name"]] * dropped
    return obj, fallback, sorted(set(cut)), statement


def _table_statement(tokens: list[Token]) -> Token | None:
    """The first word of a statement that begins as CREATE ... TABLE or CREATE ... VIEW, else
    None: ``TABLE`` or ``VIEW`` among its first six words, before any parenthesis and not
    after ``ON`` or ``AS``, nor after the kind of another object, whose name it is then."""
    words: list[str] = []
    for tok in tokens[:6]:
        if tok.token_type == TokenType.L_PAREN:
            break
        words.append(tok.text.upper())
    if not words or words[0] != "CREATE":
        return None
    # CREATE STREAM s ON TABLE t and CREATE TYPE t AS TABLE make no table
    if any(
        word in ("TABLE", "VIEW")
        and not {"ON", "AS", "FOR", "INDEX", "SEQUENCE"} & set(words[1 : k + 1])
        for k, word in enumerate(words[1:])
    ):
        return tokens[0]
    return None


def _items(tokens: list[Token]) -> list[list[Token]]:
    """The comma-separated items of the first parenthesised list of a statement: the column
    list of a CREATE TABLE. Commas inside parentheses, brackets or type angle brackets do not
    split."""
    start = next((k for k, tok in enumerate(tokens) if tok.token_type == TokenType.L_PAREN), None)
    return [] if start is None else _listed(tokens[start + 1 :])


def _listed(tokens: list[Token]) -> list[list[Token]]:
    """The comma-separated items of the list that begins with ``tokens``, up to the parenthesis
    that closes it or the last token. An empty item at the end is none."""
    items: list[list[Token]] = [[]]
    depth = angle = 0
    for tok in tokens:
        kind = tok.token_type
        if kind in (TokenType.L_PAREN, TokenType.L_BRACKET, TokenType.L_BRACE):
            depth += 1
        elif kind in (TokenType.R_PAREN, TokenType.R_BRACKET, TokenType.R_BRACE):
            if depth == 0:
                return items if items[-1] or len(items) == 1 else items[:-1]
            depth -= 1
        elif tok.text == "<" and depth == 0 and items[-1]:
            if angle or items[-1][-1].text.upper() in ("ARRAY", "STRUCT", "MAP", "RANGE"):
                angle += 1
        elif tok.text in (">", ">>") and angle:
            angle = max(0, angle - len(tok.text))
        elif kind == TokenType.COMMA and depth == 0 and angle == 0:
            items.append([])
            continue
        items[-1].append(tok)
    return items if items[-1] or len(items) == 1 else items[:-1]


# what ends the list of a SELECT outside parentheses
_AFTER_SELECTED = (
    *(TokenType.FROM, TokenType.GROUP_BY, TokenType.WINDOW, TokenType.ORDER_BY, TokenType.LIMIT),
    *(TokenType.UNION, TokenType.EXCEPT, TokenType.INTERSECT),
)


def _ends_selected(tokens: list[Token], first: int, k: int) -> bool:
    """Whether the token at ``k`` ends the list of a SELECT that begins at ``first``."""
    kind = tokens[k].token_type
    if kind not in _AFTER_SELECTED or tokens[k - 1].token_type == TokenType.DOT:
        return False  # t.limit
    if word(tokens[k - 1]) in ("DISTINCT", "AS"):
        return False  # a IS DISTINCT FROM b; a AS limit
    if kind == TokenType.FROM:
        return True  # also after a comma: BigQuery takes ``a, FROM t``
    # beside a comma it is a name: ``a, window``, ``a window, b``
    beside = [tokens[k - 1], *tokens[k + 1 : k + 2]]
    return k > first and all(t.token_type != TokenType.COMMA for t in beside)


def _selected(tokens: list[Token]) -> int | None:
    """How many items the first SELECT of a view's query lists, counted by the commas outside
    parentheses; None when the query begins with another word (``FROM t``, ``VALUES``)."""
    k = next((k for k, tok in enumerate(tokens) if word(tok) == "VIEW"), len(tokens))
    depth = 0
    while k < len(tokens) and (depth or word(tokens[k]) != "AS"):
        depth += (tokens[k].token_type in OPEN) - (tokens[k].token_type in CLOSE)
        k += 1
    k += 1
    while k < len(tokens) and tokens[k].token_type == TokenType.L_PAREN:
        k += 1
    if k < len(tokens) and tokens[k].token_type == TokenType.WITH:
        while k < len(tokens) and (depth or tokens[k].token_type != TokenType.SELECT):
            depth += (tokens[k].token_type in OPEN) - (tokens[k].token_type in CLOSE)
            k += 1
    if k >= len(tokens) or tokens[k].token_type != TokenType.SELECT:
        return None
    k += 1
    end = k
    while end < len(tokens) and (depth or not _ends_selected(tokens, k, end)):
        depth += (tokens[end].token_type in OPEN) - (tokens[end].token_type in CLOSE)
        if depth < 0:
            break
        end += 1
    return len(_listed(tokens[k:end]))


_QUOTED = (TokenType.STRING, TokenType.NATIONAL_STRING, TokenType.RAW_STRING, TokenType.IDENTIFIER)


def _source(text: str, tokens: list[Token], brackets: bool = False) -> str:
    """The text of ``tokens`` as the file writes it, case kept: one space where the file has
    whitespace or a comment between two tokens, nothing where they touch. Whitespace inside a
    string or a quoted name is kept. A name in square brackets (T-SQL, SQLite) loses its
    brackets unless ``brackets``; double quotes stay."""
    out = []
    for k, tok in enumerate(tokens):
        piece = text[tok.start : tok.end + 1]
        bracketed = len(piece) > 2 and piece[0] == "[" and piece[-1] == "]"
        if bracketed and not brackets:
            piece = piece[1:-1]
        if k and tokens[k - 1].end + 1 != tok.start:
            out.append(" ")
        out.append(piece if tok.token_type in _QUOTED or bracketed else " ".join(piece.split()))
    return "".join(out)


_FIRST_WORD = re.compile(r"\s*([A-Za-z_]\w*)")


def _begins_with_the_name_of_a_type(written: str, dialect: str) -> bool:
    """Whether ``written``, what stands after the name of a column, begins with a word of the
    language that names a type there (``_names_a_type``)."""
    family = type(Dialect.get_or_raise(dialect))
    first = _FIRST_WORD.match(written)
    if family not in (Postgres, DuckDB) or first is None:
        return False
    if first.group(1).upper() not in family.tokenizer_class.KEYWORDS:
        return False
    try:
        return _names_a_type(sqlglot.tokenize(f"c {written}", read=dialect), family)
    except TokenError:
        return False


def _as_a_column(written: str, dialect: str) -> exp.Expr | None:
    """What sqlglot makes of ``written`` as the whole definition of one column after its name,
    with ``bit varying`` and a name of DuckDB (``STRUCT(map INT)``) read as a statement reads
    them (``_parse``). Raises as ``_parse``."""
    sql = f"CREATE TABLE t (c {written})"
    names = is_a(dialect, DuckDB) and _MAY_BE_DUCKDB_NAMES.search(written) is not None
    if not names and _TYPE_WORDS.search(written) is None:
        try:
            with _sqlglot_reads():
                made = sqlglot.parse_one(sql, read=dialect)
        except ParseError:
            # a type named by a word of the language (``cube``) reads as a statement reads it
            if not _begins_with_the_name_of_a_type(written, dialect):
                raise
        else:
            # ``autoincrement``, ``format UNIQUE``: read with no type, as a statement is not
            if not (_no_type([made]) and _begins_with_the_name_of_a_type(written, dialect)):
                return _as_held(made, dialect)
    return next(iter(_parse(sql, dialect)), None)


def _reads_as(candidate: str, kind: exp.DataType, dialect: str) -> bool:
    """Whether ``candidate`` is a type, and that type, where it stood: as the whole definition
    of one column after its name. A user-defined type reads there and nowhere else."""
    try:
        made = _as_a_column(candidate, dialect)
    except (ParseError, TokenError):
        return False
    schema = made.this if isinstance(made, exp.Create) else None
    if not isinstance(schema, exp.Schema) or len(schema.expressions) != 1:
        return False
    column = schema.expressions[0]
    return (
        isinstance(column, exp.ColumnDef)
        and column.args.get("kind") == kind
        and not column.args.get("constraints")
    )


def _declared(
    text: str,
    tokens: list[Token],
    kind: exp.DataType,
    dialect: str,
    memo: dict[str, str | None],
) -> str | None:
    """The type as the file writes it: the longest run of ``tokens`` (those after the column
    name) that sqlglot reads, as a column's type, to the type the statement gave. None when no
    run does. The same text after a column name gives the same answer within one file (one
    dialect), so ``memo`` keeps it for the call."""
    key = _source(text, tokens, brackets=True)
    if key not in memo:
        # a type never ends inside an open parenthesis or bracket: try only the other ends
        ends, depth = [], 0
        for position, tok in enumerate(tokens, start=1):
            if depth == 0 and tok.token_type == TokenType.CONSTRAINT:
                # a named constraint follows: the type ended before it
                break
            if tok.token_type in (TokenType.L_PAREN, TokenType.L_BRACKET):
                depth += 1
            elif tok.token_type in (TokenType.R_PAREN, TokenType.R_BRACKET):
                depth -= 1
            if depth == 0:
                ends.append(position)
        found = None
        for end in reversed(ends):
            if _reads_as(_source(text, tokens[:end], brackets=True), kind, dialect):
                found = _source(text, tokens[:end])
                break
        memo[key] = found
    return memo[key]


def declared_types(
    text: str,
    statement: exp.Create,
    tokens: list[Token],
    dialect: str,
    memo: dict[str, str | None] | None = None,
) -> dict[int, str]:
    """For a CREATE TABLE with a column list: the position of each column in that list, to the
    type text the file writes. A column is paired with its tokens by position, so two tables
    of one name never share types. Empty when the items of the list do not match the parse."""
    schema = statement.this
    items = _items(tokens)
    if not isinstance(schema, exp.Schema) or len(items) != len(schema.expressions):
        return {}
    out: dict[int, str] = {}
    memo = {} if memo is None else memo
    for position, (node, item) in enumerate(zip(schema.expressions, items, strict=True)):
        kind = node.args.get("kind") if isinstance(node, exp.ColumnDef) else None
        if isinstance(kind, exp.DataType) and len(item) > 1:
            found = _declared(text, item[1:], kind, dialect, memo)
            if found is not None:
                out[position] = found
    return out


_ELEMENT = [
    re.compile(r"^ARRAY\s*<(.*)>$", re.IGNORECASE | re.DOTALL),
    re.compile(r"^ARRAY\s*\((.*)\)$", re.IGNORECASE | re.DOTALL),
    re.compile(r"^(.*)\[[^\[\]]*\]$", re.DOTALL),
    re.compile(r"^(.*)\sARRAY$", re.IGNORECASE | re.DOTALL),
    re.compile(r"^(.*)\sARRAY\s*\[[^\[\]]*\]$", re.IGNORECASE | re.DOTALL),
]


def _element(declared: str, element: exp.Expression, dialect: str) -> str | None:
    """The element of an array type as the file writes it: ``ARRAY<x>``, ``ARRAY(x)``, ``x[]``,
    ``x[3]``, ``x ARRAY``. Kept only when sqlglot reads it to the element type the statement
    gave; None otherwise."""
    for form in _ELEMENT:
        match = form.match(declared)
        if match and isinstance(element, exp.DataType):
            inner = match.group(1).strip()
            if inner and _reads_as(inner, element, dialect):
                return inner
    return None


def _is_list(kind: exp.Expression) -> bool:
    return (
        isinstance(kind, exp.DataType)
        and kind.is_type(exp.DataType.Type.ARRAY)
        and bool(kind.expressions)
    )


def _type(
    kind: exp.DataType | None, declared: str | None, dialect: str = ""
) -> tuple[str, str, bool, bool]:
    """Type text, type class, whether the column repeats, and whether the text is the file's.
    The text is the declared one when the file gives it; an array keeps its element's text.
    The class is the one sqlglot's reading has in this dialect; the class of the text decides
    only when sqlglot's type has none (T-SQL ``timestamp`` is a row version, not a time)."""
    if kind is None:
        return declared or "UNKNOWN", type_class(declared or "UNKNOWN"), False, True
    repeated = kind.is_type(exp.DataType.Type.ARRAY) and bool(kind.expressions)
    parsed = kind.expressions[0] if repeated else kind
    text = _element(declared, parsed, dialect) if repeated and declared is not None else declared
    # PostgreSQL keeps no count of dimensions: its catalog holds INT[][] as a list of INT (D-040)
    while repeated and dialect == "postgres" and _is_list(parsed):
        parsed = parsed.expressions[0]
        text = _element(text, parsed, dialect) if text else None
    found = bool(text)
    if not text:
        text = parsed.sql()
    cls = type_class(text)
    if isinstance(parsed, exp.DataType) and isinstance(parsed.this, exp.DataType.Type):
        read = type_class(parsed.this.value)
        cls = read if read != "other" else cls
    return text, cls, repeated, found


# --- types the files create ------------------------------------------------------------------

# the words between CREATE and TYPE or DOMAIN
_TYPE_HEAD = frozenset({"OR", "REPLACE", "ALTER", "EDITIONABLE", "NONEDITIONABLE"})
# the words that end the base type of an alias or a domain: a constraint, a collation, a default
_BASE_ENDS = NEXT_STATEMENT | {"NULL", "NOT", "COLLATE", "DEFAULT", "CONSTRAINT", "CHECK"}
# PostgreSQL: the types of pg_catalog (base, range and multirange) and the words of its grammar
# that name one. pg_catalog is searched first, so such a name, written without its schema, is
# the built-in type whatever type of that name the files create. A test compares both lists
# with a PostgreSQL server.
POSTGRES_TYPES = frozenset(
    {
        *("aclitem", "bit", "bool", "box", "bpchar", "bytea", "char", "cid", "cidr", "circle"),
        *("date", "datemultirange", "daterange", "float4", "float8", "gtsvector", "inet"),
        *("int2", "int4", "int4multirange", "int4range", "int8", "int8multirange", "int8range"),
        *("interval", "json", "jsonb", "jsonpath", "line", "lseg", "macaddr", "macaddr8"),
        *("money", "name", "numeric", "nummultirange", "numrange", "oid", "path"),
        *("pg_brin_bloom_summary", "pg_brin_minmax_multi_summary", "pg_dependencies"),
        *("pg_lsn", "pg_mcv_list", "pg_ndistinct", "pg_node_tree", "pg_snapshot", "point"),
        *("polygon", "refcursor", "regclass", "regcollation", "regconfig", "regdictionary"),
        *("regnamespace", "regoper", "regoperator", "regproc", "regprocedure", "regrole"),
        *("regtype", "text", "tid", "time", "timestamp", "timestamptz", "timetz"),
        *("tsmultirange", "tsquery", "tsrange", "tstzmultirange", "tstzrange", "tsvector"),
        *("txid_snapshot", "uuid", "varbit", "varchar", "xid", "xid8", "xml"),
    }
)
POSTGRES_TYPE_WORDS = frozenset(
    {
        *("bigint", "boolean", "character", "dec", "decimal", "float", "int", "integer"),
        *("nchar", "real", "smallint"),
    }
)
# PostgreSQL: a type written with the schema pg_catalog (``pg_catalog.int4``,
# ``"pg_catalog"."timestamptz"(3)``): the name, and the modifiers. The schema is pg_catalog
# unquoted in any case, or quoted as is; the name is one of POSTGRES_TYPES, unquoted in any case
# or quoted as is. A word of the grammar (``integer``) names no type of pg_catalog.
_CATALOG_TYPE = re.compile(
    r'(?:(?i:pg_catalog)|"pg_catalog")\s*\.\s*("[^"]+"|[^\W\d][\w$]*)(\s*\(.*\))?',
    re.DOTALL,
)
# the base an enum has in ``created_types``: its labels are text, as the live engine's ENUM is
ENUM = "\0enum"
_NAME_PART = r'"(?:[^"]|"")+"|`[^`]+`|[^\W\d][\w$#@]*'
_TYPE_NAME = re.compile(rf"(?:{_NAME_PART})(?:\s*\.\s*(?:{_NAME_PART}))*")


def created_types(text: str, tokens: list[Token], dialect: str) -> dict[str, str | None]:
    """The types a statement creates, by name (the last part, any case): the text of the base
    type of an alias or a domain, as the file writes it, ``ENUM`` for an enum (``AS ENUM``), or
    None for any other type (a composite, an object type, a collection, a range, a base type).
    Read from the words:
    ``CREATE [OR REPLACE] TYPE <name> FROM <base>`` (T-SQL), ``CREATE TYPE <name> AS <base>``
    (DuckDB, but ``AS ENUM``), ``CREATE DOMAIN <name> [AS] <base>`` (PostgreSQL). The base ends
    at a constraint, a collation or a default; ``CREATE TYPE BODY`` creates no type."""
    tokens = single(tokens)
    out: dict[str, str | None] = {}
    depth = 0
    for k, tok in enumerate(tokens):
        depth += (tok.token_type in OPEN) - (tok.token_type in CLOSE)
        if depth or tok.token_type != TokenType.CREATE:
            continue
        j = k + 1
        while j < len(tokens) and word(tokens[j]) in _TYPE_HEAD:
            j += 1
        if j >= len(tokens) or word(tokens[j]) not in ("TYPE", "DOMAIN"):
            continue
        domain = word(tokens[j]) == "DOMAIN"
        j += 1
        if [word(t) for t in tokens[j : j + 3]] == ["IF", "NOT", "EXISTS"]:
            j += 3
        if j >= len(tokens) or word(tokens[j]) == "BODY":
            continue
        name = tokens[j]
        j += 1
        while j + 1 < len(tokens) and tokens[j].token_type == TokenType.DOT:
            name, j = tokens[j + 1], j + 2
        rest = tokens[j:]
        head = word(rest[0]) if rest else ""
        if domain:
            base = rest[1:] if head == "AS" else rest
        elif (head == "FROM" and is_a(dialect, TSQL)) or (
            head == "AS" and is_a(dialect, DuckDB) and len(rest) > 1 and word(rest[1]) != "ENUM"
        ):
            base = rest[1:]
        elif head == "AS" and len(rest) > 1 and word(rest[1]) == "ENUM":
            out[name.text.casefold()] = ENUM
            continue
        else:
            base = []
        end, level = 0, 0
        while end < len(base):
            level += (base[end].token_type in OPEN) - (base[end].token_type in CLOSE)
            if level <= 0 and end and word(base[end]) in _BASE_ENDS:
                break
            end += 1
        out[name.text.casefold()] = _source(text, base[:end], brackets=True) or None
    return out


def _type_name(text: str) -> tuple[str, str, bool] | None:
    """A type text that is a name alone, with or without its schema: (the schema part, the
    last part without quotes, whether that part is quoted). None for anything else: a length,
    an array, two words."""
    if not _TYPE_NAME.fullmatch(text):
        return None
    parts = re.findall(_NAME_PART, text)
    last = parts[-1]
    quoted = last[0] in '"`'
    schema = ".".join(p.strip('"`') for p in parts[:-1])
    return schema, last[1:-1].replace('""', '"') if quoted else last, quoted


class _Made:
    """The types the files of a snapshot create, and the class a column of one has: the class
    of the base type for an alias or a domain, ``text`` for an enum (the class the live engine's
    ENUM has), ``other`` for any other type. A type made from
    another one the files create takes its class."""

    def __init__(self, made: dict[str, str | None], dialect: str) -> None:
        self.made, self.dialect = made, dialect
        self.classes: dict[str, str] = {}
        self.known: dict[str, bool] = {}

    def created(self, text: str) -> str | None:
        """The key of the created type a type text names; None when it names none. In
        PostgreSQL a built-in type of that name wins unless the text writes another schema."""
        found = _type_name(text)
        if found is None:
            return None
        schema, name, quoted = found
        if is_a(self.dialect, Postgres):
            if schema.lower() == "pg_catalog":
                return None
            built_in = name in POSTGRES_TYPES if quoted else name.lower() in POSTGRES_TYPES
            if not schema and (built_in or (not quoted and name.lower() in POSTGRES_TYPE_WORDS)):
                return None
        key = name.casefold()
        return key if key in self.made else None

    def built_in(self, text: str) -> str | None:
        """The type text without its schema when it names a built-in type with the dialect's
        catalog schema (PostgreSQL ``pg_catalog.money`` is ``money``); None otherwise. Only
        PostgreSQL: DuckDB, T-SQL and the other dialects keep sqlglot's reading."""
        if not is_a(self.dialect, Postgres):
            return None
        match = _CATALOG_TYPE.fullmatch(text.strip())
        if match is None:
            return None
        name, modifiers = match.group(1), match.group(2) or ""
        plain = name[1:-1] if name.startswith('"') else name.lower()
        if plain not in POSTGRES_TYPES:
            return None
        # the word char of the grammar is bpchar; pg_catalog.char is the one-byte type "char"
        return ('"char"' if plain == "char" else plain) + modifiers

    def class_of(self, text: str, seen: frozenset[str] = frozenset()) -> str | None:
        """The class of a column whose type text names a created type; None when it names none."""
        key = self.created(text)
        if key is None:
            return None
        if key not in self.classes:
            base = self.made[key]
            if base == ENUM:
                self.classes[key] = "text"
            elif base is None or key in seen:
                self.classes[key] = "other"
            else:
                within = self.class_of(base, seen | {key})
                self.classes[key] = within if within is not None else self._read(base)[0]
        return self.classes[key]

    def _read(self, text: str) -> tuple[str, bool]:
        """The class sqlglot's reading of a type text has, and whether sqlglot reads it as a type
        it does not know. A built-in type written with the catalog schema is read without it."""
        text = self.built_in(text) or text
        try:
            made = _as_a_column(text, self.dialect)
        except (ParseError, TokenError):
            return "other", False
        schema = made.this if isinstance(made, exp.Create) else None
        column = schema.expressions[0] if isinstance(schema, exp.Schema) else None
        kind = column.args.get("kind") if isinstance(column, exp.ColumnDef) else None
        if not isinstance(kind, exp.DataType):
            return type_class(text), False
        _, cls, repeated, _ = _type(kind, text, self.dialect)
        return ("array" if repeated else cls), kind.this == exp.DataType.Type.USERDEFINED

    def unknown(self, text: str) -> bool:
        """Whether sqlglot reads a type text as a type it does not know."""
        if text not in self.known:
            self.known[text] = self._read(text)[1]
        return self.known[text]

    def apply(self, objects: list[dict[str, Any]]) -> list[str]:
        """Give each column of a created type its class; ``type`` stays the file's text. The
        columns (``<table>.<column>``) of class ``other`` whose type no file creates and
        sqlglot does not know."""
        unknown: list[str] = []
        for obj in objects:
            for column in obj.get("fields") or []:
                text = column.get("type") or "UNKNOWN"
                if text == "UNKNOWN":
                    continue
                cls = self.class_of(text)
                if cls is not None:
                    column["type_class"] = cls
                    continue
                if self.built_in(text) is not None:
                    column["type_class"] = self._read(text)[0]
                if column.get("type_class") == "other" and self.unknown(text):
                    unknown.append(f"{obj['name']}.{column['name']}")
        return unknown


def _description(node: exp.Expr | None) -> str | None:
    """A comment or description carried by a column constraint or a table property."""
    if isinstance(node, exp.CommentColumnConstraint | exp.SchemaCommentProperty):
        return node.this.name if node.this is not None else None
    if isinstance(node, exp.Properties):
        for prop in node.expressions:
            found = _description(prop)
            if found:
                return found
    if isinstance(node, exp.Property) and node.name.lower() == "description":
        value = node.args.get("value")
        return value.name if value is not None else None
    return None


def _table_description(create: exp.Create) -> str | None:
    props = create.args.get("properties")
    return _description(props) if isinstance(props, exp.Properties) else None


def _no_column(node: exp.ColumnDef, dialect: str) -> bool:
    """An item of a column list that sqlglot reads as a column and that is none: T-SQL
    ``INDEX ix (a)`` (INDEX is a reserved word there, so a column of that name is written
    ``[INDEX]``), and Oracle ``SUPPLEMENTAL LOG ...``."""
    name = node.this
    if not isinstance(name, exp.Identifier) or name.args.get("quoted"):
        return False
    family = Dialect.get_or_raise(dialect) if dialect else None
    if isinstance(family, TSQL):
        return name.name.upper() == "INDEX"
    if isinstance(family, Oracle):
        kind = node.args.get("kind")
        return (
            name.name.upper() == "SUPPLEMENTAL"
            and kind is not None
            and kind.sql().upper().startswith("LOG")
        )
    return False


@dataclass
class _Key:
    """A key one item declares. ``columns`` is None when a part of it is an expression."""

    kind: str
    columns: list[str] | None
    name: str | None = None
    references: dict[str, Any] | None = None
    partly: bool = False  # on the first characters of a column


def _held_key(table: str, key: _Key, enforced: bool, said: Constraint, dialect: str) -> Any:
    """A key as the snapshot holds it: enforced when the engine enforces keys and the words of
    the key do not say that a row may have escaped the check (D-028)."""
    columns = key.columns or []
    item: dict[str, Any] = {
        "constraint_type": key.kind,
        "name": key.name or f"{key.kind}_{table}_{'_'.join(columns)}",
        "fields": columns,
    }
    if key.references is not None:
        item["references"] = key.references
    item["enforced"] = enforced and not said.off
    if said.loose and is_a(dialect, Oracle):
        item["_loose"] = True
    return item


def _table(
    create: exp.Create,
    enforced: bool,
    declared: dict[int, str],
    fallback: list[str],
    dialect: str,
    items: list[list[Token]],
) -> dict[str, Any]:
    """A table object. ``declared`` gives the type text the file writes by column position; a
    column without one keeps sqlglot's spelling and its name goes to ``fallback``. ``items`` are
    the tokens of each item, with the words that say whether a key is checked. ``_partly`` marks
    a table that lost a key, or holds one on the first characters of a column."""
    schema = create.this
    name = _name(schema)
    fields: list[dict[str, Any]] = []
    keys: list[dict[str, Any]] = []
    partly = False
    paired = len(items) == len(schema.expressions)

    for position, node in enumerate(schema.expressions):
        said = constraints(items[position])[0] if paired else []
        if isinstance(node, exp.ColumnDef) and _no_column(node, dialect):
            # an inline index, or supplemental logging: sqlglot reads it as a column
            index = inline_unique(items[position], dialect) if paired else None
            if index is not None:
                key = _Key("unique", index[1], index[0])
                keys.append(_held_key(name, key, enforced, Constraint("unique"), dialect))
            continue
        if isinstance(node, exp.ColumnDef) and paired:
            index_item = _index_item(items[position], node, schema, dialect)
            # the index of another engine is no column; an item that may be one is held as
            # the column sqlglot reads. Either way the table is listed
            partly = partly or index_item is not False
            if index_item:
                continue
        if isinstance(node, exp.ColumnDef) and isinstance(node.this, exp.Identifier):
            column, found, declared_keys = _column(node, declared.get(position), dialect, said)
            if not found:
                fallback.append(f"{name}.{node.name}")
            for key, state in declared_keys:
                if key.kind == "foreign_key" and is_a(dialect, MySQL):
                    # MySQL before 9.0 reads REFERENCES on a column and makes no key of it
                    state.off = True
                keys.append(_held_key(name, key, enforced, state, dialect))
            fields.append(column)
            continue
        if isinstance(node, exp.Identifier):
            # SQLite: a column without a type
            fields.append(
                {"name": node.name, "type": "UNKNOWN", "type_class": "other", "nullable": True}
            )
            continue
        found_keys = _keys(node)
        for key in found_keys:
            state = next((c for c in said if c.kind == key.kind), Constraint(key.kind))
            partly = partly or key.partly or key.columns is None
            if key.columns is not None:
                keys.append(_held_key(name, key, enforced, state, dialect))
        # a key sqlglot read as something else
        partly = partly or (not found_keys and bool(said) and said[0].kind in KEY_KINDS)
        # an item sqlglot read as none of the things a column list holds, or a column whose
        # name it read as a value (``true int``)
        partly = partly or (not found_keys and not isinstance(node, _TABLE_ITEMS))
    obj: dict[str, Any] = {"name": name, "object_type": "table", "fields": fields}
    if _table_description(create):
        obj["description"] = _table_description(create)
    if keys:
        obj["constraints"] = keys
    if partly:
        obj["_partly"] = True
    return obj


# what sqlglot reads in a column list that is no column; anything else is said
_TABLE_ITEMS = (
    exp.PrimaryKey,
    exp.ForeignKey,
    exp.Constraint,
    exp.UniqueColumnConstraint,
    exp.CheckColumnConstraint,
    exp.IndexColumnConstraint,
    exp.ExcludeColumnConstraint,
    exp.LikeProperty,
    exp.PeriodForSystemTimeConstraint,
    exp.ProjectionDef,
)


def _column(
    node: exp.ColumnDef, declared: str | None, dialect: str, said: list[Constraint]
) -> tuple[dict[str, Any], bool, list[tuple[_Key, Constraint]]]:
    """A column, whether its type text is the file's, and the keys written on it. ``said`` are
    the constraints the words of the item declare, in order."""
    type_text, type_cls, repeated, found = _type(node.args.get("kind"), declared, dialect)
    nullable = True
    described: str | None = None
    keys: list[tuple[_Key, Constraint]] = []
    left = list(said)

    def state(kind: str) -> Constraint:
        match = next((c for c in left if c.kind == kind), None)
        if match is None:
            return Constraint(kind)
        left.remove(match)
        return match

    for constraint in node.args.get("constraints", []):
        kind = constraint.args.get("kind")
        # the name the file gives the key: id INT CONSTRAINT pk_a PRIMARY KEY
        written = constraint.args.get("this")
        cname = _name(written) if isinstance(written, exp.Identifier) else None
        if isinstance(kind, exp.NotNullColumnConstraint) and not kind.args.get("allow_null"):
            # Oracle: a NOT NULL that is disabled or not validated lets the column hold a null
            loose = state("not_null").loose and is_a(dialect, Oracle)
            nullable = nullable and loose
        elif isinstance(kind, exp.PrimaryKeyColumnConstraint):
            keys.append((_Key("primary_key", [node.name], cname), state("primary_key")))
        elif isinstance(kind, exp.UniqueColumnConstraint):
            keys.append((_Key("unique", [node.name], cname), state("unique")))
        elif isinstance(kind, exp.Reference):
            key = _Key("foreign_key", [node.name], cname, _reference(kind))
            keys.append((key, state("foreign_key")))
        elif _description(kind):
            described = _description(kind)
    column: dict[str, Any] = {
        "name": node.name,
        "type": type_text,
        "type_class": type_cls,
        "nullable": nullable,
    }
    if repeated:
        column["repeated"] = True
    if described:
        column["description"] = described
    return column, found or node.args.get("kind") is None, keys


def _taken(tokens: list[Token], dialect: str) -> bool:
    """Whether a table takes columns from another table or a query besides the ones it writes:
    ``LIKE a`` among its items, ``INHERITS (a)`` after them, or a query after a list that gives
    no types, or in MySQL after any list."""
    opening = next((k for k, t in enumerate(tokens) if t.token_type == TokenType.L_PAREN), None)
    if opening is None:
        return False
    items = _items(tokens)
    if any(len(item) > 1 and word(item[0]) == "LIKE" for item in items):
        return True
    depth, query = 0, False
    for tok in tokens[opening:]:
        if tok.token_type in (TokenType.L_PAREN, TokenType.R_PAREN):
            depth += 1 if tok.token_type == TokenType.L_PAREN else -1
        elif depth == 0:
            if word(tok) == "INHERITS":
                return True
            query = query or word(tok) == "SELECT"
    if not query or is_a(dialect, TSQL):
        return False
    return is_a(dialect, MySQL) or any(len(item) == 1 for item in items)


def _own_name(node: exp.Expr, dialect: str) -> str | None:
    """The name the engine gives a column of a query without guessing: its alias, or the column
    it is. PostgreSQL names ``a::text`` for the column too."""
    while isinstance(node, exp.Paren) or (
        isinstance(node, exp.Cast) and is_a(dialect, Postgres) and not isinstance(node, exp.TryCast)
    ):
        node = node.this
    if isinstance(node, exp.Alias | exp.Column | exp.Dot | exp.Identifier):
        return node.alias_or_name or None
    return None


def _star(node: exp.Expr) -> bool:
    """``*`` or ``t.*`` in a query: the columns of another table (``count(*)`` is none)."""
    return isinstance(node, exp.Star | exp.Column | exp.Dot) and bool(node.is_star)


def _view(create: exp.Create, dialect: str, tokens: list[Token]) -> dict[str, Any]:
    """A view object. A list of names after the view's name gives the columns by position, and
    the query names the rest. A name of the list sqlglot reads as a value (``current_date``)
    keeps its place and gives no column, so the names after it stay where they are. A star,
    or an expression with no name, gives no column, and
    ``_partly`` marks the view unless the list names it. It marks a view with no list, too,
    whose query lists more or fewer items in ``tokens`` than sqlglot read. In SQLite a list
    names every column, whatever the query is, so only a name of the list that does not read
    marks the view."""
    query = create.expression
    names: list[str | None] = []
    partly = False
    if isinstance(query, exp.Query) and query.selects:
        for node in query.selects:
            if _star(node):
                partly = True  # as many columns as the other table has
                break
            names.append(_own_name(node, dialect))
        after = query.selects[len(names) + 1 :] if partly else []
    elif isinstance(query, exp.Values) and query.expressions:
        names = [None] * len(query.expressions[0].expressions or [None])
        after = []
    else:
        partly, after = True, []
    schema = create.this
    listed = schema.expressions if isinstance(schema, exp.Schema) else []
    fields: list[dict[str, Any]] = []
    places = 0  # the columns of the query the list gives a name, read or not
    for node in listed:
        places += not isinstance(node, exp.Constraint | exp.PrimaryKey | exp.ForeignKey)
        unnamed = isinstance(node, exp.ColumnDef) and not isinstance(node.this, exp.Identifier)
        if unnamed or not isinstance(node, exp.Identifier | exp.ColumnDef):
            # a key written in the list, or a name sqlglot reads as a value, alone or
            # before a comment
            partly = True
            continue
        item = {"name": node.name, "type": "UNKNOWN", "type_class": "other", "nullable": True}
        for constraint in node.args.get("constraints") or []:
            if described := _description(constraint.args.get("kind")):
                item["description"] = described
        fields.append(item)
    rest = names[places:]
    if not listed and not partly and isinstance(query, exp.Query):
        items = _selected(tokens)
        partly = items is not None and items != len(query.selects)
    if not fields:
        rest += [_own_name(n, dialect) for n in after if not _star(n)]
    if listed and is_a(dialect, SQLite):
        partly, rest = len(fields) < len(listed), []
    for own in rest:
        if own is None:
            partly = True
            continue
        fields.append({"name": own, "type": "UNKNOWN", "type_class": "other", "nullable": True})
    obj: dict[str, Any] = {"name": _name(schema), "object_type": "view", "fields": fields}
    if described := _table_description(create):
        obj["description"] = described
    if partly:
        obj["_partly"] = True
    return obj


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _one_of_a_name(obj: dict[str, Any], dialect: str) -> bool:
    """Keep the first of the fields of one name, and say whether one was left out. A view may
    select a column twice; the engine then makes a name of its own for the second (DuckDB
    ``a_1``, SQLite ``a:1``). Both engines compare the names without the case of the ASCII
    letters only: ``"É"`` and ``"é"`` are two names there."""
    held: dict[str, dict[str, Any]] = {}
    for item in obj["fields"]:
        name = item["name"]
        folded = name.translate(_ASCII_LOWER) if is_a(dialect, DuckDB, SQLite) else name
        held.setdefault(folded, item)
    cut = len(held) < len(obj["fields"])
    obj["fields"] = list(held.values())
    return cut


def _keys(node: exp.Expression) -> list[_Key]:
    """The keys one table-level item declares, in a CREATE TABLE or after ALTER TABLE ... ADD:
    a primary key, a unique key or a foreign key, named or not. MySQL names a unique key by its
    index, ``UNIQUE KEY uq (b)``, and that name wins over the one after CONSTRAINT."""
    out: list[_Key] = []
    cname = _name(node.this) if isinstance(node, exp.Constraint) and node.this else None
    inner = node.expressions if isinstance(node, exp.Constraint) else [node]

    def add(kind: str, names: list[exp.Expression], name: str | None, ref: Any = None) -> None:
        columns, partly = _columns(names)
        out.append(_Key(kind, columns, name, ref, partly))

    # T-SQL: PRIMARY KEY, then CLUSTERED or NONCLUSTERED beside it with the columns;
    # UNIQUE holds CLUSTERED or NONCLUSTERED with the columns inside it
    tsql = (exp.ClusteredColumnConstraint, exp.NonClusteredColumnConstraint)
    if any(isinstance(i, exp.PrimaryKeyColumnConstraint) for i in inner):
        for item in inner:
            if isinstance(item, tsql) and isinstance(item.this, list):
                add("primary_key", item.this, cname)
    for item in inner:
        nested = item.this if isinstance(item, exp.UniqueColumnConstraint) else None
        if isinstance(nested, tsql) and isinstance(nested.this, list):
            add("unique", nested.this, cname)
    for item in inner:
        if isinstance(item, exp.PrimaryKey):
            add("primary_key", item.expressions, cname)
        elif isinstance(item, exp.UniqueColumnConstraint) and isinstance(item.this, exp.Schema):
            index = item.this.this
            own = index.name if isinstance(index, exp.Identifier) else None
            add("unique", item.this.expressions, own or cname)
        elif isinstance(item, exp.ForeignKey):
            ref = item.args.get("reference")
            if isinstance(ref, exp.Reference):
                add("foreign_key", item.expressions, cname, _reference(ref))
    return out


# what an ALTER TABLE action does to the columns of a table: the snapshot holds the table as
# its CREATE TABLE wrote it, so such a statement is named, not applied
def _reshapes(action: exp.Expression) -> bool:
    if isinstance(action, exp.ColumnDef | exp.RenameColumn | exp.AlterRename):
        return True
    if isinstance(action, exp.Drop):
        return str(action.args.get("kind") or "").upper() == "COLUMN"
    if isinstance(action, exp.AlterColumn):
        return action.args.get("dtype") is not None or action.args.get("allow_null") is not None
    return False


def _reshapes_by_words(tokens: list[Token], dialect: str) -> bool:
    """Whether an ALTER TABLE that sqlglot cannot parse changes the columns of the table or
    its name, read from its words: each action (split at commas outside parentheses) that
    begins ``DROP COLUMN``, ``RENAME``, ``MODIFY`` or ``CHANGE``, or ``ALTER [COLUMN] <name>``
    with a type or ``NOT NULL`` in it. A constraint or an index after the word is no column."""
    words = [word(t) for t in tokens]
    _, k = read_table(tokens, (table_word(tokens) or 1) + 1, dialect)
    actions: list[list[str]] = [[]]
    depth = 0
    for tok, said in zip(tokens[k:], words[k:], strict=True):
        if tok.token_type == TokenType.L_PAREN:
            depth += 1
        elif tok.token_type == TokenType.R_PAREN:
            depth -= 1
        elif tok.token_type == TokenType.COMMA and depth == 0:
            actions.append([])
            continue
        actions[-1].append(said)
    for a in actions:
        head = a[:2]
        if head == ["DROP", "COLUMN"]:
            return True
        if head[:1] in (["RENAME"], ["MODIFY"], ["CHANGE"]):
            if a[1:2] and a[1] in ("CONSTRAINT", "INDEX", "KEY", "PRIMARY", "UNIQUE", "PARTITION"):
                continue
            return True
        if (
            head[:1] == ["ALTER"]
            and head != ["ALTER", "CONSTRAINT"]
            and (
                "TYPE" in a
                or "NOT" in a
                or (
                    len(a) > 3
                    and a[1] == "COLUMN"
                    and a[3] not in ("SET", "DROP", "ADD", "OPTIONS")
                )
            )
        ):
            return True
    return False


def _key_alone(text: str, item: list[Token], dialect: str) -> list[_Key]:
    """The key of one item after ADD, read on its own; none when sqlglot does not read it."""
    sql = f"ALTER TABLE t ADD {text[item[0].start : item[-1].end + 1]}"
    try:
        one = _parse(sql, dialect)[0]
    except (ParseError, TokenError):
        return []
    actions = one.args.get("actions") or [] if isinstance(one, exp.Alter) else []
    added = [a for a in actions if isinstance(a, exp.AddConstraint)]
    return [key for action in added for item in action.expressions for key in _keys(item)]


def _alter(
    text: str, statement: exp.Expr | None, tokens: list[Token], enforced: bool, dialect: str
) -> tuple[list[Said], bool]:
    """What an ALTER TABLE statement means for a snapshot: what it says (the keys it adds, a key
    it drops, switches off or validates), and whether the statement is one the snapshot does not
    hold: it changes the columns, the name or the description of the table, or it adds a key
    sqlglot does not read."""
    altered = alter_table(tokens, dialect)
    if altered is None:
        return [], False
    lost = altered.changes
    found: list[_Key] = []
    if isinstance(statement, exp.Alter):
        for action in statement.args.get("actions") or []:
            # Oracle: ADD (CONSTRAINT ..., CONSTRAINT ...) is a list in parentheses
            listed = isinstance(action, exp.AddConstraint | exp.Schema)
            for item in action.expressions if listed else [action]:
                if _reshapes(item):
                    lost = True
                elif listed:
                    found += _keys(item)
    else:
        lost = lost or _reshapes_by_words(tokens, dialect)
    lost = lost and (altered.changes or not altered.keys_only)
    said = list(altered.said)
    if len(found) != len(altered.key_items):
        # Oracle's ADD ... ADD ..., or a key beside a column: each key on its own
        alone = [_key_alone(text, item, dialect) for item, _ in altered.key_items]
        if any(len(keys) != 1 for keys in alone):
            return said, True  # a key sqlglot does not read
        found = [keys[0] for keys in alone]
    held = Said("keys", tokens[0].start, table=altered.table)
    for key, (_, state) in zip(found, altered.key_items, strict=True):
        if key.columns is None or key.partly:
            held.partly = True
        if key.columns is not None:
            held.keys.append(_held_key(altered.table, key, enforced, state, dialect))
    return ([*said, held] if altered.key_items else said), lost


_STATEMENT_WORDS = (TokenType.CREATE, TokenType.ALTER)


def _written(statement: exp.Create, dialect: str) -> str:
    """The name of the table or view as the statement writes it, with its schema."""
    node = statement.this.this if isinstance(statement.this, exp.Schema) else statement.this
    return node.sql(dialect=dialect) if isinstance(node, exp.Expression) else ""


def _schema_of(statement: exp.Create) -> str:
    """The parts of the name before the last, quotes off, joined by a dot; empty without one."""
    node = statement.this.this if isinstance(statement.this, exp.Schema) else statement.this
    if not isinstance(node, exp.Table):
        return ""
    return ".".join(p.name for p in node.parts[:-1] if p.name)


@dataclass
class _Reading:
    """What one file, or one text, holds."""

    objects: dict[str, dict[str, Any]] = field(default_factory=dict)
    said: list[Said] = field(default_factory=list)  # in the order of the statements
    lines: dict[str, int] = field(default_factory=dict)  # of each object's CREATE word
    schemas: dict[str, str] = field(default_factory=dict)  # the schema part of each name
    fallbacks: list[str] = field(default_factory=list)  # columns that keep sqlglot's type text
    in_part: list[str] = field(default_factory=list)
    types: dict[str, str | None] = field(default_factory=dict)  # the types it creates


def read_ddl(
    text: str,
    dialect: str,
    enforced: bool,
    not_read: list[int] | None = None,
    later: list[tuple[str, list[dict[str, Any]], int]] | None = None,
    lines: dict[str, int] | None = None,
    in_part: list[str] | None = None,
    not_known: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Snapshot objects for every CREATE TABLE and CREATE VIEW in ``text``, and the columns
    (``<object>.<field>``) whose type text the file writes was not found, so they hold
    sqlglot's spelling. ``lines`` gets the line of each object's CREATE word. Two statements
    that create an object of one name (the same table in two schemas) stop with one line that
    gives both: a source reads one schema. A temporary table or view is no object and is not
    named.

    What stops, what is named, what is passed over (see the module). AdapterError with the
    place is raised for: a table that begins in a part sqlglot cannot parse and gives nothing
    even by its items; a text the tokenizer cannot split; a ``COPY`` block with no end line;
    two objects of one name; a name that is none. ``not_read`` gets the line of each statement
    the objects do not hold. A table sqlglot does not read whole is read by its items:
    ``in_part`` gets ``<table>.<column>`` for each column cut or that the model cannot hold (a
    name with a space or a dot), and ``<table>`` for a table that lost a table-level item or a
    key, took columns from another table, or stood in a part sqlglot could not parse, and for a
    view that lost a column. Each entry comes once.

    A column of a type the text creates has the class of that type (``_Made``); ``not_known``
    gets ``<table>.<column>`` for a column of a type the text does not create and sqlglot does
    not know.

    Keys and descriptions written after or before their CREATE join it, and so does what
    switches a key off. Keys for a table this text does not create go to ``later`` as (table,
    keys, line), for a table of another file; without ``later`` their line goes to
    ``not_read``. A reference with no column whose target holds no primary key stays open here;
    the adapter, which has read every file, stops on it. ``enforced`` says whether the engine
    enforces keys: a key is enforced when it does and the text does not say otherwise.
    """
    reading = _read_ddl(text, dialect, enforced)
    joined = Joined(list(reading.objects.values()), reading.said, enforced)
    joined.join(None)
    unread = [n for _, n in joined.unread]
    for said in joined.homeless:
        if later is not None:
            later.append((said.table or "", said.keys, said.line))
        else:
            unread.append(said.line)
    if not_read is not None:
        not_read += sorted(unread)
    if lines is not None:
        lines |= reading.lines
    left_out = unheld(list(reading.objects.values()))
    if in_part is not None:
        found = [*reading.in_part, *sorted(set(joined.in_part)), *left_out]
        in_part += dict.fromkeys(found)
    unknown = _Made(reading.types, dialect).apply(list(reading.objects.values()))
    if not_known is not None:
        not_known += unknown
    return list(reading.objects.values()), reading.fallbacks


def _comment(statement: exp.Comment, at: int) -> Said | None:
    """``COMMENT ON TABLE|VIEW|COLUMN ... IS '...'``; None for another thing. An empty text
    removes a description, as the engine does."""
    text = statement.expression.name if statement.expression is not None else ""
    target = statement.this
    if isinstance(target, exp.Column):
        return Said("comment", at, table=target.table, column=target.name, text=text)
    kind = str(statement.args.get("kind") or "").upper()
    if isinstance(target, exp.Table) and kind not in ("INDEX", "SEQUENCE", "SCHEMA"):
        return Said("comment", at, table=target.name, text=text)
    return None


def _read_ddl(text: str, dialect: str, enforced: bool, path: str = "") -> _Reading:
    """One text, with nothing joined yet (see ``read_ddl`` and ``Joined``)."""
    with _quiet():
        return _Reader(text, dialect, enforced, path).read()


class _Reader:
    """Reads one text, statement by statement."""

    def __init__(self, text: str, dialect: str, enforced: bool, path: str) -> None:
        self.text, self.dialect, self.enforced, self.path = text, dialect, enforced, path
        self.out = _Reading()
        self.written: dict[str, str] = {}  # each object's name as its statement writes it
        self.temporary: set[str] = set()
        self.memo: dict[str, str | None] = {}
        self.clean = text
        self.ends = [m.start() for m in re.finditer("\n", text)]  # the line ends, found once

    def _line(self, at: int) -> int:
        return bisect.bisect_left(self.ends, at) + 1

    def _say(self, *said: Said) -> None:
        self.out.said += [replace(s, line=self._line(s.at), path=self.path) for s in said]

    def read(self) -> _Reading:
        parts = _statements(self.text, self.dialect)
        self.clean = parts.text
        for said in parts.said:
            for key in said.keys:  # a unique index: the engine keeps its rows unique
                key["enforced"] = self.enforced
        self._say(*parts.said)
        for part in parts.read:
            try:
                self._statement(part)
            except _NoName as error:
                at = part.tokens[0].start
                raise AdapterError(f"{self._line(at)}: cannot read a name from {error}") from error
        # a key, a description or a drop of a temporary table is none of the catalog's
        gone = self.temporary - set(self.out.objects)
        self.out.said = sorted(
            (
                s
                for s in self.out.said
                if s.table not in gone and not (s.table or "").startswith("#")
            ),
            key=lambda s: s.at,
        )
        return self.out

    def _hold(
        self, obj: dict[str, Any], fallback: list[str], at: int, written: str, schema: str
    ) -> None:
        name, line = obj["name"], self._line(at)
        if name in self.out.objects:
            raise AdapterError(
                f"{line}: a second statement creates an object named {name!r} ({written}; "
                f"the first, {self.written[name]}, is at line {self.out.lines[name]}); a source "
                "reads one schema, so keep one of them"
            )
        cut = _one_of_a_name(obj, self.dialect)
        if obj.pop("_partly", False) or cut:
            self.out.in_part.append(name)
        obj["_at"] = (self.path, at)
        self.written[name] = written
        self.out.lines[name] = line
        self.out.schemas[name] = schema
        self.out.objects[name] = obj
        self.out.fallbacks += fallback

    def _made(
        self, statement: exp.Create, obj: dict[str, Any], fallback: list[str], at: int
    ) -> None:
        written = _written(statement, self.dialect)
        self._hold(_kind(statement, obj), fallback, at, written, _schema_of(statement))

    def _alter(self, statement: exp.Expr | None, tokens: list[Token]) -> None:
        said, lost = _alter(self.clean, statement, tokens, self.enforced, self.dialect)
        self._say(*said)
        if lost:
            self._say(Said("unread", tokens[0].start))

    def _statement(self, part: _Part) -> None:
        statement, tokens, pieces = part.statement, part.tokens, part.pieces
        first = tokens[0].start
        if statement is not None or not (_routine(tokens) or _opens_body(tokens)):
            # a type the statement creates: its columns get their class once all is read
            self.out.types |= created_types(self.clean, tokens, self.dialect)
        if isinstance(statement, exp.Comment):
            if (said := _comment(statement, first)) is not None:
                self._say(said)
            return
        whole = self.clean[first : tokens[-1].end + 1]
        if not isinstance(statement, exp.Create | exp.Alter) and _COMMENT_HEAD.match(whole):
            self._say(Said("unread", first))
            return
        # the place of the statement's own CREATE or ALTER word, never a search of the text
        own = next((t for t in tokens if t.token_type in _STATEMENT_WORDS), tokens[0])
        if len(pieces) == 1 and pieces[0][0] == "alter" and own is tokens[0]:
            self._alter(statement, tokens)
            return
        if len(pieces) < 2 and isinstance(statement, exp.Create | exp.Alter):
            pieces = []
        kind = str(statement.args.get("kind") or "").upper() if statement is not None else ""
        if pieces:
            self._pieces(pieces, part.failed)
        elif isinstance(statement, exp.Create) and kind in ("TABLE", "VIEW"):
            self._create(statement, kind, tokens, own.start)
        elif not isinstance(statement, exp.Create | exp.Alter):
            view = _view_with_data(self.clean, tokens, self.dialect)
            if view is not None:
                # PostgreSQL: CREATE MATERIALIZED VIEW ... WITH NO DATA, as pg_dump writes it;
                # MySQL: CREATE ALGORITHM=... DEFINER=... SQL SECURITY ... VIEW
                self._create(view, "VIEW", tokens, own.start)
            else:
                self._no_object(tokens)

    def _create(self, statement: exp.Create, kind: str, tokens: list[Token], at: int) -> None:
        if _temporary(statement):
            # a temporary table is no object of the catalog
            self.temporary.add(_name(statement.this))
        elif kind == "VIEW":
            self._made(statement, _view(statement, self.dialect, tokens), [], at)
        elif isinstance(statement.this, exp.Schema):
            fallback: list[str] = []
            declared = declared_types(self.clean, statement, tokens, self.dialect, self.memo)
            obj = _table(statement, self.enforced, declared, fallback, self.dialect, _items(tokens))
            if _taken(tokens, self.dialect):
                obj["_partly"] = True
            self._made(statement, obj, fallback, at)
        else:
            self._no_object(tokens)

    def _pieces(self, pieces: list[tuple[str, list[Token]]], failed: AdapterError | None) -> None:
        """sqlglot does not read this part as one statement: each table in it is read by its
        items, and each ALTER TABLE in it on its own."""
        for what, piece in pieces:
            if what == "alter":
                self._alter(_alter_piece(self.clean, piece, self.dialect), piece)
                continue
            if what == "query":
                self._say(Said("unread", piece[0].start))
                continue
            got = _by_items(self.clean, piece, self.dialect, self.enforced, self.memo)
            if got is None and failed is not None:
                raise failed
            if got is None:
                self._say(Said("unread", piece[0].start))
                continue
            obj, fallback, cut, statement = got
            if _temporary(statement):
                self.temporary.add(_name(statement.this))
                continue
            if _taken(piece, self.dialect):
                obj["_partly"] = True
            # a part sqlglot could not parse at all: the table is listed, cut or not
            self.out.in_part += sorted({*cut, obj["name"]}) if failed is not None else cut
            self._hold(obj, fallback, piece[0].start, obj["name"], _schema_of(statement))

    def _no_object(self, tokens: list[Token]) -> None:
        """A CREATE TABLE or CREATE VIEW statement that gives no object is named."""
        first = _table_statement(tokens)
        if first is None and tokens[0].token_type == TokenType.CREATE:
            options = _VIEW_OPTIONS.match(self.clean[tokens[0].start : tokens[-1].end + 1])
            first = tokens[0] if options is not None and options.group(2) else None
        if first is not None:
            self._say(Said("unread", first.start))


def parse_ddl(text: str, dialect: str, enforced: bool) -> list[dict[str, Any]]:
    """Snapshot objects for every CREATE TABLE and CREATE VIEW in ``text`` (see read_ddl)."""
    return read_ddl(text, dialect, enforced)[0]


def _find(files: _Files, path: str) -> str | None:
    """The file ``path`` names: the name as given, then the same name with its letters
    composed or decomposed otherwise, then the name a pin writes (``Order%20Details.sql``)."""
    for name in (path, _unpin(path)):
        if name in files.paths:
            return name
        composed = unicodedata.normalize("NFC", name)
        found = [p for p in files.paths if unicodedata.normalize("NFC", p) == composed]
        if len(found) == 1:
            return found[0]
    return None


class GitAdapter:
    name = "git"

    def engines(self) -> list[str]:
        return ["*"]

    def default_dialect(self, engine: str) -> str:
        return dialect_for(engine)

    def snapshot(self, source: Source, model_root: Path) -> Snapshot:
        repo = repository(source, model_root)
        files = _Files(repo, source.revision or "HEAD")
        dialect = dialect_for(source.engine, source.dialect)
        enforced = enforces_foreign_keys(source.engine)
        patterns = source.include or ["**/*.sql"]
        objects: list[dict[str, Any]] = []
        listed = []
        parser_types: list[str] = []
        in_part: list[str] = []
        said: list[Said] = []
        places: dict[str, str] = {}
        schemas: set[str] = set()
        made: dict[str, str | None] = {}
        for path in files.paths:
            # with no include, a name that ends in .sql in any case (Windows tools write .SQL)
            name = path if source.include else path.lower()
            if not any(_matches(p, name) for p in patterns):
                continue
            pinned = _pin_path(path)
            text = files.text(path)
            version = files.version(path)
            listed.append({"path": path, "blob": files.blob(path)})
            try:
                found = _read_ddl(text, dialect, enforced, path)
            except AdapterError as error:
                raise AdapterError(f"{path}:{error}") from error
            said += found.said
            in_part += found.in_part
            parser_types += found.fallbacks
            schemas |= set(found.schemas.values()) - {""}
            made |= found.types
            for name, obj in found.objects.items():
                place = f"{path}:{found.lines[name]}"
                if name in places:
                    raise AdapterError(
                        f"{place}: a second statement creates an object named {name!r} "
                        f"(the first is at {places[name]}); a source reads one schema, "
                        "so narrow include to the files of one"
                    )
                places[name] = place
                obj["pin"] = f"{source.id}@{version}:{pinned}:{found.lines[name]}"
                objects.append(obj)
        if not listed:
            raise AdapterError(f"no file in {repo} matches {patterns}")
        joined = Joined(objects, said, enforced)
        joined.in_part += in_part
        joined.join(places)
        unread = {*joined.unread, *((s.path, s.line) for s in joined.homeless)}
        in_part = joined.in_part
        # a key of another file may use a column the model cannot hold
        in_part += unheld(objects)
        # a type created in any file, before or after the table that uses it
        unknown = _Made(made, dialect).apply(objects)
        document: dict[str, Any] = {
            "kind": "snapshot",
            "source": source.id,
            "engine": source.engine or dialect,
            "target": source.location or source.id,
            "taken_on": today(),
        }
        if files.commit is not None:
            document["pin"] = f"{source.id}@{files.commit}"
        document["objects"] = sorted(objects, key=lambda o: o["name"])
        document["extensions"] = {"files": listed, "revision": files.revision}
        if parser_types:
            # columns whose declared type text was not found: their `type` is sqlglot's
            document["extensions"][PARSER_TYPES] = sorted(set(parser_types))
        if unread:
            # in the order of the files and their lines; keys for a table no file holds too
            document["extensions"][NOT_READ] = [f"{path}:{n}" for path, n in sorted(unread)]
        if in_part:
            # tables and columns sqlglot did not read whole: `<table>` or `<table>.<column>`
            document["extensions"][IN_PART] = sorted(set(in_part))
        if len(schemas) > 1:
            # a name stands without its schema: the objects of these are read as of one
            document["extensions"][SCHEMAS] = sorted(schemas)
        if unknown:
            # columns of class `other` whose type no file creates and sqlglot does not know
            document["extensions"][NOT_KNOWN] = sorted(set(unknown))
        return Snapshot.model_validate(document)

    def quote(
        self, source: Source, model_root: Path, path: str, line: int, lines: int = 1
    ) -> dict[str, Any]:
        """An evidence record quoting ``lines`` lines of a text file, pinned to its version."""
        files = _Files(repository(source, model_root), source.revision or "HEAD")
        found = _find(files, path)
        if found is None:
            raise AdapterError(f"{path} is not in {source.id} at {files.revision}")
        path = found
        text = files.text(path).splitlines()[line - 1 : line - 1 + lines]
        words = " ".join(" ".join(text).split()[:40])
        return {
            "source": source.id,
            "pin": f"{source.id}@{files.version(path)}:{_pin_path(path)}:{line}",
            "quote": words,
            "status": "inferred",
            "read_on": today(),
        }
