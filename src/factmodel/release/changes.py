"""What changed for a consumer between two releases of a model (``fact check --release
--previous``).

Both folders are releases ``fact release`` wrote. Only authored files are read: the layer
files, the entity files the layers name, and the hazard register. No derived file is read, so
a table whose columns differ between framework versions does not change the list. A join is
resolved from the relationship of its entity file, in both releases the same way.

Elements are matched by their ID, never by their place in a list. A list is compared as a set
of its items. The list changes no verdict and chooses no version number. An empty list means
"no change of the classes compared", and the output says what is not compared.
"""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from factmodel.adapters.base import AdapterError, dialect_for
from factmodel.gate.runner import GateContext, on_one_line
from factmodel.model import joins, uses

REMOVED = "removed"
MEANING = "same ID, other meaning"
HAZARD = "hazard added to a kept element"
STATUS = "status fell from reviewed"
OTHER = "other change"
ADDED = "added"
TEXT = "text only"
CLASSES = (REMOVED, MEANING, HAZARD, STATUS, OTHER, ADDED, TEXT)

# keys whose value is prose: a change of them changes no query
PROSE = frozenset({"meaning", "purpose", "reason", "title", "description", "missing"})
# keys that say where a fact comes from, not what the element means
PROVENANCE = frozenset({"evidence", "records", "extensions", "formula_source"})
# keys whose value is SQL text: two texts with the same parse tree are the same
SQL = frozenset({"expression", "predicate", "join"})
# what an entity file says that a query over the layer depends on
ENTITY_KEYS = ("physical_name", "source", "class", "keys", "grain", "meaning", "status", "hazards")
# keys that say how sure a fact is or how it is known, not what a query returns: a change of
# them is listed under "other change", and a status that was reviewed under its own class. One
# exception is made for a join: see _repeats_source
NOTED = frozenset({"status", "mechanism", "scope_admission", "expected"})
# keys of a relationship that fact project computes; a released file holds none
COMPUTED = frozenset(
    {"label", "subject_scope", "subject_scoped", "scope_basis", "reachable", "residue", "withheld"}
)
# what a source file says that changes how SQL over its entities is written
SOURCE_KEYS = ("engine", "dialect")
# what picks the rows of an entity of a layer that does not say it (vocabulary layer_rows)
ROWS = "current"
# keys of a relationship that name a field of its source: the one that picks the target of a
# row, and the one that holds the first period of a self-reference
SOURCE_FIELDS = ("discriminator", "first_period")
# keys of an entity file that say what the data holds; see _keys
STATEMENTS = ("keys",)
NOT_COMPARED = (
    "the data and every probe result",
    "evidence records, findings, escalations and decisions",
    "the corpus and the accepted run of a layer",
    "fields of an entity that no kept measure, concept, join, current-row rule or key names",
    "the pin of a source",
    "derived files (generated/)",
    "a key whose meaning changed between two framework versions",
)
FIELD_REF = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}(\.[^\s.]+)+$")


THE_RELEASE, THE_PREVIOUS = "the release", "the previous release"


class ChangesError(ValueError):
    """Two releases that cannot be compared; the message says why."""


@dataclass(frozen=True)
class Change:
    kind: str
    layer: str
    element: str  # "measure revenue", "join track.to-genre", "layer"
    what: str
    before: str | None = None
    after: str | None = None


@dataclass(frozen=True)
class Release:
    root: Path
    version: dict[str, str]
    layers: dict[str, dict[str, Any]]
    entities: dict[str, dict[str, Any]]
    hazards: dict[str, dict[str, Any]]
    sources: dict[str, dict[str, Any]]


def _version(root: Path, name: str) -> dict[str, str]:
    # imported here: the module that builds a release writes this list into its notes
    from factmodel.release.build import VERSION_FILE

    try:
        text = (root / VERSION_FILE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ChangesError(f"{name}: {VERSION_FILE} does not read") from error
    pairs = (line.partition(":") for line in text.splitlines())
    return {key.strip(): value.strip() for key, _, value in pairs}


def read(root: Path, name: str = THE_RELEASE) -> Release:
    """The files of a release that are compared. ``name`` says which of the two releases it
    is in a message: a message never holds the path of a folder, since it may be written
    into the notes of a release."""
    found: dict[str, dict[str, dict[str, Any]]] = {
        kind: {} for kind in ("layer", "entity", "hazard", "source")
    }
    context = GateContext(root)
    not_read = sorted(i.file for i in context.result.issues if i.stage == "yaml")
    if not_read:
        raise ChangesError(f"{name}: not YAML that reads: {', '.join(not_read)}")
    for f in context.model.files:
        data = f.document.data
        if f.kind in found and isinstance(data, dict):
            key = str(data.get("id"))
            if key in found[f.kind]:
                raise ChangesError(f"{name}: two {f.kind} files hold the ID {key}")
            found[f.kind][key] = data
    return Release(
        root,
        _version(root, name),
        found["layer"],
        found["entity"],
        found["hazard"],
        found["source"],
    )


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _shown(value: Any) -> str:
    return value if isinstance(value, str) else _canon(value)


def _same_sql(one: str, other: str) -> bool:
    try:
        return bool(sqlglot.parse_one(one) == sqlglot.parse_one(other))
    except (SqlglotError, RecursionError):
        return False


def _ids(value: Any) -> set[str] | None:
    """The IDs of a list of IDs; None for a value of another shape."""
    if value is None:
        return set()
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return set(value)
    return None


def _by_id(items: Any, key: str, where: str) -> dict[str, dict[str, Any]]:
    """A list of maps, addressed by the value of ``key``. A map without the key, and a key
    that repeats, stop the comparison: a place in a list is never an identity."""
    out: dict[str, dict[str, Any]] = {}
    for item in items or []:
        if not isinstance(item, dict) or key not in item:
            raise ChangesError(f"{where}: an item has no {key}")
        if str(item[key]) in out:
            raise ChangesError(f"{where}: {key} {item[key]} repeats")
        out[str(item[key])] = item
    return out


def _list_changes(
    kind: str, layer: str, element: str, key: str, a: list[Any], b: list[Any]
) -> list[Change]:
    """Items of a list that left and that came, by the item itself."""
    # an item is shown as it is compared: a text in quotes, so that '-' is not read as nothing
    before = {_canon(i): _canon(i) for i in a}
    after = {_canon(i): _canon(i) for i in b}
    if len(before) != len(a) or len(after) != len(b):
        raise ChangesError(f"{layer} {element}: an item of {key} repeats")
    out = [
        Change(kind, layer, element, f"{key}: item removed", before[i])
        for i in before
        if i not in after
    ]
    out += [
        Change(kind, layer, element, f"{key}: item added", None, after[i])
        for i in after
        if i not in before
    ]
    if not out and a != b:
        out.append(Change(TEXT, layer, element, f"{key}: same items, other order"))
    return out


def _keys(
    layer: str,
    element: str,
    a: dict[str, Any],
    b: dict[str, Any],
    skip: Iterable[str] = (),
    statements: Iterable[str] = (),
    stated: bool = False,
) -> list[Change]:
    """The changes of one kept element, key by key. Under a key of ``statements`` a key that
    the previous release did not set is a statement about the data that is new: the previous
    release said nothing else, so no query changes for it."""
    statements = frozenset(statements)
    out: list[Change] = []
    for key in sorted((set(a) | set(b)) - PROVENANCE - set(skip) - {"id"}):
        old, new = a.get(key), b.get(key)
        if old == new:
            continue
        if key in PROSE or (key == "grain" and isinstance(old, str) and isinstance(new, str)):
            out.append(Change(TEXT, layer, element, key, _shown(old), _shown(new)))
        elif key == "hazards" and (was := _ids(old)) is not None and (now := _ids(new)) is not None:
            for h in sorted(now - was):
                out.append(Change(HAZARD, layer, element, f"hazard {h}"))
            for h in sorted(was - now):
                out.append(Change(OTHER, layer, element, f"hazard {h} no longer named"))
        elif key in NOTED:
            kind = STATUS if key == "status" and old == "reviewed" else OTHER
            none = "(not set)"
            before = _shown(old) if key in a else none
            out.append(Change(kind, layer, element, key, before, _shown(new) if key in b else none))
        elif key in SQL and isinstance(old, str) and isinstance(new, str) and _same_sql(old, new):
            out.append(
                Change(TEXT, layer, element, f"{key}: other text, same expression", old, new)
            )
        elif isinstance(old, list) and isinstance(new, list):
            out += _list_changes(MEANING, layer, element, key, old, new)
        elif isinstance(old, dict) and isinstance(new, dict):
            for sub in _keys(layer, element, old, new, stated=key in statements):
                out.append(
                    Change(sub.kind, layer, element, f"{key}.{sub.what}", sub.before, sub.after)
                )
        elif (stated or key in statements) and key not in a:
            out.append(Change(OTHER, layer, element, f"{key}: now stated", None, _shown(new)))
        else:
            none = "(not set)"
            out.append(
                Change(
                    MEANING,
                    layer,
                    element,
                    key,
                    _shown(old) if key in a else none,
                    _shown(new) if key in b else none,
                )
            )
    return out


def _columns(text: str) -> set[tuple[str, str]]:
    """Every (entity, field address) a text names. The equality form is read as the gate reads
    it: a side may hold the path of a nested field, which SQL takes for a table and its schema,
    or a word SQL does not take for a column."""
    if joins.EQUALITY.match(text):
        return set(joins.parse(text).columns)
    try:
        tree = sqlglot.parse_one(text)
    except (SqlglotError, RecursionError):
        return set()
    return {(c.table, c.name) for c in tree.find_all(exp.Column) if c.table}


def _refs(element: dict[str, Any]) -> set[tuple[str, str]]:
    """Every (entity, field address) a measure or a concept names, and the condition of a
    relationship."""
    out: set[tuple[str, str]] = set()
    for key in SQL:
        if isinstance(element.get(key), str):
            out |= _columns(element[key])
    texts = [
        element.get("field"),
        (element.get("time") or {}).get("field"),
        *(element.get("distinct") or []),
    ]
    for text in texts:
        if isinstance(text, str) and FIELD_REF.match(text):
            out.add(uses.split(text))
    grain = element.get("grain") or {}
    out |= {(str(grain.get("entity")), str(f)) for f in grain.get("fields") or []}
    out |= {(str(grain.get("entity")), str(r.get("field"))) for r in element.get("rollups") or []}
    table = element.get("values_table") or {}
    out |= {(str(table.get("entity")), str(c)) for c in table.get("columns") or []}
    return out


def _join_refs(join: str, relationship: dict[str, Any]) -> set[tuple[str, str]]:
    """Every (entity, field address) a kept join names: in its condition, or in the condition of
    each target of a set, and in the keys that name a field of its source."""
    out = _refs(relationship)
    conditions = relationship.get("join")
    if isinstance(conditions, dict):
        out = out.union(*(_columns(str(text)) for text in conditions.values()))
    source = join.partition(".")[0]
    return out | {(source, str(relationship[k])) for k in SOURCE_FIELDS if relationship.get(k)}


def _key_refs(entity: str, document: dict[str, Any]) -> set[tuple[str, str]]:
    """Every (entity, field address) that the keys of an entity name."""
    keys = document.get("keys") or {}
    lists = [keys.get("primary"), keys.get("version_of"), *(keys.get("unique") or [])]
    return {(entity, str(address)) for fields in lists for address in fields or []}


def _written(column: exp.Column) -> list[str]:
    """The names a text writes for a column and the fields it opens in it. A fifth name, and a
    field of a column in parentheses, stand outside the column in the tree."""
    names = [part.name for part in column.parts]
    node: exp.Expr = column
    while isinstance(node.parent, exp.Dot | exp.Paren) and node.parent.this is node:
        node = node.parent
        if isinstance(node, exp.Dot):
            names.append(node.expression.name)
    return names


def _rule_refs(entity: str, rule: Any, old: Release, new: Release) -> set[tuple[str, str]]:
    """Every (entity, field address) that a current-row rule names of its entity, read in the
    dialect of the source as its probe reads it. A column stands bare or behind a name of the
    table: the ID of the entity, the table with or without its schema, ``t``, or an alias a
    subquery gives it. A bare column of a subquery counts too: the text does not say whose it
    is. The gate does not ask that the entity lists the field, so one that left it is found by
    the previous release."""
    if not isinstance(rule, str):
        return set()
    before, document = old.entities.get(entity, {}), new.entities.get(entity, {})
    source = new.sources.get(str(document.get("source")), {})
    try:
        dialect = dialect_for(source.get("engine"), source.get("dialect"))
    except AdapterError:
        dialect = None
    try:
        tree = sqlglot.parse_one(rule, dialect=dialect)
    except (SqlglotError, RecursionError):
        return set()
    listed = [*(before.get("fields") or []), *(document.get("fields") or [])]
    addresses = [str(f.get("path") or f.get("name")) for f in listed if isinstance(f, dict)]
    known = {a.lower(): a for a in addresses} | {a: a for a in addresses}
    table = str(document.get("physical_name")).lower().split(".")
    names = {entity, "t", *(".".join(table[n:]) for n in range(len(table)))}
    for read in tree.find_all(exp.Table):
        if read.alias and ".".join(part.name for part in read.parts).lower() in names:
            names.add(read.alias.lower())
    out = set()
    for column in tree.find_all(exp.Column):
        parts = _written(column)
        tried = [
            ".".join(parts[n:end])
            for n in range(len(parts))
            if n == 0 or ".".join(parts[:n]).lower() in names
            for end in range(len(parts), n, -1)
        ]
        # a first name alone comes last: it is a field that holds the rest, if no table is meant
        tried.sort(key=lambda address: address == parts[0])
        found = [known[a] for address in tried for a in (address, address.lower()) if a in known]
        out |= {(entity, address) for address in found[:1]}
    return out


def _field(release: Release, entity: str, address: str) -> dict[str, Any] | None:
    """The field at an address: the path of a nested field, the name of a top-level one. The
    bare name of a nested field is no address (D-050): a top-level field may have it too."""
    for f in release.entities.get(entity, {}).get("fields") or []:
        if isinstance(f, dict) and (f.get("path") or f.get("name")) == address:
            return f
    return None


def _field_changes(
    layer: str, named: dict[tuple[str, str], list[str]], old: Release, new: Release
) -> list[Change]:
    """The changes of every field that a kept measure, concept, join, current-row rule or key
    names, each field once, with what names it. Of a field that holds a named one, only whether
    it is an array is compared: that says how many values of the named one a row has (D-057)."""
    out = []
    around: dict[tuple[str, str], list[str]] = {}
    for (entity, name), elements in sorted(named.items()):
        before, after = _field(old, entity, name), _field(new, entity, name)
        if before is None:
            continue
        element = f"field {entity}.{name} (named by {', '.join(sorted(set(elements)))})"
        if after is None:
            out.append(Change(MEANING, layer, element, "no longer in the entity"))
            continue
        out += _keys(layer, element, before, after, skip=("name", "path"))
        steps = name.split(".")
        for end in range(1, len(steps)):
            around.setdefault((entity, ".".join(steps[:end])), []).extend(elements)
    for (entity, name), elements in sorted(around.items()):
        was, now = (bool((_field(r, entity, name) or {}).get("repeated")) for r in (old, new))
        if was != now and (entity, name) not in named:
            holds = f"holds a field named by {', '.join(sorted(set(elements)))}"
            element = f"field {entity}.{name} ({holds})"
            out.append(Change(MEANING, layer, element, "repeated", _shown(was), _shown(now)))
    return out


def _relationship(release: Release, join: str) -> dict[str, Any] | None:
    entity, _, key = join.partition(".")
    for r in release.entities.get(entity, {}).get("relationships") or []:
        if isinstance(r, dict) and r.get("key") == key:
            return r
    return None


def _repeats_source(relationship: dict[str, Any]) -> bool:
    """Whether the relationship states source rows that meet more than one target row, which
    changes what its cardinality promises (D-056). The size of the number does not."""
    return "repeated_rows" in (relationship.get("expected") or {})


def _hazards_on(release: Release, active: bool = True) -> dict[str, set[str]]:
    """Model reference (entity ID or join) to the hazards of the register that apply to it:
    the active ones, or all of them."""
    out: dict[str, set[str]] = {}
    for hazard_id, hazard in release.hazards.items():
        applies = hazard.get("applies_to")
        if (hazard.get("status") == "active" or not active) and isinstance(applies, list):
            for ref in applies:
                out.setdefault(str(ref), set()).add(hazard_id)
    return out


def _register(
    layer: str, refs: set[str], named: set[str], old: Release, new: Release
) -> list[Change]:
    """What the register says now about the hazards a layer has: one that is retired or
    active again, one whose text changed, one that is no longer in the register."""
    out: list[Change] = []
    applied = _hazards_on(old, active=False)
    ids = named | {h for ref in refs for h in applied.get(ref, set())}
    for hazard_id in sorted(ids & set(old.hazards)):
        element = f"hazard {hazard_id}"
        if hazard_id not in new.hazards:
            out.append(Change(OTHER, layer, element, "no longer in the register"))
            continue
        before, after = old.hazards[hazard_id], new.hazards[hazard_id]
        out += _keys(layer, element, before, after, skip=("applies_to", "kind", "retired_on"))
    return out


def _named_hazards(*documents: Any) -> set[str]:
    """Every hazard ID a ``hazards`` list holds, at any depth of the documents."""
    out: set[str] = set()
    for node in documents:
        if isinstance(node, dict):
            out |= _ids(node.get("hazards")) or set()
            out |= _named_hazards(*node.values())
        elif isinstance(node, list):
            out |= _named_hazards(*node)
    return out


def _untested(layer: str, document: dict[str, Any]) -> set[str]:
    items = document.get("untested") or []
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ChangesError(f"{layer}: untested is no list of entries")
    return {f"{item.get('kind')} {item.get('id')}" for item in items}


def _source(
    layer: str, element: str, source: Any, entity: dict[str, Any], old: Release, new: Release
) -> list[Change]:
    """The engine and the dialect of the source of a kept entity, when it kept its source."""
    if source != entity.get("source") or not isinstance(source, str):
        return []
    s_old, s_new = old.sources.get(source, {}), new.sources.get(source, {})
    out = []
    for key in SOURCE_KEYS:
        if s_old.get(key) != s_new.get(key):
            what = f"source {source}: {key}"
            before, after = _shown(s_old.get(key)), _shown(s_new.get(key))
            out.append(Change(MEANING, layer, element, what, before, after))
    return out


def _layer(
    layer: str, a: dict[str, Any], b: dict[str, Any], old: Release, new: Release
) -> list[Change]:
    out: list[Change] = []
    if a.get("status") != b.get("status"):
        fell = a.get("status") == "reviewed"
        out.append(
            Change(
                STATUS if fell else OTHER,
                layer,
                "layer",
                "status",
                _shown(a.get("status")),
                _shown(b.get("status")),
            )
        )
    lists = ("entities", "joins", "concepts", "measures", "untested", "status")
    out += _keys(layer, "layer", a, b, skip=lists)
    was, now = _hazards_on(old), _hazards_on(new)
    applied, applies = _hazards_on(old, active=False), _hazards_on(new, active=False)
    refs: set[str] = set()
    named: dict[tuple[str, str], list[str]] = {}

    def registered(element: str, ref: str) -> None:
        refs.add(ref)
        for h in sorted(now.get(ref, set()) - was.get(ref, set())):
            out.append(Change(HAZARD, layer, element, f"hazard {h} (register)"))
        for h in sorted(applied.get(ref, set()) - applies.get(ref, set())):
            if h in new.hazards:
                what = f"hazard {h} of the register no longer applies to it"
                out.append(Change(OTHER, layer, element, what))

    for kind, key in (("entity", "entity"), ("concept", "id"), ("measure", "id")):
        plural = "entities" if kind == "entity" else f"{kind}s"
        before = _by_id(a.get(plural), key, f"{layer} {plural} (previous)")
        after = _by_id(b.get(plural), key, f"{layer} {plural}")
        for name in sorted(set(before) | set(after)):
            element = f"{kind} {name}"
            if name not in after:
                out.append(Change(REMOVED, layer, element, "no longer in the layer"))
            elif name not in before:
                out.append(Change(ADDED, layer, element, "new in the layer"))
            else:
                was_item, now_item = before[name], after[name]
                if kind == "entity":
                    # an item that does not say what picks its rows says the default (D-053)
                    was_item, now_item = ({"rows": ROWS} | i for i in (was_item, now_item))
                out += _keys(layer, element, was_item, now_item, skip=(key,))
                if kind == "entity" and name in old.entities and name not in new.entities:
                    what = "its entity file is no longer in the release"
                    out.append(Change(REMOVED, layer, element, what))
                elif kind == "entity":
                    e_old, e_new = old.entities.get(name, {}), new.entities.get(name, {})
                    picked_old = {k: e_old[k] for k in ENTITY_KEYS if k in e_old}
                    picked_new = {k: e_new[k] for k in ENTITY_KEYS if k in e_new}
                    out += _keys(layer, element, picked_old, picked_new, statements=STATEMENTS)
                    registered(element, name)
                    out += _source(layer, element, e_old.get("source"), e_new, old, new)
                    # the rule of the layer: null where the layer reads by none (D-053, D-063)
                    for ref in _rule_refs(name, now_item.get("current_row_rule"), old, new):
                        named.setdefault(ref, []).append(f"current-row rule of {name}")
                    for ref in _key_refs(name, e_new):
                        named.setdefault(ref, []).append(f"key of {name}")
                else:
                    for ref in _refs(after[name]):
                        named.setdefault(ref, []).append(element)
    joins_a, joins_b = list(a.get("joins") or []), list(b.get("joins") or [])
    for join in sorted(set(joins_a) | set(joins_b)):
        element = f"join {join}"
        if join not in joins_b:
            out.append(Change(REMOVED, layer, element, "no longer in the layer"))
        elif join not in joins_a:
            out.append(Change(ADDED, layer, element, "new in the layer"))
        else:
            r_old, r_new = _relationship(old, join), _relationship(new, join)
            if r_old is None:
                why = "the previous release holds no such relationship"
                raise ChangesError(f"{layer} {element}: {why}")
            if r_new is None:
                what = "its relationship is no longer in the release"
                out.append(Change(REMOVED, layer, element, what))
                continue
            found = _keys(layer, element, r_old, r_new, skip=("key", *COMPUTED))
            if _repeats_source(r_old) != _repeats_source(r_new):
                found = [replace(c, kind=MEANING) if c.what == "expected" else c for c in found]
            out += found
            for ref in _join_refs(join, r_new):
                named.setdefault(ref, []).append(element)
            registered(element, join)
    gone = {c.element.removeprefix("entity ") for c in out if c.kind == REMOVED}
    kept_fields = {ref: by for ref, by in named.items() if ref[0] not in gone}
    out += _field_changes(layer, kept_fields, old, new)
    listed, listed_now = _untested(layer, a), _untested(layer, b)
    kept = {
        f"{k} {n}"
        for k, key, p in (
            ("entity", "entity", "entities"),
            ("concept", "id", "concepts"),
            ("measure", "id", "measures"),
        )
        for n in _by_id(a.get(p), key, layer)
    }
    kept |= {f"join {j}" for j in joins_a}
    for element in sorted(listed_now - listed):
        if element in kept:
            out.append(Change(OTHER, layer, element, "now listed as untested by the corpus"))
    for element in sorted(listed - listed_now):
        out.append(Change(OTHER, layer, element, "no longer listed as untested"))
    entities = [old.entities.get(ref, {}) for ref in sorted(refs)]
    out += _register(layer, refs, _named_hazards(a, entities), old, new)
    return out


def _names_roles(layer: dict[str, Any]) -> bool:
    """Whether an entity of a layer has a role, or a join says which role an end of it is in. The
    list knows an entity by its id alone, so what it says of such a layer may be untrue."""
    items, joins_ = layer.get("entities") or [], layer.get("joins") or []
    named = any(isinstance(item, dict) and item.get("role") for item in items)
    return named or any(isinstance(join, dict) for join in joins_)


def compare(release: Path, previous: Path) -> tuple[Release, Release, list[Change]]:
    """The previous release, the release and the changes from the one to the other. Both are
    folders ``fact release`` wrote; ChangesError when they cannot be compared."""
    old, new = read(previous, THE_PREVIOUS), read(release)
    majors = [r.version.get("schema_version", "?").split(".")[0] for r in (old, new)]
    if majors[0] != majors[1]:
        raise ChangesError(
            f"schema major versions differ ({majors[0]} and {majors[1]}): "
            "releases are not compared across them"
        )
    for name, side in ((THE_PREVIOUS, old), (THE_RELEASE, new)):
        for layer, data in side.layers.items():
            if _names_roles(data):
                why = "names roles, and the list does not tell them apart"
                raise ChangesError(f"{name}: layer {layer} {why}")
    out: list[Change] = []
    for layer in sorted(set(old.layers) | set(new.layers)):
        if layer not in new.layers:
            out.append(Change(REMOVED, layer, "layer", "no longer in the release"))
        elif layer not in old.layers:
            out.append(Change(ADDED, layer, "layer", "new in the release"))
        else:
            out += _layer(layer, old.layers[layer], new.layers[layer], old, new)
    return old, new, out


HEAD = "CHANGES"


def _said(release: Release) -> str:
    v = release.version
    made = f"framework {v.get('framework_version')}, schemas {v.get('schema_version')}"
    return f"release {v.get('release')} ({made})"


def render(old: Release, new: Release, changes: list[Change]) -> list[str]:
    """The lines of the list, classes in the order of ``CLASSES``."""
    lines = [f"{HEAD}  for a consumer since {_said(old)}; they do not change the verdict"]
    if old.version.get("framework_version") != new.version.get("framework_version"):
        lines.append(f"      this is {_said(new)}; only authored files are compared")
    for kind in CLASSES:
        found = [c for c in changes if c.kind == kind]
        if not found:
            continue
        lines.append(f"      {kind} ({len(found)})")
        for c in found:
            lines.append(on_one_line(f"        {c.layer}: {c.element}: {c.what}"))
            if c.before is not None:
                lines.append(on_one_line(f"            was: {c.before}"))
            if c.after is not None:
                lines.append(on_one_line(f"            now: {c.after}"))
    if not changes:
        lines.append("      no change of the classes compared")
    lines.append("      not compared: " + "; ".join(NOT_COMPARED))
    return lines


def _guarded(release: Path, previous: Path) -> tuple[list[str], str | None]:
    """The lines of the list, or why there is none. No error of the list reaches the caller:
    the list is no part of the gate or of a release."""
    try:
        old, new, changes = compare(release, previous)
        return render(old, new, changes), None
    except ChangesError as error:
        return [], on_one_line(str(error))
    except Exception as error:
        why = "a file of one of the two releases has a form the comparison does not read"
        return [], f"{why} ({type(error).__name__})"


def lines(release: Path, previous: Path) -> list[str]:
    """What ``fact check --release --previous`` prints before its verdict. Two releases that
    cannot be compared give one line that says why."""
    listed, why = _guarded(release, previous)
    return listed if why is None else [f"{HEAD}  not compared: {why}"]


def _without_paths(text: str, release: Path, previous: Path) -> str:
    """A reason with no path of the two folders in it, as typed or resolved: the notes are
    committed and copied into every later release."""
    for folder, name in ((previous, THE_PREVIOUS), (release, THE_RELEASE)):
        for path in sorted({str(folder), str(folder.resolve())}, key=len, reverse=True):
            text = text.replace(path, name)
    return text


def notes(release: Path, previous: Path) -> tuple[str, str | None]:
    """The part of a section of RELEASE_NOTES.md that lists the changes since the previous
    release, and why there is no list when the two could not be compared. With a list: a
    sentence that names the previous release by what its VERSION says, and the list as
    ``fact check --release --previous`` prints it, every line indented by four spaces, so
    that no value of a model is read as Markdown. Without: one sentence that says why. No
    path of a folder is written."""
    listed, why = _guarded(release, previous)
    try:
        since = _said(read(previous, THE_PREVIOUS))
    except Exception:
        since = THE_PREVIOUS
    if why is not None:
        why = _without_paths(why, release, previous)
        return f"Changes for a consumer since {since}: not compared ({why}).\n", why
    said = f"Changes for a consumer since {since}, as `fact check --release --previous` lists them:"
    return "\n".join([said, "", *(line[2:] for line in listed[1:])]) + "\n", None
