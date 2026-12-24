"""Which numbers ``same_rows`` calls the same (D-030).

A whole number is compared exactly, another number of size 1 or more to six decimal places, a
smaller one to ``SMALL_DIGITS`` significant digits, and one below ``ZERO`` is 0. A float of size
1 or more keeps the form 0.5.3 gave it. An integer and a ``Decimal`` become a float only in a
column one side returns as floats, as ``EXCEPT`` has it on DuckDB and PostgreSQL. NaN is the same
as NaN, as ``EXCEPT`` has it on DuckDB, SQLite and PostgreSQL. ``1.0`` and ``True`` are the same,
as before.
"""

import importlib.util
import math
import os
from decimal import Decimal
from fractions import Fraction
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
    ("2**53 + 1 and the float it becomes", 2**53 + 1, float(2**53), True),
    ("2**53 + 2 and a float it does not become", 2**53 + 2, float(2**53), False),
    ("whole numbers no float reaches", 10**400, 10**400 + 1, False),
    ("a whole number no float reaches and a float", 10**400, 1e300, False),
    ("a mean as NUMERIC and as DOUBLE", Decimal("42000000000.33333333"), 42000000000.333336, True),
    (
        "two Decimals of nine places below 2**33",
        Decimal("1399927662.308176400"),
        Decimal("1399927662.308177590"),
        False,
    ),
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
        "a large Decimal and the float it becomes",
        Decimal("1000000000000000.01"),
        1000000000000000.01,
        True,
    ),
    ("a Decimal between two sixth places and its float", Decimal("1.0000005"), 1.0000005, True),
    ("a Decimal tie goes to the even place", Decimal("3.0000005"), Decimal(3), True),
    ("a Decimal is rounded, not cut", Decimal("3.0000009"), Decimal("3.000001"), True),
    ("two small Decimals", Decimal("0.00000032"), Decimal("0.00000041"), False),
    ("a Decimal NaN and NaN", Decimal("NaN"), NAN, True),
    ("a signalling NaN and NaN", Decimal("sNaN"), NAN, True),
    ("a signalling NaN and a Decimal NaN", Decimal("sNaN"), Decimal("NaN"), True),
    ("two Decimal infinities", Decimal("Infinity"), Decimal("Infinity"), True),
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


def _six_places(number: Decimal) -> int:
    """The number in millionths, a tie to the even one, with no float and no Decimal context."""
    return round(Fraction(number) * 10**6)


@given(
    st.integers(min_value=-(10**40), max_value=10**40),
    st.integers(min_value=0, max_value=9),
    st.integers(min_value=-1500, max_value=1500),
)
def test_two_decimals_are_the_same_to_six_places_at_any_size(
    n: int, places: int, step: int
) -> None:
    left, right = Decimal(f"{n}e-{places}"), Decimal(f"{n + step}e-{places}")
    if min(abs(n), abs(n + step)) >= 10**places:
        same = _six_places(left) == _six_places(right)
        assert same_rows([(left,)], [(right,)]) is same


@given(st.one_of(WHOLE, st.decimals(allow_nan=False, min_value=-(10**30), max_value=10**30)))
def test_a_number_is_the_same_as_the_float_it_becomes(number: int | Decimal) -> None:
    assert same_rows([(number,)], [(float(number),)])


# rows of each side, the same
COLUMNS: list[tuple[str, list[Any], list[Any], bool]] = [
    ("a float in another column", [(2**53, 0.5)], [(2**53 + 1, 0.5)], False),
    ("a float in another row, on both sides", [(2**53,), (0.5,)], [(2**53 + 1,), (0.5,)], False),
    ("floats on one side", [(2**53 + 1,), (3,)], [(float(2**53),), (3.0,)], True),
    ("floats and a NULL on one side", [(2**53 + 1,), (None,)], [(float(2**53),), (None,)], True),
    ("floats and other rows", [(2**53 + 1,), (3,)], [(float(2**53),), (4.0,)], False),
    ("one row twice", [(2**53,), (2**53,), (1,)], [(2**53,), (1,), (1,)], False),
    ("no row", [], [], True),
    ("no row and one of NULL", [], [(None,)], False),
]


@pytest.mark.parametrize(
    ("left", "right", "same"), [c[1:] for c in COLUMNS], ids=[c[0] for c in COLUMNS]
)
def test_a_column_is_compared_as_floats_when_a_side_returns_floats(
    left: list[Any], right: list[Any], same: bool
) -> None:
    assert same_rows(iter(left), iter(right)) is same
    assert same_rows(iter(right), iter(left)) is same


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


def test_two_ways_to_write_a_mean_are_the_same_on_postgres() -> None:
    """``AVG`` is a NUMERIC, and ``SUM / COUNT`` a DOUBLE by the cast the harness writes."""
    dsn = os.environ.get("FACT_PG_DSN")
    if dsn is None:
        pytest.skip("needs FACT_PG_DSN")
    values = "(VALUES (41000000000), (52000000000), (33000000001)) AS v(x)"
    mean, ratio = (
        compare.bind(f"SELECT {form} AS mean FROM {values}", {})
        for form in ("AVG(v.x)", "SUM(v.x) / COUNT(v.x)")
    )
    left, right = (harness._fetch(dsn, compare.render(q, "postgres")) for q in (mean, ratio))
    assert left is not None
    assert right is not None
    assert (type(left[0][0]), type(right[0][0])) == (Decimal, float)
    assert same_rows(left, right)
    counts = harness._fetch(dsn, compare.render(compare.count_query(mean, ratio), "postgres"))
    assert counts == [(1, 1, 0, 0)]
