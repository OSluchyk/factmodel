"""Exporters: both examples to dbt (validated with dbt parse when dbt-core is installed)
and to Apache Ossie (structural tests against the pinned core specifications, 0.1.1 by default
and 0.2.0.dev0)."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import sqlglot
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.export import dbt, ossie
from factmodel.io.yaml_strict import loads
from factmodel.model.loader import load_model

ROOT = Path(__file__).resolve().parents[2]
LAYERS = {"qcew": "employment-wages", "chinook": "customer-purchases"}
runner = CliRunner()
TIME_SPINE = """models:
  - name: metricflow_time_spine
    time_spine:
      standard_granularity_column: date_day
    columns:
      - name: date_day
        granularity: day
"""


def _model(example: str):  # type: ignore[no-untyped-def]
    return load_model(ROOT / "examples" / example)


@pytest.mark.parametrize("example", sorted(LAYERS))
def test_dbt_export_shape(example: str) -> None:
    model, layer = _model(example), LAYERS[example]
    result = dbt.export(model, layer)
    doc = loads(result.files[f"{layer}.yml"], "x").data
    names = {m["name"] for m in doc["semantic_models"]}
    assert names == {e.entity.replace("-", "_") for e in model.layers[layer].entities}
    for sm in doc["semantic_models"]:
        assert sm["config"]["meta"]["factmodel_evidence_status"] in ("confirmed", "inferred")
    metrics = {m["name"]: m for m in doc["metrics"]}
    if example == "qcew":
        # the rules of a measure are its filter (D-038): no value on N and on '-'
        code = "{{ Dimension('qtrly__disclosure_code') }}"
        assert metrics["employment_month3"]["filter"] == (
            f"CASE WHEN {code} = 'N' THEN 0 WHEN {code} = '-' THEN 0 ELSE 1 END = 1"
        )
        # an N row keeps its count of establishments, a '-' row has none
        only_dash = f"CASE WHEN {code} = '-' THEN 0 ELSE 1 END = 1"
        assert metrics["establishments"]["filter"] == only_dash
        assert "filter" not in metrics["suppressed_cells"]  # a counter reads every row
        assert "annual_employment" not in metrics  # read at its grain: no metric
        derived = metrics["avg_weekly_wage"]  # a formula over exported metrics (M3 answer Q4)
        assert derived["type"] == "derived"
        assert derived["type_params"]["expr"] == "total_wages / employment_avg / 13"
        assert "filter" not in derived and "factmodel_no_value_when" in derived["config"]["meta"]
        assert not any(w.startswith("measure avg_weekly_wage") for w in result.warnings)
        assert any("annual_employment: aggregation none" in w for w in result.warnings)
        assert any("level_matrix: a values table" in w for w in result.warnings)
        assert any("distinct_areas" in w for w in result.warnings)
    else:
        assert set(metrics) == {"revenue", "tracks_bought", "customers_active"}
        assert result.warnings == []


@pytest.mark.skipif(shutil.which("dbt") is None, reason="dbt-core not installed")
@pytest.mark.parametrize("example", sorted(LAYERS))
def test_dbt_parse_accepts_the_export(example: str, tmp_path: Path) -> None:
    model, layer = _model(example), LAYERS[example]
    project = tmp_path / "project"
    (project / "models").mkdir(parents=True)
    (project / "dbt_project.yml").write_text(
        "name: fm\nversion: '1.0'\nconfig-version: 2\nprofile: fm\nmodel-paths: [models]\n"
    )
    (project / "profiles.yml").write_text(
        "fm:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n"
        f"      path: {tmp_path / 'x.duckdb'}\n"
    )
    for item in model.layers[layer].entities:
        (project / "models" / f"{item.entity}.sql").write_text("select 1 as x\n")
    (project / "models" / "metricflow_time_spine.sql").write_text(
        "select cast('2024-01-01' as date) as date_day\n"
    )
    (project / "models" / "time_spine.yml").write_text(TIME_SPINE)
    for name, text in dbt.export(model, layer).files.items():
        (project / "models" / name).write_text(text)
    env = {**os.environ, "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DO_NOT_TRACK": "1"}
    args = ["dbt", "parse", "--no-version-check", "--project-dir", str(project)]
    done = subprocess.run(
        [*args, "--profiles-dir", str(project)], capture_output=True, text=True, env=env
    )
    assert done.returncode == 0, done.stdout[-2000:]
    manifest = json.loads((project / "target" / "semantic_manifest.json").read_text())
    exported = loads(dbt.export(model, layer).files[f"{layer}.yml"], "x").data
    assert len(manifest["metrics"]) == len(exported["metrics"])
    assert len(manifest["semantic_models"]) == len(exported["semantic_models"])


# the keys each pinned Ossie core specification names (both read 2026-10-27)
COMMON_KEYS = {
    "dataset": {"name", "source", "primary_key", "unique_keys", "description", "fields"}
    | {"ai_context", "custom_extensions"},
    "field": {"name", "expression", "dimension", "label", "description"}
    | {"ai_context", "custom_extensions"},
    "relationship": {"name", "from", "to", "from_columns", "to_columns", "ai_context"}
    | {"custom_extensions"},
    "metric": {"name", "expression", "description", "ai_context", "custom_extensions"},
}
MODEL_KEYS = {"name", "description", "ai_context", "datasets", "relationships", "metrics"}
MODEL_KEYS |= {"custom_extensions"}
NAMED = {
    "0.1.1": {**COMMON_KEYS, "model": MODEL_KEYS},
    "0.2.0.dev0": {
        "model": MODEL_KEYS | {"version"},
        "dataset": COMMON_KEYS["dataset"] | {"metrics"},
        "field": COMMON_KEYS["field"] | {"datatype"},
        "relationship": COMMON_KEYS["relationship"],
        "metric": COMMON_KEYS["metric"] | {"datatype"},
    },
}
DATATYPES = {"String", "Integer", "Decimal", "Float", "Boolean", "Date", "Time", "DateTime"}
DATATYPES |= {"DateTimeTz", "Opaque"}
# 0.1.1 enumerations; the sqlglot dialect each one is parsed with
DIALECTS_011 = {"ANSI_SQL": None, "SNOWFLAKE": "snowflake", "DATABRICKS": "databricks"}
VENDORS_011 = {"COMMON", "SNOWFLAKE", "SALESFORCE", "DBT", "DATABRICKS", "GOODDATA"}


def _vendor(node: dict[str, object], version: str) -> dict[str, object]:
    (extension,) = node["custom_extensions"]  # type: ignore[misc]
    data: dict[str, object] = json.loads(extension["data"])
    if version == "0.1.1":
        assert extension["vendor_name"] in VENDORS_011
        return data[ossie.VENDOR]  # type: ignore[return-value]
    assert extension["vendor_name"] == ossie.VENDOR
    return data


def _read(version: str, dialect: str) -> str | None:
    if version == "0.1.1":
        assert dialect in DIALECTS_011
        return DIALECTS_011[dialect]
    return dialect


@pytest.mark.parametrize("version", sorted(ossie.SPECS))
@pytest.mark.parametrize("example", sorted(LAYERS))
def test_ossie_export_uses_only_the_pinned_structure(example: str, version: str) -> None:
    model, layer = _model(example), LAYERS[example]
    result = ossie.export(model, layer, version)
    named = NAMED[version]
    doc = loads(result.files[f"{layer}.ossie.yaml"], "x").data
    if version == "0.1.1":
        assert set(doc) == {"semantic_model"}
        (doc,) = doc["semantic_model"]
        assert "version" not in doc
    else:
        assert "semantic_model" not in doc and doc["version"] == "0.2.0.dev0"
    assert set(doc) <= named["model"] and {"name", "datasets"} <= set(doc) and doc["datasets"]
    assert set(doc["ai_context"]) == {"instructions"}
    found = model.layers[layer]
    assert [d["name"] for d in doc["datasets"]] == [e.entity for e in found.entities]
    fields: dict[str, set[str]] = {}
    for dataset in doc["datasets"]:
        assert set(dataset) <= named["dataset"] and {"name", "source"} <= set(dataset)
        fields[dataset["name"]] = {f["name"] for f in dataset["fields"]}
        assert set(dataset["primary_key"]) <= fields[dataset["name"]]
        assert _vendor(dataset, version)["evidence_status"] in ("confirmed", "inferred")
        for field in dataset["fields"]:
            assert set(field) <= named["field"] and {"name", "expression"} <= set(field)
            assert set(field.get("dimension", {})) <= {"is_time"}
            assert field.get("datatype", "String") in DATATYPES
            for entry in field["expression"]["dialects"]:
                sqlglot.parse_one(entry["expression"], read=_read(version, entry["dialect"]))
    held = set()
    for rel in doc.get("relationships", []):
        assert set(rel) <= named["relationship"]
        assert len(rel["from_columns"]) == len(rel["to_columns"]) > 0
        assert set(rel["from_columns"]) <= fields[rel["from"]]
        assert set(rel["to_columns"]) <= fields[rel["to"]]
        held.add(rel["name"].replace("__", "."))
    assert held, "every example layer has an equality join"
    assert [m["name"] for m in doc["metrics"]] == [m.id for m in found.measures or []]
    for metric in doc["metrics"]:
        assert set(metric) <= named["metric"] and set(metric["expression"]) == {"dialects"}
        for entry in metric["expression"]["dialects"]:
            tree = sqlglot.parse_one(entry["expression"], read=_read(version, entry["dialect"]))
            for column in tree.find_all(sqlglot.exp.Column):  # model level: dataset.field
                assert column.name in fields[column.table], (metric["name"], column.sql())
        assert "aggregation" in _vendor(metric, version)
    extension = _vendor(doc, version)
    assert extension["layer_status"] == found.status
    instructions = doc["ai_context"]["instructions"]
    for concept in found.concepts or []:
        if concept.required:
            assert f"- {concept.id}:" in instructions
            assert concept.id in extension["required_concepts"]  # type: ignore[operator]
    joins_text = instructions.split("Untested by the equivalence corpus")[0]  # D-023 reasons
    for ref in found.joins or []:
        assert (ref in held) != (ref in joins_text)  # a key or text, never both or neither
    for hazard in found.hazards or []:
        assert f"Hazard {hazard}" in instructions
    assert "Evidence status:" in instructions
    spec = ossie.SPECS[version]
    assert any(spec.url in w and version in w for w in result.warnings)


def test_ossie_defaults_to_the_released_version(tmp_path: Path) -> None:
    assert ossie.DEFAULT_VERSION == "0.1.1"
    root = str(ROOT / "examples" / "chinook")
    base = ["export", "--root", root, "--target", "ossie", "--layer", "customer-purchases"]
    for extra, shape in (([], "semantic_model"), (["--spec-version", "0.2.0.dev0"], "version")):
        out = tmp_path / (extra[-1] if extra else "default")
        done = runner.invoke(app, [*base, "--out", str(out), *extra])
        assert done.exit_code == 0, done.output
        doc = loads((out / "customer-purchases.ossie.yaml").read_text(), "x").data
        assert shape in doc
    bad = runner.invoke(app, [*base, "--out", str(tmp_path / "x"), "--spec-version", "9"])
    assert bad.exit_code == 1 and "unknown Ossie version" in bad.output
    dbt_args = ["export", "--root", root, "--target", "dbt", "--layer", "customer-purchases"]
    wrong = runner.invoke(app, [*dbt_args, "--out", str(tmp_path / "d"), "--spec-version", "0.1.1"])
    assert wrong.exit_code == 2


def test_cli_export_writes_files_and_notes(tmp_path: Path) -> None:
    for target, name in (("ossie", "employment-wages.ossie.yaml"), ("dbt", "employment-wages.yml")):
        out = tmp_path / target
        args = ["export", "--root", str(ROOT / "examples" / "qcew"), "--target", target]
        done = runner.invoke(app, [*args, "--layer", "employment-wages", "--out", str(out)])
        assert done.exit_code == 0, done.output
        assert (out / name).is_file()
        assert "What the target cannot hold" in (out / "EXPORT_NOTES.md").read_text()
    bad = runner.invoke(app, ["export", "--target", "cube", "--layer", "x", "--out", str(tmp_path)])
    assert bad.exit_code == 2


def test_volatile_set_writes_only_volatile_probes(tmp_path: Path) -> None:
    root = tmp_path / "qcew"
    shutil.copytree(ROOT / "examples" / "qcew", root, ignore=shutil.ignore_patterns("out"))
    shutil.rmtree(root / "probes")
    done = runner.invoke(app, ["probe", "generate", "--root", str(root), "--set", "volatile"])
    assert done.exit_code == 0, done.output
    kinds = {
        loads((p).read_text(), p.name).data["probe_kind"] for p in (root / "probes").glob("*.yaml")
    }
    assert kinds == {"key_duplicates", "row_count", "value_set", "rollup"}


def test_untested_entries_travel_in_ossie_and_are_named_in_dbt() -> None:
    # D-023: Ossie has a place for them (ai_context, custom_extensions); MetricFlow has none
    model = load_model(ROOT / "examples" / "qcew")
    layer = model.layers["employment-wages"]
    assert layer.untested
    text = ossie.export(model, "employment-wages").files["employment-wages.ossie.yaml"]
    data = loads(text, "employment-wages.ossie.yaml").data
    doc = data["semantic_model"][0] if "semantic_model" in data else data
    instructions = doc["ai_context"]["instructions"]
    for entry in layer.untested:
        assert f"- {entry.kind} {entry.id}: " in instructions
    warnings = dbt.export(model, "employment-wages").warnings
    assert sorted(w for w in warnings if w.startswith("untested ")) == sorted(
        f"untested {u.kind} {u.id}: MetricFlow has no place for the reason (D-023); not exported"
        for u in layer.untested
    )


def _measure_rules(model):  # type: ignore[no-untyped-def]
    layer = model.layers["employment-wages"]
    rules = [(m.id, r.concept, r.companion) for m in layer.measures for r in m.no_value_when or []]
    bans = [m.id for m in layer.measures if m.non_additive_over]
    assert len(rules) == 13 and len(bans) == 4  # the QCEW layer of D-038
    return rules, bans


def test_the_rules_of_a_measure_travel_in_ossie_with_a_note_each() -> None:
    # D-038: neither Ossie document names a rule of no value or a ban on a sum
    model = load_model(ROOT / "examples" / "qcew")
    rules, bans = _measure_rules(model)
    for version in sorted(ossie.SPECS):
        result = ossie.export(model, "employment-wages", version)
        data = loads(result.files["employment-wages.ossie.yaml"], "x").data
        doc = data["semantic_model"][0] if "semantic_model" in data else data
        metrics = {m["name"]: _vendor(m, version) for m in doc["metrics"]}
        assert metrics["employment_month3"]["non_additive_over"] == ["year", "qtr"]
        assert metrics["employment_month3"]["no_value_when"] == [
            {
                "concept": "suppressed",
                "companion": "suppressed_cells",
                "predicate": "qtrly.disclosure_code = 'N'",
            },
            {
                "concept": "no_record",
                "companion": "no_record_cells",
                "predicate": "qtrly.disclosure_code = '-'",
            },
        ]
        assert "non_additive_over" not in metrics["total_wages"]  # a flow adds up
        assert "no_value_when" not in metrics["suppressed_cells"]
        instructions = doc["ai_context"]["instructions"]
        assert "Rules of a measure (D-038):" in instructions
        assert (
            "- establishments: a row where qtrly.disclosure_code = '-' gives no value and is "
            "counted by no_record_cells; such a row is not read as 0; not aggregated over rows "
            "that differ in year, qtr: hold each to one value or group by it." in instructions
        )
        noted = [w for w in result.warnings if "(no_value_when)" in w]
        assert sorted(noted) == sorted(
            f"metric {measure}: no value on the rows of {concept}, counted by {companion} "
            "(no_value_when): an Ossie metric has no such rule and no filter, so a tool that "
            "reads the expression aggregates the stored value of those rows. The rule is in "
            "custom_extensions and in ai_context"
            for measure, concept, companion in rules
        )
        banned = [w for w in result.warnings if "(non_additive_over)" in w]
        assert [w.split(":")[0] for w in banned] == [f"metric {m}" for m in bans]


def test_the_rules_of_a_measure_travel_in_dbt_meta_and_no_ban_becomes_a_window() -> None:
    # D-038: non_additive_dimension takes the first or last period, which is not a ban
    model = load_model(ROOT / "examples" / "qcew")
    rules, bans = _measure_rules(model)
    result = dbt.export(model, "employment-wages")
    text = result.files["employment-wages.yml"]
    assert "non_additive_dimension" not in text and "window_choice" not in text
    doc = loads(text, "x").data
    measures = {m["name"]: m for sm in doc["semantic_models"] for m in sm["measures"]}
    meta = measures["oty_employment_change"]["config"]["meta"]
    assert meta["factmodel_non_additive_over"] == ["year", "qtr"]
    assert [r["concept"] for r in meta["factmodel_no_value_when"]] == [
        "suppressed",
        "no_record",
        "suppressed_oty",
    ]
    assert "factmodel_non_additive_over" not in measures["total_wages"]["config"]["meta"]
    exported = set(measures) | {"avg_weekly_wage"}
    # one note per rule: the filter of a simple metric, the meta of a derived one, or
    # the measure that is not exported
    for measure, concept, companion in rules:
        notes = [w for w in result.warnings if f" {measure}: " in w and "no_value_when" in w]
        mine = [w for w in notes if f"rows of {concept} " in w or f" {concept} is not" in w]
        assert len(mine) == 1, (measure, concept)
        if measure in exported:
            assert mine[0].endswith(f"metric {companion} beside it")
        else:
            assert mine[0] == f"measure {measure}: no_value_when {concept} is not exported with it"
    banned = [w for w in result.warnings if "non_additive_over (" in w]
    assert sorted(w.split(":")[0] for w in banned) == sorted(f"measure {m}" for m in bans)
    assert all("window_choice" in w and "is not written" in w for w in banned)


def test_a_layer_without_measure_rules_exports_as_before() -> None:
    for example, layer in LAYERS.items():
        if example == "qcew":
            continue
        model = _model(example)
        for result in (dbt.export(model, layer), ossie.export(model, layer)):
            text = "".join(result.files.values()) + "".join(result.warnings)
            assert "no_value_when" not in text and "non_additive_over" not in text
