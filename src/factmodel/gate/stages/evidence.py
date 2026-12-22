"""Gate stage `evidence`: an authored fact has no live evidence.

The schema makes every fact list evidence IDs unless it is explicitly unresolved. This stage
fails a fact whose evidence resolves only to retracted records: it cites evidence, but none
of it still stands. It also fails a record whose measurement holds NaN or an infinity: the
schema says a measurement value is a number, and neither is a JSON number.

It also fails a fact that cites a probe record made before the probe changed (D-033): the
record names a fingerprint, the probe of the model has another now, and the fact cites no
record of that probe made by the probe as it is. Such a record is the result of another query.
A record without a fingerprint is not judged here; ``fact status`` counts it.
"""

import math
from collections.abc import Iterator
from typing import Any

from factmodel.core.status import effective_status
from factmodel.gate.runner import GateContext
from factmodel.model.loader import LoadIssue, Model
from factmodel.probes import made_by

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
            for ref, probe_id in _made_before(ctx.model, known):
                message = (
                    f"evidence {ref} was measured by probe {probe_id} before the probe "
                    "changed, and no record cited here was made by the probe as it is now"
                )
                hint = HINTS["probe_changed"]
                issues.append(ctx.issue(STAGE, "probe_changed", name, location, message, hint))
        issues += list(_non_finite(ctx, name, doc.data))
    return issues


def _made_before(model: Model, refs: list[str]) -> list[tuple[str, str]]:
    """(record, probe) of each cited record, not retracted, that names a fingerprint other
    than its probe's, when no cited record of that probe names the probe's fingerprint."""
    current: set[str] = set()
    before: list[tuple[str, str]] = []
    for ref in refs:
        record = model.evidence[ref]
        probe = model.probes.get(record.probe or "")
        if probe is None or record.probe_fingerprint is None or record.status == "retracted":
            continue
        if made_by(probe, record):
            current.add(probe.id)
        else:
            before.append((ref, probe.id))
    return [(ref, probe_id) for ref, probe_id in before if probe_id not in current]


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
