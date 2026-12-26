"""``fact probe intake`` refuses a line whose number is too large, by the name of its probe, and
goes on with the next line (issue #162).

A whole number of a JSON file has no largest value, a float has one, and Python does not read a
whole number of more than 4,300 digits. Both ended the command in a traceback: the lines before
the number were taken in, or none was, and the output did not name the probe.
"""

import json
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.model.loader import inspect_model
from factmodel.probes import fingerprint
from factmodel.probes.intake import LARGEST
from tests.probes.test_count_that_is_not_a_number import (
    FAN_OUT,
    GOOD,
    KEY,
    NEXT,
    NULL_RATE,
    _only_the_next_line_was_taken_in,
    _probe_file,
)
from tests.probes.test_retracted_record_and_counts_that_contradict import (
    HEADER,
    JOIN,
    _chinook,
    _files,
    _record,
)

# the text of each number, for Python does not write one of more than 4,300 digits either
TOO_LARGE = {
    "302 digits": "1" + "0" * 301,
    "310 digits": "1" + "0" * 309,
    "401 digits": "1" + "0" * 400,
    "4,300 digits": "1" + "0" * 4299,
    "4,301 digits": "1" + "0" * 4300,
    "4,301 digits, negative": "-1" + "0" * 4300,
    "1e400": "1e400",
}


def _intake(root: Path, *lines: tuple[str, str], header: str = json.dumps(HEADER)) -> str:
    """Take in result lines, each a probe and the text of its measurement; the output."""
    probes = inspect_model(root).model.probes
    texts = [
        f'{{"probe": "{probe}", "probe_fingerprint": "{fingerprint(probes[probe])}", '
        f'"measurement": {measurement}}}'
        for probe, measurement in lines
    ]
    path = root.parent / "results.jsonl"
    path.write_text("\n".join([header, *texts]) + "\n", encoding="utf-8")
    out = CliRunner().invoke(app, ["probe", "intake", str(path), "--root", str(root)])
    assert out.exit_code == 0, (out.output, out.exception)
    assert "0" * 50 not in out.output
    return out.output


def _with(probe: str, key: str, number: str) -> str:
    """The good counts of the probe with the text of a number under the key."""
    counts = {**{name: str(count) for name, count in GOOD[probe].items()}, key: number}
    return "{" + ", ".join(f'"{name}": {text}' for name, text in counts.items()) + "}"


def _good(probe: str) -> str:
    return json.dumps(GOOD[probe])


NEXT_LINE = (NEXT[0], json.dumps(NEXT[1]))


@pytest.mark.parametrize("number", list(TOO_LARGE.values()), ids=list(TOO_LARGE))
@pytest.mark.parametrize("key", ["target_rows", "source_rows", "a-key-of-the-runner"])
def test_a_number_too_large_refuses_its_line_only(tmp_path: Path, key: str, number: str) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    output = _intake(root, (JOIN, _with(JOIN, key, number)), NEXT_LINE)
    _only_the_next_line_was_taken_in(root, before, output)
    assert f"  rejected {JOIN}: not a finite non-negative number under {key}\n" in output


def test_the_result_after_each_refused_line_is_taken_in(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    output = _intake(
        root,
        (KEY, _with(KEY, "duplicate_keys", TOO_LARGE["401 digits"])),
        ("row-count-genre", '{"row_count": 9}'),
        (NULL_RATE, _with(NULL_RATE, "non_null", TOO_LARGE["4,301 digits"])),
        ("row-count-album", '{"row_count": 61}'),
        (FAN_OUT, _with(FAN_OUT, "rows_read", TOO_LARGE["1e400"])),
        ("row-count-artist", '{"row_count": 26}'),
    )
    assert output.startswith("3 in range, 0 out of range, 0 failed, 3 rejected; 3 files written\n")
    refused = [line.split(":")[0] for line in output.splitlines() if "rejected " in line]
    assert refused == [f"  rejected {probe}" for probe in (KEY, NULL_RATE, FAN_OUT)]
    after = _files(root)
    taken = {"row-count-genre": 9, "row-count-album": 61, "row-count-artist": 26}
    assert {name for name in after if after[name] != before.get(name)} == {
        _probe_file(probe) for probe in taken
    }
    for probe, count in taken.items():
        assert _record(root / _probe_file(probe))["measurement"] == {"row_count": count}


def test_a_row_count_too_large_is_not_the_rows_of_a_source(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    number = TOO_LARGE["401 digits"]
    output = _intake(root, ("row-count-track", f'{{"row_count": {number}}}'), (JOIN, _good(JOIN)))
    assert output.startswith("1 in range, 0 out of range, 0 failed, 1 rejected; 0 files written\n")
    assert (
        "  rejected row-count-track: not a finite non-negative number under row_count\n" in output
    )


@pytest.mark.parametrize("count", [2**53 + 1, 10**19 + 1, int(LARGEST)])
def test_a_large_whole_number_is_taken_in_exactly(tmp_path: Path, count: int) -> None:
    root = _chinook(tmp_path)
    path = root.parent / "results.jsonl"
    probe = inspect_model(root).model.probes[JOIN]
    line = {
        "probe": JOIN,
        "probe_fingerprint": fingerprint(probe),
        "measurement": {**GOOD[JOIN], "target_rows": count},
    }
    path.write_text(json.dumps(HEADER) + "\n" + json.dumps(line) + "\n", encoding="utf-8")
    out = CliRunner().invoke(app, ["probe", "intake", str(path), "--root", str(root)])
    assert "1 in range, 0 out of range, 0 failed, 0 rejected; 1 file written" in out.output
    assert _record(root / _probe_file(JOIN))["measurement"]["target_rows"] == count


@pytest.mark.parametrize(
    ("number", "said"),
    [
        ("1" + "0" * 300, "1 in range, 0 out of range, 0 failed, 0 rejected"),
        ("11" + "0" * 299, "0 in range, 0 out of range, 0 failed, 1 rejected"),
    ],
    ids=["10^300", "1.1 * 10^300"],
)
def test_the_limit_is_10_to_the_300(tmp_path: Path, number: str, said: str) -> None:
    root = _chinook(tmp_path)
    path = root.parent / "results.jsonl"
    path.write_text(
        json.dumps(HEADER)
        + f'\n{{"probe": "row-count-genre", "measurement": {{"row_count": {number}}}}}\n',
        encoding="utf-8",
    )
    for record in (root / "evidence" / "probes").glob("row-count-genre@*.yaml"):
        record.unlink()  # it names a fingerprint, and the line does not
    out = CliRunner().invoke(app, ["probe", "intake", str(path), "--root", str(root)])
    assert out.output.startswith(said), out.output


ROLLUP = """\
kind: probe
id: rollup-track
fact: track
probe_kind: rollup
entity: track
expected:
  beyond:
    max: 0
dialect: sqlite
sql: SELECT 1 AS parents_compared, 1 AS exact, 0 AS within_rounding, 0 AS beyond
"""


def test_the_largest_counts_can_be_added(tmp_path: Path) -> None:
    """Intake adds three counts of a rollup. Two of the largest whole numbers a float holds
    make one that it does not hold."""
    root = _chinook(tmp_path)
    (root / "probes" / "rollup-track.yaml").write_text(ROLLUP, encoding="utf-8")

    def line(count: int) -> tuple[str, str]:
        counts = {"parents_compared": 1.5, "exact": count, "within_rounding": count, "beyond": 0}
        return "rollup-track", json.dumps(counts)

    output = _intake(root, line(int(sys.float_info.max)), NEXT_LINE)
    assert (
        "rejected rollup-track: not a finite non-negative number under exact, within_rounding"
        in (output)
    )
    assert _intake(root, line(int(LARGEST))).startswith("1 in range, 0 out of range")


def test_a_number_too_large_outside_the_counts_changes_nothing(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    probe = inspect_model(root).model.probes[JOIN]
    path = root.parent / "results.jsonl"
    path.write_text(
        json.dumps(HEADER)
        + f'\n{{"probe": "{JOIN}", "probe_fingerprint": "{fingerprint(probe)}", '
        + f'"elapsed": {TOO_LARGE["4,301 digits"]}, "measurement": {_good(JOIN)}}}\n'
        + f'{{"probe": {TOO_LARGE["4,301 digits"]}, "measurement": {_good(JOIN)}}}\n',
        encoding="utf-8",
    )
    out = CliRunner().invoke(app, ["probe", "intake", str(path), "--root", str(root)])
    assert out.output == (
        "1 in range, 0 out of range, 0 failed, 1 rejected; 0 files written\n"
        "  rejected unknown probe inf\n"
    )
    assert _files(root) == before


@pytest.mark.parametrize("number", ["4,301 digits", "4,301 digits, negative"])
def test_a_header_with_a_number_too_large_stops_the_command(tmp_path: Path, number: str) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    header = json.dumps({**HEADER, "pin": 0}).replace(": 0", f": {TOO_LARGE[number]}")
    path = root.parent / "results.jsonl"
    path.write_text(f"{header}\n", encoding="utf-8")
    out = CliRunner().invoke(app, ["probe", "intake", str(path), "--root", str(root)])
    assert out.exit_code == 1
    assert out.output == f"{path}: the header line holds a number too large under ['pin']\n"
    assert _files(root) == before


@pytest.fixture
def _digits() -> Iterator[None]:
    limit = sys.get_int_max_str_digits()
    yield
    sys.set_int_max_str_digits(limit)


@pytest.mark.usefixtures("_digits")
@pytest.mark.parametrize("limit", [0, 640])
def test_the_digit_limit_of_the_interpreter_is_read_and_not_changed(
    tmp_path: Path, limit: int
) -> None:
    """0 takes the limit off, 640 is the lowest one Python allows."""
    root = _chinook(tmp_path)
    before = _files(root)
    sys.set_int_max_str_digits(limit)
    output = _intake(root, (JOIN, _with(JOIN, "target_rows", "1" + "0" * 4300)), NEXT_LINE)
    assert sys.get_int_max_str_digits() == limit
    _only_the_next_line_was_taken_in(root, before, output)
    assert f"  rejected {JOIN}: not a finite non-negative number under target_rows\n" in output
