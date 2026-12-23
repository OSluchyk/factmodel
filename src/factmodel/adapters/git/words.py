"""What the words of a statement say about tables and keys, read from its tokens.

sqlglot reads the tables, the columns and the keys. This module reads what stands around them,
by structure (items, parentheses, statements), so the answer is the same on every version of
sqlglot: the words that say whether a key is checked, the index a unique key comes from, and the
statements that change a table after its CREATE. Nothing here changes an object: each statement
gives a ``Said``, and the adapter joins them once every file is read.

Most words of the language are names too, and engines take them without quotes: a table named
``event`` or ``exists``. So a word is taken for syntax only by where it stands: the kind of an
object before its name, a phrase whole and before a name (``phrase``), a word of one family in
that family, and after ``REFERENCES`` or ``CONSTRAINT`` a name before anything else.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from sqlglot import Token, TokenType
from sqlglot.dialects.bigquery import BigQuery
from sqlglot.dialects.dialect import Dialect
from sqlglot.dialects.duckdb import DuckDB
from sqlglot.dialects.mysql import MySQL
from sqlglot.dialects.oracle import Oracle
from sqlglot.dialects.postgres import Postgres
from sqlglot.dialects.tsql import TSQL

OPEN = (TokenType.L_PAREN, TokenType.L_BRACKET)
CLOSE = (TokenType.R_PAREN, TokenType.R_BRACKET)
# a string or a quoted name: no word of it counts
NO_WORD = frozenset({t for t in TokenType if t.name.endswith("STRING")} | {TokenType.IDENTIFIER})
_STRINGS = (TokenType.STRING, TokenType.NATIONAL_STRING, TokenType.RAW_STRING)

# words that begin a T-SQL statement or end a block: where a statement with no separator ends
NEXT_STATEMENT = frozenset(
    {
        *("END", "BEGIN", "IF", "ELSE", "WHILE", "SELECT", "INSERT", "UPDATE", "DELETE"),
        *("MERGE", "EXEC", "EXECUTE", "SET", "DECLARE", "PRINT", "RETURN", "RAISERROR"),
        *("THROW", "USE", "GRANT", "DENY", "REVOKE", "DROP", "CREATE", "ALTER", "TRUNCATE"),
        *("COMMIT", "ROLLBACK", "GOTO", "WAITFOR", "DBCC", "CHECKPOINT", "BULK"),
    }
)
KEY_KINDS = ("primary_key", "unique", "foreign_key")


@lru_cache(maxsize=64)
def is_a(dialect: str, *families: type[Dialect]) -> bool:
    """Whether a dialect is one of ``families`` or is derived from one."""
    return isinstance(Dialect.get_or_raise(dialect), families)


_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


@lru_cache(maxsize=64)
def folds(dialect: str) -> bool:
    """Whether the engine of a dialect holds a name written without quotes in other letters
    than the file writes, and the reader writes it so (D-048). PostgreSQL holds it in lower
    case. Only the dialect ``postgres`` itself: one derived from it is read as written, and so
    is every other dialect, also one whose engine folds to upper case (Oracle, Snowflake)."""
    return bool(dialect) and type(Dialect.get_or_raise(dialect)) is Postgres


def held(written: str, dialect: str) -> str:
    """The name the engine holds for a name written without quotes. PostgreSQL folds the
    letters A to Z and, in a database encoded as UTF-8, no other letter."""
    return written.translate(_LOWER) if folds(dialect) else written


def name_of(tok: Token, dialect: str) -> str:
    """The name a token gives: a quoted name as written, a word as the engine holds it."""
    return tok.text if tok.token_type == TokenType.IDENTIFIER else held(tok.text, dialect)


def word(tok: Token) -> str:
    """The word a token is, in capitals; empty for a string or a quoted name."""
    return "" if tok.token_type in NO_WORD else tok.text.upper()


def single(tokens: list[Token]) -> list[Token]:
    """``tokens`` with each token of several words (sqlglot makes one of ``PRIMARY KEY``) cut
    into its words, every one at its own place."""
    if not any(" " in t.text or "\n" in t.text or "\t" in t.text for t in tokens):
        return tokens
    out = []
    for tok in tokens:
        cut = [] if tok.token_type in NO_WORD else list(re.finditer(r"\S+", tok.text))
        if len(cut) < 2 or tok.end - tok.start + 1 != len(tok.text):
            out.append(tok)
            continue
        for m in cut:
            at = tok.start + m.start()
            out.append(Token(TokenType.VAR, m.group(), start=at, end=at + len(m.group()) - 1))
    return out


def words_at(tokens: list[Token], k: int, *wanted: str) -> bool:
    """Whether the words ``wanted`` stand at ``k``, one after another."""
    part = tokens[k : k + len(wanted)]
    return len(part) == len(wanted) and all(word(t) == w for t, w in zip(part, wanted, strict=True))


def _named(tok: Token) -> bool:
    """Whether a token may be a name: a quoted name, or a word."""
    if tok.token_type == TokenType.IDENTIFIER:
        return True
    return tok.token_type not in NO_WORD and re.match(r"[^\W\d]", tok.text) is not None


def skip(tokens: list[Token], k: int, *wanted: str) -> int:
    """``k`` after any of the words ``wanted`` that stand there. Only where no name can stand:
    most words of the language are names too (see ``phrase``)."""
    while k < len(tokens) and word(tokens[k]) in wanted:
        k += 1
    return k


def phrase(tokens: list[Token], k: int, *wanted: str) -> int:
    """``k`` after the phrase ``wanted`` (``IF EXISTS``) before a name: only when every word of
    it stands there and a name can still follow. Else ``k``: a table may be named ``if``."""
    end = k + len(wanted)
    return end if words_at(tokens, k, *wanted) and _may_name(tokens, end) else k


def read_name(tokens: list[Token], k: int, dialect: str) -> tuple[tuple[str, ...], int]:
    """The parts of the name that begins at ``k`` and the index after it; no part when no name
    stands there. A T-SQL ``#name`` keeps its mark."""
    parts: list[str] = []
    while k < len(tokens):
        mark = ""
        while k < len(tokens) and tokens[k].token_type == TokenType.HASH:
            mark += "#"
            k += 1
        if k < len(tokens) and tokens[k].token_type == TokenType.DOT and parts:
            parts.append("")  # db..name
        elif k < len(tokens) and _named(tokens[k]):
            text = mark + name_of(tokens[k], dialect)
            k += 1
            while (
                k + 1 < len(tokens)
                and tokens[k].token_type == TokenType.DASH
                and tokens[k - 1].end + 1 == tokens[k].start
                and tokens[k].end + 1 == tokens[k + 1].start
            ):
                text += "-" + tokens[k + 1].text  # a BigQuery project: my-project.ds.t
                k += 2
            if is_a(dialect, BigQuery) and "." in text:
                parts += text.split(".")
            else:
                parts.append(text)
        else:
            break
        if k < len(tokens) and tokens[k].token_type == TokenType.DOT:
            k += 1
            continue
        break
    return tuple(parts), k


def _may_name(tokens: list[Token], k: int) -> bool:
    """Whether a name may begin at ``k``."""
    return k < len(tokens) and (tokens[k].token_type == TokenType.HASH or _named(tokens[k]))


def read_table(tokens: list[Token], k: int, dialect: str) -> tuple[tuple[str, ...], int]:
    """``read_name`` for the table of a statement: ``[IF EXISTS] [ONLY] name``. ``ONLY``, also
    with the name in parentheses, is PostgreSQL's, where no table can be named so."""
    k = phrase(tokens, k, "IF", "EXISTS")
    if is_a(dialect, Postgres) and words_at(tokens, k, "ONLY"):
        k += 1
        if k < len(tokens) and tokens[k].token_type == TokenType.L_PAREN:
            return read_name(tokens, k + 1, dialect)[0], closing(tokens, k) + 1
    return read_name(tokens, k, dialect)


def closing(tokens: list[Token], k: int) -> int:
    """The index of the parenthesis that closes the one at ``k``; the last index if none does."""
    depth = 0
    for j in range(k, len(tokens)):
        if tokens[j].token_type in OPEN:
            depth += 1
        elif tokens[j].token_type in CLOSE:
            depth -= 1
            if depth == 0:
                return j
    return len(tokens) - 1


def split(tokens: list[Token]) -> list[list[Token]]:
    """``tokens`` cut at the commas outside parentheses."""
    out: list[list[Token]] = [[]]
    depth = 0
    for tok in tokens:
        if tok.token_type in OPEN:
            depth += 1
        elif tok.token_type in CLOSE:
            depth -= 1
        elif tok.token_type == TokenType.COMMA and depth == 0:
            out.append([])
            continue
        out[-1].append(tok)
    return out


# --- the words of a key -------------------------------------------------------------------


@dataclass
class Constraint:
    """One constraint of an item of a column list or of ``ALTER TABLE ... ADD``."""

    kind: str  # primary_key, unique, foreign_key, not_null, or other
    off: bool = False  # the file says a row may have escaped the check
    loose: bool = False  # so the engine lets the column hold a null (Oracle)


_SINGLE = frozenset({"ENABLE", "DISABLE", "VALIDATE", "NOVALIDATE", "RELY", "NORELY", "ENFORCED"})
# before one of these a word is a name or a value, not a state
_NAME_FOLLOWS = frozenset({"CONSTRAINT", "REFERENCES", "DEFAULT", "COLLATE", "ON", "AS", "ADD"})
_BEGINS_CONSTRAINT = frozenset(
    {"CONSTRAINT", "PRIMARY", "UNIQUE", "FOREIGN", "REFERENCES", "CHECK", "NOT", "NULL", "ADD"}
)


def constraints(item: list[Token]) -> tuple[list[Constraint], list[tuple[int, int]]]:
    """The constraints an item declares, in order, each with what its own words say about the
    check, and the spans of those words. A state word counts only after a constraint it can
    belong to, and never as the first word of the item (a column so named), before a
    parenthesis or a dot (an index or a table so named), or where a name or a value stands."""
    item = single(item)
    found: list[Constraint] = []
    gone: list[tuple[int, int]] = []
    table_level = bool(item) and word(item[0]) in (
        "CONSTRAINT",
        "PRIMARY",
        "UNIQUE",
        "FOREIGN",
        "CHECK",
    )
    depth = 0
    k = 0
    named = -1  # the index of the last word that is a name or a value
    said: set[str] = set()  # the states said of the last constraint

    def state(*names: str) -> None:
        said.update(names)
        last = found[-1]
        last.off = last.off or bool(said & {"DISABLE", "NOVALIDATE", "NOT ENFORCED", "NOT VALID"})
        last.loose = "NOVALIDATE" in said or ("DISABLE" in said and "VALIDATE" not in said)

    while k < len(item):
        tok = item[k]
        if tok.token_type in OPEN:
            depth += 1
        elif tok.token_type in CLOSE:
            depth -= 1
        before = item[k - 1] if k else None
        after = item[k + 1] if k + 1 < len(item) else None
        said_word = word(tok) if depth == 0 and tok.token_type not in CLOSE else ""
        a_name = (
            before is None
            or before.token_type == TokenType.DOT
            or (
                word(before) in _NAME_FOLLOWS
                and named != k - 1  # REFERENCES add NOT VALID: add is the table
                and not _set_default(item, k)
            )
            or (after is not None and after.token_type == TokenType.DOT)
            or (table_level and _index_name(item, k))
        )
        begins_key = (k == 0 and table_level) or (
            # MySQL: CONSTRAINT FOREIGN KEY (...), with no name
            before is not None and word(before) == "CONSTRAINT" and _key_at(item, k)
        )
        if not said_word or (a_name and not begins_key):
            named = k if a_name else named
            k += 1
            continue
        opens_list = after is not None and after.token_type == TokenType.L_PAREN
        if found and said_word in _SINGLE and not opens_list:
            state(said_word)
            gone.append((tok.start, tok.end))
        elif found and said_word == "NOT" and after is not None and word(after) == "FOR":
            # T-SQL NOT FOR REPLICATION: rows written by replication are not checked
            if words_at(item, k, "NOT", "FOR", "REPLICATION") and found[-1].kind == "foreign_key":
                state("NOT VALID")
                found[-1].loose = False
            k += 2
        elif (
            found and said_word == "NOT" and after is not None and word(after) in _AFTER_NOT
        ):  # NOT VALID, NOT ENFORCED, NOT DEFERRABLE
            state(f"NOT {word(after)}")
            gone.append((tok.start, after.end))
            k += 1
        elif (
            said_word == "SET"
            and found
            and found[-1].kind == "foreign_key"
            and word(before or tok) == "DELETE"
            and word(after or tok) in ("NULL", "DEFAULT")
            and item[k + 2 : k + 3]
            and item[k + 2].token_type == TokenType.L_PAREN
        ):
            # PostgreSQL: ON DELETE SET NULL (b): which columns the action sets, not the key's
            end = closing(item, k + 2)
            gone.append((item[k + 2].start, item[end].end))
            k = end
        elif found and said_word == "DEFERRABLE":
            gone.append((tok.start, tok.end))
        elif found and said_word == "INITIALLY" and after is not None:
            gone.append((tok.start, after.end))
            k += 1
        elif (
            said_word == "USING"
            and words_at(item, k, "USING", "INDEX")
            and found
            and found[-1].kind in ("primary_key", "unique")
            and (not table_level or (before is not None and before.token_type in CLOSE))
        ):
            # Oracle: the index of the key and its storage words, up to the next state
            end = _index_clause(item, k + 2)
            gone.append((tok.start, item[end - 1].end))
            k = end - 1
        elif said_word == "NOT" and after is not None and word(after) == "NULL":
            found.append(Constraint("not_null"))
            said = set()
            k += 1
        elif said_word in ("PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "DEFAULT"):
            kind = {"PRIMARY": "primary_key", "UNIQUE": "unique", "FOREIGN": "foreign_key"}
            found.append(Constraint(kind.get(said_word, "other")))
            said = set()
        elif said_word == "REFERENCES" and not (found and table_level):
            found.append(Constraint("foreign_key"))
            said = set()
        k += 1
    return found, gone


_AFTER_NOT = ("VALID", "ENFORCED", "DEFERRABLE")


def _key_at(item: list[Token], k: int) -> bool:
    """Whether the words of a key begin at ``k``, and not a name."""
    if words_at(item, k, "PRIMARY", "KEY") or words_at(item, k, "FOREIGN", "KEY"):
        return True
    following = item[k + 1] if k + 1 < len(item) else None
    return words_at(item, k, "UNIQUE") and (
        following is not None
        and (following.token_type == TokenType.L_PAREN or word(following) in ("KEY", "INDEX"))
    )


def _index_name(item: list[Token], k: int) -> bool:
    """Whether the name of the index stands at ``k`` in a key of its own item, after the words
    that begin the key: MySQL ``UNIQUE KEY uq (a)``, ``UNIQUE uq (a)``, ``FOREIGN KEY fk (a)``."""
    if k and word(item[k - 1]) in ("KEY", "INDEX"):
        return k > 1 and word(item[k - 2]) in ("PRIMARY", "UNIQUE", "FOREIGN")
    return k > 0 and word(item[k - 1]) == "UNIQUE" and word(item[k]) not in ("KEY", "INDEX")


def _set_default(item: list[Token], k: int) -> bool:
    """Whether what stands before ``k`` is ``SET DEFAULT`` (ON DELETE SET DEFAULT)."""
    return k >= 2 and words_at(item, k - 2, "SET", "DEFAULT")


def _index_clause(item: list[Token], k: int) -> int:
    """The index after the words of an Oracle ``USING INDEX`` clause that begins before ``k``."""
    depth = 0
    while k < len(item):
        tok = item[k]
        if depth == 0 and (word(tok) in _SINGLE or word(tok) in _BEGINS_CONSTRAINT):
            return k
        if tok.token_type in OPEN:
            depth += 1
        elif tok.token_type in CLOSE:
            depth -= 1
        k += 1
    return k


# --- what a statement says ----------------------------------------------------------------


@dataclass
class Said:
    """What one statement says about something a snapshot may hold. ``what`` is:

    ``keys``        ``keys`` are added to ``table``
    ``comment``     ``text`` describes ``table``, or its ``column``
    ``drop``        ``table`` (an object) is dropped or renamed
    ``drop_key``    a key of ``table`` (any object when None) is dropped or renamed
    ``off``         a key of ``table`` is no longer checked
    ``check``       a key of ``table`` is validated
    ``unread``      the statement itself is not held

    A key is meant by its ``name``, by ``columns`` (a unique key), by ``primary``, or as every
    foreign key (``every``)."""

    what: str
    at: int  # where the statement begins in the text
    line: int = 0
    path: str = ""
    table: str | None = None
    column: str | None = None
    text: str = ""
    name: str | None = None
    columns: tuple[str, ...] = ()
    primary: bool = False
    every: bool = False
    foreign_only: bool = False
    cascade: bool = False
    loose: bool = False
    index: bool = False  # the keys come from CREATE UNIQUE INDEX
    partly: bool = False  # a key was read in part: on the first characters of a column
    keys: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Altered:
    """An ``ALTER TABLE`` read from its words."""

    table: str
    key_items: list[tuple[list[Token], Constraint]]
    changes: bool  # the columns, the name or the description of the table change
    said: list[Said]
    gone: list[tuple[int, int]]  # the words sqlglot need not read
    keys_only: bool = True  # every action adds a key, or says something of one


def _last(parts: tuple[str, ...]) -> str:
    return parts[-1] if parts else ""


def table_word(tokens: list[Token]) -> int | None:
    """The index of TABLE in ``ALTER [FOREIGN | EXTERNAL | ...] TABLE``; None for another ALTER."""
    for k in (1, 2):
        if k < len(tokens) and word(tokens[k]) == "TABLE":
            return k
    return None


def alter_table(tokens: list[Token], dialect: str) -> Altered | None:
    """An ``ALTER TABLE`` statement by its actions, cut at commas outside parentheses and, for
    Oracle, before a second ADD. In T-SQL ``tokens`` may hold the statements after it: they are
    cut off at the first word that begins one."""
    tokens = single(tokens)
    start = table_word(tokens)
    if start is None:
        return None
    parts, k = read_table(tokens, start + 1, dialect)
    if not parts:
        return None
    if k < len(tokens) and tokens[k].token_type == TokenType.STAR:
        k += 1
    tsql = is_a(dialect, TSQL)
    out = Altered(_last(parts), [], False, [], [])
    checks: bool | None = None
    if words_at(tokens, k, "WITH", "CHECK") or words_at(tokens, k, "WITH", "NOCHECK"):
        checks = word(tokens[k + 1]) == "CHECK"
        if words_at(tokens, k + 2, "ADD"):
            out.gone.append((tokens[k].start, tokens[k + 1].end))
        k += 2
    body = tokens[k : _statement_end(tokens, k + 1) if tsql else len(tokens)]
    verb = ""
    for action in _actions(body):
        first = word(action[0])
        if first in _VERBS and not (verb == "ADD" and first == "CHECK"):
            verb, rest = first, action[1:]
        else:
            rest = action
        before = (len(out.key_items), len(out.said))
        _action(out, verb, rest, checks, tokens[0].start, dialect)
        out.keys_only = out.keys_only and before != (len(out.key_items), len(out.said))
    return out


_VERBS = frozenset(
    {
        *("ADD", "DROP", "ALTER", "MODIFY", "CHANGE", "RENAME", "ENABLE", "DISABLE", "VALIDATE"),
        *("CHECK", "NOCHECK", "SET", "COMMENT", "OWNER", "ENGINE"),
    }
)


def _statement_end(tokens: list[Token], k: int) -> int:
    """T-SQL: the index of the first word after ``k`` that begins another statement."""
    depth = 0
    while k < len(tokens):
        tok = tokens[k]
        if tok.token_type in OPEN:
            depth += 1
        elif tok.token_type in CLOSE:
            depth -= 1
        elif depth == 0 and word(tok) in NEXT_STATEMENT:
            before = word(tokens[k - 1])
            # ON DELETE SET NULL and DROP CONSTRAINT IF EXISTS begin no statement
            inside = before == "ON" or (word(tok) == "SET" and before in ("DELETE", "UPDATE"))
            if not inside and not (word(tok) == "IF" and before in ("CONSTRAINT", "COLUMN")):
                return k
        k += 1
    return len(tokens)


# after one of these a name must stand, whatever word it is
_BEFORE_NAME = frozenset({"REFERENCES", "CONSTRAINT", "COLUMN"})


def _actions(body: list[Token]) -> list[list[Token]]:
    out = []
    for part in split(body):
        depth, begin = 0, 0
        for k, tok in enumerate(part):
            if tok.token_type in OPEN:
                depth += 1
            elif tok.token_type in CLOSE:
                depth -= 1
            elif (
                depth == 0
                and k > begin + 1
                and word(tok) == "ADD"
                and word(part[begin]) == "ADD"
                and word(part[k - 1]) not in _BEFORE_NAME
                and part[k - 1].token_type != TokenType.DOT
            ):
                # Oracle: ADD CONSTRAINT a ... ADD CONSTRAINT b ..., with no comma
                out.append(part[begin:k])
                begin = k
        out.append(part[begin:])
    return [a for a in out if a]


def _key_kind(item: list[Token], dialect: str) -> str:
    """What an item after ADD adds: a kind of key, ``not_null``, ``other`` or ``column``."""
    k = 0
    first = word(item[0]) if item else ""
    if first == "CONSTRAINT":
        k = phrase(item, 1, "IF", "NOT", "EXISTS")
        if k < len(item) and word(item[k]) not in ("PRIMARY", "UNIQUE", "FOREIGN", "CHECK"):
            k += 1
        first = word(item[k]) if k < len(item) else ""
        if first == "NOT" and words_at(item, k, "NOT", "NULL"):
            return "not_null"
    kinds = {"PRIMARY": "primary_key", "UNIQUE": "unique", "FOREIGN": "foreign_key"}
    no_column = _RESERVED if is_a(dialect, Postgres, DuckDB) else NOT_A_COLUMN
    return kinds.get(first, "other" if k or first in no_column else "column")


# the same in PostgreSQL and DuckDB, where the rest are names: ADD index int adds a column
_RESERVED = frozenset({"CONSTRAINT", "PRIMARY", "FOREIGN", "UNIQUE", "CHECK", "DEFAULT"})

# after ADD, a word that begins something other than a column
NOT_A_COLUMN = frozenset(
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
        "SUPPLEMENTAL",
        "SEARCH",
        "PROJECTION",
    }
)


def _action(
    out: Altered, verb: str, rest: list[Token], checks: bool | None, at: int, dialect: str
) -> None:
    """One action of an ALTER TABLE: what it adds, drops, renames, switches off or checks."""

    def say(what: str, **more: Any) -> None:
        out.said.append(Said(what, at, table=out.table, **more))

    if verb == "ADD":
        items = [rest]
        if rest and rest[0].token_type == TokenType.L_PAREN:
            items = split(rest[1 : closing(rest, 0)])
        for item in items:
            kind = _key_kind(item, dialect)
            found, gone = constraints(item)
            out.gone += gone
            if kind in KEY_KINDS:
                key = next((c for c in found if c.kind == kind), Constraint(kind))
                # SQL Server checks a primary or unique key whatever WITH NOCHECK says
                key.off = key.off or (checks is False and kind == "foreign_key")
                out.key_items.append((item, key))
            elif kind in ("not_null", "column"):
                out.changes = True
        return
    if not rest:
        return
    first = word(rest[0])
    if verb == "DROP":
        k = phrase(rest, 1, "IF", "EXISTS")
        if words_at(rest, 0, "FOREIGN", "KEY"):
            k = phrase(rest, 2, "IF", "EXISTS")
            say("drop_key", name=_last(read_name(rest, k, dialect)[0]))
        elif words_at(rest, 0, "PRIMARY", "KEY"):
            say("drop_key", primary=True)
        elif first == "UNIQUE" and len(rest) > 1 and rest[1].token_type == TokenType.L_PAREN:
            columns = tuple(name_of(t, dialect) for t in rest[2 : closing(rest, 1)] if _named(t))
            say("drop_key", columns=columns)
        elif _of_a_key(rest, dialect):
            say("drop_key", name=_last(read_name(rest, k, dialect)[0]))
        elif first == "COLUMN" or rest[0].token_type == TokenType.L_PAREN:
            out.changes = True  # Oracle drops columns as DROP (a, b)
        elif not is_a(dialect, TSQL):
            # DROP a, with no COLUMN: a name that ends the action
            _, end = read_name(rest, phrase(rest, 0, "IF", "EXISTS"), dialect)
            end = skip(rest, end, "CASCADE", "RESTRICT", "CONSTRAINTS")
            out.changes = out.changes or end == len(rest)
        else:
            # T-SQL: DROP c, or the second name of DROP CONSTRAINT a, b
            k = phrase(rest, 0, "IF", "EXISTS")
            say("drop_key", name=_last(read_name(rest, k, dialect)[0]))
        return
    if verb in ("CHECK", "NOCHECK"):
        names = rest[1:] if first == "CONSTRAINT" else rest
        what = "off" if verb == "NOCHECK" else "check" if checks else None
        if names and what is not None:
            if word(names[0]) == "ALL":
                say(what, every=True, foreign_only=True)
            else:
                say(what, name=name_of(names[0], dialect), foreign_only=True)
        return
    if verb == "RENAME" and first in ("CONSTRAINT", "INDEX", "KEY"):
        if _of_a_key(rest, dialect):
            say("drop_key", name=_last(read_name(rest, 1, dialect)[0]))
        else:
            out.changes = True
        return
    if verb == "VALIDATE" and first == "CONSTRAINT":
        say("check", name=_last(read_name(rest, 1, dialect)[0]))
        return
    if verb in ("ENABLE", "DISABLE", "MODIFY", "ALTER"):
        k = skip(rest, 0, "VALIDATE", "NOVALIDATE")
        states = {verb, *(word(t) for t in rest[:k])}
        target = _key_target(rest, k, dialect)
        if target is not None:
            end = target.pop("end")
            states |= {word(t) for t in rest[end:]}
            if words_at(rest, end, "NOT", "ENFORCED"):
                states = {"DISABLE"} | (states - {"ENFORCED"})
            cascade = "CASCADE" in states
            if states & {"DISABLE", "NOVALIDATE"}:
                loose = is_a(dialect, Oracle) and (
                    "NOVALIDATE" in states or "VALIDATE" not in states
                )
                say("off", cascade=cascade, loose=loose, **target)
            elif states & {"ENABLE", "VALIDATE", "ENFORCED"}:
                say("check", **target)
            return
    # Oracle: columns no query sees any more; Snowflake: two tables change names
    if (verb == "SET" and first == "UNUSED") or (verb == "" and first == "SWAP"):
        out.changes = True
    if verb in ("", "SET", "COMMENT", "ALTER", "ENGINE") and _describes(verb, rest):
        out.changes = True


def _of_a_key(rest: list[Token], dialect: str) -> bool:
    """Whether DROP or RENAME means a key by the word it begins with. ``INDEX`` and ``KEY`` are
    such words only before a name, and never in PostgreSQL, where a column may be named so and
    ``ALTER TABLE`` drops and renames no index."""
    if words_at(rest, 0, "CONSTRAINT"):
        return True
    a_kind = words_at(rest, 0, "INDEX") or words_at(rest, 0, "KEY")
    return (
        a_kind
        and not is_a(dialect, Postgres)
        and _may_name(rest, 1)
        and not words_at(rest, 1, "TO")
        # DuckDB: DROP index CASCADE drops a column so named
        and not (is_a(dialect, DuckDB) and word(rest[1]) in ("CASCADE", "RESTRICT"))
    )


def _key_target(rest: list[Token], k: int, dialect: str) -> dict[str, Any] | None:
    """The key meant at ``k``: ``CONSTRAINT n``, ``PRIMARY KEY`` or ``UNIQUE (columns)``."""
    if words_at(rest, k, "CONSTRAINT"):
        parts, end = read_name(rest, k + 1, dialect)
        return {"name": _last(parts), "end": end}
    if words_at(rest, k, "PRIMARY", "KEY"):
        return {"primary": True, "end": k + 2}
    if words_at(rest, k, "UNIQUE") and k + 1 < len(rest) and rest[k + 1].token_type in OPEN:
        end = closing(rest, k + 1)
        columns = tuple(name_of(t, dialect) for t in rest[k + 2 : end] if _named(t))
        return {"columns": columns, "end": end + 1}
    return None


def _describes(verb: str, rest: list[Token]) -> bool:
    """Whether an action sets a description: ``COMMENT = 'x'`` (MySQL), ``SET COMMENT``
    (Snowflake), ``SET OPTIONS (description = 'x')`` (BigQuery), ``ALTER COLUMN c COMMENT``."""
    if verb == "COMMENT":
        return True
    for k, tok in enumerate(rest):
        if word(tok) == "COMMENT" and k + 1 < len(rest) and word(rest[k + 1]) != "ON":
            return True
        if word(tok) == "OPTIONS" and any(word(t) == "DESCRIPTION" for t in rest[k + 1 :]):
            return True
    return False


# --- a unique index -----------------------------------------------------------------------


def key_part(tokens: list[Token], dialect: str) -> tuple[str | None, bool]:
    """The column one part of an index names, and whether the part is only its first
    characters (MySQL ``n(10)``). No column for an expression."""
    while (
        len(tokens) > 2
        and tokens[0].token_type == TokenType.L_PAREN
        and closing(tokens, 0) == len(tokens) - 1
    ):
        tokens = tokens[1:-1]
    if not tokens or not _named(tokens[0]):
        return None, False
    k, prefix = 1, False
    if k < len(tokens) and tokens[k].token_type == TokenType.L_PAREN:
        length = tokens[k + 1 : closing(tokens, k)]
        if not is_a(dialect, MySQL) or [t.token_type for t in length] != [TokenType.NUMBER]:
            return None, False
        k, prefix = closing(tokens, k) + 1, True
    operator_class = False
    while k < len(tokens):
        said = word(tokens[k])
        if said in ("ASC", "DESC"):
            k += 1
        elif said == "NULLS" and k + 1 < len(tokens):
            k += 2
        elif said == "COLLATE":
            k = read_name(tokens, k + 1, dialect)[1]
        elif is_a(dialect, Postgres) and not operator_class and _named(tokens[k]):
            operator_class = True
            k = read_name(tokens, k, dialect)[1]
            if k < len(tokens) and tokens[k].token_type == TokenType.L_PAREN:
                k = closing(tokens, k) + 1
        else:
            return None, False
    return name_of(tokens[0], dialect), prefix


def _index_columns(tokens: list[Token], k: int, dialect: str) -> tuple[list[str], bool] | None:
    """The columns of the list that opens at ``k``, and whether one is named by its first
    characters; None for an index on an expression, or over some rows only (``WHERE``)."""
    end = closing(tokens, k)
    stop = _statement_end(tokens, end + 1) if is_a(dialect, TSQL) else len(tokens)
    depth = 0
    for tok in tokens[end + 1 : stop]:
        depth += (tok.token_type in OPEN) - (tok.token_type in CLOSE)
        if depth == 0 and word(tok) == "WHERE":
            return None
    columns, partly = [], False
    for part in split(tokens[k + 1 : end]):
        column, prefix = key_part(part, dialect)
        if column is None:
            return None
        columns.append(column)
        partly = partly or prefix
    return columns, partly


def inline_unique(item: list[Token], dialect: str) -> tuple[str, list[str]] | None:
    """T-SQL: the name and the columns of ``INDEX ix UNIQUE [CLUSTERED] (a, b)``, an item of a
    column list; None for another index."""
    if not words_at(item, 0, "INDEX") or not words_at(item, 2, "UNIQUE"):
        return None
    k = skip(item, 3, "CLUSTERED", "NONCLUSTERED")
    if k >= len(item) or item[k].token_type != TokenType.L_PAREN:
        return None
    found = _index_columns(item, k, dialect)
    return None if found is None else (item[1].text, found[0])


def view_words(tokens: list[Token], dialect: str) -> list[tuple[int, int]]:
    """Oracle: the words between CREATE and VIEW that say nothing of the view's columns
    (``FORCE EDITIONABLE``, as DBMS_METADATA writes), which sqlglot need not read."""
    if not is_a(dialect, Oracle) or word(tokens[0]) != "CREATE":
        return []
    k = skip(tokens, 1, "OR", "REPLACE")
    end = skip(tokens, k, "NO", "FORCE", "NOFORCE", "EDITIONABLE", "NONEDITIONABLE", "EDITIONING")
    return [(t.start, t.end) for t in tokens[k:end]] if words_at(tokens, end, "VIEW") else []


def _unique_index(tokens: list[Token], k: int, dialect: str) -> Said | None:
    """``CREATE UNIQUE INDEX`` that begins at ``k``: a unique key when every part is a column
    and there is no WHERE; None when it is no unique index, or gives no key."""
    heads = [word(t) for t in tokens[k + 1 : k + 7]]
    if "INDEX" not in heads or "UNIQUE" not in heads[: heads.index("INDEX")]:
        return None
    at = tokens[k].start
    k += heads.index("INDEX") + 2
    if is_a(dialect, Postgres):
        if words_at(tokens, k, "CONCURRENTLY"):
            k += 1
        elif words_at(tokens, k, "ASYNC") and not words_at(tokens, k + 1, "ON"):
            k += 1  # Aurora DSQL; before ON it is the name
    k = phrase(tokens, k, "IF", "NOT", "EXISTS")
    name: tuple[str, ...] = ()
    if not words_at(tokens, k, "ON"):
        name, k = read_name(tokens, k, dialect)
    if words_at(tokens, k, "USING"):
        k += 2
    if not words_at(tokens, k, "ON"):
        return Said("unread", at)
    table, k = read_table(tokens, k + 1, dialect)
    if words_at(tokens, k, "USING"):
        k += 2
    if not table or k >= len(tokens) or tokens[k].token_type != TokenType.L_PAREN:
        return Said("unread", at)
    found = _index_columns(tokens, k, dialect)
    if found is None:
        return None
    columns, partly = found
    key = {
        "constraint_type": "unique",
        "name": _last(name) or f"unique_{_last(table)}_{'_'.join(columns)}",
        "fields": columns,
    }
    return Said("keys", at, table=_last(table), keys=[key], index=True, partly=partly)


# --- statements outside CREATE TABLE and ALTER TABLE --------------------------------------

_CREATES = re.compile(
    r"^(?:\s|--[^\n]*\n|/\*.*?\*/)*CREATE\s+(?:OR\s+ALTER\s+)?(?:TABLE|VIEW)\s+(?![#])",
    re.IGNORECASE | re.DOTALL,
)
_NAME_PART = re.compile(r'\[((?:[^\]]|\]\])*)\]|"((?:[^"]|"")*)"|([^.\[\]"]+)')
_PROPERTY_ARGS = (
    "name", "value", "level0type", "level0name", "level1type", "level1name", "level2type",
    "level2name",
)  # fmt: skip
_DESCRIBES = ("sp_addextendedproperty", "sp_updateextendedproperty")


def _arguments(tokens: list[Token], names: tuple[str, ...]) -> dict[str, Token | None]:
    """The arguments of a T-SQL procedure by name: each ``@name = value``, or the value in its
    place. None for a value that is no single token."""
    given: dict[str, Token | None] = {}
    for position, arg in enumerate(split(tokens)):
        if len(arg) > 3 and arg[0].token_type == TokenType.PARAMETER and arg[2].text == "=":
            value = arg[3:]
            key = arg[1].text.lower()
        elif position < len(names):
            value, key = arg, names[position]
        else:
            continue
        given[key] = value[0] if len(value) == 1 else None
    return given


def _text(tok: Token | None) -> str:
    return tok.text if tok is not None and tok.token_type in _STRINGS else ""


def _property(tokens: list[Token], at: int) -> Said | None:
    """A description SQL Server keeps as the property ``MS_Description`` of a table, a view or
    one of its columns. One whose text is no string (a variable) is not read, and is named."""
    given = _arguments(tokens, _PROPERTY_ARGS)

    def said(key: str) -> str:
        tok = given.get(key)
        if tok is not None and key.endswith("name") and tok.token_type == TokenType.IDENTIFIER:
            return tok.text  # a level name written [Person]
        return _text(tok)

    if said("name").lower() != "ms_description":
        return None
    if said("level1type").upper() not in ("TABLE", "VIEW") or not said("level1name"):
        return None
    level2 = given.get("level2type")
    column = None
    if level2 is not None and word(level2) != "NULL":
        if said("level2type").upper() != "COLUMN" or not said("level2name"):
            return None
        column = said("level2name")
    if not said("value"):
        literal = given.get("value")
        empty = literal is not None and (literal.token_type in _STRINGS or word(literal) == "NULL")
        return None if empty else Said("unread", at)
    return Said("comment", at, table=said("level1name"), column=column, text=said("value"))


def _renamed(tokens: list[Token], at: int) -> Said | None:
    """``sp_rename``: a table, a view, a column or an index of one."""
    given = _arguments(tokens, ("objname", "newname", "objtype"))
    parts = [
        (a or b or c).replace("]]", "]").replace('""', '"')
        for a, b, c in _NAME_PART.findall(_text(given.get("objname")))
    ]
    if not parts:
        return None
    kind = _text(given.get("objtype")).upper()
    if kind == "COLUMN":
        return Said("drop", at, table=parts[-2]) if len(parts) > 1 else None
    if kind == "INDEX":
        return Said("drop_key", at, table=parts[-2] if len(parts) > 1 else None, name=parts[-1])
    return Said("drop", at, table=parts[-1], name=parts[-1])


def _executed(tokens: list[Token], k: int, at: int, dialect: str) -> Said | None:
    """What a T-SQL procedure call at ``k`` (after EXEC) says: a description, a rename, or a
    string that creates a table or a view."""
    stop = _statement_end(tokens, k)
    if tokens[k : k + 1] and tokens[k].token_type == TokenType.PARAMETER:
        k += 3 if [t.text for t in tokens[k + 2 : k + 3]] == ["="] else 0  # EXEC @rc = sp_rename
    if k < stop and tokens[k].token_type == TokenType.L_PAREN:
        inner = tokens[k + 1 : k + 2]
        creates = bool(inner) and _CREATES.match(_text(inner[0])) is not None
        return Said("unread", at) if creates else None
    parts, k = read_name(tokens, k, dialect)
    called = _last(parts).lower()
    given = tokens[k:stop]
    if called == "sp_executesql":
        sql = next((t for t in given[:4] if t.token_type in _STRINGS), None)
        return Said("unread", at) if _CREATES.match(_text(sql)) else None
    if called == "sp_rename":
        return _renamed(given, at)
    return _property(given, at) if called in _DESCRIBES else None


def _dropped(tokens: list[Token], k: int, dialect: str) -> list[Said]:
    """``DROP TABLE``, ``DROP VIEW`` and ``DROP INDEX`` that begin at ``k``, one for each name."""
    at = tokens[k].start
    kinds = [word(t) for t in tokens[k + 1 : k + 4]]
    if kinds[:1] in (["TEMPORARY"], ["TEMP"]):
        return []
    kind = next((w for w in kinds if w in ("TABLE", "VIEW", "INDEX")), None)
    if kind is None or not {*kinds[: kinds.index(kind)]} <= _DROP_WORDS:
        return []
    k += kinds.index(kind) + 2
    if kind == "INDEX" and is_a(dialect, Postgres) and words_at(tokens, k, "CONCURRENTLY"):
        k += 1
    k = phrase(tokens, k, "IF", "EXISTS")
    out: list[Said] = []
    while True:
        parts, k = read_name(tokens, k, dialect)
        if not parts:
            return out
        if kind == "INDEX":
            table: tuple[str, ...] = ()
            if words_at(tokens, k, "ON"):
                table, k = read_name(tokens, k + 1, dialect)
            elif is_a(dialect, TSQL):
                table = parts[:-1]  # DROP INDEX t.ix
            out.append(Said("drop_key", at, table=_last(table) or None, name=parts[-1]))
        else:
            out.append(Said("drop", at, table=parts[-1]))
        if k >= len(tokens) or tokens[k].token_type != TokenType.COMMA:
            return out
        k += 1


_DROP_WORDS = frozenset({"MATERIALIZED", "FOREIGN", "EXTERNAL", "DYNAMIC", "ICEBERG"})


def _altered_otherwise(tokens: list[Token], k: int, dialect: str) -> Said | None:
    """``ALTER VIEW`` that renames the view or gives it another query, and ``ALTER INDEX`` that
    renames an index or switches it off."""
    at = tokens[k].start
    stop = len(tokens)
    for j in range(k + 1, min(k + 24, stop)):
        said = word(tokens[j])
        if said == "VIEW":
            view, after = read_name(tokens, phrase(tokens, j + 1, "IF", "EXISTS"), dialect)
            depth = 0
            for tok in tokens[after:stop]:
                depth += (tok.token_type in OPEN) - (tok.token_type in CLOSE)
                if depth == 0 and word(tok) == "RENAME":
                    return Said("drop", at, table=_last(view))
                if depth == 0 and word(tok) == "AS":
                    return Said("unread", at)
            return None
        if said == "INDEX":
            name, after = read_name(tokens, phrase(tokens, j + 1, "IF", "EXISTS"), dialect)
            table: tuple[str, ...] = ()
            if words_at(tokens, after, "ON"):
                table, after = read_name(tokens, after + 1, dialect)
            if after < stop and word(tokens[after]) in ("RENAME", "DISABLE", "UNUSABLE"):
                return Said("drop_key", at, table=_last(table) or None, name=_last(name))
            return None
        if said in ("TABLE", "AS"):
            return None
    return None


def _comment_on(tokens: list[Token], dialect: str) -> Said | None:
    """``COMMENT ON TABLE|VIEW|COLUMN <name> IS '<text>'``: a description, whatever word the name
    is. ``IS NULL`` and an empty text remove one, as the engine does. None for a comment on
    something else, and for a text that is no single string."""
    k = 2
    if words_at(tokens, k, "FOREIGN", "TABLE") or words_at(tokens, k, "MATERIALIZED", "VIEW"):
        k += 1
    if not words_at(tokens, 0, "COMMENT", "ON") or not (
        k < len(tokens) and word(tokens[k]) in ("TABLE", "VIEW", "COLUMN")
    ):
        return None
    on_column = words_at(tokens, k, "COLUMN")
    parts, k = read_name(tokens, k + 1, dialect)
    if len(parts) < (2 if on_column else 1) or not words_at(tokens, k, "IS"):
        return None
    text = tokens[k + 1 :]
    if len(text) != 1 or not (text[0].token_type in _STRINGS or word(text[0]) == "NULL"):
        return None
    table, column = (parts[-2], parts[-1]) if on_column else (parts[-1], None)
    return Said("comment", tokens[0].start, table=table, column=column, text=_text(text[0]))


def _renames(tokens: list[Token], at: int, dialect: str) -> list[Said]:
    """MySQL ``RENAME TABLE a TO b, c TO d`` and Oracle ``RENAME a TO b``."""
    if tokens and word(tokens[0]) in ("COLUMN", "USER", "INDEX"):
        return []
    k = 0
    if not words_at(tokens, 1, "TO"):  # else the word is the name: RENAME object TO b
        k = 1 if word(tokens[0]) in ("TABLE", "TABLES", "OBJECT") else 0
        k = skip(tokens, k, ":")
    k = phrase(tokens, k, "IF", "EXISTS")
    out = []
    for pair in split(tokens[k:]):
        parts, _ = read_name(pair, 0, dialect)
        if parts:
            out.append(Said("drop", at, table=parts[-1]))
    return out


def _selected_into(tokens: list[Token], k: int, dialect: str) -> bool:
    """Whether the words after INTO at ``k`` name a table of the catalog: not a variable, a
    temporary table or a ``#name``."""
    if (
        is_a(dialect, Postgres)
        and k < len(tokens)
        and word(tokens[k]) in ("TEMP", "TEMPORARY", "LOCAL", "GLOBAL")
        and _may_name(tokens, k + 1)
        and word(tokens[k + 1]) not in _AFTER_INTO
    ):
        return False  # else a table named temp: SELECT a INTO temp FROM t
    parts, _ = read_name(tokens, k, dialect)
    return bool(parts) and not parts[-1].startswith("#")


# PostgreSQL: the words that may follow the table of INTO; none of them is a name
_AFTER_INTO = frozenset(
    {
        *("FROM", "WHERE", "GROUP", "HAVING", "WINDOW", "UNION", "INTERSECT", "EXCEPT"),
        *("ORDER", "LIMIT", "OFFSET", "FETCH", "FOR"),
    }
)


_PERMITS = ("GRANT", "DENY", "REVOKE")
# outside T-SQL, where a part is one statement: the first words of those read here
_SPEAKS = frozenset({"DROP", "CREATE", "ALTER", "RENAME", "COMMENT", "IMPORT", "SELECT", "WITH"})


def statements(tokens: list[Token], dialect: str, command: Any) -> Iterator[Said]:
    """What a part of the file says outside its CREATE TABLE and ALTER TABLE statements: a key
    from a unique index, a drop, a rename, a description property, a table made by SELECT INTO
    or by a string, a view created or altered inside a T-SQL block. In T-SQL a part holds
    statements with no separator between them, so each is looked for outside parentheses; in
    another dialect a part is one statement. ``command`` gives the tokens of the string a
    tokenizer keeps after a command word."""
    first = word(tokens[0])
    tsql = is_a(dialect, TSQL)
    if first in _PERMITS or (not tsql and first not in _SPEAKS):
        return
    tokens = single(tokens)
    if first == "COMMENT":
        comment = _comment_on(tokens, dialect)
        if comment is not None:
            yield comment
        return
    if not tsql:
        at = tokens[0].start
        if first == "DROP":
            yield from _dropped(tokens, 0, dialect)
        elif first == "CREATE":
            # CREATE SCHEMA s CREATE TABLE ... CREATE VIEW ...: one statement in PostgreSQL
            inner = _creates(tokens) if words_at(tokens, 1, "SCHEMA") else [0]
            for k in inner:
                index = _unique_index(tokens, k, dialect)
                if index is not None:
                    yield index
                elif k and _creates_view(tokens, k):
                    yield Said("unread", tokens[k].start)
        elif first == "ALTER":
            other = _altered_otherwise(tokens, 0, dialect)
            if other is not None:
                yield other
        elif first == "RENAME":
            yield from _renames(command(tokens), at, dialect)
        elif first == "IMPORT" and words_at(tokens, 1, "FOREIGN", "SCHEMA"):
            yield Said("unread", at)
        elif first in ("SELECT", "WITH") and is_a(dialect, Postgres):
            yield from _into(tokens, dialect)
        return
    if len(tokens) > 1 and _named(tokens[0]) and first.startswith(("SP_", "SYS", "DBO")):
        # a batch may begin with the name of a procedure, with no EXEC
        called = _executed(tokens, 0, tokens[0].start, dialect)
        if called is not None:
            yield called
    yield from _into(tokens, dialect)
    depth = 0
    for k, tok in enumerate(tokens):
        if tok.token_type in OPEN:
            depth += 1
        elif tok.token_type in CLOSE:
            depth -= 1
        said = word(tok) if depth == 0 else ""
        if said not in ("CREATE", "DROP", "EXEC", "EXECUTE", "ALTER"):
            continue
        before = tokens[k - 1] if k else None
        if before is not None and (
            word(before) in _PERMITS or before.token_type in (TokenType.COMMA, TokenType.DOT)
        ):
            continue
        if said == "DROP":
            yield from _dropped(tokens, k, dialect)
        elif said == "CREATE":
            index = _unique_index(tokens, k, dialect)
            if index is not None:
                yield index
            elif k and _creates_view(tokens, k):
                yield Said("unread", tok.start)
        elif said == "ALTER":
            other = _altered_otherwise(tokens, k, dialect)
            if other is not None:
                yield other
        else:
            called = _executed(tokens, k + 1, tok.start, dialect)
            if called is not None:
                yield called


def _creates(tokens: list[Token]) -> list[int]:
    """The places of the words CREATE outside parentheses."""
    depth, out = 0, []
    for k, tok in enumerate(tokens):
        depth += (tok.token_type in OPEN) - (tok.token_type in CLOSE)
        if depth == 0 and word(tok) == "CREATE":
            out.append(k)
    return out


def _creates_view(tokens: list[Token], k: int) -> bool:
    return words_at(tokens, skip(tokens, k + 1, "OR", "ALTER", "MATERIALIZED"), "VIEW")


_ENDS_SELECT = frozenset(
    {"FROM", "INSERT", "MERGE", "UPDATE", "DELETE", "FETCH", "CREATE", "EXEC", "EXECUTE", "SET"}
)


def _into(tokens: list[Token], dialect: str) -> Iterator[Said]:
    """``SELECT ... INTO <table>`` outside parentheses: it makes a table. The place is the
    statement's own first word, WITH when it begins so."""
    depth = 0
    begins: int | None = None  # where the SELECT whose INTO may come begins
    with_at: int | None = None
    for k, tok in enumerate(tokens):
        if tok.token_type in OPEN:
            depth += 1
        elif tok.token_type in CLOSE:
            depth -= 1
        if depth:
            continue
        said = word(tok)
        if said == "WITH" and k + 1 < len(tokens) and _named(tokens[k + 1]):
            with_at = tok.start
        elif said == "SELECT":
            begins = tok.start if with_at is None else with_at
            with_at = None
        elif said == "INTO" and begins is not None:
            if _selected_into(tokens, k + 1, dialect):
                yield Said("unread", begins)
            begins = None
        elif (
            said in _ENDS_SELECT
            # in another dialect a part is one statement: any word but FROM is a column
            and (said == "FROM" or is_a(dialect, TSQL))
            and not (k and word(tokens[k - 1]) == "AS")
        ):
            begins = with_at = None
