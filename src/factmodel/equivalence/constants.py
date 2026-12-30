"""What a text shows of the constants in it: whether two of them may be one value, and whether an
expression gives a new value each time it is read (D-079).

Two constants are taken for two values only where the text shows it for a column of any type. What
a function or an operator gives is never worked out here."""

import re
from collections.abc import Sequence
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
_DATE = re.compile(r"\d{4}-\d\d-\d\d", re.ASCII)
_DATE_TIME = re.compile(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d(:\d\d)?", re.ASCII)
_BOOLEAN = {"t", "true", "y", "yes", "on", "f", "false", "n", "no", "off"}
# a FLOAT holds each whole number up to this one
_EXACT = 2**24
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


def unnamed(node: exp.Expr) -> bool:
    """Whether a ``?`` stands in it: each is a value of its own."""
    return any(p.this is None for p in node.find_all(exp.Placeholder))


def may_be_one(values: Sequence[exp.Expr]) -> bool:
    """Whether these constants may all be one value: false only where the text shows two."""
    if len(values) > 1 and any(is_volatile(v) or unnamed(v) for v in values):
        return False
    different = list(dict.fromkeys(value.unnest() for value in values))[:_MOST]
    return not any(_are_two(one, other) for one, other in combinations(different, 2))


# each is one value only with itself: another one may hold another value
_BY_NAME = (exp.Column, exp.Parameter, exp.SessionParameter, exp.Placeholder, exp.Query)


def _are_two(one: exp.Expr, other: exp.Expr) -> bool:
    """Whether the text shows two values. It does not for a function, an operator, a literal of
    another kind than a decimal number or a plain text, or a cast that may drop a part."""
    (a, casts), (b, others) = _without_casts(one), _without_casts(other)
    shown = [isinstance(n, _BY_NAME) or _value(n) is not None for n in (a, b)]
    if not all(shown):
        return False
    if isinstance(a, _BY_NAME) or isinstance(b, _BY_NAME):
        return a != b
    x, y, casts = _value(a), _value(b), [*casts, *others]
    if isinstance(x, str) and isinstance(y, str) and not (_is_number(x) and _is_number(y)):
        return _are_two_texts(x, y, casts)
    if not all(isinstance(v, Decimal) or _is_number(v) for v in (x, y) if v is not None):
        return False  # a number beside a word
    return _are_two_numbers(Decimal(x or 0), Decimal(y or 0), casts)


def _without_casts(node: exp.Expr) -> tuple[exp.Expr, list[exp.DataType]]:
    casts, node = [], node.unnest()
    while isinstance(node, exp.Cast):
        casts.append(node.args["to"])
        node = node.this.unnest()
    return node, casts


def _value(node: exp.Expr) -> Decimal | str | None:
    """The value of a decimal number, with its sign, or of a plain text."""
    if isinstance(node, exp.Neg):
        value = _value(node.this.unnest())
        return value.copy_negate() if isinstance(value, Decimal) else None
    if isinstance(node, exp.National):
        return node.name
    if isinstance(node, exp.Literal):
        if node.is_string:
            return node.name
        return Decimal(node.name) if _is_number(node.name) else None
    return None


def _is_number(text: str) -> bool:
    return _NUMBER.fullmatch(text) is not None


def _are_two_numbers(a: Decimal, b: Decimal, casts: Sequence[exp.DataType]) -> bool:
    if not casts:
        return a != b
    known = (*exp.DataType.NUMERIC_TYPES, *exp.DataType.TEXT_TYPES)
    if not all(to.is_type(*known) and not to.find(exp.Neg) for to in casts):
        return False
    if any(to.is_type(*exp.DataType.TEXT_TYPES) and to.expressions for to in casts):
        return False  # VARCHAR(1)
    if max(abs(a), abs(b)) > _EXACT:
        return False
    # a part after the point may be rounded or cut
    return a != b if a % 1 == 0 == b % 1 else abs(a - b) > 1


def _are_two_texts(a: str, b: str, casts: Sequence[exp.DataType]) -> bool:
    """Whether two texts are two values in a column of any type: two dates, or two texts of one
    form, or two that begin with a letter."""
    if _plain(a) == _plain(b):
        return False  # by letter case, a space at the end or the hyphens of a UUID
    if _DATE.fullmatch(a) or _DATE_TIME.fullmatch(a):
        if not (_DATE.fullmatch(b) or _DATE_TIME.fullmatch(b)):
            return False
        if not all(to.is_type("date", "timestamp", "datetime", "text", "varchar") for to in casts):
            return False
        if any(to.is_type("text", "varchar") and to.expressions for to in casts):
            return False
        if any(to.is_type("date") for to in casts):
            return a[:10] != b[:10]
        return _moment(a) != _moment(b)
    longest = max(len(a), len(b))
    for to in casts:
        lengths = [n.name for n in to.find_all(exp.Literal)]
        if not to.is_type("uuid", *exp.DataType.TEXT_TYPES) or any(
            not n.isdecimal() or int(n[:9]) < longest for n in lengths
        ):
            return False
    if a[:1].isalpha() and b[:1].isalpha():
        return not {a.casefold(), b.casefold()} <= _BOOLEAN
    return _form(a) == _form(b)


def _plain(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


def _form(text: str) -> str:
    return "".join("9" if c.isalnum() else c for c in text)


def _moment(text: str) -> str:
    text = text.replace("T", " ")
    return text + " 00:00:00"[len(text) - 10 :]
