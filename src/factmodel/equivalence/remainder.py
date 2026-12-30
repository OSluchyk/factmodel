"""Write ``x % y`` so that SQLite and PostgreSQL keep its fraction, as DuckDB does (D-080).

SQLite makes whole numbers of both sides of ``%``, and PostgreSQL has no ``%`` for a DOUBLE
PRECISION. The type of a column is not known here, so the text decides by the value on SQLite,
and on PostgreSQL it takes each number as a decimal.
"""

from collections.abc import Iterator
from decimal import Decimal

from sqlglot import exp

INTEGERS = frozenset({exp.DType.TINYINT, exp.DType.SMALLINT, exp.DType.INT, exp.DType.BIGINT})
DECIMALS = frozenset({exp.DType.DECIMAL})
FLOATS = frozenset({exp.DType.DOUBLE, exp.DType.FLOAT})
NUMBERS = INTEGERS | DECIMALS | FLOATS
# from here up SQLite reads a whole number as a REAL
INT64 = 2**63
# the mark of a whole query inside a larger one that the harness puts around it
WHOLE_QUERY = "whole_query"


def keep_fractions(tree: exp.Expr, dialect: str) -> None:
    """Change each remainder of the tree in place. Any other engine keeps the text of sqlglot."""
    if dialect == "sqlite":
        _by_the_type_of_the_value(tree)
    elif dialect == "postgres":
        # each query of a comparison is judged alone, so it gets the text it has when it runs alone
        for query in [n for n in tree.walk() if n.meta.get(WHOLE_QUERY)] or [tree]:
            _as_decimals(query)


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

# a REAL comes out when one goes in, and only then
PASSES_ON = (exp.Paren, exp.Neg, exp.Abs, exp.Add, exp.Sub, exp.Mul, exp.Mod)


def _by_the_type_of_the_value(tree: exp.Expr) -> None:
    """``mod()`` where a number of the remainder is a REAL, and ``%`` where none is.

    ``mod()`` computes in floats, so for every number it would lose a whole number above 2**53."""
    # the inner ones first: an outer one repeats what is in it
    for outer in reversed([m for m in tree.find_all(exp.Mod) if not _is_in_a_remainder(m)]):
        _rewrite(outer)


def _is_in_a_remainder(node: exp.Mod) -> bool:
    outer = node.parent
    while isinstance(outer, PASSES_ON) and not isinstance(outer, exp.Mod):
        outer = outer.parent
    return isinstance(outer, exp.Mod)


def _rewrite(outer: exp.Mod) -> None:
    """Rewrite a remainder and those it is computed from. Each repeats its own text as it was, and
    not the new text of the inner ones, which would double with each step. The new text is put in
    as text: nodes inside nodes would reach the recursion limit of Python in a long chain."""
    remainders = _remainders(outer)
    before = _remainders(outer.copy())
    for now, was in reversed(list(zip(remainders, before, strict=True))):
        numbers = [n for n in _numbers(was) if not _stays_whole(n)]
        if not numbers:
            continue
        # sqlglot writes its own MOD as %
        text = f"MOD({_text(_bare(now.this))}, {_text(_bare(now.expression))})"
        if not any(_is_real(n) for n in numbers):
            types = ", ".join(dict.fromkeys(f"TYPEOF({_text(n)})" for n in numbers))
            text = f"CASE WHEN 'real' IN ({types}) THEN {text} ELSE {_text(was)} END"
        now.replace(exp.Var(this=text))


def _text(node: exp.Expr) -> str:
    return node.sql(dialect="sqlite", identify=True)


def _parts(outer: exp.Expr) -> Iterator[exp.Expr]:
    """The nodes of a remainder down to the numbers it is computed from, an outer one first."""
    return outer.walk(prune=lambda node: not isinstance(node, PASSES_ON))


def _remainders(outer: exp.Expr) -> list[exp.Mod]:
    return [node for node in _parts(outer) if isinstance(node, exp.Mod)]


def _numbers(outer: exp.Expr) -> Iterator[exp.Expr]:
    return (node for node in _parts(outer) if not isinstance(node, PASSES_ON))


def _stays_whole(node: exp.Expr) -> bool:
    """Whether the text says that ``%`` of SQLite loses nothing of the number."""
    if _is_number(node):
        value = Decimal(node.name)
        return value < INT64 and value == int(value)
    return isinstance(node, exp.Count) or _is_cast(node, INTEGERS)


def _is_real(node: exp.Expr) -> bool:
    """Whether the text says that the number is a REAL."""
    if _is_number(node):
        return not _stays_whole(node)
    return isinstance(node, exp.Div) or _is_cast(node, FLOATS)


# --- PostgreSQL --------------------------------------------------------------------------------


def _as_decimals(query: exp.Expr) -> None:
    """Take each side as a decimal, by way of its text: a cast from a double keeps 15 digits.

    A whole number becomes a decimal too, and then PostgreSQL refuses it where it takes only an
    integer: as an argument of SUBSTRING, or added to a date. So a query with a remainder in a
    place that may be such a one keeps its text, unless PostgreSQL refuses that text already. It
    is the whole query, because an expression of GROUP BY has to stay the same everywhere."""
    remainders = list(query.find_all(exp.Mod))
    sides = [side for m in remainders for side in (m.this, m.expression)]
    if not any(_is_double(_bare(side)) for side in sides):
        changed = [m for m in remainders if not (_is_exact(m.this) and _is_exact(m.expression))]
        if not all(_may_be_a_decimal(m, query, frozenset()) for m in changed):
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
        return not (node.this.is_type(*real) or node.expression.is_type(*real))
    return _is_cast(node, FLOATS)


def _is_exact(node: exp.Expr) -> bool:
    """Whether PostgreSQL has a whole number or a decimal here."""
    node = _bare(node)
    node = _bare(node.this) if isinstance(node, exp.Neg) else node
    return (
        _is_number(node)
        or isinstance(node, exp.Count | exp.Mod)
        or _is_cast(node, INTEGERS | DECIMALS)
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
ARITHMETIC = (exp.Neg, exp.Abs, exp.Mul, exp.Mod, exp.Sum)
# what may hold an ORDER BY that only sorts
SORTED = (exp.Select, exp.SetOperation, exp.Window, exp.Subquery)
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


def _may_be_a_decimal(node: exp.Expr, query: exp.Expr, followed: frozenset[str]) -> bool:
    """Whether the query still runs on PostgreSQL, and alike, when this whole number is a decimal.

    It follows the number up to the place that takes it. A place that is not known here is one
    that may want an integer. ``unknown`` counts what was added that may be a date: with one, a
    place that takes no date says that it is none; two may be dates whose difference is a number."""
    unknown = 0
    while node is not query and (parent := node.parent) is not None:
        first = node.arg_key == "this"
        if isinstance(parent, exp.Add | exp.Sub):
            unknown += not _counts(parent.expression if first else parent.this)
        elif isinstance(parent, ARITHMETIC):
            if unknown > 1:
                return False
            unknown = 0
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
            return not unknown and order is not None and isinstance(order.parent, SORTED)
        elif isinstance(parent, exp.Select):
            if unknown or node.arg_key != "expressions":
                return False
            select: exp.Expr = parent
            while select is not query and isinstance(select.parent, exp.SetOperation):
                select = select.parent
            holder = select.parent
            if select is query or holder is None or isinstance(holder, exp.Exists):
                return True
            table = isinstance(holder.parent, exp.From | exp.Join)
            if isinstance(holder, exp.CTE) or (isinstance(holder, exp.Subquery) and table):
                return _column_may_be_a_decimal(node, parent, query, followed)
            if not isinstance(holder, exp.Subquery):
                return False
            parent = holder  # one value, or the numbers of an IN
        elif not isinstance(parent, (*SAME_TYPE, exp.Window, exp.Filter)):
            return False
        node = parent
    return not unknown


def _column_may_be_a_decimal(
    item: exp.Expr, select: exp.Select, query: exp.Expr, followed: frozenset[str]
) -> bool:
    """The same for a column of a derived table or CTE: each column of that name is followed."""
    first: exp.Expr = select
    while isinstance(first.parent, exp.SetOperation):
        first = first.parent
    while isinstance(first, exp.SetOperation):  # its columns have the names of its first SELECT
        first = first.this.unnest()
    stars = [s for s in query.find_all(exp.Select) if s.is_star]
    if (
        any(alias.columns for alias in query.find_all(exp.TableAlias))
        or any(a.recursive for a in query.find_all(exp.With))
        or any(isinstance(s.parent, exp.SetOperation) for s in stars)
        or not isinstance(first, exp.Select)
        or (first is not select and (select.is_star or first.is_star))
    ):  # the column may have another name, or has to keep its type
        return False
    if first is not select:
        item = first.selects[item.index or 0]
    name = item.alias_or_name.lower()
    if name in followed:
        return True
    return all(
        _may_be_a_decimal(column, query, followed | {name})
        for column in query.find_all(exp.Column)
        if column.name.lower() == name
    )


def _counts(node: exp.Expr) -> bool:
    """Whether the text says that this is a number and no date."""
    node = _bare(node)
    if isinstance(node, exp.Add | exp.Sub):
        return _counts(node.this) and _counts(node.expression)
    if isinstance(node, exp.Column):  # PostgreSQL multiplies, divides and sums no date
        select = node.parent_select
        return select is not None and any(
            node == _bare(side) and side.parent_select is select
            for other in select.find_all(*ARITHMETIC, exp.Div, exp.Avg)
            for side in other.iter_expressions()
        )
    number = (*ARITHMETIC, exp.Div, exp.Avg, exp.Count, exp.Round)
    return _is_number(node) or isinstance(node, number) or _is_cast(node, NUMBERS)
