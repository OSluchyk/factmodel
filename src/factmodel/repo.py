"""Create a model repository and register sources (``fact init``, ``fact source add``)."""

import datetime
import io
import os
import re
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.representer import SafeRepresenter

from factmodel import __version__
from factmodel.core import derived
from factmodel.core.drafts import EntityDraft
from factmodel.io.yaml_strict import YamlLoadError, loads
from factmodel.io.yaml_write import TextEmitter
from factmodel.model.loader import (
    CONFIG_FILE,
    bundled_profile,
    inspect_model,
    load_model,
    whole_model,
)
from factmodel.model.types import Snapshot, Source
from factmodel.resources import framework_file, framework_text, shipped_texts
from factmodel.schemas.build import SCHEMA_VERSION, pattern, schema_for

LAYOUT = (
    "sources/snapshots",
    "physical/entities",
    "physical/services",
    "semantic",
    "registers/findings",
    "registers/escalations",
    "registers/hazards",
    "registers/decisions",
    "evidence",
    "probes",
    "drafts",
    "maintenance",
    "release",
)


class RepoError(ValueError):
    """The repository cannot be created or changed as asked."""


# a plain text that PyYAML, the YAML 1.1 reader of dbt, takes for a boolean or for a number in
# base 60; ruamel.yaml writes YAML 1.2, where it is text, and so leaves it without quotes
YAML_1_1_VALUE = re.compile(
    r"yes|Yes|YES|no|No|NO|on|On|ON|off|Off|OFF"
    r"|[-+]?[1-9][0-9_]*(?::[0-5]?[0-9])+"
    r"|[-+]?[0-9][0-9_]*(?::[0-5]?[0-9])+\.[0-9_]*"
)


class _ExportRepresenter(SafeRepresenter):
    """Puts a text that ``YAML_1_1_VALUE`` matches in quotes, and writes the rest as usual."""

    def represent_text(self, data: str) -> ScalarNode:
        style = "'" if YAML_1_1_VALUE.fullmatch(data) else None
        return self.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_ExportRepresenter.add_representer(str, _ExportRepresenter.represent_text)


def dump_export_yaml(doc: dict[str, Any]) -> str:
    """The YAML of an exported file. It is ``dump_yaml`` with quotes around each text that
    ``YAML_1_1_VALUE`` matches, so that dbt reads it as text. ``dump_yaml`` itself stays as it is:
    a snapshot is compared with its file byte for byte."""
    return _dump(doc, _ExportRepresenter)


def dump_yaml(doc: dict[str, Any]) -> str:
    return _dump(doc, SafeRepresenter)


def _dump(doc: dict[str, Any], representer: type[SafeRepresenter]) -> str:
    yaml = YAML(typ="safe", pure=True)
    yaml.Representer = representer
    yaml.Emitter = TextEmitter
    yaml.default_flow_style = False
    yaml.sort_base_mapping_type_on_output = False  # type: ignore[assignment]
    buf = io.StringIO()
    yaml.dump(doc, buf)
    return buf.getvalue()


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-_")[:64] or "model"
    if not re.match(pattern("slug"), slug):
        raise RepoError(f"cannot make a model ID from {name!r}")
    return slug


def _check(kind: str, doc: dict[str, Any]) -> None:
    errors = [
        f"{e.json_path}: {e.message}"
        for e in Draft202012Validator(schema_for(kind)).iter_errors(doc)
    ]
    if errors:
        raise RepoError("; ".join(errors))


def init(
    target: Path, profile: str, model_id: str | None = None, anchor: str | None = None
) -> list[Path]:
    """Create a model repository in ``target`` and return the files written.

    The anchor entity defaults to the slug of the profile's subject (D-012). A profile without
    a subject gives a model without an anchor (D-015).
    """
    if (target / CONFIG_FILE).exists():
        raise RepoError(f"{target / CONFIG_FILE} already exists")
    profile_text = bundled_profile(profile)
    if profile_text is None:
        raise RepoError(f"unknown profile {profile!r}; see profiles/ in the framework")
    subject = loads(profile_text, profile).data.get("subject")
    if subject is None and anchor is not None:
        raise RepoError(f"profile {profile!r} names no subject, so the model has no anchor")
    config: dict[str, Any] = {
        "kind": "model-config",
        "id": model_id or _slug(target.resolve().name),
        "framework_version": __version__,
        "schema_version": SCHEMA_VERSION,
        "profile": profile,
    }
    if subject is not None:
        config["anchor_entity"] = anchor or _slug(str(subject))
    # written explicitly so the setting is visible; only example models set it true (D-014)
    config["treat_synthetic_as_representative"] = False
    _check("model-config", config)
    target.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    def put(rel: str, text: str) -> None:
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        written.append(path)

    put(CONFIG_FILE, dump_yaml(config))
    for folder in LAYOUT:
        put(f"{folder}/.gitkeep", "")
    substitutions = {
        "{version}": __version__,
        "{profile}": profile,
        "{date}": datetime.date.today().isoformat(),
    }

    def template(*parts: str) -> str:
        text = framework_text("agent", *parts)
        if text is None:
            raise RepoError(f"framework template agent/{'/'.join(parts)} is missing")
        for key, value in substitutions.items():
            text = text.replace(key, value)
        return text

    put("AGENTS.md", template("AGENTS.md"))
    put("agent/brief.md", template("templates", "brief.md"))
    put("agent/report.md", template("templates", "report.md"))
    put("CHANGELOG.md", template("templates", "CHANGELOG.md"))
    put(".github/workflows/fact-check.yml", template("templates", "fact-check.yml"))
    skills = framework_file("agent", "skills")
    if skills is not None:
        for name, text in shipped_texts(skills):
            put(f".claude/skills/{name}", text)
    values = derived.derive_model(load_model(target))
    assert values is not None
    written += derived.write(target.resolve(), derived.render(values))
    return written


def add_source(root: Path, source: dict[str, Any]) -> Path:
    """Write ``sources/<id>.yaml`` after checking it against the source schema."""
    if not (root / CONFIG_FILE).is_file():
        raise RepoError(f"{root} is not a model repository (no {CONFIG_FILE})")
    doc = {"kind": "source", **{k: v for k, v in source.items() if v is not None}}
    _check("source", doc)
    path = root / "sources" / f"{doc['id']}.yaml"
    if path.exists():
        raise RepoError(f"source {doc['id']!r} already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_yaml(doc), encoding="utf-8")
    return path


def source_of(root: Path, source_id: str) -> Source:
    """The registered source with this ID, as loaded, of a model that lacks no file."""
    model = whole_model(root).model
    source = model.sources.get(source_id)
    if source is None:
        raise RepoError(f"source {source_id!r} is not registered (or its file is invalid)")
    return source


def _source_path(root: Path, source_id: str) -> Path:
    for f in inspect_model(root).model.files:
        if isinstance(f.obj, Source) and f.obj.id == source_id:
            return root / f.path
    raise RepoError(f"source {source_id!r} is not registered")


def set_current_pin(root: Path, source_id: str, pin: str) -> None:
    """Record the version last read on the source file, keeping its layout and comments."""
    path = _source_path(root, source_id)
    yaml = YAML(typ="rt")
    yaml.width = 4096  # keep the author's line breaks; never re-wrap text
    doc = yaml.load(path.read_text(encoding="utf-8"))
    if doc.get("current_pin") == pin:
        return
    doc["current_pin"] = pin
    buf = io.StringIO()
    yaml.dump(doc, buf)
    path.write_text(buf.getvalue(), encoding="utf-8")


def write_text_if_changed(path: Path, text: str) -> bool:
    """Write ``text`` unless the file already holds it; return whether it changed."""
    return _write_if_changed(path, text)


def _write_if_changed(path: Path, text: str) -> bool:
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True


SNAPSHOT_NAME = re.compile(
    r"^(?P<source>.+)@(?P<date>\d{4}-\d{2}-\d{2})(?:_(?P<seq>[2-9]|[1-9]\d+))?\.yaml$"
)


def snapshot_sequence(path: Path) -> tuple[str, int]:
    """The (date, sequence) a snapshot file name carries: ``<source>@<date>.yaml`` is the
    first read of that day, ``<source>@<date>_<n>.yaml`` the n-th."""
    match = SNAPSHOT_NAME.match(path.name)
    if match is None:
        raise RepoError(f"{path.name} is not a snapshot file name (<source>@<date>[_n].yaml)")
    return match.group("date"), int(match.group("seq") or 1)


def snapshot_files(root: Path, source_id: str) -> list[Path]:
    """A source's snapshot files, oldest first: by date, then by sequence within the day."""
    found = (root / "sources" / "snapshots").glob(f"{source_id}@*.yaml")
    return sorted(found, key=snapshot_sequence)


# a pin that ends in the date of the read, and in the day's sequence from the second read on; a
# pin that names a commit does not
DATED_PIN = re.compile(r"@(?P<date>\d{4}-\d{2}-\d{2})(?:_(?P<seq>\d+))?$")


def _sequenced(snap: Snapshot, seq: int) -> Snapshot:
    """The snapshot with the day's sequence on its pin: ``<pin>_<n>`` from the second read on."""
    if snap.pin is None or seq == 1:
        return snap
    return snap.model_copy(update={"pin": f"{snap.pin}_{seq}"})


def write_snapshot(root: Path, snap: Snapshot) -> tuple[Path, bool, Snapshot]:
    """Write the snapshot as ``sources/snapshots/<source-id>@<date>.yaml``, or as
    ``<source-id>@<date>_<n>.yaml`` when that day already holds a different read; a file whose
    content matches is kept. Returns the file, whether it changed and the snapshot as written
    (its pin carries the sequence, so two reads of one day never share a pin)."""
    folder = root / "sources" / "snapshots"
    seq = 1
    while True:
        suffix = "" if seq == 1 else f"_{seq}"
        path = folder / f"{snap.source}@{snap.taken_on}{suffix}.yaml"
        written = _sequenced(snap, seq)
        text = dump_yaml(written.model_dump(mode="json", exclude_none=True, by_alias=True))
        if not path.exists() and not path.is_symlink():
            return path, _write_if_changed(path, text), written
        if _held(path) == text:
            return path, False, written
        seq += 1


def _held(path: Path) -> str:
    """The text of a snapshot file of the day, to compare the new read with. What is there and
    cannot be read as text (a folder, a file that is not UTF-8 or cannot be opened) raises
    RepoError: it is left as it is, and no later file of the day is written beside it."""
    said = f"the snapshot {path.name} of this day cannot be compared with the new read"
    then = "nothing is written; move or mend it, then run fact snapshot again"
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise RepoError(f"{said}: the file is not UTF-8 text; {then}") from error
    except IsADirectoryError as error:
        raise RepoError(f"{said}: it is a folder, not a file; {then}") from error
    except OSError as error:
        why = f" ({error.strerror})" if error.strerror else ""
        raise RepoError(f"{said}: the file cannot be opened{why}; {then}") from error


def latest_snapshot(root: Path, source_id: str) -> Path:
    found = snapshot_files(root, source_id)
    if not found:
        raise RepoError(f"no snapshot for source {source_id!r}; run fact snapshot first")
    return found[-1]


# the line for a snapshot that does not read prints a value or a key whole up to SHOWN
# characters, and what is wrong with it up to SAID
SHOWN = 80
SAID = 240
# and at most LINES lines for one file; a last line counts the errors not shown
LINES = 20


def _cut(text: str, limit: int) -> str:
    """The text, or its first ``limit`` characters with its full length said."""
    if len(text) <= limit:
        return text
    return f"{text[:limit]}... ({len(text):,} characters, the first {limit} shown)"


def _shown(value: object) -> str:
    """A refused value or key as the line prints it: escaped, so it holds no line break, and
    cut to ``SHOWN`` characters."""
    if isinstance(value, int) and not isinstance(value, bool) and value.bit_length() > 256:
        # Python refuses to write a whole number of more than 4,300 decimal digits, and it
        # writes a number of any size in hexadecimal
        return _cut(hex(value), SHOWN)
    return _cut(repr(value), SHOWN)


def _step(step: object) -> str:
    """One step of the way to a refused value: a key of the schema as it is, any other key
    (one the file made up) escaped and cut."""
    text = str(step)
    plain = text.isascii() and text.replace("_", "").replace("-", "").isalnum()
    return text if plain and len(text) <= SHOWN else _shown(text)


def read_snapshot(path: Path) -> Snapshot:
    """The snapshot a file holds. A file that cannot be opened, is not UTF-8 text, is not YAML or
    does not fit the snapshot schema raises RepoError with one line per error, ``LINES`` lines at
    most and then one line that counts the rest; each line names the file, so the reader knows
    which of a source's snapshots to mend. Every command that reads a snapshot file reads it
    here."""
    said = f"the snapshot {path.name} does not read"
    try:
        return Snapshot.model_validate(loads(path.read_text(encoding="utf-8"), str(path)).data)
    except YamlLoadError as error:
        raise RepoError(
            f"{said}: line {error.line}, column {error.column}: {error.message} (fix: {error.hint})"
        ) from error
    except UnicodeDecodeError as error:
        raise RepoError(f"{said}: the file is not UTF-8 text") from error
    except FileNotFoundError as error:
        raise RepoError(f"{said}: there is no such file") from error
    except IsADirectoryError as error:
        raise RepoError(f"{said}: it is a folder, not a file") from error
    except OSError as error:
        why = f" ({error.strerror})" if error.strerror else ""
        raise RepoError(f"{said}: the file cannot be opened{why}") from error
    except ValidationError as error:
        lines = []
        errors = error.errors()
        for e in errors[:LINES]:
            where = ".".join(_step(k) for k in e["loc"])
            value = e.get("input")
            # the value refused, not the object that lacks a key
            shown = f"{_shown(value)}: " if isinstance(value, str | int | float | bool) else ""
            # a message may quote the value, and a quoted value may hold a line break
            what = _cut(" ".join(str(e["msg"]).split()), SAID)
            lines.append(f"{said}: {where + ': ' if where else ''}{shown}{what}")
        if len(errors) > LINES:
            more = len(errors) - LINES
            lines.append(
                f"{said}: {more:,} more {'error' if more == 1 else 'errors'} in this file, "
                f"not shown (the first {LINES} are above)"
            )
        raise RepoError("\n".join(lines)) from error


def check_snapshot_name(path: Path, snap: Snapshot) -> None:
    """Raise RepoError, in one line, when a snapshot file holds another source, date or sequence
    than its name says. The name decides which snapshot is the latest, so a result built on such
    a file would be a guess. A pin that does not end in a date (a commit) and a missing pin are
    not compared: two different reads of one commit are valid. A name of another form says
    nothing to compare."""
    match = SNAPSHOT_NAME.fullmatch(path.name)
    if match is None:
        return
    source, day = match.group("source"), match.group("date")
    number = match.group("seq") or "1"
    wrong = []
    if snap.source is None:
        wrong.append(f"source is missing, the name says {_shown(source)}")
    elif snap.source != source:
        wrong.append(f"source is {_shown(snap.source)}, the name says {_shown(source)}")
    if snap.taken_on != day:
        wrong.append(f"taken_on is {_shown(snap.taken_on)}, the name says {_shown(day)}")
    dated = DATED_PIN.search(snap.pin or "")
    # compared as text: Python does not read a number of more than 4,300 digits
    if dated and (dated.group("date"), (dated.group("seq") or "1").lstrip("0")) != (day, number):
        ending = f"@{day}" if number == "1" else f"@{day}_{number}"
        wrong.append(f"pin is {_shown(snap.pin)}, the name says it ends in {_shown(ending)}")
    if wrong:
        name = path.name if path.name.isprintable() else _shown(path.name)
        raise RepoError(
            f"the snapshot {name} does not agree with its name: {'; '.join(wrong)} "
            "(fix: correct what is wrong, the name or the content, or remove the file and take "
            "the snapshot again)"
        )


def _is_under(path: Path, folder: Path) -> bool:
    """Whether the folder that holds the file ``path`` is ``folder`` or one below it. The place of
    the folder decides, not the way it is written: links of folders are followed, and the folders
    are compared as the file system knows them, since a volume may take ``Sources`` for
    ``sources``. So a folder and a link to it have one answer, and a folder that is only linked
    into ``folder`` is not below it. The file itself is not followed: a link to
    a file stands where the link is."""
    try:
        wanted = folder.stat()
        parent = path.parent.resolve()
        return any(os.path.samestat(above.stat(), wanted) for above in (parent, *parent.parents))
    except OSError:
        return False


def _as_stored(path: Path) -> Path:
    """The path with the file name as its folder lists it: a volume that takes one letter case for
    the other opens a file by a name it does not have. In a folder that cannot be listed the
    stored name is not known. There a snapshot name is taken in small letters, as a source ID is
    written, when the file has that name too, and a name of another form stays as it is given."""
    try:
        names = os.listdir(path.parent)
    except OSError:
        if SNAPSHOT_NAME.fullmatch(path.name) is None:
            return path
        small = path.with_name(path.name.casefold())
        try:
            return small if os.path.samestat(small.lstat(), path.lstat()) else path
        except OSError:
            return path
    if path.name in names:
        return path
    folded = path.name.casefold()
    return path.with_name(next((n for n in names if n.casefold() == folded), path.name))


def snapshot_to_use(root: Path, source_id: str, given: Path | None = None) -> Snapshot:
    """The snapshot a command works on: the file ``given``, or the latest of the source. A file
    in ``sources/snapshots/`` or in a folder below it has to agree with its name; one given from
    elsewhere may have any name."""
    path = given or latest_snapshot(root, source_id)
    snap = read_snapshot(path)
    if given is None or _is_under(path, root / "sources" / "snapshots"):
        check_snapshot_name(_as_stored(path), snap)
    return snap


def write_drafts(root: Path, drafts: list[EntityDraft]) -> list[Path]:
    """Write drafts under ``drafts/``; return the files that changed."""
    changed = []
    for draft in drafts:
        if not draft.path.startswith("drafts/"):
            raise RepoError(f"drafts go to drafts/, never to {draft.path}")
        path = root / draft.path
        if _write_if_changed(path, dump_yaml(draft.document)):
            changed.append(path)
    return changed
