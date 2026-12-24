"""Two things ``fact probe intake`` does not do with a result.

It does not write over a retracted record (issue #166): a repeat of a run replaces the record
of that run (D-045 item 2), and a record a person retracted went back to ``confirmed`` with
the reason gone. It does not take in a ``join_match`` result whose counts contradict each
other as one that confirms (issue #160): the join table of a layer shows no count for such a
record, and the fact still gained it as evidence.
"""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import load
from factmodel.model.loader import inspect_model
from factmodel.probes import fingerprint
from tests.model.helpers import dump

ROOT = Path(__file__).resolve().parents[2]
runner = CliRunner()
DAY = "2026-10-23"
HEADER = {
    "source": "chinook-sqlite",
    "pin": "sqlite:chinook@2026-10-23",
    "environment": "local",
    "data_quality": "synthetic",
    "ran_on": DAY,
}
JOIN = "join-match-track-to-genre"
JOIN_ID = f"ev-{JOIN}-{DAY}"
# what the committed record of the example holds
MEASURED = {"source_rows": 296, "orphans_left": 0, "orphans_right": 0, "target_rows": 8}
OTHER = {"source_rows": 296, "orphans_left": 0, "orphans_right": 1, "target_rows": 8}
TRACKS = ("row-count-track", {"row_count": 300})


def _chinook(tmp_path: Path) -> Path:
    root = tmp_path / "chinook"
    shutil.copytree(
        ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out", "expected")
    )
    return root


def _take(root: Path, *results: tuple[str, dict[str, Any]], **header: str) -> str:
    """Take in the result lines; the output of the command."""
    probes = inspect_model(root).model.probes
    lines = [
        {"probe": probe, "probe_fingerprint": fingerprint(probes[probe]), "measurement": counts}
        for probe, counts in results
    ]
    path = root.parent / f"{root.name}-results.jsonl"
    path.write_text(
        "".join(json.dumps(line) + "\n" for line in [{**HEADER, **header}, *lines]),
        encoding="utf-8",
    )
    out = runner.invoke(app, ["probe", "intake", str(path), "--root", str(root)])
    assert out.exit_code == 0, out.output
    return out.output


def _path(root: Path, number: int = 1) -> Path:
    of_the_day = "" if number == 1 else f"_{number}"
    return root / "evidence" / "probes" / f"{JOIN}@{DAY}{of_the_day}.yaml"


def _record(path: Path) -> dict[str, Any]:
    record = load(path).data["records"][0]
    assert isinstance(record, dict)
    return record


def _retract(root: Path) -> str:
    """Retract the record of the join by hand; the text of its file."""
    path = _path(root)
    doc = load(path).data
    doc["records"][0].update(
        status="retracted",
        named_error="The genre table was loaded twice that day.",
        superseded_by="ev-row-count-track-2026-10-23",
    )
    path.write_text(dump(doc), encoding="utf-8")
    return path.read_text(encoding="utf-8")


def _files(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*.yaml"))
    }


# --- a retracted record is kept (issue #166) ------------------------------------------------


def test_the_same_result_again_does_not_write_over_a_retracted_record(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    retracted = _retract(root)
    before = _files(root)
    output = _take(root, (JOIN, MEASURED))
    assert _files(root) == before
    assert _path(root).read_text(encoding="utf-8") == retracted
    assert not _path(root, 2).exists()
    assert "0 files written" in output
    assert (
        f"  rejected {JOIN}: the result holds the counts of the retracted record {JOIN_ID} "
        "of the same run; the record is kept as it is\n"
    ) in output
    assert "confirmed" not in output.replace("0 confirmed", "")


def test_other_counts_of_the_run_go_beside_a_retracted_record(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    retracted = _retract(root)
    output = _take(root, (JOIN, OTHER))
    assert _path(root).read_text(encoding="utf-8") == retracted
    second = _record(_path(root, 2))
    assert second["id"] == f"{JOIN_ID}-2"
    assert second["status"] == "confirmed"
    assert {key: second["measurement"][key] for key in OTHER} == OTHER
    assert "1 beside a retracted record of the same run" in output
    assert f"  beside {JOIN}: evidence/probes/{JOIN}@{DAY}_2.yaml\n" in output
    # the same file once more replaces the second record only, and so changes nothing
    before = _files(root)
    again = _take(root, (JOIN, OTHER))
    assert _files(root) == before
    assert "0 files written" in again
    assert not _path(root, 3).exists()
    # and the counts of the retracted record are still refused, with the second record there
    refused = _take(root, (JOIN, MEASURED))
    assert _files(root) == before
    assert f"the retracted record {JOIN_ID} of the same run" in refused


def test_a_record_that_is_not_retracted_is_replaced_as_before(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    output = _take(root, (JOIN, MEASURED))
    assert _files(root) == before
    assert "0 files written" in output and "retracted" not in output
    _take(root, (JOIN, OTHER))
    assert _record(_path(root))["measurement"]["orphans_right"] == 1
    assert not _path(root, 2).exists()


def test_a_retracted_record_of_another_run_is_passed_by_as_before(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    retracted = _retract(root)
    output = _take(root, (JOIN, MEASURED), environment="staging")
    assert _path(root).read_text(encoding="utf-8") == retracted
    assert _record(_path(root, 2))["environment"] == "staging"
    assert "retracted" not in output


# --- counts that contradict each other (issue #160) -----------------------------------------

CONTRADICTING = [
    ({"target_rows": 0, "orphans_right": 3}, "orphans_right is 3, above target_rows, 0"),
    ({"orphans_right": 9}, "orphans_right is 9, above target_rows, 8"),
    ({"target_rows": 8.5}, "target_rows is 8.5, not a whole number of rows"),
    ({"orphans_left": 0.5}, "orphans_left is 0.5, not a whole number of rows"),
    ({"source_rows": 301}, "source_rows is 301, above the row_count of the source, 300"),
    ({"orphans_left": 297}, "orphans_left is 297, above source_rows, 296"),
]


@pytest.mark.parametrize(("counts", "why"), CONTRADICTING, ids=[why for _, why in CONTRADICTING])
def test_a_join_result_whose_counts_contradict_is_not_taken_in(
    tmp_path: Path, counts: dict[str, float], why: str
) -> None:
    root = _chinook(tmp_path)
    _path(root).unlink()  # so that a record written for the result would be seen
    entity = root / "physical" / "entities" / "track.yaml"
    cited = entity.read_text(encoding="utf-8")
    output = _take(root, TRACKS, (JOIN, {**MEASURED, **counts}))
    assert not _path(root).exists()
    assert entity.read_text(encoding="utf-8") == cited
    assert (
        f"  rejected {JOIN}: the counts contradict each other ({why}), so the result "
        "counts nothing\n"
    ) in output
    assert not list((root / "registers").rglob("F-*-*track-to-genre*"))


AGREEING = [
    {},
    {"orphans_right": 8},
    {"orphans_left": 296},
    {"source_rows": 300},
    {"source_rows": 296.0, "target_rows": 8.0},
]


@pytest.mark.parametrize("counts", AGREEING, ids=[json.dumps(c) for c in AGREEING])
def test_a_join_result_whose_counts_agree_is_taken_in(
    tmp_path: Path, counts: dict[str, float]
) -> None:
    root = _chinook(tmp_path)
    _path(root).unlink()
    output = _take(root, TRACKS, (JOIN, {**MEASURED, **counts}))
    assert _path(root).exists()
    assert "contradict" not in output


def test_rows_with_a_key_are_not_compared_when_the_file_holds_no_row_count(
    tmp_path: Path,
) -> None:
    root = _chinook(tmp_path)
    _path(root).unlink()
    output = _take(root, (JOIN, {**MEASURED, "source_rows": 301}))
    assert _path(root).exists()
    assert "contradict" not in output


# --- three points of the checks above (issue #173) ------------------------------------------


def _lines(root: Path, *lines: dict[str, Any]) -> str:
    path = root.parent / f"{root.name}-lines.jsonl"
    path.write_text("".join(json.dumps(line) + "\n" for line in [HEADER, *lines]), "utf-8")
    out = runner.invoke(app, ["probe", "intake", str(path), "--root", str(root)])
    assert out.exit_code == 0, out.output
    return out.output


def _line(
    root: Path, probe: str, counts: dict[str, Any], made_by: str | None = None
) -> dict[str, Any]:
    probes = inspect_model(root).model.probes
    return {
        "probe": probe,
        "probe_fingerprint": made_by or fingerprint(probes[probe]),
        "measurement": counts,
    }


REJECTED_ROW_COUNTS = [
    ({"row_count": 10}, "sha256:" + "0" * 64),
    ({"row_count": 10, "other": -1}, None),
]


@pytest.mark.parametrize(
    ("counts", "made_by"), REJECTED_ROW_COUNTS, ids=["another fingerprint", "unusable key"]
)
def test_a_row_count_line_that_is_rejected_bounds_no_join(
    tmp_path: Path, counts: dict[str, Any], made_by: str | None
) -> None:
    root = _chinook(tmp_path)
    _path(root).unlink()
    output = _lines(
        root, _line(root, "row-count-track", counts, made_by), _line(root, JOIN, MEASURED)
    )
    assert "  rejected row-count-track: " in output
    assert "contradict" not in output
    assert _path(root).exists()


def test_a_row_count_line_that_repeats_a_retracted_record_bounds_no_join(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _path(root).unlink()
    rows = root / "evidence" / "probes" / f"row-count-track@{DAY}.yaml"
    doc = load(rows).data
    doc["records"][0].update(
        status="retracted",
        named_error="Counted before the load ended.",
        superseded_by="ev-row-count-genre-2026-10-23",
        measurement={"row_count": 10},
    )
    rows.write_text(dump(doc), encoding="utf-8")
    output = _lines(
        root, _line(root, "row-count-track", {"row_count": 10}), _line(root, JOIN, MEASURED)
    )
    assert "the retracted record ev-row-count-track-2026-10-23" in output
    assert "contradict" not in output
    assert _path(root).exists()


def test_a_retracted_record_without_its_rate_is_still_the_same_result(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _retract(root)
    path = _path(root)
    doc = load(path).data
    del doc["records"][0]["measurement"]["match_rate"]
    path.write_text(dump(doc), encoding="utf-8")
    retracted = path.read_text(encoding="utf-8")
    output = _take(root, (JOIN, MEASURED))
    assert path.read_text(encoding="utf-8") == retracted
    assert not _path(root, 2).exists()
    assert f"the retracted record {JOIN_ID} of the same run" in output


SAME_RESULT = [
    {"match_rate": 1.0},
    {"match_rate": 0.5},
    {"match_rate": 0.5, "null_rate": 0.0, "tables": 2},
]


@pytest.mark.parametrize("more", SAME_RESULT, ids=[json.dumps(more) for more in SAME_RESULT])
@pytest.mark.parametrize("held_rate", [True, False], ids=["record with rate", "record without"])
def test_a_line_that_adds_no_count_is_still_the_retracted_result(
    tmp_path: Path, more: dict[str, float], held_rate: bool
) -> None:
    root = _chinook(tmp_path)
    _retract(root)
    if not held_rate:
        doc = load(_path(root)).data
        del doc["records"][0]["measurement"]["match_rate"]
        _path(root).write_text(dump(doc), encoding="utf-8")
    before = _files(root)
    output = _take(root, (JOIN, {**MEASURED, **more}))
    assert _files(root) == before
    assert "0 in range, 0 out of range, 0 failed, 1 rejected; 0 files written" in output
    assert f"the retracted record {JOIN_ID} of the same run" in output


@pytest.mark.parametrize("rate", [{}, {"match_rate": 1.0}], ids=["no rate", "rate"])
@pytest.mark.parametrize("key", sorted(MEASURED))
def test_a_changed_count_is_another_result_whatever_the_rate(
    tmp_path: Path, key: str, rate: dict[str, float]
) -> None:
    root = _chinook(tmp_path)
    retracted = _retract(root)
    changed = {**MEASURED, key: {"source_rows": 295, "target_rows": 9}.get(key, 1)}
    _take(root, (JOIN, {**changed, **rate}))
    assert _path(root).read_text(encoding="utf-8") == retracted
    held = _record(_path(root, 2))["measurement"]
    assert {name: held[name] for name in MEASURED} == changed
    assert held["match_rate"] == round(1 - changed["orphans_left"] / changed["source_rows"], 6)


def _retract_as(root: Path, probe: str, measurement: dict[str, float]) -> Path:
    path = root / "evidence" / "probes" / f"{probe}@{DAY}.yaml"
    doc = load(path).data
    doc["records"][0].update(
        status="retracted",
        named_error="Counted before the load ended.",
        superseded_by="ev-row-count-genre-2026-10-23",
        probe_fingerprint=fingerprint(inspect_model(root).model.probes[probe]),
        measurement=measurement,
    )
    path.write_text(dump(doc), encoding="utf-8")
    return path


def test_a_retracted_null_rate_does_not_return_with_a_rate_of_its_own(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    probe = "null-rate-genre-genre-id"
    counts = {"row_count": 8, "non_null": 8}
    path = _retract_as(root, probe, {**counts, "null_rate": 0.0})
    before = _files(root)
    output = _take(root, (probe, {**counts, "null_rate": 0.25}))
    assert _files(root) == before
    assert "1 rejected" in output
    _take(root, (probe, {"row_count": 8, "non_null": 7, "null_rate": 0.0}))
    second = path.with_name(f"{probe}@{DAY}_2.yaml")
    assert _record(second)["measurement"] == {"row_count": 8, "non_null": 7, "null_rate": 0.125}


def test_a_key_the_query_does_not_return_makes_no_other_result(tmp_path: Path) -> None:
    """A runner may write the time it took, another one each time it runs."""
    root = _chinook(tmp_path)
    _retract_as(root, JOIN, {**MEASURED, "match_rate": 1.0, "elapsed_ms": 12})
    before = _files(root)
    for line in ({**MEASURED, "elapsed_ms": 15}, {**MEASURED, "elapsed_ms": 12}, MEASURED):
        assert "1 rejected; 0 files written" in _take(root, (JOIN, line))
        assert _files(root) == before
    _take(root, (JOIN, {**OTHER, "elapsed_ms": 12}))
    assert _record(_path(root, 2))["measurement"]["orphans_right"] == 1


def test_a_count_that_one_of_the_two_lacks_makes_another_result(tmp_path: Path) -> None:
    fewer = {key: count for key, count in MEASURED.items() if key != "target_rows"}
    for name, held, line in (("held", MEASURED, fewer), ("line", fewer, MEASURED)):
        root = _chinook(tmp_path / name)
        path = _retract_as(root, JOIN, {**held, "match_rate": 1.0})
        retracted = path.read_text(encoding="utf-8")
        output = _take(root, (JOIN, line))
        assert "1 beside a retracted record of the same run" in output, name
        assert path.read_text(encoding="utf-8") == retracted
        assert _record(_path(root, 2))["measurement"] == {**line, "match_rate": 1.0}


NO_NAMES = {
    "star": "SELECT * FROM (SELECT COUNT(*) AS row_count, COUNT(GenreId) AS non_null FROM Genre) q",
    "does not parse": "SELECT COUNT(*) AS row_count, FROM WHERE ((",
}


@pytest.mark.parametrize("sql", list(NO_NAMES.values()), ids=list(NO_NAMES))
def test_every_key_is_compared_when_the_query_does_not_name_its_keys(
    tmp_path: Path, sql: str
) -> None:
    root = _chinook(tmp_path)
    probe = "null-rate-genre-genre-id"
    file = root / "probes" / f"{probe}.yaml"
    file.write_text(dump({**load(file).data, "sql": sql}), encoding="utf-8")
    counts = {"row_count": 8, "non_null": 8}
    path = _retract_as(root, probe, {**counts, "null_rate": 0.0})
    before = _files(root)
    assert "1 rejected" in _take(root, (probe, {**counts, "null_rate": 0.5}))
    assert _files(root) == before
    _take(root, (probe, {"row_count": 9, "non_null": 9}))
    second = path.with_name(f"{probe}@{DAY}_2.yaml")
    assert _record(second)["measurement"] == {"row_count": 9, "non_null": 9, "null_rate": 0.0}


def test_a_metric_a_bound_reads_is_compared(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    file = root / "probes" / f"{JOIN}.yaml"
    doc = {**load(file).data, "expected": {"elapsed_ms": {"max": 20}}}
    file.write_text(dump(doc), encoding="utf-8")
    _retract_as(root, JOIN, {**MEASURED, "elapsed_ms": 12})
    before = _files(root)
    assert "1 rejected" in _take(root, (JOIN, {**MEASURED, "elapsed_ms": 12}))
    assert _files(root) == before
    _take(root, (JOIN, {**MEASURED, "elapsed_ms": 15}))
    assert _record(_path(root, 2))["measurement"]["elapsed_ms"] == 15


def test_a_rate_a_bound_reads_is_computed_and_not_compared(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    file = root / "probes" / f"{JOIN}.yaml"
    doc = {**load(file).data, "expected": {"match_rate": {"min": 0.9}}}
    file.write_text(dump(doc), encoding="utf-8")
    _retract_as(root, JOIN, {**MEASURED, "match_rate": 1.0})
    before = _files(root)
    for line in (MEASURED, {**MEASURED, "match_rate": 0.5}):
        assert "1 rejected; 0 files written" in _take(root, (JOIN, line))
        assert _files(root) == before


@pytest.mark.parametrize(
    ("columns", "counts"),
    [("", {}), ("COUNT(*) AS row_count, ", {"row_count": 8})],
    ids=["rate alone", "rate and rows"],
)
def test_a_rate_the_query_measures_itself_is_compared(
    tmp_path: Path, columns: str, counts: dict[str, float]
) -> None:
    """A probe written by hand may return a rate and not both counts intake computes it from:
    then the rate is the result."""
    root = _chinook(tmp_path)
    probe = "null-rate-genre-genre-id"
    file = root / "probes" / f"{probe}.yaml"
    sql = f"SELECT {columns}AVG(t.GenreId IS NULL) AS null_rate FROM Genre AS t"
    file.write_text(dump({**load(file).data, "sql": sql}), encoding="utf-8")
    path = _retract_as(root, probe, {**counts, "null_rate": 0.5})
    before = _files(root)
    assert "1 rejected" in _take(root, (probe, {**counts, "null_rate": 0.5}))
    assert _files(root) == before
    _take(root, (probe, {**counts, "null_rate": 0.25}))
    second = path.with_name(f"{probe}@{DAY}_2.yaml")
    assert _record(second)["measurement"] == {**counts, "null_rate": 0.25}


def test_large_counts_that_contradict_are_shown_in_full(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    big = 2**53
    counts = {"source_rows": 296, "orphans_left": 0, "orphans_right": big + 1, "target_rows": big}
    output = _take(root, (JOIN, counts))
    assert f"orphans_right is {big + 1}, above target_rows, {big}" in output
