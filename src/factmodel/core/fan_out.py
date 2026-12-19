"""Which joins of a layer repeat the rows of an entity, and so can change a measure (D-029).

Files only. A join repeats the rows of the entity on its "one" side: the target of a
``many_to_one``, the source of a ``one_to_many``, both ends of a ``many_to_many`` or an
``unknown``. An entity is also repeated when an entity reached from it through the joins is
repeated further on (two children of one parent repeat each other). A self-reference and a
target set are not evaluated: they are listed apart, never counted as safe.
"""

from collections.abc import Iterable
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from factmodel.model.loader import Model
from factmodel.model.types import Layer, Measure

# an aggregation a repeated row changes; min, max and count_distinct never change
ROW_SENSITIVE = ("sum", "count", "avg")
_SAFE_IN_FORMULA = (exp.Min, exp.Max)


@dataclass(frozen=True)
class Edge:
    ref: str
    source: str
    target: str
    cardinality: str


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
        found.append(Edge(ref, source.id, rel.targets[0], rel.cardinality))
    return found, skipped


def repeats(entity: str, edge: Edge) -> bool:
    """Whether joining across ``edge`` gives more than one row for a row of ``entity``."""
    if entity not in (edge.source, edge.target):
        return False
    if edge.cardinality in ("many_to_many", "unknown"):
        return True
    if edge.cardinality == "many_to_one":
        return entity == edge.target
    if edge.cardinality == "one_to_many":
        return entity == edge.source
    return False


def repeating(entity: str, found: Iterable[Edge]) -> list[str]:
    """Refs of the joins that repeat the rows of ``entity``, directly or further on."""
    all_edges = list(found)
    out: set[str] = set()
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
                out.add(edge.ref)
            seen.add(other)
            todo.append(other)
    return sorted(out)


def row_sensitive(measure: Measure) -> bool:
    """Whether a repeated row changes the measure. A formula (``none``) is sensitive when it
    holds an aggregate other than MIN, MAX or a distinct count; with no aggregate it is a
    value read at its grain."""
    if measure.aggregation in ROW_SENSITIVE:
        return True
    if measure.aggregation != "none":
        return False
    try:
        tree = sqlglot.parse_one(measure.expression)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return True  # a formula that does not read is not counted as safe
    for node in tree.find_all(exp.AggFunc):
        if isinstance(node, _SAFE_IN_FORMULA) or isinstance(node.this, exp.Distinct):
            continue
        return True
    return False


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
