"""A measure names the predicate it applies (D-071): each rule of the gate fails on its own,
starting from the hard case that passes."""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.equivalence import trace as tracing
from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model

CASES = Path(__file__).resolve().parents[1] / "fixtures" / "hard-cases"
LAYER = "semantic/employment/layer.yaml"
MEASURE = "  suppressed: exclude\n  companion: withheld_changes\n  applies: disclosed_change\n"
COMPANION = """- id: titled_areas
  meaning: Areas with a title.
  expression: areas.area_title
  aggregation: count
  grain: {entity: areas, fields: [area_code]}
"""


def _root(tmp_path: Path, *edits: tuple[str, str]) -> Path:
    root = tmp_path / "model"
    ignored = shutil.ignore_patterns("expected")
    shutil.copytree(CASES / "layer-applies-predicate", root, ignore=ignored)
    path = root / LAYER
    text = path.read_text(encoding="utf-8")
    for old, new in edits:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8")
    return root


def _issues(root: Path) -> list[tuple[str, str]]:
    report = run_gate(root)
    assert report.failed in ([], ["layers"]), list(report.lines())
    return [(i.code, i.message) for stage in report.stages for i in stage.issues]


def test_a_companion_that_counts_other_rows_than_the_predicate_leaves_out_passes(
    tmp_path: Path,
) -> None:
    assert _issues(_root(tmp_path)) == []


@pytest.mark.parametrize("suppressed", ["include", "not_applicable", None])
def test_a_measure_that_applies_a_concept_excludes_suppressed_cells(
    tmp_path: Path, suppressed: str | None
) -> None:
    line = "" if suppressed is None else f"  suppressed: {suppressed}\n"
    root = _root(tmp_path, (MEASURE, MEASURE.replace("  suppressed: exclude\n", line)))
    ((code, message),) = _issues(root)
    assert code == "bad_applies"
    assert f"its suppressed is {suppressed or 'not stated'}, not exclude" in message


def test_the_companion_is_at_the_same_entity(tmp_path: Path) -> None:
    root = _root(
        tmp_path,
        (MEASURE, MEASURE.replace("withheld_changes", "titled_areas")),
        ("- id: withheld_changes\n", COMPANION + "- id: withheld_changes\n"),
    )
    ((code, message),) = _issues(root)
    assert code == "bad_applies"
    assert "its companion 'titled_areas' is at the grain of 'areas'" in message


def test_a_companion_at_another_entity_is_allowed_without_the_key(tmp_path: Path) -> None:
    changed = MEASURE.replace("withheld_changes", "titled_areas")
    root = _root(
        tmp_path,
        (MEASURE, changed.replace("  applies: disclosed_change\n", "")),
        ("- id: withheld_changes\n", COMPANION + "- id: withheld_changes\n"),
    )
    assert _issues(root) == []


def test_a_predicate_that_reads_the_grain_and_another_entity_fails(tmp_path: Path) -> None:
    both = "employment.change_flag IS NULL AND areas.area_title IS NOT NULL"
    root = _root(tmp_path, ("employment.change_flag IS NULL", both))
    ((code, message),) = _issues(root)
    assert code == "bad_applies" and message.endswith("which reads areas")


def test_a_predicate_that_does_not_parse_is_named_once(tmp_path: Path) -> None:
    root = _root(tmp_path, ("employment.change_flag IS NULL", "employment.change_flag IS ("))
    assert [code for code, _ in _issues(root)] == ["bad_expression"]


@pytest.mark.parametrize(
    ("role", "codes"), [("this_year", []), ("employment_too", ["bad_applies"])]
)
def test_in_a_layer_with_roles_the_predicate_reads_the_role_of_the_grain(
    tmp_path: Path, role: str, codes: list[str]
) -> None:
    root = _root(tmp_path)
    path = root / LAYER
    text = path.read_text(encoding="utf-8")
    item = "- entity: employment\n  current_row_rule: null\n"
    roles = "".join(
        f"- entity: employment\n  role: {name}\n  current_row_rule: null\n"
        for name in ("this_year", "employment_too")
    )
    text = text.replace(item, roles).replace("employment.", "this_year.")
    text = text.replace("- this_year.in-area", "- {join: employment.in-area, from: this_year}")
    text = text.replace("entity: employment, fields", "entity: this_year, fields")
    text = text.replace("this_year.change_flag IS NULL", f"{role}.change_flag IS NULL")
    path.write_text(text, encoding="utf-8")
    assert CliRunner().invoke(app, ["project", "--root", str(root)]).exit_code == 0
    assert [code for code, _ in _issues(root)] == codes


def test_lookup_and_the_report_name_the_concept(tmp_path: Path) -> None:
    root = _root(tmp_path)
    args = ["lookup", "--root", str(root), "--layer", "employment"]
    lines = CliRunner().invoke(app, args).output.splitlines()
    named = [i for i, line in enumerate(lines) if "applies" in line]
    assert [lines[i] for i in named] == [
        "    applies disclosed_change, on top of the default filters"
    ]
    above = [line for line in lines[: named[0]] if line.startswith("  ") and line[2] != " "]
    assert above[-1].startswith("  employment_change: ")
    layer = load_model(root).layers["employment"]
    named_by = tracing.references(layer, "concept", "disclosed_change")
    assert named_by == ("applied by measure employment_change",)
