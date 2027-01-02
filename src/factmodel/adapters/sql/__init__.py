"""The ``sql`` adapter: live reflection through SQLAlchemy 2, any engine with a dialect.

Reads tables, views, columns, primary keys, unique constraints, foreign keys and comments
with ``sqlalchemy.inspect``. Where the dialect lists them, as PostgreSQL's does, a materialized
view of the live engine is a ``materialized_view`` and a foreign table is ``external``; a dialect
that has no such list gives none. When the engine's SQLAlchemy dialect cannot reflect (some
third-party dialects send catalog queries the engine does not answer), the adapter reads the
standard ``INFORMATION_SCHEMA`` views instead, the same rows the ``export`` adapter reads.
Those views must list one catalog: a session that lists more stops with one line.
The connection string comes only from the environment variable the source names in
``dsn_env``; it is never written to a file or a log. Whether constraints are enforced follows
``vocabulary:engine_enforces_foreign_keys``: the adapter does not read from the catalog whether a
key was switched off or never validated (D-028). Needs the extra ``[sql]`` and a driver extra for
the engine (for example ``[postgres]`` or ``[duckdb]``).

A column whose name holds a space or a dot is left out, with every key that uses it, and listed
under ``extensions.read_in_part``, as the ``export`` adapter does.
"""

import os
import re
import sys
import warnings
from collections.abc import Mapping
from pathlib import Path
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
from factmodel.adapters.export import (
    STANDARD_VIEWS,
    keys_not_held,
    one_schema_each,
    standard_constraints,
    standard_fields,
)
from factmodel.adapters.types import element, type_class
from factmodel.model.types import Snapshot, Source


def dsn(source: Source, env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    if not source.dsn_env:
        raise AdapterError(f"source {source.id!r} names no dsn_env")
    value = env.get(source.dsn_env)
    if not value:
        raise AdapterError(f"environment variable {source.dsn_env} is not set")
    return value


def connection(source: Source, env: Mapping[str, str] | None = None) -> str:
    """The connection string of ``source``, checked: it is a URL and its driver loads.

    Nothing connects. The message names the environment variable and the cause, and never any
    part of the value, which may hold a password; the error it was made from is dropped for
    the same reason. A warning the driver gives about the value is not printed either, since
    it names a part of the value: one line on standard error says that there is one.
    """
    url = dsn(source, env)
    cause, warned = _unusable(url)
    if cause:
        raise AdapterError(f"environment variable {source.dsn_env} {cause}")
    if warned:
        print(
            f"environment variable {source.dsn_env} holds a connection string the driver "
            "warns about, for example a parameter it does not know; the warning is not "
            "printed, since it names a part of the value",
            file=sys.stderr,
        )
    return url


def engine_of(url: str) -> Any:
    """An engine for ``url``. A warning the driver gives about the address is not printed: it
    names a part of the connection string. ``connection`` says that there is one. A connection
    of the SQLite driver of Python gets the ``REGEXP`` of ``_regexp``."""
    from sqlalchemy import create_engine

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        engine = create_engine(url)
    _register_regexp(engine)
    return engine


def _regexp(pattern: Any, value: Any) -> bool | None:
    """``value REGEXP pattern`` on SQLite, which has no such function of its own.

    NULL when either is NULL. A whole number, as a truth value is one there, is read by its
    decimal text. A real or a BLOB is left as it is. Two BLOBs are searched by their bytes; any
    other pair with one of these raises, and the query fails: the text SQLite gives a real is
    not always the one Python gives, and a BLOB need not hold a text."""
    if pattern is None or value is None:
        return None
    pattern, value = (str(v) if isinstance(v, int) else v for v in (pattern, value))
    return re.search(pattern, value) is not None


def _register_regexp(engine: Any) -> None:
    """Put ``_regexp`` in the place of the function SQLAlchemy registers on each connection of
    ``pysqlite``, which fails on a number or a NULL pattern beside a text. Any other engine is
    left alone."""
    dialect = getattr(engine, "dialect", None)
    served = (getattr(dialect, "name", None), getattr(dialect, "driver", None))
    if served != ("sqlite", "pysqlite"):
        return
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def add(connection: Any, _record: Any) -> None:
        # deterministic, or a database whose index or generated column names REGEXP is not read
        connection.create_function("regexp", 2, _regexp, deterministic=True)


def _unusable(url: str) -> tuple[str | None, bool]:
    """Why no engine can be made from ``url``, or None when one can; and whether the driver
    gave a warning about it."""
    try:
        from sqlalchemy import create_engine
        from sqlalchemy.exc import ArgumentError, NoSuchModuleError
    except ImportError:
        return "cannot be read: the sql adapter needs the extra: uv sync --extra sql", False
    cause: str | None = None
    with warnings.catch_warnings(record=True) as told:
        warnings.simplefilter("always")  # recorded, never printed and never raised
        try:
            create_engine(url).dispose()
        except NoSuchModuleError:
            cause = (
                "names an engine that no installed driver serves: install the driver of the "
                "engine, or correct the part before ://"
            )
        except ImportError as error:
            module = f" (Python module {error.name})" if error.name else ""
            cause = (
                f"names a driver that is not installed{module}: install it, or name a driver "
                "that is installed"
            )
        except ArgumentError:
            cause = (
                "does not hold a connection string: expected a URL such as "
                "postgresql://user@host/database"
            )
        except Exception:  # the error text may quote the value; never keep it
            cause = "holds a connection string no engine can be made from"
    # a notice that a call will go away one day is about the code, not about the value
    about_the_value = [
        w
        for w in told
        if not issubclass(w.category, DeprecationWarning | PendingDeprecationWarning)
    ]
    return cause, bool(about_the_value)


def _named(source: Source) -> str:
    if source.dsn_env:
        return f"environment variable {source.dsn_env}"
    return f"the connection string of source {source.id!r}"


def _opens(engine: Any) -> bool:
    """Whether a connection opens. The error is dropped: its text names the user, the host or
    the database, and may hold a part of a password."""
    try:
        with engine.connect():
            return True
    except Exception:
        return False


def _target(source: Source, database: str | None) -> str:
    if source.location:
        return source.location
    name = Path(database).stem if database else ""
    return name or source.id


def _keep_uuid_names(engine: Any) -> None:
    """SQLite takes any word as the type of a column, and SQLAlchemy gives a column of a word
    it does not know the type ``NUMERIC``: a column declared ``UUID`` would be a ``decimal``.
    The names of the class ``uuid`` keep their own type here."""
    if engine.dialect.name != "sqlite":
        return
    from sqlalchemy.dialects.mssql import UNIQUEIDENTIFIER
    from sqlalchemy.types import UUID

    names = {"UUID": UUID, "UNIQUEIDENTIFIER": UNIQUEIDENTIFIER}
    engine.dialect.ischema_names = {**engine.dialect.ischema_names, **names}


def _type_text(sql_type: Any) -> str:
    try:
        return str(sql_type)
    except Exception:  # some reflected types cannot compile without a dialect
        return type(sql_type).__name__.upper()


def _type(sql_type: Any) -> tuple[str, bool]:
    """Type text and whether the column holds a list. An array is written as its element with
    ``repeated: true``, as every adapter writes it; a catalog that keeps no element type
    leaves the array's own text."""
    inner = getattr(sql_type, "item_type", None)
    if inner is not None:
        return _type_text(inner), True
    text = _type_text(sql_type)
    listed = element(text)
    return (listed, True) if listed else (text, False)


def _constraints(insp: Any, table: str, enforced: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    pk = insp.get_pk_constraint(table) or {}
    if pk.get("constrained_columns"):
        out.append(
            {
                "constraint_type": "primary_key",
                "name": pk.get("name") or f"pk_{table}",
                "fields": list(pk["constrained_columns"]),
                "enforced": enforced,
            }
        )
    for unique in insp.get_unique_constraints(table):
        out.append(
            {
                "constraint_type": "unique",
                "name": unique.get("name") or f"uq_{table}_{'_'.join(unique['column_names'])}",
                "fields": list(unique["column_names"]),
                "enforced": enforced,
            }
        )
    for fk in insp.get_foreign_keys(table):
        cols = list(fk["constrained_columns"])
        out.append(
            {
                "constraint_type": "foreign_key",
                "name": fk.get("name") or f"fk_{table}_{'_'.join(cols)}",
                "fields": cols,
                "references": {
                    "object": fk["referred_table"],
                    "fields": list(fk["referred_columns"]),
                },
                "enforced": enforced,
            }
        )
    return sorted(out, key=lambda c: (c["constraint_type"], c["name"]))


def _object(insp: Any, name: str, object_type: str, enforced: bool) -> dict[str, Any]:
    fields = []
    for column in insp.get_columns(name):
        text, repeated = _type(column["type"])
        item: dict[str, Any] = {
            "name": column["name"],
            "type": text,
            "type_class": type_class(text),
            "nullable": bool(column.get("nullable", True)),
        }
        if repeated:
            item["repeated"] = True
        if column.get("comment"):
            item["description"] = str(column["comment"])
        fields.append(item)
    obj: dict[str, Any] = {"name": name, "object_type": object_type, "fields": fields}
    try:
        comment = (insp.get_table_comment(name) or {}).get("text")
    except NotImplementedError:
        comment = None
    if comment:
        obj["description"] = str(comment)
    if object_type == "table":
        constraints = _constraints(insp, name, enforced)
        if constraints:
            obj["constraints"] = constraints
    return obj


# the calls of an inspector that list names, and the type of an object each one gives. A name in
# two lists is held once, with the type of the later one.
LISTS = (
    ("get_table_names", "table"),
    ("get_view_names", "view"),
    ("get_foreign_table_names", "external"),
    ("get_materialized_view_names", "materialized_view"),
)
# not every dialect has these: one that does not answer has no such object
OPTIONAL_LISTS = ("get_foreign_table_names", "get_materialized_view_names")


def _listed(insp: Any) -> dict[str, str]:
    """The type of each object the inspector lists, by name."""
    types: dict[str, str] = {}
    for call, object_type in LISTS:
        if call in OPTIONAL_LISTS and not hasattr(insp, call):
            continue
        try:
            names = getattr(insp, call)()
        except NotImplementedError:
            if call in OPTIONAL_LISTS:
                continue
            raise
        types.update(dict.fromkeys(names, object_type))
    return types


SYSTEM_SCHEMAS = ("information_schema", "pg_catalog")


def _one_catalog(rows: Mapping[str, list[dict[str, Any]]]) -> None:
    """A snapshot names an object without its catalog, and keys are paired by schema and name:
    rows of two or more catalogs stop with one line, also when no name repeats. A row that names no
    catalog is no second one. The key views are not asked: an engine may write another name
    there for the same database."""
    named = {
        str(row.get("table_catalog") or "") for view in ("TABLES", "COLUMNS") for row in rows[view]
    }
    catalogs = sorted(named - {""})
    if len(catalogs) > 1:
        raise AdapterError(
            f"the standard views list {len(catalogs)} catalogs "
            f"({', '.join(repr(c) for c in catalogs)}); a snapshot names an object without its "
            "catalog, so a source reads one catalog: connect with a session that lists one of them"
        )


def _standard_objects(
    engine: Any, enforced: bool
) -> tuple[list[dict[str, Any]], list[tuple[str, list[str]]]]:
    """Objects from the standard ``INFORMATION_SCHEMA`` views, read through a plain connection,
    and the keys the views list that the objects do not hold, each list with its name."""
    from sqlalchemy import text

    rows: dict[str, list[dict[str, Any]]] = {}
    with engine.connect() as conn:
        for view in STANDARD_VIEWS:
            try:
                result = conn.execute(text(f"SELECT * FROM information_schema.{view.lower()}"))
            except Exception:  # an optional view the engine does not have
                if view in ("TABLES", "COLUMNS"):
                    raise
                conn.rollback()
                continue
            items = [{str(k).lower(): v for k, v in r.items()} for r in result.mappings()]
            rows[view] = [r for r in items if r.get("table_schema") not in SYSTEM_SCHEMAS]
    _one_catalog(rows)
    one_schema_each(rows["TABLES"], "connect as a user that sees one of them")
    objects = []
    for table in rows["TABLES"]:
        name = table["table_name"]
        object_type = "view" if str(table["table_type"]).upper() == "VIEW" else "table"
        columns = [c for c in rows["COLUMNS"] if c["table_name"] == name]
        obj: dict[str, Any] = {
            "name": name,
            "object_type": object_type,
            "fields": standard_fields(columns),
        }
        if object_type == "table":
            constraints = standard_constraints(name, rows, enforced)
            if constraints:
                obj["constraints"] = constraints
        objects.append(obj)
    return objects, keys_not_held(rows, objects)


class SqlAdapter:
    name = "sql"

    def engines(self) -> list[str]:
        return ["*"]

    def default_dialect(self, engine: str) -> str:
        return dialect_for(engine)

    def snapshot(self, source: Source, model_root: Path) -> Snapshot:
        return self.reflect(source, connection(source))

    def reflect(self, source: Source, url: str, taken_on: str | None = None) -> Snapshot:
        try:
            from sqlalchemy import inspect
            from sqlalchemy.exc import SQLAlchemyError
        except ImportError as error:
            raise AdapterError("the sql adapter needs the extra: uv sync --extra sql") from error
        engine_name = source.engine
        if engine_name is None:
            raise AdapterError(f"source {source.id!r} names no engine")
        enforced = enforces_foreign_keys(engine_name)
        engine = engine_of(url)
        unread = False
        try:
            # asked first and apart: a database that cannot be opened is no dialect that cannot
            # reflect, and the standard views would only meet the same error
            if not _opens(engine):
                raise AdapterError(
                    f"{_named(source)} holds a connection string the database cannot be "
                    "opened with: it could not be reached, or it refused the login or a parameter"
                )
            use_views = False
            try:
                insp = inspect(engine)
                _keep_uuid_names(engine)
                objects = [
                    _object(insp, name, object_type, enforced)
                    for name, object_type in sorted(_listed(insp).items())
                ]
                lost: list[tuple[str, list[str]]] = []
            except (SQLAlchemyError, NotImplementedError):
                use_views = True
            # Leave the handler first. Otherwise an error in the views keeps the dialect's
            # error as its context and a traceback can print the connection string.
            if use_views:
                try:
                    objects, lost = _standard_objects(engine, enforced)
                except SQLAlchemyError:  # the error text may quote the address; never keep it
                    unread = True
            database = engine.url.database
        finally:
            engine.dispose()
        if unread:
            raise AdapterError(
                f"the catalog of source {source.id!r} could not be read, neither by the "
                "dialect nor from the standard INFORMATION_SCHEMA views"
            )
        # the keys first: a key lost with a column the model cannot hold is told by read_in_part
        partly = sorted(set(unheld(objects)))
        target = _target(source, database)
        day = taken_on or today()
        document: dict[str, Any] = {
            "kind": "snapshot",
            "source": source.id,
            "engine": engine_name,
            "target": target,
            "taken_on": day,
            "pin": warehouse_pin(engine_name, target, day),
            "objects": sorted(objects, key=lambda o: o["name"]),
        }
        extensions = {key: value for key, value in {**dict(lost), IN_PART: partly}.items() if value}
        if extensions:
            document["extensions"] = extensions
        return Snapshot.model_validate(document)


def target_of(source: Source, url: str) -> str:
    """The target name a pin uses for this source, without any part of the connection string."""
    from sqlalchemy.engine import make_url

    return _target(source, make_url(url).database)


def measure(url: str, queries: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Run count queries; one result per query: ``{probe, measurement}`` or ``{probe, error}``.

    Values are kept only when they are numbers; a failed query records ``QUERY FAILED`` and the
    run goes on, as the rendered scripts do.
    """
    from sqlalchemy import text

    engine = engine_of(url)
    results: list[dict[str, Any]] = []
    try:
        for probe_id, sql in queries:
            try:
                with engine.connect() as conn:
                    row = conn.execute(text(sql)).mappings().first()
            except Exception:  # the error text may quote data; never keep it
                results.append({"probe": probe_id, "error": "QUERY FAILED"})
                continue
            values = {str(k): v for k, v in dict(row or {}).items()}
            measurement = {
                k: (int(v) if float(v).is_integer() else float(v))
                for k, v in values.items()
                if isinstance(v, int | float) or _numeric(v)
            }
            results.append({"probe": probe_id, "measurement": measurement})
    finally:
        engine.dispose()
    return results


def _numeric(value: Any) -> bool:
    try:
        float(value)
    except (TypeError, ValueError):
        return False
    return not isinstance(value, bool | str)
