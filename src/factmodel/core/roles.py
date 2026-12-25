"""A layer read by the names it gives its entities (D-053, D-063).

An item of a layer reads an entity by a role, or by the entity id where it has none. ``view``
gives the layer and the model as every reader of a layer understands them: one entity for each
item, under the name the layer reads it by, and one relationship for each join, with both ends
under those names. So a rule about the joins, the grain or the rows of an entity holds for each
role apart, and none of them knows roles. A layer that names no role is its own view.

The view answers for one layer only. The probes, the evidence and the hazards of a model stand on
entity ids and relationship keys, and ``Model.origin`` leads from a name of the view to them.
"""

from dataclasses import replace

from factmodel.model import joins as conditions
from factmodel.model.loader import Model
from factmodel.model.types import Entity, Layer, LayerJoin, Relationship


def _ends(join: str | LayerJoin, source: Entity, rel: Relationship) -> tuple[str, str]:
    """The names a join reads the source and the single target of its relationship by."""
    near = far = None
    if isinstance(join, LayerJoin):
        near, far = join.source, join.target
    return near or source.id, far or rel.targets[0]


def _between(rel: Relationship, source: str, near: str, far: str) -> str | None:
    """The condition of a relationship with its two ends under the names ``near`` and ``far``.
    A text that does not read stays as it is: the loader has named it."""
    if not isinstance(rel.join, str):
        return None
    try:
        return conditions.condition(rel.join, source, rel.targets[0], near, far).sql()
    except conditions.JoinError:
        return rel.join


def view(model: Model, layer: Layer) -> tuple[Model, Layer]:
    """The model and the layer with every item and join under the name the layer gives it."""
    if not layer.reads_by_role:
        return model, layer
    items = {item.name: item.entity for item in layer.entities}
    links: dict[str, dict[str, Relationship]] = {name: {} for name in items}
    origins = dict(items)
    names = layer.join_names
    for join, name in zip(layer.joins or [], names, strict=True):
        ref = join if isinstance(join, str) else join.join
        origins[name] = ref
        pair = model.relationships.get(ref)
        if pair is None:
            continue
        source, rel = pair
        near = name.partition(".")[0]
        if rel.is_target_set:
            links.setdefault(near, {})[rel.key] = rel
            continue
        near, far = _ends(join, source, rel)
        text = _between(rel, source.id, near, far)
        changed = rel.model_copy(update={"to": far, "join": text})
        links.setdefault(near, {})[rel.key] = changed
    entities = dict(model.entities)
    for name, entity_id in items.items():
        entity = model.entities.get(entity_id)
        if entity is None:
            continue
        own = links[name]
        # the item under the entity id keeps the relationships no join of the layer names
        others = [r for r in entity.relationships if name == entity_id and r.key not in own]
        update = {"id": name, "relationships": [*own.values(), *others]}
        entities[name] = entity.model_copy(update=update)
    shown = [e.model_copy(update={"entity": e.name, "role": None}) for e in layer.entities]
    seen = layer.model_copy(update={"entities": shown, "joins": names})
    return replace(model, entities=entities, origins=origins), seen
