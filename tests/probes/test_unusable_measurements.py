"""A measurement that holds a number that is not finite, or a negative number, is rejected:
NaN passes every bound, and every probe counts rows. A committed record holding NaN or an
infinity fails the gate."""

import json
import shutil
from pathlib import Path

import pytest

from factmodel.gate.runner import run_gate
from factmodel.model.loader import load_model
from factmodel.probes import fingerprint
from factmodel.probes.intake import intake

ROOT = Path(__file__).resolve().parents[2]
HEADER = {
    "source": "chinook-sqlite",
    "pin": "sqlite:chinook@2026-11-30",
    "environment": "prod",
    "data_quality": "representative",
    "ran_on": "2026-11-30",
}


def _intake(tmp_path: Path, value: str) -> tuple[Path, list[str], int]:
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    before = sorted(p for p in root.rglob("*") if p.is_file())
    results = tmp_path / "results.jsonl"
    row = f'{{"probe": "key-duplicates-album", "measurement": {{"duplicate_keys": {value}}}}}'
    results.write_text(json.dumps(HEADER) + "\n" + row + "\n", encoding="utf-8")
    out = intake(root, results)
    assert sorted(p for p in root.rglob("*") if p.is_file()) == before
    return root, out.rejected, len(out.confirmed) + len(out.out_of_range) + len(out.written)


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity", "-1", "-0.5"])
def test_a_measurement_that_is_not_a_finite_count_is_rejected(tmp_path: Path, value: str) -> None:
    root, rejected, kept = _intake(tmp_path, value)
    assert rejected == [
        "key-duplicates-album: not a finite non-negative number under duplicate_keys"
    ]
    assert kept == 0
    assert not (root / "evidence" / "probes" / "key-duplicates-album@2026-11-30.yaml").exists()
    assert run_gate(root).passed


def test_an_empty_measurement_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    results = tmp_path / "results.jsonl"
    row = '{"probe": "key-duplicates-album", "measurement": {}}'
    results.write_text(json.dumps(HEADER) + "\n" + row + "\n", encoding="utf-8")
    assert intake(root, results).rejected == ["key-duplicates-album: no usable measurement"]


def test_zero_is_still_in_range(tmp_path: Path) -> None:
    root = tmp_path / "chinook"
    shutil.copytree(ROOT / "examples" / "chinook", root)
    results = tmp_path / "results.jsonl"
    # the records of the example name fingerprints, so the line names the probe's (D-033)
    made_by = fingerprint(load_model(root).probes["key-duplicates-album"])
    row = json.dumps(
        {
            "probe": "key-duplicates-album",
            "probe_fingerprint": made_by,
            "measurement": {"duplicate_keys": 0},
        }
    )
    results.write_text(json.dumps(HEADER) + "\n" + row + "\n", encoding="utf-8")
    assert intake(root, results).confirmed == ["key-duplicates-album"]


@pytest.mark.parametrize("value", [".nan", ".inf", "-.inf"])
def test_a_committed_record_that_is_not_finite_fails_the_gate(tmp_path: Path, value: str) -> None:
    root = tmp_path / "case"
    shutil.copytree(ROOT / "tests" / "fixtures" / "hard-cases" / "key-not-unique", root)
    path = root / "evidence" / "shared.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace("addresses_per_shipment_max: 1", f"addresses_per_shipment_max: {value}"),
        "utf-8",
    )
    report = run_gate(root)
    assert report.failed == ["evidence"]
    stage = next(s for s in report.stages if s.name == "evidence")
    assert [i.code for i in stage.issues] == ["non_finite_measurement"]
