"""A bound of a probe above 2^53 is compared as the probe writes it (issue #161): a whole
count is kept whole, so its bound is too. Below 2^53 a bound reads as it always did, and the
fingerprint of a probe (D-033), which covers the bounds, is the same."""

import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.model.loader import load_model
from factmodel.model.types import Range
from factmodel.probes import fingerprint
from factmodel.probes.intake import in_range

ROOT = Path(__file__).resolve().parents[2]
PROBE = "join-match-track-to-genre"
BIG = 2**53 + 1  # 9007199254740993: no float holds it
runner = CliRunner()


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "chinook"
    shutil.copytree(
        ROOT / "examples" / "chinook", root, ignore=shutil.ignore_patterns("out", "expected")
    )
    return root


def _swap(path: Path, *swaps: tuple[str, str]) -> None:
    text = path.read_text(encoding="utf-8")
    for old, new in swaps:
        assert old in text, old
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8")


def _bound(root: Path, key: str, value: int | str) -> None:
    _swap(root / "probes" / f"{PROBE}.yaml", ("    max: 0\n", f"    {key}: {value}\n"))


def test_a_whole_bound_is_kept_whole_from_2_53_on_and_reads_as_before_below() -> None:
    for key in ("min", "max"):
        kept = getattr(Range.model_validate({key: BIG}), key)
        assert kept == BIG and isinstance(kept, int)
        kept = getattr(Range.model_validate({key: 10**30 + 1}), key)
        assert kept == 10**30 + 1 and isinstance(kept, int)
        below = getattr(Range.model_validate({key: 2**53 - 1}), key)
        assert below == 2**53 - 1 and isinstance(below, float)
        for written in (0, 0.0, 53, 0.25):
            read = getattr(Range.model_validate({key: written}), key)
            assert read == written and isinstance(read, float)
        with pytest.raises(ValidationError):
            Range.model_validate({key: 10**400})


@pytest.mark.parametrize("bound", [BIG, 2**63 + 1, 10**30 + 1])
def test_a_count_is_compared_with_the_bound_the_probe_writes(tmp_path: Path, bound: int) -> None:
    for key, inside, outside in (
        ("max", [bound, bound - 1], [bound + 1]),
        ("min", [bound, bound + 1], [bound - 1]),
    ):
        root = _copy(tmp_path / f"{key}")
        _bound(root, key, bound)
        probe = load_model(root).probes[PROBE]
        for count in inside:
            assert in_range(probe, {"orphans_left": count}) is True, (key, count)
        for count in outside:
            assert in_range(probe, {"orphans_left": count}) is False, (key, count)


def test_fact_status_does_not_call_a_count_equal_to_its_bound_out_of_range(
    tmp_path: Path,
) -> None:
    # every count of the join and its bound are 9007199254740993, on data the model counts
    root = _copy(tmp_path)
    before = runner.invoke(app, ["status", "--root", str(root)]).output
    assert "out of range 0," in before
    _bound(root, "max", BIG)
    probes = root / "evidence" / "probes"
    made_by = fingerprint(load_model(root).probes[PROBE])
    for name, swaps in (
        (
            PROBE,
            [
                ("source_rows: 296\n", f"source_rows: {BIG}\n"),
                ("orphans_left: 0\n", f"orphans_left: {BIG}\n"),
            ],
        ),
        ("row-count-track", [("row_count: 300\n", f"row_count: {BIG}\n")]),
    ):
        path = probes / f"{name}@2026-10-23.yaml"
        _swap(path, *swaps, ("data_quality: synthetic\n", "data_quality: representative\n"))
    # the record names the probe as it is now, with its new bound (D-033)
    path = probes / f"{PROBE}@2026-10-23.yaml"
    text = path.read_text(encoding="utf-8")
    old = next(line for line in text.splitlines() if "probe_fingerprint" in line)
    path.write_text(text.replace(old, f"  probe_fingerprint: {made_by}"), encoding="utf-8")
    after = runner.invoke(app, ["status", "--root", str(root)]).output
    assert "out of range 0," in after
    assert "out of range: join track.to-genre" not in after
    # one more row without a genre than the bound allows is out of range
    _swap(path, (f"orphans_left: {BIG}\n", f"orphans_left: {BIG + 1}\n"))
    _swap(path, (f"source_rows: {BIG}\n", f"source_rows: {BIG + 1}\n"))
    over = runner.invoke(app, ["status", "--root", str(root)]).output
    assert "out of range 1," in over
    assert "out of range: join track.to-genre" in over


def test_how_a_bound_is_written_does_not_change_the_fingerprint(tmp_path: Path) -> None:
    # the fingerprint covers the bounds (D-033): 0, 0.0 and 0.0e0 are one bound, and the
    # committed records of the example still name the fingerprints of its probes
    committed = fingerprint(load_model(ROOT / "examples" / "chinook").probes[PROBE])
    record = (
        ROOT / "examples" / "chinook" / "evidence" / "probes" / f"{PROBE}@2026-10-23.yaml"
    ).read_text(encoding="utf-8")
    assert f"probe_fingerprint: {committed}\n" in record
    for written in ("0.0", "0.0e0"):
        root = _copy(tmp_path / written)
        _bound(root, "max", written)
        assert fingerprint(load_model(root).probes[PROBE]) == committed
    root = _copy(tmp_path / "one")
    _bound(root, "max", 1)
    assert fingerprint(load_model(root).probes[PROBE]) != committed
