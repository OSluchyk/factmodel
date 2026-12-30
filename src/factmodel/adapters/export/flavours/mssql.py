"""SQL Server flavour: the generic one, with a ``KEY_COLUMN_USAGE`` query the engine runs.

SQL Server's ``KEY_COLUMN_USAGE`` has no ``position_in_unique_constraint``. The read does not
need it there: SQL Server takes a foreign key only when its target columns stand in the order of
a primary or unique key of the target, and the read pairs the columns in the order of that key.
"""

from factmodel.adapters.export.flavours import generic
from factmodel.adapters.export.flavours.generic import constraints, enforced, extras, fields
from factmodel.model.types import Source

__all__ = ["constraints", "enforced", "export_queries", "extras", "fields"]

EXTRA_VIEWS: tuple[str, ...] = ()
READS_CATALOG = True
EXPORT_NOTES: tuple[str, ...] = ()


def export_queries(source: Source) -> dict[str, str]:
    queries = generic.export_queries(source)
    usage = queries["KEY_COLUMN_USAGE"]
    queries["KEY_COLUMN_USAGE"] = usage.replace(", position_in_unique_constraint", "")
    return queries
