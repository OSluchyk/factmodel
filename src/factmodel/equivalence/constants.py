"""What a text shows of a value that reads no column (D-079): the value itself, that each row may
have another one, or neither."""

import re
from fractions import Fraction

from sqlglot import exp

# a number, a truth value or a text; or a call that gives the same for the same arguments
Value = tuple[object, ...]

# the two closed lists of D-079: ABS gives the same for the same argument, RANDOM and RAND may give
# another value for each row
_SAME = exp.Abs
_ANOTHER = exp.Rand

_NUMBER = re.compile(r"(\d{1,999}(\.\d{0,999})?|\.\d{1,999})([eE][+-]?\d{1,3})?", re.ASCII)
_DEPTH = 300


def may_change(node: exp.Expr) -> bool:
    """Whether a value holds a function that may give another value for each row."""
    if node.find(_ANOTHER) is not None:
        return True
    # by its schema, as pg_catalog.random()
    return any(f.name.lower() in ("random", "rand") for f in node.find_all(exp.Anonymous))


def fixed(node: exp.Expr, depth: int = 0) -> Value | None:
    """The value, where the text shows one that is the same for each row. Two values are one when
    they are equal: numbers as numbers, texts as texts. A number and a text are two."""
    if depth > _DEPTH:
        return None
    if isinstance(node, exp.Paren):
        return fixed(node.this, depth + 1)
    if isinstance(node, exp.National):
        return ("text", node.name)
    if isinstance(node, exp.Boolean):
        return ("truth", bool(node.this))
    if isinstance(node, exp.Literal):
        if node.is_string:
            return ("text", node.name)
        return ("number", Fraction(node.name)) if _NUMBER.fullmatch(node.name) else None
    if not isinstance(node, exp.Neg | exp.Add | exp.Sub | exp.Mul | _SAME):
        return None
    one = fixed(node.this, depth + 1)
    if one is None:
        return None
    number = one[1] if isinstance(one[1], Fraction) else None
    if isinstance(node, _SAME):
        return ("number", abs(number)) if number is not None else ("abs", one)
    if number is None:
        return None
    if isinstance(node, exp.Neg):
        return ("number", -number)
    two = fixed(node.expression, depth + 1)
    if two is None or not isinstance(two[1], Fraction):
        return None
    if isinstance(node, exp.Add):
        return ("number", number + two[1])
    return ("number", number - two[1] if isinstance(node, exp.Sub) else number * two[1])
