"""Gate stage `layers`: a side of the equality form is the name of one field (D-017). Where the
text would pass as an expression, the finding says how to write one."""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.gate.runner import run_gate

CHINOOK = Path(__file__).resolve().parents[2] / "examples" / "chinook"
LAYER = "semantic/customer-purchases/layer.yaml"
HINT = (
    "; a side with no space in it is read as the name of one field: put a space on each side of "
    "an operator to write an expression"
)
FIELD_FIX = "(fix: write <entity>.<field> columns of the layer's entities (D-017 form))"
ENTITY_FIX = "(fix: read only entities the layer lists under entities)"


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _model(tmp_path: Path, declared: str = "") -> Path:
    """Chinook with a draft layer, and with one more field of invoice_line where one is named."""
    root = tmp_path / "chinook"
    shutil.copytree(CHINOOK, root)
    _edit(root / LAYER, "status: reviewed\n", "status: draft\n")
    if declared:
        field = f"- name: '{declared}'\n  type: INTEGER\n  nullable: true\n  meaning: A test.\n"
        entity = root / "physical/entities/invoice_line.yaml"
        _edit(entity, "relationships:\n", f"{field}relationships:\n")
    return root


def _with_predicate(tmp_path: Path, predicate: str, declared: str = "") -> Path:
    root = _model(tmp_path, declared)
    entity = "- entity: invoice_line\n"
    _edit(root / LAYER, entity, f"{entity}  default_filters: [odd]\n")
    concept = f"- id: odd\n  meaning: A test filter.\n  predicate: '{predicate}'\n"
    _edit(root / LAYER, "concepts:\n", f"concepts:\n{concept}")
    return root


def _lines(root: Path) -> list[str]:
    """The findings of the stage, each as `fact check` prints it, without its place."""
    stage = next(s for s in run_gate(root).stages if s.name == "layers")
    return [str(issue).split(": ", 1)[1] for issue in stage.issues]


def _no_field(name: str, hint: str = "") -> str:
    return f"invoice_line.{name} is not a field{hint} [bad_expression] {FIELD_FIX}"


def _no_entity(name: str, hint: str = "") -> str:
    return f"'{name}' is not among the layer's entities{hint} [outside_layer] {ENTITY_FIX}"


@pytest.mark.parametrize(
    ("predicate", "lines"),
    [
        ("invoice_line.Quantity/2 = invoice_line.UnitPrice", [_no_field("Quantity/2", HINT)]),
        ("invoice_line.Quantity-1 = invoice_line.UnitPrice", [_no_field("Quantity-1", HINT)]),
        ("invoice_line.UnitPrice = invoice_line.Quantity/2", [_no_field("Quantity/2", HINT)]),
        (
            "invoice_line.Quantity/2 = invoice_line.UnitPrice*2",
            [_no_field("Quantity/2", HINT), _no_field("UnitPrice*2", HINT)],
        ),
        (
            "invoice_line.Quantity||invoice_line.TrackId = invoice_line.UnitPrice",
            [_no_field("Quantity||invoice_line.TrackId", HINT)],
        ),
        (
            "invoice_line.Quantity/2 = invoice_line.UnitPrice "
            "AND invoice_line.Quantity = invoice_line.TrackId",
            [_no_field("Quantity/2", HINT)],
        ),
        ("invoice_line.Quantity/2 = track.UnitPrice", [_no_field("Quantity/2", HINT)]),
        ("invoice_line.UnitPrice = 2*invoice_line.Quantity", [_no_entity("2*invoice_line", HINT)]),
        ("invoice_line.UnitPrice = -invoice_line.Quantity", [_no_entity("-invoice_line", HINT)]),
        # the rule asks only whether the text reads as an expression: a comment, an exponent, a
        # comparison and a number with a point in front of the entity
        ("invoice_line.Quantity--1 = invoice_line.UnitPrice", [_no_field("Quantity--1", HINT)]),
        (
            "invoice_line.Quantity*1e-5 = invoice_line.UnitPrice",
            [_no_field("Quantity*1e-5", HINT)],
        ),
        ("invoice_line.Quantity>1 = invoice_line.UnitPrice", [_no_field("Quantity>1", HINT)]),
        ("2.5*invoice_line.Quantity = invoice_line.UnitPrice", [_no_entity("2", HINT)]),
    ],
)
def test_a_text_that_would_pass_as_an_expression_says_how_to_write_one(
    tmp_path: Path, predicate: str, lines: list[str]
) -> None:
    assert _lines(_with_predicate(tmp_path, predicate)) == lines


@pytest.mark.parametrize(
    ("predicate", "lines"),
    [
        ("invoice_line.Nope = invoice_line.UnitPrice", [_no_field("Nope")]),
        ("invoice_line.Nope/2 = invoice_line.UnitPrice", [_no_field("Nope/2")]),
        ("invoice_line.Nope / 2 = invoice_line.UnitPrice", [_no_field("Nope")]),
        (
            "invoice_line.Quantity/2 = invoice_line.s.x",
            [_no_field("Quantity/2"), _no_field("s.x")],
        ),
        ("invoice_line.UnitPrice = 2*nowhere.Quantity", [_no_entity("2*nowhere")]),
        (
            "invoice_line.Quantity/2 = invoice_line.UnitPrice "
            "AND invoice_line.Nope = invoice_line.TrackId",
            [_no_field("Quantity/2"), _no_field("Nope")],
        ),
        (
            "invoice_line.Quantity/2 = `invoice_line`.UnitPrice",
            [_no_field("Quantity/2"), _no_entity("`invoice_line`")],
        ),
    ],
)
def test_a_text_that_is_refused_as_an_expression_too_gets_no_hint(
    tmp_path: Path, predicate: str, lines: list[str]
) -> None:
    assert sorted(_lines(_with_predicate(tmp_path, predicate))) == sorted(lines)


@pytest.mark.parametrize(
    ("side", "entity"),
    [
        ("describe.x", "describe"),  # sqlglot reads it without end
        ("--invoice_line.Quantity", "--invoice_line"),  # a comment and nothing else
        ("comment.x", "comment"),  # a statement sqlglot does not know, with a warning
    ],
)
def test_a_name_that_sqlglot_fails_on_is_refused_as_before(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, side: str, entity: str
) -> None:
    root = _with_predicate(tmp_path, f"{side} = invoice_line.UnitPrice")
    assert _lines(root) == [_no_entity(entity)]
    assert not caplog.records


@pytest.mark.parametrize(
    ("predicate", "declared", "lines"),
    [
        ("invoice_line.Quantity/2 = invoice_line.UnitPrice", "Quantity/2", []),
        (
            "invoice_line.Quantity/2 = invoice_line.UnitPrice*2",
            "Quantity/2",
            [_no_field("UnitPrice*2", HINT)],
        ),
        ("invoice_line.unit-1 = invoice_line.Quantity/2", "unit-1", [_no_field("Quantity/2")]),
    ],
)
def test_a_declared_field_with_an_operator_in_its_name(
    tmp_path: Path, predicate: str, declared: str, lines: list[str]
) -> None:
    assert _lines(_with_predicate(tmp_path, predicate, declared)) == lines


@pytest.mark.parametrize(
    "predicate",
    [
        "invoice_line.Quantity / 2 = invoice_line.UnitPrice",
        "invoice_line.Quantity/2=invoice_line.UnitPrice",
        'invoice_line."Quantity"/2 = invoice_line.UnitPrice',
    ],
)
def test_a_text_that_is_an_expression_passes(tmp_path: Path, predicate: str) -> None:
    assert _lines(_with_predicate(tmp_path, predicate)) == []


def test_the_expression_of_a_measure_gets_the_hint_too(tmp_path: Path) -> None:
    root = _model(tmp_path)
    old = "expression: invoice_line.UnitPrice * invoice_line.Quantity"
    _edit(root / LAYER, old, "expression: invoice_line.Quantity/2 = invoice_line.UnitPrice")
    assert _lines(root) == [_no_field("Quantity/2", HINT)]


def test_fact_check_prints_the_whole_line(tmp_path: Path) -> None:
    root = _with_predicate(tmp_path, "invoice_line.Quantity/2 = invoice_line.UnitPrice")
    result = CliRunner().invoke(app, ["check", "--root", str(root)])
    assert result.exit_code == 1
    lines = [line.strip() for line in result.output.splitlines()]
    assert f"{LAYER}:25:3: {_no_field('Quantity/2', HINT)}" in lines
    assert "gate: fail" in result.output
