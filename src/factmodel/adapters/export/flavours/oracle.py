"""Oracle flavour: queries on the data dictionary, and keys that Oracle does not check.

Oracle has no ``INFORMATION_SCHEMA``. The queries read its dictionary, the ``ALL_`` views, and give
the files and the columns of the five standard views, so tables, columns and keys are read as for
any engine. The dictionary names no catalog: only the last part of a location is asked for, and a
source without a location gets the schema of the session. A table that ``ALL_EXTERNAL_TABLES``
lists is ``EXTERNAL``.

``TABLE_CONSTRAINTS`` also has ``status`` and ``validated``, as the dictionary has them. In a file
with either column a key is ``enforced`` only when its row says ``ENABLED`` and ``VALIDATED``; a
file with neither gives the engine's value (D-091).

``KEY_COLUMN_USAGE`` gives a column of a foreign key its own position as the position in the key it
references: the dictionary holds the columns of a foreign key in the order of that key, whatever
order the DDL wrote.
"""

from typing import Any

from factmodel.adapters.export import (
    CONSTRAINT_TYPES,
    Rows,
    fk_enforced,
    schema_of,
    standard_constraints,
)
from factmodel.adapters.export.flavours.generic import extras, fields
from factmodel.model.types import Source

__all__ = ["constraints", "enforced", "export_queries", "extras", "fields"]

EXTRA_VIEWS: tuple[str, ...] = ()
# a file made by hand may name catalogs; the printed queries do not
READS_CATALOG = True
EXPORT_NOTES = (
    "The queries read the data dictionary of Oracle (the ALL_ views), as Oracle has no",
    "INFORMATION_SCHEMA. Oracle holds a name written without quotes in upper case, and location",
    "must name the schema as the dictionary holds it.",
    "TABLE_CONSTRAINTS has the columns status and validated: a key that is not both enabled and",
    "validated is enforced: false in the snapshot.",
)
SESSION_NOTES = (
    "No location: the queries read the schema of the session, and location names another one.",
)
# the columns of TABLE_CONSTRAINTS that hold the state of a key, and what a checked key has there
CHECKED = {"status": "enabled", "validated": "validated"}


def export_notes(source: Source) -> tuple[str, ...]:
    return EXPORT_NOTES if source.location else EXPORT_NOTES + SESSION_NOTES


def enforced(engine: str) -> bool:
    return fk_enforced(engine)


def prepare(rows: Rows) -> Rows:
    """Every row of a ``TABLE_CONSTRAINTS`` that has a column of the state gets both, empty where
    the file has none. A JSON row may lack a key that another row of the file has."""
    keys = rows.get("TABLE_CONSTRAINTS", [])
    if not any(column in row for row in keys for column in CHECKED):
        return rows
    return {**rows, "TABLE_CONSTRAINTS": [{**dict.fromkeys(CHECKED), **row} for row in keys]}


def _unchecked(row: dict[str, Any]) -> bool:
    return any(
        column in row and str(row[column]).strip().lower() != value
        for column, value in CHECKED.items()
    )


def constraints(table: str, rows: Rows, is_enforced: bool) -> list[dict[str, Any]]:
    off = {
        (CONSTRAINT_TYPES.get(str(c["constraint_type"]).upper()), str(c["constraint_name"]))
        for c in rows.get("TABLE_CONSTRAINTS", [])
        if c["table_name"] == table and _unchecked(c)
    }
    keys = standard_constraints(table, rows, is_enforced)
    for key in keys:
        if (key["constraint_type"], key["name"]) in off:
            key["enforced"] = False
    return keys


def export_queries(source: Source) -> dict[str, str]:
    schema = schema_of(source)
    owner = "SYS_CONTEXT('USERENV', 'CURRENT_SCHEMA')" if schema is None else f"'{schema}'"
    return {
        # not a table of its own: the table under a materialized view, the storage of a nested
        # table, the overflow of an index-organized one, a table of an index type
        "TABLES": (
            "SELECT t.owner AS table_schema, t.table_name, "
            "CASE WHEN EXISTS (SELECT 1 FROM all_external_tables e WHERE e.owner = t.owner "
            "AND e.table_name = t.table_name) THEN 'EXTERNAL' ELSE 'BASE TABLE' END AS table_type "
            f"FROM all_tables t WHERE t.owner = {owner} "
            "AND (t.dropped IS NULL OR t.dropped = 'NO') AND t.nested = 'NO' AND t.secondary = 'N' "
            "AND (t.iot_type IS NULL OR t.iot_type = 'IOT') "
            "AND NOT EXISTS (SELECT 1 FROM all_mviews m WHERE m.owner = t.owner "
            "AND m.mview_name = t.table_name) "
            f"UNION ALL SELECT owner, view_name, 'VIEW' FROM all_views WHERE owner = {owner} "
            "UNION ALL SELECT owner, mview_name, 'MATERIALIZED VIEW' "
            f"FROM all_mviews WHERE owner = {owner}"
        ),
        "COLUMNS": (
            "SELECT owner AS table_schema, table_name, column_name, "
            "column_id AS ordinal_position, "
            "CASE nullable WHEN 'N' THEN 'NO' ELSE 'YES' END AS is_nullable, data_type "
            f"FROM all_tab_columns WHERE owner = {owner}"
        ),
        "TABLE_CONSTRAINTS": (
            "SELECT owner AS table_schema, table_name, constraint_name, CASE constraint_type "
            "WHEN 'P' THEN 'PRIMARY KEY' WHEN 'U' THEN 'UNIQUE' ELSE 'FOREIGN KEY' END "
            "AS constraint_type, status, validated FROM all_constraints "
            f"WHERE owner = {owner} AND constraint_type IN ('P', 'U', 'R')"
        ),
        "KEY_COLUMN_USAGE": (
            "SELECT c.owner AS table_schema, c.table_name, c.constraint_name, k.column_name, "
            "k.position AS ordinal_position, CASE c.constraint_type WHEN 'R' THEN k.position END "
            "AS position_in_unique_constraint FROM all_constraints c JOIN all_cons_columns k "
            "ON k.owner = c.owner AND k.constraint_name = c.constraint_name "
            f"WHERE c.owner = {owner} AND c.constraint_type IN ('P', 'U', 'R')"
        ),
        "REFERENTIAL_CONSTRAINTS": (
            "SELECT owner AS constraint_schema, constraint_name, "
            "r_owner AS unique_constraint_schema, r_constraint_name AS unique_constraint_name "
            f"FROM all_constraints WHERE owner = {owner} AND constraint_type = 'R'"
        ),
    }
