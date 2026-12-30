"""Whether a hierarchy over one code field joins a code to itself.

A rollup joins the rows of one table through one field that holds the code of the child ``c`` and
of the parent ``p`` (D-020). Where a code meets itself, the parent is among its own children: alone
it reads as exact, and beside its children it is counted twice. No such hierarchy is right.

That is said here from the logic of the join, not from its form or from the data. The condition is
evaluated, with the three values of SQL, for each way in which two codes can stand to each other,
and the result is every value it may have. What a function gives is not known, so it may be
anything: a parent computed from a code is never taken for the code.
"""

from collections.abc import Iterable
from enum import Enum
from itertools import product
from math import prod

from sqlglot import exp

# how the code of the child stands to that of the parent, besides "equal"
_OTHER = ("below", "above", "child null", "parent null")
_TWO_CODES = ("equal", "below", "above")


class _Name(Enum):
    """A value that is no constant: the code of an end, or one that is not known."""

    CHILD = "c"
    PARENT = "p"
    UNKNOWN = "?"


_CHILD, _PARENT, _UNKNOWN = _Name.CHILD, _Name.PARENT, _Name.UNKNOWN
# a constant is its text in SQL: one text is one value, and two texts may be the same value
_Value = _Name | str | bool | None
_Values = frozenset[_Value]
# a part of an AND: the values it may have for each way in which two codes can stand
_Part = dict[str, _Values]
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
_ANY_TRUTH: _Values = frozenset({True, False, None})
_NOT_KNOWN: _Values = frozenset({_UNKNOWN})
# more values than this, as of a long CASE, are taken as not known
_MOST_VALUES = 20
# more branches than this are not taken apart
_MOST_BRANCHES = 2000


def joins_a_code_to_itself(condition: exp.Expr) -> bool:
    """Whether the condition holds the code of the child equal to that of the parent: a part of
    its ``AND``, or a branch of its ``OR``, can join only a code to itself, or a branch joins
    every code to itself. Every column is the code of the end its table names, ``c`` or ``p``.
    False for a condition nested too deep to read."""
    try:
        parts = [condition, *_parts(condition, exp.And)]
        return any(_only_equal(part) for part in parts) or any(
            _meets_itself(branch) for branch in _branches(condition, False)
        )
    except RecursionError:
        return False


def _only_equal(condition: exp.Expr) -> bool:
    return True in _truth(condition, "equal") and not any(
        True in _truth(condition, state) for state in _OTHER
    )


def _meets_itself(branch: list[_Part]) -> bool:
    """Whether the parts together join every code to itself, or can join a code to itself and no
    two different codes.

    A filter beside the equality is not weighed: whether the data holds a code that passes it, on
    both ends, is not known. That a null meets a code too, as in ``COALESCE(c.x, 'US') = p.x``,
    changes nothing for the codes; with ``c.x IS NULL`` beside it no code meets itself."""
    equal, below, above = (_all(part[state] for part in branch) for state in _TWO_CODES)
    return equal == {True} or (True in equal and True not in below and True not in above)


def _ends(node: exp.Expr) -> frozenset[str]:
    return frozenset(column.table for column in node.find_all(exp.Column))


def _branches(node: exp.Expr, negated: bool) -> list[list[_Part]]:
    """The branches of the ``OR``, each a list of the parts of its ``AND``, with every ``NOT``
    moved to the parts. A filter of one end is one part, whatever it holds."""
    node = node.unnest()
    if isinstance(node, exp.Not):
        return _branches(node.this, not negated)
    if len(_ends(node)) > 1:
        if isinstance(node, exp.In) and len(node.expressions) > 1:
            node = exp.or_(*(exp.EQ(this=node.this, expression=e) for e in node.expressions))
        if isinstance(node, exp.And | exp.Or):
            inner = [_branches(part, negated) for part in _parts(node, type(node))]
            if isinstance(node, exp.Or) is not negated:
                return [branch for branches in inner for branch in branches]
            if prod(map(len, inner)) <= _MOST_BRANCHES:
                return [
                    [part for branch in chosen for part in branch] for chosen in product(*inner)
                ]
    truths = {state: _truth(node, state) for state in _TWO_CODES}
    return [[{state: _not(truth) for state, truth in truths.items()} if negated else truths]]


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
        end = _CHILD if node.table == "c" else _PARENT
        null = state == ("child null" if end is _CHILD else "parent null")
        return frozenset({None if null else end})
    if isinstance(node, exp.Null):
        return frozenset({None})
    if isinstance(node, exp.Boolean):
        return frozenset({bool(node.this)})
    if isinstance(node, exp.Literal):
        return frozenset({node.sql()})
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
    if isinstance(node, _COMPARISONS):
        return _comparison(node, state)
    return _NOT_KNOWN


def _comparison(node: exp.Expr, state: str) -> _Values:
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
            if a is None and b is None:
                out.add(True)
            elif _UNKNOWN in (a, b):
                out |= {True, False}
            elif a is None or b is None:
                out.add(False)
            elif isinstance(a, bool) != isinstance(b, bool) and not {a, b} & {"0", "1"}:
                out |= {True, False}  # ``2 IS TRUE`` asks for more than an equal value
            else:
                out |= _equal_one(a, b, state)
    return frozenset(out)


def _equal_one(a: _Value, b: _Value, state: str) -> _Values:
    if a is None or b is None:
        return frozenset({None})
    if _UNKNOWN in (a, b):
        return _ANY_TRUTH
    if isinstance(a, _Name) and isinstance(b, _Name):
        return frozenset({a is b or state == "equal"})
    if isinstance(a, bool) or isinstance(b, bool):
        a, b = (str(int(v)) if isinstance(v, bool) else v for v in (a, b))
    if a == b:
        return frozenset({True})
    return frozenset({False}) if _differ(str(a), str(b)) else frozenset({True, False})


def _differ(a: str, b: str) -> bool:
    """Whether two constants, each as its text in SQL, are taken to differ: two whole numbers
    of up to nine digits, or two words of plain letters that differ in more than case."""
    if a.isdecimal() and b.isdecimal():
        return max(len(a), len(b)) < 10 and int(a) != int(b)
    words = [text[1:-1] for text in (a, b) if text.startswith("'")]
    plain = len(words) == 2 and all(word.isascii() and word.isalpha() for word in words)
    return plain and words[0].lower() != words[1].lower()


def _below_one(a: _Value, b: _Value, state: str) -> _Values:
    if a is None or b is None:
        return frozenset({None})
    if _UNKNOWN in (a, b):
        return _ANY_TRUTH
    if isinstance(a, _Name) and isinstance(b, _Name):
        return frozenset({a is not b and state == ("below" if a is _CHILD else "above")})
    return frozenset({False}) if a == b else frozenset({True, False})
