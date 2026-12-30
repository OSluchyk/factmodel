"""What a text shows of the constants in it: whether two of them may be one value, and whether an
expression gives a new value each time it is read (D-079)."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation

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
    "newid",
    "newsequentialid",
    "nextval",
    "random_bytes",
    "random_normal",
    "randomblob",
    "sys_guid",
    "timeofday",
    "uuid_generate_v1",
    "uuid_generate_v1mc",
    "uuid_generate_v4",
    "uuid_short",
    "uuidv4",
    "uuidv7",
}


def is_volatile(node: exp.Expr) -> bool:
    """Whether the expression holds a function known to give another value at each call. One the
    parser does not know is not: the text does not show what it gives."""
    return any(
        isinstance(n, _VOLATILE)
        or (isinstance(n, exp.Uuid) and n.this is None)  # with an argument it is made from that
        or (isinstance(n, exp.Anonymous) and str(n.this).lower() in _VOLATILE_NAMES)
        for n in node.walk()
    )


def may_be_one(values: Sequence[exp.Expr]) -> bool:
    """Whether these constants may all be one value: false where the text shows two. It does not
    show what a function or a variable gives, so these may be equal to any other constant. Two
    nested queries count as one value only when they are the same text."""
    return all(_may_be_equal(values[0], value) for value in values[1:])


def _may_be_equal(one: exp.Expr, other: exp.Expr) -> bool:
    one, other = one.unnest(), other.unnest()
    if one == other:
        return True
    if one.find(exp.Query) is not None or other.find(exp.Query) is not None:
        return False
    a, b = _literal(one), _literal(other)
    if a is None or b is None:
        return not _moved(one, other) and not _moved(other, one)
    cast = one.find(*_CASTS) is not None or other.find(*_CASTS) is not None
    if isinstance(a, Decimal) and isinstance(b, Decimal):
        return a == b or (cast and abs(a - b) < 1)  # a cast to a whole number drops the rest
    if isinstance(a, Decimal) or isinstance(b, Decimal):
        return False
    times = _time(a), _time(b)
    if times[0] is None or times[1] is None:
        return a == b
    # a cast to a date, or a column of one, drops the time of day
    return times[0] == times[1] or times[0].date() == times[1].date()


def _moved(one: exp.Expr, other: exp.Expr) -> bool:
    """Whether the first is the second with something other than zero added or taken off, as
    ``CURRENT_DATE - 7`` is beside ``CURRENT_DATE``."""
    if not isinstance(one, exp.Add | exp.Sub) or one.this.unnest() != other:
        return False
    step = one.expression.unnest()
    value = _literal(step.this if isinstance(step, exp.Interval) else step)
    return isinstance(value, Decimal) and value != 0


# what gives the value of its argument, perhaps with less in it
_CASTS = (exp.Cast, exp.Date)


def _literal(node: exp.Expr) -> Decimal | str | None:
    """The value of a number, of a text or of plain arithmetic, a text that is a number as that
    number. None for all else."""
    node = node.unnest()
    if isinstance(node, _CASTS):
        rest = [v for k, v in node.args.items() if k not in ("this", "to") and v]
        return _literal(node.this) if node.this is not None and not rest else None
    if isinstance(node, exp.Boolean):
        return Decimal(int(node.this))
    if isinstance(node, exp.Literal):
        try:
            number = Decimal(node.name)
        except InvalidOperation:
            return node.name
        return number if number.is_finite() else node.name
    if not isinstance(node, exp.Neg | exp.Add | exp.Sub | exp.Mul):
        return None
    parts = [_literal(n) for n in (node.this, node.args.get("expression")) if n is not None]
    if not all(isinstance(p, Decimal) for p in parts):
        return None
    numbers = [p for p in parts if isinstance(p, Decimal)]
    try:
        if isinstance(node, exp.Neg):
            return -numbers[0]
        if isinstance(node, exp.Add):
            return numbers[0] + numbers[1]
        if isinstance(node, exp.Sub):
            return numbers[0] - numbers[1]
        if isinstance(node, exp.Mul):
            return numbers[0] * numbers[1]
    except ArithmeticError:
        pass
    return None


def _time(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None
