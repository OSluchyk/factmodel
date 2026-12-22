"""Export a layer as dbt semantic models and metrics (MetricFlow YAML).

Pinned to dbt-core 1.12 (validated with ``dbt parse`` in the tests when dbt-core is
installed). One semantic model per layer entity: a primary entity on its key, a foreign entity
per equality join the layer lists, categorical dimensions for the fields its concepts use, a
time dimension from a measure's ``time``, and the layer's measures. Every measure becomes a
simple metric; a required predicate concept that the measure must apply becomes the metric's
filter. A formula measure (aggregation ``none``) becomes a derived metric when every aggregate
in it is an exported measure. Evidence status, hazards and the layer status travel in
``config.meta``.

The rules of a measure (D-038) travel in ``config.meta`` too. ``no_value_when`` is also written
as the metric's filter, which leaves the rows of each rule out of the value; MetricFlow has no
key that returns their count with the value, so each rule is a note that names the companion
metric to query beside it. ``non_additive_over`` is a ban and is not written as
``non_additive_dimension``: that key replaces the sum by the value of the first or last
period (``window_choice``, https://docs.getdbt.com/docs/build/measures, read 2026-12-22).

The project must hold a MetricFlow time spine model (dbt project infrastructure, not part of
a layer). Round-trip notes (what MetricFlow cannot hold, reported as warnings): a time field
that is not a date; a measure whose
aggregation is ``none`` (a formula over aggregates, or a value read at its grain); an
expression join; a distinct rule; a required concept on a field with no fixed value (the
consumer fixes it per query, for example QCEW ``level``); concept value vocabularies; the
layer's ``untested`` entries (D-023).

No note says that a join repeats the rows of a measure's grain (D-029), as the Ossie export does:
MetricFlow never joins to a foreign entity: it blocks a primary-, unique- or foreign-to-foreign
join as a fan-out, and joins to a primary or unique entity from any of the three, so it does
not take the join that would repeat them
(https://docs.getdbt.com/docs/build/join-logic, read 2026-12-19).
"""

import re
from typing import Any

import sqlglot
from sqlglot import exp

from factmodel import vocabulary
from factmodel.adapters.types import type_class
from factmodel.export import Export, entities_in, layer_of, status_of, unqualified
from factmodel.model import joins
from factmodel.model.loader import Model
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


MEASURES_PAGE = "https://docs.getdbt.com/docs/build/measures, read 2026-12-22"


def _rules(measure: Any, concepts: dict[str, Any]) -> dict[str, Any]:
    """The rules of a measure (D-038) as meta keys; empty for a measure without them."""
    meta: dict[str, Any] = {}
    if measure.non_additive_over:
        meta["factmodel_non_additive_over"] = list(measure.non_additive_over)
    if measure.no_value_when:
        meta["factmodel_no_value_when"] = [
            {
                "concept": rule.concept,
                "companion": rule.companion,
                "predicate": getattr(concepts.get(rule.concept), "predicate", None),
            }
            for rule in measure.no_value_when
        ]
    return meta


def _not_additive(measure: Any) -> list[str]:
    if not measure.non_additive_over:
        return []
    return [
        f"measure {measure.id}: non_additive_over ({', '.join(measure.non_additive_over)}) is a "
        "ban on aggregating over these fields. MetricFlow's non_additive_dimension takes the "
        "value of the first or last period instead (window_choice), so it is not written and a "
        f"query that does not group by them aggregates over them; the list is in meta "
        f"({MEASURES_PAGE})"
    ]


def _left_behind(measure: Any) -> list[str]:
    """Notes for the rules of a measure that is not exported."""
    notes = [
        f"measure {measure.id}: no_value_when {rule.concept} is not exported with it"
        for rule in measure.no_value_when or []
    ]
    if measure.non_additive_over:
        notes.append(f"measure {measure.id}: non_additive_over is not exported with it")
    return notes


def _filter(predicate: str, entity: str) -> str:
    tree_sql = predicate
    for _, field in sorted(set(joins.parse(predicate).columns), key=lambda c: -len(c[1])):
        ref = "{{ Dimension('" + f"{_name(entity)}__{_name(field)}" + "') }}"
        tree_sql = re.sub(rf"\b{re.escape(entity)}\.{re.escape(field)}\b", ref, tree_sql)
    return tree_sql


def export(model: Model, layer_id: str) -> Export:
    layer = layer_of(model, layer_id)
    out = Export()
    vocabulary.load()
    concepts = {c.id: c for c in layer.concepts or []}
    models: list[dict[str, Any]] = []
    metrics: list[dict[str, Any]] = []
    ruled: list[tuple[str, str, str]] = []  # measure, concept and companion of each rule written
    for item in layer.entities:
        entity = model.entities[item.entity]
        name = _name(entity.id)
        key = entity.keys.primary
        primary = (
            {
                "name": name,
                "type": "primary",
                "expr": " || '|' || ".join(key) if len(key) > 1 else key[0],
            }
            if key
            else None
        )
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
            "entities": [primary] if primary else [],
            "dimensions": [],
            "measures": [],
        }
        for ref in layer.joins or []:
            source, _, key_name = ref.partition(".")
            if source != entity.id:
                continue
            rel = next(r for r in entity.relationships if r.key == key_name)
            parsed = joins.parse(rel.join) if isinstance(rel.join, str) else None
            if parsed is None or parsed.expression or len(parsed.columns) != 2:
                out.warnings.append(f"join {ref}: not a single-field equality; not exported")
                continue
            mine = next(f for e, f in parsed.columns if e == entity.id)
            sm["entities"].append({"name": _name(rel.targets[0]), "type": "foreign", "expr": mine})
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
                out.warnings += _left_behind(measure)
                continue
            if entities_in(measure.expression) - {entity.id}:
                out.warnings.append(f"measure {measure.id}: reads several entities; not exported")
                out.warnings += _left_behind(measure)
                continue
            meta: dict[str, Any] = {"factmodel_suppressed": measure.suppressed or "not_stated"}
            if measure.hazards:
                meta["factmodel_hazards"] = list(measure.hazards)
            meta |= _rules(measure, concepts)
            out.warnings += _not_additive(measure)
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
            # a measure with rules applies them and no predicate default filter (D-038)
            rules = [
                (rule, predicate)
                for rule in measure.no_value_when or []
                if (predicate := getattr(concepts.get(rule.concept), "predicate", None))
            ]
            if rules:
                whens = " ".join(f"WHEN {_filter(p, entity.id)} THEN 0" for _, p in rules)
                filters.append(f"CASE {whens} ELSE 1 END = 1")
                ruled += [(measure.id, rule.concept, rule.companion) for rule, _ in rules]
            for item2 in layer.entities:
                if item2.entity != entity.id:
                    continue
                for cid in item2.default_filters or []:
                    concept = concepts[cid]
                    if concept.predicate and measure.suppressed != "include" and not rules:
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
    out.warnings += [
        f"metric {measure_id}: no value on the rows of {concept} (no_value_when) is written as "
        "the metric's filter, which leaves those rows out. MetricFlow has no key that returns "
        f"their count with the value: query the metric {_name(companion)} beside it"
        + ("" if _name(companion) in exported else f", which is not exported ({companion})")
        for measure_id, concept, companion in ruled
        if _name(measure_id) in exported
    ]
    metrics += _derived(layer, {m["name"] for m in metrics}, out, concepts)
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


def _derived(
    layer: Any, available: set[str], out: Export, concepts: dict[str, Any]
) -> list[dict[str, Any]]:
    """A derived metric for each formula measure (aggregation none) whose aggregates are all
    exported measures: each aggregate is replaced by the metric that computes it. A derived
    metric has no filter of its own, so the rules of the measure (D-038) travel in its meta
    and are applied only by the metrics it reads, each with its own rules."""
    measures = {_name(m.id): m for m in layer.measures or []}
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
        metric: dict[str, Any] = {
            "name": _name(measure.id),
            "label": measure.id,
            "description": measure.meaning.strip(),
            "type": "derived",
            "type_params": {
                "expr": rewritten.sql(),
                "metrics": [{"name": n} for n in dict.fromkeys(used)],
            },
        }
        meta = _rules(measure, concepts)
        if meta:
            metric["config"] = {"meta": meta}
        derived.append(metric)
        out.warnings = [w for w in out.warnings if not w.startswith(f"measure {measure.id}:")]
        read = list(dict.fromkeys(used))
        for rule in measure.no_value_when or []:
            without = [
                n
                for n in read
                if rule.concept not in {r.concept for r in measures[n].no_value_when or []}
            ]
            out.warnings.append(
                f"metric {measure.id}: no value on the rows of {rule.concept} (no_value_when) "
                "is not written on a derived metric, which has no filter of its own; the "
                f"metrics it reads ({', '.join(read)}) apply their own rules"
                + (f", and {', '.join(without)} has no rule for {rule.concept}" if without else "")
                + f". Query the metric {_name(rule.companion)} beside it"
            )
        out.warnings += [w.replace("measure ", "metric ", 1) for w in _not_additive(measure)]
    return derived
