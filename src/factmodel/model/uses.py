"""What a layer reads of the data: every ``entity.field`` and the part of the layer that names it.

One reader for the layers stage (the hazards a layer inherits), ``fact probe generate`` (a
``null_rate`` per field a layer reads) and ``fact status`` (what of a layer rests on no
measurement). A part that cannot be read is returned as unread, never guessed.

The parts, by kind:

- ``concept field``, ``concept distinct``: the field references of a concept;
- ``concept predicate``: the columns of a predicate, each ``<entity>.<field>``;
- ``concept values_table``: the columns of a values table bound to an entity;
- ``measure expression``, ``measure grain``, ``measure time``, ``measure rollup``: the columns
  of the expression, the grain fields, the time field and the field of each rollup;
- ``current row rule``: the columns of a layer entity's rule, a bare column read as a field of
  that entity;
- ``join``: the columns of the condition of each join of the layer.

A field is one of an entity of the files: where the layer reads the entity in a role (D-053), the
role is read as the entity it names, so a field two roles read is one field.
"""

from collections.abc import Mapping
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from factmodel.model import joins
from factmodel.model.types import Entity, Layer


@dataclass(frozen=True)
class Use:
    entity: str
    address: str
    kind: str
    part: str  # the layer element that reads it, as a person names it

    @property
    def field(self) -> str:
        return f"{self.entity}.{self.address}"


@dataclass(frozen=True)
class Unread:
    part: str
    reason: str


@dataclass(frozen=True)
class Read:
    uses: tuple[Use, ...]
    unread: tuple[Unread, ...]


def split(ref: str) -> tuple[str, str]:
    """(entity, field address) of a field reference ``<entity>.<field>``."""
    entity, _, address = ref.partition(".")
    return entity, address


def columns(text: str, what: str = "expression") -> list[tuple[str, str]]:
    """(entity, field address) of every column of a layer expression; JoinError when the text
    does not read as an expression whose columns are all ``<entity>.<field>``. ``what`` names
    the text in the message (a join, a predicate, an expression)."""
    return list(joins.parse(text, what).columns)


def _rule_columns(text: str, entity: str) -> list[tuple[str, str]]:
    try:
        tree = sqlglot.parse_one(text)
    except sqlglot.errors.ParseError as error:
        why = error.errors[0]["description"] if error.errors else str(error)
        raise joins.JoinError(f"cannot parse current-row rule: {why}") from error
    except sqlglot.errors.TokenError as error:
        raise joins.JoinError(f"cannot parse current-row rule: {error}") from error
    found = [(col.table or entity, col.name) for col in tree.find_all(exp.Column)]
    if not found:
        raise joins.JoinError("the current-row rule names no column")
    return found


def read(layer: Layer, entities: Mapping[str, Entity]) -> Read:
    """Every field the layer reads, in layer order, once per part that reads it."""
    uses: list[Use] = []
    unread: list[Unread] = []
    items = {item.name: item.entity for item in layer.entities}

    def add(kind: str, part: str, found: list[tuple[str, str]]) -> None:
        uses.extend(Use(items.get(name, name), address, kind, part) for name, address in found)

    def expression(kind: str, part: str, text: str) -> None:
        try:
            add(kind, part, columns(text, kind.rpartition(" ")[2]))
        except joins.JoinError as error:
            unread.append(Unread(part, str(error)))

    for item in layer.entities:
        if item.current_row_rule:
            part = f"current row rule of {item.name}"
            try:
                add("current row rule", part, _rule_columns(item.current_row_rule, item.entity))
            except joins.JoinError as error:
                unread.append(Unread(part, str(error)))
    for ref in layer.relationships:
        owner_id, _, key = ref.partition(".")
        owner = entities.get(owner_id)
        rel = next((r for r in owner.relationships if r.key == key), None) if owner else None
        part = f"join {ref}"
        if rel is None:
            unread.append(Unread(part, "the relationship is not in the model"))
        elif not isinstance(rel.join, str):
            unread.append(Unread(part, "a target set or an unresolved link has no condition"))
        else:
            expression("join", part, rel.join)
    for concept in layer.concepts or []:
        part = f"concept {concept.id}"
        if concept.field:
            add("concept field", part, [split(concept.field)])
        add("concept distinct", part, [split(ref) for ref in concept.distinct or []])
        if concept.predicate:
            expression("concept predicate", part, concept.predicate)
        table = concept.values_table
        if table is not None and table.entity is not None:
            add("concept values_table", part, [(table.entity, c) for c in table.columns])
    for measure in layer.measures or []:
        part = f"measure {measure.id}"
        expression("measure expression", part, measure.expression)
        add("measure grain", part, [(measure.grain.entity, f) for f in measure.grain.fields])
        if measure.time:
            add("measure time", part, [split(measure.time.field)])
        rollups = [(measure.grain.entity, r.field) for r in measure.rollups or []]
        add("measure rollup", part, rollups)
    return Read(tuple(uses), tuple(unread))


def fields(layer: Layer, entities: Mapping[str, Entity]) -> list[str]:
    """Each ``entity.field`` the layer reads, once, in the order first read."""
    return list(dict.fromkeys(use.field for use in read(layer, entities).uses))
