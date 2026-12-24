"""Export a layer as dbt semantic models and metrics (MetricFlow YAML).

Pinned to dbt-core 1.12 (validated with ``dbt parse`` in the tests when dbt-core is
installed). One semantic model per layer entity: a primary entity on its key, an entity at both
ends of each equality join the layer lists (``_Ends``), categorical dimensions for the fields
its concepts use, a time dimension from a measure's ``time``, and the layer's measures. Every
measure becomes a simple metric; a required predicate concept that the measure must apply
becomes the metric's filter. A formula measure (aggregation ``none``) becomes a derived metric
when every aggregate in it is an exported measure. Evidence status, hazards and the layer status
travel in ``config.meta``.

The project must hold a MetricFlow time spine model (dbt project infrastructure, not part of
a layer). Round-trip notes (what MetricFlow cannot hold, reported as warnings): a time field
that is not a date; a measure whose
aggregation is ``none`` (a formula over aggregates, or a value read at its grain); an
expression join; a distinct rule; a required concept on a field with no fixed value (the
consumer fixes it per query, for example QCEW ``level``); concept value vocabularies; the
layer's ``untested`` entries (D-023).

MetricFlow never joins to a foreign entity: it blocks a primary-, unique- or foreign-to-foreign
join as a fan-out, and joins to a primary or unique entity from any of the three
(https://docs.getdbt.com/docs/build/join-logic, read 2026-12-19). It does not check that the
column of a primary or unique entity holds no value twice. So a column the model knows to repeat
is written as a foreign entity, with a note that says why (D-058): MetricFlow then refuses the
join that would repeat the rows of a measure's grain (D-029).
"""

import re
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp

from factmodel import vocabulary
from factmodel.adapters.types import type_class
from factmodel.export import Export, entities_in, layer_of, status_of, unqualified
from factmodel.model import joins
from factmodel.model.loader import Model
from factmodel.model.types import Layer, Relationship
from factmodel.repo import dump_yaml

AGG = {
    "sum": "sum",
    "count": "count",
    "count_distinct": "count_distinct",
    "avg": "average",
    "min": "min",
    "max": "max",
}


def _name(text: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", text.lower())


def _filter(predicate: str, entity: str) -> str:
    tree_sql = predicate
    for _, field in sorted(set(joins.parse(predicate).columns), key=lambda c: -len(c[1])):
        ref = "{{ Dimension('" + f"{_name(entity)}__{_name(field)}" + "') }}"
        tree_sql = re.sub(rf"\b{re.escape(entity)}\.{re.escape(field)}\b", ref, tree_sql)
    return tree_sql


Column = tuple[str, str]  # (entity ID, field, or the expression of a key of several fields)


@dataclass(frozen=True)
class _Join:
    """A join of the layer that is one equality of two fields, read towards the end where a row
    of the other meets one row (``one_to_many`` is read from its target)."""

    ref: str
    many: Column
    one: Column
    cardinality: str
    # why the model does not promise that one row; None when it does
    repeats: str | None


def _joins(model: Model, layer: Layer, out: Export) -> list[_Join]:
    found = []
    for ref in layer.joins or []:
        entity, rel = model.relationships[ref]
        parsed = joins.parse(rel.join) if isinstance(rel.join, str) else None
        if parsed is None or parsed.expression or len(parsed.columns) != 2:
            out.warnings.append(f"join {ref}: not a single-field equality; not exported")
            continue
        if rel.targets[0] == entity.id:
            out.warnings.append(f"join {ref}: joins the entity to itself; not exported")
            continue
        outside = {e for e, _ in parsed.columns} - {e.entity for e in layer.entities}
        if outside:
            what = f"{', '.join(sorted(outside))} is not in the layer; not exported"
            out.warnings.append(f"join {ref}: {what}")
            continue
        ends = sorted(parsed.columns, key=lambda column: column[0] != entity.id)
        many, one = reversed(ends) if rel.cardinality == "one_to_many" else ends
        found.append(_Join(ref, many, one, rel.cardinality, _repeats(model, ref, rel)))
    return found


def _repeats(model: Model, ref: str, rel: Relationship) -> str | None:
    if rel.rows_with_more_than_one is not None:
        return f"{ref} states expected.repeated_rows: {rel.rows_with_more_than_one}"
    if rel.cardinality not in ("many_to_many", "unknown"):
        return None
    about = sorted(
        f.id for f in model.findings.values() if f.status != "resolved" and ref in (f.about or [])
    )
    return f"{ref} is {rel.cardinality}" + (f", see {', '.join(about)}" if about else "")


class _Ends:
    """The MetricFlow entities of each semantic model of the layer (D-058). A join is a pair of
    entities of one name: ``foreign`` at the many end, and at the other end ``primary`` on the
    key of the entity, ``unique`` on another field, ``foreign`` on a field the model says
    repeats. A join of unknown cardinality is ``foreign`` at both ends, under a name of its own,
    so that it takes nothing from the other joins to the field."""

    def __init__(self, model: Model, layer: Layer, out: Export) -> None:
        self.out = out
        self.entities = {e.entity: model.entities[e.entity] for e in layer.entities}
        self.found: dict[str, list[dict[str, str]]] = {e: [] for e in self.entities}
        links = _joins(model, layer, out)
        # each column the model says repeats, with every reason it gives
        self.known: dict[Column, list[str]] = {}
        for entity_id, entity in self.entities.items():
            bound = entity.keys.expected
            if bound is not None and entity.keys.primary:
                why = f"keys.expected.duplicate_keys: {bound.duplicate_keys}"
                self.known[entity_id, self._key(entity_id)] = [why]
        for link in links:
            if link.repeats is not None and link.cardinality != "unknown":
                both = link.cardinality == "many_to_many"
                for column in (link.one, link.many) if both else (link.one,):
                    self.known.setdefault(column, []).append(link.repeats)
        names = {_name(e) for e in self.entities} | {_name(m.id) for m in layer.measures or []}
        self.taken = names | {_name(f.address) for e in self.entities.values() for f in e.fields}
        for entity_id in self.entities:
            if key := self._key(entity_id):
                kind = "foreign" if (entity_id, key) in self.known else "primary"
                self._add(entity_id, _name(entity_id), kind, key)
        for link in links:
            self._link(link)
        for column, reasons in self.known.items():
            readers = {link.many[0] for link in links if link.one == column}
            if readers or column[1] == self._key(column[0]):
                self._note(column, "the model knows that it repeats", reasons, readers)

    def _key(self, entity_id: str) -> str:
        return " || '|' || ".join(self.entities[entity_id].keys.primary)

    def _add(self, entity_id: str, name: str, kind: str, expr: str) -> bool:
        """False when the semantic model holds the name for another field already."""
        found = self.found[entity_id]
        held = next((e for e in found if e["name"] == name), None)
        if held is None:
            found.append({"name": name, "type": kind, "expr": expr})
        return held is None or held["expr"] == expr

    def _link(self, link: _Join) -> None:
        (many, field), (one, column) = link.many, link.one
        repeats, name = link.one in self.known, _name(one)
        unknown = link.cardinality == "unknown" and not repeats
        if unknown:
            name = self._free(f"{name}_{_name(column)}_unknown")
        elif column != self._key(one):
            name = self._free(f"{name}_{_name(column)}")
        if not self._add(many, name, "foreign", field):
            what = f"{many} already joins {one} by another field; not exported"
            self.out.warnings.append(f"join {link.ref}: {what}")
            return
        self._add(one, name, "foreign" if repeats or unknown else "unique", column)
        if unknown:
            why = "the model does not say that it holds a value once"
            self._note(link.one, why, [link.repeats or ""], {many})

    def _free(self, name: str) -> str:
        """A name that no entity, field or measure of the layer has: MetricFlow takes one name
        once in a semantic model."""
        while name in self.taken:
            name += "_key"
        return name

    def _note(self, column: Column, why: str, reasons: list[str], readers: set[str]) -> None:
        entity_id, field = column
        because = f"{why} ({'; '.join(sorted(set(reasons)))})"
        text = (
            f"entity {entity_id}: {field} has type foreign on purpose, not primary or unique: "
            f"{because}"
        )
        if readers:
            text += (
                f". MetricFlow refuses a query that reads another field of {entity_id} through "
                f"{' or '.join(sorted(readers))}; for that, model a table with one row per "
                f"{field}, join to it and export again"
            )
        self.out.warnings.append(text)
        for end in self.found[entity_id]:
            if end["type"] == "foreign" and end["expr"] == field:
                end["description"] = f"Foreign on purpose: {because}."


def export(model: Model, layer_id: str) -> Export:
    layer = layer_of(model, layer_id)
    out = Export()
    vocabulary.load()
    concepts = {c.id: c for c in layer.concepts or []}
    models: list[dict[str, Any]] = []
    metrics: list[dict[str, Any]] = []
    ends = _Ends(model, layer, out).found
    for item in layer.entities:
        entity = model.entities[item.entity]
        name = _name(entity.id)
        sm: dict[str, Any] = {
            "name": name,
            "description": entity.meaning or entity.grain,
            "model": f"ref('{entity.id}')",
            "config": {
                "meta": {
                    "factmodel_layer": layer.id,
                    "factmodel_layer_status": layer.status,
                    "factmodel_evidence_status": status_of(model, entity.id),
                    "factmodel_physical_name": entity.physical_name,
                }
            },
            "entities": ends[entity.id],
            "dimensions": [],
            "measures": [],
        }
        if ends[entity.id] and not any(e["type"] == "primary" for e in ends[entity.id]):
            # MetricFlow names a dimension after the primary entity of its semantic model
            sm["primary_entity"] = name
        used: set[str] = set()
        for concept in concepts.values():
            if concept.field and concept.field.startswith(f"{entity.id}."):
                used.add(concept.field.split(".", 1)[1])
                if concept.values:
                    out.warnings.append(
                        f"concept {concept.id}: value vocabulary kept only in the meaning"
                    )
            if concept.predicate:
                used |= {f for e, f in joins.parse(concept.predicate).columns if e == entity.id}
            if concept.values_table is not None and item is layer.entities[0]:
                out.warnings.append(f"concept {concept.id}: a values table has no MetricFlow form")
            if concept.distinct and any(d.startswith(f"{entity.id}.") for d in concept.distinct):
                out.warnings.append(f"concept {concept.id}: a distinct rule has no MetricFlow form")
        time_dim = None
        for measure in layer.measures or []:
            if measure.grain.entity != entity.id or measure.time is None:
                continue
            time_field = measure.time.field.split(".", 1)[1]
            declared = next((f for f in entity.fields if f.name == time_field), None)
            if declared is not None and type_class(declared.type) not in ("date", "timestamp"):
                out.warnings.append(
                    f"time dimension {entity.id}.{time_field}: type {declared.type} is not a date;"
                    " MetricFlow needs an expression that yields one"
                )
            time_dim = _name(measure.time.field.split(".", 1)[1]) + "_period"
            sm["dimensions"].append(
                {
                    "name": time_dim,
                    "type": "time",
                    "expr": measure.time.field.split(".", 1)[1],
                    "type_params": {"time_granularity": measure.time.granularity},
                }
            )
            break
        for field in sorted(used):
            sm["dimensions"].append({"name": _name(field), "type": "categorical", "expr": field})
        for measure in layer.measures or []:
            if measure.grain.entity != entity.id:
                continue
            if measure.aggregation not in AGG:
                out.warnings.append(
                    f"measure {measure.id}: aggregation {measure.aggregation} has no MetricFlow"
                    " measure (a formula or a value read at its grain); not exported"
                )
                continue
            if entities_in(measure.expression) - {entity.id}:
                out.warnings.append(f"measure {measure.id}: reads several entities; not exported")
                continue
            meta: dict[str, Any] = {"factmodel_suppressed": measure.suppressed or "not_stated"}
            if measure.hazards:
                meta["factmodel_hazards"] = list(measure.hazards)
            sm["measures"].append(
                {
                    "name": _name(measure.id),
                    "description": measure.meaning.strip(),
                    "agg": AGG[measure.aggregation],
                    "expr": unqualified(measure.expression),
                    "config": {"meta": meta},
                }
            )
            metric: dict[str, Any] = {
                "name": _name(measure.id),
                "label": measure.id,
                "description": measure.meaning.strip(),
                "type": "simple",
                "type_params": {"measure": _name(measure.id)},
            }
            filters = []
            for item2 in layer.entities:
                if item2.entity != entity.id:
                    continue
                for cid in item2.default_filters or []:
                    concept = concepts[cid]
                    if concept.predicate and measure.suppressed != "include":
                        filters.append(_filter(concept.predicate, entity.id))
                    elif concept.required and not concept.predicate:
                        out.warnings.append(
                            f"metric {measure.id}: required concept {cid} has no fixed value;"
                            " the query must set it"
                        )
            if filters:
                metric["filter"] = " AND ".join(filters)
            metrics.append(metric)
        if sm["measures"]:
            if time_dim is None:
                out.warnings.append(
                    f"semantic model {name}: no time dimension; measures not exported"
                )
                sm["measures"] = []
            else:
                sm["defaults"] = {"agg_time_dimension": time_dim}
        if not sm["entities"]:
            out.warnings.append(f"semantic model {name}: no primary key; not exported")
            continue
        models.append(sm)
    exported = {m["name"] for sm in models for m in sm["measures"]}
    metrics = [m for m in metrics if m["type_params"]["measure"] in exported]
    metrics += _derived(layer, {m["name"] for m in metrics}, out)
    for hazard in layer.hazards or []:
        found = model.hazards.get(hazard)
        if found is not None:
            out.warnings.append(
                f"hazard {hazard} ({found.title}) travels only in meta of the measures that name it"
            )
    for entry in layer.untested or []:
        out.warnings.append(
            f"untested {entry.kind} {entry.id}: MetricFlow has no place for the reason (D-023); "
            "not exported"
        )
    out.files[f"{layer.id}.yml"] = dump_yaml({"semantic_models": models, "metrics": metrics})
    out.warnings = sorted(set(out.warnings))
    return out


AGG_NODES = {exp.Sum: "sum", exp.Count: "count", exp.Avg: "avg", exp.Min: "min", exp.Max: "max"}


def _signature(node: exp.Expr) -> tuple[str, str] | None:
    """(aggregation, unqualified inner expression) of an aggregate call, else None."""
    for kind, agg in AGG_NODES.items():
        if isinstance(node, kind):
            inner = node.this
            if isinstance(inner, exp.Distinct):
                agg, inner = "count_distinct", inner.expressions[0]
            return agg, unqualified(inner.sql())
    return None


def _rewrite(tree: exp.Expr, known: dict[tuple[str, str], str]) -> tuple[exp.Expr, list[str], bool]:
    """Replace each aggregate call by the metric that computes it; report what was used and
    whether some aggregate had no metric."""
    used: list[str] = []
    unmatched = False

    def swap(node: exp.Expr) -> exp.Expr:
        nonlocal unmatched
        signature = _signature(node)
        if signature is None:
            return node
        name = known.get(signature)
        if name is None:
            unmatched = True
            return node
        used.append(name)
        return exp.column(name)

    return tree.transform(swap), used, unmatched


def _derived(layer: Any, available: set[str], out: Export) -> list[dict[str, Any]]:
    """A derived metric for each formula measure (aggregation none) whose aggregates are all
    exported measures: each aggregate is replaced by the metric that computes it."""
    known: dict[tuple[str, str], str] = {}
    for measure in layer.measures or []:
        if measure.aggregation in AGG and _name(measure.id) in available:
            known[(measure.aggregation, unqualified(measure.expression))] = _name(measure.id)
    derived = []
    for measure in layer.measures or []:
        if measure.aggregation != "none":
            continue
        rewritten, used, unmatched = _rewrite(sqlglot.parse_one(measure.expression), known)
        if unmatched or not used or any(rewritten.find_all(*AGG_NODES)):
            continue  # stays a note from the measure loop
        derived.append(
            {
                "name": _name(measure.id),
                "label": measure.id,
                "description": measure.meaning.strip(),
                "type": "derived",
                "type_params": {
                    "expr": rewritten.sql(),
                    "metrics": [{"name": n} for n in dict.fromkeys(used)],
                },
            }
        )
        out.warnings = [w for w in out.warnings if not w.startswith(f"measure {measure.id}:")]
    return derived
