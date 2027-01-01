"""Gate stage `evidence`: an authored fact has no live evidence.

The schema makes every fact list evidence IDs unless it is explicitly unresolved. This stage
fails a fact whose evidence resolves only to retracted records: it cites evidence, but none
of it still stands. It also fails a record whose measurement holds NaN or an infinity: the
schema says a measurement value is a number, and neither is a JSON number.

It also fails a fact that cites a probe record that does not stand as a result of its probe as
the probe is now (D-033), when the fact cites no record of that probe that does: a record that
names another fingerprint than the probe's, the result of another query, or a record without a
fingerprint of a probe that has a result that names one. This comparison does not
judge a record without a fingerprint of a probe that has no fingerprinted result; ``fact status``
counts it.

It also fails a relationship whose ``evidence`` cites a record, not retracted, of its own
generated ``join_match`` or ``fan_out`` probe, when ``fact probe generate`` skips its join as
not an equality between its two ends (D-076). And it fails a field that declares no ``values``
when its ``evidence`` cites a record, not retracted, of the generated ``value_set`` probe such a
list gives it (D-084). And it fails a relationship whose ``evidence`` cites a record, not
retracted, of the ``rollup`` probe over that relationship of a measure that the model still
holds, when no measure that gives the probe its ID declares a rollup over it (D-087). The model says so, not the generated probe
files, whichever command wrote them last.
"""

import math
from collections.abc import Iterator
from typing import Any

from factmodel.adapters.base import AdapterError, UnknownDialect, dialect_for
from factmodel.core.status import effective_status
from factmodel.gate.runner import GateContext
from factmodel.model.loader import LoadIssue, Model
from factmodel.model.types import Entity, Layer, Probe, Relationship
from factmodel.probes import (
    NO_EQUALITY,
    is_generated,
    no_equality,
    probe_id,
    results_of,
)

STAGE = "evidence"
HINT = "cite the evidence that superseded the retracted record, or mark the fact unresolved"
HINTS = {
    "retracted_only": HINT,
    "probe_changed": (
        "run the probe again and take its result in with fact probe intake, or remove the "
        "citation; the record itself stays"
    ),
    "probe_gone": "remove the citation; the record itself stays",
    "non_finite_measurement": (
        "run the probe again and take its result in with fact probe intake; a count is never "
        "NaN or infinite"
    ),
}
NO_VALUES = "it declares no list of `values`"
FACT_KEYS = ("evidence", "retirement_evidence")


def _evidence_lists(
    node: Any, location: list[str | int]
) -> Iterator[tuple[list[str | int], list[str]]]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("records", "extensions"):
                continue
            if key in FACT_KEYS and isinstance(value, list):
                yield [*location, key], [v for v in value if isinstance(v, str)]
            else:
                yield from _evidence_lists(value, [*location, key])
    elif isinstance(node, list):
        for i, item in enumerate(node):
            yield from _evidence_lists(item, [*location, i])


def run(ctx: GateContext) -> list[LoadIssue]:
    evidence = ctx.model.evidence
    no_probe = _probes_gone(ctx)
    issues: list[LoadIssue] = []
    for name, doc in ctx.documents():
        for location, refs in _evidence_lists(doc.data, []):
            known = [ref for ref in refs if ref in evidence]
            if known and effective_status(known, evidence) == "retracted":
                message = f"every evidence record cited here is retracted: {', '.join(known)}"
                hint = HINTS["retracted_only"]
                issues.append(ctx.issue(STAGE, "retracted_only", name, location, message, hint))
            why = no_probe.get((name, *location), {})
            gone = [
                ref
                for ref in known
                if evidence[ref].status != "retracted" and evidence[ref].probe in why
            ]
            for ref in gone:
                probe = evidence[ref].probe or ""
                message = f"evidence {ref} was measured by probe {probe}, and {why[probe]}"
                hint = HINTS["probe_gone"]
                issues.append(ctx.issue(STAGE, "probe_gone", name, location, message, hint))
            for ref, pid, named in _made_before(ctx.model, [r for r in known if r not in gone]):
                message = (
                    f"evidence {ref} was measured by probe {pid} before the probe changed"
                    if named
                    else f"evidence {ref} names no fingerprint and probe {pid} has results "
                    "that name one, so nothing says the probe as it is now made it"
                ) + ", and no record cited here was made by the probe as it is now"
                hint = HINTS["probe_changed"]
                issues.append(ctx.issue(STAGE, "probe_changed", name, location, message, hint))
        issues += list(_non_finite(ctx, name, doc.data))
    return issues


def _probes_gone(ctx: GateContext) -> dict[tuple[str | int, ...], dict[str, str]]:
    """The place (file, location) of the ``evidence`` list of each fact that gets no probe of a
    kind now, with the reason by the ID ``fact probe generate`` gives its probe of that kind, less
    the IDs of probes written by hand: a relationship whose join is not an equality between its
    two ends (D-076), a field that declares no ``values`` (D-084), and a relationship that
    cites the rollup over it of a measure of the model, when no measure that gives the probe
    this ID declares one (D-087). None while a file of the model does not load or repeats
    an ID: the command does nothing then (D-073)."""
    if ctx.result.left_out():
        return {}
    skipped = _without_equality(ctx.model)
    # from the files of the model alone: probes/ may be a link to a folder the gate does not read
    by_hand = {
        file.obj.id
        for file in ctx.model.files
        if isinstance(file.obj, Probe) and not is_generated(ctx.model.root / file.path)
    }
    found: dict[tuple[str | int, ...], dict[str, str]] = {}
    for file in ctx.model.files:
        entity = file.obj
        if not isinstance(entity, Entity):
            continue
        for i, rel in enumerate(entity.relationships):
            gone = _rollups_gone(ctx.model, entity.id, rel)
            if f"{entity.id}.{rel.key}" in skipped:
                why = f"the relationship gets no such probe now: {NO_EQUALITY}"
                for kind in ("join_match", "fan_out"):
                    gone[probe_id(kind, entity.id, rel.key)] = why
            found[file.path, "relationships", i, "evidence"] = gone
        for i, fld in enumerate(entity.fields):
            if fld.values is None:
                why = f"the field {entity.id}.{fld.address} gets no such probe now: {NO_VALUES}"
                gone = {probe_id("value_set", entity.id, fld.address): why}
                found[file.path, "fields", i, "evidence"] = gone
    return {
        place: {pid: why for pid, why in gone.items() if pid not in by_hand}
        for place, gone in found.items()
    }


def _rollups_gone(model: Model, entity: str, rel: Relationship) -> dict[str, str]:
    """The ID of each ``rollup`` probe the relationship cites a record of and no measure declares
    over it now, with the reason. A probe is known by the measures of the model whose ID gives it
    its own: there can be several, and one that declares the rollup is enough (D-087)."""
    cited = {model.evidence[ref].probe for ref in rel.evidence or [] if ref in model.evidence}
    if not any(probe and probe.startswith("rollup-") for probe in cited):
        return {}
    hierarchy = f"{entity}.{rel.key}"
    measures: dict[str, set[str]] = {}
    declared: set[str] = set()
    for file in model.files:
        for measure in (file.obj.measures or []) if isinstance(file.obj, Layer) else []:
            pid = probe_id("rollup", measure.id, entity, rel.key)
            if pid in cited:
                measures.setdefault(pid, set()).add(measure.id)
                if any(rollup.hierarchy == hierarchy for rollup in measure.rollups or []):
                    declared.add(pid)
    gone = {}
    for pid in measures.keys() - declared:
        names = sorted(measures[pid])
        one = f"the measure {names[0]} declares no rollup over {hierarchy}"
        several = f"none of the measures {', '.join(names)} declares a rollup over {hierarchy}"
        gone[pid] = one if len(names) == 1 else several
    return gone


def _without_equality(model: Model) -> set[str]:
    """The relationships ``fact probe generate`` skips because the join is not an equality
    between the two ends. It says so of no entity without a SQL dialect, and of nothing while
    a source names a dialect nobody knows."""
    dialects = set()
    for source in model.sources.values():
        try:
            dialect_for(source.engine, source.dialect)
        except UnknownDialect:
            return set()
        except AdapterError:
            continue
        dialects.add(source.id)
    return {
        f"{entity.id}.{rel.key}"
        for entity in model.entities.values()
        if entity.source in dialects
        for rel in entity.relationships
        if rel.status is None and not rel.is_target_set and isinstance(rel.join, str)
        if rel.targets[0] in model.entities
        if no_equality(rel.join, entity.id, rel.targets[0])
    }


def _made_before(model: Model, refs: list[str]) -> list[tuple[str, str, bool]]:
    """(record, probe, whether it names a fingerprint) of each cited record, not retracted,
    that does not stand as a result of its probe as it is now (``probes.results_of``), when no
    cited record of that probe does."""
    treat = bool(model.config and model.config.treat_synthetic_as_representative)
    standing: dict[str, set[str]] = {}
    current: set[str] = set()
    before: list[tuple[str, str, bool]] = []
    for ref in refs:
        record = model.evidence[ref]
        probe = model.probes.get(record.probe or "")
        if probe is None or record.status == "retracted":
            continue
        if probe.id not in standing:
            mine = (r for r in model.evidence.values() if r.probe == probe.id)
            standing[probe.id] = {r.id for r in results_of(probe, mine, treat)}
        if ref in standing[probe.id]:
            current.add(probe.id)
        else:
            before.append((ref, probe.id, record.probe_fingerprint is not None))
    return [item for item in before if item[1] not in current]


def _non_finite(ctx: GateContext, name: str, data: Any) -> Iterator[LoadIssue]:
    records = data.get("records") if isinstance(data, dict) else None
    for i, record in enumerate(records if isinstance(records, list) else []):
        measurement = record.get("measurement") if isinstance(record, dict) else None
        if not isinstance(measurement, dict):
            continue
        for key, value in measurement.items():
            if isinstance(value, float) and not math.isfinite(value):
                message = f"evidence {record.get('id')!r}: measurement {key} is {value}"
                loc: list[str | int] = ["records", i, "measurement", key]
                hint = HINTS["non_finite_measurement"]
                yield ctx.issue(STAGE, "non_finite_measurement", name, loc, message, hint)
