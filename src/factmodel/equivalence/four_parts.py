"""A field that names a table of four parts in full, as in ``srv.lake.dwh.dim_person.valid_to``.

The parser keeps four names in a column. A fifth is a path below it, so the text above reads as the
field ``valid_to`` of a column ``dim_person``. ``shorten`` writes such a field with the last three
parts of the name, and ``bare`` a field of a current-row rule with none. A text stays as it is
where a part of the name is also that of another source, an alias of a SELECT list, a column of a
CTE or a field of the model.
"""

from collections.abc import Callable

from sqlglot import exp

PARTS = 4
SOURCES = (exp.From, exp.Join, exp.Lateral)  # what holds a source; APPLY is a Lateral


def shorten(tree: exp.Expr, is_clear: Callable[[list[str]], bool]) -> None:
    """Take the first part off each field of a query that names its table by all four parts, in
    place. ``is_clear`` says whether the model gives the name of a table no other meaning. Names
    are in lower case."""
    fields = [(node, name) for node in tree.find_all(exp.Dot) if (name := _table_of(node))]
    if not fields:
        return
    tables = list(tree.find_all(exp.Table))
    names = [_parts(table) for table in tables]
    columns = _columns(tree)
    # a CTE is a source under the name of the table that reads it
    aliases = {a.name for a in tree.find_all(exp.TableAlias) if not isinstance(a.parent, exp.CTE)}
    applied = _applied(tree)
    for node, name in fields:
        if name not in names:
            continue
        own = tables[names.index(name)]
        others = [table for table in tables if table is not own]
        sources = (
            aliases
            | {n for n, alias in applied if not alias}
            | {t.name for t in others if not t.alias and _is_in(t, *SOURCES)}
        )
        if (
            not own.alias
            and _is_in(own, exp.From, exp.Join)
            and name[-1] not in {table.name for table in others} | {n for n, _ in applied}
            and not (columns | sources) & set(name)
            and is_clear(name)
        ):
            _, db, table, last = node.this.parts
            written = exp.Column(this=node.expression, table=last, db=table, catalog=db)
            node.replace(written)


def bare(rule: exp.Expr, name: list[str]) -> exp.Expr:
    """A current-row rule with no name before its fields, where each has none or the four parts of
    ``name``, the table of its entity. Any other rule, and one with a subquery, stays as it is."""
    if rule.find(exp.Query):
        return rule
    named = [node for node in rule.find_all(exp.Dot) if _table_of(node) == name]
    fields = {id(node.this): node for node in named if not isinstance(node.expression, exp.Star)}
    columns = list(rule.find_all(exp.Column))
    if any(column.table and id(column) not in fields for column in columns):
        return rule
    for node in fields.values():
        written = exp.Column(this=node.expression)
        if node is rule:
            return written
        node.replace(written)
    return rule


def _table_of(node: exp.Dot) -> list[str] | None:
    """The four names before the last of a field that has five, in lower case; else None."""
    column = node.this
    longer = isinstance(node.parent, exp.Dot) and node.parent.this is node
    if longer or not isinstance(column, exp.Column) or len(column.parts) != PARTS:
        return None
    if not isinstance(node.expression, exp.Identifier | exp.Star):
        return None
    return [part.name.lower() for part in column.parts]


def _parts(table: exp.Table) -> list[str]:
    named = all(isinstance(part, exp.Identifier) for part in table.parts)
    return [part.name for part in table.parts] if named else []


def _is_in(table: exp.Table, *kinds: type[exp.Expr]) -> bool:
    """Whether a table stands in a part of the query of one of ``kinds``, in brackets or not."""
    node = table.parent
    while isinstance(node, exp.Subquery):
        node = node.parent
    return isinstance(node, kinds)


def _applied(tree: exp.Expr) -> list[tuple[str, str]]:
    """The name and the alias of each table after APPLY or LATERAL with no brackets, which the
    parser makes no table. A function there is none."""
    found = [(node.this, node.alias) for node in tree.find_all(exp.Lateral)]
    parts = [(t.expression if isinstance(t, exp.Dot) else t, alias) for t, alias in found]
    return [(part.name, alias) for part, alias in parts if isinstance(part, exp.Identifier)]


def _columns(tree: exp.Expr) -> set[str]:
    """The aliases of the SELECT lists of a query, and the names of the columns of its CTEs. A
    column with no alias has a name here only where it is a field, in brackets or not."""
    names: set[str] = set()
    for select in tree.find_all(exp.Select):
        for item in select.expressions:
            if isinstance(item, exp.Alias):
                names.add(item.alias)
            elif isinstance(item, exp.Aliases):
                names |= {alias.name for alias in item.aliases}
    for cte in tree.find_all(exp.CTE):
        items = cte.this.selects if isinstance(cte.this, exp.Query) else []
        own = [item.name for item in (i.unnest() for i in items) if _is_field(item)]
        names |= set(cte.alias_column_names or own)
    return names


def _is_field(item: exp.Expr) -> bool:
    """Whether an item of a SELECT list is a field, a path in one too, and not a function."""
    last = item.expression if isinstance(item, exp.Dot) else item
    return isinstance(last, exp.Column | exp.Identifier)
