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
    assert joins.parse(text).columns == joins.parse(head).columns
    assert joins.parts(text, "a", "b") == joins.parts(head, "a", "b")
    assert joins.parts(text, "a", "b").target_filters
    for read in (joins.condition, joins.across):
        assert read(text, "a", "b", "s", "t") == read(head, "a", "b", "s", "t")
    assert joins.source_fields(text, "a", "b") == ["x"]
    assert joins.unique_right_side(text, "a", "b", [["y"]])


@pytest.mark.parametrize("ending", [" ;", "; ;", "; -- c", ";; /* c */"])
def test_a_plain_equality_with_an_ending_is_an_expression(ending: str) -> None:
    """The equality form stands for one field of each end, which holds of no other text: so its
    readers look at no filter, at no first period and at no key."""
    read = joins.parse(f"a.x = b.y{ending}")
    assert read.expression
    assert read.columns == (("a", "x"), ("b", "y"))
    assert joins.unique_right_side(f"a.x = b.y{ending}", "a", "b", [["y"]])
    assert not joins.unique_right_side(f"a.x = b.y{ending}", "a", "b", [["z"]])
    split = joins.parts(f"a.x = b.y AND b.y = b.z{ending}", "a", "b")
    assert [part.sql() for part in split.target_filters] == ["b.y = b.z"]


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


@pytest.mark.parametrize(
    "head", ["a.x = b.y", FILTERED, "LOWER(a.x) = LOWER(b.y)", 'a."x" = b."y"']
)
def test_a_role_keeps_an_ending_that_holds_a_comment(head: str) -> None:
    def between(ending: str) -> str:
        rel = Relationship.model_construct(key="k", to="b", join=head + ending)
        text = roles._between(rel, "a", "near", "far")
        assert text is not None
        return text

    for ending in ("; -- c", ";; /* c */", "; /* c */;"):
        assert between(ending) == f"{between(' ;')} {ending}"
        assert joins.parse(between(ending)).expression
        assert {entity for entity, _ in joins.parse(between(ending)).columns} == {"near", "far"}


def test_the_changes_of_a_release_read_the_join_without_its_ending() -> None:
    (found,) = changes._keys("l", "join a.k", {"join": FILTERED}, {"join": f"{FILTERED}; -- c"})
    assert (found.kind, found.what) == (changes.TEXT, "join: other text, same expression")
    (found,) = changes._keys("l", "join a.k", {"join": "a.x-1 = b.y"}, {"join": "a.x-1 = b.y ;"})
    assert found.kind == changes.MEANING
    (found,) = changes._keys("l", "join a.k", {"join": FILTERED}, {"join": TWO[0]})
    assert found.kind == changes.MEANING
