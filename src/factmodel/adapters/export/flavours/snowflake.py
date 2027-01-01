"""Snowflake flavour: the generic one without ``KEY_COLUMN_USAGE``, a view Snowflake does not have.

Without it no key has columns, so the snapshot holds none and lists each key by name.
"""

from factmodel.adapters.export.flavours import generic
from factmodel.adapters.export.flavours.generic import constraints, enforced, extras, fields
from factmodel.model.types import Source

__all__ = ["constraints", "enforced", "export_queries", "extras", "fields"]

EXTRA_VIEWS: tuple[str, ...] = ()
READS_CATALOG = True
EXPORT_NOTES = (
    "Snowflake has no view KEY_COLUMN_USAGE, which gives the columns of a key. Without it the",
    "snapshot holds no primary, unique or foreign key. It lists the keys it did not read under",
    "extensions.keys_not_read (foreign keys) and extensions.declared_keys_not_read (primary and",
    "unique keys).",
)


def export_queries(source: Source) -> dict[str, str]:
    queries = generic.export_queries(source)
    del queries["KEY_COLUMN_USAGE"]
    return queries
