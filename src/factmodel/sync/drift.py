"""Drift between two snapshots of a source and the model (spec/VOCABULARY.md, section 11).

A pure function over snapshots and entities. It never names an engine: it compares names,
nullability, ``type_class`` (with ``repeated``) and declared constraints, the neutral parts of
a snapshot. ``object_name`` and ``same_class`` are the one rule every reader that pairs an
entity with a snapshot object, or compares two reads of a field, uses.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from factmodel.adapters.types import element, type_class
from factmodel.core.drafts import slug
from factmodel.model.types import Entity, Snapshot, SnapshotField, SnapshotObject


@dataclass(frozen=True, order=True)
class DriftItem:
    object: str
    field: str
    kind: str
    drift_class: str
    detail: str
    entity: str | None

    @property
    def key(self) -> str:
        """A stable identity for the item, used to avoid opening the same finding twice."""
        return f"{self.kind}:{self.object}" + (f".{self.field}" if self.field else "")


def _fields(obj: SnapshotObject) -> dict[str, SnapshotField]:
    return {f.path or f.name: f for f in obj.fields}


def _constraints(obj: SnapshotObject) -> set[tuple[str, tuple[str, ...], str]]:
    out = set()
    for c in obj.constraints or []:
        ref = f"{c.references.object}({','.join(c.references.fields)})" if c.references else ""
        out.add((c.constraint_type, tuple(c.fields), ref))
    return out


class DriftError(ValueError):
    """The snapshots and the model cannot be compared as they stand."""


def object_name(physical_name: str, names: Collection[str] = ()) -> str:
    """The name a snapshot gives the object of an entity. An adapter names an object without
    its schema, and ``physical_name`` may hold one: ``sales.orders`` is the object ``orders``.
    A snapshot in ``names`` that holds the whole name keeps it: the dot is then in the name."""
    return physical_name if physical_name in names else physical_name.rpartition(".")[2]


def modelled(
    entities: Mapping[str, Entity], source: str | None, names: Collection[str] = ()
) -> dict[str, Entity]:
    """Entities of this source, by the name a snapshot gives their object (``object_name``).
    Two entities whose ``physical_name`` differs and that name one object are refused: a
    snapshot holds an object without its schema, so a change could not be said to be about
    one of them. Two entities with one ``physical_name`` describe one table twice: the later
    one stands for the object, as before."""
    found: dict[str, Entity] = {}
    for entity in entities.values():
        if entity.source != source:
            continue
        name = object_name(entity.physical_name, names)
        other = found.get(name)
        if other is not None and other.physical_name != entity.physical_name:
            first, second = sorted([other, entity], key=lambda item: item.id)
            raise DriftError(
                f"the entities {first.id} ({first.physical_name}) and {second.id} "
                f"({second.physical_name}) of source {source!r} both name the object {name!r}; "
                "a snapshot holds an object without its schema, so they cannot be told apart"
            )
        found[name] = entity
    return found


def _nested(fld: SnapshotField) -> tuple[int, str] | None:
    """How deep a list of lists goes and the class of its innermost value, read from the type
    text (D-046): a snapshot holds a list of lists as the class ``array`` with ``repeated``,
    and the text keeps the element (``VARCHAR[]`` for a column ``VARCHAR[][]``). None when the
    text does not say so in brackets: the nesting of that read is then not known."""
    depth, text = 1, fld.type
    while (inner := element(text)) is not None:
        depth, text = depth + 1, inner
    cls = type_class(text)
    return None if depth == 1 or cls == "array" else (depth, cls)


def says(fld: SnapshotField) -> str:
    """The class of a field in words: ``text``, ``array of text`` for a list of values, or
    ``array of array of text`` for a list of lists whose type text names the element."""
    cls = fld.type_class or "unknown"
    if not fld.repeated:
        return cls
    nested = _nested(fld) if cls == "array" else None
    if nested is None:
        return f"array of {cls}"
    return "array of " * nested[0] + nested[1]


def _shape(fld: SnapshotField) -> tuple[bool, str | None]:
    """Whether the field holds a list of values, and the class of one value (D-040). The class
    ``array`` without ``repeated`` says a list and not what it holds: the class of one value is
    then unknown. With ``repeated`` it says a list of lists, and one value is an ``array``."""
    if fld.type_class == "array" and not fld.repeated:
        return True, None
    return bool(fld.repeated), fld.type_class or "unknown"


def same_class(a: SnapshotField, b: SnapshotField) -> bool:
    """Two reads of a field say the same class (D-040): both one value or both a list, of the
    same class. A list whose element class one read does not know (``array`` without
    ``repeated``) is not told apart from a list of any class, a list of lists among them. Two
    lists of lists are the same when they go as deep and hold the same class at the bottom, or
    when the type text of one of them does not say (D-046)."""
    (list_a, cls_a), (list_b, cls_b) = _shape(a), _shape(b)
    if not (list_a == list_b and (cls_a is None or cls_b is None or cls_a == cls_b)):
        return False
    if list_a and cls_a == cls_b == "array":
        nested_a, nested_b = _nested(a), _nested(b)
        return nested_a is None or nested_b is None or nested_a == nested_b
    return True


def drift(
    previous: Snapshot | None, latest: Snapshot, entities: Mapping[str, Entity]
) -> list[DriftItem]:
    """Every change, classified. Without a previous snapshot, every object counts as new."""
    before = {o.name: o for o in previous.objects} if previous else {}
    after = {o.name: o for o in latest.objects}
    model = modelled(entities, latest.source, set(before) | set(after))
    items: list[DriftItem] = []

    def add(obj: str, field: str, kind: str, cls: str, detail: str) -> None:
        entity = model.get(obj)
        items.append(DriftItem(obj, field, kind, cls, detail, entity.id if entity else None))

    for name in sorted(set(after) - set(before)):
        known = name in model
        detail = "already modelled" if known else f"draft entity {slug(name)}"
        add(name, "", "new_object", "no_effect" if known else "new_fact", detail)
    for name in sorted((set(before) | set(model)) - set(after)):
        add(name, "", "dropped_object", "lost_fact" if name in model else "no_effect", "gone")
    for name in sorted(set(before) & set(after)):
        entity = model.get(name)
        old, new = _fields(before[name]), _fields(after[name])
        addresses = {f.address for f in entity.fields} if entity else set()

        known = entity is not None

        def cls(changed: str, known: bool = known) -> str:
            return changed if known else "no_effect"

        for address in sorted(set(new) - set(old)):
            has = address in addresses
            add(name, address, "new_field", "no_effect" if has or not entity else "new_fact", "")
        for address in sorted(set(old) - set(new)):
            gone = "lost_fact" if address in addresses else "no_effect"
            add(name, address, "dropped_field", gone, "")
        for address in sorted(set(old) & set(new)):
            a, b = old[address], new[address]
            if not same_class(a, b):
                detail = f"{says(a)} -> {says(b)}"
                add(name, address, "type_class_change", cls("changed_fact"), detail)
            elif a.type != b.type:
                add(name, address, "type_text_change", "no_effect", f"{a.type} -> {b.type}")
            if a.nullable != b.nullable:
                detail = f"nullable {str(a.nullable).lower()} -> {str(b.nullable).lower()}"
                add(name, address, "nullability_change", cls("changed_fact"), detail)
        if _constraints(before[name]) != _constraints(after[name]):
            removed = sorted(_constraints(before[name]) - _constraints(after[name]))
            added = sorted(_constraints(after[name]) - _constraints(before[name]))
            detail = "; ".join(
                f"{verb} {kind}({', '.join(cols)}){' -> ' + ref if ref else ''}"
                for verb, group in (("removed", removed), ("added", added))
                for kind, cols, ref in group
            )
            add(name, "", "constraint_change", cls("changed_fact"), detail)
    return sorted(items)
