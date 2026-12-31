"""A reference that aggregates a measure where a join repeats the rows of its grain (D-029).

The Chinook copy holds ``invoice_total``, a sum at the grain of invoice, and two corpus items
whose references join through ``invoice_line`` as the other 31 do. On the seeded rows the
reference and the consumer give the same wrong answer, so 0.5.3 proved the layer. The harness
now gives each such item ``error`` in every mode and on both paths, the gate stops a proof made
before, ``fact migrate`` names the layer, and three places say what the joins of a layer repeat.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel import migrate
from factmodel.cli import app
from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.export import dbt, ossie
from factmodel.gate.runner import run_gate
from factmodel.model.loader import Model, load_model

ROOT = Path(__file__).resolve().parents[2]
OLD_RUN = ROOT / "tests" / "fixtures" / "equivalence" / "accepted-by-0.5.3.json"
LAYER = "customer-purchases"
DAY = "2026-12-19"
REPEATS = "the reference repeats rows: invoice_total over invoice_line.to-invoice"
TWO = ["invoice-total-2024", "invoice-total-by-country-2024"]
JOINED = (
    "FROM invoice AS i JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId "
    "WHERE i.InvoiceDate >= '2024-01-01' AND i.InvoiceDate < '2025-01-01'"
)
MEASURE = """- id: invoice_total
  meaning: Money billed on the invoices selected, the invoice total.
  expression: invoice.Total
  aggregation: sum
  grain: {entity: invoice, fields: [InvoiceId]}
  time: {field: invoice.InvoiceDate, granularity: day}
  suppressed: not_applicable
"""
runner = CliRunner()


def chinook(tmp_path: Path) -> tuple[Path, str]:
    """A copy of the Chinook example with ``invoice_total`` and its two items, and the URL of
    its seeded SQLite file."""
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    spec = importlib.util.spec_from_file_location("chinook_seed", root / "seed" / "seed.py")
    assert spec and spec.loader
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    seed.load_sqlite(tmp_path / "chinook.db")
    layer = root / "semantic" / LAYER / "layer.yaml"
    layer.write_text(layer.read_text(encoding="utf-8") + MEASURE, encoding="utf-8")
    corpus = root / "semantic" / LAYER / "corpus"
    items = {
        "32-invoice-total-by-country-2024": (
            {"by": "country"},
            f"SELECT i.BillingCountry AS key, SUM(i.Total) AS value {JOINED} "
            "GROUP BY i.BillingCountry",
        ),
        "33-invoice-total-2024": ({}, f"SELECT SUM(i.Total) AS value {JOINED}"),
    }
    for name, (extra, reference) in items.items():
        request = {"ask": "measure", "measure": "invoice_total", **extra}
        request |= {"from": "2024-01-01", "to": "2025-01-01"}
        doc = {"id": name[3:], "request": request, "reference": reference, "mode": "same_rows"}
        (corpus / f"{name}.yaml").write_text(json.dumps(doc), encoding="utf-8")
    return root, f"sqlite:///{tmp_path / 'chinook.db'}"


def _run(root: Path, url: str, corpus: Path | None = None) -> harness.RunResult:
    run = {"url": url, "source": "chinook-sqlite", "dialect": "sqlite", "ran_on": DAY}
    return harness.run(root, load_model(root), LAYER, corpus=corpus, **run)


def _wrong(result: harness.RunResult) -> dict[str, tuple[str, str, str | None]]:
    return {i.id: (i.mode, i.outcome, i.detail) for i in result.items if i.outcome != "pass"}


def _codes(root: Path) -> list[tuple[str, str]]:
    return [(s.name, i.code) for s in run_gate(root).stages for i in s.issues]


def _accept_as(root: Path, kept: dict[str, object]) -> None:
    path = root / "equivalence" / "accepted.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["layers"][LAYER] = kept
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


@pytest.fixture
def without_the_check(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The harness as 0.5.3 had it: no item is an error for its reference."""
    monkeypatch.setattr(harness, "_repeats", lambda item, traced: None)
    yield


# --- part A: the harness ---------------------------------------------------------------------


def test_a_reference_that_repeats_rows_is_an_error(tmp_path: Path) -> None:
    root, url = chinook(tmp_path)
    result = _run(root, url)
    assert _wrong(result) == {item: ("same_rows", "error", REPEATS) for item in TWO}
    summary = result.summary()
    assert summary["counts"]["all"] == {"error": 2, "fail": 0, "pass": 31}
    assert summary["proven"] is False


@pytest.mark.parametrize("mode", ["same_count", "same_predicate"])
def test_in_every_mode(tmp_path: Path, mode: str) -> None:
    root, url = chinook(tmp_path)
    corpus = root / "semantic" / LAYER / "corpus"
    doc = json.loads((corpus / "33-invoice-total-2024.yaml").read_text(encoding="utf-8"))
    doc |= {"id": f"invoice-total-{mode}", "mode": mode}
    (corpus / f"34-{mode}.yaml").write_text(json.dumps(doc), encoding="utf-8")
    assert _wrong(_run(root, url))[f"invoice-total-{mode}"] == (mode, "error", REPEATS)


@pytest.mark.skipif(shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed")
def test_and_on_the_path_the_owner_runs(tmp_path: Path) -> None:
    root, url = chinook(tmp_path)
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
    assert _wrong(owner) == {item: ("same_rows", "error", REPEATS) for item in TWO}


def test_the_example_has_no_such_reference() -> None:
    """Chinook's other measures: a repeated row does not change ``customers_active``."""
    report = ROOT / "examples" / "chinook" / "generated" / f"equivalence-{LAYER}.md"
    assert "Measures a join of the layer repeats" not in report.read_text(encoding="utf-8")


# --- part B: the gate and fact migrate ---------------------------------------------------------


def test_the_kept_run_is_what_the_harness_without_the_check_writes(
    tmp_path: Path, without_the_check: None
) -> None:
    root, url = chinook(tmp_path)
    kept = json.loads(OLD_RUN.read_text(encoding="utf-8"))
    summary = _run(root, url).summary()
    # the kept run is older than the record of whether a reference read a row
    outcomes = {
        item: {"mode": row["mode"], "outcome": row["outcome"]}
        for item, row in summary["items"].items()
    }
    assert outcomes == kept["items"]
    assert summary["fingerprint"] == kept["fingerprint"]


def test_a_proof_of_0_5_3_fails_the_gate_with_repeated_reference(tmp_path: Path) -> None:
    """Beside it the run is older than the record of what a reference read (D-043), and the
    layer says nothing of the join (D-060)."""
    root, _ = chinook(tmp_path)
    _accept_as(root, json.loads(OLD_RUN.read_text(encoding="utf-8")))
    assert sorted(_codes(root)) == [
        ("layers", "no_reference_read"),
        ("layers", "repeated_reference"),
        ("layers", "repeated_reference"),
        ("layers", "unanswered_repeat"),
    ]
    messages = [
        i.message for s in run_gate(root).stages for i in s.issues if i.code == "repeated_reference"
    ]
    assert all(REPEATS.split(": ", 1)[1] in m for m in messages)
    assert sorted(m.split("'")[1] for m in messages) == TWO
    assert migrate.report(root).repeated == (LAYER,)
    out = runner.invoke(app, ["migrate", "--root", str(root)]).output
    assert f"correct the corpus (D-029): layer {LAYER} is reviewed" in out


def test_an_item_that_did_not_pass_is_not_counted(tmp_path: Path) -> None:
    # the two items are known gaps, so the run that holds them as errors is still proven; a
    # run edited by hand to say so would contradict itself (inconsistent_accepted)
    root, url = chinook(tmp_path)
    corpus = root / "semantic" / LAYER / "corpus"
    for path in sorted(corpus.glob("3[23]-invoice-total-*.yaml")):
        doc = json.loads(path.read_text(encoding="utf-8")) | {"known_gap": "Repeats rows."}
        path.write_text(json.dumps(doc), encoding="utf-8")
    result = _run(root, url)
    assert set(_wrong(result)) == set(TWO) and result.proven()
    _accept_as(root, result.summary())
    # no repeated_reference; the measure of the two items now has no passing item (D-023), and
    # the layer gives no answer for the join (D-060)
    assert _codes(root) == [("layers", "missing_reason"), ("layers", "unanswered_repeat")]
    assert migrate.report(root).repeated == ()


@pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "not pinned"])
def test_a_corpus_named_by_a_pin_is_not_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    """A run accepted without the check; with a pin the gate compares the pin and does not open
    the corpus, so the reference is not read. Without one it is. That the layer gives no answer
    for the join is read from the model files, with a pin too (D-060)."""
    root, url = chinook(tmp_path)
    outside = tmp_path / "outside"
    shutil.move(root / "semantic" / LAYER / "corpus", outside)
    consumer = root / "semantic" / LAYER / "consumer.yaml"
    text = consumer.read_text(encoding="utf-8")
    where = f"  location: {outside}" + ("\n  pin: questions@2026-12-19" if pinned else "")
    assert "  location: corpus" in text
    consumer.write_text(text.replace("  location: corpus", where), encoding="utf-8")
    with monkeypatch.context() as patched:
        patched.setattr(harness, "_repeats", lambda item, traced: None)
        harness.write(root, _run(root, url, corpus=outside))
    assert harness.accept(root, LAYER)
    opened: list[str] = []
    on = [True]

    def hook(event: str, args: tuple[object, ...]) -> None:
        if on[0] and event == "open" and isinstance(args[0], str | os.PathLike):
            opened.append(os.fspath(args[0]))

    sys.addaudithook(hook)
    try:
        codes = _codes(root)
    finally:
        on[0] = False  # an audit hook cannot be removed
    read = [p for p in opened if str(outside) in str(Path(p).resolve())]
    unanswered = ("layers", "unanswered_repeat")
    if pinned:
        assert codes == [unanswered] and read == []
    else:
        assert codes == [*[("layers", "repeated_reference")] * 2, unanswered] and read


# --- part D: what the joins of a layer repeat --------------------------------------------------


def test_the_report_has_a_section_for_the_measure(tmp_path: Path) -> None:
    root, url = chinook(tmp_path)
    text = harness.report(_run(root, url))
    section = text.split("## Measures a join of the layer repeats (D-029)\n")[1]
    section = section.split("### What the layer says about each join\n")[0]
    rows = [line for line in section.splitlines() if line.startswith("| ")][2:]
    assert rows == ["| invoice_total | sum | invoice | invoice_line.to-invoice | none |"]


def test_lookup_names_the_join(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    out = runner.invoke(app, ["lookup", "--root", str(root), "--layer", LAYER]).output
    block = out.split("  invoice_total: sum(invoice.Total) at invoice(InvoiceId)\n")[1]
    block = block.split("hazards:")[0]
    assert block.splitlines()[-2] == (
        "    repeated by invoice_line.to-invoice: make the rows of invoice distinct before this "
        "aggregate"
    )
    assert out.count("repeated by") == 1


def test_the_ossie_export_says_it_and_dbt_needs_not(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    model = load_model(root)
    out = ossie.export(model, LAYER)
    notes = [w for w in out.warnings if "repeats the rows of its grain" in w]
    assert notes == [
        "metric invoice_total: the relationship invoice_line__to-invoice repeats the rows of its "
        "grain, and an Ossie metric has no grain: a tool that joins before it aggregates counts "
        "them more than once. The grain is in custom_extensions and the rule in ai_context"
    ]
    (doc,) = yaml.safe_load(next(iter(out.files.values())))["semantic_model"]
    lines = doc["ai_context"]["instructions"].splitlines()
    rule = "Aggregate over each row of the grain once (a relationship repeats them):"
    at = lines.index(rule)
    assert lines[at + 1] == "- invoice_total, at the grain of invoice: invoice_line__to-invoice"
    assert not [w for w in dbt.export(model, LAYER).warnings if "repeat" in w]
    plain = ossie.export(load_model(ROOT / "examples" / "chinook"), LAYER)
    assert not [w for w in plain.warnings if "repeats the rows" in w]


@pytest.mark.parametrize("aggregation", ["sum", "none"])
@pytest.mark.parametrize("text", ["invoice.Total * 'x", "invoice.Total /* x", "invoice.Total + ("])
def test_a_measure_that_does_not_read_is_not_checked(
    tmp_path: Path, text: str, aggregation: str
) -> None:
    """A measure text that does not tokenize or parse, a sum or a formula: the trace says nothing
    of it and stops nothing (the gate says ``bad_expression``)."""
    root, _ = chinook(tmp_path)
    layer = root / "semantic" / LAYER / "layer.yaml"
    body = layer.read_text(encoding="utf-8")
    old = "expression: invoice.Total\n  aggregation: sum\n"
    assert body.count(old) == 1
    body = body.replace(old, f'expression: "{text}"\n  aggregation: {aggregation}\n')
    layer.write_text(body, encoding="utf-8")
    model = load_model(root)
    reference = f"SELECT SUM(i.Total) AS value {JOINED}"
    assert tracing.trace(reference, model.layers[LAYER], model).repeated == ()


# a formula, an aggregate of a reference over the join, and whether the repeated rows change it:
# the trace asks fan_out.changed_by_a_repeat, as the gate does (D-060)
TOTAL, NAMES = "invoice.Total", "i.BillingCountry"
OF_A_FORMULA = {
    "the sum": (f"SUM({TOTAL}) / COUNT(DISTINCT invoice.CustomerId)", "SUM(i.Total)", True),
    "its distinct count": (
        f"SUM({TOTAL}) / COUNT(DISTINCT invoice.CustomerId)",
        "COUNT(DISTINCT i.CustomerId)",
        False,
    ),
    "its maximum": (f"SUM({TOTAL}) - MAX({TOTAL})", "MAX(i.Total)", False),
    "TOTAL is a sum": (f"TOTAL({TOTAL})", "SUM(i.Total)", True),
    "a list of distinct values": (
        "STRING_AGG(invoice.BillingCountry)",
        f"STRING_AGG(DISTINCT {NAMES} ORDER BY {NAMES})",
        False,
    ),
    "a list": ("STRING_AGG(invoice.BillingCountry)", f"STRING_AGG({NAMES})", True),
}


@pytest.mark.parametrize(
    ("formula", "aggregate", "repeats"), OF_A_FORMULA.values(), ids=OF_A_FORMULA.keys()
)
def test_only_an_aggregate_a_repeated_row_changes_is_flagged(
    tmp_path: Path, formula: str, aggregate: str, repeats: bool
) -> None:
    root, _ = chinook(tmp_path)
    layer = root / "semantic" / LAYER / "layer.yaml"
    body = layer.read_text(encoding="utf-8")
    old = "expression: invoice.Total\n  aggregation: sum\n"
    assert body.count(old) == 1
    layer.write_text(
        body.replace(old, f"expression: {formula}\n  aggregation: none\n"), encoding="utf-8"
    )
    model = load_model(root)
    found = tracing.trace(f"SELECT {aggregate} AS value {JOINED}", model.layers[LAYER], model)
    assert found.repeated == (("invoice_total over invoice_line.to-invoice",) if repeats else ())


# the aggregate stands in another SELECT than the join, under the same alias: its sum is right
OTHER_SELECT = {
    "a scalar subquery": "SELECT (SELECT SUM(i.Total) FROM invoice AS i) AS value FROM invoice "
    "AS i JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId",
    "a scalar subquery by genre": f"SELECT g.Name AS key, (SELECT SUM(i.Total) FROM invoice AS i) "
    f"AS value {JOINED}",
    "a derived table joined after": "SELECT s.v FROM (SELECT SUM(i.Total) AS v FROM invoice AS i) "
    "AS s JOIN invoice AS i ON 1 = 1 JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId",
}


@pytest.mark.parametrize("text", OTHER_SELECT.values(), ids=OTHER_SELECT.keys())
def test_an_aggregate_of_another_select_is_not_flagged(tmp_path: Path, text: str) -> None:
    root, _ = chinook(tmp_path)
    model = load_model(root)
    assert tracing.trace(text, model.layers[LAYER], model).repeated == ()


ON_LINES = "FROM invoice AS i JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId"
IN_A_UNION = {
    "the first branch": f"SELECT SUM(i.Total) AS value {ON_LINES} UNION ALL "
    "SELECT SUM(i.Total) FROM invoice AS i",
    "the second branch": f"SELECT SUM(i.Total) FROM invoice AS i UNION SELECT SUM(i.Total) "
    f"{ON_LINES}",
    "a CTE": f"WITH x AS (SELECT SUM(i.Total) AS v {ON_LINES} UNION SELECT 1) SELECT * FROM x",
}


@pytest.mark.parametrize("text", IN_A_UNION.values(), ids=IN_A_UNION.keys())
def test_a_branch_of_a_union_is_read_as_a_select(tmp_path: Path, text: str) -> None:
    root, _ = chinook(tmp_path)
    model = load_model(root)
    found = tracing.trace(text, model.layers[LAYER], model).repeated
    assert found == ("invoice_total over invoice_line.to-invoice",)


def test_an_aggregate_over_a_column_the_model_lacks_is_not_checked(tmp_path: Path) -> None:
    """A column the entity does not have: the trace cannot attribute it, so the aggregate is
    not the measure's, and nothing stops."""
    root, _ = chinook(tmp_path)
    model = load_model(root)
    text = f"SELECT SUM(i.Total + i.NoSuchColumn) AS value {ON_LINES}"
    assert tracing.trace(text, model.layers[LAYER], model).repeated == ()


# the join condition names a table of the outer query: in the inner SELECT it joins nothing
OUTER_CONDITION = {
    "where, to the outer invoice": "SELECT (SELECT SUM(i.Total) FROM invoice AS i, invoice_line "
    "AS l WHERE l.InvoiceId = o.InvoiceId AND l.InvoiceLineId = 1) AS value FROM invoice AS o",
    "on, to the outer invoice": "SELECT (SELECT SUM(i.Total) FROM invoice AS i JOIN invoice_line "
    "AS l ON l.InvoiceId = o.InvoiceId WHERE l.InvoiceLineId = 1) AS value FROM invoice AS o",
    "where, to the outer line": "SELECT (SELECT SUM(i.Total) FROM invoice AS i, invoice_line AS l "
    "WHERE i.InvoiceId = ol.InvoiceId AND l.InvoiceLineId = 1) AS value FROM invoice_line AS ol",
}


@pytest.mark.parametrize("text", OUTER_CONDITION.values(), ids=OUTER_CONDITION.keys())
def test_a_condition_on_the_outer_query_is_no_join(tmp_path: Path, text: str) -> None:
    root, _ = chinook(tmp_path)
    model = load_model(root)
    assert tracing.trace(text, model.layers[LAYER], model).repeated == ()


# A sum over DISTINCT values, and a join behind a query that passes columns on (D-079) -----------

FLAG = ("invoice_total over invoice_line.to-invoice",)
SUM = ("invoice.Total", "sum")
AVG = ("invoice.Total", "avg")
A_TOTAL = ("TOTAL(invoice.Total)", "none")
A_RATIO = ("SUM(invoice.Total) / COUNT(DISTINCT invoice.CustomerId)", "none")
OF_DISTINCT = ("SUM(DISTINCT invoice.Total)", "none")
J = "FROM invoice AS i JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId"
FROM_LINES = "FROM invoice_line AS l LEFT JOIN invoice AS i ON i.InvoiceId = l.InvoiceId"
LJ = "FROM invoice AS i LEFT JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId"
PAIR = (
    "WHERE (l.InvoiceId, l.InvoiceLineId) IN "
    "(SELECT InvoiceId, MIN(InvoiceLineId) FROM invoice_line GROUP BY InvoiceId)"
)
PER_TRACK = (
    "WHERE (l.InvoiceId, l.TrackId, l.InvoiceLineId) IN (SELECT InvoiceId, TrackId, "
    "MIN(InvoiceLineId) FROM invoice_line GROUP BY InvoiceId, TrackId)"
)
NO_EARLIER = (
    "WHERE NOT EXISTS (SELECT 1 FROM invoice_line AS m WHERE m.InvoiceId = l.InvoiceId "
    "AND m.InvoiceLineId < l.InvoiceLineId)"
)
FIRST = (
    "WHERE l.InvoiceLineId = "
    "(SELECT MIN(m.InvoiceLineId) FROM invoice_line AS m WHERE m.InvoiceId = l.InvoiceId)"
)
NUMBERED = (
    "FROM invoice AS i JOIN (SELECT InvoiceId, ROW_NUMBER() OVER (PARTITION BY InvoiceId ORDER BY "
    "InvoiceLineId) AS n FROM invoice_line) AS l ON l.InvoiceId = i.InvoiceId WHERE l.n = 1"
)
DISTINCT_LINES = (
    "FROM invoice AS i JOIN (SELECT DISTINCT InvoiceId FROM invoice_line) AS q "
    "ON q.InvoiceId = i.InvoiceId"
)
MARKED = (  # q leaves its columns empty where the invoice has no line, its constant too
    "WITH q AS (SELECT InvoiceId, 1 AS hit FROM invoice_line), x AS (SELECT i.Total AS b, "
    "i.InvoiceId AS id, q.hit AS hit, q.InvoiceId AS k FROM invoice AS i LEFT JOIN q "
    "ON q.InvoiceId = i.InvoiceId) SELECT "
)
D = "SELECT SUM(DISTINCT i.Total) AS value"


def _flat(source: str) -> str:
    return f"SELECT SUM(i.Total) AS value {source}"


def _cte(source: str, output: str = "SUM(b)", columns: str = "i.Total AS b") -> str:
    return f"WITH x AS (SELECT {columns} {source}) SELECT {output} AS value FROM x"


def _of(output: str, rest: str = "", source: str = J) -> str:
    """A query over a CTE that passes on what the texts below read."""
    columns = (
        "i.Total AS b, i.InvoiceId AS id, i.CustomerId AS cust, i.BillingCountry AS c, "
        "l.InvoiceLineId AS line, l.TrackId AS track, l.UnitPrice AS price"
    )
    return f"WITH x AS (SELECT {columns} {source}) SELECT {output} FROM x {rest}"


def _repeats_of(root: Path, measure: tuple[str, str], text: str) -> tuple[str, ...]:
    layer = root / "semantic" / LAYER / "layer.yaml"
    body = layer.read_text(encoding="utf-8")
    old = "expression: invoice.Total\n  aggregation: sum\n"
    assert body.count(old) == 1
    new = f"expression: {measure[0]}\n  aggregation: {measure[1]}\n"
    layer.write_text(body.replace(old, new), encoding="utf-8")
    model = load_model(root)
    layer.write_text(body, encoding="utf-8")
    return tracing.trace(text, model.layers[LAYER], model).repeated


@pytest.fixture(scope="module")
def copy(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return chinook(tmp_path_factory.mktemp("distinct"))[0]


# the measure, and the text; a letter and a number only keep a name short
OVER_DISTINCT = {
    "two lines": (SUM, f"{D} {J} WHERE l.InvoiceLineId IN (1, 3)"),
    "not one invoice": (SUM, f"{D} {J} WHERE NOT i.InvoiceId = 1"),
    "an average of the values in an order": (
        AVG,
        f"SELECT AVG(DISTINCT i.Total ORDER BY i.Total DESC) AS value {J}",
    ),
    "a part of a formula, the values in an order": (
        A_RATIO,
        "SELECT SUM(DISTINCT i.Total ORDER BY i.Total) / COUNT(DISTINCT i.CustomerId) AS value "
        f"{J}",
    ),
    "the values in an order, behind a CTE": (SUM, _cte(J, "SUM(DISTINCT b ORDER BY b)")),
    **{
        f"no one invoice: {held}": (SUM, f"{D} {J} WHERE i.InvoiceId {held}")
        for held in [
            "BETWEEN 1 AND 2",
            "BETWEEN 1 AND (2)",
            "BETWEEN -1 AND 1",
            "BETWEEN '1' AND 2",
            "BETWEEN DATE '2024-01-01' AND DATE '2024-01-02'",
            "BETWEEN 'A' AND 'B'",
            "IN (1, 2.0)",
            "IN (CAST(1 AS TEXT), CAST(2 AS TEXT))",
            "IN ('a'::uuid, 'b'::uuid)",
            "IN ('a'::varchar(3), 'b'::varchar(3))",
            "BETWEEN 1 AND CAST(2 AS DECIMAL(10, 2))",
            "BETWEEN @a AND @b",
            "BETWEEN CAST('2024-01-01' AS TIMESTAMP(3)) AND CAST('2024-01-02' AS TIMESTAMP(3))",
            "IN (abs(-1), abs(-2), 1, 2)",
            "IN (abs(-1), 1, 2)",
            "IN (1, 2, abs(-1))",
            "IN (:a, :b)",
            "IN (SELECT InvoiceId FROM invoice_line)",
            "BETWEEN :a AND :b",
            "BETWEEN ? AND ?",
            "= (abs(random()) % 2 + 1)",
            "= CAST(random() AS INTEGER)",
            "IN (abs(random()) % 2 + 1)",
            "BETWEEN random() AND random()",
        ]
    },
    "a customer of one number, before an outer join": (
        SUM,
        f"{D} {J} AND i.CustomerId = 1 RIGHT JOIN track AS t ON t.TrackId = l.TrackId",
    ),
}
RIGHT_OVER_DISTINCT = {
    **{
        f"one invoice: {held}": (SUM, f"{D} {J} WHERE i.InvoiceId {held}")
        for held in [
            "BETWEEN 1 AND (1)",
            "BETWEEN 1 AND 1.0",
            "BETWEEN 1.0 AND 1.00",
            "BETWEEN 1 AND 1e0",
            "BETWEEN 1 AND +1",
            "BETWEEN -1 AND (-1.0)",
            "BETWEEN 1 AND 2 - 1",
            "BETWEEN 1 AND abs(-1)",
            "BETWEEN abs(1) AND (SELECT MIN(InvoiceId) FROM invoice)",
            "= MIN(1, 2)",
            "= uuid(uuid('a'))",
            "IN (1, 1.0)",
            "IN ((1))",
            "IN (1, NULL)",
            "IN (1, (NULL))",
            "IN (1, CAST(NULL AS INTEGER))",
            "BETWEEN 1 AND COALESCE(NULL, 1)",
            "= uuid('a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11')",
            "= CAST((SELECT MIN(InvoiceId) FROM invoice) AS INTEGER)",
            "= abs(-1)",
            "= abs(-1) + 0",
            "= key_of_today(1)",
        ]
    },
    **{
        f"limit: {held}": (SUM, f"{D} {J} WHERE i.InvoiceId {held}")
        for held in [
            "IN (X'01', X'02')",
            "IN (:ids)",
        ]
    },
    "limit: the values of the last day": (
        SUM,
        f"SELECT SUM(DISTINCT i.Total HAVING MAX i.InvoiceDate) AS value {J}",
    ),
    "limit: two columns of a row of values with no names": (
        SUM,
        f"{D} {J} CROSS JOIN (VALUES (1, 2)) AS p WHERE i.InvoiceId BETWEEN p.column1 "
        "AND p.column2",
    ),
    "one invoice, by one value of a joined row twice": (
        SUM,
        f"WITH p AS (SELECT ? AS n) {D} {J} CROSS JOIN p WHERE i.InvoiceId BETWEEN p.n AND p.n",
    ),
    "one invoice, by one value of a row joined twice": (
        SUM,
        f"WITH p AS (SELECT ? AS n) {D} {J} CROSS JOIN p CROSS JOIN p AS q "
        "WHERE i.InvoiceId BETWEEN p.n AND q.n",
    ),
    "one invoice, by a list with a NULL of a joined row": (
        SUM,
        f"WITH p AS (SELECT NULL AS n) {D} {J} CROSS JOIN p WHERE i.InvoiceId IN (1, p.n)",
    ),
    "one invoice, by the outer row twice": (
        SUM,
        f"SELECT ({D} {J} WHERE i.InvoiceId BETWEEN z.InvoiceId AND "
        "CAST(z.InvoiceId AS INTEGER)) FROM invoice AS z",
    ),
    "one invoice: a row of twice the same": (
        SUM,
        f"WITH p AS (SELECT 1 AS lo, 1.0 AS hi) {D} {J} CROSS JOIN p "
        "WHERE i.InvoiceId BETWEEN p.lo AND p.hi",
    ),
    "each invoice, the values in an order": (
        SUM,
        "SELECT i.InvoiceId AS key, SUM(DISTINCT i.Total ORDER BY i.Total) AS value "
        f"{J} GROUP BY i.InvoiceId",
    ),
    "one invoice, the values in an order": (
        SUM,
        f"SELECT SUM(DISTINCT i.Total ORDER BY i.Total) AS value {J} WHERE i.InvoiceId = 1",
    ),
    "one invoice, by the outer row": (
        SUM,
        f"SELECT z.InvoiceId, ({D} {J} WHERE i.InvoiceId = z.InvoiceId) FROM invoice AS z",
    ),
    "one invoice, by the column of a USING": (
        SUM,
        "SELECT SUM(DISTINCT Total) FROM invoice JOIN invoice_line USING (InvoiceId) "
        "WHERE InvoiceId = 1",
    ),
    "M3": (SUM, "SELECT SUM(DISTINCT Total) AS value FROM invoice"),
    "an average, for a sum": (SUM, f"SELECT AVG(DISTINCT i.Total) AS value {J}"),
    "the key in parentheses, through a CTE": (
        SUM,
        _cte(J, "SUM(DISTINCT b)", "(i.InvoiceId) AS k, i.Total AS b") + " GROUP BY k",
    ),
    "GROUP BY ALL": (SUM, f"SELECT i.InvoiceId, SUM(DISTINCT i.Total) {J} GROUP BY ALL"),
    "a SEMI JOIN repeats nothing": (SUM, f"{D} {J.replace('JOIN', 'SEMI JOIN')}"),
    "a window over each invoice": (
        SUM,
        f"SELECT SUM(DISTINCT i.Total) OVER (PARTITION BY i.InvoiceId) {J}",
    ),
    "a named window over each invoice": (
        SUM,
        f"SELECT SUM(DISTINCT i.Total) OVER w {J} WINDOW w AS (PARTITION BY i.InvoiceId)",
    ),
    "limit: by the invoice and the track, summed again": (
        SUM,
        f"SELECT SUM(v) FROM (SELECT SUM(DISTINCT i.Total) AS v {J} GROUP BY "
        "i.InvoiceId, l.TrackId) AS x",
    ),
    "limit: by the joined column of a LEFT JOIN": (
        SUM,
        f"SELECT l.InvoiceId, SUM(DISTINCT i.Total) {LJ} GROUP BY l.InvoiceId",
    ),
    "limit: one customer": (
        SUM,
        f"{D} {J} JOIN customer AS c ON c.CustomerId = i.CustomerId WHERE c.CustomerId = 1",
    ),
    "a window that takes the parts of another": (
        SUM,
        f"SELECT SUM(DISTINCT i.Total) OVER w AS value {J} "
        "WINDOW v AS (PARTITION BY i.InvoiceId), w AS (v)",
    ),
    "each invoice, by an ordinal in parentheses": (
        SUM,
        f"SELECT i.InvoiceId, SUM(DISTINCT i.Total) {J} GROUP BY (1)",
    ),
    "each invoice, by an ordinal beside a column the model lacks": (
        SUM,
        f"SELECT i.InvoiceId, SUM(DISTINCT i.Total) {J} WHERE l.Discount = 0 GROUP BY 1",
    ),
    "each invoice, by its whole row": (
        SUM,
        "WITH v AS (SELECT InvoiceId, Total, i AS r FROM invoice AS i) SELECT v.r, "
        "SUM(DISTINCT v.Total) FROM v JOIN invoice_line AS l ON l.InvoiceId = v.InvoiceId "
        "GROUP BY v.r",
    ),
    "each invoice, under the name of another column": (
        SUM,
        f"SELECT i.InvoiceId AS BillingCountry, SUM(DISTINCT i.Total) {J} GROUP BY BillingCountry",
    ),
    "one invoice, beside a CTE of one constant": (
        SUM,
        f"WITH p AS (SELECT 1 AS n) {D} {J} CROSS JOIN p WHERE i.InvoiceId = 1",
    ),
    "one invoice, by the lines an outer join keeps": (
        SUM,
        f"{D} {FROM_LINES} WHERE l.InvoiceId = 1",
    ),
    "one invoice, by a CTE of its key": (
        SUM,
        f"WITH p AS (SELECT 1 AS n) {D} {J} CROSS JOIN p WHERE i.InvoiceId = p.n",
    ),
    "one line, by a CTE of its key": (
        SUM,
        f"WITH p AS (SELECT 1 AS n) {D} {J} JOIN p ON l.InvoiceLineId = p.n",
    ),
    "one invoice, by a row of values": (
        SUM,
        f"WITH p(n) AS (VALUES (1)) {D} {J} JOIN p ON i.InvoiceId = p.n",
    ),
    "one invoice behind a CTE, by a CTE of its key": (
        SUM,
        f"WITH p AS (SELECT 1 AS n), x AS (SELECT i.Total AS b, i.InvoiceId AS id {J}) "
        "SELECT SUM(DISTINCT b) FROM x CROSS JOIN p WHERE id = n",
    ),
    **{
        f"one invoice in rows of values: {held}": (SUM, f"{D} {J} WHERE i.InvoiceId {held}")
        for held in ["IN (VALUES (1))", "IN (VALUES (1), (1))", "= (VALUES (1))"]
    },
    **{
        f"{held}, joined before a RIGHT JOIN": (
            SUM,
            f"{D} {J} AND {held} RIGHT JOIN track AS t ON t.TrackId = l.TrackId",
        )
        for held in [
            "i.InvoiceId = 1",
            "l.InvoiceId = 1",
            "l.InvoiceLineId = 1",
            "i.InvoiceId = (SELECT MIN(InvoiceId) FROM invoice)",
        ]
    },
    **{
        f"behind an outer join, {held} over {name}": (
            SUM,
            f"WITH x AS (SELECT i.Total AS b, i.CustomerId AS c {tables} WHERE {held}) SELECT "
            "SUM(DISTINCT x.b) AS value FROM customer AS c LEFT JOIN x ON x.c = c.CustomerId",
        )
        for held in ["l.InvoiceLineId = 1", "l.InvoiceId = 1"]
        for name, tables in {"a join": J, "a LEFT JOIN": LJ}.items()
    },
    "one invoice, by a filter on the lines of an outer join": (
        SUM,
        f"WITH a AS (SELECT * FROM invoice_line WHERE InvoiceId = 1) {D} FROM invoice AS i LEFT "
        "JOIN a ON a.InvoiceId = i.InvoiceId WHERE a.UnitPrice > 0",
    ),
    **{
        f"one line, by a filter on the lines of an outer join: {test}": (
            SUM,
            f"WITH a AS (SELECT * FROM invoice_line WHERE InvoiceLineId = 1) {D} FROM invoice "
            f"AS i LEFT JOIN a ON a.InvoiceId = i.InvoiceId WHERE {test}",
        )
        for test in [
            "a.InvoiceLineId IS NOT NULL",
            "a.UnitPrice LIKE '2%'",
            "a.UnitPrice LIKE '2%' ESCAPE '!'",
            "a.UnitPrice <> 0",
        ]
    },
    **{
        f"one invoice of a USING: {tables}": (SUM, f"{D} FROM {tables} WHERE InvoiceId = 1")
        for tables in [
            "invoice_line AS l RIGHT JOIN invoice AS i USING (InvoiceId)",
            "invoice_line AS l FULL JOIN invoice AS i USING (InvoiceId)",
            "invoice AS i LEFT JOIN invoice_line AS l USING (InvoiceId)",
        ]
    },
    "one track of a USING, before a RIGHT JOIN": (
        SUM,
        f"WITH a AS (SELECT * FROM invoice_line WHERE InvoiceLineId = 1) {D} FROM track AS t "
        "LEFT JOIN a USING (TrackId) RIGHT JOIN invoice AS i ON i.InvoiceId = a.InvoiceId "
        "WHERE TrackId = 10",
    ),
    "behind an outer join, the key of a USING": (
        SUM,
        "WITH x AS (SELECT i.Total AS b, i.CustomerId AS c FROM invoice_line AS l RIGHT JOIN "
        "invoice AS i USING (InvoiceId) WHERE InvoiceId = 1) SELECT SUM(DISTINCT x.b) AS value "
        "FROM customer AS c LEFT JOIN x ON x.c = c.CustomerId",
    ),
    "one line, in an inner join between outer ones": (
        SUM,
        f"{D} {LJ} JOIN track AS t ON t.TrackId = l.TrackId AND l.InvoiceLineId = 1 RIGHT JOIN "
        "customer AS c ON c.CustomerId = i.CustomerId",
    ),
    "one invoice by its lines, in an inner join between outer ones": (
        SUM,
        f"{D} FROM customer AS c LEFT JOIN invoice AS i ON i.CustomerId = c.CustomerId JOIN "
        "invoice_line AS l ON l.InvoiceId = i.InvoiceId AND l.InvoiceId = 1 RIGHT JOIN track "
        "AS t ON t.TrackId = l.TrackId",
    ),
    "one invoice in a CTE that an outer join may leave empty": (
        SUM,
        "WITH a AS (SELECT * FROM invoice WHERE InvoiceId = 1) SELECT SUM(DISTINCT a.Total) AS "
        "value FROM customer AS c LEFT JOIN a ON a.CustomerId = c.CustomerId LEFT JOIN "
        "invoice_line AS l ON l.InvoiceId = a.InvoiceId",
    ),
    "one invoice by the tracks that an outer join keeps": (
        SUM,
        f"WITH x AS (SELECT i.Total AS b, l.TrackId AS track {J} WHERE i.InvoiceId = 1) SELECT "
        "t.Name AS key, SUM(DISTINCT x.b) AS value FROM track AS t LEFT JOIN x ON x.track = "
        "t.TrackId GROUP BY t.Name",
    ),
    "one invoice, before a RIGHT JOIN": (
        SUM,
        f"{D} {J} RIGHT JOIN customer AS c ON c.CustomerId = i.CustomerId WHERE l.InvoiceId = 1",
    ),
}
PASSED_ON = {
    "T1": (SUM, _cte(J, columns="i.Total AS b, l.UnitPrice AS v")),
    "T2": (SUM, _cte(J)),
    "T3": (SUM, f"SELECT SUM(x.b) AS value FROM (SELECT i.Total AS b, l.UnitPrice AS v {J}) AS x"),
    "T4": (SUM, _cte(J, "SUM(Total)", "*")),
    "T5": (SUM, _cte(f"{J} WHERE l.UnitPrice > 0")),
    "T6": (
        SUM,
        f"WITH x AS (SELECT i.Total AS b {J}), y AS (SELECT b FROM x) SELECT SUM(b) "
        "AS value FROM y",
    ),
    "T7": (SUM, _cte(f"{J} WINDOW w AS (PARTITION BY i.InvoiceId)")),
    "T8": (SUM, _cte(f"{J} WHERE i.BillingCountry = 'A'")),
    "by the invoice, as G3": (
        SUM,
        _cte(J, "id AS key, SUM(b)", "i.InvoiceId AS id, i.Total AS b") + " GROUP BY id",
    ),
    "one invoice, repeated": (SUM, _cte(f"{J} WHERE i.InvoiceId = 2")),
    "a computed column": (SUM, _cte(J, columns="i.Total * 1 AS b")),
    "SELECT * of SELECT *": (
        SUM,
        f"WITH x AS (SELECT * {J}), y AS (SELECT * FROM x) SELECT SUM(Total) FROM y",
    ),
    "with another declared join": (SUM, _cte(f"{J} JOIN track AS t ON t.TrackId = l.TrackId")),
    "columns named by the CTE": (SUM, f"WITH x(b) AS (SELECT i.Total {J}) SELECT SUM(b) FROM x"),
    "USING": (
        SUM,
        "WITH x AS (SELECT Total AS b FROM invoice JOIN invoice_line USING "
        "(InvoiceId)) SELECT SUM(b) FROM x",
    ),
    "a CTE of the lines under a LEFT JOIN": (
        SUM,
        "WITH l AS (SELECT InvoiceId AS k FROM invoice_line), x AS (SELECT i.Total "
        "AS b FROM invoice AS i LEFT JOIN l ON l.k = i.InvoiceId) SELECT SUM(b) FROM "
        "x",
    ),
    "an ORDER BY in the CTE": (SUM, _cte(f"{J} ORDER BY i.InvoiceDate")),
    "by an expression that reads no key": (SUM, _of("price + 0, SUM(b)", "GROUP BY price + 0")),
    "a country whose name is not empty": (SUM, _of("c, SUM(b)", "GROUP BY c HAVING c <> ''")),
    "each invoice, rounded": (SUM, _of("id, ROUND(SUM(b) * 1.0, 2)", "GROUP BY id")),
    "T9": (SUM, _of("id AS key, SUM(b) AS value", "GROUP BY id")),
    "T10": (SUM, _of("c AS key, SUM(b) AS value", "GROUP BY c")),
    "T11": (AVG, _of("AVG(b) AS value")),
    "T12": (SUM, _of("SUM(b) + MAX(b) AS value")),
    "half of the sum": (SUM, _of("SUM(b) / 2 AS value")),
    "by an ordinal": (SUM, _of("c, SUM(b)", "GROUP BY 1")),
    "WHERE TRUE": (SUM, _of("SUM(b)", "WHERE TRUE")),
    "WHERE 1": (SUM, _of("SUM(b)", "WHERE 1")),
    "one invoice, by the column of the line": (SUM, _cte(f"{J} WHERE l.InvoiceId = 2")),
    "an average of amounts that may be missing": (AVG, _of("AVG(COALESCE(b, 0))")),
    "S1: right, and known to stay stopped": (SUM, _of("SUM(b) * 0 AS value")),
    "S2: right, and known to stay stopped": (SUM, _of("SUM(b) AS value", "WHERE b = 0")),
    "S3: right, and known to stay stopped": (
        SUM,
        _of("SUM(b) AS value", "WHERE b BETWEEN 0 AND 0"),
    ),
    "a LEFT JOIN of the later invoices": (SUM, _cte(f"{LJ} AND i.InvoiceId > 0")),
    "a LEFT JOIN that meets no line, known to stay stopped": (
        SUM,
        _cte(f"{LJ} AND l.InvoiceId IS NULL"),
    ),
    "an average by country": (AVG, _of("c, AVG(b)", "GROUP BY c")),
    "WHERE 1 = 1": (SUM, _cte(f"{J} WHERE 1 = 1")),
    "a LEFT JOIN with USING, by its column": (
        SUM,
        "WITH x AS (SELECT InvoiceId, Total FROM invoice LEFT JOIN invoice_line USING "
        "(InvoiceId)) SELECT InvoiceId, SUM(Total) FROM x GROUP BY InvoiceId",
    ),
    "a total of all groups": (SUM, _of("c, SUM(b)", "GROUP BY ROLLUP (c)")),
    "by a function named almost like an aggregate": (
        SUM,
        _cte(J, "SUM(b)", "i.Total AS b, country_name(i.BillingCountry) AS n"),
    ),
    "an average of what the join compares": (("invoice.InvoiceId", "avg"), _of("AVG(id)")),
    "by the line's column that an outer join compares with a key": (
        SUM,
        "WITH x AS (SELECT i.Total AS b, l.TrackId AS track "
        f"{J} LEFT JOIN track AS t ON t.TrackId = l.TrackId) SELECT track, SUM(b) FROM x "
        "GROUP BY track",
    ),
    "a negative number for no sum": (SUM, _of("COALESCE(SUM(b), -1)")),
    "under the name of its column": (SUM, _of("UPPER(c) AS c, SUM(b)", "GROUP BY c")),
    "under the name of its column, by an ordinal": (
        SUM,
        _of("UPPER(c) AS c, SUM(b)", "GROUP BY 1"),
    ),
    "by a cast with no name": (
        SUM,
        _of("CAST(c AS TEXT), SUM(b)", "GROUP BY CAST(c AS TEXT)"),
    ),
    "a CASE of a value": (SUM, _of("SUM(CASE c WHEN 'A' THEN b END)")),
    "a group by a CASE of a value": (
        SUM,
        _of("CASE c WHEN 'A' THEN 1 ELSE 2 END, SUM(b)", "GROUP BY 1"),
    ),
}
# a line by its key, written in other ways
NAMES_A_LINE = [
    "line + 0",
    "CAST(line AS TEXT)",
    "'L-' || line",
    "(line)",
]
NOT_ONLY_REPEATED = {
    "N1": (SUM, _cte(f"{J} {PAIR}")),
    "N2": (SUM, _cte(f"{J} {NO_EARLIER}")),
    "N3": (SUM, _cte(f"{LJ} WHERE l.InvoiceId IS NULL")),
    "N4": (SUM, _cte(f"{J} WHERE l.InvoiceLineId = 1")),
    "N5": (SUM, _cte(f"{J} {FIRST}")),
    "N6": (SUM, _cte(NUMBERED)),
    "N7": (SUM, _cte(DISTINCT_LINES)),
    "N8": (SUM, "WITH x AS (SELECT * FROM invoice) SELECT SUM(x.Total) AS value FROM x"),
    "N9": (SUM, _cte(J, columns="DISTINCT i.InvoiceId AS id, i.Total AS b")),
    "N10": (SUM, _cte(f"{J} GROUP BY i.InvoiceId", columns="i.InvoiceId AS id, MAX(i.Total) AS b")),
    "N11": (SUM, _cte(f"{J} AND l.InvoiceLineId = 1")),
    "N12": (SUM, _cte(LJ, "SUM(CASE WHEN k IS NULL THEN b END)", "i.Total AS b, l.InvoiceId AS k")),
    "N13": (SUM, _cte(f"{J} AND l.InvoiceLineId = i.CustomerId")),
    "N14": (SUM, _cte(J, "SUM(Total)", "*") + " WHERE InvoiceLineId = 1"),
    "no line, in HAVING": (
        SUM,
        _cte(LJ, columns="i.Total AS b, l.InvoiceId AS k") + " GROUP BY k HAVING k IS NULL",
    ),
    "no line, in FILTER": (
        SUM,
        _cte(LJ, "SUM(b) FILTER (WHERE k IS NULL)", "i.Total AS b, l.InvoiceId AS k"),
    ),
    "by the line": (
        SUM,
        _cte(J, "k AS key, SUM(b)", "i.Total AS b, l.InvoiceLineId AS k") + " GROUP BY k",
    ),
    "a flag column": (SUM, _cte(J, columns="i.Total AS b, l.InvoiceLineId = 1 AS f") + " WHERE f"),
    "groups of one row": (
        SUM,
        _cte(J, "c, SUM(b)", "i.CustomerId AS c, i.Total AS b") + " GROUP BY c HAVING COUNT(*) = 1",
    ),
    "the average of each invoice": (
        AVG,
        _cte(J, "id, AVG(b)", "i.InvoiceId AS id, i.Total AS b") + " GROUP BY id",
    ),
    "the sum of each invoice by its rows": (
        SUM,
        _cte(J, "id, SUM(b) / COUNT(*)", "i.InvoiceId AS id, i.Total AS b") + " GROUP BY id",
    ),
    **{
        f"groups of one row: {having}": (SUM, _of("c, SUM(b)", f"GROUP BY c HAVING {having}"))
        for having in [
            "COUNT(id) = 1",
            "COUNT(*) IN (1)",
            "COUNT(*) BETWEEN 1 AND 1",
            "NOT COUNT(*) > 1",
            "COUNT(*) - 1 = 0",
            "(COUNT(*) = 1 OR COUNT(b) = 1)",
            "SUM(1) = 1",
            "COUNT(*) < 2",
            "COUNT(*) = COUNT(DISTINCT id)",
            "MIN(track) = MAX(track)",
        ]
    },
    **{
        f"the value of each invoice: {value}": (SUM, _of(f"id, {value}", "GROUP BY id"))
        for value in [
            "SUM(b) / COUNT(*)",
            "ROUND(SUM(b), 2) / COUNT(*)",
            "COALESCE(SUM(b), 0) / COUNT(*)",
            "SUM(b) * (1.0 / COUNT(*))",
            "SUM(b) / SUM(1)",
            "CASE WHEN COUNT(*) > 1 THEN MAX(b) ELSE SUM(b) END",
        ]
    },
    **{
        f"by the line: {line}": (SUM, _of(f"{line}, SUM(b)", f"GROUP BY {line}"))
        for line in NAMES_A_LINE
    },
    "a ratio of two sums of each invoice": (
        ("SUM(invoice.Total) / SUM(invoice.CustomerId)", "none"),
        _of("id, SUM(b) / SUM(cust)", "GROUP BY id"),
    ),
    "the median of each invoice": (
        ("MEDIAN(invoice.Total)", "none"),
        _of("id, MEDIAN(b)", "GROUP BY id"),
    ),
    "a sum of each invoice only in HAVING": (
        SUM,
        _of("id, MAX(b)", "GROUP BY id HAVING SUM(b) > 0"),
    ),
    "a sum only in ORDER BY": (
        SUM,
        _of("c, COUNT(DISTINCT id)", "GROUP BY c ORDER BY SUM(b) DESC"),
    ),
    "the average of one invoice, by a label": (AVG, _of("AVG(b)", "GROUP BY 'I-' || id")),
    "the average of one invoice, by two bounds": (
        AVG,
        _of("AVG(b)", "WHERE id >= 1 AND id <= 1"),
    ),
    "the average of one invoice, with USING": (
        AVG,
        "WITH x AS (SELECT InvoiceId, Total AS b FROM invoice JOIN invoice_line USING "
        "(InvoiceId)) SELECT AVG(b) FROM x WHERE InvoiceId = 1",
    ),
    "a LEFT JOIN switched off": (SUM, _cte(f"{LJ} AND 1 = 0")),
    "the row number of the engine": (SUM, _cte(f"{J} WHERE l.rowid = 1")),
    "each invoice by its lines": (
        SUM,
        _of("id, ROUND(SUM(b) / COUNT(DISTINCT line), 2)", "GROUP BY id"),
    ),
    "one track, by the table of tracks": (
        SUM,
        _cte(
            f"{J} JOIN track AS t ON t.TrackId = l.TrackId WHERE l.TrackId = 1",
        ),
    ),
    "the average of one invoice, in a CASE": (AVG, _of("AVG(CASE WHEN id = 1 THEN b END)")),
    "the average of one invoice, in a FILTER": (AVG, _of("AVG(b) FILTER (WHERE id = 1)")),
    "limit: a count": (("invoice.InvoiceId", "count"), _of("c, COUNT(id)", "GROUP BY c")),
    "a sum behind another value": (SUM, _of("id, COALESCE(MAX(b), SUM(b))", "GROUP BY id")),
    "no value to add": (SUM, f"SELECT SUM(DISTINCT) AS value {J}"),
    "whether an invoice has an amount": (SUM, _of("id, SUM(b) > 0", "GROUP BY id")),
    "whether a country has an amount": (SUM, _of("c, SUM(b) IS NOT NULL", "GROUP BY c")),
    "the average of equal amounts": (AVG, _of("b, AVG(b)", "GROUP BY b")),
    "limit L8: groups of a large sum": (SUM, _of("c, SUM(b)", "GROUP BY c HAVING SUM(b) > 60")),
    "limit: groups of many rows": (SUM, _of("c, SUM(b)", "GROUP BY c HAVING COUNT(*) > 1")),
    "N12 by a constant of the joined side": (
        SUM,
        f"{MARKED} SUM(CASE WHEN hit = 1 THEN 0 ELSE b END) AS value FROM x",
    ),
    "N12 by a constant, as an average": (
        AVG,
        f"{MARKED} AVG(CASE WHEN hit = 1 THEN NULL ELSE b END) AS value FROM x",
    ),
    "each invoice, by the column an outer join adds": (
        AVG,
        f"{MARKED} k, AVG(b) AS value FROM x GROUP BY k",
    ),
    "P1 by a count the parser does not know": (
        SUM,
        _of("id AS key, SUM(b) / COUNT_BIG(*) AS value", "GROUP BY id"),
    ),
    "P1 by a list": (
        SUM,
        _of("id AS key, SUM(b) / json_array_length(json_group_array(1))", "GROUP BY id"),
    ),
    "P3 by a list": (
        SUM,
        _of("c, SUM(b)", "GROUP BY c HAVING json_array_length(json_group_array(price)) = 1"),
    ),
    "P3 by another list": (SUM, _of("c, SUM(b)", "GROUP BY c HAVING len(list(price)) = 1")),
    "P5": (AVG, _of("AVG(b) AS value", "WHERE id = 1")),
    "P6": (("invoice.InvoiceId", "count"), _of("COUNT(id) AS value")),
    "one row, by an aggregate the parser does not know": (
        SUM,
        _cte(J, "SUM(b)", "i.Total AS b, json_group_array(l.InvoiceLineId) AS lines"),
    ),
    "a second path to the lines": (
        SUM,
        _cte(
            f"{J} JOIN customer AS c ON c.CustomerId = i.CustomerId AND c.SupportRepId = l.Quantity"
        ),
    ),
    "a LIMIT of the outer query": (SUM, _of("SUM(b)", "LIMIT 1")),
    "a table joined to one that may be empty": (
        SUM,
        _cte(f"{LJ} JOIN track AS t ON t.TrackId = l.TrackId"),
    ),
    "a zero as a condition": (SUM, _cte(f"{J} WHERE 0")),
    "a formula of an average": (("AVG(invoice.Total)", "none"), _of("AVG(b)")),
    "divided by about the lines, by another name": (SUM, _of("SUM(b) / HLL(line)")),
    "each invoice on average, under the name of another column": (
        AVG,
        _of("id AS c, AVG(b)", "GROUP BY c"),
    ),
    "P5 from the lines": (
        AVG,
        _cte(FROM_LINES, "AVG(b)", "i.Total AS b, l.InvoiceId AS id") + " WHERE id = 1",
    ),
    "each invoice on average, from the lines": (
        AVG,
        _cte(FROM_LINES, "id, AVG(b)", "i.Total AS b, l.InvoiceId AS id") + " GROUP BY id",
    ),
    "a line, by a CASE of its key": (SUM, _of("SUM(CASE line WHEN 1 THEN b END)")),
    "above a parameter": (SUM, _of("SUM(b)", "WHERE price > :least")),
    "one row, by another aggregate the parser does not know": (
        SUM,
        _cte(f"{J} WHERE i.InvoiceId = 1", "SUM(b)", "ARBITRARY(i.Total) AS b"),
    ),
    "divided by about the lines": (SUM, _of("SUM(b) / APPROX_COUNT_DISTINCT(line)")),
    "P4 by an ordinal": (SUM, _of("'L-' || line AS key, SUM(b) AS value", "GROUP BY 1")),
    "P4 by an ordinal in parentheses": (SUM, _of("'L-' || line, SUM(b)", "GROUP BY (1)")),
    "P4 by two ordinals": (SUM, _of("line, c, SUM(b)", "GROUP BY (1, 2)")),
    "P4 by a set of ordinals": (SUM, _of("line, SUM(b)", "GROUP BY GROUPING SETS ((1))")),
    "P4 by an ordinal, beside a column the model lacks": (
        SUM,
        "WITH x AS (SELECT i.Total AS b, l.InvoiceLineId AS line, l.Discount AS d "
        f"{J}) SELECT 'L-' || line AS key, SUM(b) AS value FROM x GROUP BY 1",
    ),
    "each invoice on average, by an ordinal in parentheses": (
        AVG,
        _of("id, AVG(b)", "GROUP BY (1)"),
    ),
    "by all that is no aggregate": (SUM, _of("line, SUM(b)", "GROUP BY ALL")),
    "each line, with a total": (SUM, _of("line, SUM(b)", "GROUP BY ROLLUP (line)")),
    "a line, by its whole row": (
        SUM,
        _cte(J, "h, SUM(b)", "i.Total AS b, md5(CAST(l.* AS TEXT)) AS h") + " GROUP BY h",
    ),
    "each invoice on average, by its whole row": (
        AVG,
        _cte(J, "h, AVG(b)", "i.Total AS b, md5(CAST(i.* AS TEXT)) AS h") + " GROUP BY h",
    ),
    "a line, by the whole row of a table read alone": (
        SUM,
        "WITH q AS (SELECT InvoiceId, hash(l) AS h FROM invoice_line AS l), "
        "x AS (SELECT i.Total AS b, q.h FROM invoice AS i JOIN q ON q.InvoiceId = i.InvoiceId) "
        "SELECT h, SUM(b) FROM x GROUP BY h",
    ),
    "a line, by the number an engine gives it": (SUM, _cte(f"{J} WHERE l._rowid = 1")),
    "a line, by a column the model lacks": (SUM, _cte(f"{J} WHERE l.LineNumber = 1")),
    "a line, by a new value for each row": (
        SUM,
        _cte(J, "u, SUM(b)", "i.Total AS b, uuid() AS u") + " GROUP BY u",
    ),
    "a line, under the name of another column": (
        SUM,
        _of("'L-' || line AS price, SUM(b)", "GROUP BY price"),
    ),
    "a count, under the name of a column": (
        SUM,
        _of("c, SUM(b), COUNT(*) AS price", "GROUP BY c HAVING price = 1"),
    ),
    "the first line, by a variable": (
        SUM,
        _cte(J, "SUM(b)", "i.Total AS b, @n := IF(@g = l.InvoiceId, @n + 1, 1) AS n")
        + " WHERE n = 1",
    ),
    "a join that names no side": (
        SUM,
        _cte(f"{J.replace('JOIN', 'OUTER JOIN')} WHERE l.InvoiceId IS NULL"),
    ),
    "columns under other names": (
        SUM,
        "WITH x AS (SELECT i.Total AS b, l.InvoiceLineId AS line, l.UnitPrice AS p "
        f"{J}) SELECT SUM(b) FROM x AS y(b, p, line) WHERE p = 1",
    ),
    "a table the model lacks": (SUM, _cte(f"{J} CROSS JOIN no_such_table AS z")),
    "a window beside the sum": (SUM, _of("SUM(b), ROW_NUMBER() OVER ()")),
    "a count of the amounts": (("invoice.Total", "count"), _of("COUNT(b)")),
    "P4 by an alias": (SUM, _of("'L-' || line AS key, SUM(b) AS value", "GROUP BY key")),
    "limit L10": (SUM, _of("SUM(b) / COUNT(DISTINCT id) AS value")),
    "limit: a formula by its customers": (
        A_RATIO,
        _of("id, SUM(b) / NULLIF(COUNT(DISTINCT cust), 0)", "GROUP BY id"),
    ),
    "limit: a sum times a column": (SUM, _of("price, SUM(b) * price", "GROUP BY price")),
    "limit L9: a sum by its rows": (SUM, _of("c, SUM(b) / COUNT(*)", "GROUP BY c")),
    "limit: by the key of the customer": (
        SUM,
        _cte(
            f"{J} JOIN customer AS c ON c.CustomerId = i.CustomerId",
            "k, SUM(b)",
            "i.Total AS b, c.CustomerId AS k",
        )
        + " GROUP BY k",
    ),
    "limit: a nested query in a column nobody reads": (
        SUM,
        _cte(J, columns="i.Total AS b, (SELECT COUNT(*) FROM track) AS n"),
    ),
    **{
        f"a number that does not read: {test}": (SUM, _cte(f"{J} WHERE {test}"))
        for test in ["1e", "l.UnitPrice > 0 AND 1.5E"]
    },
    "a number that does not read, over the CTE": (SUM, f"{_cte(J)} WHERE 1e"),
    "a number that does not read, in a CASE over the CTE": (
        SUM,
        f"WITH x AS (SELECT i.Total AS b {J}) SELECT SUM(CASE WHEN 1e THEN b END) FROM x",
    ),
    "a CTE read twice": (
        SUM,
        f"WITH x AS (SELECT i.Total AS b {J}) SELECT SUM(a.b) AS value FROM x AS a "
        "JOIN x AS c ON 1 = 1",
    ),
    "limit L1": (SUM, _cte(f"{J} {PER_TRACK}")),
    "limit L2": (SUM, _cte(f"{LJ} WHERE l.InvoiceId IS NULL OR l.UnitPrice > 0")),
    "limit L3": (SUM, _cte(f"{LJ} WHERE l.UnitPrice > 0")),
    "limit L4": (SUM, _cte(f"{J} LIMIT 1000")),
    "limit L5": (SUM, _cte(J, columns="DISTINCT i.Total AS b")),
    "limit L6": (
        SUM,
        _cte(
            J,
            columns="i.Total AS b, ROW_NUMBER() OVER (PARTITION BY l.InvoiceId ORDER BY "
            "l.InvoiceLineId) AS n",
        ),
    ),
    "limit L7": (
        SUM,
        f"WITH x AS (SELECT i.Total AS b {J}) SELECT (SELECT SUM(b) FROM x) AS value",
    ),
}
A_PLAIN_SUM = {
    "G3": (FLAG, f"SELECT i.InvoiceId AS key, SUM(i.Total) AS value {J} GROUP BY i.InvoiceId"),
    "F1": (FLAG, _flat(J)),
    "F2": (FLAG, _flat(f"{J} WHERE l.UnitPrice > 0")),
    "F3": (FLAG, _flat(f"{J} {PAIR}")),
    "F4": (FLAG, _flat(f"{J} {NO_EARLIER}")),
    "F5": (FLAG, _flat(f"{LJ} WHERE l.InvoiceId IS NULL")),
    "F6": ((), _flat(f"{J} {FIRST}")),
    "F7": ((), _flat(NUMBERED)),
    "F8": ((), _flat(DISTINCT_LINES)),
    "F9": (
        FLAG,
        "WITH x AS (SELECT i.InvoiceId AS id, i.Total AS b FROM invoice AS i) SELECT "
        "SUM(x.b) AS value FROM x JOIN invoice_line AS l ON l.InvoiceId = x.id",
    ),
    "F10": (FLAG, _flat(f"{J} {PER_TRACK}")),
    "F11": (FLAG, _flat(f"{LJ} WHERE l.InvoiceId IS NULL OR l.UnitPrice > 0")),
    "C2": (FLAG, _flat(LJ)),
    "C3": (FLAG, _flat(LJ.replace("LEFT", "FULL"))),
    "C4": (
        FLAG,
        _flat(
            "FROM invoice AS i LEFT JOIN (SELECT * FROM invoice_line WHERE InvoiceLineId = 1) AS a "
            "ON a.InvoiceId = i.InvoiceId"
        ),
    ),
    "C5": (FLAG, _flat(f"{LJ} WHERE i.InvoiceId = 1")),
    "C6": (
        FLAG,
        f"SELECT SUM(DISTINCT i.Total) + SUM(i.Total) AS value {LJ} WHERE i.InvoiceId = 1",
    ),
}


OUTER = f"SELECT SUM(DISTINCT i.Total) AS value {LJ}"
ONE_LINE = "(SELECT * FROM invoice_line WHERE InvoiceLineId = 1) AS a"
TRACKS = "track AS t ON t.TrackId = l.TrackId"
SMALLEST = "(SELECT MIN(InvoiceId) FROM invoice)"
OF_LEFT = f"SELECT i.Total AS b, i.InvoiceId AS id, l.InvoiceLineId AS line {LJ}"
# a term holds a key to one value. Beside an outer join the sum is not judged, right or wrong, and
# the wrong ones are limits the record names. A few cases with an inner join stand beside them
NOT_JUDGED = {
    "E5, OUTER written": (
        SUM,
        f"{OUTER} WHERE i.InvoiceId = 1".replace("LEFT JOIN", "LEFT OUTER JOIN"),
    ),
    "E9": (SUM, f"WITH x AS ({OF_LEFT}) SELECT SUM(DISTINCT b) AS value FROM x WHERE id = 1"),
    "E11, in WHERE": (SUM, f"{OUTER} WHERE i.InvoiceId = {SMALLEST}"),
    "two levels": (
        SUM,
        f"WITH x AS ({OF_LEFT}), y AS (SELECT b, line FROM x) SELECT SUM(DISTINCT b) AS value "
        "FROM y WHERE line = 1",
    ),
    "an average": (AVG, f"SELECT AVG(DISTINCT i.Total) AS value {LJ} AND i.InvoiceId = 1"),
    "limit: a group by a column that only an outer join holds equal to the key": (
        SUM,
        f"{OUTER} AND i.InvoiceId = i.CustomerId GROUP BY i.CustomerId",
    ),
    "limit: a constant column of a query that an outer join may leave empty": (
        SUM,
        f"{D} FROM invoice AS i LEFT JOIN (SELECT InvoiceId, 1 AS found FROM invoice_line) AS l "
        "ON l.InvoiceId = i.InvoiceId WHERE l.found = 1",
    ),
    "a column of the same table equal to the key": (
        SUM,
        f"{D} {J} AND i.InvoiceId = i.CustomerId WHERE i.CustomerId = 1",
    ),
    "Q4, the day": (SUM, f"{D} {J} WHERE i.InvoiceId = CURRENT_DATE"),
    "one invoice in the ON of a LEFT JOIN": (SUM, f"{D} {LJ} AND i.InvoiceId = 1"),
    "one invoice in the ON before a RIGHT JOIN": (
        SUM,
        f"{D} FROM track AS t JOIN invoice_line AS l ON l.TrackId = t.TrackId AND "
        "l.InvoiceLineId = 1 RIGHT JOIN invoice AS i ON i.InvoiceId = l.InvoiceId",
    ),
    "a key that an outer join compares with a held one": (
        SUM,
        f"{D} {LJ} AND l.InvoiceLineId = i.CustomerId WHERE i.CustomerId = 1",
    ),
    "a key that a later outer join compares": (
        SUM,
        f"{D} {J} LEFT JOIN track AS t ON t.TrackId = l.TrackId "
        "AND l.InvoiceLineId = i.CustomerId WHERE i.CustomerId = 1",
    ),
    "a key that a later FULL JOIN compares": (
        SUM,
        f"{D} {J} FULL JOIN customer AS c ON c.CustomerId = i.CustomerId "
        "AND i.InvoiceId = l.TrackId WHERE l.TrackId = 1",
    ),
    "one line, where an outer join keeps each invoice": (
        SUM,
        f"WITH a AS (SELECT * FROM invoice_line WHERE InvoiceLineId = 1) {D} FROM invoice AS i "
        "LEFT JOIN a ON a.InvoiceId = i.InvoiceId",
    ),
    "the lines of one invoice, where an outer join keeps each invoice": (
        SUM,
        f"WITH a AS (SELECT * FROM invoice_line WHERE InvoiceId = 1) {D} FROM invoice AS i "
        "LEFT JOIN a ON a.InvoiceId = i.InvoiceId",
    ),
    **{
        f"one line, by a FULL JOIN that keeps each invoice: {name}": (
            SUM,
            f"WITH a AS (SELECT * FROM invoice_line WHERE InvoiceLineId = 1) {D} {tables}",
        )
        for name, tables in {
            "the invoice first": "FROM invoice AS i FULL JOIN a ON a.InvoiceId = i.InvoiceId",
            "the line first": "FROM a FULL JOIN invoice AS i ON a.InvoiceId = i.InvoiceId",
            "a track beside it": "FROM invoice AS i FULL JOIN a ON a.InvoiceId = i.InvoiceId "
            "RIGHT JOIN customer AS c ON c.CustomerId = i.CustomerId",
        }.items()
    },
    "one line, in the join before a FULL JOIN": (
        SUM,
        f"{D} FROM invoice_line AS l JOIN track AS t ON t.TrackId = l.TrackId AND "
        "l.InvoiceLineId = 1 FULL JOIN invoice AS i ON i.InvoiceId = l.InvoiceId",
    ),
    "an ON of an outer join that compares two tables before it": (
        SUM,
        f"{D} FROM invoice AS i CROSS JOIN (SELECT * FROM invoice_line WHERE InvoiceId = 1) AS l "
        "LEFT JOIN track AS t ON l.InvoiceId = i.InvoiceId",
    ),
    **{
        f"one line, where a second outer join is to {name}": (
            SUM,
            f"WITH a AS (SELECT * FROM invoice_line WHERE InvoiceLineId = 1) {D} FROM invoice "
            f"AS i LEFT JOIN a ON a.InvoiceId = i.InvoiceId LEFT JOIN {table} AS t ON "
            "t.TrackId = a.TrackId",
        )
        for name, table in {
            "a table": "track",
            "a filtered table": "(SELECT * FROM track WHERE GenreId = 1)",
            "two tables": "(SELECT k.TrackId FROM track AS k JOIN genre AS g ON g.GenreId = "
            "k.GenreId)",
        }.items()
    },
    "one line, compared with each value of an empty query": (
        SUM,
        f"WITH a AS (SELECT * FROM invoice_line WHERE InvoiceLineId = 1) {D} FROM invoice AS i "
        "LEFT JOIN a ON a.InvoiceId = i.InvoiceId WHERE a.UnitPrice >= ALL (SELECT UnitPrice "
        "FROM track WHERE TrackId = 0)",
    ),
    "a COALESCE of two columns that an outer join compares": (
        SUM,
        f"{D} FROM invoice_line AS l CROSS JOIN invoice AS i LEFT JOIN track AS t ON "
        "l.InvoiceId = i.InvoiceId WHERE COALESCE(l.InvoiceId, i.InvoiceId) = 1",
    ),
    "a COALESCE of two columns equal only to a third that may be empty": (
        SUM,
        f"{D} {J} JOIN track AS t ON t.TrackId = l.TrackId LEFT JOIN customer AS c ON "
        "c.CustomerId = i.InvoiceId AND c.CustomerId = t.GenreId WHERE COALESCE(t.GenreId, "
        "i.InvoiceId) = 1",
    ),
    **{
        f"one line, where a COALESCE has a value without it: {columns}": (
            SUM,
            f"WITH a AS (SELECT * FROM invoice_line WHERE InvoiceLineId = 1) {D} FROM invoice "
            "AS i LEFT JOIN a ON a.InvoiceId = i.InvoiceId LEFT JOIN customer AS c ON "
            f"c.CustomerId = i.CustomerId AND a.UnitPrice = i.Total WHERE COALESCE({columns}) > 0",
        )
        for columns in ["a.UnitPrice, i.Total", "i.Total, a.UnitPrice", "a.UnitPrice, 1"]
    },
    "one line, compared with each value of an array": (
        SUM,
        f"WITH a AS (SELECT * FROM invoice_line WHERE InvoiceLineId = 1) {D} FROM invoice AS i "
        "LEFT JOIN a ON a.InvoiceId = i.InvoiceId WHERE a.UnitPrice <> ALL(:ids)",
    ),
    "one line, that only a second outer join shows": (
        SUM,
        f"WITH a AS (SELECT * FROM invoice_line WHERE InvoiceLineId = 1) {D} FROM track AS t "
        "LEFT JOIN a ON a.TrackId = t.TrackId LEFT JOIN invoice AS i ON i.InvoiceId = "
        "a.InvoiceId",
    ),
    "one invoice, only in the ON of an outer join": (
        SUM,
        f"{D} {LJ} AND i.InvoiceId = 1 RIGHT JOIN track AS t ON t.TrackId = l.TrackId",
    ),
}
# bounds or items that are two, or of which the check does not see that they are one
BOUNDS = [
    "BETWEEN '1' AND 1",
    "BETWEEN CAST(1 AS INTEGER) AND 1",
    "BETWEEN DATE '2024-01-01' AND '2024-01-01'",
    "BETWEEN '2024-01-01' AND '2024-01-01 00:00:00'",
    "BETWEEN CURRENT_DATE AND CURRENT_DATE + 0",
    "BETWEEN :a AND CAST(:a AS INTEGER)",
    "BETWEEN :a AND COALESCE(:a, 0)",
    "BETWEEN '1' AND '1.0'",
    "BETWEEN TIME '10:00' AND TIME '10:00:00'",
    "BETWEEN TIMESTAMP '2024-01-01 9:00' AND TIMESTAMP '2024-01-01 09:00'",
    "BETWEEN TRUE AND 'true'",
    "BETWEEN '2024-01-01' AND '2024-01-01 23:59:59'",
    "BETWEEN CAST(1.2 AS INTEGER) AND CAST(1.4 AS INTEGER)",
    "BETWEEN 1 AND 4 / 4",
    "BETWEEN 1 AND CAST(1.5 AS INTEGER)",
    "BETWEEN '2024-1-1' AND DATE '2024-01-01'",
    "BETWEEN CURRENT_DATE - 1 AND CURRENT_DATE + (-1)",
    "BETWEEN CURRENT_DATE - INTERVAL '1' DAY AND CURRENT_DATE - INTERVAL '24' HOUR",
    "BETWEEN :a AND :a",
    "BETWEEN 1 AND 1 + 1",
    "BETWEEN CURRENT_DATE - 7 AND CURRENT_DATE",
    "BETWEEN CURRENT_DATE AND CURRENT_DATE + INTERVAL '1' DAY",
    "BETWEEN 1 AND 5 % 3",
    "BETWEEN 1 AND 4 / 2",
    "BETWEEN 'a' AND 'a' || 'z'",
    "IN ('01', '1')",
    "IN ('1.1', '1.10')",
    "BETWEEN CURRENT_DATE - 7 AND CURRENT_DATE - 1",
    "BETWEEN CURRENT_DATE AND 7 + CURRENT_DATE",
    "BETWEEN uuid('a') AND uuid('b')",
    "BETWEEN date('now', '-7 day') AND date('now')",
    "BETWEEN 1 AND CAST(1.9 AS REAL)",
    "BETWEEN 1 AND 1.5",
    "BETWEEN '2024-01-01 08:00' AND '2024-01-01 17:00'",
    "BETWEEN :a AND :a + 7",
    "IN ('2024-01-01', '20240101')",
]
OUTER_JOINED = {
    **{f"bounds: {held}": (SUM, f"{D} {J} WHERE i.InvoiceId {held}") for held in BOUNDS},
    "U1, a total": (A_TOTAL, f"SELECT TOTAL(DISTINCT i.Total) AS value {LJ}"),
    "U7": (SUM, f"WITH x AS ({OF_LEFT}) SELECT SUM(DISTINCT b) AS value FROM x"),
    "U7, two levels": (
        SUM,
        f"WITH x AS ({OF_LEFT}), y AS (SELECT b, line FROM x) SELECT SUM(DISTINCT b) AS value "
        "FROM y",
    ),
}
# the sum has the result it had: a part of the statement is not on the list of D-079, or the key is
# held to one value of which the check cannot tell
NOT_LISTED = {
    "no one invoice, another form of a text": (
        SUM,
        f"{D} {J} WHERE i.InvoiceId BETWEEN N'A' AND N'B'",
    ),
    "a total of all groups": (SUM, f"{D} {J} GROUP BY ROLLUP (i.InvoiceId)"),
    "in a scalar subquery of each customer": (
        SUM,
        f"SELECT c.CustomerId, ({D} {J} WHERE i.CustomerId = c.CustomerId) FROM customer AS c",
    ),
    "averages of each line, summed": (
        SUM,
        f"SELECT SUM(v) FROM ({D.replace('value', 'v')} {J} GROUP BY l.InvoiceLineId) AS x",
    ),
    "a window over all rows": (
        SUM,
        f"SELECT SUM(DISTINCT i.Total) OVER (PARTITION BY i.BillingCountry) {J}",
    ),
    "each invoice, by an expression of its key, known to stay stopped": (
        SUM,
        f"SELECT 'INV' || i.InvoiceId, SUM(DISTINCT i.Total) {J} GROUP BY 1",
    ),
    "under the name of its column": (
        SUM,
        f"SELECT UPPER(i.BillingCountry) AS BillingCountry, SUM(DISTINCT i.Total) {J} "
        "GROUP BY i.BillingCountry",
    ),
    "under the name of its column, by that name": (
        SUM,
        f"SELECT UPPER(i.BillingCountry) AS BillingCountry, SUM(DISTINCT i.Total) {J} "
        "GROUP BY BillingCountry",
    ),
    "under the name of its column, by an ordinal": (
        SUM,
        f"SELECT SUBSTR(i.InvoiceDate, 1, 7) AS InvoiceDate, SUM(DISTINCT i.Total) {J} GROUP BY 1",
    ),
    "by a cast with no name": (
        SUM,
        f"SELECT CAST(i.BillingCountry AS TEXT), SUM(DISTINCT i.Total) {J} "
        "GROUP BY CAST(i.BillingCountry AS TEXT)",
    ),
    "beside a CTE of one constant": (
        SUM,
        f"WITH p AS (SELECT '2024-01-01' AS d) {D} {J} CROSS JOIN p WHERE i.InvoiceDate >= p.d",
    ),
    "beside a row of values": (SUM, f"{D} {J} CROSS JOIN (VALUES (1)) AS z(o)"),
    "beside two rows of values that hold keys": (
        SUM,
        f"{D} {J} JOIN (VALUES (1), (2)) AS z(o) ON z.o = i.InvoiceId",
    ),
    "the last invoice, by a joined query, known to stay stopped": (
        SUM,
        f"{D} {J} JOIN (SELECT MAX(InvoiceId) AS n FROM invoice_line) AS m ON m.n = i.InvoiceId",
    ),
    "two invoices, by an array": (SUM, f"{D} {J} WHERE i.InvoiceId = ANY(ARRAY[1, 2])"),
    "two invoices, by a CTE of an array": (
        SUM,
        f"WITH p AS (SELECT UNNEST(ARRAY[1, 2]) AS n) {D} {J} JOIN p ON p.n = i.InvoiceId",
    ),
    "each invoice, by a joined query that reads it": (
        SUM,
        f"{D} {J} CROSS JOIN (SELECT i.InvoiceId AS n) AS f WHERE l.InvoiceId = f.n",
    ),
    "the values in an order, with a FILTER": (
        SUM,
        f"SELECT SUM(DISTINCT i.Total ORDER BY i.Total) FILTER (WHERE l.UnitPrice > 0) {J}",
    ),
    **{
        f"no one invoice: {name}": (
            SUM,
            f"WITH {row} {D} {J} CROSS JOIN p WHERE i.InvoiceId BETWEEN p.lo AND p.hi",
        )
        for name, row in {
            "a row of two constants": "p AS (SELECT 1 AS lo, 2 AS hi)",
            "a row of two values": "p(lo, hi) AS (VALUES (1, 2))",
            "a row read by another": "q AS (SELECT 1 AS lo, 2 AS hi), p AS (SELECT lo, hi FROM q)",
        }.items()
    },
    "no one invoice: two columns of the outer row": (
        SUM,
        f"SELECT ({D} {J} WHERE i.InvoiceId BETWEEN z.InvoiceId AND z.CustomerId) "
        "FROM invoice AS z",
    ),
    "no one invoice: a bound of the row itself": (
        SUM,
        f"{D} {J} WHERE i.InvoiceId BETWEEN (SELECT MIN(InvoiceId) FROM invoice) AND "
        "i.InvoiceId * 1",
    ),
    "no one invoice: two values asked for in a joined row": (
        SUM,
        f"WITH p AS (SELECT ? AS lo, ? AS hi) {D} {J} CROSS JOIN p "
        "WHERE i.InvoiceId BETWEEN p.lo AND p.hi",
    ),
    "no one invoice: a random number behind a CTE": (
        SUM,
        "WITH x AS (SELECT InvoiceId, Total, abs(random()) % 2 + 1 AS r FROM invoice) SELECT "
        "SUM(DISTINCT x.Total) FROM x JOIN invoice_line AS l ON l.InvoiceId = x.InvoiceId "
        "WHERE x.InvoiceId = x.r",
    ),
    "no one invoice: a random number of a joined row": (
        SUM,
        f"{D} {J} CROSS JOIN (SELECT abs(random()) % 2 + 1 AS n) AS p WHERE i.InvoiceId = p.n",
    ),
    "an invoice in a row of values that reads the outer row": (
        SUM,
        f"{D} {J} WHERE i.InvoiceId IN (VALUES ((SELECT i.CustomerId)))",
    ),
    "a term in a query that is not read as part": (
        SUM,
        f"{OUTER} LEFT JOIN (SELECT DISTINCT TrackId FROM track WHERE TrackId = 10) AS t ON "
        "t.TrackId = l.TrackId",
    ),
    **{
        f"a key held to {held}": (SUM, f"{D} {J} WHERE i.InvoiceId {held}")
        for held in [
            "BETWEEN (SELECT MIN(InvoiceId) FROM invoice) AND (SELECT MAX(InvoiceId) FROM invoice)",
            "= uuid( /* new */ )",
            "IN UNNEST(@ids)",
            "IN (NULL)",
            "BETWEEN (SELECT abs(random()) % 2) AND (SELECT abs(random()) % 2)",
            "= pg_catalog.gen_random_uuid()",
            "= uuid()",
            "= NULL",
            "IN (1, NULL, 2)",
            "= abs(randomblob(1))",
            "= gen_random_uuid()",
            "= nextval('s')",
            "IN (VALUES (1), (2))",
            "IN (VALUES (1), (1), (2))",
            "IN (1, (VALUES (2)))",
            "BETWEEN 1 AND (VALUES (2))",
            "BETWEEN (VALUES (1)) AND (VALUES (2))",
            "= COALESCE((VALUES (1)), i.CustomerId)",
        ]
    },
}


OF_ORDERED = ("SUM(DISTINCT invoice.Total ORDER BY invoice.Total)", "none")
SHORT = {
    "D": D,
    "J": J,
    "LJ": LJ,
    "a": ONE_LINE,
    "FIRST": FIRST,
    "NE": NO_EARLIER,
    "DQ": DISTINCT_LINES,
}


def _written(text: str) -> str:
    """The text with each short form written out, ``a`` after JOIN alone."""
    text = re.sub(r"\b(D|J|LJ|FIRST|NE|DQ)\b", lambda found: SHORT[found[1]], text)
    return text.replace("JOIN a ON", f"JOIN {SHORT['a']} ON")


# a sum over DISTINCT values in a statement of plain form (D-079), in the short forms above
PLAIN_FORM = {
    "R1": (SUM, "D J"),
    "R2": (AVG, "SELECT AVG(DISTINCT i.Total) AS value J"),
    "R3": (A_TOTAL, "SELECT TOTAL(DISTINCT i.Total) AS value J"),
    "R4": (A_RATIO, "SELECT SUM(DISTINCT i.Total) / COUNT(DISTINCT i.CustomerId) AS value J"),
    "R5": (
        SUM,
        "SELECT i.BillingCountry AS key, SUM(DISTINCT i.Total) AS value J GROUP BY "
        "i.BillingCountry",
    ),
    "R6": (SUM, "D J FIRST"),
    "R7": (SUM, "WITH x AS (SELECT i.Total AS b J) SELECT SUM(DISTINCT b) AS value FROM x"),
    "R8": (SUM, "D J WHERE l.UnitPrice > 0"),
    "R9": (SUM, "D J WHERE i.InvoiceId IN (1, 2)"),
    "R10": (SUM, "D J WHERE i.InvoiceId = 1 OR i.Total > 0"),
    "R11": (SUM, "D FROM invoice AS i, invoice_line AS l WHERE l.InvoiceId = i.InvoiceId"),
    "U1": (SUM, "D LJ"),
    "U2": (SUM, "D FROM invoice AS i FULL JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId"),
    "U3": (SUM, "D LJ WHERE l.UnitPrice > 0"),
    "U4": (SUM, "D LJ WHERE i.InvoiceId = 1 OR i.Total > 0"),
    "U5": (SUM, "D LJ WHERE i.InvoiceId IN (1, 2)"),
    "U6": (SUM, "D LJ WHERE NOT (i.InvoiceId = 1)"),
    "U7": (SUM, "WITH x AS (SELECT i.Total AS b LJ) SELECT SUM(DISTINCT b) AS value FROM x"),
    "U8": (SUM, "D J LEFT JOIN track AS t ON t.TrackId = l.TrackId"),
    "U9": (SUM, "D FROM invoice_line AS l RIGHT JOIN invoice AS i ON l.InvoiceId = i.InvoiceId"),
    "U9 natural": (SUM, "D FROM invoice AS i NATURAL LEFT JOIN invoice_line AS l"),
    "U10": (SUM, "D LJ WHERE i.InvoiceId IN (SELECT InvoiceId FROM invoice WHERE InvoiceId = 1)"),
    "Q1": (SUM, "SELECT SUM(DISTINCT i.Total ORDER BY i.Total) AS value J"),
    "Q1 desc": (SUM, "SELECT SUM(DISTINCT i.Total ORDER BY i.Total DESC) AS value J"),
    "Q3": (SUM, "D J WHERE i.InvoiceId = (abs(random()) % 2 + 1)"),
    "V1": (SUM, "SELECT i.BillingCountry AS key, SUM(DISTINCT i.Total) AS value J GROUP BY 1"),
    "V2": (SUM, "SELECT i.BillingCountry AS key, SUM(DISTINCT i.Total) AS value J GROUP BY key"),
    "V3": (SUM, "SELECT ROUND(SUM(DISTINCT i.Total), 2) AS value J"),
    "V4": (SUM, "SELECT COALESCE(SUM(DISTINCT i.Total), 0) AS value J"),
    "V5": (SUM, "D J NE"),
    "V6": (SUM, "D J WHERE i.BillingCountry LIKE 'A%'"),
    "V7": (
        SUM,
        "SELECT i.BillingCountry AS key, SUM(DISTINCT i.Total) AS value J GROUP BY "
        "i.BillingCountry ORDER BY i.BillingCountry",
    ),
    "V8": (SUM, "D J WHERE i.InvoiceDate >= '2024-01-01' AND i.InvoiceDate < '2025-01-01'"),
    "V9": (SUM, "D FROM invoice AS i JOIN invoice_line AS l USING (InvoiceId)"),
    "V10": (SUM, "D J WHERE NOT (NOT i.InvoiceId = 1)"),
    "V11": (SUM, "D J WHERE i.InvoiceId >= 1 AND i.InvoiceId <= 1"),
    "V12": (SUM, "D J WHERE i.CustomerId = 1"),
    "W2": (SUM, "D J WHERE i.InvoiceId NOT IN (1)"),
    "W3": (SUM, "D J WHERE i.InvoiceId IN (1, 2, :x)"),
    "W3 between": (SUM, "D J WHERE i.InvoiceId BETWEEN :lo AND :hi"),
    "W4": (SUM, "D J WHERE 1 = 1 AND l.UnitPrice > 0"),
    "W5": (SUM, "SELECT SUM(DISTINCT i.Total) AS value, COUNT(1) AS n J"),
    "W6": (SUM, "D J WHERE (l.UnitPrice) > 0"),
    "W6 argument": (SUM, "SELECT SUM(DISTINCT (i.Total)) AS value J"),
    "W7": (SUM, "D J;"),
    "W7 comments": (SUM, "SELECT /* x */ SUM(DISTINCT i.Total) AS value J -- note"),
    "W8": (
        SUM,
        "SELECT SUM(DISTINCT i.Total) AS value FROM main.invoice AS i JOIN InvoiceLine AS "
        "l ON l.InvoiceId = i.InvoiceId",
    ),
    "W9": (SUM, "D J WHERE l.TrackId = 20"),
    "W13": (
        SUM,
        "SELECT i.BillingCountry AS key, SUM(DISTINCT i.Total) AS value J GROUP BY "
        "i.BillingCountry ORDER BY value",
    ),
    "W14": (
        SUM,
        "WITH x AS (SELECT i.Total AS b J), y AS (SELECT b FROM x) SELECT SUM(DISTINCT b) "
        "AS value FROM y",
    ),
    "W20": (SUM, "SELECT SUM(DISTINCT i.Total) % 2 AS value J"),
    "a CROSS JOIN with the equality in WHERE": (
        SUM,
        "D FROM invoice AS i CROSS JOIN invoice_line AS l WHERE l.InvoiceId = i.InvoiceId",
    ),
    "T1": (
        A_TOTAL,
        "SELECT TOTAL(DISTINCT i.Total ORDER BY i.Total) AS value J WHERE i.InvoiceId = 1",
    ),
    "another word in a nested query": (
        SUM,
        "D J WHERE EXISTS (SELECT 1 FROM track WHERE TrackId == 1 AND ALL)",
    ),
    "is null": (SUM, "D J WHERE l.UnitPrice IS NULL"),
    "is not null": (SUM, "D J WHERE l.UnitPrice IS NOT NULL"),
    "cast": (SUM, "SELECT CAST(SUM(DISTINCT i.Total) AS INT) AS value J"),
    "value cast": (SUM, "SELECT SUM(DISTINCT i.Total) AS value, 1::INT AS one J"),
    "value casts": (SUM, "D J WHERE l.UnitPrice > '1'::INT"),
    "NULLS LAST in ORDER BY": (
        SUM,
        "SELECT i.BillingCountry AS key, SUM(DISTINCT i.Total) AS value J GROUP BY "
        "i.BillingCountry ORDER BY 2 DESC NULLS LAST",
    ),
    "scalar max": (SUM, "SELECT MAX(SUM(DISTINCT i.Total), 0) AS value J"),
    "nullif": (SUM, "SELECT NULLIF(SUM(DISTINCT i.Total), 0) AS value J"),
    "neg": (SUM, "SELECT -SUM(DISTINCT i.Total) AS value J"),
    "unknown function": (SUM, "SELECT MY_FN(SUM(DISTINCT i.Total), 1) AS value J"),
    "two aggregates": (
        SUM,
        "SELECT SUM(DISTINCT i.Total) AS value, MAX(DISTINCT l.TrackId) AS n, COUNT(*) AS m J",
    ),
    "unaliased derived": (SUM, "SELECT SUM(DISTINCT b) AS value FROM (SELECT i.Total AS b J)"),
    "bare names": (
        SUM,
        "SELECT BillingCountry, SUM(DISTINCT Total) AS value J GROUP BY BillingCountry",
    ),
    "quoted": (
        SUM,
        'SELECT SUM(DISTINCT "i"."TOTAL") AS value FROM "Invoice" AS "i" JOIN invoice_line '
        'AS l ON "l".invoiceid = i.InvoiceId',
    ),
    "natural derived": (
        SUM,
        "SELECT SUM(DISTINCT b) AS value FROM (SELECT Total AS b, InvoiceId AS id FROM "
        "invoice) AS i NATURAL JOIN (SELECT InvoiceId AS id, UnitPrice FROM invoice_line) "
        "AS l",
    ),
    "using derived": (
        SUM,
        "SELECT SUM(DISTINCT b) AS value FROM (SELECT Total AS b, InvoiceId AS id FROM "
        "invoice) AS i JOIN (SELECT InvoiceId AS id FROM invoice_line) AS l USING (id)",
    ),
    "star": (SUM, "WITH x AS (SELECT * J) SELECT SUM(DISTINCT Total) AS value FROM x"),
    "star of one": (
        SUM,
        "WITH x AS (SELECT i.*, l.UnitPrice J) SELECT SUM(DISTINCT Total) AS value FROM x "
        "WHERE InvoiceId > 0",
    ),
    "nested or": (SUM, "D J WHERE l.UnitPrice > 0 OR (NOT l.TrackId = 1 AND TRUE)"),
    "not like": (SUM, "D J WHERE i.BillingCountry NOT LIKE 'a'"),
    "row in": (
        SUM,
        "D J WHERE (l.InvoiceId, l.InvoiceLineId) IN (SELECT InvoiceId, MIN(InvoiceLineId) "
        "FROM invoice_line GROUP BY InvoiceId)",
    ),
    "or in parens": (SUM, "D J WHERE (i.InvoiceId = 1) OR (i.InvoiceId = 1)"),
    "random in": (SUM, "D J WHERE i.InvoiceId IN (RANDOM())"),
    "text number two": (SUM, "D J WHERE i.InvoiceId IN (1, '1')"),
    "number e": (SUM, "D J WHERE l.UnitPrice > 1e2"),
    "random in uuid": (SUM, "D J WHERE i.InvoiceId = uuid(random())"),
    "random by its schema": (SUM, "D J WHERE i.InvoiceId = pg_catalog.random()"),
    "a cast value beside a cast sum": (
        SUM,
        "SELECT CAST(SUM(DISTINCT i.Total) AS INT) AS value J WHERE i.InvoiceDate >= NOW()::DATE",
    ),
    **{
        f"a value: {held}": (SUM, f"D J WHERE i.InvoiceDate {held}")
        for held in [
            ">= :InvoiceDate",
            "BETWEEN @from AND @to",
            ">= '2024-01-01'::timestamp with time zone",
            "> pg_catalog.now()",
        ]
    },
    "a parameter in a nested query": (
        SUM,
        "D J WHERE EXISTS (SELECT 1 FROM track AS t WHERE t.TrackId = :TrackId)",
    ),
    "aliases that are words": (
        SUM,
        "WITH materialized AS (SELECT i.Total AS isnull, i.CustomerId AS nulls J) SELECT "
        "SUM(DISTINCT isnull) AS all FROM materialized",
    ),
    "an alias that ends a CASE": (
        SUM,
        "SELECT MIN(i.InvoiceDate) AS start, MAX(i.InvoiceDate) AS end, SUM(DISTINCT i.Total) AS "
        "value J ORDER BY end",
    ),
    "an alias that is a text": (
        SUM,
        "SELECT i.BillingCountry AS 'key', SUM(DISTINCT i.Total) AS value J GROUP BY key",
    ),
    "a star of a table by its schema": (
        SUM,
        "WITH x AS (SELECT main.invoice.* FROM main.invoice JOIN invoice_line ON "
        "invoice_line.InvoiceId = main.invoice.InvoiceId) SELECT SUM(DISTINCT Total) AS value "
        "FROM x",
    ),
    "a sum beside a value": (SUM, "SELECT SUM(DISTINCT i.Total) - (100 + 1) / 2 AS value J"),
    "an object with a parameter": (
        SUM,
        "SELECT JSON_OBJECT('a', :p, 'b', SUM(DISTINCT i.Total)) AS value J",
    ),
    "a parameter by a number": (SUM, "D J WHERE l.UnitPrice > $1"),
    "a CTE before the one it reads": (
        SUM,
        "WITH y AS (SELECT b FROM x), x AS (SELECT i.Total AS b J) SELECT SUM(DISTINCT b) AS "
        "value FROM y",
    ),
    "the name of a table in a nested query": (
        SUM,
        "D J WHERE i.InvoiceId IN (WITH track AS (SELECT InvoiceId AS k FROM invoice) SELECT k "
        "FROM track)",
    ),
    "a call read as an operator": (SUM, "SELECT JSON_EXTRACT(SUM(DISTINCT i.Total), '$') J"),
    "an object": (SUM, "SELECT JSON_OBJECT('total', SUM(DISTINCT i.Total)) AS value J"),
    "a call by its schema": (SUM, "SELECT dbo.MY_FN(SUM(DISTINCT i.Total)) AS value J"),
    "a sign of a value": (SUM, "SELECT +SUM(DISTINCT i.Total) AS value J WHERE l.UnitPrice > +1"),
    "a hint": (SUM, "SELECT /*+ x */ SUM(DISTINCT i.Total) AS value J"),
    **{
        f"beside a formula of another aggregate: {formula}": ((formula, "none"), "D J")
        for formula in [
            "SUM(invoice.Total) - SUM(DISTINCT invoice.Total * 2)",
            "SUM(invoice.Total) + SUM(DISTINCT invoice.Total) FILTER (WHERE invoice.Total > 1)",
            "SUM(invoice.Total) - SUM(DISTINCT invoice.Total ORDER BY invoice.Total NULLS LAST)",
        ]
    },
    # each form of a value and of an item
    **{
        name: (SUM, f"D J WHERE {term}")
        for name, term in {
            "Y1": "i.InvoiceDate >= CURRENT_DATE - INTERVAL '30' DAY",
            "Y2": "i.InvoiceDate >= DATE '2024-01-01'",
            "Y3": "i.InvoiceDate >= CAST('2024-01-01' AS DATE)",
            "Y4": "i.InvoiceDate >= '2024-01-01'::date",
            "Y5": "i.InvoiceDate >= DATE('now', '-30 day')",
            "Y6": "i.InvoiceDate >= DATE_TRUNC('month', CURRENT_DATE)",
            "Y7": "i.InvoiceDate >= GETDATE()",
            "Y8": "i.InvoiceDate >= dbo.my_fn(1, 'a')",
            "Y9": "i.InvoiceDate >= @since",
            "Y9 ?": "i.InvoiceDate >= ?",
            "Y9 $1": "i.InvoiceDate >= $1",
            "Y10": "i.BillingCountry > 'A' || :x",
            "Y11": "i.Total > CAST(1 AS DECIMAL(10, 2))",
            "Y12": "i.InvoiceDate >= CURRENT_TIMESTAMP - INTERVAL 30 DAY",
            "Y13": "i.InvoiceDate >= TIMESTAMP '2024-01-01 00:00:00'",
            "Y14": "i.InvoiceDate >= CURRENT_DATE - INTERVAL '30 day'",
            "Y15": "i.Total > 1e1",
            "Z1": "i.InvoiceDate >= DATE_SUB(CURRENT_DATE, INTERVAL 30 DAY)",
            "Z2": "i.InvoiceDate >= DATE_SUB(CURRENT_DATE(), INTERVAL 30 DAY)",
            "Z3": "i.InvoiceDate BETWEEN CURRENT_DATE - INTERVAL '30' DAY AND CURRENT_DATE",
            "Z7": "i.InvoiceId IN (1, '1'::text::int)",
            "Z12": "i.InvoiceDate >= CURRENT_DATE - INTERVAL -30 DAY",
            "Z13 as a cast": "i.InvoiceDate >= CAST('2024-01-01' AS TIMESTAMPTZ)",
            "Z15": "i.InvoiceDate >= '2024-01-01'::date AND l.UnitPrice > 0",
            "Z16": "i.InvoiceDate >= CAST('2024-01-01' AS TIMESTAMP(3) WITH TIME ZONE)",
            "Z17": "i.Total > 1::double precision",
            "Z19": 'i.InvoiceId > "my_fn"(1)',
            "Z22": "i.InvoiceId > CURRENT_TIMESTAMP(3)",
            "Z24": "i.Total > 1.",
            "Z25": "i.InvoiceId > MAX(1, 2)",
        }.items()
    },
    **{
        f"a value beside a column: {value}": (SUM, f"D J WHERE i.InvoiceId <> {value}")
        for value in [
            *(".5", "-.5e-3", "1.e3", "1E+3", "? - 1", "$1 - 1", ":a_1 % 2", "((1) - (-(2)))"),
            *("CURRENT_TIME", "TIME '10:00'", "INTERVAL 1.5 HOURS", "interval '1' - interval +2"),
            *("CAST(1 AS CHARACTER  VARYING (3))", "1::TIME WITHOUT TIME ZONE", "CAST(:x AS date)"),
            *("CURRENT_DATE - '1 day'::interval - '1 hour'::interval * 2", "1.5e2-0.5", "1e1-1"),
            *("'1 day'::interval + CURRENT_DATE", "1::double precision * 0.5", "$1::text || 'a'"),
            *(":q::character varying || '%'", "1::DOUBLE /* x */ PRECISION / 2", "'1'::time - 1"),
            *("'1'::timestamp(3) with time zone + INTERVAL '1' DAY", "+CAST(- 1 AS INT) - -1"),
            *("(1 + 2)::numeric(4)", "f()", '"s"."f"(\'a\', g(1))', "LEFT('ab', 1)"),
        ]
    },
    "a schema by the name of a table": (SUM, "D J WHERE i.InvoiceId > i.my_fn(1)"),
    "Z8": (SUM, "D J JOIN track AS t USING (TrackId) JOIN playlist_track AS p USING (TrackId)"),
    "Z9": (SUM, "SELECT CONCAT(SUM(DISTINCT i.Total), 'x') AS value J"),
    "Z10": (SUM, "SELECT MAX(SUM(DISTINCT i.Total), 0) AS value J"),
    "Z11": (
        SUM,
        "SELECT i.BillingCountry, SUM(DISTINCT i.Total) AS value J GROUP BY BillingCountry",
    ),
    "Z18": (
        SUM,
        "WITH x AS (SELECT i.InvoiceDate AS day, i.Total AS b J) SELECT SUM(DISTINCT b) AS value "
        "FROM x WHERE day >= CURRENT_DATE - INTERVAL 1 DAY",
    ),
    "P1b": (
        SUM,
        "D J JOIN customer AS c ON c.CustomerId = i.CustomerId JOIN track AS t USING (TrackId)",
    ),
    "P2b": (A_TOTAL, "SELECT SUM(i.Total) AS value LJ"),
    "P2c": (SUM, "SELECT TOTAL(i.Total) AS value LJ"),
    "P2d": (A_TOTAL, "D J"),
    "P2e": (SUM, "SELECT TOTAL(DISTINCT i.Total) AS value J"),
    "P3b": (
        SUM,
        "WITH x AS (SELECT i.Total AS b, i.BillingCountry AS c, i.InvoiceId AS k J) SELECT "
        "c AS kk, SUM(DISTINCT b) AS value FROM x GROUP BY kk",
    ),
    "P4": (SUM, "SELECT SUM(DISTINCT i.Total) AS value, COUNT_BIG(1) AS n J"),
    "P4d": (SUM, "SELECT CAST(SUM(DISTINCT i.Total) AS INT) AS value J"),
    "P4e": (SUM, "SELECT SUM(DISTINCT i.Total)::INT AS value J"),
    "P4h": (SUM, "SELECT SUM(DISTINCT i.Total) AS value, 'a' || 'b' AS n J"),
    **{
        f"an item: {item}": (SUM, f"SELECT {item} J")
        for item in [
            "SUM(DISTINCT i.Total)::TIMESTAMP WITH TIME ZONE",
            "(SUM(DISTINCT i.Total) + 1)::text::DOUBLE PRECISION AS value",
            "SUM(DISTINCT i.Total), CURRENT_DATE - INTERVAL '1' DAY",
            "SUM(DISTINCT i.Total), GROUP_CONCAT('a')",
            "SUM(DISTINCT i.Total), MAX('a' || 'b')",
            "f(-SUM(DISTINCT i.Total) % 2, ?)",
            "SUM(DISTINCT i.Total)::double precision / COUNT(DISTINCT i.CustomerId) AS value",
            "SUM(DISTINCT i.Total)::double precision value",
            "SUM(DISTINCT i.Total)/1e2-1 AS 'value'",
            "SUM(DISTINCT i.Total), '1'::interval x",
            "SUM(DISTINCT i.Total), CURRENT_DATE - INTERVAL '1' DAY AS day",
            "SUM(DISTINCT i.Total), top (1) + 1 AS n",
        ]
    },
    "a point directly after a word": (
        SUM,
        "SELECT.5,SUM(DISTINCT i.Total) J WHERE i.Total BETWEEN.5 AND.6 AND.5<i.Total",
    ),
    "limit in nested": (SUM, "D J WHERE i.InvoiceId IN (SELECT InvoiceId FROM invoice LIMIT 1)"),
    "cte schema column": (
        SUM,
        "SELECT SUM(DISTINCT invoice.Total) AS value FROM main.invoice JOIN invoice_line "
        "ON invoice_line.InvoiceId = invoice.InvoiceId",
    ),
}
# the groups are parted by the key of the grain, a term holds a key, or no join repeats the grain
HOLDS_A_KEY = {
    "Q1 formula": (OF_ORDERED, "D J"),
    "G1": (SUM, "SELECT i.InvoiceId AS key, SUM(DISTINCT i.Total) AS value J GROUP BY i.InvoiceId"),
    "G2": (SUM, "SELECT l.InvoiceId AS key, SUM(DISTINCT i.Total) AS value J GROUP BY l.InvoiceId"),
    "E10": (SUM, "D LJ GROUP BY i.InvoiceId"),
    "G5": (SUM, "SELECT i.InvoiceId AS k, SUM(DISTINCT i.Total) AS value J GROUP BY 1"),
    "G5 alias": (SUM, "SELECT i.InvoiceId AS k, SUM(DISTINCT i.Total) AS value J GROUP BY k"),
    "G6": (
        SUM,
        "SELECT i.InvoiceId, l.TrackId, SUM(DISTINCT i.Total) AS value J GROUP BY "
        "i.InvoiceId, l.TrackId",
    ),
    "K1": (SUM, "D J WHERE i.InvoiceId = 1"),
    "K2": (SUM, "D J WHERE i.InvoiceId IN (1)"),
    "K3": (SUM, "D J WHERE i.InvoiceId BETWEEN 1 AND 1"),
    "K4": (SUM, "D J WHERE l.InvoiceLineId = 1"),
    "K5": (SUM, "D J WHERE i.InvoiceId = (SELECT MIN(InvoiceId) FROM invoice)"),
    "C1": (SUM, "D FROM invoice AS i JOIN a ON a.InvoiceId = i.InvoiceId"),
    "Q2": (SUM, "D J WHERE i.InvoiceId BETWEEN 1 AND (1)"),
    "Q2 decimal": (SUM, "D J WHERE i.InvoiceId BETWEEN 1 AND 1.0"),
    "Q4": (SUM, "D J WHERE i.InvoiceId = ABS(-1)"),
    "Q5": (SUM, "D J WHERE l.InvoiceId = 1"),
    "Q5 left": (SUM, "D LJ WHERE l.InvoiceId = 1"),
    "K6": (SUM, "D J WHERE 1 = i.InvoiceId"),
    "K7": (SUM, "D J WHERE (i.InvoiceId = 1 AND l.UnitPrice > 0)"),
    "K8": (SUM, "D J WHERE i.InvoiceId IN (1, 1)"),
    "K9": (SUM, "D J AND i.InvoiceId = 1"),
    "K10": (
        SUM,
        "D FROM invoice AS i JOIN invoice_line AS l USING (InvoiceId) WHERE l.InvoiceId = 1",
    ),
    "K11": (SUM, "D J JOIN customer AS c ON c.CustomerId = i.CustomerId WHERE i.CustomerId = 1"),
    "K12": (SUM, "D J JOIN track AS t ON t.TrackId = l.TrackId WHERE t.TrackId = 20"),
    "K13": (SUM, "D J WHERE i.InvoiceId IN (1, 2 - 1)"),
    "E1": (SUM, "D FROM invoice AS i LEFT JOIN a ON a.InvoiceId = i.InvoiceId"),
    "E2": (SUM, "D FROM invoice AS i FULL JOIN a ON a.InvoiceId = i.InvoiceId"),
    "E3": (
        SUM,
        "D FROM invoice AS i JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId AND "
        "i.InvoiceId = 1 RIGHT JOIN track AS t ON t.TrackId = l.TrackId",
    ),
    "E4": (
        SUM,
        "D FROM track AS t LEFT JOIN a ON a.TrackId = t.TrackId LEFT JOIN invoice AS i ON "
        "i.InvoiceId = a.InvoiceId",
    ),
    "E5": (SUM, "D LJ WHERE i.InvoiceId = 1"),
    "E6": (SUM, "D LJ WHERE l.InvoiceLineId = 1"),
    "E7": (SUM, "D LJ AND l.InvoiceLineId = 1"),
    "E8": (SUM, "D LJ LEFT JOIN track AS t ON t.TrackId = l.TrackId AND t.TrackId = 10"),
    "E9": (
        SUM,
        "WITH x AS (SELECT i.Total AS b, i.InvoiceId AS id LJ) SELECT SUM(DISTINCT b) AS "
        "value FROM x WHERE id = 1",
    ),
    "E11": (SUM, "D LJ AND i.InvoiceId = (SELECT MIN(InvoiceId) FROM invoice)"),
    "E12": (SUM, "D LJ LEFT JOIN track AS t ON t.TrackId = l.TrackId WHERE t.TrackId = 10"),
    "E13": (SUM, "D LJ WHERE i.InvoiceId = 1 AND (l.UnitPrice > 0 OR l.TrackId = 10)"),
    "E14": (A_TOTAL, "SELECT TOTAL(DISTINCT i.Total) AS value LJ WHERE i.InvoiceId = 1"),
    "Q5 on": (SUM, "D LJ AND l.InvoiceId = 1"),
    "Q4: a function": (SUM, "D J WHERE i.InvoiceId = MY_FN(1)"),
    "Q4: a parameter": (SUM, "D J WHERE i.InvoiceId = :id"),
    "W17": (SUM, "D J WHERE i.InvoiceId = 1 / 2"),
    "M1": (OF_DISTINCT, "D J"),
    "M4": (A_RATIO, "SELECT COUNT(DISTINCT i.CustomerId) AS value J"),
    "W1": (
        SUM,
        "D FROM invoice AS i JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId OR "
        "l.InvoiceLineId = 1",
    ),
    "W12": (SUM, "D FROM invoice AS i JOIN invoice_line AS l"),
    "T1 plain": (A_TOTAL, "SELECT TOTAL(DISTINCT i.Total) AS value J WHERE i.InvoiceId = 1"),
    "natural derived none": (
        SUM,
        "SELECT SUM(DISTINCT b) AS value FROM (SELECT Total AS b, InvoiceId AS id FROM "
        "invoice) AS i NATURAL JOIN (SELECT InvoiceId, UnitPrice FROM invoice_line) AS l",
    ),
    "unknown in one": (SUM, "D J WHERE i.InvoiceId IN (:x)"),
    "P2a": (("TOTAL(DISTINCT invoice.Total)", "none"), "D J"),
    "P2f": (("AVG(DISTINCT invoice.Total)", "none"), "D J"),
    "P3c": (
        SUM,
        "WITH x AS (SELECT i.Total AS b, i.BillingCountry AS c, i.InvoiceId AS k J) SELECT "
        "c AS k, SUM(DISTINCT b) AS value FROM x GROUP BY x.k",
    ),
    "Z23": (
        SUM,
        "WITH x AS (SELECT i.Total AS b, i.InvoiceId AS k J) SELECT k, SUM(DISTINCT b) AS value "
        "FROM x GROUP BY x.k",
    ),
    "Z4": (SUM, "D J WHERE i.InvoiceId = 1e0"),
    "Z5": (SUM, "D J WHERE i.InvoiceId = - -1"),
    "Z6": (SUM, "D J WHERE i.InvoiceId = 1::int"),
    "Z6 in": (SUM, "D J WHERE i.InvoiceId IN (CAST(1 AS INT))"),
}
# one or more forms of each group of what is no value (D-079), then others of what is one
NO_VALUE = [
    *("NULL", "COALESCE(NULL, 1)", "day", "MONTH", "SYSDATE", "`day`", "[day]"),
    *("X'00'", "N'a'", "E'a'", "1_000", "'a' 'b'", "DATETIME '2024-01-01'"),
    *("?1", "$name", "%s", "%(name)s", "@@since", ": since", "'2024' + (SELECT 1)"),
    *("(1 = 1)", "(TRUE AND TRUE)", "(TRUE OR TRUE)", "(NOT TRUE)", "(1 IS TRUE)"),
    *("(1 IN (1))", "('a' LIKE 'a')", "(1 BETWEEN 1 AND 2)", "MY_FN(1 = 1)"),
    *("1 | 2", "1 ^ 2", "~1", "1 << 2", "1 >> 2", "'a' COLLATE NOCASE"),
    *("SUBSTRING('abc' FROM 1 FOR 1)", "MY_FN('a')[1]", "MY_FN('a').b", "f(1).g(2)"),
    *("CAST('a' AS VARCHAR(MAX))", "'a'::INT[]", "'a'::public.mytype", "'a'::LONG VARCHAR"),
    *("CAST('a' AS \"text\")", "CAST('a')", "CAST('a' AS)", "'a'::NUMERIC(1, 2, 3)"),
    *("'a'::DATE WITH TIME ZONE", "'a'::TIMESTAMP(1, 2) WITH TIME ZONE", "'a'::NUMERIC()"),
    *(
        "INTERVAL",
        "INTERVAL ?",
        "INTERVAL '1' FORTNIGHT",
        "INTERVAL (1) DAY",
        "INTERVAL - -1",
    ),
    *(
        "TIMESTAMP WITH TIME ZONE '2024-01-01'",
        "DATE ('a' ORDER BY 1)",
        "SUM('a')",
        "f(1,)",
    ),
    *("NOW() OVER ()", "MY_FN('a') FILTER (WHERE TRUE)", "MY_FN(ALL 1)", "(VALUES (1))"),
    *("1 + (SELECT (1))", "((SELECT (1)))", "1 + (SELECT(MAX(1, 2)))", "1 + (TABLE (1))"),
    *("1e", "1e2-", "'a' - - ", "1 2", "(1", "1::int 2", "1::", "TRUE::int(1"),
]
# one part of the statement is not on the list
A_PART_NOT_LISTED = {
    "M2": (SUM, "D DQ"),
    "B1": (
        SUM,
        "SELECT i.InvoiceId, l.TrackId, SUM(DISTINCT i.Total) AS value J GROUP BY "
        "i.InvoiceId, ROLLUP(l.TrackId)",
    ),
    "B1 cube": (
        SUM,
        "SELECT i.InvoiceId, l.TrackId, SUM(DISTINCT i.Total) AS value J GROUP BY "
        "i.InvoiceId, CUBE(l.TrackId)",
    ),
    "B2": (
        SUM,
        "D FROM invoice AS i LEFT JOIN (SELECT InvoiceId, (InvoiceLineId = 1 AND UnitPrice "
        "> 0) AS keep FROM invoice_line) AS l ON l.InvoiceId = i.InvoiceId AND l.keep",
    ),
    "B2 inner": (
        SUM,
        "D FROM invoice AS i JOIN (SELECT InvoiceId, (InvoiceLineId = 1 AND UnitPrice > 0) "
        "AS keep FROM invoice_line) AS l ON l.InvoiceId = i.InvoiceId AND l.keep",
    ),
    "B3": (SUM, "D LJ WHERE l.rowid = 1"),
    "B4": (
        SUM,
        "SELECT i.InvoiceId, SUM(DISTINCT i.Total) OVER () AS value J GROUP BY "
        "i.InvoiceId, i.Total, i.BillingCountry",
    ),
    "B5": (SUM, "SELECT SUM(DISTINCT i.Total ORDER BY i.InvoiceId) AS value J"),
    "O1": (
        SUM,
        "SELECT i.InvoiceId, SUM(DISTINCT i.Total) AS value J GROUP BY GROUPING SETS "
        "((i.InvoiceId))",
    ),
    "O2": (
        SUM,
        "SELECT i.BillingCountry AS key, SUM(DISTINCT i.Total) AS value J GROUP BY "
        "i.BillingCountry HAVING COUNT(*) > 0",
    ),
    "O3": (SUM, "SELECT SUM(DISTINCT i.Total) FILTER (WHERE l.UnitPrice > 0) AS value J"),
    "O4": (SUM, "SELECT SUM(DISTINCT i.Total * 1) AS value J"),
    "O5": (SUM, "D J WHERE LOWER(i.BillingCountry) = 'a'"),
    "O5 sum": (SUM, "D J WHERE l.UnitPrice + 0 > 0"),
    "O6": (SUM, "D J SEMI JOIN track AS t ON t.TrackId = l.TrackId"),
    "O7": (SUM, "D J LIMIT 10"),
    "O7 distinct": (SUM, "SELECT DISTINCT SUM(DISTINCT i.Total) AS value J"),
    "O7 union": (SUM, "D J UNION ALL D J"),
    "O8": (SUM, "D J WHERE (l.InvoiceId, l.InvoiceLineId) = (1, 1)"),
    "O9": (SUM, "D J WHERE i.InvoiceId = NULL"),
    "O9 is": (SUM, "D J WHERE i.InvoiceId IS 1"),
    "O9 true": (SUM, "D J WHERE l.UnitPrice > 0 IS TRUE"),
    "O10": (SUM, "D J WHERE CASE WHEN l.UnitPrice > 0 THEN 1 ELSE 0 END = 1"),
    "O11": (
        SUM,
        "D J JOIN (SELECT InvoiceId, MAX(TrackId) AS t FROM invoice_line GROUP BY "
        "InvoiceId) AS q ON q.InvoiceId = i.InvoiceId",
    ),
    "O12": (SUM, "SELECT SUM(DISTINCT i.Total) AS value, ROW_NUMBER() OVER () AS n J"),
    "O13": (SUM, "SELECT (SELECT SUM(DISTINCT i.Total) J) AS value"),
    "O14": (
        SUM,
        "SELECT SUM(v) AS value FROM (SELECT SUM(DISTINCT i.Total) AS v J GROUP BY "
        "i.InvoiceId) AS x",
    ),
    "O14 track": (
        SUM,
        "SELECT SUM(v) AS value FROM (SELECT SUM(DISTINCT i.Total) AS v J GROUP BY "
        "i.InvoiceId, l.TrackId) AS x",
    ),
    "O15": (SUM, "D J JOIN invoice_line AS m ON m.InvoiceId = i.InvoiceId"),
    "O16": (
        SUM,
        "SELECT i.BillingCountry AS key, SUM(DISTINCT i.Total) AS value J GROUP BY "
        "i.BillingCountry ORDER BY SUM(DISTINCT i.Total)",
    ),
    "O17": (SUM, "WITH x AS (SELECT i.Total + 0 AS b J) SELECT SUM(DISTINCT b) AS value FROM x"),
    "O17 order": (
        SUM,
        "WITH x AS (SELECT i.Total AS b J ORDER BY i.Total) SELECT SUM(DISTINCT b) AS value FROM x",
    ),
    "O18": (
        SUM,
        "SELECT UPPER(i.BillingCountry) AS key, SUM(DISTINCT i.Total) AS value J GROUP BY "
        "UPPER(i.BillingCountry)",
    ),
    "O19": (SUM, "D J JOIN nowhere AS n ON n.x = l.TrackId"),
    "O20": (SUM, "WITH u AS (SELECT 1 AS o) D J"),
    "O20 unread": (SUM, "WITH u AS (SELECT InvoiceId FROM invoice) D J"),
    "O20 columns": (SUM, "WITH x(b) AS (SELECT i.Total J) SELECT SUM(DISTINCT b) AS value FROM x"),
    "O21": (
        SUM,
        "D FROM invoice AS i LEFT JOIN invoice_line AS l USING (InvoiceId) WHERE InvoiceId = 1",
    ),
    "O22": (
        SUM,
        "SELECT i.BillingCountry AS InvoiceId, SUM(DISTINCT i.Total) AS value J GROUP BY InvoiceId",
    ),
    "O23": (
        SUM,
        "D FROM invoice AS i JOIN (invoice_line AS l JOIN track AS t ON t.TrackId = "
        "l.TrackId) ON l.InvoiceId = i.InvoiceId",
    ),
    "O24": (SUM, "SELECT i.InvoiceId AS k, SUM(DISTINCT i.Total) AS value J WHERE k = 1"),
    "O25": (
        SUM,
        "WITH invoice_line AS (SELECT * FROM invoice_line WHERE InvoiceLineId = 1) D FROM "
        "invoice AS i JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId",
    ),
    "O26": (SUM, "SELECT SUM(DISTINCT i.Total ORDER BY i.Total NULLS LAST) AS value J"),
    "O26 in": (SUM, "D J WHERE i.InvoiceId IN ()"),
    "another word for =": (SUM, "D J WHERE l.UnitPrice == 1"),
    "SELECT ALL": (SUM, "SELECT ALL SUM(DISTINCT i.Total) AS value J"),
    "COUNT(ALL ...)": (SUM, "SELECT SUM(DISTINCT i.Total) AS value, COUNT(ALL l.UnitPrice) AS n J"),
    "notnull": (SUM, "D J WHERE l.UnitPrice NOTNULL"),
    "isnull": (SUM, "D J WHERE l.UnitPrice ISNULL"),
    "from first": (
        SUM,
        "FROM invoice AS i JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId SELECT "
        "SUM(DISTINCT i.Total) AS value",
    ),
    "from first inner": (
        SUM,
        "SELECT SUM(DISTINCT b) AS value FROM (FROM invoice AS i JOIN invoice_line AS l ON "
        "l.InvoiceId = i.InvoiceId SELECT i.Total AS b) AS x",
    ),
    "case": (SUM, "SELECT CASE WHEN SUM(DISTINCT i.Total) > 0 THEN 1 END AS value J"),
    "case value": (SUM, "SELECT SUM(DISTINCT i.Total) + CASE WHEN TRUE THEN 1 END AS value J"),
    "null value": (SUM, "SELECT COALESCE(SUM(DISTINCT i.Total), NULL) AS value J"),
    "concat": (SUM, "SELECT SUM(DISTINCT i.Total) || 'x' AS value J"),
    "other aggregate": (
        SUM,
        "SELECT SUM(DISTINCT i.Total) AS value, GROUP_CONCAT(l.TrackId) AS n J",
    ),
    "ordered other": (
        SUM,
        "SELECT SUM(DISTINCT i.Total) AS value, SUM(DISTINCT l.UnitPrice ORDER BY "
        "l.UnitPrice) AS n J",
    ),
    "alias is field": (
        SUM,
        "SELECT i.BillingCountry AS BillingCountry, SUM(DISTINCT i.Total) AS value J GROUP "
        "BY BillingCountry",
    ),
    "star key twice": (
        SUM,
        "WITH x AS (SELECT * J) SELECT SUM(DISTINCT Total) AS value FROM x WHERE InvoiceId > 0",
    ),
    "cte twice": (
        SUM,
        "WITH x AS (SELECT * FROM invoice_line) D FROM invoice AS i JOIN x AS l ON "
        "l.InvoiceId = i.InvoiceId JOIN x AS m ON m.InvoiceId = i.InvoiceId",
    ),
    "false": (SUM, "D J WHERE FALSE OR l.UnitPrice > 0"),
    "escape": (SUM, "D J WHERE i.BillingCountry LIKE 'a' ESCAPE 'b'"),
    "in table": (SUM, "D J WHERE i.InvoiceId IN invoice"),
    "two parentheses around a nested query": (SUM, "D J WHERE i.InvoiceId = ((SELECT 1))"),
    **{
        f"another way to write it: {text}": (SUM, text)
        for text in [
            "D J WHERE +l.UnitPrice > 0",
            "SELECT SUM(DISTINCT +i.Total) AS value J",
            "D J GROUP BY +i.BillingCountry",
            "SELECT i.BillingCountry, SUM(DISTINCT i.Total) AS value J GROUP BY +1",
            "D J WHERE i.Total > +(SELECT 1)",
            "D J WHERE l.UnitPrice == (1)",
            "D J WHERE i.BillingCountry ~~ ('A%')",
            "D J WHERE LIKE('A%', i.BillingCountry)",
            "D J WHERE i.BillingCountry LIKE ALL ('A%')",
            "D J WHERE i.Total > COALESCE(q, 0)",
            "SELECT UPPER(month) AS m, SUM(DISTINCT i.Total) AS value J",
            "WITH x AS (SELECT i.InvoiceDate AS day, i.Total AS b J) SELECT SUM(DISTINCT b) AS "
            "value FROM x WHERE DATE(day) >= '2024-01-01'",
            "WITH x AS (SELECT i.InvoiceDate AS day, i.Total AS b J) SELECT SUM(DISTINCT b) AS "
            "value FROM x WHERE '2024-01-01' <= DATE_TRUNC('week', day)",
            "WITH x (SELECT i.Total AS b J) SELECT SUM(DISTINCT b) AS value FROM x",
            "D J WHERE +TRUE",
            "SELECT SUM(DISTINCT i.Total) - 100 = 0 AS value J",
            "SELECT IF(SUM(DISTINCT i.Total) - 100 > 0, 'over', 'under') AS value J",
            "SELECT NOT 1 * SUM(DISTINCT i.Total) AS value J",
            "SELECT SUM(DISTINCT i.Total) + 1 BETWEEN 1 AND 2 AS value J",
            "SELECT SUM(DISTINCT i.Total) * 1.0 || ' EUR' AS value J",
            "SELECT SUM(DISTINCT i.Total) ISNULL J",
            "D FROM invoice AS i, invoice_line AS l, track AS t WHERE l.InvoiceId = i.InvoiceId "
            "AND l.TrackId = t.TrackId(+)",
            "D J WHERE i.BillingCountry.upper() = 'A'",
            "D J WHERE 'A' = i.BillingCountry.upper()",
            "D J WHERE BillingCountry.upper() = 'A'",
            "SELECT SUM(DISTINCT Total) AS value FROM invoice SEMI JOIN invoice_line USING "
            "(InvoiceId)",
            "SELECT SUM(DISTINCT Total) AS value FROM (SELECT * FROM invoice) ANTI JOIN "
            "invoice_line USING (InvoiceId)",
            "D J WHERE i.InvoiceId IN (1,, 2)",
            "SELECT i.BillingCountry,, SUM(DISTINCT i.Total) AS value J",
            "D J GROUP BY i.BillingCountry, ORDER BY 1",
            "SELECT i.InvoiceId, SUM(DISTINCT i.Total) AS value J GROUP BY 0000000012",
            "D J ORDER BY 0000000012",
            "D J WHERE l.UnitPrice NOT NULL",
            "D J WHERE l.UnitPrice IS UNKNOWN",
            "D J WHERE ! (l.UnitPrice > 0)",
            "D J WHERE l.UnitPrice BETWEEN ASYMMETRIC 1 AND 2",
            "D J WHERE l.UnitPrice > UUID(l.TrackId)",
            "D J GROUP BY DISTINCT i.BillingCountry",
            "D J GROUP BY i.BillingCountry WHERE l.UnitPrice > 0",
            "D FROM invoice AS i JOIN invoice_line AS l USING InvoiceId",
            "D FROM invoice AS i JOIN invoice_line AS l USING (l.InvoiceId)",
            "SELECT SUM(DISTINCT i.Total) AS value, J",
            "SELECT i.5, SUM(DISTINCT i.Total) AS value J",
            "SELECT SUM(DISTINCT i.Total) AS value J GROUP BY i.5",
            "SELECT SUM(DISTINCT i.Total) ?? 0 AS value J",
            "SELECT {fn ROUND(SUM(DISTINCT i.Total), 2)} AS value J",
            "SELECT ARRAY[SUM(DISTINCT i.Total)] AS value J",
            "SELECT JSON_OBJECT('total': SUM(DISTINCT i.Total)) AS value J",
            "SELECT SUM(DISTINCT i.Total) -> '$' AS value J",
            "WITH x AS NOT MATERIALIZED (SELECT i.Total AS b J) SELECT SUM(DISTINCT b) AS value "
            "FROM x",
        ]
    },
    "X1": (SUM, "D J WHERE DATE_TRUNC(InvoiceDate, MONTH) = '2024-01-01'"),
    "X2": (SUM, "D J WHERE DATEDIFF(day, '2024-01-01', InvoiceDate) >= 0"),
    "X3": (
        SUM,
        "WITH x AS (SELECT i.InvoiceDate AS day, i.Total AS b J) SELECT DATE_ADD(day, INTERVAL 1 "
        "DAY) AS next_day, SUM(DISTINCT b) AS value FROM x GROUP BY day",
    ),
    "X4": (SUM, "D J WHERE i.InvoiceDate >= DATEADD(day, -30, GETDATE())"),
    "P1": (
        SUM,
        "D J JOIN track AS t ON t.TrackId = l.TrackId JOIN playlist_track AS p USING (TrackId)",
    ),
    "P1 of one source": (
        SUM,
        "WITH x AS (SELECT l.TrackId, l.TrackId, i.Total AS b J) SELECT SUM(DISTINCT b) AS value "
        "FROM x JOIN track AS t USING (TrackId)",
    ),
    "P3": (
        SUM,
        "WITH x AS (SELECT i.Total AS b, i.BillingCountry AS c, i.InvoiceId AS k J) SELECT "
        "c AS k, SUM(DISTINCT b) AS value FROM x GROUP BY k",
    ),
    "P3 of a sum": (
        SUM,
        "SELECT SUM(DISTINCT i.Total) AS BillingCountry J GROUP BY BillingCountry",
    ),
    "Z14": (SUM, "D J WHERE i.BillingCountry LIKE 'A!%' ESCAPE '!'"),
    "Z26": (SUM, "SELECT MAX(SUM(DISTINCT i.Total)) AS value J"),
    "P4b": (SUM, "SELECT SUM(DISTINCT i.Total) AS value, COUNT_BIG(*) AS n J"),
    "P4b group_concat": (
        SUM,
        "SELECT SUM(DISTINCT i.Total) AS value, GROUP_CONCAT(i.BillingCountry) AS n J",
    ),
    "P4b concat": (SUM, "SELECT SUM(DISTINCT i.Total) || 'x' AS value J"),
    "P4c": (SUM, "SELECT SUM(DISTINCT i.Total) AS value, MY_FN(DISTINCT 1) AS n J"),
    "P4c unit": (
        SUM,
        "SELECT SUM(DISTINCT i.Total) AS value, DATE_TRUNC(MONTH, CURRENT_DATE) AS n J",
    ),
    **{
        f"an item: {item}": (SUM, f"SELECT SUM(DISTINCT i.Total) AS value, {item} J")
        for item in [
            *("SUM(DISTINCT i.Total) || 'x'", "MAX(i.Total * 1)", "COUNT()", '"day"'),
            *("COUNT(*) FILTER (WHERE TRUE)", "(MAX(i.Total) || 'x')", "f(COUNT(*)) || 'x'"),
            *("SUM(DISTINCT i.Total)::VARCHAR(MAX)", "MAX(SUM(DISTINCT i.Total)::int)"),
            *("SUM(DISTINCT i.Total)::LONG VARCHAR", "SUM(DISTINCT i.Total) / 1e2."),
            *("SUM(DISTINCT i.Total) + (SELECT (1))", "(SELECT ('a'))"),
        ]
    },
    "TOP before a parenthesis": (
        SUM,
        "SELECT TOP (1) i.BillingCountry, SUM(DISTINCT i.Total) AS value J GROUP BY "
        "i.BillingCountry",
    ),
    "TOP before a name": (
        SUM,
        "SELECT TOP (1) BillingCountry, SUM(DISTINCT i.Total) AS value J GROUP BY BillingCountry",
    ),
    "TOP before a sign": (SUM, "SELECT TOP (1) -SUM(DISTINCT i.Total) AS value J"),
    **{
        f"{name}: {value}": (SUM, f"D J WHERE i.{column} {value}")
        for name, column, values in [
            (
                "X5",
                "InvoiceDate",
                [
                    *(">= EXTRACT(YEAR FROM CURRENT_DATE)", ">= CONVERT(date, '2024-01-01')"),
                    ">= CASE WHEN 1 = 1 THEN '2024-01-01' ELSE '2025-01-01' END",
                    ">= DATE_TRUNC(MONTH, CURRENT_DATE)",
                    ">= TRY_CAST('2024-01-01' AS DATE)",
                    ">= CURRENT_DATE - INTERVAL '1' DAY TO SECOND",
                    ">= CURRENT_DATE AT TIME ZONE 'UTC'",
                ],
            ),
            ("X6", "BillingCountry", ["= CURRENT_USER", '> "day"']),
            (
                "X6",
                "InvoiceId",
                ["> 0x1F", "> (1 > 0)", "> MY_FN(DISTINCT 1)", "> COUNT(*)", "> 1 & 3"],
            ),
            ("Z13", "InvoiceDate", [">= TIMESTAMPTZ '2024-01-01'"]),
            ("Z20", "InvoiceId", ["> COUNT(1)", "> :1"]),
        ]
        for value in values
    },
    **{f"no value: {value}": (SUM, f"D J WHERE i.InvoiceDate >= {value}") for value in NO_VALUE},
    **{
        f"no term: {term}": (SUM, f"D J WHERE i.InvoiceId {term}")
        for term in [
            *("IN (1, (SELECT (2)))", "BETWEEN (SELECT (1)) AND 5", "LIKE (SELECT ('A%'))"),
            *("BETWEEN SYMMETRIC (2) AND 1", "> COALESCE((SELECT (1)), 0)", "> ABS(SELECT (1))"),
        ]
    },
    "two semis": (SUM, "D J;;"),
    "wrapped": (SUM, "(D J)"),
}


@pytest.fixture(scope="module")
def models(tmp_path_factory: pytest.TempPathFactory) -> Callable[[tuple[str, str]], Model]:
    root, _ = chinook(tmp_path_factory.mktemp("models"))
    layer = root / "semantic" / LAYER / "layer.yaml"
    body = layer.read_text(encoding="utf-8")
    known: dict[tuple[str, str], Model] = {}

    def model(measure: tuple[str, str]) -> Model:
        if measure not in known:
            own = f"expression: {measure[0]}\n  aggregation: {measure[1]}"
            text = body.replace("expression: invoice.Total\n  aggregation: sum", own)
            layer.write_text(text, encoding="utf-8")
            known[measure] = load_model(root)
        return known[measure]

    return model


def _repeats(model: Model, text: str) -> tuple[str, ...]:
    return tracing.trace(_written(text), model.layers[LAYER], model).repeated


@pytest.mark.parametrize("name", PLAIN_FORM)
def test_a_statement_of_plain_form_is_judged(
    models: Callable[[tuple[str, str]], Model], name: str
) -> None:
    measure, text = PLAIN_FORM[name]
    assert _repeats(models(measure), text) == FLAG


@pytest.mark.parametrize("name", HOLDS_A_KEY)
def test_a_statement_that_a_later_step_leaves_keeps_its_result(
    models: Callable[[tuple[str, str]], Model], name: str
) -> None:
    measure, text = HOLDS_A_KEY[name]
    assert _repeats(models(measure), text) == ()


@pytest.mark.parametrize("name", A_PART_NOT_LISTED)
def test_a_statement_with_a_part_not_on_the_list_keeps_its_result(
    models: Callable[[tuple[str, str]], Model], name: str
) -> None:
    measure, text = A_PART_NOT_LISTED[name]
    assert _repeats(models(measure), text) == ()


@pytest.mark.parametrize("name", [*OVER_DISTINCT, *OUTER_JOINED, *PASSED_ON])
def test_a_text_that_can_only_repeat_rows_is_flagged(copy: Path, name: str) -> None:
    measure, text = {**OVER_DISTINCT, **OUTER_JOINED, **PASSED_ON}[name]
    assert _repeats_of(copy, measure, text) == FLAG


@pytest.mark.parametrize(
    "name", [*RIGHT_OVER_DISTINCT, *NOT_JUDGED, *NOT_LISTED, *NOT_ONLY_REPEATED]
)
def test_every_other_text_keeps_its_result(copy: Path, name: str) -> None:
    """Right, or a limit the record names: neither rule flags it, as before."""
    measure, text = {
        **RIGHT_OVER_DISTINCT,
        **NOT_JUDGED,
        **NOT_LISTED,
        **NOT_ONLY_REPEATED,
    }[name]
    assert _repeats_of(copy, measure, text) == ()


@pytest.mark.parametrize("name", A_PLAIN_SUM)
def test_a_plain_sum_written_flat_keeps_its_result(copy: Path, name: str) -> None:
    found, text = A_PLAIN_SUM[name]
    assert _repeats_of(copy, SUM, text) == found


def test_a_long_list_or_sum_that_may_hold_a_key_is_read_in_bounded_work(copy: Path) -> None:
    model = load_model(copy)
    calls = ", ".join(f"TO_DATE('d{n}', 'Y')" for n in range(3000))
    for held in (f"IN ({calls})", "BETWEEN 1 AND 1" + " + 1" * 3000, "= 1" + " + 1" * 3000):
        text = f"{D} {J} WHERE i.InvoiceId {held}"
        started = time.monotonic()
        assert tracing.trace(text, model.layers[LAYER], model).repeated == (
            () if held[0] == "=" else FLAG
        )
        assert time.monotonic() - started < 20


def test_a_long_chain_of_queries_is_read_in_bounded_work(copy: Path) -> None:
    """A column named twice at each of thirty levels would double thirty times."""
    chain = [f"x0 AS (SELECT i.Total AS b, l.UnitPrice AS f {J})"]
    chain += [f"x{n} AS (SELECT b, f + f AS f FROM x{n - 1})" for n in range(1, 30)]
    text = f"WITH {', '.join(chain)} SELECT SUM(b) FROM x29"
    assert _repeats_of(copy, SUM, text) == FLAG
    assert _repeats_of(copy, SUM, f"{text} WHERE f > 0") == ()


def test_a_key_of_two_columns(tmp_path: Path) -> None:
    """The line number is a field of the key of a line, so line 1 keeps one row of an invoice."""
    root, _ = chinook(tmp_path)
    path = root / "physical" / "entities" / "invoice_line.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.count("  - InvoiceLineId\n") == 1
    path.write_text(
        text.replace("  - InvoiceLineId\n", "  - InvoiceId\n  - TrackId\n"), encoding="utf-8"
    )
    columns = "i.Total AS b, l.TrackId AS n"
    assert _repeats_of(root, SUM, _cte(J, columns=columns)) == FLAG
    assert _repeats_of(root, SUM, _cte(J, "SUM(CASE WHEN n = 1 THEN b END)", columns)) == ()
    assert _repeats_of(root, SUM, _of("id, track, SUM(b)", "GROUP BY id, track")) == ()
    assert _repeats_of(root, SUM, _of("track, SUM(b)", "WHERE id = 1 GROUP BY track")) == ()
    assert _repeats_of(root, SUM, _of("price, SUM(b)", "GROUP BY price")) == FLAG
    assert _repeats_of(root, SUM, f"{D} {J} WHERE l.TrackId = 1") == FLAG
    assert _repeats_of(root, SUM, f"{D} {J} WHERE l.TrackId = 1 AND l.InvoiceId = 1") == ()


def _change(root: Path, entity: str, change: Callable[[dict[str, Any]], None]) -> None:
    path = root / "physical" / "entities" / f"{entity}.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(doc)
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def _second(root: Path, field: str, on: str, cardinality: str) -> None:
    """A second relationship from the invoice to its lines, which no layer reads."""
    owner = "invoice" if field == "FirstLineId" else "invoice_line"
    new = {"name": field, "type": "INTEGER", "nullable": True, "meaning": "Names one line."}
    _change(root, owner, lambda doc: doc["fields"].append(new))
    join = {"key": "one-line", "to": "invoice_line", "join": on, "meaning": "One line."}
    join |= {"mechanism": "declared_fk", "cardinality": cardinality}
    join |= {"evidence": ["ev-invoice-to-customer"]}
    _change(root, "invoice", lambda doc: doc["relationships"].append(join))


@pytest.mark.parametrize(
    "field, on, more",
    [
        (
            "FirstLineId",
            "invoice.FirstLineId = invoice_line.InvoiceLineId",
            "l.InvoiceLineId = i.FirstLineId",
        ),
        (
            "IsLead",
            "invoice.InvoiceId = invoice_line.InvoiceId AND invoice_line.IsLead = 1",
            "l.IsLead = 1",
        ),
    ],
)
def test_a_second_relationship_may_keep_one_line(
    tmp_path: Path, field: str, on: str, more: str
) -> None:
    root, _ = chinook(tmp_path)
    _second(root, field, on, "many_to_one" if field == "FirstLineId" else "one_to_one")
    assert _repeats_of(root, SUM, _cte(J)) == FLAG
    assert _repeats_of(root, SUM, _cte(f"{J} AND {more}")) == ()
    assert _repeats_of(root, SUM, _cte(f"{J} WHERE {more}")) == ()


def test_a_join_of_unknown_cardinality_that_reaches_a_key(tmp_path: Path) -> None:
    """A key of the lines by invoice keeps one line of each, whatever the model says of the
    join. Without it the join may repeat, as in the flat text."""
    root, _ = chinook(tmp_path)

    def unknown(doc: dict[str, Any]) -> None:
        (join,) = (r for r in doc["relationships"] if r["key"] == "to-invoice")
        join["cardinality"] = "unknown"

    _change(root, "invoice_line", unknown)
    assert _repeats_of(root, SUM, _cte(J)) == FLAG
    _change(root, "invoice_line", lambda doc: doc["keys"].update(unique=[["InvoiceId"]]))
    assert _repeats_of(root, SUM, _cte(J)) == ()
    assert _repeats_of(root, SUM, _flat(J)) == FLAG


def test_a_key_that_keeps_one_line_of_each_invoice(tmp_path: Path) -> None:
    """The join is written many_to_one, and the key of the lines is the stronger word."""
    root, _ = chinook(tmp_path)
    _change(root, "invoice_line", lambda doc: doc["keys"].update(unique=[["InvoiceId"]]))
    assert _repeats_of(root, SUM, _cte(J)) == ()
    assert _repeats_of(root, SUM, _flat(J)) == FLAG


def test_the_current_row_rule_keeps_one_version(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    versions = {"versions": "per_change", "version_of": ["InvoiceId"]}
    versions |= {"current_row_rule": "Quantity = 1"}
    text = _cte(f"{J} WHERE l.Quantity = 1")
    assert _repeats_of(root, SUM, text) == FLAG
    _change(root, "invoice_line", lambda doc: doc["keys"].update(versions))
    assert _repeats_of(root, SUM, text) == ()
    assert _repeats_of(root, SUM, _cte(J)) == FLAG


@pytest.mark.parametrize(
    ("rule", "test"),
    [
        ("meta.is_current = 1", "l.meta.is_current = 1"),
        ("invoice_line.meta.is_current = 1", "l.meta.is_current = 1"),
        ("`Quantity` = 1", "l.Quantity = 1"),
        ("the row with Quantity = 1", "l.Quantity = 1"),
        ("latest Quantity", "l.Quantity = 1"),
        ("latest version", "l.Quantity = 1"),
        ("is_current()", "l.Quantity = 1"),
        ("call it current when Quantity = 1", "l.Quantity = 1"),
    ],
)
def test_a_current_row_rule_by_a_nested_field_or_in_other_words(
    tmp_path: Path, rule: str, test: str
) -> None:
    root, _ = chinook(tmp_path)

    def change(doc: dict[str, Any]) -> None:
        _nested(doc, "is_current")
        doc["keys"].update(versions="per_change", version_of=["InvoiceId"], current_row_rule=rule)

    _change(root, "invoice_line", change)
    for text in (
        _cte(f"{J} WHERE {test}"),
        _cte(f"{J} AND {test}"),
        _cte(J, "SUM(b)", f"i.Total AS b, {test} AS now") + " WHERE now",
    ):
        assert _repeats_of(root, SUM, text) == (), text
    assert _repeats_of(root, SUM, _cte(J)) == FLAG


def _nested(doc: dict[str, Any], name: str) -> None:
    for more in ({"name": "meta", "type": "RECORD"}, {"name": name, "path": f"meta.{name}"}):
        doc["fields"].append({"type": "INTEGER", "nullable": True, "meaning": "x", **more})


def test_a_key_with_stated_duplicates_holds_no_row(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    text = f"{D} {J} WHERE l.InvoiceLineId = 1"
    assert _repeats_of(root, SUM, text) == ()
    known = {"duplicate_keys": 2, "reason": "Two lines were loaded twice."}
    _change(root, "invoice_line", lambda doc: doc["keys"].update(expected=known))
    assert _repeats_of(root, SUM, text) == FLAG
    _change(root, "invoice_line", lambda doc: doc["keys"].update(unique=[["InvoiceLineId"]]))
    assert _repeats_of(root, SUM, text) == ()


def test_a_key_held_in_part_by_the_group_and_in_part_by_a_term(tmp_path: Path) -> None:
    """Neither the group nor the terms hold the whole key of the grain."""
    root, _ = chinook(tmp_path)
    layer = root / "semantic" / LAYER / "layer.yaml"
    grain = "grain: {entity: invoice, fields: [InvoiceId]}\n  time: {field: invoice.InvoiceDate"
    body = layer.read_text(encoding="utf-8")
    two = body[body.index(MEASURE[:20]) :].replace("[InvoiceId]", "[CustomerId, InvoiceDate]")
    assert grain in body
    layer.write_text(body[: body.index(MEASURE[:20])] + two, encoding="utf-8")
    both = "i.CustomerId, i.InvoiceDate"
    held = "i.CustomerId = 1"
    assert _repeats_of(root, SUM, f"{D} {J} GROUP BY {both}") == ()
    assert _repeats_of(root, SUM, f"{D} {J} GROUP BY i.CustomerId") == FLAG
    assert _repeats_of(root, SUM, f"{D} {J} WHERE {held} GROUP BY i.InvoiceDate") == FLAG


def test_a_table_with_no_name_is_read(copy: Path) -> None:
    model = load_model(copy)
    text = "SELECT * FROM ROWS FROM (generate_series(1, 3))"
    assert tracing.trace(text, model.layers[LAYER], model).repeated == ()


def test_a_query_too_deep_to_read_keeps_its_result(copy: Path) -> None:
    long = " AND ".join(["i.Total > 0"] * 600)
    text = _cte(f"{J} WHERE {long}") + " WHERE " + " AND ".join(["b > 0"] * 600)
    assert _repeats_of(copy, SUM, text) == ()


def test_a_current_row_rule_too_deep_to_read(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    rule = "(" * 400 + "Quantity = 1" + ")" * 400
    keys = {"versions": "per_change", "version_of": ["InvoiceId"], "current_row_rule": rule}
    _change(root, "invoice_line", lambda doc: doc["keys"].update(keys))
    assert _repeats_of(root, SUM, _cte(f"{J} WHERE l.Quantity = 1")) == ()


def test_a_key_that_is_a_nested_field(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)

    def change(doc: dict[str, Any]) -> None:
        _nested(doc, "k")
        doc["keys"].update(unique=[["meta.k"]])

    _change(root, "invoice_line", change)
    assert _repeats_of(root, SUM, f"{D} {J} WHERE l.meta.k = 1") == ()
    assert _repeats_of(root, SUM, _cte(f"{J} WHERE l.meta.k = 1")) == ()
    assert _repeats_of(root, SUM, _cte(f"{J} WHERE l.UnitPrice = 1")) == FLAG


def test_a_table_with_no_key_keeps_no_row_by_it(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    _change(root, "invoice_line", lambda doc: doc["keys"].update(primary=[]))
    for text in (_cte(J), _cte(f"{J} WHERE l.UnitPrice > 0"), _flat(J), f"{D} {J}"):
        assert _repeats_of(root, SUM, text) == FLAG


def test_the_current_row_rule_of_the_grain_excuses_nothing(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    versions = {"versions": "per_change", "version_of": ["CustomerId"]}
    versions |= {"current_row_rule": "BillingCountry = 'A'"}
    _change(root, "invoice", lambda doc: doc["keys"].update(versions))
    text = f"{J} WHERE i.BillingCountry = 'A'"
    assert _repeats_of(root, SUM, _cte(text)) == FLAG
    assert _repeats_of(root, AVG, _cte(text, "AVG(b)")) == FLAG


def test_a_sum_of_the_lines_adds_each_line_once(tmp_path: Path) -> None:
    """A formula at the grain of the invoice may hold a sum of lines: the average of a bill."""
    root, _ = chinook(tmp_path)
    bill = ("SUM(invoice_line.UnitPrice) / COUNT(DISTINCT invoice.InvoiceId)", "none")
    assert _repeats_of(root, bill, _of("SUM(price) / COUNT(DISTINCT id)")) == ()


def test_a_measure_of_the_line_with_the_same_sum_keeps_its_reference(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    layer = root / "semantic" / LAYER / "layer.yaml"
    other = MEASURE.replace("invoice_total", "billed_by_line")
    other = other.replace("entity: invoice,", "entity: invoice_line,")
    other = other.replace("fields: [InvoiceId]", "fields: [InvoiceLineId]")
    layer.write_text(layer.read_text(encoding="utf-8") + other, encoding="utf-8")
    model = load_model(root)
    assert tracing.trace(_cte(J), model.layers[LAYER], model).repeated == ()
    assert tracing.trace(_flat(J), model.layers[LAYER], model).repeated == FLAG


@pytest.mark.parametrize("order", ["", " ORDER BY invoice.Total", " ORDER BY invoice.Total DESC"])
@pytest.mark.parametrize("name", ["SUM", "AVG", "TOTAL"])
def test_a_formula_with_the_same_distinct_sum_keeps_its_reference(
    copy: Path, name: str, order: str
) -> None:
    """The text does not say which of the two measures it answers, whatever order either names."""
    layer = copy / "semantic" / LAYER / "layer.yaml"
    body = layer.read_text(encoding="utf-8")
    first = body.replace("aggregation: sum", "aggregation: avg") if name == "AVG" else body
    other = MEASURE.replace("invoice_total", "distinct_totals").replace("sum", "none")
    formula = f"{name}(DISTINCT invoice.Total{order})\n"
    layer.write_text(first + other.replace("invoice.Total\n", formula), encoding="utf-8")
    model = load_model(copy)
    layer.write_text(body, encoding="utf-8")
    texts = {f"{name}(DISTINCT i.Total)": False, f"{name}(i.Total)": True}
    if name != "AVG":  # SUM and TOTAL are one aggregate
        texts |= {"SUM(DISTINCT i.Total)": False, "TOTAL(DISTINCT i.Total)": False}
    if name != "TOTAL":  # D-029 reads that one with an ORDER BY as a plain sum
        texts[f"{name}(DISTINCT i.Total ORDER BY i.Total)"] = False
    for aggregate, flagged in texts.items():
        text = f"SELECT {aggregate} AS value {J}"
        found = tracing.trace(text, model.layers[LAYER], model).repeated
        assert (FLAG[0] in found) == flagged, aggregate


def _from_the_script(tmp_path: Path, root: Path, url: str) -> harness.RunResult:
    """The run as the owner makes it: the script, its results file, and the results read."""
    script = tmp_path / "eq.sh"
    script.write_text(harness.script(root, load_model(root), LAYER, "sqlite"), encoding="utf-8")
    env = {**os.environ, "SQLITE_DB": url.removeprefix("sqlite:///")}
    done = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True, check=True
    )
    results = tmp_path / "results.jsonl"
    results.write_text(done.stdout, encoding="utf-8")
    run = {"source": "chinook-sqlite", "dialect": "sqlite", "ran_on": DAY}
    return harness.from_results(root, load_model(root), LAYER, results, **run)


EVIDENCE = "ev-invoice_line-to-invoice"
NEW_FORMS = {
    "R1": f"SELECT SUM(DISTINCT i.Total) AS value {JOINED}",
    "T1": f"WITH x AS (SELECT i.Total AS b, l.UnitPrice AS v {JOINED}) SELECT SUM(b) AS value "
    "FROM x",
}


RIGHT = (
    "SELECT i.BillingCountry AS key, SUM(i.Total) AS value FROM invoice AS i "
    "WHERE i.InvoiceDate >= '2024-01-01' AND i.InvoiceDate < '2025-01-01' GROUP BY i.BillingCountry"
)


def _with_reference(root: Path, reference: str, mode: str = "same_rows") -> None:
    """The total has this reference, and the total by country a right one. The consumer gives the
    SQL of both, so it makes the same mistake."""
    corpus = root / "semantic" / LAYER / "corpus"
    path = corpus / "32-invoice-total-by-country-2024.yaml"
    doc = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(doc | {"reference": RIGHT}), encoding="utf-8")
    path = corpus / "33-invoice-total-2024.yaml"
    doc = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(doc | {"reference": reference, "mode": mode}), encoding="utf-8")
    interface = root / "consumers" / "filter-sql" / "compile.py"
    same = (
        "\n\n_right = compile\n\n\ndef compile(request, layer):\n"
        "    if request.get('measure') == 'invoice_total':\n"
        f"        return {RIGHT!r} if 'by' in request else {reference!r}\n"
        "    return _right(request, layer)\n"
    )
    interface.write_text(interface.read_text(encoding="utf-8") + same, encoding="utf-8")


@pytest.mark.parametrize("mode", ["same_rows", "same_count", "same_predicate"])
@pytest.mark.parametrize("reference", NEW_FORMS.values(), ids=NEW_FORMS.keys())
def test_each_new_form_is_an_error_of_its_item(tmp_path: Path, reference: str, mode: str) -> None:
    root, url = chinook(tmp_path)
    _with_reference(root, reference, mode)
    assert _wrong(_run(root, url)) == {"invoice-total-2024": (mode, "error", REPEATS)}


@pytest.mark.skipif(shutil.which("sqlite3") is None, reason="sqlite3 CLI not installed")
@pytest.mark.parametrize("reference", NEW_FORMS.values(), ids=NEW_FORMS.keys())
def test_each_new_form_is_an_error_of_a_results_file(tmp_path: Path, reference: str) -> None:
    root, url = chinook(tmp_path)
    _with_reference(root, reference)
    owner = _from_the_script(tmp_path, root, url)
    assert _wrong(owner) == {"invoice-total-2024": ("same_rows", "error", REPEATS)}


@pytest.mark.parametrize("answered", [True, False], ids=["answered", "not answered"])
@pytest.mark.parametrize("reference", NEW_FORMS.values(), ids=NEW_FORMS.keys())
def test_a_proof_on_a_new_form_fails_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reference: str, answered: bool
) -> None:
    """Without the check the item passes. Where the layer answers the join by a hazard (D-060)
    the code stands alone. The item is the only one that sums the measure."""
    root, url = chinook(tmp_path)
    _with_reference(root, reference)
    (root / "semantic" / LAYER / "corpus" / "32-invoice-total-by-country-2024.yaml").unlink()
    hazard = {
        **{"kind": "hazard", "id": "H-0001", "title": "Invoice lines", "status": "active"},
        **{"description": "An invoice has several lines.", "evidence": [EVIDENCE]},
        "applies_to": ["invoice_line.to-invoice"],
    }
    folder = root / "registers" / "hazards"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "H-0001.yaml").write_text(yaml.safe_dump(hazard), encoding="utf-8")
    layer = root / "semantic" / LAYER / "layer.yaml"
    text = layer.read_text(encoding="utf-8")
    text += "  hazards: [H-0001]\n" if answered else ""
    text += "hazards: [H-0001]\n"
    if reference == NEW_FORMS["R1"]:  # no item uses the measure by a plain sum (D-023)
        text += "untested:\n- {kind: measure, id: invoice_total, reason: Its item is wrong.}\n"
    layer.write_text(text, encoding="utf-8")
    with monkeypatch.context() as patched:
        patched.setattr(harness, "_repeats", lambda item, traced: None)
        result = _run(root, url)
        assert result.proven()
        harness.write(root, result)
    assert harness.accept(root, LAYER)
    assert _codes(root) == [
        ("layers", "repeated_reference"),
        *([] if answered else [("layers", "unanswered_repeat")]),
    ]
    assert migrate.report(root).repeated == (LAYER,)
