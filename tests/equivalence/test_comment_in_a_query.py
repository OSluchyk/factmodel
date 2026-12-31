"""A SQL comment in a reference, or in the SQL a consumer gives, is no part of the query.

The comparison, the script and the trace read a text with a comment as the text without it. Each
test compares the two, on the Chinook example or on a query of one table ``a``.
"""

from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.equivalence import compare, harness
from factmodel.equivalence import trace as tracing
from factmodel.equivalence.comments import uncommented
from factmodel.model.loader import load_model
from tests.equivalence import test_repeated_reference as repeated
from tests.equivalence.test_reference_read_no_row import ROOT, _run, chinook

LAYER = "customer-purchases"
PREDICATE = "predicate-customers-genre-2-2024q2"  # same_predicate
GROUPED = "customers-active-by-country-2024"  # same_rows, a GROUP BY
COUNTED = "customers-active-country-a-2024q1"  # same_rows, one COUNT(DISTINCT ...)
Edit = Callable[[str], str]


def after(comment: str) -> Edit:
    return lambda sql: sql + comment


def in_group_by(sql: str) -> str:
    assert "GROUP BY" in sql
    return sql.replace("GROUP BY", "GROUP /* c */ BY")


def at_a_fetch(sql: str) -> str:
    return sql + " ORDER BY i.begin FETCH /* c */ FIRST 5 ROWS ONLY; -- c"


def comment_on(root: Path, item: str, edit: Edit) -> None:
    folder = root / "semantic" / LAYER / "corpus"
    path = next(p for p in folder.iterdir() if p.stem.partition("-")[2] == item)
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc["reference"] = edit(doc["reference"])
    path.write_text(yaml.safe_dump(doc), encoding="utf-8")


def outcome(result: harness.RunResult, item: str) -> tuple[str, str | None, bool | None]:
    found = next(i for i in result.items if i.id == item)
    return found.outcome, found.detail, found.reference_read


# --- the text --------------------------------------------------------------------------------

A = "SELECT a.x FROM a WHERE a.x = 1 AND a.y = 2"
GROUP = A + " GROUP BY a.x"
COMMENTED = [
    (A + " /* c */", A),
    (A + " -- c", A),
    (A + " --", A),
    ("/* c */ " + A, A),
    ("-- c\n" + A, A),
    (A.replace("SELECT", "SELECT /* c */"), A),
    (A.replace("a.x =", "a.x /* c */ ="), A),
    (A.replace("a.x =", "a.x/* c */ ="), A),
    (A.replace("= 1 AND", "= 1 /* it's; */ AND"), A),
    (A.replace("= 1 AND", "= 1 -- c\nAND"), A),
    (A.replace("= 1 AND", "= 1 -- it's\nAND"), A),
    (A.replace("= 1 AND", "= 1 /* -- */ AND"), A),
    (A.replace("= 1 AND", "= 1 -- /* x\nAND"), A),
    (A.replace("= 1 AND", "= 1 /* a /* b */ c */ AND"), A),
    (A + "; /* c */", A),
    (A + "; -- c", A),
    (GROUP.replace("GROUP BY", "GROUP /* c */ BY"), GROUP),
    (GROUP.replace("GROUP BY", "GROUP -- c\nBY"), GROUP),
    (A + " ORDER /* c */ BY a.x", A + " ORDER BY a.x"),
    ("SELECT a/**/b FROM t", "SELECT a b FROM t"),
    ("SELECT 1-- c\n-1", "SELECT 1 -1"),
]


@pytest.mark.parametrize(("commented", "plain"), COMMENTED)
def test_a_comment_changes_no_text(commented: str, plain: str) -> None:
    assert compare.normalise(commented) == compare.normalise(plain)
    bound = compare.bind(commented, {"a": "main.a"})
    assert isinstance(bound, exp.Select)
    assert bound.sql() == compare.bind(plain, {"a": "main.a"}).sql()


@pytest.mark.parametrize("literal", ["/* c */", "-- c", "it''s -- c"])
def test_a_string_that_looks_like_a_comment_is_kept(literal: str) -> None:
    def form(value: str) -> str:
        return compare.normalise(A.replace("a.y = 2", f"a.y = {value}"))

    assert f"'{literal}'" in form(f"'{literal}'") and f"'{literal}'" in form(f"'{literal}' -- z")
    assert len({form(v) for v in (f"'{literal}'", "'/* d */'", "''", "2")}) == 4


@pytest.mark.parametrize("name", ["a -- c", "a /* c */ b"])
def test_a_quoted_name_that_looks_like_a_comment_is_kept(name: str) -> None:
    assert compare.bind(f'SELECT "{name}" /* z */ FROM t', {}).sql() == f'SELECT "{name}" FROM t'


def test_a_condition_inside_a_comment_is_not_applied() -> None:
    hidden = compare.normalise("SELECT a.x FROM a WHERE a.x = 1 /* AND a.y = 2 */")
    assert hidden == compare.normalise("SELECT a.x FROM a WHERE a.x = 1")
    assert hidden != compare.normalise(A)


@pytest.mark.parametrize("text", ["/* c */", "/* c */ -- d", "; -- c", A + " /* x", A + "; /* x"])
def test_a_text_that_is_no_query_does_not_parse(text: str) -> None:
    for read in (compare.normalise, lambda sql: compare.bind(sql, {})):
        with pytest.raises((ParseError, TokenError)):
            read(text)


def test_an_item_whose_reference_is_a_comment_does_not_parse(tmp_path: Path) -> None:
    root, url = chinook(tmp_path, None)
    comment_on(root, GROUPED, lambda _: "/* c */")
    assert outcome(_run(root, url), GROUPED)[:2] == ("error", "SQL does not parse")


@pytest.mark.parametrize("text", ["SELECT 1; SELECT 2", "SELECT 1; /* c */ SELECT 2 -- d"])
def test_two_statements_stay_two(text: str) -> None:
    tree = compare.bind(text, {})
    assert isinstance(tree, exp.Block)
    assert tree.sql() == compare.bind("SELECT 1; SELECT 2", {}).sql()


@pytest.mark.parametrize("ending", ["; /* c */ ;", ";; -- c", "; /* c */ ; -- d\n;"])
def test_a_semicolon_beside_a_comment_is_kept(ending: str) -> None:
    bare = ending.replace("/* c */", " ").replace("-- c", "").replace("-- d\n", " ")
    assert compare.normalise(A + ending) == compare.normalise(A)
    read, plain = compare.bind(A + ending, {}), compare.bind(A + bare, {})
    assert type(read) is type(plain) and read.sql() == plain.sql()


FETCHED = "SELECT a.x FROM a GROUP BY a.x ORDER BY a.begin FETCH FIRST 5 ROWS ONLY"


@pytest.mark.parametrize(
    ("commented", "plain"),
    [
        ("EXPLAIN /* c */ SELECT a.x FROM a -- d", "EXPLAIN SELECT a.x FROM a"),
        (FETCHED.replace("FETCH", "FETCH /* c */") + "; -- c", FETCHED + ";"),
        (in_group_by(FETCHED).replace("5", "5 /* c */") + " -- c", FETCHED),
        ("SELECT a.x FROM a AS begin FETCH 5 /* c */", "SELECT a.x FROM a AS begin FETCH 5"),
    ],
)
def test_a_word_that_starts_a_command_hides_no_comment(commented: str, plain: str) -> None:
    """After EXPLAIN, and after FETCH behind a column named begin, sqlglot reads one string."""
    assert uncommented(commented) == plain
    assert compare.normalise(commented) == compare.normalise(plain)


@pytest.mark.parametrize("text", [A, A + ";;", "SELECT /*+ h */ a.x  FROM a", "SELECT '--' ;;"])
def test_a_text_with_no_comment_is_not_touched(text: str) -> None:
    assert uncommented(text) == text


def test_the_consumer_side_is_read_the_same() -> None:
    sql, tables = "SELECT a.x, COUNT(*) FROM a GROUP BY a.x", {"a": "main.a"}
    plain = compare.render(compare.bind(sql, tables), "duckdb")
    for text in (sql + " /* c */", in_group_by(sql) + "; -- c"):
        assert compare.render(compare.bind(text, tables), "duckdb") == plain


# --- the run ---------------------------------------------------------------------------------


@pytest.mark.parametrize("comment", [" /* c */", " -- c", "; -- c"])
def test_a_predicate_with_a_comment_passes_on_both_paths(tmp_path: Path, comment: str) -> None:
    root, url = chinook(tmp_path, None)
    comment_on(root, PREDICATE, after(comment))
    assert outcome(_run(root, url), PREDICATE)[:2] == ("pass", "predicate")

    text = harness.script(root, load_model(root), LAYER, dialect="sqlite")
    stamp = next(line for line in text.splitlines() if line.startswith("printf '%s\\n' '"))
    results = tmp_path / "results.jsonl"
    results.write_text(stamp.removeprefix("printf '%s\\n' '").removesuffix("'") + "\n")
    args = ["equivalence", "run", "--layer", LAYER, "--root", str(root), "--results", str(results)]
    said = CliRunner().invoke(app, [*args, "--source", "chinook-sqlite"])
    report = (root / "generated" / f"equivalence-{LAYER}.md").read_text(encoding="utf-8")
    assert f"| {PREDICATE} | same_predicate | pass | predicate |" in report, said.output


def test_a_comment_inside_group_by_is_run(tmp_path: Path) -> None:
    root, url = chinook(tmp_path, None)
    comment_on(root, GROUPED, in_group_by)
    assert outcome(_run(root, url), GROUPED) == ("pass", "4 vs 4 rows", True)


def test_a_comment_after_the_last_semicolon_leaves_one_query(tmp_path: Path) -> None:
    for year, expected in (("1990", ("empty", False)), (None, ("pass", True))):
        folder = tmp_path / str(year)
        folder.mkdir()
        root, url = chinook(folder, year)
        plain = outcome(_run(root, url), COUNTED)
        assert (plain[0], plain[2]) == expected
        comment_on(root, COUNTED, after("; -- c"))
        assert outcome(_run(root, url), COUNTED) == plain


@pytest.mark.parametrize("edit", [in_group_by, after("; -- c"), at_a_fetch])
def test_a_comment_hides_no_reference_that_repeats_rows(tmp_path: Path, edit: Edit) -> None:
    root, url = repeated.chinook(tmp_path)
    comment_on(root, "invoice-total-by-country-2024", edit)
    found = repeated._wrong(repeated._run(root, url))
    assert found["invoice-total-by-country-2024"] == ("same_rows", "error", repeated.REPEATS)


@pytest.mark.parametrize(
    ("commented", "plain", "parsed"),
    [
        # the comment was taken for the text of the command, so this did not parse
        ("begin show -- shows", "begin show", True),
        # the condition went with the comment, so this parsed without it
        ("begin call /* c */ WHERE InvoiceId > 0\n;", "begin call   WHERE InvoiceId > 0\n;", False),
        ("begin show -- c\nWHERE InvoiceId > 0\n;", "begin show   WHERE InvoiceId > 0\n;", False),
    ],
)
def test_the_trace_reads_a_command_word_as_without_the_comment(
    commented: str, plain: str, parsed: bool
) -> None:
    model = load_model(ROOT / "examples" / "chinook")
    query = "WITH begin AS (SELECT * FROM invoice) SELECT COUNT(*) FROM "
    found = tracing.trace(query + commented, model.layers[LAYER], model)
    assert found.parsed is parsed
    assert found == tracing.trace(query + plain, model.layers[LAYER], model)


# --- the script ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("item", "edit"),
    [
        (GROUPED, in_group_by),
        (GROUPED, after("; -- c")),
        (COUNTED, after(" /* c */")),
        (COUNTED, after("; -- c")),
    ],
)
def test_the_script_asks_the_same(tmp_path: Path, item: str, edit: Edit) -> None:
    root, _ = chinook(tmp_path, None)

    def asked() -> list[str]:
        text = harness.script(root, load_model(root), LAYER, dialect="sqlite")
        starts = (f"run_reference {item} ", f"run_item {item} ")
        return [line for line in text.splitlines() if line.startswith(starts)]

    plain = asked()
    assert len(plain) == 2
    comment_on(root, item, edit)
    assert asked() == plain
