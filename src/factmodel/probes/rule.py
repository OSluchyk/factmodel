"""The name a current-row rule gives to the table of its entity.

A rule is a condition on one row of its entity. It may write a column bare, or with the ID of
the entity or the name of its table, and a subquery that compares a row with that row has to
(``valid_from = (SELECT MAX(g.valid_from) FROM genre g WHERE g.id = genre.id)``). The query
that applies the rule then has to read the table under that name.
"""

from collections.abc import Iterator, Sequence, Set

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect

from factmodel.model.types import Entity

# the alias of a table in a probe, where the rule gives it no name
ALIAS = "t"


class RuleError(ValueError):
    """Why no query over the table of the entity can apply the rule."""


def _is(one: exp.Identifier, other: exp.Identifier, dialect: str, quoted: bool = False) -> bool:
    """Whether two names are one for the engine: as they are written, or once both are quoted,
    as a probe writes them."""

    def folded(name: exp.Identifier) -> str:
        name = exp.to_identifier(name.name, quoted=quoted or bool(name.args.get("quoted")))
        return str(Dialect.get_or_raise(dialect).normalize_identifier(name).name)

    return folded(one) == folded(other)


def _names(select: exp.Select) -> Iterator[list[exp.Identifier]]:
    """What the columns of a query may write before their name: an alias, a table with or
    without its schema, or a column that an alias names."""
    for source in select.find_all(exp.Table, exp.DerivedTable):
        if source.find_ancestor(exp.Select) is not select:
            continue
        alias = source.args.get("alias")
        if isinstance(alias, exp.TableAlias):
            yield from ([c] for c in alias.columns if isinstance(c, exp.Identifier))
            alias = alias.this
        if alias is not None:
            yield [alias]
        elif isinstance(source, exp.Table):
            parts = [p for p in source.parts if isinstance(p, exp.Identifier)]
            yield from (parts[n:] for n in range(len(parts)))


def _beside(query: exp.Expr, select: exp.Select) -> bool:
    """Whether a query stands in the FROM or the WITH of another. It does not see the tables of
    that one then, unless it is LATERAL."""
    node, beside = query, False
    while node is not select and node.parent is not None:
        if isinstance(node, exp.Lateral):
            return False
        in_from = isinstance(node.parent, exp.From) or (
            isinstance(node.parent, exp.Join) and node.arg_key == "this"
        )
        beside = beside or in_from or isinstance(node.parent, exp.With)
        node = node.parent
    return beside


def _inner(
    column: exp.Column, parts: Sequence[exp.Identifier], dialect: str, quoted: bool = False
) -> list[exp.Identifier] | None:
    """The name of the table of a subquery that the column belongs to, nearest first; None for a
    column of the row the rule speaks of."""
    node: exp.Expr = column
    while (select := node.find_ancestor(exp.Select)) is not None:
        if node is column or not _beside(node, select):
            for name in _names(select):
                if len(name) < len(parts) and all(
                    _is(p, n, dialect, quoted) for p, n in zip(parts, name, strict=False)
                ):
                    return name
        node = select
    return None


def _own(parts: Sequence[exp.Identifier], entity: Entity) -> int:
    """How many names before the column stand for the entity: its ID, or its table with or
    without the schema."""
    written = [p.name.lower() for p in parts[:-1]]
    table = entity.physical_name.lower().split(".")
    for n in range(len(table), 0, -1):
        if written[:n] == table[-n:]:
            return n
    return int(written[0] in (entity.id, ALIAS))


def _write(column: exp.Column, parts: Sequence[exp.Identifier]) -> None:
    """Give the column these names; the last is its own."""
    for key, n in (("this", 1), ("table", 2), ("db", 3), ("catalog", 4)):
        column.set(key, parts[-n] if n <= len(parts) else None)


def name_of_the_table(
    rule: exp.Expr, entity: Entity, dialect: str, known: Set[str] = frozenset()
) -> str:
    """The alias under which the rule reads the table of its entity: the name the rule gives
    it, or ``t`` for a rule that gives none. ``known`` holds the names of the entities of the
    model and of their tables, in small letters. Another name may be a column that holds fields
    and that the entity does not list, so the rule keeps it.

    The rule is changed only where the probe, which quotes every name, would read another
    column: a name written in two ways (``Genre``, ``genre``) gets one spelling."""
    own: list[tuple[exp.Column, list[exp.Identifier], int]] = []
    fields = {f.address.lower() for f in entity.fields}
    columns = {f.partition(".")[0] for f in fields}
    for column in rule.find_all(exp.Column):
        parts = [p for p in column.parts if isinstance(p, exp.Identifier)]
        if len(parts) == 1:
            continue
        owner = parts[0].name
        if (found := _inner(column, parts, dialect)) is not None:
            for part, right in zip(parts, found, strict=False):
                if not _is(part, right, dialect, quoted=True):
                    part.set("this", right.name)
        elif f"{owner}.{parts[1].name}".lower() in fields:
            continue
        elif n := _own(parts, entity):
            own.append((column, parts, n))
        elif owner.lower() in known - columns:
            raise RuleError(f"it reads {owner}, which is not {entity.id}")
    spelled = list(dict.fromkeys(parts[n - 1].name for _, parts, n in own))
    if len({name.lower() for name in spelled}) > 1:
        raise RuleError(f"it gives its table two names, {' and '.join(sorted(spelled))}")
    for name in spelled:
        alias = exp.to_identifier(name, quoted=True)
        if _is(alias, exp.to_identifier(ALIAS), dialect, quoted=True):
            return ALIAS
        if any(_inner(c, [alias, p[-1]], dialect, quoted=True) for c, p, _ in own):
            continue  # a table of a subquery has this spelling
        for column, parts, n in own:
            if n > 1 or parts[0].name != name:
                _write(column, [alias.copy(), *parts[n:]])
        return name
    if spelled:
        raise RuleError(f"a subquery reads another table as {spelled[0]}")
    return ALIAS
