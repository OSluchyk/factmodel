"""An aggregate of a reference belongs to the measure its request names (D-029).

In the Chinook copy of ``test_repeated_reference`` the measure ``invoice_total`` is a formula at
the grain of invoice that holds the sum of ``revenue``. A reference that asks ``revenue`` sums the
lines, which the join to invoice does not repeat, and was an error for the formula.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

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


def _repeated(root: Path, sql: str, request: dict[str, Any] | None) -> tuple[str, ...]:
    model = load_model(root)
    return tracing.trace(sql, model.layers[LAYER], model, request).repeated


def test_a_reference_of_the_measure_asked_passes_beside_a_difference(tmp_path: Path) -> None:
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
    doc = {"id": "added", "request": request, "reference": reference, "mode": "same_rows"}
    path = root / "semantic" / LAYER / "corpus" / "40-added.yaml"
    path.write_text(json.dumps(doc), encoding="utf-8")
    (item,) = [i for i in _run(root, url).items if i.id == "added"]
    assert item.outcome == outcome
    assert (item.detail == REPEATS) is (outcome == "error")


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


# a request, and whether the sum of the lines over the join is held against the formula too
REQUESTS: dict[str, tuple[dict[str, Any] | None, bool]] = {
    "no request": (None, True),
    "no measure": ({"ask": "customers"}, True),
    "no measure of the layer": ({"measure": "turnover"}, True),
    "words that hold the id": ({"question": "What is the revenue of 2024?"}, True),
    "the id as a key": ({"revenue": True}, True),
    "under another key": ({"metric": "revenue"}, False),
    "in a list": ({"measures": ["revenue"]}, False),
    "deeper": ({"select": [{"value": "revenue"}]}, False),
    "both measures": ({"measures": ["revenue", "invoice_total"]}, True),
}


@pytest.mark.parametrize(("request_", "repeats"), REQUESTS.values(), ids=REQUESTS.keys())
def test_a_measure_is_named_by_a_value_that_is_its_id(
    tmp_path: Path, request_: dict[str, Any] | None, repeats: bool
) -> None:
    root, _ = with_formula(tmp_path, F1)
    found = _repeated(root, f"SELECT {OF_LINES} AS value {JOINED}", request_)
    assert found == ((OVER,) if repeats else ())


def test_a_named_measure_whose_grain_is_not_read_hides_nothing(tmp_path: Path) -> None:
    """The formula asked is at the grain of genre, which this SELECT does not read, so it says
    nothing of the rows here: the sum over the repeated invoices is still an error."""
    root, _ = chinook(tmp_path)
    body = _layer(root).read_text(encoding="utf-8")
    formula = """- id: billed_by_genre
  meaning: Money billed for each genre of the catalog.
  expression: SUM(invoice.Total) / COUNT(DISTINCT genre.GenreId)
  aggregation: none
  grain: {entity: genre, fields: [GenreId]}
  time: {field: invoice.InvoiceDate, granularity: day}
  suppressed: not_applicable
"""
    _layer(root).write_text(body + formula, encoding="utf-8")
    sql = f"SELECT (SELECT SUM(i.Total) {JOINED}) / (SELECT COUNT(DISTINCT g.GenreId) FROM genre g)"
    assert _repeated(root, sql, {"measure": "billed_by_genre"}) == (OVER,)
