"""Stub answers for the bench tests: no model wrote them. Two made-up models answer the
Chinook questions from two scripts, the layer's consumer and a naive reading of the schema
(the invoice total for revenue, a row count for tracks, no DISTINCT for customers), mixed by
a fixed rule so that every verdict appears. The numbers they give say nothing about any model.

``python -m tests.bench.stub`` writes ``tests/bench/stub-answers.jsonl`` again.
"""

import json
from pathlib import Path
from typing import Any

from factmodel.equivalence import compare, harness
from factmodel.model.loader import load_model

ROOT = Path(__file__).resolve().parents[2] / "examples" / "chinook"
LAYER = "customer-purchases"
KEPT = Path(__file__).with_name("stub-answers.jsonl")
MODELS = ("stub-frontier", "stub-cheap")
RUNS = 5
LINES = "JOIN InvoiceLine AS l ON l.InvoiceId = i.InvoiceId"
GENRE = "JOIN Track AS t ON t.TrackId = l.TrackId JOIN Genre AS g ON g.GenreId = t.GenreId"


def naive(request: dict[str, Any]) -> str:
    """The SQL the schema allows: right tables, wrong reading."""
    where = [f"i.InvoiceDate >= '{request['from']}'", f"i.InvoiceDate < '{request['to']}'"]
    if "genre" in request:
        where.append(f"g.Name = '{request['genre']}'")
    if "country" in request:
        where.append(f"i.BillingCountry = '{request['country']}'")
    by = request.get("by")
    genre = "genre" in request or by == "genre"
    if request["ask"] == "customers":
        return f"SELECT i.CustomerId FROM Invoice AS i {LINES} {GENRE} WHERE {' AND '.join(where)}"
    value = {
        "revenue": "SUM(i.Total)",
        "tracks_bought": "COUNT(*)",
        "customers_active": "COUNT(i.CustomerId)",
    }[request["measure"]]
    joins = f"{LINES} {GENRE}" if genre else LINES if request["measure"] == "tracks_bought" else ""
    source = f"FROM Invoice AS i {joins} WHERE {' AND '.join(where)}"
    if by is None:
        return f"SELECT {value} AS value {source}"
    key = {"genre": "g.Name", "country": "i.BillingCountry"}[by]
    return f"SELECT {key} AS key, {value} AS value {source} GROUP BY {key}"


def rows() -> list[dict[str, Any]]:
    setup = harness.setup(ROOT, load_model(ROOT), LAYER)
    fn = harness.load_compile(ROOT, setup.consumer)
    out = []
    for n, item in enumerate(setup.items):
        written = fn(dict(item.request), setup.layer)
        right = compare.render(compare.bind(written, setup.tables), "sqlite")
        wrong = naive(dict(item.request))
        for model in MODELS:
            for arm in ("schema", "layer"):
                for run in range(1, RUNS + 1):
                    sql: str | None = right if arm == "layer" else wrong
                    if model == "stub-frontier" and arm == "schema" and n % 2 == 0:
                        sql = right  # the made-up frontier model reads half the schema right
                    if model == "stub-cheap" and arm == "layer" and n % 5 == 0 and run == 3:
                        sql = wrong  # one run in five strays: flaky
                    if model == "stub-cheap" and arm == "schema" and n == 7:
                        sql = "DELETE FROM Invoice"  # not a query: never run, an error
                    row = {"model": model, "arm": arm, "item": item.id, "run": run, "sql": sql}
                    out.append(row)
    return out


def text() -> str:
    return "".join(json.dumps(row) + "\n" for row in rows())


if __name__ == "__main__":
    KEPT.write_text(text(), encoding="utf-8")
