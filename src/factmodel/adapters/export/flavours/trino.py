"""Trino flavour: ``TABLES`` and ``COLUMNS``, the standard views Trino has of those read here."""

from factmodel.adapters.export import REQUIRED_VIEWS
from factmodel.adapters.export.flavours import generic
from factmodel.adapters.export.flavours.generic import constraints, enforced, extras, fields
from factmodel.model.types import Source

__all__ = ["constraints", "enforced", "export_queries", "extras", "fields"]

EXTRA_VIEWS: tuple[str, ...] = ()
READS_CATALOG = True
EXPORT_NOTES = (
    "Trino has no views TABLE_CONSTRAINTS, KEY_COLUMN_USAGE and REFERENTIAL_CONSTRAINTS, so the",
    "snapshot holds no key: no primary, unique or foreign key.",
)


def export_queries(source: Source) -> dict[str, str]:
    queries = generic.export_queries(source)
    return {view: queries[view] for view in REQUIRED_VIEWS}
