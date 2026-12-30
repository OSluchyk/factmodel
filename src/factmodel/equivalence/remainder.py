"""Write ``x % y`` so that SQLite and PostgreSQL keep its fraction, as DuckDB does (D-080).

SQLite makes whole numbers of both sides of ``%``, and PostgreSQL has no ``%`` for a DOUBLE
PRECISION. The type of a column is not known here, so the text decides by the value on SQLite,
and on PostgreSQL it takes each number as a decimal.
"""

from collections.abc import Iterator
from decimal import Decimal

import sqlglot
from sqlglot import exp

INTEGERS = frozenset({exp.DType.TINYINT, exp.DType.SMALLINT, exp.DType.INT, exp.DType.BIGINT})
DECIMALS = frozenset({exp.DType.DECIMAL})
FLOATS = frozenset({exp.DType.DOUBLE, exp.DType.FLOAT})
NUMBERS = INTEGERS | DECIMALS | FLOATS
# from here up SQLite reads a whole number as a REAL
INT64 = 2**63
# the mark of a whole query inside a larger one that the harness puts around it
WHOLE_QUERY = "whole_query"


def _is_cast(node: exp.Expr, kinds: frozenset[exp.DType]) -> bool:
    return isinstance(node, exp.Cast) and node.to.this in kinds


def _is_number(node: exp.Expr) -> bool:
    return isinstance(node, exp.Literal) and not node.is_string


def _bare(node: exp.Expr) -> exp.Expr:
    """Without parentheses around it. Those of a subquery belong to it."""
    while isinstance(node, exp.Paren):
        node = node.this
    return node


# --- SQLite ------------------------------------------------------------------------------------

# arithmetic: with a REAL in it, a REAL comes out
ARITHMETIC = (exp.Paren, exp.Neg, exp.Abs, exp.Add, exp.Sub, exp.Mul, exp.Mod)


# above this length a remainder repeats no text of another remainder any more
LONG = 100_000


class SQLite:
    """The text of sqlglot for SQLite, with ``mod()`` where a number of a remainder is a REAL and
    ``%`` where none is.

    ``mod()`` computes in floats, so for every number it would lose a whole number above 2**53. It
    is done while the text is written, because sqlglot changes some queries on the way there, such
    as one with QUALIFY, and has to find the columns in them. Only the function for ``%`` of the
    generator is another one: sqlglot can be installed compiled, and then has no subclass."""

    def __init__(self) -> None:
        self._generator = sqlglot.Dialect.get_or_raise("sqlite").generator(identify=True)
        self._sql = self._generator.sql
        self._generator._dispatch = {**self._generator._dispatch, exp.Mod: self._mod}
        # the text of a remainder, by the id of its node; the node is kept, so no other gets the id
        self._new: dict[int, tuple[exp.Mod, str]] = {}
        self._as_it_was: set[int] = set()

    def generate(self, tree: exp.Expr) -> str:
        return self._generator.generate(tree)

    def _mod(self, _: object, outer: exp.Mod) -> str:
        if id(outer) in self._as_it_was:
            return self._generator.mod_sql(outer)
        if id(outer) not in self._new:
            # The inner ones first. In arithmetic each repeats its own text as it was, and not the
            # new text of those in it, so the text does not double with each step there. With a
            # function or a CASE between two remainders it grows, up to LONG.
            for node in reversed(_remainders(outer)):
                self._new[id(node)] = (node, self._remainder(node))
        return self._new[id(outer)][1]

    def _remainder(self, node: exp.Mod) -> str:
        numbers = [n for n in _numbers(node) if not _stays_whole(n)]
        real = f"MOD({self._sql(_bare(node.this))}, {self._sql(_bare(node.expression))})"
        if any(_is_real(n) for n in numbers):
            return real
        if len(real) > LONG and any(n.find(exp.Mod) for n in numbers):
            return real
        outside = self._as_it_was
        self._as_it_was = {id(m) for m in _remainders(node)}
        whole = self._generator.mod_sql(node)
        self._as_it_was = outside
        if not numbers:
            return whole
        types = ", ".join(dict.fromkeys(f"TYPEOF({self._sql(n)})" for n in numbers))
        return f"CASE WHEN 'real' IN ({types}) THEN {real} ELSE {whole} END"


def _around(node: exp.Expr) -> exp.Expr | None:
    outer = node.parent
    while isinstance(outer, exp.Paren | exp.Neg):
        outer = outer.parent
    return outer


def _parts(outer: exp.Expr) -> Iterator[exp.Expr]:
    """The nodes of a remainder down to the numbers it is computed from, an outer one first."""
    return outer.walk(prune=lambda node: not isinstance(node, ARITHMETIC))


def _remainders(outer: exp.Expr) -> list[exp.Mod]:
    return [node for node in _parts(outer) if isinstance(node, exp.Mod)]


def _numbers(outer: exp.Expr) -> Iterator[exp.Expr]:
    return (node for node in _parts(outer) if not isinstance(node, ARITHMETIC))


def _stays_whole(node: exp.Expr) -> bool:
    """Whether the text says that ``%`` of SQLite loses nothing of the number."""
    if _is_number(node):
        value = Decimal(node.name)
        # 2.0 is a REAL, but as a side of ``%`` alone it is taken as 2; 2.0 * n is another REAL
        alone = node.name.isdigit() or isinstance(_around(node), exp.Mod)
        return alone and value < INT64 and value == int(value)
    return isinstance(node, exp.Count) or _is_cast(node, INTEGERS)


def _is_real(node: exp.Expr) -> bool:
    """Whether the text says that the number is a REAL."""
    if _is_number(node):
        return not _stays_whole(node)
    return isinstance(node, exp.Div) or _is_cast(node, FLOATS)


# --- PostgreSQL --------------------------------------------------------------------------------


def as_decimals(tree: exp.Expr) -> None:
    """Change each remainder of the tree in place."""
    # each query of a comparison is judged alone, so it gets the text it has when it runs alone
    for query in [n for n in tree.walk() if n.meta.get(WHOLE_QUERY)] or [tree]:
        _as_decimals(query)


def _as_decimals(query: exp.Expr) -> None:
    """Take each side as a decimal, by way of its text: a cast from a double keeps 15 digits.

    A whole number becomes a decimal too, and then PostgreSQL refuses it where it takes only an
    integer: as an argument of SUBSTRING, or added to a date. So a query with a remainder in a
    place that may be such a one keeps its text, unless PostgreSQL refuses that text already. It
    is the whole query, because an expression of GROUP BY has to stay the same everywhere."""
    remainders = list(query.find_all(exp.Mod))
    sides = [side for m in remainders for side in (m.this, m.expression)]
    if not any(_is_double(n) for side in sides for n in _numbers(side)):
        changed = [m for m in remainders if not (_is_exact(m.this) and _is_exact(m.expression))]
        if not all(_may_be_a_decimal(m, query) for m in changed):
            return
    for side in sides:
        if not _is_exact(side):
            text = exp.Cast(this=exp.Null(), to=exp.DataType.build("text"))
            side.replace(exp.Cast(this=text, to=exp.DataType.build("decimal")))
            text.set("this", _bare(side))  # the side itself: a remainder in it is changed too


def _is_double(node: exp.Expr) -> bool:
    """Whether the text says that PostgreSQL has a double here, for which it has no ``%``."""
    if isinstance(node, exp.Div):  # sqlglot casts a side to a double, unless one has a cast
        real = exp.DataType.REAL_TYPES
        sides = (node.this, node.expression)
        return any(_is_cast(s, FLOATS) for s in sides) or not any(s.is_type(*real) for s in sides)
    return _is_cast(node, FLOATS)


def _is_exact(side: exp.Expr) -> bool:
    """Whether PostgreSQL has a whole number or a decimal here, once each remainder gives one."""

    def ends(node: exp.Expr) -> bool:
        return isinstance(node, exp.Mod) or not isinstance(node, ARITHMETIC)

    return all(
        _is_number(node)
        or isinstance(node, exp.Count | exp.Mod)
        or _is_cast(node, INTEGERS | DECIMALS)
        for node in side.walk(prune=ends)
        if ends(node)
    )


# what comes out has the type of what goes in
SAME_TYPE = (
    exp.Paren,
    exp.Coalesce,
    exp.Case,
    exp.If,
    exp.Nullif,
    exp.Greatest,
    exp.Least,
    exp.Max,
    exp.Min,
    exp.Distinct,
    exp.Alias,
)
# the same, and it takes no date
TAKES_NO_DATE = (exp.Neg, exp.Abs, exp.Mul, exp.Mod, exp.Sum)
COMPARISON = (
    exp.EQ,
    exp.NEQ,
    exp.GT,
    exp.GTE,
    exp.LT,
    exp.LTE,
    exp.Between,
    exp.In,
    exp.Is,
    exp.NullSafeEQ,
    exp.NullSafeNEQ,
)


def _may_be_a_decimal(node: exp.Expr, query: exp.Expr) -> bool:
    """Whether the query still runs on PostgreSQL, and alike, when this whole number is a decimal.

    It follows the number up to the place that takes it. A place that is not known here is one
    that may want an integer, and so is a column of a derived table or CTE: a query can read it
    in more ways than by its name. ``unknown`` counts what was added that may be a date: with one,
    a place that takes no date says that it is none; two may be dates with a number between them."""
    unknown = 0
    while node is not query and (parent := node.parent) is not None:
        first = node.arg_key == "this"
        if isinstance(parent, exp.Add | exp.Sub):
            if unknown < 2:
                unknown += not _counts(parent.expression if first else parent.this)
        elif isinstance(parent, TAKES_NO_DATE):
            if unknown > 1:
                return False
            unknown = 0
        elif isinstance(parent, exp.Count):
            return not unknown
        elif isinstance(parent, exp.Div | exp.Avg):
            return unknown < 2
        elif isinstance(parent, exp.Round):  # with no number of digits it gives a double
            return first and parent.args.get("decimals") is not None and unknown < 2
        elif isinstance(parent, exp.Cast):
            return parent.to.this in NUMBERS and unknown < 2
        elif isinstance(parent, COMPARISON):
            others = [n for n in parent.iter_expressions() if n is not node]
            return not unknown or (unknown == 1 and any(_counts(n) for n in others))
        elif isinstance(parent, exp.Window | exp.Filter) and not first:
            return not unknown and node.arg_key == "partition_by"
        elif isinstance(parent, exp.Group):
            return not unknown
        elif isinstance(parent, exp.Ordered):  # in WITHIN GROUP the value comes out
            order = parent.parent
            sorts = (exp.Select, exp.SetOperation, exp.Window, exp.Subquery)
            return not unknown and order is not None and isinstance(order.parent, sorts)
        elif isinstance(parent, exp.Select):
            # sqlglot puts a query with QUALIFY into a derived table
            result = parent.args.get("qualify") is None and _is_the_result(parent, query)
            return not unknown and node.arg_key == "expressions" and result
        elif not isinstance(parent, (*SAME_TYPE, exp.Window, exp.Filter)):
            return False
        node = parent
    return not unknown


def _is_the_result(select: exp.Expr, query: exp.Expr) -> bool:
    """Whether the columns of a SELECT are those of the query, or an EXISTS or IN takes them."""
    while select is not query and isinstance(select.parent, exp.SetOperation | exp.Subquery):
        holder = select.parent
        if isinstance(holder, exp.Subquery) and isinstance(holder.parent, exp.In):
            return True
        select = holder
    return select is query or isinstance(select.parent, exp.Exists | exp.In)


def _counts(node: exp.Expr) -> bool:
    """Whether the text says that this is a number and no date."""
    sums = (exp.Paren, exp.Add, exp.Sub)
    parts = node.walk(prune=lambda n: not isinstance(n, sums))
    return all(_is_a_number(n) for n in parts if not isinstance(n, sums))


def _is_a_number(node: exp.Expr) -> bool:
    if isinstance(node, exp.Column):  # PostgreSQL multiplies, divides and sums no date
        select = node.parent_select
        return select is not None and any(
            node == _bare(side) and side.parent_select is select
            for other in select.find_all(*TAKES_NO_DATE, exp.Div, exp.Avg)
            for side in other.iter_expressions()
        )
    number = (*TAKES_NO_DATE, exp.Div, exp.Avg, exp.Count, exp.Round)
    return _is_number(node) or isinstance(node, number) or _is_cast(node, NUMBERS)
