"""What a text shows of the constants in it: whether two of them may be one value, and whether an
expression gives a new value each time it is read (D-079).

Only values that are written out are compared: numbers, texts, dates, and a column, a variable or a
nested query by its text. What a function or an operator gives is never worked out here."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal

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
_NUMBER = re.compile(r"\s*([+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d{1,3})?)\s*", re.ASCII)
_SHORT_DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})(.*)", re.ASCII | re.DOTALL)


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
            return is_volatile(sqlglot.parse_one(said))
        except sqlglot.errors.SqlglotError:
            return False
    if isinstance(node, exp.Anonymous):
        name = str(node.this).lower()
        return name in _VOLATILE_NAMES or (name == "uuid" and not node.expressions)
    if isinstance(node, exp.Column):
        return node.name.lower() == "nextval"  # <sequence>.nextval
    return isinstance(node, _VOLATILE)


def is_null(node: exp.Expr) -> bool:
    return isinstance(_read(node).node, exp.Null)


def unnamed(node: exp.Expr) -> bool:
    """Whether a ``?`` stands in it: each is a value of its own."""
    return any(p.this is None for p in node.find_all(exp.Placeholder))


def may_be_one(values: Sequence[exp.Expr]) -> bool:
    """Whether these constants may all be one value: false where the text shows two."""
    if len(values) > 1 and any(is_volatile(v) or unnamed(v) for v in values):
        return False
    written = [w for w in map(_read, values) if isinstance(w.node, _WRITTEN)]
    return all(_may_be_equal(written[0], other) for other in written[1:])


# what shows its value, or shows by its text that it is another one
_WRITTEN = (
    exp.Literal,
    exp.Boolean,
    exp.Column,
    exp.Parameter,
    exp.SessionParameter,
    exp.Placeholder,
    exp.Query,
)


@dataclass(frozen=True)
class _Written:
    """An expression without its parentheses, casts and minus signs. ``value``: that of a number
    or a text, with its sign."""

    node: exp.Expr
    value: Decimal | str | None
    casts: tuple[exp.DataType, ...]


def _read(node: exp.Expr) -> _Written:
    casts: list[exp.DataType] = []
    minus, signed = False, node.unnest()
    while isinstance(signed, exp.Cast | exp.Date | exp.Neg | exp.National):
        if isinstance(signed, exp.Neg):
            minus = not minus
        elif isinstance(signed, exp.National):
            signed = exp.Literal.string(signed.name)
            break
        elif isinstance(signed, exp.Date):
            if signed.this is None or any(v for k, v in signed.args.items() if k != "this"):
                break
            casts.append(exp.DataType.build("date"))
        else:
            casts.append(signed.args["to"])
        signed = signed.this.unnest()
    value: Decimal | str | None = None
    if isinstance(signed, exp.Boolean):
        value = Decimal(int(signed.this))
    elif isinstance(signed, exp.Literal):
        value = signed.name if signed.is_string else _number(signed.name)
    if minus:
        value = value.copy_negate() if isinstance(value, Decimal) else None
    if value is None and (minus or isinstance(signed, exp.Literal)):
        signed = exp.Neg(this=signed.copy())  # an operator on what is no number
    return _Written(signed, value, tuple(casts))


def _may_be_equal(one: _Written, other: _Written) -> bool:
    a, b, casts = one.value, other.value, (*one.casts, *other.casts)
    if a is None or b is None:
        return one.node == other.node
    if isinstance(a, str) and isinstance(b, str):
        return _texts_may_be_equal(a, b, casts)
    if isinstance(one.node, exp.Boolean) != isinstance(other.node, exp.Boolean):
        return isinstance(a, str) or isinstance(b, str) or a == b  # TRUE beside 'yes'
    numbers = [_number(v) if isinstance(v, str) else v for v in (a, b)]
    if numbers[0] is None or numbers[1] is None:
        return False
    return _numbers_may_be_equal(numbers[0], numbers[1], casts)


def _numbers_may_be_equal(a: Decimal, b: Decimal, casts: Sequence[exp.DataType]) -> bool:
    # a cast to a type with fewer digits rounds or cuts
    drops = any(
        to.is_type(*exp.DataType.NUMERIC_TYPES) and not to.is_type("float", "double")
        for to in casts
    )
    return a == b or (drops and a - 1 < b < a + 1)


def _texts_may_be_equal(a: str, b: str, casts: Sequence[exp.DataType]) -> bool:
    """Two texts are one value where they are the same, and may be where they are one number or
    one time: the type of the column decides."""
    if a == b or (casts and a.casefold() == b.casefold()):
        return True
    numbers, times = (_number(a), _number(b)), (_time(a), _time(b))
    if numbers[0] is not None and numbers[1] is not None:
        return _numbers_may_be_equal(numbers[0], numbers[1], casts) or (
            times[0] is not None and times[0] == times[1]
        )
    if times[0] is not None and times[1] is not None:
        days = [t.date() if isinstance(t, datetime) else t for t in times]
        return times[0] == times[1] or (
            any(to.is_type("date") for to in casts) and days[0] == days[1]
        )
    if any(to.is_type(*exp.DataType.TEMPORAL_TYPES) for to in casts):
        return True  # a time in words this module does not read
    lengths = [int(n.name) for to in casts for n in to.find_all(exp.Literal) if n.is_int]
    return any(a[:n] == b[:n] for n in lengths)  # VARCHAR(3)


def _number(text: str) -> Decimal | None:
    found = _NUMBER.fullmatch(text)
    return Decimal(found[1]) if found is not None else None


def _time(text: str) -> datetime | time | None:
    short = _SHORT_DATE.fullmatch(text)
    if short is not None:  # 2024-1-1
        text = f"{short[1]}-{short[2]:0>2}-{short[3]:0>2}{short[4]}"
    for read in (datetime.fromisoformat, time.fromisoformat):
        try:
            return read(text)
        except ValueError:
            continue
    return None
