"""The list of the query of an ``EXISTS``, which gives no value to anyone.

An ``EXISTS`` only asks whether its query has a row. So a star or a column in the list of that
query is no condition, unless something in the same SELECT can name an item of the list: an alias,
or a place in ``ORDER BY`` or ``GROUP BY``. ``without_lists`` does not look for such a use. It
takes a closed set of shapes in which there can be none, the plain ones, and puts ``1`` in place of
their list. Every other shape stays as it is, so a form that is not known here is never taken for
one that tests nothing.
"""

import sqlglot
from sqlglot import exp

from factmodel.model.types import Layer

# what a plain SELECT may have beside its list and its bounds
PARTS = ("expressions", "from_", "joins", "where")
BOUNDS = ("limit", "offset")


def without_lists(tree: exp.Expr, layer: Layer) -> exp.Expr | None:
    """A copy of ``tree`` with ``1`` as the list of each plain query directly under an ``EXISTS``.
    None when it has none, and when a current-row rule of the layer holds a SELECT or cannot be
    read: the trace compares the queries of such a rule with those of a reference, their lists
    included."""
    if not any(_asks_plain(found) for found in tree.find_all(exp.Exists)):
        return None
    if any(_may_hold_a_query(item.current_row_rule) for item in layer.entities):
        return None
    copy = tree.copy()
    for found in copy.find_all(exp.Exists):
        if _asks_plain(found):
            found.this.set("expressions", [exp.Literal.number(1)])
    return copy


def _may_hold_a_query(rule: str | None) -> bool:
    """Whether a rule holds a SELECT, or cannot be read."""
    if rule is None:
        return False
    try:
        return sqlglot.parse_one(rule).find(exp.Select) is not None
    except Exception:  # as for a reference: whatever the parser fails with
        return True


def _asks_plain(asked: exp.Exists) -> bool:
    """Whether an EXISTS asks a plain query. ``EXISTS(array, x -> ...)`` asks none."""
    return _only(asked, "this") and _plain(asked.this)


def _plain(query: object) -> bool:
    """Whether ``query`` is one SELECT of stars and columns with no alias, and holds no part but
    FROM, joins, WHERE, and a LIMIT or an OFFSET of a whole number."""
    return (
        isinstance(query, exp.Select)
        and bool(query.expressions)
        and all(_star(item) or _column(item) for item in query.expressions)
        and _only(query, *PARTS, *BOUNDS)
        and all(_whole(query.args.get(bound)) for bound in BOUNDS)
    )


def _only(node: exp.Expr, *names: str) -> bool:
    """Whether no part of a node is set but those of ``names``. A part that is not written is
    None. An empty list is a part with nothing in it, as in ``* EXCLUDE ()``."""
    return all(name in names or value is None for name, value in node.args.items())


def _star(node: object) -> bool:
    """A star with no EXCLUDE, EXCEPT, REPLACE or RENAME, not even an empty one."""
    return isinstance(node, exp.Star) and _only(node)


def _column(item: exp.Expr) -> bool:
    """A column or a star, bare or after the names of its table. The parser also puts a star or an
    expression that stands before the last point there, as in ``p.* EXCLUDE (sk).valid_to``."""
    if not isinstance(item, exp.Column):
        return False
    before = [value for name, value in item.args.items() if name != "this" and value is not None]
    return (isinstance(item.this, exp.Identifier) or _star(item.this)) and all(
        isinstance(part, exp.Identifier) for part in before
    )


def _whole(bound: exp.Expr | None) -> bool:
    """Whether a LIMIT or an OFFSET is absent, or a number of digits only."""
    if bound is None:
        return True
    parts = ["expression"]
    if "this" not in bound.args and bound.args.get("expressions") == []:
        # the parser makes this OFFSET itself, out of LIMIT 2, 1, and gives it an empty BY,
        # also where LIMIT 2, 1 BY is written: the two are one tree
        parts.append("expressions")
    number = bound.args.get("expression")
    return (
        isinstance(number, exp.Literal)
        and not number.is_string
        and number.name.isascii()
        and number.name.isdigit()
        and _only(bound, *parts)
    )
