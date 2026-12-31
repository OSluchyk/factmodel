"""How a query reads an entity that the layer reads in roles (D-063, items 9 and 10), or by its
current-row rule with no role (D-075).

``bind`` writes each table of such an entity under the name of its role, so the trace reads a role
as an entity of its own. A role is the alias of its table. Where the layer reads an entity in one
way only, its table is read that way under any alias. A table under an alias that names none of
several roles does not say which rows it means, and is left as it is.

``rules`` asks of each table in a role that is read by the current-row rule whether the query
applies the rule to it. A rule written as the model has it is followed through the query like the
join of a picked entity (``unmet``): it counts only where a row it leaves out can not reach the
answer. A query that tests no field of the rule does not apply it. Any other form is not judged.

An entity with no role that is read by its rule is asked the same: ``named_by_id`` gives it the
role of its own id, under which every table of it is read.

``Conditions`` holds what the conditions of a query read. It says for a table in a role whether one
may be on a field of its rule, and for one whose rows a join picks whether the query may pick them
in some form (D-068).
"""

from collections.abc import Callable, Iterable, Iterator
from itertools import count
from typing import Protocol

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from factmodel.equivalence.unmet import Unfollowed, Walk, conjuncts, joined
from factmodel.model.types import Layer, LayerEntity

SAID = "factmodel_said"  # on a table that ``bind`` renamed: what the query names it
IN_A_RULE = "factmodel_rule"  # on a table that stands in the current-row rule of an entity
ROW = "row_of_the_role"  # stands for the table a rule is about, in the text of a condition
# a column under one of these can decide which rows a query reads or what it makes of them
DECIDING = (
    *(exp.Where, exp.Join, exp.Having, exp.Qualify, exp.Filter, exp.Window),
    *(exp.Predicate, exp.Connector, exp.Not, exp.Case, exp.If, exp.Nullif),
    *(exp.ArgMax, exp.ArgMin, exp.Intersect, exp.Except),
)
# these work out one value of what they hold. With conditions beside each other (AND), or a value
# where a condition holds (CASE, FILTER), each part still says its own
COMPUTING = (
    *(exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Neg, exp.Paren, exp.Cast, exp.Round, exp.Coalesce),
    *(exp.DateDiff, exp.DatetimeDiff, exp.TimestampDiff, exp.Concat, exp.DPipe, exp.AggFunc),
    *(exp.And, exp.If, exp.Filter, exp.Tuple, exp.Distinct, exp.Alias),
)
# in these the parts say nothing together, and what holds them is asked next
PASSING = (
    *(exp.Subquery, exp.Union, exp.Window, exp.Ordered),
    *(exp.Rollup, exp.Cube, exp.GroupingSets),
)
# out of these a value goes no further, or only by the name of a column
ENDING = (exp.Select, exp.CTE, exp.From, exp.Join, exp.Lateral, exp.Group, exp.Exists)
# the parts of a query that may name what it gives out, by its name or its place
ORDERS = ("order", "sort", "cluster", "distribute", "limit")
STAR = "factmodel_star"  # on a SELECT: the place of a * in its list, where an order goes by it
# with one of these a SELECT gives the first rows of its order
FIRST_ROWS = ("limit", "offset", "distinct")

# what a query does with the current-row rule of a role
APPLIED = ""
NO_RULE = "it is read, and no condition is on a field of its current-row rule"
OTHERWISE = "it is read, and its current-row rule is not applied to the table as the model has it"
KEPT = "it is read, and the query keeps rows that its current-row rule leaves out"
UNFOLLOWED = (
    "it is read, and the trace cannot tell whether the query keeps rows its rule leaves out"
)
HIDDEN = "it is named in a part of the reference the trace does not follow"
IN_DOUBT = (
    "a table that may be another one is read, and no condition is on a field of the current-row "
    "rule"
)
UNREAD_RULE = "it is read, and the trace cannot read its current-row rule"

EntityOf = Callable[[exp.Table], str | None]
IsTableOf = Callable[[exp.Table, str], bool]  # whether a table of that name is that of an entity


# the tables, by ``id``, and their fields a column takes its value from; None when not known
Places = frozenset[tuple[int, str]] | None


class Columns(Protocol):
    """What the trace knows of the columns of a query."""

    def source(self, scope: Scope, name: str) -> object | None:
        """The table, or the query, that a name stands for in a SELECT."""

    def places(self, scope: Scope, column: exp.Column) -> Places:
        """Where a column takes its value from."""

    def owner(self, scope: Scope, col: exp.Column) -> Scope:
        """The SELECT a column stands in."""


def named_by_id(layer: Layer, items: Iterable[LayerEntity]) -> Layer:
    """The layer with the id of its entity as the role of each of ``items``, which have none: any
    table of the entity is then in that role, whatever its alias. Its entities alone are kept."""
    names = {item.entity for item in items}
    entities = [
        item.model_copy(update={"role": item.entity}) if item.entity in names else item
        for item in layer.entities
    ]
    left_out = {"joins": None, "concepts": None, "measures": None}
    return layer.model_copy(update={"entities": entities, **left_out})


def bind(
    tree: exp.Expr,
    layer: Layer,
    entity_of: EntityOf,
    said: Callable[[exp.Table], object],
) -> tuple[str, ...]:
    """Name each table of ``tree`` by the role it is read in, in place, and give the entities of
    the tables whose role the query does not say. ``said`` is what the query names a table; it is
    kept on each table that gets another name. A CTE or another table whose own name is that of a
    role gets another one, so that the name stands for the role alone. ``mark_rules`` comes first:
    a table in a current-row rule reads no role."""
    items: dict[str, list[LayerEntity]] = {}
    for item in layer.entities:
        items.setdefault(item.entity, []).append(item)
    in_roles = {item.entity for item in layer.entities if item.role}
    taken = {item.name for item in layer.entities}
    fresh = fresh_names({ident.name for ident in tree.find_all(exp.Identifier)} | taken)
    renamed: dict[int, str] = {}  # a CTE -> its name
    unnamed = set()
    for table in list(tree.find_all(exp.Table)):
        alias = table.alias_or_name
        cte = cte_of(table)
        if cte is not None:
            if cte.alias in taken and id(cte) not in renamed:
                renamed[id(cte)] = fresh(cte.alias)
            if id(cte) in renamed:
                _rename(table, renamed[id(cte)], alias)
            continue
        entity = entity_of(table)
        listed = items.get(entity or "", [])
        role = None
        if not (ruled := IN_A_RULE in table.meta):
            role = next((item for item in listed if item.name == alias), None)
            if role is None and len(listed) == 1:
                role = listed[0]
        if role is not None and role.role is None and table.name == role.entity:
            continue  # the item is read by the entity id, as the table is
        name = role.name if role is not None else entity
        if role is None and not ruled:
            if entity in in_roles:
                unnamed.add(entity or "")
                continue
            if table.name not in taken:
                continue
            if entity is None or entity in taken:
                name = fresh(table.name)
        table.meta[SAID] = said(table)
        _rename(table, name or "", alias)
    for cte in tree.find_all(exp.CTE):
        if id(cte) in renamed:
            cte.args["alias"].set("this", exp.to_identifier(renamed[id(cte)]))
    return tuple(sorted(unnamed))


def fresh_names(used: set[str]) -> Callable[[str], str]:
    """A name no other table or CTE of the query has, for each call."""

    def name(base: str) -> str:
        found = next(n for i in count(1) if (n := f"{base}_{i}") not in used)
        used.add(found)
        return found

    return name


def _rename(table: exp.Table, name: str, alias: str) -> None:
    """The table under another name, and its columns under the one the query gives them."""
    if not table.alias:
        table.set("alias", exp.TableAlias(this=exp.to_identifier(alias)))
    table.set("this", exp.to_identifier(name))
    table.set("db", None)
    table.set("catalog", None)


def _with(node: exp.Expr) -> exp.With | None:
    found = node.args.get("with_") or node.args.get("with")
    return found if isinstance(found, exp.With) else None


def cte_of(table: exp.Table) -> exp.CTE | None:
    """The CTE a table names, or None: the nearest of that name in a query around it, and in a
    WITH only one written before it, or the one it stands in where the WITH is recursive."""
    if table.args.get("db") is not None:
        return None
    node: exp.Expr = table
    while (parent := node.parent) is not None:
        seen: list[exp.CTE] = []
        if isinstance(parent, exp.With):
            at = next(i for i, cte in enumerate(parent.expressions) if cte is node)
            seen = parent.expressions[: at + 1 if parent.args.get("recursive") else at]
        elif (around := _with(parent)) is not None and around is not node:
            seen = around.expressions
        for cte in seen:
            if cte.alias == table.name:
                return cte
        node = parent
    return None


def mark_rules(
    tree: exp.Expr,
    layer: Layer,
    entity_of: EntityOf,
    is_table_of: IsTableOf,
    read_as: EntityOf,
) -> None:
    """Mark each table that stands in a subquery that a current-row rule of the layer holds, as in
    ``day = (SELECT MAX(day) FROM person)``, where the layer reads its entity in a role or by a
    join that picks the rows. It is part of the rule, and is not read as the layer reads the
    entity. ``read_as`` names a table in the text of a rule. The same subquery at another place,
    as a value or beside another field, is a question of its own."""
    entities = {item.entity for item in layer.entities if item.role or item.picked_by_join}
    rules = [
        (_tested_by(inner), _text(inner, lambda _: True, read_as))
        for item in layer.entities
        if (rule := _rule(item, is_table_of)) is not None
        for inner in rule.find_all(exp.Select)
    ]
    asked: list[tuple[exp.Table, exp.Select]] = []
    for table in tree.find_all(exp.Table) if rules else ():
        select = table.find_ancestor(exp.Select)
        if select is not None and _test(select) is not None and entity_of(table) in entities:
            asked.append((table, select))
    if not asked:
        return
    names = {table.alias_or_name.lower() for table in tree.find_all(exp.Table)}
    names |= {alias.name.lower() for alias in tree.find_all(exp.TableAlias)}
    copy = _by_column(tree.copy(), lambda named: named.name.lower() in names)
    pairs = zip(tree.find_all(exp.Select), copy.find_all(exp.Select), strict=True)
    written = {id(select): other for select, other in pairs}
    for table, select in asked:
        other = written[id(select)]
        fields, text = _tested_by(other), _text(other, lambda _: True, read_as)
        if any(fields & tested and text == held for tested, held in rules):
            table.meta[IN_A_RULE] = True


def _tested_by(select: exp.Select) -> frozenset[str]:
    """The fields of the queries around a subquery that the comparison it stands in reads."""
    test = _test(select)
    if test is None:
        return frozenset()
    return frozenset(c.name.lower() for c in test.find_all(exp.Column) if not _inner(c, test))


def _test(select: exp.Select) -> exp.Expr | None:
    """The comparison a subquery stands in, if any."""
    found = select.find_ancestor(exp.Predicate, exp.Select)
    return None if isinstance(found, exp.Select) else found


def _rule(item: LayerEntity, is_table_of: IsTableOf) -> exp.Expr | None:
    """The current-row rule of an item; None when it has none or does not parse."""
    try:
        tree = sqlglot.parse_one(item.current_row_rule or "")
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return None
    return _by_column(tree, lambda table: is_table_of(table, item.entity))


def _by_column(tree: exp.Expr, outer: Callable[[exp.Table], bool]) -> exp.Expr:
    """``tree`` with each nested field written as the trace writes the fields of a query: the
    column that holds it, of its table, and the path below. ``person.meta.valid_to`` parses as a
    column of the table ``person.meta``, and ``meta.valid_to`` as one of a table ``meta``. A name
    that is no table of a query around the column, and not one ``outer`` knows, is a column."""
    for column in list(tree.find_all(exp.Column)):
        parts = [part.name for part in column.parts]
        around = {n for select in selects_around(column) for n in _tables(select)}
        table, path = "", parts
        for size in range(1, len(parts)):
            named = exp.table_(parts[size - 1], db=".".join(parts[: size - 1]) or None)
            if named.name.lower() in around or outer(named):
                table, path = named.name, parts[size:]
                break
        written: exp.Expr = exp.column(path[0], table=table or None)
        for name in path[1:]:
            written = exp.Dot(this=written, expression=exp.to_identifier(name))
        if column is tree:
            return written
        column.replace(written)
    return tree


def _path(column: exp.Column) -> Iterator[str]:
    """The names of a field: its column, and those below it. Under an alias that is the name of
    the column, ``meta.valid_to`` in a query is a column of the table."""
    node: exp.Expr = column
    yield column.name.lower()
    while isinstance(node.parent, exp.Dot):
        node = node.parent
        yield node.expression.name.lower()


def selects_around(node: exp.Expr) -> Iterator[exp.Select]:
    select = node.find_ancestor(exp.Select)
    while select is not None:
        yield select
        select = select.find_ancestor(exp.Select)


def _tables(select: exp.Select) -> set[str]:
    """The names of the tables that stand in FROM and JOIN of a SELECT."""
    source = select.args.get("from_") or select.args.get("from")
    tables = [source.this] if source is not None else []
    tables += [join.this for join in select.args.get("joins") or []]
    return {t.alias_or_name.lower() for t in tables}


def _inner(column: exp.Column, top: exp.Expr) -> bool:
    """Whether a column is one of a query inside ``top``: a table of that query has its name, or
    it has no table and stands in one."""
    node: exp.Expr | None = column
    while node is not None:
        if isinstance(node, exp.Select) and (
            not column.table or column.table.lower() in _tables(node)
        ):
            return True
        if node is top:
            return False
        node = node.parent
    return False


def _text(part: exp.Expr, own: Callable[[exp.Column], bool], entity_of: EntityOf) -> str | None:
    """A condition in one spelling, or None when it reads a table that is not the one it is about.
    The columns ``own`` says yes to are those of that table. A query inside keeps its columns with
    no table, its tables under their entity ids and its results with no name."""
    copy = part.copy()
    pairs = zip(part.find_all(exp.Column), list(copy.find_all(exp.Column)), strict=True)
    for column, written in pairs:
        if _inner(column, part):
            written.set("table", None)
        elif own(column):
            written.set("table", exp.to_identifier(ROW))
        else:
            return None
    for table in list(copy.find_all(exp.Table)):
        table.replace(exp.table_(entity_of(table) or table.name))
    for select in copy.find_all(exp.Select):
        select.set("expressions", [e.unalias() for e in select.expressions])
    return spelled(copy)


def spelled(node: exp.Expr) -> str:
    """The text of a condition in lower case, with the sides of = and <> in one order."""

    def sort_sides(n: exp.Expr) -> exp.Expr:
        if isinstance(n, exp.EQ | exp.NEQ):
            left, right = sorted((n.this, n.expression), key=lambda s: s.sql())
            return n.__class__(this=left, expression=right)
        return n

    for ident in node.find_all(exp.Identifier):
        ident.set("this", ident.name.lower())
        ident.set("quoted", False)
    while isinstance(node, exp.Paren):
        node = node.this
    return node.transform(sort_sides).sql()


class Conditions:
    """What the conditions of a query read, worked out once for all its tables. ``every`` holds the
    SELECTs of the query, and ``scopes`` those it reads."""

    def __init__(
        self, query: exp.Expr, every: list[Scope], scopes: list[Scope], columns: Columns
    ) -> None:
        followed = {id(column) for at in every for column in at.columns}
        # the fields a join compares by their name alone, by a USING the trace could not write
        # out, and those of a condition in a part the trace does not follow: of any table
        self.names = {
            ident.name
            for join in query.find_all(exp.Join)
            for ident in join.args.get("using") or []
        }
        self.names |= {
            column.name
            for column in query.find_all(exp.Column)
            if id(column) not in followed and _decides(column)
        }
        self.natural = any(
            (join.args.get("method") or "").upper() == "NATURAL"
            for join in query.find_all(exp.Join)
        )
        self.places: dict[int, Places] = {}
        self.read = [column for at in scopes for column in at.columns]
        self.tested: list[Places] = []
        self.first: set[int] = set()  # the columns by whose value a SELECT takes its first rows
        for at in scopes:
            self.places |= {id(column): columns.places(at, column) for column in at.columns}
            self.tested += [self.places[id(column)] for column in at.columns if _decides(column)]
            ordered = _ordered_by_name(at)
            self.tested += [columns.places(at, column) for column in ordered]
            self.first |= {id(column) for column in ordered}
        # what the query of an EXISTS only gives out, and the orders of the queries it comes from
        self.ordered: list[tuple[Places, set[Places]]] = []
        orders = _Orders(columns)
        for at in scopes:
            for column in at.columns:
                if _end(column) is False:
                    source = columns.source(at, column.table) if column.table else at
                    if isinstance(source, Scope) and (found := orders.below(source)):
                        self.ordered.append((self.places[id(column)], found))

    def may_test(
        self, table: exp.Table, fields: set[str], declared: set[str] | None = None
    ) -> bool:
        """Whether a condition may be on one of ``fields`` of a table: on the table itself, or on
        what a derived table or a CTE gives out of it. With ``declared``, the fields of its
        entity, a column that is none of them counts too: nothing is known of it."""
        if self.natural or self.names & fields or table.alias_column_names:
            return True

        def is_one(places: Places) -> bool:
            return places is None or any(
                field in fields or (declared is not None and field not in declared)
                for place, field in places
                if place == id(table)
            )

        return any(map(is_one, self.tested)) or any(
            is_one(given) and any(map(is_one, orders)) for given, orders in self.ordered
        )

    def may_pick(
        self, table: exp.Table, fields: set[str], same: set[str], declared: set[str]
    ) -> bool:
        """Whether the query may pick the rows of a table in some form. A condition may be on one
        of ``fields``, or on a column that is none of the ``declared`` ones. Or another field
        meets a column of another table, where the two may choose a row together: only a field
        that names the thing (``same``) picks none of its rows by that."""
        if self.may_test(table, fields, declared) or self.names & (declared - same):
            return True

        def of_another(column: exp.Column) -> bool:
            places = self.places.get(id(column))
            return places is None or any(place != id(table) for place, _ in places)

        for column in self.read:
            places = self.places[id(column)] or ()
            own = {field for place, field in places if place == id(table)} - same
            if own and _meets(column, of_another, bool(own & fields), id(column) in self.first):
                return True
        return False


def rules(
    items: Iterable[LayerEntity],
    scopes: list[Scope],
    conditions: Conditions,
    columns: Columns,
    entity_of: EntityOf,
    is_table_of: IsTableOf,
    in_doubt: Callable[[exp.Table], bool],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """'<role>: <why>' for each role of ``items`` that has a current-row rule and that the query
    reads without it, and for each of which that cannot be told. Every table of the role in the
    query is judged on its own: one that reads the rows of the rule vouches for no other.
    ``scopes`` holds the SELECTs the query reads. A table ``in_doubt`` may be that of no item, so
    it is not known to miss the rule."""
    missing, unverified = [], []
    for item in items:
        found = set()
        for scope in scopes:
            for alias, table in joined(scope).items():
                if not (
                    isinstance(table, exp.Table) and table.name == item.name and _in_role(table)
                ):
                    continue
                why = _applied(
                    *(item, scope, alias, table, scopes, conditions, columns),
                    *(entity_of, is_table_of),
                )
                found.add(IN_DOUBT if why == NO_RULE and in_doubt(table) else why)
        if NO_RULE in found:
            missing.append(f"{item.name}: {NO_RULE}")
        else:
            unverified += [f"{item.name}: {why}" for why in sorted(found - {APPLIED})]
    return tuple(sorted(missing)), tuple(sorted(unverified))


def _in_role(table: exp.Table) -> bool:
    return SAID in table.meta and IN_A_RULE not in table.meta


def _applied(
    item: LayerEntity,
    scope: Scope,
    alias: str,
    table: exp.Table,
    scopes: list[Scope],
    conditions: Conditions,
    columns: Columns,
    entity_of: EntityOf,
    is_table_of: IsTableOf,
) -> str:
    """What the query does with the current-row rule of a role, for one table that is read in it."""
    tree = _rule(item, is_table_of)
    if tree is None:
        return UNREAD_RULE
    fields = {f for c in tree.find_all(exp.Column) if not _inner(c, tree) for f in _path(c)}
    asked = frozenset(_text(part, lambda _: True, entity_of) or "" for part in conjuncts(tree))

    def own(at: Scope) -> Callable[[exp.Column], bool]:
        return lambda column: columns.source(at, column.table) is table

    texts: dict[int, str] = {}
    for at in scopes:
        where = at.expression.args.get("where")
        written = [j.args.get("on") for j in at.find_all(exp.Join)]
        for condition in [*written, where.this if where is not None else None]:
            for part in conjuncts(condition) if condition is not None else ():
                text = _text(part, own(at), entity_of)
                if text is not None:
                    texts[id(part)] = text
    if asked <= set(texts.values()):
        try:
            kept = Walk(scopes, texts, [asked], {alias}).keeps(scope, alias)
        except Unfollowed:
            return UNFOLLOWED
        return KEPT if kept else APPLIED
    if not fields or conditions.may_test(table, fields):
        return OTHERWISE
    return NO_RULE


def _decides(column: exp.Column) -> bool:
    """Whether a column can decide which rows its query reads or what it makes of them. One that
    a derived table or a CTE only gives out does not: the query that reads it there says. Nor does
    one that an EXISTS leaves unread."""
    return _end(column) is True


def value_columns(projection: exp.Expr) -> Iterator[exp.Column]:
    """The columns a projection takes its value from. An EXISTS inside it is true or false by the
    rows of its query, so what that query only gives out or groups by is none of them. An EXISTS
    around the projection says nothing of its value."""
    for column in projection.find_all(exp.Column):
        if _end(column, projection) is not False:
            yield column


def _end(column: exp.Column, top: exp.Expr | None = None) -> bool | None:
    """What becomes of a column inside ``top``, or in the whole query: True where it can decide,
    False where an EXISTS leaves it unread, and None where it is given out."""
    node: exp.Expr = column
    given_out = None  # whether each SELECT up to here holds the column in its list or GROUP BY
    listed: tuple[exp.Select, exp.Expr] | None = None  # the last SELECT, and its projection
    while node is not top and (parent := node.parent) is not None:
        if isinstance(parent, exp.Select):
            listed = (parent, node) if node.arg_key == "expressions" else None
            given_out = given_out is not False and node.arg_key in ("expressions", "group")
        if given_out and listed is not None and _orders_by(parent, *listed):
            given_out = False
        if given_out and isinstance(parent, exp.Exists) and parent.expression is None:
            return False  # with an expression it is the function that tests each value of a list
        if isinstance(parent, DECIDING):
            return True
        if isinstance(parent, exp.Order) and _takes_first_rows(parent.parent):
            return True
        if isinstance(parent, exp.CTE):
            return None
        if isinstance(parent, exp.Subquery) and isinstance(parent.parent, exp.From | exp.Join):
            return None
        node = parent
    return None


def _orders_by(query: exp.Expr, select: exp.Select, projection: exp.Expr) -> bool:
    """Whether an order of a query refers to what a projection of ``select`` gives out."""
    return any(projection is other for other in _ordered_projections(query, select))


class _Orders:
    """What the orders of the queries below a query read, each query worked out once."""

    def __init__(self, columns: Columns) -> None:
        self.columns = columns
        self.own: dict[int, set[Places]] = {}

    def below(self, scope: Scope) -> set[Places]:
        """What a query and each derived table, CTE and subquery in it order their rows by."""
        found: set[Places] = set()
        todo, seen = [scope], {id(scope)}
        while todo:
            at = todo.pop()
            if id(at) not in self.own:
                self.own[id(at)] = self._of(at)
            found |= self.own[id(at)]
            sources = [s for _, s in at.selected_sources.values() if isinstance(s, Scope)]
            for other in (*sources, *at.set_operation_scopes, *at.subquery_scopes):
                if id(other) not in seen:
                    seen.add(id(other))
                    todo.append(other)
        return found

    def _of(self, scope: Scope) -> set[Places]:
        select = scope.expression
        if not isinstance(select, exp.Select):
            return set()  # a UNION: its sides ask for its order
        found: set[Places] = set()
        for query in _levels(select):
            named = [c for term in _order_terms(query) for c in term.find_all(exp.Column)]
            read = [c for c in named if c.table]
            given = {projection.alias_or_name for projection in select.expressions}
            if query is select and any(not c.table and c.name not in given for c in named):
                found.add(None)  # a field, and the trace could not tell of which table
            for projection in _ordered_projections(query, select):
                read += value_columns(projection)
                if _is_star(projection):
                    found.add(None)
            found |= {self.columns.places(self.columns.owner(scope, c), c) for c in read}
        return found


def _order_terms(query: exp.Expr) -> list[exp.Expr]:
    """What a query orders, divides or keeps its rows by: its ORDER BY, DISTINCT ON and the like."""
    found = [query.args.get(key) for key in ORDERS]
    distinct = query.args.get("distinct")
    found.append(distinct.args.get("on") if isinstance(distinct, exp.Distinct) else None)
    return [term for node in found if isinstance(node, exp.Expr) for term in node.expressions]


def _ordered_projections(query: exp.Expr, select: exp.Select) -> list[exp.Expr]:
    """The projections of ``select`` that an order of ``query`` refers to, by name or by place.
    ``query`` is that SELECT, or a UNION or brackets around it: there a name is that of the first
    SELECT, and stands for its place in each other. What place a field has behind a ``*`` is not
    known, as the model may list the fields in another order than the table."""
    first = query
    while not isinstance(first, exp.Select) and isinstance(first.this, exp.Expr):
        first = first.this
    given = first.expressions if isinstance(first, exp.Select) else []
    star = select.meta.get(STAR, len(select.expressions))
    places = _places_of(query)
    names = {
        c.name for term in _order_terms(query) for c in term.find_all(exp.Column) if not c.table
    }
    return [
        projection
        for at, projection in enumerate(select.expressions)
        if at in places
        or at >= star
        or "all" in names
        or projection.alias_or_name in names
        or (at < len(given) and given[at].alias_or_name in names)
    ]


def mark_stars(tree: exp.Expr) -> None:
    """Keep on a SELECT the place of the first ``*`` in its list where an order names a place there
    or after it. It comes before the ``*`` and the place are written out as fields and names."""
    for select in tree.find_all(exp.Select):
        star = next((at for at, given in enumerate(select.expressions) if _is_star(given)), None)
        if star is not None and any(
            place >= star for query in _levels(select) for place in _places_of(query)
        ):
            select.meta[STAR] = star


def _is_star(projection: exp.Expr) -> bool:
    """Whether a projection is a ``*``, and not a subquery that has one."""
    return projection.is_star and not isinstance(projection, exp.Query)


def _levels(select: exp.Select) -> Iterator[exp.Expr]:
    """A SELECT, and each UNION and pair of brackets around it that gives out its rows."""
    query: exp.Expr = select
    yield query
    while isinstance(query.parent, exp.SetOperation | exp.Subquery):
        query = query.parent
        yield query


def _places_of(query: exp.Expr) -> set[int]:
    """The places in its list, from 0, by which a query orders its rows."""
    found = set()
    for term in _order_terms(query):
        while isinstance(term, exp.Ordered | exp.Paren | exp.Collate):
            term = term.this
        if isinstance(term, exp.Literal) and term.is_int:
            found.add(int(term.name) - 1)
    return found


def _meets(
    column: exp.Column, of_another: Callable[[exp.Column], bool], picks: bool, first: bool
) -> bool:
    """Whether a column and one of another table may choose rows together: the smallest expression
    that holds both, or one around it, does more than work out a value (``COMPUTING``). For a
    field that ``picks`` the value is enough, as in ``SIGN(visit.day - person.valid_from)``.
    ``first`` says that the query takes the first rows by the value the column stands in."""
    node: exp.Expr = column
    met: exp.Expr | None = column if of_another(column) else None
    while (parent := node.parent) is not None:
        if met is not None and picks:
            return True
        if isinstance(parent, exp.Where | exp.Having | exp.Qualify) or (
            isinstance(parent, exp.Join) and node.arg_key == "on"
        ):
            # AND only puts one condition beside another
            return met is not None and not isinstance(met, exp.And)
        if isinstance(parent, exp.From | exp.Join | exp.Lateral) and not isinstance(
            node, exp.Subquery
        ):
            return True  # into a table function, which the trace does not follow
        if isinstance(parent, exp.Select) and node.arg_key == "expressions":
            if met is not None and first:
                return True
        elif isinstance(parent, ENDING):
            return False
        elif isinstance(parent, exp.Order):
            if met is not None and _takes_first_rows(parent.parent):
                return True
        elif not isinstance(parent, PASSING):
            if met is None and any(
                of_another(other)
                for beside in parent.iter_expressions()
                if beside is not node
                for other in beside.find_all(exp.Column)
            ):
                met = parent
            if met is not None and not _computes(parent):
                return True
        node = parent
    return False


def _computes(node: exp.Expr) -> bool:
    """Whether an expression only works out a value, and chooses nothing by what it holds."""
    if isinstance(node, exp.Max | exp.Min):
        return not node.expressions  # of several arguments it takes one
    if isinstance(node, exp.Case):
        return node.this is None  # else it compares that value with each WHEN
    return isinstance(node, COMPUTING) and not isinstance(node, exp.ArgMax | exp.ArgMin)


def _takes_first_rows(ordered: exp.Expr | None) -> bool:
    """Whether an order may decide which rows are read: not that of the whole answer."""
    if ordered is None or ordered.parent is not None:
        return True
    return any(map(ordered.args.get, FIRST_ROWS))


def _ordered_by_name(scope: Scope) -> list[exp.Column]:
    """The columns behind the names by which a SELECT orders what it gives out, where it takes the
    first rows of that order. ``Scope.columns`` leaves such a name out: it is no field."""
    select = scope.expression
    order = select.args.get("order")
    if not isinstance(select, exp.Select) or order is None or not _takes_first_rows(select):
        return []
    names = {column.name for column in order.find_all(exp.Column)}
    return [
        column
        for projection in select.selects
        if projection.alias_or_name in names
        for column in value_columns(projection)
    ]
