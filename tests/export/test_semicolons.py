"""A semicolon of the layer text in the exports: a measure is written as the text before the
semicolons at its end, and a default filter that is not one condition is left out of each dbt
metric and named in a note."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.export import Export, dbt, ossie
from tests.export.test_dbt_joins import _copy
from tests.export.test_export import LAYERS

LAYER = LAYERS["chinook"]
Q, P = "invoice_line.Quantity", "invoice_line.UnitPrice"
FORMULA = f"SUM({P} * {Q}) / SUM({Q})"
TWO = f"{Q} > 1; {P} > 2"
Edit = Callable[[dict[str, Any]], None]


def _export(root: Path, target: str, *edits: Edit) -> Export:
    def layer(data: dict[str, Any]) -> None:
        data["status"] = "draft"
        for edit in edits:
            edit(data)

    model = _copy(root, "chinook", layer=layer)
    return dbt.export(model, LAYER) if target == "dbt" else ossie.export(model, LAYER, target)


def _measure(text: str, aggregation: str) -> Edit:
    """``tracks_bought`` with the expression; a formula is a measure of its own, beside it."""

    def edit(data: dict[str, Any]) -> None:
        changed = {"expression": text, "aggregation": aggregation}
        if text.startswith(FORMULA):
            data["measures"].append(data["measures"][1] | changed | {"id": "ratio"})
        else:
            data["measures"][1] |= changed

    return edit


def _concept(text: str, name: str = "dear", default: bool = True) -> Edit:
    def edit(data: dict[str, Any]) -> None:
        data["concepts"].append({"id": name, "meaning": "x", "predicate": text})
        if default:
            (line,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
            line["default_filters"] = [*(line.get("default_filters") or []), name]

    return edit


def _set(measure: int, **keys: str) -> Edit:
    return lambda data: data["measures"][measure].update(keys)


APPLIES = _set(1, suppressed="exclude", companion="revenue", applies="dear")


@pytest.mark.parametrize("target", ["dbt", *ossie.SPECS])
@pytest.mark.parametrize(
    ("aggregation", "text", "before"),
    [
        ("sum", f"{Q}; -- c", Q),
        ("sum", f"{Q}; /* a; b */", Q),
        ("sum", f"{Q}; -- c\n;", Q),
        ("sum", f"{Q} /* a */; -- c", f"{Q} /* a */"),
        ("sum", f"{Q} * LENGTH('a; b'); -- c", f"{Q} * LENGTH('a; b')"),
        ("none", f"{FORMULA}; -- c", FORMULA),
        ("none", f"SUM({Q}); -- c", f"SUM({Q})"),
    ],
)
def test_a_measure_is_exported_as_the_text_before_its_last_semicolons(
    tmp_path: Path, target: str, aggregation: str, text: str, before: str
) -> None:
    result = _export(tmp_path / "text", target, _measure(text, aggregation))
    plain = _export(tmp_path / "before", target, _measure(before, aggregation))
    assert (result.files, result.warnings) == (plain.files, plain.warnings)


def _line(metric: str, concept: str = "dear") -> str:
    return (
        f"metric {metric}: the predicate of {concept} is not applied, because it is not one "
        "condition; the metric counts the rows it should leave out"
    )


@pytest.mark.parametrize(
    ("predicate", "beside", "metrics"),
    [
        (TWO, [], ["revenue", "tracks_bought"]),
        (f"{Q} = {P}; {Q} = {Q}", [], ["revenue", "tracks_bought"]),
        (f"{Q} > 1 AS big", [], ["revenue", "tracks_bought"]),
        (TWO, [APPLIES], ["revenue", "tracks_bought"]),
        (TWO, [_concept(f"{Q} < 9", "few")], ["revenue", "tracks_bought"]),
        (TWO, [_set(0, suppressed="include")], ["tracks_bought"]),
        (TWO, [_measure(FORMULA, "none")], ["revenue", "tracks_bought"]),
    ],
    ids=["two", "equalities", "named", "applies", "another", "include", "formula"],
)
def test_a_default_filter_that_is_not_one_condition_is_left_out_and_named(
    tmp_path: Path, predicate: str, beside: list[Edit], metrics: list[str]
) -> None:
    result = _export(tmp_path / "in", "dbt", _concept(predicate), *beside)
    without = _export(tmp_path / "out", "dbt", _concept(predicate, default=False), *beside)
    assert result.files == without.files
    assert sorted(result.warnings) == sorted({*without.warnings, *map(_line, metrics)})


def test_the_notes_file_names_each_metric_that_loses_the_filter(tmp_path: Path) -> None:
    _export(tmp_path, "dbt", _concept(TWO))
    args = ["--root", str(tmp_path / "chinook"), "--layer", LAYER, "--out", str(tmp_path / "out")]
    done = CliRunner().invoke(app, ["export", "--target", "dbt", *args])
    assert done.exit_code == 0 and done.output.strip().endswith("2 note(s)")
    notes = (tmp_path / "out" / "EXPORT_NOTES.md").read_text().splitlines()
    assert {f"- {_line(name)}" for name in ("revenue", "tracks_bought")} <= set(notes)
