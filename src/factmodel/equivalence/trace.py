"""What one query uses of a layer: entities, fields, joins, concepts and measures.

The trace reads SQL text only, in the neutral dialect that names tables by entity id. Where the
layer reads an entity in roles (D-053), each role is an entity here, and the alias of a table says
which (``by_role``). Columns
are qualified with the model's entity fields as the schema; a column of a derived table or a
CTE is followed to the base columns of the projection it names. A column that cannot be
attributed is counted in ``unresolved``, never guessed. The trace holds model identifiers
only: no literal, no SQL text.

Only what the query reads counts: a CTE or derived table that no read query names, and the
tables inside it, are not used.

Joins come in two classes. ``as_declared``: the relationship's own condition, written between
the two base tables. ``otherwise`` (weak): both entities occur, but not joined by that
condition, for example through a derived table, or in two unrelated subqueries. A join whose
relationship is a target set or whose condition the trace cannot read is not evaluated.
Concepts are evaluated in the ``field`` form, and in the ``predicate`` form as written (an
equivalent condition written otherwise is not found); every other form is not evaluated. The
measure match is weak: every field of the expression occurs and, when the measure aggregates,
its function occurs.
"""

import contextlib
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from factmodel.core import derived, fan_out, roles
from factmodel.equivalence import by_role, constants, in_full
from factmodel.equivalence.by_role import spelled
from factmodel.equivalence.flat import CannotTell, Condition, Flat, tests
from factmodel.equivalence.unmet import Unfollowed, Walk, conjuncts, joined
from factmodel.model import joins as join_text
from factmodel.model.loader import Model
from factmodel.model.types import Concept, Entity, Layer, LayerEntity, Measure

EVALUATED_FORMS = ("field", "predicate")
CONCEPT_FORMS = ("field", "predicate", "distinct", "values_table")
# the aggregate function a measure_aggregation value names (vocabulary block
# measure_aggregation); every value is here or in NOT_CHECKED, which a test keeps true
NOT_CHECKED = ("none",)
AGGREGATES: dict[str, tuple[type[exp.Expr], bool]] = {
    "sum": (exp.Sum, False),
    "count": (exp.Count, False),
    "count_distinct": (exp.Count, True),
    "avg": (exp.Avg, False),
    "min": (exp.Min, False),
    "max": (exp.Max, False),
}

Column = tuple[str, str]  # (entity id, field name) as the model spells them


@dataclass(frozen=True)
class Trace:
    parsed: bool
    entities: tuple[str, ...] = ()
    fields: tuple[str, ...] = ()
    joins_as_declared: tuple[str, ...] = ()
    joins_otherwise: tuple[str, ...] = ()
    concepts: tuple[str, ...] = ()
    concepts_not_evaluated: tuple[str, ...] = ()
    measures_weak: tuple[str, ...] = ()
    # '<measure> over <join>, ...': a measure aggregated where a join repeats its grain (D-029)
    repeated: tuple[str, ...] = ()
    # '<join>: <why>': an inner join to an entity the query reads no field of, where the model
    # does not show that the join keeps every row (D-034)
    dropped: tuple[str, ...] = ()
    # '<join>: <why>': an entity whose rows this join picks is read, and the entity the join
    # comes from is not (D-062), or no condition is on a field by which the join picks (D-068)
    unpicked: tuple[str, ...] = ()
    # '<join>: <why>': the trace cannot tell whether such an entity is read through its join, or
    # the query keeps rows of it that the join leaves out (D-066)
    unverified: tuple[str, ...] = ()
    # '<entity>: <why>': a table of an entity the layer reads in several roles is read under a
    # name that is none of them (D-063, item 9)
    no_role: tuple[str, ...] = ()
    # '<role>: <why>': a role is read without the current-row rule that picks its rows (D-063,
    # item 10), and the trace cannot tell whether it is
    no_rule: tuple[str, ...] = ()
    rule_unverified: tuple[str, ...] = ()
    # '<entity>: <why>': the same of an entity the layer lists once, with no role, and reads by
    # its current-row rule (D-075)
    entity_no_rule: tuple[str, ...] = ()
    entity_rule_unverified: tuple[str, ...] = ()
    outside_layer: tuple[str, ...] = ()
    unknown_tables: int = 0
    unresolved: int = 0

    @property
    def joins(self) -> tuple[str, ...]:
        return tuple(sorted({*self.joins_as_declared, *self.joins_otherwise}))

    def as_dict(self) -> dict[str, Any]:
        return {
            "parsed": self.parsed,
            "entities": list(self.entities),
            "fields": list(self.fields),
            "joins": {
                "as_declared": list(self.joins_as_declared),
                "otherwise": list(self.joins_otherwise),
            },
            "concepts": list(self.concepts),
            "concepts_not_evaluated": list(self.concepts_not_evaluated),
            "measures_weak": list(self.measures_weak),
            "outside_layer": list(self.outside_layer),
            "unknown_tables": self.unknown_tables,
            "unresolved": self.unresolved,
        }


def concept_form(concept: Concept) -> str:
    """The form of a concept; ``unknown`` for a form the trace does not know (not evaluated)."""
    return next((f for f in CONCEPT_FORMS if getattr(concept, f, None) is not None), "unknown")


def join_form(ref: str, model: Model) -> str:
    """``condition`` when the trace can evaluate the join; otherwise why it cannot:
    ``target_set``, ``no_join`` (an unresolved relationship), ``unreadable`` or ``missing``."""
    source_id, _, key = ref.partition(".")
    owner = model.entities.get(source_id)
    rel = next((r for r in owner.relationships if r.key == key), None) if owner else None
    if rel is None:
        return "missing"
    if rel.join is None:
        return "no_join"
    if not isinstance(rel.join, str):
        return "target_set"
    if _layer_condition(rel.join, _Names.of(model)) is None:
        return "unreadable"
    return "condition"


@dataclass(frozen=True)
class _Table:
    """A table a query names. ``name`` is what it is called when the query runs: a name with no
    schema that is an entity id stands for the physical name of that entity, as ``bind`` writes
    it; any other name runs as written. ``entity`` is what the trace reads it as, by the last
    part of the name. It is ``known`` when it may be the table of that entity: ``raw.visit``
    reads as the entity ``visit``, which may stand for another table. It is ``sure`` when it can
    be no other table: ``raw.visit`` may be that of ``visit`` where the physical name of the
    entity has no schema, and it is not sure there. ``in_role``: the query says how it reads the
    table, in the role that ``entity`` names, or in the current-row rule of one where ``entity``
    is None. So it is the table of no other entity of the layer."""

    name: str
    entity: str | None
    by_id: bool
    known: bool
    sure: bool
    in_role: bool = False


def _same_table(name: str, other: str) -> bool:
    """Whether two names may be one table: the parts both have are equal, read from the end, so
    ``visit`` may be ``main.visit`` and ``raw.visit`` is not."""
    parts = zip(reversed(name.lower().split(".")), reversed(other.lower().split(".")), strict=False)
    return all(a == b for a, b in parts)


@dataclass
class _Names:
    """Model spelling of entity ids and field names, looked up case-insensitively."""

    entities: dict[str, str]
    fields: dict[str, dict[str, str]]
    schema: dict[str, object]
    physical: dict[str, str]  # entity id -> its physical name
    in_full: bool = False  # a table is looked up by its whole name before the last part of it

    @classmethod
    def of(cls, model: Model, in_full: bool = False) -> "_Names":
        entities = {e.lower(): e for e in model.entities}
        # a reference may name a table by its physical name, as bind leaves it: read the last
        # part of the physical name as the entity when no entity id and no other entity has it
        physical: dict[str, list[str]] = {}
        for e, entity in model.entities.items():
            if model.origin(e) != e:
                continue  # a role: its tables are renamed before they are looked up
            physical.setdefault(entity.physical_name.split(".")[-1].lower(), []).append(e)
        for name, ids in physical.items():
            if name not in entities and len(ids) == 1:
                entities[name] = ids[0]
        fields = {
            key: {f.name.lower(): f.name for f in model.entities[e].fields}
            for key, e in entities.items()
        }
        schema: dict[str, object] = {
            key: {f.name.lower(): "TEXT" for f in model.entities[e].fields}
            for key, e in entities.items()
        }
        return cls(
            entities,
            fields,
            schema,
            {e: x.physical_name for e, x in model.entities.items()},
            in_full,
        )

    def table(self, node: exp.Table) -> _Table:
        """What the trace reads a table as."""
        if by_role.IN_A_RULE in node.meta:
            return replace(self.named(node), entity=None, in_role=True)
        said = node.meta.get(by_role.SAID)
        if isinstance(said, _Table):
            entity = self.entities.get(node.name.lower())
            return replace(said, entity=entity, in_role=entity is not None)
        return self.named(node)

    def named(self, node: exp.Table) -> _Table:
        """What the query names a table, whatever it reads it for."""
        said = node.meta.get(by_role.SAID)
        if isinstance(said, _Table):
            return said
        name = node.name.lower()
        entity = self._entity(node)
        if entity is not None and entity.lower() == name and not node.db:
            return _Table(self.physical[entity].lower(), entity, by_id=True, known=True, sure=True)
        written = ".".join(part.name.lower() for part in node.parts)
        known = entity is not None and _same_table(written, self.physical[entity])
        sure = entity is not None and known and self._no_other(written, entity)
        return _Table(written, entity, by_id=False, known=known, sure=sure)

    def _no_other(self, written: str, entity: str) -> bool:
        """Whether a name that may be the table of ``entity`` can be no other table. It is the
        physical name of this entity alone, or the end of it and of no other."""
        others = [name for e, name in self.physical.items() if e != entity]
        if written == self.physical[entity].lower():
            return written not in (p.lower() for p in others)
        longer = written.count(".") > self.physical[entity].count(".")
        return not longer and not any(_same_table(written, p) for p in others)

    def entity_of(self, node: exp.Table) -> str | None:
        """The entity whose id, or whose physical name, is the last part of the name the query
        gives the table. ``in_full``: the one entity whose physical name the whole name may be
        comes first."""
        said = node.meta.get(by_role.SAID)
        return said.entity if isinstance(said, _Table) else self._entity(node)

    def _entity(self, node: exp.Table) -> str | None:
        name = node.name.lower()
        by_last_part = self.entities.get(name)
        if not self.in_full:
            return by_last_part
        if by_last_part is not None and by_last_part.lower() == name and not node.db:
            return by_last_part  # an entity id
        written = ".".join(part.name.lower() for part in node.parts)
        may_be = [e for e, own in self.physical.items() if _same_table(written, own)]
        exact = [e for e in may_be if self.physical[e].lower() == written]
        for found in (exact, may_be):
            if len(found) == 1:
                return found[0]
        # no entity has a table of this name, or several may have it
        return by_last_part if not may_be or by_last_part in may_be else None

    def full_name(self, node: exp.Table) -> str:
        """The name of a table with its schema: the physical name of the entity where that is
        longer than the name in the query and may be the same."""
        table = self.named(node)
        own = self.physical[table.entity].lower() if table.entity and table.known else ""
        return max(table.name, own, key=lambda name: name.count("."))

    def may_have(self, node: exp.Table, name: str) -> bool:
        """Whether a table may have a field of that name: not where its entity lists no such."""
        table = self.named(node)
        known = table.entity is not None and table.known
        return not known or name in self.fields[(table.entity or "").lower()]

    def read_as(self, node: exp.Table) -> str | None:
        """The entity of a table, or the name in the query for one that is known to be of none."""
        table = self.named(node)
        return table.entity if table.known else table.name

    def is_table_of(self, node: exp.Table, entity: str) -> bool:
        """Whether a table of this name is that of ``entity``, by its id or its physical name,
        which another entity may have too."""
        written = ".".join(part.name for part in node.parts)
        own = self.physical.get(entity)  # none where the model lacks the entity
        return self.entity_of(node) == entity or (own is not None and _same_table(written, own))

    def column(self, table: str, name: str) -> Column | None:
        entity = self.entities.get(table.lower())
        if entity is None:
            return None
        found = self.fields[table.lower()].get(name.lower())
        return (entity, found) if found is not None else None


@dataclass
class _Resolver:
    names: _Names
    scopes: list[Scope]
    unresolved: set[int] = field(default_factory=set)
    # column node -> base columns its value comes from
    lineage: dict[int, frozenset[Column]] = field(default_factory=dict)
    # column node -> the base column it is, read from a base table in its own or an outer scope
    direct: dict[int, Column] = field(default_factory=dict)
    # column node -> the one base column it passes through unchanged, across derived tables
    passthrough: dict[int, Column] = field(default_factory=dict)
    _done: dict[tuple[int, str], tuple[frozenset[Column], Column | None]] = field(
        default_factory=dict
    )

    def source(self, scope: Scope, name: str) -> object | None:
        current: Scope | None = scope
        while current is not None:
            if name in current.sources:
                return current.sources[name]
            current = current.parent
        return None

    def column(self, scope: Scope, col: exp.Column) -> None:
        if id(col) in self.lineage or id(col) in self.unresolved:
            return
        table = col.table
        source = self.source(scope, table) if table else None
        if isinstance(source, exp.Table):
            base = self.names.column(source.name, col.name)
            if base is None:
                self.unresolved.add(id(col))
                return
            self.lineage[id(col)] = frozenset({base})
            self.direct[id(col)] = base
            self.passthrough[id(col)] = base
            return
        if isinstance(source, Scope):
            bases, through = self.output(source, col.name)
            if bases is None:
                self.unresolved.add(id(col))
                return
            self.lineage[id(col)] = bases
            if through is not None:
                self.passthrough[id(col)] = through
            return
        self.unresolved.add(id(col))

    def output(self, scope: Scope, name: str) -> tuple[frozenset[Column] | None, Column | None]:
        """Base columns of the projection ``name`` of a derived table or CTE."""
        key = (id(scope), name.lower())
        if key in self._done:
            return self._done[key]
        select = scope.expression
        if not isinstance(select, exp.Select):
            return None, None
        projection = next(
            (p for p in select.selects if p.alias_or_name.lower() == name.lower()), None
        )
        if projection is None:
            return None, None
        bases: set[Column] = set()
        for col in projection.find_all(exp.Column):
            self.column(self.owner(scope, col), col)
            if id(col) not in self.lineage:
                return None, None
            bases |= self.lineage[id(col)]
        inner = projection.unalias() if isinstance(projection, exp.Alias) else projection
        through = self.passthrough.get(id(inner)) if isinstance(inner, exp.Column) else None
        result = (frozenset(bases), through)
        self._done[key] = result
        return result

    def places(self, scope: Scope, column: exp.Column) -> frozenset[tuple[int, str]] | None:
        """The tables, by the ``id`` of their node, and their fields a column takes its value from.
        ``lineage`` names the entity, and one entity may stand in a query more than once."""
        source = self.source(scope, column.table) if column.table else None
        if isinstance(source, exp.Table):
            return frozenset({(id(source), column.name.lower())})
        select = source.expression if isinstance(source, Scope) else None
        if not isinstance(source, Scope) or not isinstance(select, exp.Select):
            return None
        name = column.name.lower()
        projection = next((p for p in select.selects if p.alias_or_name.lower() == name), None)
        if projection is None:
            return None
        out: set[tuple[int, str]] = set()
        for inner in projection.find_all(exp.Column):
            found = self.places(self.owner(source, inner), inner)
            if found is None:
                return None
            out |= found
        return frozenset(out)

    def owner(self, scope: Scope, col: exp.Column) -> Scope:
        """The scope a column node belongs to (a projection may hold a subquery)."""
        for candidate in self.scopes:
            if any(c is col for c in candidate.columns):
                return candidate
        return scope


def _projection_columns(scope: Scope) -> set[int]:
    select = scope.expression
    if not isinstance(select, exp.Select):
        return set()
    return {id(c) for p in select.selects for c in p.find_all(exp.Column)}


def _read_scopes(scopes: list[Scope]) -> list[Scope]:
    """The scopes the query reads: the root, the subqueries of a read scope, and the derived
    tables and CTEs a read scope names as a source."""
    if not scopes:
        return []
    root = scopes[-1]
    read: dict[int, Scope] = {id(root): root}
    todo = [root]
    while todo:
        scope = todo.pop()
        # selected_sources: what FROM and JOIN name; sources also lists every CTE in reach
        children = [s for _, s in scope.selected_sources.values() if isinstance(s, Scope)]
        children += [*scope.subquery_scopes, *scope.set_operation_scopes, *scope.udtf_scopes]
        for child in children:
            if id(child) not in read:
                read[id(child)] = child
                todo.append(child)
    return [s for s in scopes if id(s) in read]


def _derived(scope: Scope) -> bool:
    """A scope whose projections are read only when an outer query names them."""
    return scope.is_derived_table or scope.is_cte


def _canonical(node: exp.Expr, columns: dict[int, Column], bare: bool = False) -> str | None:
    """The node with every column written as entity.field, lower case; None when a column has
    no entry. Equalities and inequalities are written with their sides sorted. ``bare`` also
    takes off what leaves a value as it is: a cast, ``+ 0``, ``- 0``, ``* 1`` and ``/ 1``."""
    originals = list(node.find_all(exp.Column))
    if any(id(c) not in columns for c in originals):
        return None
    copy = node.copy()
    for original, target in zip(originals, list(copy.find_all(exp.Column)), strict=True):
        entity, name = columns[id(original)]
        target.replace(exp.column(name.lower(), table=entity.lower()))
    return spelled(_bare(copy) if bare else copy)


def _bare(node: exp.Expr) -> exp.Expr:
    def strip(n: exp.Expr) -> exp.Expr:
        while True:
            kept = _kept(n)
            if kept is None:
                return n
            n = kept

    return node.transform(strip)


def _kept(n: exp.Expr) -> exp.Expr | None:
    """The part of ``n`` that has its value, when ``n`` only leaves a value as it is."""
    left, right = n.args.get("this"), n.args.get("expression")
    if isinstance(n, exp.Cast | exp.TryCast):
        return left if isinstance(left, exp.Expr) else None
    unit = 0 if isinstance(n, exp.Add | exp.Sub) else 1
    if isinstance(n, exp.Add | exp.Sub | exp.Mul | exp.Div) and _literal(right, unit):
        return left if isinstance(left, exp.Expr) else None
    if isinstance(n, exp.Add | exp.Mul) and _literal(left, unit):
        return right if isinstance(right, exp.Expr) else None
    return None


def _literal(node: object, value: int) -> bool:
    if not isinstance(node, exp.Literal) or node.is_string:
        return False
    try:
        return float(node.this) == value
    except ValueError:
        return False


def _model_columns(node: exp.Expr, names: _Names) -> dict[int, Column] | None:
    """Columns of a layer expression, already written as entity.field."""
    out: dict[int, Column] = {}
    for col in node.find_all(exp.Column):
        base = names.column(col.table, col.name) if col.table else None
        if base is None:
            return None
        out[id(col)] = base
    return out


def _layer_condition(text: str, names: _Names, bare: bool = False) -> list[str] | None:
    try:
        tree = sqlglot.parse_one(text)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return None
    parts = []
    for part in conjuncts(tree):
        columns = _model_columns(part, names)
        canonical = _canonical(part, columns, bare) if columns is not None else None
        if canonical is None:
            return None
        parts.append(canonical)
    return parts


def _conditions(scope: Scope) -> Iterable[exp.Expr]:
    select = scope.expression
    if not isinstance(select, exp.Select):
        return
    where = select.args.get("where")
    if where is not None:
        yield where.this
    for join in select.args.get("joins") or []:
        on = join.args.get("on")
        if on is not None:
            yield on


def _measure_used(measure: Measure, fields: set[Column], aggs: set[Any], names: _Names) -> bool:
    try:
        tree = sqlglot.parse_one(measure.expression)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return False
    columns = _model_columns(tree, names)
    if not columns or not set(columns.values()) <= fields:
        return False
    wanted = AGGREGATES.get(measure.aggregation)
    return wanted is None or wanted in aggs


def _aggregates(measure: Measure, names: _Names) -> list[tuple[Any, frozenset[Column]]]:
    """(aggregate, value columns) for each aggregate a row-sensitive measure computes: the
    declared one over the whole expression, or, for a formula, each aggregate written in it
    that a repeated row changes."""
    try:
        tree = sqlglot.parse_one(measure.expression)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return []
    if measure.aggregation != "none":
        columns = _model_columns(tree, names)
        wanted = AGGREGATES.get(measure.aggregation)
        if not columns or not wanted:
            return []
        return [(wanted, frozenset(columns[id(c)] for c in _value_columns(tree)))]
    out = []
    for node in _aggregate_nodes(tree):
        columns = _model_columns(node, names)
        kind = _kind(node)
        if columns and kind is not None and fan_out.changed_by_a_repeat(node):
            out.append((kind, frozenset(columns[id(c)] for c in _value_columns(node))))
    return out


def _aggregate_nodes(node: exp.Expr | Scope) -> Iterator[exp.Expr]:
    """The aggregates under a node or in a scope, a dialect's own name for one too."""
    for found in node.find_all(exp.AggFunc, exp.Anonymous):
        if _kind(found) is not None:
            yield found


def _unknown_functions(node: exp.Expr) -> Iterator[exp.Expr]:
    """The functions under a node that the parser does not know: each may be an aggregate."""
    return (f for f in node.find_all(exp.Anonymous, exp.List) if _kind(f) is None)


# in the name of an aggregate an engine has of its own, such as json_group_array and COUNT_BIG
_AGGREGATE_NAME = re.compile(r"agg|(^|_)(arbitrary|avg|collect|count|group|list|sum)(_|$)")


def _may_aggregate(node: exp.Expr) -> Iterator[exp.Expr]:
    yield from _aggregate_nodes(node)
    yield from (f for f in _unknown_functions(node) if _AGGREGATE_NAME.search(_spelled(f)))


def _spelled(function: exp.Expr) -> str:
    return str(function.this if isinstance(function, exp.Anonymous) else function.key).lower()


def _kind(node: exp.Expr) -> tuple[type[exp.Expr], bool] | None:
    if isinstance(node, exp.AggFunc):
        return (type(node), isinstance(node.this, exp.Distinct))
    if isinstance(node, exp.Anonymous):
        return fan_out.DIALECT_AGGREGATES.get(str(node.this).lower())
    return None


def _value_columns(node: exp.Expr) -> list[exp.Column]:
    """The columns whose values an aggregate adds up: not those a CASE or IF only tests."""
    tested = {
        id(c)
        for test in node.find_all(exp.If, exp.Case)
        if test.this is not None
        for c in test.this.find_all(exp.Column)
    }
    return [c for c in node.find_all(exp.Column) if id(c) not in tested]


def _plain(source: Scope, names: _Names) -> str | None:
    """The entity a derived table or CTE passes on row for row: it reads one base table and
    does nothing that merges, drops by group, numbers or limits rows (no join, GROUP BY,
    DISTINCT, aggregate, window, LIMIT or subquery). Anything else is not followed (D-029)."""
    select = source.expression
    if not isinstance(select, exp.Select) or select.args.get("joins"):
        return None
    if any(select.args.get(k) for k in ("group", "having", "distinct", "limit", "offset")):
        return None
    if select.args.get("qualify") or next(select.find_all(exp.AggFunc, exp.Window), None):
        return None
    if next(select.find_all(exp.Subquery, exp.Exists), None) is not None:
        return None
    tables = [s for _, s in source.selected_sources.values()]
    if len(tables) != 1 or not isinstance(tables[0], exp.Table):
        return None
    return names.entities.get(tables[0].name.lower())


Keys = dict[str, list[frozenset[str]]]


def _keys(model: Model) -> Keys:
    """Entity -> its keys, primary and unique, without those the model says repeat for the
    target of a join with rows known to meet more than one target row (D-056): a key the join
    holds in full, since the target rows of one source row then share its value, and a primary
    key with a stated number of duplicates (``keys.expected``, D-025)."""
    out = {
        entity.id: [
            frozenset(f.lower() for f in key)
            for key in [entity.keys.primary, *(entity.keys.unique or [])]
        ]
        for entity in model.entities.values()
    }
    for edge in fan_out.edges(model, model.relationships)[0]:
        if not edge.repeats_source or edge.target not in out:
            continue
        keys = model.entities[edge.target].keys
        text = model.relationships[edge.ref][1].join
        shared = _shared_columns(edge, text) if isinstance(text, str) else frozenset()
        known = frozenset(f.lower() for f in keys.primary) if keys.expected is not None else None
        for name in out:  # the rows are those of the entity, whatever role a layer reads it in
            if model.origin(name) == model.origin(edge.target):
                out[name] = [k for k in out[name] if not k <= shared and k != known]
    return out


def _one_row(
    select: exp.Select,
    own: dict[str, str],
    base: dict[int, Column],
    names: _Names,
    keys: Keys,
    summed_again: bool = False,
) -> dict[str, list[frozenset[str]]]:
    """Entity -> the sets of its columns for each value of which this SELECT keeps at most one
    of its rows. An empty set: at most one row in all, or in each group. Two forms are read:
    a GROUP BY that holds a key of the entity (``keys``), and its key compared in WHERE or ON
    with the MIN or MAX of the key per group (``_one_per_group``). A GROUP BY keeps the rows,
    it only parts them: it counts only when no outer query adds up the groups' aggregates
    again."""
    out: dict[str, list[frozenset[str]]] = {}
    group = select.args.get("group")
    if group is not None and not summed_again:
        grouped: dict[str, set[str]] = {}
        for node in group.expressions:
            if isinstance(node, exp.Column) and id(node) in base:
                entity, name = base[id(node)]
                grouped.setdefault(entity, set()).add(name.lower())
        for entity, fields in grouped.items():
            if any(key <= fields for key in keys[entity]):
                out.setdefault(entity, []).append(frozenset())
    conditions = [select.args["where"].this] if select.args.get("where") else []
    conditions += [j.args["on"] for j in select.args.get("joins") or [] if j.args.get("on")]
    for condition in conditions:
        for part in conjuncts(condition):
            found = _one_per_group(part, own, base, names, keys)
            if found is not None:
                out.setdefault(found[0], []).append(found[1])
    return out


def _one_per_group(
    part: exp.Expr, own: dict[str, str], base: dict[int, Column], names: _Names, keys: Keys
) -> tuple[str, frozenset[str]] | None:
    """``<key> IN (SELECT MIN|MAX(<key>) ...)`` or ``<key> = (SELECT MIN|MAX(<key>) ...)``
    over the same entity: at most one row of it for each value of the subquery's GROUP BY
    columns and of the columns its WHERE ties to an outer query by ``=``."""
    if isinstance(part, exp.In):
        column, query = part.this, part.args.get("query")
    elif isinstance(part, exp.EQ):
        column, query = part.this, part.expression
        if isinstance(column, exp.Subquery):
            column, query = query, column
    else:
        return None
    if not isinstance(column, exp.Column) or column.table not in own or id(column) not in base:
        return None
    entity, name = base[id(column)]
    inner = query.this if isinstance(query, exp.Subquery) else query
    if not isinstance(inner, exp.Select) or inner.args.get("joins") or len(inner.selects) != 1:
        return None
    table = inner.args.get("from_") or inner.args.get("from")
    source = table.this if table is not None else None
    if not isinstance(source, exp.Table) or names.entities.get(source.name.lower()) != entity:
        return None
    agg = inner.selects[0].unalias()
    if not isinstance(agg, exp.Min | exp.Max) or not isinstance(agg.this, exp.Column):
        return None
    if agg.this.name.lower() != name.lower() or frozenset({name.lower()}) not in keys[entity]:
        return None
    alias = source.alias_or_name
    group = inner.args.get("group")
    columns = list(group.expressions) if group is not None else []
    if not all(isinstance(c, exp.Column) and c.table in (alias, "") for c in columns):
        return None
    where = inner.args.get("where")
    for tie in conjuncts(where.this) if where is not None else []:
        sides = (tie.this, tie.expression) if isinstance(tie, exp.EQ) else ()
        if len(sides) == 2 and all(isinstance(side, exp.Column) for side in sides):
            mine = [c for c in sides if c.table == alias]
            if len(mine) == 1:
                columns.append(mine[0])  # tied to a value of the outer query
    fields = set()
    for c in columns:
        found = names.column(source.name, c.name)
        if found is None:
            return None
        fields.add(found[1].lower())
    return entity, frozenset(fields)


ADDING = (exp.Sum, exp.Avg, exp.Count)


def _summed_again(scope: Scope, scopes: list[Scope], carried: frozenset[str]) -> bool:
    """An outer query reads an output of this scope named in ``carried`` (one that holds the
    aggregate of a measure) into a SUM, AVG or COUNT of its own, directly or through outer
    queries that pass it on: the groups of this scope are added up again, so each row its joins
    repeat counts once per group."""
    if not carried or not isinstance(scope.expression, exp.Select):
        return False
    for outer in scopes:
        for alias, (_, source) in outer.selected_sources.items():
            if source is not scope:
                continue
            alone = len(outer.selected_sources) == 1

            def mine(col: exp.Column, alias: str = alias, alone: bool = alone) -> bool:
                taken = col.table == alias or (col.table == "" and alone)
                return taken and col.name.lower() in carried

            for node in _aggregate_nodes(outer):
                kind = _kind(node)
                if kind is None or kind[0] not in ADDING or kind[1]:
                    continue
                if any(mine(col) for col in _value_columns(node)):
                    return True
            if not isinstance(outer.expression, exp.Select):
                continue
            passed = frozenset(
                select.alias_or_name.lower()
                for select in outer.expression.selects
                if any(mine(col) for col in select.find_all(exp.Column))
            )
            if _summed_again(outer, scopes, passed):
                return True
    return False


def _many_side(edge: fan_out.Edge) -> str | None:
    if edge.cardinality == "many_to_one":
        return edge.source
    if edge.cardinality == "one_to_many":
        return edge.target
    return None


def _shared_columns(edge: fan_out.Edge, text: str) -> frozenset[str]:
    """The columns of the target in which all the rows one source row meets hold one value: the
    join holds them equal to a value of the source row or to a constant."""
    try:
        parts = join_text.parts(text, edge.source, edge.target)
    except join_text.JoinError:
        return frozenset()
    held = [column for _, column in parts.pairs]
    for part in parts.target_filters:
        if isinstance(part, exp.EQ):
            for column, value in ((part.this, part.expression), (part.expression, part.this)):
                if next(value.find_all(exp.Column), None) is None:
                    held.append(column)
    return frozenset(c.name.lower() for c in held if isinstance(c, exp.Column))


def _still_repeating(
    declared: list[fan_out.Edge],
    kept: dict[str, list[frozenset[str]]],
    many_columns: dict[str, frozenset[str]],
    shared_columns: dict[str, frozenset[str]],
) -> list[fan_out.Edge]:
    """The joins that repeat rows when the SELECT keeps the rows ``kept`` names (``_one_row``),
    each with the direction it still does it in: a side kept to one row per join key repeats
    nothing, and the two directions of a join are judged apart (D-056)."""

    def one(entity: str | None, columns: frozenset[str]) -> bool:
        return any(group <= columns for group in kept.get(entity or "", []))

    out = []
    for e in declared:
        again = e.repeats_source and not one(e.target, shared_columns.get(e.ref, frozenset()))
        if not one(_many_side(e), many_columns.get(e.ref, frozenset())):
            out.append(replace(e, repeats_source=again))
        elif any(d.repeats_source for d in declared):
            # it leads on to a join with such rows, or holds them itself
            out.append(replace(e, cardinality="one_to_one", repeats_source=again))
    return out


def _sums_its_own_rows(
    aggregate: tuple[Any, frozenset[Column]],
    wanted: list[tuple[Measure, list[tuple[Any, frozenset[Column]]]]],
    joins: list[fan_out.Edge],
) -> bool:
    """Whether an aggregate is the declared one of a measure that is no formula, over fields of
    the entity of that measure's grain, whose rows the joins do not repeat. The aggregate then
    adds each value once, whatever formula at another grain holds it too."""
    columns = aggregate[1]
    return any(
        measure.aggregation != "none"
        and aggregate in aggregates
        and {entity for entity, _ in columns} == {measure.grain.entity}
        and not fan_out.repeating(measure.grain.entity, joins)
        for measure, aggregates in wanted
    )


def _repeated(
    scopes: list[Scope],
    resolver: _Resolver,
    names: _Names,
    layer: Layer,
    model: Model,
    flat: "_Asked | None" = None,
) -> tuple[str, ...]:
    """Measures the query aggregates in a SELECT whose own joins, written as declared, repeat
    the rows of the measure's grain (D-029). Read scope by scope: the aggregate, both ends of
    the join and its condition stand in one SELECT, on base tables or on derived tables and
    CTEs that pass one base table on row for row. A join condition is compared with casts and
    ``+ 0`` taken off, an aggregate by the columns whose values it adds (not those a CASE
    tests). A join whose many side this SELECT keeps to one row per join key, or per group,
    repeats nothing. A join that states source rows known to meet more than one target row
    repeats the rows of its source too (D-056), unless this SELECT keeps the target to one row
    for each value the join holds it equal to, or per group, by a key the model does not say
    repeats (``_keys``). A formula is not reported for an aggregate that a measure of its own
    declares at a grain nothing repeats here (``_sums_its_own_rows``). Anything else (another
    derived table, a table of an outer query, COUNT(*), one entity named twice) is not
    evaluated and never reported here. ``_repeated_behind`` and ``_repeated_distinct`` ask it
    about a query they wrote ``flat``."""
    wanted = [(m, _aggregates(m, names)) for m in layer.measures or [] if fan_out.row_sensitive(m)]
    candidates, _ = fan_out.edges(model, layer.join_names)
    if flat is not None:
        shown = flat.cardinality
        candidates = [replace(e, cardinality=shown.get(e.ref, e.cardinality)) for e in candidates]
    conditions: dict[str, list[str] | None] = {}
    many_columns: dict[str, frozenset[str]] = {}
    shared_columns: dict[str, frozenset[str]] = {}
    for e in candidates:
        if join_form(e.ref, model) != "condition":
            continue
        text = str(model.relationships[e.ref][1].join)
        conditions[e.ref] = _layer_condition(text, names, bare=True)
        many = _many_side(e)
        tree = sqlglot.parse_one(text)
        many_columns[e.ref] = frozenset(
            col.name.lower()
            for col in tree.find_all(exp.Column)
            if many is not None and names.entities.get(col.table.lower()) == many
        )
        if e.repeats_source:
            shared_columns[e.ref] = _shared_columns(e, text)
    keys = _keys(model)
    found: set[str] = set()
    for scope in scopes:
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        own: dict[str, str] = {}
        plain: set[str] = set()
        for alias, (_, source) in scope.selected_sources.items():
            entity = None
            if isinstance(source, exp.Table):
                entity = names.entities.get(source.name.lower())
            elif isinstance(source, Scope):
                entity = _plain(source, names)
                plain.add(alias)
            if entity is not None:
                own[alias] = entity
        if len(set(own.values())) != len(own):
            continue  # one entity named twice: which row a column means is not known here
        base: dict[int, Column] = {}

        def here(
            node: exp.Expr,
            scope: Scope = scope,
            own: dict[str, str] = own,
            plain: set[str] = plain,
            base: dict[int, Column] = base,
        ) -> bool:
            """Every column of the node is a column of a table this SELECT names, read from
            the table or passed on unchanged by a plain derived table or CTE."""
            for col in node.find_all(exp.Column):
                resolver.column(scope, col)
                if col.table not in own:
                    return False
                mapped = (resolver.passthrough if col.table in plain else resolver.direct).get(
                    id(col)
                )
                if mapped is None:
                    return False
                base[id(col)] = mapped
            return True

        parts: set[str] = set()
        for condition in _conditions(scope):
            for part in conjuncts(condition):
                if here(part):
                    canonical = _canonical(part, base, bare=True)
                    if canonical is not None:
                        parts.add(canonical)
        entities = set(own.values())
        declared = [
            e
            for e in candidates
            if e.source in entities
            and e.target in entities
            and conditions.get(e.ref) is not None
            and set(conditions[e.ref] or []) <= parts
        ]
        if not declared:
            continue
        for col in select.find_all(exp.Column):
            here(col)  # a GROUP BY or IN column: its base, where it has one

        kept = _one_row(select, own, base, names, keys)
        alone = _still_repeating(declared, kept, many_columns, shared_columns)
        kept = _one_row(select, own, base, names, keys, summed_again=True)
        again = _still_repeating(declared, kept, many_columns, shared_columns)
        for node in _aggregate_nodes(scope):
            kind = _kind(node)
            if kind is None or not fan_out.changed_by_a_repeat(node) or not here(node):
                continue
            columns = frozenset(base[id(c)] for c in _value_columns(node))
            outputs = frozenset(
                s.alias_or_name.lower() for s in select.selects if any(n is node for n in s.walk())
            )
            twice = _summed_again(scope, scopes, outputs) if flat is None else flat.added_again
            joins = again if twice else alone
            own_rows = _sums_its_own_rows((kind, columns), wanted, joins)
            if (
                flat is not None
                and flat.of_any
                and (
                    any(
                        (kind, columns) in aggregates
                        and measure.grain.entity in entities
                        and not fan_out.repeating(measure.grain.entity, joins)
                        for measure, aggregates in wanted
                    )
                    or not any(fan_out.repeating(entity, joins) for entity, _ in columns)
                )
            ):
                continue  # right for that measure, or each value it adds is added once
            for measure, aggregates in wanted:
                if (kind, columns) not in aggregates or measure.grain.entity not in entities:
                    continue
                if own_rows and measure.aggregation == "none":
                    continue
                if flat is not None and flat.right(measure, node):
                    continue
                refs = fan_out.repeating(measure.grain.entity, joins)
                if refs:
                    found.add(f"{measure.id} over {', '.join(refs)}")
    return tuple(sorted(found))


@dataclass(frozen=True)
class _Asked:
    """What ``_repeated`` is told about a query that was written flat."""

    added_again: bool  # an outer query of the text adds the groups up again
    right: Callable[[Measure, exp.Expr], bool]  # an aggregate not to hold against a measure
    cardinality: dict[str, str] = field(default_factory=dict)  # joins read by a declared key
    of_any: bool = False  # leave out an aggregate that is right for one measure of the layer


def _rule_fields(entity: Entity) -> set[str] | None:
    """The fields the current-row rule of an entity reads, lower case, a nested one by each part
    of its path. None where that is not clear: the rule does not parse, or it names no field or
    something else than one, as a rule in words does."""
    rule = entity.keys.current_row_rule
    if not rule:
        return set()
    try:
        tree = sqlglot.parse_one(rule)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError, RecursionError):
        return None
    read = {n.name.lower() for n in tree.find_all(exp.Identifier)}
    read -= {part.lower() for part in [entity.id, *entity.physical_name.split(".")]}
    fields = {p.lower() for f in entity.fields for p in [f.name, *(f.path or "").split(".")]}
    return read if read and read <= fields else None


def _distinct(node: exp.Expr) -> tuple[exp.Expr, exp.Distinct] | None:
    """The argument of an aggregate that reads DISTINCT values, and the DISTINCT in it: an
    ORDER BY or a LIMIT in the aggregate stands around it."""
    for argument in [node.this, *node.expressions]:
        inner = argument
        while isinstance(inner, exp.Order | exp.Limit):
            inner = inner.this
        if isinstance(inner, exp.Distinct):
            return argument, inner
    return None


def _over_distinct(node: exp.Expr) -> bool:
    """Whether the aggregate is a SUM, AVG or TOTAL over DISTINCT values, ordered or not."""
    kind = _kind(node)
    return kind is not None and kind[0] in (exp.Sum, exp.Avg) and _distinct(node) is not None


def _without_distinct(node: exp.Expr) -> exp.Expr:
    """A copy of the aggregate that adds each row, with no ORDER BY in it: the order adds no
    value."""
    node = node.copy()
    found = _distinct(node)
    if found is not None and found[1].expressions:
        found[0].replace(found[1].expressions[0])
    return node


def _distinct_sums(layer: Layer, names: _Names) -> set[tuple[type[exp.Expr], frozenset[Column]]]:
    """The sums and averages over DISTINCT values that a formula of the layer holds itself."""
    out = set()
    for measure in layer.measures or []:
        if measure.aggregation != "none":
            continue
        try:
            tree = sqlglot.parse_one(measure.expression)
        except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
            continue
        for held in [n for n in _aggregate_nodes(tree) if _over_distinct(n)]:
            node = _without_distinct(held)
            columns, kind = _model_columns(node, names), _kind(node)
            if columns and kind is not None:
                out.add((kind[0], frozenset(columns[id(c)] for c in _value_columns(node))))
    return out


Place = tuple[str, str]  # (alias in the flat query, column), lower case
Pair = frozenset[Column]  # two columns a relationship holds equal, the field in lower case


@dataclass(frozen=True)
class Picked:
    """An entity one row of which a column may pick. ``by_rule``: only its current-row rule."""

    entity: str
    by_rule: bool


def _sides_with_a_value(node: exp.Expr) -> list[exp.Expr]:
    """What has a value wherever this condition is true."""
    node = node.unnest()
    if isinstance(node, exp.Not):  # IS NOT NULL
        inner = node.this.unnest()
        null = isinstance(inner, exp.Is) and isinstance(inner.expression, exp.Null)
        return [inner.this] if null else []
    if any(
        isinstance(n, exp.All) or n.name.upper() == "ALL"
        for n in node.find_all(exp.All, exp.Anonymous)
    ):
        return []  # true for each value beside an empty query or array
    if isinstance(node, exp.Escape):
        node = node.this
    if isinstance(node, exp.EQ | exp.NEQ | exp.GT | exp.GTE | exp.LT | exp.LTE | exp.Like):
        return [node.this, node.expression]
    return [node.this] if isinstance(node, exp.In | exp.Between) else []


class _FlatRows:
    """A SELECT written flat (``Flat``), read with the keys the model declares: which columns its
    conditions hold equal or to one value, and what its groups part."""

    def __init__(self, scope: Scope, names: _Names, model: Model) -> None:
        def fields(table: exp.Table) -> list[str] | None:
            entity = names.entities.get(table.name.lower())
            return list(names.fields[table.name.lower()]) if entity is not None else None

        self.flat = Flat(scope, fields, _may_aggregate)
        self.names = names
        self.entities = {
            alias: names.entities.get(table.name.lower()) if table is not None else None
            for alias, table in self.flat.tables.items()
        }
        self.keys = {
            entity.id: [
                frozenset(f.lower() for f in key)
                for key in [entity.keys.primary, *(entity.keys.unique or [])]
            ]
            for entity in model.entities.values()
        }
        # a nested field of a key by each part of its path
        self.key_fields = {
            entity: [{part for name in key for part in name.split(".")} for key in keys]
            for entity, keys in self.keys.items()
        }
        # the columns the model knows, a nested field by the column that holds it
        self.known = {
            entity.id: {(f.path or f.name).split(".")[0].lower() for f in entity.fields}
            | {f.name.lower() for f in entity.fields}
            for entity in model.entities.values()
        }
        self.rule_fields = {entity.id: _rule_fields(entity) for entity in model.entities.values()}
        self.pairs: list[tuple[Place, Place]] = []
        # (one, other): in each row where the first has a value, the second has the same
        self.same: list[tuple[Place, Place]] = []
        self.same_or_empty: list[tuple[Place, Place]] = []  # the same, or no row of its table
        self.where_both: list[tuple[Place, Place]] = []  # the same where both tables have a row
        for condition in self.flat.conditions:
            if (found := self.pair(condition.node)) is None:
                continue
            self.pairs.append(found)
            for one, other in (found, found[::-1]):
                if condition.left_out is not None or self._across(condition, one[0], other[0]):
                    self.where_both.append((one, other))
                if condition.holds or self._with_a_value(condition, one[0], other[0]):
                    self.same.append((one, other))
                elif self._across(condition, one[0], other[0]):
                    self.same_or_empty.append((one, other))

        self.empty = self._left_empty()

    def _left_empty(self) -> dict[str, set[int]]:
        """``Flat.empty`` without the outer joins that a comparison in a WHERE or an inner join
        undoes: it is true only where the table of its column has a row, for a COALESCE one of
        its tables. What leaves the comparison itself out is not undone by it."""
        flat = self.flat
        empty = {alias: set(joins) for alias, joins in flat.empty.items()}
        for condition in flat.conditions:
            if condition.left_out is None:
                continue
            for side in _sides_with_a_value(condition.node):
                ends = self._ends(side)
                tables = [end[0] for end in ends if end is not None]
                if not tables or None in ends:
                    continue
                undone = set.intersection(*(flat.empty[t] for t in tables)) - condition.left_out
                for join in undone:
                    if not all(flat.same_side(join, tables[0], t) for t in tables):
                        continue
                    for alias, joins in empty.items():
                        if flat.same_side(join, alias, tables[0]):
                            joins.discard(join)
        return empty

    def _with_a_value(self, condition: Condition, one: str, other: str) -> bool:
        """Whether a condition is true in each row where the first table has a row."""
        n, empty = condition.join, self.flat.empty
        if n not in empty[one]:  # an inner join, which a later one leaves empty as a whole
            return empty[one] == empty[other] and not any(
                n in left_out for left_out in empty.values()
            )
        return self._across(condition, one, other) and n not in empty[other]

    def _across(self, condition: Condition, one: str, other: str) -> bool:
        """Whether the condition compares the table its own join adds with one before it."""
        added = self.flat.joined_by.get(condition.join, set()) if condition.join is not None else ()
        return (one in added) != (other in added)

    def pair(self, node: exp.Expr) -> tuple[Place, Place] | None:
        """The columns of two tables of the query that a condition holds equal."""
        if not isinstance(node, exp.EQ):
            return None
        ends = [self._place(side) for side in (node.this, node.expression)]
        if ends[0] is None or ends[1] is None or ends[0][0] == ends[1][0]:
            return None
        return ends[0], ends[1]

    def _place(self, node: exp.Expr) -> Place | None:
        """(alias in the flat query, column) of a column, also in a cast or parentheses, and of
        the COALESCE that stands for the column of a USING."""
        node = _bare(node.unnest()).unnest()
        if isinstance(node, exp.Coalesce):
            ends = [self._place(end) for end in (node.this, *node.expressions)]
            same = ends[0] is not None and set(ends) <= self.with_equals([ends[0]])
            return ends[0] if same else None
        path = []
        while isinstance(node, exp.Dot):  # a nested field
            path.append(node.name.lower())
            node = node.this
        if isinstance(node, exp.Column) and node.table in self.flat.tables:
            return node.table, ".".join([node.name.lower(), *reversed(path)])
        return None

    def _ends(self, node: exp.Expr) -> list[Place | None]:
        """The columns one of which gives the value: of a COALESCE each, else the column."""
        inner = _bare(node.unnest()).unnest()
        if isinstance(inner, exp.Coalesce):
            return [self._place(end) for end in (inner.this, *inner.expressions)]
        return [self._place(node)]

    def _places(self, node: exp.Expr) -> list[Place]:
        """The columns that have the value of ``node`` wherever their table has a row. In a
        COALESCE, as one stands for the column of a USING, that is the first, and another that a
        condition compares with each one before it."""
        found: list[Place] = []
        for end in self._ends(node):
            if end is None:  # it may give the value beside any later one
                break
            if all((before, end) in self.where_both for before in found):
                found.append(end)
            else:
                break
        return found

    def with_held(self, places: Iterable[Place]) -> set[Place]:
        """The columns, and those that have the same value in each row where these have one."""
        return _reached(places, self.same)

    def with_held_or_empty(self, places: Iterable[Place]) -> set[Place]:
        """Those of ``with_held``, and one step more: a column that an outer join may leave empty
        has the same value or none, which is enough where a missing value is not added."""
        found = self.with_held(places)
        return found | {end for start, end in self.same_or_empty if start in found}

    def with_equals(self, places: Iterable[Place]) -> set[Place]:
        """The columns, and those any condition of the query compares them with as equal."""
        return _reached(places, [*self.pairs, *(pair[::-1] for pair in self.pairs)])

    def write(self, node: exp.Expr) -> exp.Expr:
        return self.merged(self.flat.write(node))

    def merged(self, node: exp.Expr) -> exp.Expr:
        """The node with the COALESCE of a USING read as its first column, where that is
        always there."""
        node = node.copy()
        for found in list(node.find_all(exp.Coalesce)):
            ends = [found.this, *found.expressions]
            if not all(isinstance(e, exp.Column) for e in ends) or self._place(found) is None:
                continue
            if self.flat.empty.get(found.this.table):
                continue
            if found is node:
                first: exp.Expr = found.this.copy()
                return first
            found.replace(found.this)
        return node

    def keys_of(self, columns: Iterable[exp.Column], or_empty: bool = False) -> set[Picked]:
        """The entities one row of which these columns may pick: by a field of a declared key or
        of the current-row rule, or by a column a condition holds equal to one. ``CannotTell``: a
        column the model does not know."""
        columns = self.of_the_model(columns)
        equals = self.with_held_or_empty if or_empty else self.with_held
        found: set[Picked] = set()
        for column in columns:
            name = column.name.lower()
            whole: exp.Expr = column
            while isinstance(whole.parent, exp.Dot):
                whole = whole.parent
            for alias, path in equals([self._place(whole) or (column.table, name)]):
                entity, parts = self.entities[alias] or "", set(path.split("."))
                rule = self.rule_fields.get(entity, set())
                if any(parts & key for key in self.key_fields.get(entity, ())):
                    found.add(Picked(entity, by_rule=False))
                elif rule is None or parts & rule:  # any column, where the rule does not parse
                    found.add(Picked(entity, by_rule=True))
        return found

    def of_the_model(self, columns: Iterable[exp.Column]) -> list[exp.Column]:
        """The columns, when the model knows each. Another may be the number an engine gives a
        row, the whole row (``l.*``, or the alias of the table), or a field left out."""
        columns = list(columns)
        for column in columns:
            entity = self.entities.get(column.table)
            if entity is None or column.name.lower() not in self.known[entity]:
                raise CannotTell
        return columns

    def _holds_key(
        self, places: Iterable[Place], wanted: Callable[[str], list[frozenset[str]]]
    ) -> bool:
        """Whether these columns hold a whole key of a table: one of ``wanted`` of its entity."""
        found = set(places)
        return any(
            key and all((alias, name) in found for name in key)
            for alias, entity in self.entities.items()
            if entity is not None
            for key in wanted(entity)
        )

    def parted_by_grain(self, by: list[exp.Expr] | None, measure: Measure) -> bool:
        """Whether each group holds one row of the grain: it is parted by its whole key."""
        if by is None:
            return False
        places = []
        for node in by:
            inner = node.unnest()
            parts = inner.expressions if isinstance(inner, exp.Tuple) else [inner]
            for part in parts:
                if (place := self._place(part)) is not None:
                    places.append(place)
        return self._holds_key(self.with_equals(places), self._grain(measure))

    def _grain(self, measure: Measure) -> Callable[[str], list[frozenset[str]]]:
        fields = frozenset(f.lower() for f in measure.grain.fields)
        return lambda entity: [fields, *self.keys[entity]] if entity == measure.grain.entity else []

    def one_value(self, measure: Measure) -> bool:
        """Whether a condition of a WHERE or an inner join holds a key to one value in each row
        that has a row of the grain: ``=`` a constant, an IN of one, a BETWEEN of twice the
        same, or, for the key of the grain, ``=`` a nested query."""
        constant, nested = self.held()
        return all(
            self._holds_key(self._held_beside(grain, [*constant, *nested]), self._grain(measure))
            or self._holds_key(
                {
                    place
                    for place in self._held_beside(grain, constant)
                    if not self._empty_beside(grain, place[0])
                },
                lambda entity: self.keys[entity],
            )
            for grain, entity in self.entities.items()
            if entity == measure.grain.entity
        )

    def _empty_beside(self, grain: str, alias: str) -> bool:
        """Whether a table may be left empty in a row that has a row of ``grain``: by an outer
        join that does not leave ``grain`` empty too, or by a FULL JOIN of the two."""
        return any(
            join not in self.empty[grain]
            or (join in self.flat.full and not self.flat.same_side(join, alias, grain))
            for join in self.empty[alias]
        )

    def _held_beside(self, grain: str, places: Iterable[Place]) -> set[Place]:
        """The columns that have the value of one of ``places`` wherever their table has a row
        beside a row of ``grain``. A condition of an inner join is true wherever its tables have
        a row, and that of an outer join wherever both have one."""
        found, waiting = set(places), list(places)
        while waiting:
            held = waiting.pop()
            for one, other in self.where_both:
                # where the other table has a row, this one has one too
                if one == held and other not in found and self._follows(grain, one[0], other[0]):
                    found.add(other)
                    waiting.append(other)
        return found

    def _follows(self, grain: str, one: str, other: str) -> bool:
        """Whether ``one`` has a row in each row that has one of ``grain`` and of ``other``."""
        return not self._empty_beside(grain, one) or not self._empty_beside(other, one)

    def held(self) -> tuple[list[Place], list[Place]]:
        """The columns a condition of a WHERE or an inner join holds to one constant, and to the
        result of one query, wherever their table has a row."""
        constant: list[Place] = []
        nested: list[Place] = []
        for condition in self.flat.conditions:
            node, sides = condition.node.unnest(), []
            if condition.left_out is None:
                continue
            if isinstance(node, exp.EQ):
                sides = [(node.this, [node.expression]), (node.expression, [node.this])]
            elif isinstance(node, exp.In):
                sides = [(node.this, _listed(node))]
            elif isinstance(node, exp.Between):
                sides = [(node.this, [node.args["low"], node.args["high"]])]
            for side, values in sides:
                places = self._places(side)
                if not places:
                    continue
                values = [self._settled(value) for value in values]
                if isinstance(node, exp.In):  # no row is equal to a NULL in the list
                    values = [value for value in values if not constants.is_null(value)]
                if not values or not constants.may_be_one(values):
                    continue
                queries = [isinstance(_bare(v).unnest(), exp.Query | exp.Values) for v in values]
                if not all(
                    query or self._constant(value)
                    for query, value in zip(queries, values, strict=True)
                ):
                    continue
                (nested if any(queries) else constant).extend(places)
        return constant, nested

    def _settled(self, node: exp.Expr) -> exp.Expr:
        """The value with each column of a joined row of constants written as its constant, or as
        a function of its name where the text does not show which it is."""

        def constant(n: exp.Expr) -> exp.Expr:
            row = self.flat.one_row.get(n.table) if isinstance(n, exp.Column) else None
            if row is None:
                return n
            shown = row.get(n.name.lower())
            if shown is None:
                return exp.Anonymous(this="one of", expressions=[exp.Literal.string(n.sql())])
            shown, origin = shown.copy(), id(shown)  # one ? however often it is read
            for n_th, asked in enumerate(shown.find_all(exp.Placeholder)):
                asked.set("this", asked.this or f"{origin} {n_th}")
            return shown

        return node.transform(constant)

    def _constant(self, node: exp.Expr) -> bool:
        """A value that is the same for each row: no column of a table of this query, but for one
        that is one row of constants, and no function that gives another value at each call."""
        if constants.is_volatile(node) or constants.is_null(node):
            return False
        if node.find(exp.Query, exp.Values, exp.Window, exp.Any, exp.All) is not None:
            return False
        for found in node.find_all(exp.AggFunc):  # MIN(1, 2) of SQLite is none
            if not isinstance(found, exp.Min | exp.Max) or not found.expressions:
                return False
        return not any(c.table in self.flat.tables for c in node.find_all(exp.Column))

    def ask(
        self,
        query: exp.Select,
        layer: Layer,
        model: Model,
        asked: _Asked,
    ) -> set[str]:
        """The verdict of ``_repeated`` on a flat query over these tables."""
        scopes = traverse_scope(query)
        resolver = _Resolver(self.names, scopes)
        found = _repeated(scopes, resolver, self.names, layer, model, asked)
        return set(found)


def _listed(node: exp.In) -> list[exp.Expr]:
    """The values of the list of an IN, those of ``IN (VALUES (1), (2))`` one by one. A row that
    holds a query is left as it is, and is no constant."""
    found: list[exp.Expr] = []
    for value in node.expressions:
        for row in value.expressions if isinstance(value, exp.Values) else [value]:
            one = isinstance(row, exp.Tuple) and len(row.expressions) == 1 and value is not row
            one = one and row.find(exp.Query, exp.Values) is None
            found.append(row.expressions[0] if one else row)
    return found


def _reached(places: Iterable[Place], steps: Iterable[tuple[Place, Place]]) -> set[Place]:
    """The places, and those the steps lead to from them."""
    found, before, steps = set(places), -1, list(steps)
    while len(found) > before:
        before = len(found)
        found |= {end for start, end in steps if start in found}
    return found


def _parts(select: exp.Select, node: exp.Expr | None = None) -> list[exp.Expr] | None:
    """What parts the rows an aggregate adds: the PARTITION BY of its window, or the GROUP BY.
    None where some of its groups hold all rows (ROLLUP, CUBE, several GROUPING SETS)."""
    outer = node.parent if node is not None else None
    while isinstance(outer, exp.Filter | exp.IgnoreNulls | exp.RespectNulls):
        outer = outer.parent
    if isinstance(outer, exp.Window):
        declared = {w.name.lower(): w for w in select.args.get("windows") or []}
        while (named := outer.args.get("alias")) is not None:  # it takes the parts of that one
            if (outer := declared.pop(named.name.lower(), None)) is None:
                return None
        return list(outer.args.get("partition_by") or [])
    group = select.args.get("group")
    if group is None:
        return []
    if group.args.get("all"):
        return [s.unalias() for s in select.selects if s.find(exp.AggFunc) is None]
    if any(group.args.get(k) for k in ("rollup", "cube", "grouping_sets", "totals")):
        return None
    if any(isinstance(e, exp.Rollup | exp.Cube | exp.GroupingSets) for e in group.expressions):
        return None
    if any(_is_ordinal(e) for e in group.expressions):
        raise CannotTell
    return list(group.expressions)


# marks a name that stands in a GROUP BY or HAVING with no table: it may be that of an output too
_BARE = "a name with no table"


def _mark_bare_names(tree: exp.Expr) -> None:
    for group in tree.find_all(exp.Group):
        for term in group.find_all(exp.Column):
            if not isinstance(term.parent, exp.Func | exp.Binary | exp.Dot) and not term.table:
                term.meta[_BARE] = True
    for having in tree.find_all(exp.Having):
        for column in having.find_all(exp.Column):
            if not column.table:
                column.meta[_BARE] = True


def _other_readings(select: exp.Select, clause: str) -> list[exp.Expr]:
    """The outputs a GROUP BY or HAVING may read by a name that is read here as a column: engines
    differ in which of the two a name means."""
    outputs = {s.alias_or_name.lower(): s.unalias() for s in select.selects}
    asked = select.args.get(clause)
    names = [c for c in _columns(asked) if _BARE in c.meta] if asked is not None else []
    said = [outputs.get(c.name.lower(), c) for c in names]
    return [output for output, c in zip(said, names, strict=True) if output != c]


def _is_ordinal(term: exp.Expr) -> bool:
    """Whether a term of a GROUP BY still names an output by its number, as ``(1)`` does and as
    ``1`` does in a text with a column the model lacks. What it reads is not known."""
    while isinstance(term, exp.Paren | exp.Collate):
        term = term.this
    if isinstance(term, exp.Tuple):
        return any(_is_ordinal(e) for e in term.expressions)
    return isinstance(term, exp.Literal) and not term.is_string


def _repeated_distinct(scopes: list[Scope], names: _Names, layer: Layer, model: Model) -> set[str]:
    """Measures the query sums over DISTINCT values across a join that repeats the rows of their
    grain (D-079). Equal values of two rows of the grain count once in such a sum, so it is held
    against the measure as the plain sum would be with no condition but the equalities of its
    joins. Not where the text leaves one row of the grain in each group, or holds a key to one
    value, and not where a formula of the layer holds the same sum itself."""
    found: set[str] = set()
    declared = _distinct_sums(layer, names)
    for scope in scopes:
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        nodes = [n for n in _aggregate_nodes(scope) if _over_distinct(n)]
        if not nodes:
            continue
        try:
            rows = _FlatRows(scope, names, model)
        except CannotTell:
            continue
        equal = [c.node for c in rows.flat.conditions if rows.pair(c.node) is not None]
        for node in nodes:
            try:
                plain = _without_distinct(rows.flat.write(node))
                by = _parts(select, node)
                if by and node.find_ancestor(exp.Window, exp.Select) is select:
                    by = [
                        *by,
                        *(o for o in _other_readings(select, "group") if not o.find(exp.AggFunc)),
                    ]
                by = [rows.flat.write(e) for e in by] if by is not None else None
                rows.of_the_model(c for e in by or [] for c in _columns(e))
                group = [rows.flat.write(e) for e in _parts(select) or []]
            except CannotTell:
                continue
            columns = [
                names.column(rows.entities.get(c.table) or "", c.name)
                for c in _value_columns(plain)
            ]
            kind = _kind(plain)
            if kind is None or (kind[0], frozenset(columns)) in declared:
                continue
            outputs = frozenset(
                s.alias_or_name.lower() for s in select.selects if any(n is node for n in s.walk())
            )

            def right(
                measure: Measure,
                _: exp.Expr,
                rows: _FlatRows = rows,
                by: list[exp.Expr] | None = by,
            ) -> bool:
                return rows.parted_by_grain(by, measure) or rows.one_value(measure)

            query = rows.flat.query([plain], equal, exp.Group(expressions=group) if group else None)
            again = _summed_again(scope, scopes, outputs)
            found |= rows.ask(query, layer, model, _Asked(again, right))
    return found


def _repeated_behind(root: Scope, names: _Names, layer: Layer, model: Model) -> set[str]:
    """Measures the query aggregates over a join that repeats the rows of their grain, where the
    join stands in a derived table or CTE that only passes columns on (D-079). The query is
    written flat, and is held against the measures only when it is of a form in which the repeat
    must show: each source is a table of the model; there is no nested query, no window function,
    DISTINCT, LIMIT or set operation; no condition asks for an aggregate or reads a table that an
    outer join may leave empty; no condition and no group reads a key of another entity than that
    of the grain, but for the equalities the model declares for the join; and the aggregate is an
    output, alone or in arithmetic. Otherwise the caller keeps the result it has."""
    select = root.expression
    if not isinstance(select, exp.Select):
        return set()
    try:
        rows = _FlatRows(root, names, model)
        flat = rows.flat
        known = all(t is not None and names.table(t).known for t in flat.tables.values())
        if not flat.through or not flat.plain or not known:
            return set()
        outputs = [rows.write(s.unalias()) for s in select.selects if not s.is_star]
        if _other_readings(select, "having"):
            return set()
        also = [rows.write(o) for o in _other_readings(select, "group")]
        group = [rows.write(c) for c in _group_columns(select)]
        if any(g.find(exp.Func) and not _columns(g) for g in group):  # a new number for each row
            return set()
        having = select.args.get("having")
        kept = list(conjuncts(rows.write(having.this))) if having is not None else []
    except CannotTell:
        return set()
    if any(True for part in kept for _ in _unknown_functions(part)):
        return set()
    parts = [*outputs, *group, *kept, *(c.node for c in flat.conditions), select.args.get("order")]
    if any(
        p.find(exp.Window, exp.Distinct, exp.Parameter, exp.Placeholder)
        for p in parts
        if p is not None
    ):
        return set()
    asked = [
        *(replace(c, node=rows.merged(c.node)) for c in flat.conditions),
        *(Condition(part, None, True) for part in kept),
        *(Condition(test, None, True) for n in [*outputs, *group] for test in tests(n)),
    ]
    joins = _model_joins(rows, asked, model, names)
    if joins is None:
        return set()
    equal, cardinality = joins
    asked_of: list[exp.Column] = []  # what the conditions and the groups read
    chosen = [*group, *also]
    try:
        for condition in asked:
            pair = rows.pair(condition.node)
            if pair is not None and _pair_of(rows, condition.node) in equal:
                if any(flat.empty[alias] - {condition.join} for alias, _ in pair):
                    return set()
                continue
            if not _only_filters(rows, condition):
                return set()
            asked_of += _columns(condition.node)
            if not isinstance(condition.node, exp.Coalesce | exp.Nullif):
                chosen.append(condition.node)
        asked_of += [c for g in [*group, *also] for c in _columns(g)]
        read, of_values = rows.keys_of(asked_of), rows.keys_of(asked_of, or_empty=True)
    except CannotTell:
        return set()
    chosen_by = {(c.table, c.name.lower()) for n in chosen for c in _columns(n)}

    def right(measure: Measure, node: exp.Expr) -> bool:
        grain, kind, beside = measure.grain.entity, _kind(node), _beside(node)
        if kind is None or beside is None or any(fan_out.changed_by_a_repeat(n) for n in beside):
            return True
        if any(p.entity != grain for p in read):
            return True
        if any(isinstance(n, exp.ApproxDistinct | exp.Hll) for n in beside):
            return True  # it may count the rows of the many side
        if kind[0] is exp.Sum:
            return False
        if kind[0] is not exp.Avg or measure.aggregation != "avg":
            return True
        # an average of one row of the grain, or of equal values, is right however often it stands
        own = {(c.table, c.name.lower()) for c in _columns(node)}
        one_row = any(p.entity == grain and not p.by_rule for p in of_values)
        return one_row or bool(own & chosen_by)

    query = flat.query(
        [o for o in outputs if o.find(exp.AggFunc, exp.Anonymous)],
        [c.node for c in flat.conditions],
        exp.Group(expressions=group) if group else None,
    )
    asks = _Asked(False, right, cardinality, of_any=True)
    return rows.ask(query, layer, model, asks) if query.expressions else set()


def _columns(node: exp.Expr) -> list[exp.Column]:
    return list(node.find_all(exp.Column))


def _group_columns(select: exp.Select) -> list[exp.Expr]:
    """What a GROUP BY parts the rows by, those of a ROLLUP, CUBE or GROUPING SETS too."""
    group = select.args.get("group")
    if group is None:
        return []
    if group.args.get("all"):
        raise CannotTell
    found: list[exp.Expr] = [
        e for e in group.expressions if not isinstance(e, exp.Rollup | exp.Cube | exp.GroupingSets)
    ]
    sets = list(group.find_all(exp.Rollup, exp.Cube, exp.GroupingSets))
    if any(_is_ordinal(e) for e in [*found, *(e for more in sets for e in more.expressions)]):
        raise CannotTell
    for more in sets:
        found += _columns(more)
    return found


def _pair_of(rows: _FlatRows, node: exp.Expr) -> Pair:
    """The two columns an equality holds equal, by entity."""
    return frozenset((rows.entities[a] or "", name) for a, name in rows.pair(node) or ())


def _only_filters(rows: _FlatRows, condition: Condition) -> bool:
    """Whether a condition only leaves out rows by a value: it asks for no aggregate, reads no
    table that an outer join may leave empty, and is no constant that switches a join off."""
    node, flat = condition.node, rows.flat
    if next(_aggregate_nodes(node), None) is not None:
        return False
    columns = _columns(node)
    if not columns:
        bare = node.unnest()
        if isinstance(bare, exp.Literal):
            return bare.is_number and _is_not_zero(bare)
        same = isinstance(bare, exp.EQ) and isinstance(bare.this, exp.Literal)
        return (same and bare.this == bare.expression) or bare == exp.true()
    return all(
        c.table in flat.tables and not flat.empty[c.table] - {condition.join} for c in columns
    )


def _is_not_zero(number: exp.Literal) -> bool:
    try:
        return float(number.this) != 0
    except ValueError:  # the parser takes 1e for a number
        return False


def _beside(node: exp.Expr) -> list[exp.Expr] | None:
    """The other aggregates of an output that a flat query computes from this one by arithmetic
    with constants and aggregates, casts and rounding. None where the output does anything else
    with it, such as a test."""
    over, top = node.parent, node
    while over is not None and not isinstance(over, exp.Select):
        plain = isinstance(over, exp.Add | exp.Sub | exp.Mul | exp.Div | exp.Neg | exp.Paren)
        if isinstance(over, exp.Coalesce | exp.Nullif):  # with a constant, no other value
            plain = all(
                n is top or n.find(exp.Column, exp.Func, exp.Query) is None
                for n in over.iter_expressions()
            )
        if not plain and not isinstance(over, exp.Cast | exp.Round | exp.Filter):
            return None
        top, over = over, over.parent
    aggregates = list(_aggregate_nodes(top))
    known = {id(f) for n in aggregates for f in _unknown_functions(n)}
    if any(id(f) not in known for f in _unknown_functions(top)):
        return None
    inside = {id(c) for n in [*aggregates, *top.find_all(exp.Filter)] for c in _columns(n)}
    if any(id(c) not in inside for c in _columns(top)):
        return None
    return [n for n in aggregates if n is not node]


def _model_joins(
    rows: _FlatRows, asked: list[Condition], model: Model, names: _Names
) -> tuple[set[Pair], dict[str, str]] | None:
    """The equalities of the relationships of the model the query joins its tables by, and the
    cardinality of each as the declared keys give it too: one row where they hold a key. None
    where the query holds more than one relationship of two tables, or a ring of them: the
    second may keep one row."""
    pairs = {_pair_of(rows, c.node) for c in rows.flat.conditions}
    columns = {
        (rows.entities.get(c.table) or "", c.name.lower())
        for condition in asked
        if rows.pair(condition.node) is None
        for c in condition.node.find_all(exp.Column)
    }
    keys = _keys(model)
    equal: set[Pair] = set()
    cardinality: dict[str, str] = {}
    held: dict[frozenset[str], set[tuple[frozenset[Pair], frozenset[Column]]]] = {}
    for ref, (source, relationship) in model.relationships.items():
        if len(relationship.targets) != 1 or not isinstance(relationship.join, str):
            continue
        try:
            tree = sqlglot.parse_one(relationship.join)
        except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
            continue
        own: set[Pair] = set()
        more: set[Column] = set()
        for part in conjuncts(tree):
            found = [names.column(c.table, c.name) for c in part.find_all(exp.Column)]
            ends = frozenset((e[0], e[1].lower()) for e in found if e is not None)
            sides = [_bare(part.this), _bare(part.expression)] if isinstance(part, exp.EQ) else []
            if len({e for e, _ in ends}) == 2 and all(isinstance(s, exp.Column) for s in sides):
                own.add(ends)
            else:
                more |= ends
        if not own or not own <= pairs or not more <= columns:
            continue
        equal |= own
        target = relationship.targets[0]
        held.setdefault(frozenset({source.id, target}), set()).add(
            (frozenset(own), frozenset(more))
        )
        said = str(relationship.cardinality).split("_to_")
        ends_one = [
            said[-1 if n else 0] == "one"
            or any(
                key and key <= {f for p in own for e, f in p if e == entity} for key in keys[entity]
            )
            for n, entity in enumerate((source.id, target))
        ]
        if any(ends_one):
            cardinality[ref] = "_to_".join("one" if one else "many" for one in ends_one)
    ring = {frozenset(alias for alias, _ in pair) for pair in rows.pairs}
    while ring:  # take off each table that one join holds; what is left stands in a ring
        named = [entity for join in ring for entity in join]
        loose = {join for join in ring if any(named.count(entity) == 1 for entity in join)}
        if not loose:
            return None
        ring -= loose
    if any(len(ways) > 1 for ways in held.values()):
        return None
    return equal, cardinality


def _rows_without(model: Model, edge: fan_out.Edge, near: str) -> int | None:
    """The rows of ``near`` that find no row on the other side of the join, as the newest
    ``join_match`` result of the relationship counts them: the count of the layer's join
    table. None where the table says ``not measured``: no count, or no row of ``near`` read
    (D-037)."""
    counts = derived.unmatched(model, edge.ref)
    return counts.source if near == edge.source else counts.target


def _dropped(
    scopes: list[Scope], resolver: _Resolver, names: _Names, layer: Layer, model: Model
) -> tuple[str, ...]:
    """Inner joins of the query that can only remove rows (D-034). Read scope by scope: a join
    written as the layer declares it, between base tables or derived tables and CTEs that pass
    one base table on row for row, reaches an entity of which the query reads no field but in
    the conditions of such joins, and no entity behind it is read either. The join is reported
    when it is an inner join (``JOIN ... ON`` or a condition in ``WHERE``) and the model does
    not show that it keeps every row of the side it is joined from: the newest ``join_match``
    result counts rows without a partner, or there is no count. A ``LEFT JOIN`` to the entity
    keeps the rows; an inner join behind a ``LEFT JOIN`` that left rows without a partner
    drops them again, and so does a ``LEFT JOIN`` written from the entity that is not read.
    The counts are of whole tables, so a join is reported also when the rows this query reads
    lose nothing. A field read only in ORDER BY is not read. Anything else (a ``RIGHT`` or
    ``FULL`` join, ``USING`` left as written, a join in parentheses, another derived table,
    one entity named twice, a join not written as declared, a column the trace cannot
    attribute, a SELECT that reads ``*``, reads no field or holds an aggregate over no column
    such as ``COUNT(*)``) is not evaluated and never reported."""
    candidates, _ = fan_out.edges(model, layer.join_names)
    conditions = {
        e.ref: _layer_condition(str(model.relationships[e.ref][1].join), names, bare=True)
        for e in candidates
        if join_form(e.ref, model) == "condition"
    }
    found: set[str] = set()
    for scope in scopes:
        select = scope.expression
        if not isinstance(select, exp.Select) or not select.args.get("joins"):
            continue
        if any(isinstance(s, exp.Star) for s in select.selects):
            continue  # every field is read
        own: dict[str, str] = {}
        plain: set[str] = set()
        for alias, (_, source) in scope.selected_sources.items():
            entity = None
            if isinstance(source, exp.Table):
                entity = names.entities.get(source.name.lower())
            elif isinstance(source, Scope):
                entity = _plain(source, names)
                plain.add(alias)
            if entity is not None:
                own[alias] = entity
        if len(set(own.values())) != len(own):
            continue  # one entity named twice
        joins = select.args["joins"]
        if any(
            (j.side or "").upper() in ("RIGHT", "FULL")
            or j.args.get("using")
            or j.args.get("method")
            or not isinstance(j.this, exp.Table | exp.Subquery)
            for j in joins
        ):
            continue
        base: dict[int, Column] = {}

        def here(
            node: exp.Expr,
            scope: Scope = scope,
            own: dict[str, str] = own,
            plain: set[str] = plain,
            base: dict[int, Column] = base,
        ) -> bool:
            for col in node.find_all(exp.Column):
                resolver.column(scope, col)
                if col.table not in own:
                    return False
                mapped = (resolver.passthrough if col.table in plain else resolver.direct).get(
                    id(col)
                )
                if mapped is None:
                    return False
                base[id(col)] = mapped
            return True

        # canonical conjunct -> where it stands ("" for an inner join or WHERE, else the alias
        # a LEFT JOIN adds) and the column nodes it holds
        placed: dict[str, list[tuple[str, list[exp.Column]]]] = {}
        where = select.args.get("where")
        spots = [("", where.this)] if where is not None else []
        for j in joins:
            on = j.args.get("on")
            if on is not None:
                left = (j.side or "").upper() == "LEFT"
                spots.append((j.this.alias_or_name if left else "", on))
        for spot, condition in spots:
            for part in conjuncts(condition):
                if here(part):
                    canonical = _canonical(part, base, bare=True)
                    if canonical is not None:
                        columns = list(part.find_all(exp.Column))
                        placed.setdefault(canonical, []).append((spot, columns))
        entities = set(own.values())
        alias_of = {entity: alias for alias, entity in own.items()}
        declared: dict[str, tuple[fan_out.Edge, str]] = {}
        joining: set[int] = set()
        mixed = False
        for e in candidates:
            parts = conditions.get(e.ref)
            if e.source not in entities or e.target not in entities or not parts:
                continue
            if not all(p in placed for p in parts):
                continue
            spots_of = {spot for p in parts for spot, _ in placed[p]}
            if "" in spots_of and all(any(not spot for spot, _ in placed[p]) for p in parts):
                spots_of = {""}  # the whole condition also stands in WHERE: an inner join
            if len(spots_of) != 1:
                mixed = True  # one condition partly in a LEFT JOIN: which rows it keeps
                break
            declared[e.ref] = (e, next(iter(spots_of)))
            joining |= {id(c) for p in parts for _, columns in placed[p] for c in columns}
        if mixed or not declared:
            continue
        order = select.args.get("order")
        ordering = {id(c) for c in order.find_all(exp.Column)} if order is not None else set()
        used = _read_entities(scope, scopes, own, joining | ordering)
        if used is None:
            continue
        if not used or any(
            not next(node.find_all(exp.Column), None) for node in _aggregate_nodes(select)
        ):
            continue  # no field read, or COUNT(*): which entity's rows it counts is not known
        # the joins that reach nothing the query reads: take off unread leaves until none is left
        left_edges = dict(declared)
        hanging: dict[str, list[tuple[str, fan_out.Edge, str]]] = {}
        pairs = [frozenset((e.source, e.target)) for e, _ in declared.values()]
        if len(set(pairs)) != len(pairs):
            continue
        while True:
            degree: dict[str, list[str]] = {}
            for ref, (e, _) in left_edges.items():
                degree.setdefault(e.source, []).append(ref)
                degree.setdefault(e.target, []).append(ref)
            leaf = next(
                (n for n, refs in sorted(degree.items()) if len(refs) == 1 and n not in used),
                None,
            )
            if leaf is None:
                break
            e, spot = left_edges.pop(degree[leaf][0])
            near = e.target if leaf == e.source else e.source
            hanging.setdefault(near, []).append((leaf, e, spot))
        removed = {far for children in hanging.values() for far, _, _ in children}
        todo: list[tuple[str, str | None]] = [(n, None) for n in hanging if n not in removed]
        seen: set[str] = set()
        while todo:
            near, behind = todo.pop()
            if near in seen:
                break  # joins that close a ring: not a tree, not evaluated further
            seen.add(near)
            for far, e, spot in hanging.get(near, []):
                count = _rows_without(model, e, near)
                if spot == alias_of[far]:
                    lost = behind if count == 0 else (behind or e.ref)
                    todo.append((far, lost))
                    continue
                # an inner join, or a LEFT JOIN that adds the near side and so keeps the far one:
                # either leaves out the near rows without a partner
                if behind is not None:
                    found.add(f"{e.ref}: it follows the LEFT JOIN of {behind} and drops its rows")
                elif count is None:
                    found.add(f"{e.ref}: rows of {near} without a row of {far} are not measured")
                elif count > 0:
                    found.add(f"{e.ref}: {count} rows of {near} have no row of {far}")
                todo.append((far, behind))
    return tuple(sorted(found))


def _read_entities(
    scope: Scope, scopes: list[Scope], own: dict[str, str], joining: set[int]
) -> set[str] | None:
    """The entities of this SELECT of which the query reads a field outside the columns in
    ``joining`` (its join conditions and its ORDER BY, which gives the answer no row), in the
    SELECT itself or in a subquery of it that names its alias. None when
    a column names no table, so what it reads is not known."""
    used: set[str] = set()
    for inner in scopes:
        chain = []
        current: Scope | None = inner
        while current is not None and current is not scope:
            chain.append(current)
            current = current.parent
        if current is None:
            continue  # not this SELECT, nor a query inside it
        for col in inner.columns:
            if not col.table:
                return None
            if any(col.table in s.sources for s in chain):
                continue  # a table of the inner query
            if col.table in own and id(col) not in joining:
                used.add(own[col.table])
    return used


def picked_entities(layer: Layer) -> list[str]:
    """The entities of the layer whose rows a join picks (D-053), in layer order, each by the
    name the layer reads it by."""
    return list(dict.fromkeys(e.name for e in layer.entities if e.picked_by_join))


def _not_followed(tree: exp.Expr, scopes: list[Scope], read: list[Scope]) -> list[exp.Table]:
    """The tables that stand in the text and in no SELECT the trace reads, other than those of
    a CTE no query reads: what the trace cannot say the query does not read."""
    seen = {
        id(table)
        for scope in read
        for table in scope.tables
        if isinstance(scope.sources.get(table.alias_or_name), exp.Table | Scope)
    }
    kept = {id(scope) for scope in read}
    unread = {id(s.expression) for s in scopes if s.is_cte and id(s) not in kept}
    out = []
    for table in tree.find_all(exp.Table):
        node: exp.Expr | None = table
        while node is not None and id(node) not in unread:
            node = node.parent
        if id(table) not in seen and node is None:
            out.append(table)
    return out


@dataclass(frozen=True)
class _Reads:
    """Each table of the target of a join in a query, and what the conditions there say of it."""

    tables: list[tuple[Scope, str, exp.Table]]  # its SELECT, and its alias there
    # by the ``id`` of the table: the whole declared condition, once with each table of the source
    needs: dict[int, list[frozenset[str]]]
    texts: dict[int, str]  # each condition of the query, by its ``id``, as ``needs`` writes it
    partners: set[str]  # the aliases of the tables of the source

    def held(self, table: exp.Table) -> bool:
        """Whether the query holds the whole declared condition for this table."""
        texts = set(self.texts.values())
        return any(need <= texts for need in self.needs[id(table)])


def _reads(ref: str, resolver: _Resolver, model: Model) -> _Reads:
    """How the query of ``resolver`` reads the target of ``ref``."""
    names, scopes = resolver.names, resolver.scopes
    owner, relationship = model.relationships[ref]
    target = relationship.targets[0]
    label: dict[int, str] = {}
    tables: list[tuple[Scope, str, exp.Table]] = []
    others: dict[str, str] = {}  # the label of a table of the source -> its alias
    for scope in scopes:
        beside = joined(scope)
        for alias, source in scope.sources.items():
            if isinstance(source, exp.Table):
                name = label.setdefault(id(source), f"t{len(label)}")
                entity = names.table(source).entity
                if entity == target and alias in beside:
                    tables.append((scope, alias, source))
                elif entity == owner.id:
                    others[name] = alias
    texts: dict[int, str] = {}
    for scope in scopes:
        where = scope.expression.args.get("where")
        conditions = [j.args.get("on") for j in scope.find_all(exp.Join)]
        for condition in [*conditions, where.this if where is not None else None]:
            for part in conjuncts(condition) if condition is not None else ():
                columns: dict[int, Column] = {}
                for col in part.find_all(exp.Column):
                    resolver.column(scope, col)
                    table = label.get(id(resolver.source(scope, col.table)))
                    if table is not None and id(col) in resolver.direct:
                        columns[id(col)] = (table, resolver.direct[id(col)][1])
                text = _canonical(part, columns)
                if text is not None:
                    texts[id(part)] = text
    declared = [
        (part, _model_columns(part, names) or {})
        for part in conjuncts(sqlglot.parse_one(str(relationship.join)))
    ]
    needs: dict[int, list[frozenset[str]]] = {}
    for _, _, source in tables:
        for other in others:
            here = {target: label[id(source)], owner.id: other}
            parts = [
                _canonical(part, {k: (here[entity], f) for k, (entity, f) in columns.items()})
                for part, columns in declared
            ]
            needs.setdefault(id(source), []).append(frozenset(p for p in parts if p is not None))
        needs.setdefault(id(source), [])
    return _Reads(tables, needs, texts, set(others.values()))


def _keeps_unmet(reads: _Reads, scopes: list[Scope]) -> bool | None:
    """Whether the query keeps rows of the target of a join that no row of its source meets
    (D-066). Each table of the target that stands beside a table of the source in the whole
    condition of the join is followed on its own (``unmet``). None when no two tables hold the
    condition, or the walk does not read the query."""
    answers: list[bool | None] = []
    for scope, alias, table in reads.tables:
        if not reads.held(table):
            continue
        needs = reads.needs[id(table)]
        try:
            answers.append(Walk(scopes, reads.texts, needs, reads.partners).keeps(scope, alias))
        except Unfollowed:
            answers.append(None)
    if True in answers:
        return True
    return None if None in answers or not answers else False


def _picking_fields(ref: str, model: Model, names: _Names) -> tuple[list[str], set[str], set[str]]:
    """The fields of the target by which a join picks one of its rows, to name them; every column
    a condition may pick one by in another form (D-068); and those that name the thing the rows
    are of. The first are those the declared condition does not just compare with a field of the
    source, and all of them where it holds equalities alone. The second are the first with the
    fields of each declared key that do not name the thing; where the join holds equalities
    alone, all that do not. The thing is named by ``keys.version_of``, and by the fields of the
    equalities where a condition stands beside them. A nested field stands there as the column
    it is in."""
    relationship = model.relationships[ref][1]
    target = relationship.targets[0]
    same: set[str] = set()
    other: set[str] = set()
    for part in conjuncts(sqlglot.parse_one(str(relationship.join))):
        columns = _model_columns(part, names) or {}
        fields = {f.lower() for entity, f in columns.values() if entity == target}
        plain = isinstance(part, exp.EQ) and all(
            isinstance(side, exp.Column) for side in (part.this, part.expression)
        )
        (same if plain and len(fields) == 1 else other).update(fields)
    entity = model.entities[target]
    declared = {(f.path or f.name).lower() for f in entity.fields}
    thing = {f.lower() for f in entity.keys.version_of or []}
    if not other:
        return sorted(same), _columns_of(declared - thing), _columns_of(thing)
    keys = _keys(model)[target]
    if entity.keys.expected is not None:  # its primary key is known to repeat
        keys = [key for key in keys if key != {f.lower() for f in entity.keys.primary}]
    if any(key <= same for key in keys):
        return sorted(other), _columns_of(declared), _columns_of(same | thing)
    others = {field for key in keys for field in key} - same - thing
    return sorted(other), _columns_of(other | others), _columns_of(same | thing)


def _columns_of(fields: set[str]) -> set[str]:
    return {re.split(r"[.\[]", f, maxsplit=1)[0] for f in fields}


def _picked(
    layer: Layer,
    model: Model,
    tables: set[_Table],
    lost: set[_Table],
    joins: tuple[set[str], set[str]],
    conditions: by_role.Conditions,
    resolver: _Resolver,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """How the query reads each entity whose rows a join of the layer picks (D-062): what it
    is known to miss, and what cannot be told. ``joins`` holds the joins of the query as
    declared and otherwise, ``tables`` the tables it reads and ``lost`` those the trace does not
    follow. An entity the query does not read asks nothing. One it reads needs the join that
    picks its rows, as the layer declares it, and each table of it needs that join for itself
    (D-068). Without the entity the join comes from there is no such join. That is known when
    every table of the query is the table of an entity of the model and none may be the table of
    that entity. Nor is there one for a table with no condition on a field by which the join
    picks. The join in another form may pick the same rows or others; the trace does not compare
    conditions, so that is not known. Where each table has the join as declared, the query may
    still keep rows of the entity it leaves out (D-066)."""
    missing, unverified = set(), set()
    listed = {e.entity for e in layer.entities}
    read = {t.entity for t in tables}
    for entity in picked_entities(layer):
        refs = fan_out.joins_to(model, layer, entity)
        ref = refs[0] if len(refs) == 1 else None
        own = model.entities[entity].physical_name
        source = ref.partition(".")[0] if ref is not None else entity
        # a table read in a role says which: another role of its entity is not read there
        hidden = any(
            t.entity == entity or (_same_table(t.name, own) and not t.in_role) for t in lost
        )
        not_followed = f"the reference names {entity} in a part the trace does not follow"
        if entity not in read:
            # an entity the layer lists is read as its own item says, though the table is one
            if hidden:
                why = not_followed
            elif any(
                _same_table(t.name, own) and not (t.in_role or (t.by_id and t.entity in listed))
                for t in tables
            ):
                why = f"the reference names a table that {entity} and another entity describe"
            else:
                continue
            unverified.add(f"{ref or entity}: {why}")
            continue
        if ref is None or join_form(ref, model) != "condition":
            why = "no one join" if ref is None else "a join whose condition the trace cannot read"
            unverified.add(f"{ref or entity}: {entity} is read, and {why} picks its rows")
            continue
        described = any(
            _same_table(t.name, model.entities[source].physical_name) and not t.in_role
            for t in tables
        )
        if source not in read and not described and not lost and all(t.known for t in tables):
            missing.add(f"{ref}: {entity} is read, and {source} is not")
            continue
        reads = _reads(ref, resolver, model)
        picking, fields, thing = _picking_fields(ref, model, resolver.names)
        declared = _columns_of({(f.path or f.name).lower() for f in model.entities[entity].fields})
        others = [table for _, _, table in reads.tables if not reads.held(table)]
        alone = [
            table
            for table in others
            if resolver.names.table(table).sure
            and not conditions.may_pick(table, fields, thing, declared)
        ]
        if alone:
            again = " a second time" if len(alone) < len(reads.tables) else ""
            missing.add(
                f"{ref}: {entity} is read{again}, and no condition there is on a field by which "
                f"the join picks its rows ({', '.join(picking)})"
            )
        elif ref in joins[0] and not others:
            kept = _keeps_unmet(reads, resolver.scopes)
            rows = f"the rows of {entity} that no row of {source} meets"
            if kept is None:
                why = f"the trace cannot tell whether the query keeps {rows}"
                unverified.add(f"{ref}: {entity} is read, and {why}")
            elif kept:
                unverified.add(f"{ref}: {entity} is read, and the query keeps {rows}")
            elif hidden:
                unverified.add(f"{ref}: {not_followed}")
        elif source in read:
            unverified.add(
                f"{ref}: {entity} is read, and the join is not written as the layer declares it"
            )
        elif described:
            unverified.add(
                f"{ref}: {entity} is read, and the reference names a table that {source} and "
                "another entity describe"
            )
        else:
            unverified.add(
                f"{ref}: {entity} is read, and the reference also names a table the trace "
                "cannot attribute"
            )
    return tuple(sorted(missing)), tuple(sorted(unverified))


def _nothing_read(layer: Layer, model: Model) -> tuple[str, ...]:
    """What cannot be told of a text the trace reads no query in: whether it reads an entity
    whose rows a join picks (D-062)."""
    found = []
    for entity in picked_entities(layer):
        refs = fan_out.joins_to(model, layer, entity)
        found.append(
            f"{refs[0] if len(refs) == 1 else entity}: the trace cannot read the reference, so "
            f"it does not know whether {entity} is read"
        )
    return tuple(sorted(found))


def ruled_roles(layer: Layer) -> list[LayerEntity]:
    """The items of the layer that have a role and whose rows the current-row rule picks: a
    reference that reads one applies the rule (D-063, item 10)."""
    return [e for e in layer.entities if e.role and e.current_row_rule]


def ruled_entities(layer: Layer) -> list[LayerEntity]:
    """The items of the layer that have no role and whose rows the current-row rule picks, each of
    an entity the layer lists once: a reference that reads one applies the rule too (D-075)."""
    times = Counter(e.entity for e in layer.entities)
    return [
        e
        for e in layer.entities
        if e.role is None and e.current_row_rule and e.read_by_rule and times[e.entity] == 1
    ]


def _role_not_read(items: Iterable[LayerEntity]) -> tuple[str, ...]:
    """The same of the roles that a current-row rule picks the rows of."""
    why = "the trace cannot read the reference, so it does not know whether it is read"
    return tuple(sorted(f"{item.name}: {why}" for item in items))


def _described_twice(
    items: Iterable[LayerEntity], model: Model, layer: Layer, tables: set[_Table]
) -> tuple[str, ...]:
    """The same of the entities whose table the query names, where another entity describes it too
    and the name does not say which of the two is read. A table that is read as that of the entity
    itself is judged by ``by_role.rules``. An entity the model lacks, which the stage
    ``references`` names, has no table."""
    listed = {e.entity for e in layer.entities}
    return tuple(
        f"{item.entity}: the reference names a table that it and another entity describe"
        for item in items
        if (entity := model.entities.get(item.entity)) is not None
        and any(
            _same_table(t.name, entity.physical_name)
            and not (t.in_role and t.entity in (None, item.entity))
            and not (t.by_id and t.entity in listed)
            for t in tables
        )
    )


def _roles_of(layer: Layer, entity: str) -> str:
    """Why a table of an entity read in several roles says nothing by a name of its own."""
    named = ", ".join(e.name for e in layer.entities if e.entity == entity)
    return f"{entity}: it is read under a name that is none of its roles: {named}"


def trace(sql: str, layer: Layer, model: Model) -> Trace:
    """What ``sql`` uses of ``layer``, each entity by the name the layer reads it by. SQL that
    does not parse gives ``parsed=False``."""
    found = _trace(sql, layer, model, ruled_roles(layer))
    if not (items := ruled_entities(layer)):
        return found
    # read apart, so that what the trace says of the use of the layer stays as it is
    named = by_role.named_by_id(layer, items)
    ruled = [e for e in named.entities if e.entity in {item.entity for item in items}]
    seen = _trace(sql, named, model, ruled, by_id=True)
    return replace(found, entity_no_rule=seen.no_rule, entity_rule_unverified=seen.rule_unverified)


def _trace(
    sql: str, layer: Layer, model: Model, ruled: list[LayerEntity], by_id: bool = False
) -> Trace:
    """``trace`` with the items of the layer whose current-row rule is asked about. ``by_id`` says
    that these have the id of their entity as a role, which the query does not know: a table that
    may be another one is then not taken for theirs."""
    written, files = layer, model
    model, layer = roles.view(files, written)
    said = names = _Names.of(files, in_full=by_id)

    def unread() -> Trace:
        nothing, no_rule = _nothing_read(layer, model), _role_not_read(ruled)
        return Trace(parsed=False, unverified=nothing, rule_unverified=no_rule)

    try:
        tree = sqlglot.parse_one(sql)
    except Exception:  # SQL sqlglot cannot read; the error text may quote literals
        return unread()
    constants.mark_uuids(tree, sql)
    # the model is read case-insensitively, so quoting and case carry no meaning here
    for ident in tree.find_all(exp.Identifier):
        ident.set("this", ident.name.lower())
        ident.set("quoted", False)
    unnamed: tuple[str, ...] = ()
    if by_id:
        in_full.shorten(tree, in_full.Tables(said.full_name, said.may_have))
    read_as = said.read_as if by_id else said.entity_of
    by_role.mark_rules(tree, written, said.entity_of, said.is_table_of, read_as)
    if written.reads_by_role:
        unnamed = by_role.bind(tree, written, said.entity_of, said.named)
        names = _Names.of(model)
    _mark_bare_names(tree)
    try:
        qualified = qualify(
            tree.copy(),
            schema=names.schema,
            validate_qualify_columns=False,
            quote_identifiers=False,
            identify=False,
        )
    except Exception:  # a column the schema does not know: trace as written, attribute less
        qualified = tree
    try:
        every = traverse_scope(qualified)
        scopes = _read_scopes(every)
    except Exception:  # also two tables of one SELECT under one alias
        return unread()
    resolver = _Resolver(names, scopes)

    tables: set[str] = set()
    unknown: set[str] = set()
    named: set[_Table] = set()
    for scope in scopes:
        for source in scope.sources.values():
            if isinstance(source, exp.Table):
                table = names.table(source)
                named.add(table)
                if table.entity is not None:
                    tables.add(table.entity)
                elif not table.in_role:
                    unknown.add(source.name.lower())

    # a projection of a derived table or CTE is read only when an outer query names it
    used: set[Column] = set()
    unresolved = 0
    for scope in scopes:
        skip = _projection_columns(scope) if _derived(scope) else set()
        for col in scope.columns:
            if id(col) in skip:
                continue
            resolver.column(scope, col)
            if id(col) in resolver.unresolved:
                unresolved += 1
            used |= resolver.lineage.get(id(col), frozenset())

    direct: set[str] = set()
    for scope in scopes:
        for condition in _conditions(scope):
            for part in conjuncts(condition):
                canonical = _canonical(part, resolver.direct)
                if canonical is not None:
                    direct.add(canonical)
    predicates: set[str] = set()
    for scope in scopes:
        for node in scope.find_all(exp.Predicate, exp.Not):
            canonical = _canonical(node, resolver.passthrough)
            if canonical is not None:
                predicates.add(canonical)

    layer_entities = {e.entity for e in layer.entities}
    as_declared, otherwise = [], []
    for ref in layer.join_names:
        if join_form(ref, model) != "condition":
            continue  # not evaluated: never counted, never a zero
        source_id, _, key = ref.partition(".")
        rel = next(r for r in model.entities[source_id].relationships if r.key == key)
        target = rel.targets[0]
        if source_id not in tables or target not in tables:
            continue
        parts = _layer_condition(str(rel.join), names)
        if parts is not None and set(parts) <= direct:
            as_declared.append(ref)
        else:
            otherwise.append(ref)

    concepts, not_evaluated = [], []
    for concept in layer.concepts or []:
        form = concept_form(concept)
        if form not in EVALUATED_FORMS:
            not_evaluated.append(concept.id)
            continue
        if form == "field":
            entity_id, _, name = (concept.field or "").partition(".")
            base = names.column(entity_id, name)
            if base is not None and base in used:
                concepts.append(concept.id)
            continue
        parts = _layer_condition(concept.predicate or "", names)
        if parts is not None and set(parts) <= predicates:
            concepts.append(concept.id)

    aggs: set[tuple[type[exp.Expr], bool]] = set()
    for scope in scopes:
        for node in scope.find_all(exp.AggFunc):
            aggs.add((type(node), isinstance(node.this, exp.Distinct)))
    measures = [m.id for m in layer.measures or [] if _measure_used(m, used, aggs, names)]
    repeats = {*_repeated(scopes, resolver, names, layer, model)}
    with contextlib.suppress(RecursionError):  # too deep to read written flat
        repeats |= _repeated_distinct(scopes, names, layer, model)
        if scopes:
            repeats |= _repeated_behind(scopes[-1], names, layer, model)
    dropped = _dropped(scopes, resolver, names, layer, model)
    unpicked: tuple[str, ...] = ()
    unverified: tuple[str, ...] = ()
    no_rule: tuple[str, ...] = ()
    rule_unverified: tuple[str, ...] = ()
    if unnamed and not by_id:
        pass  # the item is an error, and which rows it reads is not known
    elif not every:  # a statement that is no query
        unverified, rule_unverified = _nothing_read(layer, model), _role_not_read(ruled)
    elif ruled or picked_entities(layer):
        conditions = by_role.Conditions(qualified, every, scopes, resolver)
        lost = {names.table(t) for t in _not_followed(qualified, every, scopes)}
        joins = (set(as_declared), set(otherwise))
        unpicked, unverified = _picked(
            layer,
            model,
            named,
            lost,
            joins,
            conditions,
            resolver,
        )
        no_rule, rule_unverified = by_role.rules(
            *(ruled, scopes, conditions, resolver, read_as, said.is_table_of),
            in_doubt=lambda table: by_id and not names.table(table).sure,
        )
        hidden = [e for e in ruled if any(t.in_role and t.entity == e.name for t in lost)]
        rule_unverified += tuple(f"{e.name}: {by_role.HIDDEN}" for e in hidden)
        if by_id:
            rule_unverified += _described_twice(ruled, files, layer, named | lost)
    # an entity the layer reads in roles only is read by none of them, not outside the layer
    outside = tables - layer_entities - {e.entity for e in written.entities}
    return Trace(
        parsed=True,
        entities=tuple(sorted(tables & layer_entities)),
        fields=tuple(sorted(f"{e}.{f}" for e, f in used)),
        joins_as_declared=tuple(sorted(as_declared)),
        joins_otherwise=tuple(sorted(otherwise)),
        concepts=tuple(sorted(concepts)),
        concepts_not_evaluated=tuple(sorted(not_evaluated)),
        measures_weak=tuple(sorted(measures)),
        repeated=tuple(sorted(repeats)),
        dropped=dropped,
        unpicked=unpicked,
        unverified=unverified,
        no_role=tuple(_roles_of(written, entity) for entity in unnamed),
        no_rule=no_rule,
        rule_unverified=tuple(sorted(rule_unverified)),
        outside_layer=tuple(sorted(outside)),
        unknown_tables=len(unknown),
        unresolved=unresolved,
    )


# Coverage over a corpus ---------------------------------------------------------------------

KINDS = ("entity", "join", "concept", "measure")
LABELS = {"entity": "entity", "join": "join", "concept": "concept", "measure": "measure (weak)"}


def enforced(kind: str, form: str) -> bool:
    """Whether D-023 asks a reviewed layer for a reason when no passing item uses the element:
    entities, joins the trace evaluates, field concepts and measures."""
    if kind == "join":
        return form == "condition"
    if kind == "concept":
        return form == "field"
    return True


@dataclass(frozen=True)
class Element:
    kind: str
    id: str
    evaluated: bool = True
    form: str = ""
    items: int = 0
    passing: int = 0
    references: tuple[str, ...] = ()
    as_declared: int = 0
    otherwise: int = 0
    # of the passing items, those whose reference read no row (report only)
    passing_no_row: int = 0

    @property
    def as_written(self) -> bool:
        return self.kind == "concept" and self.form == "predicate"

    @property
    def label(self) -> str:
        return f"{LABELS[self.kind]} {self.id}" + (" (as written)" if self.as_written else "")

    @property
    def enforced(self) -> bool:
        return self.evaluated and enforced(self.kind, self.form)


def parse_label(label: str) -> tuple[str, str]:
    """(kind, id) of a label written by ``Element.label``."""
    kind = label.split(" ", 1)[0]
    rest = label[len(LABELS.get(kind, kind)) + 1 :]
    return kind, rest.split(" ", 1)[0]


@dataclass(frozen=True)
class Coverage:
    elements: tuple[Element, ...]
    unresolved_items: int

    @property
    def evaluated(self) -> list[Element]:
        return [e for e in self.elements if e.evaluated]

    @property
    def not_exercised(self) -> list[Element]:
        """No item uses it (predicate concepts are listed apart, as not found as written)."""
        return [e for e in self.evaluated if e.items == 0 and not e.as_written]

    @property
    def not_found_as_written(self) -> list[Element]:
        return [e for e in self.evaluated if e.items == 0 and e.as_written]

    @property
    def no_passing_item(self) -> list[Element]:
        """Some item uses it, no passing item does."""
        return [e for e in self.evaluated if e.items > 0 and e.passing == 0]

    @property
    def tested(self) -> list[Element]:
        return [e for e in self.evaluated if e.passing > 0]

    @property
    def tested_by_no_row_only(self) -> list[Element]:
        """Tested, and the reference of every passing item that uses it read no row."""
        return [e for e in self.tested if e.passing_no_row == e.passing]

    @property
    def not_evaluated(self) -> list[Element]:
        return [e for e in self.elements if not e.evaluated]

    def summary(self) -> dict[str, Any]:
        """The ``coverage`` key of last-run.json: model identifiers and counts only."""
        exercised = [e for e in self.evaluated if e.items > 0]
        return {
            "elements": len(self.evaluated),
            "exercised": len(exercised),
            "not_exercised": [e.label for e in self.not_exercised],
            "not_found_as_written": [e.label for e in self.not_found_as_written],
            "no_passing_item": [e.label for e in self.no_passing_item],
            "tested": [e.label for e in self.tested],
            "tested_by_no_row_only": [e.label for e in self.tested_by_no_row_only],
            "not_evaluated": [f"{e.label} ({e.form})" for e in self.not_evaluated],
            "unresolved_items": self.unresolved_items,
        }


def uses(t: Trace, kind: str) -> tuple[str, ...]:
    return {
        "entity": t.entities,
        "join": t.joins,
        "concept": t.concepts,
        "measure": t.measures_weak,
    }[kind]


def references(
    layer: Layer, kind: str, element_id: str, origin: Callable[[str], str] = str
) -> tuple[str, ...]:
    """Other layer keys that name an element, so that an element no item uses is not read as
    unused. Joins that name an entity are elements of their own and are left out. ``origin``
    gives the entity id or relationship key a role or a join between roles stands for: a rollup
    names its hierarchy by it."""
    out: list[str] = []
    measures = layer.measures or []
    if kind == "entity":
        prefix = f"{origin(element_id)}."
        named = re.compile(rf"(?<![\w.-]){re.escape(element_id)}\.")
        for m in measures:
            out += [
                f"rollup of measure {m.id} ({r.hierarchy})"
                for r in m.rollups or []
                if r.hierarchy.startswith(prefix)
            ]
        for c in layer.concepts or []:
            text = " ".join(
                [
                    c.field or "",
                    c.predicate or "",
                    *(c.distinct or []),
                    (c.values_table.entity or "") if c.values_table else "",
                ]
            )
            if named.search(text) or (c.values_table and c.values_table.entity == element_id):
                out.append(f"concept {c.id}")
        for m in measures:
            if m.grain.entity == element_id or named.search(m.expression):
                out.append(f"measure {m.id}")
    elif kind == "join":
        out += [
            f"rollup of measure {m.id}"
            for m in measures
            for r in m.rollups or []
            if r.hierarchy == origin(element_id)
        ]
    elif kind == "concept":
        out += [
            f"default filter of entity {e.entity}"
            for e in layer.entities
            if element_id in (e.default_filters or [])
        ]
        out += [
            f"rollup of measure {m.id} (suppressed)"
            for m in measures
            for r in m.rollups or []
            if r.suppressed == element_id
        ]
        out += [f"applied by measure {m.id}" for m in measures if m.applies == element_id]
    else:
        out += [f"companion of measure {m.id}" for m in measures if m.companion == element_id]
    return tuple(sorted(set(out)))


def forms(layer: Layer, model: Model) -> list[tuple[str, str, str]]:
    """(kind, id, form) of every element of the layer, in layer order. An item is named by its
    role, and a join by the role of its source (D-053, item 9)."""
    model, layer = roles.view(model, layer)
    out = [("entity", e.entity, "") for e in layer.entities]
    out += [("join", j, join_form(j, model)) for j in layer.join_names]
    out += [("concept", c.id, concept_form(c)) for c in layer.concepts or []]
    out += [("measure", m.id, "") for m in layer.measures or []]
    return out


def evaluated(kind: str, form: str) -> bool:
    if kind == "join":
        return form == "condition"
    if kind == "concept":
        return form in EVALUATED_FORMS
    return True


def coverage(
    layer: Layer,
    model: Model,
    traced: Iterable[tuple[str, Trace]],
    no_row: Iterable[bool] | None = None,
    expected_empty: Iterable[bool] | None = None,
) -> Coverage:
    """For every element of the layer, the items whose reference uses it and how many of those
    pass; ``traced`` holds (outcome, trace of the reference) per item, and ``no_row``, in the
    same order, whether the reference of the item is known to have read no row.
    ``expected_empty`` says, in the same order, whether the item is marked ``expect: empty``:
    such a pass compared no value and is not counted among the passing items (D-043)."""
    model, layer = roles.view(model, layer)
    rows = list(traced)
    empty = list(no_row) if no_row is not None else [False] * len(rows)
    marked = list(expected_empty) if expected_empty is not None else [False] * len(rows)
    rows = [
        ("pass by expect: empty" if outcome == "pass" and mark else outcome, t)
        for (outcome, t), mark in zip(rows, marked, strict=True)
    ]
    elements = []
    for kind, element_id, form in forms(layer, model):
        ok = evaluated(kind, form)
        using = [
            (outcome, t, none_read)
            for (outcome, t), none_read in zip(rows, empty, strict=True)
            if ok and element_id in uses(t, kind)
        ]
        outcomes = [outcome for outcome, _, _ in using]
        elements.append(
            Element(
                kind,
                element_id,
                ok,
                form,
                len(using),
                outcomes.count("pass"),
                references(layer, kind, element_id, model.origin),
                as_declared=sum(1 for _, t, _ in using if element_id in t.joins_as_declared),
                otherwise=sum(1 for _, t, _ in using if element_id in t.joins_otherwise),
                passing_no_row=sum(1 for o, _, none_read in using if o == "pass" and none_read),
            )
        )
    unresolved = sum(1 for _, t in rows if not t.parsed or t.unresolved)
    return Coverage(tuple(elements), unresolved)


def difference(consumer: Trace | None, reference: Trace) -> str:
    """What only one side uses, for an item that does not pass; model identifiers only."""
    if consumer is None:
        return "the consumer gave no SQL"
    if not consumer.parsed:
        return "the consumer's SQL does not parse"
    if not reference.parsed:
        return "the reference does not parse"

    def joins(t: Trace) -> set[str]:
        return {f"{j} (as declared)" for j in t.joins_as_declared} | {
            f"{j} (otherwise, weak)" for j in t.joins_otherwise
        }

    parts = []
    for side, mine, theirs in (
        ("consumer only", consumer, reference),
        ("reference only", reference, consumer),
    ):
        found = []
        for name, a, b in (
            (
                "entities",
                set(mine.entities) | set(mine.outside_layer),
                set(theirs.entities) | set(theirs.outside_layer),
            ),
            ("fields", set(mine.fields), set(theirs.fields)),
            ("joins", joins(mine), joins(theirs)),
            ("concepts", set(mine.concepts), set(theirs.concepts)),
        ):
            extra = sorted(a - b)
            if extra:
                found.append(f"{name} {', '.join(extra)}")
        if found:
            parts.append(f"{side}: " + "; ".join(found))
    if consumer.no_role:
        parts.append("the consumer names no role: " + "; ".join(consumer.no_role))
    if consumer.outside_layer:
        parts.append("the consumer leaves the layer: " + ", ".join(consumer.outside_layer))
    if consumer.unknown_tables:
        parts.append(f"the consumer names {consumer.unknown_tables} table(s) not in the model")
    return " | ".join(parts) or "nothing the trace can see"
