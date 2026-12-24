"""``fact propose joins`` and a target column that repeats (D-052): an inclusion to a column
that repeats a little, or that has the shape of a row per version, is listed apart from the
candidates, and a table of that shape that other tables refer to is named."""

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


# Three persons, five versions. The surrogate key is declared or not; person_id repeats and
# (person_id, valid_from) is a key. A stay has a start and an end too, and (person, start) is
# a key of it, but the columns of other tables reach three of its nine persons.
def _versions(key: str) -> str:
    return f"""
CREATE TABLE person_version (
  sk INTEGER {key}, person_id INTEGER NOT NULL, valid_from DATE NOT NULL, valid_to DATE
);
INSERT INTO person_version VALUES
  (1, 101, '2020-01-01', '2021-01-10'), (2, 101, '2021-01-01', NULL),
  (3, 102, '2020-01-01', NULL), (4, 103, '2020-01-01', '2022-05-01'),
  (5, 103, '2022-05-01', NULL);
CREATE TABLE stay (
  stay_no INTEGER NOT NULL, st_person INTEGER NOT NULL, st_from DATE NOT NULL, st_to DATE
);
INSERT INTO stay VALUES
  (11, 101, '2020-06-01', '2020-06-03'), (12, 101, '2021-01-05', NULL),
  (13, 102, '2022-01-01', '2022-01-02'), (14, 103, '2022-03-01', '2022-03-09'),
  (15, 104, '2022-04-01', NULL), (16, 105, '2022-04-02', NULL), (17, 106, '2022-04-03', NULL),
  (18, 107, '2022-04-04', NULL), (19, 108, '2022-04-05', NULL), (20, 109, '2022-04-06', NULL);
CREATE TABLE bill (b_no INTEGER NOT NULL, b_person INTEGER NOT NULL, b_day DATE NOT NULL);
INSERT INTO bill VALUES
  (21, 101, '2020-06-04'), (22, 102, '2022-01-03'), (23, 103, '2022-03-10'),
  (24, 101, '2021-02-01');
"""


def _check_versions(done: Any, root: Path) -> None:
    assert done.exit_code == 0, done.output
    doc = _joins(root)
    assert doc["rows_per_version"] == [
        {
            "object": "person_version",
            "field": "person_id",
            "unique_with": "valid_from",
            "other_dates": ["valid_to"],
            "row_count": 5,
            "distinct": 3,
            "included_columns": 1,
        }
    ]
    line = (
        "  person_version may hold a row per version: person_id repeats (3 values in 5 rows), "
        "(person_id, valid_from) is unique, other date columns: valid_to; if so, state "
        "keys.versions and keys.version_of on the entity and join by the date; these counts "
        "do not say which"
    )
    assert line in done.output.splitlines()
    to_versions = [
        (t["from"], t["fields"], t["reason"], t["duplicate_rows"])
        for t in doc["targets_that_repeat"]
        if (t["to"], t["to_fields"]) == ("person_version", ["person_id"])
    ]
    # stay holds persons the versions do not have, so it is not included
    assert to_versions == [("bill", ["b_person"], "row_per_version", 2)]
    assert not [c for c in doc["candidates"] if c["to_fields"] == ["person_id"]]
    for r in doc["records"]:
        EvidenceRecord.model_validate(r)


def test_a_table_with_a_row_per_version_is_named(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch, _versions("NOT NULL"))
    assert _propose(root, "keys").exit_code == 0
    _check_versions(_propose(root, "joins"), root)
    doc = _joins(root)
    # stay has the same shape, so the columns its person column includes are listed; none of
    # them reaches half of its persons, so the table is not named
    to_stay = [(t["from"], t["fields"]) for t in doc["targets_that_repeat"] if t["to"] == "stay"]
    assert to_stay == [("bill", ["b_person"]), ("person_version", ["person_id"])]
    assert [v["object"] for v in doc["rows_per_version"]] == ["person_version"]


def test_the_pair_is_measured_where_the_key_search_did_not_look(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """``fact propose keys`` leaves a table with a declared primary key alone, and may not
    have run at all: the pair (identifier, date) is then measured by ``fact propose joins``."""
    root = _model(tmp_path, monkeypatch, _versions("PRIMARY KEY"))
    assert _propose(root, "keys").exit_code == 0
    with_keys = _propose(root, "joins")
    _check_versions(with_keys, root)
    (root / "drafts" / "shop" / "keys.yaml").unlink()
    _check_versions(_propose(root, "joins"), root)


def test_one_date_column_is_not_the_shape(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch, _versions("NOT NULL"))
    done = _propose(root, "joins")
    assert done.exit_code == 0, done.output
    doc = _joins(root)
    # bill: (b_person, b_day) is a key and b_person repeats, but there is one date column
    assert not [t for t in doc["targets_that_repeat"] if t["to"] == "bill"]


# The bounds of the two cases, on counts written by hand --------------------------------------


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


class _Table:
    """As much of a snapshot object as the shape reads."""

    def __init__(self, primary_key: bool = False) -> None:
        self.name = "t"
        self.constraints = [_Key()] if primary_key else []


class _Key:
    constraint_type = "primary_key"
    fields = ("sk",)


def _shapes(
    columns: list[propose.ColumnStats],
    known: list[tuple[str, ...]],
    searched: bool,
    table: _Table | None = None,
    unique_pair: bool = True,
) -> tuple[dict[tuple[str, str], tuple[str, tuple[str, ...]]], list[str]]:
    asked: list[str] = []

    def run(queries: list[tuple[str, str]]) -> list[dict[str, Any]]:
        asked.extend(query_id for query_id, _ in queries)
        distinct = 10 if unique_pair else 9
        return [
            {"probe": q, "measurement": {"non_null": 10, "distinct": distinct}} for q, _ in queries
        ]

    session = propose.Session(run=run, dialect="sqlite")
    stats = {"t": {c.field: c for c in columns}}
    found = propose._version_shapes(
        session,
        [table or _Table()],  # type: ignore[list-item]
        stats,
        {"t": known},
        searched,
    )
    return found, asked


def _history(
    identifier: propose.ColumnStats | None = None, **dates: int
) -> list[propose.ColumnStats]:
    return [
        identifier or _column("id", "text", 10, 10, 4),
        _column("valid_from", "date", 10, dates.get("valid_from", 10), 5),
        _column("valid_to", "date", 10, dates.get("valid_to", 6), 5),
    ]


def test_the_shape_reads_a_known_pair_and_asks_nothing() -> None:
    found, asked = _shapes(_history(), [("valid_from", "id")], searched=True)
    assert found == {("t", "id"): ("valid_from", ("valid_to",))} and asked == []


def test_the_shape_asks_for_no_pair_the_key_search_looked_at() -> None:
    found, asked = _shapes(_history(), [], searched=True)
    assert found == {} and asked == []  # searched and not found: not unique


def test_the_shape_measures_the_pair_where_the_key_search_did_not_look() -> None:
    found, asked = _shapes(_history(), [], searched=False)
    assert found == {("t", "id"): ("valid_from", ("valid_to",))}
    assert asked == ["pair-t-id-valid_from"]
    # a declared primary key: the search left the table alone, whatever it searched elsewhere
    found, asked = _shapes(_history(), [], searched=True, table=_Table(primary_key=True))
    assert ("t", "id") in found and asked == ["pair-t-id-valid_from"]
    found, asked = _shapes(_history(), [], searched=False, unique_pair=False)
    assert found == {} and asked == ["pair-t-id-valid_from"]


def test_the_shape_needs_an_identifier_that_is_never_null_and_names_a_thing() -> None:
    pair = [("id", "valid_from")]
    for cls in ("decimal", "date", "timestamp", "time"):
        assert _shapes(_history(_column("id", cls, 10, 10, 4)), pair, True)[0] == {}, cls
    assert _shapes(_history(_column("id", "integer", 10, 10, 4)), pair, True)[0] != {}
    assert _shapes(_history(_column("id", "text", 10, 9, 4)), pair, True)[0] == {}  # a null
    assert _shapes(_history(_column("id", "text", 10, 10, 10)), pair, True)[0] == {}  # unique


def test_the_shape_needs_a_start_date_that_is_never_null_and_a_second_date() -> None:
    pair = [("id", "valid_from")]
    assert _shapes(_history(valid_from=9), pair, True)[0] == {}
    one_date = _history()[:2]
    assert _shapes(one_date, pair, True)[0] == {}


# A map of 200 persons where one is kept twice, a day apart: the column is nearly unique and
# has the shape of a row per version at once.
BOTH = f"""
CREATE TABLE person_state (
  p_id TEXT NOT NULL, since DATE NOT NULL, until DATE
);
INSERT INTO person_state VALUES {_values([(f"s{i:03d}", "2020-01-01", None) for i in range(200)])},
  ('s007', '2020-01-02', NULL);
CREATE TABLE visit (v_id INTEGER NOT NULL, v_person TEXT NOT NULL);
INSERT INTO visit VALUES {_values(VISIT_ROWS)};
"""


def test_the_shape_is_the_reason_when_both_cases_hold(tmp_path: Path, monkeypatch: Any) -> None:
    root = _model(tmp_path, monkeypatch, BOTH)
    assert _propose(root, "keys").exit_code == 0
    assert _propose(root, "joins").exit_code == 0
    reasons = [t["reason"] for t in _joins(root)["targets_that_repeat"]]
    assert reasons == ["row_per_version"]


def _referred_to(persons: int, referred: int) -> str:
    versions = [
        (101 + p, f"{2020 + v}-01-0{p + 1}", None) for p in range(persons) for v in range(2)
    ]
    bills = [(901 + i, 101 + i % referred) for i in range(2 * referred)]
    return f"""
CREATE TABLE person_version (person_id INTEGER NOT NULL, valid_from DATE NOT NULL, valid_to DATE);
INSERT INTO person_version VALUES {_values(versions)};
CREATE TABLE bill (b_no INTEGER NOT NULL, b_person INTEGER NOT NULL);
INSERT INTO bill VALUES {_values(bills)};
"""


def test_a_table_is_named_from_half_of_its_identifiers_on(tmp_path: Path, monkeypatch: Any) -> None:
    for persons, referred, named in ((4, 2, True), (5, 2, False)):
        root = _model(tmp_path / str(persons), monkeypatch, _referred_to(persons, referred))
        assert _propose(root, "keys").exit_code == 0
        assert _propose(root, "joins").exit_code == 0
        doc = _joins(root)
        # listed either way; a table that is not named may still hold a row per version
        assert [t["from"] for t in doc["targets_that_repeat"]] == ["bill"]
        assert ("rows_per_version" in doc) is named
