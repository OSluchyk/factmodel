"""D-076: a join that is not an equality between its two ends keeps no measurement of its probes.

The gate compared a cited record with the probe file of the model. Such a join gets no probe, so
its old measurement stood while the old file was there, and for good once it was removed.
"""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import LoadIssue, inspect_model, load_model
from factmodel.model.types import Relationship
from factmodel.probes import GENERATED_HEADER, NO_EQUALITY, generate, no_equality, probe_id
from tests.gate.test_layers import _edit
from tests.model.helpers import dump
from tests.probes.test_join_that_compares_nothing import _chinook, _cli, runner
from tests.probes.test_old_generated_probes import ONE_SIDED

ROOT = Path(__file__).parents[2]
TRACK = "physical/entities/track.yaml"
GENRE = "track.GenreId = genre.GenreId"
OTHER_FIELD = "track.MediaTypeId = genre.GenreId"
MATCH = "ev-join-match-track-to-genre-2026-10-23"
FAN = "ev-fan-out-track-to-genre-2026-10-23"
CITED = f"  - ev-track-to-genre\n  - {FAN}\n  - {MATCH}\n"
COPY = f"""- key: to_genre
  to: genre
  join: {GENRE}
  meaning: The genre of the track, a second time.
  mechanism: declared_fk
  cardinality: many_to_one
  evidence:
"""

# the last command that wrote the probe files after a change of the model, or none
STATES: dict[str, Callable[[Path], object]] = {
    "none": lambda root: None,
    "volatile": lambda root: _cli("probe", "generate", "--set", "volatile", "--root", str(root)),
    "full": lambda root: _cli("probe", "generate", "--root", str(root)),
}
each_state = pytest.mark.parametrize("state", STATES)


def _issues(root: Path) -> tuple[LoadIssue, ...]:
    (stage,) = run_gate(root, only="evidence").stages
    return stage.issues


def _named(root: Path) -> list[tuple[str, str, str]]:
    """(code, file, record) of each issue of the stage."""
    return sorted((i.code, i.file, i.message.split()[1]) for i in _issues(root))


BOTH = [("probe_gone", TRACK, FAN), ("probe_gone", TRACK, MATCH)]


def _tree(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _relationship(root: Path, key: str, change: Callable[[dict[str, Any]], object]) -> None:
    path = root / TRACK
    doc = load(path).data
    change(next(r for r in doc["relationships"] if r["key"] == key))
    path.write_text(dump(doc), encoding="utf-8")


def _header_off(root: Path, *names: str) -> None:
    for name in names:
        _edit(root, f"{GENERATED_HEADER}\n", "", f"probes/{name}-track-to-genre.yaml")


@each_state
@pytest.mark.parametrize("join", [ONE_SIDED, "TRACK.GenreId = GENRE.GenreId"])
def test_such_a_join_does_not_keep_its_measurements(tmp_path: Path, state: str, join: str) -> None:
    root = _chinook(tmp_path, GENRE)
    _edit(root, f"join: {GENRE}", f"join: {join}", TRACK)
    STATES[state](root)
    before = _tree(root)
    issues = _issues(root)
    assert _named(root) == BOTH
    assert _tree(root) == before
    skipped = f"skipped track.to-genre: {NO_EQUALITY}"
    assert skipped in _cli("probe", "generate", "--root", str(root))
    line = (root / TRACK).read_text(encoding="utf-8").split("  - ev-track-to-genre")[0].count("\n")
    for issue in issues:
        assert issue.line == line
        assert NO_EQUALITY in issue.message
        assert issue.hint == "remove the citation; the record itself stays"


@each_state
def test_a_join_that_changed_before_has_no_other_issue(tmp_path: Path, state: str) -> None:
    """The file on disk is then the one of the join between the two."""
    root = _chinook(tmp_path, OTHER_FIELD)
    STATES["full"](root)
    assert _named(root) == [("probe_changed", TRACK, MATCH)]
    _edit(root, f"join: {OTHER_FIELD}", f"join: {ONE_SIDED}", TRACK)
    STATES[state](root)
    assert _named(root) == BOTH


@each_state
def test_taking_the_citations_off_ends_the_failure(tmp_path: Path, state: str) -> None:
    root = _chinook(tmp_path, ONE_SIDED)
    _edit(root, CITED, "  - ev-track-to-genre\n", TRACK)
    STATES[state](root)
    assert _issues(root) == ()


@each_state
def test_a_probe_written_by_hand_speaks_for_its_own_id(tmp_path: Path, state: str) -> None:
    root = _chinook(tmp_path, ONE_SIDED)
    _header_off(root, "join-match")
    STATES[state](root)
    assert _named(root) == [("probe_gone", TRACK, FAN)]


@each_state
def test_two_probes_written_by_hand_keep_both_records(tmp_path: Path, state: str) -> None:
    root = _chinook(tmp_path, ONE_SIDED)
    _header_off(root, "join-match", "fan-out")
    STATES[state](root)
    assert _issues(root) == ()


def test_a_probe_written_by_hand_is_known_by_its_id(tmp_path: Path) -> None:
    """Its file may have another name and stand outside ``probes/``."""
    root = _chinook(tmp_path, ONE_SIDED)
    _header_off(root, "join-match")
    (root / "mine").mkdir()
    (root / "probes/join-match-track-to-genre.yaml").rename(root / "mine/genre.yaml")
    assert _named(root) == [("probe_gone", TRACK, FAN)]


@each_state
@pytest.mark.parametrize("cited", [False, True], ids=["not cited there", "cited there too"])
def test_a_relationship_with_the_same_probe_ids_does_not_count(
    tmp_path: Path, state: str, cited: bool
) -> None:
    """``to-genre`` and ``to_genre`` give the same IDs; the issues stand at the first list."""
    root = _chinook(tmp_path, ONE_SIDED)
    of_the_copy = CITED if cited else "  - ev-track-to-genre\n"
    _edit(root, CITED, CITED + COPY + of_the_copy, TRACK)
    STATES[state](root)
    assert _named(root) == BOTH
    text = (root / TRACK).read_text(encoding="utf-8")
    end = text[: text.index("- key: to_genre")].count("\n")
    assert all(issue.line <= end for issue in _issues(root))


@each_state
def test_a_relationship_that_inherits_its_citations_is_named_where_it_stands(
    tmp_path: Path, state: str
) -> None:
    """A YAML merge gives it the ``evidence`` of another relationship, and no line of its own."""
    root = _chinook(tmp_path, GENRE)
    _edit(root, "- key: to-genre\n", "- &link\n  key: to_genre\n", TRACK)
    heir = f"- <<: *link\n  key: to-genre\n  join: {ONE_SIDED}\n"
    _edit(root, CITED, CITED + heir, TRACK)
    STATES[state](root)
    assert _named(root) == BOTH
    text = (root / TRACK).read_text(encoding="utf-8")
    line = text[: text.index("- <<: *link")].count("\n") + 1
    assert {(issue.line, issue.column) for issue in _issues(root)} == {(line, 3)}


def test_the_gate_reads_no_probe_file_that_is_not_of_the_model(tmp_path: Path) -> None:
    """``probes/`` may be a link into ``drafts/``, which the gate does not read."""
    root = _chinook(tmp_path, ONE_SIDED)
    _header_off(root, "join-match", "fan-out")
    kept = root / "drafts" / "probes"
    kept.parent.mkdir(exist_ok=True)
    (root / "probes").rename(kept)
    (root / "probes").symlink_to(kept, target_is_directory=True)
    broken = kept / "broken.yaml"
    broken.write_bytes(b"\xff\xfe")
    assert _named(root) == BOTH


@each_state
def test_a_citation_on_another_relationship_is_not_judged(tmp_path: Path, state: str) -> None:
    root = _chinook(tmp_path, ONE_SIDED)
    _edit(root, CITED, "  - ev-track-to-genre\n" + COPY + CITED, TRACK)
    STATES[state](root)
    assert _issues(root) == ()


@each_state
def test_a_record_without_a_fingerprint_fails_the_same_way(tmp_path: Path, state: str) -> None:
    root = _chinook(tmp_path, ONE_SIDED)
    for name in ("join-match", "fan-out"):
        path = root / f"evidence/probes/{name}-track-to-genre@2026-10-23.yaml"
        text, count = re.subn(
            r"(?m)^ *probe_fingerprint: .*\n", "", path.read_text(encoding="utf-8")
        )
        assert count == 1
        path.write_text(text, encoding="utf-8")
    STATES[state](root)
    assert _named(root) == BOTH


@each_state
def test_a_retracted_record_is_not_named(tmp_path: Path, state: str) -> None:
    root = _chinook(tmp_path, ONE_SIDED)
    path = root / "evidence/probes/join-match-track-to-genre@2026-10-23.yaml"
    doc = load(path).data
    (record,) = doc["records"]
    record |= {"status": "retracted", "named_error": "Read on a copy.", "superseded_by": FAN}
    path.write_text(dump(doc), encoding="utf-8")
    load_model(root)
    STATES[state](root)
    assert _named(root) == [("probe_gone", TRACK, FAN)]


@pytest.mark.parametrize("key", ["to_the_genre", "to-the-genre-" + "of-the-track-" * 3 + "end"])
def test_the_id_is_the_one_the_command_gives(tmp_path: Path, key: str) -> None:
    """``_`` becomes ``-``, and an ID over 64 characters is cut and ends in a digest."""
    root = _chinook(tmp_path, GENRE)
    pid = probe_id("join_match", "track", key)
    assert "_" not in pid and len(pid) <= 64
    _edit(root, "- key: to-genre\n", f"- key: {key}\n", TRACK)
    path = root / "evidence/probes/join-match-track-to-genre@2026-10-23.yaml"
    _edit(root, "probe: join-match-track-to-genre", f"probe: {pid}", str(path.relative_to(root)))
    STATES["full"](root)
    assert (root / f"probes/{pid}.yaml").is_file()
    _edit(root, f"join: {GENRE}", f"join: {ONE_SIDED}", TRACK)
    # the fan-out record names the ID of the key it had
    assert _named(root) == [("probe_gone", TRACK, MATCH)]


@each_state
@pytest.mark.parametrize(
    "change",
    [
        {"status": "unresolved"},
        {"status": "unresolved", "join": ONE_SIDED},
        {"to": ["genre", "media_type"], "join": {"genre": ONE_SIDED, "media_type": ONE_SIDED}},
        {"to": "nosuch", "join": "track.GenreId = nosuch.Id AND track.GenreId = track.MediaTypeId"},
        {"join": "track.GenreId ="},
        {"join": "track.GenreId = track.MediaTypeId"},
        {"join": "1 = 1"},
        {"join": "track.GenreId > 0 AND genre.GenreId > 0"},
    ],
    ids=[
        "unresolved",
        "unresolved too",
        "target set",
        "missing target",
        "does not parse",
        "one end",
        "no column",
        "compares nothing",
    ],
)
def test_another_reason_for_no_probe_is_not_judged(
    tmp_path: Path, state: str, change: dict[str, str]
) -> None:
    root = _chinook(tmp_path, GENRE)
    _relationship(root, "to-genre", lambda rel: rel.update(change))
    assert inspect_model(root).left_out() == []
    STATES[state](root)
    assert _issues(root) == ()


@each_state
def test_a_cardinality_without_a_fan_out_does_not_hide_the_join(tmp_path: Path, state: str) -> None:
    """The command skips the relationship for its join; both records are of another join."""
    root = _chinook(tmp_path, GENRE)
    _relationship(root, "to-genre", lambda rel: rel.update(cardinality="many_to_many"))
    assert _issues(root) == ()
    _edit(root, f"join: {GENRE}", f"join: {ONE_SIDED}", TRACK)
    STATES[state](root)
    assert _named(root) == BOTH


@each_state
def test_an_entity_without_a_dialect_is_not_judged(tmp_path: Path, state: str) -> None:
    """The command prints no line for its relationships."""
    root = _chinook(tmp_path, ONE_SIDED)
    _edit(root, "source: chinook-sqlite\n", "", TRACK)
    STATES[state](root)
    assert _issues(root) == ()


def test_a_dialect_nobody_knows_stops_the_command_for_every_source(tmp_path: Path) -> None:
    root = _chinook(tmp_path, ONE_SIDED)
    text = (root / "sources/chinook-sqlite.yaml").read_text(encoding="utf-8")
    text = text.replace("id: chinook-sqlite\n", "id: other\n")
    text = text.replace("engine: sqlite\n", "engine: sqlite\ndialect: nosuch\n")
    (root / "sources/other.yaml").write_text(text, encoding="utf-8")
    assert inspect_model(root).left_out() == []
    assert runner.invoke(app, ["probe", "generate", "--root", str(root)]).exit_code == 1
    assert _issues(root) == ()


@pytest.mark.parametrize(
    ("file", "old", "new"),
    [
        ("sources/chinook-sqlite.yaml", "engine: sqlite\n", "engine: sqlite\ndialect: nosuch\n"),
        ("physical/entities/album.yaml", "id: album\n", "id: album\nnosuch: 1\n"),
        ("physical/entities/album.yaml", "id: album\n", "id: genre\n"),
    ],
    ids=["a dialect nobody knows", "a file that does not load", "an ID twice"],
)
def test_nothing_is_judged_while_the_command_does_nothing(
    tmp_path: Path, file: str, old: str, new: str
) -> None:
    root = _chinook(tmp_path, ONE_SIDED)
    assert _named(root) == BOTH
    _edit(root, old, new, file)
    result = runner.invoke(app, ["probe", "generate", "--root", str(root)])
    assert result.exit_code == 1
    assert "skipped" not in result.output
    assert "probe_gone" not in {issue.code for issue in _issues(root)}


@pytest.mark.parametrize("break_it", ["another join", "a broken link"])
def test_an_error_of_the_command_elsewhere_does_not_hide_the_join(
    tmp_path: Path, break_it: str
) -> None:
    root = _chinook(tmp_path, ONE_SIDED)
    if break_it == "another join":
        path = "JSON_EXTRACT(track.Name, '$[?(@.a>1)]') IS NULL"
        album = "join: track.AlbumId = album.AlbumId"
        _edit(root, f"{album}\n", f"{album} AND {path}\n", TRACK)
    else:
        (root / "probes" / "gone.yaml").symlink_to("nowhere.yaml")
    assert runner.invoke(app, ["probe", "generate", "--root", str(root)]).exception
    assert _named(root) == BOTH


def test_the_stage_logs_nothing_of_a_join_it_makes_a_probe_of(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The gate makes the probe of the changed join in memory (D-085) and keeps the warning of what
    the dialect cannot express to itself."""
    root = _chinook(tmp_path, GENRE)
    album = "join: track.AlbumId = album.AlbumId"
    quarter = "DATE_DIFF(track.Name, album.Title, QUARTER) > 1"
    _edit(root, f"{album}\n", f"{album} AND {quarter}\n", TRACK)
    assert _named(root) == [
        ("probe_changed", TRACK, f"ev-{kind}-track-to-album-2026-10-23")
        for kind in ("fan-out", "join-match")
    ]
    assert caplog.records == []


FORMS = [
    GENRE,
    "genre.GenreId = track.GenreId",
    ONE_SIDED,
    f"{ONE_SIDED} AND genre.GenreId = genre.GenreId",
    f"{GENRE} and track.GenreId = track.MediaTypeId",
    f"{GENRE}  AND track.GenreId = track.MediaTypeId",
    f"{GENRE} AND 0",
    f"{GENRE} AND 1.5 = 1.5",
    f"{GENRE} AND track.Name = 'a.b'",
    f"{GENRE} AND LOWER(track.Name) = LOWER(genre.Name)",
    f"{GENRE} AND track.GenreId = album.AlbumId",
    f"{GENRE} OR track.MediaTypeId = genre.GenreId",
    "TRACK.GenreId = GENRE.GenreId",
    '"track".GenreId = genre.GenreId',
    "track.a.GenreId = genre.GenreId",
    "track.a.GenreId = genre.GenreId AND track.a.b = track.GenreId",
    "track.GenreId = track.MediaTypeId",
    "track.GenreId = track.MediaTypeId AND genre.GenreId = genre.Name",
    "track.GenreId >= genre.GenreId",
    "track.GenreId =",
    "1 = 1",
]


@pytest.mark.parametrize("target", ["genre", "track"])
@pytest.mark.parametrize("cardinality", ["many_to_one", "many_to_many"])
@pytest.mark.parametrize("bound", [False, True], ids=["no bound", "repeated_rows"])
def test_the_gate_and_the_command_agree_on_the_text(
    target: str, cardinality: str, bound: bool
) -> None:
    model = load_model(ROOT / "examples" / "chinook")
    track = model.entities["track"]
    expected = {"expected": {"repeated_rows": 3, "reason": "Known."}} if bound else {}
    for text in [f.replace("genre.", f"{target}.") for f in FORMS]:
        rel = Relationship.model_validate(
            track.relationships[0].model_dump(exclude_none=True, by_alias=True)
            | {"key": "x", "to": target, "join": text, "cardinality": cardinality}
            | expected
        )
        entities = dict(model.entities) | {
            "track": track.model_copy(update={"relationships": [rel]})
        }
        _, skipped = generate(entities, model.sources, {track.source or "": "sqlite"})
        said = "track.x" in {item.fact for item in skipped if item.reason == NO_EQUALITY}
        assert no_equality(text, "track", target) is said, text
