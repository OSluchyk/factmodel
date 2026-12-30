"""Cited records of generated probes, judged against the model as it is now (D-076).

The probe files of a model are as old as the last ``fact probe generate``, and that command
removes the file of a fact that gets no probe any more. So a record is not compared with the
file but with the probe the command would write now, made in memory. No file is written.

A generated file is read for two things. It says what the query of a record was, when the record
names its fingerprint: with it a changed fact is told from a generator that writes the query of
the same fact in other words (``same_definition``). And where the model does not say what the
probe is now, a record can still fail against the file; one that agrees with it is listed.
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from typing import Any

import sqlglot
from sqlglot import exp

from factmodel.adapters.base import AdapterError, UnknownDialect, dialect_for
from factmodel.model import joins
from factmodel.model.loader import LoadResult, Model
from factmodel.model.types import Entity, EvidenceRecord, Layer, Measure, Probe
from factmodel.probes import (
    Skipped,
    fingerprint,
    generate,
    is_generated,
    null_rate_doc,
    probe_id,
    results_of,
    rollups,
    unchecked_rule_doc,
)

FACT_KEYS = ("evidence", "retirement_evidence")

# The kinds whose query holds the text of the fact: a record of one says nothing of a fact that
# gets no such probe any more. A null_rate or a row_count counts a field or a table.
OF_THE_TEXT = frozenset({"join_match", "fan_out", "value_set", "current_row_ties", "rollup"})


# where an entity writes the fact each of them measures
SECTION = {
    "join_match": "relationships",
    "fan_out": "relationships",
    "rollup": "relationships",
    "value_set": "fields",
    "null_rate": "fields",
    "current_row_ties": "entity",
    "key_duplicates": "entity",
    "row_count": "entity",
}


def evidence_lists(
    node: Any, location: list[str | int]
) -> Iterator[tuple[list[str | int], list[str]]]:
    """Each list of citations of a document, with its place."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("records", "extensions"):
                continue
            if key in FACT_KEYS and isinstance(value, list):
                yield [*location, key], [v for v in value if isinstance(v, str)]
            else:
                yield from evidence_lists(value, [*location, key])
    elif isinstance(node, list):
        for i, item in enumerate(node):
            yield from evidence_lists(item, [*location, i])


@dataclass(frozen=True)
class Place:
    """The facts a list of citations is on, and their entities: an entity, one of its fields or
    relationships, or what a finding or a hazard is about."""

    facts: frozenset[str] = frozenset()
    entities: frozenset[str] = frozenset()
    section: str = ""  # the part of an entity the list is in; none for another document


def place(data: Any, location: list[str | int]) -> Place:
    """The place of the list of citations at ``location`` of a document, which may not have the
    shape the schema asks for: the stage reads such a file too."""
    if not isinstance(data, dict):
        return Place()
    if data.get("kind") != "entity":
        lists = [data.get("about"), data.get("applies_to")]
        facts = frozenset(
            ref for refs in lists if isinstance(refs, list) for ref in refs if isinstance(ref, str)
        )
        return Place(facts, frozenset(ref.partition(".")[0] for ref in facts))
    eid, section = str(data.get("id")), str(location[0])
    node = data.get(section)
    if isinstance(node, list) and len(location) > 1 and isinstance(location[1], int):
        node = node[location[1]]
    names = {"relationships": ("key",), "fields": ("path", "name"), "anchor_reference": ("field",)}
    if section not in names:
        return Place(frozenset({eid}), frozenset({eid}), "entity")
    parts = [node.get(name) for name in names[section]] if isinstance(node, dict) else []
    part = next((part for part in parts if isinstance(part, str)), None)
    if part is None:
        return Place(frozenset(), frozenset({eid}))
    section = "relationships" if section == "relationships" else "fields"
    return Place(frozenset({f"{eid}.{part}"}), frozenset({eid}), section)


@dataclass(frozen=True)
class Outdated:
    """A cited record that is no result of the fact as it is now."""

    record: str
    probe: str
    named: bool  # whether the record names a fingerprint
    gone: str | None = None  # why the fact gets no such probe now; None when it gets one
    unknown: str | None = None  # why the model does not say what the probe is now


@dataclass(frozen=True)
class NotJudged:
    """A cited record the gate does not stop, though it cannot say that it still holds."""

    record: str
    probe: str
    reason: str
    stands: bool = False  # whether it is a result of the fact as it is

    def __str__(self) -> str:
        return f"{self.record} of probe {self.probe}: {self.reason}"


@dataclass(frozen=True)
class _Fact:
    kind: str
    fact: str
    entity: str  # the one its probe stands on
    measure: str = ""  # the place of the measure of a rollup in its layer

    def __str__(self) -> str:
        return f"{self.fact} ({self.measure})" if self.measure else self.fact


REWORDED = (
    "fact probe generate writes the query of the probe in another form now, and the fact did not "
    "change"
)
NO_FACT = "no fact of the model has a generated probe of this ID, so nothing says what it measured"
NO_DIALECT = "the entity has no SQL dialect, so no probe can be made to compare it with"
NO_QUERY = "it names no fingerprint and the model holds no file of the probe"
OTHER_QUERY = (
    "it names no fingerprint, and the file of the probe holds another query than the fact gets now"
)
NOT_WRITTEN = (
    "fact probe generate wrote this probe before and writes none now, by the same rule: {}"
)
BESIDE = "it is no result of the probe now, and the other citation beside it is not judged"
NOT_ASKED = "nothing in the fact asks for it"
KEY_GONE = "the key gets no probe now"
SHARED = "it holds for some of the facts whose probes have this ID, and not for all: {}"
ELSEWHERE = "it measured {}, and it is cited on {}"
LEFT_OUT = "a file of the model does not load or repeats an ID"


def dialects(model: Model) -> dict[str, str]:
    """Source ID to its SQL dialect. A source without one is left out: ``fact probe generate``
    writes no probe for its entities either."""
    out = {}
    for source in model.sources.values():
        try:
            out[source.id] = dialect_for(source.engine, source.dialect)
        except (UnknownDialect, AdapterError):
            continue
    return out


class Citations:
    """What each cited record of a probe is worth for the model as it is now. While the model
    lacks what a file of it says (``LoadResult.left_out``), each record is compared with the probe
    file, where there is one: a fact that looks gone may only be hidden."""

    def __init__(self, result: LoadResult) -> None:
        self.model = model = result.model
        self.dialect_of = dialects(model)
        self.by_hand = frozenset(
            file.obj.id
            for file in model.files
            if isinstance(file.obj, Probe) and not is_generated(model.root / file.path)
        )
        self.records: dict[str, list[EvidenceRecord]] = {}
        for record in model.evidence.values():
            if record.probe is not None:
                self.records.setdefault(record.probe, []).append(record)
        self.stopped = LEFT_OUT if result.left_out() else None
        docs: list[dict[str, Any]] = []
        skipped: list[Skipped] = []
        if self.stopped is None and self.records:
            try:
                docs, skipped = generate(
                    model.entities, model.sources, self.dialect_of, layers=model.layers
                )
            except (
                joins.JoinError,
                sqlglot.errors.SqlglotError,
                ValueError,
                IndexError,
                RecursionError,
            ) as error:
                self.stopped = f"fact probe generate stops: {error}"
        self.now = {
            (doc["id"], doc["fact"], ""): Probe.model_validate(doc)
            for doc in docs
            if doc["probe_kind"] != "rollup"
        }
        # why a fact lacks a probe: by the fact, the kind where the reason is of that kind only,
        # and the measure of a rollup
        self.lacks = {
            (item.fact, item.kind, ""): item.reason for item in skipped if item.kind != "rollup"
        }
        if self.stopped is None and self.records:
            self._now_of_rollups()
        self.facts = self._facts()
        self.treat = bool(model.config and model.config.treat_synthetic_as_representative)
        self._standing: dict[tuple[str, _Fact | None], set[str]] = {}

    def _measures(self) -> Iterator[tuple[str, Layer, Measure]]:
        for layer_id, layer in sorted(self.model.layers.items()):
            for i, measure in enumerate(layer.measures or []):
                yield f"measure {i + 1}, {measure.id}, of layer {layer_id}", layer, measure

    def _now_of_rollups(self) -> None:
        """The rollup probes of each measure on its own, and why it lacks one: measures can
        share the ID of a probe, and each has its own reason."""
        model = self.model
        for name, layer, measure in self._measures():
            docs: list[dict[str, Any]] = []
            skipped: list[Skipped] = []
            alone = layer.model_copy(update={"measures": [measure]})
            rollups(alone, model.entities, model.sources, self.dialect_of, None, docs, skipped)
            for doc in docs:
                self.now[doc["id"], doc["fact"], name] = Probe.model_validate(doc)
            for item in skipped:
                self.lacks[item.fact, item.kind, name] = item.reason

    def _facts(self) -> dict[str, list[_Fact]]:
        """The facts of each probe ID: the ID ``fact probe generate`` gives the probe of a kind
        and fact, whether or not the fact gets that probe now. Two facts can have one ID, because
        it does not tell ``to-genre`` from ``to_genre``."""
        out: dict[str, list[_Fact]] = {}

        def add(pid: str, fact: _Fact) -> None:
            if fact not in out.setdefault(pid, []):
                out[pid].append(fact)

        for eid, entity in self.model.entities.items():
            for kind in ("row_count", "key_duplicates", "current_row_ties"):
                add(probe_id(kind, eid), _Fact(kind, eid, eid))
            for fld in entity.fields:
                for kind in ("null_rate", "value_set"):
                    fact = _Fact(kind, f"{eid}.{fld.address}", eid)
                    add(probe_id(kind, eid, fld.address), fact)
            for rel in entity.relationships:
                for kind in ("join_match", "fan_out"):
                    add(probe_id(kind, eid, rel.key), _Fact(kind, f"{eid}.{rel.key}", eid))
        # a rollup is one of a measure over a hierarchy, also when the measure no longer names it;
        # its probe stands on the entity of the grain, which may be read in a role (D-053)
        for name, layer, measure in self._measures():
            items = {item.name: item.entity for item in layer.entities}
            grain = items.get(measure.grain.entity, measure.grain.entity)
            for eid, entity in self.model.entities.items():
                for rel in entity.relationships:
                    pid = probe_id("rollup", measure.id, f"{eid}-{rel.key}")
                    add(pid, _Fact("rollup", f"{eid}.{rel.key}", grain, name))
        # a probe the command writes and that is not named above: the anchor on a nested path
        for (pid, ref, name), probe in self.now.items():
            add(pid, _Fact(probe.probe_kind, ref, probe.entity or ref.partition(".")[0], name))
        return out

    def _meant(self, pid: str, where: Place) -> list[_Fact]:
        """The facts a citation of the probe ID can be about: the one it is on, else those of the
        same entity, else all that have the ID."""
        facts = self.facts.get(pid, [])
        return (
            [fact for fact in facts if fact.fact in where.facts]
            or [fact for fact in facts if fact.fact.partition(".")[0] in where.entities]
            or facts
        )

    def _to_compare(self, pid: str, fact: _Fact | None) -> tuple[Probe | None, str | None]:
        """The probe a record of ``pid`` is compared with, and why the model does not say what
        that probe is now. It is the one the fact gets now, or a file written by hand. Where the
        model does not say, it is the generated file, if there is one: a record can fail against
        it, but one that agrees with it only agrees with the fact as it was. For a rule that the
        command refuses since an upgrade it is the probe of the older release. No probe and no
        reason: the fact gets no such probe now."""
        held = self.model.probes.get(pid)
        if pid in self.by_hand:
            return held, None
        if fact is not None and (pid, fact.fact, fact.measure) in self.now:
            return self.now[pid, fact.fact, fact.measure], None
        entity = None if fact is None else self.model.entities.get(fact.entity)
        dialect = None if entity is None else self.dialect_of.get(entity.source or "")
        if self.stopped or fact is None or entity is None or dialect is None:
            return held, self.stopped or (NO_FACT if fact is None else NO_DIALECT)
        if fact.kind == "current_row_ties" and (old := self._refused(pid, entity, dialect)):
            return old, NOT_WRITTEN.format(self._why_gone(fact))
        if fact.kind != "null_rate":
            return None, None
        # no layer reads the field any more; its count is one of the field as it is
        doc = null_rate_doc(entity, fact.fact.partition(".")[2], dialect)
        return Probe.model_validate(doc), None

    def _why_gone(self, fact: _Fact) -> str:
        part = {"current_row_ties": " current_row_rule"}.get(fact.kind, "")
        kind = fact.kind if fact.kind in ("null_rate", "value_set", "rollup") else ""
        why = self.lacks.get((f"{fact.fact}{part}", kind, fact.measure))
        return why or NOT_ASKED

    def _reworded(self, pid: str, fact: _Fact | None, now: Probe) -> str | None:
        """The fingerprint of the generated file, when it holds the query of the same fact in
        other words than the command writes now."""
        held = self.model.probes.get(pid)
        if held is None or pid in self.by_hand:
            return None
        old = fingerprint(held)
        if old == fingerprint(now):
            return None
        if same_definition(held, now):
            return old
        # the releases up to 0.9.0 gave the table of a current-row rule another alias
        entity = self.model.entities.get(fact.entity) if fact is not None else None
        if entity is None or now.probe_kind != "current_row_ties":
            return None
        doc = unchecked_rule_doc(entity, now.dialect)
        return old if doc and same_definition(held, Probe.model_validate(doc)) else None

    def _stands(self, pid: str, fact: _Fact | None, probe: Probe) -> set[str]:
        """The records that stand as results of the probe (``results_of``), those of the same
        query in other words among them."""
        if (pid, fact) not in self._standing:
            records: Iterable[EvidenceRecord] = self.records.get(pid, [])
            old, new = self._reworded(pid, fact, probe), fingerprint(probe)
            if old is not None:
                records = [
                    r.model_copy(update={"probe_fingerprint": new})
                    if r.probe_fingerprint == old
                    else r
                    for r in records
                ]
            self._standing[pid, fact] = {r.id for r in results_of(probe, records, self.treat)}
        return self._standing[pid, fact]

    def _live(self, refs: Iterable[str]) -> Iterator[tuple[EvidenceRecord, str]]:
        for ref in refs:
            record = self.model.evidence.get(ref)
            if record is not None and record.probe is not None and record.status != "retracted":
                yield record, record.probe

    def _verdict(
        self, record: EvidenceRecord, pid: str, fact: _Fact | None
    ) -> Outdated | NotJudged | None:
        """What the record is worth for one fact; None when it holds."""
        probe, unknown = self._to_compare(pid, fact)
        named = record.probe_fingerprint is not None
        if probe is not None and record.id not in self._stands(pid, fact, probe):
            return Outdated(record.id, pid, named, unknown=unknown)
        if unknown is not None:
            return NotJudged(record.id, pid, unknown)
        if probe is None:
            if fact is None or fact.kind not in OF_THE_TEXT:
                return NotJudged(record.id, pid, KEY_GONE)
            return Outdated(record.id, pid, named, self._why_gone(fact))
        held, reworded = self.model.probes.get(pid), self._reworded(pid, fact, probe)
        if named:
            of_the_file = record.probe_fingerprint == reworded
            return NotJudged(record.id, pid, REWORDED, stands=True) if of_the_file else None
        if held is None:
            return NotJudged(record.id, pid, NO_QUERY)
        if reworded is None and fingerprint(held) != fingerprint(probe):
            return NotJudged(record.id, pid, OTHER_QUERY)
        return None

    def _refused(self, pid: str, entity: Entity, dialect: str) -> Probe | None:
        """The probe of the current-row rule as it is written, when the command wrote it before:
        the file holds its query, or a record names it. It refuses some rules for which the
        releases up to 0.9.0 wrote a probe."""
        doc = unchecked_rule_doc(entity, dialect)
        if doc is None:
            return None
        probe, held = Probe.model_validate(doc), self.model.probes.get(pid)
        made = {record.probe_fingerprint for record in self.records.get(pid, [])}
        known = held is not None and same_definition(held, probe)
        return probe if known or fingerprint(probe) in made else None

    def _judged(
        self, record: EvidenceRecord, pid: str, where: Place
    ) -> Outdated | NotJudged | None:
        """The verdict on a citation. Where several facts have the probe ID and the place names
        none of them, the record is outdated only when it is for each."""
        facts: list[_Fact | None] = [*self._meant(pid, where)] or [None]
        verdicts = [self._verdict(record, pid, fact) for fact in facts]
        outdated = [v for v in verdicts if isinstance(v, Outdated)]
        if len(outdated) == len(verdicts):
            changed = next((v for v in outdated if v.gone is None), None)
            whys = dict.fromkeys(v.gone for v in outdated if v.gone and v.gone != NOT_ASKED)
            return changed or replace(outdated[0], gone="; ".join(whys) or NOT_ASKED)
        if outdated:
            return NotJudged(record.id, pid, SHARED.format(", ".join(map(str, facts))))
        found = next((v for v in verdicts if v is not None), None)
        return found or self._elsewhere(record, pid, where)

    def _elsewhere(self, record: EvidenceRecord, pid: str, where: Place) -> NotJudged | None:
        """A record that holds for the fact it measured, cited on another fact of the same sort:
        a relationship that was copied or renamed keeps the citations of the first."""
        held = self.model.probes.get(pid)
        if pid in self.by_hand:
            return None
        measured = {fact.fact: fact.kind for fact in self.facts.get(pid, [])}
        if not measured and held is not None:
            measured = {held.fact: held.probe_kind}
        kinds = {SECTION.get(kind) for kind in measured.values()}
        if where.section not in kinds or where.facts & measured.keys():
            return None
        text = ELSEWHERE.format(", ".join(sorted(measured)), ", ".join(sorted(where.facts)))
        return NotJudged(record.id, pid, text)

    def _of_the_list(
        self, refs: Iterable[str], where: Place
    ) -> tuple[list[Outdated], list[NotJudged]]:
        """The verdicts on one list of citations that say something. A record that is no result
        of its probe is passed by when the list holds one that is not outdated (D-033, item 5).
        It is named with the others that are not judged when the model does not say what the
        probe is now, or when the one beside it is not judged either."""
        verdicts = [(pid, self._judged(record, pid, where)) for record, pid in self._live(refs)]
        current = {pid for pid, verdict in verdicts if not isinstance(verdict, Outdated)}
        stand = {
            pid
            for pid, verdict in verdicts
            if verdict is None or (isinstance(verdict, NotJudged) and verdict.stands)
        }
        outdated: list[Outdated] = []
        not_judged: list[NotJudged] = []
        for pid, verdict in verdicts:
            if isinstance(verdict, NotJudged):
                not_judged.append(verdict)
            elif verdict is not None and (verdict.gone is not None or pid not in current):
                outdated.append(verdict)
            elif verdict is not None and (verdict.unknown is not None or pid not in stand):
                not_judged.append(NotJudged(verdict.record, pid, verdict.unknown or BESIDE))
        return outdated, not_judged

    def outdated(self, refs: Iterable[str], where: Place) -> list[Outdated]:
        """The records of one list of citations that the fact may not rest on: a record of a
        kind that measures its text, when the fact gets no such probe now; and a record that is
        no result of its probe as the model asks for it now, when the list holds none that is."""
        return self._of_the_list(refs, where)[0]

    def not_judged(self, refs: Iterable[str], where: Place) -> list[NotJudged]:
        """The records of one list that stop nothing only because the model does not say whether
        the fact changed, each with the reason, whether or not the model holds a file of the
        probe. A record without a fingerprint that only has a file of the same query is not
        among them: ``fact status`` counts the newest of each probe on a line of its own."""
        return self._of_the_list(refs, where)[1]


def same_definition(old: Probe, new: Probe) -> bool:
    """Whether two generated probes test one fact, written by two versions of the generator.

    They do when one query returns every count of the other, each made by the same SQL from the
    same rows, and some more, and every bound of the old one is a bound of the new one. So far
    a release changed the query of a fact in this way only: it added a count (D-032, D-056).
    The SQL is compared and not read for its meaning, so a condition that changed, a constant
    too, is never taken for other words.
    """
    before, after = old.expected or {}, new.expected or {}
    if any(after.get(metric) != bounds for metric, bounds in before.items()):
        return False
    one, two = _counts(old), _counts(new)
    if one is None or two is None or one[1] != two[1]:
        return False
    return one[0].items() <= two[0].items() or two[0].items() <= one[0].items()


def _counts(probe: Probe) -> tuple[dict[str, str], str] | None:
    """The SQL of each count of a query by its name, and the rest of the query, both without the
    layout and the dialect; None when it does not parse."""
    try:
        query = sqlglot.parse_one(probe.sql, read=probe.dialect)
        if not isinstance(query, exp.Select):
            return None
        counts = {e.alias_or_name: e.sql(identify=True) for e in query.selects}
        query.set("expressions", [])
        return counts, query.sql(identify=True)
    except (sqlglot.errors.SqlglotError, ValueError):
        return None
