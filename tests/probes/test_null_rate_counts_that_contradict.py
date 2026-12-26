"""``fact probe intake`` refuses a ``null_rate`` result whose two counts cannot both be true
(D-070, issue #225): the rows with a value are among the rows, and both are whole numbers.

Such a line was taken in as ``confirmed``, with a share of missing values of -0.125 for 9 rows
with a value of 8, and the fact gained it as evidence.
"""

from pathlib import Path

import pytest

from factmodel.probes.build import null_rate_contradiction
from tests.probes.test_count_that_is_not_a_number import (
    NEXT,
    NULL_RATE,
    _by_hand,
    _only_the_next_line_was_taken_in,
    _probe_file,
    _sql,
)
from tests.probes.test_retracted_record_and_counts_that_contradict import (
    _chinook,
    _files,
    _record,
    _take,
)

CONTRADICTING: dict[str, tuple[dict[str, float], str]] = {
    "9 of 8": ({"row_count": 8, "non_null": 9}, "non_null is 9, above row_count, 8"),
    "3 of 0": ({"row_count": 0, "non_null": 3}, "non_null is 3, above row_count, 0"),
    "7.5 of 8": (
        {"row_count": 8, "non_null": 7.5},
        "non_null is 7.5, not a whole number of rows",
    ),
    "8 of 8.5": (
        {"row_count": 8.5, "non_null": 8},
        "row_count is 8.5, not a whole number of rows",
    ),
}


@pytest.mark.parametrize(("counts", "why"), CONTRADICTING.values(), ids=CONTRADICTING.keys())
def test_counts_that_contradict_are_refused_and_the_record_stays(
    tmp_path: Path, counts: dict[str, float], why: str
) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    output = _take(root, (NULL_RATE, counts), NEXT)
    _only_the_next_line_was_taken_in(root, before, output)
    assert (
        f"  rejected {NULL_RATE}: the counts contradict each other ({why}), so the result "
        "counts nothing\n"
    ) in output


def test_a_file_that_holds_the_line_alone_is_refused_too(tmp_path: Path) -> None:
    """The rule needs no ``row_count`` line of the entity in the file."""
    root = _chinook(tmp_path)
    before = _files(root)
    output = _take(root, (NULL_RATE, {"row_count": 8, "non_null": 9}))
    assert output.startswith("0 in range, 0 out of range, 0 failed, 1 rejected; 0 files written\n")
    assert _files(root) == before


@pytest.mark.parametrize("rows", [7, 9])
def test_the_row_count_line_of_the_entity_is_not_compared(tmp_path: Path, rows: int) -> None:
    """Item 6 of D-070: the other count is of another moment."""
    root = _chinook(tmp_path)
    counts = {"row_count": 8, "non_null": 8}
    output = _take(root, ("row-count-genre", {"row_count": rows}), (NULL_RATE, counts))
    assert "2 in range, 0 out of range, 0 failed, 0 rejected" in output
    record = _record(root / _probe_file(NULL_RATE))
    assert (record["status"], record["measurement"]) == ("confirmed", {**counts, "null_rate": 0.0})


def test_counts_that_contradict_are_not_judged_by_a_bound(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    _by_hand(root, NULL_RATE, _sql(root, NULL_RATE), expected={"null_rate": {"max": 0.1}})
    before = _files(root)
    output = _take(root, (NULL_RATE, {"row_count": 8, "non_null": 0.5}), NEXT)
    _only_the_next_line_was_taken_in(root, before, output)
    assert "non_null is 0.5, not a whole number of rows" in output


@pytest.mark.parametrize(
    ("counts", "rate"),
    [
        ({"row_count": 9, "non_null": 9}, 0.0),
        ({"row_count": 9, "non_null": 0}, 1.0),
        ({"row_count": 9.0, "non_null": 6.0}, 0.333333),
        ({"row_count": 2**53 + 2, "non_null": 2**53 + 1}, 0.0),
    ],
    ids=["all", "none", "floats that are whole", "above 2^53"],
)
def test_counts_that_can_be_true_are_taken_in_as_before(
    tmp_path: Path, counts: dict[str, float], rate: float
) -> None:
    root = _chinook(tmp_path)
    assert "1 in range, 0 out of range, 0 failed, 0 rejected" in _take(root, (NULL_RATE, counts))
    record = _record(root / _probe_file(NULL_RATE))
    assert (record["status"], record["measurement"]) == ("confirmed", {**counts, "null_rate": rate})


def test_no_row_is_no_contradiction(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    output = _take(root, (NULL_RATE, {"row_count": 0, "non_null": 0}))
    assert "0 failed, 0 rejected" in output and f"read no row {NULL_RATE}\n" in output


@pytest.mark.parametrize(
    "value", [float("nan"), float("inf"), -1, 0.5, True], ids=["nan", "inf", "-1", "0.5", "true"]
)
@pytest.mark.parametrize("key", ["row_count", "non_null"])
def test_a_value_that_is_no_count_of_rows_contradicts(key: str, value: float) -> None:
    why = null_rate_contradiction({"row_count": 5, "non_null": 5, key: value})
    assert why is not None and why.startswith(f"{key} is ") and "not a whole number" in why


def test_counts_are_compared_and_shown_exactly_and_a_lone_count_is_none() -> None:
    big = 2**53
    assert null_rate_contradiction({"row_count": big, "non_null": big}) is None
    why = null_rate_contradiction({"row_count": big, "non_null": big + 1})
    assert why == f"non_null is {big + 1}, above row_count, {big}"
    assert null_rate_contradiction({"row_count": 8}) is None
    assert null_rate_contradiction({"non_null": 8, "null_rate": -0.125}) is None
