"""A field that is an array (``repeated: true``), or that lies in one, holds no single value per
row (D-057). A key, an end of a join, the anchor field, ``first_period`` and ``discriminator``
need one, so the ``references`` stage refuses such a field there."""

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.model.loader import LoadIssue, inspect_model

NESTED = Path(__file__).resolve().parents[1] / "fixtures" / "hard-cases" / "nested-field"
EVENTS = "physical/entities/web_events.yaml"
USERS = "physical/entities/users.yaml"

# beside `context` (one record) and `tags` (an array of text) of the hard case: an array of
# records, and an array of records inside the one record
ARRAYS = """- name: items
  type: STRUCT
  nullable: true
  repeated: true
  meaning: What was ordered.
- name: sku
  path: items.sku
  type: STRING
  nullable: true
  meaning: The product.
- name: stops
  path: context.stops
  type: STRUCT
  nullable: true
  repeated: true
  meaning: Places on the way.
- name: place
  path: context.stops.place
  type: INT64
  nullable: true
  meaning: One place.
"""
LAST_FIELD = "- name: tags\n"

PRIMARY = "keys:\n  primary:\n  - event_id\n"
ANCHOR = "anchor_reference:\n  field: context.user_id\n"
JOIN = "  join: web_events.context.user_id = users.id\n"

# each place that needs one value per row, written with ``{}`` for the field
PLACES = {
    "primary": (PRIMARY, "keys:\n  primary:\n  - {}\n"),
    "primary of two": (PRIMARY, PRIMARY + "  - {}\n"),
    "unique": (PRIMARY, "keys:\n  unique:\n  - [event_id, {}]\n  primary:\n  - event_id\n"),
    "version_of": (PRIMARY, PRIMARY + "  versions: per_change\n  version_of:\n  - {}\n"),
    "anchor": (ANCHOR, "anchor_reference:\n  field: {}\n"),
    "join": (JOIN, "  join: web_events.{} = users.id\n"),
    "join, target first": (JOIN, "  join: users.id = web_events.{}\n"),
    "join of two": (
        JOIN,
        "  join: web_events.event_id = users.id AND web_events.{} = users.id\n",
    ),
    "first_period": (JOIN, JOIN + "  first_period: {}\n"),
    "discriminator": (JOIN, JOIN + "  discriminator: {}\n"),
}
# the field, and what the finding says of it
IN_AN_ARRAY = {
    "items.sku": "lies in the array 'items'",
    "context.stops.place": "lies in the array 'context.stops'",
    "context.stops": "is an array",
    "items": "is an array",
    "tags": "is an array",
}


def _model(tmp_path: Path, place: str, field: str) -> Path:
    root = tmp_path / "model"
    shutil.copytree(NESTED, root)
    path = root / EVENTS
    text = path.read_text(encoding="utf-8").replace(LAST_FIELD, ARRAYS + LAST_FIELD)
    old, new = PLACES[place]
    assert text.count(old) == 1 and text.count(ARRAYS) == 1
    path.write_text(text.replace(old, new.format(field)), encoding="utf-8")
    return root


def _only(root: Path) -> LoadIssue:
    (issue,) = inspect_model(root).issues
    return issue


@pytest.mark.parametrize("field", IN_AN_ARRAY)
@pytest.mark.parametrize("place", PLACES)
def test_a_field_in_an_array_is_refused_where_one_value_is_needed(
    tmp_path: Path, place: str, field: str
) -> None:
    root = _model(tmp_path, place, field)
    issue = _only(root)
    assert (issue.stage, issue.code, issue.file) == ("references", "repeated_field", EVENTS)
    assert issue.message == (
        f"field {field!r} of entity 'web_events' {IN_AN_ARRAY[field]} (repeated: true), "
        "not one value per row"
    )
    assert "an entity of their own" in issue.hint
    lines = (root / EVENTS).read_text(encoding="utf-8").splitlines()
    assert field in lines[issue.line - 1]


@pytest.mark.parametrize("place", PLACES)
def test_a_nested_field_outside_an_array_passes(tmp_path: Path, place: str) -> None:
    """``context`` holds an array and is none itself."""
    assert inspect_model(_model(tmp_path, place, "context.user_id")).issues == ()


@pytest.mark.parametrize("place", PLACES)
def test_a_field_that_says_it_is_no_array_passes(tmp_path: Path, place: str) -> None:
    root = _model(tmp_path, place, "items.sku")
    path = root / EVENTS
    text = path.read_text(encoding="utf-8")
    items = "- name: items\n  type: STRUCT\n  nullable: true\n  repeated: "
    assert text.count(items + "true\n") == 1
    path.write_text(text.replace(items + "true\n", items + "false\n"), encoding="utf-8")
    assert inspect_model(root).issues == ()


def _with_phones(tmp_path: Path, join: str) -> Path:
    """The target of a join with an array of its own."""
    root = tmp_path / "model"
    shutil.copytree(NESTED, root)
    users, events = root / USERS, root / EVENTS
    phones = (
        "- name: phones\n  type: INT64\n  nullable: true\n  repeated: true\n  meaning: Phones.\n"
    )
    users.write_text(users.read_text(encoding="utf-8") + phones, encoding="utf-8")
    text = events.read_text(encoding="utf-8")
    assert text.count(JOIN) == 1
    events.write_text(text.replace(JOIN, f"  join: {join}\n"), encoding="utf-8")
    return root


def test_the_target_end_of_a_join_is_held_to_it_too(tmp_path: Path) -> None:
    issue = _only(_with_phones(tmp_path, "web_events.context.user_id = users.phones"))
    assert (issue.code, issue.file) == ("repeated_field", EVENTS)
    assert issue.message.startswith("field 'phones' of entity 'users' is an array")


def test_each_join_of_a_target_set_is_held_to_it(tmp_path: Path) -> None:
    root = _model(tmp_path, "join", "context.user_id")
    path = root / EVENTS
    text = path.read_text(encoding="utf-8")
    old = "  to: users\n" + JOIN
    assert text.count(old) == 1
    joins = (
        "  to: [users, sessions]\n  join:\n    users: web_events.context.user_id = users.id\n"
        "    sessions: web_events.items.sku = sessions.id\n"
    )
    path.write_text(text.replace(old, joins), encoding="utf-8")
    issue = _only(root)
    assert issue.code == "repeated_field"
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[issue.line - 1] == "    sessions: web_events.items.sku = sessions.id"


def test_a_path_in_an_array_that_is_no_field_is_named_as_missing_alone(tmp_path: Path) -> None:
    issue = _only(_model(tmp_path, "primary", "items.nothing"))
    assert (issue.code, issue.message) == (
        "missing_field",
        "entity 'web_events' has no field 'items.nothing'",
    )


@pytest.mark.parametrize("place", ["primary", "join", "anchor"])
def test_the_gate_fails_and_says_what_to_write(tmp_path: Path, place: str) -> None:
    root = _model(tmp_path, place, "items.sku")
    result = CliRunner().invoke(app, ["check", "--root", str(root), "--stage", "references"])
    assert result.exit_code == 1
    said = " ".join(result.output.split())
    assert "field 'items.sku' of entity 'web_events' lies in the array 'items'" in said
    assert "write an entity of their own, on a view or table with one row per element" in said


# expression joins (D-017) in which every array is an argument of a function
BY_A_FUNCTION = [
    "ARRAY_CONTAINS(web_events.tags, users.id)",
    "NOT ARRAY_CONTAINS((web_events.tags), users.id)",
    "users.id IN UNNEST(web_events.tags)",
    "list_contains(web_events.tags, users.id) AND web_events.event_id <> 'none'",
    "web_events.event_id = users.id AND ARRAY_LENGTH(web_events.tags) > 0",
    "CASE WHEN ARRAY_CONTAINS(web_events.tags, users.id) THEN TRUE END",
    "IF(ARRAY_LENGTH(web_events.tags) > 0, web_events.event_id, NULL) = users.id",
    "ARRAY_CONTAINS(IF(web_events.event_id = 'a', web_events.tags, NULL), users.id)",
]
# and those in which an array is read as one value, beside a function or without one
AS_ONE_VALUE = [
    "web_events.tags = users.id AND users.id > 0",
    "web_events.tags = users.id OR web_events.event_id = users.id",
    "ARRAY_CONTAINS(web_events.tags, users.id) AND web_events.tags = users.id",
    "users.id IN (web_events.tags)",
    "LOWER(web_events.event_id) = users.id AND (web_events.tags) > users.id",
    "CASE WHEN web_events.tags = 'a' THEN 1 END = users.id",
    "CASE WHEN users.id = '1' THEN web_events.tags END = users.id",
    "CASE WHEN users.id = '1' THEN (web_events.tags) END = users.id",
    "CASE WHEN users.id = '1' THEN 1 ELSE web_events.tags END = users.id",
    "CASE WHEN web_events.tags THEN 1 END = users.id",
    "CASE web_events.tags WHEN users.id THEN TRUE END",
    "web_events.event_id = users.id AND (web_events.tags OR users.id > 0)",
]


def _joined(tmp_path: Path, join: str) -> Path:
    root = _model(tmp_path, "join", "context.user_id")
    path = root / EVENTS
    text = path.read_text(encoding="utf-8")
    assert text.count(JOIN) == 1
    path.write_text(text.replace(JOIN, f"  join: {join}\n"), encoding="utf-8")
    return root


@pytest.mark.parametrize("join", BY_A_FUNCTION)
def test_a_join_may_read_an_array_with_a_function(tmp_path: Path, join: str) -> None:
    assert inspect_model(_joined(tmp_path, join)).issues == ()


def test_a_name_that_is_no_field_is_a_finding_inside_a_function_too(tmp_path: Path) -> None:
    issue = _only(_joined(tmp_path, "ARRAY_CONTAINS(web_events.nothing, users.id)"))
    assert (issue.code, issue.message) == (
        "missing_field",
        "entity 'web_events' has no field 'nothing'",
    )


@pytest.mark.parametrize("join", AS_ONE_VALUE)
def test_an_expression_join_that_reads_an_array_as_one_value_is_refused(
    tmp_path: Path, join: str
) -> None:
    issue = _only(_joined(tmp_path, join))
    assert issue.code == "repeated_field"
    assert issue.message.startswith("field 'tags' of entity 'web_events' is an array")
