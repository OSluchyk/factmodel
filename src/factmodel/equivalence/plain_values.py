"""The values of a statement of plain form (D-079), read word by word by a closed list of forms, and
what the text shows of each: the value itself, that each row may have another one, or neither."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

from factmodel.equivalence.words import Words

# a number, a truth value or a text; or a call that gives the same for the same arguments
Shown = tuple[object, ...]

# the two closed lists of D-079: ABS gives the same for the same argument, RANDOM and RAND may give
# another value for each row
_SAME = {"abs"}
_ANOTHER = {"random", "rand"}

AGGREGATES = {"count", "sum", "avg", "total", "min", "max"}
_NOW = {"CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP"}
_TYPED = {"DATE", "TIME", "TIMESTAMP"}
_UNITS = {
    *("YEAR", "QUARTER", "MONTH", "WEEK", "DAY", "HOUR", "MINUTE", "SECOND", "MILLISECOND"),
    "MICROSECOND",
}
_NUMBER = re.compile(r"(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?", re.ASCII)
_SMALL = re.compile(r"[\d.]{1,999}([eE][+-]?\d{1,3})?", re.ASCII)  # one that is worked out
_PARAMETER = re.compile(r"\?|[:@][A-Za-z_][A-Za-z0-9_]*|\$[0-9]+")


class NotListed(Exception):
    """A part of the statement is not on the list."""


@dataclass(frozen=True)
class Value:
    shown: Shown | None = None  # where it is the same for each row. Two are one when they are equal
    may_change: bool = False  # it holds a function that may give another value for each row


IsColumn = Callable[[list[str]], bool]  # whether the parts of a name name a column of a source


def value(words: Words, is_column: IsColumn) -> Value:
    """The value that the words are, or ``NotListed``."""
    return _Reader(is_column, None).expression(words)


def output(words: Words, is_column: IsColumn, aggregate: Callable[[Words], None]) -> None:
    """Reads an expression over values and aggregates, or raises ``NotListed``. ``aggregate`` reads
    a call of one of ``AGGREGATES`` with one argument or none."""
    _Reader(is_column, aggregate).expression(words)


class _Reader:
    def __init__(self, is_column: IsColumn, aggregate: Callable[[Words], None] | None) -> None:
        self.is_column, self.aggregate = is_column, aggregate

    def expression(self, words: Words) -> Value:
        """Operands with ``+ - * / %`` between them, and ``||`` between values."""
        operands, operators = words.operands()
        if "||" in operators and self.aggregate is not None:
            return value(words, self.is_column)
        read = [self.signed(operand) for operand in operands]
        change = any(one.may_change for one in read)
        if len(read) == 1:
            return read[0]
        numbers = [_number(one) for one in read]
        if None in numbers or not set(operators) <= {"+", "-", "*"}:
            return Value(may_change=change)
        total, term = Fraction(0), numbers[0] or Fraction(0)
        for operator, number in zip(operators, numbers[1:], strict=True):
            if operator == "*":
                term *= number or 0
            else:
                total, term = total + term, (number or Fraction(0)) * (1 if operator == "+" else -1)
        return Value(("number", total + term), change)

    def signed(self, words: Words) -> Value:
        sign, signs = 1, 0
        while words.starts("+", "-"):
            sign, signs, words = sign * (-1 if words.starts("-") else 1), signs + 1, words[1:]
        one = self.operand(words)
        if not signs:
            return one
        number = _number(one)
        return Value(None if number is None else ("number", number * sign), one.may_change)

    def operand(self, words: Words) -> Value:
        if not words:
            raise NotListed
        first, *types = words.split("::")
        if types:
            if not all(map(_is_type, types)):
                raise NotListed
            return Value(may_change=self.operand(first).may_change)
        if words.starts("(") and words.close(0) == len(words) - 1:
            return self.expression(words[1:-1])
        if len(words) == 1 or words[0].text in ("INTERVAL", ":", "@", *_TYPED):
            found = self.literal(words)
            if found is not None:
                return found
        return self.call(words)

    def literal(self, words: Words) -> Value | None:
        text, written = words[0].text, words.written
        if len(words) == 1:
            if _NUMBER.fullmatch(written):
                small = _SMALL.fullmatch(written)
                return Value(("number", Fraction(written)) if small else None)
            if words[0].is_text and written.startswith("'"):
                return Value(("text", written))
            if text in ("TRUE", "FALSE"):
                return Value(("truth", text == "TRUE"))
            if text in _NOW and not self.is_column([text.lower()]):
                return Value()
        if _PARAMETER.fullmatch(written):
            return Value()
        if text in _TYPED and len(words) == 2 and words[1].is_text:
            return Value()
        if text == "INTERVAL":
            rest = words[1:]
            if rest.starts("+", "-") and len(rest) == 2 and self.is_column(["interval"]):
                return None  # the column less a number
            if rest and rest[-1].text.removesuffix("S") in _UNITS:
                rest = rest[:-1]
            if len(rest) == 1 and rest[0].is_text:
                return Value()
            if rest.starts("+", "-"):
                rest = rest[1:]
            if len(rest) == 1 and _NUMBER.fullmatch(rest.written):
                return Value()
        return None

    def call(self, words: Words) -> Value:
        called = words.call()
        if called is None:
            raise NotListed
        name, inside = called
        plain = len(name) == 1 and not name[0].quoted
        if plain and name[0].text == "CAST":
            of, type_ = inside.cut("AS")
            if type_ is None or not _is_type(type_):
                raise NotListed
            return Value(may_change=self.expression(of).may_change)
        if len(name) > 1 and self.is_column([part.name or "" for part in name[:-1]]):
            raise NotListed  # i.BillingCountry.upper()
        parts = inside.split(",") if inside else []
        if name[-1].name in AGGREGATES and len(parts) < 2:
            if self.aggregate is None:
                raise NotListed
            self.aggregate(words)
            return Value()
        read = [self.expression(part) for part in parts]
        change = name[-1].name in _ANOTHER or any(one.may_change for one in read)
        if not plain or name[0].name not in _SAME or len(read) != 1 or read[0].shown is None:
            return Value(may_change=change)
        number = _number(read[0])
        shown = ("number", abs(number)) if number is not None else ("abs", read[0].shown)
        return Value(shown, change)


def _number(one: Value) -> Fraction | None:
    found = one.shown[1] if one.shown is not None and one.shown[0] == "number" else None
    return found if isinstance(found, Fraction) else None


def _is_type(words: Words) -> bool:
    """One word, DOUBLE PRECISION or CHARACTER VARYING, with or without one or two numbers in
    parentheses; or TIME or TIMESTAMP, WITH or WITHOUT TIME ZONE."""
    written = [None if w.quoted else (w.name or w.text.lower()) for w in words]
    if written[-3:] in (["with", "time", "zone"], ["without", "time", "zone"]):
        names, numbers = written[:1], written[1:-3]
        most = 1
        if names not in (["time"], ["timestamp"]):
            return False
    else:
        two = written[:2] in (["double", "precision"], ["character", "varying"])
        names, numbers = written[: 2 if two else 1], written[2 if two else 1 :]
        most = 2
        joined = names in (["double precision"], ["character varying"])
        if not names or names[0] is None or not (joined or words[0].name):
            return False
    if not numbers:
        return True
    inside = numbers[1:-1]
    return (
        numbers[0] == "("
        and numbers[-1] == ")"
        and len(inside) in (1, 3)[:most]
        and all(n is not None and n.isdecimal() for n in inside[::2])
        and inside[1:2] in ([], [","])
    )
