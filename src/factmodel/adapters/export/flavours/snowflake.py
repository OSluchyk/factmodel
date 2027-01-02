"""Snowflake flavour: the generic one, with the columns of the keys from three ``SHOW`` commands.

Snowflake has no view ``KEY_COLUMN_USAGE``, which gives the columns of a key elsewhere. Extra
files read when present, each the result of one command, as ``.csv`` or ``.json``:

- ``PRIMARY_KEYS`` (``SHOW PRIMARY KEYS``) and ``UNIQUE_KEYS`` (``SHOW UNIQUE KEYS``) need the
  columns ``table_name``, ``constraint_name``, ``column_name`` and ``key_sequence``, and use
  ``schema_name`` and ``database_name`` when they are there;
- ``IMPORTED_KEYS`` (``SHOW IMPORTED KEYS``) needs ``fk_table_name``, ``fk_name``,
  ``fk_column_name``, ``pk_table_name``, ``pk_column_name`` and ``key_sequence``, and uses
  ``fk_schema_name``, ``fk_database_name``, ``pk_schema_name`` and ``pk_database_name``.

The commands and their columns are read from documents of Snowflake and from the public Snowflake
dialect of SQLAlchemy. ``schema_name`` and ``database_name`` of ``UNIQUE_KEYS``, and
``fk_schema_name`` and ``fk_database_name``, are in neither: they are taken from the form of the
others, and a file may lack them. Nothing was run on Snowflake.

Two things about one of these files stop the read with one line: a row without a column it needs,
and 10,000 rows or more. A ``SHOW`` command returns at most 10,000 rows, so such a result may
be cut in the middle of a key. Without the file the keys that only it gives are not held, and
those that ``TABLE_CONSTRAINTS`` names are listed.

A row of another schema or database than the location names is not read, and two databases in the
rows read stop it when the location names none. A foreign key is held when its target is one object
of the snapshot and the file does not name another schema or database for it than for its table.
One that is not held is listed under ``extensions.keys_not_read`` when its table is in the snapshot
and is no view. A key that the standard views give with its columns is held as they give it.
Snowflake does not enforce keys on standard tables: every key is ``enforced: false``.
"""

from typing import Any

from factmodel.adapters.base import AdapterError
from factmodel.adapters.export import Rows, catalog_of, in_order, schema_of, standard_constraints
from factmodel.adapters.export.flavours import generic
from factmodel.adapters.export.flavours.generic import enforced, extras, fields
from factmodel.model.types import Source

__all__ = ["constraints", "enforced", "export_queries", "extras", "fields"]

DECLARED = {"PRIMARY_KEYS": "primary_key", "UNIQUE_KEYS": "unique"}
IMPORTED = "IMPORTED_KEYS"
EXTRA_VIEWS = (*DECLARED, IMPORTED)
READS_CATALOG = True
SHORT_ROWS_LACK = EXTRA_VIEWS
EXPORT_NOTES = (
    "Snowflake has no view KEY_COLUMN_USAGE. The columns of the keys come from the three SHOW",
    "commands at the end. Save each result with the column names it has, as PRIMARY_KEYS,",
    "UNIQUE_KEYS and IMPORTED_KEYS. A SHOW command returns at most 10,000 rows, and a file with",
    "as many stops the read: take it out. A key whose columns the folder does not give",
    "is listed under extensions.keys_not_read (foreign keys) or",
    "extensions.declared_keys_not_read (primary and unique keys).",
    "The SHOW commands and their columns are read from documents of Snowflake and from its public",
    "dialect of SQLAlchemy, and were not run.",
)
SHOW_LIMIT = 10_000  # the rows a SHOW command returns at most

# the name the read gives a column -> the column of the file
KEY_COLUMNS = {
    "table_name": "table_name",
    "constraint_name": "constraint_name",
    "column_name": "column_name",
    "ordinal_position": "key_sequence",
}
KEY_PLACE = {"table_schema": "schema_name", "table_catalog": "database_name"}
IMPORTED_COLUMNS = {
    "table_name": "fk_table_name",
    "constraint_name": "fk_name",
    "column_name": "fk_column_name",
    "target_table": "pk_table_name",
    "target_column": "pk_column_name",
    "ordinal_position": "key_sequence",
}
IMPORTED_PLACE = {
    "table_schema": "fk_schema_name",
    "table_catalog": "fk_database_name",
    "target_schema": "pk_schema_name",
    "target_catalog": "pk_database_name",
}


def prepare(rows: Rows) -> Rows:
    """The rows of the three files under the column names of the standard views, so the schema and
    the catalog of a row are found as in those."""
    out = dict(rows)
    for view in EXTRA_VIEWS:
        if view not in rows:
            continue
        if len(rows[view]) >= SHOW_LIMIT:
            raise AdapterError(
                f"{view} has {len(rows[view]):,} rows, and a SHOW command returns at most "
                f"{SHOW_LIMIT:,}: the result may be cut in the middle of a key. Take the file out "
                "of the folder; the keys that only it gives are then not held"
            )
        needed, place = (
            (IMPORTED_COLUMNS, IMPORTED_PLACE) if view == IMPORTED else (KEY_COLUMNS, KEY_PLACE)
        )
        for row in rows[view]:
            for column in needed.values():
                if column not in row:
                    raise AdapterError(
                        f"{view}: a row has no column {column!r}; save every row of the result "
                        "of the SHOW command, whole and with the column names it has"
                    )
        out[view] = [
            {name: row.get(column) for name, column in {**needed, **place}.items()}
            for row in rows[view]
        ]
    return out


def _keys(table: str, rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The rows of each key of ``table`` by its name, in the order of the key."""
    keys: dict[str, list[dict[str, Any]]] = {}
    for row in in_order([r for r in rows if r["table_name"] == table]):
        keys.setdefault(str(row["constraint_name"]), []).append(row)
    return keys


def _beside(row: dict[str, Any]) -> bool:
    """Whether the target stands in the schema and the database of the table. A place the file
    does not name says nothing."""
    pairs = (("target_schema", "table_schema"), ("target_catalog", "table_catalog"))
    return all(
        row[target] in (None, "") or row[own] in (None, "") or row[target] == row[own]
        for target, own in pairs
    )


def constraints(table: str, rows: Rows, is_enforced: bool) -> list[dict[str, Any]]:
    """The keys of the standard views, and those of the three files that the views do not give."""
    keys = standard_constraints(table, rows, is_enforced)
    held = {(key["constraint_type"], key["name"]) for key in keys}
    found = [
        (kind, name, cols)
        for view, kind in {**DECLARED, IMPORTED: "foreign_key"}.items()
        for name, cols in _keys(table, rows.get(view, [])).items()
        if (kind, name) not in held
    ]
    objects = {t["table_name"] for t in rows["TABLES"]}
    for kind, name, cols in found:
        key: dict[str, Any] = {
            "constraint_type": kind,
            "name": name,
            "fields": [c["column_name"] for c in cols],
        }
        if kind == "foreign_key":
            target = cols[0]["target_table"]
            if target not in objects or not all(
                _beside(c) and c["target_table"] == target for c in cols
            ):
                continue
            key["references"] = {"object": target, "fields": [c["target_column"] for c in cols]}
        keys.append({**key, "enforced": False})
    return sorted(keys, key=lambda k: (k["constraint_type"], k["name"]))


def listed_keys(rows: Rows) -> list[dict[str, Any]]:
    """The foreign keys of ``IMPORTED_KEYS`` as rows of ``TABLE_CONSTRAINTS``, so that one the
    snapshot does not hold is listed when the folder has no such view."""
    return [{**row, "constraint_type": "FOREIGN KEY"} for row in rows.get(IMPORTED, [])]


def export_queries(source: Source) -> dict[str, str]:
    queries = generic.export_queries(source)
    del queries["KEY_COLUMN_USAGE"]
    schema, database = schema_of(source), catalog_of(source)
    # the names as location writes them, as the filters of the other queries compare them; a double
    # quote in a name is written twice, or it would end the name
    names = [part.replace('"', '""') for part in (database, schema) if part is not None]
    place = ".".join(f'"{name}"' for name in names)
    where = f"SCHEMA {place}" if place else "DATABASE"
    for view in EXTRA_VIEWS:
        queries[view] = f"SHOW {view.replace('_', ' ')} IN {where}"
    return queries
