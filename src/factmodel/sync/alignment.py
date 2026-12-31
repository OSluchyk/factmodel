"""``fact sync --source A --against B``: compare two sources that describe the same objects.

Declared against deployed, or one environment against another. It reads the latest snapshot
of each source and the model, and compares names, ``type_class`` (with ``repeated``),
nullability and declared constraints: the neutral parts of a snapshot, as ``drift`` does. It
reads no engine. A difference on a field that a ``reviewed`` layer reads opens a finding; a
difference whose key a ``wont_fix`` finding holds is recorded as meant.
"""

import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

from factmodel import repo, vocabulary
from factmodel.model import uses
from factmodel.model.loader import Model, inspect_model
from factmodel.model.types import Entity, Finding, Snapshot, SnapshotObject
from factmodel.sync import DRIFT_HEADER, _dump, _next_finding, _snapshot, _write, snapshots
from factmodel.sync.drift import _constraints, _fields, object_name, same_class, says

FAIL_ON = ("none", "used", "any")
UNMATCHED = "unmatched"
KEY = "alignment_key"
TITLE = "# Alignment of `{a}` against `{b}`"
SUMMARY = "- Summary: "
PRESENT, ABSENT = "present", "absent"


class AlignmentError(ValueError):
    """The two sources cannot be compared as asked."""


@dataclass(frozen=True, order=True)
class Difference:
    object: str
    field: str
    kind: str
    a: str  # what source A says
    b: str  # what source B says
    entities: tuple[str, ...] = ()  # the entities that model the object
    layers: tuple[str, ...] = ()  # the layers that read it, a draft layer marked
    used: bool = False  # a reviewed layer reads it

    @property
    def entity(self) -> str | None:
        return ", ".join(self.entities) or None

    def key(self, a: str, b: str) -> str:
        """The identity of the difference: the two sources, the place, the kind and what each
        side says. It changes when either side changes."""
        return "|".join((a, b, self.object, self.field, self.kind, self.a, self.b))


@dataclass
class Alignment:
    a: Snapshot
    b: Snapshot
    a_id: str
    b_id: str
    items: list[Difference]
    meant: dict[str, Finding] = field(default_factory=dict)  # key -> the wont_fix finding
    findings: dict[str, Finding] = field(default_factory=dict)  # key -> any finding that holds it
    stale: list[Finding] = field(default_factory=list)
    groups: dict[str, str] = field(default_factory=dict)  # object -> group, unmodelled objects
    follows: dict[str, str] = field(default_factory=dict)  # entity -> the source it names
    written: list[Path] = field(default_factory=list)

    def key(self, item: Difference) -> str:
        return item.key(self.a_id, self.b_id)

    def open_items(self) -> list[Difference]:
        """The differences no ``wont_fix`` finding records as meant."""
        return [i for i in self.items if self.key(i) not in self.meant]

    def failing(self, fail_on: str) -> list[Difference]:
        if fail_on == "none":
            return []
        return [i for i in self.open_items() if fail_on == "any" or i.used]


def _constraint_text(found: set[tuple[str, tuple[str, ...], str]]) -> str:
    texts = [f"{kind}({','.join(cols)}){'->' + ref if ref else ''}" for kind, cols, ref in found]
    return "; ".join(sorted(texts)) or "none"


def _readers(model: Model) -> dict[str, list[tuple[str, bool]]]:
    """``entity.field`` to the layers that read it, each with whether it is ``reviewed``."""
    out: dict[str, list[tuple[str, bool]]] = {}
    for layer in sorted(model.layers.values(), key=lambda item: item.id):
        for ref in uses.fields(layer, model.entities):
            out.setdefault(ref, []).append((layer.id, layer.status == "reviewed"))
    return out


def _modelled(
    entities: Mapping[str, Entity], a: str, b: str, names: Collection[str] = ()
) -> dict[str, list[Entity]]:
    """The entities that model each object, by the name a snapshot gives the object
    (``drift.object_name``): the whole ``physical_name`` when an object in ``names`` has it,
    since the dot is then in the name, else its last part. Those that follow A; when none
    does, those that follow B; when none does, those of every other source, since two
    environments of one platform declare the objects that an entity of a third source models.
    Two entities of one source on one object are refused: the comparison cannot tell which of
    them a difference is about."""
    by_name: dict[str, list[Entity]] = {}
    for entity in sorted(entities.values(), key=lambda item: item.id):
        by_name.setdefault(object_name(entity.physical_name, names), []).append(entity)
    found: dict[str, list[Entity]] = {}
    for name, every in by_name.items():
        chosen = [e for e in every if e.source == a] or [e for e in every if e.source == b] or every
        sources = [e.source for e in chosen]
        if len(set(sources)) < len(sources):
            ids = ", ".join(e.id for e in chosen)
            raise AlignmentError(
                f"the entities {ids} of one source all name the object {name!r}; the snapshots "
                "hold an object without its schema, so they cannot be told apart"
            )
        found[name] = chosen
    return found


def compare(a: Snapshot, b: Snapshot, model: Model, a_id: str, b_id: str) -> list[Difference]:
    """Every difference between the two snapshots, each once, in a fixed order."""
    readers = _readers(model)
    objects_a = {o.name: o for o in a.objects}
    objects_b = {o.name: o for o in b.objects}
    known = _modelled(model.entities, a_id, b_id, set(objects_a) | set(objects_b))
    items: list[Difference] = []

    def add(obj: str, fld: str, kind: str, says_a: str, says_b: str, read: list[str]) -> None:
        found: dict[str, bool] = {}
        entities = known.get(obj, [])
        for entity in entities:
            # an object as a whole is read by every layer that reads a field of its entity
            for address in read or [f.address for f in entity.fields]:
                for layer, reviewed in readers.get(f"{entity.id}.{address}", []):
                    found[layer] = found.get(layer, False) or reviewed
        layers = tuple(name if reviewed else f"{name} (draft)" for name, reviewed in found.items())
        ids = tuple(e.id for e in entities)
        items.append(Difference(obj, fld, kind, says_a, says_b, ids, layers, any(found.values())))

    for name in sorted(set(objects_a) - set(objects_b)):
        add(name, "", "only_in_a", PRESENT, ABSENT, [])
    for name in sorted(set(objects_b) - set(objects_a)):
        add(name, "", "only_in_b", ABSENT, PRESENT, [])
    for name in sorted(set(objects_a) & set(objects_b)):
        _object(name, objects_a[name], objects_b[name], add)
    return sorted(items)


Add = Callable[[str, str, str, str, str, list[str]], None]


def _object(name: str, a: SnapshotObject, b: SnapshotObject, add: Add) -> None:
    fields_a, fields_b = _fields(a), _fields(b)
    for address in sorted(set(fields_a) - set(fields_b)):
        add(name, address, "only_in_a", PRESENT, ABSENT, [address])
    for address in sorted(set(fields_b) - set(fields_a)):
        add(name, address, "only_in_b", ABSENT, PRESENT, [address])
    for address in sorted(set(fields_a) & set(fields_b)):
        one, other = fields_a[address], fields_b[address]
        if not same_class(one, other):
            add(name, address, "type_class_differs", says(one), says(other), [address])
        if one.nullable != other.nullable:
            null = ["nullable" if f.nullable else "required" for f in (one, other)]
            add(name, address, "nullability_differs", null[0], null[1], [address])
    only_a = _constraints(a) - _constraints(b)
    only_b = _constraints(b) - _constraints(a)
    if only_a or only_b:
        columns = sorted({col for _, cols, _ in only_a | only_b for col in cols})
        add(
            name,
            "",
            "constraint_differs",
            _constraint_text(only_a),
            _constraint_text(only_b),
            columns,
        )


def _names(snap: Snapshot, file: str) -> None:
    """Refuse a name that would break a key, a row of the table or a row of the report."""
    for obj in snap.objects:
        for name in (obj.name, *_fields(obj)):
            if any(char in name for char in "|\t\n\r"):
                raise AlignmentError(
                    f"the snapshot {file} holds the name {name!r}; a name with a tab, a line "
                    "break or | cannot be compared"
                )


def group_of(name: str, patterns: Mapping[str, str]) -> str:
    """The group of the first pattern the name matches, in the order written."""
    for pattern, group in patterns.items():
        if fnmatchcase(name, pattern):
            return group
    return UNMATCHED


def _open(root: Path, result: Alignment, day: str) -> None:
    """One open finding for each difference on a field a reviewed layer reads, once per key."""
    number = _next_finding(list(inspect_model(root).model.findings.values()))
    for item in result.items:
        key = result.key(item)
        if not item.used or key in result.findings:
            continue
        what = f"field {item.field}" if item.field else "object"
        doc = {
            "kind": "finding",
            "id": f"F-{number:04d}",
            "title": f"{result.a_id} and {result.b_id} differ on {what} of {item.object}",
            "status": "open",
            "opened_on": day,
            "about": list(item.entities),
            "description": (
                f"fact sync --against: {key}; a reviewed layer reads it "
                f"({', '.join(item.layers)}). Correct the source, correct the model, or "
                "record that the difference is meant: status wont_fix with the decision "
                "that says why."
            ),
            "extensions": {KEY: key},
        }
        path = root / "registers" / "findings" / f"F-{number:04d}.yaml"
        _write(path, _dump(doc), result.written)
        result.findings[key] = Finding.model_validate(doc)
        number += 1


def _held(model: Model, result: Alignment) -> None:
    """Sort the findings that hold a key of this pair: meant, held, or stale."""
    prefix = f"{result.a_id}|{result.b_id}|"
    keys = {result.key(i) for i in result.items}
    for finding in sorted(model.findings.values(), key=lambda f: f.id):
        key = (finding.extensions or {}).get(KEY)
        if not isinstance(key, str) or not key.startswith(prefix):
            continue
        if key not in keys:
            if finding.status != "resolved":
                result.stale.append(finding)
            continue
        result.findings.setdefault(key, finding)
        if finding.status == "wont_fix":
            result.meant.setdefault(key, finding)


def align(root: Path, a_id: str, b_id: str, patterns: Mapping[str, str] | None = None) -> Alignment:
    """Compare the latest snapshots of two sources and write the report, its table and the
    findings. Everything is written only when it changes. ``patterns`` group the objects no
    entity models; by default the model's own, ``unmodelled_objects`` in its root file."""
    if a_id == b_id:
        raise AlignmentError(f"--against names the source itself, {a_id!r}")
    read: list[tuple[Path, Snapshot]] = []
    for source_id in (a_id, b_id):
        paths = snapshots(root, source_id)
        if not paths:
            raise AlignmentError(f"no snapshot for source {source_id!r}; run fact snapshot first")
        try:
            read.append((paths[-1], _snapshot(paths[-1])))
        except repo.RepoError as error:
            raise AlignmentError(str(error)) from error
    for path, snap in read:
        try:
            repo.check_snapshot_name(path, snap)
        except repo.RepoError as error:
            raise AlignmentError(str(error)) from error
    for path, snap in read:
        _names(snap, path.name)
        if snap.pin is None:
            raise AlignmentError(
                f"the snapshot {path.name} has no pin, so what it read cannot be named; "
                "take it again with fact snapshot"
            )
    a, b = (snap for _, snap in read)
    loaded = inspect_model(root)
    if loaded.issues:
        first = loaded.issues[0]
        raise AlignmentError(
            f"the model does not load ({len(loaded.issues)} issues, the first in {first.file}: "
            f"{first.message}), so what a layer reads is not known; run fact check"
        )
    model = loaded.model
    if patterns is None:
        patterns = (model.config.unmodelled_objects if model.config else None) or {}
    result = Alignment(a, b, a_id, b_id, compare(a, b, model, a_id, b_id))
    result.follows = {e.id: e.source for e in model.entities.values() if e.source}
    for item in result.items:
        if item.entity is None and not item.field and item.kind in ("only_in_a", "only_in_b"):
            result.groups[item.object] = group_of(item.object, patterns)
    _held(model, result)
    _open(root, result, max(a.taken_on, b.taken_on))
    name = file_name(a_id, b_id)
    _write(root / "generated" / FOLDER / f"{name}.md", report(result), result.written)
    _write(root / "generated" / FOLDER / f"{name}.tsv", table(result), result.written)
    return result


FOLDER = "alignment"  # under generated/; the gate compares the tables of generated/ itself


def file_name(a_id: str, b_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", f"{a_id}--{b_id}")


COLUMNS = (
    "object", "field", "kind", "a", "b", "entity", "layers", "read_by_reviewed_layer",
    "finding", "meant_by", "group",
)  # fmt: skip


def _row(result: Alignment, item: Difference) -> list[str]:
    key = result.key(item)
    finding = result.findings.get(key)
    meant = result.meant.get(key)
    return [
        item.object,
        item.field or "-",
        item.kind,
        item.a,
        item.b,
        item.entity or "-",
        ", ".join(item.layers) or "-",
        "yes" if item.used else "no",
        finding.id if finding else "-",
        str(meant.decision) if meant else "-",
        result.groups.get(item.object, "-") if not item.field else "-",
    ]


def table(result: Alignment) -> str:
    rows = [list(COLUMNS), *(_row(result, item) for item in result.items)]
    return "".join("\t".join(row) + "\n" for row in rows)


def summary(result: Alignment) -> str:
    used = [i for i in result.items if i.used]
    meant = sum(1 for i in used if result.key(i) in result.meant)
    other = sum(1 for i in result.items if i.entities and not i.used)
    outside = sum(1 for i in result.items if not i.entities)
    unmatched = sum(1 for group in result.groups.values() if group == UNMATCHED)
    return (
        f"snapshots of {result.a.taken_on} and {result.b.taken_on}; "
        f"differences on fields a reviewed layer reads: {meant} recorded as meant, "
        f"{len(used) - meant} not; other differences on modelled objects: {other}; "
        f"differences on objects no entity models: {outside}, of them unmatched objects: "
        f"{unmatched}"
    )


def _md(header: list[str], rows: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    return [*lines, *("| " + " | ".join(row) + " |" for row in rows), ""]


def _cells(result: Alignment, item: Difference) -> list[str]:
    row = _row(result, item)
    return [*row[:7], row[8]]


HEAD = ["Object", "Field", "Kind", "A", "B", "Entity", "Layers that read it", "Finding"]


def report(result: Alignment) -> str:
    a, b = result.a_id, result.b_id
    vocabulary_kinds = vocabulary.load()["alignment_kind"]
    lines = [
        DRIFT_HEADER,
        TITLE.format(a=a, b=b),
        "",
        f"- A: `{a}`, pin `{result.a.pin}`, read `{result.a.target}`",
        f"- B: `{b}`, pin `{result.b.pin}`, read `{result.b.target}`",
        SUMMARY + summary(result),
        "",
    ]
    if not result.items:
        lines += ["No difference.", ""]
    open_items = result.open_items()
    listed = [i for i in open_items if i.object not in result.groups or i.field]
    for kind in vocabulary_kinds:
        if kind not in ("only_in_b", "only_in_a"):
            continue
        side, other = (b, a) if kind == "only_in_b" else (a, b)
        every = [i for i in open_items if i.kind == kind]
        objects = sum(1 for i in every if not i.field)
        lines += [
            f"## In `{side}` and not in `{other}`",
            "",
            f"Objects: {objects}. Fields: {len(every) - objects}. Objects that no entity "
            "models are counted here and named in their own section.",
            "",
        ]
        rows = [_cells(result, i) for i in listed if i.kind == kind]
        lines += _md(HEAD, rows) if rows else []
    differs = [i for i in listed if i.kind not in ("only_in_a", "only_in_b")]
    lines += ["## The same place, read differently", "", f"Differences: {len(differs)}.", ""]
    lines += _md(HEAD, [_cells(result, i) for i in differs]) if differs else []
    lines += _entities(result, open_items)
    meant = [i for i in result.items if result.key(i) in result.meant]
    lines += ["## Recorded as meant", ""]
    if meant:
        rows = [[*_cells(result, i), str(result.meant[result.key(i)].decision)] for i in meant]
        lines += _md([*HEAD, "Decision"], rows)
    else:
        lines += ["None.", ""]
    lines += _unmodelled(result, open_items)
    if result.stale:
        lines += ["## Findings that answer a difference that no longer exists", ""]
        lines += [f"- {f.id} ({f.status}): `{(f.extensions or {}).get(KEY)}`" for f in result.stale]
        lines.append("")
    return "\n".join(lines)


def _entities(result: Alignment, open_items: list[Difference]) -> list[str]:
    """One line per modelled object that differs: the source its entity names, and the count."""
    counts: dict[str, int] = {}
    for item in open_items:
        for entity in item.entities:
            counts[entity] = counts.get(entity, 0) + 1
    if not counts:
        return []
    lines = ["## Modelled objects", ""]
    for entity in sorted(counts):
        own = result.follows.get(entity)
        if own in (result.a_id, result.b_id):
            other = result.b_id if own == result.a_id else result.a_id
            says = f"`{other}` differs"
        else:
            says = f"`{result.a_id}` and `{result.b_id}` differ from each other"
        lines.append(
            f"- Entity `{entity}` follows `{own}`; {says}: {counts[entity]} not recorded as meant."
        )
    return [*lines, ""]


def _unmodelled(result: Alignment, open_items: list[Difference]) -> list[str]:
    lines = [
        "## Objects that no entity models",
        "",
        f"Read: `{result.a.target}` for `{result.a_id}` and `{result.b.target}` for "
        f"`{result.b_id}`. Names only. An object outside what was read is not listed.",
        "",
    ]
    rows = []
    for kind, side in (("only_in_b", result.b_id), ("only_in_a", result.a_id)):
        names: dict[str, list[str]] = {}
        for item in result.items:
            if item.kind == kind and item.object in result.groups and not item.field:
                names.setdefault(result.groups[item.object], []).append(item.object)
        for group in sorted(names, key=lambda g: (g == UNMATCHED, g)):
            found = sorted(names[group])
            rows.append([f"`{side}`", group, str(len(found)), ", ".join(found)])
    if not rows:
        return [*lines, "None.", ""]
    return [*lines, *_md(["Only in", "Group", "Objects", "Names"], rows)]


def summaries(root: Path) -> list[str]:
    """One line per compared pair, from the reports ``fact sync --against`` wrote."""
    out = []
    start, _, end = TITLE.partition("{a}")
    middle, _, close = end.partition("{b}")
    for path in sorted((root / "generated" / FOLDER).glob("*.md")):
        text = path.read_text(encoding="utf-8").splitlines()
        title = next((x for x in text if x.startswith(start) and middle in x), None)
        line = next((x for x in text if x.startswith(SUMMARY)), None)
        if title is None or line is None:
            continue
        a, _, b = title[len(start) :].partition(middle)
        out.append(f"{a} against {b.removesuffix(close)}: {line[len(SUMMARY) :]}")
    return out
