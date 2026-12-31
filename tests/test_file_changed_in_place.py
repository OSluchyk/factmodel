"""A command that changes a file of the model in place leaves every other text of it as it was,
and the value it adds reads back as it was given (issue #437)."""

import io
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import YamlLoadError, load, loads
from factmodel.io.yaml_write import in_place
from factmodel.repo import set_current_pin

CHINOOK = Path(__file__).resolve().parents[1] / "examples" / "chinook"
RESULTS = "probes/results/chinook-sqlite@2026-10-23.jsonl"
PROBE = "fan-out-album-to-artist"
RECORD = f"evidence/probes/{PROBE}@2026-10-23.yaml"
ALBUM = "physical/entities/album.yaml"
SOURCE = "sources/chinook-sqlite.yaml"
TRIGGER = "maintenance/pin-moved.yaml"
SNAPSHOT = "sources/snapshots/chinook-sqlite@2026-10-23.yaml"
PIN = "sqlite:chinook@2026-10-23"
TAIL = "d e@2026-10-23"
ESCAPES = {"\\": "\\\\", '"': '\\"', "\t": "\\t", "\x01": "\\x01", "\x7f": "\\x7F"}
ESCAPES |= {"\x85": "\\N", "\u2028": "\\L", "\u2029": "\\P", "\ufeff": "\\uFEFF", "\n": "\\n"}

Prepared = tuple[str, Callable[[], None]]


def _quoted(text: str) -> str:
    return '"' + "".join(ESCAPES.get(c, c) for c in text) + '"'


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _fact(root: Path, *arguments: str) -> None:
    done = CliRunner().invoke(app, [*arguments, "--root", str(root)])
    assert done.exit_code == 0, done.output


def _results(root: Path, pin: str, fingerprint: bool) -> str:
    """A results file with the line of one probe."""
    header, *lines = (CHINOOK / RESULTS).read_text(encoding="utf-8").splitlines()
    line = next(v for v in map(json.loads, lines) if v.get("probe") == PROBE)
    if not fingerprint:
        del line["probe_fingerprint"]
    path = root.parent / "results.jsonl"
    text = json.dumps({**json.loads(header), "pin": pin}) + "\n" + json.dumps(line) + "\n"
    path.write_text(text, encoding="utf-8")
    return str(path)


def _no_record(root: Path) -> None:
    (root / RECORD).unlink()
    _replace(root / ALBUM, f"  - ev-{PROBE}-2026-10-23\n", "")


def _stamp(root: Path, text: str, monkeypatch: pytest.MonkeyPatch) -> Prepared:
    _replace(root / RECORD, f"  pin: {PIN}\n", f"  pin: {_quoted(text)}\n")
    lines = (root / RECORD).read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if "probe_fingerprint:" not in line]
    assert len(kept) == len(lines) - 1
    (root / RECORD).write_text("".join(kept), encoding="utf-8")
    return RECORD, lambda: _fact(root, "migrate", "--stamp-probe-fingerprints")


def _cite(root: Path, text: str, monkeypatch: pytest.MonkeyPatch) -> Prepared:
    _no_record(root)
    lines = (root / ALBUM).read_text(encoding="utf-8").splitlines(keepends=True)
    old = next(line for line in lines if line.startswith("meaning: "))
    _replace(root / ALBUM, old, f"meaning: {_quoted(text)}\n")
    return ALBUM, lambda: _fact(root, "probe", "intake", _results(root, PIN, True))


def _database(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = root.parent / "chinook.db"
    seed = [sys.executable, str(root / "seed" / "seed.py"), "sqlite", str(database)]
    subprocess.run(seed, check=True, capture_output=True)
    monkeypatch.setenv("FACT_DSN_CHINOOK_SQLITE", f"sqlite:///{database}")


def _pin(root: Path, text: str, monkeypatch: pytest.MonkeyPatch) -> Prepared:
    _database(root, monkeypatch)
    new = f"meaning: {_quoted(text)}\ncurrent_pin: old@1\n"
    _replace(root / SOURCE, f"current_pin: {PIN}\n", new)
    command = ["snapshot", "--source", "chinook-sqlite", "--date", "2026-12-31"]
    return SOURCE, lambda: _fact(root, *command)


def _fire(root: Path, text: str, monkeypatch: pytest.MonkeyPatch) -> Prepared:
    path = root / TRIGGER
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        f"kind: trigger\nid: pin-moved\nevent: source_pin_moved\nmeaning: {_quoted(text)}\n"
        "follow_up: Read the evidence again.\n",
        encoding="utf-8",
    )
    later = (root / SNAPSHOT).read_text(encoding="utf-8").replace("2026-10-23", "2026-11-23")
    (root / SNAPSHOT.replace("2026-10-23", "2026-11-23")).write_text(later, encoding="utf-8")
    return TRIGGER, lambda: _fact(root, "sync", "--source", "chinook-sqlite")


def _without_change(data: Any) -> Any:
    """The data of the file without what the commands add or set."""
    if isinstance(data, dict):
        added = ("probe_fingerprint", "evidence", "current_pin", "fired")
        return {k: _without_change(v) for k, v in data.items() if k not in added}
    if isinstance(data, list):
        return [_without_change(v) for v in data]
    return data


ADDED = {
    RECORD: {"probe_fingerprint"},
    ALBUM: {f"ev-{PROBE}-2026-10-23"},
    SOURCE: set(),
    TRIGGER: {"fired"},
}


def _added(data: Any) -> set[str]:
    """The keys and the citations that the commands add, at every place of the file."""
    if isinstance(data, list):
        return {key for value in data for key in _added(value)}
    if not isinstance(data, dict):
        return set()
    keys = {key for key in ("probe_fingerprint", "fired") if key in data}
    cited = {ref for ref in data.get("evidence", []) if isinstance(ref, str)}
    return keys | cited | _added(list(data.values()))


CASES = [
    pytest.param(_stamp, "s" + "\x01" * 1023 + TAIL, id="stamp"),
    pytest.param(_stamp, "s" + "\x01" * 1022 + TAIL, id="stamp-control"),
    pytest.param(_cite, "s" + "\t" * 2049 + TAIL, id="intake"),
    pytest.param(_cite, "s" + "_" * 5000 + TAIL, id="intake-control"),
    pytest.param(_pin, "s" + "\x85" * 2049 + TAIL, id="snapshot"),
    pytest.param(_pin, "s" + "_" * 5000 + TAIL, id="snapshot-control"),
    pytest.param(_fire, "s" + "\x7f" * 1023 + TAIL, id="sync"),
    pytest.param(_fire, "s" + "_" * 5000 + TAIL, id="sync-control"),
    pytest.param(_pin, "Rows\x85read here.", id="next-line"),
    pytest.param(_pin, "Rows_read here.", id="next-line-control"),
    pytest.param(_pin, "s" + "a" * 4092 + "  d e.", id="two-spaces"),
    pytest.param(_pin, "s" + "a" * 4092 + " d e.", id="two-spaces-control"),
]


@pytest.mark.parametrize(("prepare", "text"), CASES)
def test_a_command_leaves_the_other_texts_of_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prepare: Callable[..., Prepared], text: str
) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(CHINOOK, root)
    file, command = prepare(root, text, monkeypatch)
    before = load(root / file).data
    record = before["records"][0] if file == RECORD else before
    held = record["pin" if file == RECORD else "meaning"] == text
    assert held
    command()
    after = load(root / file).data
    # compared outside the assert: pytest takes minutes to show how two such texts differ
    same = _without_change(after) == _without_change(before)
    assert same
    assert _added(after) == _added(before) | ADDED[file]


@pytest.mark.parametrize("count", [1023, 1022], ids=["case", "control"])
def test_a_pin_that_a_command_puts_into_the_file_reads_back(tmp_path: Path, count: int) -> None:
    root, pin = tmp_path / "chinook", "s" + "\x01" * count + TAIL
    shutil.copytree(CHINOOK, root)
    set_current_pin(root, "chinook-sqlite", pin)
    same = load(root / SOURCE).data["current_pin"] == pin
    assert same


OLD_PINS = {
    "plain": " old@1\n",
    "quoted": ' "old@1"\n',
    "folded": " >-\n  sqlite:chinook\n  seed@2026-10-23\n",
    "literal": " |-\n  sqlite:chinook seed@2026-10-23\n",
    "commented": " >- # the last version\n  sqlite:chinook\n  seed@2026-10-23\n# the next key\n",
}
IN_THE_PIN = ["\x01", "\x07", "\x0c", "\r", "\x1b", "\x7f", "\x85", "\u2028", "\ufeff", "-"]


@pytest.mark.parametrize("old", ["folded", "literal", "plain"])
@pytest.mark.parametrize("character", ["\x01", "\x07", "-"])
def test_a_snapshot_puts_its_pin_in_place_of_a_pin_in_any_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old: str, character: str
) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(CHINOOK, root)
    _database(root, monkeypatch)
    location = next(
        line
        for line in (root / SOURCE).read_text(encoding="utf-8").splitlines()
        if line.startswith("location: ")
    )
    _replace(root / SOURCE, location, f'location: "chinook\\x{ord(character):02x}db"')
    _replace(root / SOURCE, f"current_pin: {PIN}\n", f"current_pin:{OLD_PINS[old]}")
    before = load(root / SOURCE).data
    _fact(root, "snapshot", "--source", "chinook-sqlite", "--date", "2026-12-31")
    pin = f"sqlite:chinook{character}db@2026-12-31"
    assert load(root / SOURCE).data == {**before, "current_pin": pin}
    assert load(root / SNAPSHOT.replace("2026-10-23", "2026-12-31")).data["pin"] == pin
    _fact(root, "check")


@pytest.mark.parametrize("old", OLD_PINS)
@pytest.mark.parametrize("character", IN_THE_PIN)
def test_a_new_pin_reads_back_in_place_of_a_pin_in_any_form(
    tmp_path: Path, old: str, character: str
) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(CHINOOK, root)
    _replace(root / SOURCE, f"current_pin: {PIN}\n", f"current_pin:{OLD_PINS[old]}")
    before = load(root / SOURCE).data
    for pin in (f"s{character}t@1", f"s {character} t@1", f"{character}s t@1{character}"):
        set_current_pin(root, "chinook-sqlite", pin)
        assert load(root / SOURCE).data == {**before, "current_pin": pin}


def test_a_new_pin_that_a_folded_text_can_hold_keeps_the_form(tmp_path: Path) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(CHINOOK, root)
    _replace(root / SOURCE, f"current_pin: {PIN}\n", f"current_pin:{OLD_PINS['folded']}")
    old = (root / SOURCE).read_text(encoding="utf-8")
    set_current_pin(root, "chinook-sqlite", "new@2")
    new = old.replace(OLD_PINS["folded"], " >-\n  new@2\n")
    assert (root / SOURCE).read_text(encoding="utf-8") == new


@pytest.mark.parametrize("count", [1023, 1022], ids=["case", "control"])
def test_a_result_taken_in_again_after_the_stamp_writes_nothing(tmp_path: Path, count: int) -> None:
    root, pin = tmp_path / "chinook", "s" + "\x01" * count + TAIL
    shutil.copytree(CHINOOK, root)
    _no_record(root)
    _fact(root, "probe", "intake", _results(root, pin, False))
    _fact(root, "migrate", "--stamp-probe-fingerprints")
    record = load(root / RECORD).data["records"][0]
    assert "probe_fingerprint" in record
    kept = record["pin"] == pin
    assert kept

    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    _fact(root, "probe", "intake", _results(root, pin, True))
    after = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    if count == 1022:  # the stamp breaks the line of this pin, and intake writes it on one line
        changed.discard(root / RECORD)
        same = load(root / RECORD).data["records"] == [record]
        assert same
    assert changed == set()


def _written(yaml: YAML, source: str, change: Callable[[Any], None] | None = None) -> str:
    document = yaml.load(source)
    if change is not None:
        change(document)
    buf = io.StringIO()
    yaml.dump(document, buf)
    return buf.getvalue()


def _as_before(source: str, quotes: bool, width: int) -> str:
    yaml = YAML(typ="rt")
    yaml.preserve_quotes = quotes or None
    yaml.width = width
    return _written(yaml, source)


CHARACTERS = [
    "\t",
    "\x01",
    "\x7f",
    "\x85",
    "\u2028",
    "\u2029",
    "\ufeff",
    "\\",
    "\n",
    "  ",
    "_",
    "é",
]


@pytest.mark.parametrize("quotes", [False, True], ids=["as-chosen", "keeps-quotes"])
@pytest.mark.parametrize("character", CHARACTERS, ids=ascii)
def test_a_text_reads_back_at_every_place_of_the_break(character: str, quotes: bool) -> None:
    """In lines of 30 columns, so that the break falls at each place of a short text."""
    kept = 0
    for n in range(34):
        for text in (f"{'x' * n}{character}d e", f"{'x' * n} {character} d: e, 'f'{character}g"):
            source = (
                f"a: {_quoted(text)}  # note\nlist:\n- {_quoted(text)}\n- b:\n"
                f"    c: {_quoted(text)}\n    d: [{_quoted(text)}, {{e: {_quoted(text)}}}]\n"
                f"    ? {_quoted(text)}\n    : 1\n"
            )
            wanted = loads(source).data
            yaml = in_place(quotes)
            yaml.width = 30
            written = _written(yaml, source)
            same = loads(written).data == wanted
            assert same
            put = _written(yaml, "k: old\n", lambda d, text=text: d.__setitem__("k", text))
            same = loads(put).data == {"k": text}
            assert same
            before = _as_before(source, quotes, 30)
            try:
                right = loads(before).data == wanted
            except YamlLoadError:
                right = False
            if right:  # a file that read back right keeps its bytes
                kept += 1
                assert written == before
    if character in ("_", "é"):
        assert kept > 0


OTHER_FORMS = {
    # the source, and whether it came back as it was before
    "folded-with-an-indented-line": (f"k: >\n  a b\n    {'x' * 4100} c d\n  e\n", False),
    "folded-that-ends-in-spaces": ("k: >-\n  a b  \n# note\nn: 1\n", False),
    "colon-first-in-brackets": ('k: [": a", "? b"]\n', False),
    "colon-first-in-a-key": ('k: {e: 1, ":a": 2, b: ":c"}\n', False),
    "folded-key": ("k:\n  ? >-\n    a\n    b\n  : 1\n", False),
    "folded-with-a-comment-beside": ("k: > # why\n  a:\n  \tb\n\n# next\nn: 1\n", False),
    "folded-after-a-comment": ("k:\n- # why\n  >\n  a:\n  \tb\n- - c\n", False),
    "folded-after-an-empty-line": ("k:\n- [a]\n\n- >\n  a\n  \tb\n", False),
    "empty-line-of-the-next-item": ("k:\n- |+\n  a\n\n-\n\n  b: 1\n", False),
    "empty-text-before-a-comment": ("k: |-\n  \n # c\nn: 1\n", False),
    "long-key-in-braces": (f'k: {{? ":{"x" * 130}": 1}}\n', False),
    "separator-at-the-end": ("a: 1\nk: |\n  b\u2028", True),
    "alias-of-a-date": ("k: &d 2026-10-23\nn: *d\n", True),
    "comment-of-the-next-item": ("k:\n- |\n  a\n- # note\n  b: 1\n- # more\n  b: 2\n", False),
    "items-after-an-empty-map": ("k: # note\n- {}\n- a\n- b\n- 5\nn: 1\n", False),
    "tag": ("!!str k: a\nn: {o: b}\n", True),
    "set": ("k: !!set {a, b}\n", True),
    "set-beside-a-text": ('k: !!set\n  ? a\n  ? b\nz: "a\\Nb"\n', False),
    "set-after-a-text": ('z: "a\\Nb"\nk: !!set\n  ? a\n  ? b\nn: 1\n', False),
    "set-with-a-null": ('k: !!set\n  ? null\n  ? b\nz: "a\\Nb"\n', False),
    "set-of-a-text-to-repair": (f"k: !!set\n  ? a\n  ? {'a' * 4090}  b c\n", False),
    "comment-of-the-item-after-a-comment": ("k:\n- |\n  a\n# b\n- # note\n  b: 1\n", True),
    "time-with-one-digit": ("k: 2026-10-23 1:00:00\nn: 2026-10-23 1:00:00.5 +2\n", False),
    "time-at-the-break": (f"k: [{'a' * 4070}, 2026-10-23  1:00:00, b]\nn: a\n", False),
    "times-at-many-breaks": (f"k: [{', '.join(['2026-10-23  10:00:00'] * 600)}]\n", False),
    "no-date": ("k: 2026-13-45\n", False),
    "time": ("k: 2026-10-23 10:00:00\nn: 2026-10-23\n", True),
    "literal": ("k: |  # note\n  a\n\n    b\n  c\n\n# more\nn: >-\n  d\n  e\n", True),
    "literal-that-keeps-its-end": ("k:\n- |+\n  a é\n\n\n- |2\n    b é\n", True),
}


@pytest.mark.parametrize("count", [1, 5, 17, 40, 300])
def test_a_comment_beside_a_text_stays_there_alone(count: int) -> None:
    source = "".join(
        f'- a: > # note {n}\n    b:\n    \tc\n  d: "x{n}"\n  e: ["y", 5]\n' for n in range(count)
    )
    written = _written(in_place(True), source)
    assert loads(written).data == loads(source).data
    lines = written.splitlines()
    assert [line for line in lines if "#" in line] == [
        f'- a: "b:\\n\\tc\\n" # note {n}' for n in range(count)
    ]
    assert len(lines) == 3 * count


def test_an_item_of_a_set_keeps_its_form_beside_a_text_with_quotes() -> None:
    source = '- !!set\n  ? a\n  ? b\n- [": b", c]\n- !!set\n  ? d\n'
    assert _written(in_place(), source) == source


def test_a_comment_of_a_list_with_a_tag_stays_when_the_file_is_written_again() -> None:
    source = "k: !foo # why\n  - a\n"
    before = _as_before(source, False, 4096)
    assert "# why" in before
    assert _written(in_place(), source + 'z: "a\\Nb"\n') == before + 'z: "a\\Nb"\n'


def test_a_comment_after_a_text_keeps_its_own_line() -> None:
    source = "k: > # why\n  a:\n  \tb\n# next\nn: 1\n"
    assert _written(in_place(), source) == 'k: "a:\\n\\tb\\n" # why\n# next\nn: 1\n'


def test_a_number_and_a_null_beside_a_text_with_quotes_stay_as_they_are() -> None:
    source = '- [5, ": b", 6]\n- [null, ": b", true]\n'
    assert _written(in_place(), source) == source


@pytest.mark.parametrize("before", [0, 6, 60])
@pytest.mark.parametrize("quotes", [False, True])
def test_only_the_text_that_does_not_read_gets_quotes(before: int, quotes: bool) -> None:
    """YAML gives no node of a list in brackets that does not read, so nothing says which text
    is the cause."""
    texts = [f"t{n}" for n in range(before)]
    listed = f"- [{', '.join([*texts, chr(34) + '? ' + chr(39) + 'a' + chr(34), 'b', '5'])}]\n"
    mapped = "- {" + "".join(f"{t}: 1, " for t in texts) + 'k: "? \'a", n: b}\n'
    source = "- 'a b'\n" + listed + mapped + "- c d\n"
    written = _written(in_place(quotes), source)
    assert written == (source if quotes else source.replace("'a b'", "a b"))


def test_a_text_after_a_time_at_the_break_comes_back_too() -> None:
    source = f'k: [{"a" * 4070}, 2026-10-23  10:00:00, b]\nn: "Rows\\Nread here."\nm: 2026-10-23\n'
    written = _written(in_place(), source)
    assert loads(written).data == loads(source).data
    assert written.splitlines()[-2:] == ['n: "Rows\\Nread here."', "m: 2026-10-23"]


@pytest.mark.parametrize("count", [2, 15, 200])
def test_a_file_with_many_places_that_do_not_read_is_repaired(count: int) -> None:
    source = "".join(f'- {{e: {n}, ":a": 2}}\n- [": b", \'5\', null]\n' for n in range(count))
    yaml = in_place()
    written = _written(yaml, source)
    assert loads(written).data == loads(source).data
    assert loads(_written(yaml, source)).data == loads(source).data
    if count == 2:
        assert written == source  # no other text gets quotes


def test_a_comment_that_yaml_reads_as_more_stays_as_it_was_written() -> None:
    """No quotes help there: the other texts keep their form, and the writer ends."""
    source = "k:\n- a\n- #\x85z\n" + "".join(f"- 'text {n}'\n" for n in range(50))
    assert _written(in_place(True), source) == _as_before(source, True, 4096)


@pytest.mark.parametrize("name", OTHER_FORMS)
def test_a_text_in_another_form_reads_back(name: str) -> None:
    source, right = OTHER_FORMS[name]
    for quotes in (False, True):
        written = _written(in_place(quotes), source)
        assert loads(written).data == loads(source).data
        assert re.findall("# [a-z]+", written) == re.findall("# [a-z]+", source)
        try:
            before = _as_before(source, quotes, 4096)
            came_back = loads(before).data == loads(source).data
        except ValueError:
            came_back = False
        if right or not quotes:  # with its quotes kept, a text can have come back right
            assert came_back == right
        if right:
            assert written == before
