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
        ("2024.x = 2024.y", [("2024.x", "2024", "x"), ("2024.y", "2024", "y")]),
    ],
)
def test_the_place_of_each_column(text: str, columns: list[tuple[str, str, str]]) -> None:
    found = joins.places(text)
    assert [(text[start:end], entity, field) for start, end, entity, field in found] == columns
    read = joins.parse(text, "predicate").columns
    assert set(read) == {(entity, field) for _, entity, field in columns}


def test_a_join_keeps_the_equality_form() -> None:
    assert joins.parse("a.x = 'b.y'").columns == (("a", "x"), ("'b", "y'"))
