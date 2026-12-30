"""Where the columns of a predicate stand in its text, and what an equality in a predicate reads:
a side may be a value or a call, and a nested field keeps its path."""

import pytest

from factmodel.model import joins


@pytest.mark.parametrize(
    ("text", "columns"),
    [
        ("a.x IS NULL", [("a.x", "a", "x")]),
        ("a.x = 'a.y'", [("a.x", "a", "x")]),
        ("a.x = 1.5", [("a.x", "a", "x")]),
        ("a.x = a.y;", [("a.x", "a", "x"), ("a.y", "a", "y")]),
        ("a.x = -1.5e3", [("a.x", "a", "x")]),
        ("a.null IS NULL", [("a.null", "a", "null")]),
        ("sort_array(a.x, a.y) > a.z", [("a.x", "a", "x"), ("a.y", "a", "y"), ("a.z", "a", "z")]),
        ("a.x = a.y AND a.z = 'b.c'", [("a.x", "a", "x"), ("a.y", "a", "y"), ("a.z", "a", "z")]),
        ("lower(a.x) = lower(a.y)", [("a.x", "a", "x"), ("a.y", "a", "y")]),
        ('"a"."x y" = a . z', [('"a"."x y"', "a", "x y"), ("a . z", "a", "z")]),
        ('"a"."x" = a.y', [('"a"."x"', "a", "x"), ("a.y", "a", "y")]),
        ("a.x('a.x') <> a.x -- a.x", [("a.x", "a", "x")]),
        ("a.é <> '😀' AND a.y = 1", [("a.é", "a", "é"), ("a.y", "a", "y")]),
        # the equality form: a path, a hyphen, and a name SQL would split
        ("a.x.y = a.z", [("a.x.y", "a", "x.y"), ("a.z", "a", "z")]),
        ("a.x-y = a.z", [("a.x-y", "a", "x-y"), ("a.z", "a", "z")]),
        ("a.x:y = a.@z", [("a.x:y", "a", "x:y"), ("a.@z", "a", "@z")]),
        ("a.x = a.pct(90)", [("a.x", "a", "x"), ("a.pct(90)", "a", "pct(90)")]),
        ("a.x = coalesce(abs(1),a.y)", [("a.x", "a", "x"), ("a.y", "a", "y")]),
        ("a.x = a.y::varchar(5)", [("a.x", "a", "x"), ("a.y", "a", "y")]),
        ("a.x = lower(trim(a.y))", [("a.x", "a", "x"), ("a.y", "a", "y")]),
        ("a.x# = a.y#", [("a.x#", "a", "x#"), ("a.y#", "a", "y#")]),
        ("a.select = a.from", [("a.select", "a", "select"), ("a.from", "a", "from")]),
        ("a.b.c's = a.x.y", [("a.b.c's", "a", "b.c's"), ("a.x.y", "a", "x.y")]),
        ("a.b.c = a.x.y;", [("a.b.c", "a", "b.c"), ("a.x.y;", "a", "x.y;")]),
        ("2024.x = 2024.y", [("2024.x", "2024", "x"), ("2024.y", "2024", "y")]),
    ],
)
def test_the_place_of_each_column(text: str, columns: list[tuple[str, str, str]]) -> None:
    found = joins.predicate(text)
    assert found.one
    assert [(found.text[start:end], *names) for start, end, *names in found.places] == columns
    read = joins.parse(text, "predicate").columns
    assert set(read) == {(entity, field) for _, entity, field in columns}


@pytest.mark.parametrize(
    ("text", "condition", "one"),
    [
        ("a.x IS NULL ; ; -- blank", "a.x IS NULL", True),
        ("a.x IS NULL -- blank; or not", "a.x IS NULL -- blank; or not", True),
        ("a.x IS NULL; a.y = 1", "a.x IS NULL; a.y = 1", False),
        ("a.x IS NULL AS blank", "a.x IS NULL AS blank", False),
    ],
)
def test_the_condition_of_a_predicate(text: str, condition: str, one: bool) -> None:
    found = joins.predicate(text)
    assert (found.text, found.one) == (condition, one)


def test_a_join_keeps_the_equality_form() -> None:
    assert joins.parse("a.x = 'b.y'").columns == (("a", "x"), ("'b", "y'"))
