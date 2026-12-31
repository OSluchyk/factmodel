"""The parentheses that ``sql_of`` adds to the text of a tree, and where it adds none."""

import pytest
import sqlglot

from factmodel.model.sql_text import sql_of


@pytest.mark.parametrize(
    ("sql", "dialect", "want"),
    [
        ("a = b = c", "duckdb", "a = b = c"),
        ("CONCAT('a', x NOT IN (1) = y)", None, "CONCAT('a', ((NOT x IN (1)) = y))"),
        ("x NOT IN (1) = ANY(SELECT 2)", "postgres", "(NOT x IN (1)) = ANY (SELECT 2)"),
        ("x NOT @> z < y", "postgres", "(NOT x @> z) < y"),
        ("a AND x NOT IN (1) < y + 1", None, "a AND (NOT x IN (1)) < (y + 1)"),
        # a quantifier takes no parentheses, and no comparison that begins with one does
        ("x NOT IN (1) = ALL(ARRAY[y])", "postgres", "(NOT x IN (1)) = ALL(ARRAY[y])"),
        ("x NOT IN (1) = SOME(ARRAY[y])", "postgres", "(NOT x IN (1)) = SOME(ARRAY[y])"),
        ("x NOT IN (1) = ANY(SELECT 2) >= y", "duckdb", "(NOT x IN (1)) = ANY (SELECT 2) >= y"),
        # sqlglot hangs the FOR on the last operand
        ("[x NOT IN (1) = y FOR x IN z]", "duckdb", "[((NOT x IN (1)) = y) FOR x IN z]"),
        (
            "[a AND x NOT IN (1) = y FOR x IN z]",
            "duckdb",
            "[(a AND (NOT x IN (1)) = y) FOR x IN z]",
        ),
        (
            "[(x NOT IN (1) < y) = z FOR x IN z]",
            "duckdb",
            "[(((NOT x IN (1)) < y) = z) FOR x IN z]",
        ),
    ],
)
def test_which_parentheses_are_written(sql: str, dialect: str | None, want: str) -> None:
    tree = sqlglot.parse_one(sql, read=dialect)
    before = tree.sql(dialect)
    assert sql_of(tree, dialect) == want
    assert tree.sql(dialect) == before  # the tree of the caller stays as it was


def test_a_condition_inside_a_text_join_stays_one_operand() -> None:
    tree = sqlglot.parse_one("CONCAT('a', x NOT IN (1) = y)")
    assert sql_of(tree, "sqlite") == "'a' || ((NOT x IN (1)) = y)"
