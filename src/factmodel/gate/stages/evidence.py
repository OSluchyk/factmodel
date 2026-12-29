"""Gate stage `evidence`: an authored fact has no live evidence.

The schema makes every fact list evidence IDs unless it is explicitly unresolved. This stage
fails a fact whose evidence resolves only to retracted records: it cites evidence, but none
of it still stands. It also fails a record whose measurement holds NaN or an infinity: the
schema says a measurement value is a number, and neither is a JSON number.

It also fails a fact that cites a probe record that is no result of the fact as it is now
(D-033, D-076). A generated probe file is read only where the model does not say what the probe
is now, and to tell a changed fact from a changed generator. ``probe_changed``: the record names
another query than the probe the model gets now, or no fingerprint where the probe has a result
that names one, and the fact cites no record of that probe that stands. ``probe_gone``: the
record is of a kind that measures the text of the fact, and the fact gets no such probe now.
A citation that nothing stops, though the model does not say whether it still holds, is listed
by ``fact status``.
"""

import math
from collections.abc import Iterator
from typing import Any

from factmodel.core.status import effective_status
from factmodel.gate.runner import GateContext
from factmodel.model.loader import LoadIssue
from factmodel.probes.cited import Citations, Outdated, evidence_lists, place

STAGE = "evidence"
HINT = "cite the evidence that superseded the retracted record, or mark the fact unresolved"
HINTS = {
    "retracted_only": HINT,
    "probe_changed": (
        "run the probe again and take its result in with fact probe intake, or remove the "
        "citation; the record itself stays; fact probe generate writes the probe of a fact that "
        "changed"
    ),
    "probe_gone": (
        "remove the citation, the record itself stays; or write the fact in a form that gets a "
        "probe, and measure it"
    ),
    "non_finite_measurement": (
        "run the probe again and take its result in with fact probe intake; a count is never "
        "NaN or infinite"
    ),
}


def run(ctx: GateContext) -> list[LoadIssue]:
    evidence = ctx.model.evidence
    citations = Citations(ctx.result)
    issues: list[LoadIssue] = []
    for name, doc in ctx.documents():
        for location, refs in evidence_lists(doc.data, []):
            known = [ref for ref in refs if ref in evidence]
            if known and effective_status(known, evidence) == "retracted":
                message = f"every evidence record cited here is retracted: {', '.join(known)}"
                hint = HINTS["retracted_only"]
                issues.append(ctx.issue(STAGE, "retracted_only", name, location, message, hint))
            for item in citations.outdated(known, place(doc.data, location)):
                message = _message(item)
                if item.gone is None:
                    hint = HINTS["probe_changed"]
                    issue = ctx.issue(STAGE, "probe_changed", name, location, message, hint)
                else:
                    hint = HINTS["probe_gone"]
                    issue = ctx.issue(STAGE, "probe_gone", name, location, message, hint)
                issues.append(issue)
        issues += list(_non_finite(ctx, name, doc.data))
    return issues


def _message(item: Outdated) -> str:
    if item.gone is not None:
        return (
            f"evidence {item.record} was measured by probe {item.probe}, and the fact gets no "
            f"such probe now: {item.gone}"
        )
    return (
        f"evidence {item.record} was measured by probe {item.probe} before the probe changed"
        if item.named
        else f"evidence {item.record} names no fingerprint and probe {item.probe} has results "
        "that name one, so nothing says the probe as it is now made it"
    ) + ", and no record cited here was made by the probe as it is now"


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
