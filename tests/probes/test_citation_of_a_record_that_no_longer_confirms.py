"""A fact does not go on citing a record that no longer confirms it (issue #74).

A repeat of a run replaces the record of that run under the same evidence ID (D-045 item 2).
When the first result confirmed and the repeat read no row or is out of range, the fact the
probe tests still cited the ID. ``fact probe intake`` now takes the ID out of that fact, says
so, and names a fact left with no evidence.
"""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import inspect_model
from factmodel.probes import fingerprint
from factmodel.probes.intake import READ_NO_ROW
from tests.model.helpers import dump
from tests.probes.helpers import build_model

ROOT = Path(__file__).resolve().parents[2]
runner = CliRunner()
DAY = "2026-10-23"
HEADER = {
    "source": "shop",
    "pin": "sqlite:shop@2026-10-23",
    "environment": "local",
    "data_quality": "representative",
    "ran_on": DAY,
}
KEY = "key-duplicates-customer"
KEY_ID = f"ev-{KEY}-{DAY}"
JOIN = "join-match-order-to-customer"
JOIN_ID = f"ev-{JOIN}-{DAY}"
CONFIRMS = {"duplicate_keys": 0, "rows_read": 5}
NO_ROW = {"duplicate_keys": 0, "rows_read": 0}
OUT_OF_RANGE = {"duplicate_keys": 2, "rows_read": 5}


def _shop(tmp_path: Path) -> Path:
    root = build_model(tmp_path)
    assert runner.invoke(app, ["probe", "generate", "--root", str(root)]).exit_code == 0
    return root


def _take(root: Path, probe: str, measurement: dict[str, Any], **header: str) -> str:
    """Take in one result line; the output of the command."""
    line: dict[str, Any] = {"probe": probe, "measurement": measurement}
    if _names_fingerprints(root):
        line["probe_fingerprint"] = fingerprint(inspect_model(root).model.probes[probe])
    path = root.parent / f"{root.name}-results.jsonl"
    path.write_text(
        json.dumps({**HEADER, **header}) + "\n" + json.dumps(line) + "\n", encoding="utf-8"
    )
    out = runner.invoke(app, ["probe", "intake", str(path), "--root", str(root)])
    assert out.exit_code == 0, out.output
    return out.output


def _names_fingerprints(root: Path) -> bool:
    return any("probe_fingerprint" in p.read_text(encoding="utf-8") for p in _records(root))


def _records(root: Path) -> list[Path]:
    return sorted((root / "evidence" / "probes").glob("*.yaml"))


def _entity(root: Path, name: str) -> dict[str, Any]:
    data = load(root / "physical" / "entities" / f"{name}.yaml").data
    assert isinstance(data, dict)
    return data


def _files(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*.yaml"))
    }


@pytest.mark.parametrize("second", [NO_ROW, OUT_OF_RANGE], ids=["read no row", "out of range"])
def test_a_repeat_of_the_run_that_does_not_confirm_takes_the_citation_out(
    tmp_path: Path, second: dict[str, int]
) -> None:
    root = _shop(tmp_path)
    _take(root, KEY, CONFIRMS)
    assert _entity(root, "customer")["evidence"] == ["ev-catalog", KEY_ID]
    output = _take(root, KEY, second)
    # the repeat replaced the record of the run (D-045 item 2): one record, under the same ID
    assert [p.name for p in _records(root)] == [f"{KEY}@{DAY}.yaml"]
    record = load(_records(root)[0]).data["records"][0]
    assert record["id"] == KEY_ID and record["measurement"] == second
    assert (record.get("note") == READ_NO_ROW) is (second is NO_ROW)
    # no fact cites it, and the citation of another record is as it was
    assert _entity(root, "customer")["evidence"] == ["ev-catalog"]
    assert "1 citation removed: the record under that ID read no row or is out of range" in output
    assert f"  no longer cited customer: {KEY_ID}\n" in output
    assert "left without evidence" not in output
    findings = [p.name for p in (root / "registers" / "findings").glob("F-*.yaml")]
    assert bool(findings) is (second is OUT_OF_RANGE)
    # a second intake of the same file changes nothing
    before = _files(root)
    again = _take(root, KEY, second)
    assert "0 files written" in again and "citation" not in again
    assert _files(root) == before


def test_a_result_that_confirms_again_is_cited_again(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    _take(root, KEY, CONFIRMS)
    _take(root, KEY, NO_ROW)
    assert _entity(root, "customer")["evidence"] == ["ev-catalog"]
    output = _take(root, KEY, CONFIRMS)
    assert _entity(root, "customer")["evidence"] == ["ev-catalog", KEY_ID]
    assert "citation" not in output


def test_a_result_of_another_day_or_another_run_leaves_the_citation(tmp_path: Path) -> None:
    # the record that was cited is kept as it is, so the fact may go on citing it: the newer
    # record is not cited, and fact status reads the newest (section 10 of the vocabulary)
    root = _shop(tmp_path / "day")
    _take(root, KEY, CONFIRMS)
    output = _take(root, KEY, NO_ROW, ran_on="2026-10-24")
    assert _entity(root, "customer")["evidence"] == ["ev-catalog", KEY_ID]
    assert "citation" not in output
    root = _shop(tmp_path / "run")
    _take(root, KEY, CONFIRMS)
    output = _take(root, KEY, OUT_OF_RANGE, pin="sqlite:shop@2026-10-24")
    assert [p.name for p in _records(root)] == [f"{KEY}@{DAY}.yaml", f"{KEY}@{DAY}_2.yaml"]
    assert _entity(root, "customer")["evidence"] == ["ev-catalog", KEY_ID]
    assert "citation" not in output


def test_only_the_fact_the_probe_tests_loses_the_citation(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    _take(root, KEY, CONFIRMS)
    # the same record cited by hand on another fact, and a record cited by hand on this one
    path = root / "physical" / "entities" / "order.yaml"
    order = _entity(root, "order")
    order["evidence"] = ["ev-catalog", KEY_ID]
    path.write_text(dump(order), encoding="utf-8")
    path = root / "physical" / "entities" / "customer.yaml"
    customer = _entity(root, "customer")
    customer["evidence"] = [KEY_ID, "ev-catalog", KEY_ID]
    path.write_text(dump(customer), encoding="utf-8")
    output = _take(root, KEY, NO_ROW)
    assert _entity(root, "customer")["evidence"] == ["ev-catalog"]
    assert _entity(root, "order")["evidence"] == ["ev-catalog", KEY_ID]
    assert "1 citation removed" in output


def test_a_relationship_loses_the_citation_of_its_join_probe(tmp_path: Path) -> None:
    root = _shop(tmp_path)
    in_range = {"source_rows": 5, "orphans_left": 0, "orphans_right": 2, "target_rows": 5}
    _take(root, JOIN, in_range)
    relationship = _entity(root, "order")["relationships"][0]
    assert relationship["evidence"] == ["ev-catalog", JOIN_ID]
    output = _take(root, JOIN, {**in_range, "orphans_left": 1})
    relationship = _entity(root, "order")["relationships"][0]
    assert relationship["evidence"] == ["ev-catalog"]
    assert f"  no longer cited order.to-customer: {JOIN_ID}\n" in output
    # the finding the result opened cites the record, as a finding does
    finding = next((root / "registers" / "findings").glob("F-*.yaml"))
    assert JOIN_ID in finding.read_text(encoding="utf-8")


def _chinook(tmp_path: Path) -> Path:
    root = tmp_path / "chinook"
    shutil.copytree(
        ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out", "expected")
    )
    return root


CHINOOK = {
    "source": "chinook-sqlite",
    "pin": "sqlite:chinook@2026-10-23",
    "environment": "local",
    "data_quality": "synthetic",
}


def test_the_chinook_join_no_longer_cites_a_repeat_that_read_no_row(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    probe = "join-match-invoice-line-to-track"
    ev_id = f"ev-{probe}-{DAY}"

    def cited() -> list[str]:
        relationships = _entity(root, "invoice_line")["relationships"]
        found: list[str] = next(r for r in relationships if r["key"] == "to-track")["evidence"]
        return found

    assert ev_id in cited()
    kept = [ref for ref in cited() if ref != ev_id]
    zeros = {"source_rows": 0, "orphans_left": 0, "orphans_right": 0, "target_rows": 0}
    output = _take(root, probe, zeros, **CHINOOK)
    assert (
        "1 read no row" in output and f"  no longer cited invoice_line.to-track: {ev_id}" in output
    )
    assert cited() == kept and kept
    assert "left without evidence" not in output
    # the gate fails only for the join table, which the new record changes
    failed = {s.name for s in run_gate(root).stages if s.issues}
    assert failed == {"derived-not-authored"}
    assert runner.invoke(app, ["project", "--root", str(root)]).exit_code == 0
    assert not {s.name for s in run_gate(root).stages if s.issues}


def test_a_fact_left_without_evidence_is_named_and_fails_the_gate(tmp_path: Path) -> None:
    # the record was the only evidence of the field: the citation goes all the same, the
    # command names the fact, and the gate fails until the fact has evidence again
    root = _chinook(tmp_path)
    probe = "null-rate-genre-name"
    ev_id = f"ev-{probe}-{DAY}"

    def field() -> dict[str, Any]:
        found: dict[str, Any] = next(
            f for f in _entity(root, "genre")["fields"] if f["name"] == "Name"
        )
        return found

    assert field()["evidence"] == [ev_id]
    output = _take(root, probe, {"row_count": 0, "non_null": 0}, **CHINOOK)
    assert field()["evidence"] == []
    assert f"  no longer cited genre.Name: {ev_id}\n" in output
    assert "1 left without evidence, so fact check fails for it" in output
    assert "  without evidence genre.Name\n" in output
    stage = next(s for s in run_gate(root).stages if s.name == "schema")
    assert [i.file for i in stage.issues] == ["physical/entities/genre.yaml"]
    # the probe run again where it reads rows: cited again, and the gate passes
    again = _take(root, probe, {"row_count": 8, "non_null": 8}, **CHINOOK)
    assert field()["evidence"] == [ev_id] and "citation" not in again
    assert not {s.name for s in run_gate(root).stages if s.issues}
