"""Cited records of generated probes, judged against the model as it is now (D-076).

The probe files of a model are as old as the last ``fact probe generate``, and that command
removes the file of a fact that gets no probe any more. So a record is not compared with the
file but with the probe the command would write now, made in memory. No file is written.

The file still says one thing: what the query of a record was, when the record names the
fingerprint of the file. With it a changed fact is told from a generator that writes the query
of the same fact in other words (``same_definition``).
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp

from factmodel.adapters.base import AdapterError, UnknownDialect, dialect_for
from factmodel.model import joins
from factmodel.model.loader import LoadResult, Model
from factmodel.model.types import EvidenceRecord, Probe
from factmodel.probes import (
    Skipped,
    fingerprint,
    generate,
    is_generated,
    null_rate_doc,
    probe_id,
    results_of,
)

FACT_KEYS = ("evidence", "retirement_evidence")

# The kinds whose query holds the text of the fact: a record of one says nothing of a fact that
# gets no such probe any more. A null_rate or a row_count counts a field or a table.
OF_THE_TEXT = frozenset({"join_match", "fan_out", "value_set", "current_row_ties", "rollup"})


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
class Outdated:
    """A cited record that is no result of the fact as it is now."""

    record: str
    probe: str
    named: bool  # whether the record names a fingerprint
    gone: str | None = None  # why the fact gets no such probe now; None when it gets one


@dataclass(frozen=True)
class NotJudged:
    """A cited record the gate does not stop, though it cannot say that it still holds."""

    record: str
    probe: str
    reason: str

    def __str__(self) -> str:
        return f"{self.record} of probe {self.probe}: {self.reason}"


@dataclass(frozen=True)
class _Fact:
    kind: str
    fact: str
    entities: frozenset[str]  # the ones a probe of it stands on: several for a rollup


REWORDED = (
    "fact probe generate writes the query of the probe with other counts now, and the fact did "
    "not change"
)
NO_FACT = "no fact of the model has a generated probe of this ID, so nothing says what it measured"
NO_DIALECT = "the entity has no SQL dialect, so no probe can be made to compare it with"
KEY_GONE = "the key gets no probe now"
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
            except (joins.JoinError, sqlglot.errors.SqlglotError, ValueError) as error:
                self.stopped = f"fact probe generate stops: {error}"
        self.now = {doc["id"]: Probe.model_validate(doc) for doc in docs}
        self.lacks = {item.fact: item.reason for item in skipped}
        self.facts = self._facts()
        self.treat = bool(model.config and model.config.treat_synthetic_as_representative)
        self._standing: dict[str, set[str]] = {}

    def _facts(self) -> dict[str, _Fact]:
        """The ID ``fact probe generate`` gives the probe of each kind and fact, whether or not
        the fact gets that probe now."""
        out: dict[str, _Fact] = {}
        for eid, entity in self.model.entities.items():
            for kind in ("row_count", "key_duplicates", "current_row_ties"):
                out[probe_id(kind, eid)] = _Fact(kind, eid, frozenset({eid}))
            for fld in entity.fields:
                for kind in ("null_rate", "value_set"):
                    ref = f"{eid}.{fld.address}"
                    out[probe_id(kind, eid, fld.address)] = _Fact(kind, ref, frozenset({eid}))
            for rel in entity.relationships:
                for kind in ("join_match", "fan_out"):
                    fact = _Fact(kind, f"{eid}.{rel.key}", frozenset({eid}))
                    out[probe_id(kind, eid, rel.key)] = fact
        # a rollup is one of a measure over a hierarchy, also when the measure no longer names it;
        # its probe stands on the entity of the grain, which may be read in a role (D-053)
        measures: dict[str, set[str]] = {}
        for layer in self.model.layers.values():
            items = {item.name: item.entity for item in layer.entities}
            for measure in layer.measures or []:
                grain = measure.grain.entity
                measures.setdefault(measure.id, set()).add(items.get(grain, grain))
        for eid, entity in self.model.entities.items():
            for rel in entity.relationships:
                for name, grains in measures.items():
                    pid = probe_id("rollup", name, f"{eid}-{rel.key}")
                    out[pid] = _Fact("rollup", f"{eid}.{rel.key}", frozenset(grains))
        # a probe the command writes and that is not named above: the anchor on a nested path
        for pid, probe in self.now.items():
            out.setdefault(pid, _Fact(probe.probe_kind, probe.fact, frozenset()))
        return out

    def _has_dialect(self, entities: Iterable[str]) -> bool:
        found = (self.model.entities.get(eid) for eid in entities)
        return any(entity is not None and entity.source in self.dialect_of for entity in found)

    def _to_compare(self, pid: str) -> Probe | str | None:
        """The probe a record of ``pid`` is compared with: the one the model gets now, or the
        file where the ID or the header says that no command makes it. A text says why there is
        none; None says the fact gets no such probe now."""
        held = self.model.probes.get(pid)
        if pid in self.by_hand or pid in self.now:
            return held if pid in self.by_hand else self.now[pid]
        fact = self.facts.get(pid)
        why = self.stopped or (
            NO_FACT if fact is None else None if self._has_dialect(fact.entities) else NO_DIALECT
        )
        if why is not None or fact is None:
            return held or why
        if fact.kind != "null_rate":
            return None
        # no layer reads the field any more; its count is one of the field as it is
        entity = self.model.entities[fact.fact.partition(".")[0]]
        address = fact.fact.partition(".")[2]
        return Probe.model_validate(
            null_rate_doc(entity, address, self.dialect_of[entity.source or ""])
        )

    def _why_gone(self, fact: _Fact) -> str:
        part = {"current_row_ties": " current_row_rule"}.get(fact.kind, "")
        return self.lacks.get(f"{fact.fact}{part}", "nothing in the fact asks for it")

    def _reworded(self, pid: str, now: Probe) -> str | None:
        """The fingerprint of the generated file, when it holds the query of the same fact in
        other words than the command writes now."""
        held = self.model.probes.get(pid)
        if held is None or pid in self.by_hand:
            return None
        old = fingerprint(held)
        return old if old != fingerprint(now) and same_definition(held, now) else None

    def _stands(self, pid: str, probe: Probe) -> set[str]:
        """The records that stand as results of the probe (``results_of``), those of the same
        query in other words among them."""
        if pid not in self._standing:
            records: Iterable[EvidenceRecord] = self.records.get(pid, [])
            old, new = self._reworded(pid, probe), fingerprint(probe)
            if old is not None:
                records = [
                    r.model_copy(update={"probe_fingerprint": new})
                    if r.probe_fingerprint == old
                    else r
                    for r in records
                ]
            self._standing[pid] = {r.id for r in results_of(probe, records, self.treat)}
        return self._standing[pid]

    def _live(self, refs: Iterable[str]) -> Iterator[tuple[EvidenceRecord, str]]:
        for ref in refs:
            record = self.model.evidence.get(ref)
            if record is not None and record.probe is not None and record.status != "retracted":
                yield record, record.probe

    def outdated(self, refs: Iterable[str]) -> list[Outdated]:
        """The records of one list of citations that the fact may not rest on: a record of a
        kind that measures its text, when the fact gets no such probe now; and a record that is
        no result of its probe as the model asks for it now, when the list holds none that is."""
        current: set[str] = set()
        found: list[Outdated] = []
        for record, pid in self._live(refs):
            probe = self._to_compare(pid)
            named = record.probe_fingerprint is not None
            if isinstance(probe, str):
                continue
            if probe is None:
                fact = self.facts.get(pid)
                if fact is not None and fact.kind in OF_THE_TEXT:
                    found.append(Outdated(record.id, pid, named, self._why_gone(fact)))
            elif record.id in self._stands(pid, probe):
                current.add(pid)
            else:
                found.append(Outdated(record.id, pid, named))
        return [item for item in found if item.gone is not None or item.probe not in current]

    def not_judged(self, refs: Iterable[str]) -> list[NotJudged]:
        """The records of ``refs`` that stop nothing only because the model does not say whether
        the fact changed, each with the reason. A record without a fingerprint that has a probe
        to be compared with is counted by ``fact status`` on a line of its own."""
        out = []
        for record, pid in self._live(refs):
            probe = self._to_compare(pid)
            if isinstance(probe, str):
                out.append(NotJudged(record.id, pid, probe))
            elif probe is None:
                fact = self.facts.get(pid)
                if fact is not None and fact.kind not in OF_THE_TEXT:
                    out.append(NotJudged(record.id, pid, KEY_GONE))
            elif record.probe_fingerprint is not None and (
                record.probe_fingerprint == self._reworded(pid, probe)
            ):
                out.append(NotJudged(record.id, pid, REWORDED))
        return out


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
