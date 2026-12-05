"""Gate stage `evidence`: an authored fact has no live evidence.

The schema makes every fact list evidence IDs unless it is explicitly unresolved. This stage
fails a fact whose evidence resolves only to retracted records: it cites evidence, but none
of it still stands. It also fails a record whose measurement holds NaN or an infinity: the
schema says a measurement value is a number, and neither is a JSON number.
"""

import math
from collections.abc import Iterator
from typing import Any

from factmodel.core.status import effective_status
from factmodel.gate.runner import GateContext
from factmodel.model.loader import LoadIssue

STAGE = "evidence"
HINT = "cite the evidence that superseded the retracted record, or mark the fact unresolved"
HINTS = {
    "retracted_only": HINT,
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
        issues += list(_non_finite(ctx, name, doc.data))
    return issues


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
