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

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from factmodel.core import derived, fan_out, roles
from factmodel.equivalence import by_role
from factmodel.equivalence.by_role import spelled
from factmodel.equivalence.unmet import STRICT, Unfollowed, Walk, conjuncts, joined
from factmodel.model import joins as join_text
from factmodel.model.loader import Model
from factmodel.model.types import Concept, Layer, LayerEntity, Measure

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

    @classmethod
    def of(cls, model: Model) -> "_Names":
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
            entities, fields, schema, {e: x.physical_name for e, x in model.entities.items()}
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
        entity = self.entities.get(name)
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
        gives the table."""
        said = node.meta.get(by_role.SAID)
        return said.entity if isinstance(said, _Table) else self.entities.get(node.name.lower())

    def is_table_of(self, node: exp.Table, entity: str) -> bool:
        """Whether a table of this name is that of ``entity``, by its id or its physical name,
        which another entity may have too."""
        written = ".".join(part.name for part in node.parts)
        return self.entity_of(node) == entity or _same_table(written, self.physical[entity])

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
    conditions: list[exp.Expr],
    base: dict[int, Column],
    names: _Names,
    keys: Keys,
    summed_again: bool = False,
) -> dict[str, list[frozenset[str]]]:
    """Entity -> the sets of its columns for each value of which this SELECT keeps at most one
    of its rows. An empty set: at most one row in all, or in each group. ``conditions`` are those
    its rows meet, and ``base`` the columns that are one of a table it reads. Two forms are read:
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
    for condition in conditions:
        for part in conjuncts(condition):
            found = _one_per_group(part, base, names, keys)
            if found is not None:
                out.setdefault(found[0], []).append(found[1])
    return out


def _one_per_group(
    part: exp.Expr, base: dict[int, Column], names: _Names, keys: Keys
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
    if not isinstance(column, exp.Column) or id(column) not in base:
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


def _summed_again(
    scope: Scope, scopes: list[Scope], carried: frozenset[str], distinct: bool = False
) -> bool:
    """An outer query reads an output of this scope named in ``carried`` (one that holds the
    aggregate of a measure) into a SUM, AVG or COUNT of its own, directly or through outer
    queries that pass it on: the groups of this scope are added up again, so each row its joins
    repeat counts once per group. ``distinct``: into one over DISTINCT values too."""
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
                if kind is None or kind[0] not in ADDING or (kind[1] and not distinct):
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
            if _summed_again(outer, scopes, passed, distinct):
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


# what a SELECT may hold and still pass each row of its tables and joins on
_PASSING = {"with_", "expressions", "from_", "joins", "where", "windows", "order", "hint", "locks"}


def _passes(source: Scope) -> bool:
    """Whether a derived table or CTE only passes columns of its tables and joins on: no
    DISTINCT, GROUP BY, aggregate, window function, set operation or LIMIT. A named WINDOW that
    no function uses is none, nor is the MAX or MIN of several values, which SQLite reads for one
    row. A function the SQL reader does not know may be an aggregate, unless a column stands
    beside it."""
    select = source.expression
    if not isinstance(select, exp.Select) or not select.args.get("from_"):
        return False
    if any(value for name, value in select.args.items() if name not in _PASSING):
        return False
    for node in source.find_all(exp.AggFunc, exp.Window, exp.Anonymous):
        if isinstance(node, exp.Window) and node.arg_key == "windows":
            continue
        if isinstance(node, exp.Max | exp.Min) and node.expressions:
            continue
        if not isinstance(node, exp.Anonymous) or _kind(node) is not None:
            return False
    if not any(p.find(exp.Anonymous) for p in select.selects):
        return True
    return any(
        not isinstance(col.find_ancestor(exp.Anonymous, exp.Select), exp.Anonymous)
        for p in select.selects
        for col in p.find_all(exp.Column)
    )


def _same_value(node: exp.Expr) -> exp.Expr:
    """The expression without what keeps two different values different: parentheses, ``+ 0`` and
    its like, a cast to an integer or to text of any length."""
    while True:
        kept = node.this if isinstance(node, exp.Paren) else _kept(node)
        if kept is None:
            return node
        if isinstance(node, exp.Cast | exp.TryCast):
            to = node.to
            whole = to.this in exp.DataType.INTEGER_TYPES
            if not whole and (to.this not in exp.DataType.TEXT_TYPES or to.expressions):
                return node
        node = kept


def _strict_columns(node: object) -> Iterator[exp.Column]:
    """The columns that make the value NULL when they are NULL."""
    if isinstance(node, exp.Column):
        yield node
    elif isinstance(node, (exp.Paren, *STRICT)):
        for value in node.args.values():
            for inner in value if isinstance(value, list) else [value]:
                yield from _strict_columns(inner)


Place = tuple[int, str, str]  # (id of the SELECT's scope, alias in it, column), lower case
# nodes an expression written out over its queries may hold: a CTE that names a column twice
# doubles it at each level
_WIDEST = 3000


class _Rows:
    """The tables and conditions the rows of one SELECT come from: its own, and those of each
    derived table and CTE it reads that only passes columns on, through any number of levels
    (``deep``), or that passes one base table on row for row (``_plain``)."""

    def __init__(self, scope: Scope, names: _Names, deep: bool) -> None:
        self.names = names
        self.queries: list[Scope] = []  # the SELECT itself first
        self.tables: dict[tuple[int, str], str] = {}  # (scope, alias) -> entity
        self.passed: dict[tuple[int, str], Scope] = {}
        self.picked: set[tuple[int, str]] = set()  # queries joined by a key each gives once
        self._facts: list[tuple[_Spot, Scope, exp.Expr]] | None = None
        self._there: set[tuple[int, str]] | None = None
        self._named: dict[tuple[int, str], exp.Expr | None] = {}  # (scope, output) -> expanded
        self.twice = False  # one entity named twice: which row a column means is not known
        todo = [scope]
        while todo:
            query = todo.pop()
            if any(query is q for q in self.queries):
                self.twice = True
                continue
            self.queries.append(query)
            for alias, (_, source) in query.selected_sources.items():
                if isinstance(source, exp.Table):
                    entity = names.entities.get(source.name.lower())
                    if entity is not None:
                        self.twice |= entity in self.tables.values()
                        self.tables[id(query), alias] = entity
                elif isinstance(source, Scope) and (
                    _plain(source, names) is not None or (deep and _passes(source))
                ):
                    self.passed[id(query), alias] = source
                    todo.append(source)

    def conditions(self) -> list[exp.Expr]:
        return [condition for query in self.queries for condition in _conditions(query)]

    def _projection(self, scope: Scope, col: exp.Column) -> tuple[Scope, exp.Expr] | None:
        """What a column of a derived table or CTE that is read through stands for in it."""
        source = self.passed.get((id(scope), col.table))
        inner = source.expression if source is not None else None
        if source is None or not isinstance(inner, exp.Select):
            return None
        name = col.name.lower()
        for select in inner.selects:
            if select.alias_or_name.lower() == name:
                return source, select.unalias()
        return None

    def expand(self, scope: Scope, node: exp.Expr) -> exp.Expr | None:
        """A copy of the node with each column written as entity.field, lower case, and the
        expression a derived table or CTE names in place of its name. None when a column is not
        one of a table these rows come from, or the text grows past ``_WIDEST`` nodes."""
        copy, size = node.copy(), 0
        for col in list(copy.find_all(exp.Column)):
            entity = self.tables.get((id(scope), col.table))
            new: exp.Expr | None = None
            if entity is not None:
                if self.names.column(entity, col.name) is not None:
                    new = exp.column(col.name.lower(), table=entity.lower())
            elif (found := self._projection(scope, col)) is not None:
                source, inner = found
                key = (id(source), col.name.lower())
                if key not in self._named:
                    whole = None if inner.find(exp.Query) else self.expand(source, inner)
                    if isinstance(whole, exp.Binary) and not isinstance(_bare(whole), exp.Column):
                        whole = exp.paren(whole, copy=False)
                    self._named[key] = whole
                known = self._named[key]
                new = known.copy() if known is not None else None
            if new is None:
                return None
            size += 1 if isinstance(new, exp.Column) else sum(1 for _ in new.walk())
            if size > _WIDEST:
                return None
            if col is copy:
                return new
            col.replace(new)
        return copy

    def columns(self) -> dict[int, Column]:
        """The column nodes of these queries that are one column of an entity, unchanged."""
        out: dict[int, Column] = {}
        for query in self.queries:  # an inner query after the one it stands in
            for col in query.expression.find_all(exp.Column):
                found = self.expand(query, col)
                base = (
                    self.names.column(found.table, found.name)
                    if isinstance(found, exp.Column)
                    else None
                )
                if base is not None:
                    out[id(col)] = base
                elif col.table in query.selected_sources:
                    out.pop(id(col), None)
        return out

    def place(self, scope: Scope, col: exp.Column) -> Place | None:
        """Where a column is read, behind the queries that pass it on."""
        while (id(scope), col.table) in self.passed:
            found = self._projection(scope, col)
            inner = _same_value(found[1]) if found is not None else None
            if found is None or not isinstance(inner, exp.Column):
                return None
            scope, col = found[0], inner
        return (id(scope), col.table, col.name.lower()) if col.table else None

    def spots(self) -> list["_Spot"]:
        """Where the conditions of these queries stand: each WHERE, and each ON with the table its
        join adds and those before it. The ON of a SEMI or ANTI JOIN is not read."""
        out = []
        for query in self.queries:
            args = query.expression.args
            if args.get("where"):
                out.append(_Spot(query, args["where"].this))
            first = args["from_"].this.alias_or_name if args.get("from_") else ""
            before = [first]
            for join in args.get("joins") or []:
                added, side = join.this.alias_or_name, (join.side or "").upper()
                if join.args.get("on") and (join.kind or "").upper() not in ("SEMI", "ANTI"):
                    out.append(_Spot(query, join.args["on"], side, added, frozenset(before)))
                before.append(added)
        return out

    def implied(
        self, query: Scope, part: exp.Expr, seen: set[int]
    ) -> Iterator[tuple[Scope, exp.Expr]]:
        """A condition that holds, and what it says of the queries it reads through: ``f = 1``
        where a CTE writes ``CASE WHEN <condition> THEN 1 ELSE 0 END AS f``, or ``f`` alone.
        ``seen``: the parts read before, each read once."""
        if id(part) in seen:
            return
        seen.add(id(part))
        yield query, part
        wanted: exp.Expr | None = None
        read: exp.Expr = part
        if isinstance(part, exp.EQ | exp.NullSafeEQ):
            for value, other in ((part.this, part.expression), (part.expression, part.this)):
                if isinstance(other, exp.Literal | exp.Boolean):
                    read, wanted = value.unnest(), other
        elif isinstance(part, exp.Is) and isinstance(part.expression, exp.Boolean):
            read, wanted = part.this.unnest(), part.expression
        found = self._projection(query, read) if isinstance(read, exp.Column) else None
        if found is not None:
            query, read = found[0], found[1].unnest()
        if wanted is None or (isinstance(wanted, exp.Boolean) and wanted.this is True):
            if read is not part and isinstance(read, exp.Predicate | exp.And | exp.Column):
                for inner in conjuncts(read):
                    yield from self.implied(query, inner, seen)
                return
            wanted = wanted or exp.true()
        branch = read.args["ifs"][0] if isinstance(read, exp.Case) else read
        if not isinstance(branch, exp.If) or (isinstance(read, exp.Case) and read.this):
            return
        if isinstance(read, exp.Case) and len(read.args["ifs"]) != 1:
            return
        other = read.args.get("default") if isinstance(read, exp.Case) else read.args.get("false")
        constant = other is None or isinstance(other, exp.Literal | exp.Boolean | exp.Null)
        if branch.args.get("true") == wanted and constant and other != wanted:
            for inner in conjuncts(branch.this):
                yield from self.implied(query, inner, seen)

    def facts(self) -> list[tuple["_Spot", Scope, exp.Expr]]:
        """Each part of a condition with the place it stands in, and the query its columns are
        named in. What a flag column says is read only where the condition holds in each row."""
        if self._facts is None:
            self._facts, seen = [], set[int]()
            for spot in self.spots():
                for part in conjuncts(spot.condition):
                    parts = (
                        [(spot.query, part)] if spot.side else self.implied(spot.query, part, seen)
                    )
                    self._facts += [(spot, query, inner) for query, inner in parts]
        return self._facts

    def _present(self) -> set[tuple[int, str]]:
        """The tables that have a row in each row that is kept: a condition that holds there is
        never true for a NULL of theirs."""
        if self._there is not None:
            return self._there
        there: set[tuple[int, str]] = set()
        size = -1
        while size != len(there):
            size = len(there)
            for spot, query, part in self.facts():
                if not spot.holds("", there):
                    continue
                values: list[object] = []
                asked = part.this.unnest() if isinstance(part, exp.Not) else part
                if asked is not part and isinstance(asked, exp.In) and asked.args.get("query"):
                    continue  # NULL NOT IN (<no row>) is true
                if isinstance(asked, exp.Is):
                    if isinstance(part, exp.Not) == isinstance(asked.expression, exp.Null):
                        values = [asked.this]
                elif isinstance(asked, exp.In | exp.Between):
                    values = [asked.this]
                elif isinstance(asked, exp.Binary) and isinstance(asked, exp.Predicate):
                    nulls = isinstance(asked, exp.NullSafeEQ | exp.NullSafeNEQ)
                    values = [] if nulls else [asked.this, asked.expression]
                todo = [(query, col) for value in values for col in _strict_columns(value)]
                seen: set[Place] = set()
                while todo:
                    scope, col = todo.pop()
                    if (id(scope), col.table, col.name) in seen:
                        continue
                    seen.add((id(scope), col.table, col.name))
                    there.add((id(scope), col.table))
                    found = self._projection(scope, col)
                    if found is not None:
                        todo += [(found[0], c) for c in _strict_columns(found[1])]
        self._there = there
        return there

    def _equal(
        self, more: Iterable[tuple[Scope, exp.Expr]] = ()
    ) -> tuple[dict[Place, set[Place]], dict[Place, set[Place]], set[Place]]:
        """Column -> the columns that hold its value wherever it holds one; the same, but only
        where the other holds one too; and the columns held equal to one constant, or to a value of
        an outer query. Read from WHERE, ON and the conditions in ``more``."""
        steps: dict[Place, set[Place]] = {}
        loose: dict[Place, set[Place]] = {}
        fixed: set[Place] = set()
        there = self._present()
        own = [(_Spot(query, part), query, part) for query, part in more]
        bounds: set[tuple[Place, exp.Expr, bool]] = set()  # column, value, whether it is the least
        for spot, query, part in [*self.facts(), *own]:
            here = joined(query)
            if isinstance(part, exp.GTE | exp.LTE):  # ``x >= 1 AND x <= 1``
                sides = (_same_value(part.this), _same_value(part.expression))
                for (col, other), least in zip((sides, sides[::-1]), (True, False), strict=True):
                    if not isinstance(col, exp.Column) or not isinstance(other, exp.Literal):
                        continue
                    start, least = self.place(query, col), least == isinstance(part, exp.GTE)
                    if start is not None and spot.holds(col.table, there):
                        bounds.add((start, other, least))
                        if (start, other, not least) in bounds:
                            fixed.add(start)
            for left, right in _one_value(part):
                for col, other in ((left, right), (right, left)):
                    if not isinstance(col, exp.Column) or col.table not in here:
                        continue
                    start = self.place(query, col)
                    if start is None:
                        continue
                    holds = spot.holds(col.table, there)
                    # an ORDER BY in a subquery may name its output, with no table
                    read = [
                        c
                        for c in other.find_all(exp.Column)
                        if c.table or c.find_ancestor(exp.Order) is None
                    ]
                    if all(c.table and c.table not in here for c in read) and (
                        not read or query is self.queries[0]
                    ):
                        if holds:
                            fixed.add(start)
                    elif isinstance(other, exp.Column):
                        end = self.place(query, other)
                        if end is not None:
                            loose.setdefault(start, set()).add(end)
                            if holds:
                                steps.setdefault(start, set()).add(end)
        return steps, loose, fixed

    def _known(
        self, held: set[Place], coalesced: list[list[Place]], keys: Keys, equal: Any
    ) -> Callable[[Place], bool]:
        """Whether one value of what is held leaves one value of a column of a row that is there:
        it is held itself or equal to one that is, or its row is known by a key."""
        steps, loose, _ = equal
        at = {place: entity for place, entity in self.tables.items()}

        def equals(place: Place) -> set[Place]:
            seen, todo = {place}, [place]
            while todo:
                for other in steps.get(todo.pop(), ()):
                    if other not in seen:
                        seen.add(other)
                        todo.append(other)
            return seen

        def known(place: Place, asked: frozenset[tuple[int, str]] = frozenset()) -> bool:
            same = equals(place)
            if same & held:
                return True
            near = same | {end for start in same for end in loose.get(start, ())}
            for places in coalesced:
                first = next((n for n, p in enumerate(places) if p in same), None)
                if first is not None and all(p in near for p in places[:first]):
                    return True
            for query, alias, _ in same:
                entity = at.get((query, alias))
                if entity is None or (query, alias) in asked:
                    continue
                now = asked | {(query, alias)}
                if any(
                    key and all(known((query, alias, name), now) for name in key)
                    for key in keys[entity]
                ):
                    return True
            return False

        return known

    def at(self, entity: str) -> tuple[int, str] | None:
        return next((place for place, e in self.tables.items() if e == entity), None)

    def one_per(self, keys: Keys, scopes: list[Scope]) -> dict[str, list[frozenset[str]]]:
        """Entity -> the sets of its columns for each value of which the conditions keep at most
        one of its rows (as ``_one_row``), beyond the form that one reads: a key held equal to one
        value, in part or whole, and a key held equal to an output that has one key for each
        group (``_one_key``), also through a tuple or a join."""
        out: dict[str, list[frozenset[str]]] = {}
        _, _, fixed = self._equal()
        for place, entity in self.tables.items():
            for key in keys[entity]:
                pinned = {name for name in key if (*place, name) in fixed}
                if pinned:
                    out.setdefault(entity, []).append(key - pinned)
        there = self._present()
        for spot, query, part in self.facts():
            pairs: list[tuple[exp.Expr, Scope, str, Place | None]] = []
            sides = [(part.this, part.args.get("query"))] if isinstance(part, exp.In) else []
            if isinstance(part, exp.EQ):
                sides = [(part.this, part.expression), (part.expression, part.this)]
            for left, right in sides:
                inner = right.unnest() if isinstance(right, exp.Subquery) else right
                if isinstance(inner, exp.Select):
                    source = next((x for x in scopes if x.expression is inner), None)
                    names = left.expressions if isinstance(left, exp.Tuple) else [left]
                    if source is not None and len(names) == len(inner.selects):
                        outputs = [x.alias_or_name for x in inner.selects]
                        pairs += [(n, source, o, None) for n, o in zip(names, outputs, strict=True)]
                elif isinstance(right, exp.Column) and (where := self.place(query, right)):
                    table = next(q for q in self.queries if id(q) == where[0])
                    named = table.selected_sources.get(where[1])
                    if named is not None and isinstance(named[1], Scope):
                        pairs.append((left, named[1], where[2], where))
            for left, source, output, read in pairs:
                col = _same_value(left)
                if not isinstance(col, exp.Column) or not spot.holds(col.table, there):
                    continue
                base = self.expand(query, col)
                if not isinstance(base, exp.Column):
                    continue
                if (of := self.names.entities.get(base.table)) is None:
                    continue
                first = [
                    known[2]
                    for other, scope, fact in self.facts()
                    if other == spot or not other.side
                    for c in _is_first(fact)
                    if read is not None
                    and (known := self.place(scope, c)) is not None
                    and known[:2] == read[:2]
                ]
                found = _one_key(source, output, base, first, self.names, keys)
                if found is not None:
                    out.setdefault(of, []).append(found)
                    if read is not None:
                        self.picked.add(read[:2])
        return out

    def alone(self, declared: list[fan_out.Edge], keys: Keys) -> bool:
        """Whether nothing but the declared joins can repeat a row: these lead to every entity, and
        any other query or table is joined by columns of which it holds each value once
        (``_once``). Asked after ``one_per``."""
        led = {next(iter(self.tables.values()))} if self.tables else set()
        for _ in declared:
            led |= {
                end for e in declared if {e.source, e.target} & led for end in (e.source, e.target)
            }
        if led != set(self.tables.values()):
            return False
        steps, _, fixed = self._equal()
        for query in self.queries:
            for alias, (_, source) in query.selected_sources.items():
                at = (id(query), alias)
                if at in self.tables or at in self.passed or at in self.picked:
                    continue
                pairs = [(start, end) for start, ends in steps.items() for end in ends]
                tied = {
                    one[2]
                    for start, end in pairs
                    for one, other in ((start, end), (end, start))
                    if one[:2] == at != other[:2]
                }
                tied |= {place[2] for place in fixed if place[:2] == at}
                once = _once(source, self.names, keys) if isinstance(source, Scope) else []
                if not any(names <= tied for names in once):
                    return False
        return True

    def fields(self, query: Scope, node: exp.Expr, entity: str) -> str | None:
        """The column of ``entity`` that has the value of this column in each row it is in."""
        at, col = self.at(entity), _same_value(node)
        place = self.place(query, col) if isinstance(col, exp.Column) else None
        if at is None or place is None:
            return None
        if place[:2] == at:
            return place[2]
        steps, _, _ = self._equal()
        for start in steps:
            seen, todo = {start}, [start]
            while start[:2] == at and todo:
                for end in steps.get(todo.pop(), ()):
                    if end not in seen:
                        seen.add(end)
                        todo.append(end)
            if place in seen and start[:2] == at:
                return start[2]
        return None

    def empty(self, keys: Keys) -> set[str]:
        """The entities of which WHERE keeps only the empty rows of an outer join, as in ``LEFT JOIN
        l ON l.x = i.y WHERE l.x IS NULL``: such a join repeats nothing. The column is one the
        ON holds equal to another, or stands in a key, so a row that is there has a value in it."""
        out: set[str] = set()
        for query in self.queries:
            where = query.expression.args.get("where")
            for part in conjuncts(where.this) if where is not None else ():
                if not isinstance(part, exp.Is) or not isinstance(part.expression, exp.Null):
                    continue
                scope: Scope | None = query
                col = part.this
                while scope is not None and isinstance(col, exp.Column):
                    if self._left_out(scope, col, keys):
                        out |= self._under(scope, col.table)
                    scope, col = self._projection(scope, col) or (None, None)
        return out

    def _left_out(self, scope: Scope, col: exp.Column, keys: Keys) -> bool:
        """Whether an outer join of this SELECT may leave the table of the column empty, and a row
        of that table has a value in it."""
        for spot in self.spots():
            left_out = (spot.side in ("LEFT", "FULL") and spot.added == col.table) or (
                spot.side in ("RIGHT", "FULL") and col.table in spot.before
            )
            if spot.query is not scope or not left_out:
                continue
            base = self.expand(scope, col)
            at = self.names.column(base.table, base.name) if isinstance(base, exp.Column) else None
            if at is not None and any(at[1].lower() in key for key in keys[at[0]]):
                return True
            for part in conjuncts(spot.condition):
                sides = (part.this, part.expression) if isinstance(part, exp.EQ) else ()
                if any(_bare(side) == col for side in sides):
                    return True
        return False

    def _under(self, scope: Scope, alias: str) -> set[str]:
        """The entities read under one name of a SELECT."""
        source = self.passed.get((id(scope), alias))
        if source is None:
            entity = self.tables.get((id(scope), alias))
            return {entity} if entity is not None else set()
        return {e for name in source.selected_sources for e in self._under(source, name)}

    def _grouping(self, node: exp.Expr | None) -> tuple[list[list[exp.Expr]], bool]:
        """What parts the rows an aggregate adds, once for each set of groups: the PARTITION BY of
        its window or the GROUP BY of the SELECT, and whether it is a GROUP BY. A ROLLUP or a CUBE
        gives a total of all, which parts nothing."""
        select = self.queries[0].expression
        outer = node.parent if node is not None else None
        while isinstance(outer, exp.Filter | exp.IgnoreNulls | exp.RespectNulls):
            outer = outer.parent
        if isinstance(outer, exp.Window):
            return [_partition(outer, select)], False
        group = select.args.get("group")
        if group is None:
            return [[]], False
        if any(group.args.get(k) for k in ("rollup", "cube", "totals")):
            return [[]], True
        by, sets = [], list(group.args.get("grouping_sets") or [])
        for e in group.expressions:
            if isinstance(e, exp.GroupingSets):
                sets.append(e)
            else:
                by.append(e)
        if group.args.get("all") and isinstance(select, exp.Select):
            outputs = [s.unalias() for s in select.selects]
            by += [s for s in outputs if next(_aggregate_nodes(s), None) is None]
        if len(sets) > 1:
            return [[]], True
        return [[*by, *([e] if e else [])] for e in (sets[0].expressions if sets else [None])], True

    def grouped(self, entity: str, fields: frozenset[str], keys: Keys) -> bool:
        """Whether each group of the SELECT holds one value of each of these columns."""
        return self.one_in_each_group(None, entity, [fields], keys, again=False)

    def one_in_each_group(
        self,
        node: exp.Expr | None,
        entity: str,
        wanted: Iterable[frozenset[str]],
        keys: Keys,
        again: bool,
    ) -> bool:
        """Whether the rows this aggregate adds hold at most one row of ``entity``: what parts them
        leaves one value of each field of one of ``wanted``, as a column of the entity, as one the
        conditions hold equal to it, or by the key of a row that leads to it, or a condition holds
        the field equal to one value. ``again``: an outer query adds up the groups, so a window, or
        groups of one fixed row, count it more than once. With no ``node`` the SELECT is asked."""
        scope, at = self.queries[0], self.at(entity)
        if at is None:
            return False
        sets, grouping = self._grouping(node)
        if again and not grouping and any(sets):
            return False  # a window gives its sum on every row
        having = scope.expression.args.get("having") if grouping and not again else None
        if having is not None and any(_one_row_counted(p) for p in conjuncts(having.this)):
            return True
        equal = self._equal(_own_conditions(node, self) if node is not None else ())
        for by in sets:
            held = set() if again and by else set(equal[2])
            coalesced: list[list[Place]] = []
            todo = list(by)
            while todo:
                e = _same_value(todo.pop())
                if isinstance(e, exp.Tuple):
                    todo += e.expressions
                    continue
                found = self._projection(scope, e) if isinstance(e, exp.Column) else None
                at_scope = scope
                if found is not None and isinstance(_same_value(found[1]), exp.Coalesce):
                    at_scope, e = found[0], _same_value(found[1])
                columns = [e.this, *e.expressions] if isinstance(e, exp.Coalesce) else [e]
                places = []
                for column in columns:
                    col = _same_value(column)
                    place = self.place(at_scope, col) if isinstance(col, exp.Column) else None
                    if place is None:
                        break
                    places.append(place)
                if places:
                    coalesced.append(places)
            known = self._known(held, coalesced, keys, equal)
            if not any(key and all(known((*at, name)) for name in key) for key in wanted):
                return False
        return True


@dataclass(frozen=True)
class _Spot:
    """A WHERE, or the ON of a join: ``side`` is that of an outer join, which adds ``added`` to
    the tables ``before``."""

    query: Scope
    condition: exp.Expr
    side: str = ""
    added: str = ""
    before: frozenset[str] = frozenset()

    def holds(self, alias: str, there: set[tuple[int, str]]) -> bool:
        """Whether the condition is true in each row that is kept and holds a row of ``alias``;
        with no alias, in each row that is kept."""
        full = {alias} | {name for query, name in there if query == id(self.query)}
        added, before = self.added in full, bool(self.before & full)
        return {"": True, "LEFT": added, "RIGHT": before}.get(self.side, added and before)


def _one_row_counted(part: exp.Expr) -> bool:
    """Whether a HAVING condition keeps the groups of one row, as ``COUNT(*) = 1`` does."""
    count, value = part.this, part.args.get("expression")
    if isinstance(part, exp.EQ | exp.GTE | exp.GT) and isinstance(count, exp.Literal):
        count, value = value, count
    elif not isinstance(part, exp.EQ | exp.LTE | exp.LT):
        return False
    whole = isinstance(count, exp.Count) and isinstance(count.this, exp.Star | exp.Literal)
    most = 2 if isinstance(part, exp.LT | exp.GT) else 1
    return whole and isinstance(value, exp.Expr) and _literal(value, most)


def _once(source: Scope, names: _Names, keys: Keys) -> list[set[str]]:
    """The sets of outputs of a query of which it gives each set of values once: those of its GROUP
    BY or its DISTINCT, a key of the one table it reads, the MIN or MAX of such a key per group, or
    none where it gives one row. Empty when the text does not show any."""
    select = source.expression
    if not isinstance(select, exp.Select):
        return []
    limit = select.args.get("limit")
    if isinstance(limit, exp.Limit) and _literal(limit.expression, 1):
        return [set()]
    group = select.args.get("group")
    if group is not None and any(
        group.args.get(k) for k in ("rollup", "cube", "grouping_sets", "totals", "all")
    ):
        return []
    outputs = {s.unalias(): s.alias_or_name.lower() for s in select.selects}
    out = []
    if group is not None:
        by = {outputs.get(e) for e in group.expressions}
        if None not in by:
            out.append({name for name in by if name is not None})
    elif select.args.get("distinct"):
        out.append(set(outputs.values()))
    elif outputs and all(isinstance(s, exp.AggFunc) and not s.expressions for s in outputs):
        return [set()]
    # each row of the one table gives at most one row here, and is in one group
    rows = _Rows(source, names, deep=True)
    if rows.twice or len(rows.tables) != 1 or select.find(exp.Lateral, exp.Unnest, exp.UDTF):
        return out
    if any(
        (id(q), a) not in {*rows.tables, *rows.passed}
        for q in rows.queries
        for a in q.selected_sources
    ):
        return out
    entity = next(iter(rows.tables.values()))
    held: dict[str, str] = {}
    for node, name in outputs.items():
        least = isinstance(node, exp.Min | exp.Max) and not node.expressions
        base = rows.expand(source, node.this if least else node)
        found = names.column(base.table, base.name) if isinstance(base, exp.Column) else None
        if found is not None and (group is None or frozenset({found[1].lower()}) in keys[entity]):
            held[found[1].lower()] = name
    return out + [{held[f] for f in key} for key in keys[entity] if key <= set(held)]


def _one_value(part: exp.Expr) -> Iterator[tuple[exp.Expr, exp.Expr]]:
    """The two sides a condition holds equal, also written as an IN of one value or a BETWEEN of
    twice the same, and each pair of two tuples."""
    left: exp.Expr
    right: exp.Expr
    if isinstance(part, exp.EQ | exp.NullSafeEQ):
        left, right = _same_value(part.this), _same_value(part.expression)
    elif isinstance(part, exp.In) and len(set(part.expressions)) == 1:
        left, right = _same_value(part.this), _same_value(part.expressions[0])
    elif isinstance(part, exp.In) and isinstance(part.args.get("query"), exp.Query | exp.Subquery):
        query = part.args["query"].unnest()
        single = isinstance(query, exp.Select) and not query.args.get("group")
        limit = query.args.get("limit")
        if isinstance(limit, exp.Limit) and _literal(limit.expression, 1):
            pass
        elif not single or not all(
            isinstance(s.unalias(), exp.AggFunc) and not s.unalias().expressions
            for s in query.selects
        ):
            return
        left, right = _same_value(part.this), query
    elif isinstance(part, exp.Between) and part.args["low"] == part.args["high"]:
        left, right = _same_value(part.this), _same_value(part.args["low"])
    else:
        return
    if isinstance(left, exp.Tuple) and isinstance(right, exp.Tuple):
        for one, other in zip(left.expressions, right.expressions, strict=False):
            yield _same_value(one), _same_value(other)
        return
    if isinstance(left, exp.Any | exp.All) or isinstance(right, exp.Any | exp.All):
        return  # equal to one of several values
    yield left, right


def _own_conditions(node: exp.Expr, rows: _Rows) -> list[tuple[Scope, exp.Expr]]:
    """What holds in each row whose value an aggregate adds: its FILTER, and the condition of a CASE
    that gives no value, or 0 to a sum, in the other rows."""
    scope = rows.queries[0]
    parts: list[exp.Expr] = []
    if isinstance(node.parent, exp.Filter):
        parts += conjuncts(node.parent.expression.this)
    value = node.this if isinstance(node, exp.AggFunc) else next(iter(node.expressions), None)
    if isinstance(value, exp.Distinct) and len(value.expressions) == 1:
        value = value.expressions[0]
    value = value.unnest() if isinstance(value, exp.Expr) else None
    branch, other = value, None
    if isinstance(value, exp.Case):
        branch = value.args["ifs"][0] if len(value.args["ifs"]) == 1 and not value.this else None
        other = value.args.get("default")
    elif isinstance(value, exp.If):
        other = value.args.get("false")
    empty = other is None or isinstance(other, exp.Null)
    if isinstance(branch, exp.If) and (empty or (isinstance(node, exp.Sum) and _literal(other, 0))):
        parts += conjuncts(branch.this)
    seen: set[int] = set()
    return [found for part in parts for found in rows.implied(scope, part, seen)]


def _partition(window: exp.Window, select: exp.Expr) -> list[exp.Expr]:
    """The PARTITION BY of a window, its own or that of the named WINDOW it uses."""
    by = list(window.args.get("partition_by") or [])
    for named in select.args.get("windows") or []:
        if window.alias and named.name.lower() == window.alias.lower():
            by += named.args.get("partition_by") or []
    return by


def _is_first(part: exp.Expr) -> list[exp.Column]:
    """The column a condition holds to 1, or to at most 1, as the number of a row."""
    bound = 2 if isinstance(part, exp.LT) else 1
    if isinstance(part, exp.EQ | exp.LTE | exp.LT) and _literal(part.expression, bound):
        return [part.this] if isinstance(part.this, exp.Column) else []
    if isinstance(part, exp.EQ) and _literal(part.this, 1):
        return [part.expression] if isinstance(part.expression, exp.Column) else []
    return []


def _one_key(
    source: Scope,
    output: str,
    wanted: exp.Column,
    numbered: list[str],
    names: _Names,
    keys: Keys,
) -> frozenset[str] | None:
    """The columns of an entity for each value of which an output of a query holds at most one
    value of ``wanted``, the key of that entity: the MIN or MAX of the key for each group, the key
    of the row a ROW_NUMBER numbers 1 (``numbered``: the outputs an outer query holds to 1), or the
    key with LIMIT 1. A column its WHERE ties to an outer query by ``=`` counts as grouped."""
    select = source.expression
    entity = names.entities.get(wanted.table)
    if not isinstance(select, exp.Select) or entity is None:
        return None
    if frozenset({wanted.name}) not in keys[entity]:
        return None
    outputs = {s.alias_or_name.lower(): s.unalias() for s in select.selects}
    node = outputs.get(output.lower())
    if node is None or len(outputs) != len(select.selects):
        return None
    node = _same_value(node)
    rows = _Rows(source, names, deep=True)
    if rows.twice:
        return None
    if isinstance(node, exp.Column) and node.table in source.selected_sources:
        inner = source.selected_sources[node.table][1]
        if isinstance(inner, Scope) and (id(source), node.table) not in rows.passed:
            if select.args.get("joins"):
                return None  # another table may repeat the key
            first = [
                c.name.lower()
                for spot, at, part in rows.facts()
                if at is source and not spot.side
                for c in _is_first(part)
                if c.table == node.table
            ]
            return _one_key(inner, node.name, wanted, first, names, keys)
    group = select.args.get("group")
    by: list[exp.Expr] = []
    if isinstance(node, exp.Min | exp.Max) and not node.expressions:
        sets, _ = rows._grouping(None)
        if len(sets) != 1 or (group is not None and not sets[0]):
            return None
        by, node = sets[0], _same_value(node.this)
    elif group is not None:
        return None
    else:
        limit = select.args.get("limit")
        windows = [outputs.get(name) for name in numbered]
        qualify_ = select.args.get("qualify")
        for part in conjuncts(qualify_.this) if qualify_ is not None else ():
            if isinstance(part, exp.EQ) and _literal(part.expression, 1):
                windows.append(part.this)
            for col in _is_first(part):
                windows.append(outputs.get(col.name.lower()))
        window = next(
            (w for w in windows if isinstance(w, exp.Window) and isinstance(w.this, exp.RowNumber)),
            None,
        )
        if window is not None:
            by = _partition(window, select)
        elif not isinstance(limit, exp.Limit) or not _literal(limit.expression, 1):
            return None
    base = rows.expand(source, node)
    if base != wanted:
        return None
    here = joined(source)
    for spot, query, part in rows.facts():
        for left, right in _one_value(part) if not spot.side and query is source else ():
            for mine, other in ((left, right), (right, left)):
                read = list(other.find_all(exp.Column))
                outer = read and all(c.table and c.table not in here for c in read)
                if outer and isinstance(mine, exp.Column) and mine.table in here:
                    by.append(mine)
    fields = [rows.fields(source, column, entity) for column in by]
    return None if None in fields else frozenset(f for f in fields if f is not None)


def _both(*found: dict[str, list[frozenset[str]]]) -> dict[str, list[frozenset[str]]]:
    return {entity: [x for f in found for x in f.get(entity, [])] for f in found for entity in f}


def _over_distinct(node: exp.Expr) -> bool:
    """Whether the aggregate is a SUM, AVG or TOTAL over DISTINCT values. Over repeated rows it
    counts equal values of two rows of the grain once, so it is no answer for the plain sum."""
    kind = _kind(node)
    if kind is None or kind[0] not in (exp.Sum, exp.Avg):
        return False
    return kind[1] or any(isinstance(e, exp.Distinct) for e in node.expressions)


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
        for node in _aggregate_nodes(tree):
            columns = _model_columns(node, names)
            kind = _kind(node)
            if columns and kind is not None and _over_distinct(node):
                out.add((kind[0], frozenset(columns[id(c)] for c in _value_columns(node))))
    return out


def _selects(scope: Scope) -> list[exp.Expr]:
    return scope.expression.selects if isinstance(scope.expression, exp.Select) else []


def _starless(every: list[Scope], names: _Names) -> list[Scope]:
    """The scopes of a copy of the query in which each ``*`` that was left names its columns, and
    each column its table: a CTE with two columns of one name, as ``SELECT *`` over a join gives,
    is not written out before. Of two columns of one name the first is taken."""
    try:
        copy = traverse_scope(every[-1].expression.copy())
    except Exception:  # what the first reading took and a second does not
        return every

    def held(source: object) -> list[str] | None:
        if isinstance(source, exp.Table):
            return list(names.fields.get(source.name.lower(), {})) or None
        found = (
            [s.alias_or_name.lower() for s in _selects(source)] if isinstance(source, Scope) else []
        )
        return None if not found or "*" in found else found

    for scope in copy:  # an inner query before the one that reads it
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        sources = {alias: held(source) for alias, (_, source) in scope.selected_sources.items()}
        for col in scope.columns:
            if not col.table and not isinstance(col.this, exp.Star):
                having = [
                    a
                    for a, columns in sources.items()
                    if columns is None or col.name.lower() in columns
                ]
                if len(having) == 1:
                    col.set("table", exp.to_identifier(having[0]))
        out: list[exp.Expr] = []
        for item in select.selects:
            star = item if isinstance(item, exp.Star) else item.this if item.is_star else None
            of = [item.table] if isinstance(item, exp.Column) and item.table else list(sources)
            columns = [(alias, sources.get(alias)) for alias in of]
            if (
                not isinstance(star, exp.Star)
                or star.args.get("replace")
                or star.args.get("rename")
            ):
                out.append(item)
                continue
            if any(known is None for _, known in columns):
                out.append(item)
                continue
            left_out = {e.name.lower() for e in star.args.get("except_") or []}
            taken = {s.alias_or_name.lower() for s in out}
            for alias, known in columns:
                for name in known or []:
                    if name not in taken and name not in left_out:
                        taken.add(name)
                        out.append(exp.alias_(exp.column(name, table=alias), name))
        select.set("expressions", out)
    return traverse_scope(copy[-1].expression)


def _repeated(
    scopes: list[Scope], every: list[Scope], names: _Names, layer: Layer, model: Model
) -> tuple[str, ...]:
    """Measures the query aggregates in a SELECT whose own joins, written as declared, repeat
    the rows of the measure's grain (D-029). Read scope by scope: the aggregate, both ends of
    the join and its condition stand in one SELECT, on base tables. A derived table or CTE that
    only passes columns on is read as if its tables, joins and conditions stood in the SELECT that
    reads it (``_Rows``, D-079). A join condition is compared with casts and
    ``+ 0`` taken off, an aggregate by the columns whose values it adds (not those a CASE
    tests). A join whose many side this SELECT keeps to one row per join key, or per group,
    repeats nothing. A join that states source rows known to meet more than one target row
    repeats the rows of its source too (D-056), unless this SELECT keeps the target to one row
    for each value the join holds it equal to, or per group, by a key the model does not say
    repeats (``_keys``). A formula is not reported for an aggregate that a measure of its own
    declares at a grain nothing repeats here (``_sums_its_own_rows``). A SUM, AVG or TOTAL over
    DISTINCT values is held against a measure like the plain one, unless a formula of the layer
    holds it with DISTINCT itself, or its rows hold one row of the grain
    (``_Rows.one_in_each_group``, D-079). Anything else (another
    derived table, a table of an outer query, COUNT(*), one entity named twice) is not
    evaluated and never reported."""
    wanted = [(m, _aggregates(m, names)) for m in layer.measures or [] if fan_out.row_sensitive(m)]
    candidates, _ = fan_out.edges(model, layer.join_names)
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
    if any(isinstance(s, exp.Star) or s.is_star for q in every for s in _selects(q)):
        every = _starless(every, names)
        scopes = _read_scopes(every)
    keys = _keys(model)
    of_distinct = _distinct_sums(layer, names)
    found: set[str] = set()
    for scope in scopes:
        select = scope.expression
        if not isinstance(select, exp.Select):
            continue
        if next(_aggregate_nodes(scope), None) is None:
            continue
        rows = _Rows(scope, names, deep=True)
        if rows.twice:
            rows = _Rows(scope, names, deep=False)
        if rows.twice:
            continue
        parts: set[str] = set()
        for query in rows.queries:
            for condition in _conditions(query):
                for part in conjuncts(condition):
                    expanded = rows.expand(query, part)
                    if expanded is not None:
                        parts.add(spelled(_bare(expanded)))
        entities = set(rows.tables.values())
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
        base, held = rows.columns(), rows.conditions()
        more = rows.one_per(keys, every)
        for entity in rows.empty(keys):
            more.setdefault(entity, []).append(frozenset())
        # what one row for each key is worth ends where another query beside it repeats the rows
        sure = rows.alone(declared, keys)
        kept = [_one_row(select, held, base, names, keys, summed_again=x) for x in (False, True)]
        kept = [_both(k, more) if sure else k for k in kept]
        for entity in entities if sure else ():
            # what the groups leave one value of parts the rows no further
            kept[0][entity] = [
                frozenset(f for f in fields if not rows.grouped(entity, frozenset({f}), keys))
                for fields in [*kept[0].get(entity, []), *keys[entity]]
                if fields not in keys[entity] or rows.grouped(entity, fields, keys)
            ]
        alone, again = (_still_repeating(declared, k, many_columns, shared_columns) for k in kept)
        for node in _aggregate_nodes(scope):
            kind, distinct = _kind(node), _over_distinct(node)
            if kind is None or not (distinct or fan_out.changed_by_a_repeat(node)):
                continue
            value = rows.expand(scope, node)
            if value is None:
                continue
            columns = frozenset(
                column
                for c in _value_columns(value)
                if (column := names.column(c.table, c.name)) is not None
            )
            if distinct:
                if (kind[0], columns) in of_distinct:
                    continue
                kind = (kind[0], False)
            outputs = frozenset(
                s.alias_or_name.lower() for s in select.selects if any(n is node for n in s.walk())
            )
            summed_again = _summed_again(scope, scopes, outputs)
            joins = again if summed_again else alone
            own_rows = _sums_its_own_rows((kind, columns), wanted, joins)
            for measure, aggregates in wanted:
                if (kind, columns) not in aggregates or measure.grain.entity not in entities:
                    continue
                if own_rows and measure.aggregation == "none":
                    continue
                refs = fan_out.repeating(measure.grain.entity, joins)
                # the average of one value is that value, however often its row stands there
                average = kind[0] is exp.Avg and not _summed_again(scope, scopes, outputs, True)
                if refs and (distinct or average):
                    grain = measure.grain
                    one = [frozenset(f.lower() for f in grain.fields), *keys[grain.entity]]
                    if rows.one_in_each_group(node, grain.entity, one, keys, summed_again):
                        continue
                if refs:
                    found.add(f"{measure.id} over {', '.join(refs)}")
    return tuple(sorted(found))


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


def _role_not_read(items: Iterable[LayerEntity]) -> tuple[str, ...]:
    """The same of the roles that a current-row rule picks the rows of."""
    why = "the trace cannot read the reference, so it does not know whether it is read"
    return tuple(sorted(f"{item.name}: {why}" for item in items))


def _roles_of(layer: Layer, entity: str) -> str:
    """Why a table of an entity read in several roles says nothing by a name of its own."""
    named = ", ".join(e.name for e in layer.entities if e.entity == entity)
    return f"{entity}: it is read under a name that is none of its roles: {named}"


def trace(sql: str, layer: Layer, model: Model) -> Trace:
    """What ``sql`` uses of ``layer``, each entity by the name the layer reads it by. SQL that
    does not parse gives ``parsed=False``."""
    written, files = layer, model
    model, layer = roles.view(files, written)
    said = names = _Names.of(files)
    ruled = ruled_roles(written)

    def unread() -> Trace:
        nothing, no_rule = _nothing_read(layer, model), _role_not_read(ruled)
        return Trace(parsed=False, unverified=nothing, rule_unverified=no_rule)

    try:
        tree = sqlglot.parse_one(sql)
    except Exception:  # SQL sqlglot cannot read; the error text may quote literals
        return unread()
    # the model is read case-insensitively, so quoting and case carry no meaning here
    for ident in tree.find_all(exp.Identifier):
        ident.set("this", ident.name.lower())
        ident.set("quoted", False)
    unnamed: tuple[str, ...] = ()
    by_role.mark_rules(tree, written, said.entity_of, said.is_table_of)
    if written.reads_by_role:
        unnamed = by_role.bind(tree, written, said.entity_of, said.named)
        names = _Names.of(model)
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
    repeated = _repeated(scopes, every, names, layer, model)
    dropped = _dropped(scopes, resolver, names, layer, model)
    unpicked: tuple[str, ...] = ()
    unverified: tuple[str, ...] = ()
    no_rule: tuple[str, ...] = ()
    rule_unverified: tuple[str, ...] = ()
    if unnamed:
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
            ruled, scopes, conditions, resolver, said.entity_of, said.is_table_of
        )
        hidden = [e for e in ruled if any(t.in_role and t.entity == e.name for t in lost)]
        rule_unverified += tuple(f"{e.name}: {by_role.HIDDEN}" for e in hidden)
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
        repeated=repeated,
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
