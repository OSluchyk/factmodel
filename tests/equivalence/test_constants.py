"""Which constants of a text are taken for two values (D-079). Two is said only where that
is plain: else a right reference would be an error."""

import pytest
import sqlglot

from factmodel.equivalence import constants

TWO = [
    ("1", "2"),
    ("1", "(2)"),
    ("-1", "1"),
    ("1", "'2'"),
    ("'1'", "'2'"),
    ("'10'", "'1000'"),
    ("'A'", "'B'"),
    ("'INV-1'", "'INV-22'"),
    ("N'A'", "N'B'"),
    ("'2024-01-01'", "'2024-02-01'"),
    ("'2024-01-01'", "'2024-12-31 23:59:59.999'"),
    ("'2024-01-01'", "'2024-12-31T23:59:59Z'"),
    ("TIMESTAMPTZ '2024-01-01'", "TIMESTAMPTZ '2024-12-31'"),
    ("CAST('2024-01-01' AS CHAR(80))", "'2024-12-31'"),
    ("'2024-01'", "'2024-02'"),
    ("'#1'", "'#2'"),
    ("'2024-02-01'", "'2024-02-31'"),
    ("'2024-02-01'", "'2024-02-29 9:00'"),
    ("'2024-01-01 '", "'2024-01-02'"),
    ("CAST('20240101' AS INTEGER)", "CAST('20240102' AS INTEGER)"),
    ("CAST(20240101 AS BIGINT)", "CAST(20240131 AS BIGINT)"),
    ("CAST(1 AS VARCHAR(10))", "CAST(2 AS VARCHAR(10))"),
    ("CAST('2024-01-01' AS VARCHAR(10))", "CAST('2024-01-31' AS VARCHAR(10))"),
    ("CAST('A' AS CHAR)", "CAST('B' AS CHAR)"),
    ("16777216", "16777217"),
    ("'N'", "'F'"),
    ("'INV-20240101'", "'INV-20240102'"),
    ("'{a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11}'", "'b0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'"),
    ("'A+'", "'A-'"),
    ("'A-1'", "'A1'"),
    ("'C#'", "'C++'"),
    ("'Y'", "'N'"),
    ("'true'", "'false'"),
    ("DATE '2024-01-01'", "DATE '2024-01-02'"),
    ("CAST('2024-01-01' AS TIMESTAMP(3))", "'2024-01-02'"),
    ("CAST(1 AS TEXT)", "CAST(2 AS TEXT)"),
    ("CAST(1 AS INTEGER)", "CAST(2 AS DECIMAL(10, 2))"),
    ("CAST('a' AS VARCHAR(3))", "CAST('b' AS VARCHAR(3))"),
    (
        "'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::uuid",
        "'b0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::uuid",
    ),
    (":a", ":b"),
    (":a", "1"),
    ("@a", "@b"),
    ("z.a", "z.b"),
    ("?", "?"),
    ("(SELECT MIN(a) FROM t)", "(SELECT MAX(a) FROM t)"),
    ("(SELECT MIN(a) FROM t)", "10"),
    ("random()", "random()"),
]
NOT_SHOWN = [
    # one value
    ("1", "(1)"),
    ("1.0", "1.00"),
    ("1", "'1'"),
    ("1", "1e0"),
    ("-1", "-(1.0)"),
    (":a", "CAST(:a AS INTEGER)"),
    ("z.a", "(z.a)"),
    ("'2024-01-01'", "'2024-01-01 00:00:00'"),
    ("'2024-01-01 10:00'", "'2024-01-01T10:00:00'"),
    ("DATE '2024-01-01'", "CAST('2024-01-01 09:00' AS DATE)"),
    # one value in a column of some type
    ("'1'", "'01'"),
    ("'1.1'", "'1.10'"),
    ("'2024-01-01'", "'20240101'"),
    ("'2024-1-1'", "'2024-01-01'"),
    ("'2024/01/01'", "'2024-01-01'"),
    ("'Jan 1, 2024'", "'2024-01-01'"),
    ("'9:00'", "'09:00'"),
    ("TIME '10:00'", "TIME '10:00:00'"),
    ("'2024-01-01 00:00:00 UTC'", "'2024-01-01 00:00:00+00'"),
    ("'A0EEBC99-9C0B-4EF8-BB6D-6BB9BD380A11'", "'a0eebc999c0b4ef8bb6d6bb9bd380a11'"),
    ("'a'", "'A '"),
    ("'Jos\u00e9'", "'JOSE'"),
    ("'7A'", "'10B'"),
    ("'2024-0001'", "'2024-0002'"),
    ("'01/01/2024'", "'12/31/2024'"),
    ("'2024-01-01 00:00:00.000'", "'2024-01-02 23:59:59.999'"),
    ("'A'", "'7A'"),
    ("'1.3'", "'1.4'"),
    ("'{a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11}'", "'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'"),
    ("'20240101 00:00:00'", "'20240101 23:59:59'"),
    ("'2024-01-01 8:00'", "'2024-01-01 9:00'"),
    ("'2024-01-01 08'", "'2024-01-01 17'"),
    ("'2024/01/01 00:00'", "'2024/01/01 23:59'"),
    ("'01/31/2024 08:00'", "'01/31/2024 17:00'"),
    ("'20240101T000000'", "'20240101T235959'"),
    ("'Jan 31 2024 00:00'", "'Jan 31 2024 23:59'"),
    ("'2024-01-01 23:59:59.999'", "'2024-01-02'"),
    ("'2024-01-01T22:00:00-12:00'", "'2024-01-03T00:00:00+14:00'"),
    ("'2024-01-01'::timetz", "'2024-02-01'::timetz"),
    ("1", "'A'"),
    ("1", "1.5"),
    ("1.5", "2.5"),
    ("1", "CAST(2.7 AS INTEGER)"),
    ("'2024-01-01'", "'2024-01-01 23:59:59'"),
    ("'2024-01-01 00:00'", "'2024-01-01T23:59:59.999'"),
    ("'2024-01-01 24:00:00'", "'2024-01-02'"),
    ("'2024-01-01 23:30:00+00'", "'2024-01-02 00:30:00+01'"),
    ("'t'", "'true'"),
    ("TRUE", "'yes'"),
    ("1", "'0x1'"),
    # one value once a cast has cut or rounded it
    ("CAST(1.2 AS INTEGER)", "CAST(1.4 AS INTEGER)"),
    ("CAST(1.5 AS INTEGER)", "CAST(2.5 AS INTEGER)"),
    ("16777216", "CAST(16777217 AS REAL)"),
    ("CAST(1 AS BOOLEAN)", "CAST(2 AS BOOLEAN)"),
    ("CAST(12 AS CHAR(1))", "CAST(13 AS CHAR(1))"),
    ("CAST('ab' AS CHAR)", "CAST('ac' AS CHAR)"),
    ("CAST('0012' AS CHAR(2))", "CAST('0013' AS CHAR(2))"),
    ("CAST('+1' AS CHAR(1))", "CAST('+2' AS CHAR(1))"),
    ("CAST('ab' AS NCHAR)", "CAST('ac' AS NCHAR)"),
    ("CAST(1 AS BIT)", "CAST(2 AS BIT)"),
    ("CAST('2024-01-01' AS VARCHAR(7))", "CAST('2024-01-15' AS VARCHAR(7))"),
    ("CAST('abcd' AS CHAR(3))", "'abc'"),
    ("CAST('2024-01-02 10:00' AS TIME)", "CAST('2024-01-01 10:00' AS TIME)"),
    ("CAST('10:00:00.4' AS TIME(0))", "'10:00:00'"),
    # a value this module does not work out
    ("1", "abs(-1)"),
    ("1", "1 + 1"),
    ("1", "MIN(1, 2)"),
    ("CURRENT_DATE - 7", "CURRENT_DATE"),
    (":a", ":a + 7"),
    ("?", "? + 7"),
    ("?", "CURRENT_DATE"),
    ("-'1'", "1"),
    ("1e9999", "2"),
    ("uuid('a')", "uuid('b')"),
]


def _of(text: str) -> sqlglot.exp.Expr:
    tree = sqlglot.parse_one(f"SELECT {text} AS v").selects[0].unalias()
    constants.mark_uuids(tree, f"SELECT {text} AS v")
    return tree


@pytest.mark.parametrize(("one", "other"), TWO)
def test_two_constants_the_text_shows_apart(one: str, other: str) -> None:
    assert not constants.may_be_one([_of(one), _of(other)])
    assert not constants.may_be_one([_of(other), _of(one)])


@pytest.mark.parametrize(("one", "other"), NOT_SHOWN)
def test_two_constants_that_may_be_one(one: str, other: str) -> None:
    assert constants.may_be_one([_of(one), _of(other)])
    assert constants.may_be_one([_of(other), _of(one)])


@pytest.mark.parametrize("first", ["CAST(1.5 AS INTEGER)", "abs(-1)", "TRUE", "1", "2"])
def test_two_values_of_a_list_are_found_in_any_order(first: str) -> None:
    assert not constants.may_be_one([_of(first), _of("1"), _of("2")])


@pytest.mark.parametrize(
    ("text", "new"),
    [
        ("random()", True),
        ("abs(random()) % 2 + 1", True),
        ("pg_catalog.random()", True),
        ("gen_random_uuid()", True),
        ("uuid()", True),
        ("uuid( /* none */ )", True),
        ("uuid(random())", True),
        ("(SELECT random())", True),
        ("uuid('a')", False),
        ("uuid(uuid('a'))", False),
        ("CURRENT_TIMESTAMP", False),
        ("abs(-1)", False),
        ("not_known(1)", False),
    ],
)
def test_a_function_that_gives_another_value_at_each_call(text: str, new: bool) -> None:
    assert constants.is_volatile(_of(text)) == new


def test_a_long_text_of_digits_is_read_in_bounded_work() -> None:
    assert constants.may_be_one([_of(f"'{'1' * 200_000}x'"), _of("'2'")])


def test_values_after_many_functions_are_found() -> None:
    calls = [_of(f"abs({n})") for n in range(60)]
    assert constants.may_be_one([*calls, _of("1")])
    assert not constants.may_be_one([*calls, _of("1"), _of("2")])
