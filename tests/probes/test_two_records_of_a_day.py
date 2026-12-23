"""D-045: a result never writes over the record of another run. On copies of the QCEW example,
whose run on the published rows is of 2026-11-28 and names no probe fingerprint."""

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel import status
from factmodel.cli import app
from factmodel.gate.runner import run_gate
from factmodel.io.yaml_strict import load
from factmodel.model.loader import inspect_model, load_model
from factmodel.probes import age, fingerprint, speaks
from factmodel.probes.intake import evidence_id

ROOT = Path(__file__).resolve().parents[2]
QCEW = ROOT / "examples" / "qcew"
LAYER = "employment-wages"
TABLE = Path("semantic") / LAYER / "generated" / "joins.tsv"
JOIN = "join-match-qtrly-to-industry"
ELEMENT = "qtrly.to-industry"
REAL = "2026-11-28"
LATER = "2026-12-22"
COUNTS = {"source_rows": 40, "orphans_left": 0, "orphans_right": 7, "target_rows": 30}
runner = CliRunner()


def _cli(*args: str, code: int = 0) -> str:
    out = runner.invoke(app, list(args))
    assert out.exit_code == code, out.output
    return out.output


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "qcew"
    shutil.copytree(QCEW, root)
    return root


def _results(
    root: Path,
    day: str,
    named: bool = True,
    counts: dict[str, int] | None = None,
    **header: str,
) -> Path:
    """One result line for the join probe, on synthetic rows unless the header says more."""
    head = {
        "source": "qcew-sqlite",
        "pin": f"sqlite:qcew@{day}",
        "environment": "local",
        "data_quality": "synthetic",
        "ran_on": day,
        **header,
    }
    row: dict[str, Any] = {"probe": JOIN, "measurement": counts or COUNTS}
    if named:
        row["probe_fingerprint"] = fingerprint(load_model(root).probes[JOIN])
    path = root.parent / "results.jsonl"
    path.write_text(json.dumps(head) + "\n" + json.dumps(row) + "\n", encoding="utf-8")
    return path


def _intake(root: Path, results: Path) -> str:
    return _cli("probe", "intake", "--root", str(root), str(results))


def _files(root: Path, day: str) -> list[str]:
    return sorted(p.name for p in (root / "evidence" / "probes").glob(f"{JOIN}@{day}*.yaml"))


def _record(root: Path, name: str) -> dict[str, Any]:
    records = load(root / "evidence" / "probes" / name).data["records"]
    assert len(records) == 1
    return dict(records[0])


def _class(root: Path) -> str:
    layer = next(m for m in status.measurement(inspect_model(root).model) if m.id == LAYER)
    return {e.id: e.measure for e in layer.elements}[ELEMENT]


def _change_the_probe(root: Path, bound: int) -> None:
    """Another bound on the probe: another fingerprint (D-033)."""
    path = root / "probes" / f"{JOIN}.yaml"
    text = path.read_text(encoding="utf-8")
    old = f"  orphans_left:\n    max: {bound - 1}\n"
    assert old in text
    path.write_text(text.replace(old, f"  orphans_left:\n    max: {bound}\n"), encoding="utf-8")


def test_a_result_of_the_day_of_the_real_run_is_written_beside_its_record(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    first = f"{JOIN}@{REAL}.yaml"
    held = (root / "evidence" / "probes" / first).read_text(encoding="utf-8")
    table = (root / TABLE).read_text(encoding="utf-8")
    said = _intake(root, _results(root, REAL, named=False))
    # the record of the published rows is as it was, and the new one has a file of its own
    assert (root / "evidence" / "probes" / first).read_text(encoding="utf-8") == held
    assert _files(root, REAL) == [first, f"{JOIN}@{REAL}_2.yaml"]
    second = _record(root, f"{JOIN}@{REAL}_2.yaml")
    assert second["id"] == f"ev-{JOIN}-{REAL}-2"
    assert (second["source"], second["status"], second["data_quality"]) == (
        "qcew-sqlite",
        "inferred",
        "synthetic",
    )
    assert (
        "1 beside a record of the same day made by another run (another source, pin, "
        "environment, data quality or version of the probe): that record is kept (D-045)"
    ) in said
    assert f"  beside {JOIN}: evidence/probes/{JOIN}@{REAL}_2.yaml" in said
    # and the record of the published rows speaks (D-039)
    assert _class(root) == "measured"
    assert "generated/ is up to date" in _cli("project", "--root", str(root))
    assert (root / TABLE).read_text(encoding="utf-8") == table
    assert run_gate(root).passed


def test_a_second_intake_of_the_same_file_changes_nothing(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    results = _results(root, REAL, named=False)
    _intake(root, results)
    files = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    said = _intake(root, results)
    assert "0 files written" in said and "1 beside a record of the same day" in said
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == files


def test_a_repeat_of_the_same_run_replaces_its_own_record(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    _intake(root, _results(root, LATER))
    again = dict(COUNTS, orphans_right=9)
    said = _intake(root, _results(root, LATER, counts=again))
    assert "beside a record of the same day" not in said
    assert _files(root, LATER) == [f"{JOIN}@{LATER}.yaml"]
    assert _record(root, f"{JOIN}@{LATER}.yaml")["measurement"]["orphans_right"] == 9


def test_a_repeat_of_the_run_of_a_second_record_replaces_that_record(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    again = dict(COUNTS, orphans_right=9)
    _intake(root, _results(root, REAL, named=False))
    _intake(root, _results(root, REAL, named=False, counts=again))
    assert _files(root, REAL) == [f"{JOIN}@{REAL}.yaml", f"{JOIN}@{REAL}_2.yaml"]
    assert _record(root, f"{JOIN}@{REAL}_2.yaml")["measurement"]["orphans_right"] == 9


@pytest.mark.parametrize(
    "other",
    [
        {"source": "qcew-duckdb-real"},
        {"pin": "sqlite:qcew@2026-12-22_2"},
        {"environment": "ci"},
        {"data_quality": "unknown"},
    ],
)
def test_each_part_of_the_header_tells_two_runs_apart(
    tmp_path: Path, other: dict[str, str]
) -> None:
    root = _copy(tmp_path)
    _intake(root, _results(root, LATER))
    held = _record(root, f"{JOIN}@{LATER}.yaml")
    _intake(root, _results(root, LATER, **other))
    assert _record(root, f"{JOIN}@{LATER}.yaml") == held
    (key, value), second = next(iter(other.items())), _record(root, f"{JOIN}@{LATER}_2.yaml")
    assert second[key] == value and second["id"] == f"ev-{JOIN}-{LATER}-2"


def test_a_result_after_a_change_of_the_probe_keeps_the_record_that_shows_it(
    tmp_path: Path,
) -> None:
    # the steps of the comment on the issue: a result, a change of the probe, a second result
    root = _copy(tmp_path)
    _intake(root, _results(root, LATER))
    assert _class(root) == "measured"
    _change_the_probe(root, 1)
    assert _class(root) == "not run"
    said = _intake(root, _results(root, LATER))
    assert "1 beside a record of the same day" in said
    first, second = _record(root, f"{JOIN}@{LATER}.yaml"), _record(root, f"{JOIN}@{LATER}_2.yaml")
    assert first["probe_fingerprint"] != second["probe_fingerprint"]
    assert second["probe_fingerprint"] == fingerprint(load_model(root).probes[JOIN])
    # the record of the published rows names no fingerprint and stays set aside (D-041 item 4)
    assert _class(root) == "inferred only"
    # a third version of the probe on that day: a third record
    _change_the_probe(root, 2)
    _intake(root, _results(root, LATER))
    assert len(_files(root, LATER)) == 3
    assert _record(root, f"{JOIN}@{LATER}_3.yaml")["id"] == f"ev-{JOIN}-{LATER}-3"
    assert _class(root) == "inferred only"


def test_a_result_with_a_fingerprint_does_not_replace_one_without(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    _intake(root, _results(root, REAL, named=True, source="qcew-duckdb-real"))
    assert _record(root, f"{JOIN}@{REAL}.yaml").get("probe_fingerprint") is None
    assert _record(root, f"{JOIN}@{REAL}_2.yaml")["probe_fingerprint"].startswith("sha256:")


@pytest.mark.parametrize(
    "text",
    [
        "kind: evidence\nrecords: [\n",
        "kind: evidence\nrecords: []\n",
        "not a mapping\n",
        "",
    ],
)
def test_a_file_of_the_day_that_does_not_read_is_not_written_over(
    tmp_path: Path, text: str
) -> None:
    root = _copy(tmp_path)
    path, results = root / "evidence" / "probes" / f"{JOIN}@{LATER}.yaml", _results(root, LATER)
    path.write_text(text, encoding="utf-8")
    runner.invoke(app, ["probe", "intake", "--root", str(root), str(results)])
    assert path.read_text(encoding="utf-8") == text


def test_a_file_of_the_day_with_two_records_is_not_written_over(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    results = _results(root, LATER)
    _intake(root, results)
    path = root / "evidence" / "probes" / f"{JOIN}@{LATER}.yaml"
    record = _record(root, path.name)
    by_hand = dict(record, id="ev-by-hand", pin="sqlite:other@2026-12-01")
    text = path.read_text(encoding="utf-8") + "".join(
        ("- " if i == 0 else "  ") + line + "\n"
        for i, line in enumerate(_dump(by_hand).splitlines())
    )
    path.write_text(text, encoding="utf-8")
    assert len(load(path).data["records"]) == 2
    _intake(root, results)
    assert path.read_text(encoding="utf-8") == text
    assert _files(root, LATER) == [path.name, f"{JOIN}@{LATER}_2.yaml"]


def _dump(record: dict[str, Any]) -> str:
    return "\n".join(f"{key}: {json.dumps(value)}" for key, value in record.items())


def test_an_id_held_by_a_record_in_another_file_is_passed_by(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    results = _results(root, LATER)
    _intake(root, results)
    folder = root / "evidence" / "probes"
    (folder / f"{JOIN}@{LATER}.yaml").rename(folder / "moved-by-hand.yaml")
    _intake(root, results)
    assert _record(root, f"{JOIN}@{LATER}_2.yaml")["id"] == f"ev-{JOIN}-{LATER}-2"
    assert len({r.id for r in load_model(root).evidence.values()}) == len(load_model(root).evidence)


def test_the_id_of_a_long_probe_keeps_its_length_and_its_number() -> None:
    probe = "join-match-" + "a" * 60
    first, second = evidence_id(probe, LATER), evidence_id(probe, LATER, 2)
    assert first == evidence_id(probe, LATER, 1) and len(first) <= 64
    assert second == f"{first}-2" and len(second) <= 64
    edge = "p" * (64 - len(f"ev--{LATER}"))  # fits without a number, not with one
    assert evidence_id(edge, LATER) == f"ev-{edge}-{LATER}"
    assert len(evidence_id(edge, LATER, 2)) <= 64 and evidence_id(edge, LATER, 2).endswith("-2")
    assert evidence_id("short", LATER, 12) == f"ev-short-{LATER}-12"


def _made(ev_id: str, day: str = LATER, quality: str = "synthetic") -> Any:
    return SimpleNamespace(id=ev_id, read_on=day, data_quality=quality, status="inferred")


def test_the_tenth_record_of_a_day_is_newer_than_the_second() -> None:
    ids = [evidence_id("p", LATER, n) for n in range(1, 12)]
    records = [_made(i) for i in ids]
    assert [r.id for r in sorted(reversed(records), key=age)] == ids
    assert sorted(ids) != ids  # as text, -10 comes before -2
    found = speaks(records, treat=False)
    assert found is not None and found.id == f"ev-p-{LATER}-11"
    # a later day is newer than any number, and data the model counts still ranks first
    assert age(_made("ev-p-2026-12-23", "2026-12-23")) > age(_made(ids[-1]))
    real = _made(ids[0], quality="representative")
    assert speaks([real, *records[1:]], treat=False) is real
    # an ID written by hand has no number: it orders as before, by day then text
    assert age(_made("ev-orders-ddl"))[1] == 1 and age(_made("ev-x-2026-12-22-0"))[1] == 1
