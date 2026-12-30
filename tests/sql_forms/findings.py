"""What a reference that is read against a model must get, and what factmodel says of it.

A case of the kind ``reference`` holds one finding, and what each place says follows from it:
the trace, the outcome of the item in ``fact equivalence run`` and in its script, the lines of
``fact status``, and what the gate says of an accepted run that counts the item as passed.
``asks`` gives what a place says for a finding, ``of_trace``, ``of_status`` and ``of_gate`` what
factmodel says there, both as lines, so that the two are compared as they stand."""

from collections.abc import Iterable
from dataclasses import dataclass

from factmodel.equivalence.trace import Trace
from factmodel.gate.runner import SKIP, GateReport

NONE, NO_RULE, UNVERIFIED, REPEATS = "none", "without the rule", "unverified", "repeats rows"
KINDS = (NONE, NO_RULE, UNVERIFIED, REPEATS)

TRACE, STATUS, CHECK = "trace", "status", "check"
PLACES = (TRACE, STATUS, CHECK)

Lines = tuple[str, ...]


@dataclass(frozen=True)
class Finding:
    """A kind, and the text that factmodel gives; ``none`` has no text."""

    kind: str
    text: str = ""


# --- what a finding asks -----------------------------------------------------------------------

# the fields that name a fault of a reference, or say that the trace cannot tell
FIELDS = (
    "repeated",
    "dropped",
    "unpicked",
    "unverified",
    "no_role",
    "no_rule",
    "rule_unverified",
    "entity_no_rule",
    "entity_rule_unverified",
)
_FIELD = {
    NO_RULE: "entity_no_rule",
    UNVERIFIED: "entity_rule_unverified",
    REPEATS: "repeated",
}
_ERROR = {
    NO_RULE: "the reference misses the rule that picks its rows",
    REPEATS: "the reference repeats rows",
}
_CODE = {NO_RULE: "missing_current_rule", REPEATS: "repeated_reference"}
_NOT_CHECKED = "a not checked line of D-075 names the item"


def outcome(finding: Finding) -> str:
    """The outcome of the item, with its detail when it is no pass. The consumer gives the same
    statement, so only the finding can stop it."""
    error = _ERROR.get(finding.kind)
    return f"error: {error}: {finding.text}" if error else "pass"


def asks(finding: Finding, place: str, item: str) -> Lines:
    """What the place says of the item for this finding; no line when it says nothing."""
    kind, text = finding.kind, finding.text
    if place == TRACE:
        return (f"{_FIELD[kind]}: {text}",) if kind in _FIELD else ()
    if place == STATUS:
        return (f"{kind}: {item}: {text}",) if kind in (NO_RULE, UNVERIFIED) else ()
    assert place == CHECK, place
    if kind == UNVERIFIED:
        return (_NOT_CHECKED,)
    if kind not in _CODE:
        return ()
    why = _ERROR[kind].replace("the reference", "its reference")
    return (f"{_CODE[kind]}: the accepted run counts '{item}' as passed, and {why}: {text}",)


# --- what factmodel says -----------------------------------------------------------------------


def of_trace(traced: Trace) -> Lines:
    return tuple(f"{field}: {text}" for field in FIELDS for text in getattr(traced, field))


BY_RULE = "layers that read an entity by its current-row rule"
IN_A_ROLE = "layers that read an entity in a role"


def of_status(lines: Iterable[str], layer: str, item: str) -> Lines:
    """The lines of ``fact status`` that name the item: ``<kind>: <item>: <text>``. One that does
    not stand under the line of the layer, in the block of the current-row rule, is given with the
    place where it stands. The block of the roles is not read."""
    block = under = ""
    found = []
    for line in lines:
        depth = len(line) - len(line.lstrip(" "))
        if depth == 0:
            block, under = line.partition(":")[0], ""
        elif depth == 2:
            under = line.strip()
        # a text can start with the name of an entity, so only the second part is the item
        parts = line.split(": ", 2)
        if len(parts) < 3 or parts[1] != item or block == IN_A_ROLE:
            continue
        here = block == BY_RULE and under.startswith(f"{layer} (") and depth > 2
        found.append(line.strip() if here else f"{line.strip()} [in {block!r}, {under!r}]")
    return tuple(found)


def _listed(line: str) -> list[str]:
    """The items that a ``not checked`` line lists in its brackets."""
    return line.partition("(")[2].partition(")")[0].split(", ")


# with one of these the gate stops before it reads the references of the accepted run
_UNREAD = {"not_accepted", "no_fingerprint", "stale_accepted", "inconsistent_accepted"}


def not_read(report: GateReport, layer: str) -> list[str]:
    """Why the gate read no reference of the accepted run of the layer; nothing when it did."""
    (layers,) = [stage for stage in report.stages if stage.name == "layers"]
    skipped = ["the stage of the layers did not run"] if layers.verdict == SKIP else []
    own = [issue for issue in layers.issues if issue.file == f"semantic/{layer}/layer.yaml"]
    return skipped + [str(issue) for issue in own if issue.code in _UNREAD]


def of_gate(report: GateReport, item: str) -> Lines:
    """The findings of the two codes, and the ``not checked`` lines, that name the item."""
    found = [
        f"{issue.code}: {issue.message}"
        for stage in report.stages
        for issue in stage.issues
        if issue.code in _CODE.values() and f"'{item}'" in issue.message
    ]
    for line in (note.what for note in report.not_checked):
        if item in _listed(line):
            found.append(_NOT_CHECKED if line.endswith("(D-075)") else f"not checked: {line}")
    return tuple(found)
