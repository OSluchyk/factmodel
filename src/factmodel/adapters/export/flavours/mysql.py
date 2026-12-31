"""MySQL flavour: the standard views, and the target table of a foreign key.

MySQL names every primary key ``PRIMARY``, and a unique key is named within its table only, so
schema and constraint name do not say which table a foreign key points at. The query of
``REFERENTIAL_CONSTRAINTS`` asks for ``referenced_table_name``, a column that the standard
views do not have.
"""

from factmodel.adapters.export.flavours import generic
from factmodel.model.types import Source

EXTRA_VIEWS = generic.EXTRA_VIEWS
READS_CATALOG = generic.READS_CATALOG
enforced = generic.enforced
fields = generic.fields
constraints = generic.constraints
extras = generic.extras


def export_queries(source: Source) -> dict[str, str]:
    queries = generic.export_queries(source)
    # the first match only: a schema or a catalog may have that text in its name
    queries["REFERENTIAL_CONSTRAINTS"] = queries["REFERENTIAL_CONSTRAINTS"].replace(
        "unique_constraint_name FROM", "unique_constraint_name, referenced_table_name FROM", 1
    )
    return queries
