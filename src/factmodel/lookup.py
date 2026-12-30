"""``fact lookup``: what a reader of a model or a release needs about one layer, entity or
hazard, in plain text, with every relationship key resolved to its join (the model-lookup need
found when the reference consumers were written: the join behind each relationship key, and
the value tables a request needs)."""

from collections.abc import Sequence

from factmodel.core import fan_out, roles
from factmodel.core.derived import LAYER_JOINS, shipped_unmatched, unmatched
from factmodel.model.loader import Model


class LookupError_(ValueError):
    """The id is not in the model."""


def _hazard_lines(model: Model, ids: list[str]) -> list[str]:
    out = []
    for hazard_id in ids:
        hazard = model.hazards.get(hazard_id)
        if hazard is not None:
            out.append(f"  {hazard.id} {hazard.title} ({hazard.status}): {hazard.description}")
    return out


def _unmatched_line(
    model: Model, layer_path: str, ref: str, source: str, targets: Sequence[str]
) -> str:
    """The rows of each side that find no row on the other, as ``joins.tsv`` holds them: from
    the evidence where the folder has ``evidence/``, else from the layer's shipped
    ``generated/joins.tsv`` (a release that does not export the evidence, issue #49)."""
    ref = model.origin(ref)
    if (model.root / "evidence").is_dir():
        found, missing = unmatched(model, ref), "no join_match evidence"
    else:
        found = shipped_unmatched(model.root, layer_path, ref)
        missing = f"no evidence/ and no count in {LAYER_JOINS}"
    if found.pin is None:
        return f"rows with no partner: not measured ({missing})"
    sides = [
        f"{source} {'not measured' if found.source is None else found.source}",
        f"{', '.join(targets)} {'not measured' if found.target is None else found.target}",
    ]
    return f"rows with no partner (an inner join drops them): {', '.join(sides)}; on {found.pin}"


def layer(model: Model, layer_id: str) -> list[str]:
    found = model.layers.get(layer_id)
    if found is None:
        raise LookupError_(f"layer {layer_id!r} not found")
    out = [f"layer {found.id} ({found.status}): {found.purpose}", f"consumer: {found.consumer}"]
    layer_path = next((f.path for f in model.files if f.obj is found), "")
    names = {e.name: e.entity for e in found.entities if e.role}
    model, found = roles.view(model, found)
    out.append("entities:")
    for item in found.entities:
        entity = model.entities.get(item.entity)
        physical = entity.physical_name if entity else "?"
        filters = ", ".join(item.default_filters or []) or "-"
        rule = item.current_row_rule or "none"
        if item.picked_by_join:
            by = ", ".join(fan_out.joins_to(model, found, item.entity)) or "no join of the layer"
            rule = f"{rule}, rows picked by {by}"
        elif item.all_versions:
            rule = f"{rule}, every version is read"
        role = f" (role of {names[item.entity]})" if item.entity in names else ""
        out.append(
            f"  {item.entity}{role} = {physical}; current row: {rule}; default filters: {filters}"
        )
    out.append("joins:")
    for ref in found.join_names:
        pair = model.relationships.get(ref)
        if pair is not None:
            rel = pair[1]
            out.append(f"  {ref}: {rel.join} ({rel.cardinality_text}, {rel.mechanism})")
            out.append(f"    {_unmatched_line(model, layer_path, ref, pair[0].id, rel.targets)}")
    out.append("concepts:")
    for concept in found.concepts or []:
        required = " [required]" if concept.required else ""
        if concept.predicate:
            form = f"predicate {concept.predicate}"
        elif concept.values_table is not None:
            table = concept.values_table
            origin = f"from {table.entity}" if table.entity else f"{len(table.rows or [])} rows"
            form = f"table ({', '.join(table.columns)}), {origin}"
        elif concept.distinct:
            form = f"distinct on {', '.join(concept.distinct)}"
        else:
            values = f" in {concept.values}" if concept.values else ""
            form = f"field {concept.field}{values}"
        out.append(f"  {concept.id}{required}: {form}")
    out.append("measures:")
    repeated = fan_out.measures(model, found)
    answers = fan_out.answers(model, found)
    other_grain = fan_out.at_another_grain(model, found)
    for measure in found.measures or []:
        grain = f"{measure.grain.entity}({', '.join(measure.grain.fields)})"
        extra = []
        if measure.time:
            extra.append(f"time {measure.time.field} by {measure.time.granularity}")
        if measure.suppressed:
            extra.append(f"suppressed {measure.suppressed}")
        if measure.companion:
            extra.append(f"companion {measure.companion}")
        if measure.applies:
            extra.append(f"applies {measure.applies}, on top of the default filters")
        if measure.formula_source:
            record = model.evidence.get(measure.formula_source)
            quote = f': "{record.quote}"' if record is not None and record.quote else ""
            extra.append(f"formula {measure.formula_source}{quote}")
        if measure.id in repeated:
            extra.append(
                f"repeated by {', '.join(repeated[measure.id])}: make the rows of "
                f"{measure.grain.entity} distinct before this aggregate"
            )
            extra += [
                f"  {a.join} (rows multiplied by {a.multiplier}): {a.text}"
                for a in answers
                if a.measure == measure.id
            ]
        extra += [
            f"reads {o.entity} and no field of its grain {o.grain}: {o.text}, so it may "
            f"count one row of {o.entity} many times: {o.answer}"
            for o in other_grain
            if o.measure == measure.id
        ]
        out.append(
            f"  {measure.id}: {measure.aggregation}({measure.expression.strip()}) at {grain}"
        )
        out += [f"    {line}" for line in extra]
    out.append("hazards:")
    out += _hazard_lines(model, list(found.hazards or []))
    return out


def entity(model: Model, entity_id: str) -> list[str]:
    found = model.entities.get(entity_id)
    if found is None:
        raise LookupError_(f"entity {entity_id!r} not found")
    out = [f"entity {found.id} = {found.physical_name} ({found.class_}): {found.grain}"]
    out.append(
        f"keys: {', '.join(found.keys.primary) or '-'}; current row: {found.keys.current_row_rule}"
    )
    of = f" of {', '.join(found.keys.version_of)}" if found.keys.version_of else ""
    out.append(f"versions: {found.keys.versions or 'not stated'}{of}")
    out.append("fields:")
    for fld in found.fields:
        values = f" in {fld.values}" if fld.values else ""
        out.append(f"  {fld.path or fld.name} {fld.type}{values}: {fld.meaning}")
    out.append("relationships:")
    for rel in found.relationships:
        status = f" [{rel.status}]" if rel.status else ""
        out.append(
            f"  {found.id}.{rel.key} -> {rel.to}{status}: {rel.join or '-'} "
            f"({rel.cardinality_text})"
        )
    return out


def hazard(model: Model, hazard_id: str) -> list[str]:
    found = model.hazards.get(hazard_id)
    if found is None:
        raise LookupError_(f"hazard {hazard_id!r} not found")
    return [*_hazard_lines(model, [hazard_id]), f"  applies to: {', '.join(found.applies_to)}"]
