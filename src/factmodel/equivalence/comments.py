"""SQL text without its comments: the one reading that the comparison, the script, the bench and
the trace share. A comment is no part of a query, but the parser keeps it on a node, where it
counts in a comparison, reads one after the last ``;`` as a second statement, and does not read
one inside ``GROUP BY``. So it is taken out of the text before the parser sees it."""

from collections.abc import Iterator
from typing import Any, ClassVar

from sqlglot import TokenType
from sqlglot.dialects.duckdb import DuckDB
from sqlglot.dialects.sqlite import SQLite
from sqlglot.errors import TokenError
from sqlglot.tokens import Tokenizer


class _Words(Tokenizer):
    """The neutral tokenizer with no commands: it gives what follows a word such as ``EXPLAIN`` or
    ``FETCH`` token by token, where it would give it as one string whose start is not the true
    one. So nothing but space and comments stands between two tokens."""

    COMMANDS: ClassVar[set[Any]] = set()


# The same rule for bench answers. Even a SELECT can have FETCH after an alias named BEGIN.
class _DuckDBWords(DuckDB.Tokenizer):
    COMMANDS: ClassVar[set[Any]] = set()


class _SQLiteWords(SQLite.Tokenizer):
    COMMANDS: ClassVar[set[Any]] = set()


def _ordinary(gap: str, comments: Iterator[str], *, after_end: bool) -> str | None:
    """Replace each ordinary comment by one space. The dialect gives the bodies in order,
    including any nested block or carriage return. Leave special syntax to the original parser."""
    parts = []
    at = 0
    while at < len(gap):
        if gap[at].isspace():
            parts.append(gap[at])
            at += 1
            continue
        if gap.startswith("/*!", at) or (not after_end and gap.startswith("/*+", at)):
            return None
        body = next(comments, None)
        if body is None:
            return None
        comment = "--" + body if gap.startswith("--", at) else "/*" + body + "*/"
        if not gap.startswith(comment, at):
            return None
        at += len(comment)
        parts.append(" ")
    return "".join(parts)


def uncommented(text: str, *, dialect: str | None = None) -> str:
    """The text with a space in place of comments between words. The neutral reader keeps a
    hint after SELECT. For a bench answer use its dialect and leave the text alone on a hint
    before the terminator or a special /*! block. Keep a text that does not tokenize or has
    no tokens."""
    if "--" not in text and "/*" not in text:
        return text
    try:
        reader: Tokenizer
        if dialect == "duckdb":
            reader = _DuckDBWords(dialect=dialect)
        elif dialect == "sqlite":
            reader = _SQLiteWords(dialect=dialect)
        else:
            reader = _Words()
        tokens = reader.tokenize(text)
    except TokenError:
        return text
    if not tokens:
        return text
    comments = (body for token in tokens for body in token.comments)
    out, at = [], 0
    for token in tokens:
        between, end = text[at : token.start], token.end + 1
        if dialect is None:
            out.append(" " if between.lstrip().startswith(("--", "/*")) else between)
        else:
            cleaned = _ordinary(between, comments, after_end=False)
            if cleaned is None:
                return text
            out.append(cleaned)
        out.append(text[token.start : end])
        at = end
    if dialect is not None:
        tail = _ordinary(
            text[at:], comments, after_end=tokens[-1].token_type == TokenType.SEMICOLON
        )
        if tail is None:
            return text
        return "".join(out) + tail
    return "".join(out).strip() or text
