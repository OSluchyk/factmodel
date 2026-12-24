"""Which numbers ``same_rows`` calls the same (D-030).

A whole number is compared exactly, another number of size 1 or more to six decimal places, a
smaller one to ``SMALL_DIGITS`` significant digits, and one below ``ZERO`` is 0. A float of size
1 or more keeps the form 0.5.3 gave it. An integer and a ``Decimal`` do not pass through a float
where it cannot hold them. NaN is the same as NaN, as ``EXCEPT`` has it on DuckDB, SQLite and
PostgreSQL. ``1.0`` and ``True`` are the same, as before.
"""

import importlib.util
import math
from decimal import Decimal
from typing import Any

import pytest
import sqlglot
from hypothesis import given
from hypothesis import strategies as st

from factmodel.equivalence import compare, harness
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
    ("2**53 and the next", 2**53, 2**53 + 1, False),
    ("-2**53 and the one before", -(2**53), -(2**53) - 1, False),
    ("the two largest BIGINT", 2**63 - 2, 2**63 - 1, False),
    ("2**53 and the next, whole Decimals", Decimal(2**53), Decimal(2**53 + 1), False),
    ("a large integer and its Decimal", 2**53 + 1, Decimal("9007199254740993.00"), True),
    ("a large integer and the next as a Decimal", 2**53, Decimal("9007199254740993.00"), False),
    ("2**53 and its float", 2**53, float(2**53), True),
    ("2**53 + 1 and the float beside it", 2**53 + 1, float(2**53), False),
    ("whole numbers no float reaches", 10**400, 10**400 + 1, False),
    ("a large Decimal and the next cent", *map(Decimal, ("1e15", "1000000000000000.01")), False),
    (
        "two large Decimals a cent apart",
        Decimal("1000000000000000.01"),
        Decimal("1000000000000000.02"),
        False,
    ),
    (
        "two large negative Decimals a cent apart",
        Decimal("-1000000000000000.01"),
        Decimal("-1000000000000000.02"),
        False,
    ),
    (
        "two Decimals of 38 digits",
        Decimal("12345678901234567890123456789012.000001"),
        Decimal("12345678901234567890123456789012.000002"),
        False,
    ),
    (
        "two large Decimals past the sixth decimal place",
        Decimal("1000000000000000.0100001"),
        Decimal("1000000000000000.0100002"),
        True,
    ),
    (
        "a large Decimal that rounds to a whole number",
        Decimal("9007199254740993.0000001"),
        2**53 + 1,
        True,
    ),
    (
        "the text of a float and the binary value of it",
        Decimal("1000000000000000.1"),
        Decimal("1000000000000000.125"),
        False,
    ),
    ("a large Decimal and its float", Decimal("1234567890123.45"), 1234567890123.45, True),
    (
        "a large Decimal and a float that cannot hold it",
        Decimal("1000000000000000.01"),
        1000000000000000.01,
        False,
    ),
    ("a Decimal between two sixth places and its float", Decimal("1.0000005"), 1.0000005, True),
    ("a Decimal NaN and NaN", Decimal("NaN"), NAN, True),
    ("a signalling NaN and NaN", Decimal("sNaN"), NAN, True),
    ("a Decimal infinity and infinity", Decimal("-Infinity"), -math.inf, True),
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


WHOLE = st.integers(min_value=-(10**30), max_value=10**30)
NEAR = st.integers(min_value=-3, max_value=3)


@given(WHOLE, NEAR)
def test_two_whole_numbers_are_the_same_only_when_equal(number: int, step: int) -> None:
    other = number + step
    for left in (number, Decimal(number)):
        for right in (other, Decimal(other)):
            assert same_rows([(left,)], [(right,)]) is (step == 0)


@given(WHOLE.filter(lambda n: abs(n) >= 10**6), NEAR)
def test_two_decimals_are_the_same_to_six_places_at_any_size(millionths: int, step: int) -> None:
    left, right = (Decimal(f"{n}e-6") for n in (millionths, millionths + step))
    if abs(millionths + step) >= 10**6:
        assert same_rows([(left,)], [(right,)]) is (step == 0)


@given(st.integers(min_value=-(10**15), max_value=10**15), st.integers(min_value=0, max_value=20))
def test_a_decimal_of_15_digits_is_the_same_as_its_float(digits: int, places: int) -> None:
    number = Decimal(f"{digits}e-{places}")
    if places <= 6 or abs(number) < compare.WIDE:
        assert same_rows([(number,)], [(float(number),)])


@given(st.decimals(min_value=-compare.WIDE, max_value=compare.WIDE, allow_nan=False))
def test_a_decimal_a_float_can_hold_to_six_places_keeps_its_form(number: Decimal) -> None:
    assert compare._cell(number) == compare._cell(float(number))


def test_wide_is_where_a_float_stops_holding_six_places() -> None:
    assert math.ulp(math.nextafter(compare.WIDE, 0)) < 1e-6 < math.ulp(compare.WIDE)


@given(LARGE, LARGE)
def test_two_numbers_of_size_1_or_more_are_the_same_as_in_0_5_3(a: float, b: float) -> None:
    before = _form_of_0_5_3(a) == _form_of_0_5_3(b)
    assert same_rows([(a,)], [(b,)]) is before


DUCKDB = pytest.mark.skipif(
    importlib.util.find_spec("duckdb_engine") is None, reason="extra [duckdb] not installed"
)
BIGINT = [
    ("9007199254740992", "9007199254740993"),
    ("-9007199254740992", "-9007199254740993"),
    ("9223372036854775806", "9223372036854775807"),
]
# SQLite has no exact type for a number with a fraction
DECIMAL = [("1000000000000000.01", "1000000000000000.02")]


@pytest.mark.parametrize(
    ("url", "left", "right"),
    [("sqlite://", *pair) for pair in BIGINT]
    + [pytest.param("duckdb:///:memory:", *pair, marks=DUCKDB) for pair in BIGINT + DECIMAL],
)
def test_the_local_run_and_the_script_tell_two_large_numbers_apart(
    url: str, left: str, right: str
) -> None:
    dialect = url.split(":")[0]
    mine, theirs = (sqlglot.parse_one(f"SELECT {n} AS x") for n in (left, right))

    def fetch(query: sqlglot.Expr) -> list[tuple[Any, ...]]:
        rows = harness._fetch(url, compare.render(query, dialect))
        assert rows is not None
        return rows

    assert not same_rows(fetch(mine), fetch(theirs))
    assert same_rows(fetch(mine), fetch(mine))
    assert fetch(compare.count_query(mine, theirs)) == [(1, 1, 1, 1)]
