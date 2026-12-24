"""Which joins of a layer repeat the rows of an entity, and so can change a measure (D-029).

Files only. A join repeats the rows of the entity on its "one" side: the target of a
``many_to_one``, the source of a ``one_to_many``, both ends of a ``many_to_many`` or an
``unknown``. A ``many_to_one`` or ``one_to_one`` that states source rows known to meet more
than one target row repeats the rows of its source too (D-056). An entity is also repeated
when an entity reached from it through the joins is repeated further on (two children of one
parent repeat each other). A self-reference and a target set are not evaluated: they are
listed apart, never counted as safe.

A measure can also stand at the wrong end of such a join: its grain is one entity, and every
value it aggregates is of another, whose rows the join repeats (D-064, ``at_another_grain``).
"""

from collections.abc import Iterable
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from factmodel.model import joins as conditions
from factmodel.model.loader import Model
from factmodel.model.types import Layer, Measure

# an aggregation a repeated row changes; min, max and count_distinct never change
ROW_SENSITIVE = ("sum", "count", "avg")
# the aggregates of a formula no repeated row changes, beside any aggregate over DISTINCT values
# (D-029, item 2, and D-060, item 10)
_NEVER_CHANGED = (
    exp.Min,
    exp.Max,
    exp.ArgMin,
    exp.ArgMax,
    exp.AnyValue,
    exp.LogicalAnd,
    exp.LogicalOr,
    exp.ApproxDistinct,
    exp.Hll,
)
# an aggregate a dialect spells with a name of its own, read as the one it computes: SQLite's
# TOTAL is a sum that gives 0.0 over no rows
DIALECT_AGGREGATES: dict[str, tuple[type[exp.Expr], bool]] = {"total": (exp.Sum, False)}
# what only tests the columns under it: a sum or a count over it counts rows, not their values
_TESTS = (exp.Predicate, exp.Connector, exp.Not, exp.CountIf)


@dataclass(frozen=True)
class Edge:
    ref: str
    source: str
    target: str
    cardinality: str
    # the model states source rows that meet more than one target row (D-056)
    repeats_source: bool = False


def edges(model: Model, refs: Iterable[str]) -> tuple[list[Edge], list[str]]:
    """The joins that can be evaluated, and the refs of those that cannot."""
    found: list[Edge] = []
    skipped: list[str] = []
    for ref in refs:
        pair = model.relationships.get(ref)
        if pair is None:
            continue
        source, rel = pair
        if len(rel.targets) != 1 or rel.targets[0] == source.id:
            skipped.append(ref)
            continue
        stated = rel.rows_with_more_than_one is not None
        found.append(Edge(ref, source.id, rel.targets[0], rel.cardinality, stated))
    return found, skipped


def repeats(entity: str, edge: Edge) -> bool:
    """Whether joining across ``edge`` gives more than one row for a row of ``entity``."""
    if entity not in (edge.source, edge.target):
        return False
    if edge.cardinality in ("many_to_many", "unknown"):
        return True
    if edge.repeats_source and entity == edge.source:
        return True
    if edge.cardinality == "many_to_one":
        return entity == edge.target
    if edge.cardinality == "one_to_many":
        return entity == edge.source
    return False


@dataclass(frozen=True)
class Repeat:
    """A join that repeats rows on the way from a grain: ``multiplier`` is the entity at the
    far end of the join, the one that holds more than one row for a row of the near end."""

    ref: str
    multiplier: str


def repeats_from(entity: str, found: Iterable[Edge]) -> list[Repeat]:
    """The joins that repeat the rows of ``entity``, directly or further on, each with the
    entity whose rows multiply them."""
    all_edges = list(found)
    out: dict[str, Repeat] = {}
    seen = {entity}
    todo = [entity]
    while todo:
        current = todo.pop()
        for edge in all_edges:
            if current not in (edge.source, edge.target):
                continue
            other = edge.target if current == edge.source else edge.source
            if other in seen:
                continue
            if repeats(current, edge):
                out.setdefault(edge.ref, Repeat(edge.ref, other))
            seen.add(other)
            todo.append(other)
    return [out[ref] for ref in sorted(out)]


def repeating(entity: str, found: Iterable[Edge]) -> list[str]:
    """Refs of the joins that repeat the rows of ``entity``, directly or further on."""
    return [r.ref for r in repeats_from(entity, found)]


def changed_by_a_repeat(node: exp.Expr) -> bool:
    """Whether a repeated row changes this aggregate. It does not change MIN, MAX, the value
    MIN_BY or MAX_BY picks, ANY_VALUE, a logical AND or OR, an approximate distinct count, or
    an aggregate over DISTINCT values, ordered or not. Any other aggregate counts as changed.
    A function the SQL reader does not know as an aggregate is not one here, but for the names
    in ``DIALECT_AGGREGATES``."""
    if isinstance(node, exp.Anonymous):
        known = str(node.this).lower() in DIALECT_AGGREGATES
        return known and not any(isinstance(e, exp.Distinct) for e in node.expressions)
    if not isinstance(node, exp.AggFunc):
        return False
    if isinstance(node, _NEVER_CHANGED):
        return node.args.get("count") is not None  # MAX_BY(x, y, 3) lists three rows
    over = node.this
    while isinstance(over, exp.Order | exp.Limit):
        over = over.this
    return not isinstance(over, exp.Distinct)


def row_sensitive(measure: Measure) -> bool:
    """Whether a repeated row changes the measure. A formula (``none``) is sensitive when it
    holds an aggregate a repeated row changes; with no aggregate it is a value read at its
    grain."""
    if measure.aggregation in ROW_SENSITIVE:
        return True
    if measure.aggregation != "none":
        return False
    try:
        tree = sqlglot.parse_one(measure.expression)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return True  # a formula that does not read is not counted as safe
    return any(changed_by_a_repeat(n) for n in tree.find_all(exp.AggFunc, exp.Anonymous))


def measures(model: Model, layer: Layer) -> dict[str, list[str]]:
    """Measure id -> the joins of the layer that repeat the rows of its grain, for every
    measure a repeated row changes. A measure no join repeats is not in the map."""
    found, _ = edges(model, layer.joins or [])
    out: dict[str, list[str]] = {}
    for measure in layer.measures or []:
        if not row_sensitive(measure):
            continue
        refs = repeating(measure.grain.entity, found)
        if refs:
            out[measure.id] = refs
    return out


@dataclass(frozen=True)
class Answer:
    """What a layer states about one join that repeats one of its measures."""

    measure: str
    join: str
    multiplier: str  # the entity whose rows multiply the rows of the measure's grain
    concepts: tuple[str, ...] = ()  # required ``distinct`` concepts on the multiplier
    hazards: tuple[str, ...] = ()  # hazards the measure names that apply to the join
    not_required: tuple[str, ...] = ()  # ``distinct`` concepts on it that are not required

    @property
    def answered(self) -> bool:
        return bool(self.concepts or self.hazards)

    @property
    def text(self) -> str:
        """The answer in words: the concept first, the hazard where there is no concept."""
        if self.concepts:
            return f"required concept {', '.join(self.concepts)}"
        if self.hazards:
            return f"hazard {', '.join(self.hazards)}"
        if self.not_required:
            return f"no answer (concept {', '.join(self.not_required)} present, not required)"
        return "no answer"


def _distinct_on(layer: Layer, entity: str) -> tuple[list[str], list[str]]:
    """Ids of the layer's ``distinct`` concepts whose every field belongs to ``entity``:
    those marked ``required: true``, and the others."""
    required: list[str] = []
    others: list[str] = []
    for concept in layer.concepts or []:
        fields = concept.distinct or []
        if fields and all(f.partition(".")[0] == entity for f in fields):
            (required if concept.required else others).append(concept.id)
    return sorted(required), sorted(others)


def _named(model: Model, measure: Measure, applies_to: set[str]) -> tuple[str, ...]:
    """The active hazards the measure names that apply to one of ``applies_to``."""
    return tuple(
        sorted(
            hazard_id
            for hazard_id in measure.hazards or []
            if (hazard := model.hazards.get(hazard_id)) is not None
            and hazard.status == "active"
            and applies_to & set(hazard.applies_to)
        )
    )


def answers(model: Model, layer: Layer) -> list[Answer]:
    """One entry for each measure a repeated row changes and each join of the layer that
    repeats the rows of its grain, in the order of the measures and then of the join refs.

    An answer is a concept of the layer with ``distinct`` on the entity whose rows multiply,
    marked ``required: true``; where there is none, an active hazard the measure names whose
    ``applies_to`` holds the join or that entity. Files only: it says that an answer is
    stated, not that the answer removes the repetition. ``fact status``, ``fact lookup
    --layer``, the equivalence report and the gate (D-060) all read this list."""
    found, _ = edges(model, layer.joins or [])
    out: list[Answer] = []
    for measure in layer.measures or []:
        if not row_sensitive(measure):
            continue
        for repeat in repeats_from(measure.grain.entity, found):
            required, others = _distinct_on(layer, repeat.multiplier)
            out.append(
                Answer(
                    measure.id,
                    repeat.ref,
                    repeat.multiplier,
                    tuple(required),
                    _named(model, measure, {repeat.ref, repeat.multiplier}),
                    tuple(others),
                )
            )
    return out


def value_columns(node: exp.Expr) -> list[exp.Column]:
    """The columns whose values an aggregate adds up: not those a CASE or IF only tests."""
    tested = {
        id(c)
        for test in node.find_all(exp.If, exp.Case)
        if test.this is not None
        for c in test.this.find_all(exp.Column)
    }
    return [c for c in node.find_all(exp.Column) if id(c) not in tested]


def _valued(node: exp.Expr) -> set[str]:
    """The entities whose values an aggregate over ``node``, or the aggregate ``node``, takes.
    A column that is only tested gives none: ``COUNT_IF(person.age > 65)`` counts rows."""
    tested = {id(c) for test in node.find_all(*_TESTS) for c in test.find_all(exp.Column)}
    return {c.table for c in value_columns(node) if id(c) not in tested}


def _other_entities(measure: Measure) -> set[str]:
    """The entities whose values a measure aggregates, for a measure a repeated row changes
    that reads no field of the entity of its grain. Empty for any other, and for an expression
    that does not read: the gate stops that one as ``bad_expression``."""
    if not row_sensitive(measure):
        return set()
    try:
        read = conditions.parse(measure.expression, "expression").entities
    except conditions.JoinError:
        return set()
    if measure.grain.entity in read:
        return set()
    tree = sqlglot.parse_one(measure.expression)
    if measure.aggregation != "none":
        return _valued(tree)
    found: set[str] = set()
    for node in tree.find_all(exp.AggFunc, exp.Anonymous):
        if changed_by_a_repeat(node):
            within = isinstance(node.parent, exp.WithinGroup)  # its values stand in ORDER BY
            found |= _valued(node.parent if within and node.parent is not None else node)
    return found


def _between(entity: str, other: str, found: Iterable[Edge]) -> list[tuple[str, Edge]] | None:
    """The joins on the way from ``entity`` to ``other``, each with its near end; None when no
    join leads there."""
    all_edges = list(found)
    ways: dict[str, list[tuple[str, Edge]]] = {entity: []}
    todo = [entity]
    while todo:
        near = todo.pop(0)
        for edge in all_edges:
            if near in (edge.source, edge.target):
                far = edge.target if near == edge.source else edge.source
                if far not in ways:
                    ways[far] = [*ways[near], (near, edge)]
                    todo.append(far)
    return ways.get(other)


@dataclass(frozen=True)
class AtAnotherGrain:
    """A measure that aggregates the values of an entity other than the one of its grain, where
    the joins between the two repeat the rows of that entity (D-064)."""

    measure: str
    entity: str  # whose values it aggregates
    grain: str  # the entity of its grain, of which it reads no field
    joins: tuple[str, ...]  # those that repeat the rows of ``entity``; none when none leads there
    hazards: tuple[str, ...] = ()  # hazards the measure names that apply to the entity or a join

    @property
    def text(self) -> str:
        """What repeats the rows, in words."""
        if not self.joins:
            return f"no join of the layer leads from {self.entity} to {self.grain}"
        repeat = "repeats" if len(self.joins) == 1 else "repeat"
        return f"{', '.join(self.joins)} {repeat} the rows of {self.entity}"

    @property
    def answer(self) -> str:
        return f"hazard {', '.join(self.hazards)}" if self.hazards else "no answer"


def at_another_grain(model: Model, layer: Layer) -> list[AtAnotherGrain]:
    """One entry for each measure of the layer and each entity it counts at a grain that is not
    the entity's own: a repeated row changes the measure, its expression reads no field of the
    entity of its grain, and it aggregates values of an entity whose rows the joins of the
    layer repeat on the way to the grain. Such a measure counts one row of the entity many
    times. That may be meant, as in the average age of a patient over visits, so the answer is
    an active hazard the measure names whose ``applies_to`` holds the entity or one of those
    joins.

    A join that promises one row of the grain for a row of the entity repeats nothing and gives
    no entry. A set of targets is read by its cardinality, one join for each target. Where no
    join of the layer leads from one to the other, nothing says that a row counts once, and the
    entry stands with no join. An entity the layer does not list is left out: the gate stops it
    as ``outside_layer``. Files only."""
    listed = {e.entity for e in layer.entities}
    found = [
        Edge(
            ref,
            pair[0].id,
            target,
            pair[1].cardinality,
            pair[1].rows_with_more_than_one is not None,
        )
        for ref in layer.joins or []
        if (pair := model.relationships.get(ref)) is not None
        for target in pair[1].targets
    ]
    out: list[AtAnotherGrain] = []
    for measure in layer.measures or []:
        grain = measure.grain.entity
        for entity in sorted(_other_entities(measure) & listed if grain in listed else ()):
            way = _between(entity, grain, found)
            refs = tuple(dict.fromkeys(e.ref for near, e in way or () if repeats(near, e)))
            if way is not None and not refs:
                continue
            named = _named(model, measure, {entity, *refs})
            out.append(AtAnotherGrain(measure.id, entity, grain, refs, named))
    return out


def joins_to(model: Model, layer: Layer, entity: str) -> list[str]:
    """Refs of the joins of the layer that reach ``entity`` as their target from another
    entity: what may pick its rows (D-053). A target set that holds the entity is among them."""
    return [
        ref
        for ref in layer.joins or []
        if (pair := model.relationships.get(ref)) is not None
        and entity in pair[1].targets
        and pair[0].id != entity
    ]


def second_paths(model: Model, layer: Layer) -> list[tuple[str, str]]:
    """(join, entity) for every join of the layer that reaches an entity the joins before it
    already reach: a second path, or a self-reference (one entity in two roles)."""
    parent: dict[str, str] = {}

    def find(node: str) -> str:
        while parent.setdefault(node, node) != node:
            node = parent[node]
        return node

    out: list[tuple[str, str]] = []
    for ref in layer.joins or []:
        pair = model.relationships.get(ref)
        if pair is None:
            continue
        source, rel = pair
        for target in rel.targets:
            a, b = find(source.id), find(target)
            if a == b:
                out.append((ref, target))
            else:
                parent[a] = b
    return out
