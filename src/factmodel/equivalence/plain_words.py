"""The words of a statement of plain form (D-079). The parser reads several ways to write a form as
one, and some of them are not on the list: ``+a`` as ``a``, ``==`` as ``=``, ``AS NOT MATERIALIZED``
as ``AS``. ``Words`` tells them apart by the text."""

from collections.abc import Iterator
from typing import Any

import sqlglot
from sqlglot import exp

_T = sqlglot.TokenType
_NAMES = (_T.VAR, _T.IDENTIFIER)
_COMPARISONS = {"=", "<>", "!=", "<", "<=", ">", ">=", "LIKE", "IN", "BETWEEN"}
# after one of these a value or a column starts, so a sign is no operator between two
_BEFORE = {"(", ",", "[", "{", "SELECT", "WHERE", "AND", "OR", "NOT", "ON", "BY", "DISTINCT"} | {
    *_COMPARISONS,
    *("+", "-", "*", "/", "%", "||", "CASE", "WHEN", "THEN", "ELSE", "GROUP BY", "ORDER BY"),
}
_CLAUSES = ("WITH", "SELECT", "FROM", "WHERE", "GROUP", "ORDER")
_JOINS = {"JOIN", "ON", "USING"}
_AGGREGATES = {"COUNT", "SUM", "AVG", "TOTAL", "MIN", "MAX"}


class Words:
    def __init__(self, sql: str, tree: exp.Expr, fields: set[str]) -> None:
        """``fields``: the names of the fields of the tables that the statement reads."""
        self.every = list(sqlglot.tokenize(sql))
        self.tokens = list(_outside_nested(self.every))
        self.fields, self.tree = fields, tree

    def text(self, n: int) -> str:
        """The token at a place, a quoted name or a text literal by a word that is none."""
        if not 0 <= n < len(self.tokens):
            return ""
        token = self.tokens[n]
        if token.token_type in (_T.IDENTIFIER, _T.STRING):
            return "'"
        return " ".join(token.text.upper().split())

    def calls(self, names: list[str]) -> int:
        """How often a function of one of the names is called as ``name(...)``."""
        return sum(
            self.text(n) in names and self.text(n + 1) == "(" and not self._ends_operand(n - 1)
            for n in range(len(self.tokens))
        )

    def random_dropped(self) -> bool:
        """Whether the parser left out an argument that calls ``random``, as of ``uuid``."""
        written = sum(
            t.text.upper() in ("RANDOM", "RAND") and self.every[n + 1].token_type == _T.L_PAREN
            for n, t in enumerate(self.every[:-1])
        )
        named = [f for f in self.tree.find_all(exp.Anonymous) if f.name.lower() in _RANDOM]
        return written > len(list(self.tree.find_all(exp.Rand))) + len(named)

    def listed(self) -> bool:
        """Whether no word stands for a form that is not on the list."""
        return self._in_order() and self._fields_kept() and all(map(self._word, self._places()))

    def _places(self) -> Iterator[int]:
        for n in range(len(self.tokens)):
            if self.text(n - 1) not in (".", ":"):  # a field and a parameter have any name
                yield n

    def _word(self, n: int) -> bool:
        word, after = self.text(n), self.text(n + 1)
        if word in ("==", "~~", "!", "ALL"):
            return False
        if word in ("NOTNULL", "ISNULL"):
            return after == "(" and not self._ends_operand(n - 1)
        if word in ("MATERIALIZED", "ASYMMETRIC"):
            return self.text(n - 1) not in ("AS", "NOT", "BETWEEN")
        if word == "GROUP BY":
            return after != "DISTINCT"
        if word == "NOT":
            return after != "NULL" or self.text(n - 1) == "IS"
        if word == "IS":
            return self._is(n)
        if word == "LIKE":
            return self._ends_operand(n - 1 - (self.text(n - 1) == "NOT"))
        if word == ",":
            return after not in ("", ")", ";", "FROM")
        if word == "USING":
            return after == "(" and "." not in map(self.text, range(n, self._close(n + 1)))
        if word == "NULLS":  # in an aggregate; the outer ORDER BY may have it
            return self._depth(n) == 0
        if word == "+" and not self._ends_operand(n - 1):
            return self._sign(n)
        if word == "::":
            return not self._adds_up(self._start(n - 1), n)
        if word == "??":
            return not self._adds_up(self._start(n - 1), self._end(n + 1))
        if word in ("{", "["):
            return not self._adds_up(n, self._close(n))
        if word == "JSON_OBJECT" and after == "(":
            end = self._close(n + 1)
            odd = {":", "KEY", "VALUE"} & set(map(self.text, range(n, end)))
            return not (odd and self._adds_up(n, end))
        return True

    def _is(self, n: int) -> bool:
        """``IS [NOT] NULL``, or a test in a value. ``a = 1 IS TRUE`` is a test of ``a = 1``, which
        the parser reads as ``a = (1 IS TRUE)``."""
        tested = self.text(n + 1 + (self.text(n + 1) == "NOT"))
        if tested in ("NULL", "UNKNOWN"):
            return tested == "NULL"
        while n >= 0 and self.text(n) not in ("(", ",", "SELECT"):
            if self.text(n) in _COMPARISONS | {"WHERE", "ON"}:
                return False
            n = self._start(n - 1)
        return True

    def _sign(self, n: int) -> bool:
        """A plus that the parser leaves out: before a value it is one of its signs, but a column,
        an ordinal and a nested query have none."""
        if self._clause(n) in ("GROUP", "ORDER"):
            return False
        n += 1
        while self.text(n) in ("(", "+"):
            n += 1
        while self.text(n + 1) == ".":
            n += 2
        name = self.tokens[n].text.lower() if n < len(self.tokens) else ")"
        columns = {c.name for c in self.tree.find_all(exp.Column)}
        return name != ")" and (self.text(n + 1) == "(" or name not in columns)

    def _in_order(self) -> bool:
        """Whether the clauses of each query stand in the order of SQL, FROM after SELECT."""
        open_: list[int] = [-1]
        for n in range(len(self.tokens)):
            word = self.text(n)
            if word == "(":
                open_.append(-1)
            elif word == ")" and len(open_) > 1:
                open_.pop()
            elif self.text(n - 1) not in (".", ":"):
                first = word.split(" ")[0]
                if first in _CLAUSES and (open_[-1] >= 0 or first in ("WITH", "SELECT")):
                    if _CLAUSES.index(first) <= open_[-1]:
                        return False
                    open_[-1] = _CLAUSES.index(first)
                elif first == "FROM":  # FROM t SELECT a, not one of EXTRACT(YEAR FROM a)
                    if self.text(n - 1) in ("", "(", ")"):
                        return False
                elif first in _JOINS and open_[-1] > _CLAUSES.index("FROM"):
                    return False
        return True

    def _fields_kept(self) -> bool:
        """Whether the tree has each field the text names: ``uuid(a)`` is read as ``uuid()``."""
        kept: dict[str, int] = {}
        for node in self.tree.find_all(exp.Identifier, exp.Var):
            kept[node.name.lower()] = kept.get(node.name.lower(), 0) + 1
        for n, token in enumerate(self.every):
            name = token.text.lower()
            call = n + 1 < len(self.every) and self.every[n + 1].token_type == _T.L_PAREN
            if token.token_type in _NAMES and name in self.fields and not call:
                kept[name] = kept.get(name, 0) - 1
        return min(kept.values(), default=0) >= 0

    # places --------------------------------------------------------------------------------

    def _ends_operand(self, n: int) -> bool:
        return n >= 0 and self.text(n) not in _BEFORE

    def _depth(self, n: int) -> int:
        words = [self.text(k) for k in range(n)]
        return words.count("(") - words.count(")")

    def _clause(self, n: int) -> str:
        """The clause of the outermost SELECT that a place stands in."""
        depth, clause = 0, ""
        for k in range(n):
            word = self.text(k)
            depth += (word == "(") - (word == ")")
            if depth == 0 and word.split(" ")[0] in _CLAUSES and self.text(k - 1) != ".":
                clause = word.split(" ")[0]
        return clause

    def _close(self, n: int) -> int:
        """The place of the bracket that closes the one at ``n``."""
        depth = 0
        for k in range(n, len(self.tokens)):
            depth += (self.text(k) in ("(", "[", "{")) - (self.text(k) in (")", "]", "}"))
            if depth == 0:
                return k
        return len(self.tokens)

    def _start(self, n: int) -> int:
        """Where the operand that ends at ``n`` starts: a call with its name."""
        if self.text(n) != ")":
            return n
        depth = 0
        while n >= 0:
            depth += (self.text(n) == ")") - (self.text(n) == "(")
            if depth == 0:
                break
            n -= 1
        return n - 1 if self._ends_operand(n - 1) else n

    def _end(self, n: int) -> int:
        """The place after the operand that starts at ``n``."""
        while self.text(n) in ("+", "-"):
            n += 1
        opened = n if self.text(n) == "(" else n + 1
        return self._close(opened) + 1 if self.text(opened) == "(" else n + 1

    def _adds_up(self, start: int, end: int) -> bool:
        """Whether an aggregate is called between two places."""
        places = range(max(start, 0), end)
        return any(self.text(n) in _AGGREGATES and self.text(n + 1) == "(" for n in places)


_RANDOM = ("random", "rand")


def _outside_nested(tokens: list[Any]) -> Iterator[Any]:
    """The tokens, but for the inside of the nested queries of conditions."""
    sources = (_T.FROM, _T.JOIN, _T.COMMA, _T.ALIAS, _T.L_PAREN)
    inside, last = 0, None
    for n, token in enumerate(tokens):
        opens = token.token_type == _T.L_PAREN
        if inside:
            inside += opens - (token.token_type == _T.R_PAREN)
            if inside:
                continue
        elif opens and last is not None and last.token_type not in sources:
            after = tokens[n + 1].token_type if n + 1 < len(tokens) else None
            inside = int(after in (_T.SELECT, _T.WITH, _T.FROM))
        yield token
        last = token
