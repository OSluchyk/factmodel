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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot.errors import SqlglotError

from factmodel.gate.runner import GateContext, on_one_line
from factmodel.release.build import VERSION_FILE

REMOVED = "removed"
MEANING = "same ID, other meaning"
HAZARD = "hazard added to a kept element"
STATUS = "status fell from reviewed"
OTHER = "other change"
ADDED = "added"
TEXT = "text only"
CLASSES = (REMOVED, MEANING, HAZARD, STATUS, OTHER, ADDED, TEXT)

# keys whose value is prose: a change of them changes no query
PROSE = frozenset({"meaning", "purpose", "reason", "title", "description"})
# keys that say where a fact comes from, not what the element means
PROVENANCE = frozenset({"evidence", "records", "extensions", "formula_source"})
# keys whose value is SQL text: two texts with the same parse tree are the same
SQL = frozenset({"expression", "predicate", "join"})
# what an entity file says that a query over the layer depends on
ENTITY_KEYS = ("physical_name", "source", "class", "keys", "grain", "meaning")
# keys of an entity file that say what the data holds; see _keys
STATEMENTS = ("keys",)
RELATIONSHIP_KEYS = ("to", "join", "cardinality")
FIELD_KEYS = ("type", "nullable")
NOT_COMPARED = (
    "the data and every probe result",
    "evidence records, findings, escalations and decisions",
    "the corpus and the accepted run of a layer",
    "fields of an entity that no kept measure, concept or join names",
    "derived files (generated/)",
    "a key whose meaning changed between two framework versions",
)
FIELD_REF = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}(\.[^\s.]+)+$")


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


def _version(root: Path) -> dict[str, str]:
    try:
        text = (root / VERSION_FILE).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ChangesError(f"{root}: {VERSION_FILE} does not read") from error
    pairs = (line.partition(":") for line in text.splitlines())
    return {key.strip(): value.strip() for key, _, value in pairs}


def read(root: Path) -> Release:
    found: dict[str, dict[str, dict[str, Any]]] = {"layer": {}, "entity": {}, "hazard": {}}
    context = GateContext(root)
    not_read = sorted(i.file for i in context.result.issues if i.stage == "yaml")
    if not_read:
        raise ChangesError(f"{root}: not YAML that reads: {', '.join(not_read)}")
    for f in context.model.files:
        data = f.document.data
        if f.kind in found and isinstance(data, dict):
            key = str(data.get("id"))
            if key in found[f.kind]:
                raise ChangesError(f"{root}: two {f.kind} files hold the ID {key}")
            found[f.kind][key] = data
    return Release(root, _version(root), found["layer"], found["entity"], found["hazard"])


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _shown(value: Any) -> str:
    return value if isinstance(value, str) else _canon(value)


def _same_sql(one: str, other: str) -> bool:
    try:
        return bool(sqlglot.parse_one(one) == sqlglot.parse_one(other))
    except SqlglotError:
        return False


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
    before = {_canon(i): i for i in a}
    after = {_canon(i): i for i in b}
    if len(before) != len(a) or len(after) != len(b):
        raise ChangesError(f"{layer} {element}: an item of {key} repeats")
    out = [
        Change(kind, layer, element, f"{key}: item removed", _shown(before[i]))
        for i in before
        if i not in after
    ]
    out += [
        Change(kind, layer, element, f"{key}: item added", None, _shown(after[i]))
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
        elif key == "hazards":
            for h in sorted(set(new or []) - set(old or [])):
                out.append(Change(HAZARD, layer, element, f"hazard {h}"))
            for h in sorted(set(old or []) - set(new or [])):
                out.append(Change(OTHER, layer, element, f"hazard {h} no longer named"))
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


def _refs(element: dict[str, Any]) -> set[tuple[str, str]]:
    """Every (entity, field) a measure or a concept names."""
    out: set[tuple[str, str]] = set()
    for key in SQL:
        if isinstance(element.get(key), str):
            try:
                tree = sqlglot.parse_one(element[key])
            except SqlglotError:
                continue
            out |= {(c.table, c.name) for c in tree.find_all(sqlglot.exp.Column) if c.table}
    texts = [
        element.get("field"),
        (element.get("time") or {}).get("field"),
        *(element.get("distinct") or []),
    ]
    for text in texts:
        if isinstance(text, str) and FIELD_REF.match(text):
            entity, _, name = text.partition(".")
            out.add((entity, name))
    grain = element.get("grain") or {}
    out |= {(str(grain.get("entity")), str(f)) for f in grain.get("fields") or []}
    return out


def _field(release: Release, entity: str, name: str) -> dict[str, Any] | None:
    for f in release.entities.get(entity, {}).get("fields") or []:
        if isinstance(f, dict) and name in (f.get("name"), f.get("path")):
            return f
    return None


def _field_changes(
    layer: str, element: str, item: dict[str, Any], old: Release, new: Release
) -> list[Change]:
    out = []
    for entity, name in sorted(_refs(item)):
        before, after = _field(old, entity, name), _field(new, entity, name)
        if before is None:
            continue
        ref = f"field {entity}.{name}"
        if after is None:
            out.append(
                Change(MEANING, layer, element, f"{ref} it names is no longer in the entity")
            )
            continue
        for key in FIELD_KEYS:
            if before.get(key) != after.get(key):
                out.append(
                    Change(
                        MEANING,
                        layer,
                        element,
                        f"{ref}: {key}",
                        _shown(before.get(key)),
                        _shown(after.get(key)),
                    )
                )
    return out


def _relationship(release: Release, join: str) -> dict[str, Any] | None:
    entity, _, key = join.partition(".")
    for r in release.entities.get(entity, {}).get("relationships") or []:
        if isinstance(r, dict) and r.get("key") == key:
            return r
    return None


def _hazards_on(release: Release) -> dict[str, set[str]]:
    """Model reference (entity ID or join) to the active hazards that apply to it."""
    out: dict[str, set[str]] = {}
    for hazard_id, hazard in release.hazards.items():
        if hazard.get("status") == "active":
            for ref in hazard.get("applies_to") or []:
                out.setdefault(str(ref), set()).add(hazard_id)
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

    def registered(element: str, ref: str) -> None:
        for h in sorted(now.get(ref, set()) - was.get(ref, set())):
            out.append(Change(HAZARD, layer, element, f"hazard {h} (register)"))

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
                out += _keys(layer, element, before[name], after[name], skip=(key,))
                if kind == "entity":
                    e_old, e_new = old.entities.get(name, {}), new.entities.get(name, {})
                    picked_old = {k: e_old[k] for k in ENTITY_KEYS if k in e_old}
                    picked_new = {k: e_new[k] for k in ENTITY_KEYS if k in e_new}
                    out += _keys(layer, element, picked_old, picked_new, statements=STATEMENTS)
                    registered(element, name)
                else:
                    out += _field_changes(layer, element, after[name], old, new)
    joins_a, joins_b = list(a.get("joins") or []), list(b.get("joins") or [])
    for join in sorted(set(joins_a) | set(joins_b)):
        element = f"join {join}"
        if join not in joins_b:
            out.append(Change(REMOVED, layer, element, "no longer in the layer"))
        elif join not in joins_a:
            out.append(Change(ADDED, layer, element, "new in the layer"))
        else:
            r_old, r_new = _relationship(old, join), _relationship(new, join)
            if r_old is None or r_new is None:
                which = "the previous release" if r_old is None else "the release"
                raise ChangesError(f"{layer} {element}: {which} holds no such relationship")
            keep = (*RELATIONSHIP_KEYS, "meaning", "hazards")
            out += _keys(
                layer,
                element,
                {k: r_old[k] for k in keep if k in r_old},
                {k: r_new[k] for k in keep if k in r_new},
            )
            registered(element, join)
    listed = {f"{u.get('kind')} {u.get('id')}" for u in a.get("untested") or []}
    listed_now = {f"{u.get('kind')} {u.get('id')}" for u in b.get("untested") or []}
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
    return out


def compare(release: Path, previous: Path) -> tuple[Release, Release, list[Change]]:
    """The previous release, the release and the changes from the one to the other. Both are
    folders ``fact release`` wrote; ChangesError when they cannot be compared."""
    old, new = read(previous), read(release)
    majors = [r.version.get("schema_version", "?").split(".")[0] for r in (old, new)]
    if majors[0] != majors[1]:
        raise ChangesError(
            f"schema major versions differ ({majors[0]} and {majors[1]}): "
            "releases are not compared across them"
        )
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


def lines(release: Path, previous: Path) -> list[str]:
    """What ``fact check --release --previous`` prints before its verdict. Two releases that
    cannot be compared give one line that says why."""
    try:
        old, new, changes = compare(release, previous)
    except ChangesError as error:
        return [f"{HEAD}  not compared: {on_one_line(str(error))}"]
    return render(old, new, changes)
