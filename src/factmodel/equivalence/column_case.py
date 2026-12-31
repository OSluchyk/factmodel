"""One case for a name that a query writes in several.

``compare.render`` puts every name in quotes, so PostgreSQL tells ``"X"`` from ``"x"``, where it
reads ``X`` and ``x`` as one name in the query as written. A name that finds no column in a CTE is
then read from a query around it, and the answer is another one with no message. ``mark`` notes
one case for all places of such a name, and ``apply`` writes it.

Such a name gets the lower case, as PostgreSQL reads it, but not where it can be a column of a
table that has a capital letter: PostgreSQL finds that column only by its own case. It can be one
if a field of the model is written so, or if the query reads the name with a capital letter and
gives it to nothing. Such a name stays as it is written. ``"X"`` in quotes is another name."""

import re
from collections.abc import Collection

from sqlglot import exp

MARK = "postgres_case"


def mark(tree: exp.Expr, fields: Collection[str]) -> None:
    """Note the case of each such name. ``fields`` are those of the entities that it reads."""
    # the names of tables and CTEs stay, and so does an alias that is also one of them
    identifiers = list(tree.find_all(exp.Identifier))
    of_tables = {_folded(name) for name in identifiers if isinstance(name.parent, exp.Table)}
    places: dict[str, list[exp.Identifier]] = {}
    for name in identifiers:
        kept = _is_alias(name) and _folded(name) in of_tables
        if not kept and not isinstance(name.parent, exp.Table):
            places.setdefault(_folded(name), []).append(name)
    for folded, found in places.items():
        cases = {field for field in fields if _lower(field) == folded}
        written = {name.name for name in found}
        given = {name.name for name in found if _is_given(name)}
        known = cases == {folded} or (not cases and written - {folded} <= given)
        # a name that is always written alike stays, unless a field or a quoted name differs by case
        if known and (len(written | cases) > 1 or written & (places.keys() - {folded})):
            for name in found:
                name.meta[MARK] = folded


def apply(tree: exp.Expr) -> exp.Expr:
    """A copy of the query with each noted name in its case."""
    tree = tree.copy()
    for name in tree.find_all(exp.Identifier):
        name.set("this", name.meta.get(MARK, name.name))
    return tree


def _lower(name: str) -> str:
    """In lower case as PostgreSQL does it, which leaves a letter such as ``É`` as it is."""
    return re.sub("[A-Z]+", lambda found: found[0].lower(), name)


def _folded(name: exp.Identifier) -> str:
    return name.name if name.args.get("quoted") else _lower(name.name)


def _is_alias(name: exp.Identifier) -> bool:
    """The name of a CTE or the alias of a source, or either before a column."""
    return (isinstance(name.parent, exp.TableAlias) and name.arg_key == "this") or (
        isinstance(name.parent, exp.Column) and name.arg_key == "table"
    )


def _is_given(name: exp.Identifier) -> bool:
    """``AS x`` of a column or a source, or ``x`` in ``AS t(x)``."""
    return isinstance(name.parent, exp.TableAlias) or (
        isinstance(name.parent, exp.Alias) and name.arg_key == "alias"
    )
