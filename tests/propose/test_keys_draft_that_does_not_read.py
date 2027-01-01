"""``fact propose joins`` reads the pairs of ``drafts/<source>/keys.yaml``: a draft that it finds
and cannot use ends the command with one line, and what it could use before it still can."""

import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from factmodel import propose
from tests.propose.test_propose import _model, _propose

ENTRY = b"objects:\n- object: item\n"

LIBRARY_FAILS = "line 1, column 1: the file, a value or a key of it cannot be read as YAML ("
NOT_YAML = {
    "not-utf-8": (b"\xff", "the file is not UTF-8 text"),
    "tab": (b"objects:\n\t- object: item\n", "line 2, column 1: "),
    "repeated-key": (b"objects: []\nobjects: []\n", "line 2, column 1: "),
    "long-number": (b"n: " + b"9" * 5000 + b"\n", "line 1, column 4: "),
    "anchor-twice-then-tab": (b"a: &a 1\nb: &a 2\n\t- c\n", "line 3, column 1: "),
    # the YAML library ends these two in a KeyError and a TypeError of Python, without a place
    "tag": (b"n: !!bool x\n", LIBRARY_FAILS + "KeyError"),
    "key-that-is-a-list": (b"? - {a: b}\n: c\n", LIBRARY_FAILS + "TypeError"),
}
# An anchor name used twice reads. The YAML library warns of it, and no command prints that.
TWICE = b"objects:\n- &table\n  object: item\n- &table\n  object: nation\n"
NOT_A_PROPOSAL = {
    "anchor-twice-candidates-null": (
        TWICE + b"  candidates:\n",
        "`candidates` of entry 2 of `objects` is not a list",
    ),
    "top-list": (b"- a\n", "the top level is not a mapping"),
    "top-text": (b"hello\n", "the top level is not a mapping"),
    "objects-number": (b"objects: 5\n", "`objects` is not a list"),
    "objects-null": (b"objects:\n", "`objects` is not a list"),
    "objects-text": (b"objects: item\n", "`objects` is not a list"),
    "objects-mapping": (b"objects: {item: 1}\n", "entry 1 of `objects` is not a mapping"),
    "entry-text": (b"objects:\n- item\n", "entry 1 of `objects` is not a mapping"),
    "no-object": (b"objects:\n- candidates: []\n", "entry 1 of `objects` has no `object`"),
    "object-long-number": (
        b"objects:\n- object: 0x" + b"f" * 5000 + b"\n",
        "`object` of entry 1 of `objects` is not a table name",
    ),
    "candidates-null": (
        ENTRY + b"  candidates:\n",
        "`candidates` of entry 1 of `objects` is not a list",
    ),
    "candidate-text": (
        ENTRY + b"  candidates: [i_seq]\n",
        "entry 1 of `candidates` of entry 1 of `objects` is not a mapping",
    ),
    "no-fields": (
        ENTRY + b"  candidates:\n  - row_count: 5\n",
        "entry 1 of `candidates` of entry 1 of `objects` has no `fields`",
    ),
    "fields-number": (
        ENTRY + b"  candidates:\n  - fields: 5\n",
        "`fields` of entry 1 of `candidates` of entry 1 of `objects` is not a list",
    ),
    "fields-null": (
        ENTRY + b"  candidates:\n  - fields:\n",
        "`fields` of entry 1 of `candidates` of entry 1 of `objects` is not a list",
    ),
    "pair-of-lists": (
        ENTRY + b"  candidates:\n  - fields: [[i_nationkey], [i_seq]]\n",
        "a pair of 'item' holds an entry that is not a column name",
    ),
}
CASES = NOT_YAML | NOT_A_PROPOSAL


def _stopped(done: Any, why: str) -> None:
    assert done.exit_code == 1, done.output
    assert isinstance(done.exception, SystemExit), repr(done.exception)
    assert done.stdout == ""
    (line,) = done.stderr.splitlines()
    assert line.startswith(f"the keys draft drafts/shop/keys.yaml does not read: {why}")
    assert not why.startswith(LIBRARY_FAILS) or "(fix: " in line
    assert line.endswith("; mend the file, or remove it and run `fact propose keys` again")


@pytest.mark.parametrize("case", CASES)
def test_joins_stop_on_a_keys_draft_that_cannot_be_used(
    case: str, tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch)
    keys, joins = (root / "drafts" / "shop" / name for name in ("keys.yaml", "joins.yaml"))
    text, why = CASES[case]
    keys.parent.mkdir(parents=True, exist_ok=True)
    keys.write_bytes(text)
    _stopped(_propose(root, "joins"), why)
    assert not joins.exists()
    # the draft of an earlier run stays as it was
    keys.unlink()
    assert _propose(root, "joins").exit_code == 0
    before = joins.read_bytes()
    keys.write_bytes(text)
    _stopped(_propose(root, "joins"), why)
    assert keys.read_bytes() == text and joins.read_bytes() == before


def test_joins_print_one_line_beside_an_anchor_used_twice(tmp_path: Path, monkeypatch: Any) -> None:
    """A process of its own: pytest takes the warnings of the test process, and typer's runner
    does not see them. No warning of the YAML library is printed: not for a draft that is used,
    and not for another file of the model, also when the command stops for another reason."""
    root = _model(tmp_path, monkeypatch)
    keys = root / "drafts" / "shop" / "keys.yaml"
    keys.parent.mkdir(parents=True, exist_ok=True)

    def run(*extra: str) -> Any:
        code = "from factmodel.cli import app; app()"
        args = ["propose", "joins", "--root", str(root), "--source", "shop"]
        return subprocess.run(
            [sys.executable, "-c", code, *args, *extra],
            capture_output=True,
            text=True,
            check=False,
            env={k: v for k, v in os.environ.items() if k != "PYTHONWARNINGS"},
        )

    def stops(text: bytes) -> None:
        keys.write_bytes(text)
        done = run()
        assert (done.returncode, done.stdout) == (1, "")
        (line,) = done.stderr.splitlines()
        assert line.startswith("the keys draft drafts/shop/keys.yaml does not read: ")

    stops(TWICE + b"  candidates:\n")
    stops(b"a: &a 1\nb: &a 2\n\t- c\n")
    keys.write_bytes(TWICE)
    done = run()
    assert (done.returncode, done.stderr) == (0, "")
    source = root / "sources" / "shop.yaml"
    text = source.read_text(encoding="utf-8")
    twice = text.replace("title: Shop", "title: &a Shop").replace("id: shop", "id: &a shop")
    assert twice.count("&a") == 2
    source.write_text(twice, encoding="utf-8")
    stops(b"objects:\n")
    # this one is found only while the pairs are measured
    stops(ENTRY + b"  candidates:\n  - fields: [[i_nationkey], [i_seq]]\n")
    keys.write_bytes(b"")
    done = run()
    assert (done.returncode, done.stderr) == (0, "")
    done = run("--snapshot", str(root / "gone.yaml"))
    assert done.returncode == 1
    (line,) = done.stderr.splitlines()
    assert "there is no such file" in line


def test_joins_stop_on_a_keys_draft_that_cannot_be_opened(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch)
    keys = root / "drafts" / "shop" / "keys.yaml"
    keys.parent.mkdir(parents=True, exist_ok=True)
    keys.write_text("objects: []\n", encoding="utf-8")

    def refused(path: Path) -> Any:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr("factmodel.cli.load", refused)
    _stopped(_propose(root, "joins"), "the file cannot be opened (Permission denied)")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]\n",
        "objects: []\nkind: proposal\nnamed: 5\n",
        "objects: {}\n",
        "objects:\n- object: item\n",
        "objects: !!str ''\n",
        "objects:\n- object: item\n  candidates:\n  - fields: !!str i_seq\n",
        "objects:\n- object: gone\n  candidates:\n  - fields: [[a], b]\n",
        "objects:\n- object: gone\n  candidates:\n  - fields: [a, b]\n",
        "objects:\n- object: item\n  candidates:\n  - fields: [a, b]\n  - fields: i_seq\n",
    ],
)
def test_joins_go_on_with_a_keys_draft_that_adds_no_pair(
    text: str, tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch)
    keys, joins = (root / "drafts" / "shop" / name for name in ("keys.yaml", "joins.yaml"))
    assert _propose(root, "joins").exit_code == 0
    without = joins.read_bytes()
    joins.unlink()
    keys.write_text(text, encoding="utf-8")
    done = _propose(root, "joins")
    assert done.exit_code == 0 and done.stderr == "", done.output
    assert joins.read_bytes() == without


def test_a_keys_draft_that_is_a_folder_or_a_dead_link_counts_as_absent(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch)
    keys = root / "drafts" / "shop" / "keys.yaml"
    keys.mkdir(parents=True)
    assert _propose(root, "joins").exit_code == 0
    keys.rmdir()
    keys.symlink_to(tmp_path / "gone.yaml")
    assert _propose(root, "joins").exit_code == 0


def test_a_pair_that_is_not_tried_stops_nothing(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch, "CREATE TABLE picture (p BLOB, q BLOB);")
    keys = root / "drafts" / "shop" / "keys.yaml"
    keys.parent.mkdir(parents=True, exist_ok=True)
    keys.write_text(
        "objects:\n- object: picture\n  candidates:\n  - fields: [[p], [q]]\n", encoding="utf-8"
    )
    done = _propose(root, "joins")
    assert done.exit_code == 0, done.output
    # the table of the pair is gone from the database, so none of its columns is measured
    keys.write_text(
        "objects:\n- object: item\n  candidates:\n  - fields: [[p], [q]]\n", encoding="utf-8"
    )
    with sqlite3.connect(tmp_path / "shop.db") as conn:
        conn.execute("DROP TABLE item")
    done = _propose(root, "joins")
    assert done.exit_code == 0, done.output


def test_keys_from_document_keeps_the_pairs() -> None:
    doc = {"objects": [{"object": "t", "candidates": [{"fields": ["a", "b"]}, {"fields": ["c"]}]}]}
    assert propose.keys_from_document(doc) == {"t": [["a", "b"], ["c"]]}
    assert propose.keys_from_document(None) == {}


@pytest.mark.parametrize("case", ["denied", "long"])
def test_joins_keep_the_draft_when_the_keys_lookup_fails(
    tmp_path: Path, monkeypatch: Any, case: str
) -> None:
    root = _model(tmp_path, monkeypatch)
    keys = root / "drafts" / "shop" / "keys.yaml"
    keys.parent.mkdir(parents=True, exist_ok=True)
    joins = keys.with_name("joins.yaml")
    joins.write_bytes(b"earlier draft\n")
    if case == "long":
        keys.symlink_to("x" * 300)
        reason = "File name too long"
    else:
        reason = "Permission denied"
        keys.write_text("objects: []\n", encoding="utf-8")
        original = Path.stat

        def lookup(path: Path, **kwargs: Any) -> os.stat_result:
            if path == keys:
                raise PermissionError(13, reason, str(path))
            return original(path, **kwargs)

        monkeypatch.setattr(Path, "stat", lookup)

    _stopped(_propose(root, "joins"), f"the file cannot be opened ({reason})")
    assert joins.read_bytes() == b"earlier draft\n"


def test_joins_ignore_a_long_link_beside_the_keys_draft(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch)
    notes = root / "drafts" / "shop" / "notes.yaml"
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.symlink_to("x" * 300)
    assert _propose(root, "joins").exit_code == 0
    keys = notes.with_name("keys.yaml")
    keys.symlink_to(keys.name)
    assert _propose(root, "joins").exit_code == 0
