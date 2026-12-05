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
line inside a string, a quoted name or a comment stays what it is.

Files are listed as git stores their names, whatever characters a name holds; ``include``
matches the name, a letter composed or decomposed alike (macOS may store either).

``CREATE TABLE`` and ``CREATE VIEW`` statements become snapshot objects. Each object is pinned
``<source-id>@<sha>:<path>:<line>``, where the sha is the commit, or the file's blob hash for a
working-tree read (the blob hash names the same content in any later commit). In the path a
percent sign, a space and a tab are written ``%25``, ``%20`` and ``%09``, so the pin holds no
space; ``read_pin`` decodes it, and ``extensions.files`` keeps the path as it is. A name that
holds another space character, such as a line end, stops the snapshot with one line. A column's
``type`` is the text the file writes, with runs of whitespace between tokens made one space and
the case kept (D-013: the engine's own text); whitespace inside a string or a quoted name stays.
Each column is paired with its tokens by position (the n-th item of the statement's column list;
a trailing comma makes no item), and its type is the longest run of tokens after the name that
sqlglot reads, as the whole definition of one column, to the type the statement gave and no
constraint: the parser decides, never a list of words, and a type sqlglot knows only as a name
is read like any other. The text is put together from those tokens' source text, so a comment
never reaches it and sqlglot's writer never shapes it; square brackets around a type name are
dropped. An array keeps its element's text only when sqlglot reads that text to the element type
the statement gave. The ``type_class`` is the class sqlglot's reading has in the dialect; the
class of the text decides only when sqlglot's type has none (T-SQL ``timestamp`` is a row
version, so ``binary``). A column without a type is a field of type ``UNKNOWN``, class
``other``.

Nothing is dropped in silence. A column whose text is not found keeps sqlglot's spelling and is
listed under ``extensions.types_from_parser``; a ``CREATE TABLE`` or ``CREATE VIEW`` statement
that gives no object is listed under ``extensions.statements_not_read`` as ``<path>:<line>``.
Each key is written only when its list is not empty, and the core never reads either. A statement
sqlglot cannot read stops the snapshot with one line: ``<path>:<line>:<column>``, the dialect and
sqlglot's reason. A table is named without its schema, so two tables of one name give one
object, the last, with its own types. The snapshot keeps the list of files read with their blob
hashes under ``extensions.files``; it never stores the repository.
"""

import re
import subprocess
import unicodedata
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import Token, TokenType, exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.dialects.tsql import TSQL
from sqlglot.errors import ParseError, TokenError

from factmodel.adapters.base import AdapterError, dialect_for, enforces_foreign_keys, today
from factmodel.adapters.types import type_class
from factmodel.core.release import glob_match
from factmodel.model.types import Snapshot, Source

WORKTREE = "worktree"
# the snapshot key that lists the columns whose type text the file writes was not found
PARSER_TYPES = "types_from_parser"
# the snapshot key that lists the CREATE TABLE and CREATE VIEW statements that gave no object
NOT_READ = "statements_not_read"


def _git_bytes(repo: Path, *args: str) -> bytes:
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True)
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
    return source_id, version, re.sub("%(25|20|09)", lambda m: chr(int(m[1], 16)), path), int(line)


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


def _batches(text: str, dialect: str) -> str:
    """``text`` with every T-SQL batch separator made a semicolon of the same length, so each
    batch is a statement and every place in the file stays where it was. sqlglot knows no
    batch separator: it reads ``GO`` and all that follows as one command. A ``GO`` line inside
    a string, a quoted name or a comment stays as it is. Other dialects have no separator."""
    if not isinstance(Dialect.get_or_raise(dialect), TSQL):
        return text
    found = [m for m in _GO.finditer(text)]
    if not found:
        return text
    plain = _plain_lines(text)
    out, at = [], 0
    for m in found:
        if m.start() in plain:
            out += [text[at : m.start()], m.group(1), " ;", " " * len(m.group(2) or "")]
            at = m.end()
    out.append(text[at:])
    return "".join(out)


def _statements(text: str, dialect: str) -> list[tuple[exp.Expr | None, list[Token]]]:
    """Each statement of ``text`` with its tokens. The file is cut into statements at the
    tokenizer's semicolons and each part is parsed alone, so a statement and its tokens always
    belong together. A statement sqlglot cannot parse stops with its place in the file."""
    scan = _batches(text, dialect)
    tokens = _tokens(scan, dialect)
    parts: list[list[Token]] = [[]]
    for tok in tokens:
        if tok.token_type == TokenType.SEMICOLON:
            parts.append([])
        else:
            parts[-1].append(tok)
    out: list[tuple[exp.Expr | None, list[Token]]] = []
    for part in parts:
        if not part:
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
            raise _unreadable(text, part[0].start + at, dialect, why) from error
        for statement in parsed:
            out.append((statement, part))
    return out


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
        word in ("TABLE", "VIEW") and words[k] not in ("ON", "AS")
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
                if isinstance(kind, exp.NotNullColumnConstraint) and not kind.args.get(
                    "allow_null"
                ):
                    nullable = False
                elif isinstance(kind, exp.PrimaryKeyColumnConstraint):
                    nullable = False
                    add("primary_key", [node.name], None)
                elif isinstance(kind, exp.UniqueColumnConstraint):
                    add("unique", [node.name], None)
                elif isinstance(kind, exp.Reference):
                    add("foreign_key", [node.name], None, _reference(kind))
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


def _line(text: str, name: str) -> int:
    pattern = re.compile(
        rf"create\s+(?:or\s+replace\s+)?(?:temp\w*\s+)?(?:table|view)\s+(?:if\s+not\s+exists\s+)?"
        rf"(?:[\w\"`\[\].]*\.)?[\"`\[]?{re.escape(name)}[\"`\]]?",
        re.IGNORECASE,
    )
    match = pattern.search(text)
    return text.count("\n", 0, match.start()) + 1 if match else 1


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


def read_ddl(
    text: str, dialect: str, enforced: bool, not_read: list[int] | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """Snapshot objects for every CREATE TABLE and CREATE VIEW in ``text``, and the columns
    (``<object>.<field>``) whose type text the file writes was not found, so they hold
    sqlglot's spelling. An object named twice (two schemas) is the last one, with its own
    types. A CREATE TABLE or CREATE VIEW statement that gives no object (``AS SELECT``,
    ``LIKE``, ``CLONE``, one sqlglot reads as a command) adds the line of its first word to
    ``not_read``. A statement sqlglot cannot parse raises AdapterError with its place.

    Descriptions come from ``COMMENT ON`` statements, inline column comments and description
    properties, where the dialect has them.
    """
    objects: dict[str, dict[str, Any]] = {}
    fallbacks: dict[str, list[str]] = {}
    comments = []
    memo: dict[str, str | None] = {}
    for statement, tokens in _statements(text, dialect):
        if isinstance(statement, exp.Comment):
            comments.append(statement)
            continue
        kind = str(statement.args.get("kind") or "").upper() if statement is not None else ""
        fallback: list[str] = []
        if (
            isinstance(statement, exp.Create)
            and kind == "TABLE"
            and isinstance(statement.this, exp.Schema)
        ):
            declared = declared_types(text, statement, tokens, dialect, memo)
            obj = _table(statement, enforced, declared, fallback, dialect)
        elif isinstance(statement, exp.Create) and kind == "VIEW":
            obj = _view(statement)
        else:
            first = _table_statement(tokens)
            if not_read is not None and first is not None:
                not_read.append(text.count("\n", 0, first.start) + 1)
            continue
        objects[obj["name"]] = obj
        fallbacks[obj["name"]] = fallback
    for comment in comments:
        _apply_comment(objects, comment)
    return list(objects.values()), [c for name in objects for c in fallbacks[name]]


def parse_ddl(text: str, dialect: str, enforced: bool) -> list[dict[str, Any]]:
    """Snapshot objects for every CREATE TABLE and CREATE VIEW in ``text`` (see read_ddl)."""
    return read_ddl(text, dialect, enforced)[0]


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
        for path in files.paths:
            if not any(_matches(p, path) for p in patterns):
                continue
            pinned = _pin_path(path)
            text = files.text(path)
            version = files.version(path)
            listed.append({"path": path, "blob": files.blob(path)})
            lines: list[int] = []
            try:
                found, fallback = read_ddl(text, dialect, enforced, lines)
            except AdapterError as error:
                raise AdapterError(f"{path}:{error}") from error
            unread += [f"{path}:{n}" for n in lines]
            for obj in found:
                obj["pin"] = f"{source.id}@{version}:{pinned}:{_line(text, obj['name'])}"
                objects.append(obj)
            parser_types += fallback
        if not listed:
            raise AdapterError(f"no file in {repo} matches {patterns}")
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
            document["extensions"][NOT_READ] = unread
        return Snapshot.model_validate(document)

    def quote(
        self, source: Source, model_root: Path, path: str, line: int, lines: int = 1
    ) -> dict[str, Any]:
        """An evidence record quoting ``lines`` lines of a text file, pinned to its version."""
        files = _Files(repository(source, model_root), source.revision or "HEAD")
        if path not in files.paths:
            raise AdapterError(f"{path} is not in {source.id} at {files.revision}")
        text = files.text(path).splitlines()[line - 1 : line - 1 + lines]
        words = " ".join(" ".join(text).split()[:40])
        return {
            "source": source.id,
            "pin": f"{source.id}@{files.version(path)}:{_pin_path(path)}:{line}",
            "quote": words,
            "status": "inferred",
            "read_on": today(),
        }
