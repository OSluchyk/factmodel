"""Gate stage `evidence`: an authored fact has no live evidence.

The schema makes every fact list evidence IDs unless it is explicitly unresolved. This stage
fails a fact whose evidence resolves only to retracted records: it cites evidence, but none
of it still stands. It also fails a record whose measurement holds NaN or an infinity: the
schema says a measurement value is a number, and neither is a JSON number.

It also fails a fact that cites a probe record that does not stand as a result of its probe as
the probe is now (D-033), when the fact cites no record of that probe that does: a record that
names another fingerprint than the probe's, the result of another query, or a record without a
fingerprint of a probe that has a result that names one. A record without a fingerprint of a
probe that has no fingerprinted result is not judged here; ``fact status`` counts it.
"""

import math
from collections.abc import Iterator
from typing import Any

from factmodel.core.status import effective_status
from factmodel.gate.runner import GateContext
from factmodel.model.loader import LoadIssue, Model
from factmodel.probes import results_of

STAGE = "evidence"
HINT = "cite the evidence that superseded the retracted record, or mark the fact unresolved"
HINTS = {
    "retracted_only": HINT,
    "probe_changed": (
        "run the probe again and take its result in with fact probe intake, or remove the "
        "citation; the record itself stays"
    ),
    "non_finite_measurement": (
        "run the probe again and take its result in with fact probe intake; a count is never "
        "NaN or infinite"
    ),
}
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
    issues: list[LoadIssue] = []
    for name, doc in ctx.documents():
        for location, refs in _evidence_lists(doc.data, []):
            known = [ref for ref in refs if ref in evidence]
            if known and effective_status(known, evidence) == "retracted":
                message = f"every evidence record cited here is retracted: {', '.join(known)}"
                hint = HINTS["retracted_only"]
                issues.append(ctx.issue(STAGE, "retracted_only", name, location, message, hint))
            for ref, probe_id, named in _made_before(ctx.model, known):
                message = (
                    f"evidence {ref} was measured by probe {probe_id} before the probe changed"
                    if named
                    else f"evidence {ref} names no fingerprint and probe {probe_id} has results "
                    "that name one, so nothing says the probe as it is now made it"
                ) + ", and no record cited here was made by the probe as it is now"
                hint = HINTS["probe_changed"]
                issues.append(ctx.issue(STAGE, "probe_changed", name, location, message, hint))
        issues += list(_non_finite(ctx, name, doc.data))
    return issues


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
