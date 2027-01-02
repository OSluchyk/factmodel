"""Keep the fraction of a division that an engine would do on whole numbers.

In the neutral dialect ``a / b`` keeps its fraction (D-019). sqlglot writes that for an engine that
divides whole numbers by casting the dividend, but not for ``a / b / CAST(c AS DECIMAL(10, 2))``:
the cast at the end makes it write the whole chain as it stands, so the engine cuts ``a / b``.
``for_sqlite`` repairs the chain from the types SQLite finds in each row. PostgreSQL chooses its
operators from types that the text does not show, so ``sum_for_postgres`` repairs one form only, in
which the text states every type.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace

import sqlglot
from sqlglot import exp

Type = exp.DataType.Type
REAL = exp.DataType.REAL_TYPES  # beside one of these sqlglot writes a division as it stands
MAX_INT = 2**31 - 1
# Each operation on a double is off by 2**-53 at most. Four of them, on a first operand and four
# others that are rounded too, stay within 1e-15 of the exact value.
SHORT = 4
# Eight of them do so as well, unless an operand has more digits than a double holds.
IN_PLACE = 8
# An expression of more parts than this is not written a second time.
LARGE = 200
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


def _whole_until(steps: list[exp.Binary]) -> int:
    """How many of the steps can have a whole number before them and a whole operand in SQLite:
    those before the first operand with a fraction, or the first dividend that sqlglot casts."""
    cast = set()
    written = False  # sqlglot writes what stands right before such a division as it stands too
    for i, step in reversed(list(enumerate(steps))):
        if not isinstance(step, exp.Div):
            written = False
        elif not written:
            written = _as_written(step)
            cast |= set() if written else {i}
    if _fractional(steps[0].this):
        return 0
    for i, step in enumerate(steps):
        if i in cast or _fractional(step.expression):
            return i
    return len(steps)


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
        return _whole_until(steps) < len(steps)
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


def _reads_other_rows(node: exp.Expr) -> bool:
    """Whether an aggregate, a window or a query is in the operand. Such an operand cannot move
    into a query of its own, where it would read other rows."""
    return any(_is_aggregate(n) or isinstance(n, exp.Window | exp.Query) for n in node.walk())


def _repeatable(node: exp.Expr, own_query: bool) -> bool:
    """Whether the operand can be written again. Where the chain can have a query of its own, only
    if it calls no function. Else also with a function that SQLite itself has, and an aggregate:
    SQLite computes one that is written twice once, whatever it reads."""
    if sum(1 for _ in node.walk()) > LARGE:
        return False
    if own_query:
        return not any(
            isinstance(n, exp.Div) or (isinstance(n, exp.Func) and not isinstance(n, _REPEATED))
            for n in node.walk()
        )
    windows = node.find(exp.Window) is not None
    return not any(
        isinstance(n, _UNKNOWN) and not _is_aggregate(n)
        for n in node.walk(prune=lambda n: not windows and _is_aggregate(n))
    )


@dataclass(frozen=True)
class _Run:
    """The operations from the first division of a product on. SQLite can cut the first ``cut``."""

    steps: list[exp.Binary]
    cut: int
    repeatable: bool
    own_query: bool
    aggregates_move: bool

    def repair(self) -> None:
        if self.own_query and (len(self.steps) > SHORT or not self.repeatable):
            self._chain()
        elif self.repeatable:
            first, rest = self.steps[: self.cut], self.steps[self.cut :]
            if len(self.steps) > SHORT:
                first, rest = _merged(first), _merged(rest)
            if len(first) + len(rest) > IN_PLACE and self.aggregates_move:
                replace(self, steps=first + rest)._chain()
            else:
                self._in_place(first)
        else:
            start = self.steps[0]
            start.set("this", exp.cast(start.this, Type.DOUBLE))

    def _in_place(self, steps: list[exp.Binary]) -> None:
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
            f"WHEN {i} THEN {f'd{i}' if i in kept else operand.name}"
            for i, operand in enumerate(operands)
            if i > 1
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
    """Write successive divisions by whole numbers as one division by their product, which rounds
    once. A whole number is cut by that as it is by all of them. Returns the steps that are left."""
    kept: list[exp.Binary] = []
    for step in steps:
        before = kept[-1] if kept else None
        if (
            isinstance(step, exp.Div)
            and isinstance(before, exp.Div)
            and _whole(step.expression)
            and _whole(before.expression)
            and (product := int(before.expression.name) * int(step.expression.name)) < 10**300
        ):
            step.set("this", before.this)
            step.set("expression", exp.Literal.number(product))
            kept.pop()
        kept.append(step)
    return kept


def _run(last: exp.Expr, aggregates_move: bool) -> _Run | None:
    """The product that ends with ``last``, if SQLite can cut a division before an exact divisor."""
    steps = _steps(last)
    while steps and isinstance(steps[0], exp.Mul):
        steps.pop(0)
    if not any(isinstance(step, exp.Div) and _exact(step.expression) for step in steps[1:]):
        return None
    cut = _whole_until(steps)
    if not cut:
        return None
    operands = _operands(steps)
    own_query = any(o.find(exp.Column) for o in operands) and not any(
        _reads_other_rows(o) for o in operands
    )
    repeatable = all(_repeatable(o, own_query) for o in operands[: cut + 1])
    return _Run(steps, cut, repeatable, own_query, aggregates_move)


def for_sqlite(tree: exp.Expr) -> exp.Expr:
    """The expression for SQLite, where a chain such as ``a / b / CAST(c AS DOUBLE)`` keeps the
    fraction of ``a / b``. A quotient that is whole stays a whole number, which a REAL could round.
    The tree is not changed."""
    root = exp.Paren(this=tree.copy())
    lasts = [
        node
        for node in root.find_all(exp.Mul, exp.Div)
        if not (isinstance(node.parent, exp.Mul | exp.Div) and node.arg_key == "this")
    ]
    # An aggregate in a query inside the expression belongs to the query around it when it reads a
    # column of that one. SQLite refuses that beside a window over the same groups.
    aggregates_move = not any(
        isinstance(n, exp.Window | exp.Query) or (_is_aggregate(n) and not n.find(exp.Column))
        for n in root.walk()
    )
    # the inner ones first, so that an operand that is copied is repaired already
    for run in [found for last in reversed(lasts) if (found := _run(last, aggregates_move))]:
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
