"""The words of a SQL text, and the parts they make: what stands in parentheses, a list, a call."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from typing import overload

import sqlglot

_T = sqlglot.TokenType
_OPEN, _CLOSE = ("(", "[", "{"), (")", "]", "}")
# words that a parenthesis may follow and that call nothing
_NO_FUNCTION = {
    *("DISTINCT", "ALL", "ANY", "SOME", "NOT", "AND", "OR", "IN", "IS", "LIKE", "BETWEEN", "AS"),
    *("CASE", "WHEN", "THEN", "ELSE", "END", "EXISTS", "INTERVAL", "UNIQUE", "PRIOR"),
    *("SELECT", "DISTINCTROW", "FROM", "WITH", "VALUES", "TABLE", "SYMMETRIC", "ASYMMETRIC"),
}
_TESTS = ("ISNULL", "NOTNULL")  # after a value they are a test and no alias
NUMBER = re.compile(r"(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?", re.ASCII)
_A_NUMBER = re.compile(rf"(?:{NUMBER.pattern})(?![\w.])", re.ASCII)
_NO_NUMBER = re.compile(r"[+-]|[\w.]+")


@dataclass(frozen=True)
class Word:
    # in upper case; "'" for what stands in quotes, and for a name after a point, a mark of a
    # parameter or AS, which may be any word
    text: str
    name: str | None  # in lower case, where the word can be a name
    quoted: bool
    start: int
    end: int
    kind: sqlglot.TokenType

    @property
    def is_number(self) -> bool:
        return self.kind == _T.NUMBER

    @property
    def is_text(self) -> bool:
        return self.kind == _T.STRING and self.text == "'"


@dataclass(frozen=True)
class Words:
    """Some words of a text that stand one after the other."""

    sql: str
    words: tuple[Word, ...]

    @staticmethod
    def of(sql: str) -> "Words":
        out: list[Word] = []
        read = 0  # the text before it is in words
        for token in sqlglot.tokenize(sql):
            if token.end < read:
                continue
            number = token.token_type == _T.NUMBER
            if token.text == "." and sql[token.end + 1 : token.end + 2].isdigit():
                number = not (out and out[-1].name and out[-1].end == token.start)  # i.5
            if number:
                out += _numbers(sql, max(token.start, read), token.end)
                read = out[-1].end
                continue
            quoted = token.token_type == _T.IDENTIFIER or token.token_type.name.endswith("STRING")
            text = "'" if quoted else " ".join(token.text.upper().split())
            is_name = token.token_type == _T.IDENTIFIER or (
                not quoted and text[:1] != "$" and text.replace("$", "_").isidentifier()
            )
            before = out[-1].text if out else ""
            if not quoted and is_name and before in (".", "@", ":", "AS"):
                text = "'"
            if token.token_type == _T.HINT:
                text = "/*+"
            name = token.text.lower() if is_name else None
            out.append(Word(text, name, quoted, token.start, token.end + 1, token.token_type))
        return Words(sql, tuple(out))

    def __len__(self) -> int:
        return len(self.words)

    def __iter__(self) -> Iterator[Word]:
        return iter(self.words)

    @overload
    def __getitem__(self, n: int) -> Word: ...
    @overload
    def __getitem__(self, n: slice) -> "Words": ...
    def __getitem__(self, n: int | slice) -> "Word | Words":
        return Words(self.sql, self.words[n]) if isinstance(n, slice) else self.words[n]

    @cached_property
    def written(self) -> str:
        return self.sql[self.words[0].start : self.words[-1].end] if self.words else ""

    def starts(self, *texts: str) -> bool:
        return bool(self.words) and self.words[0].text in texts

    def last(self) -> str:
        return self.words[-1].text if self.words else ""

    def is_number(self) -> bool:
        return len(self) == 1 and self.words[0].is_number

    def close(self, n: int) -> int:
        """The place of the bracket that closes the one at ``n``."""
        depth = 0
        for k in range(n, len(self)):
            depth += (self.words[k].text in _OPEN) - (self.words[k].text in _CLOSE)
            if depth == 0:
                return k
        return len(self)

    def places(self) -> Iterator[int]:
        """The places of the words outside brackets and CASE."""
        opened: list[str] = []
        for n, word in enumerate(self.words):
            if word.text in _OPEN or word.text == "CASE":
                opened.append(word.text)
            elif opened and (word.text in _CLOSE or (word.text == "END" and opened[-1] == "CASE")):
                opened.pop()
            elif not opened:
                yield n

    def split(self, text: str, between: bool = False) -> list["Words"]:
        """The parts between the words of this text; ``between``: not at the AND of a BETWEEN."""
        parts, start, bounds = [], 0, False
        for n in self.places():
            if between and self.words[n].text == "BETWEEN":
                bounds = True
            elif self.words[n].text == text:
                if bounds:
                    bounds = False
                    continue
                parts.append(self[start:n])
                start = n + 1
        return [*parts, self[start:]]

    def cut(self, text: str) -> tuple["Words", "Words | None"]:
        """The parts before and after the first word of this text, None where there is none."""
        at = next((n for n in self.places() if self.words[n].text == text), None)
        return (self, None) if at is None else (self[:at], self[at + 1 :])

    def opened(self) -> "Words":
        """Without the parentheses around all of it."""
        words = self
        while words.starts("(") and len(words) > 2 and words.close(0) == len(words) - 1:
            words = words[1:-1]
        return words

    def inside(self) -> "Words":
        """What stands in one pair of parentheses around all of it; nothing where there is none."""
        whole = self.starts("(") and self.close(0) == len(self) - 1
        return self[1:-1] if whole else self[:0]

    def call(self) -> tuple[list[Word], "Words"] | None:
        """The parts of the name of a function and what stands in its parentheses, where all of it
        is one call."""
        at = 0
        while at + 1 < len(self) and self.words[at].name and self.words[at + 1].text == ".":
            at += 2
        if len(self) < at + 3 or self.words[at].name is None:
            return None
        if self.words[at + 1].text != "(" or self.close(at + 1) != len(self) - 1:
            return None
        if self.words[at].text in _NO_FUNCTION and not self.words[at].quoted:
            return None
        return list(self.words[: at + 1 : 2]), self[at + 2 : -1]

    def alias(self) -> tuple["Words", str | None]:
        """What is named, and its name."""
        if len(self) > 2 and self.words[-2].text == "AS":
            last = self[-1:]
            return self[:-2], last[0].name or last.written.strip("'").lower()
        bare = len(self) > 1 and self.words[-1].name and self.words[-1].text not in _TESTS
        if bare and self.words[-2].text != ".":
            return self[:-1], self.words[-1].name
        return self, None


def _numbers(sql: str, start: int, last: int) -> list[Word]:
    """The numbers, and the signs between them, that begin in this part of the text. They are read
    from the text, since a token may be a part of a number (``.5``, ``1_000``) or hold several
    (``1e2-1``). What is no number, as ``0x1F``, is a word of no kind."""
    out: list[Word] = []
    while start <= last:
        found = _A_NUMBER.match(sql, start)
        kind = _T.NUMBER if found else _T.UNKNOWN
        found = found or _NO_NUMBER.match(sql, start)
        end = found.end() if found else last + 1
        out.append(Word(sql[start:end].upper(), None, False, start, end, kind))
        start = end
    return out
