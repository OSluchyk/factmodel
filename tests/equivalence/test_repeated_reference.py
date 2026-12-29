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
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from factmodel import migrate
from factmodel.cli import app
from factmodel.equivalence import harness
from factmodel.equivalence import trace as tracing
from factmodel.export import dbt, ossie
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model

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
    owner = _from_the_script(tmp_path, root, url)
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


# --- a sum over DISTINCT values, and a join inside a query that passes columns on (D-079) --------

FLAG = ("invoice_total over invoice_line.to-invoice",)
SUM, AVG = ("invoice.Total", "sum"), ("invoice.Total", "avg")
A_TOTAL = ("TOTAL(invoice.Total)", "none")
A_RATIO = ("SUM(invoice.Total) / COUNT(DISTINCT invoice.CustomerId)", "none")
OF_DISTINCT = ("SUM(DISTINCT invoice.Total)", "none")
FIRST_LINE = (
    "NOT EXISTS (SELECT 1 FROM invoice_line AS m WHERE m.InvoiceId = l.InvoiceId "
    "AND m.InvoiceLineId < l.InvoiceLineId)"
)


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


J = ON_LINES
OVER_DISTINCT = {
    "R1 a sum": (SUM, f"SELECT SUM(DISTINCT i.Total) AS value {J}"),
    "R2 an average": (AVG, f"SELECT AVG(DISTINCT i.Total) AS value {J}"),
    "R3 TOTAL": (A_TOTAL, f"SELECT TOTAL(DISTINCT i.Total) AS value {J}"),
    "R4 in a formula": (
        A_RATIO,
        f"SELECT SUM(DISTINCT i.Total) / COUNT(DISTINCT i.CustomerId) AS value {J}",
    ),
    "R5 by country": (
        SUM,
        f"SELECT i.BillingCountry AS key, SUM(DISTINCT i.Total) AS value {J} "
        "GROUP BY i.BillingCountry",
    ),
    "G3 no DISTINCT, by the key": (
        SUM,
        f"SELECT i.InvoiceId AS key, SUM(i.Total) AS value {J} GROUP BY i.InvoiceId",
    ),
    "a LEFT JOIN, by the column it may leave empty": (
        SUM,
        "SELECT l.InvoiceId AS key, SUM(DISTINCT i.Total) AS value FROM invoice AS i LEFT JOIN "
        "invoice_line AS l ON l.InvoiceId = i.InvoiceId GROUP BY l.InvoiceId",
    ),
    "by a column that is no key": (
        SUM,
        f"SELECT i.CustomerId AS key, SUM(DISTINCT i.Total) AS value {J} GROUP BY i.CustomerId",
    ),
    "a ROLLUP of the key adds a total": (
        SUM,
        f"SELECT i.InvoiceId AS key, SUM(DISTINCT i.Total) AS value {J} "
        "GROUP BY ROLLUP (i.InvoiceId)",
    ),
    "one of several invoices": (
        SUM,
        f"SELECT SUM(DISTINCT i.Total) AS value {J} WHERE i.InvoiceId = ANY(ARRAY[1, 2])",
    ),
    "a window over the key, summed again": (
        SUM,
        "SELECT SUM(v) AS value FROM (SELECT SUM(DISTINCT i.Total) OVER (PARTITION BY i.InvoiceId) "
        f"AS v {J}) AS q",
    ),
    "one invoice by track, summed again": (
        SUM,
        f"SELECT SUM(v) AS value FROM (SELECT SUM(DISTINCT i.Total) AS v {J} WHERE i.InvoiceId = 1 "
        "GROUP BY l.TrackId) AS q",
    ),
    "behind a CTE": (
        SUM,
        f"WITH x AS (SELECT i.Total AS b {J}) SELECT SUM(DISTINCT b) AS value FROM x",
    ),
}


@pytest.mark.parametrize(("measure", "text"), OVER_DISTINCT.values(), ids=OVER_DISTINCT.keys())
def test_a_sum_over_distinct_values_is_no_way_out(
    copy: Path, measure: tuple[str, str], text: str
) -> None:
    """Two invoices of one amount count once in it."""
    assert _repeats_of(copy, measure, text) == FLAG


ONE_INVOICE = {
    "G1 by the key": f"SELECT i.InvoiceId AS key, SUM(DISTINCT i.Total) AS value {J} "
    "GROUP BY i.InvoiceId",
    "G2 by the column the join holds equal": "SELECT l.InvoiceId AS key, SUM(DISTINCT i.Total) AS "
    f"value {J} GROUP BY l.InvoiceId",
    "G4 summed again": "SELECT SUM(v) AS value FROM (SELECT SUM(DISTINCT i.Total) AS v "
    f"{J} GROUP BY i.InvoiceId) AS x",
    "the condition in WHERE": "SELECT l.InvoiceId AS key, SUM(DISTINCT i.Total) AS value FROM "
    "invoice AS i, invoice_line AS l WHERE l.InvoiceId = i.InvoiceId GROUP BY l.InvoiceId",
    "by position": f"SELECT i.InvoiceId AS key, SUM(DISTINCT i.Total) AS value {J} GROUP BY 1",
    "by its alias": f"SELECT i.InvoiceId AS k, SUM(DISTINCT i.Total) AS value {J} GROUP BY k",
    "GROUP BY ALL": f"SELECT i.InvoiceId AS key, SUM(DISTINCT i.Total) AS value {J} GROUP BY ALL",
    "in parentheses": f"SELECT i.InvoiceId AS key, SUM(DISTINCT i.Total) AS value {J} "
    "GROUP BY (i.InvoiceId, i.BillingCountry)",
    "one invoice, summed again": f"SELECT SUM(v) AS value FROM (SELECT SUM(DISTINCT i.Total) AS v "
    f"{J} WHERE i.InvoiceId = 1) AS q",
    "USING": "SELECT InvoiceId AS key, SUM(DISTINCT i.Total) AS value FROM invoice AS i JOIN "
    "invoice_line AS l USING (InvoiceId) GROUP BY InvoiceId",
    "lines that keep their invoice": "SELECT l.InvoiceId AS key, SUM(DISTINCT i.Total) AS value "
    "FROM invoice_line AS l LEFT JOIN invoice AS i ON i.InvoiceId = l.InvoiceId "
    "GROUP BY l.InvoiceId",
    "by the key and another column": "SELECT i.InvoiceId AS key, SUM(DISTINCT i.Total) AS value "
    f"{J} GROUP BY i.BillingCountry, i.InvoiceId",
    "one invoice": f"SELECT SUM(DISTINCT i.Total) AS value {J} WHERE i.InvoiceId = 1",
    "the invoice of the outer query": f"SELECT o.InvoiceId AS key, (SELECT SUM(DISTINCT i.Total) "
    f"{J} WHERE i.InvoiceId = o.InvoiceId) AS value FROM invoice AS o",
    "behind a CTE": f"WITH x AS (SELECT i.InvoiceId AS id, i.Total AS b {J}) "
    "SELECT id AS key, SUM(DISTINCT b) AS value FROM x GROUP BY id",
    "a CTE that passes the column of the line": "WITH x AS (SELECT l.InvoiceId AS id, i.Total AS b "
    f"{J}) SELECT id AS key, SUM(DISTINCT b) AS value FROM x GROUP BY id",
    "a window over the key": "SELECT SUM(DISTINCT i.Total) OVER (PARTITION BY i.InvoiceId) AS "
    f"value {J}",
}


@pytest.mark.parametrize("text", ONE_INVOICE.values(), ids=ONE_INVOICE.keys())
def test_a_sum_over_the_distinct_values_of_one_row_of_the_grain_is_right(
    copy: Path, text: str
) -> None:
    assert _repeats_of(copy, SUM, text) == ()


PASSED_ON = {
    "T1": f"WITH x AS (SELECT i.Total AS b, l.UnitPrice AS v {J}) SELECT SUM(b) AS value FROM x",
    "T2": f"WITH x AS (SELECT i.Total AS b {J}) SELECT SUM(b) AS value FROM x",
    "T3": f"SELECT SUM(x.b) AS value FROM (SELECT i.Total AS b, l.UnitPrice AS v {J}) AS x",
    "T4": f"WITH x AS (SELECT * {J}) SELECT SUM(Total) AS value FROM x",
    "T5": f"WITH x AS (SELECT i.Total AS b {J} WHERE l.UnitPrice > 0) SELECT SUM(b) AS value "
    "FROM x",
    "T6": f"WITH x AS (SELECT i.Total AS b {J}), y AS (SELECT b FROM x) SELECT SUM(b) AS value "
    "FROM y",
    "a computed column": f"WITH x AS (SELECT COALESCE(i.Total, 0) AS b {J}) "
    "SELECT SUM(b) AS value FROM x",
    "an ORDER BY": f"WITH x AS (SELECT i.Total AS b {J} ORDER BY i.Total) "
    "SELECT SUM(b) AS value FROM x",
    "a function the reader does not know": "WITH x AS (SELECT STRFTIME('%Y', i.InvoiceDate) AS y, "
    f"i.Total AS b {J}) SELECT y AS key, SUM(b) AS value FROM x GROUP BY y",
    "joined to the customer after": f"WITH x AS (SELECT i.Total AS b, i.CustomerId AS c {J}) "
    "SELECT SUM(x.b) AS value FROM customer AS c JOIN x ON x.c = c.CustomerId",
    "the lines and their tracks joined first": "SELECT SUM(i.Total) AS value FROM invoice AS i "
    "JOIN (SELECT l.InvoiceId AS id FROM invoice_line AS l JOIN track AS t ON "
    "t.TrackId = l.TrackId) AS q ON q.id = i.InvoiceId",
    "the join condition outside": "SELECT SUM(x.b) AS value FROM (SELECT i.Total AS b, i.InvoiceId "
    "AS a, l.InvoiceId AS c FROM invoice AS i CROSS JOIN invoice_line AS l) AS x WHERE x.a = x.c",
    "the empty side, by a column that may hold no value": "WITH x AS (SELECT i.Total AS b FROM "
    "invoice AS i LEFT JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId WHERE l.Quantity IS "
    "NULL) SELECT SUM(b) AS value FROM x",
    "NOT EXISTS, right and flagged as the flat form": f"WITH x AS (SELECT i.Total AS b {J} "
    f"WHERE {FIRST_LINE}) SELECT SUM(b) AS value FROM x",
    "one CTE read as itself": "WITH x AS (SELECT i.InvoiceId AS id, i.Total AS b FROM invoice AS "
    "i) SELECT SUM(x.b) AS value FROM x JOIN invoice_line AS l ON l.InvoiceId = x.id",
    "a query beside it names the invoice again": f"SELECT SUM(i.Total) AS value {J} JOIN (SELECT "
    "c.CustomerId AS id FROM customer AS c JOIN invoice AS o ON o.CustomerId = c.CustomerId) AS q "
    "ON q.id = i.CustomerId",
}


@pytest.mark.parametrize("text", PASSED_ON.values(), ids=PASSED_ON.keys())
def test_a_join_behind_a_query_that_passes_columns_on_is_read(copy: Path, text: str) -> None:
    assert _repeats_of(copy, SUM, text) == FLAG


ONE_LINE = "l.InvoiceLineId IN (SELECT MIN(InvoiceLineId) FROM invoice_line GROUP BY InvoiceId)"
NO_LINE = "FROM invoice AS i LEFT JOIN invoice_line AS l ON l.InvoiceId = i.InvoiceId"
NOT_FLAGGED = {
    "distinct lines": "SELECT SUM(i.Total) AS value FROM invoice AS i JOIN (SELECT DISTINCT "
    "InvoiceId FROM invoice_line) AS q ON q.InvoiceId = i.InvoiceId",
    "grouped lines": "SELECT SUM(i.Total) AS value FROM invoice AS i JOIN (SELECT InvoiceId FROM "
    "invoice_line GROUP BY InvoiceId) AS q ON q.InvoiceId = i.InvoiceId",
    "a CTE of one table": "WITH x AS (SELECT * FROM invoice) SELECT SUM(x.Total) AS value FROM x",
    "distinct invoices": f"WITH x AS (SELECT DISTINCT i.InvoiceId AS id, i.Total AS b {J}) "
    "SELECT SUM(b) AS value FROM x",
    "grouped invoices": f"WITH x AS (SELECT i.InvoiceId AS id, MAX(i.Total) AS b {J} "
    "GROUP BY i.InvoiceId) SELECT SUM(b) AS value FROM x",
    "one line of each invoice, in the CTE": f"WITH x AS (SELECT i.Total AS b {J} WHERE "
    f"{ONE_LINE}) SELECT SUM(b) AS value FROM x",
    "one line of each invoice, in the outer query": "WITH x AS (SELECT i.Total AS b, "
    f"l.InvoiceLineId AS n {J}) SELECT SUM(b) AS value FROM x WHERE n IN (SELECT "
    "MIN(InvoiceLineId) FROM invoice_line GROUP BY InvoiceId)",
    "one line of each invoice, joined": "SELECT SUM(i.Total) AS value FROM invoice AS i JOIN "
    f"(SELECT l.InvoiceId FROM invoice_line AS l WHERE {ONE_LINE}) AS q ON "
    "q.InvoiceId = i.InvoiceId",
    "one row of each invoice, grouped after": "WITH x AS (SELECT i.InvoiceId AS id, i.Total AS b "
    f"{J}), y AS (SELECT id, MAX(b) AS b FROM x GROUP BY id) SELECT SUM(b) AS value FROM y",
    "invoices with no line": f"WITH x AS (SELECT i.* {NO_LINE} WHERE l.InvoiceId IS NULL) "
    "SELECT SUM(Total) AS value FROM x",
    "invoices with no line, by the key of the line": f"WITH x AS (SELECT i.Total AS b, "
    f"l.InvoiceLineId AS n {NO_LINE}) SELECT SUM(b) AS value FROM x WHERE n IS NULL",
    "invoices with no line, written flat": f"SELECT SUM(i.Total) AS value {NO_LINE} "
    "WHERE l.InvoiceId IS NULL",
    "invoices with no line of a track": "SELECT SUM(i.Total) AS value FROM invoice AS i LEFT JOIN "
    "(SELECT l.InvoiceId AS id FROM invoice_line AS l JOIN track AS t ON t.TrackId = l.TrackId) "
    "AS q ON q.id = i.InvoiceId WHERE q.id IS NULL",
    # wrong, and named as missed in docs/guarantees.md
    "missed: distinct amounts": f"WITH x AS (SELECT DISTINCT i.Total AS b {J}) "
    "SELECT SUM(b) AS value FROM x",
    "missed: a LIMIT": f"WITH x AS (SELECT i.Total AS b {J} LIMIT 1000) "
    "SELECT SUM(b) AS value FROM x",
    "missed: a UNION ALL": f"WITH x AS (SELECT i.Total AS b {J} UNION ALL SELECT 0) "
    "SELECT SUM(b) AS value FROM x",
    "missed: a window function": f"WITH x AS (SELECT i.Total AS b, ROW_NUMBER() OVER (ORDER BY "
    f"i.Total) AS n {J}) SELECT SUM(b) AS value FROM x",
}


@pytest.mark.parametrize("text", NOT_FLAGGED.values(), ids=NOT_FLAGGED.keys())
def test_a_query_that_does_more_than_pass_columns_on_is_not_followed(copy: Path, text: str) -> None:
    assert _repeats_of(copy, SUM, text) == ()


@pytest.mark.parametrize(
    ("measure", "aggregate"),
    [(A_RATIO, "COUNT(DISTINCT i.CustomerId)"), (OF_DISTINCT, "SUM(DISTINCT i.Total)")],
    ids=["a distinct count", "a measure that is a sum over DISTINCT values itself"],
)
def test_a_measure_over_distinct_values_keeps_its_reference(
    copy: Path, measure: tuple[str, str], aggregate: str
) -> None:
    assert _repeats_of(copy, measure, f"SELECT {aggregate} AS value {J}") == ()


@pytest.mark.parametrize(
    "column",
    ["b", "CASE WHEN b > 0 THEN b ELSE 0 END"],
    ids=["a column passed on", "a column named twice at each level"],
)
def test_a_long_chain_of_queries_is_read_in_bounded_work(copy: Path, column: str) -> None:
    """Forty levels: the second form would hold 2 ** 40 columns written out, so it is given up."""
    chain = [f"x0 AS (SELECT i.Total AS b {J})"]
    chain += [f"x{n} AS (SELECT {column} AS b FROM x{n - 1})" for n in range(1, 41)]
    text = f"WITH {', '.join(chain)} SELECT SUM(b) AS value FROM x40"
    assert _repeats_of(copy, SUM, text) == (FLAG if column == "b" else ())


def test_a_measure_beside_it_may_be_the_sum_over_distinct_values(copy: Path) -> None:
    """A layer that holds both sums: the text does not say which one the reference answers."""
    layer = copy / "semantic" / LAYER / "layer.yaml"
    body = layer.read_text(encoding="utf-8")
    other = MEASURE.replace("invoice_total", "distinct_total").replace(
        "expression: invoice.Total\n  aggregation: sum",
        "expression: SUM(DISTINCT invoice.Total)\n  aggregation: none",
    )
    layer.write_text(body + other, encoding="utf-8")
    model = load_model(copy)
    layer.write_text(body, encoding="utf-8")
    for aggregate, found in (("SUM(DISTINCT i.Total)", ()), ("SUM(i.Total)", FLAG)):
        text = f"SELECT {aggregate} AS value {J}"
        assert tracing.trace(text, model.layers[LAYER], model).repeated == found


# the same right and wrong sums in the other forms an analyst writes; each verdict was held against
# SQLite on two invoices of 50 and three lines
RIGHT_IN_ANOTHER_FORM = {
    "the key in parentheses, in the CTE": (
        f"WITH x AS (SELECT (i.InvoiceId) AS id,i.Total AS b {J}) SELECT SUM(v) FROM "
        "(SELECT SUM(DISTINCT b) AS v FROM x GROUP BY id)"
    ),
    "the key cast to text, in the CTE": (
        f"WITH x AS (SELECT CAST(i.InvoiceId AS TEXT) AS id,i.Total AS b {J}) SELECT "
        "SUM(v) FROM (SELECT SUM(DISTINCT b) AS v FROM x GROUP BY id)"
    ),
    "a LEFT JOIN whose empty rows WHERE takes out": (
        f"SELECT SUM(DISTINCT i.Total) {NO_LINE} WHERE l.InvoiceId IS NOT NULL GROUP BY l.InvoiceId"
    ),
    "the same, by a comparison": (
        f"SELECT SUM(DISTINCT i.Total) {NO_LINE} WHERE l.Quantity > 0 GROUP BY l.InvoiceId"
    ),
    "the same, on a column a CTE computes": (
        f"WITH x AS (SELECT i.Total b, l.InvoiceId id, l.Quantity+1 q {NO_LINE}) SELECT "
        "SUM(DISTINCT b) FROM x WHERE q > 0 GROUP BY id"
    ),
    "the same, by a later inner join": (
        f"SELECT SUM(DISTINCT i.Total) {NO_LINE} JOIN track t ON t.TrackId=l.TrackId "
        "GROUP BY l.InvoiceId"
    ),
    "IN of one value": (f"SELECT SUM(DISTINCT i.Total) {J} WHERE i.InvoiceId IN (1)"),
    "BETWEEN of one value": (f"SELECT SUM(DISTINCT i.Total) {J} WHERE i.InvoiceId BETWEEN 1 AND 1"),
    "IN of one aggregate": (
        f"SELECT SUM(DISTINCT i.Total) {J} WHERE i.InvoiceId IN (SELECT MAX(InvoiceId) "
        "FROM invoice)"
    ),
    "one invoice in FILTER": (f"SELECT SUM(DISTINCT i.Total) FILTER (WHERE i.InvoiceId=1) {J}"),
    "one invoice in CASE": (f"SELECT SUM(DISTINCT CASE WHEN i.InvoiceId=1 THEN i.Total END) {J}"),
    "COALESCE of the line and the invoice": (
        f"SELECT SUM(DISTINCT i.Total) {NO_LINE} GROUP BY COALESCE(l.InvoiceId,i.InvoiceId)"
    ),
    "a FULL JOIN with USING": (
        "SELECT SUM(DISTINCT i.Total) FROM invoice_line l FULL JOIN invoice i USING "
        "(InvoiceId) GROUP BY InvoiceId"
    ),
    "grouping sets that each hold the key": (
        f"SELECT SUM(DISTINCT i.Total) {J} GROUP BY GROUPING SETS "
        "((i.InvoiceId),(i.InvoiceId,i.BillingCountry))"
    ),
    "a named window over the key": (
        f"SELECT SUM(DISTINCT i.Total) OVER w {J} WINDOW w AS (PARTITION BY i.InvoiceId)"
    ),
    "a pair with the MIN of each group": (
        f"WITH x AS (SELECT i.Total b {J} WHERE (l.InvoiceId,l.InvoiceLineId) IN (SELECT "
        "InvoiceId,MIN(InvoiceLineId) FROM invoice_line GROUP BY InvoiceId)) SELECT "
        "SUM(b) FROM x"
    ),
    "a join to the MIN of each group": (
        f"WITH x AS (SELECT i.Total b {J} JOIN (SELECT MIN(InvoiceLineId) AS first_id "
        "FROM invoice_line GROUP BY InvoiceId) AS firsts ON "
        "firsts.first_id=l.InvoiceLineId) SELECT SUM(b) FROM x"
    ),
    "a join to the MIN of each group, by both columns": (
        "WITH m AS (SELECT InvoiceId id, MIN(InvoiceLineId) n FROM invoice_line GROUP "
        f"BY InvoiceId), x AS (SELECT i.Total b {J} JOIN m ON m.id=l.InvoiceId AND "
        "m.n=l.InvoiceLineId) SELECT SUM(b) FROM x"
    ),
    "a flag column": (
        "WITH x AS (SELECT i.Total b, CASE WHEN l.InvoiceLineId=(SELECT "
        "MIN(m.InvoiceLineId) FROM invoice_line m WHERE m.InvoiceId=i.InvoiceId) THEN 1 "
        f"ELSE 0 END f {J}) SELECT SUM(b) FROM x WHERE f=1"
    ),
    "the MIN of the CTE itself": (
        f"WITH x AS (SELECT i.InvoiceId id, i.Total b, l.InvoiceLineId n {J}) SELECT "
        "SUM(b) FROM x WHERE n IN (SELECT MIN(n) FROM x GROUP BY id)"
    ),
    "the MIN of the CTE itself, correlated": (
        f"WITH x AS (SELECT i.InvoiceId id, i.Total b, l.InvoiceLineId n {J}) SELECT "
        "SUM(b) FROM x WHERE n = (SELECT MIN(z.n) FROM x z WHERE z.id=x.id)"
    ),
    "one line by LIMIT 1": (
        f"WITH x AS (SELECT i.Total b {J} WHERE l.InvoiceLineId=(SELECT m.InvoiceLineId "
        "FROM invoice_line m WHERE m.InvoiceId=i.InvoiceId ORDER BY m.UnitPrice LIMIT "
        "1)) SELECT SUM(b) FROM x"
    ),
    "the row a ROW_NUMBER numbers 1, joined": (
        "WITH r AS (SELECT InvoiceLineId k, ROW_NUMBER() OVER (PARTITION BY InvoiceId "
        f"ORDER BY UnitPrice) n FROM invoice_line), x AS (SELECT i.Total b {J} JOIN r ON "
        "r.k=l.InvoiceLineId WHERE r.n=1) SELECT SUM(b) FROM x"
    ),
    "the row a ROW_NUMBER numbers 1, by IN": (
        f"WITH x AS (SELECT i.Total b {J} WHERE l.InvoiceLineId IN (SELECT k FROM "
        "(SELECT InvoiceLineId k, ROW_NUMBER() OVER (PARTITION BY InvoiceId ORDER BY "
        "UnitPrice) n FROM invoice_line) WHERE n=1)) SELECT SUM(b) FROM x"
    ),
    "one line in all": (
        f"WITH x AS (SELECT i.Total b {J} WHERE l.InvoiceLineId=1) SELECT SUM(b) FROM x"
    ),
    "IN of the same value twice": (f"SELECT SUM(DISTINCT i.Total) {J} WHERE i.InvoiceId IN (1,1)"),
    "IN of a query with LIMIT 1": (
        f"SELECT SUM(DISTINCT i.Total) {J} WHERE i.InvoiceId IN (SELECT InvoiceId FROM "
        "invoice ORDER BY 1 LIMIT 1)"
    ),
    "the row a ROW_NUMBER over a named window numbers 1": (
        "WITH r AS (SELECT InvoiceLineId k, ROW_NUMBER() OVER w n FROM invoice_line "
        "WINDOW w AS (PARTITION BY InvoiceId ORDER BY InvoiceLineId)), x AS (SELECT "
        f"i.Total b {J} JOIN r ON r.k=l.InvoiceLineId WHERE r.n=1) SELECT SUM(b) FROM x"
    ),
    "a first line beside a query with one row per customer": (
        "WITH a AS (SELECT InvoiceId iid, MIN(InvoiceLineId) k FROM invoice_line GROUP BY"
        " InvoiceId), c AS (SELECT CustomerId c, COUNT(*) n FROM invoice GROUP BY "
        f"CustomerId), x AS (SELECT i.Total b {J} JOIN a ON a.k=l.InvoiceLineId JOIN c ON "
        "c.c=i.CustomerId) SELECT SUM(b) FROM x"
    ),
    "a first line beside a query that ranks the customers": (
        "WITH r AS (SELECT CustomerId c, RANK() OVER (ORDER BY BillingCountry) n, InvoiceId id "
        f"FROM invoice), x AS (SELECT i.Total b {J} LEFT JOIN r ON r.id=i.InvoiceId WHERE "
        "(l.InvoiceId,l.InvoiceLineId) IN (SELECT "
        "InvoiceId,MIN(InvoiceLineId) FROM invoice_line GROUP BY InvoiceId)) SELECT "
        "SUM(b) FROM x"
    ),
    "a first line beside another query of the first lines": (
        f"WITH x AS (SELECT i.Total b {J} LEFT JOIN (SELECT MIN(InvoiceLineId) k FROM "
        "invoice_line GROUP BY InvoiceId) f ON f.k=l.InvoiceLineId WHERE "
        "(l.InvoiceId,l.InvoiceLineId) IN (SELECT "
        "InvoiceId,MIN(InvoiceLineId) FROM invoice_line GROUP BY InvoiceId)) SELECT "
        "SUM(b) FROM x"
    ),
    "the key between two bounds of one value": (
        f"SELECT SUM(DISTINCT i.Total) {J} WHERE i.InvoiceId >= 1 AND 1 >= i.InvoiceId"
    ),
    "groups of one row by HAVING": (
        f"SELECT i.BillingCountry, SUM(DISTINCT i.Total) {J} GROUP BY i.BillingCountry "
        "HAVING COUNT(*) = 1"
    ),
}
WRONG_IN_ANOTHER_FORM = {
    "the key between two bounds of several values": (
        f"SELECT SUM(DISTINCT i.Total) {J} WHERE i.InvoiceId >= 1 AND i.InvoiceId <= 2"
    ),
    "one bound given twice": (
        f"SELECT SUM(DISTINCT i.Total) {J} WHERE i.InvoiceId >= 1 AND 1 <= i.InvoiceId"
    ),
    "groups of several rows by HAVING": (
        f"SELECT i.BillingCountry, SUM(DISTINCT i.Total) {J} GROUP BY i.BillingCountry "
        "HAVING COUNT(*) > 1"
    ),
    "a named window no function uses": (
        f"WITH x AS (SELECT i.Total b {J} WINDOW w AS (PARTITION BY i.InvoiceId)) SELECT "
        "SUM(b) FROM x"
    ),
    "MAX of two values, for one row": (
        f"WITH x AS (SELECT MAX(i.Total,0) b {J}) SELECT SUM(b) FROM x"
    ),
    "the lines of an unknown quantity, or none": (
        f"SELECT SUM(DISTINCT i.Total) {NO_LINE} WHERE l.Quantity IS NULL GROUP BY l.InvoiceId"
    ),
    "an OR that keeps the empty rows": (
        f"SELECT SUM(DISTINCT i.Total) {NO_LINE} WHERE l.InvoiceId IS NOT NULL OR "
        "i.Total>0 GROUP BY l.InvoiceId"
    ),
    "IN of two values": (f"SELECT SUM(DISTINCT i.Total) {J} WHERE i.InvoiceId IN (1,2)"),
    "NOT IN": (f"SELECT SUM(DISTINCT i.Total) {J} WHERE i.InvoiceId NOT IN (1)"),
    "BETWEEN of two values": (
        f"SELECT SUM(DISTINCT i.Total) {J} WHERE i.InvoiceId BETWEEN 1 AND 2"
    ),
    "a grouping set of all rows": (
        f"SELECT SUM(DISTINCT i.Total) {J} GROUP BY GROUPING SETS ((i.InvoiceId),())"
    ),
    "a LEFT JOIN to the MIN of each group keeps the others": (
        f"WITH x AS (SELECT i.Total b {J} LEFT JOIN (SELECT MIN(InvoiceLineId) AS k FROM "
        "invoice_line GROUP BY InvoiceId) f ON f.k=l.InvoiceLineId) SELECT SUM(b) FROM "
        "x"
    ),
    "the first line of each track": (
        f"WITH x AS (SELECT i.Total b {J} JOIN (SELECT MIN(InvoiceLineId) AS k FROM "
        "invoice_line GROUP BY TrackId) f ON f.k=l.InvoiceLineId) SELECT SUM(b) FROM x"
    ),
    "the other value of a flag column": (
        "WITH x AS (SELECT i.Total b, CASE WHEN l.InvoiceLineId=(SELECT "
        "MIN(m.InvoiceLineId) FROM invoice_line m WHERE m.InvoiceId=i.InvoiceId) THEN 1 "
        f"ELSE 0 END f {J}) SELECT SUM(b) FROM x WHERE f=0"
    ),
    "a ROW_NUMBER no condition reads": (
        "WITH r AS (SELECT InvoiceLineId k, ROW_NUMBER() OVER (PARTITION BY InvoiceId "
        f"ORDER BY UnitPrice) n FROM invoice_line), x AS (SELECT i.Total b {J} JOIN r ON "
        "r.k=l.InvoiceLineId) SELECT SUM(b) FROM x"
    ),
    "the lines of one invoice": (
        f"WITH x AS (SELECT i.Total b {J} WHERE i.InvoiceId=1) SELECT SUM(b) FROM x"
    ),
    "several invoices in FILTER": (
        f"SELECT SUM(DISTINCT i.Total) FILTER (WHERE i.InvoiceId>0) {J}"
    ),
    "a cast that may merge two keys": (
        f"WITH x AS (SELECT CAST(i.InvoiceId AS DATE) AS id,i.Total AS b {J}) SELECT "
        "SUM(DISTINCT b) FROM x GROUP BY id"
    ),
    "a first line that its own query repeats": (
        "WITH a AS (SELECT InvoiceId iid, MIN(InvoiceLineId) k FROM invoice_line GROUP BY"
        " InvoiceId), f AS (SELECT a.k, m.TrackId tr FROM a JOIN invoice_line m ON "
        f"m.InvoiceId=a.iid) SELECT SUM(i.Total) {J} JOIN f ON f.k=l.InvoiceLineId"
    ),
    "a first line beside a query that repeats the invoice": (
        "WITH a AS (SELECT InvoiceId iid, MIN(InvoiceLineId) k FROM invoice_line GROUP BY"
        " InvoiceId), m AS (SELECT DISTINCT InvoiceId x2, TrackId t2 FROM invoice_line) "
        f"SELECT SUM(i.Total) {J} JOIN a ON a.k=l.InvoiceLineId JOIN m ON m.x2=i.InvoiceId"
    ),
    "a first line beside a CROSS JOIN of two rows": (
        "WITH a AS (SELECT InvoiceId iid, MIN(InvoiceLineId) k FROM invoice_line GROUP BY"
        f" InvoiceId) SELECT SUM(i.Total) {J} JOIN a ON a.k=l.InvoiceLineId CROSS JOIN "
        "(SELECT 1 a UNION ALL SELECT 2) z"
    ),
    "one line beside a table no condition ties to it": (
        f"SELECT SUM(i.Total) {J} JOIN (SELECT TrackId g FROM track) z ON z.g>0 WHERE "
        "l.InvoiceLineId=1"
    ),
    "no line beside a table no condition ties to it": (
        f"SELECT SUM(i.Total) {NO_LINE} JOIN (SELECT TrackId g FROM track) z ON z.g>0 "
        "WHERE l.InvoiceId IS NULL"
    ),
    "NOT IN of a query that may be empty": (
        f"SELECT SUM(DISTINCT i.Total) {NO_LINE} WHERE l.InvoiceLineId NOT IN (SELECT "
        "InvoiceLineId FROM invoice_line WHERE UnitPrice>100) GROUP BY l.InvoiceId"
    ),
    "SELECT * of SELECT *": (
        f"WITH x AS (SELECT * {J}), y AS (SELECT * FROM x) SELECT SUM(Total) FROM y"
    ),
    "SELECT * of SELECT *, through three queries": (
        f"WITH x AS (SELECT i.*, l.* {J}), y AS (SELECT * FROM x), z AS (SELECT * FROM y) "
        "SELECT BillingCountry, SUM(Total) FROM z GROUP BY BillingCountry"
    ),
    "a first line beside a query that ranks the lines of its invoice": (
        "WITH r AS (SELECT InvoiceId id, RANK() OVER (ORDER BY UnitPrice) n FROM invoice_line), "
        f"x AS (SELECT i.Total b {J} LEFT JOIN r ON r.id=i.InvoiceId WHERE "
        "(l.InvoiceId,l.InvoiceLineId) IN (SELECT "
        "InvoiceId,MIN(InvoiceLineId) FROM invoice_line GROUP BY InvoiceId)) SELECT "
        "SUM(b) FROM x"
    ),
}


def _engine(text: str) -> list[tuple[object, ...]]:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        create table invoice (InvoiceId int, Total real, CustomerId int, BillingCountry text);
        create table invoice_line
          (InvoiceLineId int, InvoiceId int, TrackId int, UnitPrice real, Quantity int);
        create table track (TrackId int, Name text);
        insert into invoice values (1, 50, 1, 'A'), (2, 50, 2, 'A'), (3, 50, 2, 'A');
        insert into invoice_line values (1, 1, 1, 1, 1), (2, 1, 2, 1, 1), (3, 2, 1, 1, 1);
        insert into track values (1, 'x'), (2, 'y');
        """
    )
    return conn.execute(text).fetchall()


@pytest.mark.parametrize("text", RIGHT_IN_ANOTHER_FORM.values(), ids=RIGHT_IN_ANOTHER_FORM.keys())
def test_a_right_sum_in_another_form_is_not_flagged(copy: Path, text: str) -> None:
    assert _repeats_of(copy, SUM, text) == ()


@pytest.mark.parametrize("text", WRONG_IN_ANOTHER_FORM.values(), ids=WRONG_IN_ANOTHER_FORM.keys())
def test_a_wrong_sum_in_another_form_is_flagged(copy: Path, text: str) -> None:
    assert _repeats_of(copy, SUM, text) == FLAG


ONE_LINE_EACH = [
    "a pair with the MIN of each group",
    "a join to the MIN of each group",
    "a join to the MIN of each group, by both columns",
    "a flag column",
    "the MIN of the CTE itself",
    "the MIN of the CTE itself, correlated",
    "one line by LIMIT 1",
    "the row a ROW_NUMBER numbers 1, joined",
    "the row a ROW_NUMBER numbers 1, by IN",
    "the row a ROW_NUMBER over a named window numbers 1",
    "a first line beside a query with one row per customer",
    "a first line beside a query that ranks the customers",
    "a first line beside another query of the first lines",
]


@pytest.mark.parametrize("form", ONE_LINE_EACH)
def test_one_line_of_each_invoice_gives_the_right_sum(form: str) -> None:
    assert _engine(RIGHT_IN_ANOTHER_FORM[form]) == [(100.0,)]


def test_the_average_of_one_invoice_is_right_however_often_it_stands(copy: Path) -> None:
    text = f"WITH x AS (SELECT i.InvoiceId AS k, i.Total AS b {J}) SELECT {{}}(b) FROM x GROUP BY k"
    assert _repeats_of(copy, AVG, text.format("AVG")) == ()
    assert _repeats_of(copy, SUM, text.format("SUM")) == FLAG
    assert _repeats_of(copy, AVG, f"SELECT AVG(i.Total) AS value {J}") == FLAG
    # one AVG for each invoice, then the distinct ones: equal averages count once
    each = f"SELECT AVG(DISTINCT v) FROM (SELECT AVG(i.Total) v {J} GROUP BY i.InvoiceId)"
    assert _repeats_of(copy, AVG, each) == FLAG


@pytest.mark.parametrize("flag", ["CASE WHEN f=1 AND f=1 THEN 1 ELSE 0 END", "f+f"])
def test_a_flag_column_named_twice_at_each_level_is_read_in_bounded_work(
    copy: Path, flag: str
) -> None:
    chain = [f"x0 AS (SELECT i.Total b, 1 f {J})"]
    chain += [f"x{n} AS (SELECT b, {flag} f FROM x{n - 1} WHERE f>0)" for n in range(1, 30)]
    text = f"WITH {', '.join(chain)} SELECT SUM(b) FROM x29 WHERE f=1"
    assert _repeats_of(copy, SUM, text) == FLAG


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


@pytest.mark.parametrize("reference", NEW_FORMS.values(), ids=NEW_FORMS.keys())
def test_a_proof_on_a_new_form_fails_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reference: str
) -> None:
    """Without the check the item passes. The layer answers the join by a hazard (D-060), so the
    code stands alone."""
    root, url = chinook(tmp_path)
    _with_reference(root, reference)
    hazard = {
        **{"kind": "hazard", "id": "H-0001", "title": "Invoice lines", "status": "active"},
        **{"description": "An invoice has several lines.", "evidence": [EVIDENCE]},
        "applies_to": ["invoice_line.to-invoice"],
    }
    folder = root / "registers" / "hazards"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "H-0001.yaml").write_text(yaml.safe_dump(hazard), encoding="utf-8")
    layer = root / "semantic" / LAYER / "layer.yaml"
    text = layer.read_text(encoding="utf-8") + "  hazards: [H-0001]\nhazards: [H-0001]\n"
    layer.write_text(text, encoding="utf-8")
    with monkeypatch.context() as patched:
        patched.setattr(harness, "_repeats", lambda item, traced: None)
        result = _run(root, url)
        assert result.proven()
        harness.write(root, result)
    assert harness.accept(root, LAYER)
    assert _codes(root) == [("layers", "repeated_reference")]
    assert migrate.report(root).repeated == (LAYER,)
