"""What a list of lists holds is read from its type text (D-047, #98): a snapshot holds such a
field as the class ``array`` with ``repeated``, and ``type`` keeps the inner list."""

from pathlib import Path
from typing import Any

import pytest

from factmodel.adapters.git import read_ddl
from factmodel.model.types import Snapshot, SnapshotField
from factmodel.sync import alignment
from factmodel.sync.drift import drift, same_class, says
from tests.sync.test_alignment import _declare
from tests.sync.test_schema_in_physical_name import SCHEMA, _drift, _root, _run

DECLARED = SCHEMA.replace("stats.", "")


def _column(text: str) -> SnapshotField:
    objects, _ = read_ddl(f"CREATE TABLE t (a {text})", "duckdb", True)
    return SnapshotField.model_validate(objects[0]["fields"][0])


def _held(type_text: str, type_class: str = "array", repeated: bool = True) -> SnapshotField:
    doc: dict[str, Any] = {"name": "a", "type": type_text, "type_class": type_class}
    return SnapshotField.model_validate(doc | {"nullable": True, "repeated": repeated or None})


def test_the_report_of_the_issue_through_fact_sync(tmp_path: Path) -> None:
    """A list of lists of text becomes a list of lists of integers on a modelled entity."""
    root = _root(tmp_path)
    _declare(
        tmp_path, root, "stats-db", DECLARED.replace("tags TEXT", "tags VARCHAR[][]"), "duckdb"
    )
    _run(root, "snapshot", "--source", "stats-db", "--date", "2026-11-01")
    _run(root, "sync", "--source", "stats-db")
    _declare(
        tmp_path, root, "stats-db", DECLARED.replace("tags TEXT", "tags INTEGER[][]"), "duckdb"
    )
    _run(root, "snapshot", "--source", "stats-db", "--date", "2026-11-02")
    output = _run(root, "sync", "--source", "stats-db")
    assert output.startswith("changed_fact 1;"), output
    assert _drift(root) == [
        (
            "employment",
            "tags",
            "type_class_change",
            "changed_fact",
            "employment",
            "array of array of text -> array of array of integer",
        )
    ]


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ("VARCHAR[][]", "INTEGER[][]", False),
        ("VARCHAR[][]", "TEXT[][]", True),  # two names of one class
        ("INTEGER[][]", "INTEGER[2][3]", True),  # a length is no other class
        ("INTEGER[][]", "INTEGER[][][]", False),  # one list deeper
        ("INTEGER[][][]", "VARCHAR[][][]", False),
        ("DECIMAL(10,2)[][]", "DOUBLE[][]", False),
        ("STRUCT(x INTEGER)[][]", "INTEGER[][]", False),
        ("STRUCT(x INTEGER)[][]", "STRUCT(x VARCHAR)[][]", True),  # a struct is one class
        ("INET[][]", "MAP(VARCHAR, INTEGER)[][]", True),  # both `other`: the table tells no more
        ("UUID[][]", "MAP(VARCHAR, INTEGER)[][]", False),  # a UUID is a class of its own
        ("UUID[][]", "VARCHAR[][]", False),
        ("INTEGER[][]", "INTEGER[]", False),  # D-040: a list of lists is no list of one class
        # DuckDB takes a space inside the brackets and around them
        ("INT[ ][ ]", "VARCHAR[ ][ ]", False),
        ("INT[ ][ ]", "INT[ ][ ][ ]", False),
        ("INT[ ][ ]", "INTEGER[][]", True),
        ("INT [ 3 ] [ 2 ]", "INT[\n][\t]", True),
        ("INT[ ][ ]", "INT[ ]", False),
        ("INTEGER[][]", "INTEGER", False),
    ],
)
def test_two_lists_of_lists_as_duckdb_declares_them(one: str, other: str, same: bool) -> None:
    a, b = _column(one), _column(other)
    assert same_class(a, b) is same and same_class(b, a) is same
    assert (says(a) == says(b)) is same


def test_duckdb_holds_the_lists_written_with_spaces_as_the_same_types() -> None:
    import duckdb

    with duckdb.connect() as conn:
        conn.execute("CREATE TABLE t (a INT[ ][ ], b INT [ 3 ] [ 2 ], c VARCHAR[ ][ ][ ])")
        held = [row[1] for row in conn.execute("DESCRIBE t").fetchall()]
    assert held == ["INTEGER[][]", "INTEGER[3][2]", "VARCHAR[][][]"]
    assert says(_column("INT[ ][ ]")) == "array of array of integer"
    assert says(_column("INT [ 3 ] [ 2 ]")) == "array of array of integer"
    assert says(_column("VARCHAR[ ][ ][ ]")) == "array of array of array of text"


def test_the_words_name_each_list_and_the_class_at_the_bottom() -> None:
    assert says(_column("VARCHAR[][]")) == "array of array of text"
    assert says(_column("INTEGER[2][3][4]")) == "array of array of array of integer"
    assert says(_column("INTEGER[]")) == "array of integer"
    assert says(_held("ARRAY")) == "array of array"


@pytest.mark.parametrize("text", ["ARRAY", "ARRAY<ARRAY<INT>>", "LIST", "INTEGER", "x[]y"])
def test_a_type_text_that_does_not_say_equals_any_list_of_lists(text: str) -> None:
    """The text does not end in brackets, or what stands before them is itself a list."""
    unsaid = _held(text)
    for known in ("VARCHAR[][]", "INTEGER[][][]"):
        assert same_class(unsaid, _column(known)) and same_class(_column(known), unsaid)
    assert says(unsaid) == "array of array"
    # it is still a list of lists (D-040): no list of one class, and no single value
    assert not same_class(unsaid, _column("INTEGER[]"))
    assert not same_class(unsaid, _column("INTEGER"))


def test_a_list_whose_element_is_not_known_still_equals_a_list_of_lists() -> None:
    unknown = _held("ARRAY", repeated=False)
    assert same_class(unknown, _column("VARCHAR[][]")) and same_class(unknown, _column("INT[]"))


def test_only_a_list_of_lists_is_read_from_its_text() -> None:
    """A field of another class is compared by its class alone, whatever its text ends in."""
    assert same_class(_held("INTEGER[]", "integer"), _held("VARCHAR[]", "integer"))
    assert not same_class(_held("INTEGER", "integer"), _held("INTEGER", "text"))
    assert says(_held("INTEGER[]", "integer")) == "array of integer"
    assert same_class(
        _held("VARCHAR[]", "array", repeated=False), _held("INTEGER[]", "array", repeated=False)
    )


def _snapshot(source: str, text: str) -> Snapshot:
    objects, _ = read_ddl(f"CREATE TABLE t (a {text}, b INTEGER)", "duckdb", True)
    doc = {"kind": "snapshot", "source": source, "engine": "duckdb", "target": "t"}
    return Snapshot.model_validate(doc | {"taken_on": "2026-11-01", "objects": objects})


def test_the_drift_of_an_object_no_entity_models_has_no_effect() -> None:
    items = drift(_snapshot("s", "VARCHAR[][]"), _snapshot("s", "INTEGER[][]"), {})
    assert [(i.field, i.kind, i.drift_class, i.detail) for i in items] == [
        (
            "a",
            "type_class_change",
            "no_effect",
            "array of array of text -> array of array of integer",
        )
    ]
    renamed = drift(_snapshot("s", "VARCHAR[][]"), _snapshot("s", "TEXT[][]"), {})
    assert [(i.kind, i.detail) for i in renamed] == [("type_text_change", "VARCHAR[] -> TEXT[]")]


def test_two_sources_that_differ_in_what_a_list_of_lists_holds() -> None:
    found: list[tuple[str, str, str]] = []
    one = _snapshot("a", "VARCHAR[][]").objects[0]
    other = _snapshot("b", "INTEGER[][]").objects[0]
    alignment._object("t", one, other, lambda *args: found.append((args[2], args[3], args[4])))
    assert found == [("type_class_differs", "array of array of text", "array of array of integer")]
    found.clear()
    alignment._object(
        "t", one, _snapshot("b", "TEXT[][]").objects[0], lambda *args: found.append(args)
    )
    assert found == []
