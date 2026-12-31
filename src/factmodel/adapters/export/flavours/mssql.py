"""SQL Server flavour: the generic one, with two queries of its own.

The files are the five standard views. Only the ``REFERENTIAL_CONSTRAINTS`` query also reads views
of the engine's own, ``sys.foreign_keys`` and ``sys.key_constraints``.

SQL Server's ``KEY_COLUMN_USAGE`` has no ``position_in_unique_constraint``. The read does not
need it for a foreign key to a primary or unique key: SQL Server takes one only when its target
columns stand in the order of that key, and the read pairs the columns in that order.

SQL Server also binds a foreign key to a unique index that is no constraint.
``REFERENTIAL_CONSTRAINTS`` then gives the name of the index, no standard view holds its columns,
and a constraint of another table may have the same name. So the query gives an empty target name
for such a key: the read does not hold it and lists it under ``extensions.keys_not_read``. The row
stays, as without it the read could take that of a key of the same name in another schema.
"""

from factmodel.adapters.export.flavours import generic
from factmodel.adapters.export.flavours.generic import constraints, enforced, extras, fields
from factmodel.model.types import Source

__all__ = ["constraints", "enforced", "export_queries", "extras", "fields"]

EXTRA_VIEWS: tuple[str, ...] = ()
READS_CATALOG = True
EXPORT_NOTES = (
    "A foreign key that SQL Server binds to a unique index, and not to a primary or unique key,",
    "is not read: the standard views do not hold the columns of an index. The snapshot lists it",
    "under extensions.keys_not_read.",
)
# the name of the target only where it is a constraint of the target table, and not an index
TARGET = (
    "CASE WHEN EXISTS (SELECT 1 FROM sys.foreign_keys f JOIN sys.key_constraints k "
    "ON k.parent_object_id = f.referenced_object_id AND k.unique_index_id = f.key_index_id "
    "WHERE f.schema_id = SCHEMA_ID(constraint_schema) AND f.name = constraint_name) "
    "THEN unique_constraint_name ELSE '' END AS unique_constraint_name"
)


def export_queries(source: Source) -> dict[str, str]:
    queries = generic.export_queries(source)
    # the first place is the column; a location may hold the same words
    for view, column, own in (
        ("KEY_COLUMN_USAGE", ", position_in_unique_constraint", ""),
        ("REFERENTIAL_CONSTRAINTS", ", unique_constraint_name", f", {TARGET}"),
    ):
        queries[view] = queries[view].replace(column, own, 1)
    return queries
