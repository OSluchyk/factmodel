"""Whether a hierarchy over one code field joins a code to itself.

A rollup joins the rows of one table through one field that holds the code of the child ``c`` and
of the parent ``p`` (D-020). Where a code meets itself, the parent is among its own children: alone
it reads as exact, and beside its children it is counted twice. No such hierarchy is right.

That is said here from the logic of the join, not from its form or from the data. The condition is
evaluated, with the three values of SQL, for each way in which two codes can stand to each other,
and the result is every value it may have. What a function gives is not known, so it may be
anything: a parent computed from a code is never taken for the code.
"""

import re
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from enum import Enum
from itertools import product
from math import prod

from sqlglot import exp
from sqlglot.errors import ErrorLevel, UnsupportedError

# how the code of the child stands to that of the parent, besides "equal"
_OTHER = ("below", "above", "child null", "parent null")


class _Name(Enum):
    """A value that is no constant: the code of an end, or one that is not known."""

    CHILD = "c"
    PARENT = "p"
    UNKNOWN = "?"


_CHILD, _PARENT, _UNKNOWN = _Name.CHILD, _Name.PARENT, _Name.UNKNOWN
# a constant is its text in SQL: one text is one value, and two texts may be the same value
_Value = _Name | str | bool | None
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
# null for a null, on every engine
_NULL_OF_NULL = (
    exp.Length | exp.Substring | exp.Left | exp.Right | exp.Upper | exp.Lower | exp.Trim | exp.Cast
) | (exp.Like | exp.ILike | exp.Neg)
_ANY_TRUTH: _Values = frozenset({True, False, None})
_NOT_KNOWN: _Values = frozenset({_UNKNOWN})
# more values than this, as of a long CASE, are taken as not known
_MOST_VALUES = 20
# more branches than this are not taken apart
_MOST_BRANCHES = 200
# the constants from which codes are made to try the filters of both ends
_MOST_TRIED = 50


def joins_a_code_to_itself(condition: exp.Expr) -> bool:
    """Whether the condition, or a part of its ``AND``, can hold only for two equal codes, or a
    branch of its ``OR`` joins a code to itself whenever it joins two rows. Every column is the
    code of the end its table names, ``c`` or ``p``. False for a condition nested too deep to
    read."""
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


def _meets_itself(branch: list[exp.Expr]) -> bool:
    """Whether two rows that meet all the parts prove that a code meets itself.

    Some parts always hold for two equal codes. The others must let one code through on both ends:
    filters of one end do, for the code they let through there, and that the data holds one is
    taken for granted. Filters of both ends may tell the child from the parent
    (``length(c.x) > 2 AND length(p.x) = 2``), so a code that passes them all has to be found. A
    part that compares the ends is such a filter only beside an equality of the two codes: in
    ``c.x = c.x AND substr(c.x, 1, 2) = p.x`` it is the hierarchy."""
    filters = [part for part in branch if _truth(part, "equal") != {True}]
    if not filters:
        return True
    if len(filters) == len(branch) or any(True not in _truth(f, "equal") for f in filters):
        return False
    if not any(_only_equal(part) for part in branch if part not in filters):
        if any(len(_ends(part)) > 1 for part in filters):
            return False
        # with ``c.x IS NULL`` beside ``COALESCE(c.x, 'US') = p.x`` no code meets itself
        for end in frozenset[str]().union(*map(_ends, filters)):
            null = "child null" if end == "c" else "parent null"
            if all(True in _truth(part, null) for part in branch):
                return False
    of_child, of_parent = (
        {_of_one_code(part) for part in filters if _ends(part) == {end}} for end in ("c", "p")
    )
    every = {_of_one_code(part) for part in filters}
    return every in (of_child, of_parent) or _some_code_passes(every)


def _ends(node: exp.Expr) -> frozenset[str]:
    return frozenset(column.table for column in node.find_all(exp.Column))


def _of_one_code(node: exp.Expr) -> exp.Expr:
    """The condition for a code that stands at both ends."""
    node = node.copy()
    for column in list(node.find_all(exp.Column)):
        column.replace(exp.column("code"))
    return node


def _some_code_passes(filters: set[exp.Expr]) -> bool:
    """Whether SQLite finds a code that passes the filters, among the constants they name and
    codes of up to twenty characters that begin with one. False also when it cannot read them."""
    literals = [literal for part in filters for literal in part.find_all(exp.Literal)]
    starts = {"", *(re.sub("[%_]", "", str(literal.this)) for literal in literals[:_MOST_TRIED])}
    codes = starts | {start.ljust(n, pad) for start in starts for n in range(1, 21) for pad in "1A"}
    # a code compared with a number is one: as a text, 100 is before 99
    numeric = any(
        literal.is_number
        and isinstance(literal.parent, exp.Predicate)
        and literal.parent.this.name == "code"
        for literal in literals
    )
    try:
        where = exp.and_(*filters, copy=True).sql("sqlite", unsupported_level=ErrorLevel.RAISE)
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("PRAGMA case_sensitive_like = ON")
            conn.execute(f"CREATE TABLE codes (code {'NUMERIC' if numeric else 'TEXT'})")
            conn.executemany("INSERT INTO codes VALUES (?)", [(c,) for c in codes - {""}])
            found = conn.execute(f"SELECT 1 FROM codes WHERE {where} LIMIT 1").fetchone()
    except (sqlite3.Error, UnsupportedError):
        return False
    return found is not None


def _branches(node: exp.Expr, negated: bool) -> list[list[exp.Expr]]:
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
    return [[exp.Not(this=node.copy()) if negated else node]]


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
    if isinstance(node, _NULL_OF_NULL) and _values(node.this, state) == {None}:
        return frozenset({None})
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
    if isinstance(a, bool) and isinstance(b, bool):
        return frozenset({a is b})
    if a == b or (a is True and b == "1") or (a == "1" and b is True):
        return frozenset({True})
    return frozenset({True, False})


def _below_one(a: _Value, b: _Value, state: str) -> _Values:
    if a is None or b is None:
        return frozenset({None})
    if _UNKNOWN in (a, b):
        return _ANY_TRUTH
    if isinstance(a, _Name) and isinstance(b, _Name):
        return frozenset({a is not b and state == ("below" if a is _CHILD else "above")})
    return frozenset({False}) if a == b else frozenset({True, False})
