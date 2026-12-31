"""A statement of plain form, in which the trace judges a sum over DISTINCT values (D-079).

``read`` takes a statement apart by a closed list of forms, the list of item 1 of D-079. A part
that the list does not name raises ``NotListed``, however harmless it looks, and the reference
keeps the result it has without this module. So a new form is taken in only on purpose.
"""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp

from factmodel.equivalence import constants
from factmodel.equivalence.unmet import conjuncts

Field = tuple[str, str]  # (entity, field in lower case): no table is read twice
Columns = dict[str, Field | None]  # name -> what it is; None for a name that means two fields

_COMPARISONS = (exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE)
_ARITHMETIC = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)
_AGGREGATES = (exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max)
# operators the parser reads as one of the list
_OTHER_WORDS = {"==", "~~", "!~~", "ALL", "NOTNULL", "ISNULL"}


class NotListed(Exception):
    """A part of the statement is not on the list."""


@dataclass(frozen=True)
class Tables:
    """How the caller finds a table of a query in the model."""

    entity: Callable[[exp.Table], str | None]  # the name its entity is read by
    origin: Callable[[exp.Table], str | None]  # the entity, whatever role it is read in
    fields: Callable[[str], Iterable[str]]  # the fields of an entity
    is_table: Callable[[str], bool]  # whether a table of the model has this name


@dataclass
class Sum:
    """A SUM, AVG or TOTAL over the DISTINCT values of one column. ``node`` adds up each value."""

    node: exp.Expr
    column: Field


@dataclass
class Plain:
    """What the statement says, with each query that passes columns on read through."""

    entities: list[str] = field(default_factory=list)
    sums: list[Sum] = field(default_factory=list)
    group: list[Field] | None = None
    # the columns that a term or a join holds equal
    equal: list[tuple[Field, Field]] = field(default_factory=list)
    # those of two tables, but for a USING of which the trace does not read what it compares
    joined: list[tuple[Field, Field]] = field(default_factory=list)
    fixed: set[Field] = field(default_factory=set)  # held to one value
    nested: set[Field] = field(default_factory=set)  # held to the result of a nested query
    unknown: set[Field] = field(default_factory=set)  # held to a value the text does not show

    def equals(self, columns: Iterable[Field]) -> set[Field]:
        """The columns, and those held equal to one of them, directly or through others."""
        found, before = set(columns), -1
        while len(found) > before:
            before = len(found)
            found |= {c for pair in self.equal if found & set(pair) for c in pair}
        return found

    def excused(self, grain: Iterable[Field], keys: Iterable[Iterable[Field]]) -> bool:
        """Whether the groups are parted by the key of the grain, or a term holds one of ``keys``
        to one value or a field of it to one the check cannot tell (item 2 of D-079)."""
        grain = list(grain)
        if self.group is not None and grain and set(grain) <= self.equals(self.group):
            return True
        held = self.equals(self.fixed | (self.nested & self.equals(grain)))
        unknown = self.equals(self.unknown)
        fields = [set(key) for key in keys]
        return any(key and key <= held for key in fields) or any(key & unknown for key in fields)

    def query(self, aggregate: Sum) -> exp.Select:
        """The plain sum over the same tables, with no condition but the equalities of columns of
        two tables."""

        def column(of: Field) -> exp.Column:
            return exp.column(of[1], table=f"t{self.entities.index(of[0])}")

        node = aggregate.node.copy()
        for col in list(node.find_all(exp.Column)):
            col.replace(column(aggregate.column))
        tables = [exp.to_table(e, alias=f"t{n}") for n, e in enumerate(self.entities)]
        select = exp.Select(expressions=[node], from_=exp.From(this=tables[0]))
        select.set("joins", [exp.Join(this=t, kind="CROSS") for t in tables[1:]])
        if self.joined:
            terms = [exp.EQ(this=column(a), expression=column(b)) for a, b in self.joined]
            select.set("where", exp.Where(this=exp.and_(*terms, copy=False)))
        if self.group is not None:
            select.set("group", exp.Group(expressions=[column(c) for c in self.group]))
        return select


def read(tree: exp.Expr, sql: str, tables: Tables, measured: Callable[[Sum], bool]) -> Plain:
    """The statement, with ``sql`` as it is written. ``measured`` says whether a measure of the
    layer adds up that sum without the DISTINCT. ``NotListed`` where a part is not on the list."""
    return _Reader(tables, measured).statement(tree, sql)


@dataclass(frozen=True)
class DistinctSum:
    """A SUM, AVG or TOTAL over the DISTINCT values of one argument. ``plain`` has no DISTINCT and
    no ORDER BY."""

    plain: exp.Expr
    argument: exp.Expr
    ordered: bool


def distinct_sum(node: exp.Expr) -> DistinctSum | None:
    """The sum over DISTINCT values that a node is, ordered by one column or by nothing. By which
    column is for the caller to ask (``order_of``)."""
    if isinstance(node, exp.Sum | exp.Avg):
        inner = node.this if _only(node, {"this"}) else None
    elif _is_total(node):
        inner = node.expressions[0] if len(node.expressions) == 1 else None
    else:
        return None
    order = inner if isinstance(inner, exp.Order) else None
    if order is not None:
        inner = order.this
    if not isinstance(inner, exp.Distinct) or not _only(inner, {"expressions"}):
        return None
    if len(inner.expressions) != 1:
        return None
    argument = inner.expressions[0]
    if order is not None:
        by = order.expressions
        if len(by) != 1 or not _only(by[0], {"this", "desc", "nulls_first"}):
            return None
        if not isinstance(_open(by[0].this), exp.Column) or not isinstance(
            _open(argument), exp.Column
        ):
            return None
    plain = node.copy()
    if isinstance(plain, exp.Anonymous):
        plain.set("expressions", [argument.copy()])
    else:
        plain.set("this", argument.copy())
    return DistinctSum(plain, argument, order is not None)


def order_of(node: exp.Expr) -> exp.Expr | None:
    """The column that a sum over DISTINCT values is ordered by."""
    order = node.find(exp.Ordered)
    return _open(order.this) if order is not None else None


class _Reader:
    def __init__(self, tables: Tables, measured: Callable[[Sum], bool]) -> None:
        self.tables, self.measured = tables, measured
        self.out = Plain()
        self.origins: set[str] = set()
        self.ctes: dict[str, exp.Expr] = {}
        self.unread: set[str] = set()

    def statement(self, tree: exp.Expr, sql: str) -> Plain:
        allowed = {"with_", "expressions", "from_", "joins", "where", "group", "order"}
        _need(isinstance(tree, exp.Select) and _only(tree, allowed))
        _check_words(tree, sql)
        with_ = tree.args.get("with_")
        ctes = with_.expressions if with_ is not None else []
        _need(with_ is None or _only(with_, {"expressions"}))
        for cte in ctes:
            _need(_only(cte, {"this", "alias"}) and _only(cte.args["alias"], {"this"}))
            _need(cte.alias not in self.unread and not self.tables.is_table(cte.alias))
            self.unread.add(cte.alias)
        for cte in ctes:  # each reads those before it
            self.ctes[cte.alias] = cte.this
        sources = self.rows(tree, [cte.alias for cte in ctes])
        _need(not self.unread)
        items = [self.item(item, sources) for item in tree.expressions]
        self.out.group = self.group(tree, sources, items)
        self.order(tree, sources)
        return self.out

    # sources -------------------------------------------------------------------------------

    def rows(self, select: exp.Expr, before: list[str]) -> dict[str, Columns]:
        """Reads FROM, the joins and WHERE. Gives the columns of each source by its name."""
        _need(select.args.get("from_") is not None and _only(select.args["from_"], {"this"}))
        sources: dict[str, Columns] = {}
        merged: list[set[tuple[str, str]]] = []  # (source, name) that a USING made one column
        terms = []
        for n, holder in enumerate([select.args["from_"], *(select.args.get("joins") or [])]):
            name = holder.this.alias_or_name or f"source {n}"
            _need(name not in sources)
            columns = self.source(holder.this, before)
            if n:
                self.join(holder, n, sources, columns, name, merged)
                if (on := holder.args.get("on")) is not None:
                    terms.append(on)
            sources[name] = columns
        if (where := select.args.get("where")) is not None:
            terms.append(where.this)
        for condition in terms:
            self.condition(condition, sources)
            for term in conjuncts(condition):
                self.hold(_open(term), sources)
        return sources

    def source(self, node: exp.Expr, before: list[str]) -> Columns:
        alias = node.args.get("alias")
        _need(alias is None or _only(alias, {"this"}))
        if isinstance(node, exp.Subquery):
            _need(_only(node, {"this", "alias"}))
            return self.passing(node.this, before)
        if not isinstance(node, exp.Table) or not isinstance(node.this, exp.Identifier):
            raise NotListed
        _need(_only(node, {"this", "db", "catalog", "alias"}))
        if not node.db and node.name in self.ctes:
            _need(node.name in before and node.name in self.unread)
            self.unread.discard(node.name)
            return self.passing(self.ctes[node.name], before[: before.index(node.name)])
        entity, origin = self.tables.entity(node), self.tables.origin(node)
        if entity is None or origin is None or origin in self.origins:
            raise NotListed
        self.origins.add(origin)
        self.out.entities.append(entity)
        return {name.lower(): (entity, name.lower()) for name in self.tables.fields(entity)}

    def passing(self, select: exp.Expr, before: list[str]) -> Columns:
        """The columns of a query that only passes columns on."""
        _need(isinstance(select, exp.Select))
        _need(_only(select, {"expressions", "from_", "joins", "where"}))
        sources = self.rows(select, before)
        out: Columns = {}

        def add(name: str, column: Field | None) -> None:
            out[name] = None if name in out and out[name] != column else column

        for item in select.expressions:
            node = _open(item.this if isinstance(item, exp.Alias) else item)
            star = node.this if isinstance(node, exp.Column) else node
            if not isinstance(star, exp.Star):
                name = item.alias if isinstance(item, exp.Alias) else node.name
                add(name, self.column(node, sources))
                continue
            _need(item is node and _only(star, set()))
            table = node.table if isinstance(node, exp.Column) else ""
            _need(star is node or (table in sources and _only(node, {"this", "table"})))
            for name in [table] if table else sources:
                for passed, column in sources[name].items():
                    add(passed, column)
        return out

    def join(
        self,
        node: exp.Expr,
        n: int,
        sources: dict[str, Columns],
        columns: Columns,
        name: str,
        merged: list[set[tuple[str, str]]],
    ) -> None:
        words = [str(node.args.get(k) or "").upper() for k in ("side", "kind", "method")]
        side, kind, method = words
        _need(_only(node, {"this", "on", "using", "side", "kind", "method"}))
        _need(side in ("", "LEFT", "RIGHT", "FULL") and method in ("", "NATURAL"))
        _need(kind in (("", "OUTER") if side else ("", "INNER", "CROSS")))
        using = node.args.get("using")
        _need(sum(map(bool, (node.args.get("on"), using, method))) <= 1)
        shared = [u.name for u in using or []]
        if method:
            shared = [c for c in columns if any(c in s for s in sources.values())]
        for column in shared:
            left = [(s, column) for s, known in sources.items() if column in known]
            one = next((m for m in merged if left and left[0] in m), set(left[:1]))
            _need(bool(left) and set(left) <= one)  # else the name is that of two columns
            here, there = sources[left[0][0]][column], columns.get(column)
            if here is None or there is None:
                raise NotListed
            self.out.equal.append((here, there))
            # of several names after the first join, D-029 does not read one that more tables have
            if n == 1 or len(shared) == 1 or len(left) == 1:
                self.out.joined.append((here, there))
            if one in merged:
                one.add((name, column))
            else:
                merged.append({*one, (name, column)})

    def column(self, node: exp.Expr, sources: dict[str, Columns]) -> Field:
        node = _open(node)
        if not isinstance(node, exp.Column) or not isinstance(node.this, exp.Identifier):
            raise NotListed
        _need(_only(node, {"this", "table", "db", "catalog"}))
        found = [
            columns[node.name]
            for name, columns in sources.items()
            if node.name in columns and node.table in ("", name)
        ]
        if len(found) != 1 or found[0] is None:
            raise NotListed
        return found[0]

    # conditions ----------------------------------------------------------------------------

    def condition(self, node: exp.Expr, sources: dict[str, Columns]) -> None:
        todo = [node]
        while todo:
            node = _open(todo.pop())
            if isinstance(node, exp.And | exp.Or):
                todo += [node.this, node.expression]
            elif isinstance(node, exp.Not):
                todo.append(node.this)
            else:
                self.term(node, sources)

    def term(self, node: exp.Expr, sources: dict[str, Columns]) -> None:
        if isinstance(node, exp.Boolean):
            _need(bool(node.this))
        elif isinstance(node, _COMPARISONS):
            left, right = node.this, node.expression
            if _is_value(left):
                _need(_is_value(right) or self.column(right, sources) is not None)
            else:
                self.column(left, sources)
                if not _is_value(right) and not _is_nested(right):
                    self.column(right, sources)
        elif isinstance(node, exp.In) and node.args.get("query") is not None:
            _need(_only(node, {"this", "query"}) and _is_nested(node.args["query"]))
            row = node.this
            for part in row.expressions if isinstance(row, exp.Tuple) else [row]:
                self.column(part, sources)
        elif isinstance(node, exp.In):
            _need(_only(node, {"this", "expressions"}) and bool(node.expressions))
            self.column(node.this, sources)
            _need(all(map(_is_value, node.expressions)))
        elif isinstance(node, exp.Between):
            _need(_only(node, {"this", "low", "high"}))
            self.column(node.this, sources)
            _need(_is_value(node.args["low"]) and _is_value(node.args["high"]))
        elif isinstance(node, exp.Is):
            self.column(node.this, sources)
            _need(isinstance(node.expression, exp.Null))
        elif isinstance(node, exp.Exists):
            _need(isinstance(node.this, exp.Select | exp.SetOperation))
        else:
            _need(isinstance(node, exp.Like) and _only(node, {"this", "expression", "negate"}))
            self.column(node.this, sources)
            _need(_is_value(node.expression))

    def hold(self, node: exp.Expr, sources: dict[str, Columns]) -> None:
        """What a term that is joined by AND alone says of its columns."""
        if isinstance(node, exp.EQ):
            sides = [node.this, node.expression]
            if not any(_is_value(s) or _is_nested(s) for s in sides):
                one, other = (self.column(s, sources) for s in sides)
                self.out.equal.append((one, other))
                if one[0] != other[0]:
                    self.out.joined.append((one, other))
                return
            if _is_value(sides[0]):
                sides.reverse()
            if _is_value(sides[0]):
                return
            column, values = self.column(sides[0], sources), sides[1:]
            if _is_nested(values[0]):
                self.out.nested.add(column)
                return
        elif isinstance(node, exp.In) and node.expressions:
            column, values = self.column(node.this, sources), node.expressions
        elif isinstance(node, exp.Between):
            column = self.column(node.this, sources)
            values = [node.args["low"], node.args["high"]]
        else:
            return
        shown = [constants.fixed(value) for value in values]
        if None not in shown:
            if len(set(shown)) == 1:
                self.out.fixed.add(column)
        elif len(values) == 1 and not constants.may_change(values[0]):
            self.out.unknown.add(column)

    # outputs -------------------------------------------------------------------------------

    def item(self, item: exp.Expr, sources: dict[str, Columns]) -> tuple[str, Field | None]:
        """(the alias, the column) of an item; no column for an expression."""
        node = item.this if isinstance(item, exp.Alias) else item
        if isinstance(_open(node), exp.Column):
            return item.alias, self.column(node, sources)
        _need(node.find(exp.Case) is None)
        self.output(node, sources)
        return item.alias, None

    def output(self, node: exp.Expr, sources: dict[str, Columns]) -> None:
        node = _open(node)
        many = isinstance(node, exp.Max | exp.Min) and bool(node.expressions)  # MAX(1, 2) is none
        if (isinstance(node, _AGGREGATES) or _is_total(node)) and not many:
            self.aggregate(node, sources)
        elif node.find(exp.AggFunc, exp.Column, exp.Star) is None and not _holds_total(node):
            _need(_is_value(node, alone=False))
        elif isinstance(node, _ARITHMETIC):
            self.output(node.this, sources)
            self.output(node.expression, sources)
        elif isinstance(node, exp.Neg):
            self.output(node.this, sources)
        else:
            _need(isinstance(node, exp.Func) and not isinstance(node, exp.TryCast))
            _need(not isinstance(node, exp.Binary) or isinstance(node, exp.Pow))
            _need(many or not isinstance(node, exp.AggFunc | exp.Connector | exp.Exists))
            for part in node.iter_expressions():
                if not isinstance(part, exp.DataType | exp.Var):
                    self.output(part, sources)

    def aggregate(self, node: exp.Expr, sources: dict[str, Columns]) -> None:
        found = distinct_sum(node)
        if found is not None and isinstance(_open(found.argument), exp.Column):
            one = Sum(found.plain, self.column(found.argument, sources))
            if found.ordered:
                by = order_of(node)
                _need(by is not None and self.column(by, sources) == one.column)
                _need(self.measured(one))  # any other aggregate has no ORDER BY
            self.out.sums.append(one)
            return
        if _is_total(node):
            _need(len(node.expressions) == 1)
            argument = node.expressions[0]
        else:
            _need(_only(node, {"this", "big_int"}) and node.this is not None)
            argument = node.this
        if isinstance(argument, exp.Distinct):
            _need(_only(argument, {"expressions"}) and len(argument.expressions) == 1)
            argument = argument.expressions[0]
        if not isinstance(argument, exp.Star) and not _is_value(argument, alone=False):
            self.column(argument, sources)

    def group(
        self,
        select: exp.Expr,
        sources: dict[str, Columns],
        items: list[tuple[str, Field | None]],
    ) -> list[Field] | None:
        group = select.args.get("group")
        if group is None:
            return None
        _need(_only(group, {"expressions"}) and bool(group.expressions))
        aliases = {alias for alias, column in items if alias and column is not None}
        out = []
        for term in map(_open, group.expressions):
            if isinstance(term, exp.Literal):
                column = items[_ordinal(term, len(items))][1]
            elif isinstance(term, exp.Column) and not term.table and term.name in aliases:
                _need(not any(term.name in self.tables.fields(e) for e in self.out.entities))
                named = {column for alias, column in items if alias == term.name}
                column = named.pop() if len(named) == 1 else None
            else:
                column = self.column(term, sources)
            if column is None:
                raise NotListed
            out.append(column)
        return out

    def order(self, select: exp.Expr, sources: dict[str, Columns]) -> None:
        order = select.args.get("order")
        if order is None:
            return
        _need(_only(order, {"expressions"}))
        aliases = {i.alias for i in select.expressions if isinstance(i, exp.Alias)}
        for item in order.expressions:
            _need(isinstance(item, exp.Ordered) and _only(item, {"this", "desc", "nulls_first"}))
            term = _open(item.this)
            if isinstance(term, exp.Literal):
                _ordinal(term, len(select.expressions))
            elif not (isinstance(term, exp.Column) and not term.table and term.name in aliases):
                self.column(term, sources)


def _need(holds: bool) -> None:
    if not holds:
        raise NotListed


def _only(node: exp.Expr, allowed: set[str]) -> bool:
    return not any(v for k, v in node.args.items() if k not in allowed and not k.startswith("_"))


def _open(node: exp.Expr) -> exp.Expr:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _ordinal(term: exp.Expr, items: int) -> int:
    _need(not term.is_string and term.name.isdecimal() and 1 <= int(term.name[:9]) <= items)
    return int(term.name) - 1


def _is_total(node: exp.Expr) -> bool:
    return isinstance(node, exp.Anonymous) and str(node.this).lower() == "total"


def _holds_total(node: exp.Expr) -> bool:
    return any(_is_total(n) for n in node.find_all(exp.Anonymous))


def _is_nested(node: exp.Expr) -> bool:
    return (
        isinstance(node, exp.Subquery)
        and _only(node, {"this"})
        and isinstance(node.this, exp.Select | exp.SetOperation)
    )


def _is_value(node: exp.Expr, alone: bool = True) -> bool:
    """Whether an expression reads no column and holds no nested query, no NULL and no window
    function. ``alone``: it is a side of a term, where ``1 IS TRUE`` is not one value: the engines
    read ``a = 1 IS TRUE`` as a test of ``a = 1``, and the parser puts parentheses around the
    right side of it."""
    no_value = (exp.Column, exp.Query, exp.Null, exp.Window, exp.Star, exp.Tuple, exp.Any, exp.All)
    if node.find(*no_value) is not None or isinstance(node, exp.Values):
        return False
    if isinstance(node, exp.Anonymous) and str(node.this).lower() == "some":
        return False
    inner = _open(node)
    if isinstance(inner, exp.Not):
        inner = _open(inner.this)
    unwrapped = isinstance(node, exp.Predicate | exp.Connector | exp.Not)
    return not alone or not (unwrapped or isinstance(inner, exp.Is))


def _check_words(tree: exp.Expr, sql: str) -> None:
    """Refuses what the parser reads as a form of the list and is written in other words."""
    cast = any(
        c.find(exp.AggFunc) is not None or _holds_total(c)
        for item in tree.expressions
        for c in item.find_all(exp.Cast)
    )
    depth, selected, last = 0, False, None
    tokens = list(_outside_nested(sqlglot.tokenize(sql)))
    for n, token in enumerate(tokens):
        after = tokens[n + 1] if n + 1 < len(tokens) else None
        text, quoted = (
            token.text.upper(),
            token.token_type
            in (
                sqlglot.TokenType.STRING,
                sqlglot.TokenType.IDENTIFIER,
            ),
        )
        if token.token_type == sqlglot.TokenType.L_PAREN:
            depth += 1
        elif token.token_type == sqlglot.TokenType.R_PAREN:
            depth -= 1
        elif quoted or (last is not None and last.token_type == sqlglot.TokenType.DOT):
            pass
        elif text in _OTHER_WORDS:
            _need(
                after is not None
                and after.token_type == sqlglot.TokenType.L_PAREN
                and text != "ALL"
            )
        elif text == "::":
            _need(not cast or last is None or last.token_type != sqlglot.TokenType.R_PAREN)
        elif text == "NULLS":
            _need(depth == 0)
        elif token.token_type == sqlglot.TokenType.SELECT:
            selected |= depth == 0
        elif token.token_type == sqlglot.TokenType.FROM:  # FROM t SELECT a
            _need(selected or depth > 0)
            _need(last is not None and last.token_type != sqlglot.TokenType.L_PAREN)
        last = token


def _outside_nested(tokens: list[Any]) -> Iterator[Any]:
    """The tokens, but for the inside of the nested queries of conditions."""
    sources = (
        sqlglot.TokenType.FROM,
        sqlglot.TokenType.JOIN,
        sqlglot.TokenType.COMMA,
        sqlglot.TokenType.ALIAS,
        sqlglot.TokenType.L_PAREN,
    )
    inside, last = 0, None
    for n, token in enumerate(tokens):
        opens = token.token_type == sqlglot.TokenType.L_PAREN
        if inside:
            inside += opens - (token.token_type == sqlglot.TokenType.R_PAREN)
            if inside:
                continue
        elif opens and last is not None and last.token_type not in sources:
            after = tokens[n + 1].token_type if n + 1 < len(tokens) else None
            inside = int(after in (sqlglot.TokenType.SELECT, sqlglot.TokenType.WITH))
        yield token
        last = token
