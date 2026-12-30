"""What a text shows of the constants in it: whether two of them may be one value, and whether an
expression gives a new value each time it is read (D-079)."""

import re
from collections.abc import Sequence
from datetime import datetime
from decimal import Context, Decimal, DivisionByZero, InvalidOperation, Overflow
from itertools import combinations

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
# the text between the parentheses of a UUID(...), which the parser leaves out
_ARGUMENT = "the argument of a UUID"
_NUMBER = re.compile(r"\s*[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d{1,3})?\s*", re.ASCII)
_SHORT_DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})(.*)", re.ASCII | re.DOTALL)
_PLAIN = Context(prec=60, traps=[InvalidOperation, DivisionByZero, Overflow])


def mark_uuids(tree: exp.Expr, sql: str) -> None:
    """Notes what stands in each ``UUID('...')``: it is made from that, and one with nothing in it
    is a new value."""
    for node in tree.find_all(exp.Uuid):
        end = node.meta.get("end")
        said = re.match(r"\s*\(([^)]*)\)", sql[end + 1 :]) if isinstance(end, int) else None
        if said is not None and said[1].strip():
            node.meta[_ARGUMENT] = said[1].strip()


def is_volatile(node: exp.Expr) -> bool:
    """Whether the expression holds a function known to give another value at each call. One not
    known here is not: the text does not show what it gives."""
    return any(
        isinstance(n, _VOLATILE)
        or (isinstance(n, exp.Uuid) and n.this is None and _ARGUMENT not in n.meta)
        or (isinstance(n, exp.Anonymous) and str(n.this).lower() in _VOLATILE_NAMES)
        or (isinstance(n, exp.Column) and n.name.lower() == "nextval")  # <sequence>.nextval
        for n in node.walk()
    )


def is_null(node: exp.Expr) -> bool:
    node = node.unnest()
    while isinstance(node, exp.Cast):
        node = node.this.unnest()
    return isinstance(node, exp.Null)


def may_be_one(values: Sequence[exp.Expr]) -> bool:
    """Whether these constants may all be one value: false where the text shows two. Numbers,
    texts, dates and arithmetic on them are compared by value. Two columns, variables or nested
    queries are two values, since they may differ. The value of a function, or of an operator not
    known here, is not shown."""
    if len(values) > 1 and any(is_volatile(v) or _unnamed(v) for v in values):
        return False
    return all(_may_be_equal(one, other) for one, other in combinations(values, 2))


def _unnamed(node: exp.Expr) -> bool:
    """Whether a ``?`` stands in it: each is a value of its own."""
    return any(p.this is None for p in node.find_all(exp.Placeholder))


def _may_be_equal(one: exp.Expr, other: exp.Expr) -> bool:
    one, other = one.unnest(), other.unnest()
    if one == other:
        said = [[n.meta.get(_ARGUMENT) for n in v.find_all(exp.Uuid)] for v in (one, other)]
        return said[0] == said[1]
    a, b = _value(one), _value(other)
    if a is not None and b is not None:
        return _equal(a, b)
    base, moved = _steps(one)
    beside, moved_too = _steps(other)
    if base is not None and base == beside:
        # CURRENT_DATE - 7 beside CURRENT_DATE: two values, where the units can be compared
        return moved == moved_too or bool(moved and moved_too and moved.keys() != moved_too.keys())
    unlike = (exp.Query, exp.Column, exp.Parameter, exp.SessionParameter, exp.Placeholder)
    return one.find(*unlike) is None and other.find(*unlike) is None


def _equal(a: Decimal | str, b: Decimal | str) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        times = _time(a), _time(b)
        return a == b or (times[0] is not None and times[0] == times[1])
    numbers = [_number(v) if isinstance(v, str) else v for v in (a, b)]
    return numbers[0] is not None and numbers[0] == numbers[1]  # '1' beside 1


def _value(node: exp.Expr) -> Decimal | str | None:
    """The value of a number, a text, a cast of one or plain arithmetic; None for all else, and
    where engines differ in it."""
    node = node.unnest()
    if isinstance(node, exp.Boolean):
        return Decimal(int(node.this))
    if isinstance(node, exp.Literal):
        return node.name if node.is_string else _number(node.name)
    if isinstance(node, exp.Cast | exp.Date):
        return _cast(node)
    if isinstance(node, exp.Neg):
        value = _value(node.this)
        return -value if isinstance(value, Decimal) else None
    if not isinstance(node, exp.Add | exp.Sub | exp.Mul | exp.Div | exp.Mod | exp.DPipe):
        return None
    a, b = _value(node.this), _value(node.expression)
    if isinstance(node, exp.DPipe):
        return a + b if isinstance(a, str) and isinstance(b, str) else None
    if not isinstance(a, Decimal) or not isinstance(b, Decimal):
        return None
    try:
        if isinstance(node, exp.Add):
            return _PLAIN.add(a, b)
        if isinstance(node, exp.Sub):
            return _PLAIN.subtract(a, b)
        if isinstance(node, exp.Mul):
            return _PLAIN.multiply(a, b)
        rest = _PLAIN.remainder(a, b)
        if isinstance(node, exp.Mod):
            return rest
        return _PLAIN.divide(a, b) if rest == 0 else None  # 1 / 2 is 0 or 0.5
    except ArithmeticError:
        return None


def _cast(node: exp.Expr) -> Decimal | str | None:
    value = _value(node.this) if node.this is not None else None
    if value is None or any(v for k, v in node.args.items() if k not in ("this", "to")):
        return None
    to = exp.DataType.build("date") if isinstance(node, exp.Date) else node.args["to"]
    if to.is_type("date"):
        time = _time(value) if isinstance(value, str) else None
        return time.date().isoformat() if time is not None else None
    if to.is_type(*exp.DataType.NUMERIC_TYPES):
        number = _number(value) if isinstance(value, str) else value
        whole = number is not None and number == number.to_integral_value()
        exact = to.is_type("float", "double")
        return number if whole or exact else None  # what is left of 1.5 depends on the engine
    if isinstance(value, str) and not to.expressions:
        texts = (*exp.DataType.TEXT_TYPES, *exp.DataType.TEMPORAL_TYPES)
        return value if to.is_type(*texts) else None
    return None


def _number(text: str) -> Decimal | None:
    return Decimal(text.strip()) if _NUMBER.fullmatch(text) else None


def _time(text: str) -> datetime | None:
    short = _SHORT_DATE.fullmatch(text)
    if short is not None:  # 2024-1-1
        text = f"{short[1]}-{short[2]:0>2}-{short[3]:0>2}{short[4]}"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _steps(node: exp.Expr) -> tuple[exp.Expr | None, dict[str, Decimal]]:
    """An expression as another one with numbers or intervals added, by unit."""
    moved: dict[str, Decimal] = {}
    node = node.unnest()
    while isinstance(node, exp.Add | exp.Sub):
        left, right = node.this.unnest(), node.expression.unnest()
        if isinstance(node, exp.Add) and _step(left) is not None:
            left, right = right, left
        step = _step(right)
        if step is None:
            break
        unit, value = step
        moved[unit] = moved.get(unit, Decimal(0)) + (-value if isinstance(node, exp.Sub) else value)
        node = left
    return node, {unit: value for unit, value in moved.items() if value}


def _step(node: exp.Expr) -> tuple[str, Decimal] | None:
    unit = ""
    if isinstance(node, exp.Interval):
        if node.this is None or node.args.get("unit") is None:
            return None
        unit, node = str(node.args["unit"]).lower().rstrip("s"), node.this
    value = _value(node)
    value = _number(value) if isinstance(value, str) else value
    return (unit, value) if value is not None else None
