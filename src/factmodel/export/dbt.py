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
column of a primary or unique entity holds no value twice. So a column the model knows to repeat,
or that no key declares, is written as a foreign entity, with a note that says why (D-058):
MetricFlow then refuses the join that would repeat the rows of a measure's grain (D-029).
"""

import re
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp

from factmodel import probes, vocabulary
from factmodel.adapters.types import type_class
from factmodel.export import Export, entities_in, layer_of, status_of, unqualified
from factmodel.model import joins
from factmodel.model.loader import Model
from factmodel.model.types import Entity, Layer, Relationship
from factmodel.probes import intake
from factmodel.repo import dump_yaml

AGG = {
    "sum": "sum",
    "count": "count",
    "count_distinct": "count_distinct",
    "avg": "average",
    "min": "min",
    "max": "max",
}


Column = tuple[str, str]  # (entity ID, field, or the expression of a key of several fields)

# The names dbt allows, and the words it keeps for itself: the time granularities and two names
# of its own (dbt-semantic-interfaces, validations/unique_valid_name.py)
ALLOWED = re.compile(r"[a-z]((?!__)[a-z0-9_])*[a-z0-9]")
GRANULARITIES = "nanosecond microsecond millisecond second minute hour day week month quarter year"
RESERVED = {*GRANULARITIES.split(), "metric_time", "mf_internal_uuid"}


def _name(text: str) -> str:
    return re.sub(r"[^a-z0-9_]", "_", text.lower())


def _allowed(name: str) -> bool:
    return ALLOWED.fullmatch(name) is not None and name not in RESERVED


def _settle(
    elements: list[dict[str, Any]], prefix: str, what: str, taken: dict[str, str], out: Export
) -> None:
    """Rename each element whose name dbt does not allow or something else has, with a note.
    ``taken`` holds what has each name, and takes the names of the elements."""
    refused = []
    for element in elements:
        name = element["name"]
        if name in taken or not _allowed(name):
            refused.append((element, taken.get(name)))
        else:
            taken[name] = what
    for element, holder in refused:
        name = element["name"]
        new = re.sub("_+", "_", f"{prefix}_{name}").strip("_")
        while new in taken:
            new += "_2"
        taken[new] = what
        element["name"] = new
        why = f"{holder} has that name" if holder else "dbt does not allow that name"
        out.warnings.append(f"{name}, {what}: written as {new}, because {why}")


def _filter(predicate: str, entity: str, fields: dict[Column, str]) -> str:
    tree_sql = predicate
    columns = {c for c in joins.parse(predicate).columns if c[0] == entity}
    for _, field in sorted(columns, key=lambda c: -len(c[1])):
        dimension = f"{_name(entity)}__{fields[_name(entity), field]}"
        ref = "{{ Dimension('" + dimension + "') }}"
        tree_sql = re.sub(rf"\b{re.escape(entity)}\.{re.escape(field)}\b", ref, tree_sql)
    return tree_sql


@dataclass(frozen=True)
class _Join:
    """A join of the layer that is one equality of two fields, read towards the end where a row
    of the other meets one row (``one_to_many`` is read from its target)."""

    ref: str
    rel: Relationship
    many: Column
    one: Column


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
        found.append(_Join(ref, rel, many, one))
    return found


def _see(model: Model, ref: str) -> str:
    """The findings about a relationship that are not resolved."""
    about = [f for f in model.findings.values() if ref in (f.about or [])]
    ids = sorted(f.id for f in about if f.status != "resolved")
    return f", see {', '.join(ids)}" if ids else ""


def _measured(model: Model, link: _Join) -> list[str]:
    """What the ``fan_out`` probe of a join found when its result is out of range, read as
    ``fact status`` reads it: the record that speaks for the probe as it is now."""
    if link.rel.cardinality == "one_to_many":
        return []  # its probe, if an older one is left, counts the many end
    treat = bool(model.config and model.config.treat_synthetic_as_representative)
    found = []
    for probe in model.probes.values():
        if (probe.probe_kind, probe.fact) != ("fan_out", link.ref):
            continue
        records = [r for r in model.evidence.values() if r.probe == probe.id]
        record = probes.speaks(probes.results_of(probe, records, treat), treat)
        if record is None or record.measurement is None:
            continue
        measurement = dict(record.measurement)
        if intake.in_range(probe, measurement) is False:
            what = ", ".join(f"{k} {measurement.get(k)}" for k in probe.expected or {})
            found.append(f"probe {probe.id} measured {what}{_see(model, link.ref)}")
    return found


def _key(entity: Entity) -> str:
    return " || '|' || ".join(entity.keys.primary)


@dataclass(frozen=True)
class _Thing:
    """The one field that names a thing in a table that may hold several rows for it, why the
    model says so, and what to state when it is not so."""

    field: str
    why: str
    otherwise: str | None = None


def _thing(entity: Entity) -> _Thing | None:
    """``version_of``, or the first unique key where that is absent, as the
    ``current_row_ties`` probe reads it: a key that holds only under the current-row rule."""
    keys = entity.keys
    named = keys.version_of or (keys.unique or [[]])[0]
    if len(named) != 1 or keys.versions == "none":
        return None
    field = named[0]
    if keys.version_of:
        return _Thing(field, f"keys.versions: {keys.versions}")
    if named == keys.primary:
        return None  # key_duplicates tests it on the whole table
    if keys.versions is not None:
        otherwise = f"when {field} is not the key of the thing, state keys.version_of"
        return _Thing(field, f"keys.versions: {keys.versions}", otherwise)
    if keys.current_row_rule is not None:
        otherwise = f"when the table holds one row per {field}, state keys.versions: none"
        return _Thing(field, "keys.current_row_rule picks one of its rows", otherwise)
    return None


def _repeating(model: Model, entities: list[Entity], links: list[_Join]) -> dict[Column, list[str]]:
    """Each column the model says holds a value more than once, with every reason it gives."""
    known: dict[Column, list[str]] = {}
    for entity in entities:
        keys = entity.keys
        if keys.expected is not None and keys.primary:
            why = f"keys.expected.duplicate_keys: {keys.expected.duplicate_keys}"
            known[entity.id, _key(entity)] = [why]
        if (thing := _thing(entity)) is not None:
            known.setdefault((entity.id, thing.field), []).append(thing.why)
    for link in links:
        reasons, columns = _measured(model, link), [link.one]
        if (rows := link.rel.rows_with_more_than_one) is not None:
            reasons.append(f"{link.ref} states expected.repeated_rows: {rows}")
        if link.rel.cardinality == "many_to_many":
            reasons.append(f"{link.ref} is many_to_many{_see(model, link.ref)}")
            columns.append(link.many)
        for column in columns if reasons else []:
            known.setdefault(column, []).extend(reasons)
    return known


class _Ends:
    """The MetricFlow entities of each semantic model of the layer (D-058). A join is a pair of
    entities of one name, and a name belongs to one column. The many end is ``foreign``. The
    other end is ``primary`` on the key of the entity and ``unique`` on another field that is a
    key by ``keys.unique``. It is ``foreign``, with a note, on a column the model says repeats
    or that no key declares, and for a join of unknown cardinality, which has a name of its own
    so that it takes nothing from the other joins to a key."""

    def __init__(self, model: Model, layer: Layer, out: Export) -> None:
        self.out = out
        self.entities = {e.entity: model.entities[e.entity] for e in layer.entities}
        self.found: dict[str, list[dict[str, str]]] = {e: [] for e in self.entities}
        links = _joins(model, layer, out)
        self.known = _repeating(model, list(self.entities.values()), links)
        measures = layer.measures or []
        self.taken = {_name(e) for e in self.entities} | {_name(m.id) for m in measures}
        self.taken |= {_name(f.address) for e in self.entities.values() for f in e.fields}
        self.taken |= {_period(m.time.field) for m in measures if m.time is not None}
        self.names: dict[tuple[Column, bool], str] = {}
        for entity_id, entity in self.entities.items():
            if entity.keys.primary:
                column = (entity_id, _key(entity))
                self.names[column, False] = _name(entity_id)
                self._add(
                    column, _name(entity_id), "foreign" if column in self.known else "primary"
                )
        readers: dict[tuple[Column, bool], list[_Join]] = {
            (column, False): [] for column in self.known if (column, False) in self.names
        }
        for link in links:
            if (end := self._link(link)) is not None:
                readers.setdefault(end, []).append(link)
        for (column, unknown), read in readers.items():
            self._note(column, unknown, read)

    def _declared(self, column: Column) -> bool:
        """Whether a key of the entity is this one field."""
        keys = self.entities[column[0]].keys
        return [column[1]] in [keys.primary, *(keys.unique or [])]

    def _add(self, column: Column, name: str, kind: str) -> bool:
        """False when the semantic model holds the name for another field already."""
        found = self.found[column[0]]
        held = next((e for e in found if e["name"] == name), None)
        if held is None:
            found.append({"name": name, "type": kind, "expr": column[1]})
        return held is None or held["expr"] == column[1]

    def _link(self, link: _Join) -> tuple[Column, bool] | None:
        """The end the join is written to; None when it is left out."""
        one = link.one
        safe = one not in self.known and self._declared(one)
        unknown = safe and link.rel.cardinality == "unknown"
        name = self._named(one, unknown)
        if not self._add(link.many, name, "foreign"):
            what = f"{link.many[0]} already joins {one[0]} by another field; not exported"
            self.out.warnings.append(f"join {link.ref}: {what}")
            return None
        self._add(one, name, "unique" if safe and not unknown else "foreign")
        return one, unknown

    def _named(self, column: Column, unknown: bool) -> str:
        """The name of the joins to a column. No entity, field, measure or join to another
        column of the layer has it: MetricFlow joins two entities of one name."""
        if (column, unknown) not in self.names:
            name = f"{_name(column[0])}_{_name(column[1])}" + ("_unknown" if unknown else "")
            while name in self.taken:
                name += "_key"
            self.taken.add(name)
            self.names[column, unknown] = name
        return self.names[column, unknown]

    def _note(self, column: Column, unknown: bool, links: list[_Join]) -> None:
        entity_id, field = column
        refs = ", ".join(sorted(link.ref for link in links))
        if column in self.known:
            reasons = "; ".join(sorted(set(self.known[column])))
            because = f"the model knows that it repeats ({reasons})"
            remedy = f"model a table with one row per {field}, join to it"
        elif unknown:
            because = f"the model does not say that it holds a value once ({refs} is unknown)"
            remedy = f"measure it, state the cardinality of {refs}"
        elif not self._declared(column):
            because = f"no key of {entity_id} says that it holds a value once"
            remedy = f"add {field} to keys.unique once that is measured"
        else:
            return
        text = (
            f"entity {entity_id}: {field} has type foreign on purpose, not primary or unique: "
            f"{because}"
        )
        if links:
            readers = " or ".join(sorted({link.many[0] for link in links}))
            text += (
                f". MetricFlow refuses a query that reads another field of {entity_id} through "
                f"{readers}; for that, {remedy} and export again"
            )
            thing = _thing(self.entities[entity_id])
            if thing is not None and thing.otherwise and self.known.get(column) == [thing.why]:
                text += f"; {thing.otherwise}"
        self.out.warnings.append(text)
        name = self.names[column, unknown]
        (end,) = [e for e in self.found[entity_id] if e["name"] == name]
        end["description"] = f"Foreign on purpose: {because}."


def _period(time_field: str) -> str:
    """The name of the time dimension on a field of a layer."""
    return _name(time_field.split(".", 1)[1]) + "_period"


def _names(models: list[dict[str, Any]], out: Export) -> dict[Column, str]:
    """Settle the names of the measures and the dimensions of a file, and return the dimension
    of each (semantic model, field). dbt refuses the whole file when a name is an entity in one
    semantic model and a measure or a dimension in any of them, or a time dimension in one and a
    categorical one in another. An entity keeps its name: its joins and the names of its
    dimensions in a query depend on it."""
    taken = {e["name"]: "an entity" for sm in models for e in sm["entities"]}
    _settle([m for sm in models for m in sm["measures"]], "measure", "a measure", taken, out)
    fields: dict[Column, str] = {}
    for kind in ("time", "categorical"):
        given: dict[str, str] = {}
        for sm in models:
            held = dict(taken)
            dimensions = [d for d in sm["dimensions"] if d["type"] == kind]
            _settle(dimensions, sm["name"], f"a dimension of {sm['name']}", held, out)
            if kind == "time" and "defaults" in sm:
                sm["defaults"]["agg_time_dimension"] = dimensions[0]["name"]
            given |= held
            fields |= {(sm["name"], d["expr"]): d["name"] for d in dimensions}
        taken |= given
    return fields


def export(model: Model, layer_id: str) -> Export:
    layer = layer_of(model, layer_id)
    out = Export()
    vocabulary.load()
    concepts = {c.id: c for c in layer.concepts or []}
    models: list[dict[str, Any]] = []
    metrics: list[dict[str, Any]] = []
    filters: dict[str, tuple[str, list[str]]] = {}  # metric -> the entity and its predicates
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
            time_dim = _period(measure.time.field)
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
            predicates = []
            for item2 in layer.entities:
                if item2.entity != entity.id:
                    continue
                for cid in item2.default_filters or []:
                    concept = concepts[cid]
                    if concept.predicate and measure.suppressed != "include":
                        predicates.append(concept.predicate)
                    elif concept.required and not concept.predicate:
                        out.warnings.append(
                            f"metric {measure.id}: required concept {cid} has no fixed value;"
                            " the query must set it"
                        )
            filters[metric["name"]] = (entity.id, predicates)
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
    exported = {m["name"]: m for sm in models for m in sm["measures"]}
    metrics = [m for m in metrics if m["type_params"]["measure"] in exported]
    fields = _names(models, out)
    for metric in metrics:
        metric["type_params"]["measure"] = exported[metric["type_params"]["measure"]]["name"]
        entity_id, predicates = filters[metric["name"]]
        if predicates:
            metric["filter"] = " AND ".join(_filter(p, entity_id, fields) for p in predicates)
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
