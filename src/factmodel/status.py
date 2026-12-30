"""What needs attention in a model (``fact status``). Read-only; never fails a model.

For every layer it also lists what the layer uses of the data: each element (``TESTED_BY``) in
one class (``CLASSES``) by the probe evidence that tests it, and the parts it cannot read. The
elements, the classes, the order of their rules and what "newest" means are the contract of
``spec/VOCABULARY.md``, section 10, "What a layer rests on".
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlglot
from sqlglot import exp

from factmodel import probes as probes_module
from factmodel.core import derived, fan_out, one_to_one
from factmodel.equivalence import fingerprint as prints
from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.corpus import CorpusError, read_corpus
from factmodel.model import joins
from factmodel.model import uses as layer_uses
from factmodel.model.loader import LoadResult, Model, whole_model
from factmodel.model.types import EvidenceRecord, Layer, LayerEntity, Probe
from factmodel.probes.build import ROWS_READ, null_rate_contradiction, rows_read
from factmodel.probes.cited import Citations, dialects, evidence_lists, place
from factmodel.probes.intake import in_range
from factmodel.sync import alignment

CLASSES = (
    "measured",
    "inferred only",
    "read no row",
    "out of range",
    "not run",
    "no probe applies",
)
# the probe kinds that test each kind of element
TESTED_BY = {
    "field": ("null_rate", "value_set"),
    "key": ("key_duplicates",),
    "join": ("join_match", "fan_out"),
    "rollup": ("rollup",),
    "current row rule": ("current_row_ties",),
}


@dataclass(frozen=True)
class Element:
    kind: str  # one of TESTED_BY
    id: str
    measure: str  # one of CLASSES
    probes: tuple[str, ...] = ()
    reason: str = ""  # why it is in its class, when the class alone does not say

    @property
    def name(self) -> str:
        """As a person names it: ``field invoice.Total``, ``current row rule of invoice``."""
        if self.kind == "current row rule":
            return f"current row rule of {self.id}"
        return f"{self.kind} {self.id}"


@dataclass(frozen=True)
class LayerMeasure:
    id: str
    status: str
    elements: tuple[Element, ...]
    unread: tuple[layer_uses.Unread, ...] = ()

    def count(self, measure: str) -> int:
        return sum(1 for e in self.elements if e.measure == measure)

    @property
    def to_take_in(self) -> int:
        """Elements whose probe has no record yet, or only records that do not confirm."""
        return self.count("not run") + self.count("inferred only")

    @property
    def to_run_elsewhere(self) -> int:
        """Elements whose probe read no row: a run on the same data changes nothing."""
        return self.count("read no row")

    def line(self) -> str:
        counts = ", ".join(f"{m} {self.count(m)}" for m in CLASSES)
        return (
            f"{self.id} ({self.status}): {len(self.elements)} elements; {counts}; "
            f"not read {len(self.unread)}"
        )


@dataclass(frozen=True)
class AcceptedRun:
    """What the accepted equivalence run of a layer says of the rows its references read.
    Read from ``equivalence/accepted.json`` as it is; nothing is run and no verdict is made."""

    layer: str
    items: int
    no_row: tuple[str, ...]  # items whose reference read no row
    not_recorded: tuple[str, ...]  # items that do not say whether it did
    # elements every passing item of which read no row; None when the run does not hold the list
    elements: tuple[str, ...] | None

    @property
    def older(self) -> bool:
        """A run made before runs recorded whether a reference read a row."""
        return self.items > 0 and len(self.not_recorded) == self.items

    def line(self) -> str:
        elements = "not recorded" if self.elements is None else str(len(self.elements))
        return (
            f"{self.layer}: {self.items} items; reference read no row {len(self.no_row)}; "
            f"not recorded {len(self.not_recorded)}; "
            f"elements tested only by items whose reference read no row: {elements}"
        )


@dataclass(frozen=True)
class RepeatedMeasures:
    """What a layer states about the joins that repeat its measures (``fan_out.answers``).
    Read from the files; nothing is run. The gate fails a ``reviewed`` layer on each pair with
    no answer (D-060)."""

    layer: str
    status: str
    pairs: int  # a measure and a join that repeats the rows of its grain
    open: tuple[str, ...]  # the pairs with no answer, as ``<measure> over <join>``

    def line(self) -> str:
        return f"{self.layer} ({self.status}): {self.pairs} pairs; no answer {len(self.open)}"


@dataclass(frozen=True)
class OtherGrain:
    """The measures of a layer that read another entity and no field of the one of their grain
    (``fan_out.at_another_grain``). Read from the files; nothing is run. The gate fails a
    ``reviewed`` layer on each one with no answer (D-064)."""

    layer: str
    status: str
    found: tuple[fan_out.AtAnotherGrain, ...]

    @property
    def open(self) -> tuple[fan_out.AtAnotherGrain, ...]:
        return tuple(f for f in self.found if not f.hazards)

    def lines(self) -> list[str]:
        out = [f"{self.layer} ({self.status}): {len(self.found)}; no answer {len(self.open)}"]
        return out + [
            f"  {f.measure} reads {f.entity} and no field of {f.grain} ({f.text}): {f.answer}"
            for f in self.found
        ]


@dataclass(frozen=True)
class OneToOne:
    """A relationship declared ``one_to_one`` whose ``join_match`` counts contradict it, or, for
    one a layer reads, cannot be compared (``one_to_one.source_side``). Read from the files;
    nothing is run. The gate fails a ``reviewed`` layer that reads a contradicted one (D-074)."""

    side: one_to_one.SourceSide
    layers: tuple[str, ...]  # the layers that read it, as '<layer> (<status>)'

    def line(self) -> str:
        read_by = f"read by {', '.join(self.layers) or 'no layer'}"
        if self.side.unknown is not None:
            return f"source side not compared: {self.side.ref} ({read_by}): {self.side.unknown}"
        return f"contradicted: {self.side.ref} ({read_by}): {self.side.text}"


@dataclass(frozen=True)
class PickedRows:
    """How the references of a layer read the entities whose rows a join picks (D-062). Read
    from the files; nothing is run. The gate fails a ``reviewed`` layer whose accepted run
    counts as passed a reference without the join; one that is unverified fails nothing."""

    layer: str
    status: str
    reads: harness.PickedReads | None  # None when the corpus was not read
    why: str | None  # why it was not

    def line(self) -> str:
        head = f"{self.layer} ({self.status}): "
        if self.reads is None:
            return head + f"not checked: {self.why}"
        return head + (
            f"{self.reads.items} references; without the join {len(self.reads.missing)}; "
            f"unverified {len(self.reads.unverified)}"
        )


@dataclass(frozen=True)
class RolesRead:
    """How the references of a layer read the entities it reads in roles (D-063). Read from the
    files; nothing is run. The gate fails a ``reviewed`` layer whose accepted run counts as passed
    a reference that names no role, or reads one without its current-row rule; one that is
    unverified fails nothing."""

    layer: str
    status: str
    roles: tuple[str, ...]  # '<role> (role of <entity>)'
    reads: harness.RoleReads | None  # None when the corpus was not read
    why: str | None  # why it was not

    def line(self) -> str:
        head = f"{self.layer} ({self.status}): "
        if self.reads is None:
            return head + f"references not checked: {self.why}"
        return head + (
            f"references that name no role {len(self.reads.unnamed)}; without the rule "
            f"{len(self.reads.missing)}; unverified {len(self.reads.unverified)}"
        )


@dataclass(frozen=True)
class RulesRead:
    """How the references of a layer read the entities it lists with no role and reads by their
    current-row rule (D-075). Read from the files; nothing is run. The gate fails a ``reviewed``
    layer whose accepted run counts as passed a reference that reads one without its rule; one
    that is unverified fails nothing."""

    layer: str
    status: str
    reads: harness.RuleReads | None  # None when the corpus was not read
    why: str | None  # why it was not

    def line(self) -> str:
        head = f"{self.layer} ({self.status}): "
        if self.reads is None:
            return head + f"references not checked: {self.why}"
        return head + (
            f"references without the rule {len(self.reads.missing)}; "
            f"unverified {len(self.reads.unverified)}"
        )


@dataclass
class Status:
    issues: int = 0
    open_findings: list[str] = field(default_factory=list)
    open_escalations: list[str] = field(default_factory=list)
    unfollowed_triggers: list[str] = field(default_factory=list)
    stale_evidence: list[str] = field(default_factory=list)
    active_hazards: list[str] = field(default_factory=list)
    no_row_count: list[str] = field(default_factory=list)
    no_fingerprint: list[str] = field(default_factory=list)
    not_judged: list[str] = field(default_factory=list)
    layers: list[LayerMeasure] = field(default_factory=list)
    accepted_runs: list[AcceptedRun] = field(default_factory=list)
    versions: list[str] = field(default_factory=list)
    every_version: list[str] = field(default_factory=list)
    repeated: list[RepeatedMeasures] = field(default_factory=list)
    other_grain: list[OtherGrain] = field(default_factory=list)
    one_to_one: list[OneToOne] = field(default_factory=list)
    picked: list[PickedRows] = field(default_factory=list)
    roles: list[RolesRead] = field(default_factory=list)
    ruled: list[RulesRead] = field(default_factory=list)
    alignments: list[str] = field(default_factory=list)

    @property
    def next_actions(self) -> list[str]:
        actions = []
        if self.issues:
            actions.append("run fact check and fix the issues it lists")
        actions += [f"work on finding {item}" for item in self.open_findings]
        actions += [f"get an answer for escalation {item}" for item in self.open_escalations]
        actions += [f"record the follow-up for trigger {item}" for item in self.unfollowed_triggers]
        if self.stale_evidence:
            actions.append("re-read the sources of stale evidence and renew it")
        actions += [
            f"run fact probe generate and take in the results for {layer.to_take_in} elements "
            f"of layer {layer.id}"
            for layer in self.layers
            if layer.to_take_in
        ]
        actions += [
            f"run the probes of {layer.to_run_elsewhere} elements of layer {layer.id} on an "
            "environment that holds rows, and take in the results"
            for layer in self.layers
            if layer.to_run_elsewhere
        ]
        actions += [
            f"look at the {len(run.no_row)} corpus items of layer {run.layer} whose reference "
            "read no row (it returned no row, or no value in any row): each compared no value; "
            "ask about data the source holds, or run the corpus where it holds rows"
            for run in self.accepted_runs
            if run.no_row
        ]
        actions += [
            f"run fact equivalence run and fact equivalence accept for layer {run.layer} "
            "again, to record whether each reference read a row"
            for run in self.accepted_runs
            if run.older
        ]
        if self.versions:
            actions.append(
                f"settle the {len(self.versions)} layer entities whose versions and "
                "current-row rule do not fit: write the rule, or correct keys.versions"
            )
        actions += [
            f"answer the {len(item.open)} pairs of a measure and a join of layer {item.layer} "
            "that repeats it: a required distinct concept on the entity whose rows multiply, "
            "or a hazard the measure names that applies to the join"
            for item in self.repeated
            if item.open
        ]
        actions += [
            f"settle the {len(other.open)} measures of layer {other.layer} that read another "
            "entity and no field of their grain: count a key field of the grain, make that "
            "entity the grain, or name a hazard on the measure that says one row is meant to "
            "count many times"
            for other in self.other_grain
            if other.open
        ]
        actions += [
            f"state the cardinality the rows of {found.side.ref} have, or run its join_match "
            "probe again and take in the result: it is declared one_to_one and its counts "
            "contradict that"
            for found in self.one_to_one
            if found.side.contradicted
        ]
        for rows in self.picked:
            if rows.reads is not None and rows.reads.missing:
                actions.append(
                    f"correct the {len(rows.reads.missing)} references of layer {rows.layer} that "
                    "read an entity without the join that picks its rows: read it through that "
                    "join; for a question about every version, make a layer or a role of its "
                    "own that says rows: all_versions"
                )
            if rows.reads is not None and rows.reads.unverified:
                actions.append(
                    f"write the join that picks the rows as layer {rows.layer} declares it, "
                    "and keep no row it leaves out, in the "
                    f"{len(rows.reads.unverified)} unverified references, or check by hand "
                    "that each reads the right rows"
                )
        for read_as in self.roles:
            if read_as.reads is not None and (
                wrong := {**read_as.reads.unnamed, **read_as.reads.missing}
            ):
                actions.append(
                    f"correct the {len(wrong)} references of layer {read_as.layer} that do not say "
                    "which rows they read: give each table of an entity in several roles one of "
                    "them as its alias, and apply the current-row rule of a role that has one"
                )
            if read_as.reads is not None and read_as.reads.unverified:
                actions.append(
                    f"write the current-row rule of a role as layer {read_as.layer} writes it, and "
                    f"keep no row it leaves out, in the {len(read_as.reads.unverified)} unverified "
                    "references, or check by hand that each reads the right rows"
                )
        for by_rule in self.ruled:
            if by_rule.reads is not None and by_rule.reads.missing:
                actions.append(
                    f"correct the {len(by_rule.reads.missing)} references of layer "
                    f"{by_rule.layer} that read an entity without its current-row rule: apply the "
                    "rule as the layer writes it, in each place that reads the entity; for a "
                    "question about all its rows, make a layer or a role of its own that says "
                    "rows: all_versions"
                )
            if by_rule.reads is not None and by_rule.reads.unverified:
                actions.append(
                    f"write the current-row rule of an entity as layer {by_rule.layer} writes it, "
                    f"and keep no row it leaves out, in the {len(by_rule.reads.unverified)} "
                    "unverified references, or check by hand that each reads the right rows"
                )
        if self.no_row_count:
            actions.append(
                f"run the probes of {len(self.no_row_count)} confirmed records again, with "
                "the SQL fact probe generate writes now, to record how many rows each read"
            )
        if self.no_fingerprint:
            actions.append(
                f"run the probes of {len(self.no_fingerprint)} records again, or run fact "
                "migrate --stamp-probe-fingerprints to state that each was made by its probe "
                "as the probe is now"
            )
        return actions

    def lines(self) -> list[str]:
        out = []
        for title, items in (
            ("open findings", self.open_findings),
            ("open escalations", self.open_escalations),
            ("fired triggers without follow-up", self.unfollowed_triggers),
            ("stale evidence", self.stale_evidence),
        ):
            out.append(f"{title}: {len(items)}")
            out += [f"  {item}" for item in items]
        out.append(f"what of each layer rests on measurement: {len(self.layers)}")
        for layer in self.layers:
            out.append(f"  {layer.line()}")
            if layer.status != "reviewed":
                continue
            out += [
                f"    {e.measure}: {e.name}" + (f" ({e.reason})" if e.reason else "")
                for e in layer.elements
                if e.measure != "measured"
            ]
            out += [f"    not read: {u.part}: {u.reason}" for u in layer.unread]
        out.append(f"accepted equivalence runs: {len(self.accepted_runs)}")
        for run in self.accepted_runs:
            out.append(f"  {run.line()}")
            if run.no_row:
                out.append(f"    reference read no row: {', '.join(run.no_row)}")
            out += [f"    tested only by such items: {name}" for name in run.elements or ()]
        out.append(
            f"layer entities whose versions and current-row rule do not fit: {len(self.versions)}"
        )
        out += [f"  {item}" for item in self.versions]
        if self.every_version:  # only a model with a layer that says so has the block
            count = len(self.every_version)
            out.append(f"layer entities of which every version is read: {count}")
            out += [f"  {item}" for item in self.every_version]
        out.append(
            "pairs of a measure and a join that repeats it, with no answer in the layer: "
            f"{sum(len(item.open) for item in self.repeated)}"
        )
        for item in self.repeated:
            out.append(f"  {item.line()}")
            out += [f"    no answer: {pair}" for pair in item.open]
        if self.other_grain:  # only a model that holds such a measure has the block
            count = sum(len(item.found) for item in self.other_grain)
            out.append(f"measures that read another entity and no field of their grain: {count}")
        out += [f"  {line}" for other in self.other_grain for line in other.lines()]
        if self.one_to_one:  # only a model that holds such a relationship has the block
            out.append(
                "relationships declared one_to_one that their counts contradict or do not tell: "
                f"{len(self.one_to_one)}"
            )
        out += [f"  {item.line()}" for item in self.one_to_one]
        if self.picked:  # only a model with a layer that lets a join pick rows has the block
            out.append(f"layers with an entity whose rows a join picks: {len(self.picked)}")
        for rows in self.picked:
            out.append(f"  {rows.line()}")
            if rows.reads is not None:
                for kind, found in (
                    ("without the join", rows.reads.missing),
                    ("unverified", rows.reads.unverified),
                ):
                    out += [f"    {kind}: {k}: {'; '.join(why)}" for k, why in found.items()]
        if self.roles:  # only a model with a layer that names a role has the block
            out.append(f"layers that read an entity in a role: {len(self.roles)}")
        for read_as in self.roles:
            out.append(f"  {read_as.line()}")
            out += [f"    {role}" for role in read_as.roles]
            if read_as.reads is not None:
                for kind, found in (
                    ("no role", read_as.reads.unnamed),
                    ("without the rule", read_as.reads.missing),
                    ("unverified", read_as.reads.unverified),
                ):
                    out += [f"    {kind}: {k}: {'; '.join(why)}" for k, why in found.items()]
        if self.ruled:  # only a model with a layer that lists such an entity has the block
            out.append(f"layers that read an entity by its current-row rule: {len(self.ruled)}")
        for by_rule in self.ruled:
            out.append(f"  {by_rule.line()}")
            if by_rule.reads is not None:
                for kind, found in (
                    ("without the rule", by_rule.reads.missing),
                    ("unverified", by_rule.reads.unverified),
                ):
                    out += [f"    {kind}: {k}: {'; '.join(why)}" for k, why in found.items()]
        if self.alignments:  # only a model that compared two sources has the block
            out.append(f"sources compared (fact sync --against): {len(self.alignments)}")
            out += [f"  {line}" for line in self.alignments]
        out.append(f"confirmed probe records without a row count: {len(self.no_row_count)}")
        out.append(f"probe records without a probe fingerprint: {len(self.no_fingerprint)}")
        if self.not_judged:  # only a model that cites such a record has the block
            out.append(
                "cited probe records that the gate cannot hold against the fact as it is now, "
                f"and does not stop: {len(self.not_judged)}"
            )
            out += [f"  {item}" for item in self.not_judged]
        out.append(f"hazards (permanent, not issues): {len(self.active_hazards)}")
        out += [f"  {item}" for item in self.active_hazards]
        actions = self.next_actions
        out.append("next actions:" if actions else "next actions: none")
        out += [f"  - {action}" for action in actions]
        return out


def _traced(root: Path, model: Model, layer: Layer) -> tuple[dict[str, tracing.Trace], str | None]:
    """The trace of each reference in the corpus of a layer, and why there is none. The corpus is
    read as it is now, for a ``draft`` layer too; one named by a pin is not opened."""
    folder = prints.corpus_folder(root, model, layer)
    if prints.pinned(model, layer):
        return {}, "the corpus is named by a pin and is not opened"
    if folder is None or not folder.is_dir():
        return {}, "the layer has no corpus"
    try:
        items = read_corpus(folder)
    except CorpusError:
        return {}, "the corpus does not read"
    return {i.id: tracing.trace(i.reference, layer, model) for i in items}, None


def picked(root: Path, model: Model) -> list[PickedRows]:
    """Each layer with an entity whose rows a join picks, with the references of its corpus
    that do not read it through that join, or that cannot be told to (D-062)."""
    out = []
    for layer_id, layer in sorted(model.layers.items()):
        if not tracing.picked_entities(layer):
            continue
        traced, why = _traced(root, model, layer)
        reads = harness.picked_reads(layer, model, traced) if why is None else None
        out.append(PickedRows(layer_id, layer.status, reads, why))
    return out


def roles_read(root: Path, model: Model) -> list[RolesRead]:
    """Each layer that names a role, with its roles and the references of its corpus that name
    none, that read one without its current-row rule, or that cannot be told to (D-063)."""
    out = []
    for layer_id, layer in sorted(model.layers.items()):
        if not layer.reads_by_role:
            continue
        traced, why = _traced(root, model, layer)
        reads = harness.role_reads(layer, traced) if why is None else None
        named = tuple(_named(item) for item in layer.entities if item.role)
        out.append(RolesRead(layer_id, layer.status, named, reads, why))
    return out


def rules_read(root: Path, model: Model) -> list[RulesRead]:
    """Each layer that lists an entity with no role and reads it by its current-row rule, with the
    references of its corpus that read one without the rule, or that cannot be told to (D-075)."""
    out = []
    for layer_id, layer in sorted(model.layers.items()):
        if not tracing.ruled_entities(layer):
            continue
        traced, why = _traced(root, model, layer)
        reads = harness.rule_reads(layer, traced) if why is None else None
        out.append(RulesRead(layer_id, layer.status, reads, why))
    return out


def _named(item: LayerEntity) -> str:
    """An item of a layer by the name the layer reads it by, with the entity of a role."""
    return f"{item.role} (role of {item.entity})" if item.role else item.entity


def _same_version(pin: str, current: str, source_kind: str) -> bool:
    """Whether evidence pinned ``pin`` was read at the version the source is at now. A pin of
    a ``git`` source names a place in a version (``<repo>@<sha>:<path>[:<line>]``), and the
    source's current pin names the version alone (``<repo>@<sha>``)."""
    if pin == current:
        return True
    return source_kind == "git" and pin.startswith(current + ":")


def status(root: Path) -> Status:
    result = whole_model(root)
    model = result.model
    out = Status(issues=len(result.issues))
    out.open_findings = sorted(
        f"{f.id} {f.title}" for f in model.findings.values() if f.status == "open"
    )
    out.open_escalations = sorted(
        f"{e.id} {e.question}" for e in model.escalations.values() if e.status == "open"
    )
    out.unfollowed_triggers = sorted(
        f"{t.id} fired {firing.on}"
        for t in model.triggers.values()
        for firing in t.fired or []
        if firing.follow_up_ref is None
    )
    out.stale_evidence = sorted(
        f"{record.id} pinned {record.pin}, source now {source.current_pin}"
        for record in model.evidence.values()
        if (source := model.sources.get(record.source)) is not None
        and source.current_pin is not None
        and not _same_version(record.pin, source.current_pin, source.source_kind)
        and record.status != "retracted"
    )
    out.active_hazards = sorted(
        f"{h.id} {h.title}" for h in model.hazards.values() if h.status == "active"
    )
    out.no_row_count = no_row_count(model)
    out.no_fingerprint = no_fingerprint(model)
    out.not_judged = not_judged(result)
    out.layers = measurement(model)
    out.accepted_runs = accepted_runs(root, model)
    out.versions = versions(model)
    out.every_version = [
        f"{layer_id}: {_named(item)}"
        for layer_id, layer in sorted(model.layers.items())
        for item in layer.entities
        if item.all_versions
    ]
    out.repeated = repeated(model)
    out.other_grain = other_grain(model)
    out.one_to_one = declared_one_to_one(model)
    out.picked = picked(root, model)
    out.roles = roles_read(root, model)
    out.ruled = rules_read(root, model)
    out.alignments = alignment.summaries(root.resolve())
    return out


def versions(model: Model) -> list[str]:
    """Per layer, the entities whose ``keys.versions`` and current-row rule do not fit: more
    than one row per thing and no rule. An entity that states ``none`` may have a rule (a
    table with soft-deleted rows, D-042), and one that does not state ``versions`` is not
    listed. Neither is one of which the layer reads every version on purpose (D-063). Report
    only: the gate does not fail on it."""
    out = []
    for layer_id, layer in sorted(model.layers.items()):
        for item in layer.entities:
            entity = model.entities.get(item.entity)
            if entity is None or entity.keys.versions is None or item.all_versions:
                continue
            rule = item.current_row_rule or entity.keys.current_row_rule
            if entity.keys.versioned and not rule:
                out.append(
                    f"{layer_id}: {_named(item)} holds more than one row per thing "
                    f"(versions: {entity.keys.versions}) and has no current-row rule"
                )
    return out


def repeated(model: Model) -> list[RepeatedMeasures]:
    """Each layer with a measure that a join of the layer repeats, with the pairs of a measure
    and a join the layer does not answer (D-029 says which joins; ``fan_out.answers`` what an
    answer is). The gate reads the same pairs and fails a ``reviewed`` layer on one with no
    answer (D-060)."""
    out = []
    for layer_id, layer in sorted(model.layers.items()):
        answers = fan_out.answers(model, layer)
        if answers:
            open_ = tuple(f"{a.measure} over {a.join}" for a in answers if not a.answered)
            out.append(RepeatedMeasures(layer_id, layer.status, len(answers), open_))
    return out


def other_grain(model: Model) -> list[OtherGrain]:
    """Each layer with a measure that reads another entity and no field of the one of its grain,
    where the joins repeat the rows of that entity, a ``draft`` layer too. The gate reads the
    same entries (D-064)."""
    return [
        OtherGrain(layer_id, layer.status, tuple(found))
        for layer_id, layer in sorted(model.layers.items())
        if (found := fan_out.at_another_grain(model, layer))
    ]


def declared_one_to_one(model: Model) -> list[OneToOne]:
    """Each relationship declared ``one_to_one`` that its counts contradict, read by a layer or
    not, and each one a layer reads whose counts cannot be compared (D-074)."""
    out = []
    for ref in sorted(model.relationships):
        side = one_to_one.source_side(model, ref)
        if side is None:
            continue
        layers = tuple(
            f"{layer_id} ({layer.status})"
            for layer_id, layer in sorted(model.layers.items())
            if ref in layer.relationships
        )
        if side.contradicted or (side.unknown is not None and layers):
            out.append(OneToOne(side, layers))
    return out


def accepted_runs(root: Path, model: Model) -> list[AcceptedRun]:
    """The accepted run of every layer that has one, with the items whose reference read no
    row. A file that does not read as JSON gives none: the gate says so, not this command."""
    try:
        data = json.loads((root / harness.ACCEPTED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    runs = data.get("layers") if isinstance(data, dict) else None
    out = []
    for layer_id in sorted(model.layers):
        run = runs.get(layer_id) if isinstance(runs, dict) else None
        if not isinstance(run, dict):
            continue
        items = run.get("items")
        no_row, not_recorded = harness.no_row_of(run)
        coverage = run.get("coverage")
        listed = coverage.get("tested_by_no_row_only") if isinstance(coverage, dict) else None
        out.append(
            AcceptedRun(
                layer_id,
                len(items) if isinstance(items, dict) else 0,
                tuple(no_row),
                tuple(not_recorded),
                tuple(map(str, listed)) if isinstance(listed, list) else None,
            )
        )
    return out


def _target_key(model: Model, ref: str) -> tuple[str, tuple[str, ...]] | None:
    """(target entity, target fields) of a join whose target side is bare columns."""
    pair = model.relationships.get(ref)
    if pair is None or pair[1].is_target_set:
        return None
    source, rel = pair
    text, target = rel.join, rel.targets[0]
    if not isinstance(text, str):
        return None
    try:
        if not joins.parse(text).expression:
            found = probes_module.pairs(text, source.id, target)
            return (target, tuple(b for _, b in found)) if found else None
        split = joins.parts(text, source.id, target)
    except (joins.JoinError, sqlglot.errors.SqlglotError):
        return None
    if not split.pairs or split.other or not all(isinstance(r, exp.Column) for _, r in split.pairs):
        return None
    return target, tuple(r.name for _, r in split.pairs)


def _nothing_compared(model: Model, kind: str, element: str) -> str | None:
    """Why no probe can test a join of the layer, or a rollup over it: none of its conditions
    reads both ends (``joins.nothing_compared``). None for any other element. The model may
    still hold the probes of the join as it was before; they say nothing of it now."""
    if kind not in ("join", "rollup"):
        return None
    pair = model.relationships.get(element.rpartition(" over ")[2])
    if pair is None or not isinstance(text := pair[1].join, str):
        return None  # a target set holds a join per target, and an unresolved link may hold none
    try:
        return joins.nothing_compared(text, pair[0].id, pair[1].targets[0])
    except joins.JoinError:
        return None


# why an element is ``not run`` when its probe has records, all made before the probe changed
PROBE_CHANGED = "the probe changed since its last result"
# why a join is ``not run`` when the newest record of its join_match probe counts nothing (D-049)
CONTRADICTS = "the counts of its record contradict each other"


def _newest(model: Model, probes: Mapping[str, Probe] | None = None) -> dict[str, EvidenceRecord]:
    """The record that speaks for each probe (``probes.speaks``, D-039): of the records that
    stand as results of the probe as it is now (``probes.results_of``, D-033), the newest on
    data the model counts, and the newest of the others when there is none. ``probes`` holds
    the probes to compare with, the model's own by default; of a probe that is not among
    them, every record that is not retracted stands."""
    known = model.probes if probes is None else probes
    treat = bool(model.config and model.config.treat_synthetic_as_representative)
    by_probe: dict[str, list[EvidenceRecord]] = {}
    for record in sorted(model.evidence.values(), key=probes_module.age):
        if record.probe is not None and record.status != "retracted":
            by_probe.setdefault(record.probe, []).append(record)
    out: dict[str, EvidenceRecord] = {}
    for probe_id, records in by_probe.items():
        probe = known.get(probe_id)
        standing = records if probe is None else probes_module.results_of(probe, records, treat)
        speaking = probes_module.speaks(standing, treat)
        if speaking is not None:
            out[probe_id] = speaking
    return out


def _changed(model: Model, probes: Mapping[str, Probe]) -> set[str]:
    """The probes that have a record, not retracted, and none that stands as a result of the
    probe as it is now."""
    have = {r.probe for r in model.evidence.values() if r.probe and r.status != "retracted"}
    return {pid for pid in have if pid in probes} - set(_newest(model, probes))


def _contradicting(
    model: Model, probes: Mapping[str, Probe], newest: Mapping[str, EvidenceRecord]
) -> set[str]:
    """The ``join_match`` (D-049) and ``null_rate`` probes (D-070) whose newest record holds
    counts that contradict each other. Such a record counts nothing, so its probe reads as one
    with no result."""

    def contradicts(probe: Probe, record: EvidenceRecord) -> bool:
        if probe.probe_kind == "null_rate":
            return bool(null_rate_contradiction(dict(record.measurement or {})))
        if probe.probe_kind != "join_match" or probe.entity is None:
            return False
        return bool(derived.contradicts(model, probe.entity, record))

    return {
        probe_id
        for probe_id, record in newest.items()
        if (probe := probes.get(probe_id)) is not None and contradicts(probe, record)
    }


def no_fingerprint(model: Model) -> list[str]:
    """The newest record of each probe of the model that names no fingerprint (D-033): a
    record written before the key, or from a result line without one. It keeps its standing,
    and a later change to its probe is not seen."""
    return sorted(
        record.id
        for probe_id, record in _newest(model).items()
        if probe_id in model.probes and record.probe_fingerprint is None
    )


def not_judged(result: LoadResult) -> list[str]:
    """The cited probe records of which the model does not say whether they are of the fact as
    it is now, each with its probe and the reason (D-076). The gate does not fail on them."""
    citations = Citations(result)
    found = {
        str(item)
        for file in result.model.files
        for location, refs in evidence_lists(file.document.data, [])
        for item in citations.not_judged(refs, place(file.document.data, location))
    }
    return sorted(found)


def _read_no_row(probe: Probe, record: EvidenceRecord | None) -> bool:
    """Whether the newest record of the probe says it read no row (D-032)."""
    if record is None or record.measurement is None:
        return False
    return rows_read(probe.probe_kind, dict(record.measurement)) == 0


def no_row_count(model: Model) -> list[str]:
    """The newest ``confirmed`` record of each probe whose kind counts the rows it read
    (``ROWS_READ``) and whose measurement does not hold the count: a record written before
    D-032, or by a probe whose SQL does not return it. Such a record keeps its status."""
    return sorted(
        record.id
        for probe_id, record in _newest(model).items()
        if (probe := model.probes.get(probe_id)) is not None
        and probe.probe_kind in ROWS_READ
        and record.status == "confirmed"
        and record.measurement is not None
        and rows_read(probe.probe_kind, dict(record.measurement)) is None
    )


def _measure(probes: list[Probe], newest: Mapping[str, EvidenceRecord], treat: bool) -> str:
    if not probes:
        return "no probe applies"
    records = [newest.get(p.id) for p in probes]
    if any(
        r is not None
        and r.measurement is not None
        and not _read_no_row(p, r)
        and in_range(p, dict(r.measurement)) is False
        for p, r in zip(probes, records, strict=True)
    ):
        return "out of range"
    if any(r is None for r in records):
        return "not run"
    if any(_read_no_row(p, r) for p, r in zip(probes, records, strict=True)):
        return "read no row"
    if any(
        r is not None
        and (r.status != "confirmed" or (r.data_quality != "representative" and not treat))
        for r in records
    ):
        return "inferred only"
    return "measured"


def _probes(model: Model) -> dict[str, Probe]:
    """The probes that test the model's facts, by ID: those ``fact probe generate`` writes for
    the model now, each as the model holds it when it does, and every other probe of the model
    (one written by hand under another ID tests its fact too)."""
    docs: list[dict[str, Any]]
    docs, _ = probes_module.generate(
        model.entities, model.sources, dialects(model), layers=model.layers, existing=model.probes
    )
    found: dict[str, Probe] = {}
    for doc in docs:
        probe = model.probes.get(doc["id"]) or Probe.model_validate(doc)
        found[doc["id"]] = probe
    for probe in model.probes.values():
        found.setdefault(probe.id, probe)
    return found


def _tests(probes: Mapping[str, Probe], kind: str, fact: str | None) -> list[Probe]:
    """The probes that test an element. A rollup probe names its hierarchy and not its measure,
    so a rollup is tested by the probe with the ID ``fact probe generate`` gives it."""
    if fact is None:
        return []
    if kind == "rollup":
        measure, _, hierarchy = fact.partition(" over ")
        found = probes.get(probes_module.probe_id("rollup", measure, hierarchy.replace(".", "-")))
        return [found] if found is not None else []
    return sorted(
        (p for p in probes.values() if p.probe_kind in TESTED_BY[kind] and p.fact == fact),
        key=lambda p: (TESTED_BY[kind].index(p.probe_kind), p.id),
    )


def _elements(model: Model, layer: Layer) -> tuple[list[tuple[str, str]], list[layer_uses.Unread]]:
    """(kind, id) of each field, key, join, rollup and current-row rule the layer uses, once,
    and the parts not read. Each is one of the files: a role has the fields, the rule and the probes
    of its entity, and a join between roles those of its relationship. The rule of an entity whose
    rows a join picks, or of which the layer reads every version, is not used."""
    read = layer_uses.read(layer, model.entities)
    found = [("field", ref) for ref in dict.fromkeys(u.field for u in read.uses)]
    unread = list(read.unread)
    not_read = {u.part for u in unread}
    # a join the reader cannot read is not read, and neither is its target key
    readable = [ref for ref in layer.relationships if f"join {ref}" not in not_read]
    for ref in readable:
        key = _target_key(model, ref)
        if key is None:
            nothing = _nothing_compared(model, "join", ref) is not None
            reason = "the join compares no field of it" if nothing else "not bare columns"
            unread.append(layer_uses.Unread(f"target key of join {ref}", reason))
        else:
            found.append(("key", f"{key[0]}({', '.join(key[1])})"))
    found += [("join", ref) for ref in readable]
    for measure in layer.measures or []:
        found += [("rollup", f"{measure.id} over {r.hierarchy}") for r in measure.rollups or []]
    for item in layer.entities:
        if not item.read_by_rule:
            continue  # the join above picks its rows and has probes of its own, or all are read
        entity = model.entities.get(item.entity)
        rule = item.current_row_rule or (entity.keys.current_row_rule if entity else None)
        if rule and f"current row rule of {item.name}" not in not_read:
            found.append(("current row rule", item.entity))
    return list(dict.fromkeys(found)), unread


def _fact(model: Model, kind: str, element: str) -> str | None:
    """The fact the probes of an element name, or None when no probe can test it."""
    if kind != "key":
        return element
    entity_id, _, rest = element.partition("(")
    entity = model.entities.get(entity_id)
    fields = rest.rstrip(")").split(", ")
    if entity is None or set(fields) != set(entity.keys.primary or []):
        return None  # key_duplicates tests the primary key only
    return entity_id


def measured(model: Model, probe_kind: str) -> set[str]:
    """The facts whose probes of one kind have a result ``measurement`` calls ``measured``."""
    try:
        probes = _probes(model)
    except (joins.JoinError, sqlglot.errors.SqlglotError, ValueError):
        return set()
    newest = _newest(model, probes)
    treat = bool(model.config and model.config.treat_synthetic_as_representative)
    tests: dict[str, list[Probe]] = {}
    for probe in probes.values():
        if probe.probe_kind == probe_kind:
            tests.setdefault(probe.fact, []).append(probe)
    return {fact for fact, found in tests.items() if _measure(found, newest, treat) == "measured"}


def measurement(model: Model) -> list[LayerMeasure]:
    """Each layer, ``draft`` and ``reviewed``, with what it uses of the data in one class each."""
    try:
        probes = _probes(model)
    except (joins.JoinError, sqlglot.errors.SqlglotError, ValueError) as error:
        stop = layer_uses.Unread("fact probe generate", f"stops: {error}")
        return [
            LayerMeasure(lid, layer.status, (), (stop,))
            for lid, layer in sorted(model.layers.items())
        ]
    newest = _newest(model, probes)
    changed = _changed(model, probes)
    contradicting = _contradicting(model, probes, newest)
    newest = {pid: record for pid, record in newest.items() if pid not in contradicting}
    treat = bool(model.config and model.config.treat_synthetic_as_representative)
    out = []
    for layer_id, layer in sorted(model.layers.items()):
        found, unread = _elements(model, layer)
        elements = []
        for kind, element in found:
            lacks = _nothing_compared(model, kind, element)
            tests = [] if lacks else _tests(probes, kind, _fact(model, kind, element))
            measure = _measure(tests, newest, treat)
            why = lacks or ""
            if measure == "not run" and any(p.id in changed for p in tests):
                why = PROBE_CHANGED
            elif measure == "not run" and any(p.id in contradicting for p in tests):
                why = CONTRADICTS
            elements.append(Element(kind, element, measure, tuple(p.id for p in tests), why))
        out.append(LayerMeasure(layer_id, layer.status, tuple(elements), tuple(unread)))
    return out
