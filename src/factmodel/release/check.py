"""The reduced gate for a release folder (``fact check --release``).

A release is read, not computed from: yaml, schema, references and privacy run as in the full
gate, plus a ``release`` stage: VERSION and RELEASE_NOTES.md are present, no derived key leaked
into a released file, and, against the previous release, the notes keep every section of it
byte for byte and every register ID it holds is still held.

The previous release is a folder ``fact release`` wrote, and another one than the release
under check: a path that is no folder, a folder without VERSION, and the folder of the release
itself are refused before any stage runs, since a comparison with nothing, or of a release
with itself, finds nothing. What the comparison of the register IDs could not read is said as
``not checked``: a file of the previous release that gives no register ID, an entry of its
``registers/`` folder that is not read, and a previous release that gives no register ID at
all.

A derived file of the release is compared with what the installed framework derives only when
that framework wrote the release (D-046): a release names the framework and the schemas that
wrote it in VERSION, and what another version derives is another text. The comparison that is
not made is said as ``not checked``, with both versions.

With a previous release the report also lists what changed for a consumer between the two
(``factmodel.release.changes``). The list is printed before the verdict and changes none.
"""

import re
from pathlib import Path

from factmodel import __version__
from factmodel.core.derived import LAYER_JOINS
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
from factmodel.model.loader import REGISTER_KINDS, LoadIssue, LoadResult, discover
from factmodel.model.types import Layer
from factmodel.release import changes
from factmodel.release.build import NOTES, VERSION_FILE
from factmodel.schemas.build import SCHEMA_VERSION

STAGE = "release"
RELEASE_STAGES = ("yaml", "schema", "references", "privacy")
VERSION_KEYS = ("release", "source_commit", "schema_version", "framework_version")
REGISTERS = "registers"
# the form of a version in VERSION; a value of another form names no version
A_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
# at most LINES lines name a file of the previous release; one more line counts the rest
LINES = 20
# files an operating system writes into a folder that is opened; they hold no entry. So does
# no file whose name starts with a dot and is not YAML (.gitkeep, .gitignore, .DS_Store).
SYSTEM_FILES = frozenset({"Thumbs.db", "desktop.ini"})
# a file that says at its top level that it is a register entry
SAYS_ENTRY = re.compile(
    r"^kind:[ \t]*[\"']?(?:" + "|".join(sorted(REGISTER_KINDS)) + r")[\"']?[ \t]*(?:#.*)?$",
    re.MULTILINE,
)


def _issue(file: str, code: str, message: str, hint: str) -> LoadIssue:
    return LoadIssue("release", code, file, 1, 1, message, hint)


def _same_folder(one: Path, other: Path) -> bool:
    try:
        return one.samefile(other)
    except OSError:
        return False


def refusal(previous: Path, root: Path | None = None) -> str | None:
    """Why the path given with --previous is no release to compare ``root`` with, in one
    line."""
    if not previous.exists():
        return f"--previous {previous}: there is no such folder"
    if not previous.is_dir():
        return f"--previous {previous}: it is a file, not a folder"
    if not (previous / VERSION_FILE).is_file():
        return (
            f"--previous {previous}: the folder is no release, it has no {VERSION_FILE} "
            "(give the folder fact release wrote)"
        )
    if root is not None and _same_folder(previous, root):
        return (
            f"--previous {previous}: it is the folder of the release under check; "
            "a release is not compared with itself"
        )
    return None


def _version_values(root: Path) -> dict[str, str]:
    try:
        lines = (root / VERSION_FILE).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return {}
    pairs = (line.partition(":") for line in lines)
    return {key.strip(): value.strip() for key, _, value in pairs}


def written_by(root: Path) -> tuple[str, str] | None:
    """The framework version and the schema version that wrote the release, when VERSION
    names both as versions and one of them is not the installed one (D-046). None for a
    release the installed framework wrote, and for a VERSION that does not say."""
    values = _version_values(root)
    framework = values.get("framework_version", "")
    schemas = values.get("schema_version", "")
    if not (A_VERSION.fullmatch(framework) and A_VERSION.fullmatch(schemas)):
        return None
    if (framework, schemas) == (__version__, SCHEMA_VERSION):
        return None
    return framework, schemas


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
    if written_by(root) is not None:
        # what another version derives is another text: the files are not compared (D-046)
        leaked = [i for i in leaked if i.code != "derived_file"]
    issues += [
        LoadIssue("release", "derived_leak", i.file, i.line, i.column, i.message, i.hint)
        for i in leaked
    ]
    return issues


IDS = "that every register ID of the previous release is still held"


def _gives_id(data: object) -> bool:
    return isinstance(data, dict) and bool(registers.REGISTER_ID.match(str(data.get("id"))))


def _without_id(before: LoadResult) -> dict[str, str]:
    """The files of the previous release that may hold a register entry and give no ID, so
    the comparison cannot say the entry is still held: a file that is not YAML that reads, an
    entry whose ``id`` is no register ID, and a file under ``registers/`` that is no entry.
    A second file that holds an ID another file holds gets no line: its ID is compared."""
    notes = {
        issue.file: "this file of the previous release is not YAML that reads"
        for issue in before.issues
        if issue.stage == "yaml"
    }
    for f in before.model.files:
        if f.path in notes:
            continue
        if f.kind in REGISTER_KINDS:
            if not _gives_id(f.document.data):
                notes[f.path] = "the id of this file of the previous release is no register ID"
        elif f.path.startswith(f"{REGISTERS}/"):
            notes[f.path] = "this file of the previous release is no register entry"
    return notes


def _says_entry(path: Path) -> bool:
    try:
        return bool(SAYS_ENTRY.search(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError):
        return False


def _not_read(previous: Path) -> dict[str, str]:
    """What the previous release holds that is not read, so an entry in it is compared with
    nothing: under ``registers/`` every entry of the folder the loader does not take (a
    folder or a link to nothing named as a YAML file, a link to a folder, a file of another
    suffix, a file in a folder that is skipped), and anywhere else a YAML file in a skipped
    folder that says it is a register entry."""
    read = set(discover(previous))
    notes: dict[str, str] = {}
    for path in sorted(previous.rglob("*"), key=lambda p: p.relative_to(previous).as_posix()):
        if path in read:
            continue
        rel = path.relative_to(previous)
        name = rel.as_posix()
        yaml = path.suffix in (".yaml", ".yml")
        inside = rel.parts[0] == REGISTERS and len(rel.parts) > 1
        if path.is_symlink() and not path.exists():
            if inside:
                notes[name] = "this entry of the previous release is a link to nothing"
        elif path.is_dir():
            if inside and yaml:
                notes[name] = "this entry of the previous release is a folder, not a file"
            elif inside and path.is_symlink() and not any(path in r.parents for r in read):
                notes[name] = (
                    "this entry of the previous release is a link to a folder: "
                    "its files are not read"
                )
        elif not path.is_file():
            if inside:
                notes[name] = "this entry of the previous release is no file"
        elif not yaml:
            if inside and not (path.name.startswith(".") or path.name in SYSTEM_FILES):
                notes[name] = (
                    "this file of the previous release is not read: "
                    "its name does not end in .yaml or .yml"
                )
        elif inside:
            notes[name] = "this file of the previous release is in a folder that is not read"
        elif _says_entry(path):
            notes[name] = (
                "this file of the previous release says it is a register entry "
                "and is in a folder that is not read"
            )
    return notes


def _registers(previous: Path) -> list[NotChecked]:
    """The lines for the comparison of the register IDs: one when the previous release gives
    no ID at all, one for each file that gives none or is not read, ``LINES`` at most, and one
    that counts the files not named."""
    before = GateContext(previous).result
    said = []
    if not registers.register_ids(before.model):
        why = "the previous release gives no register ID"
        said.append(NotChecked(STAGE, REGISTERS, IDS, why))
    files = sorted({**_not_read(previous), **_without_id(before)}.items())
    said += [NotChecked(STAGE, file, IDS, why) for file, why in files[:LINES]]
    if len(files) > LINES:
        more = len(files) - LINES
        why = f"{more} more file(s) of the previous release give no register ID or are not read"
        said.append(NotChecked(STAGE, REGISTERS, IDS, why))
    return said


def not_checked(previous: Path | None = None) -> list[NotChecked]:
    """The comparisons with the previous release that are not made, and why."""
    notes = "that RELEASE_NOTES.md keeps every section of the previous release"
    if previous is None:
        why = "no previous release was given with --previous"
        return [NotChecked(STAGE, NOTES, notes, why), NotChecked(STAGE, REGISTERS, IDS, why)]
    said = []
    if not (previous / NOTES).is_file():
        said.append(NotChecked(STAGE, NOTES, notes, "the previous release has no RELEASE_NOTES.md"))
    return said + _registers(previous)


DERIVED = "that the file is what fact project derives"


def derived_not_compared(root: Path) -> list[NotChecked]:
    """One line for each derived file of a release that another version wrote (D-046)."""
    other = written_by(root)
    if other is None:
        return []
    why = (
        f"the release was written by framework {other[0]} with schemas {other[1]}, "
        f"the installed framework is {__version__} with schemas {SCHEMA_VERSION}; "
        "check the file with the version that wrote it"
    )
    files = sorted(
        (Path(f.path).parent / LAYER_JOINS).as_posix()
        for f in GateContext(root).model.files
        if isinstance(f.obj, Layer)
    )
    return [NotChecked(STAGE, file, DERIVED, why) for file in files]


def check(root: Path, previous: Path | None = None) -> GateReport:
    """The report of the reduced gate. A ``previous`` that is no release, or is the release
    itself, raises ValueError before any stage runs."""
    refused = refusal(previous, root) if previous is not None else None
    if refused is not None:
        raise ValueError(refused)
    report = run_gate(root, stages=RELEASE_STAGES)
    issues = tuple(release_issues(root, previous))
    skipped = (*not_checked(previous), *derived_not_compared(root))
    stage = StageResult(STAGE, FAIL if issues else PASS, issues, skipped)
    # what changed for a consumer is listed and never judged: it is no part of a stage
    listed = tuple(changes.lines(root, previous)) if previous is not None else ()
    return GateReport((*report.stages, stage), report.warnings, listed)
