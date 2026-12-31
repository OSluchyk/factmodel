"""Exporters: a semantic layer written for another tool.

Each exporter returns the files it writes and a list of warnings for what the target cannot
express; nothing is dropped silently. Evidence status travels as metadata where the target has
a place for it.
"""

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from factmodel.adapters.base import AdapterError, UnknownDialect, dialect_for
from factmodel.core import roles
from factmodel.core.status import effective_status
from factmodel.model import uses
from factmodel.model.loader import Model
from factmodel.model.sql_text import sql_of
from factmodel.model.types import Layer


@dataclass
class Export:
    files: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)  # the warnings about an entity not exported


class ExportError(ValueError):
    """A layer that cannot be exported."""


def layer_of(model: Model, layer_id: str) -> Layer:
    """The layer, when the model holds each entity it lists, each name it gives one says which
    rows it means, and every join, predicate and expression of it reads. A current-row rule
    is carried as text and not read here, as the gate does not read it either."""
    layer = model.layers.get(layer_id)
    if layer is None:
        raise ExportError(f"layer {layer_id!r} not found")
    for item in layer.entities:
        if item.entity not in model.entities:
            raise ExportError(f"layer {layer_id!r}: entity {item.entity!r} not found")
    for code, _, message in roles.unclear(model, layer):
        raise ExportError(f"layer {layer_id!r}: {message} [{code}]")
    for unread in uses.read(layer, model.entities).unread:
        if not unread.part.startswith("current row rule"):
            raise ExportError(f"layer {layer_id!r}: {unread.part} does not read: {unread.reason}")
    return layer


def entities_in(expression: str) -> set[str]:
    return {c.table for c in sqlglot.parse_one(expression).find_all(exp.Column) if c.table}


def unqualified(expression: str | exp.Expr, dialect: str | None = None) -> str:
    """The expression with entity qualifiers removed (columns of one table)."""
    tree = sqlglot.maybe_parse(expression)
    for col in tree.find_all(exp.Column):
        col.set("table", None)
    return sql_of(tree, dialect)


def status_of(model: Model, entity_id: str) -> str:
    entity = model.entities[entity_id]
    return effective_status(entity.evidence, model.evidence)


def source_dialect(model: Model, entity_id: str) -> str | None:
    source = model.sources.get(model.entities[entity_id].source or "")
    if source is None:
        return None
    try:
        return dialect_for(source.engine, source.dialect)
    except UnknownDialect as error:
        raise ExportError(str(error)) from error
    except AdapterError:
        return None
