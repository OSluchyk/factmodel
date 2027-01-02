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
from dataclasses import dataclass, field
from itertools import count
from typing import Protocol

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from factmodel.equivalence.unmet import Unfollowed, Walk, conjuncts, joined
from factmodel.model.types import Layer, LayerEntity

SAID = "factmodel_said"  # on a table that ``bind`` renamed: what the query names it
IN_A_RULE = "factmodel_rule"  # on a table that stands in the current-row rule of an entity
UNREAD = "factmodel unread"  # the name of a CTE that nothing reads; an id has no space
PLACE = "factmodel_place"  # on a CTE: its place among those of the query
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
# with one of these a SELECT gives the first rows of its order
FIRST_ROWS = ("limit", "offset", "distinct")
# what may stand around a whole query and leaves it the same query
BRACKETS = (exp.Subquery, exp.Paren, exp.Order, exp.Limit, exp.Offset, exp.Fetch)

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


def unread(tree: exp.Expr, layer: Layer) -> dict[int, str]:
    """The CTEs that no table reads and that have a name the layer reads an entity by, as their
    places among the CTEs of ``tree``, each with a name to give it. ``bind`` writes the table of
    the entity under the name of the layer, and the table would then be read as the CTE. The new
    name is one that no entity id can be, and it is not counted on from the old one, so no table
    that gets a name later meets it or gets another one for it. Names are in lower case."""
    names = {item.name for item in layer.entities}
    read = {id(cte_of(table)) for table in tree.find_all(exp.Table)}
    fresh = fresh_names({ident.name for ident in tree.find_all(exp.Identifier)})
    return {
        at: fresh(UNREAD)
        for at, cte in enumerate(tree.find_all(exp.CTE))
        if cte.alias in names and id(cte) not in read
    }


def renamed(tree: exp.Expr, names: dict[int, str]) -> exp.Expr:
    """A copy of ``tree`` with the CTEs at these places under these names."""
    copy = tree.copy()
    for at, cte in enumerate(list(copy.find_all(exp.CTE))):
        cte.meta[PLACE] = at
        if at in names:
            cte.args["alias"].set("this", exp.to_identifier(names[at]))
    return copy


def in_marked(tree: exp.Expr) -> set[int]:
    """The places of the CTEs in the subqueries that ``mark_rules`` took for those of a rule."""
    places = {id(cte): at for at, cte in enumerate(tree.find_all(exp.CTE))}
    selects = [t.find_ancestor(exp.Select) for t in tree.find_all(exp.Table) if IN_A_RULE in t.meta]
    return {places[id(c)] for s in selects if s is not None for c in s.find_all(exp.CTE)}


def bind(
    tree: exp.Expr,
    layer: Layer,
    entity_of: EntityOf,
    said: Callable[[exp.Table], object],
) -> tuple[str, ...]:
    """Name each table of ``tree`` by the role it is read in, in place, and give the entities of
    the tables whose role the query does not say. ``said`` is what the query names a table; it is
    kept on each table that gets another name. A CTE that a table reads, or another table, whose own
    name is that of a role gets another one, so that no table of that name is
    read for the role.
    ``mark_rules`` comes first: a table in a current-row rule reads no role."""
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


def _names_a_cte(part: exp.Expr) -> bool:
    """Whether a table in a condition is a CTE of the query around it, and not of the condition
    itself. No table of a rule is, so such a condition is not known to be the rule, though its
    text is the same. ``bind`` renames no table that ``cte_of`` finds a CTE for, and one it
    renamed may have lost its schema."""
    inside = {id(cte) for cte in part.find_all(exp.CTE)}
    named = (cte_of(table) for table in part.find_all(exp.Table) if SAID not in table.meta)
    return any(cte is not None and id(cte) not in inside for cte in named)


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

    def may_test(
        self, table: exp.Table, fields: set[str], declared: set[str] | None = None
    ) -> bool:
        """Whether a condition may be on one of ``fields`` of a table: on the table itself, or on
        what a derived table or a CTE gives out of it. With ``declared``, the fields of its
        entity, a column that is none of them counts too: nothing is known of it."""
        if self.natural or self.names & fields or table.alias_column_names:
            return True
        return any(
            places is None
            or any(
                field in fields or (declared is not None and field not in declared)
                for place, field in places
                if place == id(table)
            )
            for places in self.tested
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
    asked = _asked(tree, entity_of)
    texts = {id(part): text for part, text in _texts(table, scopes, columns, entity_of)}
    if asked <= set(texts.values()):
        try:
            kept = Walk(scopes, texts, [asked], {alias}).keeps(scope, alias)
        except Unfollowed:
            return UNFOLLOWED
        return KEPT if kept else APPLIED
    if not fields or conditions.may_test(table, fields):
        return OTHERWISE
    return NO_RULE


def _asked(rule: exp.Expr, entity_of: EntityOf) -> frozenset[str]:
    """The texts of the parts of a rule that hold together."""
    return frozenset(_text(part, lambda _: True, entity_of) or "" for part in conjuncts(rule))


def _texts(
    table: exp.Table, scopes: list[Scope], columns: Columns, entity_of: EntityOf
) -> Iterator[tuple[exp.Expr, str]]:
    """The parts of the conditions of a query that are about a table alone, with their texts."""

    def own(at: Scope) -> Callable[[exp.Column], bool]:
        return lambda column: columns.source(at, column.table) is table

    for at in scopes:
        where = at.expression.args.get("where")
        written = [j.args.get("on") for j in at.find_all(exp.Join)]
        for condition in [*written, where.this if where is not None else None]:
            for part in conjuncts(condition) if condition is not None else ():
                if _names_a_cte(part):
                    continue
                text = _text(part, own(at), entity_of)
                if text is not None:
                    yield part, text


def may_be_rules(
    tree: exp.Expr, items: Iterable[LayerEntity], is_table_of: IsTableOf
) -> list[set[int]]:
    """The places of the CTEs in the conditions of a query that may be a part of a current-row
    rule with a CTE: they hold CTEs of the same names. A condition may stand in another one, where
    a CTE of the outer one may hide a table of the inner one. So the first set is of those that
    stand in no other, the next of those that stand in one, and so on."""

    def called(part: exp.Expr) -> tuple[str, ...]:
        return tuple(sorted(cte.alias.lower() for cte in part.find_all(exp.CTE)))

    rules = [rule for item in items if (rule := _rule(item, is_table_of)) is not None]
    names = {called(part) for rule in rules for part in conjuncts(rule)} - {()}
    if not names:
        return []
    conditions = [where.this for where in tree.find_all(exp.Where)]
    conditions += [on for join in tree.find_all(exp.Join) if (on := join.args.get("on"))]
    parts = [part for c in conditions for part in conjuncts(c) if called(part) in names]
    asked = {id(part) for part in parts}
    places = {id(cte): at for at, cte in enumerate(tree.find_all(exp.CTE))}
    found: dict[int, set[int]] = {}
    for part in parts:
        depth, node = 0, part.parent
        while node is not None:
            depth += id(node) in asked
            node = node.parent
        found.setdefault(depth, set()).update(places[id(c)] for c in part.find_all(exp.CTE))
    return [found[depth] for depth in sorted(found)]


@dataclass
class RuleCtes:
    """Finds the CTEs of a query that stand in a current-row rule of a table as the model has it,
    by their places (``PLACE``). Not ``whole``: in a part of the rule, where the rest of it may not
    be there."""

    whole: bool
    places: set[int] = field(default_factory=set)

    def find(
        self,
        items: Iterable[LayerEntity],
        scopes: list[Scope],
        columns: Columns,
        entity_of: EntityOf,
        is_table_of: IsTableOf,
    ) -> None:
        for item in items:
            rule = _rule(item, is_table_of)
            if rule is None:
                continue
            asked = _asked(rule, entity_of)
            for table in (t for scope in scopes for t in joined(scope).values()):
                if not (
                    isinstance(table, exp.Table) and table.name == item.name and _in_role(table)
                ):
                    continue
                parts = list(_texts(table, scopes, columns, entity_of))
                if self.whole and not asked <= {text for _, text in parts}:
                    continue
                ctes = [c for part, text in parts if text in asked for c in part.find_all(exp.CTE)]
                self.places |= {cte.meta[PLACE] for cte in ctes if PLACE in cte.meta}


def _decides(column: exp.Column) -> bool:
    """Whether a column can decide which rows its query reads or what it makes of them. One that
    a derived table or a CTE only gives out does not: the query that reads it there says."""
    node: exp.Expr = column
    while (parent := node.parent) is not None:
        if isinstance(parent, DECIDING):
            return True
        if isinstance(parent, exp.Order) and _takes_first_rows(parent.parent):
            return True
        if isinstance(parent, exp.CTE):
            return False
        if isinstance(parent, exp.Subquery) and isinstance(parent.parent, exp.From | exp.Join):
            return False
        node = parent
    return False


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


def _under_exists(select: exp.Expr) -> bool:
    """Whether a SELECT is itself the query of an ``EXISTS``, in brackets or not. The brackets may
    have an order or a limit of their own. ``EXISTS(array, x -> ...)`` asks no query."""
    node = select
    while node.arg_key == "this" and isinstance(node.parent, BRACKETS):
        node = node.parent
    asks = node.parent
    return isinstance(asks, exp.Exists) and node.arg_key == "this" and not asks.expression


def _ordered_by_name(scope: Scope) -> list[exp.Column]:
    """The columns behind the names by which a SELECT orders what it gives out, where it takes the
    first rows of that order. ``Scope.columns`` leaves such a name out: it is no field. A column
    that carries its table in the query as the trace reads it is that field, not an item. Directly
    under an ``EXISTS`` it still counts for both."""
    select = scope.expression
    order = select.args.get("order")
    if not isinstance(select, exp.Select) or order is None or not _takes_first_rows(select):
        return []
    in_exists = _under_exists(select)
    names = {column.name for column in order.find_all(exp.Column) if in_exists or not column.table}
    return [
        column
        for projection in select.selects
        if projection.alias_or_name in names
        for column in projection.find_all(exp.Column)
    ]
