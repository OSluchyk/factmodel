"""Two things ``fact probe intake`` does not do with a result.

It does not write over a retracted record (issue #166): a repeat of a run replaces the record
of that run (D-045 item 2), and a record a person retracted went back to ``confirmed`` with
the reason gone. It does not take in a ``join_match`` result whose counts contradict each
other as one that confirms (issue #160): the join table of a layer shows no count for such a
record, and the fact still gained it as evidence.
"""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.io.yaml_strict import load
from factmodel.model.loader import inspect_model
from factmodel.probes import fingerprint
from tests.model.helpers import dump

ROOT = Path(__file__).resolve().parents[2]
runner = CliRunner()
DAY = "2026-10-23"
HEADER = {
    "source": "chinook-sqlite",
    "pin": "sqlite:chinook@2026-10-23",
    "environment": "local",
    "data_quality": "synthetic",
    "ran_on": DAY,
}
JOIN = "join-match-track-to-genre"
JOIN_ID = f"ev-{JOIN}-{DAY}"
# what the committed record of the example holds
MEASURED = {"source_rows": 296, "orphans_left": 0, "orphans_right": 0, "target_rows": 8}
OTHER = {"source_rows": 296, "orphans_left": 0, "orphans_right": 1, "target_rows": 8}
TRACKS = ("row-count-track", {"row_count": 300})


def _chinook(tmp_path: Path) -> Path:
    root = tmp_path / "chinook"
    shutil.copytree(
        ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out", "expected")
    )
    return root


def _take(root: Path, *results: tuple[str, dict[str, Any]], **header: str) -> str:
    """Take in the result lines; the output of the command."""
    probes = inspect_model(root).model.probes
    lines = [
        {"probe": probe, "probe_fingerprint": fingerprint(probes[probe]), "measurement": counts}
        for probe, counts in results
    ]
    path = root.parent / f"{root.name}-results.jsonl"
    path.write_text(
        "".join(json.dumps(line) + "\n" for line in [{**HEADER, **header}, *lines]),
        encoding="utf-8",
    )
    out = runner.invoke(app, ["probe", "intake", str(path), "--root", str(root)])
    assert out.exit_code == 0, out.output
    return out.output


def _path(root: Path, number: int = 1) -> Path:
    of_the_day = "" if number == 1 else f"_{number}"
    return root / "evidence" / "probes" / f"{JOIN}@{DAY}{of_the_day}.yaml"


def _record(path: Path) -> dict[str, Any]:
    record = load(path).data["records"][0]
    assert isinstance(record, dict)
    return record


def _retract(root: Path) -> str:
    """Retract the record of the join by hand; the text of its file."""
    path = _path(root)
    doc = load(path).data
    doc["records"][0].update(
        status="retracted",
        named_error="The genre table was loaded twice that day.",
        superseded_by="ev-row-count-track-2026-10-23",
    )
    path.write_text(dump(doc), encoding="utf-8")
    return path.read_text(encoding="utf-8")


def _files(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*.yaml"))
    }


# --- a retracted record is kept (issue #166) ------------------------------------------------


def test_the_same_result_again_does_not_write_over_a_retracted_record(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    retracted = _retract(root)
    before = _files(root)
    output = _take(root, (JOIN, MEASURED))
    assert _files(root) == before
    assert _path(root).read_text(encoding="utf-8") == retracted
    assert not _path(root, 2).exists()
    assert "0 files written" in output
    assert (
        f"  rejected {JOIN}: the result holds the counts of the retracted record {JOIN_ID} "
        "of the same run; the record is kept as it is\n"
    ) in output
    assert "confirmed" not in output.replace("0 confirmed", "")


def test_other_counts_of_the_run_go_beside_a_retracted_record(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    retracted = _retract(root)
    output = _take(root, (JOIN, OTHER))
    assert _path(root).read_text(encoding="utf-8") == retracted
    second = _record(_path(root, 2))
    assert second["id"] == f"{JOIN_ID}-2"
    assert second["status"] == "confirmed"
    assert {key: second["measurement"][key] for key in OTHER} == OTHER
    assert "1 beside a retracted record of the same run" in output
    assert f"  beside {JOIN}: evidence/probes/{JOIN}@{DAY}_2.yaml\n" in output
    # the same file once more replaces the second record only, and so changes nothing
    before = _files(root)
    again = _take(root, (JOIN, OTHER))
    assert _files(root) == before
    assert "0 files written" in again
    assert not _path(root, 3).exists()
    # and the counts of the retracted record are still refused, with the second record there
    refused = _take(root, (JOIN, MEASURED))
    assert _files(root) == before
    assert f"the retracted record {JOIN_ID} of the same run" in refused


def test_a_record_that_is_not_retracted_is_replaced_as_before(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    before = _files(root)
    output = _take(root, (JOIN, MEASURED))
    assert _files(root) == before
    assert "0 files written" in output and "retracted" not in output
    _take(root, (JOIN, OTHER))
    assert _record(_path(root))["measurement"]["orphans_right"] == 1
    assert not _path(root, 2).exists()


def test_a_retracted_record_of_another_run_is_passed_by_as_before(tmp_path: Path) -> None:
    root = _chinook(tmp_path)
    retracted = _retract(root)
    output = _take(root, (JOIN, MEASURED), environment="staging")
    assert _path(root).read_text(encoding="utf-8") == retracted
    assert _record(_path(root, 2))["environment"] == "staging"
    assert "retracted" not in output


# --- counts that contradict each other (issue #160) -----------------------------------------

CONTRADICTING = [
    ({"target_rows": 0, "orphans_right": 3}, "orphans_right is 3, above target_rows, 0"),
    ({"orphans_right": 9}, "orphans_right is 9, above target_rows, 8"),
    ({"target_rows": 8.5}, "target_rows is 8.5, not a whole number of rows"),
    ({"orphans_left": 0.5}, "orphans_left is 0.5, not a whole number of rows"),
    ({"source_rows": 301}, "source_rows is 301, above the row_count of the source, 300"),
    ({"orphans_left": 297}, "orphans_left is 297, above source_rows, 296"),
]


@pytest.mark.parametrize(("counts", "why"), CONTRADICTING, ids=[why for _, why in CONTRADICTING])
def test_a_join_result_whose_counts_contradict_is_not_taken_in(
    tmp_path: Path, counts: dict[str, float], why: str
) -> None:
    root = _chinook(tmp_path)
    _path(root).unlink()  # so that a record written for the result would be seen
    entity = root / "physical" / "entities" / "track.yaml"
    cited = entity.read_text(encoding="utf-8")
    output = _take(root, TRACKS, (JOIN, {**MEASURED, **counts}))
    assert not _path(root).exists()
    assert entity.read_text(encoding="utf-8") == cited
    assert (
        f"  rejected {JOIN}: the counts contradict each other ({why}), so the result "
        "counts nothing\n"
    ) in output
    assert not list((root / "registers").rglob("F-*-*track-to-genre*"))


AGREEING = [
    {},
    {"orphans_right": 8},
    {"orphans_left": 296},
    {"source_rows": 300},
    {"source_rows": 296.0, "target_rows": 8.0},
]


@pytest.mark.parametrize("counts", AGREEING, ids=[json.dumps(c) for c in AGREEING])
def test_a_join_result_whose_counts_agree_is_taken_in(
    tmp_path: Path, counts: dict[str, float]
) -> None:
    root = _chinook(tmp_path)
    _path(root).unlink()
    output = _take(root, TRACKS, (JOIN, {**MEASURED, **counts}))
    assert _path(root).exists()
    assert "contradict" not in output


def test_rows_with_a_key_are_not_compared_when_the_file_holds_no_row_count(
    tmp_path: Path,
) -> None:
    root = _chinook(tmp_path)
    _path(root).unlink()
    output = _take(root, (JOIN, {**MEASURED, "source_rows": 301}))
    assert _path(root).exists()
    assert "contradict" not in output
