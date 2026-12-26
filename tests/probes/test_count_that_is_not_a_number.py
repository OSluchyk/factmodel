"""``fact probe intake`` refuses a result line that lost a count of its probe, and the record
of the day stays as it is (issues #160, #221, #225).

Intake keeps numbers only. A count that is a null, a text or a boolean was dropped without a
word, and the rest of the line was a result: a join record without its ``orphans_right``, a
field that is empty in every row for its ``non_null`` was read as 0, a finding against a key
that holds, or a traceback for a join without its ``orphans_left``. A line that left out the
count its probe is judged by was read as out of range, with a finding.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import load
from factmodel.model.loader import inspect_model
from factmodel.probes import build
from tests.model.helpers import dump
from tests.probes.test_retracted_record_and_counts_that_contradict import (
    DAY,
    HEADER,
    JOIN,
    MEASURED,
    _chinook,
    _files,
    _record,
    _take,
)

NULL_RATE = "null-rate-genre-genre-id"
KEY = "key-duplicates-album"
FAN_OUT = "fan-out-album-to-artist"
# what the committed records of the example hold
GOOD: dict[str, dict[str, int]] = {
    JOIN: MEASURED,
    NULL_RATE: {"row_count": 8, "non_null": 8},
    KEY: {"duplicate_keys": 0, "rows_read": 60},
    FAN_OUT: {"max_fan_out": 1, "rows_read": 25},
}
# a valid line after the bad one, with another count than its record, so that it is written
NEXT = ("row-count-genre", {"row_count": 9})
NO_NUMBER = [None, "8", "", False, True, [8], {"count": 8}]


def _probe_file(probe: str, number: int = 1) -> str:
    return f"evidence/probes/{probe}@{DAY}{'' if number == 1 else f'_{number}'}.yaml"


def _only_the_next_line_was_taken_in(root: Path, before: dict[str, str], output: str) -> None:
    after = _files(root)
    changed = {name for name in after if after[name] != before.get(name)}
    assert changed == {_probe_file(NEXT[0])}
    assert _record(root / _probe_file(NEXT[0]))["measurement"] == NEXT[1]
    assert output.startswith(
        "1 in range, 0 out of range, 0 failed, 1 rejected; 1 file written\n"
    ), output


# the row count of a kind has its own message (``row_count_not_a_number``)
COUNTS = [
    (probe, key)
    for probe, counts in GOOD.items()
    for key in counts
    if key not in build.ROWS_READ.values()
]


@pytest.mark.parametrize("value", NO_NUMBER, ids=[json.dumps(v) for v in NO_NUMBER])
@pytest.mark.parametrize(("probe", "key"), COUNTS, ids=[key for _, key in COUNTS])
def test_a_count_that_is_not_a_number_is_refused_and_the_record_stays(
    tmp_path: Path, probe: str, key: str, value: Any
) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    output = _take(root, (probe, {**GOOD[probe], key: value}), NEXT)
    _only_the_next_line_was_taken_in(root, before, output)
    assert (
        f"  rejected {probe}: not a number under {key}, so a count of the probe is lost\n"
    ) in output


def test_a_row_count_that_is_not_a_number_is_refused_as_before(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    output = _take(root, (JOIN, {**MEASURED, "source_rows": False}), NEXT)
    _only_the_next_line_was_taken_in(root, before, output)
    assert f"  rejected {JOIN}: the row count under source_rows is not a number" in output


def test_every_count_that_is_not_a_number_is_named(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    counts = {**MEASURED, "target_rows": None, "orphans_left": "none"}
    output = _take(root, (JOIN, counts))
    assert "not a number under orphans_left, target_rows, so" in output


@pytest.mark.parametrize(("probe", "key"), [(JOIN, "orphans_left"), (NULL_RATE, "non_null")])
def test_a_line_without_the_count_a_rate_needs_is_refused(
    tmp_path: Path, probe: str, key: str
) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    counts = {name: count for name, count in GOOD[probe].items() if name != key}
    output = _take(root, (probe, counts), NEXT)
    _only_the_next_line_was_taken_in(root, before, output)
    assert (
        f"  rejected {probe}: the result holds no {key}, which the query of the probe returns\n"
    ) in output


BOUND = [(KEY, "duplicate_keys"), (FAN_OUT, "max_fan_out")]


@pytest.mark.parametrize(("probe", "key"), BOUND)
def test_a_line_without_the_count_its_bound_reads_is_refused(
    tmp_path: Path, probe: str, key: str
) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    counts = {name: count for name, count in GOOD[probe].items() if name != key}
    output = _take(root, (probe, counts), NEXT)
    _only_the_next_line_was_taken_in(root, before, output)
    assert (
        f"  rejected {probe}: the result holds no {key}, which the query of the probe returns\n"
    ) in output


def test_the_count_of_each_bound_is_asked_for(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    expected = {"duplicate_keys": {"max": 0}, "rows_read": {"min": 1}}
    _by_hand(root, KEY, _sql(root, KEY), expected=expected)
    before = _files(root)
    output = _take(root, (KEY, {"duplicate_keys": 0}), NEXT)
    _only_the_next_line_was_taken_in(root, before, output)
    assert f"  rejected {KEY}: the result holds no rows_read, which the query" in output


def test_a_line_of_an_older_script_without_a_bound_count_is_refused(tmp_path: Path) -> None:
    """A line without a fingerprint may come from a query that did not return the count yet,
    such as the ``repeated_rows`` of a ``fan_out``. It cannot be judged, so it is no finding."""
    root = _chinook(tmp_path)
    sql = "SELECT 1 AS max_fan_out, 25 AS rows_read, 0 AS repeated_rows"
    _by_hand(root, FAN_OUT, sql, expected={"repeated_rows": {"max": 0}})
    record = root / _probe_file(FAN_OUT)
    data = load(record).data
    del data["records"][0]["probe_fingerprint"]
    record.write_text(dump(data), encoding="utf-8")
    before = _files(root)
    path = root.parent / "older.jsonl"
    for counts, said in (
        (GOOD[FAN_OUT], f"rejected {FAN_OUT}: the result holds no repeated_rows, which"),
        ({**GOOD[FAN_OUT], "repeated_rows": 0}, "1 in range, 0 out of range, 0 failed, 0 rejected"),
    ):
        assert _files(root) == before
        lines = [HEADER, {"probe": FAN_OUT, "measurement": counts}]
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        out = CliRunner().invoke(app, ["probe", "intake", str(path), "--root", str(root)])
        assert said in out.output


@pytest.mark.parametrize(
    ("probe", "rate", "rows", "count"),
    [(NULL_RATE, "null_rate", "row_count", "non_null"), (JOIN, "match_rate", "source_rows", "")],
)
def test_a_line_without_the_rows_of_a_bounded_rate_is_refused(
    tmp_path: Path, probe: str, rate: str, rows: str, count: str
) -> None:
    root = _chinook(tmp_path)
    _by_hand(root, probe, _sql(root, probe), expected={rate: {"min": 0.0}})
    before = _files(root)
    counts = {name: value for name, value in GOOD[probe].items() if name not in (rows, count)}
    output = _take(root, (probe, {**counts, "other": 1}), NEXT)
    _only_the_next_line_was_taken_in(root, before, output)
    assert f"  rejected {probe}: the result holds no {rows}, which the query" in output


@pytest.mark.parametrize(
    ("probe", "counts", "lost"),
    [
        (NULL_RATE, {"null_rate": 0.0}, "row_count"),
        (NULL_RATE, {"null_rate": 0.0, "non_null": 8}, "row_count"),
        (JOIN, {"match_rate": 1.0}, "source_rows"),
        (JOIN, {"match_rate": 1.0, "orphans_left": 0}, "source_rows"),
    ],
)
def test_a_rate_in_the_line_does_not_stand_for_its_counts(
    tmp_path: Path, probe: str, counts: dict[str, float], lost: str
) -> None:
    root = _chinook(tmp_path)
    bounds = {NULL_RATE: {"null_rate": {"max": 0.1}}, JOIN: {"match_rate": {"min": 0.9}}}
    _by_hand(root, probe, _sql(root, probe), expected=bounds[probe])
    before = _files(root)
    output = _take(root, (probe, counts), NEXT)
    _only_the_next_line_was_taken_in(root, before, output)
    assert f"  rejected {probe}: the result holds no {lost}, which the query" in output


def test_a_rate_the_query_returns_without_its_counts_is_taken_in(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    sql = "SELECT 1.0 - AVG(t.GenreId IS NOT NULL) AS null_rate FROM Genre AS t"
    _by_hand(root, NULL_RATE, sql, expected={"null_rate": {"max": 0.1}})
    output = _take(root, (NULL_RATE, {"null_rate": 0.0}))
    assert "1 in range, 0 out of range, 0 failed, 0 rejected" in output
    assert _record(root / _probe_file(NULL_RATE, 2))["measurement"] == {"null_rate": 0.0}


def test_a_null_in_a_line_without_its_row_count_is_refused(tmp_path: Path) -> None:
    """Only a row count of 0 says that the probe read no row, not one that is left out."""
    root = _chinook(tmp_path)
    before = _files(root)
    counts = {"orphans_left": None, "orphans_right": 0, "target_rows": 8}
    output = _take(root, (JOIN, counts), NEXT)
    _only_the_next_line_was_taken_in(root, before, output)
    assert f"  rejected {JOIN}: not a number under orphans_left, so" in output


# --- what is taken in as before ---------------------------------------------------------------


@pytest.mark.parametrize("probe", list(GOOD))
def test_the_counts_of_the_record_change_nothing(tmp_path: Path, probe: str) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    output = _take(root, (probe, GOOD[probe]))
    assert "1 in range, 0 out of range, 0 failed, 0 rejected; 0 files written" in output
    assert _files(root) == before


@pytest.mark.parametrize("key", ["orphans_right", "target_rows"])
def test_a_join_line_of_an_older_script_without_a_target_count_is_taken_in(
    tmp_path: Path, key: str
) -> None:
    root = _chinook(tmp_path)
    counts = {name: count for name, count in MEASURED.items() if name != key}
    output = _take(root, (JOIN, counts))
    assert "1 in range, 0 out of range, 0 failed, 0 rejected" in output
    assert _record(root / _probe_file(JOIN))["measurement"] == {**counts, "match_rate": 1.0}


def test_a_line_that_can_be_judged_without_its_row_count_is_taken_in(tmp_path: Path) -> None:
    """Item 5 of D-032: the bound of the join reads ``orphans_left``, which the line holds."""
    root = _chinook(tmp_path)
    counts = {name: count for name, count in MEASURED.items() if name != "source_rows"}
    output = _take(root, (JOIN, counts))
    assert "1 in range, 0 out of range, 0 failed, 0 rejected" in output
    assert _record(root / _probe_file(JOIN))["measurement"] == counts


@pytest.mark.parametrize(
    ("probe", "counts", "rate"),
    [
        (NULL_RATE, {"row_count": 8, "non_null": 0}, {"null_rate": 1.0}),
        (JOIN, {**MEASURED, "orphans_left": 296}, {"match_rate": 0.0}),
    ],
    ids=["no value", "no match"],
)
def test_a_count_of_0_is_a_count_and_gives_its_rate(
    tmp_path: Path, probe: str, counts: dict[str, int], rate: dict[str, float]
) -> None:
    root = _chinook(tmp_path)
    assert "0 failed, 0 rejected" in _take(root, (probe, counts))
    assert _record(root / _probe_file(probe))["measurement"] == {**counts, **rate}


def test_a_key_that_is_no_count_of_the_probe_is_dropped(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    output = _take(root, (KEY, {**GOOD[KEY], "note": "loaded twice", "orphans_left": None}))
    assert "1 in range, 0 out of range, 0 failed, 0 rejected; 0 files written" in output
    assert _files(root) == before


NO_ROW = [
    (KEY, "rows_read", "duplicate_keys"),
    (FAN_OUT, "rows_read", "max_fan_out"),
    (JOIN, "source_rows", "orphans_left"),
    (NULL_RATE, "row_count", "non_null"),
]


@pytest.mark.parametrize(("probe", "rows", "key"), NO_ROW, ids=[key for _, _, key in NO_ROW])
def test_a_null_of_a_probe_that_read_no_row_says_that_it_read_no_row(
    tmp_path: Path, probe: str, rows: str, key: str
) -> None:
    """A probe written by hand may return a sum over no row, which SQL gives as a null. The
    rendered script prints the null and ``fact probe run`` leaves the key out: one result."""
    root = _chinook(tmp_path)
    output = _take(root, (probe, {rows: 0, key: None}))
    assert "0 out of range, 0 failed, 0 rejected" in output
    record = _record(root / _probe_file(probe))
    assert (record["status"], record["measurement"]) == ("inferred", {rows: 0})
    before = _files(root)
    assert "0 files written" in _take(root, (probe, {rows: 0}))
    assert _files(root) == before
    refused = _take(root, (probe, {rows: 0, key: False}))
    assert f"not a number under {key}" in refused
    assert _files(root) == before


def test_a_bounded_null_of_a_rollup_that_compared_no_parent_is_no_row(tmp_path: Path) -> None:
    """Five parents, and none of them had a value to compare (D-036): the largest difference
    over them is a null, as over no row."""
    root = _chinook(tmp_path)
    counts = {"parents_compared": 5, "exact": 0, "within_rounding": 0, "beyond": 0}
    doc = {
        "kind": "probe",
        "id": "rollup-track",
        "fact": "track",
        "probe_kind": "rollup",
        "entity": "track",
        "expected": {"beyond": {"max": 0}, "largest_difference": {"max": 0.5}},
        "dialect": "sqlite",
        "sql": "SELECT 5 AS parents_compared, 0 AS exact, 0 AS within_rounding, 0 AS beyond, "
        "NULL AS largest_difference",
    }
    (root / "probes" / "rollup-track.yaml").write_text(dump(doc), encoding="utf-8")
    for line in ({**counts, "largest_difference": None}, counts):
        output = _take(root, ("rollup-track", line))
        assert "0 failed, 0 rejected" in output and "read no row rollup-track\n" in output
    refused = _take(root, ("rollup-track", {**counts, "exact": 1, "largest_difference": None}))
    assert "rejected rollup-track: not a number under largest_difference, so" in refused


def test_a_bounded_rate_over_no_row_may_be_null(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _by_hand(root, JOIN, _sql(root, JOIN), expected={"match_rate": {"min": 0.9}})
    counts = {"source_rows": 0, "orphans_left": 0, "orphans_right": 8, "target_rows": 8}
    output = _take(root, (JOIN, {**counts, "match_rate": None}))
    assert "0 out of range, 0 failed, 0 rejected" in output
    record = _record(root / _probe_file(JOIN, 2))
    assert (record["status"], record["measurement"]) == ("inferred", counts)


def test_an_empty_table_is_found_beside_a_null_of_another_metric(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    sql = "SELECT COUNT(*) AS row_count, SUM(t.GenreId < 0) AS below FROM Genre AS t"
    expected = {"row_count": {"min": 1}, "below": {"max": 0}}
    _by_hand(root, "row-count-genre", sql, expected=expected)
    output = _take(root, ("row-count-genre", {"row_count": 0, "below": None}))
    assert "0 in range, 1 out of range, 0 failed, 0 rejected" in output
    assert _record(root / _probe_file("row-count-genre", 2))["measurement"] == {"row_count": 0}


def _by_hand(root: Path, probe: str, sql: str, **more: Any) -> None:
    path = root / "probes" / f"{probe}.yaml"
    path.write_text(dump({**load(path).data, "sql": sql, **more}), encoding="utf-8")


def test_a_query_that_does_not_return_the_count_gives_a_record_without_a_rate(
    tmp_path: Path,
) -> None:
    root = _chinook(tmp_path)
    _by_hand(root, NULL_RATE, "SELECT COUNT(*) AS row_count FROM Genre AS t")
    output = _take(root, (NULL_RATE, {"row_count": 8}))
    assert "1 in range, 0 out of range, 0 failed, 0 rejected" in output
    # the record of the day was made by another query, so this one stands beside it (D-045)
    assert _record(root / _probe_file(NULL_RATE))["measurement"]["null_rate"] == 0.0
    assert _record(root / _probe_file(NULL_RATE, 2))["measurement"] == {"row_count": 8}


@pytest.mark.parametrize("sql", ["SELECT COUNT(*) AS rows_read FROM Album", "SELECT * FROM Album"])
def test_a_bound_on_a_key_the_query_does_not_name_is_out_of_range_as_before(
    tmp_path: Path, sql: str
) -> None:
    root = _chinook(tmp_path)
    _by_hand(root, KEY, sql)
    output = _take(root, (KEY, {"rows_read": 60}))
    assert "0 in range, 1 out of range, 0 failed, 0 rejected" in output


def test_a_bound_count_that_is_left_out_beside_no_row_changes_nothing(tmp_path: Path) -> None:
    """``fact probe run`` leaves out the null a sum over no row gives, and the empty table is
    what the finding is about."""
    root = _chinook(tmp_path)
    sql = "SELECT COUNT(*) AS row_count, SUM(t.GenreId < 0) AS below FROM Genre AS t"
    expected = {"row_count": {"min": 1}, "below": {"max": 0}}
    _by_hand(root, "row-count-genre", sql, expected=expected)
    output = _take(root, ("row-count-genre", {"row_count": 0}))
    assert "0 in range, 1 out of range, 0 failed, 0 rejected" in output


def test_a_metric_that_only_a_bound_names_is_a_count_of_the_probe(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    sql = "SELECT COUNT(*) AS row_count, SUM(t.GenreId < 0) AS below FROM Genre AS t"
    _by_hand(root, "row-count-genre", sql, expected={"below": {"max": 0}})
    before = _files(root)
    output = _take(root, ("row-count-genre", {"row_count": 8, "below": None}))
    assert "rejected row-count-genre: not a number under below, so" in output
    assert _files(root) == before


def test_a_rate_that_intake_computes_may_be_anything_in_the_line(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    expected = {"null_rate": {"max": 0.1}}
    _by_hand(root, NULL_RATE, _sql(root, NULL_RATE), expected=expected)
    output = _take(root, (NULL_RATE, {**GOOD[NULL_RATE], "null_rate": None}))
    assert "1 in range, 0 out of range, 0 failed, 0 rejected" in output
    assert _record(root / _probe_file(NULL_RATE, 2))["measurement"]["null_rate"] == 0.0


def _sql(root: Path, probe: str) -> str:
    return inspect_model(root).model.probes[probe].sql


def test_the_gate_and_the_status_after_a_refused_line(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    runner = CliRunner()
    status = runner.invoke(app, ["status", "--root", str(root)]).output
    _take(root, (NULL_RATE, {"row_count": 8, "non_null": "8"}))
    assert runner.invoke(app, ["check", "--root", str(root)]).exit_code == 0
    assert runner.invoke(app, ["status", "--root", str(root)]).output == status
