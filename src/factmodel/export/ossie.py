"""Export a layer as an Apache Ossie (formerly Open Semantic Interchange) semantic model.

Two versions of the core specification are pinned, each read once and written only with the
keys it names. Neither publishes a JSON Schema, so the tests are structural.

- **0.1.1, the default** (the released version): the document at tag ``osi-0.1.1-rc1``,
  https://github.com/apache/ossie/blob/osi-0.1.1-rc1/core-spec/spec.md, read 2026-10-27. A
  ``semantic_model`` list holds the model; no ``version`` key and no field ``datatype``;
  dialects and vendor names come from closed enumerations, so expressions are written as
  ``ANSI_SQL`` (``SNOWFLAKE`` or ``DATABRICKS`` for those engines) and the extensions use vendor
  ``COMMON`` with the framework's keys under ``factmodel`` in the JSON. Keys and
  relationship columns name source columns.
- **0.2.0.dev0** (``--spec-version 0.2.0.dev0``, a draft): the document as it stood on
  ``main`` when read, at commit ``a498fce``,
  https://github.com/apache/ossie/blob/a498fce5455dcc209605cdbb30b21e47068ff15e/core-spec/spec.md,
  read 2026-10-27. One model at the root with ``version``; field ``datatype``; keys,
  relationship columns and metric references name dataset fields; dialect names are free-form
  (sqlglot names are written, ``OSSIE_SQL_2026`` is not) and the vendor name is ``factmodel``.

In both, each entity is a dataset (``name``, ``source``, ``primary_key``, ``description``,
``fields``), each field has ``expression.dialects``, ``description`` and ``dimension.is_time``
for a time field or a concept's field; each equality join to a one side between two layer
entities is a relationship; each measure is a model-level metric (``dataset.field``). What the
documents do not name stays in ``ai_context.instructions`` as text (required concepts,
hazards, evidence status, joins they cannot hold, untested elements with their reasons, D-023)
and in ``custom_extensions`` as JSON.
"""

import json
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import TokenType, exp
from sqlglot.errors import ParseError

from factmodel.core import fan_out, roles
from factmodel.export import (
    Export,
    ExportError,
    export_of,
    source_dialect,
    status_of,
)
from factmodel.model import joins
from factmodel.model.loader import Model
from factmodel.model.sql_text import sql_of
from factmodel.model.types import Layer, LayerEntity
from factmodel.repo import dump_export_yaml


@dataclass(frozen=True)
class Spec:
    version: str
    url: str
    read_on: str
    note: str
    flat: bool  # one model at the root with `version`, else a `semantic_model` list
    datatype: bool  # fields carry `datatype`
    vendor: str
    dialects: dict[str, str] | None  # sqlglot dialect -> enumeration name; None: free-form


SPECS = {
    "0.1.1": Spec(
        "0.1.1",
        "https://github.com/apache/ossie/blob/osi-0.1.1-rc1/core-spec/spec.md",
        "2026-10-27",
        "the released version, at tag osi-0.1.1-rc1",
        flat=False,
        datatype=False,
        vendor="COMMON",
        dialects={"snowflake": "SNOWFLAKE", "databricks": "DATABRICKS"},
    ),
    "0.2.0.dev0": Spec(
        "0.2.0.dev0",
        "https://github.com/apache/ossie/blob/a498fce5455dcc209605cdbb30b21e47068ff15e/core-spec/spec.md",
        "2026-10-27",
        "a draft, on main at commit a498fce",
        flat=True,
        datatype=True,
        vendor="factmodel",
        dialects=None,
    ),
}
DEFAULT_VERSION = "0.1.1"
VENDOR = "factmodel"  # the key, or vendor name, that holds the framework's own metadata
FALLBACK_DIALECTS = ("duckdb", "postgres")
AGGREGATE = {
    "sum": "SUM({})",
    "count": "COUNT({})",
    "count_distinct": "COUNT(DISTINCT {})",
    "avg": "AVG({})",
    "min": "MIN({})",
    "max": "MAX({})",
    "none": "{}",
}
DATATYPES = (
    (exp.DataType.TEXT_TYPES, "String"),
    (exp.DataType.INTEGER_TYPES, "Integer"),
    (exp.DataType.REAL_TYPES - exp.DataType.FLOAT_TYPES, "Decimal"),
    (exp.DataType.FLOAT_TYPES, "Float"),
    ({exp.DataType.Type.BOOLEAN}, "Boolean"),
    ({exp.DataType.Type.DATE, exp.DataType.Type.DATE32}, "Date"),
    ({exp.DataType.Type.TIME}, "Time"),
    ({exp.DataType.Type.DATETIME, exp.DataType.Type.TIMESTAMP}, "DateTime"),
    (
        {exp.DataType.Type.TIMESTAMPTZ, exp.DataType.Type.TIMESTAMPLTZ},
        "DateTimeTz",
    ),
)
EVERY_ROW = "every row"
SWAP = {"many_to_one": False, "one_to_one": False, "one_to_many": True}


def _extension(spec: Spec, data: dict[str, Any]) -> list[dict[str, str]]:
    payload = data if spec.vendor == VENDOR else {VENDOR: data}
    return [{"vendor_name": spec.vendor, "data": json.dumps(payload, sort_keys=True)}]


def _aggregate(aggregation: str, expression: str) -> str:
    """The expression inside its aggregate. The semicolons at its end are left out, and the
    closing parenthesis stands on a line of its own, so that a line comment does not take it.
    With the aggregation ``none`` nothing stands around the text, and it stays as it is."""
    text = expression.strip()
    if aggregation != "none":
        tokens = sqlglot.tokenize(text)
        while tokens[-1].token_type == TokenType.SEMICOLON:
            at = tokens.pop().start
            text = f"{text[:at]} {text[at + 1 :]}"  # a comment after it stays
        text += "\n"
    return AGGREGATE[aggregation].format(text)


def _postgres_chain(end: exp.Div, first: exp.Div) -> exp.Expr:
    """Compute the integer case in decimal, in input order, up to the final conversion.
    Starting in DOUBLE can overflow or underflow even if the result fits. Keep the
    original calculation for operands such as two REALs or two MONEYs."""
    # A set-returning function cannot appear inside CASE. Lift only a scalar
    # operand instead. GREATEST ignores the typed null. The quotient type
    # of x / x keeps the factor a REAL for a REAL and a decimal for an integer.
    if end.find(exp.Unnest, exp.GenerateSeries, exp.Anonymous):
        side = "this" if first.expression.unnest().is_string else "expression"
        value = first.args[side]
        if isinstance(value, exp.Binary):
            value = exp.Paren(this=value)
        hint = exp.Div(this=exp.Null(), expression=value.copy(), typed=True)
        unit = exp.Greatest(this=exp.Literal.number("1e0"), expressions=[hint])
        first.set(side, exp.Paren(this=exp.Mul(this=unit, expression=value)))
        return end

    original = first.copy()
    original.set("typed", True)
    # PostgreSQL resolves the operator even in a branch it never evaluates.
    kind = exp.Anonymous(this="PG_TYPEOF", expressions=[exp.Case().when(exp.false(), original)])
    integer = kind.isin("smallint", "integer", "bigint")

    decimal = end.copy()
    step = decimal
    double = not end.expression.is_type(*exp.DataType.REAL_TYPES)
    while isinstance(step, exp.Div):
        step.set("typed", True)  # do not let the generator add an intermediate DOUBLE
        if step.expression.is_type(exp.DType.DOUBLE):
            # Read back the value of the cast. A direct float to decimal cast can lose
            # significant digits. PostgreSQL writes a round-trippable float as text.
            text = exp.cast(step.expression, exp.DType.TEXT)
            step.set("expression", exp.cast(text, exp.DType.DECIMAL))
            double = True
        if not isinstance(step.this, exp.Div):
            break
        step = step.this

    # A scale of 400 leaves guard digits even for a subnormal DOUBLE.
    one = sqlglot.parse_one("(1 + 0e-400)")
    key = "this" if step.expression.unnest().is_string else "expression"
    value = step.args[key]
    if isinstance(value, exp.Binary):
        value = exp.Paren(this=value)
    step.set(key, exp.Paren(this=exp.Mul(this=one, expression=value)))
    result: exp.Expr = decimal
    if double:
        # PostgreSQL raises instead of rounding to zero below half the smallest DOUBLE.
        # Read through text so this branch also type-checks for an INTERVAL or MONEY
        # dividend. In that case only the original expression will be evaluated.
        small = exp.LT(
            this=exp.Abs(this=exp.cast(exp.cast(decimal, exp.DType.TEXT), exp.DType.DECIMAL)),
            expression=exp.Literal.number("2.4703282292062327e-324"),
        )
        result = exp.Case().when(small, exp.Literal.string("0")).else_(decimal)
    return exp.Case().when(integer, result).else_(end.copy())


def _starts_with_division(node: exp.Expr) -> bool:
    """Only the first division in a product can still be on two whole numbers."""
    while isinstance(node, exp.Mul | exp.Paren):
        node = node.this
    return isinstance(node, exp.Div)


def _fractions(tree: exp.Expr, dialect: str) -> exp.Expr:
    """sqlglot writes successive slashes together. When a cast on a divisor keeps it
    from casting the dividend, the earlier divisions can run on whole numbers."""
    if dialect not in ("postgres", "sqlite") or not tree.find(exp.Div):
        return tree
    tree = tree.copy()
    # Find the first division of each product before replacing any of its operands.
    chains = []
    for first in tree.find_all(exp.Div):
        if _starts_with_division(first.this):
            continue
        if any(
            side.is_type(exp.DType.DECIMAL, exp.DType.DOUBLE, exp.DType.FLOAT)
            for side in (first.this, first.expression)
        ):
            continue
        end = first
        covered = False
        while isinstance(end.parent, exp.Div) and end.arg_key == "this":
            end = end.parent
            by = end.expression
            if isinstance(by, exp.Cast) and (
                by.is_type(exp.DType.DOUBLE)
                or (by.is_type(exp.DType.DECIMAL) and len(by.to.expressions) == 2)
            ):
                covered = True
        if covered:
            chains.append((first, end))
    for first, end in reversed(chains):
        if dialect == "sqlite":
            first.set("this", exp.cast(first.this, exp.DType.DOUBLE))
        else:
            chain = _postgres_chain(end, first)
            if end is tree:
                return chain
            if chain is not end:
                end.replace(chain)
    return tree


def _render(tree: exp.Expr, dialects: list[str], spec: Spec) -> list[dict[str, str]]:
    """One entry per dialect; under an enumeration, other engines share neutral ANSI_SQL."""
    out: dict[str, str] = {}
    for dialect in dialects:
        if spec.dialects is None:
            out.setdefault(dialect, sql_of(_fractions(tree, dialect), dialect))
        elif dialect in spec.dialects:
            out.setdefault(spec.dialects[dialect], sql_of(tree, dialect))
        else:
            out.setdefault("ANSI_SQL", sql_of(tree))
    return [{"dialect": name, "expression": sql} for name, sql in out.items()]


def _field_name(address: str) -> str:
    """A nested path becomes one name: a dot would read as ``dataset.field``."""
    return address.replace(".", "__")


def _datatype(engine_type: str, dialect: str | None) -> str | None:
    try:
        kind = exp.DataType.build(engine_type, dialect=dialect).this
    except (ParseError, ValueError):
        return None
    for kinds, name in DATATYPES:
        if kind in kinds:
            return name
    return None


def _concept_fields(layer: Any) -> set[tuple[str, str]]:
    """(entity, field) of every field a concept of the layer reads: the layer's dimensions."""
    found: set[tuple[str, str]] = set()
    for concept in layer.concepts or []:
        refs = [concept.field] if concept.field else []
        refs += list(concept.distinct or [])
        found |= {(ref.split(".", 1)[0], ref.split(".", 1)[1]) for ref in refs}
        if concept.predicate:
            found |= set(joins.parse(concept.predicate, "predicate").columns)
    return found


def _dialects(model: Model, entity_ids: list[str]) -> list[str]:
    found = {source_dialect(model, entity_id) for entity_id in entity_ids}
    return sorted(d for d in found if d) or list(FALLBACK_DIALECTS)


def _relationship(model: Model, ref: str, members: set[str]) -> dict[str, Any] | None:
    """An Ossie relationship for an equality join between two layer entities, else None."""
    pair = model.relationships.get(ref)
    if pair is None:
        return None
    entity, rel = pair
    if not isinstance(rel.join, str) or not isinstance(rel.to, str) or rel.to not in members:
        return None
    if rel.cardinality not in SWAP or rel.rows_with_more_than_one is not None:
        return None  # the columns of the target are no key of it (D-056)
    parsed = joins.parse(rel.join)
    if parsed.expression:
        return None
    sides: dict[str, list[str]] = {entity.id: [], rel.to: []}
    columns = list(parsed.columns)
    for left, right in zip(columns[::2], columns[1::2], strict=True):
        if left[0] != entity.id or right[0] != rel.to:
            return None  # a self-reference or a reversed condition: kept as text
        sides[entity.id].append(_field_name(left[1]))
        sides[rel.to].append(_field_name(right[1]))
    many, one = (rel.to, entity.id) if SWAP[rel.cardinality] else (entity.id, rel.to)
    return {
        "name": ref.replace(".", "__"),
        "from": many,
        "to": one,
        "from_columns": sides[many],
        "to_columns": sides[one],
        "ai_context": rel.meaning.strip(),
    }


def _rows(model: Model, layer: Layer, item: LayerEntity) -> str:
    """Which rows of its table a dataset stands for, as a person says it."""
    if item.picked_by_join:
        by = " and ".join(fan_out.joins_to(model, layer, item.entity))
        join = f"the join {by}" if by else "a join"
        return f"the row that {join} finds, never the table alone"
    if item.all_versions:
        return EVERY_ROW
    rule = item.current_row_rule or model.entities[item.entity].keys.current_row_rule
    return f"the rows where {rule}" if rule else EVERY_ROW


def _instructions(
    model: Model,
    layer: Layer,
    in_role: dict[str, str],
    unheld: list[str],
    repeated: dict[str, list[str]],
) -> str:
    lines = [f"Layer {layer.id} ({layer.status}). {layer.purpose}"]
    required = [c for c in layer.concepts or [] if c.required]
    if required:
        lines.append("Apply on every query:")
        for concept in required:
            form = concept.predicate or (
                f"distinct on {', '.join(concept.distinct)}"
                if concept.distinct
                else f"fix {concept.field}"
            )
            lines.append(f"- {concept.id}: {form}. {concept.meaning.strip()}")
    predicates = {c.id: c.predicate for c in layer.concepts or [] if c.predicate}
    applied = [m for m in layer.measures or [] if m.applies]
    if applied:
        lines.append("Apply with the metric, on top of the default filters of its dataset (D-071):")
        lines += [
            f"- {m.id}: {m.applies}: {predicates.get(m.applies or '', 'no predicate')}"
            for m in applied
        ]
    if in_role:
        lines.append("Datasets that read one entity in a role, and the rows each stands for:")
        for item in layer.entities:
            if item.entity in in_role:
                rows = _rows(model, layer, item)
                lines.append(f"- {item.entity}, a role of {in_role[item.entity]}: {rows}")
    if unheld:
        lines.append("Joins the relationships list cannot hold:")
        for ref in unheld:
            pair = model.relationships.get(ref)
            if pair is not None:
                lines.append(f"- {ref}: {pair[1].join} ({pair[1].cardinality_text})")
    if repeated:
        lines.append("Aggregate over each row of the grain once (a relationship repeats them):")
        measures = {m.id: m for m in layer.measures or []}
        for measure_id, refs in sorted(repeated.items()):
            names = ", ".join(ref.replace(".", "__") for ref in refs)
            grain = measures[measure_id].grain.entity
            lines.append(f"- {measure_id}, at the grain of {grain}: {names}")
    if layer.untested:
        lines.append("Untested by the equivalence corpus (D-023):")
        lines += [f"- {u.kind} {u.id}: {u.reason.strip()}" for u in layer.untested]
    for hazard_id in layer.hazards or []:
        hazard = model.hazards.get(hazard_id)
        if hazard is not None:
            lines.append(f"Hazard {hazard.id}: {hazard.title}. {hazard.description.strip()}")
    statuses = ", ".join(f"{e.entity} {status_of(model, e.entity)}" for e in layer.entities)
    lines.append(f"Evidence status: {statuses}.")
    return "\n".join(lines) + "\n"


def export(model: Model, layer_id: str, spec_version: str = DEFAULT_VERSION) -> Export:
    spec = SPECS.get(spec_version)
    if spec is None:
        raise ExportError(f"unknown Ossie version {spec_version!r}; one of {', '.join(SPECS)}")
    return export_of(model, layer_id, lambda asked: _export(model, asked, spec))


def _export(whole: Model, asked: Layer, spec: Spec) -> Export:
    model, layer = roles.view(whole, asked)  # below, a role is an entity of its own (D-063)
    in_role = {e.role: e.entity for e in asked.entities if e.role}
    out = Export()
    members = [e.entity for e in layer.entities]
    dialects = _dialects(model, members)
    time_fields: dict[str, set[str]] = {}
    for measure in layer.measures or []:
        if measure.time:
            owner, _, field = measure.time.field.partition(".")
            time_fields.setdefault(owner, set()).add(field)
    dimensions = _concept_fields(layer)
    datasets = []
    for item in layer.entities:
        entity = model.entities[item.entity]
        own = source_dialect(model, entity.id)
        reads: dict[str, Any] = {
            "current_row_rule": item.current_row_rule or entity.keys.current_row_rule
        }
        if not item.read_by_rule:  # a rule of the entity does not apply here (D-053, D-063)
            reads = {"current_row_rule": None, "rows": item.rows}
        if entity.id in in_role:
            reads["role_of"] = in_role[entity.id]
        fields = []
        for fld in entity.fields:
            address = fld.path or fld.name
            column = exp.column(address) if fld.path is None else exp.to_column(address)
            per_dialect = _render(column, dialects, spec)
            row: dict[str, Any] = {
                "name": _field_name(address),
                "expression": {"dialects": per_dialect},
                "description": fld.meaning.strip(),
            }
            datatype = _datatype(fld.type, own) if spec.datatype else None
            if datatype is not None:
                row["datatype"] = datatype
            if address in time_fields.get(entity.id, set()):
                row["dimension"] = {"is_time": True}
            elif (entity.id, address) in dimensions:
                row["dimension"] = {"is_time": False}
            fields.append(row)
        datasets.append(
            {
                "name": entity.id,
                "source": entity.physical_name,
                "primary_key": [_field_name(k) for k in entity.keys.primary],
                "description": entity.grain.strip(),
                "fields": fields,
                "custom_extensions": _extension(
                    spec,
                    {
                        "evidence_status": status_of(model, entity.id),
                        **reads,
                        "default_filters": list(item.default_filters or []),
                    },
                ),
            }
        )
    relationships, unheld, held = [], [], []
    for ref in layer.join_names:
        found = _relationship(model, ref, set(members))
        if found is None:
            unheld.append(ref)
        else:
            relationships.append(found)
            held.append(ref)
    # what a tool that joins by the exported relationships would count twice (D-029)
    exported = fan_out.edges(model, held)[0]
    repeated = {
        m.id: refs
        for m in layer.measures or []
        if fan_out.row_sensitive(m) and (refs := fan_out.repeating(m.grain.entity, exported))
    }
    metrics = []
    for measure in layer.measures or []:
        tree = sqlglot.parse_one(_aggregate(measure.aggregation, measure.expression))
        rendered = _render(tree, dialects, spec)
        extra: dict[str, Any] = {"aggregation": measure.aggregation}
        extra["grain"] = {"entity": measure.grain.entity, "fields": list(measure.grain.fields)}
        if measure.suppressed:
            extra["suppressed"] = measure.suppressed
        if measure.applies:
            extra["applies"] = measure.applies
        if measure.hazards:
            extra["hazards"] = list(measure.hazards)
        metrics.append(
            {
                "name": measure.id,
                "description": measure.meaning.strip(),
                "expression": {"dialects": rendered},
                "custom_extensions": _extension(spec, extra),
            }
        )
    document: dict[str, Any] = {"version": spec.version} if spec.flat else {}
    document |= {
        "name": layer.id,
        "description": layer.purpose,
        "ai_context": {"instructions": _instructions(model, layer, in_role, unheld, repeated)},
        "datasets": datasets,
    }
    if relationships:
        document["relationships"] = relationships
    document["metrics"] = metrics
    document["custom_extensions"] = _extension(
        spec,
        {
            "layer_status": layer.status,
            "consumer": layer.consumer,
            "required_concepts": [c.id for c in layer.concepts or [] if c.required],
            "hazards": list(layer.hazards or []),
            **({"untested": [u.model_dump() for u in layer.untested]} if layer.untested else {}),
        },
    )
    if not spec.flat:
        document = {"semantic_model": [document]}
    out.files[f"{layer.id}.ossie.yaml"] = dump_export_yaml(document)
    where = f"vendor {spec.vendor}" + ("" if spec.vendor == VENDOR else f", key {VENDOR}")
    out.warnings += [
        f"pinned to the Ossie core specification {spec.version} ({spec.note}), read "
        f"{spec.read_on}: {spec.url}",
        "required concepts, hazards, evidence status and untested elements travel as text in "
        "ai_context and as "
        f"JSON in custom_extensions ({where})",
        (
            "dialect names follow sqlglot; OSSIE_SQL_2026 (the only dialect the document "
            "defines) is not written"
            if spec.dialects is None
            else "dialects come from the document's enumeration: engines it does not list are "
            "written once, as neutral ANSI_SQL"
        ),
        "no JSON Schema is published for the pinned version; structural tests only",
    ]
    out.warnings += [
        f"dataset {item.entity}: a role of {in_role[item.entity]}, over its whole table; it stands "
        f"for {rows}, which is text in ai_context and in custom_extensions, and a tool that does "
        "not read them reads every row"
        for item in layer.entities
        if item.entity in in_role and (rows := _rows(model, layer, item)) != EVERY_ROW
    ]
    if not spec.datatype:
        out.warnings.append("field types: the document has no datatype key; not written")
    out.warnings += [
        f"join {ref}: not an equality join to the one side between two layer entities; "
        "kept as text in ai_context"
        for ref in unheld
    ]
    out.warnings += [
        f"metric {measure_id}: the relationship {', '.join(r.replace('.', '__') for r in refs)} "
        "repeats the rows of its grain, and an Ossie metric has no grain: a tool that joins "
        "before it aggregates counts them more than once. The grain is in custom_extensions "
        "and the rule in ai_context"
        for measure_id, refs in sorted(repeated.items())
    ]
    filtered = [m.id for m in layer.measures or [] if m.suppressed]
    if filtered:
        out.warnings.append(
            "Ossie metrics have no filter; suppressed-cell handling is in custom_extensions for "
            + ", ".join(filtered)
        )
    out.warnings += [
        f"metric {m.id}: the predicate of {m.applies} is not applied, because an Ossie metric has "
        "no filter; it is text in ai_context, and a tool that does not read it counts the rows it "
        "leaves out"
        for m in layer.measures or []
        if m.applies
    ]
    out.warnings += [
        f"measure {m.id}: aggregation none, an expression read at its grain, not an aggregate"
        for m in layer.measures or []
        if m.aggregation == "none" and not sqlglot.parse_one(m.expression).find(exp.AggFunc)
    ]
    if layer.status != "reviewed":
        out.warnings.append(f"layer {layer.id} is {layer.status}, not reviewed")
    return out
