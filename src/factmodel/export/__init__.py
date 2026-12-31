"""Exporters: a semantic layer written for another tool.

Each exporter returns the files it writes and a list of warnings for what the target cannot
express; nothing is dropped silently. Evidence status travels as metadata where the target has
a place for it.
"""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from factmodel.adapters.base import AdapterError, UnknownDialect, dialect_for
from factmodel.core import roles
from factmodel.core.status import effective_status
from factmodel.model import uses
from factmodel.model.loader import Model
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


def _undeclared(model: Model, layer: Layer) -> str | None:
    """The first field the layer names that an entity it lists does not declare, as a sentence.
    ``<entity>.*`` names no field, and a current-row rule is carried as text and not read."""
    declared = {
        item.entity: {f.address for f in model.entities[item.entity].fields}
        for item in layer.entities
    }
    for use in uses.read(layer, model.entities).uses:
        if use.kind == "current row rule" or use.address == "*" or use.entity not in declared:
            continue
        if use.address not in declared[use.entity]:
            return (
                f"layer {layer.id!r}: {use.part} names {use.address!r}, "
                f"which is not a field of entity {use.entity!r}"
            )
    return None


@contextmanager
def _quiet() -> Iterator[None]:
    """No warning of sqlglot about SQL that is written for no one."""
    logger = logging.getLogger("sqlglot")
    disabled, logger.disabled = logger.disabled, True
    try:
        yield
    finally:
        logger.disabled = disabled


def declared_only(model: Model, layer: Layer, write: Callable[[], Export]) -> Export:
    """What ``write`` gives for the layer, or an ExportError when the layer names a field that an
    entity it lists does not declare (D-083). Any other ExportError of ``write``, such as a
    dialect that is not known, comes first. ``write`` may fail in any way on such a layer, and
    the undeclared field is then what the person has to mend first."""
    why = _undeclared(model, layer)
    if why is None:
        return write()
    try:
        with _quiet():
            write()
    except ExportError:
        raise
    except Exception as error:
        raise ExportError(why) from error
    raise ExportError(why)


def entities_in(expression: str) -> set[str]:
    return {c.table for c in sqlglot.parse_one(expression).find_all(exp.Column) if c.table}


def unqualified(expression: str | exp.Expr, dialect: str | None = None) -> str:
    """The expression with entity qualifiers removed (columns of one table)."""
    tree = sqlglot.maybe_parse(expression)
    for col in tree.find_all(exp.Column):
        col.set("table", None)
    return tree.sql(dialect=dialect)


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
