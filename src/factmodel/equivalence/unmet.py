"""Whether a query keeps a row that finds no row over a join (D-066).

A join picks the rows of a table when only a row that meets another row stays. An outer join that
keeps the table, and ``NOT EXISTS`` over the join, keep the others too. The side a join keeps does
not say it alone: a later condition can take such a row out again.

So one such row is followed through the text, and nothing is run. Its ``needs`` are the sets of
conditions that hold together only for a row that meets another; where one set would hold in full,
the followed row is not. A table that an outer join leaves empty beside it holds NULL in every
column, a subquery that would need the other row returns none, and a ``COUNT`` over nothing is 0. A
condition that cannot be true for the row under these values takes it out. A value the text does not
give is ``ANY``, and a condition on it may be true: the walk can say that a row stays where the data
would take it out, and is built not to say the reverse. A row can also change the answer by the
place it takes: an empty row of an outer join that it may stand in for is followed as well. A form
the walk does not read raises ``Unfollowed``.
"""

import operator
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from itertools import product
from typing import Any, Final

from sqlglot import exp
from sqlglot.optimizer.scope import Scope


class Unfollowed(Exception):
    """The query holds a form the walk does not read."""


# a value the text does not give; None is NULL, and a number or a text stands for itself
ANY: Final = object()
# the row changes an aggregate, or a window or a limit reads it: no later condition takes it out
MIXED: Final = object()

Truths = frozenset[bool | None]
MAYBE: Truths = frozenset({True, False, None})
NOT_TRUE: Truths = frozenset({False, None})
UNKNOWN: Truths = frozenset({None})
# the kinds of row a SELECT may hold at once, before what is known of the tables beside is dropped
ROWS = 64

# NULL when one of their operands is NULL, on every engine
STRICT = (
    *(exp.Add, exp.Sub, exp.Mul, exp.Div, exp.IntDiv, exp.Mod, exp.Neg, exp.Abs, exp.Round),
    *(exp.Floor, exp.Ceil, exp.Cast, exp.TryCast, exp.Lower, exp.Upper, exp.Trim, exp.Length),
    *(exp.Substring, exp.Left, exp.Right, exp.Extract, exp.Year, exp.Month, exp.Day, exp.Date),
    *(exp.DateTrunc, exp.TimestampTrunc, exp.DateAdd, exp.DateSub, exp.DateDiff, exp.TimeToStr),
)
JOINS = {
    *product(("", "LEFT", "RIGHT", "FULL"), ("",)),
    *product(("LEFT", "RIGHT", "FULL"), ("OUTER",)),
    *product(("", "LEFT"), ("SEMI", "ANTI")),
    *product(("",), ("INNER", "CROSS", "STRAIGHT_JOIN")),
}
MATCHES = (exp.Like, exp.ILike, exp.RegexpLike, exp.Glob, exp.SimilarTo)
COMPARED: dict[type[exp.Expr], Callable[[Any, Any], bool]] = {
    exp.EQ: operator.eq,
    exp.NEQ: operator.ne,
    exp.GT: operator.gt,
    exp.GTE: operator.ge,
    exp.LT: operator.lt,
    exp.LTE: operator.le,
}


def conjuncts(node: exp.Expr) -> Iterator[exp.Expr]:
    """The parts of a condition that hold together."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.And):
        yield from conjuncts(node.this)
        yield from conjuncts(node.expression)
    else:
        yield node


def joined(scope: Scope) -> dict[str, exp.Table | Scope]:
    """What FROM and JOIN of a SELECT name, by alias. ``selected_sources`` leaves out the table a
    SEMI or ANTI JOIN adds."""
    names = {*scope.selected_sources, *scope.semi_or_anti_join_tables}
    return {alias: source for alias, source in scope.sources.items() if alias in names}


def stands_in(column: exp.Column, source: object) -> bool:
    """Whether a column is written inside a CTE or derived table whose own query is one SELECT. No
    name in there means that query. The name of a recursive CTE does, and its query is a UNION."""
    query = source.expression if isinstance(source, Scope) else None
    if isinstance(query, exp.Lateral):
        query = query.this.unnest()
    if not isinstance(query, exp.Select) or isinstance(query.parent, exp.SetOperation):
        return False
    node: exp.Expr | None = column
    while node is not None and node is not query:
        node = node.parent
    return node is not None


@dataclass(frozen=True)
class _Row:
    """One kind of row between the tables of a SELECT: the values known in it, as (alias, column,
    value) with the column ``*`` for a table that is not there, the conditions that hold in it,
    whether it is another row with the followed one than without it, and whether that is by the
    place alone: ``gone`` is an empty row that the followed one stands in for."""

    known: frozenset[tuple[str, str, object]] = frozenset()
    facts: frozenset[str] = frozenset()
    bears: bool = False
    gone: bool = False

    def beside(self, other: "_Row") -> "_Row":
        return _Row(
            self.known | other.known,
            self.facts | other.facts,
            self.bears or other.bears,
            self.gone or other.gone,
        )

    def without(self, aliases: Iterable[str]) -> "_Row":
        return replace(self, known=self.known | {(a, "*", None) for a in aliases})


@dataclass(frozen=True)
class _Frame:
    """A row of a SELECT, inside the row of the query around it. ``empty``: the SELECT read no
    row, and only its aggregates have a value."""

    scope: Scope
    row: _Row
    outer: "_Frame | None" = None
    empty: bool = False

    @property
    def gone(self) -> bool:
        """Whether the row, or one of a query around it, stands in the place of the followed one."""
        return self.row.gone or (self.outer is not None and self.outer.gone)


@dataclass(frozen=True)
class _Carrier:
    """The table of a SELECT that holds the followed row, and the values known of its columns."""

    alias: str
    known: frozenset[tuple[str, object]] = frozenset()


@dataclass
class Walk:
    """``scopes``: the SELECTs the query reads. ``texts``: condition node -> the text that names it
    in ``needs``."""

    scopes: list[Scope]
    texts: dict[int, str]
    needs: list[frozenset[str]]
    partners: set[str]  # the aliases of the tables a row of ``needs`` stands in
    _at: dict[int, Scope] = field(init=False)

    def __post_init__(self) -> None:
        self._at = {id(s.expression): s for s in self.scopes}
        asked = frozenset[str]().union(*self.needs)
        self.texts = {node: text for node, text in self.texts.items() if text in asked}

    def keeps(self, scope: Scope, alias: str) -> bool:
        """Whether a row of the table ``alias`` of ``scope`` reaches the answer of the query, when
        no condition of ``needs`` holds in full for it. What leaves a derived table or CTE is
        followed into each SELECT that names it."""
        todo = [(scope, _Carrier(alias))]
        seen = set()
        while todo:
            scope, carrier = todo.pop()
            if (id(scope), carrier) in seen:
                continue
            seen.add((id(scope), carrier))
            if len(seen) > ROWS:
                raise Unfollowed
            users = [(s, a) for s in self.scopes for a, src in joined(s).items() if src is scope]
            for row in self._rows(scope, None, carrier):
                left = self._left(_Frame(scope, row)) if row.bears else None
                if left is None:
                    continue
                if not isinstance(left, frozenset) or not users:
                    return True
                todo += [(s, _Carrier(a, left)) for s, a in users]
        return False

    # --- the rows of one SELECT ---------------------------------------------------------------

    def _rows(self, scope: Scope, outer: _Frame | None, carrier: _Carrier | None) -> list[_Row]:
        """The rows FROM, JOIN and WHERE of a SELECT may leave."""
        select = scope.expression
        if not isinstance(select, exp.Select) or select.args.get("laterals"):
            raise Unfollowed
        source = select.args.get("from_") or select.args.get("from")
        rows = [_Row()]
        if source is not None:
            around = _Frame(scope, _Row(), outer)
            rows = self._relation(source.this, around, carrier)
            aliases = _aliases(source.this)
            rows = self._joined(rows, aliases, select.args.get("joins"), around, carrier)
        where = select.args.get("where")
        if where is not None:
            held = (self._held(row, where.this, scope, outer) for row in rows)
            rows = [row for row in held if row is not None]
        return rows

    def _relation(self, node: exp.Expr, around: _Frame, carrier: _Carrier | None) -> list[_Row]:
        """The rows of what FROM or JOIN names, beside the row of ``around``."""
        if node.args.get("pivots"):
            raise Unfollowed
        nested = isinstance(node, exp.Subquery) and isinstance(node.this, exp.Table | exp.Subquery)
        if nested and node.alias:
            raise Unfollowed  # the tables inside have another name outside
        if nested:
            rows = self._relation(node.this, around, carrier)
        elif carrier is not None and node.alias_or_name == carrier.alias:
            known = frozenset((carrier.alias, c, value) for c, value in carrier.known)
            rows = [_Row(known, bears=True)]
        elif isinstance(node, exp.Subquery | exp.Lateral) and self._none(node, around):
            rows = []
        else:
            rows = [_Row()]
        inner = _aliases(node.this) if nested else {node.alias_or_name}
        return self._joined(rows, inner, node.args.get("joins"), around, carrier)

    def _joined(
        self,
        rows: list[_Row],
        aliases: set[str],
        joins: list[exp.Join] | None,
        around: _Frame,
        carrier: _Carrier | None,
    ) -> list[_Row]:
        aliases = set(aliases)
        for join in joins or []:
            side, kind = (join.side or "").upper(), (join.kind or "").upper()
            if (join.args.get("method") or "").upper() not in ("", "ASOF"):
                raise Unfollowed
            if (side, kind) not in JOINS:
                raise Unfollowed
            added = _aliases(join.this)
            out: list[_Row] = []
            # an outer join gives a row with one side empty where no other meets it: a row that
            # the followed one meets loses that place, so the empty one is not the same without it
            moved = False
            for row in rows:
                here = replace(around, row=around.row.beside(row))
                met = False
                for other in self._relation(join.this, here, carrier):
                    on = join.args.get("on")
                    both = self._held(row.beside(other), on, around.scope, around.outer)
                    if both is not None:  # an ANTI JOIN reads the row it leaves out
                        out.append(both)
                        met = met or both.bears
                if kind == "ANTI" or (side in ("LEFT", "FULL") and kind != "SEMI"):
                    gone = row.gone or (met and not row.bears)
                    out.append(replace(row.without(added), bears=row.bears or met, gone=gone))
                moved = moved or met
            if side in ("RIGHT", "FULL"):
                alone = (r.without(aliases) for r in self._relation(join.this, around, carrier))
                out += [
                    replace(r, bears=r.bears or moved, gone=r.gone or (moved and not r.bears))
                    for r in alone
                ]
            aliases |= added
            rows = self._fewer(out)
        return rows

    def _fewer(self, rows: list[_Row]) -> list[_Row]:
        """The rows without repeats, and without those the followed row is not in once it stands
        in one. Too many kinds: what is known of the other tables beside it is dropped."""
        if any(row.bears for row in rows):
            rows = [row for row in rows if row.bears]
        rows = list(dict.fromkeys(rows))
        if len(rows) > ROWS:
            rows = [
                replace(r, known=frozenset(k for k in r.known if k[0] in self.partners))
                for r in rows
            ]
            rows = list(dict.fromkeys(rows))
        if len(rows) > ROWS:
            raise Unfollowed
        return rows

    def _held(
        self, row: _Row, condition: exp.Expr | None, scope: Scope, outer: _Frame | None
    ) -> _Row | None:
        """The row when the condition may be true for it, with the parts that then hold; None when
        it cannot be, or when the parts are all a row of ``needs`` asks. An empty row in the place
        of the followed one holds no part for it: ``valid_to IS NULL`` is true there too."""
        if condition is None:
            return row
        parts = list(conjuncts(condition))
        facts = row.facts | {self.texts[id(p)] for p in parts if id(p) in self.texts}
        gone = row.gone
        if outer is not None:
            facts |= outer.row.facts
            gone = gone or outer.gone
        if not gone and any(need <= facts for need in self.needs):
            return None
        row = replace(row, facts=facts)
        frame = _Frame(scope, row, outer)
        return row if all(True in self._truth(part, frame) for part in parts) else None

    # --- what a SELECT makes of the row -------------------------------------------------------

    def _left(self, frame: _Frame) -> object:
        """What is left of the row in the result of its SELECT: the values known of its columns,
        None when the result is the same without it, or ``MIXED``."""
        scope, select = frame.scope, frame.scope.expression
        if not isinstance(select, exp.Select):
            raise Unfollowed
        if select.args.get("qualify") or next(scope.find_all(exp.Window), None) is not None:
            return MIXED
        aggregates, group = _aggregates(scope), select.args.get("group")
        if aggregates or group is not None:
            if any(self._aggregate(node, frame) is MIXED for node in aggregates):
                return MIXED
            if group is None:
                # one row in any case; a column beside the aggregates is of any row, on SQLite
                return MIXED if _bare_column(select, aggregates) else None
            if not _by_values(group):
                return MIXED
            having = select.args.get("having")
            if having is not None and True not in self._truth(having.this, frame):
                return None  # a group of such rows only; one with others is the same without them
        distinct = select.args.get("distinct")
        if any(select.args.get(k) for k in ("limit", "offset")) or (
            distinct is not None and distinct.args.get("on")
        ):
            return MIXED
        values: dict[str, object] = {}
        for projection in select.selects:
            value = self._value(projection.unalias(), frame)
            values.setdefault(projection.alias_or_name, value)
        return frozenset((name, value) for name, value in values.items() if value is not ANY)

    def _aggregate(self, node: exp.Expr, frame: _Frame) -> object:
        """The value of an aggregate over rows of this kind only, or over no row; ``MIXED`` when
        such a row may change it in a group with others."""
        counts = isinstance(node, exp.Count | exp.CountIf)
        known = counts or isinstance(node, exp.Sum | exp.Avg | exp.Min | exp.Max)
        nothing = Decimal(0) if counts else None if known else ANY
        only = node.parent.expression if isinstance(node.parent, exp.Filter) else None
        if frame.empty or (only is not None and True not in self._truth(only.this, frame)):
            return nothing
        if isinstance(node, exp.CountIf):
            return MIXED if True in self._truth(node.this, frame) else nothing
        read = node.this.expressions if isinstance(node.this, exp.Distinct) else [node.this]
        values = [self._value(v, frame) for v in [*read, *node.expressions]]
        return nothing if known and all(v is None for v in values) else MIXED

    def _none(self, node: exp.Expr, outer: _Frame) -> bool:
        """Whether a subquery returns no row beside the row of ``outer``."""
        scope = self._at.get(id(_select(node)))
        if scope is None or not isinstance(scope.expression, exp.Select):
            return False
        group = scope.expression.args.get("group")
        if not _by_values(group) if group is not None else _aggregates(scope):
            return False  # one row over nothing
        if group is None and any(map(_of_one_row, scope.find_all(exp.Max, exp.Min))):
            return False  # one row on DuckDB, none on SQLite
        return not self._rows(scope, outer, None)

    # --- values and conditions ----------------------------------------------------------------

    def _column(self, column: exp.Column, frame: _Frame) -> object:
        at: _Frame | None = frame
        while at is not None:
            for alias, name, value in at.row.known:
                if alias == column.table and name in ("*", column.name):
                    return value
            _, source = at.scope.selected_sources.get(column.table, (None, None))
            if source is not None and not stands_in(column, source):
                return None if at.empty else ANY
            at = at.outer
        return ANY

    def _value(self, node: Any, frame: _Frame) -> object:
        if isinstance(node, exp.Paren):
            return self._value(node.this, frame)
        if isinstance(node, exp.Column):
            return self._column(node, frame)
        if isinstance(node, exp.Null):
            return None
        if isinstance(node, exp.Literal):
            return node.this if node.is_string else _number(node.this)
        if isinstance(node, exp.Filter):
            return self._value(node.this, frame)
        if _of_one_row(node):
            given = [self._value(v, frame) for v in (node.this, *node.expressions)]
            return None if all(v is None for v in given) else ANY
        if isinstance(node, exp.AggFunc):
            value = self._aggregate(node, frame)
            return ANY if value is MIXED else value
        if isinstance(node, exp.Coalesce):
            read = (self._value(v, frame) for v in [node.this, *node.expressions])
            return next((v for v in read if v is not None), None)
        if isinstance(node, exp.Nullif):
            left, right = (self._value(v, frame) for v in (node.this, node.expression))
            return None if left is None or _same(left, right) else ANY
        if isinstance(node, exp.If):
            return self._case([node], node.args.get("false"), frame)
        if isinstance(node, exp.Case) and node.this is None:
            return self._case(node.args["ifs"], node.args.get("default"), frame)
        if isinstance(node, exp.Subquery):
            return self._scalar(node, frame)
        if isinstance(node, STRICT):
            sides = (node.this, node.args.get("expression"))
            values = [self._value(v, frame) for v in sides if v is not None]
            return None if None in values else ANY
        if isinstance(node, exp.Predicate | exp.Connector | exp.Not):
            return None if self._truth(node, frame) == UNKNOWN else ANY
        return ANY

    def _case(self, branches: list[exp.If], default: object, frame: _Frame) -> object:
        found = []
        for branch in branches:
            truths = self._truth(branch.this, frame)
            if True in truths:
                found.append(self._value(branch.args["true"], frame))
            if truths == {True}:
                break
        else:
            found.append(None if default is None else self._value(default, frame))
        return found[0] if all(_same(v, found[0]) for v in found) else ANY

    def _scalar(self, node: exp.Subquery, frame: _Frame) -> object:
        if self._none(node, frame):
            return None
        scope = self._at.get(id(_select(node)))
        select = scope.expression if scope is not None else None
        if scope is None or not isinstance(select, exp.Select) or len(select.selects) != 1:
            return ANY
        if any(select.args.get(k) for k in ("group", "having", "offset")):
            return ANY
        if not _aggregates(scope) or self._rows(scope, frame, None):
            return ANY
        return self._value(select.selects[0].unalias(), _Frame(scope, _Row(), frame, empty=True))

    def _truth(self, node: Any, frame: _Frame) -> Truths:
        """What a condition may be for the row: true, false or NULL."""
        if isinstance(node, exp.Paren):
            return self._truth(node.this, frame)
        if isinstance(node, exp.Boolean):
            return frozenset({bool(node.this)})
        if isinstance(node, exp.Not):
            return frozenset(None if t is None else not t for t in self._truth(node.this, frame))
        if isinstance(node, exp.And | exp.Or):
            pairs = product(self._truth(node.this, frame), self._truth(node.expression, frame))
            ends = isinstance(node, exp.Or)  # the side with this value decides alone
            return frozenset(ends if ends in p else None if None in p else not ends for p in pairs)
        if isinstance(node, exp.Exists):
            return frozenset({False} if self._none(node, frame) else {True, False})
        if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
            value = self._value(node.this, frame)
            return frozenset({True, False} if value is ANY else {value is None})
        if isinstance(node, exp.Is) and isinstance(node.expression, exp.Boolean):
            wanted = bool(node.expression.this)
            return frozenset(t is wanted for t in self._truth(node.this, frame))
        if isinstance(node, exp.In):
            return self._in(node, frame)
        if isinstance(node, exp.Between):
            if self._value(node.this, frame) is None:
                return UNKNOWN
            bounds = (self._value(node.args[k], frame) for k in ("low", "high"))
            return NOT_TRUE if None in list(bounds) else MAYBE
        if type(node) in COMPARED and isinstance(node.expression, exp.Any | exp.All):
            nothing = self._none(node.expression, frame)
            return frozenset({isinstance(node.expression, exp.All)}) if nothing else MAYBE
        if type(node) in COMPARED:
            sides = (self._value(node.this, frame), self._value(node.expression, frame))
            return _compared(type(node), *sides)
        if isinstance(node, MATCHES):
            read = (self._value(v, frame) for v in (node.this, node.expression))
            return UNKNOWN if None in list(read) else MAYBE
        if isinstance(node, exp.Predicate):
            return MAYBE
        return UNKNOWN if self._value(node, frame) is None else MAYBE

    def _in(self, node: exp.In, frame: _Frame) -> Truths:
        query = node.args.get("query")
        if query is not None and self._none(query, frame):
            return frozenset({False})
        if self._value(node.this, frame) is not None:
            return MAYBE
        if query is not None:
            return NOT_TRUE  # NULL IN a subquery is false when the subquery returns no row
        return UNKNOWN if node.expressions else MAYBE


def _aliases(node: exp.Expr) -> set[str]:
    """The names a FROM or JOIN item adds to its SELECT, those of joined tables inside it too."""
    nested = isinstance(node, exp.Subquery) and isinstance(node.this, exp.Table | exp.Subquery)
    out = _aliases(node.this) if nested else {node.alias_or_name}
    for join in node.args.get("joins") or []:
        out |= _aliases(join.this)
    return out


def _select(node: exp.Expr) -> exp.Expr:
    """The query inside EXISTS, IN, ANY, a subquery or LATERAL."""
    while isinstance(node, exp.Exists | exp.Any | exp.All | exp.Subquery | exp.Lateral | exp.Paren):
        node = node.this
    return node


def _aggregates(scope: Scope) -> list[exp.Expr]:
    """The aggregates of a SELECT, and each function whose name does not say that it is none."""
    return [
        node
        for node in scope.find_all(exp.AggFunc, exp.List, exp.Anonymous)
        if isinstance(node.find_ancestor(exp.Select, exp.Where, exp.Join), exp.Select)
        and not _of_one_row(node)
    ]


def _of_one_row(node: exp.Expr) -> bool:
    """MAX or MIN of several values, which SQLite computes within a row. In a SELECT with groups
    it may be the N largest of a group (DuckDB), except over another aggregate."""
    if not isinstance(node, exp.Max | exp.Min) or not node.expressions:
        return False
    select = node.find_ancestor(exp.Select)
    grouped = select is not None and select.args.get("group") is not None
    return not grouped or any(v.find(exp.AggFunc) for v in (node.this, *node.expressions))


def _by_values(group: exp.Expr) -> bool:
    """Whether a GROUP BY makes a group for each value read: not ROLLUP, CUBE, GROUPING SETS."""
    return group.find(exp.Rollup, exp.Cube, exp.GroupingSets) is None


def _bare_column(select: exp.Select, aggregates: list[exp.Expr]) -> bool:
    """Whether the result of a SELECT holds a column that stands in no aggregate."""
    whole = [a.parent if isinstance(a.parent, exp.Filter) else a for a in aggregates]
    inside = {id(column) for node in whole for column in node.find_all(exp.Column)}
    return any(
        id(column) not in inside and column.find_ancestor(exp.Select) is select
        for projection in select.selects
        for column in projection.find_all(exp.Column)
    )


def _number(text: str) -> object:
    try:
        return Decimal(text)
    except InvalidOperation:
        return ANY


def _same(left: object, right: object) -> bool:
    return left is not ANY and right is not ANY and left == right


def _compared(kind: type[exp.Expr], left: object, right: object) -> Truths:
    if left is None or right is None:
        return UNKNOWN
    if isinstance(left, Decimal) and isinstance(right, Decimal):
        return frozenset({COMPARED[kind](left, right)})
    texts = kind in (exp.EQ, exp.NEQ) and isinstance(left, str) and isinstance(right, str)
    # two texts that differ in case or blanks only are equal in some collations
    if texts and (left == right or str(left).lower().strip() != str(right).lower().strip()):
        return frozenset({COMPARED[kind](left, right)})
    return MAYBE
