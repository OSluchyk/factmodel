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
list gives it (D-084). And it fails an entity whose source has a known SQL dialect and whose own
``evidence`` cites a record, not retracted, of its generated ``current_row_ties`` probe, when the
command writes no such probe for it (D-086): it states no rule, has no fields to group by, or its
rule gets none. For a rule that releases up to 0.9.0 measured and the command refuses now, only a
record that names the fingerprint of another query fails, and only while no record cited beside it
names the one of the rule as it is. The model says so, not the generated probe files, whichever
command wrote them last.
"""

import math
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from factmodel.adapters.base import AdapterError, UnknownDialect, dialect_for
from factmodel.core.status import effective_status
from factmodel.gate.runner import GateContext, on_one_line
from factmodel.model.loader import LoadIssue, Model
from factmodel.model.types import Entity, Probe
from factmodel.probes import (
    NO_EQUALITY,
    NoTies,
    is_generated,
    no_equality,
    no_ties,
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


# the IDs of probes a fact does not get, why, and for a rule that older releases measured the
# fingerprints they gave it (``probes.NoTies.older``)
Gone = tuple[frozenset[str], str, frozenset[str] | None]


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
            ids, why, older = no_probe.get((name, *location), (frozenset(), "", None))
            gone = [
                ref
                for ref in known
                if evidence[ref].status != "retracted" and evidence[ref].probe in ids
            ]
            if older is not None:
                prints = {ref: evidence[ref].probe_fingerprint for ref in gone}
                measured = any(value in older for value in prints.values())
                gone = [] if measured else [ref for ref in gone if prints[ref] is not None]
            for ref in gone:
                message = f"evidence {ref} was measured by probe {evidence[ref].probe}, and {why}"
                hint = HINTS["probe_gone"]
                issues.append(ctx.issue(STAGE, "probe_gone", name, location, message, hint))
            # the command writes no probe under these IDs, so an old file says nothing of them
            rest = [ref for ref in known if evidence[ref].probe not in ids]
            for ref, pid, named in _made_before(ctx.model, rest):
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


def _probes_gone(ctx: GateContext) -> dict[tuple[str | int, ...], Gone]:
    """The place (file, location) of the ``evidence`` list of each fact that gets no probe of a
    kind now, with the IDs ``fact probe generate`` gives its probes of that kind, less those of a
    probe written by hand, and the reason: a relationship whose join is not an equality between
    its two ends (D-076), a field that declares no ``values`` (D-084), and an entity of a
    source with a known SQL dialect that gets no ``current_row_ties`` probe (D-086). None while a
    file of the model does not load or repeats an ID: the command does nothing then (D-073)."""
    if ctx.result.left_out():
        return {}
    skipped = _without_equality(ctx.model)
    # from the files of the model alone: probes/ may be a link to a folder the gate does not read
    by_hand = {
        file.obj.id
        for file in ctx.model.files
        if isinstance(file.obj, Probe) and not is_generated(ctx.model.root / file.path)
    }
    gone: dict[tuple[str | int, ...], Gone] = {}
    for file in ctx.model.files:
        entity = file.obj
        if not isinstance(entity, Entity):
            continue
        ties = probe_id("current_row_ties", entity.id)
        if ties not in by_hand and _cites(ctx.model, entity, ties):
            none = _no_ties(ctx.model, entity)
            if none is not None:
                why = f"the entity {entity.id} gets no such probe now: {on_one_line(none.reason)}"
                gone[file.path, "evidence"] = frozenset({ties}), why, none.older
        for i, rel in enumerate(entity.relationships):
            if f"{entity.id}.{rel.key}" in skipped:
                ids = {probe_id(kind, entity.id, rel.key) for kind in ("join_match", "fan_out")}
                why = f"the relationship gets no such probe now: {NO_EQUALITY}"
                gone[file.path, "relationships", i, "evidence"] = (
                    frozenset(ids - by_hand),
                    why,
                    None,
                )
        for i, fld in enumerate(entity.fields):
            if fld.values is None:
                ids = {probe_id("value_set", entity.id, fld.address)}
                why = f"the field {entity.id}.{fld.address} gets no such probe now: {NO_VALUES}"
                gone[file.path, "fields", i, "evidence"] = frozenset(ids - by_hand), why, None
    return gone


def _cites(model: Model, entity: Entity, probe: str) -> bool:
    """Whether the entity itself cites a record, not retracted, of the probe."""
    cited = (model.evidence.get(ref) for ref in entity.evidence or [])
    return any(r is not None and r.probe == probe and r.status != "retracted" for r in cited)


def _no_ties(model: Model, entity: Entity) -> NoTies | None:
    """Why ``fact probe generate`` writes no ``current_row_ties`` probe for the entity; None when
    it writes one, for an entity whose own source has no SQL dialect or one nobody knows, and for a
    rule that cannot be read for another reason than its text."""
    source = model.sources.get(entity.source or "")
    if source is None:
        return None
    try:
        dialect = dialect_for(source.engine, source.dialect)
    except AdapterError:
        return None
    # a thread has a stack of its own: a rule nested so deep that a command just reads it is read
    # here too, and so is each query an older release could give a fingerprint
    with ThreadPoolExecutor(max_workers=1) as pool:
        judged = pool.submit(no_ties, entity, dialect, model.entities)
        try:
            return judged.result()
        except Exception:  # such as a rule nested deeper than Python goes
            return None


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
