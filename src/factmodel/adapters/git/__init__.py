"""The ``git`` adapter: DDL and text in a repository, any dialect sqlglot parses.

A git source names the repository (``location``, absolute or relative to the model root), the
files to parse (``include`` globs) and the dialect (``dialect``, or the default dialect of its
``engine``). ``revision`` is a commit, branch or tag (default ``HEAD``); ``worktree`` reads the
files as they are on disk.

A file is read as UTF-8, with or without a byte order mark, or as UTF-16 with one (what SSMS
saves as "Unicode"); the mark is dropped and line ends are made ``\\n``. A file in another
encoding stops the snapshot with one line that names it. In T-SQL and the dialects sqlglot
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
matches the name, a letter composed or decomposed alike (macOS may store either).

``CREATE TABLE`` and ``CREATE VIEW`` statements become snapshot objects: a ``table``, a ``view``, a
``materialized_view`` (PostgreSQL ``WITH [NO] DATA`` at its end is read) or an ``external`` object
(an external table, or a PostgreSQL foreign table). A temporary table or view (``TEMP``,
``TEMPORARY``, Oracle ``PRIVATE TEMPORARY``, T-SQL ``#name`` and ``##name``) is no object: it is not
held and not named; Oracle ``GLOBAL TEMPORARY`` is a catalog table and is held. A MySQL view is read
without ``ALGORITHM``, ``DEFINER`` and ``SQL SECURITY``. Each object is pinned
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
text only when sqlglot reads that text to the element type the statement gave. The ``type_class`` is
the class sqlglot's reading has in the dialect; the class of the text decides only when sqlglot's
type has none (T-SQL ``timestamp`` is a row version, so ``binary``). A column without a type is a
field of type ``UNKNOWN``, class ``other``. Two items sqlglot reads as a column are none and are not
held: in T-SQL an item that begins with the unquoted word ``INDEX`` (an inline index; a column of
that name is written ``[INDEX]``), and in Oracle an item that begins ``SUPPLEMENTAL LOG``. A column
whose name holds a space or a dot does not fit the schemas' ``field_name``: it is left out, with
every key that uses it on either side, and listed under ``extensions.read_in_part`` as
``<table>.<column>`` and ``<table>``.

Keys come from the table and from ``ALTER TABLE <t> ADD [CONSTRAINT <n>] PRIMARY KEY | UNIQUE |
FOREIGN KEY``, as pg_dump and SSMS write them, in the table's file or another file of the snapshot,
in any order. A key written on its column after ``CONSTRAINT <n>`` keeps the name ``<n>``; a key
with no name is named ``<kind>_<table>_<columns>``. A key the table holds already is not added
twice, and a primary key column is not nullable. ``REFERENCES <t>`` with no column is the primary
key of ``<t>`` when the snapshot holds one with as many columns; otherwise the snapshot stops with
one line. A check constraint, a unique index (``CREATE UNIQUE INDEX``) and a default are not read.

A table statement sqlglot does not read whole is read as far as it reads. First without what
follows its column list (a T-SQL ``TEXTIMAGE_ON``, SQLite ``WITHOUT ROWID``, a ``TABLESPACE``,
the ``END`` of an ``IF`` block). Then item by item: an item that does not read is cut from its
end until it does, so a column keeps its name and its type as far as sqlglot reads it
(``bit varying(8)`` gives ``bit``) and loses the words sqlglot does not know (``ROWGUIDCOL``,
``SPARSE``, ``MASKED WITH (...)``); ``NOT NULL`` among the words cut is kept. An item that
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
``END`` closes the block. sqlglot's BigQuery tokenizer keeps a ``BEGIN`` that begins a
statement, and all after it up to the semicolon, as one string, so in a script block that is no
routine the first statement of the block is not seen, as before. A table or view created inside
a T-SQL ``IF`` block with ``AS SELECT``, or a view there that does not read, is passed over
without a word. An Oracle routine that declares something between ``IS`` or ``AS`` and ``BEGIN``
ends at its first semicolon, and the rest is read as statements of the file (PL/SQL holds no
plain ``CREATE TABLE``, so a valid routine adds nothing).

Descriptions come from ``COMMENT ON TABLE | VIEW | MATERIALIZED VIEW | FOREIGN TABLE | COLUMN``,
from inline column comments and, in SQL Server, from ``EXEC | EXECUTE
[sys.]sp_addextendedproperty`` with the name ``MS_Description`` on a ``TABLE`` or a ``VIEW`` or
on a ``COLUMN`` of one, its arguments by name or by place and its level names as strings or
bracketed identifiers. A property on an index, a constraint or a trigger, another property, and
an object the snapshot does not hold are passed over.

Nothing is dropped in silence. A column whose text is not found keeps sqlglot's spelling and is
listed under ``extensions.types_from_parser``. Under ``extensions.statements_not_read``, as
``<path>:<line>``, are listed: a ``CREATE TABLE`` or ``CREATE VIEW`` statement that gives no
object; an ``ALTER TABLE`` that adds, drops, renames or retypes a column, sets or drops ``NOT
NULL`` or renames the table, since the snapshot holds a table as its ``CREATE TABLE`` wrote it;
a key in a form sqlglot reads as a command (T-SQL ``WITH NOCHECK``, Oracle ``ENABLE``); a
key for a table the snapshot does not hold; an ``ALTER TABLE`` sqlglot cannot parse at all, when
its words add a key or change the columns; a ``CREATE ... VIEW`` that does not read; and a
``COMMENT ON`` a table, column, view or foreign table that does not read (not one that ends ``IS
NULL``). Under ``extensions.read_in_part`` are listed what was not read whole:
``<table>.<column>`` for a column that was cut, ``<table>`` for a table that lost a table-level
item, and ``<table>`` for every table of a part sqlglot could not parse at all, and the columns
the model cannot hold; a table read whole once its tail was dropped is not listed. Another
``ALTER`` (an owner, a default, a check constraint, a partition, row level security, ``CHECK
CONSTRAINT``, a sequence) holds nothing a snapshot keeps and is passed over without a word;
sqlglot's own warnings stay off the terminal. Each key is written only when its list is not
empty, and the core never reads any of them.

Every other part is passed over without a word and is not parsed at all: ``INSERT``, ``SET``,
``GRANT``, ``DENY``, a trigger, a procedure, ``COMMENT ON TRIGGER``, a client command. Only a
part that begins ``CREATE``, ``ALTER``, ``COMMENT``, ``EXEC`` or ``EXECUTE``, or in which a
table statement begins, goes to sqlglot; a part it cannot parse in which no table begins is
passed over too. What stops the snapshot with one line: a table statement that gives nothing
even by its items (no closing parenthesis), as ``<path>:<line>:<column>``, the dialect and
sqlglot's reason; a text the tokenizer cannot split; a ``COPY`` block with no end line; and two
objects of one name. A table is named without its schema, so a source reads one schema: two
statements that create an object of one name, in one file or in two, stop the snapshot with one
line that gives both places. The snapshot keeps the list of files read with their blob hashes
under ``extensions.files``; it never stores the repository. git runs with English messages, so
an error line reads the same everywhere.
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
from itertools import chain, pairwise
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import Token, TokenType, exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.dialects.mysql import MySQL
from sqlglot.dialects.oracle import Oracle
from sqlglot.dialects.postgres import Postgres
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
from factmodel.adapters.types import type_class
from factmodel.core.release import glob_match
from factmodel.model.types import Snapshot, Source

WORKTREE = "worktree"
# the snapshot key that lists the columns whose type text the file writes was not found
PARSER_TYPES = "types_from_parser"
# the snapshot key that lists the statements the snapshot does not hold
NOT_READ = "statements_not_read"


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
    read made them before. Another encoding stops with one line."""
    try:
        utf16 = data[:2] in (b"\xff\xfe", b"\xfe\xff")
        text = data.decode("utf-16" if utf16 else "utf-8-sig")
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


def _name(node: exp.Expression | None) -> str:
    if isinstance(node, exp.Schema):
        node = node.this
    if isinstance(node, exp.Table):
        return node.name
    if isinstance(node, exp.Identifier):
        return str(node.this)
    raise AdapterError(f"cannot read a name from {node!r}")


def _columns(names: list[exp.Expression]) -> list[str]:
    """Column names of a key; an ordered name (T-SQL ``id ASC``) gives its column."""
    out = []
    for n in names:
        if isinstance(n, exp.Ordered):
            n = n.this
        out.append(n.name if isinstance(n, exp.Column) else _name(n))
    return out


def _reference(ref: exp.Reference) -> dict[str, Any]:
    schema = ref.this
    fields = _columns(schema.expressions) if isinstance(schema, exp.Schema) else []
    return {"object": _name(schema), "fields": fields}


def _place(text: str, offset: int) -> str:
    """``<line>:<column>`` of a character offset in ``text``, both counted from 1."""
    offset = max(0, min(offset, len(text)))
    line = text.count("\n", 0, offset) + 1
    line_start = text.rfind("\n", 0, offset) + 1
    return f"{line}:{offset - line_start + 1}"


def _unreadable(text: str, offset: int, dialect: str, why: str) -> AdapterError:
    """The one line that stops a snapshot: where in the file, the dialect, and why."""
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
    except TokenError as error:
        core = getattr(tokenizer, "_core", None)
        offset = getattr(core, "_start", None)
        if not isinstance(offset, int):
            done = getattr(core, "tokens", None) or []
            offset = done[-1].end + 1 if done else 0
        cause = error.__cause__
        why = re.sub(r" from \d+:\d+$", "", str(cause)) if isinstance(cause, TokenError) else ""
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
    eight words after CREATE, before any parenthesis and before TABLE or VIEW."""
    if not tokens or tokens[0].token_type != TokenType.CREATE:
        return False
    for tok in tokens[1:9]:
        word = tok.text.upper()
        if tok.token_type == TokenType.L_PAREN or word in ("TABLE", "VIEW"):
            return False
        if tok.token_type not in _NO_WORD and word in _ROUTINE_KINDS:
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


def _statements(
    text: str, dialect: str
) -> list[tuple[exp.Expr | None, list[Token], AdapterError | None]]:
    """Each statement of ``text`` with its tokens. The file is cut into statements at the
    tokenizer's semicolons, and in Oracle at a line that holds a slash alone outside
    parentheses. A semicolon of a routine body ends nothing: in T-SQL to the end of the batch,
    in MySQL inside a ``DELIMITER`` block, elsewhere up to the END that closes the routine's
    first block (``_body_end``). Each part is parsed alone, so a statement and its tokens always
    belong together; a part that holds a routine body is not parsed. A part that does not begin
    with a word of ``_READ_WORDS`` and holds no table statement is not parsed. A part sqlglot
    cannot parse comes with no statement; when a table begins in it, it comes with the error
    too, which the reader raises when reading the table by its items gives nothing."""
    scan, hard = _batches(text, dialect)
    scan, ends, spans = _delimited(_no_rows(scan, dialect), dialect)
    hard |= ends
    scan = _placeholder_views(scan, dialect)
    bodies = isinstance(Dialect.get_or_raise(dialect), TSQL)
    slashes = isinstance(Dialect.get_or_raise(dialect), Oracle)
    tokens = _tokens(scan, dialect)
    parts: list[list[Token]] = [[]]
    whole: set[int] = set()  # the parts that hold the semicolons of a routine body
    body, span = False, 0
    until = -1  # the token that closes the block of a routine written BEGIN ... END
    level = 0  # parentheses
    for number, tok in enumerate(tokens):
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
    out: list[tuple[exp.Expr | None, list[Token], AdapterError | None]] = []
    for number, part in enumerate(parts):
        if not part:
            continue
        if number in whole:
            # a routine with its body: sqlglot would read the statements of the body one by
            # one, and they are not statements of the file
            out.append((None, part, None))
            continue
        if part[0].text.upper() not in _READ_WORDS and not _pieces(part):
            # INSERT, SET, GRANT, a client command: nothing a snapshot keeps, so it is not
            # parsed at all (a file of rows written as INSERT is mostly this)
            continue
        chunk = scan[part[0].start : part[-1].end + 1]
        try:
            parsed = sqlglot.parse(chunk, read=dialect)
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
            if not any(what == "table" for what, _ in _pieces(part)):
                # no table begins here (a trigger, DENY, DROP TRIGGER IF EXISTS, INSERT): the
                # part holds nothing a snapshot keeps, or it is named below as a view or a key
                out.append((None, part, None))
                continue
            # a table sqlglot cannot parse: the reader takes it item by item, and stops with
            # this error when that gives no table
            out.append((None, part, stop))
            continue
        for statement in parsed:
            out.append((statement, part, None))
    return out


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
        parsed = sqlglot.parse(_WITH_DATA.sub("", whole), read=dialect)
    except (ParseError, TokenError):
        return None
    node = parsed[0] if len(parsed) == 1 else None
    if isinstance(node, exp.Create) and str(node.args.get("kind") or "").upper() == "VIEW":
        return node
    return None


_NOT_SEARCHED = ("GRANT", "DENY", "REVOKE")


def _pieces(tokens: list[Token]) -> list[tuple[str, list[Token]]]:
    """The table statements of a part: ("table", tokens) from each CREATE ... TABLE word and
    ("alter", tokens) from each ALTER TABLE word, outside parentheses, each up to the next.
    Nothing for a part that begins another CREATE or ALTER (the body of a procedure or a
    trigger may create a temp table) and for a permission statement (GRANT CREATE TABLE TO
    ...)."""
    if not tokens or tokens[0].text.upper() in _NOT_SEARCHED:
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
                if nxt.token_type == TokenType.L_PAREN:
                    break
                words.append(nxt.text.upper())
            what = None
            if tok.token_type == TokenType.ALTER and words[:1] == ["TABLE"]:
                what = "alter"
            elif (
                tok.token_type == TokenType.CREATE
                and "TABLE" in words
                and not {"AS", "ON", "FOR", "VIEW", "FUNCTION", "TYPE"} & set(words)
            ):
                what = "table"
            if what is None and not marks and k == 0:
                return []
            if what is not None:
                marks.append((k, what))
    if not marks:
        return []
    ends = [k for k, _ in marks[1:]] + [len(tokens)]
    return [(what, tokens[k:end]) for (k, what), end in zip(marks, ends, strict=True)]


# words that begin a T-SQL statement or end a block: where a statement with no separator ends
_NEXT_STATEMENT = frozenset(
    {
        *("END", "BEGIN", "IF", "ELSE", "WHILE", "SELECT", "INSERT", "UPDATE", "DELETE"),
        *("MERGE", "EXEC", "EXECUTE", "SET", "DECLARE", "PRINT", "RETURN", "RAISERROR"),
        *("THROW", "USE", "GRANT", "DENY", "REVOKE", "DROP", "CREATE", "ALTER", "TRUNCATE"),
        *("COMMIT", "ROLLBACK", "GOTO", "WAITFOR", "DBCC", "CHECKPOINT", "BULK"),
    }
)


def _alter_piece(text: str, piece: list[Token], dialect: str) -> exp.Expr | None:
    """An ALTER TABLE found inside a part, read on its own: whole, or up to a word that begins
    the next statement or ends a block (the END of an IF block, an INSERT after it in a batch
    with no separator). Its own last words are never cut: a key written ``... ENABLE`` or
    ``... NOT VALID`` that sqlglot does not read stays unread, and is named."""
    depth = 0
    ends = [len(piece)]
    for k, tok in enumerate(piece):
        if tok.token_type in (TokenType.L_PAREN, TokenType.L_BRACKET):
            depth += 1
        elif tok.token_type in (TokenType.R_PAREN, TokenType.R_BRACKET):
            depth -= 1
        elif depth == 0 and k > 2 and tok.text.upper() in _NEXT_STATEMENT:
            ends.append(k)
    for end in sorted(ends, reverse=True):
        try:
            one = sqlglot.parse(text[piece[0].start : piece[end - 1].end + 1], read=dialect)
        except (ParseError, TokenError):
            continue
        if len(one) == 1 and isinstance(one[0], exp.Alter):
            return one[0]
    return None


_NAME_TOKENS = (TokenType.VAR, TokenType.IDENTIFIER)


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
    r"^\s*COMMENT\s+ON\s+((?:FOREIGN\s+)?)(?:TABLE|COLUMN|VIEW|MATERIALIZED\s+VIEW)\b",
    re.IGNORECASE,
)
_IS_NULL = re.compile(r"\bIS\s+NULL\s*$", re.IGNORECASE)
_WITH_DATA = re.compile(r"\s+WITH\s+(NO\s+)?DATA\s*$", re.IGNORECASE)
_FOREIGN = re.compile(r"^(\s*CREATE\s+)FOREIGN(\s+TABLE\b)", re.IGNORECASE)


def _create_table(sql: str, dialect: str) -> exp.Create | None:
    try:
        parsed = sqlglot.parse(sql, read=dialect)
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


def _by_items(
    text: str, tokens: list[Token], dialect: str, enforced: bool, memo: dict[str, str | None]
) -> tuple[dict[str, Any] | None, list[str], list[str]] | None:
    """A table sqlglot does not read whole, read as far as it reads. ``tokens`` begin at the
    CREATE word. First the statement without what follows its column list (a T-SQL
    ``TEXTIMAGE_ON``, the END of an IF block). Then item by item: an item that does not read
    is cut from its end until it does, so a column keeps its name and type and loses the
    words sqlglot does not know (``ROWGUIDCOL``, ``SPARSE``, ``MASKED WITH (...)``); NOT NULL
    among the words cut is kept. Returns the object, the columns whose type text is sqlglot's,
    and what was cut: ``<table>.<column>``, or ``<table>`` for a table-level item.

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
    if statement is not None and _temporary(statement):
        return None, [], []
    if statement is not None:
        declared = declared_types(text, statement, own, dialect, memo)
        obj = _kind(statement, _table(statement, enforced, declared, fallback, dialect))
        if foreign:
            obj["object_type"] = "external"
        return obj, fallback, []
    head = _FOREIGN.sub(r"\1       \2", text[own[0].start : own[opening].start])
    kept: list[str] = []
    cut_at: list[int] = []
    dropped = 0
    for item in _items(own):
        if not item:
            continue
        full = text[item[0].start : item[-1].end + 1]
        if _create_table(f"{head}({full})", dialect) is not None:
            kept.append(full)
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
            if column and item[0].token_type not in _NAME_TOKENS:
                # INDEX ix CLUSTERED COLUMNSTORE, PERIOD FOR ...: a table-level item, not a column
                continue
            if column:
                rest = [
                    t.text.upper() for k, t in enumerate(item[end:], start=end) if level[k] == 0
                ]
                if ("NOT", "NULL") in pairwise(rest):
                    prefix += " NOT NULL"
            found = prefix
            break
        if found is None:
            dropped += 1
        else:
            cut_at.append(len(kept))
            kept.append(found)
    if not kept:
        return None
    built = f"{head}(\n" + ",\n".join(kept) + "\n)"
    statement = _create_table(built, dialect)
    if statement is None:
        return None
    if _temporary(statement):
        return None, [], []
    declared = declared_types(built, statement, _tokens(built, dialect), dialect, memo)
    obj = _kind(statement, _table(statement, enforced, declared, fallback, dialect))
    if foreign:
        obj["object_type"] = "external"
    cut = []
    for position in cut_at:
        node = statement.this.expressions[position]
        named = isinstance(node, exp.ColumnDef)
        if named and _no_column(node, dialect):
            # an inline index or supplemental logging cut to read: no column is listed, the
            # table is, as for any table-level item cut
            named = False
        cut.append(f"{obj['name']}.{_name(node.this)}" if named else obj["name"])
    cut += [obj["name"]] * dropped
    return obj, fallback, sorted(set(cut))


def _table_statement(tokens: list[Token]) -> Token | None:
    """The first word of a statement that begins as CREATE ... TABLE or CREATE ... VIEW, else
    None: ``TABLE`` or ``VIEW`` among its first six words, before any parenthesis and not
    after ``ON`` or ``AS``."""
    words: list[str] = []
    for tok in tokens[:6]:
        if tok.token_type == TokenType.L_PAREN:
            break
        words.append(tok.text.upper())
    if not words or words[0] != "CREATE":
        return None
    # CREATE STREAM s ON TABLE t and CREATE TYPE t AS TABLE make no table
    if any(
        word in ("TABLE", "VIEW") and not {"ON", "AS", "FOR"} & set(words[1 : k + 1])
        for k, word in enumerate(words[1:])
    ):
        return tokens[0]
    return None


def _items(tokens: list[Token]) -> list[list[Token]]:
    """The comma-separated items of the first parenthesised list of a statement: the column
    list of a CREATE TABLE. Commas inside parentheses, brackets or type angle brackets do not
    split."""
    start = next((k for k, tok in enumerate(tokens) if tok.token_type == TokenType.L_PAREN), None)
    if start is None:
        return []
    items: list[list[Token]] = [[]]
    depth = angle = 0
    for tok in tokens[start + 1 :]:
        kind = tok.token_type
        if kind in (TokenType.L_PAREN, TokenType.L_BRACKET):
            depth += 1
        elif kind in (TokenType.R_PAREN, TokenType.R_BRACKET):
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
    return items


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


def _reads_as(candidate: str, kind: exp.DataType, dialect: str) -> bool:
    """Whether ``candidate`` is a type, and that type, where it stood: as the whole definition
    of one column after its name. A user-defined type reads there and nowhere else."""
    try:
        made = sqlglot.parse_one(f"CREATE TABLE t (c {candidate})", read=dialect)
    except (ParseError, TokenError, ValueError):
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
    found = bool(text)
    if not text:
        text = parsed.sql()
    cls = type_class(text)
    if isinstance(parsed, exp.DataType) and isinstance(parsed.this, exp.DataType.Type):
        read = type_class(parsed.this.value)
        cls = read if read != "other" else cls
    return text, cls, repeated, found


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


def _table(
    create: exp.Create,
    enforced: bool,
    declared: dict[int, str],
    fallback: list[str],
    dialect: str = "",
) -> dict[str, Any]:
    """A table object. ``declared`` gives the type text the file writes by column position; a
    column without one keeps sqlglot's spelling and its name goes to ``fallback``."""
    schema = create.this
    name = _name(schema)
    fields: list[dict[str, Any]] = []
    constraints: list[dict[str, Any]] = []

    def add(
        kind: str, cols: list[str], cname: str | None, ref: dict[str, Any] | None = None
    ) -> None:
        item: dict[str, Any] = {
            "constraint_type": kind,
            "name": cname or f"{kind}_{name}_{'_'.join(cols)}",
            "fields": cols,
        }
        if ref is not None:
            item["references"] = ref
        item["enforced"] = enforced
        constraints.append(item)

    for position, node in enumerate(schema.expressions):
        if isinstance(node, exp.ColumnDef) and _no_column(node, dialect):
            # an inline index, or supplemental logging: sqlglot reads it as a column
            continue
        if isinstance(node, exp.ColumnDef):
            type_text, type_cls, repeated, found = _type(
                node.args.get("kind"), declared.get(position), dialect
            )
            if node.args.get("kind") is not None and not found:
                fallback.append(f"{name}.{node.name}")
            nullable = True
            described: str | None = None
            for constraint in node.args.get("constraints", []):
                kind = constraint.args.get("kind")
                # the name the file gives the key: id INT CONSTRAINT pk_a PRIMARY KEY
                written = constraint.args.get("this")
                cname = _name(written) if isinstance(written, exp.Identifier) else None
                if isinstance(kind, exp.NotNullColumnConstraint) and not kind.args.get(
                    "allow_null"
                ):
                    nullable = False
                elif isinstance(kind, exp.PrimaryKeyColumnConstraint):
                    nullable = False
                    add("primary_key", [node.name], cname)
                elif isinstance(kind, exp.UniqueColumnConstraint):
                    add("unique", [node.name], cname)
                elif isinstance(kind, exp.Reference):
                    add("foreign_key", [node.name], cname, _reference(kind))
                elif _description(kind):
                    described = _description(kind)
            field: dict[str, Any] = {
                "name": node.name,
                "type": type_text,
                "type_class": type_cls,
                "nullable": nullable,
            }
            if repeated:
                field["repeated"] = True
            if described:
                field["description"] = described
            fields.append(field)
            continue
        if isinstance(node, exp.Identifier):
            # SQLite: a column without a type
            fields.append(
                {"name": node.name, "type": "UNKNOWN", "type_class": "other", "nullable": True}
            )
            continue
        _keys(node, add)
    primary = {c for k in constraints if k["constraint_type"] == "primary_key" for c in k["fields"]}
    for field in fields:
        if field["name"] in primary:
            field["nullable"] = False
    obj: dict[str, Any] = {"name": name, "object_type": "table", "fields": fields}
    if _table_description(create):
        obj["description"] = _table_description(create)
    if constraints:
        obj["constraints"] = sorted(constraints, key=lambda c: (c["constraint_type"], c["name"]))
    return obj


def _view(create: exp.Create) -> dict[str, Any]:
    query = create.expression
    names = [p.alias_or_name for p in query.selects] if isinstance(query, exp.Query) else []
    fields = [
        {"name": n, "type": "UNKNOWN", "type_class": "other", "nullable": True} for n in names if n
    ]
    return {"name": _name(create.this), "object_type": "view", "fields": fields}


def _keys(node: exp.Expression, add: Any) -> None:
    """The keys one table-level item declares, in a CREATE TABLE or after ALTER TABLE ... ADD:
    a primary key, a unique key or a foreign key, named or not."""
    cname = _name(node.this) if isinstance(node, exp.Constraint) and node.this else None
    inner = node.expressions if isinstance(node, exp.Constraint) else [node]
    # T-SQL: PRIMARY KEY, then CLUSTERED or NONCLUSTERED beside it with the columns;
    # UNIQUE holds CLUSTERED or NONCLUSTERED with the columns inside it
    tsql = (exp.ClusteredColumnConstraint, exp.NonClusteredColumnConstraint)
    if any(isinstance(i, exp.PrimaryKeyColumnConstraint) for i in inner):
        for item in inner:
            if isinstance(item, tsql) and isinstance(item.this, list):
                add("primary_key", _columns(item.this), cname)
    for item in inner:
        nested = item.this if isinstance(item, exp.UniqueColumnConstraint) else None
        if isinstance(nested, tsql) and isinstance(nested.this, list):
            add("unique", _columns(nested.this), cname)
    for item in inner:
        if isinstance(item, exp.PrimaryKey):
            add("primary_key", _columns(item.expressions), cname)
        elif isinstance(item, exp.UniqueColumnConstraint) and isinstance(item.this, exp.Schema):
            add("unique", _columns(item.this.expressions), cname)
        elif isinstance(item, exp.ForeignKey):
            ref = item.args.get("reference")
            if isinstance(ref, exp.Reference):
                add("foreign_key", _columns(item.expressions), cname, _reference(ref))


def _constraint(
    table: str, enforced: bool, kind: str, cols: list[str], cname: str | None, ref: Any = None
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "constraint_type": kind,
        "name": cname or f"{kind}_{table}_{'_'.join(cols)}",
        "fields": cols,
    }
    if ref is not None:
        item["references"] = ref
    item["enforced"] = enforced
    return item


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


_KEY_WORDS = re.compile(r"\b(PRIMARY\s+KEY|FOREIGN\s+KEY|UNIQUE)\b", re.IGNORECASE)
_ADDS = re.compile(r"\bADD\b", re.IGNORECASE)
# after ADD, a word that begins something other than a column
_NOT_A_COLUMN = frozenset(
    {
        "CONSTRAINT",
        "PRIMARY",
        "FOREIGN",
        "UNIQUE",
        "CHECK",
        "INDEX",
        "KEY",
        "FULLTEXT",
        "SPATIAL",
        "PARTITION",
        "PERIOD",
        "DEFAULT",
        "SYSTEM_VERSIONING",
    }
)


def _reshapes_by_words(tokens: list[Token]) -> bool:
    """Whether an ALTER TABLE that sqlglot cannot parse changes the columns of the table or
    its name, read from its words: each action (split at commas outside parentheses) that
    begins ``ADD [COLUMN] <name>``, ``DROP COLUMN``, ``RENAME``, ``MODIFY`` or ``CHANGE``, or
    ``ALTER [COLUMN] <name>`` with a type or ``NOT NULL`` in it."""
    words = [t.text.upper() if t.token_type not in _QUOTED else "" for t in tokens]
    k = 2
    while k < len(words) and words[k] in ("IF", "EXISTS", "ONLY"):
        k += 1
    # the table name: parts joined by dots
    k += 1
    while k + 1 < len(words) and tokens[k].token_type == TokenType.DOT:
        k += 2
    actions: list[list[str]] = [[]]
    depth = 0
    for tok, word in zip(tokens[k:], words[k:], strict=True):
        if tok.token_type == TokenType.L_PAREN:
            depth += 1
        elif tok.token_type == TokenType.R_PAREN:
            depth -= 1
        elif tok.token_type == TokenType.COMMA and depth == 0:
            actions.append([])
            continue
        actions[-1].append(word)
    for a in actions:
        head = a[:2]
        if head[:1] in (["RENAME"], ["MODIFY"], ["CHANGE"]) or head == ["DROP", "COLUMN"]:
            return True
        if head[:1] == ["ADD"] and (len(a) < 2 or a[1] not in _NOT_A_COLUMN):
            return True
        if head[:1] == ["ALTER"] and (
            "TYPE" in a
            or "NOT" in a
            or (len(a) > 3 and a[1] == "COLUMN" and a[3] not in ("SET", "DROP", "ADD"))
        ):
            return True
    return False


def _alter(
    statement: exp.Expr | None, tokens: list[Token], text: str, enforced: bool
) -> tuple[str | None, list[dict[str, Any]], bool]:
    """What an ALTER TABLE statement means for a snapshot: the table it names, the keys it
    adds, and whether the snapshot cannot hold it (it changes the columns, or it adds a key
    in a form sqlglot reads as a command)."""
    kind = str(statement.args.get("kind") or "").upper() if statement is not None else ""
    if isinstance(statement, exp.Alter) and kind == "TABLE":
        table = _name(statement.this)
        keys: list[dict[str, Any]] = []

        def add(kind: str, cols: list[str], cname: str | None, ref: Any = None) -> None:
            keys.append(_constraint(table, enforced, kind, cols, cname, ref))

        lost = False
        for action in statement.args.get("actions") or []:
            if isinstance(action, exp.AddConstraint):
                for item in action.expressions:
                    _keys(item, add)
            elif _reshapes(action):
                lost = True
        return table, keys, lost
    command = isinstance(statement, exp.Command) and str(statement.this).upper() == "ALTER"
    if (command or statement is None) and tokens:
        words = [t.text.upper() for t in tokens[:2]]
        # the words before the first parenthesis: ADD and a key word there add a key
        head = text[tokens[0].start : tokens[-1].end + 1].split("(")[0]
        if words == ["ALTER", "TABLE"] and (
            (_ADDS.search(head) and _KEY_WORDS.search(head))
            or (statement is None and _reshapes_by_words(tokens))
        ):
            return None, [], True
    return None, [], False


def _apply_comment(objects: dict[str, dict[str, Any]], statement: exp.Comment) -> None:
    """``COMMENT ON TABLE|VIEW|COLUMN ... IS '...'`` sets a description."""
    text = statement.expression.name if statement.expression is not None else ""
    target = statement.this
    if not text:
        return
    if isinstance(target, exp.Column) and target.table in objects:
        for field in objects[target.table]["fields"]:
            if field["name"] == target.name and "path" not in field:
                field["description"] = text
    elif isinstance(target, exp.Table) and target.name in objects:
        objects[target.name]["description"] = text


_PROPERTY_ARGS = (
    "name", "value", "level0type", "level0name", "level1type", "level1name", "level2type",
    "level2name",
)  # fmt: skip


def _extended_property(statement: exp.Execute) -> tuple[str, str | None, str] | None:
    """(object, column or None, text) of ``EXEC sp_addextendedproperty`` that sets
    ``MS_Description`` on a table, a view or one of its columns: where SQL Server keeps a
    description. Arguments by name (SSMS) or by place."""
    called = statement.this.name if isinstance(statement.this, exp.Table) else ""
    if called.lower() != "sp_addextendedproperty":
        return None
    given: dict[str, exp.Expression] = {}
    for position, arg in enumerate(statement.expressions):
        if isinstance(arg, exp.EQ) and isinstance(arg.this, exp.Parameter):
            given[arg.this.name.lower()] = arg.expression
        elif position < len(_PROPERTY_ARGS):
            given[_PROPERTY_ARGS[position]] = arg

    def said(key: str) -> str:
        node = given.get(key)
        if isinstance(node, exp.Column) and key.endswith("name") and not node.table:
            # a name written as a bracketed identifier: N'SCHEMA', [Person], N'TABLE', [Address]
            return node.name
        return node.name if isinstance(node, exp.Literal | exp.National) else ""

    if said("name").lower() != "ms_description" or not said("value"):
        return None
    if said("level1type").upper() not in ("TABLE", "VIEW") or not said("level1name"):
        return None
    level2 = said("level2type").upper()
    if level2 == "COLUMN" and said("level2name"):
        return said("level1name"), said("level2name"), said("value")
    if level2 or ("level2type" in given and not isinstance(given["level2type"], exp.Null)):
        return None
    return said("level1name"), None, said("value")


_STATEMENT_WORDS = (TokenType.CREATE, TokenType.ALTER)


def _written(statement: exp.Create, dialect: str) -> str:
    """The name of the table or view as the statement writes it, with its schema."""
    node = statement.this.this if isinstance(statement.this, exp.Schema) else statement.this
    return node.sql(dialect=dialect) if isinstance(node, exp.Expression) else ""


def _add_keys(obj: dict[str, Any], keys: list[dict[str, Any]]) -> None:
    """Keys declared after the table (ALTER TABLE ... ADD) join the ones it was created with;
    a key the table already holds is not added twice, and a primary key column is not nullable."""
    held = obj.get("constraints") or []
    seen = {(c["constraint_type"], tuple(c["fields"]), str(c.get("references"))) for c in held}
    for key in keys:
        mark = (key["constraint_type"], tuple(key["fields"]), str(key.get("references")))
        if mark not in seen:
            seen.add(mark)
            held.append(key)
    if held:
        obj["constraints"] = sorted(held, key=lambda c: (c["constraint_type"], c["name"]))
    primary = {c for k in held if k["constraint_type"] == "primary_key" for c in k["fields"]}
    for field in obj.get("fields") or []:
        if field["name"] in primary:
            field["nullable"] = False


def read_ddl(
    text: str,
    dialect: str,
    enforced: bool,
    not_read: list[int] | None = None,
    later: list[tuple[str, list[dict[str, Any]], int]] | None = None,
    lines: dict[str, int] | None = None,
    in_part: list[str] | None = None,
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
    two objects of one name. Named, by the line of its first word in ``not_read``: a CREATE
    TABLE or CREATE VIEW statement that gives no object (``AS SELECT``, ``LIKE``, ``CLONE``, one
    sqlglot reads as a command or cannot parse), a ``COMMENT ON`` a table, column, view or
    foreign table that does not read, and the ALTER TABLE statements below. Passed over without
    a word and not parsed: every other part (rows as ``INSERT``, ``SET``, ``GRANT``, a routine,
    a trigger, a client command), and a part sqlglot cannot parse in which no table begins.
    A table sqlglot does not read whole is read by its items (see the module): ``in_part`` gets
    ``<table>.<column>`` for each column cut or that the model cannot hold (a name with a space
    or a dot), and ``<table>`` for a table that lost a table-level item, a key on such a column,
    or that stood in a part sqlglot could not parse. The snapshot lists them sorted, each once.

    Keys declared after the table, ``ALTER TABLE ... ADD [CONSTRAINT n] PRIMARY KEY | UNIQUE |
    FOREIGN KEY`` (what pg_dump and SSMS write), join the table's constraints, before or after
    its CREATE TABLE; a key the table holds already is not added twice, and a primary key
    column is not nullable. Keys for a table this text does not create go to ``later`` as
    (table, keys, line), for a table of another file; without ``later`` their line goes to
    ``not_read``. An ALTER TABLE that adds, drops, renames or retypes a column, sets or drops
    NOT NULL or renames the table, or that adds a key in a form sqlglot reads as a command
    (T-SQL ``WITH NOCHECK``, Oracle ``ENABLE``), is not applied: its line goes to ``not_read``,
    also when sqlglot cannot parse it and its words say so.
    Any other ALTER (an owner, a default, a check constraint, a partition) holds nothing a
    snapshot keeps and is passed over without a word. A check constraint, a unique index and a
    default are not read.

    Descriptions come from ``COMMENT ON`` statements (a foreign table's too), inline column
    comments and, in SQL Server, ``sp_addextendedproperty`` with the name ``MS_Description``.
    """
    with _quiet():
        return _read_ddl(text, dialect, enforced, not_read, later, lines, in_part)


def _read_ddl(
    text: str,
    dialect: str,
    enforced: bool,
    not_read: list[int] | None,
    later: list[tuple[str, list[dict[str, Any]], int]] | None,
    lines: dict[str, int] | None,
    in_part: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    objects: dict[str, dict[str, Any]] = {}
    fallbacks: dict[str, list[str]] = {}
    places: dict[str, tuple[int, str]] = {}
    comments = []
    properties: list[tuple[str, str | None, str]] = []
    alters: list[tuple[str, list[dict[str, Any]], int]] = []
    memo: dict[str, str | None] = {}
    for statement, tokens, failed in _statements(text, dialect):
        if isinstance(statement, exp.Comment):
            comments.append(statement)
            continue
        if isinstance(statement, exp.Execute):
            if (described := _extended_property(statement)) is not None:
                properties.append(described)
            continue
        if not isinstance(statement, exp.Create | exp.Alter) and tokens:
            whole = text[tokens[0].start : tokens[-1].end + 1]
            head = _COMMENT_HEAD.match(whole)
            if head is not None:
                # a description sqlglot does not read: COMMENT ON FOREIGN TABLE is read
                # without the word, any other is named
                comment = None
                if head.group(1):
                    try:
                        again = whole[: head.start(1)] + whole[head.end(1) :]
                        comment = sqlglot.parse_one(again, read=dialect)
                    except (ParseError, TokenError):
                        comment = None
                if isinstance(comment, exp.Comment):
                    comments.append(comment)
                elif _IS_NULL.search(whole) is None and not_read is not None:
                    not_read.append(text.count("\n", 0, tokens[0].start) + 1)
                continue
        # the line of the statement's own CREATE or ALTER word, never a search of the text
        word = next((t for t in tokens if t.token_type in _STATEMENT_WORDS), None)
        at = word.start if word is not None else tokens[0].start if tokens else 0
        line = text.count("\n", 0, at) + 1
        pieces = _pieces(tokens)
        if len(pieces) < 2 and isinstance(statement, exp.Create | exp.Alter):
            pieces = []
        table, keys, lost = (
            (None, [], False) if pieces else _alter(statement, tokens, text, enforced)
        )
        if lost and not_read is not None:
            not_read.append(line)
        if table is not None and keys:
            alters.append((table, keys, line))
        if table is not None or lost:
            continue
        kind = str(statement.args.get("kind") or "").upper() if statement is not None else ""
        if pieces:
            statement = None
        if (
            isinstance(statement, exp.Create)
            and kind in ("TABLE", "VIEW")
            and _temporary(statement)
        ):
            # a temporary table is no object of the catalog
            continue
        fallback: list[str] = []
        found: list[tuple[dict[str, Any], list[str], int, str]] = []
        if (
            isinstance(statement, exp.Create)
            and kind == "TABLE"
            and isinstance(statement.this, exp.Schema)
        ):
            declared = declared_types(text, statement, tokens, dialect, memo)
            obj = _kind(statement, _table(statement, enforced, declared, fallback, dialect))
            found.append((obj, fallback, line, _written(statement, dialect)))
        elif isinstance(statement, exp.Create) and kind == "VIEW":
            obj = _kind(statement, _view(statement))
            found.append((obj, fallback, line, _written(statement, dialect)))
        elif not isinstance(statement, exp.Create | exp.Alter) and (
            view := _view_with_data(text, tokens, dialect)
        ):
            # PostgreSQL: CREATE MATERIALIZED VIEW ... WITH NO DATA, as pg_dump writes it;
            # MySQL: CREATE ALGORITHM=... DEFINER=... SQL SECURITY ... VIEW
            if not _temporary(view):
                found.append((_kind(view, _view(view)), fallback, line, _written(view, dialect)))
        elif pieces:
            # sqlglot does not read this part as one statement: each table in it is read by
            # its items, and each ALTER TABLE in it on its own
            for what, piece in pieces:
                here = text.count("\n", 0, piece[0].start) + 1
                if what == "alter":
                    table, keys, lost = _alter(
                        _alter_piece(text, piece, dialect), piece, text, enforced
                    )
                    if lost and not_read is not None:
                        not_read.append(here)
                    if table is not None and keys:
                        alters.append((table, keys, here))
                    continue
                got = _by_items(text, piece, dialect, enforced, memo)
                if got is None and failed is not None:
                    raise failed
                if got is None:
                    if not_read is not None:
                        not_read.append(here)
                    continue
                if got[0] is None:
                    continue
                if in_part is not None:
                    # a part sqlglot could not parse at all: the table is listed, cut or not
                    in_part += sorted({*got[2], got[0]["name"]}) if failed is not None else got[2]
                found.append((got[0], got[1], here, got[0]["name"]))
        else:
            first = _table_statement(tokens)
            if first is None and tokens and tokens[0].token_type == TokenType.CREATE:
                options = _VIEW_OPTIONS.match(text[tokens[0].start : tokens[-1].end + 1])
                first = tokens[0] if options is not None and options.group(2) else None
            if not_read is not None and first is not None:
                not_read.append(text.count("\n", 0, first.start) + 1)
        for obj, fallback, line, written in found:
            name = obj["name"]
            if name in objects:
                raise AdapterError(
                    f"{line}: a second statement creates an object named {name!r} ({written}; "
                    f"the first, {places[name][1]}, is at line {places[name][0]}); a source "
                    "reads one schema, so keep one of them"
                )
            places[name] = (line, written)
            if lines is not None:
                lines[name] = line
            objects[name] = obj
            fallbacks[name] = fallback
    for comment in comments:
        _apply_comment(objects, comment)
    for name, column, said in properties:
        if name not in objects:
            continue
        if column is None:
            objects[name]["description"] = said
        for field in objects[name]["fields"] if column is not None else []:
            if field["name"] == column and "path" not in field:
                field["description"] = said
    for table, keys, line in alters:
        if table in objects:
            _add_keys(objects[table], keys)
        elif later is not None:
            later.append((table, keys, line))
        elif not_read is not None:
            not_read.append(line)
    if not_read is not None:
        not_read.sort()
    left_out = unheld(list(objects.values()))
    if in_part is not None:
        in_part += left_out
    return list(objects.values()), [c for name in objects for c in fallbacks[name]]


def parse_ddl(text: str, dialect: str, enforced: bool) -> list[dict[str, Any]]:
    """Snapshot objects for every CREATE TABLE and CREATE VIEW in ``text`` (see read_ddl)."""
    return read_ddl(text, dialect, enforced)[0]


def _place_key(place: str) -> tuple[str, int]:
    path, line = place.rsplit(":", 1)
    return path, int(line)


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
        unread: list[str] = []
        in_part: list[str] = []
        pending: list[tuple[str, list[dict[str, Any]], str]] = []
        places: dict[str, str] = {}
        for path in files.paths:
            if not any(_matches(p, path) for p in patterns):
                continue
            pinned = _pin_path(path)
            text = files.text(path)
            version = files.version(path)
            listed.append({"path": path, "blob": files.blob(path)})
            lines: list[int] = []
            waiting: list[tuple[str, list[dict[str, Any]], int]] = []
            at: dict[str, int] = {}
            try:
                found, fallback = read_ddl(text, dialect, enforced, lines, waiting, at, in_part)
            except AdapterError as error:
                raise AdapterError(f"{path}:{error}") from error
            unread += [f"{path}:{n}" for n in lines]
            pending += [(table, keys, f"{path}:{n}") for table, keys, n in waiting]
            for obj in found:
                place = f"{path}:{at[obj['name']]}"
                if obj["name"] in places:
                    raise AdapterError(
                        f"{place}: a second statement creates an object named {obj['name']!r} "
                        f"(the first is at {places[obj['name']]}); a source reads one schema, "
                        "so narrow include to the files of one"
                    )
                places[obj["name"]] = place
                obj["pin"] = f"{source.id}@{version}:{pinned}:{place.rsplit(':', 1)[1]}"
                objects.append(obj)
            parser_types += fallback
        by_name = {o["name"]: o for o in objects}
        for table, keys, place in pending:
            if table in by_name:
                _add_keys(by_name[table], keys)
            else:
                unread.append(place)
        for obj in objects:
            for key in obj.get("constraints") or []:
                ref = key.get("references")
                if ref is None or ref.get("fields"):
                    continue
                # REFERENCES t with no column: the primary key of t, when the snapshot holds it
                held = by_name.get(ref["object"], {}).get("constraints") or []
                primary = next(
                    (k["fields"] for k in held if k["constraint_type"] == "primary_key"), None
                )
                if primary is None or len(primary) != len(key["fields"]):
                    raise AdapterError(
                        f"{places[obj['name']]}: {obj['name']} ({', '.join(key['fields'])}) "
                        f"references {ref['object']} without a column, and the snapshot holds "
                        f"no primary key of {ref['object']} with as many columns; write the "
                        "column in the file"
                    )
                ref["fields"] = list(primary)
        if not listed:
            raise AdapterError(f"no file in {repo} matches {patterns}")
        # a key of another file may use a column the model cannot hold
        in_part += unheld(objects)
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
            document["extensions"][NOT_READ] = sorted(unread, key=_place_key)
        if in_part:
            # tables and columns sqlglot did not read whole: `<table>` or `<table>.<column>`
            document["extensions"][IN_PART] = sorted(set(in_part))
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
