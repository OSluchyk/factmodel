"""A field that a query writes with the schema of its table, as in ``main.person.valid_to``.

The trace knows a table by one name, its alias or the last part of its own. That name may stand
for another table nearer to the field: ``raw.person``, an alias or a CTE ``person``. So
``shorten`` first finds the table of each field, and then gives each table that a field names with
its schema an alias that nothing else in the query has. A field whose table is not found is left
as it is.
"""

from collections.abc import Callable, Iterator

from sqlglot import exp

from factmodel.equivalence.by_role import fresh_names, is_cte, selects_around

FullName = Callable[[exp.Table], str]  # the name of a table with its schema, as far as it is known


def shorten(tree: exp.Expr, full_name: FullName) -> None:
    """Write the fields of ``tree`` that name their table with its schema under an alias of that
    table, in place, and the other fields that name it too. Names are in lower case."""
    fields = [(c, *found) for c in tree.find_all(exp.Column) if (found := _table_of(c, full_name))]
    fresh = fresh_names({ident.name for ident in tree.find_all(exp.Identifier)})
    aliases = {id(table): "" for _, table, size in fields if size > 1}
    for _, table, _ in fields:
        if aliases.get(id(table)) == "":
            aliases[id(table)] = fresh(table.name)
            table.set("alias", exp.TableAlias(this=exp.to_identifier(aliases[id(table)])))
    for column, table, size in fields:
        if id(table) not in aliases:
            continue
        name, *path = [part.copy() for part in column.parts[size:]]
        written: exp.Expr = exp.Column(this=name, table=exp.to_identifier(aliases[id(table)]))
        for part in path:
            written = exp.Dot(this=written, expression=part)
        column.replace(written)


def _table_of(column: exp.Column, full_name: FullName) -> tuple[exp.Table, int] | None:
    """The table with no alias that a field names, and how many parts of the field name it. With a
    schema it is the nearest table of that whole name. Else it is the nearest one of that name,
    where what follows is a field: in ``p.person.valid_to`` that is ``p``, if there is one."""
    parts = [part.name for part in column.parts]
    around = [list(_sources(select)) for select in selects_around(column)]
    for sources in around:
        own = [t for t in sources if isinstance(t, exp.Table) and not t.alias and not is_cte(t)]
        for table in own:
            if size := _named_by(parts, [part.name for part in table.parts]):
                return table, size
        named = [source for source in sources if source.alias_or_name == parts[0]]
        if named and len(parts) > 1:
            return next(((t, 1) for t in own if named == [t]), None)
        for table in own:
            if size := _named_by(parts, full_name(table).split(".")):
                return table, size
    return None


def _named_by(parts: list[str], name: list[str]) -> int:
    """How many parts of a field are the end of the name of a table, with a schema; 0 if none."""
    sizes = range(len(parts) - 1, 1, -1)
    return next((size for size in sizes if parts[:size] == name[-size:]), 0)


def _sources(select: exp.Select) -> Iterator[exp.Expr]:
    """The tables and the queries that stand in FROM and JOIN of a SELECT, those of a join in
    brackets too."""
    source = select.args.get("from_") or select.args.get("from")
    todo = [source.this] if source is not None else []
    todo += [join.this for join in select.args.get("joins") or []]
    while todo:
        node = todo.pop(0)
        in_brackets = isinstance(node, exp.Subquery) and not node.alias
        if in_brackets and isinstance(node.this, exp.Table | exp.Subquery):
            todo.append(node.this)
        else:
            yield node
        todo += [join.this for join in node.args.get("joins") or []]
