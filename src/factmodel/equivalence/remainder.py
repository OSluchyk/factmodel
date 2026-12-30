"""Write ``x % y`` so that SQLite and PostgreSQL keep its fraction, as DuckDB does (D-080).

SQLite makes whole numbers of both sides of ``%``, and PostgreSQL has no ``%`` for a DOUBLE
PRECISION. The type of a column is not known here, so the text decides by the value on SQLite,
and on PostgreSQL it takes each number as a decimal.
"""

from collections.abc import Iterator

from sqlglot import exp

INTEGERS = frozenset({exp.DType.TINYINT, exp.DType.SMALLINT, exp.DType.INT, exp.DType.BIGINT})
DECIMALS = frozenset({exp.DType.DECIMAL})
FLOATS = frozenset({exp.DType.DOUBLE, exp.DType.FLOAT})
NUMBERS = INTEGERS | DECIMALS | FLOATS
# from here up SQLite reads a whole number as a REAL
INT64 = 2**63


def keep_fractions(tree: exp.Expr, dialect: str) -> None:
    """Change each remainder of the tree in place. Any other engine keeps the text of sqlglot."""
    if dialect == "sqlite":
        _by_the_type_of_the_value(tree)
    elif dialect == "postgres":
        _as_decimals(tree)


def _is_cast(node: exp.Expr, kinds: frozenset[exp.DType]) -> bool:
    return isinstance(node, exp.Cast) and node.to.this in kinds


def _is_number(node: exp.Expr) -> bool:
    node = node.this if isinstance(node, exp.Neg) else node
    return isinstance(node, exp.Literal) and not node.is_string


# --- SQLite ------------------------------------------------------------------------------------


def _by_the_type_of_the_value(tree: exp.Expr) -> None:
    """``mod()`` where a side is a REAL, and ``%`` where none is.

    ``mod()`` computes in floats, so for every number it would lose a whole number above 2**53."""
    # the inner ones first: an outer one repeats its sides
    for last in reversed([m for m in tree.find_all(exp.Mod) if not _is_dividend(m)]):
        numbers = _chain(last)
        if not all(_stays_whole(n) for n in numbers):
            last.replace(_remainder(numbers))


def _is_dividend(node: exp.Mod) -> bool:
    outer: exp.Expr = node
    while isinstance(outer.parent, exp.Paren):
        outer = outer.parent
    return isinstance(outer.parent, exp.Mod) and outer.arg_key == "this"


def _chain(last: exp.Mod) -> list[exp.Expr]:
    """The numbers of ``a % b % c``, from the first dividend to the last divisor."""
    divisors: list[exp.Expr] = []
    node: exp.Expr = last
    while isinstance(node, exp.Mod):
        divisors.append(node.expression.unnest())
        node = node.this.unnest()
    return [node, *reversed(divisors)]


def _stays_whole(node: exp.Expr) -> bool:
    """Whether the text says that ``%`` of SQLite loses nothing of the number."""
    if _is_number(node):
        value = float((node.this if isinstance(node, exp.Neg) else node).name)
        return value.is_integer() and value < INT64
    return isinstance(node, exp.Count) or _is_cast(node, INTEGERS)


def _is_real(node: exp.Expr) -> bool:
    """Whether the text says that the number is a REAL."""
    if _is_number(node):
        return not _stays_whole(node)
    return isinstance(node, exp.Div) or _is_cast(node, FLOATS)


def _remainder(numbers: list[exp.Expr]) -> exp.Expr:
    """The text of a chain. It is not nested for each ``%``, which would double it each time: in
    a chain with a REAL only the first remainder can still be one of two large whole numbers."""
    whole = _joined(numbers)
    if all(_stays_whole(n) for n in numbers):
        return whole
    real = _function("MOD", *numbers[:2]) if len(numbers) == 2 else _remainder(numbers[:2])
    for divisor in numbers[2:]:
        real = _function("MOD", real, divisor)
    if any(_is_real(n) for n in numbers):
        return real
    types = [_function("TYPEOF", n) for n in numbers if not _stays_whole(n)]
    a_real = exp.In(this=exp.Literal.string("real"), expressions=types)
    return exp.Case(ifs=[exp.If(this=a_real, true=real)], default=whole)


def _joined(numbers: list[exp.Expr]) -> exp.Expr:
    whole = _side(numbers[0])
    for divisor in numbers[1:]:
        whole = exp.Mod(this=whole, expression=_side(divisor))
    return whole


def _side(node: exp.Expr) -> exp.Expr:
    side = node.copy()
    return exp.Paren(this=side) if isinstance(side, exp.Binary | exp.Unary) else side


def _function(name: str, *arguments: exp.Expr) -> exp.Anonymous:
    # sqlglot writes its own MOD as %
    return exp.Anonymous(this=name, expressions=[a.copy() for a in arguments])


# --- PostgreSQL --------------------------------------------------------------------------------


def _as_decimals(tree: exp.Expr) -> None:
    """Take each side as a decimal, by way of its text: a cast from a double keeps 15 digits.

    A whole number becomes a decimal too, and then PostgreSQL refuses it where it takes only an
    integer: as an argument of SUBSTRING, or added to a date. So a query with a remainder in a
    place that may be such a one keeps its text, unless PostgreSQL refuses that text already. It
    is the whole query, because an expression of GROUP BY has to stay the same everywhere."""
    remainders = list(tree.find_all(exp.Mod))
    sides = [side for m in remainders for side in (m.this, m.expression)]
    if not any(_is_double(side.unnest()) for side in sides):
        changed = [m for m in remainders if not (_is_exact(m.this) and _is_exact(m.expression))]
        if not all(_may_be_a_decimal(m, tree, frozenset()) for m in changed):
            return
    for side in sides:
        if not _is_exact(side):
            text = exp.cast(side.unnest().copy(), "text")
            side.replace(exp.cast(text, "decimal"))


def _is_double(node: exp.Expr) -> bool:
    """Whether the text says that PostgreSQL has a double here, for which it has no ``%``."""
    if isinstance(node, exp.Div):  # sqlglot casts a side to a double, unless one has a cast
        real = exp.DataType.REAL_TYPES
        return not (node.this.is_type(*real) or node.expression.is_type(*real))
    return _is_cast(node, FLOATS)


def _is_exact(node: exp.Expr) -> bool:
    """Whether PostgreSQL has a whole number or a decimal here."""
    node = node.unnest()
    return (
        _is_number(node)
        or isinstance(node, exp.Count | exp.Mod)
        or _is_cast(node, INTEGERS | DECIMALS)
    )


# the result has the type of what goes in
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
# no whole number comes out, whatever goes in
NO_INTEGER = (exp.Div, exp.Avg, exp.Count, exp.Round, exp.Floor, exp.Ceil)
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


def _may_be_a_decimal(node: exp.Expr, tree: exp.Expr, followed: frozenset[str]) -> bool:
    """Whether the query still runs on PostgreSQL when this whole number becomes a decimal.

    It follows the number up to the place that takes it. A place that is not known here is one
    that may want an integer. ``maybe_a_date`` says that something was added that can be one."""
    maybe_a_date = False
    while (parent := node.parent) is not None:
        if isinstance(parent, exp.Add | exp.Sub):
            other = parent.expression if node.arg_key == "this" else parent.this
            maybe_a_date = maybe_a_date or not _counts(other, tree)
        elif isinstance(parent, ARITHMETIC):
            maybe_a_date = False
        elif isinstance(parent, NO_INTEGER):
            return node.arg_key == "this" or isinstance(parent, exp.Div)
        elif isinstance(parent, COMPARISON):
            others = [n for n in parent.iter_expressions() if n is not node]
            return not maybe_a_date or any(_counts(n, tree) for n in others)
        elif isinstance(parent, exp.Cast):
            return parent.to.this in NUMBERS
        elif isinstance(parent, exp.Window | exp.Filter) and node.arg_key != "this":
            return not maybe_a_date and node.arg_key == "partition_by"
        elif isinstance(parent, exp.Group | exp.Ordered):
            return not maybe_a_date
        elif isinstance(parent, exp.Select):
            if maybe_a_date or node.arg_key != "expressions":
                return False
            holder = parent.parent
            if isinstance(holder, exp.Subquery | exp.CTE):
                if isinstance(holder, exp.CTE) or isinstance(holder.parent, exp.From | exp.Join):
                    return _column_may_be_a_decimal(node.alias_or_name, tree, followed)
                parent = holder  # one value, used in the query around it
            else:
                while isinstance(holder, exp.SetOperation):
                    holder = holder.parent
                return holder is None or isinstance(holder, exp.Exists | exp.In)
        elif not isinstance(parent, (*SAME_TYPE, exp.Window, exp.Filter)):
            return False
        node = parent
    return not maybe_a_date


def _column_may_be_a_decimal(name: str, tree: exp.Expr, followed: frozenset[str]) -> bool:
    """The same for a column of a derived table or CTE: each column of that name is followed."""
    name = name.lower()
    if name in followed:
        return True
    if any(alias.columns for alias in tree.find_all(exp.TableAlias)):  # it may have another name
        return False
    return all(
        _may_be_a_decimal(column, tree, followed | {name})
        for column in tree.find_all(exp.Column)
        if column.name.lower() == name
    )


def _counts(node: exp.Expr, tree: exp.Expr) -> bool:
    """Whether the text says that this is a number and no date."""
    node = node.unnest()
    if isinstance(node, exp.Add | exp.Sub):
        return _counts(node.this, tree) and _counts(node.expression, tree)
    if isinstance(node, exp.Column):
        return any(node == other for other in _multiplied(tree))
    return _is_number(node) or isinstance(node, ARITHMETIC + NO_INTEGER) or _is_cast(node, NUMBERS)


def _multiplied(tree: exp.Expr) -> Iterator[exp.Expr]:
    """What the query multiplies, divides or sums: PostgreSQL does that with no date."""
    for node in tree.find_all(*ARITHMETIC, exp.Div, exp.Avg):
        yield from (side.unnest() for side in node.iter_expressions())
