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
