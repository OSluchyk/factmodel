"""A bound of a probe above 2^53 is compared as the probe writes it (issue #161): a whole
count is kept whole, so its bound is too. Below 2^53 a bound reads as it always did, and the
fingerprint of a probe (D-033), which covers the bounds, is the same."""

import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from factmodel.cli import app
from factmodel.gate.runner import run_gate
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
    # and the track table holds that row, or the counts would contradict each other (D-049)
    rows = probes / "row-count-track@2026-10-23.yaml"
    _swap(rows, (f"row_count: {BIG}\n", f"row_count: {BIG + 1}\n"))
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


def _status(root: Path) -> str:
    out = runner.invoke(app, ["status", "--root", str(root)])
    assert out.exit_code == 0, out.output
    return out.output


def _six_rows_without_a_genre(root: Path) -> None:
    """The records of the join as a run on data the model counts would give them with 6
    tracks, none of which finds its genre; no fingerprint, so they stand for a changed probe."""
    probes = root / "evidence" / "probes"
    for name, swaps in (
        (
            PROBE,
            [
                ("source_rows: 296\n", "source_rows: 6\n"),
                ("orphans_left: 0\n", "orphans_left: 6\n"),
            ],
        ),
        ("row-count-track", [("row_count: 300\n", "row_count: 6\n")]),
    ):
        path = probes / f"{name}@2026-10-23.yaml"
        _swap(path, *swaps, ("data_quality: synthetic\n", "data_quality: representative\n"))
        text = path.read_text(encoding="utf-8")
        kept = [line for line in text.splitlines() if "probe_fingerprint" not in line]
        path.write_text("\n".join(kept) + "\n", encoding="utf-8")


@pytest.mark.parametrize("key", ["min", "max"])
@pytest.mark.parametrize("written", [".nan", ".NaN", ".NAN"])
def test_a_bound_that_is_nan_is_refused_and_the_gate_names_it(
    tmp_path: Path, key: str, written: str
) -> None:
    # issue #163: no count is above or below NaN, so every count was in range
    with pytest.raises(ValidationError, match="NaN is none"):
        Range.model_validate({key: float("nan")})
    root = _copy(tmp_path)
    _six_rows_without_a_genre(root)
    _bound(root, key, written)
    stage = next(s for s in run_gate(root).stages if s.name == "schema")
    assert [(i.file, i.code) for i in stage.issues] == [(f"probes/{PROBE}.yaml", "schema")]
    assert "a bound is a number, and NaN is none" in stage.issues[0].message
    # the join is not counted as measured on a probe that does not load: no status is given
    out = runner.invoke(app, ["status", "--root", str(root)])
    assert out.exit_code == 1 and out.stdout == ""
    assert f"the model file probes/{PROBE}.yaml does not load: " in out.stderr


def test_an_infinite_bound_is_an_open_side_as_before(tmp_path: Path) -> None:
    # .inf as max and -.inf as min say "no bound on this side": kept, and every count is in
    # range; the other way round no count is, as before
    for key, written, verdict in (
        ("max", ".inf", True),
        ("min", "-.inf", True),
        ("max", "-.inf", False),
        ("min", ".inf", False),
    ):
        root = _copy(tmp_path / f"{key}{written}")
        _six_rows_without_a_genre(root)
        _bound(root, key, written)
        stage = next(s for s in run_gate(root).stages if s.name == "schema")
        assert not stage.issues
        probe = load_model(root).probes[PROBE]
        for count in (0, 6, 2**63 + 1):
            assert in_range(probe, {"orphans_left": count}) is verdict, (key, written, count)
        line = "out of range: join track.to-genre"
        assert (line in _status(root)) is not verdict
    # a bound of 5 with the same records: the join is out of range
    root = _copy(tmp_path / "five")
    _six_rows_without_a_genre(root)
    _bound(root, "max", 5)
    assert "out of range: join track.to-genre" in _status(root)
