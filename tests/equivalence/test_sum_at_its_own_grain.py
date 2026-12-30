"""A sum at the grain of its own measure is no error for a formula that holds it too (D-029).

In the Chinook copy of ``test_repeated_reference`` the measure ``invoice_total`` is a formula at
the grain of invoice that holds the sum of ``revenue``. A reference that sums the lines, which the
join to invoice does not repeat, was an error for the formula. The check reads the layer and the
reference only, never the request.
"""

import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.model.loader import load_model
from tests.equivalence.test_repeated_reference import (
    DAY,
    JOINED,
    LAYER,
    REPEATS,
    TWO,
    _accept_as,
    _codes,
    _run,
    _wrong,
    chinook,
)

PLAIN = "expression: invoice.Total\n  aggregation: sum\n"
LINES = "invoice_line.UnitPrice * invoice_line.Quantity"
F1 = f"SUM(invoice.Total) - SUM({LINES})"
F2 = f"SUM({LINES}) / COUNT(DISTINCT invoice.CustomerId)"
OF_LINES = "SUM(l.UnitPrice * l.Quantity)"
FROM_LINES = (
    "FROM invoice_line AS l JOIN invoice AS i ON l.InvoiceId = i.InvoiceId "
    "WHERE i.InvoiceDate >= '2024-01-01' AND i.InvoiceDate < '2025-01-01'"
)
OVER = REPEATS.split(": ", 1)[1]
ERRORS = {item: ("same_rows", "error", REPEATS) for item in TWO}


def _layer(root: Path) -> Path:
    return root / "semantic" / LAYER / "layer.yaml"


def with_formula(tmp_path: Path, formula: str) -> tuple[Path, str]:
    """The Chinook copy with ``invoice_total`` written as a formula."""
    root, url = chinook(tmp_path)
    body = _layer(root).read_text(encoding="utf-8")
    assert body.count(PLAIN) == 1
    text = body.replace(PLAIN, f"expression: {formula}\n  aggregation: none\n")
    _layer(root).write_text(text, encoding="utf-8")
    return root, url


def _asking_revenue(root: Path) -> set[str]:
    items = harness.read_corpus(root / "semantic" / LAYER / "corpus")
    return {i.id for i in items if i.request.get("measure") == "revenue"}


def _repeated(root: Path, sql: str) -> tuple[str, ...]:
    model = load_model(root)
    return tracing.trace(sql, model.layers[LAYER], model).repeated


def _add_measure(root: Path, name: str, expression: str, aggregation: str, grain: str) -> None:
    key = {"invoice": "InvoiceId", "invoice_line": "InvoiceLineId"}[grain]
    text = f"""- id: {name}
  meaning: A measure of the test.
  expression: {expression}
  aggregation: {aggregation}
  grain: {{entity: {grain}, fields: [{key}]}}
  time: {{field: invoice.InvoiceDate, granularity: day}}
  suppressed: not_applicable
"""
    layer = _layer(root)
    layer.write_text(layer.read_text(encoding="utf-8") + text, encoding="utf-8")


def _added(root: Path, url: str, doc: dict[str, object]) -> tuple[str, str | None]:
    """The outcome and the detail of one more item."""
    path = root / "semantic" / LAYER / "corpus" / "40-added.yaml"
    path.write_text(json.dumps({"id": "added", **doc}), encoding="utf-8")
    (item,) = [i for i in _run(root, url).items if i.id == "added"]
    return item.outcome, item.detail


def test_the_references_of_a_sum_pass_beside_a_difference(tmp_path: Path) -> None:
    root, url = with_formula(tmp_path, F1)
    result = _run(root, url)
    assert _wrong(result) == ERRORS
    assert result.summary()["counts"]["all"] == {"error": 2, "fail": 0, "pass": 31}
    passed = {i.id for i in result.items if i.outcome == "pass"}
    asking = _asking_revenue(root)
    assert len(asking) == 10 and asking <= passed
    assert "customers-genre-1-2024q1" in passed  # its request names no measure


def test_and_beside_a_ratio(tmp_path: Path) -> None:
    root, url = with_formula(tmp_path, F2)
    result = _run(root, url)
    passed = {i.id for i in result.items if i.outcome == "pass"}
    asking = _asking_revenue(root)
    assert len(asking) == 10 and asking <= passed
    assert not [i.id for i in result.items if (i.detail or "").startswith("the reference repeats")]


# the measure asked, the reference, and the outcome beside the formula F1
ADDED = {
    "the lines, from invoice": ("revenue", f"SELECT {OF_LINES} AS value {JOINED}", "pass"),
    "the lines, from the line": ("revenue", f"SELECT {OF_LINES} AS value {FROM_LINES}", "pass"),
    "another sum": ("revenue", f"SELECT SUM(i.Total) AS value {JOINED}", "error"),
    "the formula itself": (
        "invoice_total",
        f"SELECT SUM(i.Total) - {OF_LINES} AS value {JOINED}",
        "error",
    ),
}


@pytest.mark.parametrize(("measure", "reference", "outcome"), ADDED.values(), ids=ADDED.keys())
def test_an_added_item(tmp_path: Path, measure: str, reference: str, outcome: str) -> None:
    root, url = with_formula(tmp_path, F1)
    request = {"ask": "measure", "measure": measure, "from": "2024-01-01", "to": "2025-01-01"}
    doc = {"request": request, "reference": reference, "mode": "same_rows"}
    found, detail = _added(root, url, doc)
    assert found == outcome
    assert (detail == REPEATS) is (outcome == "error")


@pytest.mark.skipif(shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed")
def test_on_the_path_the_owner_runs(tmp_path: Path) -> None:
    root, url = with_formula(tmp_path, F1)
    script = tmp_path / "eq.sh"
    script.write_text(harness.script(root, load_model(root), LAYER, "sqlite"), encoding="utf-8")
    env = {**os.environ, "SQLITE_DB": url.removeprefix("sqlite:///")}
    done = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=True
    )
    results = tmp_path / "results.jsonl"
    results.write_text(done.stdout, encoding="utf-8")
    run = {"source": "chinook-sqlite", "dialect": "sqlite", "ran_on": DAY}
    owner = harness.from_results(root, load_model(root), LAYER, results, **run)
    assert _wrong(owner) == ERRORS
    assert owner.summary()["counts"]["all"] == {"error": 2, "fail": 0, "pass": 31}


def test_the_gate_does_not_stop_the_ten_items(tmp_path: Path) -> None:
    """The two items of the formula are known gaps, so the run is proven, and the gate reads the
    reference of each item it counts as passed."""
    root, url = with_formula(tmp_path, F1)
    corpus = root / "semantic" / LAYER / "corpus"
    for path in sorted(corpus.glob("3[23]-invoice-total-*.yaml")):
        doc = json.loads(path.read_text(encoding="utf-8")) | {"known_gap": "Repeats rows."}
        path.write_text(json.dumps(doc), encoding="utf-8")
    result = _run(root, url)
    assert result.proven()
    assert _asking_revenue(root) <= {i.id for i in result.items if i.outcome == "pass"}
    _accept_as(root, result.summary())
    # the measure of the two items has no passing item (D-023), and the layer gives no answer
    # for the join (D-060)
    assert _codes(root) == [("layers", "missing_reason"), ("layers", "unanswered_repeat")]


# the same three references read with no request at all: the check is not given one
@pytest.mark.parametrize(
    ("aggregate", "repeats"),
    [(OF_LINES, False), ("SUM(i.Total)", True), (f"SUM(i.Total) - {OF_LINES}", True)],
    ids=["the lines", "another sum", "the formula itself"],
)
def test_the_trace_needs_no_request(tmp_path: Path, aggregate: str, repeats: bool) -> None:
    root, _ = with_formula(tmp_path, F1)
    found = _repeated(root, f"SELECT {aggregate} AS value {JOINED}")
    assert found == ((OVER,) if repeats else ())


def _rename_country(url: str, country: str, only_first: bool) -> None:
    """The billing country of the invoices of 2024, or of the first of them, is the id of a
    measure, so a filter of a request holds that id."""
    year = "InvoiceDate >= '2024-01-01' AND InvoiceDate < '2025-01-01'"
    first = f" AND InvoiceId = (SELECT MIN(InvoiceId) FROM Invoice WHERE {year})"
    conn = sqlite3.connect(url.removeprefix("sqlite:///"))
    try:
        conn.execute(
            f"UPDATE Invoice SET BillingCountry = ? WHERE {year}{first if only_first else ''}",
            (country,),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.mark.parametrize("formula", [None, F1], ids=["the plain copy", "beside the formula"])
def test_a_filter_that_holds_the_id_of_the_sum(tmp_path: Path, formula: str | None) -> None:
    """The formula changes nothing for an item whose request asks for customers."""
    root, url = with_formula(tmp_path, formula) if formula else chinook(tmp_path)
    _rename_country(url, "revenue", only_first=True)
    request = {"ask": "customers", "country": "revenue", "from": "2024-01-01", "to": "2025-01-01"}
    reference = f"SELECT {OF_LINES} AS value {JOINED}"
    doc: dict[str, object] = {"request": request, "reference": reference, "mode": "same_count"}
    assert _added(root, url, doc) == ("pass", "1 vs 1 rows")


def test_a_filter_that_holds_the_id_of_the_formula(tmp_path: Path) -> None:
    root, url = with_formula(tmp_path, F1)
    _rename_country(url, "invoice_total", only_first=False)
    request = {"ask": "measure", "measure": "revenue", "country": "invoice_total"}
    request |= {"from": "2024-01-01", "to": "2025-01-01"}
    reference = f"SELECT {OF_LINES} AS value {JOINED} AND i.BillingCountry = 'invoice_total'"
    doc: dict[str, object] = {"request": request, "reference": reference, "mode": "same_rows"}
    assert _added(root, url, doc) == ("pass", "1 vs 1 rows")


def test_the_sum_is_still_held_against_a_measure_that_is_no_formula(tmp_path: Path) -> None:
    root, _ = with_formula(tmp_path, F1)
    _add_measure(root, "lines_by_invoice", LINES, "sum", "invoice")
    found = _repeated(root, f"SELECT {OF_LINES} AS value {JOINED}")
    assert found == (OVER.replace("invoice_total", "lines_by_invoice"),)


def test_a_sum_of_another_entity_than_its_grain_clears_nothing(tmp_path: Path) -> None:
    """The join repeats no line, but the values are those of invoice, which it repeats."""
    root, _ = with_formula(tmp_path, F1)
    _add_measure(root, "total_by_line", "invoice.Total", "sum", "invoice_line")
    assert _repeated(root, f"SELECT SUM(i.Total) AS value {JOINED}") == (OVER,)


def test_a_sum_that_adds_no_column_clears_nothing(tmp_path: Path) -> None:
    """Both add 1 for each row a CASE keeps, so they have no value column, and the trace cannot
    tell the one over lines from the one over invoices."""
    root, _ = with_formula(tmp_path, "SUM(CASE WHEN invoice.Total > 5 THEN 1 END) / 2")
    case = "CASE WHEN invoice_line.Quantity > 0 THEN 1 END"
    _add_measure(root, "lines_counted", case, "sum", "invoice_line")
    sql = f"SELECT SUM(CASE WHEN i.Total > 5 THEN 1 END) AS value {JOINED}"
    assert _repeated(root, sql) == (OVER,)


def test_a_sum_whose_own_grain_is_repeated_is_held_against_both(tmp_path: Path) -> None:
    root, _ = with_formula(tmp_path, F1)
    _add_measure(root, "billed", "invoice.Total", "sum", "invoice")
    found = _repeated(root, f"SELECT SUM(i.Total) AS value {JOINED}")
    assert found == (OVER.replace("invoice_total", "billed"), OVER)


def test_a_sum_that_two_formulas_share_is_still_an_error(tmp_path: Path) -> None:
    """No measure declares the sum alone, so the layer does not say at which grain it stands."""
    price = "invoice_line.UnitPrice"
    root, _ = with_formula(tmp_path, f"SUM(invoice.Total) - SUM({price})")
    _add_measure(root, "half_price", f"SUM({price}) / 2", "none", "invoice_line")
    assert _repeated(root, f"SELECT SUM(l.UnitPrice) AS value {JOINED}") == (OVER,)


PRICE = "invoice_line.UnitPrice"
# the aggregation of the measure over lines, the aggregate the formula and the reference share,
# and whether the measure declares that aggregate
DECLARED = {
    "a count": ("count", "COUNT", True),
    "an average": ("avg", "AVG", True),
    "a sum beside an average": ("sum", "AVG", False),
    "an average beside a count": ("avg", "COUNT", False),
}


@pytest.mark.parametrize(
    ("aggregation", "shared", "declared"), DECLARED.values(), ids=DECLARED.keys()
)
def test_the_measure_declares_the_aggregate_itself(
    tmp_path: Path, aggregation: str, shared: str, declared: bool
) -> None:
    root, _ = with_formula(tmp_path, f"SUM(invoice.Total) - {shared}({PRICE})")
    _add_measure(root, "of_lines", PRICE, aggregation, "invoice_line")
    found = _repeated(root, f"SELECT {shared}(l.UnitPrice) AS value {JOINED}")
    assert found == (() if declared else (OVER,))
