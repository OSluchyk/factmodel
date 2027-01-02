"""A predicate or an expression in the equality form that YAML ends with a line end, as a block
(``predicate: |``) does: the gate and both exports read its fields as on one line."""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app

CHINOOK = Path(__file__).resolve().parents[2] / "examples" / "chinook"
LAYER = "semantic/customer-purchases/layer.yaml"
FIELD = "  type: INTEGER\n  nullable: true\n  meaning: A test field.\n"
UNIT = f"- name: unit-1\n{FIELD}"
NESTED = (
    "- name: s\n  type: STRUCT<x INTEGER>\n  nullable: true\n  meaning: A test field.\n"
    f"- name: x\n  path: s.x\n{FIELD}"
)
PRICE = "invoice_line.Quantity = invoice_line.UnitPrice"
TWO = f"{PRICE} AND invoice_line.TrackId = invoice_line.Quantity"
# the text on one line, and the fields it needs beside those of the example
FORMS = {
    "plain": (PRICE, ""),
    "two": (TWO, ""),
    "hyphen-last": ("invoice_line.UnitPrice = invoice_line.unit-1", UNIT),
    "hyphen-first": ("invoice_line.unit-1 = invoice_line.UnitPrice", UNIT),
    "nested": ("invoice_line.UnitPrice = invoice_line.s.x", NESTED),
}


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _model(root: Path, value: str, fields: str = "", measure: bool = False) -> Path:
    """Chinook with a draft layer, where a default filter or a measure has the YAML value."""
    shutil.copytree(CHINOOK, root)
    layer = root / LAYER
    _edit(layer, "status: reviewed\n", "status: draft\n")
    if measure:
        old = "  expression: invoice_line.Quantity\n  aggregation: sum"
        _edit(layer, old, f"  expression: {value}\n  aggregation: sum")
    else:
        entity = "- entity: invoice_line\n"
        _edit(layer, entity, f"{entity}  default_filters: [odd]\n")
        concept = f"- id: odd\n  meaning: A test filter.\n  predicate: {value}\n"
        _edit(layer, "concepts:\n", f"concepts:\n{concept}")
    if fields:
        entity_file = root / "physical/entities/invoice_line.yaml"
        _edit(entity_file, "relationships:\n", f"{fields}relationships:\n")
    return root


def _check(root: Path) -> tuple[int, str]:
    result = CliRunner().invoke(app, ["check", "--root", str(root)])
    return result.exit_code, result.output


def _export(root: Path, target: str) -> dict[str, bytes]:
    out = root.with_name(f"{root.name}-{target}")
    args = ["export", "--target", target, "--layer", "customer-purchases"]
    result = CliRunner().invoke(app, [*args, "--root", str(root), "--out", str(out)])
    assert result.exit_code == 0, result.output
    files = (path for path in sorted(out.rglob("*")) if path.is_file())
    written = {str(path.relative_to(out)): path.read_bytes() for path in files}
    assert written["EXPORT_NOTES.md"]
    assert any(text for name, text in written.items() if name.endswith((".yaml", ".yml")))
    return written


def _same_exports(line: Path, block: Path, filters: int) -> None:
    """The Ossie files are equal. The dbt files are too, but for the line end that the text of
    each filter keeps."""
    assert _export(block, "ossie") == _export(line, "ossie")
    one_line, in_block = _export(line, "dbt"), _export(block, "dbt")
    assert sum(text.count(b'}}\\n"') for text in in_block.values()) == filters
    assert {name: text.replace(b'}}\\n"', b'}}"') for name, text in in_block.items()} == one_line


@pytest.mark.parametrize("form", FORMS)
def test_a_predicate_in_a_block_is_the_one_on_one_line(form: str, tmp_path: Path) -> None:
    text, fields = FORMS[form]
    line = _model(tmp_path / "line", text, fields)
    block = _model(tmp_path / "block", f"|\n    {text}", fields)
    for root in (line, block):
        code, output = _check(root)
        assert code == 0, output
        assert "gate: pass" in output
    _same_exports(line, block, 2)


@pytest.mark.parametrize("way", ["folded", "quoted", "crlf"])
def test_every_way_to_write_the_line_end_reads_alike(way: str, tmp_path: Path) -> None:
    value = {"folded": f">\n    {PRICE}", "quoted": f'"{PRICE}\\n"', "crlf": f"|\n    {PRICE}"}
    line = _model(tmp_path / "line", PRICE)
    block = _model(tmp_path / "block", value[way])
    if way == "crlf":
        layer = block / LAYER
        layer.write_bytes(layer.read_bytes().replace(b"\n", b"\r\n"))
    code, output = _check(block)
    assert code == 0, output
    _same_exports(line, block, 2)


def test_a_measure_in_a_block_is_the_one_on_one_line(tmp_path: Path) -> None:
    text = "invoice_line.UnitPrice = invoice_line.Quantity"
    line = _model(tmp_path / "line", text, measure=True)
    block = _model(tmp_path / "block", f"|\n    {text}", measure=True)
    code, output = _check(block)
    assert code == 0, output
    _same_exports(line, block, 0)


def test_a_finding_about_a_block_stands_on_one_line(tmp_path: Path) -> None:
    text = "invoice_line.Quantity = invoice_line.Nope"
    found = []
    for name, value in (("line", text), ("block", f"|\n    {text}")):
        code, output = _check(_model(tmp_path / name, value))
        assert code == 1
        found.append([row.strip() for row in output.splitlines() if "is not a field" in row])
    assert found[0] == found[1]
    assert found[0] == [
        f"{LAYER}:25:3: invoice_line.Nope is not a field [bad_expression] (fix: write "
        "<entity>.<field> columns of the layer's entities (D-017 form))"
    ]


def test_a_space_at_the_end_is_still_read_as_sql(tmp_path: Path) -> None:
    text = "invoice_line.UnitPrice = invoice_line.unit-1 "
    code, output = _check(_model(tmp_path / "space", f'"{text}"', UNIT))
    assert code == 1
    assert "invoice_line.unit is not a field [bad_expression]" in output
