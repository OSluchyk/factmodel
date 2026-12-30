"""D-077: a rollup probe reads a nested field of the grain by its path, one segment at a time,
and is written only for a dialect that reads nested paths."""

import shutil
from pathlib import Path
from typing import Any

import pytest
import sqlglot
import yaml
from sqlglot import exp
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.probes import nested_dialects

CASE = Path(__file__).resolve().parents[1] / "fixtures/hard-cases/layer-minimal"
LAYER = "semantic/employment/layer.yaml"
FACT = "areas.in-state"
PREFIX = "SUBSTR(areas.area_code, 1, 2) = areas.area_code AND LENGTH(areas.area_code) > 2"
PROBE = "probes/rollup-employment-areas-in-state.yaml"


def _nested(name: str) -> dict[str, Any]:
    field = {"name": name, "path": f"ctx.{name}", "type": "TEXT", "nullable": False}
    return field | {"meaning": "A nested field."}


def _model(
    tmp_path: Path, engine: str, fields: list[str], field: str, join: str = PREFIX, also: int = 0
) -> Path:
    """``layer-minimal`` on ``engine``, with nested fields and a rollup of ``employment``."""
    root = tmp_path / "model"
    shutil.copytree(CASE, root)
    for path in root.rglob("*.yaml"):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        if doc["kind"] == "source":
            doc["engine"] = engine
        elif doc["kind"] == "entity" and doc["id"] == "employment":
            doc["fields"] += [_nested("code"), _nested("period")]
        elif doc["kind"] == "entity" and doc["id"] == "areas":
            doc["fields"] += [_nested("code"), _nested("parent")]
            hierarchy = {"key": "in-state", "to": "areas", "join": join, "meaning": "The state."}
            hierarchy |= {"mechanism": "derivation", "cardinality": "many_to_one"}
            doc.setdefault("relationships", []).append(hierarchy | {"evidence": ["ev-confirmed"]})
        elif doc["kind"] == "layer":
            measure = next(m for m in doc["measures"] if m["id"] == "employment")
            measure["grain"]["fields"] = fields
            measure["rollups"] = [{"hierarchy": FACT, "field": field}]
            doc["measures"] += [measure | {"id": f"again-{i}"} for i in range(also)]
        else:
            continue
        path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return root


def _fact(*args: str) -> str:
    result = CliRunner().invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result.output


def _join_and_keys(root: Path) -> tuple[str, list[str]]:
    """The condition between a child and its parent and the keys of the parent, in the probe
    file as it is written."""
    doc = yaml.safe_load((root / PROBE).read_text(encoding="utf-8"))
    tree = sqlglot.parse_one(doc["sql"], dialect="bigquery")
    assert not [i.name for i in tree.find_all(exp.Identifier) if "." in i.name]
    (join,), (group,) = tree.find_all(exp.Join), tree.find_all(exp.Group)
    assert "duckdb" in doc["unsupported_on_dialect"]
    assert "bigquery" not in doc["unsupported_on_dialect"]
    return (
        join.args["on"].sql(dialect="bigquery"),
        [key.sql(dialect="bigquery") for key in group.expressions],
    )


def test_the_probe_reads_each_path_as_segments(tmp_path: Path) -> None:
    assert "bigquery" in nested_dialects()
    root = _model(tmp_path, "bigquery", ["ctx.code", "ctx.period", "year"], "ctx.code")
    _fact("probe", "generate", "--root", str(root))
    on, keys = _join_and_keys(root)
    assert on == (
        "(SUBSTRING(`c`.`ctx`.`code`, 1, 2) = `p`.`ctx`.`code`"
        " AND LENGTH(`c`.`ctx`.`code`) > 2)"
        " AND `c`.`ctx`.`period` = `p`.`ctx`.`period` AND `c`.`year` = `p`.`year`"
    )
    assert keys == ["`p`.`ctx`.`code`", "`p`.`ctx`.`period`", "`p`.`year`"]
    _fact("project", "--root", str(root))
    assert "gate: pass" in _fact("check", "--root", str(root))


@pytest.mark.parametrize(
    ("fields", "field"),
    [(["area_code", "ctx.period"], "area_code"), (["ctx.code", "year"], "ctx.code")],
)
def test_one_nested_field_of_the_grain_is_enough(
    tmp_path: Path, fields: list[str], field: str
) -> None:
    root = _model(tmp_path, "bigquery", fields, field)
    _fact("probe", "generate", "--root", str(root))
    _, keys = _join_and_keys(root)
    assert keys == [f"`p`.`{f.replace('.', '`.`')}`" for f in fields]


SAME = (
    "the hierarchy holds a code against itself once the one grain field of a rollup stands for "
    "both the parent and the child, so each parent would be compared with itself"
)


def _two(*fields: str) -> str:
    return (
        f"the hierarchy reads more than one field of areas ({', '.join(fields)}), so the one grain "
        "field of a rollup cannot stand for both the parent and the child"
    )


@pytest.mark.parametrize("engine", ["bigquery", "duckdb"])
@pytest.mark.parametrize(
    ("join", "fields", "field", "reason"),
    [
        (
            "areas.ctx.parent = areas.ctx.code",
            ["ctx.code", "year"],
            "ctx.code",
            _two("ctx.code", "ctx.parent"),
        ),
        (
            "areas.ctx.parent = areas.ctx.code",
            ["area_code", "year"],
            "area_code",
            _two("ctx.code", "ctx.parent"),
        ),
        ("areas.ctx.code = areas.ctx.code", ["ctx.code", "year"], "ctx.code", SAME),
        (
            "areas.area_title = areas.area_code",
            ["ctx.code", "year"],
            "ctx.code",
            _two("area_code", "area_title"),
        ),
        ("areas.area_code = areas.area_code", ["area_code", "ctx.period"], "area_code", SAME),
    ],
)
def test_a_hierarchy_that_one_field_cannot_stand_for_is_skipped_once(
    tmp_path: Path, engine: str, join: str, fields: list[str], field: str, reason: str
) -> None:
    """A path follows the rule of a top-level field: such a probe would join a row to itself."""
    root = _model(tmp_path, engine, fields, field, join, also=1)
    output = _fact("probe", "generate", "--root", str(root))
    lines = [x for x in output.splitlines() if x.startswith(f"  skipped {FACT}: ")]
    assert lines == [f"  skipped {FACT}: {reason}"]
    assert not list((root / "probes").glob("rollup-*"))
    _fact("project", "--root", str(root))
    assert "gate: pass" in _fact("check", "--root", str(root))


@pytest.mark.parametrize("engine", ["duckdb", "sqlite", "postgres"])
@pytest.mark.parametrize(
    ("fields", "field"),
    [(["ctx.code", "year"], "ctx.code"), (["area_code", "ctx.period"], "area_code")],
)
def test_the_hierarchy_is_skipped_with_a_reason_on_any_other_dialect(
    tmp_path: Path, engine: str, fields: list[str], field: str
) -> None:
    root = _model(tmp_path, engine, fields, field, also=1)
    output = _fact("probe", "generate", "--root", str(root))
    assert output.count(f"{FACT}: nested field on this dialect") == 1
    assert not list((root / "probes").glob("rollup-*"))
    _fact("project", "--root", str(root))
    assert "gate: pass" in _fact("check", "--root", str(root))


def test_a_grain_of_top_level_fields_is_written_for_every_dialect(tmp_path: Path) -> None:
    root = _model(tmp_path, "duckdb", ["area_code", "year"], "area_code")
    _fact("probe", "generate", "--root", str(root))
    doc = yaml.safe_load((root / PROBE).read_text(encoding="utf-8"))
    assert "unsupported_on_dialect" not in doc


@pytest.mark.parametrize("engine", ["bigquery", "duckdb"])
def test_a_probe_written_by_hand_is_kept(tmp_path: Path, engine: str) -> None:
    join = "areas.area_title = areas.area_code" if engine == "bigquery" else PREFIX
    root = _model(tmp_path, engine, ["ctx.code", "year"], "ctx.code", join)
    path = root / PROBE
    path.parent.mkdir(exist_ok=True)
    doc = {"kind": "probe", "id": path.stem, "probe_kind": "rollup", "entity": "employment"}
    doc |= {"fact": FACT, "dialect": engine, "sql": "SELECT 0 AS beyond"}
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    output = _fact("probe", "generate", "--root", str(root))
    assert f"  kept {PROBE}: written by hand" in output
    assert f"skipped {FACT}" not in output


@pytest.mark.parametrize("fields", [["area_code", "year"], ["ctx.code", "year"]])
def test_a_nested_first_period_does_not_hide_the_reason(tmp_path: Path, fields: list[str]) -> None:
    """It stops the probes of the relationship; the rollup has none on any dialect."""
    join = "SUBSTR(areas.area_title, 1, 2) = areas.area_code"
    root = _model(tmp_path, "duckdb", fields, fields[0])
    areas = root / "physical/entities/areas.yaml"
    doc = yaml.safe_load(areas.read_text(encoding="utf-8"))
    rel = next(r for r in doc["relationships"] if r["key"] == "in-state")
    rel |= {"join": join, "first_period": "ctx.parent"}
    areas.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    output = _fact("probe", "generate", "--root", str(root))
    lines = [x for x in output.splitlines() if x.startswith(f"  skipped {FACT}: ")]
    reasons = [_two("area_code", "area_title")]
    if fields[0] == "area_code":  # no path in the join or the grain: two lines, as before D-077
        reasons.insert(0, "nested field on this dialect")
    assert lines == [f"  skipped {FACT}: {reason}" for reason in reasons]


@pytest.mark.parametrize("engine", ["duckdb", "bigquery"])
def test_a_hierarchy_of_another_source_has_its_own_reason(tmp_path: Path, engine: str) -> None:
    """The measure is on ``engine`` and the hierarchy on the other one. The reason of the rollup
    is not about the dialect, so it stands whichever of the two reads paths."""
    join = "areas.ctx.parent = areas.ctx.code"
    root = _model(tmp_path, engine, ["area_code", "year"], "area_code", join)
    other = "bigquery" if engine == "duckdb" else "duckdb"
    source = yaml.safe_load((root / "sources/stats-db.yaml").read_text(encoding="utf-8"))
    source |= {"id": "lake", "engine": other}
    (root / "sources/lake.yaml").write_text(yaml.safe_dump(source), encoding="utf-8")
    areas = root / "physical/entities/areas.yaml"
    text = areas.read_text(encoding="utf-8")
    areas.write_text(text.replace("source: stats-db", "source: lake"), encoding="utf-8")
    output = _fact("probe", "generate", "--root", str(root))
    lines = [x for x in output.splitlines() if x.startswith(f"  skipped {FACT}: ")]
    assert lines == [f"  skipped {FACT}: {_two('ctx.code', 'ctx.parent')}"]


def test_a_quoted_name_with_a_dot_is_no_path(tmp_path: Path) -> None:
    """In an expression the name is one field, so a grain of top-level fields keeps its probe."""
    name = 'areas."ctx.code"'
    join = f"SUBSTR({name}, 1, 2) = {name} AND LENGTH({name}) > 2"
    root = _model(tmp_path, "duckdb", ["area_code", "year"], "area_code", join)
    _fact("probe", "generate", "--root", str(root))
    assert (root / PROBE).is_file()


def test_the_file_of_a_removed_rollup_is_named_with_its_own_reason(tmp_path: Path) -> None:
    root = _model(tmp_path, "duckdb", ["area_code", "year"], "area_code")
    _fact("probe", "generate", "--root", str(root))
    areas = root / "physical/entities/areas.yaml"
    doc = yaml.safe_load(areas.read_text(encoding="utf-8"))
    rel = next(r for r in doc["relationships"] if r["key"] == "in-state")
    rel["join"] = "areas.ctx.parent = areas.ctx.code"
    areas.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    output = _fact("probe", "generate", "--root", str(root))
    assert f"  removed {PROBE}: {_two('ctx.code', 'ctx.parent')}" in output.splitlines()


def test_a_probe_written_by_hand_leaves_the_line_of_the_relationship(tmp_path: Path) -> None:
    join = "areas.ctx.parent = areas.ctx.code"
    root = _model(tmp_path, "duckdb", ["area_code", "year"], "area_code", join)
    path = root / PROBE
    path.parent.mkdir(exist_ok=True)
    doc = {"kind": "probe", "id": path.stem, "probe_kind": "rollup", "entity": "employment"}
    doc |= {"fact": FACT, "dialect": "duckdb", "sql": "SELECT 0 AS beyond"}
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    output = _fact("probe", "generate", "--root", str(root))
    lines = [x for x in output.splitlines() if x.startswith(f"  skipped {FACT}: ")]
    assert lines == [f"  skipped {FACT}: nested field on this dialect"]
