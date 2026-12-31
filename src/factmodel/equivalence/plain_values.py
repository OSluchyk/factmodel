"""The values of a statement of plain form (D-079), read word by word by a closed list of forms, and
what the text shows of each: the value itself, that each row may have another one, or neither."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

from factmodel.equivalence.words import NUMBER, Words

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
_SMALL = re.compile(r"[\d.]{1,999}([eE][+-]?\d{1,3})?", re.ASCII)  # one that is worked out
_PARAMETER = re.compile(r"\?|[:@][A-Za-z_][A-Za-z0-9_]*|\$[0-9]+")


class NotListed(Exception):
    """A part of the statement is not on the list."""


@dataclass(frozen=True)
class Value:
    shown: Shown | None = None  # where it is the same for each row. Two are one when they are equal
    may_change: bool = False  # it holds a function that may give another value for each row


IsColumn = Callable[[list[str]], bool]  # whether the parts of a name name a column of a source
_ANY_SIZE = 100_000  # bits of a number that is still worked out


def value(words: Words, is_column: IsColumn) -> Value:
    """The value that the words are, or ``NotListed``."""
    reader = _Reader(words, is_column, None)
    found = reader.expression()
    if reader.at < len(words):
        raise NotListed
    return found


def output(words: Words, is_column: IsColumn, aggregate: Callable[[Words], None]) -> Words:
    """Reads an expression over values and aggregates, and gives the words after it, or raises
    ``NotListed``. ``aggregate`` reads a call of one of ``AGGREGATES`` with one argument or none."""
    reader = _Reader(words, is_column, aggregate)
    reader.expression()
    return words[reader.at :]


class _Reader:
    """Reads the words from left to right, each form up to its last word."""

    def __init__(
        self, words: Words, is_column: IsColumn, aggregate: Callable[[Words], None] | None
    ) -> None:
        self.words, self.is_column, self.aggregate = words, is_column, aggregate
        self.at = 0
        self.aggregates = 0  # read so far

    def next_is(self, *texts: str, after: int = 0) -> bool:
        at = self.at + after
        return at < len(self.words) and self.words[at].text in texts

    def take(self, *texts: str) -> str | None:
        """Goes past the next word where it is one of these."""
        if not self.next_is(*texts):
            return None
        self.at += 1
        return self.words[self.at - 1].text

    def expect(self, text: str) -> None:
        if self.take(text) is None:
            raise NotListed

    def expression(self) -> Value:
        """Operands with ``+ - * / %`` between them, and ``||`` between values."""
        aggregates, operators = self.aggregates, []
        read = [self.operand()]
        while operator := self.take("+", "-", "*", "/", "%", "||"):
            operators.append(operator)
            read.append(self.operand())
        if "||" in operators and self.aggregates > aggregates:
            raise NotListed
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
            if max(abs(term.numerator), term.denominator, total.denominator) >> _ANY_SIZE:
                return Value(may_change=change)
        return Value(("number", total + term), change)

    def operand(self) -> Value:
        """A form with the signs before it and each ``::<type>`` after it."""
        sign, signs = 1, 0
        while taken := self.take("+", "-"):
            sign, signs = sign * (-1 if taken == "-" else 1), signs + 1
        one = self.form()
        while self.take("::"):
            self.type_()
            one = Value(may_change=one.may_change)
        if not signs:
            return one
        number = _number(one)
        return Value(None if number is None else ("number", number * sign), one.may_change)

    def form(self) -> Value:
        if self.take("("):
            one = self.expression()
            self.expect(")")
            return one
        if self.at >= len(self.words):
            raise NotListed
        for length in (1, 2):  # a parameter is of one word or of two
            if _PARAMETER.fullmatch(self.words[self.at : self.at + length].written):
                self.at += length
                return Value()
        word, called = self.words[self.at], self.next_is("(", after=1)
        text, written = word.text, self.words[self.at : self.at + 1].written
        self.at += 1
        if word.is_number and NUMBER.fullmatch(written):
            return Value(("number", Fraction(written)) if _SMALL.fullmatch(written) else None)
        if word.is_text and written.startswith("'"):
            return Value(("text", written))
        if text in ("TRUE", "FALSE"):
            return Value(("truth", text == "TRUE"))
        if text in _NOW and not called and not self.is_column([text.lower()]):
            return Value()
        if text in _TYPED and self.take_text():
            return Value()
        if text == "INTERVAL" and not called:
            return self.interval()
        self.at -= 1
        return self.call()

    def take_text(self) -> bool:
        found = self.at < len(self.words) and self.words[self.at].is_text
        self.at += found
        return found

    def interval(self) -> Value:
        signed = self.take("+", "-") is not None
        if not ((not signed and self.take_text()) or self.take_number()):
            raise NotListed
        if self.at < len(self.words) and self.words[self.at].text.removesuffix("S") in _UNITS:
            self.at += 1
        elif signed and self.is_column(["interval"]):
            raise NotListed  # the column and a number
        return Value()

    def take_number(self) -> bool:
        found = NUMBER.fullmatch(self.words[self.at : self.at + 1].written) is not None
        self.at += found
        return found

    def type_(self) -> None:
        """One word, DOUBLE PRECISION or CHARACTER VARYING, with or without one or two numbers in
        parentheses; or TIME or TIMESTAMP, WITH or WITHOUT TIME ZONE."""
        first = self.words[self.at : self.at + 1]
        self.at += 1
        if not first or first[0].quoted:
            raise NotListed
        name = first[0].name
        if name is None and first[0].text not in ("DOUBLE PRECISION", "CHARACTER VARYING"):
            raise NotListed
        # they are two words where a comment parts them
        if (name, self.next_is("PRECISION"), self.next_is("VARYING")) in (
            ("double", True, False),
            ("character", False, True),
        ):
            self.at += 1
        elif self.next_is("CHAR", "CHARACTER", "VARCHAR", "VARYING"):
            raise NotListed  # LONG VARCHAR, and no alias of that name
        numbers = 0
        if self.take("("):
            while numbers == 0 or (numbers == 1 and self.take(",")):
                if not self.words[self.at : self.at + 1].written.isdecimal():
                    raise NotListed
                self.at, numbers = self.at + 1, numbers + 1
            self.expect(")")
        zone = [word.text for word in self.words[self.at : self.at + 3]]
        if name in ("time", "timestamp") and numbers < 2 and zone[:1] in (["WITH"], ["WITHOUT"]):
            if zone[1:] != ["TIME", "ZONE"]:
                raise NotListed
            self.at += 3

    def call(self) -> Value:
        start = self.at
        while self.next_is(".", after=1):
            self.at += 2
        name = self.words[start : self.at + 1]
        end = self.words.close(self.at + 1) if self.next_is("(", after=1) else 0
        called = self.words[start : end + 1].call() if end else None
        if called is None:
            raise NotListed
        self.at += 2
        parts = [part.name or "" for part in called[0]]
        if name.starts("CAST") and len(name) == 1:
            one = self.expression()
            self.expect("AS")
            self.type_()
            self.expect(")")
            return Value(may_change=one.may_change)
        if len(parts) > 1 and self.is_column(parts[:-1]):
            raise NotListed  # i.BillingCountry.upper()
        if parts[-1] in AGGREGATES and len(called[1].split(",")) < 2:
            if self.aggregate is None:
                raise NotListed
            self.aggregate(self.words[start : end + 1])
            self.aggregates += 1
            self.at = end + 1
            return Value()
        read: list[Value] = []
        while (not read and not self.next_is(")")) or (read and self.take(",")):
            read.append(self.expression())
        self.expect(")")
        change = parts[-1] in _ANOTHER or any(one.may_change for one in read)
        own = len(parts) == 1 and not name[0].quoted  # of the engine, and of no schema
        if not own or parts[0] not in _SAME or len(read) != 1 or read[0].shown is None:
            return Value(may_change=change)
        number = _number(read[0])
        shown = ("number", abs(number)) if number is not None else ("abs", read[0].shown)
        return Value(shown, change)


def _number(one: Value) -> Fraction | None:
    found = one.shown[1] if one.shown is not None and one.shown[0] == "number" else None
    return found if isinstance(found, Fraction) else None
