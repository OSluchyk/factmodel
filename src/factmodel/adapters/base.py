"""The adapter protocol, and engine facts every adapter reads from the vocabulary.

An adapter turns one kind of source into a ``Snapshot`` (``schemas/snapshot.schema.json``),
the only contract between adapters and the core (D-011). Engine knowledge the framework
needs (default dialects, which engines enforce foreign keys) is vocabulary, not code.
"""

import datetime
import re
from pathlib import Path
from typing import Any, Protocol

from sqlglot.dialects.dialect import Dialect

from factmodel import vocabulary
from factmodel.model.types import Snapshot, Source
from factmodel.schemas.build import pattern

# extensions: `<table>` and `<table>.<column>` for what a snapshot holds of a table in part
IN_PART = "read_in_part"
# A snapshot holds no column whose name the schemas' ``field_name`` refuses (a space or a dot).
_FIELD_NAME = re.compile(pattern("field_name"))
_FIELD_PATH = re.compile(pattern("field_path"))


class AdapterError(ValueError):
    """A source cannot be read by its adapter as configured."""


class UnknownDialect(AdapterError):
    """A source names a dialect sqlglot does not know. Never passed over: a source with no
    dialect at all may be skipped, one with a wrong dialect is a mistake to say."""


class UnknownDialectOption(ValueError):
    """The ``--dialect`` of a command that writes a script is not one sqlglot knows."""


class Adapter(Protocol):
    name: str

    def engines(self) -> list[str]: ...

    def snapshot(self, source: Source, model_root: Path) -> Snapshot: ...

    def default_dialect(self, engine: str) -> str: ...


def dialect_for(engine: str | None, explicit: str | None = None) -> str:
    """The sqlglot dialect: the source's own, else the vocabulary's default for the engine. A
    dialect sqlglot does not know is an ``UnknownDialect``, so every command says it in one line."""
    if explicit:
        try:
            Dialect.get_or_raise(explicit)
        except ValueError as error:
            raise UnknownDialect(
                f"dialect {explicit!r} is not one sqlglot knows; "
                "set dialect on the source to one it does"
            ) from error
        return explicit
    known = vocabulary.text_map("engine_dialect")
    if engine is None or engine not in known:
        raise AdapterError(f"engine {engine!r} has no default dialect; set dialect on the source")
    return known[engine]


def check_dialect_option(dialect: str) -> None:
    """For a command that writes a script in ``--dialect``. sqlglot refuses some settings after a
    comma with an ``AttributeError`` or a ``TypeError``."""
    try:
        Dialect.get_or_raise(dialect)
    except (ValueError, AttributeError, TypeError) as error:
        raise UnknownDialectOption(
            f"dialect {dialect!r} is not one sqlglot knows; give --dialect one it does"
        ) from error


def enforces_foreign_keys(engine: str | None) -> bool:
    return engine in vocabulary.load()["engine_enforces_foreign_keys"]


def today() -> str:
    return datetime.date.today().isoformat()


def warehouse_pin(engine: str, target: str, taken_on: str) -> str:
    """Warehouse pin format: ``<engine>:<target>@<YYYY-MM-DD>``."""
    return f"{engine}:{target}@{taken_on}"


def unheld(objects: list[dict[str, Any]]) -> list[str]:
    """Leave out of ``objects`` each column the model cannot hold, one whose name the schemas'
    ``field_name`` refuses (a space or a dot), with every key that uses such a column on either
    side. A nested field (one with a ``path``) is left out when its name or its path is refused,
    and named by its path. Returns what to list under ``extensions.read_in_part``:
    ``<table>.<column>`` for each column left out, and ``<table>`` for each object that lost a
    column or a key."""
    listed: list[str] = []
    for obj in objects:
        out = [
            f
            for f in obj["fields"]
            if _FIELD_NAME.match(f["name"]) is None
            or ("path" in f and _FIELD_PATH.match(f["path"]) is None)
        ]
        bad = [f.get("path") or f["name"] for f in out]
        keys = obj.get("constraints") or []
        lost = [
            k
            for k in keys
            if any(
                _FIELD_NAME.match(c) is None
                for c in [*k["fields"], *((k.get("references") or {}).get("fields") or [])]
            )
        ]
        if not bad and not lost:
            continue
        obj["fields"] = [f for f in obj["fields"] if not any(f is o for o in out)]
        if lost:
            obj["constraints"] = [k for k in keys if k not in lost]
            if not obj["constraints"]:
                del obj["constraints"]
        listed += [obj["name"], *(f"{obj['name']}.{c}" for c in bad)]
    return listed


def with_date(snap: Snapshot, taken_on: str) -> Snapshot:
    """The same snapshot read on another date; the date part of its pin follows, and a day
    sequence on the pin (``_2``) is dropped, because writing the file assigns it."""
    pin = snap.pin
    if pin is not None:
        pin = re.sub(r"@\d{4}-\d{2}-\d{2}(_\d+)?$", f"@{taken_on}", pin)
    return snap.model_copy(update={"taken_on": taken_on, "pin": pin})
