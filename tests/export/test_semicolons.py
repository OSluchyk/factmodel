"""A semicolon of the layer text in the exports: a measure is written as the text before the
semicolons at its end, where an aggregate of Ossie keeps the comments after them. A default filter
that is not one condition is left out of each dbt metric and named in a note."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.export import Export, dbt, ossie
from tests.export.test_dbt_joins import _copy
from tests.export.test_export import LAYERS
from tests.export.test_ossie_comments import _taken_out

LAYER = LAYERS["chinook"]
Q, P = "invoice_line.Quantity", "invoice_line.UnitPrice"
FORMULA = f"SUM({P} * {Q}) / SUM({Q})"
TWO = f"{Q} > 1; {P} > 2"
Edit = Callable[[dict[str, Any]], None]


def _export(root: Path, target: str, *edits: Edit, field: str | None = None) -> Export:
    """The export of Chinook with the edits of the layer, and with a field of the invoice line."""

    def layer(data: dict[str, Any]) -> None:
        data["status"] = "draft"
        for edit in edits:
            edit(data)

    def line(data: dict[str, Any]) -> None:
        if field is not None:
            data["fields"].append(data["fields"][-1] | {"name": field})

    model = _copy(root, "chinook", layer=layer, invoice_line=line)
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


AGGREGATES = [
    ("sum", f"{Q}; -- c", Q),
    ("sum", f"{Q}; /* a; b */", Q),
    ("sum", f"{Q}; -- c\n;", Q),
    ("sum", f"{Q} /* a */; -- c", f"{Q} /* a */"),
    ("sum", f"{Q} * LENGTH('a; b'); -- c", f"{Q} * LENGTH('a; b')"),
    ("max", f"{Q}; -- c", Q),
    ("count", f"{Q} = {P};--c", f"{Q} = {P}"),
]
AS_WRITTEN = [
    ("none", f"{FORMULA}; -- c", FORMULA),
    ("none", f"SUM({Q}); -- c", f"SUM({Q})"),
    ("none", f"{Q}; -- c", Q),
    ("none", f"{Q} = {P};--c", f"{Q} = {P}"),
]


@pytest.mark.parametrize(
    ("target", "aggregation", "text", "before"),
    [("dbt", *row) for row in AGGREGATES + AS_WRITTEN]
    + [(version, *row) for version in ossie.SPECS for row in AS_WRITTEN],
)
def test_a_measure_is_exported_as_the_text_before_its_last_semicolons(
    tmp_path: Path, target: str, aggregation: str, text: str, before: str
) -> None:
    result = _export(tmp_path / "text", target, _measure(text, aggregation))
    plain = _export(tmp_path / "before", target, _measure(before, aggregation))
    assert (result.files, result.warnings) == (plain.files, plain.warnings)


@pytest.mark.parametrize("version", ossie.SPECS)
@pytest.mark.parametrize(("aggregation", "text", "before"), AGGREGATES)
def test_an_ossie_aggregate_keeps_the_comments_after_the_semicolons(
    tmp_path: Path, version: str, aggregation: str, text: str, before: str
) -> None:
    result = _export(tmp_path / "text", version, _measure(text, aggregation))
    plain = _export(tmp_path / "before", version, _measure(before, aggregation))
    comment = "a; b" if "/* a; b */" in text else "c"
    (written, rest), (cut, other) = map(_taken_out, (result, plain))
    assert written == f"{cut[:-1]} /* {comment} */)"
    assert rest == other
    assert result.warnings == plain.warnings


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


def test_each_default_filter_that_is_not_one_condition_has_its_note(tmp_path: Path) -> None:
    result = _export(tmp_path, "dbt", _concept(TWO), _concept(f"{Q} < 9; {P} < 8", "few"))
    assert "filter" not in result.files[f"{LAYER}.yml"]
    lines = {_line(name, cid) for name in ("revenue", "tracks_bought") for cid in ("dear", "few")}
    assert lines == {w for w in result.warnings if "is not applied" in w}


def test_one_note_speaks_of_a_default_filter_that_the_measure_names_too(tmp_path: Path) -> None:
    """The reason is that of ``applies``, which looks at the entities first."""
    result = _export(tmp_path, "dbt", _concept(f"{Q} > 1; track.Milliseconds > 2"), APPLIES)
    (note,) = [w for w in result.warnings if w.startswith("metric tracks_bought:")]
    assert "because it reads track" in note
    assert _line("revenue") in result.warnings


@pytest.mark.parametrize("included", [[0], [0, 1], [-1]])
def test_a_formula_reads_no_metric_that_should_keep_other_rows(
    tmp_path: Path, included: list[int]
) -> None:
    """No filter holds the condition, and the note that says so is on the metrics that lose it."""
    include = [_set(i, suppressed="include") for i in included]
    result = _export(tmp_path, "dbt", _concept(TWO), _measure(FORMULA, "none"), *include)
    (note,) = [w for w in result.warnings if w.startswith("measure ratio:")]
    assert "keeps other rows, because its suppressed is another" in note
    assert "label: ratio" not in result.files[f"{LAYER}.yml"]


def test_a_formula_reads_no_metric_that_names_the_default_filter_alone(tmp_path: Path) -> None:
    """``revenue`` does not name it under ``applies``, and ``ratio`` does."""
    result = _export(tmp_path, "dbt", _concept(TWO), APPLIES, _measure(FORMULA, "none"))
    (note,) = [w for w in result.warnings if w.startswith("measure ratio:")]
    assert "keeps other rows, because its applies is another" in note


def test_a_formula_has_the_note_where_it_names_the_concept_as_its_measures_do(
    tmp_path: Path,
) -> None:
    both = _set(0, suppressed="exclude", companion="tracks_bought", applies="dear")
    edits = [_concept(TWO), APPLIES, both, _measure(FORMULA, "none")]
    result = _export(tmp_path, "dbt", *edits)
    notes = {w for w in result.warnings if "is not applied" in w}
    assert notes == {_line(name) for name in ("revenue", "tracks_bought", "ratio")}


def test_a_formula_reads_the_metrics_that_have_its_note(tmp_path: Path) -> None:
    def every_row(data: dict[str, Any]) -> None:
        data["measures"] += [
            data["measures"][i] | {"id": f"all_{i}", "suppressed": "include"} for i in (0, 1)
        ]

    result = _export(tmp_path, "dbt", _concept(TWO), _measure(FORMULA, "none"), every_row)
    assert "expr: revenue / (SIGN(1) * tracks_bought)" in result.files[f"{LAYER}.yml"]


def test_an_expression_that_does_not_tokenize_stops_no_export_that_leaves_it_out(
    tmp_path: Path,
) -> None:
    def rule(data: dict[str, Any]) -> None:
        (line,) = [e for e in data["entities"] if e["entity"] == "invoice_line"]
        line["current_row_rule"] = "Quantity > 0; -- c"

    text = _measure(f"invoice_line.Quan'tity = {P}", "sum")
    (note,) = _export(tmp_path, "dbt", text, rule, field="Quan'tity").left_out
    assert note.startswith("entity invoice_line: not exported")


def test_the_notes_file_names_each_metric_that_loses_the_filter(tmp_path: Path) -> None:
    _export(tmp_path, "dbt", _concept(TWO))
    args = ["--root", str(tmp_path / "chinook"), "--layer", LAYER, "--out", str(tmp_path / "out")]
    done = CliRunner().invoke(app, ["export", "--target", "dbt", *args])
    assert done.exit_code == 0 and done.output.strip().endswith("2 note(s)")
    notes = (tmp_path / "out" / "EXPORT_NOTES.md").read_text().splitlines()
    assert {f"- {_line(name)}" for name in ("revenue", "tracks_bought")} <= set(notes)
