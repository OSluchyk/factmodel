"""The values of a statement of plain form (D-079): an expression that reads no column."""

import sqlglot
from sqlglot import exp

from factmodel.equivalence.words import Word, Words

_T = sqlglot.TokenType

# a unit that a call names without quotes, and where: DATEADD(month, -1, GETDATE())
_UNIT_FIRST = {  # with this many arguments the first is always one
    **dict.fromkeys(("DATEPART", "DATENAME", "DATE_PART", "DATETRUNC"), 2),
    **dict.fromkeys(("DATEADD", "DATEDIFF", "DATEDIFF_BIG", "DATE_BUCKET"), 3),
    **dict.fromkeys(("TIMEADD", "TIMEDIFF", "TIMESTAMPADD", "TIMESTAMPDIFF"), 3),
}
_UNIT_LAST = {
    *("DATE_TRUNC", "DATETIME_TRUNC", "TIMESTAMP_TRUNC", "TIME_TRUNC", "LAST_DAY", "DATE_DIFF"),
    *("DATETIME_DIFF", "TIMESTAMP_DIFF", "TIME_DIFF"),
}
_PARTS = {
    *("year", "quarter", "month", "week", "day", "hour", "minute", "second", "millisecond"),
    *("microsecond", "nanosecond", "decade", "century"),
}
_UNITS = {
    *_PARTS,
    *(f"{part}s" for part in _PARTS),
    *("isoyear", "isoweek", "iso_week", "dayofyear", "dayofweek", "weekday", "dow", "doy"),
    *("isodow", "epoch", "yy", "yyyy", "qq", "q", "mm", "m", "ww", "wk", "dd", "d", "dy", "y"),
    *("dw", "w", "hh", "mi", "n", "ss", "s", "ms", "mcs", "ns"),
}
# a call without parentheses that the parser reads as a column
_NO_PARENTHESES = {"SYSDATE", "SYSTIMESTAMP"}
_UUID = {"UUID", "GENERATE_UUID", "UUID_STRING"}
# what is no value, or none of the text: a value reads no column, and holds no nested query, no NULL
# and no window
_NO_VALUE = (
    *(exp.Column, exp.Query, exp.Null, exp.Window, exp.Star, exp.Tuple, exp.Any, exp.All),
    *(exp.Values, exp.Alias, exp.Escape, exp.Lambda),
)
_TESTS = (exp.Predicate, exp.Connector, exp.Not)


class NotListed(Exception):
    """A part of the statement is not on the list."""


def value(words: Words, alone: bool = True) -> exp.Expr:
    """The value that the words are, or ``NotListed``. ``alone``: it is a side of a term, where a
    test has parentheses around it: the engines read ``a = 1 IS TRUE`` as a test of ``a = 1``."""
    if words.is_number() and words.written.isdecimal():  # the parser is slow on a long list
        return exp.Literal(this=words.written, is_string=False)
    if not words:
        raise NotListed
    try:
        tree = sqlglot.parse_one(f"SELECT ({_readable(words)}) AS v")
    except sqlglot.errors.ParseError as error:
        raise NotListed from error
    outer = tree.selects[0].this if isinstance(tree, exp.Select) and tree.selects else None
    node: exp.Expr | None = outer.this if isinstance(outer, exp.Paren) else None
    if node is None or node.find(*_NO_VALUE) is not None:
        raise NotListed
    aggregates = [a for a in node.find_all(exp.AggFunc) if not a.args.get("expressions")]
    several = [c for c in node.find_all(exp.Anonymous) if c.name.upper() in ("ALL", "ANY", "SOME")]
    if aggregates or several:
        raise NotListed
    if alone and isinstance(node, _TESTS) and words.call() is None:
        raise NotListed
    return node


def unit(function: str, parts: list[Words]) -> int | None:
    """Which argument of a call is a unit and not a column."""
    if _UNIT_FIRST.get(function) == len(parts) and len(parts[0]) == 1 and parts[0][0].name:
        return 0
    if function in _UNIT_LAST and len(parts) > 1 and _is_unit(parts[-1]):
        named = any(
            len(p) == 1 and p.words[0].kind == _T.STRING and p.written.strip("'").lower() in _UNITS
            for p in parts[:-1]
        )  # DATE_TRUNC('week', day): the unit is there, so day is a column
        return None if named else len(parts) - 1
    return None


def _is_unit(words: Words) -> bool:
    if len(words) == 1:
        return not words[0].quoted and words[0].name in _UNITS
    return len(words) == 4 and words.call() is not None and words[0].text == "WEEK"  # WEEK(MONDAY)


def _readable(words: Words) -> str:
    """The text, with what the parser reads as a column or leaves out written so that it does not:
    a unit, a parameter (``$1``), a call without parentheses, the argument of ``uuid``."""
    out: dict[int, str] = {}
    for n, word in enumerate(words):
        if word.quoted:
            continue
        if word.kind == _T.VAR and word.text.startswith("$"):
            out[n] = "?"
        elif word.text in _NO_PARENTHESES:
            out[n] = "CURRENT_TIMESTAMP"
        elif n + 1 < len(words) and words[n + 1].text == "(":
            called = words[n : words.close(n + 1) + 1].call()
            if called is None:
                continue
            if called[0] in _UUID:
                out[n] = "UUID_OF"
            parts = called[1].split(",")
            if (at := unit(called[0], parts)) is not None:
                first = words.words.index(parts[at][0], n)
                out[first] = "'unit'"
                out |= dict.fromkeys(range(first + 1, first + len(parts[at])), "")
    return _join(words, out)


def _join(words: Words, instead: dict[int, str]) -> str:
    def text(n: int, word: Word) -> str:
        return instead.get(n, words.sql[word.start : word.end])

    parts = []
    for n, word in enumerate(words):
        between = words.sql[words[n - 1].end : word.start] if n else ""
        parts += [between, text(n, word)]
    return "".join(parts)
