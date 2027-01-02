"""Keep the fraction of a division that an engine would do on whole numbers.

In the neutral dialect ``a / b`` keeps its fraction (D-019). sqlglot writes that for an engine that
divides whole numbers by casting the dividend, but not for ``a / b / CAST(c AS DECIMAL(10, 2))``:
the cast at the end makes it write the whole chain as it stands, so the engine cuts ``a / b``.
``for_sqlite`` repairs the chain from the types SQLite finds in each row. PostgreSQL chooses its
operators from types that the text does not show, so ``sum_for_postgres`` repairs one form only, in
which the text states every type.
"""

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

import sqlglot
from sqlglot import exp

Type = exp.DataType.Type
REAL = exp.DataType.REAL_TYPES  # beside one of these sqlglot writes a division as it stands
MAX_INT = 2**31 - 1
# Each operation on a double is off by 2**-53 at most. Four of them, on a first operand and four
# others that are rounded too, stay within 1e-15 of the exact value.
SHORT = 4
# Functions that can give another value the second time, or that sqlglot does not know
_UNKNOWN = (exp.Anonymous, exp.AnonymousAggFunc, exp.Rand, exp.Randn, exp.Randstr, exp.Uuid)
# Functions that one row can read a second time: no function of a user hides behind them
_REPEATED = (exp.Cast, exp.Case, exp.If, exp.Coalesce, exp.Nullif, exp.Connector)
# Aggregates of SQLite that sqlglot reads as a function it does not know
_AGGREGATES = {
    "TOTAL",
    "JSON_GROUP_ARRAY",
    "JSON_GROUP_OBJECT",
    "JSONB_GROUP_ARRAY",
    "JSONB_GROUP_OBJECT",
    "MEDIAN",
    "PERCENTILE",
    "PERCENTILE_CONT",
    "PERCENTILE_DISC",
    "GEOPOLY_GROUP_BBOX",
}

# One row per operation: n of them are done, h is the value and v the next operand. As long as the
# value is a whole number, or was a REAL from the start, h is what SQLite gives and l is null. Once
# a whole number became a REAL, h + l is the value in twice the precision of a double: l is the
# remainder of a division, divided too, or what a product lost. Dekker's product gives both without
# an error, from halves that hold 26 bits. Where a half would be too large for a double, l is null
# again and the rest is plain SQLite. The first row reads each operand once.
_LOST = "TYPEOF(h) = 'integer' AND TYPEOF(v) = 'integer' AND h % v <> 0"
_SPLIT = "(134217729.0 * {0} - (134217729.0 * {0} - {0}))"
_HALF = _SPLIT.format("v")
_REST = f"(v - CASE TYPEOF(v) WHEN 'integer' THEN CAST({_HALF} AS INTEGER) ELSE {_HALF} END)"


def _left_by(product: str, factor: str) -> str:
    """``product - factor * v``, where the two are almost the same."""
    high = _SPLIT.format(factor)
    return f"{product} - {high} * {_HALF} - ({factor} - {high}) * {_HALF} - {factor} * {_REST}"


# what h has lost already: a REAL does not hold every digit of a large whole number
_LOW = (
    "COALESCE(l, CASE TYPEOF(h) WHEN 'integer' THEN h - CAST(CAST(h AS REAL) AS INTEGER) "
    "ELSE 0 END)"
)
_DIVIDED = f"CASE WHEN {_LOST} THEN CAST(h AS REAL) / v ELSE h / v END"
_DIVIDED_LOW = (
    f"CASE WHEN {_LOST} OR TYPEOF(h) = 'integer' AND TYPEOF(v) = 'real' OR NOT l IS NULL THEN "
    f"({_left_by('h', '(1.0 * h / v)')} + {_LOW}) / v END"
)
_TIMES_LOW = (
    "CASE WHEN TYPEOF(h) = 'integer' AND TYPEOF(h * v) = 'real' OR NOT l IS NULL THEN "
    f"{_LOW} * v - ({_left_by('h * v', 'h')}) END"
)


def _exact(value: exp.Expr) -> bool:
    """A cast to DOUBLE or DECIMAL(p, s), the divisors that ask for a fraction."""
    value = value.unnest()
    return isinstance(value, exp.Cast) and (
        value.is_type(Type.DOUBLE)
        or (value.is_type(Type.DECIMAL) and len(value.to.expressions) == 2)
    )


def _as_written(div: exp.Div) -> bool:
    return div.left.is_type(*REAL) or div.right.is_type(*REAL)


def _steps(last: exp.Expr) -> list[exp.Binary]:
    """The operations of a product without parentheses, ``a * b / c``, in the order they run."""
    steps: list[exp.Binary] = []
    while isinstance(last, exp.Mul | exp.Div):
        steps.append(last)
        last = last.this
    return steps[::-1]


def _operands(steps: list[exp.Binary]) -> list[exp.Expr]:
    return [steps[0].this, *(step.expression for step in steps)]


def _cast_by_sqlglot(steps: list[exp.Binary]) -> set[int]:
    """The divisions of which sqlglot makes the dividend REAL. It writes what stands right before a
    division that it does not cast as it stands too."""
    cast = set()
    written = False
    for i, step in reversed(list(enumerate(steps))):
        if not isinstance(step, exp.Div):
            written = False
        elif not written:
            written = _as_written(step)
            cast |= set() if written else {i}
    return cast


def _whole_until(steps: list[exp.Binary], cast: set[int]) -> int:
    """How many of the steps can have a whole number before them and a whole operand in SQLite."""
    if _never_cut(steps[0].this):
        return 0
    for i, step in enumerate(steps):
        if i in cast or _never_cut(step.expression):
            return i
    return len(steps)


def _never_cut(node: exp.Expr) -> bool:
    """Whether a division of it or by it loses nothing: it has a fraction, or is 0 or NULL."""
    if isinstance(node, exp.Null) or (_whole(node) and int(node.name) == 0):
        return True
    if isinstance(node, exp.Paren | exp.Neg | exp.Abs):
        return _never_cut(node.this)
    if isinstance(node, exp.Coalesce):
        return all(_never_cut(n) for n in (node.this, *node.expressions))
    if isinstance(node, exp.Case):
        found = [branch.args["true"] for branch in node.args["ifs"]]
        return all(_never_cut(n) for n in (*found, node.args.get("default") or exp.Null()))
    return _fractional(node)


def _fractional(node: exp.Expr) -> bool:
    """Whether SQLite surely has a REAL here, or NULL, so that no division by it or of it is cut."""
    if isinstance(node, exp.Cast):
        return node.is_type(Type.DOUBLE, Type.FLOAT, Type.DECIMAL)
    if isinstance(node, exp.Literal):
        return not node.is_string and not node.is_int
    if isinstance(node, exp.Paren | exp.Neg | exp.Abs | exp.Sum):
        return _fractional(node.this)
    if isinstance(node, exp.Mul | exp.Div):
        steps = _steps(node)
        return bool(_cast_by_sqlglot(steps)) or any(_fractional(o) for o in _operands(steps))
    if isinstance(node, exp.Add | exp.Sub):
        return _fractional(node.left) or _fractional(node.right)
    return isinstance(node, exp.Avg)


def _bare(node: exp.Expr) -> exp.Expr:
    copy = node.copy()
    for part in copy.walk():
        part.comments = None
    return copy


def _is_aggregate(node: exp.Expr) -> bool:
    if isinstance(node, exp.Max | exp.Min) and node.expressions:
        return False  # MAX(a, b) reads one row
    if isinstance(node, exp.Anonymous):
        return node.name.upper() in _AGGREGATES
    return isinstance(node, exp.AggFunc)


def _repeatable(node: exp.Expr) -> bool:
    """Whether the operand, of one row, can be written again: it calls no function of a user and
    holds no other division."""
    return not any(
        isinstance(n, exp.Div) or (isinstance(n, exp.Func) and not isinstance(n, _REPEATED))
        for n in node.walk()
    )


def _can_move(node: exp.Expr) -> bool:
    """Whether the operand can stand in a query inside the expression. An aggregate or a window
    would read the rows of that query, and a function that is not known may be an aggregate."""
    return not any(
        isinstance(n, exp.Window | exp.Query)
        or _is_aggregate(n)
        or (isinstance(n, exp.Anonymous) and not n.find(exp.Column))
        for n in node.walk()
    )


def _may_change(node: exp.Expr) -> bool:
    """Whether the operand can have another value when it is written a second time. SQLite computes
    an aggregate that is written twice once, whatever it reads, but not a window."""
    windows = node.find(exp.Window, exp.Query) is not None
    return any(
        isinstance(n, _UNKNOWN) and not _is_aggregate(n)
        for n in node.walk(
            prune=lambda n: not windows and (_is_aggregate(n) or isinstance(n, exp.Filter))
        )
    )


@dataclass(frozen=True)
class _Run:
    """The operations of a product. SQLite can cut a division among the first ``cut``."""

    steps: list[exp.Binary]
    cut: int
    simple: bool  # the operands that can be written again cost nothing
    moves: bool  # the product can be computed in a query of its own

    def repair(self) -> None:
        if not self.moves:
            self._where_it_stands()
        elif self.simple and len(self.steps) <= SHORT:
            self._in_place(self.steps[: self.cut])
        else:
            self._chain()

    def _where_it_stands(self) -> None:
        """Without a query of its own, so the operands are written again. If one can have another
        value then, the first one is made REAL instead, which holds no more than 53 bits."""
        first = self.steps[0].this
        if any(_may_change(o) for o in _operands(self.steps)[: self.cut + 1]):
            self.steps[0].set("this", exp.cast(first, Type.DOUBLE))
            return
        if len(self.steps) <= SHORT:
            self._in_place(self.steps[: self.cut])
            return
        # One product of the plain numbers rounds once. A REAL keeps the divisions it has.
        before = self.steps[-1].copy()
        steps, rest = _merged(self.steps[: self.cut]), _merged(self.steps[self.cut :])
        self._in_place(steps)
        if len(steps) + len(rest) < len(self.steps):
            last = (rest or steps)[-1]
            is_real = exp.Typeof(this=_bare(first)).eq("real")
            either = exp.Case(ifs=[exp.If(this=is_real, true=before)])
            last.replace(either)
            either.set("default", last)

    @staticmethod
    def _in_place(steps: list[exp.Binary]) -> None:
        """Make a divisor REAL when the whole number before it is no multiple of it. Another
        value keeps its division: the divisor then is REAL beside a REAL, or NULL."""
        before = _bare(steps[0].this)
        for step in steps:
            operand = _bare(step.expression)
            if isinstance(step, exp.Div):
                left = exp.NEQ(
                    this=exp.Mod(this=before.copy(), expression=operand.copy()),
                    expression=exp.Literal.number(0),
                )
                real = exp.cast(operand.copy(), Type.DOUBLE)
                step.set("expression", exp.Case().when(left, real).else_(step.expression))
                step.set("typed", True)
                before = exp.Div(this=before, expression=operand, typed=True)
            else:
                before = exp.Mul(this=before, expression=operand)

    def _chain(self) -> None:
        operands = _operands(self.steps)
        count = len(self.steps)
        kept = [i for i, operand in enumerate(operands) if i > 1 and not _whole(operand)]
        names = "".join(f", d{i}" for i in kept)
        by_number = " ".join(
            f"WHEN {i} THEN {f'd{i}' if i in kept else f'_operand.o{i}'}"
            for i in range(2, len(operands))
        )
        value, low = _DIVIDED, _DIVIDED_LOW
        times = [str(i) for i, step in enumerate(self.steps) if isinstance(step, exp.Mul)]
        if times:
            is_times = f"n IN ({', '.join(times)})"
            value = f"CASE WHEN {is_times} THEN h * v ELSE {value} END"
            low = f"CASE WHEN {is_times} THEN {_TIMES_LOW} ELSE {low} END"
        query = sqlglot.parse_one(
            f"WITH RECURSIVE _chain(n, h, l, v{names}) AS ("
            f"SELECT 0, _operand.o0 + 0, NULL, _operand.o1 + 0"
            f"{''.join(f', _operand.o{i} + 0' for i in kept)} UNION ALL "
            f"SELECT n + 1, {value}, {low}, "
            f"{f'CASE n + 2 {by_number} END' if by_number else 'NULL'}{names} "
            f"FROM _chain WHERE n < {count}) "
            f"SELECT COALESCE(h + l, h) FROM _chain WHERE n = {count}",
            dialect="sqlite",
        )
        for mark in list(query.find_all(exp.Column)):
            if mark.table == "_operand":
                mark.replace(operands[int(mark.name[1:])])
        self.steps[-1].replace(exp.Subquery(this=query))


def _whole(node: exp.Expr) -> bool:
    return isinstance(node, exp.Literal) and node.is_int


def _merged(steps: list[exp.Binary]) -> list[exp.Binary]:
    """Write successive operations with plain whole numbers, ``/ 5 * 6 / 4``, as one division and
    one product, ``/ 10 * 3``. Returns the steps that are left."""
    kept: list[exp.Binary] = []
    group: list[exp.Binary] = []
    ratio = Fraction(1)
    for step in [*steps, None]:
        number = int(step.expression.name) if step and _whole(step.expression) else 0
        by = Fraction(number or 1) ** (-1 if isinstance(step, exp.Div) else 1)
        if step and number and max((ratio * by).as_integer_ratio()) < 10**300:
            group.append(step)
            ratio *= by
            continue
        kept += _as_one(group, ratio) if len(group) > 1 else group
        group, ratio = ([step], by) if step and number else ([], Fraction(1))
        kept += [step] if step and not number else []
    return kept


def _as_one(group: list[exp.Binary], ratio: Fraction) -> list[exp.Binary]:
    comments = [text for step in group for text in step.expression.comments or []]
    divisor, factor = (exp.Literal.number(n) for n in (ratio.denominator, ratio.numerator))
    divisor.comments = comments
    place = exp.Null()
    first = group[0].this
    group[-1].replace(place)
    left: list[exp.Binary] = [exp.Div(this=first, expression=divisor)]
    if ratio.numerator != 1:
        left.append(exp.Mul(this=left[0], expression=factor))
    place.replace(left[-1])
    return left


def _run(last: exp.Expr) -> _Run | None:
    """The product that ends with ``last``, if SQLite can cut a division before an exact divisor,
    or if it has so many operations that the rounding of each can add up."""
    steps = _steps(last)
    divided = [i for i, step in enumerate(steps) if isinstance(step, exp.Div)]
    if not any(_exact(steps[i].expression) for i in divided[1:]):
        return None
    cast = _cast_by_sqlglot(steps) if len(steps) <= SHORT else set()
    cut = _whole_until(steps, cast)
    if cut <= divided[0]:
        return None
    operands = _operands(steps)
    return _Run(
        steps,
        cut,
        simple=all(_repeatable(o) for o in operands[: cut + 1]),
        moves=all(_can_move(o) for o in operands) and any(o.find(exp.Column) for o in operands),
    )


def for_sqlite(tree: exp.Expr) -> exp.Expr:
    """The expression for SQLite, where a chain such as ``a / b / CAST(c AS DOUBLE)`` keeps the
    fraction of ``a / b``. A quotient that is whole stays a whole number, which a REAL could round,
    but for an aggregate or a window beside a function that is not known. The tree is not
    changed."""
    root = exp.Paren(this=tree.copy())
    lasts = [
        node
        for node in root.find_all(exp.Mul, exp.Div)
        if not (isinstance(node.parent, exp.Mul | exp.Div) and node.arg_key == "this")
    ]
    # the inner ones first, so that an operand that is copied is repaired already
    for run in [found for last in reversed(lasts) if (found := _run(last))]:
        run.repair()
    repaired: exp.Expr = root.this
    return repaired


def sum_for_postgres(tree: exp.Expr, declared: Callable[[exp.Column], bool]) -> exp.Expr:
    """The expression for PostgreSQL of a measure with the aggregation ``sum``. Only
    ``CAST(a AS INTEGER) / n / CAST(b AS <DOUBLE or DECIMAL(p, s)>)`` changes, with two fields and
    a whole number n: the first division then is one of the type of the last. Every other
    expression keeps its text, since PostgreSQL can divide a field as REAL, MONEY or another type.
    The tree is not changed."""
    last: exp.Expr = tree.this
    if not (isinstance(last, exp.Div) and isinstance(last.this, exp.Div)):
        return tree
    dividend, number, divisor = last.this.this, last.this.expression, last.expression
    if not (
        _plain_cast(dividend, declared)
        and dividend.is_type(Type.INT)
        and not dividend.to.expressions
        and _whole(number)
        and 1 <= int(number.name) <= MAX_INT
        and _plain_cast(divisor, declared)
        and _exact(divisor)
    ):
        return tree
    kind = Type.DOUBLE if divisor.is_type(Type.DOUBLE) else Type.DECIMAL
    tree = tree.copy()
    first = _steps(tree.this)[0]
    first.set("this", exp.cast(first.this, kind))
    return tree


def _plain_cast(node: exp.Expr, declared: Callable[[exp.Column], bool]) -> bool:
    return (
        type(node) is exp.Cast
        and isinstance(node.this, exp.Column)
        and declared(node.this)
        and {key for key, value in node.args.items() if value} == {"this", "to"}
    )
