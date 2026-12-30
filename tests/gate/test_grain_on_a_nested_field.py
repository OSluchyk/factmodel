"""A measure names a nested field in its grain, and in a rollup, by its path (D-077).

The model is the hard case ``layer-rows-all-versions`` with two nested fields in ``areas``,
``ctx.user_id`` and ``ctx.since``, and the first measure of its layer.
"""

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.gate.runner import run_gate

CASE = Path(__file__).resolve().parents[1] / "fixtures/hard-cases/layer-rows-all-versions"
ENTITY = "physical/entities/areas.yaml"
LAYER = "semantic/area-history/layer.yaml"
PATHS = ["ctx.user_id", "ctx.since"]
FLAT = ["area_code", "valid_from"]
BY_PATH = "the nested field of that name is written by its path, 'ctx.user_id'"


def _change(root: Path, rel: str, change: Callable[[dict[str, Any]], Any]) -> None:
    path = root / rel
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(doc)
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def _model(tmp_path: Path, grain: list[str], unique: list[list[str]] | None = None) -> Path:
    root = tmp_path / "model"
    shutil.copytree(CASE, root)

    def nest(doc: dict[str, Any]) -> None:
        for path in PATHS:
            name = path.rpartition(".")[2]
            field = {"name": name, "path": path, "type": "TEXT", "nullable": False}
            doc["fields"].append(field | {"meaning": "A nested field."})
        doc["keys"] |= {"primary": PATHS, "version_of": PATHS[:1]}
        if unique:
            doc["keys"]["unique"] = unique

    def first(doc: dict[str, Any]) -> None:
        del doc["measures"][1:]
        doc["measures"][0]["grain"]["fields"] = grain

    _change(root, ENTITY, nest)
    _change(root, LAYER, first)
    return root


def _measure(root: Path, **keys: Any) -> None:
    _change(root, LAYER, lambda doc: doc["measures"][0].update(keys))


def _fact(*args: str, code: int = 0) -> str:
    result = CliRunner().invoke(app, list(args))
    assert result.exit_code == code, result.output
    return result.output


def _found(root: Path) -> list[tuple[str, str, str]]:
    stages = run_gate(root).stages
    return [(i.stage, i.code, i.message) for stage in stages for i in stage.issues]


def test_a_grain_of_the_nested_key_passes_every_stage(tmp_path: Path) -> None:
    root = _model(tmp_path, PATHS)
    output = _fact("check", "--root", str(root))
    assert "gate: pass" in output
    assert "names a version" not in output


def test_a_grain_that_holds_no_nested_key_fails(tmp_path: Path) -> None:
    root = _model(tmp_path, ["area_title"])
    output = " ".join(_fact("check", "--root", str(root), code=1).split())
    assert "version_grain" in output and "which are: (ctx.user_id, ctx.since)" in output
    assert "names a version" not in output


@pytest.mark.parametrize(
    ("grain", "passes"), [(PATHS, True), (FLAT, True), (["area_title"], False), (PATHS[:1], False)]
)
def test_either_of_a_nested_and_a_flat_key_names_a_version(
    tmp_path: Path, grain: list[str], passes: bool
) -> None:
    root = _model(tmp_path, grain, unique=[FLAT])
    declared = "(ctx.user_id, ctx.since) or (area_code, valid_from)"
    message = f"the grain of 'rows-kept' holds no declared key of 'areas', which are: {declared}"
    assert _found(root) == ([] if passes else [("layers", "version_grain", message)])


@pytest.mark.parametrize(
    ("name", "said"),
    [
        ("ctx.nope", "entity 'areas' has no field 'ctx.nope'"),
        ("user_id", f"entity 'areas' has no field 'user_id'; {BY_PATH}"),
    ],
)
def test_a_name_that_is_no_field_is_found_in_the_grain_and_in_a_rollup(
    tmp_path: Path, name: str, said: str
) -> None:
    missing = ("references", "missing_field", said)
    assert _found(_model(tmp_path / "grain", [*PATHS, name])) == [missing]
    root = _model(tmp_path / "rollup", PATHS)
    _measure(root, rollups=[{"hierarchy": "areas.parent", "field": name}])
    assert _found(root) == [missing]


def test_a_rollup_names_its_field_as_the_grain_does(tmp_path: Path) -> None:
    root = _model(tmp_path, FLAT, unique=[FLAT])
    _measure(root, rollups=[{"hierarchy": "areas.parent", "field": "ctx.user_id"}])
    message = "rollup field 'ctx.user_id' is not a grain field"
    assert ("layers", "bad_rollup", message) in _found(root)
    _measure(root, grain={"entity": "areas", "fields": [*FLAT, "ctx.user_id"]})
    assert [m for stage, _, m in _found(root) if stage != "layers"] == []
    assert not [m for _, _, m in _found(root) if "rollup field" in m]


def test_a_values_table_still_takes_no_path(tmp_path: Path) -> None:
    root = _model(tmp_path, PATHS)
    table = {"entity": "areas", "columns": ["ctx.user_id"]}
    concept = {"id": "users", "meaning": "Users.", "values_table": table}
    _change(root, LAYER, lambda doc: doc["concepts"].append(concept))
    found = _found(root)
    assert found and {stage for stage, _, _ in found} == {"schema"}
    assert all("ctx.user_id" in message for _, _, message in found)
    _change(root, LAYER, lambda doc: doc["concepts"].pop())
    assert _found(root) == []  # nothing but the column was wrong


def test_the_lookup_and_the_ossie_export_write_the_path(tmp_path: Path) -> None:
    root = _model(tmp_path, PATHS)
    shown = _fact("lookup", "--root", str(root), "--layer", "area-history")
    assert "at areas(ctx.user_id, ctx.since)" in shown
    out = tmp_path / "out"
    where = ("--root", str(root), "--layer", "area-history", "--out", str(out))
    _fact("export", "--target", "ossie", *where)
    texts = [p.read_text(encoding="utf-8") for p in out.rglob("*.yaml")]
    (metric,) = [m for t in texts for m in yaml.safe_load(t)["semantic_model"][0]["metrics"]]
    data = json.loads(metric["custom_extensions"][0]["data"])
    assert data["factmodel"]["grain"] == {"entity": "areas", "fields": PATHS}
