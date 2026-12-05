"""``fact migrate``: report the schema version a model uses and whether it is read."""

import json
import shutil
from pathlib import Path

from typer.testing import CliRunner

from factmodel import __version__
from factmodel.cli import app
from factmodel.migrate import report
from factmodel.schemas.build import SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()


def test_both_examples_are_compatible() -> None:
    for example in ("chinook", "qcew"):
        result = report(ROOT / "examples" / example)
        assert result.compatible, result.failing
        assert result.model_framework_version == "0.0.1"
        assert result.model_schema_version == SCHEMA_VERSION == "2.4.0"
        assert (result.framework_version, result.schema_version) == (__version__, SCHEMA_VERSION)
        assert result.difference() == "same"


def test_a_model_at_0_1_0_is_compatible_and_the_difference_is_named(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(ROOT / "examples" / "qcew", root)
    config = root / "factmodel.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("schema_version: 2.4.0", "schema_version: 0.1.0"), "utf-8")
    result = runner.invoke(app, ["migrate", "--root", str(root)])
    assert result.exit_code == 0, result.output
    assert "model schema_version: 0.1.0" in result.output
    assert "schema difference: 0.1.0 -> 2.4.0 (major)" in result.output
    assert "compatible: every model file validates" in result.output


def test_a_model_without_schema_version_is_named_as_such() -> None:
    result = report(ROOT / "tests" / "fixtures" / "hard-cases" / "no-subject")
    assert result.model_schema_version is None and result.compatible
    assert result.difference() == "not recorded (the model was written before schemas 1.0.0)"


def test_a_file_the_schemas_reject_is_listed(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(ROOT / "examples" / "qcew", root)
    path = root / "physical" / "entities" / "size_titles.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "unknown_key: 1\n", encoding="utf-8")
    result = runner.invoke(app, ["migrate", "--root", str(root)])
    assert result.exit_code == 1
    assert "not compatible: 1 file(s) do not validate" in result.output
    assert "  physical/entities/size_titles.yaml" in result.output


def test_migrate_changes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    result = runner.invoke(app, ["migrate", "--root", str(root)])
    assert result.exit_code == 0, result.output
    assert f"installed schemas: {SCHEMA_VERSION}" in result.output
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before


def test_fact_check_warns_but_passes_on_a_schema_version_difference(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    config = root / "factmodel.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("schema_version: 2.4.0", "schema_version: 1.0.0"), "utf-8")
    result = runner.invoke(app, ["check", "--root", str(root)])
    assert result.exit_code == 0, result.output
    assert (
        "WARN  schema_version 1.0.0 differs from the installed schemas 2.4.0; "
        "every file validates (see fact migrate)"
    ) in result.output
    assert result.output.strip().endswith("gate: pass")
    assert "schema_version: 1.0.0" in config.read_text(encoding="utf-8")  # never rewritten
    same = runner.invoke(app, ["check", "--root", str(ROOT / "examples" / "chinook")])
    assert "WARN" not in same.output


def test_the_registry_names_its_documented_slot(tmp_path: Path) -> None:
    from factmodel.migrate import MIGRATIONS, path

    assert [(m.source, m.target, m.apply) for m in MIGRATIONS] == [("1.0.0", "2.0.0", None)]
    assert path("1.0.0", "2.4.0") == list(MIGRATIONS)
    assert path("2.0.0", "2.4.0") == [] and path(None, "2.4.0") == []
    root = tmp_path / "model"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    config = root / "factmodel.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("schema_version: 2.4.0", "schema_version: 1.0.0"), "utf-8")
    result = runner.invoke(app, ["migrate", "--root", str(root)])
    assert "migration 1.0.0 -> 2.0.0 (no automatic step): layer contract v1" in result.output


def test_a_2_2_0_model_is_compatible_and_its_reviewed_layers_are_named(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    config = root / "factmodel.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("schema_version: 2.4.0", "schema_version: 2.2.0"), "utf-8")
    accepted = root / "equivalence" / "accepted.json"
    data = json.loads(accepted.read_text(encoding="utf-8"))
    del data["layers"]["customer-purchases"]["coverage"]  # an accept from before D-023
    accepted.write_text(json.dumps(data), encoding="utf-8")
    result = runner.invoke(app, ["migrate", "--root", str(root)])
    assert result.exit_code == 0, result.output
    assert "schema difference: 2.2.0 -> 2.4.0 (minor or patch)" in result.output
    assert "compatible: every model file validates" in result.output
    assert "accept again (D-023): layer customer-purchases is reviewed" in result.output
    assert report(ROOT / "examples" / "chinook").reaccept == ()


def test_a_0_3_model_names_its_reviewed_layers_without_a_fingerprint(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    accepted = root / "equivalence" / "accepted.json"
    data = json.loads(accepted.read_text(encoding="utf-8"))
    del data["layers"]["customer-purchases"]["fingerprint"]  # an accept from before D-027
    accepted.write_text(json.dumps(data), encoding="utf-8")
    result = runner.invoke(app, ["migrate", "--root", str(root)])
    assert result.exit_code == 0, result.output
    assert (
        "accept again (D-027): layer customer-purchases is reviewed and its accepted run holds "
        "no fingerprint of the installed scheme" in result.output
    )
    assert "accept again (D-023)" not in result.output
    assert report(ROOT / "examples" / "chinook").refingerprint == ()
    assert report(ROOT / "examples" / "qcew").refingerprint == ()


def test_a_fingerprint_of_another_scheme_is_named_like_none(tmp_path: Path) -> None:
    root = tmp_path / "model"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    accepted = root / "equivalence" / "accepted.json"
    data = json.loads(accepted.read_text(encoding="utf-8"))
    data["layers"]["customer-purchases"]["fingerprint"]["scheme"] = 0
    accepted.write_text(json.dumps(data), encoding="utf-8")
    assert report(root).refingerprint == ("customer-purchases",)
    result = runner.invoke(app, ["migrate", "--root", str(root)])
    assert "fingerprint of the installed scheme" in result.output
