"""Whether a condition over a child ``c`` and its parent ``p`` can hold only for two equal codes.

A rollup joins the rows of one table through one field that holds the code of both (D-020). Where
the join holds only for equal codes, each parent is joined to itself. That is said here only when
the logic of the condition proves it, whatever codes the data hold: ``c.x = p.x OR 1 = 0``, ``NOT
c.x <> p.x``, ``c.x IN (p.x)``. The condition is evaluated, with the three values of SQL, for each
way in which two codes can stand to each other, and the result is every value it may have. What a
function gives is not known, so it may be anything: a parent computed from a code is never taken for
the code.

One condition more is said to join a row to itself, though a null may meet a code: one that as a
whole always holds for two equal codes, as ``COALESCE(c.x, '') = COALESCE(p.x, '')``. Each parent is
then among its own children, so no such hierarchy is right. It has to be the whole condition: with
``AND c.x IS NULL`` beside it no code meets itself.
"""

import re
from collections.abc import Iterable
from decimal import Decimal
from enum import Enum

from sqlglot import exp

# how the code of the child stands to that of the parent
_OTHER_CODE = ("below", "above")
_NULL_AND_A_CODE = ("child null", "parent null")


class _Name(Enum):
    """A value that is no constant: the code of an end, or one that is not known."""

    CHILD = "c"
    PARENT = "p"
    UNKNOWN = "?"


_CHILD, _PARENT, _UNKNOWN = _Name.CHILD, _Name.PARENT, _Name.UNKNOWN
_Value = _Name | str | Decimal | bool | None
_Values = frozenset[_Value]
_COMPARISONS = (
    exp.EQ
    | exp.NEQ
    | exp.LT
    | exp.GTE
    | exp.GT
    | exp.LTE
    | exp.Is
    | exp.NullSafeEQ
    | exp.NullSafeNEQ
)
_NUMBER = re.compile(r"(?=.{1,15}$)\d+(\.\d*)?|\.\d{1,14}")
_ANY_TRUTH: _Values = frozenset({True, False, None})
_NOT_KNOWN: _Values = frozenset({_UNKNOWN})
# more values than this, as of a long CASE, are taken as not known
_MOST_VALUES = 20


def only_same_code(condition: exp.Expr) -> bool:
    """Whether the condition, or a part of its ``AND``, can hold for two equal codes and for no
    two others, or the whole always holds for two equal codes and else only for a null and a code.
    Every column is the code of the end its table names, ``c`` or ``p``. False for a condition
    nested too deep to read."""
    try:
        parts = _parts(condition, exp.And)
        always = _truth(condition, "equal") == {True} and not _can_hold(condition, _OTHER_CODE)
        return always or any(
            _can_hold(part, ("equal",)) and not _can_hold(part, (*_OTHER_CODE, *_NULL_AND_A_CODE))
            for part in [condition, *parts]
        )
    except RecursionError:
        return False


def _can_hold(condition: exp.Expr, states: Iterable[str]) -> bool:
    return any(True in _truth(condition, state) for state in states)


def _parts(node: exp.Expr, connector: type[exp.Connector]) -> list[exp.Expr]:
    node = node.unnest()
    return list(node.flatten()) if isinstance(node, connector) else [node]


def _truth(node: exp.Expr, state: str) -> _Values:
    values = _values(node, state)
    return values if values <= _ANY_TRUTH else _ANY_TRUTH


def _not(values: _Values) -> _Values:
    return frozenset(None if value is None else not value for value in values)


def _all(parts: Iterable[_Values]) -> _Values:
    """``AND`` of parts that vary each for itself."""
    found = list(parts)
    out: set[_Value] = set()
    if any(False in part for part in found):
        out.add(False)
    if all(True in part for part in found):
        out.add(True)
    if any(None in part for part in found) and all(part & {True, None} for part in found):
        out.add(None)
    return frozenset(out)


def _any(parts: Iterable[_Values]) -> _Values:
    return _not(_all(_not(part) for part in parts))


def _values(node: exp.Expr, state: str) -> _Values:
    """Every value the expression may have for two codes that stand so to each other."""
    node = node.unnest()
    if isinstance(node, exp.Column):
        end = "child" if node.table == "c" else "parent"
        if state == f"{end} null":
            return frozenset({None})
        return frozenset({_CHILD if end == "child" else _PARENT})
    if isinstance(node, exp.And):
        return _all(_truth(part, state) for part in _parts(node, exp.And))
    if isinstance(node, exp.Or):
        return _any(_truth(part, state) for part in _parts(node, exp.Or))
    if isinstance(node, exp.Not):
        return _not(_truth(node.this, state))
    if isinstance(node, exp.In) and node.expressions:
        left = _values(node.this, state)
        return _any(_equal(left, _values(item, state), state) for item in node.expressions)
    if isinstance(node, exp.Between) and not node.args.get("symmetric"):
        value = _values(node.this, state)
        low, high = _values(node.args["low"], state), _values(node.args["high"], state)
        return _all((_not(_below(value, low, state)), _not(_below(high, value, state))))
    if isinstance(node, exp.Case | exp.If | exp.Coalesce):
        found = _coalesce(node, state) if isinstance(node, exp.Coalesce) else _case(node, state)
        return found if len(found) <= _MOST_VALUES else _NOT_KNOWN
    compared = _comparison(node, state)
    return _constant(node) if compared is None else compared


def _comparison(node: exp.Expr, state: str) -> _Values | None:
    """The truth of a comparison; None for another expression."""
    if not isinstance(node, _COMPARISONS):
        return None
    left, right = _values(node.this, state), _values(node.expression, state)
    if isinstance(node, exp.EQ):
        return _equal(left, right, state)
    if isinstance(node, exp.NEQ):
        return _not(_equal(left, right, state))
    if isinstance(node, exp.LT):
        return _below(left, right, state)
    if isinstance(node, exp.GTE):
        return _not(_below(left, right, state))
    if isinstance(node, exp.GT):
        return _below(right, left, state)
    if isinstance(node, exp.LTE):
        return _not(_below(right, left, state))
    if isinstance(node, exp.Is | exp.NullSafeEQ):
        return _same(left, right, state)
    return _not(_same(left, right, state))


def _constant(node: exp.Expr) -> _Values:
    if isinstance(node, exp.Null):
        return frozenset({None})
    if isinstance(node, exp.Boolean):
        return frozenset({bool(node.this)})
    if isinstance(node, exp.Literal) and node.is_string:
        return frozenset({str(node.this)})
    number = _arithmetic(node)
    return _NOT_KNOWN if number is None else frozenset({number})


def _arithmetic(node: exp.Expr) -> Decimal | None:
    """A number as every engine reads it: of at most 15 digits, and a sum, a difference or a
    product only of whole ones."""
    node = node.unnest()
    if isinstance(node, exp.Literal) and _NUMBER.fullmatch(str(node.this)):
        return Decimal(node.this)
    if isinstance(node, exp.Neg):
        number = _arithmetic(node.this)
        return None if number is None else -number
    if not isinstance(node, exp.Add | exp.Sub | exp.Mul):
        return None
    left, right = _arithmetic(node.this), _arithmetic(node.expression)
    if left is None or right is None or left % 1 or right % 1:
        return None
    if isinstance(node, exp.Mul):
        out = left * right
    else:
        out = left + right if isinstance(node, exp.Add) else left - right
    return out if abs(out) < 10**9 else None


def _case(node: exp.Case | exp.If, state: str) -> _Values:
    """The values of the branches that may be the first to hold."""
    out: _Values = frozenset()
    simple = node.this if isinstance(node, exp.Case) else None
    operand = None if simple is None else _values(simple, state)
    for branch in node.args["ifs"] if isinstance(node, exp.Case) else [node]:
        if operand is None:
            test = _truth(branch.this, state)
        else:
            test = _equal(operand, _values(branch.this, state), state)
        if True in test:
            out |= _values(branch.args["true"], state)
        if test == {True}:
            return out
    default = node.args.get("default" if isinstance(node, exp.Case) else "false")
    return out | (frozenset({None}) if default is None else _values(default, state))


def _coalesce(node: exp.Coalesce, state: str) -> _Values:
    out: _Values = frozenset()
    for item in (node.this, *node.expressions):
        values = _values(item, state)
        out |= values - {None}
        if not values & {None, _UNKNOWN}:
            return out
    return out | {None}


def _equal(left: _Values, right: _Values, state: str) -> _Values:
    return frozenset().union(*(_equal_one(a, b, state) for a in left for b in right))


def _below(left: _Values, right: _Values, state: str) -> _Values:
    return frozenset().union(*(_below_one(a, b, state) for a in left for b in right))


def _same(left: _Values, right: _Values, state: str) -> _Values:
    """``IS`` and ``IS NOT DISTINCT FROM``: two nulls are the same, and the answer is never
    null."""
    out: set[_Value] = set()
    for a in left:
        for b in right:
            if _UNKNOWN in (a, b):
                out |= {True, False}
            elif a is None or b is None:
                out.add(a is None and b is None)
            elif isinstance(a, bool) is not isinstance(b, bool):
                out |= {True, False}  # 2 IS TRUE holds, and 2 = TRUE does not
            else:
                out |= _equal_one(a, b, state)
    return frozenset(out)


def _equal_one(a: _Value, b: _Value, state: str) -> _Values:
    if a is None or b is None:
        return frozenset({None})
    if _UNKNOWN in (a, b):
        return _ANY_TRUTH
    if isinstance(a, _Name) and isinstance(b, _Name):
        return frozenset({a == b or state == "equal"})
    a, b = _number(a), _number(b)
    if isinstance(a, _Name) or isinstance(b, _Name) or type(a) is not type(b):
        return frozenset({True, False})
    if a != b and isinstance(a, str) and isinstance(b, str):
        # a collation may pass over case, spaces, signs and zeros in front, not over a letter
        plain = f"{a}{b}".isascii() and a.lower() != b.lower()
        plain = plain and (f"{a}{b}".isalpha() or (len(a) == len(b) == 1 and f"{a}{b}".isalnum()))
        return frozenset({False}) if plain else frozenset({True, False})
    return frozenset({a == b})


def _below_one(a: _Value, b: _Value, state: str) -> _Values:
    if a is None or b is None:
        return frozenset({None})
    if _UNKNOWN in (a, b):
        return _ANY_TRUTH
    if isinstance(a, _Name) and isinstance(b, _Name):
        return frozenset({a != b and state == ("below" if a == _CHILD else "above")})
    a, b = _number(a), _number(b)
    if isinstance(a, Decimal) and isinstance(b, Decimal):
        return frozenset({a < b})
    # the order of two texts depends on the collation
    return frozenset({True, False})


def _number(value: _Value) -> _Value:
    """A truth compared with a number is 1 or 0."""
    return Decimal(int(value)) if isinstance(value, bool) else value
