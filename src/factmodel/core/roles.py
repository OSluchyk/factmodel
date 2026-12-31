"""A layer read by the names it gives its entities (D-053, D-063).

An item of a layer reads an entity by a role, or by the entity id where it has none. ``view``
gives the layer and the model as every reader of a layer understands them: one entity for each
item, under the name the layer reads it by, and one relationship for each join, with both ends
under those names. So a rule about the joins, the grain or the rows of an entity holds for each
role apart, and none of them knows roles. A layer that names no role is its own view.

The view answers for one layer only. The probes, the evidence and the hazards of a model stand on
entity ids and relationship keys, and ``Model.origin`` leads from a name of the view to them.
"""

import re
from collections.abc import Iterator
from dataclasses import replace

import sqlglot
from sqlglot import exp

from factmodel.model import joins as conditions
from factmodel.model.loader import Model
from factmodel.model.sql_text import sql_of, takes_a_comparison
from factmodel.model.types import Entity, Layer, LayerJoin, Relationship


def _ends(join: str | LayerJoin, source: Entity, rel: Relationship) -> tuple[str, str]:
    """The names a join reads the source and the single target of its relationship by."""
    near = far = None
    if isinstance(join, LayerJoin):
        near, far = join.source, join.target
    return near or source.id, far or rel.targets[0]


def _between(rel: Relationship, source: str, near: str, far: str) -> str | None:
    """The condition of a relationship with its two ends under the names ``near`` and ``far``.
    A text that does not read stays as it is: the loader has named it. A space in front, by which
    the trace keeps a text SQL that had a comment, stays too, and so does an ending that holds a
    comment: with neither, ``LOWER(a.x) = LOWER(b.y)`` is read as the equality form, as it still is
    after an ending of semicolons alone."""
    if not isinstance(rel.join, str):
        return None
    if conditions.EQUALITY.match(rel.join):
        return conditions.equality(rel.join, source, rel.targets[0], near, far)
    try:
        condition = conditions.condition(rel.join, source, rel.targets[0], near, far)
    except conditions.JoinError:
        return rel.join
    keeps_its_text = takes_a_comparison(condition) or _adds_parentheses(rel.join)
    if keeps_its_text and (text := _renamed(rel.join, condition)) is not None:
        return text
    text = sql_of(condition)
    if ending := conditions.comment_at_end(rel.join):
        text = f"{text} {ending}"
    return f" {text}" if rel.join.startswith(" ") else text


def _adds_parentheses(join: str) -> bool:
    """Whether a join is read with parentheses that its text does not have."""
    body = conditions.without_ending(join)
    tree = sqlglot.parse_one(body)
    return conditions.with_columns(body, tree) is not tree


def _renamed(join: str, condition: exp.Expr) -> str | None:
    """The text of a join as it stands, with only its entities under the names ``condition`` has for
    them: it is read as the join is, and compares with a rule or a reference as the join does. An
    ending of semicolons alone is left out, as from any join. A space in front keeps the text from
    the equality form, which the join does not have. None for a join with a column that names no
    entity, which the loader refuses."""
    body = conditions.without_ending(join)
    text = join if conditions.comment_at_end(join) else body
    # both trees hold the same columns from left to right
    tree = conditions.with_columns(body, sqlglot.parse_one(body))
    before = tree.find_all(exp.Column, bfs=False)
    names = {}  # the parser may give one column twice
    for old, new in zip(before, condition.find_all(exp.Column, bfs=False), strict=True):
        entity = old.args.get("table")
        if entity is None or "start" not in entity.meta:
            return None
        names[entity.meta["start"], entity.meta["end"] + 1] = new.args["table"].sql()
    for (start, end), name in sorted(names.items(), reverse=True):
        # quotes may be all that parts the entity from the word before it, as in AND"person".state
        space = " " if re.search(r"\w$", text[:start]) else ""
        text = text[:start] + space + name + text[end:]
    return f" {text}" if conditions.EQUALITY.match(text) else text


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


def unclear(model: Model, layer: Layer) -> Iterator[tuple[str, list[str | int], str]]:
    """Each name of a layer that does not say which rows it means (D-053, item 8, and D-063,
    items 8 and 11): the gate code, the place in the file and what is wrong there. Such a layer
    has no view that a reader may trust."""
    items = {item.name: item.entity for item in layer.entities}
    times: dict[str, int] = {}
    for item in layer.entities:
        times[item.entity] = times.get(item.entity, 0) + 1
    seen: set[str] = set()
    for i, item in enumerate(layer.entities):
        if item.role is None and times[item.entity] > 1:
            message = f"{item.entity!r} is listed {times[item.entity]} times, here with no role"
            yield "role_conflict", ["entities", i], message
        elif item.role not in (None, item.entity) and item.role in model.entities:
            message = f"the role {item.role!r} of {item.entity!r} is the id of another entity"
            yield "role_conflict", ["entities", i, "role"], message
        elif item.role is not None and item.role in seen:
            message = f"the role {item.role!r} is given twice"
            yield "role_conflict", ["entities", i, "role"], message
        seen.add(item.name)
    joined: set[str] = set()
    for i, (join, name) in enumerate(zip(layer.joins or [], layer.join_names, strict=True)):
        if name in joined:
            message = f"{name!r} is listed twice: a relationship joins once from each role"
            yield "role_conflict", ["joins", i], message
        joined.add(name)
        pair = model.relationships.get(join if isinstance(join, str) else join.join)
        if pair is None or isinstance(join, str):
            continue
        source, rel = pair
        if rel.is_target_set and join.target is not None:
            message = f"{join.join!r} has a set of targets, and ``to`` names one role"
            yield "unknown_role", ["joins", i, "to"], message
        ends = [("from", join.source, source.id)]
        ends += [] if rel.is_target_set else [("to", join.target, rel.targets[0])]
        for key, role, entity_id in ends:
            if role is None:
                continue
            if role not in items:
                message = f"{join.join!r} names the role {role!r}, which no entity of the layer has"
            elif items[role] != entity_id:
                message = f"{join.join!r} joins {entity_id!r}, and {role!r} reads {items[role]!r}"
            else:
                continue
            yield "unknown_role", ["joins", i, key], message
