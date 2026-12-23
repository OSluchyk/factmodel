"""The reduced gate for a release folder (``fact check --release``).

A release is read, not computed from: yaml, schema, references and privacy run as in the full
gate, plus a ``release`` stage: VERSION and RELEASE_NOTES.md are present, no derived key leaked
into a released file, and, against the previous release, the notes keep every section of it
byte for byte and every register ID it holds is still held.

The previous release is a folder ``fact release`` wrote: a path that is no folder, or a folder
without VERSION, is refused before any stage runs, since a comparison with nothing finds
nothing. A file of the previous release that gives no register ID is said as ``not checked``.
"""

from pathlib import Path

from factmodel.gate.runner import (
    FAIL,
    PASS,
    GateContext,
    GateReport,
    NotChecked,
    StageResult,
    run_gate,
)
from factmodel.gate.stages import derived_not_authored, registers
from factmodel.model.loader import REGISTER_KINDS, LoadIssue, LoadResult
from factmodel.release.build import NOTES, VERSION_FILE

STAGE = "release"
RELEASE_STAGES = ("yaml", "schema", "references", "privacy")
VERSION_KEYS = ("release", "source_commit", "schema_version", "framework_version")


def _issue(file: str, code: str, message: str, hint: str) -> LoadIssue:
    return LoadIssue("release", code, file, 1, 1, message, hint)


def refusal(previous: Path) -> str | None:
    """Why the path given with --previous is no release to compare with, in one line."""
    if not previous.exists():
        return f"--previous {previous}: there is no such folder"
    if not previous.is_dir():
        return f"--previous {previous}: it is a file, not a folder"
    if not (previous / VERSION_FILE).is_file():
        return (
            f"--previous {previous}: the folder is no release, it has no {VERSION_FILE} "
            "(give the folder fact release wrote)"
        )
    return None


def release_issues(root: Path, previous: Path | None = None) -> list[LoadIssue]:
    issues: list[LoadIssue] = []
    version = root / VERSION_FILE
    if not version.is_file():
        issues.append(
            _issue(VERSION_FILE, "missing", "VERSION is missing", "rebuild with fact release")
        )
    else:
        keys = {line.partition(":")[0] for line in version.read_text(encoding="utf-8").splitlines()}
        for key in VERSION_KEYS:
            if key not in keys:
                message = f"VERSION has no {key}"
                issues.append(
                    _issue(VERSION_FILE, "version_key", message, "rebuild with fact release")
                )
    notes = root / NOTES
    if not notes.is_file():
        issues.append(
            _issue(NOTES, "missing", "RELEASE_NOTES.md is missing", "rebuild with fact release")
        )
    elif previous is not None:
        before = previous / NOTES
        if before.is_file() and not notes.read_text(encoding="utf-8").startswith(
            before.read_text(encoding="utf-8").rstrip("\n")
        ):
            message = "an earlier section of RELEASE_NOTES.md changed"
            hint = "release notes are append-only; restore the earlier sections"
            issues.append(_issue(NOTES, "notes_edited", message, hint))
    if previous is not None:
        now = registers.register_ids(GateContext(root).model)
        for lost, file in sorted(registers.register_ids(GateContext(previous).model).items()):
            if lost not in now:
                message = f"register ID {lost} of the previous release ({file}) is missing"
                hint = f"restore {lost}: IDs are never deleted; close the entry instead"
                issues.append(_issue(file, "lost_register_id", message, hint))
    leaked = derived_not_authored.run(GateContext(root)) or []
    issues += [
        LoadIssue("release", "derived_leak", i.file, i.line, i.column, i.message, i.hint)
        for i in leaked
    ]
    return issues


IDS = "that every register ID of the previous release is still held"


def _without_id(before: LoadResult) -> list[NotChecked]:
    """The files of the previous release that may hold a register entry and give no ID, so
    the comparison cannot say the entry is still held: a file that is not YAML that reads, an
    entry whose ``id`` is no register ID, and a file under ``registers/`` that is no entry."""
    notes = {
        issue.file: "this file of the previous release is not YAML that reads"
        for issue in before.issues
        if issue.stage == "yaml"
    }
    held = set(registers.register_ids(before.model).values())
    for f in before.model.files:
        if f.path in held or f.path in notes:
            continue
        if f.kind in REGISTER_KINDS:
            notes[f.path] = "the id of this file of the previous release is no register ID"
        elif f.path.startswith("registers/"):
            notes[f.path] = "this file of the previous release is no register entry"
    return [NotChecked(STAGE, file, IDS, why) for file, why in sorted(notes.items())]


def not_checked(previous: Path | None = None) -> list[NotChecked]:
    """The comparisons with the previous release that are not made, and why."""
    notes = "that RELEASE_NOTES.md keeps every section of the previous release"
    if previous is None:
        why = "no previous release was given with --previous"
        return [NotChecked(STAGE, NOTES, notes, why), NotChecked(STAGE, "registers", IDS, why)]
    said = []
    if not (previous / NOTES).is_file():
        said.append(NotChecked(STAGE, NOTES, notes, "the previous release has no RELEASE_NOTES.md"))
    return said + _without_id(GateContext(previous).result)


def check(root: Path, previous: Path | None = None) -> GateReport:
    """The report of the reduced gate. A ``previous`` that is no release raises ValueError
    before any stage runs."""
    refused = refusal(previous) if previous is not None else None
    if refused is not None:
        raise ValueError(refused)
    report = run_gate(root, stages=RELEASE_STAGES)
    issues = tuple(release_issues(root, previous))
    skipped = tuple(not_checked(previous))
    stage = StageResult(STAGE, FAIL if issues else PASS, issues, skipped)
    return GateReport((*report.stages, stage), report.warnings)
