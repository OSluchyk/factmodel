"""What a text shows of the constants in it: whether two of them may be one value, and whether an
expression gives a new value each time it is read (D-079).

Two constants are taken for two values only where that is plain: two whole numbers, two days, two
names. What a function or an operator gives is never worked out here."""

import re
import unicodedata
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from itertools import combinations

import sqlglot
from sqlglot import exp

# functions that give another value at each call, by the parser's class or by name
_VOLATILE = (
    exp.Normal,
    exp.NextValueFor,
    exp.Rand,
    exp.Randn,
    exp.Randstr,
    exp.Seq1,
    exp.Seq2,
    exp.Seq4,
    exp.Seq8,
    exp.Uniform,
    exp.Zipf,
)
_VOLATILE_NAMES = {
    "clock_timestamp",
    "crypt_gen_random",
    "gen_random_bytes",
    "gen_random_uuid",
    "generate_uuid",
    "generateuuidv4",
    "monotonically_increasing_id",
    "newid",
    "newsequentialid",
    "nextval",
    "rand",
    "rand32",
    "rand64",
    "randbetween",
    "randcanonical",
    "random",
    "random_between",
    "random_bytes",
    "random_normal",
    "random_uuid",
    "randomblob",
    "randomuuid",
    "sys_guid",
    "timeofday",
    "uuid_generate_v1",
    "uuid_generate_v1mc",
    "uuid_generate_v4",
    "uuid_generate_v7",
    "uuid_short",
    "uuidv4",
    "uuidv7",
}
# what stands between the parentheses of a UUID(...): the parser leaves it out
_ARGUMENT = "the argument of a UUID"
_NUMBER = re.compile(r"[+-]?(\d{1,60}(\.\d{0,60})?|\.\d{1,60})([eE][+-]?\d{1,2})?", re.ASCII)
_DAY = re.compile(r"(\d{4}-\d\d-\d\d)(?:(?: +|T)(\d\d?:.*))?", re.ASCII)
_PLAIN_TIME = re.compile(r"([01]?\d|2[0-3]):\d\d(:\d\d)?", re.ASCII)
_UUID = re.compile(r"[0-9a-f]{32}", re.ASCII)
_SAME_WORD = ({"t", "true"}, {"f", "false"}, {"y", "yes"}, {"n", "no"})
# a FLOAT holds each whole number up to this one
_EXACT = 2**24
# more digits than these may be a date and a time in another spelling
_SHORT = 6
# how many different values of a list are compared with each other
_MOST = 50


def mark_uuids(tree: exp.Expr, sql: str) -> None:
    """Notes the argument of each ``UUID(...)``: the value is made from it, and one with none is a
    new value."""
    nodes = {node.meta.get("end"): node for node in tree.find_all(exp.Uuid)}
    if not nodes:
        return
    tokens = sqlglot.tokenize(sql)
    for i, token in enumerate(tokens):
        if (node := nodes.get(token.end)) is None:
            continue
        depth, inside = 0, []
        for after in tokens[i + 1 :]:
            if after.token_type in (sqlglot.TokenType.L_PAREN, sqlglot.TokenType.R_PAREN):
                depth += 1 if after.token_type == sqlglot.TokenType.L_PAREN else -1
            if depth == 0:
                break
            inside.append(after)
        if len(inside) > 1:  # the first is the parenthesis
            node.meta[_ARGUMENT] = sql[inside[1].start : inside[-1].end + 1]


def _argument(node: exp.Expr) -> str | None:
    found = node.meta.get(_ARGUMENT)
    return found if isinstance(found, str) else None


def is_volatile(node: exp.Expr) -> bool:
    """Whether the expression holds a function known to give another value at each call. One not
    known here is not: the text does not show what it gives."""
    return any(_gives_a_new_value(n) for n in node.walk())


def _gives_a_new_value(node: exp.Expr) -> bool:
    if isinstance(node, exp.Uuid):
        if (said := _argument(node)) is None:
            return node.this is None
        try:
            made_from = sqlglot.parse_one(said)
            mark_uuids(made_from, said)
            return is_volatile(made_from)
        except sqlglot.errors.SqlglotError:
            return False
    if isinstance(node, exp.Anonymous):
        name = str(node.this).lower()
        return name in _VOLATILE_NAMES or (name == "uuid" and not node.expressions)
    return isinstance(node, _VOLATILE)


def is_null(node: exp.Expr) -> bool:
    return isinstance(_without_casts(node)[0], exp.Null)


def may_be_one(values: Sequence[exp.Expr]) -> bool:
    """Whether these constants may all be one value: false where the text shows two."""
    if len(values) > 1 and any(is_volatile(v) for v in values):
        return False
    asked = [n for n, _ in map(_without_casts, values) if isinstance(n, exp.Placeholder)]
    if sum(n.this is None for n in asked) > 1:
        return False  # each ? is a value of its own
    shown = [v.unnest() for v in values if _is_shown(v)]
    return not any(
        _are_two(one, other) for one, other in combinations(list(dict.fromkeys(shown))[:_MOST], 2)
    )


# each is one value only with itself: another one may hold another value
_BY_NAME = (exp.Column, exp.Parameter, exp.SessionParameter, exp.Placeholder, exp.Query, exp.Values)


def _is_shown(node: exp.Expr) -> bool:
    """Whether it is a whole number, a text, or one of ``_BY_NAME``, perhaps in a cast. What a
    function or an operator gives, and any other literal, is not shown."""
    inner, _ = _without_casts(node)
    return isinstance(inner, _BY_NAME) or _value(inner) is not None


def _are_two(one: exp.Expr, other: exp.Expr) -> bool:
    (a, casts), (b, others) = _without_casts(one), _without_casts(other)
    if isinstance(a, _BY_NAME) or isinstance(b, _BY_NAME):
        return a != b
    x, y, casts = _value(a), _value(b), [*casts, *others]
    numbers = [_whole(v) if isinstance(v, str) else v for v in (x, y)]
    if numbers[0] is not None and numbers[1] is not None:
        # a text may be longer than its number: '0012'
        length = max(len(v if isinstance(v, str) else str(v)) for v in (x, y) if v is not None)
        return _are_two_numbers(numbers[0], numbers[1], length, casts)
    if not isinstance(x, str) or not isinstance(y, str):
        return False  # a number beside a word
    day, next_day = _day(x), _day(y)
    if day is not None and next_day is not None:
        return _are_two_days(day, next_day, casts)
    if day is not None or next_day is not None:
        return False
    return _are_two_texts(x, y, casts)


def _without_casts(node: exp.Expr) -> tuple[exp.Expr, list[exp.DataType]]:
    casts, node = [], node.unnest()
    while isinstance(node, exp.Cast):
        casts.append(node.args["to"])
        node = node.this.unnest()
    return node, casts


def _value(node: exp.Expr) -> int | str | None:
    """The value of a whole number, with its sign, or of a plain text."""
    if isinstance(node, exp.Neg):
        value = _value(node.this.unnest())
        return -value if isinstance(value, int) else None
    if isinstance(node, exp.National):
        return node.name
    if isinstance(node, exp.Literal):
        return node.name if node.is_string else _whole(node.name)
    return None


def _whole(text: str) -> int | None:
    if _NUMBER.fullmatch(text) is None:
        return None
    number = Decimal(text)
    return int(number) if number == number.to_integral_value() else None


def _are_two_numbers(a: int, b: int, length: int, casts: Sequence[exp.DataType]) -> bool:
    return a != b and all(
        _keeps_a_text(to, length)
        or to.is_type("int", "bigint", "decimal")
        or (to.is_type("float", "double", "smallint") and max(abs(a), abs(b)) <= _EXACT)
        for to in casts
    )


def _keeps_a_text(to: exp.DataType, length: int) -> bool:
    """Whether a cast to this type keeps a text of this length as it is."""
    if not to.is_type(*exp.DataType.TEXT_TYPES) or (
        to.is_type("char", "nchar") and not to.expressions and length > 1
    ):
        return False  # CHAR alone is CHAR(1)
    sizes = [n.name for n in to.find_all(exp.Literal)]
    return all(size.isdecimal() and int(size[:9]) >= length for size in sizes)


def _day(text: str) -> tuple[str, bool] | None:
    """The day a text begins with, and whether it has no more than a plain time: with a zone or a
    fraction, or at 24:00, it may be another day."""
    found = _DAY.fullmatch(text.rstrip())
    if found is None:
        return None
    return found[1], found[2] is None or _PLAIN_TIME.fullmatch(found[2]) is not None


def _are_two_days(
    one: tuple[str, bool], other: tuple[str, bool], casts: Sequence[exp.DataType]
) -> bool:
    """Two times of one day are one value in a column of dates."""
    clocks = (exp.DType.TIME, exp.DType.TIMETZ)
    dates = [t for t in exp.DataType.TEMPORAL_TYPES if t not in clocks]
    if not all(to.is_type(*dates) or _keeps_a_text(to, len("2024-01-31")) for to in casts):
        return False
    if one[1] and other[1]:
        return one[0] != other[0]
    try:
        days = [date.fromisoformat(day) for day, _ in (one, other)]
    except ValueError:  # 2024-02-31
        return False
    return abs((days[0] - days[1]).days) > 2


def _are_two_texts(a: str, b: str, casts: Sequence[exp.DataType]) -> bool:
    """Two UUIDs, two texts that begin with a letter, or two short ones with the same characters
    but for their digits. They are compared without letter case, accents and spaces at the end. A
    text that may be a time or a part of a number is not shown: '8:00' may be '08:00'."""
    longest = max(len(a), len(b))
    if not all(to.is_type("uuid") or _keeps_a_text(to, longest) for to in casts):
        return False
    a, b = _folded(a), _folded(b)
    ids = [_UUID.fullmatch(t.strip("{}").replace("-", "")) for t in (a, b)]
    if ids[0] is not None and ids[1] is not None:
        return ids[0][0] != ids[1][0]
    if a == b or any({a, b} <= words for words in _SAME_WORD):
        return False
    if ":" in a + b or _NUMBER.fullmatch(a) or _NUMBER.fullmatch(b):
        return False
    if a[:1].isalpha() and b[:1].isalpha():
        return True
    return _form(a) == _form(b) and _form(a).count("9") <= _SHORT


def _folded(text: str) -> str:
    parts = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in parts if not unicodedata.combining(c)).rstrip()


def _form(text: str) -> str:
    return re.sub(r"\d", "9", text)
