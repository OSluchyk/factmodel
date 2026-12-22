"""D-032: a probe that read no row confirms nothing.

The shop model of ``tests/probes/helpers.py`` on empty tables: every probe that tests a fact
returns a row count of 0, intake writes the record as ``inferred`` with a note, cites it on no
fact and opens no finding, and ``fact status`` puts the element in ``read no row``. On tables
with rows the same probes confirm as before. A record written before the row count keeps its
status and is counted by ``fact status``.
"""

import importlib.util
import json
import os
import sqlite3
import uuid
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.adapters.sql import measure
from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import load_model
from factmodel.probes import build, render
from factmodel.probes.intake import READ_NO_ROW, intake, not_compared_note
from factmodel.status import status
from tests import test_status_measurement as layer_model
from tests.adapters.helpers import PG_DSN, needs_pg
from tests.model.helpers import dump
from tests.probes.helpers import DDL, build_model, create_sqlite

runner = CliRunner()
DAY = "2026-10-23"
# the six kinds that count the rows they read, one probe of the shop model each
PROBES = {
    "key_duplicates": "key-duplicates-customer",
    "current_row_ties": "current-row-ties-customer-version",
    "fan_out": "fan-out-order-to-customer",
    "value_set": "value-set-customer-email-hash",
    "null_rate": "null-rate-order-customer-id",
    "join_match": "join-match-order-to-customer",
}
# what each of them returns on empty tables
EMPTY = {
    "key-duplicates-customer": {"duplicate_keys": 0, "rows_read": 0},
    "current-row-ties-customer-version": {"tied_keys": 0, "rows_read": 0},
    "fan-out-order-to-customer": {"max_fan_out": 0, "rows_read": 0},
    "value-set-customer-email-hash": {
        "distinct_values": 0,
        "outside_values": 0,
        "outside_rows": 0,
        "rows_read": 0,
    },
    "null-rate-order-customer-id": {"row_count": 0, "non_null": 0},
    "join-match-order-to-customer": {
        "source_rows": 0,
        "orphans_left": 0,
        "orphans_right": 0,
        "target_rows": 0,
    },
}


def _shop(tmp_path: Path) -> Path:
    """The shop model with a declared domain, so it has a probe of every kind."""
    root = build_model(tmp_path)
    path = root / "physical" / "entities" / "customer.yaml"
    doc = load(path).data
    next(f for f in doc["fields"] if f["name"] == "EmailHash")["values"] = ["h1", "h2", "h5"]
    path.write_text(dump(doc), encoding="utf-8")
    assert runner.invoke(app, ["probe", "generate", "--root", str(root)]).exit_code == 0
    return root


def _empty_sqlite(path: Path) -> str:
    with sqlite3.connect(path) as conn:
        conn.executescript(DDL)
    return f"sqlite:///{path}"


def _run(root: Path, url: str, quality: str = "representative") -> Path:
    os.environ["FACT_TEST_SHOP_DSN"] = url
    try:
        args = ["probe", "run", "--root", str(root), "--source", "shop", "--date", DAY]
        result = runner.invoke(app, [*args, "--data-quality", quality])
    finally:
        del os.environ["FACT_TEST_SHOP_DSN"]
    assert result.exit_code == 0, result.output
    return root / "probes" / "results" / f"shop@{DAY}.jsonl"


def _record(root: Path, probe: str) -> dict[str, Any]:
    data = load(root / "evidence" / "probes" / f"{probe}@{DAY}.yaml").data
    (record,) = data["records"]
    return dict(record)


def _cited(root: Path) -> set[str]:
    """Every evidence ID an entity, a field or a relationship of the model cites."""
    found: set[str] = set()
    for entity in load_model(root).entities.values():
        found |= set(entity.evidence or [])
        for item in [*entity.fields, *entity.relationships]:
            found |= set(item.evidence or [])
    return found


def test_the_six_kinds_and_rollup_are_the_ones_that_count_rows() -> None:
    # the shop model has no hierarchy; the rollup tests are at the end of this file (D-035)
    assert {*PROBES, "rollup"} == set(build.ROWS_READ)
    for kind, key in build.ROWS_READ.items():
        assert key in build.METRICS[kind]
    # row_count is its own count with its own bound
    assert set(build.METRICS) - set(build.ROWS_READ) == {"row_count"}


def test_every_kind_returns_zero_rows_on_empty_tables_on_sqlite(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    probes = load_model(root).probes
    url = _empty_sqlite(tmp_path / "shop.db")
    queries = [(pid, render(probes[pid], "sqlite") or "") for pid in EMPTY]
    assert {r["probe"]: r["measurement"] for r in measure(url, queries)} == EMPTY


def test_every_kind_returns_zero_rows_on_empty_tables_on_duckdb(tmp_path: Path) -> None:
    if importlib.util.find_spec("duckdb_engine") is None:
        pytest.skip("extra [duckdb] not installed")
    import duckdb

    conn = duckdb.connect(str(tmp_path / "shop.duckdb"))
    try:
        for statement in filter(str.strip, DDL.split(";")):
            conn.execute(statement)
    finally:
        conn.close()
    root = _shop(tmp_path)
    probes = load_model(root).probes
    url = f"duckdb:///{tmp_path / 'shop.duckdb'}"
    queries = [(pid, render(probes[pid], "duckdb") or "") for pid in EMPTY]
    assert {r["probe"]: r["measurement"] for r in measure(url, queries)} == EMPTY


@needs_pg
def test_every_kind_returns_zero_rows_on_empty_tables_on_postgres(tmp_path: Path) -> None:
    from sqlalchemy import create_engine, text

    assert PG_DSN is not None
    schema = f"e_{uuid.uuid4().hex[:8]}"
    engine = create_engine(PG_DSN)
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        conn.execute(text(f'SET search_path TO "{schema}"'))
        for statement in filter(str.strip, DDL.split(";")):
            conn.execute(text(statement))
    try:
        root = _shop(tmp_path)
        probes = load_model(root).probes
        url = f"{PG_DSN}?options=-csearch_path%3D{schema}"
        queries = [(pid, render(probes[pid], "postgres") or "") for pid in EMPTY]
        assert {r["probe"]: r["measurement"] for r in measure(url, queries)} == EMPTY
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


def test_an_empty_table_confirms_nothing_on_representative_data(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    results = _run(root, _empty_sqlite(tmp_path / "shop.db"))
    before = _cited(root)
    out = intake(root, results)
    # the six, and the key_duplicates probes of the other two entities
    assert sorted(out.read_no_row) == sorted(
        [*PROBES.values(), "key-duplicates-order", "key-duplicates-customer-version"]
    )
    for probe in PROBES.values():
        record = _record(root, probe)
        assert record["status"] == "inferred", probe
        assert record["note"] == READ_NO_ROW, probe
        assert record["data_quality"] == "representative"
        assert record["id"] not in _cited(root), probe
        assert probe not in out.confirmed and probe not in out.out_of_range
    assert _cited(root) == before  # no fact cites a record that read no row
    # an empty table is not a violation: only the row_count probes, whose bound is one row,
    # open a finding
    findings = [load(p).data for p in sorted((root / "registers" / "findings").glob("*.yaml"))]
    assert sorted(f["extensions"]["probe"] for f in findings) == [
        "row-count-customer",
        "row-count-customer-version",
        "row-count-order",
    ]
    assert sorted(out.out_of_range) == sorted(f["extensions"]["probe"] for f in findings)
    assert out.confirmed == [] and not out.failed and not out.rejected
    # a second intake of the same file changes nothing
    assert intake(root, results).written == []
    assert runner.invoke(app, ["project", "--root", str(root)]).exit_code == 0
    assert run_gate(root).passed, "\n".join(run_gate(root).lines())


def test_an_empty_table_confirms_nothing_in_a_model_that_treats_synthetic_as_representative(
    tmp_path: Path,
) -> None:
    root = _shop(tmp_path)
    config = load(root / "factmodel.yaml").data
    config["treat_synthetic_as_representative"] = True
    (root / "factmodel.yaml").write_text(dump(config), encoding="utf-8")
    intake(root, _run(root, _empty_sqlite(tmp_path / "shop.db"), "synthetic"))
    for probe in PROBES.values():
        assert _record(root, probe)["status"] == "inferred", probe


def test_the_same_probes_on_rows_confirm_as_before(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    out = intake(root, _run(root, create_sqlite(tmp_path / "shop.db")))
    assert out.read_no_row == []
    # one order points to a missing customer, and one customer has two current versions
    assert sorted(out.out_of_range) == [
        "current-row-ties-customer-version",
        "join-match-order-to-customer",
    ]
    for probe in PROBES.values():
        record = _record(root, probe)
        assert record["status"] == "confirmed", probe
        assert "note" not in record, probe
    for kind in ("key_duplicates", "fan_out", "value_set", "null_rate"):
        assert _record(root, PROBES[kind])["id"] in _cited(root), kind
    assert _record(root, PROBES["key_duplicates"])["measurement"] == {
        "duplicate_keys": 0,
        "rows_read": 5,
    }


def test_rows_without_a_key_are_not_rows_read(tmp_path: Path) -> None:
    """A table with rows whose key is null in every row: the key check read no row."""
    url = create_sqlite(tmp_path / "shop.db")
    with sqlite3.connect(tmp_path / "shop.db") as conn:
        conn.execute('UPDATE "Order" SET "CustomerId" = NULL')
        conn.execute('UPDATE "Customer" SET "EmailHash" = NULL')
    queries = {
        "fan_out": build.fan_out("Order", ["CustomerId"]),
        "key_duplicates": build.key_duplicates("Order", ["CustomerId"]),
        "value_set": build.value_set("Customer", "EmailHash", ["h1"]),
        "join_match": build.join_match("Order", "Customer", [("CustomerId", "CustomerId")]),
    }
    got = {
        r["probe"]: r["measurement"]
        for r in measure(
            url, [(k, q.sql(dialect="sqlite", identify=True)) for k, q in queries.items()]
        )
    }
    assert {k: build.rows_read(k, m) for k, m in got.items()} == dict.fromkeys(queries, 0)
    assert got["join_match"]["target_rows"] == 5


def test_the_cli_says_which_probes_read_no_row(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    results = _run(root, _empty_sqlite(tmp_path / "shop.db"))
    result = runner.invoke(app, ["probe", "intake", str(results), "--root", str(root)])
    assert result.exit_code == 0, result.output
    assert "0 in range, 3 out of range, 0 failed, 0 rejected; " in result.output
    line = "8 read no row: each record is inferred and confirms nothing\n"
    assert line in result.output
    assert "  read no row key-duplicates-customer\n" in result.output


def test_the_cli_line_is_as_before_when_every_probe_read_rows(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    results = _run(root, create_sqlite(tmp_path / "shop.db"))
    result = runner.invoke(app, ["probe", "intake", str(results), "--root", str(root)])
    assert result.exit_code == 0, result.output
    assert "9 in range, 2 out of range, 0 failed, 0 rejected; " in result.output
    assert "read no row" not in result.output


def test_rows_read_is_none_for_a_kind_or_a_record_without_the_key() -> None:
    assert build.rows_read("key_duplicates", {"duplicate_keys": 0}) is None  # an older record
    assert build.rows_read("key_duplicates", {"duplicate_keys": 0, "rows_read": 0}) == 0
    assert build.rows_read("row_count", {"row_count": 0}) is None
    assert build.rows_read("rollup", {"parents_compared": 0}) == 0
    assert build.rows_read("rollup", {"beyond": 0}) is None  # a probe written by hand
    assert build.rows_read("null_rate", {"row_count": 0, "non_null": 0}) == 0
    assert build.rows_read("join_match", {"source_rows": 0, "orphans_left": 0}) == 0


# a row count that is not a number (intake keeps numbers only)


def _line(root: Path, tmp_path: Path, probe: str, measurement: dict[str, Any]) -> Any:
    """Intake of one result line on representative data."""
    head = {"source": "shop", "pin": f"sqlite:shop@{DAY}", "environment": "local"}
    head |= {"data_quality": "representative", "ran_on": DAY}
    path = tmp_path / "line.jsonl"
    rows = [head, {"probe": probe, "measurement": measurement}]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return intake(root, path)


@pytest.mark.parametrize("value", [None, "0", "5", False, True, [], {}])
@pytest.mark.parametrize("kind", sorted(PROBES))
def test_a_row_count_that_is_not_a_number_is_rejected(
    tmp_path: Path, kind: str, value: Any
) -> None:
    root = _shop(tmp_path)
    probe = PROBES[kind]
    key = build.ROWS_READ[kind]
    cited = _cited(root)
    out = _line(root, tmp_path, probe, {**EMPTY[probe], key: value})
    assert out.rejected == [
        f"{probe}: the row count under {key} is not a number, so the result does not say "
        "whether the probe read a row"
    ]
    assert not out.confirmed and not out.out_of_range and not out.read_no_row
    assert not out.written
    assert not (root / "evidence" / "probes" / f"{probe}@{DAY}.yaml").exists()
    assert _cited(root) == cited


def test_a_line_without_the_row_count_is_taken_in_as_before(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    out = _line(root, tmp_path, PROBES["key_duplicates"], {"duplicate_keys": 0})
    assert out.confirmed == [PROBES["key_duplicates"]] and not out.rejected
    assert _record(root, PROBES["key_duplicates"])["status"] == "confirmed"


def test_a_row_count_of_another_kind_that_is_not_a_number_is_dropped(tmp_path: Path) -> None:
    """``row_count`` has no key in ``ROWS_READ``; a null under a key the kind does not count
    rows by is dropped as before, and the bound of the probe decides."""
    root = _shop(tmp_path)
    probe = PROBES["key_duplicates"]
    out = _line(root, tmp_path, probe, {"duplicate_keys": 0, "rows_read": 4, "source_rows": None})
    assert out.confirmed == [probe] and not out.rejected
    assert _record(root, probe)["measurement"] == {"duplicate_keys": 0, "rows_read": 4}


def test_the_cli_names_the_key_of_a_rejected_row_count(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    head = {"source": "shop", "pin": f"sqlite:shop@{DAY}", "environment": "local"}
    head |= {"data_quality": "representative", "ran_on": DAY}
    line = {"probe": PROBES["value_set"], "measurement": {"outside_rows": 0, "rows_read": None}}
    path = tmp_path / "line.jsonl"
    path.write_text(json.dumps(head) + "\n" + json.dumps(line) + "\n", encoding="utf-8")
    result = runner.invoke(app, ["probe", "intake", str(path), "--root", str(root)])
    assert "0 in range, 0 out of range, 0 failed, 1 rejected; 0 files written" in result.output
    assert "the row count under rows_read is not a number" in result.output


# fact status, on the layer of tests/test_status_measurement.py

KEY = ("key", "areas(area_code)")
JOIN = ("join", "employment.in-area")


def test_status_puts_an_element_whose_probe_read_no_row_in_its_own_class(tmp_path: Path) -> None:
    root = layer_model._model(tmp_path)
    layer_model._generate(root)
    empty = {
        "key-duplicates-areas": {"duplicate_keys": 0, "rows_read": 0},
        "join-match-employment-in-area": {
            "source_rows": 0,
            "orphans_left": 0,
            "orphans_right": 0,
            "target_rows": 0,
        },
        "fan-out-employment-in-area": {"max_fan_out": 0, "rows_read": 0},
    }
    layer_model._intake(root, empty, "representative", "2026-12-01")
    classes = layer_model._classes(root)
    assert classes[KEY] == classes[JOIN] == "read no row"
    out = layer_model._cli("status", "--root", str(root))
    assert "measured 0, inferred only 0, read no row 2, out of range 0, not run 5," in out
    assert "    read no row: key areas(area_code)\n" in out
    assert "    read no row: join employment.in-area\n" in out
    action = (
        "run the probes of 2 elements of layer employment on an environment that holds rows, "
        "and take in the results"
    )
    assert f"  - {action}\n" in out
    # a later run on rows moves the element to measured
    rows = {
        "key-duplicates-areas": {"duplicate_keys": 0, "rows_read": 4},
        "join-match-employment-in-area": {
            "source_rows": 5,
            "orphans_left": 0,
            "orphans_right": 0,
            "target_rows": 4,
        },
        "fan-out-employment-in-area": {"max_fan_out": 1, "rows_read": 4},
    }
    layer_model._intake(root, rows, "representative", "2026-12-02")
    classes = layer_model._classes(root)
    assert classes[KEY] == classes[JOIN] == "measured"
    assert "read no row 0," in layer_model._cli("status", "--root", str(root))


def test_one_probe_that_read_no_row_is_enough(tmp_path: Path) -> None:
    """A join has two probes; the join is not measured when one of them read no row."""
    root = layer_model._model(tmp_path)
    layer_model._generate(root)
    mixed = {
        "join-match-employment-in-area": {
            "source_rows": 5,
            "orphans_left": 0,
            "orphans_right": 0,
            "target_rows": 4,
        },
        "fan-out-employment-in-area": {"max_fan_out": 0, "rows_read": 0},
    }
    layer_model._intake(root, mixed, "representative", "2026-12-01")
    assert layer_model._classes(root)[JOIN] == "read no row"


def _by_hand(root: Path, measurement: dict[str, int], status_: str = "confirmed") -> None:
    record = {
        "id": "ev-by-hand",
        "source": "stats-db",
        "pin": "sqlite:stats@2026-12-01",
        "measurement": measurement,
        "status": status_,
        "read_on": "2026-12-01",
        "probe": "key-duplicates-areas",
        "environment": "local",
        "data_quality": "representative",
    }
    (root / "evidence" / "by-hand.yaml").write_text(
        json.dumps({"kind": "evidence", "records": [record]}), encoding="utf-8"
    )


def test_a_record_without_a_row_count_keeps_its_status_and_is_counted(tmp_path: Path) -> None:
    """A record written before the row count: confirmed stays confirmed, the element stays
    measured, and fact status says how many such records there are."""
    root = layer_model._model(tmp_path)
    layer_model._generate(root)
    _by_hand(root, {"duplicate_keys": 0})
    assert load_model(root).evidence["ev-by-hand"].status == "confirmed"
    assert layer_model._classes(root)[KEY] == "measured"
    assert status(root).no_row_count == ["ev-by-hand"]
    out = layer_model._cli("status", "--root", str(root))
    assert "confirmed probe records without a row count: 1\n" in out
    action = (
        "run the probes of 1 confirmed records again, with the SQL fact probe generate writes "
        "now, to record how many rows each read"
    )
    assert f"  - {action}\n" in out
    # with the count the line is 0 and the action is gone
    _by_hand(root, {"duplicate_keys": 0, "rows_read": 4})
    assert status(root).no_row_count == []
    out = layer_model._cli("status", "--root", str(root))
    assert "confirmed probe records without a row count: 0\n" in out
    assert "to record how many rows each read" not in out


def test_a_confirmed_record_by_hand_that_read_no_row_is_not_measured(tmp_path: Path) -> None:
    """Intake never writes it, but a person can: the class reads the count, not the status."""
    root = layer_model._model(tmp_path)
    layer_model._generate(root)
    _by_hand(root, {"duplicate_keys": 0, "rows_read": 0})
    assert layer_model._classes(root)[KEY] == "read no row"
    assert status(root).no_row_count == []


def test_an_inferred_record_without_a_row_count_is_not_counted(tmp_path: Path) -> None:
    root = layer_model._model(tmp_path)
    layer_model._generate(root)
    _by_hand(root, {"duplicate_keys": 0}, "inferred")
    assert layer_model._classes(root)[KEY] == "inferred only"
    assert status(root).no_row_count == []


# D-035: a rollup that compared no parent, on the layer of tests/test_status_measurement.py

ROLLUP = "rollup-employment-industries-parent"
ELEMENT = ("rollup", "employment over industries.parent")
NO_PARENT = dict.fromkeys(build.METRICS["rollup"], 0)
# rows were read, and every parent has a suppressed child: nothing was compared
ALL_SUPPRESSED = {**NO_PARENT, "parents_with_suppressed_child": 40}
REVENUE = (
    'CREATE TABLE "Revenue" ("Region" TEXT, "ParentRegion" TEXT, "Year" INTEGER, '
    '"Amount" INTEGER, "Flag" TEXT)'
)


def _rollup_model(tmp_path: Path) -> Path:
    root = layer_model._model(tmp_path)
    layer_model._rollup(root)
    layer_model._generate(root)
    return root


def _rollup_on(tmp_path: Path, rows: list[tuple[str, str | None, int, int, str]]) -> dict:
    """The rollup query of ``build.rollup`` on a table of regions, on SQLite."""
    path = tmp_path / "revenue.db"
    with sqlite3.connect(path) as conn:
        conn.execute(REVENUE)
        conn.executemany('INSERT INTO "Revenue" VALUES (?, ?, ?, ?, ?)', rows)
    query = build.rollup(
        "Revenue",
        build.exp.EQ(
            this=build.column("c", "ParentRegion"), expression=build.column("p", "Region")
        ),
        "Region",
        ["Year"],
        build.column("t", "Amount"),
        build.exp.EQ(this=build.column("t", "Flag"), expression=build.exp.Literal.string("N")),
    )
    sql = query.sql(dialect="sqlite", identify=True)
    (result,) = measure(f"sqlite:///{path}", [("rollup", sql)])
    return dict(result["measurement"])


def test_a_rollup_on_an_empty_table_compared_no_parent(tmp_path: Path) -> None:
    got = _rollup_on(tmp_path, [])
    assert got == NO_PARENT
    assert build.rows_read("rollup", got) == 0


def test_a_rollup_where_every_parent_has_a_suppressed_child_compared_no_parent(
    tmp_path: Path,
) -> None:
    rows = [
        ("east", None, 2025, 10, ""),
        ("east-1", "east", 2025, 4, ""),
        ("east-2", "east", 2025, 0, "N"),
        ("west", None, 2025, 7, ""),
        ("west-1", "west", 2025, 0, "N"),
    ]
    got = _rollup_on(tmp_path, rows)
    assert got == {**NO_PARENT, "parents_with_suppressed_child": 2}
    assert build.rows_read("rollup", got) == 0
    # one parent with nothing suppressed, whose children do not add up: the check can fail
    more = tmp_path / "more"
    more.mkdir()
    got = _rollup_on(more, [*rows, ("north", None, 2025, 9, ""), ("n-1", "north", 2025, 1, "")])
    assert (got["parents_compared"], got["beyond"]) == (1, 1)


@pytest.mark.parametrize("measurement", [NO_PARENT, ALL_SUPPRESSED])
def test_a_rollup_that_compared_no_parent_confirms_nothing(
    tmp_path: Path, measurement: dict[str, int]
) -> None:
    root = _rollup_model(tmp_path)
    before = _cited(root)
    day = "2026-12-01"
    header = {
        "source": "stats-db",
        "pin": f"sqlite:stats@{day}",
        "environment": "local",
        "data_quality": "representative",
        "ran_on": day,
    }
    results = tmp_path / "results.jsonl"
    lines = [header, {"probe": ROLLUP, "measurement": measurement}]
    results.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    result = runner.invoke(app, ["probe", "intake", str(results), "--root", str(root)])
    assert result.exit_code == 0, result.output
    assert "0 in range, 0 out of range, 0 failed, 0 rejected; " in result.output
    assert "1 read no row: each record is inferred and confirms nothing\n" in result.output
    assert f"  read no row {ROLLUP}\n" in result.output
    (record,) = load(root / "evidence" / "probes" / f"{ROLLUP}@{day}.yaml").data["records"]
    assert record["status"] == "inferred"
    assert record["note"] == READ_NO_ROW
    assert record["measurement"] == measurement
    assert _cited(root) == before  # the hierarchy relationship does not cite it
    assert not list((root / "registers" / "findings").glob("*.yaml"))
    assert layer_model._classes(root)[ELEMENT] == "read no row"
    assert "    read no row: rollup employment over industries.parent\n" in layer_model._cli(
        "status", "--root", str(root)
    )


def test_a_rollup_that_compared_parents_confirms_as_before(tmp_path: Path) -> None:
    root = _rollup_model(tmp_path)
    layer_model._intake(root, {ROLLUP: layer_model.ROLLUP}, "representative", "2026-12-01")
    (record,) = load(root / "evidence" / "probes" / f"{ROLLUP}@2026-12-01.yaml").data["records"]
    assert record["status"] == "confirmed" and "note" not in record
    assert record["id"] in _cited(root)
    assert layer_model._classes(root)[ELEMENT] == "measured"
    # a parent with a suppressed child beside parents compared changes nothing
    some = {**layer_model.ROLLUP, "parents_with_suppressed_child": 40}
    layer_model._intake(root, {ROLLUP: some}, "representative", "2026-12-02")
    assert layer_model._classes(root)[ELEMENT] == "measured"


@pytest.mark.parametrize("measurement", [NO_PARENT, ALL_SUPPRESSED])
def test_status_reads_the_parents_compared_of_a_record_written_by_hand(
    tmp_path: Path, measurement: dict[str, int]
) -> None:
    root = _rollup_model(tmp_path)
    record = layer_model._record("ev-rollup-by-hand", ROLLUP, measurement, "2026-12-01")
    assert record["status"] == "confirmed"
    layer_model._records(root, "by-hand", [record])
    assert layer_model._classes(root)[ELEMENT] == "read no row"


def test_the_committed_qcew_rollup_records_compared_parents() -> None:
    folder = Path(__file__).parents[2] / "examples" / "qcew" / "evidence" / "probes"
    files = sorted(folder.glob("rollup-*.yaml"))
    assert len(files) == 6
    for path in files:
        (record,) = load(path).data["records"]
        # the seeded run of October is synthetic, the run of November is on the real files
        real = path.name.endswith("@2026-11-28.yaml")
        assert record["status"] == ("confirmed" if real else "inferred"), path.name
        assert "note" not in record, path.name
        assert build.rows_read("rollup", record["measurement"]) > 0, path.name


# D-036: a parent with no value to compare, on the same table and layer

Row = tuple[str, str | None, int, int | None, str]
EAST: list[Row] = [("east-1", "east", 2025, 4, ""), ("east-2", "east", 2025, 6, "")]
# rows, then (parents_compared, exact, within_rounding, beyond) as the query counts them
NO_VALUE: dict[str, tuple[list[Row], tuple[int, int, int, int]]] = {
    "the parent has no value": ([("east", None, 2025, None, ""), *EAST], (1, 0, 0, 0)),
    "no child has a value": (
        [("east", None, 2025, 10, ""), ("east-1", "east", 2025, None, "")],
        (1, 0, 0, 0),
    ),
    "no row has a value": (
        [("east", None, 2025, None, ""), ("east-1", "east", 2025, None, "")],
        (1, 0, 0, 0),
    ),
    "one parent of two has no value": (
        [
            ("east", None, 2025, 10, ""),
            *EAST,
            ("west", None, 2025, None, ""),
            ("west-1", "west", 2025, 5, ""),
        ],
        (2, 1, 0, 0),
    ),
    "one parent has no value, one is beyond": (
        [
            ("east", None, 2025, 99, ""),
            *EAST,
            ("west", None, 2025, None, ""),
            ("west-1", "west", 2025, 5, ""),
        ],
        (2, 0, 0, 1),
    ),
}


def _rollup_sql(dialect: str) -> str:
    query = build.rollup(
        "Revenue",
        build.exp.EQ(
            this=build.column("c", "ParentRegion"), expression=build.column("p", "Region")
        ),
        "Region",
        ["Year"],
        build.column("t", "Amount"),
        build.exp.EQ(this=build.column("t", "Flag"), expression=build.exp.Literal.string("N")),
    )
    return query.sql(dialect=dialect, identify=True)


def _counts(measurement: dict[str, Any]) -> tuple[int, int, int, int]:
    keys = ("parents_compared", *build.ROLLUP_COMPARED)
    return tuple(measurement[k] for k in keys)  # type: ignore[return-value]


def _check_no_value(got: dict[str, Any], counts: tuple[int, int, int, int]) -> None:
    assert _counts(got) == counts
    assert build.rows_read("rollup", got) == sum(counts[1:])
    assert build.rollup_without_a_value(got) == 1


@pytest.mark.parametrize("case", sorted(NO_VALUE))
def test_a_parent_without_a_value_is_not_compared_on_sqlite(tmp_path: Path, case: str) -> None:
    rows, counts = NO_VALUE[case]
    path = tmp_path / "revenue.db"
    with sqlite3.connect(path) as conn:
        conn.execute(REVENUE)
        conn.executemany('INSERT INTO "Revenue" VALUES (?, ?, ?, ?, ?)', rows)
    (result,) = measure(f"sqlite:///{path}", [("rollup", _rollup_sql("sqlite"))])
    _check_no_value(dict(result["measurement"]), counts)


@pytest.mark.parametrize("case", sorted(NO_VALUE))
def test_a_parent_without_a_value_is_not_compared_on_duckdb(tmp_path: Path, case: str) -> None:
    if importlib.util.find_spec("duckdb_engine") is None:
        pytest.skip("extra [duckdb] not installed")
    import duckdb

    rows, counts = NO_VALUE[case]
    conn = duckdb.connect(str(tmp_path / "revenue.duckdb"))
    try:
        conn.execute(REVENUE)
        conn.executemany('INSERT INTO "Revenue" VALUES (?, ?, ?, ?, ?)', rows)
    finally:
        conn.close()
    url = f"duckdb:///{tmp_path / 'revenue.duckdb'}"
    (result,) = measure(url, [("rollup", _rollup_sql("duckdb"))])
    _check_no_value(dict(result["measurement"]), counts)


@needs_pg
@pytest.mark.parametrize("case", sorted(NO_VALUE))
def test_a_parent_without_a_value_is_not_compared_on_postgres(case: str) -> None:
    from sqlalchemy import create_engine, text

    assert PG_DSN is not None
    rows, counts = NO_VALUE[case]
    schema = f"r_{uuid.uuid4().hex[:8]}"
    engine = create_engine(PG_DSN)
    insert = text('INSERT INTO "Revenue" VALUES (:a, :b, :c, :d, :e)')
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        conn.execute(text(f'SET search_path TO "{schema}"'))
        conn.execute(text(REVENUE))
        for row in rows:
            conn.execute(insert, dict(zip("abcde", row, strict=True)))
    try:
        url = f"{PG_DSN}?options=-csearch_path%3D{schema}"
        (result,) = measure(url, [("rollup", _rollup_sql("postgres"))])
        _check_no_value(dict(result["measurement"]), counts)
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()


def test_the_parents_a_rollup_compared_are_read_from_four_counts() -> None:
    full = {**NO_PARENT, "parents_compared": 5}
    assert build.rows_read("rollup", full) == 0
    assert build.rows_read("rollup", {**full, "exact": 3, "beyond": 1}) == 4
    assert build.rows_read("rollup", {**full, "exact": 5}) == 5
    # never more than parents_compared: a line that contradicts itself (D-035)
    assert build.rows_read("rollup", {**NO_PARENT, "exact": 5}) == 0
    assert build.rows_read("rollup", {**full, "exact": 9}) == 5
    # a measurement by hand that lacks one of the three is read by parents_compared alone
    assert build.rows_read("rollup", {"parents_compared": 5, "beyond": 0}) == 5
    assert build.rows_read("rollup", {"exact": 5, "within_rounding": 0, "beyond": 0}) is None
    assert build.rollup_without_a_value(full) == 5
    assert build.rollup_without_a_value({**full, "exact": 5}) == 0
    assert build.rollup_without_a_value({**full, "exact": 9}) == 0
    assert build.rollup_without_a_value({"parents_compared": 5, "beyond": 0}) == 0
    assert build.rollup_without_a_value({"beyond": 0}) == 0


def _rollup_line(root: Path, tmp_path: Path, measurement: dict[str, Any], day: str) -> str:
    header = {"source": "stats-db", "pin": f"sqlite:stats@{day}", "environment": "local"}
    header |= {"data_quality": "representative", "ran_on": day}
    results = tmp_path / f"results-{day}.jsonl"
    lines = [header, {"probe": ROLLUP, "measurement": measurement}]
    results.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    result = runner.invoke(app, ["probe", "intake", str(results), "--root", str(root)])
    assert result.exit_code == 0, result.output
    return result.output


@pytest.mark.parametrize("compared", [1, 40])
def test_a_rollup_whose_parents_all_lack_a_value_confirms_nothing(
    tmp_path: Path, compared: int
) -> None:
    root = _rollup_model(tmp_path)
    before = _cited(root)
    day = "2026-12-01"
    measurement = {**NO_PARENT, "parents_compared": compared}
    output = _rollup_line(root, tmp_path, measurement, day)
    assert "0 in range, 0 out of range, 0 failed, 0 rejected; " in output
    assert f"  read no row {ROLLUP}\n" in output
    assert "not compared" not in output
    (record,) = load(root / "evidence" / "probes" / f"{ROLLUP}@{day}.yaml").data["records"]
    assert record["status"] == "inferred"
    assert record["note"] == READ_NO_ROW
    assert record["measurement"] == measurement
    assert _cited(root) == before
    assert not list((root / "registers" / "findings").glob("*.yaml"))
    assert layer_model._classes(root)[ELEMENT] == "read no row"


def test_a_rollup_with_some_parents_without_a_value_confirms_and_says_so(
    tmp_path: Path,
) -> None:
    root = _rollup_model(tmp_path)
    day = "2026-12-01"
    measurement = {**NO_PARENT, "parents_compared": 1162770, "exact": 1162700, "beyond": 0}
    output = _rollup_line(root, tmp_path, measurement, day)
    assert "1 in range, 0 out of range, 0 failed, 0 rejected; " in output
    line = "1 rollup with parents that had no value to compare: the result says nothing of"
    assert line in output
    assert f"  not compared {ROLLUP}: 70 of 1162770 parents\n" in output
    assert "read no row" not in output
    (record,) = load(root / "evidence" / "probes" / f"{ROLLUP}@{day}.yaml").data["records"]
    assert record["status"] == "confirmed"
    assert record["note"] == not_compared_note(70, 1162770)
    assert record["note"].startswith("70 of 1162770 parents with nothing suppressed had no ")
    assert record["id"] in _cited(root)
    assert layer_model._classes(root)[ELEMENT] == "measured"
    # the note is a key an evidence record had before: the schema and the evidence stage pass
    verdicts = {stage.name: stage.verdict for stage in run_gate(root).stages}
    assert verdicts["schema"] == verdicts["evidence"] == "PASS"


def test_a_rollup_with_a_parent_beyond_and_one_without_a_value_opens_a_finding(
    tmp_path: Path,
) -> None:
    root = _rollup_model(tmp_path)
    measurement = {**NO_PARENT, "parents_compared": 2, "beyond": 1}
    output = _rollup_line(root, tmp_path, measurement, "2026-12-01")
    assert "0 in range, 1 out of range, 0 failed, 0 rejected; " in output
    assert f"  not compared {ROLLUP}: 1 of 2 parents\n" in output
    assert len(list((root / "registers" / "findings").glob("*.yaml"))) == 1


def test_a_rollup_whose_every_parent_was_compared_has_no_note(tmp_path: Path) -> None:
    root = _rollup_model(tmp_path)
    output = _rollup_line(root, tmp_path, layer_model.ROLLUP, "2026-12-01")
    assert "not compared" not in output and "read no row" not in output
    (record,) = load(root / "evidence" / "probes" / f"{ROLLUP}@2026-12-01.yaml").data["records"]
    assert record["status"] == "confirmed" and "note" not in record


def test_status_reads_the_four_counts_of_a_record_written_by_hand(tmp_path: Path) -> None:
    root = _rollup_model(tmp_path)
    measurement = {**NO_PARENT, "parents_compared": 7}
    record = layer_model._record("ev-rollup-by-hand", ROLLUP, measurement, "2026-12-01")
    assert record["status"] == "confirmed"
    layer_model._records(root, "by-hand", [record])
    assert layer_model._classes(root)[ELEMENT] == "read no row"
    assert status(root).no_row_count == []


@pytest.mark.parametrize("key", build.ROLLUP_COMPARED)
@pytest.mark.parametrize("value", [None, "3", False])
def test_a_rollup_count_that_is_not_a_number_is_rejected(
    tmp_path: Path, key: str, value: Any
) -> None:
    root = _rollup_model(tmp_path)
    before = _cited(root)
    measurement = {**layer_model.ROLLUP, key: value}
    output = _rollup_line(root, tmp_path, measurement, "2026-12-01")
    assert "0 in range, 0 out of range, 0 failed, 1 rejected; 0 files written" in output
    assert f"the row count under {key} is not a number" in output
    assert _cited(root) == before
    assert not list((root / "registers" / "findings").glob("*.yaml"))


def test_every_parent_of_the_committed_qcew_rollup_records_had_a_value() -> None:
    folder = Path(__file__).parents[2] / "examples" / "qcew" / "evidence" / "probes"
    files = sorted(folder.glob("rollup-*.yaml"))
    assert len(files) == 6
    for path in files:
        (record,) = load(path).data["records"]
        measurement = dict(record["measurement"])
        assert build.rollup_without_a_value(measurement) == 0, path.name
        assert build.rows_read("rollup", measurement) == measurement["parents_compared"] > 0
