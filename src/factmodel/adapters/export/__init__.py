"""The ``export`` adapter: owner-exported standard ``INFORMATION_SCHEMA`` views, any engine.

The owner runs the SQL that ``fact export-sql`` prints and saves each result in one folder,
one file per view (``TABLES.csv``, ``COLUMNS.json``, ...; CSV with a header row, or JSON as an
array of objects; column names as the standard names them, in any case). A file is UTF-8, with
or without a byte order mark. The default folder is ``sources/exports/<source-id>/``;
``fact snapshot --from-export`` names another.

Standard views read by every flavour: ``TABLES``, ``COLUMNS`` (required), ``TABLE_CONSTRAINTS``,
``KEY_COLUMN_USAGE``, ``REFERENTIAL_CONSTRAINTS``. A flavour (``flavours/<engine>.py``) reads
extra files its engine has; engines without a flavour use ``generic``. Whether a key is enforced
is the engine's value: the views do not say whether it was switched off (D-028). Oracle is the
exception: its ``TABLE_CONSTRAINTS`` file says whether a key is enabled and validated, and a key
that is not both is ``enforced: false`` (D-091).

Oracle has no ``INFORMATION_SCHEMA``. The queries of ``oracle`` read its data dictionary, and their
results have the names and the columns of the five standard views, without a catalog.

Two engines do not have every view, and a comment above the queries says which one is missing.
``trino`` has ``TABLES`` and ``COLUMNS`` only, so it gets two queries and its snapshot has no key.
``snowflake`` has no ``KEY_COLUMN_USAGE``: it gets the other four queries and three commands,
``SHOW PRIMARY KEYS``, ``SHOW UNIQUE KEYS`` and ``SHOW IMPORTED KEYS``, whose results are the
files ``PRIMARY_KEYS``, ``UNIQUE_KEYS`` and ``IMPORTED_KEYS``. ``flavours/snowflake.py`` says
which columns they need and what stops their read. ``mssql`` gets all five;
its ``KEY_COLUMN_USAGE`` has no ``position_in_unique_constraint``, so that query does not ask
for it, and its ``REFERENTIAL_CONSTRAINTS`` query names no target for a foreign key to a unique
index, which is then not held: the views do not hold the columns of an index. ``bigquery`` has a
set of queries of its own.

The files may carry a catalog column (``table_catalog``, ``constraint_catalog``), and the printed
queries of every flavour but BigQuery and Oracle select it. A snapshot names an object without its
catalog, so the read keeps one. The catalogs of an export are those that ``TABLES`` and ``COLUMNS``
name in the schema that is read; the key views are not asked, as an engine may write another name
there. The three files of Snowflake are asked too: the database of a row (``database_name``,
``fk_database_name``) counts as a catalog when the location names none, and a row of another
database than the location names is left out. A location such as ``db.s`` names the catalog ``db``:
rows of the other catalogs are left out, and an export that holds other catalogs only stops the
read. When the location names no catalog, two catalogs stop the read. Files without the column are
read as one catalog. The BigQuery flavour does not look at the catalog: its queries name the
project and the dataset.

The ``table_type`` of a ``TABLES`` row, in any letter case, gives the object type:

- ``table``: ``BASE TABLE``, ``TABLE``, ``SNAPSHOT``, ``CLONE``, ``MANAGED``,
  ``MANAGED_SHALLOW_CLONE``, ``STREAMING_TABLE``, ``EVENT TABLE``;
- ``view``: ``VIEW``;
- ``materialized_view``: ``MATERIALIZED VIEW``, ``MATERIALIZED_VIEW``;
- ``external``: ``EXTERNAL``, ``EXTERNAL TABLE``, ``EXTERNAL_SHALLOW_CLONE``, ``FOREIGN``,
  ``FOREIGN TABLE``.

Any other kind stops the read. So does a temporary table (``TEMPORARY TABLE``, ``LOCAL
TEMPORARY``): it belongs to a session, not to the catalog. Export again from a session that has
no temporary table. Or take its row out of ``TABLES``, with its rows in the other views and the
foreign keys to it: a key left there can name a table the snapshot does not hold, or a wrong one.
DuckDB lists temporary objects under a catalog of their own, ``temp``: beside a table of the same
schema they are a second catalog, and a location that names that of the table leaves them out.

A foreign key that the views, or ``IMPORTED_KEYS`` of Snowflake, list and a table does not hold
is listed under ``extensions.keys_not_read`` as ``<table>.<constraint>``: a key whose own columns
or target columns are not found, and both keys of a name used twice in one schema with two targets
(the views do not say which target belongs to which table, so neither is held). ``IMPORTED_KEYS``
gives the columns and the target of each key, so neither holds for a key it gives. That one is
listed, unless the views give it with its columns, when the file names another schema or database
for its target than for its table, when its target is no object of the export, or when its rows
name two targets.

A primary or unique key the views list that a table does not hold is listed under
``extensions.declared_keys_not_read`` in the same form: ``TABLE_CONSTRAINTS`` names it, and
``KEY_COLUMN_USAGE`` is not in the export or has no row that matches it by schema, table and
name, so its columns are not known. For Snowflake ``PRIMARY_KEYS`` or ``UNIQUE_KEYS`` does not
give them either. A key of a view is in neither list;
a key of a materialized view is, as of a table.

A column whose name holds a space or a dot does not fit the schemas' ``field_name``: it is left
out, with every key that uses it on either side, and listed under ``extensions.read_in_part`` as
``<table>.<column>`` and ``<table>``, as the ``git`` and ``sql`` adapters do. The keys the
snapshot does not hold are found first, so a key lost with such a column is listed only there.
"""

import csv
import io
import json
from codecs import BOM_UTF8
from collections.abc import Mapping
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

from factmodel.adapters.base import (
    IN_PART,
    AdapterError,
    dialect_for,
    enforces_foreign_keys,
    today,
    unheld,
    warehouse_pin,
)
from factmodel.adapters.types import element, type_class
from factmodel.model.types import Snapshot, Source

STANDARD_VIEWS = (
    "TABLES",
    "COLUMNS",
    "TABLE_CONSTRAINTS",
    "KEY_COLUMN_USAGE",
    "REFERENTIAL_CONSTRAINTS",
)
REQUIRED_VIEWS = ("TABLES", "COLUMNS")
CATALOG_COLUMNS = ("table_catalog", "constraint_catalog")
# extensions: the foreign keys the export lists that the snapshot does not hold
KEYS_NOT_READ = "keys_not_read"
# extensions: the primary and unique keys the views list that the snapshot does not hold
DECLARED_KEYS_NOT_READ = "declared_keys_not_read"
OBJECT_TYPES = {
    "BASE TABLE": "table",
    "TABLE": "table",
    "SNAPSHOT": "table",
    "CLONE": "table",
    "MANAGED": "table",
    "MANAGED_SHALLOW_CLONE": "table",
    "STREAMING_TABLE": "table",
    "EVENT TABLE": "table",
    "VIEW": "view",
    "MATERIALIZED VIEW": "materialized_view",
    "MATERIALIZED_VIEW": "materialized_view",
    "EXTERNAL": "external",
    "EXTERNAL TABLE": "external",
    "EXTERNAL_SHALLOW_CLONE": "external",
    "FOREIGN": "external",
    "FOREIGN TABLE": "external",
}
CONSTRAINT_TYPES = {"PRIMARY KEY": "primary_key", "FOREIGN KEY": "foreign_key", "UNIQUE": "unique"}

Rows = dict[str, list[dict[str, Any]]]


def flavour(engine: str | None) -> ModuleType:
    """The flavour module named after the engine, or ``generic`` when there is none."""
    if engine and engine.replace("_", "").isalnum():
        try:
            return import_module(f"factmodel.adapters.export.flavours.{engine}")
        except ModuleNotFoundError:
            pass
    return import_module("factmodel.adapters.export.flavours.generic")


def _text(path: Path) -> str:
    """The text of a view file: UTF-8, with or without a byte order mark. Left in place, the mark
    would be part of the name of the first CSV column. Opened with the codec ``utf-8-sig``, a file
    that holds only a part of the mark would read as an empty one."""
    return path.read_bytes().removeprefix(BOM_UTF8).decode("utf-8")


def read_rows(folder: Path, views: tuple[str, ...], short: tuple[str, ...] = ()) -> Rows:
    """Read the views present in ``folder``, each a CSV or JSON file in UTF-8, with or without a
    byte order mark; keys of every row are lowercased. A CSV row with fewer cells than the header
    has None in the others; in the views of ``short`` it lacks those columns."""
    if not folder.is_dir():
        raise AdapterError(f"export folder {folder} does not exist")
    files = {p.stem.upper(): p for p in folder.iterdir() if p.suffix.lower() in (".csv", ".json")}
    rows: Rows = {}
    for view in views:
        path = files.get(view)
        if path is None:
            continue
        if path.suffix.lower() == ".json":
            data = json.loads(_text(path))
            if not isinstance(data, list):
                raise AdapterError(f"{path}: expected a JSON array of rows")
        else:
            data = list(csv.DictReader(io.StringIO(_text(path), newline="")))
            if view in short:
                data = [{k: v for k, v in row.items() if v is not None} for row in data]
        rows[view] = [{str(k).lower(): v for k, v in row.items()} for row in data]
    missing = [view for view in REQUIRED_VIEWS if view not in rows]
    if missing:
        raise AdapterError(f"{folder}: missing views {missing}")
    return rows


def _int(value: Any) -> int | None:
    return None if value in (None, "", "NULL") else int(value)


def yes(value: Any) -> bool:
    return str(value).strip().upper() in ("YES", "TRUE", "1")


def schema_of(source: Source) -> str | None:
    """The schema a source reads, the last part of its location: ``s`` of ``db.s``; None without a
    location. The read keeps its rows, and the queries that filter on a schema ask for it."""
    return source.location.split(".")[-1] if source.location else None


def catalog_of(source: Source) -> str | None:
    """The catalog a location names, the part before the schema: ``db`` of ``db.s`` and of
    ``a.db.s``; None when it has one part, or when one of its last two parts is empty."""
    parts = (source.location or "").split(".")[-2:]
    return parts[0] if len(parts) == 2 and all(parts) else None


def _one_catalog(rows: Rows, source: Source, extra: tuple[str, ...] = ()) -> Rows:
    """The rows of the catalog that the location names, of rows already cut to the schema that
    is read. Rows of other catalogs only stop with one line, and so do two catalogs when the
    location names none, also when no name repeats: keys are paired by schema and name. The
    ``extra`` files of a flavour name their catalog in ``table_catalog``, as the engine does in
    ``TABLES``."""
    catalog = catalog_of(source)
    held = {
        str(row["table_catalog"])
        for view in (REQUIRED_VIEWS if catalog else (*REQUIRED_VIEWS, *extra))
        for row in rows.get(view, [])
        if row.get("table_catalog") not in (None, "")
    }
    names = ", ".join(repr(name) for name in sorted(held))
    if catalog is None:
        if len(held) > 1:
            raise AdapterError(
                f"the export holds {len(held)} catalogs ({names}); a snapshot names an object "
                "without its catalog, so a source reads one catalog: set location to "
                "<catalog>.<schema>"
            )
        return rows
    if held and catalog not in held:
        raise AdapterError(
            f"location {source.location!r} names the catalog {catalog!r}, and the export holds "
            f"the schema {schema_of(source)!r} of {names} only: set location to "
            "<catalog>.<schema> as the export has them"
        )
    # a key row that names no catalog of the export says nothing (ClickHouse writes ``def``)
    others = held - {catalog}

    def is_read(view: str, row: dict[str, Any]) -> bool:
        named = _schema(row, *CATALOG_COLUMNS)
        return named in (None, catalog) if view in extra else named not in others

    return {view: [r for r in items if is_read(view, r)] for view, items in rows.items()}


def _schema_filter(rows: Rows, schema: str | None) -> Rows:
    if schema is None:
        return rows
    return {
        view: [r for r in items if r.get("table_schema") in (None, "", schema)]
        for view, items in rows.items()
    }


def in_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows by ``ordinal_position``; an empty one counts as 0."""
    return sorted(rows, key=lambda r: _int(r.get("ordinal_position")) or 0)


def standard_fields(columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for column in in_order(columns):
        type_text = str(column["data_type"])
        inner = element(type_text)
        item = {
            "name": column["column_name"],
            "type": inner or type_text,
            "type_class": type_class(inner or type_text),
            "nullable": yes(column.get("is_nullable", "YES")),
        }
        if inner:
            item["repeated"] = True
        out.append(item)
    return out


def _schema(row: dict[str, Any], *keys: str) -> str | None:
    """The schema, or the catalog, a row names under the first of ``keys`` it holds; None when
    an export has no such column."""
    return next((str(row[k]) for k in keys if row.get(k) not in (None, "")), None)


def one_schema_each(tables: list[dict[str, Any]], hint: str) -> None:
    """A snapshot names an object without its schema: one name in two schemas stops with one
    line, so columns and keys are never mixed."""
    seen: dict[str, str | None] = {}
    for table in tables:
        name, schema = str(table["table_name"]), _schema(table, "table_schema")
        if name in seen and seen[name] != schema:
            raise AdapterError(
                f"{name!r} is in two schemas ({seen[name]}, {schema}); a snapshot names an object "
                f"without its schema, so a source reads one schema: {hint}"
            )
        seen[name] = schema


def standard_constraints(table: str, rows: Rows, enforced: bool) -> list[dict[str, Any]]:
    """Constraints from TABLE_CONSTRAINTS, KEY_COLUMN_USAGE and REFERENTIAL_CONSTRAINTS. A key's
    columns are paired by schema and name, as two schemas may hold a constraint of one name."""
    usage = rows.get("KEY_COLUMN_USAGE", [])
    columns_of: dict[tuple[str | None, str], list[dict[str, Any]]] = {}
    for u in usage:
        where = _schema(u, "constraint_schema", "table_schema")
        columns_of.setdefault((where, str(u["constraint_name"])), []).append(u)
    columns_of = {k: in_order(v) for k, v in columns_of.items()}

    def columns(schema: str | None, name: str) -> list[dict[str, Any]]:
        found = columns_of.get((schema, name)) or columns_of.get((None, name))
        if found is None and schema is None:
            # an export without schema columns: the name alone, when it is one constraint
            named = [v for (_, n), v in columns_of.items() if n == name]
            found = named[0] if len(named) == 1 else None
        return found or []

    # A foreign key name may repeat on two tables of a schema; the view does not say which
    # table each row belongs to, so a name with two targets resolves to neither.
    targets: dict[tuple[str | None, str], set[tuple[str | None, str]]] = {}
    for r in rows.get("REFERENTIAL_CONSTRAINTS", []):
        where = _schema(r, "constraint_schema")
        unique = (_schema(r, "unique_constraint_schema"), str(r["unique_constraint_name"]))
        targets.setdefault((where, str(r["constraint_name"])), set()).add(unique)
        targets.setdefault((None, str(r["constraint_name"])), set()).add(unique)
    referential = {k: next(iter(v)) for k, v in targets.items() if len(v) == 1}
    two = {k for k, v in targets.items() if len(v) > 1}
    out = []
    for c in rows.get("TABLE_CONSTRAINTS", []):
        if c["table_name"] != table:
            continue
        kind = CONSTRAINT_TYPES.get(str(c["constraint_type"]).upper())
        schema = _schema(c, "constraint_schema", "table_schema")
        # a table's own key columns: a foreign key name may repeat on two tables of a schema
        cols = [u for u in columns(schema, str(c["constraint_name"])) if u["table_name"] == table]
        if kind is None or not cols:
            continue
        item: dict[str, Any] = {
            "constraint_type": kind,
            "name": str(c["constraint_name"]),
            "fields": [u["column_name"] for u in cols],
        }
        if kind == "foreign_key":
            name = str(c["constraint_name"])
            own = (schema, name) if (schema, name) in targets else (None, name)
            if own in two:
                continue
            key = referential.get((schema, name)) or referential.get((None, name))
            target = columns(*key) if key else []
            if not target:
                continue
            positions = [_int(u.get("position_in_unique_constraint")) for u in cols]
            if all(p is not None and 0 < p <= len(target) for p in positions):
                ref_fields = [target[p - 1]["column_name"] for p in positions if p is not None]
            else:
                ref_fields = [t["column_name"] for t in target]
            item["references"] = {"object": target[0]["table_name"], "fields": ref_fields}
        item["enforced"] = enforced
        out.append(item)
    return sorted(out, key=lambda i: (i["constraint_type"], i["name"]))


def keys_not_held(rows: Rows, objects: list[dict[str, Any]]) -> list[tuple[str, list[str]]]:
    """The keys that ``TABLE_CONSTRAINTS`` of ``rows`` lists for a table, with those a flavour adds
    to it from a file of its engine, that the table does not hold, as
    ``<table>.<constraint>``, each list with its name under ``extensions``. A foreign key: a
    name used twice in one schema with two targets, or a key whose own columns or target columns
    are not found, or whose target the flavour does not take. A primary or unique key: one whose columns the views do not give. Sorted, each
    once."""
    held = {
        (o["name"], k["name"], k["constraint_type"])
        for o in objects
        for k in o.get("constraints") or []
    }
    tables = {o["name"] for o in objects if o["object_type"] != "view"}
    lost: dict[str, set[str]] = {KEYS_NOT_READ: set(), DECLARED_KEYS_NOT_READ: set()}
    for c in rows.get("TABLE_CONSTRAINTS", []):
        kind = CONSTRAINT_TYPES.get(str(c["constraint_type"]).upper())
        table = c.get("table_name")
        if kind is None or table not in tables:
            continue
        name = str(c["constraint_name"])
        if (table, name, kind) in held:
            continue
        key = KEYS_NOT_READ if kind == "foreign_key" else DECLARED_KEYS_NOT_READ
        lost[key].add(f"{table}.{name}")
    return [(key, sorted(names)) for key, names in lost.items()]


def build(
    rows: Rows, *, source: Source, taken_on: str, flavour_module: ModuleType | None = None
) -> Snapshot:
    """A snapshot from standard rows, after the flavour adds what its engine has."""
    engine = source.engine or "generic"
    module = flavour_module or flavour(source.engine)
    if hasattr(module, "prepare"):  # on whole files, before rows are left out
        rows = module.prepare(rows)
    rows = _schema_filter(rows, schema_of(source))
    if module.READS_CATALOG:
        rows = _one_catalog(rows, source, module.EXTRA_VIEWS)
    enforced = module.enforced(engine)
    one_schema_each(rows["TABLES"], "set location to the schema to read")
    objects = []
    for table in rows["TABLES"]:
        name = table["table_name"]
        object_type = OBJECT_TYPES.get(str(table["table_type"]).upper())
        if object_type is None:
            raise AdapterError(f"unknown table_type {table['table_type']!r} for {name}")
        columns = [c for c in rows["COLUMNS"] if c["table_name"] == name]
        obj: dict[str, Any] = {
            "name": name,
            "object_type": object_type,
            "fields": module.fields(name, columns, rows),
        }
        constraints = module.constraints(name, rows, enforced)
        if constraints:
            obj["constraints"] = constraints
        module.extras(name, columns, rows, obj)
        objects.append(obj)
    # the keys first: a key lost with a column the model cannot hold is told by read_in_part
    listed = rows.get("TABLE_CONSTRAINTS", [])
    if hasattr(module, "listed_keys"):  # keys that only a file of the engine names
        listed = [*listed, *module.listed_keys(rows)]
    lost = keys_not_held({**rows, "TABLE_CONSTRAINTS": listed}, objects)
    partly = sorted(set(unheld(objects)))
    target = source.location or source.id
    document: dict[str, Any] = {
        "kind": "snapshot",
        "source": source.id,
        "engine": engine,
        "target": target,
        "taken_on": taken_on,
        "pin": warehouse_pin(engine, target, taken_on),
        "objects": sorted(objects, key=lambda o: o["name"]),
    }
    extensions = {key: value for key, value in {**dict(lost), IN_PART: partly}.items() if value}
    if extensions:
        document["extensions"] = extensions
    return Snapshot.model_validate(document)


class ExportAdapter:
    name = "export"

    def engines(self) -> list[str]:
        return ["*"]

    def default_dialect(self, engine: str) -> str:
        return dialect_for(engine)

    def snapshot(self, source: Source, model_root: Path) -> Snapshot:
        """Read the default export folder ``sources/exports/<source-id>/``."""
        return self.read(model_root / "sources" / "exports" / source.id, source)

    def read(self, folder: Path, source: Source, taken_on: str | None = None) -> Snapshot:
        module = flavour(source.engine)
        short = getattr(module, "SHORT_ROWS_LACK", ())
        rows = read_rows(folder, (*STANDARD_VIEWS, *module.EXTRA_VIEWS), short)
        return build(rows, source=source, taken_on=taken_on or today(), flavour_module=module)

    def export_sql(self, source: Source) -> str:
        """The SQL the owner runs to produce the export, one query per view."""
        module = flavour(source.engine)
        queries: Mapping[str, str] = module.export_queries(source)
        # a flavour whose comment depends on the source has a function for it, and its queries
        # do not depend on the catalog
        own = hasattr(module, "export_notes")
        notes = module.export_notes(source) if own else module.EXPORT_NOTES
        catalog = catalog_of(source) if module.READS_CATALOG and not own else None
        lines = [
            f"-- Export for source {source.id} (engine {source.engine or 'generic'}).",
            "-- Run each query and save its result in one folder as <VIEW>.csv (with a header",
            "-- row) or <VIEW>.json (an array of objects). Then:",
            f"--   fact snapshot --source {source.id} --from-export <folder>",
            "",
        ]
        if catalog:
            # quoted as Python does, so a name with a line break stays on the comment line
            lines.insert(1, f"-- Run the queries in a session that reads the catalog {catalog!r}.")
        lines[-1:-1] = [f"-- {note}" for note in notes]
        for view, sql in queries.items():
            lines += [f"-- {view}", sql.rstrip(";") + ";", ""]
        return "\n".join(lines)


def standard_queries(prefix: str, schema: str | None, catalog: str | None = None) -> dict[str, str]:
    """Standard INFORMATION_SCHEMA queries; ``prefix`` qualifies the schema where needed.
    No filter only when ``schema`` is None: an empty one, of a location such as ``db.``, asks for
    no schema. The catalog is a column, not a prefix: DuckDB and MySQL refuse a catalog in front
    of the view, and PostgreSQL refuses another database there. The key views are asked for
    ``constraint_catalog``: MySQL has no ``table_catalog`` in ``TABLE_CONSTRAINTS``."""

    def where(catalog_column: str, schema_column: str) -> str:
        asked = {catalog_column: catalog, schema_column: schema}
        terms = [f"{column} = '{name}'" for column, name in asked.items() if name is not None]
        return f" WHERE {' AND '.join(terms)}" if terms else ""

    tables = where("table_catalog", "table_schema")
    keys = where("constraint_catalog", "table_schema")
    references = where("constraint_catalog", "constraint_schema")
    return {
        "TABLES": (
            "SELECT table_catalog, table_schema, table_name, table_type "
            f"FROM {prefix}TABLES{tables}"
        ),
        "COLUMNS": (
            "SELECT table_catalog, table_schema, table_name, column_name, ordinal_position, "
            f"is_nullable, data_type FROM {prefix}COLUMNS{tables}"
        ),
        "TABLE_CONSTRAINTS": (
            "SELECT constraint_catalog, table_schema, table_name, constraint_name, constraint_type "
            f"FROM {prefix}TABLE_CONSTRAINTS{keys}"
        ),
        "KEY_COLUMN_USAGE": (
            "SELECT constraint_catalog, table_schema, table_name, constraint_name, column_name, "
            "ordinal_position, position_in_unique_constraint "
            f"FROM {prefix}KEY_COLUMN_USAGE{keys}"
        ),
        "REFERENTIAL_CONSTRAINTS": (
            "SELECT constraint_catalog, constraint_schema, constraint_name, "
            "unique_constraint_schema, unique_constraint_name "
            f"FROM {prefix}REFERENTIAL_CONSTRAINTS{references}"
        ),
    }


def fk_enforced(engine: str) -> bool:
    return enforces_foreign_keys(engine)
