"""D-085: the gate holds a cited record against the probe of the fact as it is now.

A generated probe file says which generator wrote it. With the mark of the running one, a file
that differs from what ``fact probe generate`` makes now is the probe of a fact that changed, so
the verdict does not wait for the next generation. With another mark or none, nothing says
whether the fact or the generator changed, and the record is held against the file.
"""

import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import sqlglot
import yaml

from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import inspect_model, load_model
from factmodel.model.types import Entity, Layer, Probe
from factmodel.probes import GENERATED_HEADER, RUNNING, build, fingerprint, generate
from tests.gate.test_layers import _edit
from tests.model.helpers import dump
from tests.probes.test_join_that_compares_nothing import _cli
from tests.probes.test_join_without_an_equality import STATES, _tree

ROOT = Path(__file__).parents[2]
FIXED = ROOT / "tests" / "fixtures" / "generated-probes"
TRACK = "physical/entities/track.yaml"
JOIN = "  join: track.GenreId = genre.GenreId\n"
MEDIA = "  join: track.MediaTypeId = genre.GenreId\n"
AND_0 = "  join: track.GenreId = genre.GenreId AND 0\n"
RANGE = "  join: track.GenreId >= genre.GenreId\n"
BOUND = f"{JOIN}  expected:\n    orphans_left: 1\n    reason: One track is known to have none.\n"
KEY = "  primary:\n  - TrackId\n"
MATCH, FAN = "ev-join-match-track-to-genre-2026-10-23", "ev-fan-out-track-to-genre-2026-10-23"
KEYS = "ev-key-duplicates-track-2026-10-23"
MATCH_FILE = "probes/join-match-track-to-genre.yaml"
FAN_FILE = "probes/fan-out-track-to-genre.yaml"
KEY_FILE = "probes/key-duplicates-track.yaml"
RECORD = "evidence/probes/join-match-track-to-genre@2026-10-23.yaml"
CITED = f"  - {FAN}\n  - {MATCH}\n"
COPY = (
    f"- key: to_genre\n  to: genre\n{AND_0}  meaning: The genre of the track, a second time.\n"
    f"  mechanism: declared_fk\n  cardinality: many_to_one\n  evidence:\n{CITED}"
)
# the words of the line for a file that was not used, and for one that was
BY_NOW = "were judged against the probe the command writes now"
BY_EACH = "were judged against each probe the command writes now"
BY_FILE = "were judged against the file"


def _chinook(tmp_path: Path) -> Path:
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    return root


def _mark(root: Path, how: str) -> None:
    """The key ``generator`` of each generated file: as it is, taken out, or of another release."""
    for path in sorted((root / "probes").glob("*.yaml")) if how != "running" else ():
        text = path.read_text(encoding="utf-8")
        assert text.startswith(GENERATED_HEADER)
        new = "" if how == "none" else r"\g<1>2\n\g<2>"
        text, count = re.subn(r"(generator:\n  revision: )\d+\n(  sqlglot: .*\n)", new, text)
        assert count == 1
        path.write_text(text, encoding="utf-8")


def _stage(root: Path) -> tuple[list[str], list[str]]:
    """The record of each issue of the stage, which all are ``probe_changed``, and its
    ``not checked`` lines. The gate writes nothing."""
    before = _tree(root)
    (stage,) = run_gate(root, only="evidence").stages
    assert _tree(root) == before
    assert {issue.code for issue in stage.issues} <= {"probe_changed"}
    assert {issue.file for issue in stage.issues} <= {TRACK}
    return sorted(i.message.split()[1] for i in stage.issues), [str(n) for n in stage.not_checked]


def _restore(root: Path) -> None:
    _edit(root, JOIN, AND_0, TRACK)
    _cli("probe", "generate", "--root", str(root))
    _edit(root, AND_0, JOIN, TRACK)


def _by_hand(root: Path) -> None:
    _edit(root, f"{GENERATED_HEADER}\n", "", MATCH_FILE)
    _edit(root, JOIN, MEDIA, TRACK)


def _change(old: str, new: str) -> Callable[[Path], None]:
    return lambda root: _edit(root, old, new, TRACK)


BOTH, FILES = [FAN, MATCH], [FAN_FILE, MATCH_FILE]
# each change, the records that fail, and the files that differ before a full generation
CASES: dict[str, tuple[Callable[[Path], None], list[str], list[str]]] = {
    "none": (lambda root: None, [], []),
    "another field": (_change(JOIN, MEDIA), [MATCH], [MATCH_FILE]),
    "and 0": (_change(JOIN, AND_0), BOTH, FILES),
    "range": (_change(JOIN, RANGE), BOTH, FILES),
    "key": (_change(KEY, KEY.replace("TrackId", "GenreId")), [KEYS], [KEY_FILE]),
    "bound": (_change(JOIN, BOUND), [MATCH], [MATCH_FILE]),
    "restored": (_restore, [], FILES),
    "two after": (_change(CITED, CITED + COPY), sorted(BOTH * 2), FILES),
    "two before": (
        _change("- key: to-genre\n", f"{COPY}- key: to-genre\n"),
        sorted(BOTH * 2),
        FILES,
    ),
    "key off": (_change(KEY, "  primary: []\n"), [], []),
    "by hand": (_by_hand, [], []),
}


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("case", CASES)
def test_the_verdict_does_not_wait_for_a_generation(tmp_path: Path, case: str, state: str) -> None:
    change, records, files = CASES[case]
    root = _chinook(tmp_path)
    change(root)
    STATES[state](root)
    failed, lines = _stage(root)
    assert failed == records
    two = case.startswith("two")  # one file cannot hold both probes, so a generation ends nothing
    written = state == "full" or (state == "volatile" and case == "key")
    expected = files if two or not written else []
    assert [line.split(": ")[1] for line in lines] == expected
    assert all((BY_EACH if two else BY_NOW) in line for line in lines)
    assert all("fact probe generate" in line for line in lines)


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("how", ["none", "other"])
@pytest.mark.parametrize("case", ["another field", "key", "restored", "two before"])
def test_a_file_of_another_generator_is_held_as_before(
    tmp_path: Path, case: str, how: str, state: str
) -> None:
    change, records, files = CASES[case]
    root = _chinook(tmp_path)
    _mark(root, how)
    change(root)
    STATES[state](root)
    failed, lines = _stage(root)
    written = state == "full" or (state == "volatile" and case == "key")
    assert failed == (records if written else [])
    two = case == "two before"
    assert [line.split(": ")[1] for line in lines] == (files if two or not written else [])
    words = BY_NOW if case == "restored" else BY_EACH if written else BY_FILE
    assert all(words in line for line in lines)


def test_the_command_writes_the_mark(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _mark(root, "none")
    hand = _tree(root)[KEY_FILE].decode().removeprefix(f"{GENERATED_HEADER}\n")
    volatile, plain = root.parent / "volatile", root.parent / "plain"
    shutil.copytree(root, volatile)
    shutil.copytree(root, plain)

    assert "57 probes, 57 written, 0 facts skipped" in _cli(
        "probe", "generate", "--root", str(root)
    )
    held = {path.name: load(path).data for path in (root / "probes").glob("*.yaml")}
    assert len(held) == 57
    assert all(doc["generator"] == RUNNING.model_dump() for doc in held.values())
    assert "57 probes, 0 written, 0 facts skipped" in _cli("probe", "generate", "--root", str(root))

    _cli("probe", "generate", "--set", "volatile", "--root", str(volatile))
    for path in (volatile / "probes").glob("*.yaml"):
        doc = load(path).data
        assert ("generator" in doc) is bool(doc.get("volatile"))

    (plain / KEY_FILE).write_text(hand, encoding="utf-8")
    _cli("probe", "generate", "--root", str(plain))
    assert (plain / KEY_FILE).read_text(encoding="utf-8") == hand


def test_the_mark_names_the_sqlglot_that_runs() -> None:
    """In a process of its own: ``tests/conftest.py`` may set the mark for the others."""
    code = "from factmodel.probes import RUNNING; print(RUNNING.revision, RUNNING.sqlglot)"
    run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    version = sqlglot.__version__
    assert run.stdout.split() == [str(RUNNING.revision), version]


def test_the_examples_name_the_locked_sqlglot() -> None:
    """After a new version in ``uv.lock``, generate the probes of the three examples again."""
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("needs git")
    # the committed lock: the job ``fresh`` writes the newest versions into the file
    show = ["git", "-C", str(ROOT), "show", "HEAD:uv.lock"]
    lock = tomllib.loads(subprocess.run(show, capture_output=True, check=True).stdout.decode())
    (locked,) = [package["version"] for package in lock["package"] if package["name"] == "sqlglot"]
    assert RUNNING.sqlglot == locked  # tests/conftest.py takes it from the examples


@pytest.mark.parametrize("name", ["chinook", "qcew", "tpch"])
def test_the_examples_hold_the_mark_and_differ_in_nothing(name: str) -> None:
    root = ROOT / "examples" / name
    for path in (root / "probes").glob("*.yaml"):
        generated = path.read_text(encoding="utf-8").startswith(GENERATED_HEADER)
        mark = load(path).data.get("generator")
        assert mark == (RUNNING.model_dump() if generated else None), path
    assert _stage(root) == ([], [])


GOOD = {"revision": 1, "sqlglot": "30.24.0"}


@pytest.mark.parametrize(
    ("mark", "loads"),
    [
        (None, True),
        (GOOD, True),
        (GOOD | {"revision": 0}, False),
        (GOOD | {"revision": 1.5}, False),
        (GOOD | {"revision": True}, False),
        (GOOD | {"revision": "1"}, False),
        (GOOD | {"sqlglot": ""}, False),
        (GOOD | {"by": "me"}, False),
        ({"revision": 1}, False),
        ({"sqlglot": "30.24.0"}, False),
        ({}, False),
    ],
)
def test_the_key_is_optional_and_holds_two_values(
    tmp_path: Path, mark: dict[str, Any] | None, loads: bool
) -> None:
    root = _chinook(tmp_path)
    doc = load(root / MATCH_FILE).data
    doc.pop("generator")
    before = fingerprint(Probe.model_validate(doc))
    if mark is not None:
        doc["generator"] = mark
    (root / MATCH_FILE).write_text(f"{GENERATED_HEADER}\n{dump(doc)}", encoding="utf-8")
    found = [i for i in inspect_model(root).issues if i.file == MATCH_FILE]
    assert {i.stage for i in found} == (set() if loads else {"schema"})
    if loads:
        assert fingerprint(Probe.model_validate(doc)) == before


def test_a_dialect_nobody_knows_stops_the_comparison_and_not_the_gate(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _edit(root, JOIN, MEDIA, TRACK)
    source = root / "sources/chinook-pg.yaml"
    source.write_text(source.read_text(encoding="utf-8") + "dialect: nosuchdialect\n", "utf-8")
    failed, (line,) = _stage(root)
    assert failed == []
    assert "dialect 'nosuchdialect' is not one sqlglot knows" in line


def test_any_other_error_of_the_command_stops_the_comparison_and_not_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*args: object) -> None:
        raise RuntimeError("no\nquery")

    root = _chinook(tmp_path)
    _edit(root, JOIN, MEDIA, TRACK)
    monkeypatch.setattr(build, "row_count", fails)
    failed, (line,) = _stage(root)
    assert failed == [] and "they cannot be made: no query;" in line


def test_the_gate_judges_beside_a_folder_named_like_a_probe(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _edit(root, JOIN, MEDIA, TRACK)
    (root / "probes/x.yaml").mkdir()
    failed, (line,) = _stage(root)
    assert failed == [MATCH] and BY_NOW in line


@pytest.mark.parametrize("draft", [None, b"# manual draft\n", b"\xff\xfe"])
def test_a_draft_decides_nothing(tmp_path: Path, draft: bytes | None) -> None:
    """``probes/`` may be a link into ``drafts/``, which the gate does not read."""
    root = _chinook(tmp_path)
    _edit(root, JOIN, MEDIA, TRACK)
    (root / "probes").rename(root / "checks")
    (root / "drafts/probes").mkdir(parents=True)
    (root / "probes").symlink_to("drafts/probes", target_is_directory=True)
    if draft is not None:
        (root / MATCH_FILE).write_bytes(draft)
    failed, (line,) = _stage(root)
    assert failed == [MATCH]
    assert line.startswith("not checked: checks/join-match-track-to-genre.yaml: ")
    assert BY_NOW in line


@pytest.mark.parametrize("more", [" - edited locally", " by hand", "  ", "s", None])
def test_only_the_whole_first_line_makes_a_file_a_generated_one(
    tmp_path: Path, more: str | None
) -> None:
    """A file written by hand keeps its text and its key, and the gate does not read the key."""
    root = _chinook(tmp_path)
    new = "" if more is None else f"{GENERATED_HEADER}{more}\n"
    _edit(root, f"{GENERATED_HEADER}\n", new, MATCH_FILE)
    _edit(root, JOIN, MEDIA, TRACK)
    before = (root / MATCH_FILE).read_bytes()
    assert b"generator:" in before
    assert _stage(root) == ([], [])
    out = _cli("probe", "generate", "--root", str(root))
    assert f"kept {MATCH_FILE}: written by hand" in out
    assert (root / MATCH_FILE).read_bytes() == before
    assert _stage(root) == ([], [])


def test_a_link_to_a_folder_of_the_model_keeps_what_the_command_keeps(tmp_path: Path) -> None:
    """The command finds the file written by hand through the link, and the gate finds it too."""
    root = _chinook(tmp_path)
    _edit(root, JOIN, MEDIA, TRACK)
    (root / "probes").rename(root / "checks")
    (root / "probes").symlink_to("checks", target_is_directory=True)
    (root / "other").mkdir()
    live = root / "checks/join-match-track-to-genre.yaml"
    live.rename(root / "other/genre.yaml")
    assert _stage(root)[0] == [MATCH]
    text = (root / "other/genre.yaml").read_text(encoding="utf-8")
    text = text.removeprefix(f"{GENERATED_HEADER}\n")
    text = text.replace("id: join-match-track-to-genre\n", "id: mine\n")
    live.write_text(text.replace("fact: track.to-genre\n", "fact: track.to-album\n"), "utf-8")
    assert _stage(root) == ([], [])


def test_other_words_beside_the_header_end_probe_gone_too(tmp_path: Path) -> None:
    """D-076, item 1.3: a record of a probe written by hand gets no ``probe_gone``."""
    root = _chinook(tmp_path)
    _edit(root, JOIN, f"{JOIN[:-1]} AND track.TrackId = track.AlbumId\n", TRACK)
    (stage,) = run_gate(root, only="evidence").stages
    assert [issue.code for issue in stage.issues] == ["probe_gone"] * 2
    for name in (MATCH_FILE, FAN_FILE):
        _edit(root, f"{GENERATED_HEADER}\n", f"{GENERATED_HEADER} - edited locally\n", name)
    assert _stage(root) == ([], [])


def test_a_header_with_windows_line_ends_is_the_header(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _edit(root, JOIN, MEDIA, TRACK)
    path = root / MATCH_FILE
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert _stage(root)[0] == [MATCH]


def test_another_sqlglot_alone_is_another_generator(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _edit(root, f"  sqlglot: {RUNNING.sqlglot}\n", "  sqlglot: 0.0.1\n", MATCH_FILE)
    assert _stage(root) == ([], [])
    _edit(root, JOIN, AND_0, TRACK)
    failed, lines = _stage(root)
    assert failed == [FAN]
    assert [BY_NOW in line for line in lines] == [True, False] and BY_FILE in lines[1]


def test_the_gate_prints_no_warning_of_sqlglot(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = _chinook(tmp_path)
    _edit(root, JOIN, "  join: track.GenreId = JSON_EXTRACT(genre.GenreId, '$.a[*]')\n", TRACK)
    assert _stage(root)[0] == BOTH
    assert not [r for r in caplog.records if r.name == "sqlglot"]


def test_a_file_that_does_not_load_gets_no_line(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _edit(root, JOIN, MEDIA, TRACK)
    _edit(root, "probe_kind: fan_out", "probe_kind: no_kind", FAN_FILE)
    assert _stage(root) == ([], [])
    assert not run_gate(root).passed


def test_a_file_in_another_folder_is_named_where_it_stands(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _edit(root, JOIN, MEDIA, TRACK)
    (root / "checks").mkdir()
    (root / MATCH_FILE).rename(root / "checks/genre.yaml")
    failed, (line,) = _stage(root)
    assert failed == [MATCH] and line.startswith("not checked: checks/genre.yaml: ")


def test_a_file_the_command_keeps_under_another_id_is_not_judged(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _edit(root, "id: join-match-track-to-genre\n", "id: my-genre\n", MATCH_FILE)
    _edit(root, "probe: join-match-track-to-genre\n", "probe: my-genre\n", RECORD)
    _edit(root, JOIN, MEDIA, TRACK)
    assert _stage(root) == ([], [])


def test_only_a_file_that_a_live_citation_names_gets_a_line(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _edit(root, JOIN, MEDIA, TRACK)
    retracted = root.parent / "retracted"
    shutil.copytree(root, retracted)
    _edit(root, f"  - {MATCH}\n", "", TRACK)
    assert _stage(root) == ([], [])
    doc = load(retracted / RECORD).data
    doc["records"][0]["status"] = "retracted"
    (retracted / RECORD).write_text(dump(doc), encoding="utf-8")
    assert _stage(retracted) == ([], [])


def test_a_record_without_a_fingerprint_keeps_its_standing(tmp_path: Path) -> None:
    """D-033, item 6, and D-041, with the probe made in memory in the place of the file."""
    root = _chinook(tmp_path)
    _edit(root, JOIN, MEDIA, TRACK)
    doc = load(root / RECORD).data
    (record,) = doc["records"]
    stamp = record.pop("probe_fingerprint")
    (root / RECORD).write_text(dump(doc), encoding="utf-8")
    failed, lines = _stage(root)
    assert failed == [] and len(lines) == 1

    second = record | {"id": f"{MATCH}-2", "probe_fingerprint": stamp, "data_quality": "synthetic"}
    doc["records"].append(second)
    (root / RECORD).write_text(dump(doc), encoding="utf-8")
    assert _stage(root)[0] == [MATCH]


def test_a_citation_of_the_probe_as_it_is_now_answers_for_the_older_one(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _edit(root, JOIN, MEDIA, TRACK)
    scratch = root.parent / "scratch"
    shutil.copytree(root, scratch)
    _cli("probe", "generate", "--root", str(scratch))
    doc = load(root / RECORD).data
    now = fingerprint(load_model(scratch).probes["join-match-track-to-genre"])
    doc["records"].append(doc["records"][0] | {"id": f"{MATCH}-2", "probe_fingerprint": now})
    (root / RECORD).write_text(dump(doc), encoding="utf-8")
    _edit(root, CITED, f"{CITED}  - {MATCH}-2\n", TRACK)
    failed, lines = _stage(root)
    assert failed == [] and len(lines) == 1


def test_a_query_with_other_words_has_another_revision() -> None:
    """The gate takes a file with the running mark and another fingerprint for the probe of a
    changed fact. A release that words a query in another way and keeps the revision would fail
    each model that did not change."""
    model = yaml.safe_load((FIXED / "model.yaml").read_text(encoding="utf-8"))
    entities = {doc["id"]: Entity.model_validate(doc) for doc in model["entities"]}
    layer = Layer.model_validate(model["layer"])
    docs, skipped = generate(entities, {}, model["sources"], layers={layer.id: layer})
    assert not skipped
    assert {doc["probe_kind"] for doc in docs} == set(build.METRICS)
    made = {
        "revision": RUNNING.revision,
        "fingerprints": {doc["id"]: fingerprint(Probe.model_validate(doc)) for doc in docs},
    }
    held = yaml.safe_load((FIXED / "fingerprints.yaml").read_text(encoding="utf-8"))
    assert made == held, (
        "a generated query or bound changed: raise REVISION in src/factmodel/probes/__init__.py "
        "and write the new fingerprints and the revision into "
        "tests/fixtures/generated-probes/fingerprints.yaml. When only the version of sqlglot in "
        "uv.lock changed them, write the fingerprints; the revision may stay. They are now:\n"
        + yaml.safe_dump(made, sort_keys=False, width=200)
    )
