"""A field that a query writes with the schema of its table, as in ``main.person.valid_to``.

The trace knows a table by one name, its alias or the last part of its own. That name may stand for
another table nearer to the field: ``raw.person``, an alias or a CTE ``person``. So ``shorten``
first finds the table of each field, and then gives each table that a field names with its schema
an alias that nothing else in the query has. A field that may be of two tables is of none after
that, so what the query does with it is not known. One whose table is not found stays as it is.
"""

from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from sqlglot import exp

from factmodel.equivalence.by_role import cte_of, fresh_names, selects_around


@dataclass(frozen=True)
class Tables:
    """What is known of the tables of a query."""

    full_name: Callable[[exp.Table], str]  # with its schema, as far as that is known
    may_have: Callable[[exp.Table, str], bool]  # whether a table may have a field of that name


@dataclass(frozen=True)
class _Named:
    """The table a field names, by how many parts of the field; None: one of two tables."""

    table: exp.Table | None
    size: int


def shorten(tree: exp.Expr, tables: Tables) -> None:
    """Write the fields of ``tree`` that name their table with its schema under an alias of that
    table, in place, and the other fields that name it too. Names are in lower case."""
    fields = [(c, found) for c in tree.find_all(exp.Column) if (found := _table_of(c, tables))]
    fresh = fresh_names({ident.name for ident in tree.find_all(exp.Identifier)})
    renamed = [found.table for _, found in fields if found.table is not None and found.size > 1]
    for select in tree.find_all(exp.Select):
        # two tables under one name in one FROM, which the trace can not read
        sources = list(_sources(select))
        times = Counter(source.alias_or_name for source in sources)
        renamed += [t for t in _base(sources) if not t.alias and times[t.name] > 1]
    aliases: dict[int, str] = {}
    for table in renamed:
        if id(table) not in aliases:
            aliases[id(table)] = fresh(table.name)
            table.set("alias", exp.TableAlias(this=exp.to_identifier(aliases[id(table)])))
    for column, found in fields:
        alias = fresh("unknown") if found.table is None else aliases.get(id(found.table))
        if alias is None:
            continue
        name, *path = [part.copy() for part in column.parts[found.size :]]
        written: exp.Expr = exp.Column(this=name, table=exp.to_identifier(alias))
        for part in path:
            written = exp.Dot(this=written, expression=part)
        column.replace(written)
    # a CTE that nothing reads is not the table of its name
    read = {id(cte_of(table)) for table in tree.find_all(exp.Table)}
    for cte in tree.find_all(exp.CTE):
        if id(cte) not in read:
            cte.args["alias"].set("this", exp.to_identifier(fresh(cte.alias)))


def _base(sources: list[exp.Expr]) -> list[exp.Table]:
    """The tables among the sources of a SELECT, without the CTEs."""
    return [t for t in sources if isinstance(t, exp.Table) and cte_of(t) is None]


def _table_of(column: exp.Column, tables: Tables) -> _Named | None:
    """The table a field names. With a schema it is the nearest table with no alias of that whole
    name. Engines differ on a table with an alias (``main.visit AS person`` is ``main.person`` to
    SQLite alone), and the schema of a table may not be known: where such a table is nearer, the
    field may be of either. In ``p.person.valid_to`` a table ``p`` comes first, with ``person`` as
    a field of it, unless it has none."""
    parts = [part.name for part in column.parts]
    if len(parts) == 1:
        return None
    nearer: _Named | None = None  # one that only some engines take
    in_doubt = False
    of_record: _Named | None = None
    for select in selects_around(column):
        sources = list(_sources(select))
        base = _base(sources)
        for table in base:
            written = [part.name for part in table.parts]
            size = _named_by(parts, [*written[:-1], table.alias_or_name])
            if size and table.alias:
                nearer = nearer or _Named(table, size)
            elif size:
                return _Named(None, size) if nearer or in_doubt else _Named(table, size)
        named = [source for source in sources if source.alias_or_name == parts[0]]
        if named and of_record is None and nearer is None:
            of_record = _Named(next((t for t in base if named == [t]), None), 1)
            if of_record.table is None or tables.may_have(of_record.table, parts[1]):
                return of_record if of_record.table is not None else None
        for table in base:
            if table.alias or of_record is not None:
                continue
            full = tables.full_name(table).split(".")
            if size := _named_by(parts, full):
                return _Named(None, size) if nearer or in_doubt else _Named(table, size)
            in_doubt |= len(full) == 1 and table.name in parts[1:-1]
    return nearer or of_record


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
