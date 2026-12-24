"""``fact propose joins`` and a target column that repeats (D-052): an inclusion to a column
that repeats a little, or to the identifier of rows that follow each other in time (D-059), is
listed apart from the candidates."""

from pathlib import Path
from typing import Any

from factmodel import propose
from factmodel.io.yaml_strict import load
from factmodel.model.types import EvidenceRecord
from tests.propose.test_propose import _model, _propose


def _values(rows: list[tuple[Any, ...]]) -> str:
    return ", ".join(
        "(" + ", ".join("NULL" if v is None else repr(v) for v in row) + ")" for row in rows
    )


# 200 source identifiers; one of them is mapped twice (a rejected match beside the kept one),
# so the column a visit refers to repeats on 1 row of 201. (source_id, canonical_id) is a key.
MAP_ROWS = [(f"s{i:03d}", f"c{i:03d}", "kept") for i in range(200)] + [("s007", "c999", "no")]
VISIT_ROWS = [(i, f"s{i % 200:03d}") for i in range(1, 401)]
IDENTITY = f"""
CREATE TABLE identity_map (
  source_id TEXT NOT NULL, canonical_id TEXT NOT NULL, verdict TEXT NOT NULL
);
INSERT INTO identity_map VALUES {_values(MAP_ROWS)};
CREATE TABLE visit (v_id INTEGER NOT NULL, v_person TEXT NOT NULL);
INSERT INTO visit VALUES {_values(VISIT_ROWS)};
"""


def _joins(root: Path) -> dict[str, Any]:
    data: dict[str, Any] = load(root / "drafts" / "shop" / "joins.yaml").data
    return data


def test_a_target_that_repeats_a_little_is_listed_and_not_proposed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch, IDENTITY)
    assert _propose(root, "keys").exit_code == 0
    done = _propose(root, "joins", "--environment", "local", "--data-quality", "synthetic")
    assert done.exit_code == 0, done.output
    line = (
        "  target that repeats identity_map.source_id: nearly unique, 1 duplicate row of 201; "
        "1 column of another table is included in it, listed under targets_that_repeat, "
        "not proposed"
    )
    assert line in done.output.splitlines()
    doc = _joins(root)
    assert doc["targets_that_repeat"] == [
        {
            "from": "visit",
            "fields": ["v_person"],
            "to": "identity_map",
            "to_fields": ["source_id"],
            "reason": "nearly_unique",
            "inclusion": 1.0,
            "duplicate_rows": 1,
            "status": "inferred",
            "note": "names differ (reported, not a criterion)",
            "evidence": ["ev-propose-repeat-visit-v-person-identity-map-source-id"],
        }
    ]
    record = next(r for r in doc["records"] if r["id"].startswith("ev-propose-repeat-"))
    assert record["measurement"] == {
        "source_distinct": 200,
        "included": 200,
        "inclusion": 1.0,
        "target_distinct": 200,
        "coverage": 1.0,
        "target_non_null": 201,
        "target_duplicate_rows": 1,
    }
    assert "not a candidate" in record["note"]
    EvidenceRecord.model_validate(record)
    # never a candidate: the counts do not say how many rows of the map a visit finds
    assert not [c for c in doc["candidates"] if c["to"] == "identity_map"]
    assert "rows_per_version" not in doc


def test_the_share_of_duplicate_rows_bounds_what_is_measured(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch, IDENTITY)
    # 1 duplicate row of 201 is above 0.1% of the rows
    done = _propose(root, "joins", "--duplicate-share", "0.001")
    assert done.exit_code == 0, done.output
    assert "target that repeats" not in done.output
    assert "targets_that_repeat" not in _joins(root)
    none = _propose(root, "joins", "--duplicate-share", "0")
    assert none.exit_code == 0 and "targets_that_repeat" not in _joins(root)
    assert _propose(root, "joins", "--duplicate-share", "1").exit_code == 2


def test_a_file_without_such_a_target_is_as_before(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch)
    assert _propose(root, "keys").exit_code == 0
    done = _propose(root, "joins")
    assert done.exit_code == 0, done.output
    assert "target that repeats" not in done.output and "row per version" not in done.output
    doc = _joins(root)
    assert "targets_that_repeat" not in doc and "rows_per_version" not in doc


# Three persons, six versions, each next one from the day the one before it ends. A stay has a
# start and an end too, but the next stay of a person starts later.
VERSIONS = """
CREATE TABLE person_version (
  sk INTEGER NOT NULL, person_id INTEGER NOT NULL, valid_from DATE NOT NULL, valid_to DATE
);
INSERT INTO person_version VALUES
  (1, 101, '2020-01-01', '2021-01-10'), (2, 101, '2021-01-10', NULL),
  (3, 102, '2020-01-01', NULL), (4, 103, '2020-01-01', '2021-05-01'),
  (5, 103, '2021-05-01', '2022-05-01'), (6, 103, '2022-05-01', NULL);
CREATE TABLE stay (
  stay_no INTEGER NOT NULL, st_person INTEGER NOT NULL, st_from DATE NOT NULL, st_to DATE
);
INSERT INTO stay VALUES
  (11, 101, '2020-06-01', '2020-06-03'), (12, 101, '2021-01-05', NULL),
  (13, 102, '2022-01-01', '2022-01-02'), (14, 103, '2022-03-01', '2022-03-09'),
  (15, 103, '2022-04-01', NULL);
CREATE TABLE bill (b_no INTEGER NOT NULL, b_person INTEGER NOT NULL, b_day DATE NOT NULL);
INSERT INTO bill VALUES
  (21, 101, '2020-06-04'), (22, 102, '2022-01-03'), (23, 103, '2022-03-10'),
  (24, 101, '2021-02-01');
"""


def test_an_inclusion_to_the_identifier_of_versions_is_listed_and_not_proposed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    root = _model(tmp_path, monkeypatch, VERSIONS)
    # with and without the key search: the rule does not read its result
    for keys in (False, True):
        if keys:
            assert _propose(root, "keys").exit_code == 0
        done = _propose(root, "joins")
        assert done.exit_code == 0, done.output
        doc = _joins(root)
        assert [
            (t["from"], t["fields"], t["to"], t["to_fields"], t["reason"], t["duplicate_rows"])
            for t in doc["targets_that_repeat"]
        ] == [
            ("bill", ["b_person"], "person_version", ["person_id"], "row_per_version", 3),
            ("stay", ["st_person"], "person_version", ["person_id"], "row_per_version", 3),
        ]
        assert not [c for c in doc["candidates"] if c["to_fields"] == ["person_id"]]
        assert [v["object"] for v in doc["rows_per_version"]] == ["person_version"]
        assert (
            "  target that repeats person_version.person_id: row per version shape, 3 duplicate "
            "rows of 6; 2 columns of other tables are included in it, listed under "
            "targets_that_repeat, not proposed"
        ) in done.output.splitlines()
        for r in doc["records"]:
            EvidenceRecord.model_validate(r)


# The share, on counts written by hand ---------------------------------------------------------


def _column(name: str, cls: str, rows: int, non_null: int, distinct: int) -> propose.ColumnStats:
    return propose.ColumnStats("t", name, cls, rows, non_null, distinct)


def test_the_share_is_a_bound_that_includes_its_own_value() -> None:
    assert propose.nearly_unique(_column("c", "text", 100, 100, 99), 0.01)  # exactly 1%
    assert not propose.nearly_unique(_column("c", "text", 100, 100, 98), 0.01)
    assert not propose.nearly_unique(_column("c", "text", 100, 100, 100), 0.01)  # unique
    # nulls do not count: 1 duplicate row of 100 rows with a value, in 1,000 rows
    assert propose.nearly_unique(_column("c", "text", 1000, 100, 99), 0.01)
    # 0.29 * 100 is below 29 as a binary number; the share is read as the decimal written
    assert propose.nearly_unique(_column("c", "text", 100, 100, 71), 0.29)
    assert not propose.nearly_unique(_column("c", "text", 100, 100, 70), 0.29)


# A map of 200 persons where one is kept twice, the second time from the day the first ends:
# the column is nearly unique, and its rows follow each other, at once.
BOTH = f"""
CREATE TABLE person_state (p_id TEXT NOT NULL, since DATE NOT NULL, until DATE);
INSERT INTO person_state VALUES
  {_values([(f"s{i:03d}", "2020-01-01", "2020-01-02") for i in range(200)])},
  ('s007', '2020-01-02', NULL);
CREATE TABLE visit (v_id INTEGER NOT NULL, v_person TEXT NOT NULL);
INSERT INTO visit VALUES {_values(VISIT_ROWS)};
"""


def test_the_versions_are_the_reason_when_both_cases_hold(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch, BOTH)
    assert _propose(root, "joins").exit_code == 0
    reasons = [t["reason"] for t in _joins(root)["targets_that_repeat"]]
    assert reasons == ["row_per_version"]
    # the share turns off the first case only
    assert _propose(root, "joins", "--duplicate-share", "0").exit_code == 0
    reasons = [t["reason"] for t in _joins(root)["targets_that_repeat"]]
    assert reasons == ["row_per_version"]
