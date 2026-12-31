"""A command that changes a file of the model in place keeps each text that YAML takes for a date
or a time as it is written (issue #438).

The twin of a case is the same run with ``plain text`` in place of the text of the case. The case
is right when the command ends as for the twin and leaves the same files, but for that text."""

import io
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import loads
from factmodel.probes.intake import yaml_rt
from factmodel.repo import set_current_pin

CHINOOK = Path(__file__).resolve().parents[1] / "examples" / "chinook"
SOURCE = "sources/chinook-sqlite.yaml"
TRIGGER = "maintenance/chinook-moved.yaml"
ALBUM = "physical/entities/album.yaml"
PROBE = "fan-out-album-to-artist"
RECORD = f"evidence/probes/{PROBE}@2026-10-23.yaml"
CITED = f"  - ev-{PROBE}-2026-10-23\n"
SNAPSHOT = "sources/snapshots/chinook-sqlite@{}.yaml"
OLD, NEW = "2026-10-23", "2026-12-29"
TWIN = "plain text"

VALUE = "extensions:\n  seen: {}\n"
ITEM = "extensions:\n  seen:\n  - {}\n  - other\n"
KEY = "extensions:\n  {}: note\n"
FLOW = "extensions:\n  seen: [{}, other]\n"
COMMENT = "extensions:\n  seen: {}   # why\n"
NO_DATES = [
    "2001-99-99",
    "2026-02-30",
    "2001-12-14 25:00:00",
    "0000-01-01",
    "2001-12-14T21:59:43+99:00",
]
OTHER_FORMS = [
    "2001-12-14T21:59:43.5",
    "2001-12-14  21:59:43",
    "2001-12-14t21:59:43.10 -5",
    "2001-12-14 21:59:43.1234567890",
    "2001-12-14t21:59:43Z",
]
CONTROLS = ["2001-12-14", "'2001-99-99'", "2001-12-14T21:59:43Z"]

Files = dict[str, str]


def _files(root: Path) -> Files:
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _add(path: Path, block: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + block, encoding="utf-8")


def _fact(root: Path, *arguments: str) -> str:
    done = CliRunner().invoke(app, [*arguments, "--root", str(root)])
    assert done.exit_code == 0, (done.output, done.exception)
    assert done.stderr == ""
    return done.stdout.replace(str(root), "<root>")


def _results(root: Path, **measurement: int) -> str:
    """A results file with the line of one probe, with these counts in place of its own."""
    path = root.parent / f"{root.name}-results.jsonl"
    text = (CHINOOK / f"probes/results/chinook-sqlite@{OLD}.jsonl").read_text(encoding="utf-8")
    header, *lines = map(json.loads, text.splitlines())
    line = next(v for v in lines if v["probe"] == PROBE)
    line["measurement"].update(measurement)
    path.write_text(f"{json.dumps(header)}\n{json.dumps(line)}\n", encoding="utf-8")
    return str(path)


def _snapshot(root: Path, block: str, day: str = NEW) -> str:
    _add(root / SOURCE, block)
    return _fact(root, "snapshot", "--source", "chinook-sqlite", "--date", day)


def _again(root: Path, block: str) -> str:
    return _snapshot(root, block, OLD)


def _sync(root: Path, block: str) -> str:
    (root / TRIGGER).parent.mkdir(exist_ok=True)
    (root / TRIGGER).write_text(
        "kind: trigger\nid: chinook-moved\nevent: source_pin_moved\n"
        "meaning: The Chinook file was read again.\n"
        f"follow_up: Read every record pinned to the old read again.\n{block}",
        encoding="utf-8",
    )
    text = (root / SNAPSHOT.format(OLD)).read_text(encoding="utf-8")
    (root / SNAPSHOT.format(NEW)).write_text(text.replace(OLD, NEW), encoding="utf-8")
    return _fact(root, "sync", "--source", "chinook-sqlite")


def _intake(root: Path, block: str) -> str:
    (root / RECORD).unlink()
    _edit(root / ALBUM, CITED, "")
    _add(root / ALBUM, block)
    return _fact(root, "probe", "intake", _results(root))


def _uncite(root: Path, block: str) -> str:
    """A repeat of the run whose result is out of range: its citation is taken out."""
    _add(root / ALBUM, block)
    return _fact(root, "probe", "intake", _results(root, max_fan_out=2))


def _stamp(root: Path, block: str) -> str:
    lines = (root / RECORD).read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if "probe_fingerprint" not in line]
    assert len(kept) == len(lines) - 1
    (root / RECORD).write_text("".join(kept) + block, encoding="utf-8")
    return _fact(root, "migrate", "--stamp-probe-fingerprints")


# the command, the file it changes in place, and what that file holds after it
PIN = f"current_pin: sqlite:chinook@{NEW}\n"
MOVED = f"chinook-sqlite moved from sqlite:chinook@{OLD} to sqlite:chinook@{NEW}"
FIRED = f"- on: '{NEW}'\n  detail: {MOVED}\n"
STAMPED = "probe_fingerprint: "
RUNS: dict[str, tuple[Callable[[Path, str], str], str, str]] = {
    "snapshot": (_snapshot, SOURCE, PIN),
    "again": (_again, SOURCE, f"current_pin: sqlite:chinook@{OLD}\n"),
    "sync": (_sync, TRIGGER, FIRED),
    "intake": (_intake, ALBUM, CITED),
    "uncite": (_uncite, ALBUM, ""),
    "stamp": (_stamp, RECORD, STAMPED),
}


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """Run a command on a model with the block; each twin runs once."""
    folder = tmp_path_factory.mktemp("models")
    seed = [sys.executable, str(CHINOOK / "seed" / "seed.py"), "sqlite", str(folder / "chinook.db")]
    subprocess.run(seed, check=True, capture_output=True)
    done: dict[tuple[str, str], tuple[str, Files]] = {}

    def result(name: str, block: str) -> tuple[str, Files]:
        if (name, block) not in done:
            root = Path(tempfile.mkdtemp(dir=folder)) / "model"
            shutil.copytree(CHINOOK, root)
            done[name, block] = RUNS[name][0](root, block), _files(root)
        return done[name, block]

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("FACT_DSN_CHINOOK_SQLITE", f"sqlite:///{folder / 'chinook.db'}")
        yield result


FOUR = ["snapshot", "sync", "intake", "stamp"]
CASES = [
    *((name, place, "2001-99-99") for name in FOUR for place in (VALUE, ITEM, KEY, FLOW)),
    *((name, VALUE, "2001-12-14T21:59:43.5") for name in FOUR),
    ("again", VALUE, "2001-99-99"),
    ("uncite", VALUE, "2001-99-99"),
    ("uncite", VALUE, "2001-12-14T21:59:43.5"),
    *((name, VALUE, "2001-12-14") for name in RUNS),
]


@pytest.mark.parametrize(("name", "place", "text"), CASES)
def test_a_command_ends_as_for_its_twin(run: Any, name: str, place: str, text: str) -> None:
    _, file, holds = RUNS[name]
    twin_output, twin = run(name, place.format(TWIN))
    output, files = run(name, place.format(text))
    assert output == twin_output
    assert place.format(text) in files[file]
    assert holds in files[file]
    assert (CITED in files[file]) == (name == "intake")
    assert files == {path: held.replace(TWIN, text) for path, held in twin.items()}


def test_a_date_of_the_schema_that_is_none_stays(run: Any) -> None:
    fired = "fired:\n- on: 2026-02-30\n  follow_up_ref: https://example.com/1\n"
    _, files = run("sync", fired)
    assert files[TRIGGER].endswith(fired + FIRED)


def test_a_record_with_a_date_as_its_id_is_stamped(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(CHINOOK, root)
    _edit(root / RECORD, f"id: ev-{PROBE}-{OLD}\n", f"id: {OLD}\n")
    _edit(root / ALBUM, CITED, f"  - '{OLD}'\n")
    assert "1 probe record stamped" in _stamp(root, "")
    text = (root / RECORD).read_text(encoding="utf-8")
    assert f"- id: {OLD}\n" in text and STAMPED in text


def _new_pin(tmp_path: Path, text: str) -> str:
    """The source file after ``fact snapshot`` sets its pin: the writer that drops quotes, which
    ``fact sync`` uses too."""
    source = (CHINOOK / SOURCE).read_text(encoding="utf-8")
    (tmp_path / SOURCE).parent.mkdir(exist_ok=True)
    (tmp_path / SOURCE).write_text(source + text, encoding="utf-8")
    set_current_pin(tmp_path, "chinook-sqlite", "new")
    return (tmp_path / SOURCE).read_text(encoding="utf-8")


def _new_value(tmp_path: Path, text: str) -> str:
    """The same with the writer of ``fact probe intake`` and ``fact migrate``: it keeps quotes."""
    yaml = yaml_rt()
    doc = yaml.load(f"id: shop\ncurrent_pin: old\n{text}")
    doc["current_pin"] = "new"
    buf = io.StringIO()
    yaml.dump(doc, buf)
    return buf.getvalue()


WRITERS = pytest.mark.parametrize("write", [_new_pin, _new_value])


@WRITERS
@pytest.mark.parametrize(
    ("place", "text"),
    [
        *((p, t) for p in (VALUE, ITEM, KEY, FLOW) for t in NO_DATES + OTHER_FORMS + CONTROLS),
        (COMMENT, "2001-99-99"),
        (COMMENT, "2001-12-14"),
    ],
)
def test_the_writer_keeps_the_text(
    tmp_path: Path, write: Callable[[Path, str], str], place: str, text: str
) -> None:
    written = write(tmp_path, place.format(text))
    assert "current_pin: new\n" in written
    assert place.format(text) in written
    assert written == write(tmp_path, place.format(TWIN)).replace(TWIN, text)


@WRITERS
@pytest.mark.parametrize(
    "block",
    [
        "a: &day 2001-99-99\n  b: *day",
        "a: &x 2001-99-99\n  b: &id001 hello\n  c: *x\n  d: *id001",
        "a: &id002 2001-99-99\n  b: &id001 hello\n  c: *id002\n  d: *id001",
        "a: &id001 2001-12-14\n  b: &x !!timestamp 2001-12-15\n  c: *x\n  d: *id001",
        "a: &id001 2001-12-14\n  b: &x !!omap [k: 1]\n  c: *x\n  d: *id001",
    ],
)
def test_each_alias_keeps_its_value(
    tmp_path: Path, write: Callable[[Path, str], str], block: str
) -> None:
    """No date and no other value get one name, also where ruamel.yaml makes the name, id001."""
    text = f"extensions:\n  {block}\n"
    written = loads(write(tmp_path, text)).data["extensions"]
    assert str(written) == str(loads(text).data["extensions"])


@WRITERS
@pytest.mark.parametrize("beside", ["2001-12-14", "'2001-12-14'"])
def test_a_key_with_the_tag_of_a_date_stays_another_key(
    tmp_path: Path, write: Callable[[Path, str], str], beside: str
) -> None:
    """``fact check`` passes the two keys before the command, and so after it."""
    block = f"extensions:\n  !!timestamp 2001-12-14: 1\n  {beside}: 2\n"
    assert write(tmp_path, block).endswith(block)


@WRITERS
@pytest.mark.parametrize("text", ["2001-99-99", "2001-12-14"])
def test_an_anchor_on_the_text_stays(
    tmp_path: Path, write: Callable[[Path, str], str], text: str
) -> None:
    block = f"extensions:\n  a: &day {text}\n  b: *day\n"
    assert write(tmp_path, block).endswith(block)
