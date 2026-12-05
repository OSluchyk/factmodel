"""Issue codes that no stage fixture or hard case gives: each one fails here, by name."""

import shutil
from pathlib import Path

from factmodel.core import derived
from factmodel.gate.runner import GateReport, run_gate
from factmodel.model.loader import LoadIssue, load_model
from tests.model.helpers import dump

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _clean(tmp_path: Path) -> Path:
    root = tmp_path / "model"
    shutil.copytree(FIXTURES / "gate" / "clean", root)
    return root


def _codes(report: GateReport) -> list[tuple[str, str]]:
    return [(s.name, i.code) for s in report.stages for i in s.issues]


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_an_anchor_reference_on_weak_evidence_is_rejected_from_scope(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(FIXTURES / "hard-cases" / "polymorphic", root)
    orders = root / "physical" / "entities" / "orders.yaml"
    _edit(
        orders,
        "field: user_id\n  evidence:\n  - ev-confirmed",
        "field: user_id\n  evidence:\n  - ev-unresolved",
    )
    values = derived.derive_model(load_model(root))
    assert values is not None
    derived.write(root, derived.render(values))
    assert ("scope", "weak_evidence") in _codes(run_gate(root))


def test_a_long_number_and_a_row_sample_fail_privacy(tmp_path: Path) -> None:
    root = _clean(tmp_path)
    record = {
        "source": "shop-db",
        "pin": "postgres:shop.public@2026-11-01",
        "status": "confirmed",
        "read_on": "2026-11-01",
    }
    doc = {
        "kind": "evidence",
        "records": [
            {"id": "ev-number", "quote": "the support line is 0800 555 0199", **record},
            {"id": "ev-rows", "quote": "id\tname\temail", **record},
        ],
    }
    (root / "evidence" / "more.yaml").write_text(dump(doc), encoding="utf-8")
    report = run_gate(root)
    assert report.failed == ["privacy"]
    assert _codes(report) == [("privacy", "long_number"), ("privacy", "row_sample")]


def test_a_hazard_or_a_decision_that_is_not_registered_fails_references(tmp_path: Path) -> None:
    root = _clean(tmp_path)
    orders = root / "physical" / "entities" / "orders.yaml"
    _edit(
        orders,
        "evidence:\n- ev-confirmed\nfields:",
        "evidence:\n- ev-confirmed\nhazards: [H-0009]\nfields:",
    )
    finding = {
        "kind": "finding",
        "id": "F-0001",
        "title": "Orders without a user",
        "status": "wont_fix",
        "opened_on": "2026-11-01",
        "closed_on": "2026-11-02",
        "description": "Some orders name no user.",
        "decision": "D-0009",
    }
    path = root / "registers" / "findings" / "F-0001.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(dump(finding), encoding="utf-8")
    issues = [i for s in run_gate(root).stages for i in s.issues]
    assert sorted((i.code, i.message) for i in issues) == [
        ("missing_register", "decision 'D-0009' not found"),
        ("missing_register", "hazard 'H-0009' not found"),
    ]


def test_an_admission_on_a_target_set_is_rejected_from_scope(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(FIXTURES / "hard-cases" / "polymorphic", root)
    comments = root / "physical" / "entities" / "comments.yaml"
    _edit(
        comments,
        "  cardinality: many_to_one\n  evidence:",
        "  cardinality: many_to_one\n  scope_admission:\n    basis: unique_target\n"
        "    evidence:\n    - ev-confirmed\n  evidence:",
    )
    values = derived.derive_model(load_model(root))
    assert values is not None
    derived.write(root, derived.render(values))
    codes = _codes(run_gate(root))
    assert ("scope", "target_set") in codes, codes


def test_an_issue_line_prints_its_code() -> None:
    issue = LoadIssue("layers", "stale_accepted", "a/layer.yaml", 5, 1, "it changed", "run again")
    assert str(issue) == "a/layer.yaml:5:1: it changed [stale_accepted] (fix: run again)"
