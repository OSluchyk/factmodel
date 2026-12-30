"""One SELECT written flat: each derived table or CTE that only passes columns on is read as part
of the query that reads it (D-079).

The flat query is for reading, not for running: every table has a new alias, and each condition
stands in WHERE beside what is known of it, whichever ON or level it came from. What the text does
not show raises ``CannotTell``, and the caller keeps the result it has without this module.
"""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from factmodel.equivalence.unmet import conjuncts, joined

# the parts a SELECT may have and still give each row its tables and conditions give
_PASSING = {"with_", "hint", "expressions", "from_", "joins", "where", "windows", "order"}
_READ = _PASSING | {"group", "having"}
_TABLE = {"this", "db", "catalog", "alias"}
_JOIN = {"this", "on", "side", "kind"}
_BEFORE = ("RIGHT", "FULL")  # the joins that may leave empty what stands before them
_KINDS = {"", "INNER", "CROSS", "OUTER"}
# nodes one column may hold when it is written out: a CTE that names a column twice doubles it
_WIDEST = 3000


class CannotTell(Exception):
    """The text does not show what a part of the query reads."""


@dataclass(frozen=True)
class Condition:
    """A term of a WHERE or an ON. ``join`` is the number of its join, None for a WHERE.
    ``holds``: it is true in each row the flat query gives. ``left_out``: for one of a WHERE or
    of an inner join, the outer joins, later ones and those around its query, that
    may leave its tables empty as a whole; it is
    true in each row in which none of them does. None for the ON of an outer join."""

    node: exp.Expr
    join: int | None
    holds: bool
    left_out: frozenset[int] | None = None


@dataclass
class _Rows:
    """What the columns of one SELECT stand for: alias -> the alias of a table in the flat query,
    or the outputs of a query that is read through."""

    aliases: dict[str, "str | dict[str, exp.Expr | None]"] = field(default_factory=dict)


class Flat:
    """``scope`` written flat. ``fields`` gives the columns of a table, None when not known."""

    def __init__(
        self,
        scope: Scope,
        fields: Callable[[exp.Table], list[str] | None],
        aggregates: Callable[[exp.Expr], Iterable[exp.Expr]],
    ) -> None:
        self._fields, self._aggregates = fields, aggregates
        self.tables: dict[str, exp.Table | None] = {}  # None: a query that is not read through
        self.conditions: list[Condition] = []
        self.empty: dict[str, set[int]] = {}  # alias -> the outer joins that may leave it empty
        # the aliases of queries that are one row of constants, and what each column of them is
        self.one_row: dict[str, dict[str, exp.Expr]] = {}
        self.joined_by: dict[int, set[str]] = {}  # join -> the aliases it adds
        self.full: set[int] = set()  # the joins that are a FULL JOIN
        self.through = 0  # the queries read through
        # whether every part only gives the rows of tables of the text: no other query, no join
        # or table of a kind this module does not know
        self.plain = True
        self._seen: list[Scope] = []
        self._joins = 0
        self.select = scope.expression
        self._rows = self._read(scope, holds=True, outer=set())
        self.plain &= _only(self.select, _READ)

    def passes(self, scope: Scope) -> bool:
        """Whether a derived table or CTE only passes columns on. A WINDOW that no function uses
        does not matter."""
        select = scope.expression
        if not isinstance(select, exp.Select) or not _only(select, _PASSING):
            return False
        if select.args.get("from_") is None:
            return False  # one row of constants
        declared = {id(n) for w in select.args.get("windows") or [] for n in w.walk()}
        return not any(
            id(node) not in declared and _select_of(node) is select
            for node in [*select.find_all(exp.Window), *self._aggregates(select)]
        )

    def _read(self, scope: Scope, holds: bool, outer: set[int]) -> _Rows:
        select, rows = scope.expression, _Rows()
        if any(scope is s for s in self._seen) or select.args.get("from_") is None:
            raise CannotTell
        self._seen.append(scope)
        asked = [v for k, v in select.args.items() if k not in ("with_", "from_", "joins")]
        asked += [j.args.get("on") for j in select.args.get("joins") or []]
        nodes = [n for v in asked for n in (v if isinstance(v, list) else [v])]
        self.plain &= not any(isinstance(n, exp.Expr) and n.find(exp.Query) for n in nodes)
        sources, joins = joined(scope), list(select.args.get("joins") or [])
        holders = [select.args["from_"], *joins]
        numbers = range(self._joins, self._joins + len(holders))
        self._joins += len(holders)
        self.full |= {n for n, h in zip(numbers, holders, strict=True) if _side(h) == "FULL"}
        for n, holder in enumerate(holders):
            alias = holder.this.alias_or_name
            source = sources.get(alias)
            if source is None or alias in rows.aliases or holder.args.get("using"):
                raise CannotTell
            its_own = isinstance(source, exp.Table) or self.passes(source)
            if its_own and holder.this.alias_column_names:  # y(a, b): other names for the columns
                raise CannotTell
            # this join leaves the new side empty, a later one what stands before it
            left_out = outer | ({numbers[n]} if _side(holder) in ("LEFT", "FULL") else set())
            left_out |= {numbers[m] for m, j in enumerate(holders) if m > n and _side(j) in _BEFORE}
            self.plain &= _only(holder, _JOIN) and _kind(holder) in _KINDS
            self.plain &= bool(_side(holder)) or _kind(holder) != "OUTER"  # it says no side
            self.plain &= _only(holder.this, _TABLE)
            before = set(self.tables)
            if isinstance(source, Scope) and _only(holder.this, _TABLE) and self.passes(source):
                self.through += 1
                inner = self._read(source, holds and not left_out, left_out)
                read = self._outputs(source, inner)
                if left_out:  # a constant of a side that may be left empty is NULL there
                    read = {k: v if v and v.find(exp.Column) else None for k, v in read.items()}
                rows.aliases[alias] = read
                self.joined_by[numbers[n]] = set(self.tables) - before
                continue
            name = f"flat {len(self.tables)}"  # no alias a text gives
            # a SEMI JOIN gives no row of its table
            gives = _kind(holder) in _KINDS
            self.tables[name] = source if gives and isinstance(source, exp.Table) else None
            self.plain &= isinstance(source, exp.Table)
            if isinstance(source, Scope) and _one_row_of_constants(source.expression):
                self.one_row[name] = _constants_of(source.expression, holder.this)
            self.empty[name] = left_out
            self.joined_by[numbers[n]] = {name}
            rows.aliases[alias] = name
        for n, holder in enumerate(holders):
            on = holder.args.get("on")
            later = {numbers[m] for m, j in enumerate(holders) if m > n and _side(j) in _BEFORE}
            for part in conjuncts(on) if on is not None else ():
                of_inner = not _side(holder) and _kind(holder) != "ANTI"
                written = self._write(part, rows)
                sure = holds and of_inner and not later
                by_later = frozenset(outer | later) if of_inner else None
                self.conditions.append(Condition(written, numbers[n], sure, by_later))
        where = select.args.get("where")
        for part in conjuncts(where.this) if where is not None else ():
            written = self._write(part, rows)
            self.conditions += [
                Condition(p, None, holds, frozenset(outer)) for p in conjuncts(written)
            ]
        return rows

    def same_side(self, join: int, one: str, other: str) -> bool:
        """Whether a join finds both tables on the same side of it."""
        return (one in self.joined_by[join]) == (other in self.joined_by[join])

    def _outputs(self, scope: Scope, rows: _Rows) -> dict[str, exp.Expr | None]:
        """Output -> what it stands for; None where that is not known, as for a name that two
        columns have."""
        out: dict[str, exp.Expr | None] = {}

        def add(name: str, node: exp.Expr | None) -> None:
            name = name.lower()
            out[name] = None if name in out and out[name] != node else node

        for select in scope.expression.expressions:
            node = select.unalias().unnest()
            star = node.this if isinstance(node, exp.Column) else node
            if not isinstance(star, exp.Star):
                try:
                    add(select.alias_or_name, self._write(node, rows).unnest())
                except CannotTell:  # only when the query that reads it names it
                    add(select.alias_or_name, None)
                continue
            if any(star.args.values()):
                raise CannotTell  # EXCEPT, REPLACE
            wanted = [node.table] if isinstance(node, exp.Column) else list(rows.aliases)
            for alias in wanted:
                read = rows.aliases.get(alias)
                if isinstance(read, dict):
                    for name, value in read.items():
                        add(name, value)
                elif read is not None and (table := self.tables[read]) is not None:
                    for name in self._fields(table) or ():
                        add(name, exp.column(name.lower(), table=read))
        return out

    def write(self, node: exp.Expr) -> exp.Expr:
        """A copy of a part of the SELECT with its columns written as those of the tables."""
        return self._write(node, self._rows)

    def _write(self, node: exp.Expr, rows: _Rows) -> exp.Expr:
        copy, size = node.copy(), 0
        for col in list(copy.find_all(exp.Column)):
            if col.find_ancestor(exp.Query) is not None:
                continue  # a nested query is not read
            read = rows.aliases.get(col.table)
            if not col.table and len(rows.aliases) == 1:
                read = next(iter(rows.aliases.values()))
            if read is None:
                if not col.table:
                    raise CannotTell
                continue  # a column of an outer query
            if isinstance(read, str):
                col.set("table", exp.to_identifier(read))
                continue
            value = read.get(col.name.lower())
            if value is None:
                raise CannotTell
            new = value.copy()
            size += sum(1 for _ in new.walk())
            if size > _WIDEST:
                raise CannotTell
            if col is copy:
                return new
            col.replace(new)
        return copy

    def query(
        self,
        expressions: Iterable[exp.Expr],
        conditions: Iterable[exp.Expr],
        group: exp.Expr | None = None,
    ) -> exp.Select:
        """A flat SELECT over the same tables."""
        tables = []
        for name, table in self.tables.items():
            new = exp.to_table("not_read_through") if table is None else table.copy()
            new.set("alias", exp.TableAlias(this=exp.to_identifier(name)))
            tables.append(new)
        select = exp.Select(expressions=list(expressions), from_=exp.From(this=tables[0]))
        select.set("joins", [exp.Join(this=t, kind="CROSS") for t in tables[1:]])
        held = [c.copy() for c in conditions]
        if held:
            select.set("where", exp.Where(this=exp.and_(*held, copy=False)))
        select.set("group", group)
        return select


def _one_row_of_constants(query: exp.Expr) -> bool:
    """Whether a query is one row of VALUES or a SELECT with no FROM, of constants only."""
    if isinstance(query, exp.Values):
        rows = query.expressions
    elif isinstance(query, exp.Select) and query.args.get("from_") is None:
        rows = [query]
    else:
        return False
    # a function may give several rows, as UNNEST does
    found = (n for row in rows for n in row.find_all(exp.Column, exp.Func, exp.Query))
    return len(rows) == 1 and all(n is query or isinstance(n, exp.Cast) for n in found)


def _constants_of(query: exp.Expr, source: exp.Expr) -> dict[str, exp.Expr]:
    """The constant behind each column of such a query, where its name is in the text."""
    if isinstance(query, exp.Select):
        names, values = [s.alias_or_name for s in query.selects], query.selects
    else:
        row = query.expressions[0]
        values = row.expressions if isinstance(row, exp.Tuple) else [row]
        names = source.alias_column_names or query.alias_column_names
    if len(names) != len(values):
        return {}
    return {name.lower(): v.unalias() for name, v in zip(names, values, strict=True)}


def tests(node: exp.Expr) -> Iterator[exp.Expr]:
    """What a value depends on by a test: each comparison, and what a CASE or a FILTER asks. A
    COALESCE or NULLIF is one where it chooses a value an aggregate reads."""
    for found in node.find_all(exp.Predicate, exp.Not, exp.Connector, exp.If, exp.Case, exp.Filter):
        case = found.parent.this if isinstance(found.parent, exp.Case) else None
        if isinstance(found, exp.If) and case is not None:  # CASE a WHEN b
            yield exp.EQ(this=case.copy(), expression=found.this.copy())
        elif isinstance(found, exp.If):
            yield found.this
        elif isinstance(found, exp.Case):
            continue
        else:
            yield found.expression if isinstance(found, exp.Filter) else found
    for found in node.find_all(exp.Coalesce, exp.Nullif, exp.DecodeCase):
        if isinstance(found, exp.DecodeCase) or found.find_ancestor(exp.AggFunc) is not None:
            yield found


def _only(node: exp.Expr, allowed: set[str]) -> bool:
    return not any(value for key, value in node.args.items() if key not in allowed)


def _side(holder: exp.Expr) -> str:
    return str(holder.args.get("side") or "").upper()


def _kind(holder: exp.Expr) -> str:
    return str(holder.args.get("kind") or "").upper()


def _select_of(node: exp.Expr) -> exp.Expr | None:
    return node.find_ancestor(exp.Select)
