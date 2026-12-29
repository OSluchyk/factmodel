"""Whether a condition over a child ``c`` and its parent ``p`` holds only where both have the
same code.

A rollup joins the rows of one table through one field that holds the code of both (D-020).
Where the join holds only for two equal codes, each parent is joined to itself. The equality can
be written in many ways (``c.x = p.x OR 1 = 0``, ``NOT c.x <> p.x``, ``c.x IN (p.x)``), so the
condition is not matched against a list of forms: it is evaluated, with the three values of SQL,
for each way in which two codes can stand to each other. What the evaluation does not know, such
as ``length(c.x) > 2``, is taken as true and as false in turn. So a condition is said to hold only
for equal codes when no answer of the unknown parts makes it hold for two other codes.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sqlglot import exp
from sqlglot.optimizer.simplify import simplify

# how the code of the child stands to that of the parent: below, equal, above, or one is null
SAME = ("equal", "both null")
OTHER = ("below", "above", "child null", "parent null")
_ORDER = {"below": -1, "equal": 0, "above": 1}


@dataclass(frozen=True)
class _Code:
    """The code of one end, by its alias; ``number`` is the type of number it is read as."""

    end: str
    number: str = ""


@dataclass(frozen=True)
class _Unknown:
    """A value that the evaluation does not know, by its text."""

    text: str


class _OpenError(Exception):
    """The answer depends on a condition that is not known yet."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text


_COMPARISONS = (
    exp.EQ
    | exp.NEQ
    | exp.LT
    | exp.GT
    | exp.LTE
    | exp.GTE
    | exp.Is
    | exp.NullSafeEQ
    | exp.NullSafeNEQ
)
_Value = _Code | _Unknown | bool | Decimal | str | None


def only_same_code(condition: exp.Expr) -> bool:
    """Whether the condition, or one that it needs (a part of its top-level ``AND``), holds for
    two rows with the same code and for no other two. Every column is a code: its table is the
    alias of the end, ``c`` or ``p``."""
    parts = list(condition.flatten()) if isinstance(condition, exp.And) else [condition]
    return any(
        any(_can_hold(part, state, {}) for state in SAME)
        and not any(_can_hold(part, state, {}) for state in OTHER)
        for part in [condition, *parts]
    )


def _can_hold(node: exp.Expr, state: str, known: Mapping[str, bool]) -> bool:
    try:
        return _truth(node, state, known) is True
    except _OpenError as question:
        return any(
            _can_hold(node, state, {**known, question.text: answer}) for answer in (True, False)
        )


def _ask(text: str, known: Mapping[str, bool]) -> bool:
    if text not in known:
        raise _OpenError(text)
    return known[text]


def _truth(node: exp.Expr, state: str, known: Mapping[str, bool]) -> bool | None:
    value = _value(node, state, known)
    if value is None or isinstance(value, bool):
        return value
    return _ask(node.sql(), known)


def _both(
    left: exp.Expr, right: exp.Expr, decides: bool, state: str, known: Mapping[str, bool]
) -> bool | None:
    """``AND`` (one false side decides) and ``OR`` (one true side decides)."""
    found: list[bool | None] = []
    question: _OpenError | None = None
    for side in (left, right):
        try:
            found.append(_truth(side, state, known))
        except _OpenError as error:
            question = question or error
    if decides in found:
        return decides
    if question is not None:
        raise question
    return None if None in found else not decides


def _compare(
    op: str, left: _Value, right: _Value, state: str, known: Mapping[str, bool]
) -> bool | None:
    """``=`` or ``<`` of two values; null when one of them is."""
    if left is None or right is None:
        return None
    if isinstance(left, _Code) and isinstance(right, _Code) and left.number == right.number:
        order = 0 if left == right else _ORDER[state] * (1 if left.end == "c" else -1)
        return order == 0 if op == "=" else order < 0
    if type(left) is type(right) and isinstance(left, bool | Decimal | str) and op == "=":
        return left == right
    if isinstance(left, Decimal) and isinstance(right, Decimal):
        return left < right
    ends = [str(left), str(right)]
    return _ask(f" {op} ".join(sorted(ends) if op == "=" else ends), known)


def _is_null(value: _Value, known: Mapping[str, bool]) -> bool:
    return _ask(f"{value} is null", known) if isinstance(value, _Unknown) else value is None


def _not(value: bool | None) -> bool | None:
    return None if value is None else not value


def _keeps_the_code(node: exp.Expr) -> bool:
    """Whether the node gives the code of its operand: upper or lower case, spaces trimmed, a
    cast to text of any length, a fixed value for null or null for a fixed value.
    ``CAST(x AS CHAR(2))`` and ``TRIM(TRAILING '0' FROM x)`` compute another code."""
    if isinstance(node, exp.Cast):
        return node.to.sql() in ("TEXT", "VARCHAR")
    if isinstance(node, exp.Trim):
        return node.expression is None
    if isinstance(node, exp.Coalesce):
        return all(not e.find(exp.Column) for e in node.expressions)
    if isinstance(node, exp.Nullif):
        return not node.expression.find(exp.Column)
    return isinstance(node, exp.Paren | exp.Upper | exp.Lower)


def _value(node: exp.Expr, state: str, known: Mapping[str, bool]) -> _Value:
    """The value of an expression; ``_Unknown`` for one that is not read here."""
    if isinstance(node, exp.Column):
        null = state == "both null" or state == f"{'child' if node.table == 'c' else 'parent'} null"
        return None if null else _Code(node.table)
    if isinstance(node, exp.Paren):
        return _value(node.this, state, known)
    if isinstance(node, exp.Null):
        return None
    if isinstance(node, exp.Boolean):
        return bool(node.this)
    if isinstance(node, exp.Literal):
        try:
            return str(node.this) if node.is_string else Decimal(node.this)
        except InvalidOperation:
            return _Unknown(node.sql())
    if isinstance(node, exp.And | exp.Or):
        return _both(node.this, node.expression, isinstance(node, exp.Or), state, known)
    if isinstance(node, exp.Not):
        return _not(_truth(node.this, state, known))
    if isinstance(node, exp.Case | exp.If):
        return _case(node, state, known)
    if isinstance(node, exp.In) and node.expressions:
        equal = [exp.EQ(this=node.this, expression=e) for e in node.expressions]
        return _truth(exp.or_(*equal), state, known)
    if isinstance(node, exp.Between):
        low = exp.GTE(this=node.this, expression=node.args["low"])
        high = exp.LTE(this=node.this, expression=node.args["high"])
        return _both(low, high, False, state, known)
    if isinstance(node, _COMPARISONS):
        left, right = _value(node.this, state, known), _value(node.expression, state, known)
        return _comparison(node, left, right, state, known)
    if _keeps_the_code(node):
        inner = _value(node.this, state, known)
        if inner is None or isinstance(inner, _Code):
            return inner
    if isinstance(node, exp.Cast) and node.to.is_type(*exp.DataType.NUMERIC_TYPES):
        # one number on one side alone can be a parent computed from a code with a fraction
        inner = _value(node.this, state, known)
        if inner is None or isinstance(inner, _Code):
            return inner and _Code(inner.end, node.to.sql())
    if not node.find(exp.Column):
        constant = simplify(node.copy())
        if isinstance(constant, exp.Literal | exp.Boolean | exp.Null):
            return _value(constant, state, known)
    return _Unknown(node.sql())


def _comparison(
    node: exp.Expr, left: _Value, right: _Value, state: str, known: Mapping[str, bool]
) -> bool | None:
    if isinstance(node, exp.Is | exp.NullSafeEQ | exp.NullSafeNEQ):
        nulls = _is_null(left, known), _is_null(right, known)
        equal = all(nulls) if any(nulls) else _compare("=", left, right, state, known)
        return _not(equal) if isinstance(node, exp.NullSafeNEQ) else equal
    if isinstance(node, exp.EQ | exp.NEQ):
        equal = _compare("=", left, right, state, known)
        return _not(equal) if isinstance(node, exp.NEQ) else equal
    if isinstance(node, exp.LT | exp.GTE):
        below = _compare("<", left, right, state, known)
        return _not(below) if isinstance(node, exp.GTE) else below
    above = _compare("<", right, left, state, known)
    return _not(above) if isinstance(node, exp.LTE) else above


def _case(node: exp.Case | exp.If, state: str, known: Mapping[str, bool]) -> _Value:
    """The value of the first branch that holds."""
    branches = node.args["ifs"] if isinstance(node, exp.Case) else [node]
    for branch in branches:
        test = branch.this
        if isinstance(node, exp.Case) and node.this is not None:
            test = exp.EQ(this=node.this, expression=test)
        if _truth(test, state, known):
            return _value(branch.args["true"], state, known)
    default = node.args.get("default" if isinstance(node, exp.Case) else "false")
    return None if default is None else _value(default, state, known)
