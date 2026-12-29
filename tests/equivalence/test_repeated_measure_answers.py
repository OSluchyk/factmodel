"""What a layer says about each join that repeats one of its measures.

D-029 says which joins repeat which measures. For each such pair the equivalence report,
``fact lookup --layer`` and ``fact status`` say how the layer answers it: a ``distinct``
concept on the entity whose rows multiply, marked ``required: true``; where there is none, a
hazard the measure names that applies to the join or to that entity; or no answer. No outcome of
a run reads it; the gate does (D-060, ``tests/gate/test_unanswered_repeat.py``). The Chinook
copy is the one of ``test_repeated_reference``: ``invoice_total`` at the grain of invoice,
repeated by the join from ``invoice_line``.
"""

import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel import status as status_module
from factmodel.cli import app
from factmodel.core import fan_out
from factmodel.equivalence import harness
from factmodel.model.loader import load_model
from tests.equivalence.test_repeated_reference import DAY, LAYER, ROOT, chinook

JOIN = "invoice_line.to-invoice"
PAIR = f"invoice_total over {JOIN}"
runner = CliRunner()


def _concept(entity: str, required: bool | None) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "id": f"one_row_of_{entity}",
        "meaning": f"One row of {entity} for an invoice.",
        "distinct": [f"{entity}.InvoiceId"],
    }
    if required is not None:
        doc["required"] = required
    return doc


def _edit(root: Path, concepts: list[dict[str, Any]], hazards: list[str]) -> None:
    """Add concepts to the layer and let ``invoice_total`` name hazards."""
    path = root / "semantic" / LAYER / "layer.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc["concepts"] += concepts
    if hazards:
        doc["hazards"] = sorted({*doc.get("hazards", []), *hazards})
        (measure,) = [m for m in doc["measures"] if m["id"] == "invoice_total"]
        measure["hazards"] = hazards
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def _hazard(root: Path, hazard_id: str, applies_to: list[str], status: str = "active") -> None:
    doc: dict[str, Any] = {
        "kind": "hazard",
        "id": hazard_id,
        "title": "An invoice has several lines",
        "status": status,
        "description": "A sum of the invoice total over the lines counts an invoice once a line.",
        "applies_to": applies_to,
        "evidence": ["ev-invoice_line-to-invoice"],
    }
    if status == "retired":
        doc |= {"retired_on": DAY, "retirement_evidence": ["ev-invoice_line-to-invoice"]}
    folder = root / "registers" / "hazards"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{hazard_id}.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")


def answered(root: Path) -> None:
    """The copy with an answer for its one pair: a hazard the measure names."""
    _hazard(root, "H-0001", [JOIN])
    _edit(root, [], ["H-0001"])


def qcew_without_answers(tmp_path: Path) -> Path:
    """QCEW with ``distinct_areas`` not required and H-0003 named by the layer alone."""
    root = tmp_path / "qcew"
    shutil.copytree(ROOT / "examples" / "qcew", root)
    layer = root / "semantic" / "employment-wages" / "layer.yaml"
    head, _, measures = layer.read_text(encoding="utf-8").partition("\nmeasures:\n")
    at = head.index("- id: distinct_areas")
    head = head[:at] + head[at:].replace("required: true", "required: false", 1)
    measures = measures.replace("  hazards: [H-0003]\n", "").replace("[H-0002, H-0003]", "[H-0002]")
    layer.write_text(f"{head}\nmeasures:\n{measures}", encoding="utf-8")
    return root


def _answers(root: Path) -> list[fan_out.Answer]:
    model = load_model(root)
    return fan_out.answers(model, model.layers[LAYER])


# --- the rule --------------------------------------------------------------------------------


def test_a_layer_that_says_nothing_has_no_answer(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    (answer,) = _answers(root)
    assert answer == fan_out.Answer("invoice_total", JOIN, "invoice_line")
    assert not answer.answered and answer.text == "no answer"


def test_a_required_distinct_concept_on_the_entity_that_multiplies_answers(
    tmp_path: Path,
) -> None:
    root, _ = chinook(tmp_path)
    _edit(root, [_concept("invoice_line", True)], [])
    (answer,) = _answers(root)
    assert answer.answered and answer.text == "required concept one_row_of_invoice_line"


@pytest.mark.parametrize("required", [None, False])
def test_a_concept_that_is_not_required_is_named_and_is_no_answer(
    tmp_path: Path, required: bool | None
) -> None:
    root, _ = chinook(tmp_path)
    _edit(root, [_concept("invoice_line", required)], [])
    (answer,) = _answers(root)
    assert not answer.answered
    assert answer.text == "no answer (concept one_row_of_invoice_line present, not required)"


def test_a_concept_on_another_entity_is_no_answer(tmp_path: Path) -> None:
    """Rows of invoice made distinct before the join are repeated by it all the same; and a
    concept over two entities is on neither."""
    root, _ = chinook(tmp_path)
    both = _concept("invoice_line", True) | {
        "id": "both",
        "distinct": ["invoice_line.InvoiceId", "invoice.InvoiceId"],
    }
    _edit(root, [_concept("invoice", True), both], [])
    (answer,) = _answers(root)
    assert answer == fan_out.Answer("invoice_total", JOIN, "invoice_line")


@pytest.mark.parametrize("applies_to", [[JOIN], ["invoice_line"], ["genre", JOIN]])
def test_a_hazard_the_measure_names_that_applies_to_the_join_answers(
    tmp_path: Path, applies_to: list[str]
) -> None:
    root, _ = chinook(tmp_path)
    _hazard(root, "H-0001", applies_to)
    _edit(root, [], ["H-0001"])
    (answer,) = _answers(root)
    assert answer.answered and answer.text == "hazard H-0001"


def test_a_hazard_about_something_else_is_no_answer(tmp_path: Path) -> None:
    """A hazard on the grain entity or on another join, one the measure does not name, and
    one that is retired."""
    root, _ = chinook(tmp_path)
    _hazard(root, "H-0001", ["invoice"])
    _hazard(root, "H-0002", ["invoice_line.to-track"])
    _hazard(root, "H-0003", [JOIN])
    _hazard(root, "H-0004", [JOIN], status="retired")
    _edit(root, [], ["H-0001", "H-0002", "H-0004"])
    (answer,) = _answers(root)
    assert answer == fan_out.Answer("invoice_total", JOIN, "invoice_line")


def test_the_concept_is_named_before_the_hazard(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    _hazard(root, "H-0001", [JOIN])
    _edit(root, [_concept("invoice_line", True)], ["H-0001"])
    (answer,) = _answers(root)
    assert answer.concepts == ("one_row_of_invoice_line",) and answer.hazards == ("H-0001",)
    assert answer.text == "required concept one_row_of_invoice_line"


def test_a_measure_a_repeated_row_does_not_change_has_no_entry() -> None:
    model = load_model(ROOT / "examples" / "chinook")
    assert fan_out.answers(model, model.layers[LAYER]) == []


def test_the_qcew_layer_answers_its_own_area_join_and_the_other() -> None:
    """``distinct_areas`` keeps one row of the area list for a code, so it answers the join
    from each table to the list. Through the list the layer also reaches the other table,
    which holds many rows for an area: H-0003 says so, and answers that join alone."""
    model = load_model(ROOT / "examples" / "qcew")
    found = fan_out.answers(model, model.layers["employment-wages"])
    assert len(found) == 20 and len({a.measure for a in found}) == 10
    quarterly = {a.measure for a in found} - {"suppressed_cells_annual"}
    assert {(a.measure, a.join, a.multiplier, a.text) for a in found} == {
        *(
            (m, "qtrly.to-area", "area_titles", "required concept distinct_areas")
            for m in quarterly
        ),
        *((m, "annual.to-area", "annual", "hazard H-0003") for m in quarterly),
        (
            "suppressed_cells_annual",
            "annual.to-area",
            "area_titles",
            "required concept distinct_areas",
        ),
        ("suppressed_cells_annual", "qtrly.to-area", "qtrly", "hazard H-0003"),
    }
    assert not [a for a in found if a.multiplier == "area_titles" and a.hazards]


def test_distinct_areas_removes_the_repetition_on_the_seeded_rows(tmp_path: Path) -> None:
    """The rule reads what the layer states. This reads the rows once: with the concept each
    row of a table meets one row of the area list, and still many rows of the other table."""
    import importlib.util
    import sqlite3

    path = ROOT / "examples" / "qcew" / "seed" / "seed.py"
    spec = importlib.util.spec_from_file_location("qcew_seed_answers", path)
    assert spec and spec.loader
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    seed.load_sqlite(tmp_path / "qcew.db")
    areas = "(SELECT DISTINCT area_fips, area_title FROM area_titles)"
    with sqlite3.connect(tmp_path / "qcew.db") as conn:

        def most(grain: str, joins: str) -> int:
            (found,) = conn.execute(
                f"SELECT MAX(n) FROM (SELECT COUNT(*) AS n FROM {grain} AS g {joins} "
                "GROUP BY g.rowid)"
            ).fetchone()
            return int(found)

        for grain, other in (("qtrly", "annual"), ("annual", "qtrly")):
            raw = "JOIN area_titles AS a ON g.area_fips = a.area_fips"
            one = f"JOIN {areas} AS a ON g.area_fips = a.area_fips"
            assert most(grain, raw) == 2
            assert most(grain, one) == 1
            assert most(grain, f"{one} JOIN {other} AS o ON o.area_fips = a.area_fips") > 1


# --- the three places that say it ------------------------------------------------------------


def _report(root: Path, url: str) -> str:
    run = {"url": url, "source": "chinook-sqlite", "dialect": "sqlite", "ran_on": DAY}
    return harness.report(harness.run(root, load_model(root), LAYER, **run))


def test_the_report_says_what_the_layer_answers(tmp_path: Path) -> None:
    root, url = chinook(tmp_path)
    text = _report(root, url)
    part = text.split("### What the layer says about each join\n")[1]
    assert "Pairs of a measure and a join with no answer: 1 of 1\n" in part
    rows = [line for line in part.splitlines() if line.startswith("| ")][2:]
    assert rows == [f"| invoice_total | {JOIN} | invoice_line | no answer |"]
    _hazard(root, "H-0001", [JOIN])
    _edit(root, [], ["H-0001"])
    part = _report(root, url).split("### What the layer says about each join\n")[1]
    assert "Pairs of a measure and a join with no answer: 0 of 1\n" in part
    assert f"| invoice_total | {JOIN} | invoice_line | hazard H-0001 |" in part


def test_the_report_of_a_layer_without_such_a_measure_has_no_such_part() -> None:
    report = ROOT / "examples" / "chinook" / "generated" / f"equivalence-{LAYER}.md"
    assert "What the layer says about each join" not in report.read_text(encoding="utf-8")


def test_lookup_says_it_under_the_measure(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    out = runner.invoke(app, ["lookup", "--root", str(root), "--layer", LAYER]).output
    block = out.split("  invoice_total: sum(invoice.Total) at invoice(InvoiceId)\n")[1]
    assert block.split("hazards:")[0].splitlines()[-2:] == [
        f"    repeated by {JOIN}: make the rows of invoice distinct before this aggregate",
        f"      {JOIN} (rows multiplied by invoice_line): no answer",
    ]
    _edit(root, [_concept("invoice_line", True)], [])
    out = runner.invoke(app, ["lookup", "--root", str(root), "--layer", LAYER]).output
    line = f"      {JOIN} (rows multiplied by invoice_line): required concept"
    assert f"{line} one_row_of_invoice_line\n" in out


def test_status_counts_the_pairs_with_no_answer(tmp_path: Path) -> None:
    root, _ = chinook(tmp_path)
    assert status_module.repeated(load_model(root)) == [
        status_module.RepeatedMeasures(LAYER, "reviewed", 1, (PAIR,))
    ]
    out = runner.invoke(app, ["status", "--root", str(root)]).output
    block = "pairs of a measure and a join that repeats it, with no answer in the layer: 1\n"
    assert f"{block}  {LAYER} (reviewed): 1 pairs; no answer 1\n    no answer: {PAIR}\n" in out
    assert (
        f"  - answer the 1 pairs of a measure and a join of layer {LAYER} that repeats it: "
        "a required distinct concept on the entity whose rows multiply, or a hazard the "
        "measure names that applies to the join\n"
    ) in out
    _edit(root, [_concept("invoice_line", True)], [])
    out = runner.invoke(app, ["status", "--root", str(root)]).output
    assert f"{block.replace(': 1', ': 0')}  {LAYER} (reviewed): 1 pairs; no answer 0\n" in out
    assert "answer the " not in out


def test_the_headline_counts_pairs_not_measures(tmp_path: Path) -> None:
    """QCEW without its answers: ten measures, each over two joins."""
    root = qcew_without_answers(tmp_path)
    (item,) = status_module.repeated(load_model(root))
    assert len(item.open) == 20
    assert len({pair.split(" over ")[0] for pair in item.open}) == 10
    out = runner.invoke(app, ["status", "--root", str(root)]).output
    assert (
        "pairs of a measure and a join that repeats it, with no answer in the layer: 20\n"
        "  employment-wages (reviewed): 20 pairs; no answer 20\n"
    ) in out


def test_a_layer_without_such_a_measure_is_not_listed() -> None:
    out = runner.invoke(app, ["status", "--root", str(ROOT / "examples" / "chinook")]).output
    lines = out.splitlines()
    at = lines.index(
        "pairs of a measure and a join that repeats it, with no answer in the layer: 0"
    )
    assert not lines[at + 1].startswith("  ")


# --- no outcome of a run reads it --------------------------------------------------------------


def test_a_run_does_not_read_the_answer(tmp_path: Path) -> None:
    """The copy with and without an answer: the same outcomes, share and verdict. The layer file
    differs, and so does its fingerprint."""
    root, url = chinook(tmp_path)
    run = {"url": url, "source": "chinook-sqlite", "dialect": "sqlite", "ran_on": DAY}
    before = harness.run(root, load_model(root), LAYER, **run).summary()
    answered(root)
    after = harness.run(root, load_model(root), LAYER, **run).summary()
    assert before.pop("fingerprint") != after.pop("fingerprint")
    assert after == before
