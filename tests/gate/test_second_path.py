"""``second_path`` (D-029): the joins of a layer reach one entity twice, so the layer reads it in
two roles and names its fields one way. Every layer, a draft too.
"""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel import migrate
from factmodel.cli import app
from factmodel.core import derived
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model

ROOT = Path(__file__).resolve().parents[2]
LAYER = """kind: layer
id: rep-sales
purpose: Invoice totals by the title of the support representative.
consumer: rep-sql
status: draft
entities:
- {entity: invoice, current_row_rule: null}
- {entity: customer, current_row_rule: null}
- {entity: employee, current_row_rule: null}
JOINS
concepts:
- {id: rep_title, meaning: The job title of the support representative., field: employee.Title}
measures:
- id: invoice_total
  meaning: Money billed on the invoices selected.
  expression: invoice.Total
  aggregation: sum
  grain: {entity: invoice, fields: [InvoiceId]}
  suppressed: not_applicable
"""
CONSUMER = """kind: consumer
id: rep-sql
meaning: Turns a request by title into SQL.
layers: [rep-sales]
corpus: {location: corpus, synthetic: true}
threshold: 0.9
interface: consumers/filter-sql/compile.py:compile
"""
# a third relationship, from invoice straight to employee: with the two of the example, a triangle
STRAIGHT = """- key: to-employee
  to: employee
  join: invoice.CustomerId = employee.EmployeeId
  meaning: A join for the test, from the invoice to an employee.
  mechanism: declared_fk
  cardinality: many_to_one
  evidence:
  - ev-invoice-to-customer
records:
"""
ONE = ["invoice.to-customer", "customer.to-employee"]


def _layer(tmp_path: Path, joins: list[str]) -> Path:
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    invoice = root / "physical" / "entities" / "invoice.yaml"
    text = invoice.read_text(encoding="utf-8")
    invoice.write_text(text.replace("records:\n", STRAIGHT, 1), encoding="utf-8")
    folder = root / "semantic" / "rep-sales"
    (folder / "corpus").mkdir(parents=True)
    body = LAYER.replace("JOINS", "joins:\n" + "".join(f"- {j}\n" for j in joins))
    (folder / "layer.yaml").write_text(body, encoding="utf-8")
    (folder / "consumer.yaml").write_text(CONSUMER, encoding="utf-8")
    model = load_model(root)
    derived.write(model.root, derived.render(derived.derive_model(model)))
    derived.write_files(model.root, derived.layer_files(model))
    return root


def _second(root: Path) -> list[str]:
    stages = run_gate(root, only="layers").stages
    return [i.message for s in stages for i in s.issues if i.code == "second_path"]


def test_one_path_passes(tmp_path: Path) -> None:
    root = _layer(tmp_path, ONE)
    assert [(s.name, i.code) for s in run_gate(root, only="layers").stages for i in s.issues] == []
    assert migrate.report(root).second_path == ()


def test_a_self_reference(tmp_path: Path) -> None:
    root = _layer(tmp_path, [*ONE, "employee.to-employee"])
    assert _second(root) == [
        "'employee.to-employee' reaches 'employee' itself: the layer reads it in two roles"
    ]
    assert migrate.report(root).second_path == ("rep-sales",)
    out = CliRunner().invoke(app, ["migrate", "--root", str(root)]).output
    assert "keep one path (D-029): layer rep-sales has joins that reach one entity twice" in out


@pytest.mark.parametrize(
    "joins",
    [
        [*ONE, "invoice.to-employee"],
        ["invoice.to-employee", *ONE],
        ["customer.to-employee", "invoice.to-employee", "invoice.to-customer"],
    ],
    ids=["straight join last", "straight join first", "another order"],
)
def test_a_triangle_in_any_order(tmp_path: Path, joins: list[str]) -> None:
    root = _layer(tmp_path, joins)
    (message,) = _second(root)
    assert message.startswith(f"'{joins[-1]}' reaches ")
    assert message.endswith(" a second time: the layer reads it in two roles")


def test_a_hierarchy_under_rollups_and_not_under_joins_passes() -> None:
    qcew = ROOT / "examples" / "qcew"
    layer = load_model(qcew).layers["employment-wages"]
    rollups = {r.hierarchy for m in layer.measures or [] for r in m.rollups or []}
    assert "area_titles.in-state" in rollups
    assert "area_titles.in-state" not in (layer.joins or [])
    assert _second(qcew) == []


def test_the_same_hierarchy_under_joins_fails(tmp_path: Path) -> None:
    qcew = tmp_path / "qcew"
    shutil.copytree(ROOT / "examples" / "qcew", qcew, ignore=shutil.ignore_patterns("*.duckdb"))
    path = qcew / "semantic" / "employment-wages" / "layer.yaml"
    text = path.read_text(encoding="utf-8")
    assert "\njoins:\n" in text
    path.write_text(text.replace("\njoins:\n", "\njoins:\n- area_titles.in-state\n"), "utf-8")
    assert _second(qcew) == [
        "'area_titles.in-state' reaches 'area_titles' itself: the layer reads it in two roles"
    ]


@pytest.mark.parametrize("example", ["chinook", "qcew", "tpch"])
def test_the_examples_pass(example: str) -> None:
    assert _second(ROOT / "examples" / example) == []
