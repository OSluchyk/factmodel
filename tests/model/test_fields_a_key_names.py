"""A key of an entity names fields of that entity: ``keys.primary``, each key of
``keys.unique`` and ``first_period`` of a relationship. A name that is no field of the entity
is a ``missing_field`` finding of the ``references`` stage, at the place of the name. A nested
field is named by its path there, and in ``keys.version_of`` and ``discriminator`` (D-050)."""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.model.loader import inspect_model

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "qcew"
ENTITY = "physical/entities/qtrly.yaml"
PRIMARY = "keys:\n  primary:\n  - area_fips\n"

# what is written in the place of what, and the line the finding is on
CASES = {
    "primary": (PRIMARY, "keys:\n  primary:\n  - area_fipz\n", "  - area_fipz"),
    "unique": (
        PRIMARY,
        "keys:\n  unique:\n  - [year, qtr]\n  - [area_fips, area_fipz]\n" + PRIMARY[6:],
        "  - [area_fips, area_fipz]",
    ),
    "first_period": ("  first_period: year\n", "  first_period: area_fipz\n", "area_fipz"),
}


def _model(tmp_path: Path, old: str, new: str) -> Path:
    root = tmp_path / "model"
    shutil.copytree(EXAMPLE, root)
    path = root / ENTITY
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), encoding="utf-8")
    return root


@pytest.mark.parametrize("key", CASES)
def test_a_key_that_names_no_field_of_the_entity_is_a_finding(tmp_path: Path, key: str) -> None:
    old, new, line = CASES[key]
    root = _model(tmp_path, old, new)
    (issue,) = inspect_model(root).issues
    assert (issue.stage, issue.code, issue.file) == ("references", "missing_field", ENTITY)
    assert issue.message == "entity 'qtrly' has no field 'area_fipz'"
    lines = (root / ENTITY).read_text(encoding="utf-8").splitlines()
    assert line in lines[issue.line - 1]


def test_a_unique_key_of_fields_of_the_entity_passes(tmp_path: Path) -> None:
    root = _model(
        tmp_path, PRIMARY, "keys:\n  unique:\n  - [year, qtr]\n  primary:\n  - area_fips\n"
    )
    assert inspect_model(root).issues == ()


def test_the_gate_fails_and_names_the_file_and_the_field(tmp_path: Path) -> None:
    old, new, _ = CASES["primary"]
    root = _model(tmp_path, old, new)
    result = CliRunner().invoke(app, ["check", "--root", str(root), "--stage", "references"])
    assert result.exit_code == 1
    assert f"{ENTITY}:" in result.output
    assert "has no field 'area_fipz' [missing_field]" in result.output


NESTED = ROOT / "tests" / "fixtures" / "hard-cases" / "nested-field"
EVENTS = "physical/entities/web_events.yaml"
PRIMARY_OF_EVENTS = "keys:\n  primary:\n  - event_id\n"
BY_USER = "  join: web_events.context.user_id = users.id\n"
HINT = "; the nested field of that name is written by its path, 'context.user_id'"

# D-050: each place that names a field of the entity, written with ``{}`` for the field
PLACES = {
    "primary": (PRIMARY_OF_EVENTS, "keys:\n  primary:\n  - {}\n"),
    "unique": (
        PRIMARY_OF_EVENTS,
        "keys:\n  unique:\n  - [event_id, {}]\n  primary:\n  - event_id\n",
    ),
    "version_of": (
        PRIMARY_OF_EVENTS,
        PRIMARY_OF_EVENTS + "  versions: per_change\n  version_of:\n  - {}\n",
    ),
    "first_period": (BY_USER, BY_USER + "  first_period: {}\n"),
    "discriminator": (BY_USER, BY_USER + "  discriminator: {}\n"),
}


def _nested(tmp_path: Path, place: str, field: str) -> Path:
    root = tmp_path / "nested"
    shutil.copytree(NESTED, root)
    path = root / EVENTS
    text = path.read_text(encoding="utf-8")
    old, new = PLACES[place]
    assert text.count(old) == 1 and "- name: user_id\n  path: context.user_id\n" in text
    path.write_text(text.replace(old, new.format(field)), encoding="utf-8")
    return root


@pytest.mark.parametrize("place", PLACES)
def test_a_nested_field_is_named_by_its_path(tmp_path: Path, place: str) -> None:
    assert inspect_model(_nested(tmp_path, place, "context.user_id")).issues == ()


@pytest.mark.parametrize("place", PLACES)
def test_the_bare_name_of_a_nested_field_is_a_finding_that_gives_the_path(
    tmp_path: Path, place: str
) -> None:
    (issue,) = inspect_model(_nested(tmp_path, place, "user_id")).issues
    assert (issue.stage, issue.code, issue.file) == ("references", "missing_field", EVENTS)
    assert issue.message == "entity 'web_events' has no field 'user_id'" + HINT


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("field", ["user_idz", "context.user_idz", "nope.user_id"])
def test_a_name_that_is_no_field_at_any_level_is_a_finding(
    tmp_path: Path, place: str, field: str
) -> None:
    (issue,) = inspect_model(_nested(tmp_path, place, field)).issues
    assert (issue.code, issue.file) == ("missing_field", EVENTS)
    assert issue.message == f"entity 'web_events' has no field {field!r}"


def test_two_nested_fields_of_one_name_are_both_given(tmp_path: Path) -> None:
    root = _nested(tmp_path, "primary", "user_id")
    path = root / EVENTS
    text = path.read_text(encoding="utf-8")
    one = "- name: user_id\n  path: context.user_id\n"
    other = "- name: user_id\n  path: actor.user_id\n  type: INT64\n  nullable: true\n"
    path.write_text(text.replace(one, other + "  meaning: Who acted.\n" + one), encoding="utf-8")
    issues = [i for i in inspect_model(root).issues if i.code == "missing_field"]
    assert [i.message for i in issues] == [
        "entity 'web_events' has no field 'user_id'; the nested field of that name is written "
        "by its path, 'actor.user_id' or 'context.user_id'"
    ]


def test_the_gate_passes_a_key_on_a_nested_field(tmp_path: Path) -> None:
    root = _nested(tmp_path, "primary", "context.user_id")
    result = CliRunner().invoke(app, ["check", "--root", str(root)])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[-1] == "gate: pass"
