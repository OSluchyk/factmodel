"""The SQL text of an expression, with the reading its tree has.

sqlglot reads ``x NOT IN (1) < y`` as ``(x NOT IN (1)) < y`` and writes that tree as
``NOT x IN (1) < y``, which it and every engine read as ``NOT (x IN (1) < y)``. ``sql_of`` puts
the parentheses in that keep the first reading. The text of a probe, of its fingerprint and of an
exported expression is written here.
"""

from collections.abc import Callable, Iterator
from typing import TypeGuard

from sqlglot import exp

from factmodel.model import joins

COMPARISONS = (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE)
_COMPARED = (*COMPARISONS, exp.NullSafeEQ, exp.NullSafeNEQ)
# an operand that no operator beside it can split
_ONE_OPERAND = (
    exp.Column,
    exp.Literal,
    exp.Boolean,
    exp.Null,
    exp.Paren,
    exp.Subquery,
    exp.Tuple,
    exp.Anonymous,
)
_QUANTIFIERS = ("ANY", "ALL", "SOME")
# what stands around a whole condition with a keyword, parentheses or semicolons of its own
_AROUND = (exp.Where, exp.Having, exp.Qualify, exp.Join, exp.Alias, exp.Paren, exp.Block)


def sql_of(
    tree: exp.Expr, dialect: str | None = None, *, identify: bool = False, comments: bool = True
) -> str:
    """The text of a tree in ``dialect``, or in the neutral one. A tree with no negated part that
    takes a comparison with it is written as sqlglot writes it. The tree is not changed."""
    if takes_a_comparison(tree):
        tree = tree.copy()
        _parenthesise(tree)
    return tree.sql(dialect=dialect, identify=identify, comments=comments)


def takes_a_comparison(tree: exp.Expr) -> bool:
    """Whether the tree holds a negated part that a comparison follows in the text, so that the NOT
    sqlglot writes in front negates the comparison too."""
    return any(_is_before_a_comparison(part) for part in tree.find_all(exp.Not))


def _is_before_a_comparison(part: exp.Not) -> bool:
    """Whether a comparison follows the negated part in the text: the part is the left operand of
    one, or the last operand of a comparison that is (``a = x NOT IN (1) = b``)."""
    node: exp.Expr = part
    while isinstance(node.parent, COMPARISONS):
        if node.arg_key == "this":
            return True
        node = node.parent
    return False


def _in_predicate(node: exp.Expr) -> bool:
    """Whether a node is an operator or parentheses that hold a comparison together: not AND or OR,
    which bind looser than NOT, and not a function such as ``REGEXP_LIKE``."""
    if isinstance(node, exp.Not | exp.Paren | exp.Escape):
        return True
    return isinstance(node, exp.Predicate) and not isinstance(node, exp.Func)


def _in_condition(node: exp.Expr) -> bool:
    return isinstance(node, exp.And | exp.Or) or _in_predicate(node)


def _outermost(node: exp.Expr, inside: Callable[[exp.Expr], bool]) -> exp.Expr:
    while node.parent is not None and inside(node.parent):
        node = node.parent
    return node


def _operators(top: exp.Expr, inside: Callable[[exp.Expr], bool]) -> Iterator[exp.Expr]:
    """The operators and parentheses from ``top`` down to the operands."""
    rest = [top]
    while rest:
        node = rest.pop()
        yield node
        rest += [child for child in node.iter_expressions() if inside(child)]


def _is_quantifier(node: exp.Expr) -> bool:
    """``ANY (...)`` and its like, which takes no parentheses. sqlglot reads ``ALL`` and ``SOME``
    of an array as a function it does not know."""
    if isinstance(node, exp.Any | exp.All):
        return True
    return isinstance(node, exp.Anonymous) and node.name.upper() in _QUANTIFIERS


def _begins_with_a_quantifier(operand: exp.Expr) -> bool:
    """Whether a quantifier stands first in the text of an operand. SQL has one only right after the
    operator of a comparison, so no parenthesis may stand between the two, also where sqlglot reads
    ``a = ANY (q) < b`` as ``a = (ANY (q) < b)``."""
    node = operand
    while not _is_quantifier(node):
        if not isinstance(node, exp.Binary | exp.Predicate) or isinstance(node, exp.Func):
            return False
        node = node.this
    return True


def _lift_comprehension(whole: exp.Expr) -> None:
    """In ``[x NOT IN (1) = y FOR x IN z]`` sqlglot hangs the FOR on ``y``, inside the condition.
    Put it around the whole condition, where it belongs, so no parentheses enclose it."""
    if whole.parent is None:
        return
    for node in list(_operators(whole, _in_condition)):
        for child in list(node.iter_expressions()):
            if isinstance(child, exp.Comprehension):
                child.replace(child.this)
                whole.replace(child)
                child.set("this", whole)
                return


def _wrap(node: exp.Expr) -> None:
    """Put parentheses around a node inside a tree. The node itself moves and not a copy, so what
    a caller has found inside it is still in the tree."""
    paren = exp.Paren()
    node.replace(paren)
    paren.set("this", node)


def _parenthesise(tree: exp.Expr) -> None:
    """Keep each negated part before a comparison one operand.

    The NOT in front also held together what follows it, so parentheses around the negated part
    alone could give a third reading: SQLite reads ``(NOT x IN (1)) = y LIKE z`` as
    ``((NOT x IN (1)) = y) LIKE z``, DuckDB and PostgreSQL refuse ``(NOT x IN (1)) = b = c``, and
    ``CONCAT('a', x NOT IN (1) = y)``, written with ``||``, would join the text to the negated part.
    So each operand of the comparisons around such a part gets parentheses, and so does the whole
    condition inside a function or beside an operator. The parentheses are the same for every
    dialect, because a probe has one fingerprint whatever dialect it is stored in (D-033)."""
    for part in list(tree.find_all(exp.Not)):
        if not _is_before_a_comparison(part):  # also one that got its parentheses before
            continue
        top = _outermost(part, _in_predicate)
        whole = _outermost(top, _in_condition)
        _lift_comprehension(whole)
        compared = [n for n in _operators(top, _in_predicate) if isinstance(n, _COMPARED)]
        for operand in [child for n in compared for child in n.iter_expressions()]:
            if not (isinstance(operand, _ONE_OPERAND) or _begins_with_a_quantifier(operand)):
                _wrap(operand)
        alone = whole.parent is None or isinstance(whole.parent, _AROUND)
        if not alone and not isinstance(whole, exp.Paren):
            _wrap(whole)


def _plain_column(node: exp.Expr) -> TypeGuard[exp.Column]:
    """A named field. The whole row in ``item.*`` also has a Column node."""
    return isinstance(node, exp.Column) and isinstance(node.this, exp.Identifier)


def _xor_filter(parts: joins.Parts) -> bool:
    """One Boolean XOR filter beside ordinary column equalities. Inspect a copy without
    redundant parentheses. The original grouping still matters to the probe fingerprint."""
    filters = parts.source_filters + parts.target_filters
    if parts.other or not parts.pairs or len(filters) != 1:
        return False
    if any(not _plain_column(key.unnest()) for pair in parts.pairs for key in pair):
        return False
    condition = filters[0]
    if not condition.find(exp.Xor):
        return False
    condition = condition.copy()
    for paren in list(condition.find_all(exp.Paren)):
        paren.replace(paren.this)
    xor = condition.find(exp.Xor)
    if xor is None or "round_input" in xor.args or not _plain_column(xor.this):
        return False
    if _plain_column(xor.expression):
        if condition is xor:
            return True
        if not isinstance(condition, COMPARISONS) or xor.parent is not condition:
            return False
        other = condition.expression if condition.this is xor else condition.this
        return _plain_column(other) or isinstance(other, exp.Boolean)

    # b = (XOR(a, (N >= a) OR N) < a), where N is j NOT IN (0, 1).
    less = xor.parent
    either = xor.expression
    if not (
        isinstance(condition, exp.EQ)
        and _plain_column(condition.this)
        and isinstance(less, exp.LT)
        and condition.expression is less
        and less.this is xor
        and _plain_column(less.expression)
        and less.expression.name == xor.this.name
        and isinstance(either, exp.Or)
        and isinstance(either.this, exp.GTE)
        and _plain_column(either.this.expression)
        and either.this.expression.name == xor.this.name
    ):
        return False
    first, second = either.this.this, either.expression
    return (
        all(
            isinstance(n, exp.Not)
            and isinstance(n.this, exp.In)
            and _plain_column(n.this.this)
            and n.this.expressions == [exp.Literal.number(0), exp.Literal.number(1)]
            for n in (first, second)
        )
        and first.this.this.name == second.this.this.name
    )


def _group_xor(tree: exp.Expr) -> None:
    """Keep the expansion of XOR to OR together in the join and its separate filters.
    In the nested comparison its OR argument and the comparison must stay intact too."""
    xor = tree.find(exp.Xor)
    if xor is None:
        return
    if isinstance(xor.expression, exp.Or):
        _wrap(xor.expression)
    less = xor.find_ancestor(exp.LT)
    if isinstance(xor.parent, (exp.And, *COMPARISONS)):
        _wrap(xor)
    if less is not None and isinstance(less.parent, exp.EQ):
        _wrap(less)


def group_join_xor(parts: joins.Parts, *trees: exp.Expr) -> None:
    """Keep one-end XOR filters together before the dialect writer expands them.
    The probe and the model that picks rows must apply the same condition."""
    if _xor_filter(parts):
        for tree in trees:
            _group_xor(tree)
