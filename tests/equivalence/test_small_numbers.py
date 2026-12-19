"""Which numbers ``same_rows`` calls the same (D-030).

A whole number is compared exactly, another number of size 1 or more to six decimal places, a
smaller one to ``SMALL_DIGITS`` significant digits, and one below ``ZERO`` is 0. Numbers of size
1 or more keep the form 0.5.3 gave them, so no accepted run changes. NaN is the same as NaN, as
``EXCEPT`` has it on DuckDB, SQLite and PostgreSQL. ``1.0`` and ``True`` are the same, as before.
"""

import math
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from factmodel.equivalence import compare
from factmodel.equivalence.compare import same_rows

NAN = float("nan")
# name, left, right, the same
PAIRS: list[tuple[str, Any, Any, bool]] = [
    ("two small ratios", 3.2e-7, 4.1e-7, False),
    ("a small ratio and 0", 4e-7, 0, False),
    ("a small ratio and its negative", -3.2e-7, 3.2e-7, False),
    ("0.000123 and 0.000124", 0.000123, 0.000124, False),
    ("0.0001234567 and 0.0001234568", 0.0001234567, 0.0001234568, False),
    ("what float arithmetic leaves of 0, and 0", 0.1 + 0.2 - 0.3, 0, True),
    ("0.1 + 0.2 and 0.3", 0.1 + 0.2, 0.3, True),
    ("2156.07 and 2156.0700000001", 2156.07, 2156.0700000001, True),
    ("2156.07 and 2156.08", 2156.07, 2156.08, False),
    ("1e12 and 1e12 + 0.001", 1e12, 1e12 + 0.001, False),
    ("7 and 7.0", 7, 7.0, True),
    ("1.0 and True", 1.0, True, True),
    ("1 and '1'", 1, "1", False),
    ("NaN and NaN (two values)", NAN, float("nan"), True),
    ("NaN and NULL", NAN, None, False),
    ("NaN and 0", NAN, 0, False),
    ("infinity and infinity", math.inf, math.inf, True),
    ("infinity and its negative", math.inf, -math.inf, False),
    ("NULL and NULL", None, None, True),
    ("a whole number past 2**53 and the next", 2**53 + 2, 2**53 + 4, False),
    ("a Decimal and its float", Decimal("0.000123"), 0.000123, True),
    ("a small ratio and the same to 7 digits", 0.00012345671, 0.00012345674, True),
    ("ZERO itself and 0", 1e-12, 0, False),
    ("below ZERO and 0", 9.9e-13, 0, True),
]


@pytest.mark.parametrize(
    ("left", "right", "same"), [p[1:] for p in PAIRS], ids=[p[0] for p in PAIRS]
)
def test_which_numbers_are_the_same(left: Any, right: Any, same: bool) -> None:
    assert same_rows([(left,)], [(right,)]) is same
    assert same_rows([(right,)], [(left,)]) is same


def test_the_bounds_are_the_ones_the_record_names() -> None:
    assert (compare.SMALL_DIGITS, compare.ZERO) == (7, 1e-12)


def _form_of_0_5_3(value: Any) -> Any:
    """``_cell`` as 0.5.3 had it, for a number."""
    number = float(value)
    return round(number, 6) if not number.is_integer() else int(number)


LARGE = st.floats(allow_nan=False, allow_infinity=False).filter(lambda x: abs(x) >= 1)


@given(LARGE)
def test_a_number_of_size_1_or_more_keeps_its_form(number: float) -> None:
    assert compare._cell(number) == _form_of_0_5_3(number)
    assert type(compare._cell(number)) is type(_form_of_0_5_3(number))


@given(st.integers(min_value=-(10**30), max_value=10**30).filter(lambda n: n != 0))
def test_a_whole_number_keeps_its_form(number: int) -> None:
    assert compare._cell(number) == _form_of_0_5_3(number)
    assert compare._cell(Decimal(number)) == _form_of_0_5_3(number)


@given(LARGE, LARGE)
def test_two_numbers_of_size_1_or_more_are_the_same_as_in_0_5_3(a: float, b: float) -> None:
    before = _form_of_0_5_3(a) == _form_of_0_5_3(b)
    assert same_rows([(a,)], [(b,)]) is before
