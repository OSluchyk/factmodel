"""A model file that is YAML that reads, with a value of another shape than its schema gives
under a key the reference checks walk, is reported by the ``schema`` stage with its file and
key. The loader does not raise for it, and the gate prints every stage and the verdict."""

import copy
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import inspect_model
from factmodel.repo import dump_yaml

ROOT = Path(__file__).resolve().parents[2]
runner = CliRunner()

LAYER = "semantic/employment-wages/layer.yaml"
ENTITY = "physical/entities/annual.yaml"
HAZARD = "registers/hazards/H-0001.yaml"
EVIDENCE = "evidence/documents.yaml"

# file, the keys down to the value, the value of the wrong shape
CASES: list[tuple[str, list[str | int], Any]] = [
    (LAYER, ["measures"], "none"),
    (LAYER, ["measures", 0], "employment"),
    (LAYER, ["measures", 0, "grain"], "one row"),
    (LAYER, ["measures", 0, "time"], "qtrly.qtr"),
    (LAYER, ["measures", 0, "hazards"], [{"id": "H-0001"}]),
    (LAYER, ["entities"], {"annual": "data"}),
    (LAYER, ["entities"], 5),
    (LAYER, ["joins"], [{"key": "annual.to-quarters"}]),
    (LAYER, ["concepts"], "none"),
    (LAYER, ["kind"], ["layer"]),
    (ENTITY, ["fields"], "none"),
    (ENTITY, ["fields", 0, "name"], ["area_fips"]),
    (ENTITY, ["relationships"], {"to-quarters": "qtrly"}),
    (ENTITY, ["relationships", 0], "to-quarters"),
    (ENTITY, ["id"], ["annual"]),
    (HAZARD, ["applies_to"], 5),
    (HAZARD, ["evidence"], "E-1"),
    (EVIDENCE, ["records"], 5),
    (EVIDENCE, ["records"], "none"),
]


@pytest.fixture(scope="module")
def model(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("shapes") / "qcew"
    shutil.copytree(ROOT / "examples" / "qcew", root, ignore=shutil.ignore_patterns("out"))
    return root


def _put(data: Any, keys: list[str | int], value: Any) -> None:
    node = data
    for key in keys[:-1]:
        node = node[key]
    node[keys[-1]] = value


@pytest.fixture
def changed(model: Path):
    """Write one changed file into the copy, and put the file back after the test."""
    kept: dict[Path, str] = {}

    def change(name: str, keys: list[str | int], value: Any) -> None:
        path = model / name
        kept.setdefault(path, path.read_text(encoding="utf-8"))
        data = copy.deepcopy(load(path).data)
        _put(data, keys, value)
        path.write_text(dump_yaml(data), encoding="utf-8")

    yield change
    for path, text in kept.items():
        path.write_text(text, encoding="utf-8")


def test_the_example_holds_the_files_and_keys_of_the_cases(model: Path) -> None:
    for name, keys, _ in CASES:
        node = load(model / name).data
        for key in keys[:-1]:
            node = node[key]  # raises when the example no longer has the place
    assert run_gate(model).passed


@pytest.mark.parametrize(("name", "keys", "value"), CASES, ids=str)
def test_a_value_of_the_wrong_shape_is_a_schema_finding(
    model: Path, changed, name: str, keys: list[str | int], value: Any
) -> None:
    changed(name, keys, value)
    result = inspect_model(model, report_not_read=True)  # does not raise
    said = [i for i in result.issues if i.stage == "schema" and i.file == name]
    assert said, [str(i) for i in result.issues]
    assert all(i.line >= 1 and i.hint for i in said)
    report = run_gate(model)
    assert "schema" in report.failed
    cli = runner.invoke(app, ["check", "--root", str(model)])
    assert isinstance(cli.exception, SystemExit) and cli.exit_code == 1, cli.output
    lines = cli.output.splitlines()
    assert lines[-1] == "gate: fail"
    assert any(line.startswith("FAIL  schema") for line in lines)
    # every stage has its line: none was cut off by the file
    stages = [line.split()[1] for line in lines if line[:4] in ("PASS", "FAIL", "SKIP")]
    assert stages == [stage.name for stage in report.stages]
    assert any(line.strip().startswith(f"{name}:") for line in lines)


def test_the_other_files_are_still_checked(model: Path, changed) -> None:
    # a second file with a reference that does not resolve is reported beside the first
    changed(LAYER, ["measures"], "none")
    changed(HAZARD, ["applies_to"], ["no-such-entity"])
    result = inspect_model(model, report_not_read=True)
    missing = [i for i in result.issues if i.code == "missing_entity"]
    assert [i.file for i in missing] == [HAZARD]


def test_a_file_that_fails_its_schema_and_walks_still_gives_its_references(
    model: Path, changed
) -> None:
    # the reference checks of a file are cut only where its shape cannot be walked
    changed(HAZARD, ["no_such_key"], 1)
    changed(HAZARD, ["applies_to"], ["no-such-entity"])
    result = inspect_model(model, report_not_read=True)
    codes = {(i.stage, i.code) for i in result.issues if i.file == HAZARD}
    assert codes == {("schema", "schema"), ("references", "missing_entity")}


SHAPES: list[Any] = ["none", 5, ["x"], {"x": 1}, [{"x": 1}], None]


@pytest.mark.parametrize("name", [LAYER, ENTITY, HAZARD, EVIDENCE, "factmodel.yaml"])
def test_no_top_level_key_of_a_file_ends_the_loader(model: Path, changed, name: str) -> None:
    path = model / name
    text = path.read_text(encoding="utf-8")
    for key in load(path).data:
        for shape in SHAPES:
            changed(name, [key], shape)
            inspect_model(model, report_not_read=True)  # does not raise
            path.write_text(text, encoding="utf-8")


def test_a_defect_in_the_checks_of_a_file_that_fits_its_schema_is_not_hidden(
    model: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factmodel.model import loader

    def broken(self: Any, name: str, doc: Any) -> None:
        raise TypeError(name)

    monkeypatch.setattr(loader._Checker, "_file", broken)
    with pytest.raises(TypeError):
        inspect_model(model)
