"""What a text shows of a value that reads no column (D-079)."""

import pytest
import sqlglot

from factmodel.equivalence import constants

ONE = [
    ("1", "(1)"),
    ("1", "1.0"),
    ("1", "2 - 1"),
    ("1", "ABS(-1)"),
    ("-1", "-(1.0)"),
    ("100", "1e2"),
    ("0.3", "0.1 + 0.2"),
    ("6", "2 * 3"),
    ("'A'", "('A')"),
    ("TRUE", "true"),
    ("ABS('a')", "ABS('a')"),
]
TWO = [("1", "2"), ("1", "-1"), ("'A'", "'a'"), ("TRUE", "FALSE"), ("1", "'1'"), ("'1'", "'1.0'")]
NOT_SHOWN = [
    "MY_FN(1)",
    ":id",
    "?",
    "CURRENT_DATE",
    "4 / 2",
    "CAST(1 AS INTEGER)",
    "1e",
    "1e9999",
    "-'1'",
    "'a' + 1",
    "DATE '2024-01-01'",
    "ABS(:id)",
    "2 - RANDOM()",
]


@pytest.mark.parametrize("one, other", ONE)
def test_one_value(one: str, other: str) -> None:
    values = [constants.fixed(sqlglot.parse_one(v)) for v in (one, other)]
    assert values[0] is not None and values[0] == values[1]


@pytest.mark.parametrize("one, other", TWO)
def test_two_values(one: str, other: str) -> None:
    values = [constants.fixed(sqlglot.parse_one(v)) for v in (one, other)]
    assert None not in values and values[0] != values[1]


@pytest.mark.parametrize("text", NOT_SHOWN)
def test_a_value_the_text_does_not_show(text: str) -> None:
    assert constants.fixed(sqlglot.parse_one(text)) is None


def test_only_two_functions_are_known_to_give_another_value() -> None:
    for text, another in {
        "RANDOM()": True,
        "ABS(RAND()) % 2 + 1": True,
        "gen_random_uuid()": False,
        "ABS(1)": False,
    }.items():
        assert constants.may_change(sqlglot.parse_one(text)) == another, text
