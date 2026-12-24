"""Export a layer as dbt semantic models and metrics (MetricFlow YAML).

Pinned to dbt-core 1.12 (validated with ``dbt parse`` in the tests when dbt-core is
installed). One semantic model per layer entity: a primary entity on its key, an entity at both
ends of each equality join the layer lists (``_Ends``), categorical dimensions for the fields
its concepts use, a time dimension from a measure's ``time``, and the layer's measures. Every
measure becomes a simple metric; a required predicate concept that the measure must apply
becomes the metric's filter. An entity with a current-row rule is read through a dbt model that
keeps the rows of the rule (``_read_by_rule``, D-061). A formula measure (aggregation ``none``)
becomes a derived metric when every aggregate in it is an exported measure. Evidence status,
hazards and the layer status travel in ``config.meta``.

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
or that no key declares, is written as a foreign entity, with a note that says why (D-058).
The key of a thing in a table with several rows for one is unique only where it is measured that
the rows of the current-row rule hold it once (D-061). For a foreign entity MetricFlow refuses
the join that would repeat the rows of a measure's grain (D-029).
"""

import re
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp

from factmodel import probes, status, vocabulary
from factmodel.adapters.types import type_class
from factmodel.export import (
    Export,
    entities_in,
    layer_of,
    source_dialect,
    status_of,
    unqualified,
)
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


def _measured(model: Model, kind: str, fact: str) -> list[str]:
    """What the probes of a kind found about a fact where a result is out of range, read as
    ``fact status`` reads it: the record that speaks for the probe as it is now."""
    treat = bool(model.config and model.config.treat_synthetic_as_representative)
    found = []
    for probe in model.probes.values():
        if (probe.probe_kind, probe.fact) != (kind, fact):
            continue
        records = [r for r in model.evidence.values() if r.probe == probe.id]
        record = probes.speaks(probes.results_of(probe, records, treat), treat)
        if record is None or record.measurement is None:
            continue
        measurement = dict(record.measurement)
        if intake.in_range(probe, measurement) is False:
            what = ", ".join(f"{k} {measurement.get(k)}" for k in probe.expected or {})
            found.append(f"probe {probe.id} measured {what}{_see(model, fact)}")
    return found


def _key(fields: list[str]) -> str:
    return " || '|' || ".join(fields)


@dataclass(frozen=True)
class _Thing:
    """Why a field may hold a value more than once in a table that may hold several rows for a
    thing, and what to state in the model when it does not."""

    why: str
    otherwise: str | None = None


def _named(entity: Entity) -> bool:
    """Whether the model says which key names the thing: ``version_of``, or the only key of
    ``keys.unique``. The order of several keys says nothing."""
    return entity.keys.version_of is not None or len(entity.keys.unique or []) < 2


def _things(entity: Entity) -> dict[str, _Thing]:
    """The fields that name the thing, or may: ``version_of``, or each key of ``keys.unique``
    where that is absent. Such a key may hold a value once only under the current-row rule."""
    keys = entity.keys
    if keys.versions == "none" or (keys.versions is None and keys.current_row_rule is None):
        return {}
    if keys.version_of:
        named = [keys.version_of]
    else:  # not the primary key: key_duplicates tests it on the whole table
        named = [k for k in keys.unique or [] if k != keys.primary]
    why, otherwise = f"keys.versions: {keys.versions}", None
    if keys.versions is None:
        why = "keys.current_row_rule picks one of its rows"
        otherwise = "when the table holds one row per {}, state keys.versions: none"
    elif not _named(entity):
        otherwise = "keys.unique has several keys, so state the key of the thing, keys.version_of"
    elif not keys.version_of:
        otherwise = "when {} is not the key of the thing, state keys.version_of"
    fields = [k[0] for k in named if len(k) == 1]
    return {f: _Thing(why, otherwise.format(f) if otherwise else None) for f in fields}


def _tested(entity: Entity) -> list[list[str]]:
    """The key the ``current_row_ties`` probe groups by. Of several unique keys it reads the
    first, and a probe written before the list changed another one: any of them may be meant."""
    keys = entity.keys
    if not _named(entity):
        return [k for k in keys.unique or [] if k != keys.primary]
    return [keys.version_of or (keys.unique or [keys.primary])[0]]


def _same_probe(model: Model, entity: Entity) -> bool:
    """Whether the model holds the ``current_row_ties`` probe as ``fact probe generate`` writes it
    now. One written before may have tested another key or another rule."""
    dialect = source_dialect(model, entity.id)
    if entity.source is None or dialect is None:
        return False
    docs, _ = probes.generate(
        {entity.id: entity}, model.sources, {entity.source: dialect}, known=model.entities
    )
    kind = "current_row_ties"
    now = [sqlglot.parse_one(d["sql"], dialect=dialect) for d in docs if d["probe_kind"] == kind]
    held = [p for p in model.probes.values() if (p.probe_kind, p.fact) == (kind, entity.id)]
    return any(sqlglot.parse_one(p.sql, dialect=p.dialect) in now for p in held)


def _rules(model: Model, layer: Layer) -> dict[str, str]:
    """The word ``fact status`` has for the current-row rule of each entity the layer reads by
    one: ``measured``, ``out of range``, ``not run`` or another. What it calls ``measured`` counts
    only for the rule the layer states and for the probe as it is written now."""
    stated = {e.entity: e.current_row_rule for e in layer.entities}
    said = {}
    for found in status.measurement(model):
        for element in found.elements if found.id == layer.id else ():
            if element.kind != "current row rule" or element.id not in stated:
                continue
            entity, said[element.id] = model.entities[element.id], element.measure
            if element.measure != "measured":
                continue
            if stated[entity.id] not in (None, entity.keys.current_row_rule):
                said[entity.id] = "the layer states another rule than the entity"
            elif not _same_probe(model, entity):
                said[entity.id] = "measured by an older probe, run fact probe generate"
    return said


def _repeating(
    model: Model, entities: list[Entity], links: list[_Join], rules: dict[str, str]
) -> dict[Column, list[str]]:
    """Each column the model says holds a value more than once, with every reason it gives. The
    reasons speak of the whole table, so the measured rule of an entity outweighs them."""
    known: dict[Column, list[str]] = {}
    for entity in entities:
        keys = entity.keys
        if keys.expected is not None and keys.primary:
            why = f"keys.expected.duplicate_keys: {keys.expected.duplicate_keys}"
            known[entity.id, _key(keys.primary)] = [why]
        for field, thing in _things(entity).items():
            known.setdefault((entity.id, field), []).append(thing.why)
    for link in links:
        reasons, columns = [], [link.one]
        if link.rel.cardinality != "one_to_many":  # an older probe of one counts the many end
            reasons += _measured(model, "fan_out", link.ref)
        if (rows := link.rel.rows_with_more_than_one) is not None:
            reasons.append(f"{link.ref} states expected.repeated_rows: {rows}")
        if link.rel.cardinality == "many_to_many":
            reasons.append(f"{link.ref} is many_to_many{_see(model, link.ref)}")
            columns.append(link.many)
        for column in columns if reasons else []:
            known.setdefault(column, []).extend(reasons)
    for entity in entities:
        ties = _measured(model, "current_row_ties", entity.id)
        for column in ((entity.id, _key(key)) for key in _tested(entity)):
            if rules.get(entity.id) == "measured" and _named(entity):
                known.pop(column, None)
            elif ties:
                known.setdefault(column, []).extend(ties)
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
        self.rules = _rules(model, layer)
        self.known = _repeating(model, list(self.entities.values()), links, self.rules)
        measures = layer.measures or []
        self.taken = {_name(e) for e in self.entities} | {_name(m.id) for m in measures}
        self.taken |= {_name(f.address) for e in self.entities.values() for f in e.fields}
        self.taken |= {_period(m.time.field) for m in measures if m.time is not None}
        self.names: dict[tuple[Column, bool], str] = {}
        for entity_id, entity in self.entities.items():
            if entity.keys.primary:
                column = (entity_id, _key(entity.keys.primary))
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
        return [column[1]] in [keys.primary, keys.version_of, *(keys.unique or [])]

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
            entity, said = self.entities[entity_id], self.rules.get(entity_id)
            thing = _things(entity).get(field)
            tested = _named(entity) and [field] in _tested(entity) and column in self.known
            if tested and said not in (None, "out of range"):
                text += (
                    f"; or take in a result of the current_row_ties probe of {entity_id}, which "
                    f"tests that the current-row rule leaves one row per {field} (now: {said})"
                )
            alone = thing is not None and self.known.get(column) == [thing.why]
            if thing is not None and thing.otherwise and (alone or not _named(entity)):
                text += f"; {thing.otherwise}"
        self.out.warnings.append(text)
        name = self.names[column, unknown]
        (end,) = [e for e in self.found[entity_id] if e["name"] == name]
        end["description"] = f"Foreign on purpose: {because}."


class _Refused(ValueError):
    """Why a current-row rule has no form in dbt that is sure to keep its meaning."""


def _outside(node: exp.Expr) -> bool:
    return node.find_ancestor(exp.Query) is None


def _where(model: Model, entity: Entity, rule: str) -> tuple[str, str]:
    """The alias of the table and the condition of the dbt model that holds the rows of a rule.
    The condition is the rule as it is written, in the SQL of the source; only a table that a
    subquery of it reads gives way to the dbt model of its entity."""
    dialect = source_dialect(model, entity.id)
    if re.search(r"\{[{%#]", rule):
        raise _Refused("dbt would read its braces as Jinja")
    try:
        tree = sqlglot.condition(rule, dialect=dialect)
    except sqlglot.errors.SqlglotError as error:
        raise _Refused("it does not read as a condition") from error
    if not tree.find(exp.Column):
        raise _Refused("it names no column")
    if any(_outside(n) for n in tree.find_all(exp.Window, exp.AggFunc)):
        raise _Refused("it needs several rows, and a condition reads one")
    if tree.find(exp.Placeholder, exp.Parameter):
        raise _Refused("it has a parameter")
    tables = list(tree.find_all(exp.Table))
    inner = {t.alias_or_name.lower() for t in tables}
    alias = ""
    for column in tree.find_all(exp.Column):
        owner = column.parts[0]
        name = owner.name.lower()
        if len(column.parts) == 1 or (name in inner and not _outside(column)):
            continue
        if name == entity.id:
            alias = " " + owner.sql(dialect)
        elif name not in {f.name.lower() for f in entity.fields}:  # a path of a nested field
            raise _Refused(f"it reads {owner.name}, which is not {entity.id}")
    near = [e for e in model.entities.values() if e.source == entity.source]
    ids = {e.physical_name.lower(): e.id for e in [*near, entity]}
    refs = {}
    for i, table in enumerate(tables):
        read = ids.get(".".join(p.name for p in table.parts).lower())
        if read is None:
            raise _Refused(f"it reads the table {table.sql(dialect)}, which is no entity here")
        refs[f"fact_ref_{i}"] = "{{ ref('" + read + "') }}"
        table.replace(exp.to_table(f"fact_ref_{i}", alias=table.alias_or_name))
    condition = tree.sql(dialect) if tables or ";" in rule else rule.strip()
    for name, ref in refs.items():
        condition = re.sub(rf"\b{name}\b", ref, condition)
    return alias, condition


def _read_by_rule(
    model: Model, layer: Layer, out: Export
) -> tuple[Layer, dict[str, tuple[str, str, str]]]:
    """The current-row rule of each entity the layer reads by one, with the name and the text of
    a dbt model that holds its rows. An entity whose rule has no sure form leaves the layer with
    its joins and measures: a number that reads it would count other rows than the layer says."""
    read: dict[str, tuple[str, str, str]] = {}
    refused: dict[str, _Refused] = {}
    for item in layer.entities:
        entity = model.entities[item.entity]
        # the gate holds a layer to the rule of the entity
        rule = item.current_row_rule or entity.keys.current_row_rule
        if rule is None or item.picked_by_join:
            continue
        try:
            alias, condition = _where(model, entity, rule)
        except _Refused as error:
            refused[entity.id] = error
            continue
        name = f"{entity.id}_current"
        while name in model.entities:
            name += "_rows"
        source = "{{ ref('" + entity.id + "') }}" + alias
        read[entity.id] = rule, name, f"select *\nfrom {source}\nwhere {condition}\n"
    joined = {ref: model.relationships[ref] for ref in layer.joins or []}
    ends = {ref: {source.id, *rel.targets} for ref, (source, rel) in joined.items()}
    for entity_id, why in refused.items():
        with_it = [f"join {ref}" for ref in sorted(ends) if entity_id in ends[ref]]
        with_it += [f"measure {m.id}" for m in layer.measures or [] if m.grain.entity == entity_id]
        what = f"not exported, with {', '.join(with_it)}" if with_it else "not exported"
        out.warnings.append(
            f"entity {entity_id}: {what}: its current-row rule has no sure form in "
            f"dbt, because {why}"
        )
    kept = {
        "entities": [e for e in layer.entities if e.entity not in refused],
        "joins": [ref for ref in layer.joins or [] if not ends[ref] & set(refused)],
        "measures": [m for m in layer.measures or [] if m.grain.entity not in refused],
    }
    return layer.model_copy(update=kept), read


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
    layer, current = _read_by_rule(model, layer, out)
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
        if entity.id in current:
            rule, read, text = current[entity.id]
            sm["model"] = f"ref('{read}')"
            sm["config"]["meta"]["factmodel_current_row_rule"] = rule
            out.files[f"{read}.sql"] = text
            out.warnings.append(
                f"entity {entity.id}: read through the dbt model {read}, which keeps the rows of "
                f"the current-row rule; add {read}.sql to the project"
            )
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
