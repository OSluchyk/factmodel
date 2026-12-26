"""The name a current-row rule gives to the table of its entity.

A rule is a condition on one row of its entity. It may write a column bare, or with the ID of
the entity or the name of its table, and a subquery that compares a row with that row has to
(``valid_from = (SELECT MAX(g.valid_from) FROM genre g WHERE g.id = genre.id)``). The query
that applies the rule then has to read the table under that name.
"""

from collections.abc import Iterator, Sequence, Set

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect

from factmodel import vocabulary
from factmodel.model.types import Entity

# the alias of a table in a probe, where the rule gives it no name
ALIAS = "t"


class RuleError(ValueError):
    """Why no query over the table of the entity can apply the rule."""


def _folded(name: exp.Identifier, dialect: str, quoted: bool = False) -> str:
    """The name as the engine reads it."""
    name = exp.to_identifier(name.name, quoted=quoted or bool(name.args.get("quoted")))
    return str(Dialect.get_or_raise(dialect).normalize_identifier(name).name)


def _is(one: exp.Identifier, other: exp.Identifier, dialect: str, quoted: bool = False) -> bool:
    """Whether two names are one for the engine: as they are written, or once both are quoted,
    as a probe writes them."""

    return _folded(one, dialect, quoted) == _folded(other, dialect, quoted)


def _names(select: exp.Select, before: exp.Expr | None = None) -> Iterator[list[exp.Identifier]]:
    """What the columns of a query may write before their name: an alias, a table with or
    without its schema, or a column that an alias names. With ``before``, a part of its FROM,
    only of the tables that stand before that part."""
    around: set[int] = set()
    node = before
    while node is not None and node is not select:
        if node.arg_key != "joins":  # a table in parentheses holds the joins that follow it
            around.add(id(node.parent))
        node = node.parent
    for source in select.dfs():
        if source is before:
            return
        if not isinstance(source, exp.Table | exp.DerivedTable) or id(source) in around:
            continue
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


def _seen(query: exp.Expr, select: exp.Select, dialect: str) -> Iterator[list[exp.Identifier]]:
    """The names of the tables of ``select`` that a query inside it sees. In the WITH it sees
    none, and in the FROM the ones before it, when it is LATERAL or the engine does not ask for
    that word."""
    node, lateral = query, dialect in vocabulary.flag_map("dialect_implicit_lateral")
    while node is not select and (parent := node.parent) is not None:
        lateral = lateral or isinstance(node, exp.Lateral)
        if isinstance(parent, exp.With):
            return
        if isinstance(parent, exp.From) or (
            isinstance(parent, exp.Join) and node.arg_key == "this"
        ):
            if lateral:
                yield from _names(select, query)
            return
        if isinstance(parent, exp.Join):
            break
        node = parent
    yield from _names(select)


def _inner(
    column: exp.Column, parts: Sequence[exp.Identifier], dialect: str, quoted: bool = False
) -> list[exp.Identifier] | None:
    """The name of the table of a subquery that the column belongs to, nearest first; None for a
    column of the row the rule speaks of."""
    node: exp.Expr = column
    while (select := node.find_ancestor(exp.Select)) is not None:
        for name in _names(select) if node is column else _seen(node, select, dialect):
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
    and that the entity does not list, so the rule keeps it. A column that the entity does list
    comes before a table of its name, unless what follows is a column of the entity too.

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
            continue
        if f"{owner}.{parts[1].name}".lower() in fields:
            continue
        holds, n = owner.lower() in columns, _own(parts, entity)
        if n > 1 or (n and (not holds or parts[1].name.lower() in columns)):
            own.append((column, parts, n))
        elif owner.lower() in known and not holds:
            raise RuleError(
                f"it reads {owner}, which is not {entity.id}; if {owner} is a column that holds "
                f"fields, add it to the fields of {entity.id}"
            )
    spelled = list(dict.fromkeys(parts[n - 1].name for _, parts, n in own))
    if len({name.lower() for name in spelled}) > 1:
        raise RuleError(f"it gives its table two names, {' and '.join(sorted(spelled))}")
    for name in [*spelled, *(_folded(parts[n - 1], dialect) for _, parts, n in own)]:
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
