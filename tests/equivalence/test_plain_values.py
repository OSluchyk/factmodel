"""What the words of a value show of it (D-079)."""

import time

import pytest

from factmodel.equivalence import plain_values
from factmodel.equivalence.plain_values import Value
from factmodel.equivalence.words import Words

ONE = [
    ("1", "(1)"),
    ("1", "1.0"),
    ("1", "1e0"),
    ("1", "- -1"),
    ("1", "2 - 1"),
    ("1", "10 - 2 * 3 - 3"),
    ("-5", "1 - 2 * 3"),
    ("6", "(1 + 2) * 2"),
    ("1", "ABS(-1)"),
    ("-1", "-(1.0)"),
    ("100", "1e2"),
    ("0.3", "0.1 + 0.2"),
    (".3", "3e-1"),
    ("6", "2 * 3"),
    ("99", "1e2-1"),
    ("149.5", "1.5e2-0.5"),
    ("1", "1.e0+.5e1-.5-4.5"),
    ("'A'", "('A')"),
    ("TRUE", "true"),
    ("ABS('a')", "abs(('a'))"),
]
TWO = [
    *(("1", "2"), ("1", "-1"), ("'A'", "'a'"), ("TRUE", "FALSE"), ("1", "'1'"), ("'1'", "'1.0'")),
    *(("1", "TRUE"), ("ABS('a')", "'a'")),
]
NOT_SHOWN = [
    *("MY_FN(1)", ":id", "?", "CURRENT_DATE", "4 / 2", "5 % 3", "1 + 4 / 2", "'a' || 'b'"),
    *("1 || 2", "CAST(1 AS INTEGER)", "1::int", "1e9999", "-'1'", "'a' + 1", "DATE '2024-01-01'"),
    *("INTERVAL 1 DAY", "ABS(:id)", "ABS(1, 2)", "dbo.ABS(1)", "2 - RANDOM()", "9" * 1000),
]


def _value(text: str) -> Value:
    return plain_values.value(Words.of(text), lambda parts: False)


@pytest.mark.parametrize("one, other", ONE)
def test_one_value(one: str, other: str) -> None:
    assert _value(one).shown is not None
    assert _value(one).shown == _value(other).shown


@pytest.mark.parametrize("one, other", TWO)
def test_two_values(one: str, other: str) -> None:
    shown = [_value(one).shown, _value(other).shown]
    assert None not in shown and shown[0] != shown[1]


@pytest.mark.parametrize("text", NOT_SHOWN)
def test_a_value_the_text_does_not_show(text: str) -> None:
    assert _value(text).shown is None


def test_a_long_call_is_read_in_bounded_work() -> None:
    start = time.monotonic()
    _value(f"f({', '.join(['1'] * 30_000)})")
    assert time.monotonic() - start < 20


def test_a_long_product_of_large_numbers_is_read_in_bounded_work() -> None:
    start = time.monotonic()
    assert _value(" * ".join(["1e999"] * 5000)).shown is None
    assert time.monotonic() - start < 20


def test_only_two_functions_are_known_to_give_another_value() -> None:
    for text, another in {
        "RANDOM()": True,
        "ABS(RAND()) % 2 + 1": True,
        "pg_catalog.random()": True,
        "-CAST(f(1, random()) AS INT)::text": True,
        "'a' || random()": True,
        "gen_random_uuid()": False,
        "ABS(1)": False,
    }.items():
        assert _value(text).may_change == another, text


# the parser refuses several of these, so the trace of a statement would show nothing of them
@pytest.mark.parametrize(
    "text",
    [
        *("CONVERT(date, '2024-01-01')", "0x1F", ":1", "`day`", "[day]", "X'00'", "E'a'", "1_000"),
        *(
            "?1",
            "%s",
            "%(name)s",
            "'a'::LONG VARCHAR",
            "CAST('a')",
            "CAST('a' AS)",
            "$name",
            "N'a'",
        ),
        *("'a'::DATE WITH TIME ZONE", "'a'::TIME WITH TIME", "1::NUMERIC(1,)", "f(1,)", "f(,1)"),
        *(
            "1e5.",
            "1e5.-1",
            "1e2-1.5.",
            "1.5.2",
            ".",
            ".5.",
            "1.5e2-0.5e",
            *("1é", "1+1é", "a.5"),
            "1x",
            "1e",
            "1e2-",
            "1::BIT VARYING",
            "1::NATIONAL CHARACTER",
        ),
        *("", "1 +", "||", "(1", "1)", "f(1", "()", "- -", "INTERVAL", "INTERVAL -", "1::", "a.b."),
        *("SELECT(1)", "(SELECT (1))", "'a' 'b'", "1 2", "INTERVAL '1' 'DAY'", "INTERVAL - '1'"),
    ],
)
def test_no_value(text: str) -> None:
    with pytest.raises(plain_values.NotListed):
        _value(text)


@pytest.mark.parametrize("text", ["interval - 1", "current_date", "day", "i.day", "day.f(1)"])
def test_a_column_is_no_value(text: str) -> None:
    columns = (["interval"], ["current_date"], ["day"], ["i", "day"])
    with pytest.raises(plain_values.NotListed):
        plain_values.value(Words.of(text), lambda parts: parts in columns)
