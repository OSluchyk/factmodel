"""A ``join_match`` record whose counts contradict each other gives no count (issue #86): the
join table of a layer and ``fact lookup --layer`` show ``not measured`` for that side, as
section 6 of spec/VOCABULARY.md says, and the check of D-034 reads the same."""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.core import derived
from factmodel.equivalence import trace as tracing
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model

ROOT = Path(__file__).resolve().parents[2]
LAYER = "customer-purchases"
TABLE = Path("semantic") / LAYER / "generated" / "joins.tsv"
PIN = "sqlite:chinook@2026-10-23"
JOIN = "join-match-track-to-genre"
ROWS = "row-count-track"
NONE = derived.NOT_MEASURED
runner = CliRunner()

# the committed records: track holds 300 rows, 296 with a genre key, each finds its genre;
# 8 genres, each has a track
AS_COMMITTED = ["4", "0", PIN]


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "chinook"
    shutil.copytree(
        ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out", "expected")
    )
    return root


def _edit(root: Path, probe: str, *swaps: tuple[str, str | None]) -> None:
    """Change lines of the committed record of the probe; None takes the line out."""
    path = root / "evidence" / "probes" / f"{probe}@2026-10-23.yaml"
    text = path.read_text(encoding="utf-8")
    for old, new in swaps:
        assert f"    {old}\n" in text, old
        text = text.replace(f"    {old}\n", "" if new is None else f"    {new}\n")
    path.write_text(text, encoding="utf-8")


def _cells(root: Path) -> list[str]:
    return derived.unmatched(load_model(root), "track.to-genre").cells()


def test_the_committed_record_is_the_one_these_cases_edit(tmp_path: Path) -> None:
    assert _cells(_copy(tmp_path)) == AS_COMMITTED


@pytest.mark.parametrize(
    ("swaps", "target"),
    [
        # the record says no target row was read and three were without a source
        ([("target_rows: 8", "target_rows: 0"), ("orphans_right: 0", "orphans_right: 3")], NONE),
        # more rows without a source than rows read
        ([("orphans_right: 0", "orphans_right: 9")], NONE),
        # a negative count is not "rows were read"
        ([("target_rows: 8", "target_rows: -1")], NONE),
        ([("orphans_right: 0", "orphans_right: -1")], NONE),
        ([("target_rows: 8", "target_rows: -1"), ("orphans_right: 0", "orphans_right: 3")], NONE),
        # a count of rows is a whole number
        ([("target_rows: 8", "target_rows: 8.5")], NONE),
        ([("orphans_right: 0", "orphans_right: 0.5")], NONE),
        ([("target_rows: 8", "target_rows: .inf")], NONE),
        ([("target_rows: 8", "target_rows: .nan")], NONE),
        ([("orphans_right: 0", "orphans_right: .nan")], NONE),
        # a record without target_rows and with a count that is no count
        ([("target_rows: 8", None), ("orphans_right: 0", "orphans_right: -3")], NONE),
        # counts that agree are shown as before
        ([("orphans_right: 0", "orphans_right: 8")], "8"),
        ([("orphans_right: 0", "orphans_right: 3")], "3"),
        ([("target_rows: 8", "target_rows: 8.0")], "0"),
        ([("target_rows: 8", None), ("orphans_right: 0", "orphans_right: 3")], "3"),
    ],
)
def test_the_target_side_of_a_record_that_contradicts_itself_is_not_measured(
    tmp_path: Path, swaps: list[tuple[str, str | None]], target: str
) -> None:
    root = _copy(tmp_path)
    _edit(root, JOIN, *swaps)
    # the source side keeps its count: its numbers are not touched
    assert _cells(root) == ["4", target, PIN]


@pytest.mark.parametrize(
    ("join", "rows", "source"),
    [
        # more keyed rows without a genre than keyed rows
        ([("orphans_left: 0", "orphans_left: 297")], [], NONE),
        ([("orphans_left: 0", "orphans_left: -1")], [], NONE),
        ([("orphans_left: 0", "orphans_left: 0.5")], [], NONE),
        ([("source_rows: 296", "source_rows: -296")], [], NONE),
        ([("source_rows: 296", "source_rows: .nan")], [], NONE),
        # more keyed rows than the table holds, or a row count that is no count
        ([("source_rows: 296", "source_rows: 301")], [], NONE),
        ([], [("row_count: 300", "row_count: -300")], NONE),
        ([], [("row_count: 300", "row_count: 300.5")], NONE),
        ([], [("row_count: 300", "row_count: .inf")], NONE),
        # the table read no row
        ([], [("row_count: 300", "row_count: 0")], NONE),
        # counts that agree are shown as before
        ([("orphans_left: 0", "orphans_left: 296")], [], "300"),
        ([("orphans_left: 0", "orphans_left: 2")], [], "6"),
        ([("source_rows: 296", "source_rows: 300")], [], "0"),
    ],
)
def test_the_source_side_of_records_that_contradict_each_other_is_not_measured(
    tmp_path: Path,
    join: list[tuple[str, str | None]],
    rows: list[tuple[str, str | None]],
    source: str,
) -> None:
    root = _copy(tmp_path)
    _edit(root, JOIN, *join)
    _edit(root, ROWS, *rows)
    # the target side keeps its count
    assert _cells(root) == [source, "0", PIN]


def test_the_table_and_fact_lookup_show_not_measured_for_the_first_case_of_the_issue(
    tmp_path: Path,
) -> None:
    root = _copy(tmp_path)
    _edit(
        root, JOIN, ("target_rows: 8", "target_rows: 0"), ("orphans_right: 0", "orphans_right: 3")
    )
    stage = next(s for s in run_gate(root).stages if s.name == "derived-not-authored")
    assert [i.code for i in stage.issues] == ["derived_file"]
    done = runner.invoke(app, ["project", "--root", str(root)])
    assert done.exit_code == 0 and f"wrote {TABLE.as_posix()}" in done.output
    lines = (root / TABLE).read_text(encoding="utf-8").splitlines()
    row = next(line.split("\t") for line in lines if line.startswith("track.to-genre\t"))
    assert row[-3:] == ["4", NONE, PIN]
    out = runner.invoke(app, ["lookup", "--root", str(root), "--layer", LAYER])
    assert out.exit_code == 0, out.output
    line = (
        "    rows with no partner (an inner join drops them): "
        f"track 4, genre not measured; on {PIN}"
    )
    assert line in out.output


def test_a_join_read_from_a_side_that_contradicts_itself_may_drop_rows(tmp_path: Path) -> None:
    # the check of D-034 reads the count of the table: no count is not shown to be safe
    unread = "SELECT g.Name FROM genre AS g JOIN track AS t ON t.GenreId = g.GenreId"
    root = _copy(tmp_path)
    model = load_model(root)
    assert tracing.trace(unread, model.layers[LAYER], model).dropped == ()
    _edit(root, JOIN, ("target_rows: 8", "target_rows: -1"))
    model = load_model(root)
    assert tracing.trace(unread, model.layers[LAYER], model).dropped == (
        "track.to-genre: rows of genre without a row of track are not measured",
    )


BIG = 2**63  # 9223372036854775808: a float holds neither it less one nor 10**30 less one


@pytest.mark.parametrize(
    ("join", "rows", "cells"),
    [
        # issue #161: a whole number of a record is read as it is written, at any size
        (
            [
                ("target_rows: 8", f"target_rows: {BIG}"),
                ("orphans_right: 0", f"orphans_right: {BIG - 1}"),
            ],
            [],
            ["4", str(BIG - 1), PIN],
        ),
        (
            [
                ("target_rows: 8", f"target_rows: {10**30}"),
                ("orphans_right: 0", f"orphans_right: {10**30 - 1}"),
            ],
            [],
            ["4", str(10**30 - 1), PIN],
        ),
        # one more row without a source than rows read: a contradiction, seen exactly
        (
            [
                ("target_rows: 8", "target_rows: 9007199254740993"),
                ("orphans_right: 0", "orphans_right: 9007199254740994"),
            ],
            [],
            ["4", NONE, PIN],
        ),
        (
            [
                ("target_rows: 8", "target_rows: 9007199254740993"),
                ("orphans_right: 0", "orphans_right: 9007199254740993"),
            ],
            [],
            ["4", "9007199254740993", PIN],
        ),
        (
            [("source_rows: 296", "source_rows: 99999999999999999996")],
            [("row_count: 300", "row_count: 100000000000000000000")],
            ["4", "0", PIN],
        ),
        (
            [("source_rows: 296", "source_rows: 100000000000000000001")],
            [("row_count: 300", "row_count: 100000000000000000000")],
            [NONE, "0", PIN],
        ),
        # a number written as a float does not say which whole number it is from 2^53 on
        ([("target_rows: 8", "target_rows: 9007199254740992.0")], [], ["4", NONE, PIN]),
        ([("target_rows: 8", "target_rows: 1.0e+30")], [], ["4", NONE, PIN]),
        ([], [("row_count: 300", "row_count: 1.0e+30")], [NONE, "0", PIN]),
        ([("target_rows: 8", "target_rows: 9007199254740991.0")], [], ["4", "0", PIN]),
    ],
)
def test_a_count_above_what_a_float_holds_is_read_as_the_record_writes_it(
    tmp_path: Path,
    join: list[tuple[str, str | None]],
    rows: list[tuple[str, str | None]],
    cells: list[str],
) -> None:
    root = _copy(tmp_path)
    _edit(root, JOIN, *join)
    _edit(root, ROWS, *rows)
    assert _cells(root) == cells


def test_a_whole_number_of_a_record_is_loaded_as_a_whole_number(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    _edit(root, JOIN, ("target_rows: 8", f"target_rows: {BIG + 1}"))
    record = load_model(root).evidence["ev-join-match-track-to-genre-2026-10-23"]
    assert record.measurement is not None
    assert record.measurement["target_rows"] == BIG + 1
    assert isinstance(record.measurement["target_rows"], int)
    assert record.measurement["match_rate"] == 1.0
    assert isinstance(record.measurement["match_rate"], float)
    # the table of the layer and the gate read the number without a traceback
    done = runner.invoke(app, ["project", "--root", str(root)])
    assert done.exit_code == 0, done.output
    stage = next(s for s in run_gate(root).stages if s.name == "evidence")
    assert not stage.issues


@pytest.mark.parametrize(
    "number",
    ["1" + "0" * 400, "0x1" + "0" * 2000, "0x1" + "0" * 20000],
    ids=["401 digits", "hexadecimal, 2001 digits", "hexadecimal, 20001 digits"],
)
def test_a_number_no_float_can_hold_is_no_number_of_a_measurement(
    tmp_path: Path, number: str
) -> None:
    # as before whole numbers were kept: the file does not validate, and nothing prints it
    root = _copy(tmp_path)
    _edit(root, JOIN, ("target_rows: 8", f"target_rows: {number}"))
    result = run_gate(root)
    stage = next(s for s in result.stages if s.name == "schema")
    assert [(i.file, i.code) for i in stage.issues] == [
        ("evidence/probes/join-match-track-to-genre@2026-10-23.yaml", "schema")
    ]
    for command in (["project"], ["status"], ["lookup", "--layer", LAYER]):
        out = runner.invoke(app, [*command, "--root", str(root)])
        assert out.exception is None or isinstance(out.exception, SystemExit), out.exception
