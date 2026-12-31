"""Two conditions that differ in what a NOT negates are two queries for ``same_predicate``.

``x NOT IN (1, 2) < y`` compares the result of ``x NOT IN (1, 2)`` with ``y``. The same text with
the NOT in front negates the whole comparison. sqlglot writes one text for both. Each test puts its
cases in the corpus of the Chinook example, with a consumer that gives the SQL of the request, and
reads the outcome of the local run and of the run from the results of the script.
"""

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

from factmodel.equivalence.compare import normalise
from tests.equivalence.test_reference_read_no_row import (
    LAYER,
    _owner,
    _run,
    _script_results,
    chinook,
    needs_sqlite3,
)

Pair = tuple[str, str]
Case = tuple[str, str, str]  # the reference, the SQL of the consumer, the outcome

CONSUMER = "def compile(request, layer):\n    return request['sql']\n"
WHERE = "SELECT invoice.InvoiceId FROM invoice WHERE {}"
KEY = "invoice.CustomerId"
Y = "invoice.Total"
IN, NOT_IN = f"{KEY} NOT IN (1, 2)", f"NOT {KEY} IN (1, 2)"
COMPARISONS = ("=", "<>", "!=", "<", "<=", ">", ">=")

LINES = "SELECT invoice_line.InvoiceId FROM invoice_line"
COUNTRY = "invoice.BillingCountry"
DATES = "(invoice.InvoiceDate, invoice.InvoiceDate)"
NEGATED = {
    "in": (IN, NOT_IN),
    "in-subquery": (f"{KEY} NOT IN ({LINES})", f"NOT {KEY} IN ({LINES})"),
    "between": (f"{KEY} NOT BETWEEN 1 AND 2", f"NOT {KEY} BETWEEN 1 AND 2"),
    "symmetric": (f"{KEY} NOT BETWEEN SYMMETRIC 1 AND 2", f"NOT {KEY} BETWEEN SYMMETRIC 1 AND 2"),
    "glob": (f"{COUNTRY} NOT GLOB 'C*'", f"NOT {COUNTRY} GLOB 'C*'"),
    "similar": (f"{COUNTRY} NOT SIMILAR TO 'C%'", f"NOT {COUNTRY} SIMILAR TO 'C%'"),
    "rlike": (f"{COUNTRY} NOT RLIKE 'C'", f"NOT {COUNTRY} RLIKE 'C'"),
    "regexp": (f"{COUNTRY} NOT REGEXP 'C'", f"NOT {COUNTRY} REGEXP 'C'"),
    "overlaps": (f"{DATES} NOT OVERLAPS {DATES}", f"NOT {DATES} OVERLAPS {DATES}"),
}
PLACES = {
    "where": WHERE,
    "beside-and": WHERE.format(f"{COUNTRY} = 'Country B' AND {{}}"),
    "select-list": "SELECT {} AS v FROM invoice",
    "join": "SELECT invoice.InvoiceId FROM invoice_line JOIN invoice ON {}",
    "having": f"SELECT {KEY} FROM invoice GROUP BY {KEY} HAVING {{}}",
    "case": "SELECT CASE WHEN {} THEN 1 END AS v FROM invoice",
}


def assert_outcomes(tmp_path: Path, cases: Iterable[Case]) -> None:
    """Each case has its outcome on both paths."""
    root, url = chinook(tmp_path, year=None)
    corpus = root / "semantic" / LAYER / "corpus"
    for path in corpus.iterdir():
        path.unlink()
    (root / "consumers" / "filter-sql" / "compile.py").write_text(CONSUMER, encoding="utf-8")
    expected = {}
    texts = {}
    for number, (reference, consumer, outcome) in enumerate(cases):
        name = f"case-{number:03d}"
        doc = {"id": name, "request": {"sql": consumer}, "reference": reference}
        doc["mode"] = "same_predicate"
        (corpus / f"{number:03d}-{name}.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
        expected[name] = outcome
        texts[name] = (reference, consumer)
    local = {i.id: i.outcome for i in _run(root, url).items}
    results = _script_results(root, url, tmp_path)
    owner = {i.id: i.outcome for i in _owner(root, results).items}
    wrong = {
        texts[name]: (outcome, local.get(name), owner.get(name))
        for name, outcome in expected.items()
        if (local.get(name), owner.get(name)) != (outcome, outcome)
    }
    assert expected and not wrong


def two_queries(pairs: Iterable[Pair]) -> list[Case]:
    """Each side fails against the other, whichever is the reference, and passes against itself."""
    return [
        case
        for a, b in pairs
        for case in ((a, b, "fail"), (b, a, "fail"), (a, a, "pass"), (b, b, "pass"))
    ]


def where(a: str, b: str) -> Pair:
    return WHERE.format(a), WHERE.format(b)


@needs_sqlite3
@pytest.mark.parametrize("part", NEGATED)
def test_a_negated_part_before_a_comparison(tmp_path: Path, part: str) -> None:
    a, b = NEGATED[part]
    pairs = [where(f"{a} {sign} {Y}", f"{b} {sign} {Y}") for sign in COMPARISONS]
    assert_outcomes(tmp_path, two_queries(pairs))


@needs_sqlite3
@pytest.mark.parametrize("place", PLACES)
def test_a_negated_part_in_each_place_of_a_query(tmp_path: Path, place: str) -> None:
    text = PLACES[place]
    pairs = [
        (text.format(f"{IN} {sign} {Y}"), text.format(f"{NOT_IN} {sign} {Y}"))
        for sign in COMPARISONS
    ]
    assert_outcomes(tmp_path, two_queries(pairs))


@needs_sqlite3
@pytest.mark.parametrize("first", COMPARISONS)
def test_a_negated_part_between_two_comparisons(tmp_path: Path, first: str) -> None:
    start = f"invoice.InvoiceId {first}"
    pairs = [
        where(f"{start} {IN} {second} {Y}", f"{start} {NOT_IN} {second} {Y}")
        for second in COMPARISONS
    ]
    assert_outcomes(tmp_path, two_queries(pairs))


OTHERS = {
    "eqeq": where(f"{IN} == {Y}", f"{NOT_IN} == {Y}"),
    "unnest": where(
        f"{KEY} NOT IN UNNEST(invoice.Tags) < {Y}", f"NOT {KEY} IN UNNEST(invoice.Tags) < {Y}"
    ),
    "chain-between": where(
        f"invoice.InvoiceId = {KEY} NOT BETWEEN 1 AND 2 = {Y}",
        f"invoice.InvoiceId = NOT {KEY} BETWEEN 1 AND 2 = {Y}",
    ),
    "chain-three": where(
        f"invoice.InvoiceId < {IN} < {Y} < 9", f"invoice.InvoiceId < {NOT_IN} < {Y} < 9"
    ),
    "plus": where(f"NOT {IN} + {Y}", f"NOT {NOT_IN} + {Y}"),
    "concat": where(f"NOT {IN} || {Y}", f"NOT {NOT_IN} || {Y}"),
    "isnull-key": where(f"{KEY} IS NOT NULL ? {Y}", f"NOT {KEY} IS NULL ? {Y}"),
    "isnull-plus": where(f"NOT {KEY} IS NOT NULL + {Y}", f"NOT NOT {KEY} IS NULL + {Y}"),
    "both": where(
        f"{IN} = invoice.InvoiceId NOT IN (3)", f"{NOT_IN} = invoice.InvoiceId NOT IN (3)"
    ),
    "or": where(f"{IN} < {Y} OR {Y} > 1", f"{NOT_IN} < {Y} OR {Y} > 1"),
    "argument": where(f"COALESCE({IN} < {Y}, FALSE)", f"COALESCE({NOT_IN} < {Y}, FALSE)"),
    "spelling": where(f"{COUNTRY} NOT REGEXP 'C' < {Y}", f"NOT {COUNTRY} RLIKE 'C' < {Y}"),
    "order-by": where(f"TRUE ORDER BY {IN} < {Y}", f"TRUE ORDER BY {NOT_IN} < {Y}"),
    "having-between": (
        PLACES["having"].format(f"{KEY} NOT BETWEEN 1 AND 2 < {KEY}"),
        PLACES["having"].format(f"NOT {KEY} BETWEEN 1 AND 2 < {KEY}"),
    ),
}


@needs_sqlite3
def test_the_other_places_where_a_not_has_two_readings(tmp_path: Path) -> None:
    assert_outcomes(tmp_path, two_queries(OTHERS.values()))


SAME = {
    "case": where(f"{IN} < {Y}", '"INVOICE"."customerid" not in (1, 2) < invoice.TOTAL'),
    "order": where(f"{COUNTRY} = 'B' AND {IN} < {Y}", f"{IN} < {Y} AND {COUNTRY} = 'B'"),
    "order-in-front": where(
        f"{COUNTRY} = 'B' AND {NOT_IN} < {Y}", f"{NOT_IN} < {Y} AND {COUNTRY} = 'B'"
    ),
    "order-of-the-two-readings": where(
        f"{IN} < {Y} AND {NOT_IN} < {Y}", f"{NOT_IN} < {Y} AND {IN} < {Y}"
    ),
    "order-of-a-plain-not": where(f"NOT {Y} > 1 AND {Y} < 9", f"{Y} < 9 AND NOT {Y} > 1"),
    "comment": where(f"{IN} < {Y}", f"{IN} < {Y} /* c */"),
    "semicolons": where(f"{IN} < {Y}", f"{IN} < {Y};; -- c"),
    "right-operand": where(f"{Y} < {IN}", f"{Y} < {NOT_IN}"),
    "right-of-two": where(
        f"{IN} = invoice.InvoiceId NOT IN (3)", f"{IN} = NOT invoice.InvoiceId IN (3)"
    ),
    "beside-and": where(f"{IN} AND {Y} > 1", f"{NOT_IN} AND {Y} > 1"),
    "plain-not": where(f"NOT {Y} > 1", f"NOT {Y} > 1"),
    "if": where(f"IF({Y} > 1, 1, 2) = 1", f"CASE WHEN {Y} > 1 THEN 1 ELSE 2 END = 1"),
    "if-not": where(f"IF(NOT {Y} > 1, 1, 2) = 1", f"CASE WHEN NOT {Y} > 1 THEN 1 ELSE 2 END = 1"),
    "unnest": where(f"{KEY} IN UNNEST(invoice.Tags)", f"{KEY} IN (SELECT UNNEST(invoice.Tags))"),
}
DIFFERENT = {
    "list": where(f"{IN} < {Y}", f"{KEY} NOT IN (1, 3) < {Y}"),
    "comparison": where(f"{IN} < {Y}", f"{IN} <= {Y}"),
    "not-negated": where(f"{KEY} IN (1, 2) < {Y}", f"{NOT_IN} < {Y}"),
    "like": where(f"{COUNTRY} NOT LIKE 'C%' < {Y}", f"NOT {COUNTRY} LIKE 'C%' < {Y}"),
    "is-null": where(f"{KEY} IS NOT NULL < {Y}", f"NOT {KEY} IS NULL < {Y}"),
    "asc": where(f"{IN} < {Y} ORDER BY {KEY}", f"{IN} < {Y} ORDER BY {KEY} ASC"),
    "swapped": where(f"{IN} = {Y}", f"{Y} = {IN}"),
}


@needs_sqlite3
def test_what_was_the_same_or_different_or_an_error_stays_so(tmp_path: Path) -> None:
    cases = [(a, b, "pass") for a, b in SAME.values()]
    cases += [(a, b, "fail") for a, b in DIFFERENT.values()]
    cases.append((WHERE.format(f"{IN} < {Y}"), "SELECT FROM WHERE (", "error"))
    assert_outcomes(tmp_path, cases)


def test_the_form_groups_a_not_with_what_it_negates() -> None:
    a, b = where("a.x NOT IN (1, 2) < a.y", "NOT a.x IN (1, 2) < a.y")
    start = "SELECT invoice.invoiceid FROM invoice WHERE "
    assert normalise(a) == start + "(NOT a.x IN (1, 2)) < a.y"
    assert normalise(b) == start + "(NOT a.x IN (1, 2) < a.y)"


def test_the_two_readings_in_another_order_are_two_select_lists() -> None:
    a, b = f"{IN} < {Y}", f"{NOT_IN} < {Y}"
    text = "SELECT {} AS v, {} AS v FROM invoice"
    assert normalise(text.format(a, b)) != normalise(text.format(b, a))


def test_parentheses_that_sqlglot_adds_itself_are_no_difference() -> None:
    a, b = where("a.x < INTERVAL NOT a.y DAY", "a.x < INTERVAL (NOT a.y) DAY")
    assert normalise(a) == normalise(b)


def test_clauses_in_another_order_are_one_query() -> None:
    window, qualify = "WINDOW w AS (PARTITION BY NOT a.x)", "QUALIFY NOT a.y"
    text = "SELECT a.x FROM a {} {}"
    assert normalise(text.format(window, qualify)) == normalise(text.format(qualify, window))


def test_a_query_too_deep_for_the_parentheses_has_the_form_without() -> None:
    """sqlglot writes 95 of these, but not with the parentheses. A thread starts with an empty
    stack, so the depth of the test runner does not count."""
    deep = WHERE.format("a.x" + " IS NOT NULL ? a.y" * 95)
    with ThreadPoolExecutor(1) as alone:
        assert "(NOT " not in alone.submit(normalise, deep).result()
