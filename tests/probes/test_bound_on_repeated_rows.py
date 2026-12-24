"""A relationship states how many source rows meet more than one target row (D-025, D-051).

The tables are those of ``test_fan_out_of_a_range_join``: visit 2 lies in two versions of
person 1.
"""

import json
import sqlite3
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import sqlglot
from pydantic import ValidationError

from factmodel.adapters.sql import measure
from factmodel.model.types import Probe
from factmodel.probes import NESTED_BOUND, NOT_ONE, Skipped, build, render
from factmodel.probes.intake import in_range
from tests.probes.test_fan_out_of_a_range_join import (
    RANGE,
    VERSIONS,
    VISITS,
    _entity,
    _generate,
    _sqlite,
)

ROOT = Path(__file__).resolve().parents[2]
EQUALITY = "visit.person_id = version.person_id"
PROBE = "fan-out-visit-to-version"


def _bound(rows: int) -> dict[str, Any]:
    return {"repeated_rows": rows, "reason": "Two versions of a person overlap by a few days."}


def _measured(url: str, probe: Probe) -> dict[str, Any]:
    (result,) = measure(url, [(probe.id, render(probe, "sqlite") or "")])
    return dict(result["measurement"])


def test_the_stated_number_is_the_bound_of_the_probe() -> None:
    probes, skipped = _generate(RANGE, expected=_bound(1))
    assert skipped == []
    expected = probes[PROBE].expected
    assert expected is not None and set(expected) == {"repeated_rows"}
    assert expected["repeated_rows"].max == 1
    # without it the bound is one target row, as for any fan_out
    plain, _ = _generate(RANGE)
    assert plain[PROBE].expected is not None and set(plain[PROBE].expected) == {"max_fan_out"}
    assert render(plain[PROBE], "sqlite") == render(probes[PROBE], "sqlite")


def test_the_rows_are_in_range_up_to_the_stated_number(tmp_path: Path) -> None:
    probes, _ = _generate(RANGE, expected=_bound(1))
    url = _sqlite(tmp_path / "db.sqlite", VERSIONS, VISITS)
    got = _measured(url, probes[PROBE])
    assert got == {"max_fan_out": 2, "rows_read": 3, "repeated_rows": 1}
    assert in_range(probes[PROBE], got) is True
    # one more visit on the day of visit 2: two source rows meet two versions
    more = VISITS + ", (6, 1, 25, 0)"
    url = _sqlite(tmp_path / "more.sqlite", VERSIONS, more)
    got = _measured(url, probes[PROBE])
    assert got == {"max_fan_out": 2, "rows_read": 3, "repeated_rows": 2}
    assert in_range(probes[PROBE], got) is False
    wider, _ = _generate(RANGE, expected=_bound(2))
    assert in_range(wider[PROBE], got) is True


def test_a_join_of_equalities_with_the_bound_is_counted_from_the_source(tmp_path: Path) -> None:
    plain, _ = _generate(EQUALITY)
    assert '"visit"' not in (render(plain[PROBE], "sqlite") or "")
    probes, skipped = _generate(EQUALITY, expected=_bound(2))
    assert skipped == []
    assert probes[PROBE].expected is not None
    assert probes[PROBE].expected["repeated_rows"].max == 2
    url = _sqlite(tmp_path / "db.sqlite", VERSIONS, VISITS)
    # visits 1 and 2 are of person 1, who has two versions; visit 3 meets one
    assert _measured(url, probes[PROBE]) == {"max_fan_out": 2, "rows_read": 2, "repeated_rows": 2}
    # the join_match of the relationship counts the same rows either way
    match = "join-match-visit-to-version"
    assert _measured(url, probes[match]) == _measured(url, plain[match])


def test_the_bound_stands_beside_one_on_rows_without_a_partner() -> None:
    both = {"orphans_left": 1, **_bound(1)}
    probes, skipped = _generate(RANGE, expected=both)
    assert skipped == []
    match = probes["join-match-visit-to-version"].expected
    assert match is not None and match["orphans_left"].max == 1
    assert probes[PROBE].expected is not None
    assert probes[PROBE].expected["repeated_rows"].max == 1
    # a bound on repeated rows alone leaves the other at 0
    alone, _ = _generate(RANGE, expected=_bound(1))
    match = alone["join-match-visit-to-version"].expected
    assert match is not None and match["orphans_left"].max == 0


@pytest.mark.parametrize("cardinality", ["many_to_many", "one_to_many", "unknown"])
def test_the_bound_on_a_join_that_promises_no_single_row_is_named(cardinality: str) -> None:
    probes, skipped = _generate(RANGE, cardinality=cardinality, expected=_bound(1))
    assert skipped == [Skipped("visit.to-version expected.repeated_rows", NOT_ONE)]
    assert PROBE not in probes


def test_the_bound_on_a_join_that_reads_a_nested_field_is_named() -> None:
    nested = "visit.person_id = version.detail.person_id"
    probes, skipped = _generate(nested, dialect="bigquery", expected=_bound(1))
    assert skipped == [Skipped("visit.to-version expected.repeated_rows", NESTED_BOUND)]
    # the probe is the one of a join of equalities, with its bound of one row
    assert probes[PROBE].expected is not None and set(probes[PROBE].expected) == {"max_fan_out"}


def test_the_bound_needs_a_number_and_its_reason() -> None:
    for expected in (
        {"repeated_rows": 1},
        {"reason": "Known."},
        {"repeated_rows": 0, "reason": "Known."},
    ):
        with pytest.raises(ValidationError):
            _entity("visit", ["id", "person_id", "day", "kind"], RANGE, expected=expected)
    schema = json.loads((ROOT / "schemas" / "entity.schema.json").read_text(encoding="utf-8"))
    bound = schema["$defs"]["relationship"]["properties"]["expected"]
    check = jsonschema.Draft202012Validator({**bound, "$defs": schema["$defs"]})
    assert check.is_valid(_bound(1))
    assert check.is_valid({"orphans_left": 3, "reason": "Known."})
    assert check.is_valid({"orphans_left": 3, **_bound(1)})
    assert not check.is_valid({"repeated_rows": 1})
    assert not check.is_valid({"reason": "Known."})
    assert not check.is_valid({"repeated_rows": 0, "reason": "Known."})


def test_a_join_with_no_equality_takes_the_bound_too() -> None:
    bands = "visit.day >= version.valid_from AND visit.day < version.valid_to"
    probes, skipped = _generate(bands, expected=_bound(5))
    assert skipped == []
    assert probes[PROBE].expected is not None
    assert probes[PROBE].expected["repeated_rows"].max == 5


@pytest.mark.parametrize("names", [("c",), ("C",), ("c", "CC"), ("n",), ("f",)])
def test_a_source_field_named_as_an_alias_of_the_query_is_not_read_for_the_count(
    names: tuple[str, ...],
) -> None:
    """Five source rows with the values 7, 7, 7, 8 and 9; two target rows hold 7."""
    on = sqlglot.parse_one(" AND ".join(f't."{name}" = s."{name}"' for name in names))
    query = build.fan_out_from("source_rows", "target_rows", on, names).sql("sqlite", identify=True)
    fields = ", ".join(f'"{name}" INTEGER' for name in names)
    conn = sqlite3.connect(":memory:")
    for table, values in (("source_rows", (7, 7, 7, 8, 9)), ("target_rows", (7, 7, 8))):
        conn.execute(f"CREATE TABLE {table} ({fields})")
        marks = ", ".join("?" * len(names))
        rows = [(value,) * len(names) for value in values]
        conn.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
    assert conn.execute(query).fetchall() == [(2, 2, 3)]
