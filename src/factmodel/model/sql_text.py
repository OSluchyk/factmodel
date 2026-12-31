"""The SQL text of an expression, with the reading its tree has.

sqlglot reads ``x NOT IN (1) < y`` as ``(x NOT IN (1)) < y`` and writes that tree as
``NOT x IN (1) < y``, which it and every engine read as ``NOT (x IN (1) < y)``. ``sql_of`` puts
the parentheses in that keep the first reading. A text that a person or an engine gets, and one that
stands for what an expression means, is written here.
"""

from collections.abc import Callable, Iterator

from sqlglot import exp

COMPARISONS = (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE)
_COMPARED = (*COMPARISONS, exp.NullSafeEQ, exp.NullSafeNEQ)
# an operand that no operator beside it can split, and a quantifier, which takes no parentheses
_ONE_OPERAND = (
    exp.Column,
    exp.Literal,
    exp.Boolean,
    exp.Null,
    exp.Paren,
    exp.Subquery,
    exp.Tuple,
    exp.Any,
    exp.All,
)
# what stands around a whole condition with a keyword or parentheses of its own
_AROUND = (exp.Where, exp.Having, exp.Qualify, exp.Join, exp.Alias, exp.Paren)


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
    """Whether the text sqlglot writes has a NOT that negates more than the tree says."""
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
    dialect, because a probe has one fingerprint whatever dialect it is stored in (D-033).

    In ``[x NOT IN (1) = y FOR x IN z]`` sqlglot hangs the FOR on ``y``, inside the condition, so
    no parentheses are right there and the text stays as it is."""
    for part in list(tree.find_all(exp.Not)):
        if not _is_before_a_comparison(part):  # also one that got its parentheses before
            continue
        top = _outermost(part, _in_predicate)
        whole = _outermost(top, _in_condition)
        inner = [child for n in _operators(whole, _in_condition) for child in n.iter_expressions()]
        if any(isinstance(child, exp.Comprehension) for child in inner):
            continue
        compared = [n for n in _operators(top, _in_predicate) if isinstance(n, _COMPARED)]
        for operand in [child for n in compared for child in n.iter_expressions()]:
            if not isinstance(operand, _ONE_OPERAND):
                _wrap(operand)
        alone = whole.parent is None or isinstance(whole.parent, _AROUND)
        if not alone and not isinstance(whole, exp.Paren):
            _wrap(whole)
