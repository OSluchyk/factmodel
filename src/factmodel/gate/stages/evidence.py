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

Which text of the probe that is, its file says (D-085). When the file is a generated one with the
mark of the running generator, the record is compared with the probes ``fact probe generate`` would
write for the model as it is now, made in memory, and has to stand for each of them; the file may be
older than the fact. Every other record is compared with the probe file: of a generated file with
another mark or none, nothing says whether the fact or the generator changed. When the command would
write a probe with another fingerprint under the ID of a generated file that a record cited here,
not retracted, names, a ``not checked`` line names the file.

It also fails a relationship whose ``evidence`` cites a record, not retracted, of its own
generated ``join_match`` or ``fan_out`` probe, when ``fact probe generate`` skips its join as
not an equality between its two ends (D-076). And it fails a field that declares no ``values``
when its ``evidence`` cites a record, not retracted, of the generated ``value_set`` probe such a
list gives it (D-084). The model says so, not the generated probe files, whichever command wrote
them last.
"""

import logging
import math
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import PurePath
from typing import Any

from factmodel.adapters.base import AdapterError, UnknownDialect, dialect_for
from factmodel.core.status import effective_status
from factmodel.gate.runner import GateContext
from factmodel.model.loader import LoadIssue, Model
from factmodel.model.types import Entity, Probe
from factmodel.probes import (
    NO_EQUALITY,
    dialects,
    fingerprint,
    is_generated,
    no_equality,
    of_model,
    of_this_generator,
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
    now = _probes_now(ctx)
    paths = {file.obj.id: file.path for file in ctx.model.files if isinstance(file.obj, Probe)}
    named: set[str] = set()  # the generated files under whose ID there is a probe now
    against: dict[str, list[Probe]] = {}
    issues: list[LoadIssue] = []
    for name, doc in ctx.documents():
        for location, refs in _evidence_lists(doc.data, []):
            known = [ref for ref in refs if ref in evidence]
            if known and effective_status(known, evidence) == "retracted":
                message = f"every evidence record cited here is retracted: {', '.join(known)}"
                hint = HINTS["retracted_only"]
                issues.append(ctx.issue(STAGE, "retracted_only", name, location, message, hint))
            for ref in known:
                pid = evidence[ref].probe
                if evidence[ref].status == "retracted" or pid not in now or pid in named:
                    continue
                if pid not in paths or not is_generated(ctx.model.root / paths[pid]):
                    continue
                named.add(pid)
                if of_this_generator(ctx.model.probes[pid]):
                    against[pid] = now[pid]
                _say_the_file_differs(ctx, paths[pid], ctx.model.probes[pid], now[pid])
            ids, why = no_probe.get((name, *location), (frozenset(), ""))
            gone = [
                ref
                for ref in known
                if evidence[ref].status != "retracted" and evidence[ref].probe in ids
            ]
            for ref in gone:
                message = f"evidence {ref} was measured by probe {evidence[ref].probe}, and {why}"
                hint = HINTS["probe_gone"]
                issues.append(ctx.issue(STAGE, "probe_gone", name, location, message, hint))
            rest = [ref for ref in known if ref not in gone]
            for ref, pid, stamped in _made_before(ctx.model, rest, against):
                message = (
                    f"evidence {ref} was measured by probe {pid} before the probe changed"
                    if stamped
                    else f"evidence {ref} names no fingerprint and probe {pid} has results "
                    "that name one, so nothing says the probe as it is now made it"
                ) + ", and no record cited here was made by the probe as it is now"
                hint = HINTS["probe_changed"]
                issues.append(ctx.issue(STAGE, "probe_changed", name, location, message, hint))
        issues += list(_non_finite(ctx, name, doc.data))
    return issues


def _probes_now(ctx: GateContext) -> dict[str, list[Probe]]:
    """The probes ``fact probe generate`` would write for the model as it is now, by ID; two facts
    can give two under one ID. None while a file of the model does not load or repeats an ID
    (D-073), and none when they cannot be made, as when a source names a dialect nobody knows: a
    ``not checked`` line says so. What else is in ``probes/`` and is no file of the model is not
    looked at, though the command may end on it."""
    if ctx.result.left_out():
        return {}
    # the IDs the command keeps, which it takes from the file names in probes/; from the files of
    # the model alone, as in ``_probes_gone``, whichever of its folders probes/ is a link to
    root = ctx.model.root
    folder = os.path.realpath(root / "probes")
    by_hand = frozenset(
        PurePath(file.path).stem
        for file in ctx.model.files
        if file.path.endswith(".yaml")
        and os.path.realpath((root / file.path).parent) == folder
        and not is_generated(root / file.path)
    )
    now: dict[str, list[Probe]] = {}
    try:
        with _silent():
            docs, _ = of_model(ctx.model, dialects(ctx.model.sources), by_hand)
            for doc in docs:
                now.setdefault(doc["id"], []).append(Probe.model_validate(doc))
    except Exception as error:  # whatever it is, the gate judges by the files
        reason = " ".join(str(error).split()) or type(error).__name__
        what = "whether its files are the probes fact probe generate writes for the model now"
        why = f"they cannot be made: {reason}; the cited records were judged against the files"
        ctx.skip(STAGE, "probes/", what, why)
        return {}
    return now


@contextmanager
def _silent() -> Iterator[None]:
    """Without the warnings sqlglot logs of the SQL it writes: they are the command's to print."""
    log = logging.getLogger("sqlglot")
    before = log.disabled
    log.disabled = True
    try:
        yield
    finally:
        log.disabled = before


def _say_the_file_differs(ctx: GateContext, path: str, held: Probe, now: list[Probe]) -> None:
    """A ``not checked`` line for a generated file that is not each probe made under its ID."""
    if {fingerprint(probe) for probe in now} == {fingerprint(held)}:
        return
    command = "fact probe generate"
    if not of_this_generator(held):
        what = (
            f"it names another generator or none, and is not the probe {command} writes for the "
            "model now"
        )
        why = (
            "nothing says whether the fact or the generator changed, so the records of this probe "
            "were judged against the file"
        )
    elif len(now) == 1:
        what = f"it is not the probe {command} writes for the model now"
        why = (
            "the records of this probe were judged against the probe the command writes now; run "
            "the command before the probe is run again"
        )
    else:
        what = f"it is not each of the {len(now)} probes {command} writes under its ID now"
        why = (
            "the records of this probe were judged against each probe the command writes now; run "
            "the command before the probe is run again"
        )
    ctx.skip(STAGE, path, what, why)


def _probes_gone(ctx: GateContext) -> dict[tuple[str | int, ...], tuple[frozenset[str], str]]:
    """The place (file, location) of the ``evidence`` list of each fact that gets no probe of a
    kind now, with the IDs ``fact probe generate`` gives its probes of that kind, less those of a
    probe written by hand, and the reason: a relationship whose join is not an equality between
    its two ends (D-076), and a field that declares no ``values`` (D-084). None while a file of
    the model does not load or repeats an ID: the command does nothing then (D-073)."""
    if ctx.result.left_out():
        return {}
    skipped = _without_equality(ctx.model)
    # from the files of the model alone: probes/ may be a link to a folder the gate does not read
    by_hand = {
        file.obj.id
        for file in ctx.model.files
        if isinstance(file.obj, Probe) and not is_generated(ctx.model.root / file.path)
    }
    gone: dict[tuple[str | int, ...], tuple[frozenset[str], str]] = {}
    for file in ctx.model.files:
        entity = file.obj
        if not isinstance(entity, Entity):
            continue
        for i, rel in enumerate(entity.relationships):
            if f"{entity.id}.{rel.key}" in skipped:
                ids = {probe_id(kind, entity.id, rel.key) for kind in ("join_match", "fan_out")}
                why = f"the relationship gets no such probe now: {NO_EQUALITY}"
                gone[file.path, "relationships", i, "evidence"] = frozenset(ids - by_hand), why
        for i, fld in enumerate(entity.fields):
            if fld.values is None:
                ids = {probe_id("value_set", entity.id, fld.address)}
                why = f"the field {entity.id}.{fld.address} gets no such probe now: {NO_VALUES}"
                gone[file.path, "fields", i, "evidence"] = frozenset(ids - by_hand), why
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


def _made_before(
    model: Model, refs: list[str], against: Mapping[str, list[Probe]]
) -> list[tuple[str, str, bool]]:
    """(record, probe, whether it names a fingerprint) of each cited record, not retracted,
    that does not stand as a result of its probe as it is now (``probes.results_of``), when no
    cited record of that probe does. ``against`` holds the probes made in memory for the IDs that
    are judged by them; the record has to stand for each. Any other is judged by the file."""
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
            mine = [r for r in model.evidence.values() if r.probe == probe.id]
            standing[probe.id] = set.intersection(
                *(
                    {r.id for r in results_of(each, mine, treat)}
                    for each in against.get(probe.id, [probe])
                )
            )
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
