"""The ending of a join: a semicolon and then only semicolons, white space and comments. A join
is read without it."""

import pytest

from factmodel.core import roles
from factmodel.model import joins
from factmodel.model.types import Relationship
from factmodel.release import changes

ENDINGS = ["; -- c", "; /* c */", ";;", "; ;", "; /* c */;", ";; -- c", "; -- c; x"]
FILTERED = "a.x = b.y AND b.z <> 'v'"
TWO = ["a.x = b.y; b.z <> 'v'", "a.x = b.y AND b.z > 0; 1", "a.x = b.y ; /* c */ b.z > 0; -- c"]


@pytest.mark.parametrize("ending", ENDINGS)
@pytest.mark.parametrize("head", [FILTERED, "a.x = b.y AND b.z <> ';' /* ; */ AND b.z > 0"])
def test_an_expression_is_read_without_its_ending(head: str, ending: str) -> None:
    text = head + ending
    assert joins.without_ending(text) == head
    assert joins.parse(text) == joins.parse(head)
    assert joins.parts(text, "a", "b") == joins.parts(head, "a", "b")
    assert joins.parts(text, "a", "b").target_filters
    for read in (joins.condition, joins.across):
        assert read(text, "a", "b", "s", "t") == read(head, "a", "b", "s", "t")
    assert joins.source_fields(text, "a", "b") == ["x"]
    assert joins.unique_right_side(text, "a", "b", [["y"]])


@pytest.mark.parametrize(
    "head",
    [
        "a.x = b.y",
        "a.x.y = b.z",
        "a.x.y = b.pct(90)",
        "a.x-y = b.z",
        "a.x = b.y AND a.k = b.k AND a.m = b.n",
    ],
)
def test_the_equality_form_is_read_without_its_ending(head: str) -> None:
    for ending in ("; -- c", " ;", "; ;"):
        assert joins.parse(head + ending) == joins.parse(head)


@pytest.mark.parametrize("head", ["LOWER(a.x) = LOWER(b.y)", "a.x+1 = b.y", 'a."x" = b.y'])
def test_a_text_that_only_looks_like_the_equality_form_stays_an_expression(head: str) -> None:
    read = joins.parse(head + "; -- c")
    assert read.expression
    assert set(read.columns) == {("a", "x"), ("b", "y")}


@pytest.mark.parametrize("text", TWO)
def test_two_statements_are_not_read_as_the_first_alone(text: str) -> None:
    assert joins.without_ending(text) == text
    assert joins.parts(text, "a", "b").pairs == ()
    assert ";" in joins.condition(text, "a", "b", "s", "t").sql()


@pytest.mark.parametrize(
    "text", ["a.x = b.y;", "a.x = b.y;;", ";", "; -- c", "-- ;", "a.x = 'b ; "]
)
def test_a_text_with_no_ending_to_take_off(text: str) -> None:
    assert joins.without_ending(text) == text


def test_a_join_that_is_a_query_is_refused_with_an_ending_too() -> None:
    with pytest.raises(joins.JoinError, match="a join is a condition, not a query"):
        joins.parse(f"{FILTERED}; SELECT 1; -- c")


@pytest.mark.parametrize("head", ["a.x = b.y", "a.x.y = b.z"])
def test_a_role_takes_the_join_without_its_ending(head: str) -> None:
    def between(text: str) -> str | None:
        rel = Relationship.model_construct(key="k", to="b", join=text)
        return roles._between(rel, "a", "near", "far")

    assert between(head + "; -- c") == between(head)
    # an expression loses an ending with no comment, as it did before
    assert between(f"{FILTERED}; ;") == between(FILTERED)


@pytest.mark.parametrize("head", ["LOWER(a.x) = LOWER(b.y)", 'a."x" = b."y"', "a.x+1=b.y"])
def test_a_role_keeps_the_ending_of_an_expression(head: str) -> None:
    rel = Relationship.model_construct(key="k", to="b", join=f"{head}; -- c")
    text = roles._between(rel, "a", "near", "far")
    assert text is not None
    assert text.endswith("-- c")
    read = joins.parse(text)
    assert read.expression
    assert set(read.columns) == {("near", "x"), ("far", "y")}


def test_a_text_that_sql_does_not_read_is_no_equality_of_calls() -> None:
    with pytest.raises(joins.JoinError, match="cannot parse join"):
        joins.parse("LOWER(select.x) = LOWER(b.y); -- c")


def test_the_changes_of_a_release_read_the_join_without_its_ending() -> None:
    old, new = {"join": "a.x.y = b.z"}, {"join": "a.x.y = b.z; -- c"}
    assert changes._refs(new) == changes._refs(old) == {("a", "x.y"), ("b", "z")}
    of_set = {"join": {"b": "a.x.y = b.z; -- c"}}
    assert changes._join_refs("a.k", of_set) == {("a", "x.y"), ("b", "z")}
    (found,) = changes._keys("l", "join a.k", {"join": FILTERED}, {"join": f"{FILTERED}; -- c"})
    assert (found.kind, found.what) == (changes.TEXT, "join: other text, same expression")
    (found,) = changes._keys(
        "l", "join a.k", {"join": "a.select.y = b.z"}, {"join": "a.select.y = b.z ;"}
    )
    assert found.kind == changes.TEXT
    (found,) = changes._keys("l", "join a.k", {"join": "a.x-1 = b.y"}, {"join": "a.x-1 = b.y ;"})
    assert found.kind == changes.MEANING
    (found,) = changes._keys("l", "join a.k", {"join": FILTERED}, {"join": TWO[0]})
    assert found.kind == changes.MEANING
