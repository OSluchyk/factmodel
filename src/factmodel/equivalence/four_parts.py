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
            | {t.name for t in others if not t.alias and _is_source(t)}
        )
        if (
            not own.alias
            and _is_source(own)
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


def _is_source(table: exp.Table) -> bool:
    """Whether a table stands in a FROM or a JOIN, with or without brackets."""
    node = table.parent
    while isinstance(node, exp.Subquery):
        node = node.parent
    return isinstance(node, exp.From | exp.Join)


def _applied(tree: exp.Expr) -> list[tuple[str, str]]:
    """The name and the alias of each table after APPLY or LATERAL, which the parser makes no
    table. A function there is none."""
    found = [(node.this, node.alias) for node in tree.find_all(exp.Lateral)]
    parts = [(t.expression if isinstance(t, exp.Dot) else t, alias) for t, alias in found]
    return [(part.name, alias) for part, alias in parts if isinstance(part, exp.Identifier)]


def _columns(tree: exp.Expr) -> set[str]:
    """The aliases of the SELECT lists of a query, and the names of the columns of its CTEs. A
    column with no alias has a name here only where it is a field as it stands."""
    names: set[str] = set()
    for select in tree.find_all(exp.Select):
        for item in select.expressions:
            if isinstance(item, exp.Alias):
                names.add(item.alias)
            elif isinstance(item, exp.Aliases):
                names |= {alias.name for alias in item.aliases}
    for cte in tree.find_all(exp.CTE):
        names |= set(cte.alias_column_names)
        if isinstance(cte.this, exp.Query):
            items = cte.this.selects
            names |= {item.name for item in items if isinstance(item, exp.Column | exp.Dot)}
    return names
