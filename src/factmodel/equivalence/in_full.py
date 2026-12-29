"""A field that a query writes with the schema of its table, as in ``main.person.valid_to``.

The trace knows a table by one name, the last part or the alias. ``shorten`` writes each such field
under that name, so that it reads as ``person.valid_to`` does. Two tables of a query that differ
in the schema alone, ``main.person`` and ``raw.person``, get a name each. A field whose table is not
known this way is left as it is.
"""

from collections.abc import Callable, Iterator
from itertools import count

from sqlglot import exp

IsCte = Callable[[exp.Table], bool]
FullName = Callable[[exp.Table], str]  # the name of a table with its schema, as far as it is known


def shorten(tree: exp.Expr, is_cte: IsCte, full_name: FullName) -> None:
    """Write the fields of ``tree`` that name their table with its schema under one name, in
    place. The names of ``tree`` are in lower case."""
    tables = [t for t in tree.find_all(exp.Table) if not is_cte(t)]
    plain = [t for t in tables if not t.alias]
    names: dict[str, set[str]] = {}
    for table in plain:
        names.setdefault(table.name, set()).add(full_name(table))
    shared = {name for name, full in names.items() if len(full) > 1}
    fields = []
    for column in tree.find_all(exp.Column):
        found = _table_of(column, is_cte, full_name)
        if found is not None:
            fields.append((column, *found))
    used = {ident.name for ident in tree.find_all(exp.Identifier)}
    for table in plain:
        if table.name in shared:
            alias = next(n for i in count(1) if (n := f"{table.name}_{i}") not in used)
            used.add(alias)
            table.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))
    for column, table, size in fields:
        name, *path = [part.copy() for part in column.parts[size:]]
        written: exp.Expr = exp.Column(this=name, table=exp.to_identifier(table.alias_or_name))
        for part in path:
            written = exp.Dot(this=written, expression=part)
        column.replace(written)


def _table_of(
    column: exp.Column, is_cte: IsCte, full_name: FullName
) -> tuple[exp.Table, int] | None:
    """The table with no alias that a field names, and how many parts of the field name it. The
    nearest query around the field that has such a table counts. In ``p.person.valid_to`` a table
    ``p`` comes before a schema ``p``: ``person`` is then a field of it."""
    parts = [part.name for part in column.parts]
    levels = [list(_sources(select)) for select in _selects_around(column)]
    for sources in levels:
        for table in sources:
            if not isinstance(table, exp.Table) or table.alias or is_cte(table):
                continue
            written = [part.name for part in table.parts]
            for size in range(len(parts) - 1, 1, -1):
                if parts[:size] == written[-size:]:
                    return table, size
        if any(source.alias_or_name == parts[0] for source in sources):
            break
        for table in sources:
            if not isinstance(table, exp.Table) or table.alias or is_cte(table):
                continue
            full = full_name(table).split(".")
            for size in range(len(parts) - 1, 1, -1):
                if parts[size - 1] == table.name and parts[:size] == full[-size:]:
                    return table, size
    for sources in levels:
        named = [source for source in sources if source.alias_or_name == parts[0]]
        if named and len(parts) > 1:
            table = named[0]
            known = len(named) == 1 and isinstance(table, exp.Table) and not table.alias
            return (table, 1) if known and isinstance(table, exp.Table) else None
    return None


def _selects_around(node: exp.Expr) -> Iterator[exp.Select]:
    select = node.find_ancestor(exp.Select)
    while select is not None:
        yield select
        select = select.find_ancestor(exp.Select)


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
