"""Gate stage `registers`: register IDs reused or missing, an ID named in the text of a model
file that is no entry, or an entry closed without usable evidence. Hazards are permanent
semantics and are never counted as issues here."""

import re
from collections.abc import Iterator
from pathlib import Path

from factmodel.core.status import effective_status, usable
from factmodel.gate.runner import GateContext
from factmodel.model.loader import REGISTER_KINDS, LoadIssue, Model
from factmodel.model.types import Escalation, Finding

STAGE = "registers"
REGISTER_ID = re.compile(r"^(?P<prefix>[FEHD])-(?P<number>[0-9]{4})$")
# a register ID named in text: four digits, not part of a longer word or number (a decision of
# the framework, D-021, has three digits and is not taken)
MENTION = re.compile(r"(?<![A-Za-z0-9_-])[FEHD]-[0-9]{4}(?![A-Za-z0-9_])")
# the text read for named IDs: YAML and Markdown, in the folders the gate reads and in corpus
# folders; not drafts, generated or snapshot files, nor a built release
TEXT_SUFFIXES = frozenset({".yaml", ".yml", ".md"})
NOT_READ = frozenset({"drafts", "generated", "snapshots", "node_modules"})
REGISTERS = {"F": "findings", "E": "escalations", "H": "hazards", "D": "decisions"}


def register_ids(model: Model) -> dict[str, str]:
    """Each register ID of the model and the file that holds it."""
    found: dict[str, str] = {}
    for f in model.files:
        if f.kind not in REGISTER_KINDS or not isinstance(f.document.data, dict):
            continue
        value = str(f.document.data.get("id"))
        if REGISTER_ID.match(value):
            found.setdefault(value, f.path)
    return found


def text_files(root: Path) -> Iterator[tuple[str, Path]]:
    """The YAML and Markdown files whose text is read for register IDs, sorted."""
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        if path.suffix not in TEXT_SUFFIXES or not path.is_file():
            continue
        parts = path.relative_to(root).parts[:-1]
        if any(part.startswith(".") or part in NOT_READ for part in parts):
            continue
        if parts[:2] == ("release", "out"):
            continue
        yield path.relative_to(root).as_posix(), path


def _named(ctx: GateContext, known: set[str]) -> list[LoadIssue]:
    """An ID named in the text of a model file that is no entry of its register. An ID below
    the highest of its register (``missing_register_id``) and a name the references stage
    already reports at that line are not reported twice; a file the yaml stage cannot read is
    not read here."""
    said = {(i.file, i.line) for i in ctx.result.issues if i.stage == "references"}
    broken = {i.file for i in ctx.result.issues if i.stage == "yaml"}
    issues = []
    for name, path in text_files(ctx.root):
        if name in broken:
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError) as error:
            # the yaml stage says it of a model file; other text is not read
            opened = isinstance(error, UnicodeDecodeError)
            why = "the file is not UTF-8 text" if opened else "the file cannot be opened"
            ctx.skip(STAGE, name, "that every register ID named in the file is an entry", why)
            continue
        for number, line in enumerate(lines, start=1):
            for match in MENTION.finditer(line):
                found = match.group()
                if found in known or (name, number) in said:
                    continue
                register = REGISTERS[found[0]]
                message = f"{found} is named here but is no entry of the {register} register"
                hint = (
                    f"restore {found} if it was deleted (IDs are never deleted), or correct the ID"
                )
                column = match.start() + 1
                issue = LoadIssue(STAGE, "unknown_register_id", name, number, column, message, hint)
                issues.append(issue)
    return issues


def run(ctx: GateContext) -> list[LoadIssue]:
    model = ctx.model
    issues = ctx.result.stage(STAGE)
    by_prefix: dict[str, dict[int, str]] = {}
    for f in model.files:
        if f.kind not in REGISTER_KINDS or not isinstance(f.document.data, dict):
            continue
        match = REGISTER_ID.match(str(f.document.data.get("id")))
        if match:
            by_prefix.setdefault(match["prefix"], {}).setdefault(int(match["number"]), f.path)
    gaps: set[str] = set()
    for prefix, numbers in sorted(by_prefix.items()):
        for missing in sorted(set(range(1, max(numbers) + 1)) - numbers.keys()):
            after = numbers[min(n for n in numbers if n > missing)]
            gaps.add(f"{prefix}-{missing:04d}")
            message = f"register ID {prefix}-{missing:04d} is missing; IDs are never deleted"
            hint = f"restore {prefix}-{missing:04d}, or close it instead of deleting it"
            issues.append(ctx.issue(STAGE, "missing_register_id", after, ["id"], message, hint))
    issues += _named(ctx, set(register_ids(model)) | gaps)
    files = {f.obj.id: f.path for f in model.files if isinstance(f.obj, Escalation | Finding)}
    for escalation in model.escalations.values():
        if escalation.status == "answered" and escalation.answer is not None:
            status = effective_status(escalation.answer.evidence, model.evidence)
            if not usable(status):
                message = f"escalation {escalation.id} is answered, but its evidence is {status}"
                hint = "cite confirmed or inferred evidence for the answer, or reopen it"
                location: list[str | int] = ["answer", "evidence"]
                issues.append(
                    ctx.issue(STAGE, "weak_answer", files[escalation.id], location, message, hint)
                )
    for finding in model.findings.values():
        if finding.status == "resolved" and finding.evidence:
            status = effective_status(finding.evidence, model.evidence)
            if not usable(status):
                message = f"finding {finding.id} is resolved, but its evidence is {status}"
                hint = "cite confirmed or inferred evidence for the resolution, or reopen it"
                issues.append(
                    ctx.issue(
                        STAGE, "weak_resolution", files[finding.id], ["evidence"], message, hint
                    )
                )
    return issues
